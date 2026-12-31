"""On-demand zero-GTK D-Bus bridge (`org.gnome.Software`) & 5ms APT/Flatpak preflight router.

Designed for 0 resident background processes:
  - D-Bus activates `/usr/bin/anduinos-app-center --dbus-bridge` on demand when GNOME Shell,
    ArcMenu, or Dash-to-Panel invokes `org.gnome.Software` -> `org.gtk.Actions.Activate('details', ...)`.
  - Pure Python + Gio/GLib (ZERO GTK4/Adwaita import, ~15ms cold startup).
  - Classifies `<desktop_id>` in < 1ms via XDG application directories (`X-Flatpak=` / Flatpak
    exports vs system `/usr/share/applications/`):
      * Flatpak -> launches/forwards `/usr/bin/anduinos-app-center --details-flatpak <app_id>`.
      * APT     -> launches `anduinos-apt-apps-manager --desktop-id <desktop_id>` directly
                   (0 App Center window drawn, 0 flash); falls back to a crisp notice in
                   App Center if `anduinos-apt-apps-manager` is not installed.
  - Exits cleanly after a short idle grace window (`1200ms`) so `ps` shows 0 resident processes.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import os
import pathlib
import re
import shutil
import subprocess
import sys
from typing import Any

from .i18n import detect_locale_tag, locale_preference_chain

SpawnFn = Callable[[list[str]], Any]
WhichFn = Callable[[str], str | None]

_BUS_NAME = "org.gnome.Software"
_OBJ_PATH = "/org/gnome/Software"
_REVERSE_DNS_RE = re.compile(r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){2,}$")

_INTROSPECTION_XML = """
<node>
  <interface name="org.gtk.Actions">
    <method name="List">
      <arg type="as" name="list" direction="out"/>
    </method>
    <method name="Describe">
      <arg type="s" name="action_name" direction="in"/>
      <arg type="(bgav)" name="description" direction="out"/>
    </method>
    <method name="DescribeAll">
      <arg type="a{s(bgav)}" name="descriptions" direction="out"/>
    </method>
    <method name="Activate">
      <arg type="s" name="action_name" direction="in"/>
      <arg type="av" name="parameter" direction="in"/>
      <arg type="a{sv}" name="platform_data" direction="in"/>
    </method>
    <method name="SetState">
      <arg type="s" name="action_name" direction="in"/>
      <arg type="v" name="value" direction="in"/>
      <arg type="a{sv}" name="platform_data" direction="in"/>
    </method>
    <signal name="Changed">
      <arg type="as" name="removals"/>
      <arg type="a{sb}" name="enable_changes"/>
      <arg type="a{sv}" name="state_changes"/>
      <arg type="a{s(bgav)}" name="additions"/>
    </signal>
  </interface>
  <interface name="org.freedesktop.Application">
    <method name="Activate">
      <arg type="a{sv}" name="platform_data" direction="in"/>
    </method>
    <method name="Open">
      <arg type="as" name="uris" direction="in"/>
      <arg type="s" name="hint" direction="in"/>
      <arg type="a{sv}" name="platform_data" direction="in"/>
    </method>
    <method name="ActivateAction">
      <arg type="s" name="action_name" direction="in"/>
      <arg type="av" name="parameter" direction="in"/>
      <arg type="a{sv}" name="platform_data" direction="in"/>
    </method>
  </interface>
