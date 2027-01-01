"""On-demand zero-GTK GNOME Shell SearchProvider2 service for AnduinOS App Center.

Designed for 0 resident background processes and instant offline search:
  - D-Bus activates `/usr/libexec/anduinos-app-center/search-provider` on demand
    when GNOME Shell or ArcMenu queries `com.anduinos.AppCenter.SearchProvider`.
  - Pure Python + Gio/GLib (ZERO GTK4/Adwaita import, zero network calls).
  - Reuses App Center's local SQLite FTS5 catalog (`catalog.db`) backed by local
    Flatpak AppStream metadata so searches such as `boxes` -> `GNOME Boxes` or
    `inkscape` -> `Inkscape` return in milliseconds even completely offline.
  - Exits cleanly after `IDLE_TIMEOUT_SECONDS` (30s) of inactivity.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
import argparse
import os
import pathlib
import re
import sqlite3
import warnings

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib

from .catalog import AppStreamCatalog
from .engine import default_cache_root
from .flatpak_env import FlatpakEnvironment
from .i18n import detect_locale_tag
from .models import AppEntry

BUS_NAME = "com.anduinos.AppCenter.SearchProvider"
OBJECT_PATH = "/com/anduinos/AppCenter/SearchProvider"
APP_CENTER_EXECUTABLE = "/usr/bin/anduinos-app-center"
FALLBACK_ICON = "com.anduinos.AppCenter"
IDLE_TIMEOUT_SECONDS = 30
MAX_SEARCH_RESULTS = 10

# Native APT Firefox ships on AnduinOS; avoid suggesting a duplicate Flatpak copy.
_EXCLUDED_APP_IDS: frozenset[str] = frozenset({"org.mozilla.firefox"})
_SAFE_APP_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{1,254}$")
_WORD_SPLIT_RE = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)

SEARCH_PROVIDER_XML = """
<node>
  <interface name="org.gnome.Shell.SearchProvider2">
    <method name="GetInitialResultSet">
      <arg type="as" name="terms" direction="in"/>
      <arg type="as" name="results" direction="out"/>
    </method>
    <method name="GetSubsearchResultSet">
      <arg type="as" name="previous_results" direction="in"/>
      <arg type="as" name="terms" direction="in"/>
      <arg type="as" name="results" direction="out"/>
    </method>
    <method name="GetResultMetas">
      <arg type="as" name="identifiers" direction="in"/>
      <arg type="aa{sv}" name="metas" direction="out"/>
    </method>
    <method name="ActivateResult">
      <arg type="s" name="identifier" direction="in"/>
      <arg type="as" name="terms" direction="in"/>
      <arg type="u" name="timestamp" direction="in"/>
    </method>
    <method name="LaunchSearch">
      <arg type="as" name="terms" direction="in"/>
      <arg type="u" name="timestamp" direction="in"/>
    </method>
  </interface>
