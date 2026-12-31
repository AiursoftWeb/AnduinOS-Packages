"""Unified thread-safe StoreEngine facade coordinating Catalog, Flatpak, Flathub API, and Probes."""

from __future__ import annotations

from collections.abc import Callable
import os
import pathlib

from .catalog import AppStreamCatalog
from .flathub_api import FlathubApiClient
from .flatpak_env import FlatpakEnvironment
from .i18n import _, detect_locale_tag, is_zh_locale
from .integrations import (
    CompanionAvailability,
    SystemUpgradeClient,
    launch_system_apps_manager,
    probe_companions,
    query_exe_runner,
    query_system_apps,
    query_system_updates,
    request_system_reboot,
    set_unattended_updates,
    withdraw_system_update_notification,
)
from .models import (
    AppEntry,
    AppLiveDetail,
    ExerunnerMatch,
    FlatpakRemote,
    InstalledFlatpak,
    LiveDiscoverFeeds,
    PermissionBadge,
    SystemAppItem,
    SystemUpdateSnapshot,
)


def default_cache_root() -> pathlib.Path:
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = pathlib.Path(xdg) if xdg else (pathlib.Path.home() / ".cache")
    return base / "anduinos-app-center"


class StoreEngine:
    """Pure-data backend facade for AnduinOS App Center (zero GTK dependency)."""

    def __init__(
        self,
        *,
        cache_root: pathlib.Path | None = None,
        locale_tag: str | None = None,
        flatpak_env: FlatpakEnvironment | None = None,
        api_client: FlathubApiClient | None = None,
        which_fn: Callable[[str], str | None] | None = None,
        exe_runner_exec: Callable | None = None,
        system_apps_exec: Callable | None = None,
        system_apps_spawn: Callable | None = None,
        system_updater_exec: Callable | None = None,
        system_upgrade_command_override: Callable[[str], list[str]] | None = None,
    ) -> None:
        self.cache_root = pathlib.Path(cache_root) if cache_root is not None else default_cache_root()
        self.cache_root.mkdir(parents=True, exist_ok=True)

        self.locale_tag = locale_tag or detect_locale_tag()
        self.want_zh = is_zh_locale(self.locale_tag)

        self.flatpak = flatpak_env or FlatpakEnvironment()
        self.catalog = AppStreamCatalog(self.cache_root / "catalog.db", locale_tag=self.locale_tag)
        self.api = api_client or FlathubApiClient(
            api_cache_dir=self.cache_root / "flathub_api_v2",
            shot_cache_dir=self.cache_root / "screenshots",
        )
        self._which = which_fn
        self._exe_runner_exec = exe_runner_exec
        self._system_apps_exec = system_apps_exec
        self._system_apps_spawn = system_apps_spawn
        self._system_updater_exec = system_updater_exec
        self._system_upgrade_cmd_override = system_upgrade_command_override

        self.remotes: list[FlatpakRemote] = []
        self.installed_map: dict[str, InstalledFlatpak] = {}
        self.available_updates: set[str] = set()
        self.feeds = LiveDiscoverFeeds()
        self.category_live_order: dict[str, list[str]] = {}
        self.chart_ids: dict[str, list[str]] = {}
        self.chart_loaded_pages: dict[str, int] = {}
        self.chart_total_pages: dict[str, int] = {}
        self._exe_search_cache: dict[str, list[ExerunnerMatch]] = {}
        self._installed_perms_cache: dict[str, list[PermissionBadge]] = {}

    @property
    def apps(self) -> dict[str, AppEntry]:
        return self.catalog.apps

    def close(self) -> None:
        self.api.close()

    def probe_companions(self) -> CompanionAvailability:
        return probe_companions(which=self._which)

    def fetch_system_apps(self) -> tuple[list[SystemAppItem], bool]:
        """Fetch installed APT desktop apps via `anduinos-apt-apps-manager --list-json`."""
        return query_system_apps(which=self._which, runner=self._system_apps_exec)

    def open_system_apps_manager(self, *, desktop_id: str | None = None) -> tuple[bool, str]:
        """Launch `anduinos-apt-apps-manager` (browse mode or focused on one desktop ID)."""
        return launch_system_apps_manager(
            desktop_id=desktop_id,
            which=self._which,
            spawn=self._system_apps_spawn,
        )

    def fetch_system_updates(self) -> tuple[SystemUpdateSnapshot | None, bool]:
        """Fetch read-only APT update status via `anduinos-system-updater --status-json`."""
        return query_system_updates(which=self._which, runner=self._system_updater_exec)

    def toggle_unattended_updates(self, enabled: bool) -> tuple[bool, bool | None, bool, str]:
        """Toggle automatic security updates via Polkit `anduinos-system-updater --set-unattended`."""
        return set_unattended_updates(enabled, which=self._which, runner=self._system_updater_exec)

    def trigger_system_reboot(self) -> tuple[bool, str]:
        """Request a clean system restart via `anduinos-system-updater --reboot --json`."""
        return request_system_reboot(which=self._which, runner=self._system_updater_exec)

    def create_system_upgrade_client(self) -> SystemUpgradeClient:
        """Create a streaming JSONL client for `--upgrade` / `--admin-refresh`."""
        return SystemUpgradeClient(
            which=self._which,
            command_override=self._system_upgrade_cmd_override,
        )

    def withdraw_update_notification(self) -> bool:
        """Withdraw any stale persistent GNOME notification for pending updates."""
        return withdraw_system_update_notification()

    def ensure_catalog(self) -> int:
        """Enumerate remotes, load/rebuild local AppStream FTS5 catalog, and sync installed state."""
        self.remotes = self.flatpak.list_remotes(include_user=True, include_disabled=False)
        sources = self.flatpak.find_appstream_sources(include_user=True)
        count = self.catalog.ensure_loaded(sources)
        self.refresh_installed()
        return count

    def sync_appstream_and_reload(self, *, timeout: float = 120.0) -> tuple[int, bool, str]:
        """Run `flatpak update --appstream` for configured remotes and rebuild the local catalog."""
        ok, err = self.flatpak.sync_appstream(timeout=timeout)
        count = self.ensure_catalog()
        return count, ok, err

    def refresh_installed(self) -> dict[str, InstalledFlatpak]:
        """Refresh installed Flatpak applications across system + user scopes."""
        found = self.flatpak.list_installed_apps()
        self.installed_map = found
        self._installed_perms_cache.clear()
        for aid, app in self.apps.items():
            inst = found.get(aid)
            if inst is not None:
                app.installed = True
                app.install_scope = inst.scope
                app.installed_version = inst.version
                app.installed_size = inst.size
                app.update_available = aid in self.available_updates
            else:
                app.installed = False
                app.install_scope = ""
                app.installed_version = ""
                app.installed_size = ""
                app.update_available = False
        return found

    def refresh_updates_with_status(self) -> tuple[set[str], bool]:
        """Query pending Flatpak updates and report whether Flathub was reachable."""
        updates, ok = self.flatpak.check_available_updates()
        if ok:
            self.available_updates = updates
            for aid, app in self.apps.items():
                app.update_available = app.installed and (aid in updates)
        return self.available_updates, ok

    def refresh_updates(self) -> set[str]:
        """Query pending Flatpak updates (manual on-demand, zero background daemon)."""
        updates, _ok = self.refresh_updates_with_status()
        return updates

    def get_installed_apps(self) -> list[AppEntry]:
        out: list[AppEntry] = []
        for aid, inst in self.installed_map.items():
            app = self.apps.get(aid)
            if app is not None:
                out.append(app)
            else:
                out.append(
                    AppEntry(
                        app_id=aid,
                        name=aid.split(".")[-1],
                        summary=_("Installed Flatpak (%s)") % inst.scope,
                        description="",
                        developer="",
                        license="",
                        homepage="",
                        version=inst.version,
                        release_date="",
                        verified=False,
                        verified_by="",
                        remote_name=inst.origin,
                        installed=True,
                        install_scope=inst.scope,
                        installed_version=inst.version,
                        installed_size=inst.size,
                        update_available=aid in self.available_updates,
                    )
                )
        out.sort(key=lambda a: (not a.update_available, a.name.lower()))
        return out

    def get_by_ids(self, app_ids: list[str] | tuple[str, ...]) -> list[AppEntry]:
        return self.catalog.get_by_ids(app_ids)

    def get_category_apps(self, cat_key: str, *, limit: int = 36) -> list[AppEntry]:
        return self.catalog.get_category_apps(
            cat_key,
            live_order=self.category_live_order.get(cat_key),
            limit=limit,
        )

    def search_apps(
        self,
        query: str,
        *,
        limit: int = 48,
        include_windows_alternatives: bool = True,
    ) -> tuple[list[ExerunnerMatch], list[AppEntry]]:
        """Search local FTS5 catalog and (when `anduinos-exe-runner` is installed) Windows aliases."""
        q = (query or "").strip()
        if not q:
            return [], []

        exe_matches: list[ExerunnerMatch] = []
        if include_windows_alternatives:
            cache_key = q.lower()
            cached_exe = self._exe_search_cache.get(cache_key)
            if cached_exe is None:
                raw_matches = query_exe_runner(
                    q,
                    limit=5,
                    alternatives_only=True,
                    which=self._which,
                    runner=self._exe_runner_exec,
                )
                if len(self._exe_search_cache) >= 128:
                    self._exe_search_cache.clear()
                self._exe_search_cache[cache_key] = raw_matches
                cached_exe = raw_matches
            # Intersect with local catalog (prevents recommending apps unavailable on local mirror)
            exe_matches = [m for m in cached_exe if m.app_id in self.apps]

        results = self.catalog.search(q, limit=limit)
        return exe_matches, results

    def fetch_live_discover_sync(self) -> LiveDiscoverFeeds:
        self.feeds = self.api.fetch_discover_feeds(self.apps)
        return self.feeds

    def fetch_live_discover_async(self, on_ready: Callable[[LiveDiscoverFeeds], None]) -> None:
        def _done(feeds: LiveDiscoverFeeds) -> None:
            self.feeds = feeds
            on_ready(feeds)

        self.api.fetch_discover_feeds_async(self.apps, _done)

    def fetch_category_live_async(self, cat_key: str, on_ready: Callable[[str, list[AppEntry]], None]) -> None:
        def _done(key: str, ids: list[str]) -> None:
            if ids:
                self.category_live_order[key] = ids
                on_ready(key, self.get_by_ids(ids)[:36])

        self.api.fetch_category_order_async(cat_key, self.apps, _done)

    def fetch_chart_page_async(
        self,
        chart_key: str,
        page: int,
        on_ready: Callable[[str, int, bool], None],
        *,
        per_page: int = 50,
    ) -> None:
        """Fetch page `page` of a Flathub Top Chart and append unique app_ids in rank order."""
        def _done(key: str, page_num: int, ids: list[str], total_pages: int, ok: bool) -> None:
            if ok:
                existing = self.chart_ids.get(key, []) if page_num > 1 else []
                seen = set(existing)
                merged = list(existing)
                for aid in ids:
                    if aid not in seen:
                        seen.add(aid)
                        merged.append(aid)
                self.chart_ids[key] = merged
                self.chart_loaded_pages[key] = max(self.chart_loaded_pages.get(key, 0), page_num)
                self.chart_total_pages[key] = max(total_pages, page_num)
            on_ready(key, page_num, ok)

        self.api.fetch_chart_page_async(chart_key, page, self.apps, _done, per_page=per_page)

    def get_chart_apps(self, chart_key: str) -> list[AppEntry]:
        """Return loaded ranked apps for `chart_key` (falling back to Discover feeds / curated offline)."""
        ids = self.chart_ids.get(chart_key)
        if ids:
            return self.get_by_ids(ids)
        feed_fallback = {
            "popular": self.feeds.popular_ids,
            "trending": self.feeds.trending_ids,
            "favorites": self.feeds.favorites_ids,
            "recently-added": self.feeds.recently_added_ids,
            "recently-updated": self.feeds.recently_updated_ids,
        }.get(chart_key)
        if feed_fallback:
            return [a for a in self.get_by_ids(feed_fallback) if a.app_id != "org.mozilla.firefox"]
        return []

    def fetch_app_detail_async(self, app: AppEntry, on_ready: Callable[[AppLiveDetail], None]) -> None:
        self.api.fetch_app_detail_async(app, self.apps, on_ready)

    def get_permission_badges(
        self,
        app: AppEntry,
        *,
        live: AppLiveDetail | None = None,
    ) -> list[PermissionBadge]:
        """Prefer Flathub Verified Manifest permissions; fall back to local `flatpak info` or sandbox summary."""
        if live is not None and live.real_permissions:
            return live.real_permissions
        cached = self.api.get_cached_detail(app.app_id)
        if cached and cached.real_permissions:
            return cached.real_permissions
        if app.installed:
            local_badges = self._installed_perms_cache.get(app.app_id)
            if local_badges is None:
                local_badges = self.flatpak.get_installed_permissions(app.app_id)
                self._installed_perms_cache[app.app_id] = local_badges
            if local_badges:
                return local_badges
        publisher = app.verified_by or app.developer or app.remote_name
        return [
            PermissionBadge(
                "standard",
                _("Permissions unavailable"),
                _("Connect online or install to inspect manifest permissions"),
                "dialog-information-symbolic",
            ),
            PermissionBadge(
                "safe" if app.verified else "standard",
                _("Verified publisher") if app.verified else _("Community packaged"),
                _("Published by %s") % publisher,
                "object-select-symbolic" if app.verified else "system-users-symbolic",
            ),
        ]

    def has_installed_manifest_permissions(self, app: AppEntry) -> bool:
        """True if local `flatpak info --show-permissions` returned real manifest permissions."""
        if not app.installed:
            return False
        local_badges = self._installed_perms_cache.get(app.app_id)
        if local_badges is None:
            local_badges = self.flatpak.get_installed_permissions(app.app_id)
            self._installed_perms_cache[app.app_id] = local_badges
        return bool(local_badges)