</node>
"""

_ACTION_SIGNATURES: dict[str, str] = {
    "details": "(ss)",
    "details-pkg": "(ss)",
    "details-url": "(s)",
    "install": "(ss)",
    "launch": "s",
    "search": "s",
    "set-mode": "s",
    "filename": "(s)",
}


@dataclass(frozen=True)
class DesktopTarget:
    """Result of 5ms preflight classification for an incoming desktop/app identifier."""

    kind: str  # "flatpak", "apt", "deb", "file_or_uri", "unknown"
    desktop_id: str = ""
    app_id: str = ""
    display_name: str = ""
    desktop_path: str = ""


@dataclass(frozen=True)
class DispatchResult:
    """Recorded routing decision from `dispatch_details_target` or bridge actions."""

    route: str  # "store_flatpak", "apt_apps_manager", "deb_installer", "store_system_notice", "store_page", "store_search", "store_open", "noop"
    command: tuple[str, ...] = ()
    target: DesktopTarget | None = None


def default_application_dirs() -> list[pathlib.Path]:
    """Return ordered XDG application directories (Flatpak exports first, then system/user)."""
    home = pathlib.Path.home()
    xdg_data_home = pathlib.Path(os.environ.get("XDG_DATA_HOME") or (home / ".local" / "share"))
    candidates: list[pathlib.Path] = [
        home / ".local" / "share" / "flatpak" / "exports" / "share" / "applications",
        pathlib.Path("/var/lib/flatpak/exports/share/applications"),
        xdg_data_home / "applications",
        pathlib.Path("/usr/local/share/applications"),
        pathlib.Path("/usr/share/applications"),
    ]
    for raw in (os.environ.get("XDG_DATA_DIRS") or "").split(":"):
        raw = raw.strip()
        if raw:
            candidates.append(pathlib.Path(raw) / "applications")

    seen: set[str] = set()
    ordered: list[pathlib.Path] = []
    for p in candidates:
        key = str(p)
        if key not in seen:
            seen.add(key)
            ordered.append(p)
    return ordered


def _parse_desktop_entry_fast(path: pathlib.Path, locale_chain: Sequence[str]) -> tuple[str, str, str]:
    """Read `(x_flatpak, exec_line, localized_name)` from `[Desktop Entry]` in < 0.3ms."""
    x_flatpak = ""
    exec_line = ""
    names: dict[str, str] = {}
    in_entry = False
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("["):
                    if in_entry:
                        break
                    in_entry = line == "[Desktop Entry]"
                    continue
                if not in_entry or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip()
                if key == "X-Flatpak":
                    x_flatpak = val
                elif key == "Exec":
                    exec_line = val
                elif key == "Name":
                    names[""] = val
                elif key.startswith("Name[") and key.endswith("]"):
                    lang = key[5:-1].strip().lower()
                    names[lang] = val
    except OSError:
        return "", "", ""

    best_name = ""
    for tag in locale_chain:
        if tag in names:
            best_name = names[tag]
            break
        alt = tag.replace("-", "_")
        if alt in names:
            best_name = names[alt]
            break
    if not best_name:
        best_name = names.get("", "")
    return x_flatpak, exec_line, best_name


def _is_flatpak_export_path(path: pathlib.Path) -> bool:
    norm = str(path).replace("\\", "/")
    return "/flatpak/exports/share/applications/" in norm


def _is_flatpak_exec(exec_line: str) -> bool:
    low = (exec_line or "").strip().lower()
    return (
        low.startswith("flatpak run ")
        or low.startswith("/usr/bin/flatpak run ")
        or " flatpak run " in low
    )


def classify_desktop_target(
    raw_target: str,
    *,
    app_dirs: Sequence[pathlib.Path] | None = None,
    locale_tag: str | None = None,
) -> DesktopTarget:
    """Classify an incoming `--details` / GNOME Shell `Activate('details', ...)` target in < 1ms."""
    text = (raw_target or "").strip()
    if not text:
        return DesktopTarget(kind="unknown")

    low = text.lower()
    if low.endswith(".deb"):
        return DesktopTarget(kind="deb", app_id=text, display_name=pathlib.Path(text).name)
    if (
        low.startswith(("appstream:", "flatpak+https://", "flatpak+http://", "file://"))
        or low.endswith((".flatpakref", ".flatpak"))
    ):
        return DesktopTarget(kind="file_or_uri", app_id=text)

    # Normalize desktop filename vs stem
    if text.endswith(".desktop"):
        desktop_id = pathlib.Path(text).name
        stem = desktop_id[:-8]
    else:
        stem = pathlib.Path(text).name
        desktop_id = f"{stem}.desktop"

    dirs = list(default_application_dirs()) if app_dirs is None else [pathlib.Path(d) for d in app_dirs]
    chain = locale_preference_chain(locale_tag or detect_locale_tag())

    # 1. Inspect matching `.desktop` files across XDG dirs (Flatpak exports checked first!)
    for d in dirs:
        candidate = d / desktop_id
        if not candidate.is_file():
            continue
        x_flatpak, exec_line, display_name = _parse_desktop_entry_fast(candidate, chain)
        if _is_flatpak_export_path(candidate) or x_flatpak or _is_flatpak_exec(exec_line):
            app_id = x_flatpak or stem
            return DesktopTarget(
                kind="flatpak",
                desktop_id=desktop_id,
                app_id=app_id,
                display_name=display_name or app_id,
                desktop_path=str(candidate),
            )
        return DesktopTarget(
            kind="apt",
            desktop_id=desktop_id,
            app_id=stem,
            display_name=display_name or stem,
            desktop_path=str(candidate),
        )

    # 2. Not installed on disk: treat reverse-DNS IDs (e.g. org.kde.krita from Control Panel/CLI) as Flatpak lookup
    if _REVERSE_DNS_RE.match(stem):
        return DesktopTarget(kind="flatpak", desktop_id=desktop_id, app_id=stem, display_name=stem)

    return DesktopTarget(kind="unknown", desktop_id=desktop_id, app_id=stem, display_name=stem)


def _build_child_env(platform_data: dict[str, Any] | None) -> dict[str, str] | None:
    """Propagate Wayland `XDG_ACTIVATION_TOKEN` / `DESKTOP_STARTUP_ID` from D-Bus `platform_data`."""
    if not platform_data:
        return None
    extra: dict[str, str] = {}
    token = platform_data.get("activation-token")
    if isinstance(token, str) and token.strip():
        extra["XDG_ACTIVATION_TOKEN"] = token.strip()
    startup_id = platform_data.get("desktop-startup-id")
    if isinstance(startup_id, str) and startup_id.strip():
        extra["DESKTOP_STARTUP_ID"] = startup_id.strip()
    if not extra:
        return None
    env = dict(os.environ)
    env.update(extra)
    return env


def _default_spawn_detached(
    cmd: list[str],
    *,
    platform_data: dict[str, Any] | None = None,
) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        cmd,
        env=_build_child_env(platform_data),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def _store_executable() -> str:
    installed = "/usr/bin/anduinos-app-center"
    if os.path.isfile(installed) and os.access(installed, os.X_OK):
        return installed
    argv0 = os.path.abspath(sys.argv[0]) if sys.argv else ""
    if argv0 and os.path.isfile(argv0) and os.access(argv0, os.X_OK):
        return argv0
    return "anduinos-app-center"


def dispatch_details_target(
    raw_target: str,
    *,
    app_dirs: Sequence[pathlib.Path] | None = None,
    which_fn: WhichFn | None = None,
    spawn_fn: SpawnFn | None = None,
    store_exe: str | None = None,
    locale_tag: str | None = None,
    spawn_store_fallback: bool = True,
) -> DispatchResult:
    """Route a details target: Flatpak -> App Center drawer; APT -> 5ms `apt-apps-manager` handoff."""
    target = classify_desktop_target(raw_target, app_dirs=app_dirs, locale_tag=locale_tag)
    if target.kind == "unknown" and not target.app_id:
        return DispatchResult(route="noop", target=target)

    which = which_fn or shutil.which
    spawn = spawn_fn or _default_spawn_detached
    store_bin = store_exe or _store_executable()

    if target.kind == "deb":
        deb_mgr = which("anduinos-deb-installer")
        if deb_mgr:
            cmd = [deb_mgr, "--", target.app_id]
            spawn(cmd)
            return DispatchResult(route="deb_installer", command=tuple(cmd), target=target)
        label = target.display_name or target.app_id
        cmd = [store_bin, "--system-app-notice", label]
        if spawn_store_fallback:
            spawn(cmd)
        return DispatchResult(route="store_system_notice", command=tuple(cmd), target=target)

    if target.kind == "apt":
        apt_mgr = which("anduinos-apt-apps-manager")
        if apt_mgr:
            if target.desktop_id.startswith("-"):
                cmd = [apt_mgr, f"--desktop-id={target.desktop_id}"]
            else:
                cmd = [apt_mgr, "--desktop-id", target.desktop_id]
            spawn(cmd)
            return DispatchResult(route="apt_apps_manager", command=tuple(cmd), target=target)
        # Companion not yet installed: open App Center with a clear, honest system-app notice
        label = target.display_name or target.desktop_id
        cmd = [store_bin, "--system-app-notice", label]
        if spawn_store_fallback:
            spawn(cmd)
        return DispatchResult(route="store_system_notice", command=tuple(cmd), target=target)

    # Flatpak app, file/URI, or uninstalled catalog ID -> App Center detail drawer / handler
    arg = target.app_id or raw_target.strip()
    if target.kind == "file_or_uri":
        cmd = [store_bin, arg]
    else:
        cmd = [store_bin, "--details-flatpak", arg]
    if spawn_store_fallback:
        spawn(cmd)
    return DispatchResult(route="store_flatpak", command=tuple(cmd), target=target)


def extract_action_string(parameter: Any) -> str:
    """Unpack the primary string argument from GNOME Shell `Activate` GVariant parameters.

    Handles `[('org.videolan.VLC.desktop', '')]` (`(ss)`), `['org.videolan.VLC.desktop']` (`s`),
    `[('pkg', '', '')]` (`(sss)`), and nested GLib.Variant boxes gracefully.
    """
    if parameter is None:
        return ""
    # Unwrap GLib.Variant cleanly without requiring GLib import in pure unit tests
    if hasattr(parameter, "unpack"):
        parameter = parameter.unpack()
    if isinstance(parameter, str):
        return parameter.strip()
    if isinstance(parameter, (list, tuple)):
        for item in parameter:
            val = extract_action_string(item)
            if val:
                return val
    return ""


def _map_gnome_software_mode(raw_mode: str, *, which_fn: WhichFn | None = None) -> str:
    m = (raw_mode or "").strip().lower()
    if m in ("installed", "manage"):
        return "installed"
    if m == "updates":
        which = which_fn or shutil.which
        return "updates" if which("anduinos-system-updater") else "installed"
    if m in ("system-apps", "system_apps"):
        which = which_fn or shutil.which
        return "system_apps" if which("anduinos-apt-apps-manager") else "discover"
    return "discover"


class OrgGnomeSoftwareBridge:
    """Zero-GTK on-demand D-Bus responder for `org.gnome.Software` (`/org/gnome/Software`)."""

    def __init__(
        self,
        *,
        idle_exit_ms: int = 1200,
        app_dirs: Sequence[pathlib.Path] | None = None,
        which_fn: WhichFn | None = None,
        spawn_fn: SpawnFn | None = None,
        store_exe: str | None = None,
    ) -> None:
        self.idle_exit_ms = max(100, int(idle_exit_ms))
        self._app_dirs = app_dirs
        self._which = which_fn or shutil.which
        self._spawn = spawn_fn or _default_spawn_detached
        self._store_exe = store_exe or _store_executable()

        self._loop: Any = None
        self._idle_source_id: int = 0
        self._reg_ids: list[int] = []
        self._owner_id: int = 0
        self.dispatched: list[DispatchResult] = []

    def handle_action(
        self,
        action_name: str,
        parameter: Any,
        *,
        platform_data: dict[str, Any] | None = None,
    ) -> DispatchResult:
        """Pure routing handler for `org.gtk.Actions.Activate` and `Application.ActivateAction`."""
        name = (action_name or "").strip().lower()
        arg = extract_action_string(parameter)
        spawn_cb: SpawnFn = (
            (lambda cmd: _default_spawn_detached(cmd, platform_data=platform_data))
            if self._spawn is _default_spawn_detached
            else self._spawn
        )

        if name in ("details", "details-pkg", "details-url", "install", "filename") and arg:
            res = dispatch_details_target(
                arg,
                app_dirs=self._app_dirs,
                which_fn=self._which,
                spawn_fn=spawn_cb,
                store_exe=self._store_exe,
            )
        elif name == "set-mode":
            page = _map_gnome_software_mode(arg, which_fn=self._which)
            cmd = [self._store_exe, "--page", page]
            spawn_cb(cmd)
            res = DispatchResult(route="store_page", command=tuple(cmd))
        elif name == "search" and arg:
            cmd = [self._store_exe, "--search-gui", arg]
            spawn_cb(cmd)
            res = DispatchResult(route="store_search", command=tuple(cmd))
        else:
            cmd = [self._store_exe]
            spawn_cb(cmd)
            res = DispatchResult(route="store_open", command=tuple(cmd))

        self.dispatched.append(res)
        return res

    def handle_open(
        self,
        uris: Sequence[str],
        *,
        platform_data: dict[str, Any] | None = None,
    ) -> DispatchResult:
        clean = [u.strip() for u in uris if u and u.strip()]
        spawn_cb: SpawnFn = (
            (lambda cmd: _default_spawn_detached(cmd, platform_data=platform_data))
            if self._spawn is _default_spawn_detached
            else self._spawn
        )
        if clean:
            res = dispatch_details_target(
                clean[0],
                app_dirs=self._app_dirs,
                which_fn=self._which,
                spawn_fn=spawn_cb,
                store_exe=self._store_exe,
            )
        else:
            cmd = [self._store_exe]
            spawn_cb(cmd)
            res = DispatchResult(route="store_open", command=tuple(cmd))
        self.dispatched.append(res)
        return res

    def run(self) -> int:
        """Own `org.gnome.Software` on session D-Bus, handle calls, and auto-exit when idle."""
        import gi

        gi.require_version("Gio", "2.0")
        gi.require_version("GLib", "2.0")
        from gi.repository import Gio, GLib

        node_info = Gio.DBusNodeInfo.new_for_xml(_INTROSPECTION_XML)
        self._loop = GLib.MainLoop()

        def _arm_idle_exit() -> None:
            if self._idle_source_id:
                GLib.source_remove(self._idle_source_id)
                self._idle_source_id = 0
            self._idle_source_id = GLib.timeout_add(self.idle_exit_ms, _on_idle_quit)

        def _on_idle_quit() -> bool:
            self._idle_source_id = 0
            if self._loop is not None and self._loop.is_running():
                self._loop.quit()
            return False

        def _on_method_call(
            _conn: Gio.DBusConnection,
            _sender: str,
            _obj_path: str,
            interface_name: str,
            method_name: str,
            parameters: GLib.Variant,
            invocation: Gio.DBusMethodInvocation,
        ) -> None:
            _arm_idle_exit()
            try:
                if interface_name == "org.gtk.Actions":
                    if method_name == "List":
                        invocation.return_value(GLib.Variant("(as)", (sorted(_ACTION_SIGNATURES),)))
                        return
                    if method_name == "Describe":
                        act = parameters.unpack()[0]
                        sig = _ACTION_SIGNATURES.get(act, "")
                        invocation.return_value(GLib.Variant("((bgav))", ((act in _ACTION_SIGNATURES, sig, []),)))
                        return
                    if method_name == "DescribeAll":
                        desc = {k: (True, v, []) for k, v in _ACTION_SIGNATURES.items()}
                        invocation.return_value(GLib.Variant("(a{s(bgav)})", (desc,)))
                        return
                    if method_name == "Activate":
                        act_name, params_list, platform_data = parameters.unpack()
                        self.handle_action(act_name, params_list, platform_data=platform_data)
                        invocation.return_value(None)
                        return
                    if method_name == "SetState":
                        invocation.return_value(None)
                        return
                elif interface_name == "org.freedesktop.Application":
                    if method_name == "Activate":
                        (platform_data,) = parameters.unpack()
                        self.handle_action("activate", [], platform_data=platform_data)
                        invocation.return_value(None)
                        return
                    if method_name == "Open":
                        uris, _hint, platform_data = parameters.unpack()
                        self.handle_open(uris, platform_data=platform_data)
                        invocation.return_value(None)
                        return
                    if method_name == "ActivateAction":
                        act_name, params_list, platform_data = parameters.unpack()
                        self.handle_action(act_name, params_list, platform_data=platform_data)
                        invocation.return_value(None)
                        return
                invocation.return_dbus_error(
                    "org.freedesktop.DBus.Error.UnknownMethod",
                    f"Unknown method {interface_name}.{method_name}",
                )
            except Exception as exc:
                invocation.return_dbus_error("org.freedesktop.DBus.Error.Failed", str(exc))

        def _on_bus_acquired(conn: Gio.DBusConnection, _name: str) -> None:
            for iface in node_info.interfaces:
                reg_id = conn.register_object(_OBJ_PATH, iface, _on_method_call, None, None)
                if reg_id:
                    self._reg_ids.append(reg_id)
            _arm_idle_exit()

        def _on_name_lost(_conn: Gio.DBusConnection | None, _name: str) -> None:
            if self._loop is not None and self._loop.is_running():
                self._loop.quit()

        self._owner_id = Gio.bus_own_name(
            Gio.BusType.SESSION,
            _BUS_NAME,
            Gio.BusNameOwnerFlags.NONE,
            _on_bus_acquired,
            None,
            _on_name_lost,
        )
        try:
            self._loop.run()
        finally:
            if self._idle_source_id:
                GLib.source_remove(self._idle_source_id)
                self._idle_source_id = 0
            if self._owner_id:
                Gio.bus_unown_name(self._owner_id)
                self._owner_id = 0
        return 0


def run_dbus_bridge(*, idle_exit_ms: int = 1200) -> int:
    """Entry point for `/usr/bin/anduinos-app-center --dbus-bridge`."""
    return OrgGnomeSoftwareBridge(idle_exit_ms=idle_exit_ms).run()