</node>
"""

SpawnFn = Callable[[list[str], int], None]
InstalledIdsFn = Callable[[], set[str]]


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def normalize_terms(terms: Sequence[str]) -> str:
    """Join GNOME Shell search terms into a single clean query string."""
    return " ".join(part.strip() for part in terms if isinstance(part, str) and part.strip()).strip()


def is_valid_app_id(identifier: str) -> bool:
    """Accept only safe Flatpak/AppStream reverse-DNS identifiers (blocks CLI option injection)."""
    if not identifier or ".." in identifier or identifier.startswith("-"):
        return False
    return bool(_SAFE_APP_ID_RE.fullmatch(identifier))


def scan_installed_flatpak_ids(flatpak_env: FlatpakEnvironment) -> set[str]:
    """Fast (<1ms) filesystem scan of exported Flatpak desktop entries without spawning `flatpak`."""
    installed: set[str] = set()
    for root in (flatpak_env.system_root, flatpak_env.user_root):
        apps_dir = root / "exports" / "share" / "applications"
        if not apps_dir.is_dir():
            continue
        try:
            with os.scandir(apps_dir) as entries:
                for entry in entries:
                    if entry.name.endswith(".desktop"):
                        installed.add(entry.name[: -len(".desktop")])
        except OSError:
            continue
    return installed


def _rank_match(app: AppEntry, query_lower: str, query_tokens: tuple[str, ...]) -> tuple[int, int, int, int, int, str]:
    """Order store results so exact & whole-word name matches (e.g. `boxes` -> `GNOME Boxes`) rank first."""
    name_l = app.name.lower()
    name_words = {w for w in _WORD_SPLIT_RE.split(name_l) if w}
    id_leaf = app.app_id.rsplit(".", 1)[-1].lower()

    if name_l == query_lower or id_leaf == query_lower:
        tier = 0
    elif name_l.startswith(query_lower) or (query_tokens and all(t in name_words for t in query_tokens)):
        tier = 1
    elif query_lower in name_l or query_lower in id_leaf:
        tier = 2
    else:
        tier = 3

    return (
        tier,
        0 if app.verified else 1,
        0 if app.icon_path else 1,
        -app.monthly_installs,
        len(app.name),
        name_l,
    )


def serialize_app_gicon(app: AppEntry) -> str:
    """Serialize an app's cached AppStream icon as a Gio.Icon string, falling back to App Center's icon."""
    if app.icon_path and pathlib.Path(app.icon_path).is_file():
        icon_str = Gio.FileIcon.new(Gio.File.new_for_path(app.icon_path)).to_string()
        if icon_str:
            return icon_str
    return FALLBACK_ICON


def default_spawn(arguments: list[str], timestamp: int) -> None:
    """Spawn App Center cleanly with X11 startup timestamp propagation.

    Under Wayland, GLib mirrors `DESKTOP_STARTUP_ID=_TIME<n>` into `platform_data["activation-token"]`,
    which is not a compositor-issued `xdg_activation_v1` token and is rejected by Mutter.
    """
    launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.NONE)
    if timestamp and not os.environ.get("WAYLAND_DISPLAY"):
        launcher.setenv("DESKTOP_STARTUP_ID", f"_TIME{timestamp}", True)
    launcher.spawnv(arguments)


def activation_arguments(identifier: str, *, store_exe: str = APP_CENTER_EXECUTABLE) -> list[str] | None:
    """Build the argv to open an app's details drawer from a SearchProvider2 ActivateResult call."""
    clean = (identifier or "").strip()
    if not is_valid_app_id(clean):
        return None
    return [store_exe, f"--details-flatpak={clean}"]


def launch_search_arguments(terms: Sequence[str], *, store_exe: str = APP_CENTER_EXECUTABLE) -> list[str]:
    """Build the argv to open App Center's Spotlight search from a SearchProvider2 LaunchSearch call."""
    query = normalize_terms(terms)
    if not query:
        return [store_exe]
    return [store_exe, f"--search-gui={query}"]


class AppCenterSearchProvider:
    """Zero-GTK `org.gnome.Shell.SearchProvider2` responder backed by local AppStream FTS5."""

    def __init__(
        self,
        quit_callback: Callable[[], None],
        *,
        catalog: AppStreamCatalog | None = None,
        flatpak_env: FlatpakEnvironment | None = None,
        cache_root: pathlib.Path | None = None,
        locale_tag: str | None = None,
        installed_ids_fn: InstalledIdsFn | None = None,
        spawn_fn: SpawnFn | None = None,
        store_exe: str = APP_CENTER_EXECUTABLE,
        idle_timeout_seconds: float = IDLE_TIMEOUT_SECONDS,
        max_results: int = MAX_SEARCH_RESULTS,
    ) -> None:
        self._quit_callback = quit_callback
        self._flatpak = flatpak_env or FlatpakEnvironment()
        if catalog is not None:
            self._catalog = catalog
        else:
            root = pathlib.Path(cache_root) if cache_root is not None else default_cache_root()
            self._catalog = AppStreamCatalog(
                root / "catalog.db",
                locale_tag=locale_tag or detect_locale_tag(),
            )
        self._installed_ids_fn = installed_ids_fn or (lambda: scan_installed_flatpak_ids(self._flatpak))
        self._spawn = spawn_fn or default_spawn
        self._store_exe = store_exe
        self._idle_timeout_ms = max(100, int(round(idle_timeout_seconds * 1000.0)))
        self._max_results = max(1, int(max_results))
        self._catalog_loaded = bool(self._catalog.apps)
        self._registration_id = 0
        self._idle_source = 0

        node = Gio.DBusNodeInfo.new_for_xml(SEARCH_PROVIDER_XML)
        self._interface = node.interfaces[0]
        self._touch()

    def _touch(self) -> None:
        if self._idle_source:
            GLib.source_remove(self._idle_source)
        self._idle_source = GLib.timeout_add(self._idle_timeout_ms, self._idle_timeout)

    def _idle_timeout(self) -> bool:
        self._idle_source = 0
        self._quit_callback()
        return GLib.SOURCE_REMOVE

    def _ensure_catalog_loaded(self) -> None:
        if self._catalog_loaded and self._catalog.apps:
            return
        sources = self._flatpak.find_appstream_sources(include_user=True)
        if sources:
            self._catalog.ensure_loaded(sources)
            self._catalog_loaded = bool(self._catalog.apps)

    def search_result_ids(self, terms: Sequence[str]) -> list[str]:
        """Return up to `max_results` matching uninstalled store app IDs for GNOME Shell."""
        query = normalize_terms(terms)
        if not query:
            return []
        if len(query) < 2 and not _has_cjk(query):
            return []

        self._ensure_catalog_loaded()
        if not self._catalog.apps:
            return []

        installed_ids = self._installed_ids_fn()
        raw_matches = self._catalog.search(query, limit=self._max_results * 4)
        filtered = [
            app
            for app in raw_matches
            if app.app_id not in _EXCLUDED_APP_IDS and app.app_id not in installed_ids
        ]
        if not filtered:
            return []

        ql = query.lower()
        q_tokens = tuple(t for t in _WORD_SPLIT_RE.split(ql) if t)
        filtered.sort(key=lambda app: _rank_match(app, ql, q_tokens))
        return [app.app_id for app in filtered[: self._max_results]]

    def result_metas(self, identifiers: Sequence[str]) -> list[dict[str, GLib.Variant]]:
        """Build `SearchProvider2` metadata dicts (`id`, `name`, `description`, `gicon`)."""
        self._ensure_catalog_loaded()
        metas: list[dict[str, GLib.Variant]] = []
        for identifier in identifiers:
            app = self._catalog.apps.get(identifier)
            if app is None:
                continue
            metas.append(
                {
                    "id": GLib.Variant("s", app.app_id),
                    "name": GLib.Variant("s", app.name),
                    "description": GLib.Variant("s", app.summary or app.developer or app.app_id),
                    "gicon": GLib.Variant("s", serialize_app_gicon(app)),
                }
            )
        return metas

    def activate_result(self, identifier: str, _terms: Sequence[str], timestamp: int) -> None:
        args = activation_arguments(identifier, store_exe=self._store_exe)
        if args is not None:
            self._spawn(args, int(timestamp))

    def launch_search(self, terms: Sequence[str], timestamp: int) -> None:
        args = launch_search_arguments(terms, store_exe=self._store_exe)
        self._spawn(args, int(timestamp))

    def export(self, connection: Gio.DBusConnection) -> None:
        # PyGObject has not exposed register_object_with_closures yet.
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message="Gio.DBusConnection.register_object is deprecated",
                category=DeprecationWarning,
            )
            self._registration_id = connection.register_object(
                OBJECT_PATH,
                self._interface,
                self._handle_method_call,
                None,
                None,
            )

    def unexport(self, connection: Gio.DBusConnection) -> None:
        if self._idle_source:
            GLib.source_remove(self._idle_source)
            self._idle_source = 0
        if self._registration_id:
            connection.unregister_object(self._registration_id)
            self._registration_id = 0

    def _handle_method_call(
        self,
        _connection: Gio.DBusConnection,
        _sender: str,
        _object_path: str,
        _interface_name: str,
        method_name: str,
        parameters: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        self._touch()
        try:
            if method_name == "GetInitialResultSet":
                (terms,) = parameters.unpack()
                invocation.return_value(GLib.Variant("(as)", (self.search_result_ids(terms),)))
                return

            if method_name == "GetSubsearchResultSet":
                _previous_results, terms = parameters.unpack()
                # Always re-query FTS5 cleanly so cancelled cold-start queries or
                # short-prefix initial calls (e.g. "b" -> []) never trap "boxes" in [].
                invocation.return_value(GLib.Variant("(as)", (self.search_result_ids(terms),)))
                return

            if method_name == "GetResultMetas":
                (identifiers,) = parameters.unpack()
                invocation.return_value(GLib.Variant("(aa{sv})", (self.result_metas(identifiers),)))
                return

            if method_name == "ActivateResult":
                identifier, terms, timestamp = parameters.unpack()
                self.activate_result(identifier, terms, timestamp)
                invocation.return_value(None)
                return

            if method_name == "LaunchSearch":
                terms, timestamp = parameters.unpack()
                self.launch_search(terms, timestamp)
                invocation.return_value(None)
                return

            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.UnknownMethod",
                f"Unknown search provider method: {method_name}",
            )
        except (GLib.Error, OSError, ValueError, sqlite3.Error) as error:
            invocation.return_dbus_error(
                f"{BUS_NAME}.Error",
                str(error),
            )


def run_search_provider(
    *,
    catalog: AppStreamCatalog | None = None,
    flatpak_env: FlatpakEnvironment | None = None,
    cache_root: pathlib.Path | None = None,
    locale_tag: str | None = None,
    installed_ids_fn: InstalledIdsFn | None = None,
    spawn_fn: SpawnFn | None = None,
    store_exe: str = APP_CENTER_EXECUTABLE,
    idle_timeout_seconds: float = IDLE_TIMEOUT_SECONDS,
) -> int:
    """Own `com.anduinos.AppCenter.SearchProvider` on the session bus and exit cleanly when idle."""
    loop = GLib.MainLoop()
    provider = AppCenterSearchProvider(
        loop.quit,
        catalog=catalog,
        flatpak_env=flatpak_env,
        cache_root=cache_root,
        locale_tag=locale_tag,
        installed_ids_fn=installed_ids_fn,
        spawn_fn=spawn_fn,
        store_exe=store_exe,
        idle_timeout_seconds=idle_timeout_seconds,
    )
    active_conn: list[Gio.DBusConnection] = []

    def bus_acquired(connection: Gio.DBusConnection, _name: str) -> None:
        active_conn.append(connection)
        provider.export(connection)

    def name_lost(_connection: Gio.DBusConnection | None, _name: str) -> None:
        loop.quit()

    owner_id = Gio.bus_own_name(
        Gio.BusType.SESSION,
        BUS_NAME,
        Gio.BusNameOwnerFlags.NONE,
        bus_acquired,
        None,
        name_lost,
    )
    try:
        loop.run()
    finally:
        if active_conn:
            provider.unexport(active_conn[0])
        Gio.bus_unown_name(owner_id)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="search-provider",
        description="On-demand GNOME Shell SearchProvider2 service for AnduinOS App Center.",
    )
    parser.add_argument(
        "--idle-exit-seconds",
        type=float,
        default=float(IDLE_TIMEOUT_SECONDS),
        help="Auto-exit after this many idle seconds (default: 30).",
    )
    args, _extra = parser.parse_known_args(argv)
    return run_search_provider(idle_timeout_seconds=args.idle_exit_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
