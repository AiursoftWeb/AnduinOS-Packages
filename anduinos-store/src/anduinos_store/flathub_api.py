"""Flathub API v2 asynchronous & cached HTTP client with offline/mirror guardrails."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import concurrent.futures
import datetime
import hashlib
import json
import pathlib
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

from . import __version__
from .flatpak_env import build_permission_badges
from .models import (
    AppEntry,
    AppLiveDetail,
    CHART_TABS,
    FLATHUB_API_BASE,
    FLATHUB_CATEGORY_API_MAP,
    LiveDiscoverFeeds,
    PermissionBadge,
    strip_html,
    truncate_text_clean,
)

DEFAULT_API_TTL_SECONDS = 43200  # 12 hours
DEFAULT_API_TIMEOUT_SECONDS = 5.5
DEFAULT_SHOT_TIMEOUT_SECONDS = 4.0
DEFAULT_SHOT_CIRCUIT_THRESHOLD = 3
MAX_JSON_BYTES = 5 * 1024 * 1024        # 5 MiB safety cap
MAX_SCREENSHOT_BYTES = 15 * 1024 * 1024  # 15 MiB safety cap

HttpGetter = Callable[[str, float], bytes]


def _default_http_get(url: str, timeout: float, *, max_bytes: int = MAX_SCREENSHOT_BYTES) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": f"AnduinOS-AppCenter/{__version__}"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError(f"Response exceeded {max_bytes} byte limit")
        return data


def _extract_bus_names(bus_obj: Any) -> list[str]:
    if isinstance(bus_obj, Mapping):
        names: list[str] = []
        for key in ("talk", "own"):
            vals = bus_obj.get(key)
            if isinstance(vals, (list, tuple)):
                names.extend(str(v) for v in vals if v)
        return names
    if isinstance(bus_obj, (list, tuple)):
        return [str(v) for v in bus_obj if v]
    return []


def parse_flathub_summary_permissions(meta: Mapping[str, Any]) -> list[PermissionBadge]:
    """Parse Flathub `/summary/{app_id}` metadata.permissions into PermissionBadges."""
    perms = meta.get("permissions")
    if not isinstance(perms, Mapping) or not perms:
        return []
    return build_permission_badges(
        filesystems=[str(x) for x in (perms.get("filesystems") or ())],
        shared=[str(x) for x in (perms.get("shared") or ())],
        sockets=[str(x) for x in (perms.get("sockets") or ())],
        devices=[str(x) for x in (perms.get("devices") or ())],
        features=[str(x) for x in (perms.get("features") or ())],
        session_bus_talk=_extract_bus_names(perms.get("session-bus")),
        system_bus_talk=_extract_bus_names(perms.get("system-bus")),
    )


class FlathubApiClient:
    """Cached, offline-resilient Flathub API v2 + screenshot client."""

    def __init__(
        self,
        api_cache_dir: pathlib.Path,
        shot_cache_dir: pathlib.Path,
        *,
        api_base: str = FLATHUB_API_BASE,
        api_ttl_seconds: int = DEFAULT_API_TTL_SECONDS,
        api_timeout: float = DEFAULT_API_TIMEOUT_SECONDS,
        shot_timeout: float = DEFAULT_SHOT_TIMEOUT_SECONDS,
        shot_circuit_threshold: int = DEFAULT_SHOT_CIRCUIT_THRESHOLD,
        api_circuit_threshold: int = 8,
        api_backoff_seconds: float = 90.0,
        http_get: HttpGetter | None = None,
        clock: Callable[[], float] | None = None,
        today_fn: Callable[[], datetime.date] | None = None,
    ) -> None:
        self.api_cache_dir = pathlib.Path(api_cache_dir)
        self.shot_cache_dir = pathlib.Path(shot_cache_dir)
        self.api_cache_dir.mkdir(parents=True, exist_ok=True)
        self.shot_cache_dir.mkdir(parents=True, exist_ok=True)

        self.api_base = api_base.rstrip("/")
        self.api_ttl_seconds = api_ttl_seconds
        self.api_timeout = api_timeout
        self.shot_timeout = shot_timeout
        self.shot_circuit_threshold = max(1, shot_circuit_threshold)
        self.api_circuit_threshold = max(1, api_circuit_threshold)
        self.api_backoff_seconds = max(0.0, api_backoff_seconds)
        self._http_get = http_get or _default_http_get
        self._clock = clock or time.time
        self._today = today_fn or datetime.date.today

        self._api_pool = concurrent.futures.ThreadPoolExecutor(max_workers=6, thread_name_prefix="flathub-api")
        self._shot_pool = concurrent.futures.ThreadPoolExecutor(max_workers=6, thread_name_prefix="flathub-shot")
        self._detail_cache: dict[str, AppLiveDetail] = {}
        self._detail_lock = threading.Lock()

        self._api_lock = threading.Lock()
        self._consecutive_api_failures: int = 0
        self._api_circuit_until: float = 0.0

        self._shot_lock = threading.Lock()
        self._shot_waiters: dict[str, list[Callable[[str | None], None]]] = {}
        self._consecutive_shot_failures: int = 0
        self._shots_circuit_open: bool = False

    @property
    def screenshot_circuit_open(self) -> bool:
        with self._shot_lock:
            return self._shots_circuit_open

    @property
    def api_circuit_open(self) -> bool:
        with self._api_lock:
            return self._clock() < self._api_circuit_until

    def reset_screenshot_circuit(self) -> None:
        with self._shot_lock:
            self._consecutive_shot_failures = 0
            self._shots_circuit_open = False

    def reset_api_circuit(self) -> None:
        with self._api_lock:
            self._consecutive_api_failures = 0
            self._api_circuit_until = 0.0

    def close(self) -> None:
        self._api_pool.shutdown(wait=False, cancel_futures=True)
        self._shot_pool.shutdown(wait=False, cancel_futures=True)

    def fetch_json(
        self,
        path: str,
        *,
        ttl_seconds: int | None = None,
        timeout: float | None = None,
    ) -> Any | None:
        """Fetch JSON from Flathub API v2 with 12h cache, stale-cache fallback, and silent errors."""
        ttl = self.api_ttl_seconds if ttl_seconds is None else ttl_seconds
        req_timeout = self.api_timeout if timeout is None else timeout

        key = hashlib.sha256(path.encode("utf-8")).hexdigest()[:24]
        cache_file = self.api_cache_dir / f"{key}.json"
        now = self._clock()

        if cache_file.is_file():
            try:
                age = now - cache_file.stat().st_mtime
                if age < ttl:
                    return json.loads(cache_file.read_text(encoding="utf-8"))
            except Exception:
                pass

        with self._api_lock:
            circuit_open = now < self._api_circuit_until
        if circuit_open:
            if cache_file.is_file():
                try:
                    return json.loads(cache_file.read_text(encoding="utf-8"))
                except Exception:
                    pass
            return None

        url = f"{self.api_base}{path}"
        try:
            raw_bytes = self._http_get(url, req_timeout)
            if len(raw_bytes) > MAX_JSON_BYTES:
                raise ValueError("JSON payload exceeds size cap")
            raw = raw_bytes.decode("utf-8")
            data = json.loads(raw)
            tmp = cache_file.with_suffix(f".{threading.get_ident()}.tmp")
            tmp.write_text(raw, encoding="utf-8")
            tmp.replace(cache_file)
            with self._api_lock:
                self._consecutive_api_failures = 0
                self._api_circuit_until = 0.0
            return data
        except Exception:
            with self._api_lock:
                self._consecutive_api_failures += 1
                if self._consecutive_api_failures >= self.api_circuit_threshold and self.api_backoff_seconds > 0:
                    self._api_circuit_until = self._clock() + self.api_backoff_seconds
            if cache_file.is_file():
                try:
                    return json.loads(cache_file.read_text(encoding="utf-8"))
                except Exception:
                    pass
            return None

    def fetch_discover_feeds(self, catalog_apps: Mapping[str, AppEntry]) -> LiveDiscoverFeeds:
        """Fetch all Discover feeds in parallel and intersect every app_id with local `catalog_apps`."""
        today = self._today().isoformat()
        tasks = {
            "day": f"/app-picks/app-of-the-day/{today}",
            "week": f"/app-picks/apps-of-the-week/{today}",
            "trending": "/collection/trending?page=1&per_page=18",
            "favorites": "/collection/favorites?page=1&per_page=18",
            "added": "/collection/recently-added?page=1&per_page=18",
            "updated": "/collection/recently-updated?page=1&per_page=18",
            "popular": "/collection/popular?page=1&per_page=24",
            "stats": "/stats",
        }
        futs = {k: self._api_pool.submit(self.fetch_json, p) for k, p in tasks.items()}
        results: dict[str, Any] = {}
        wait_limit = max(self.api_timeout + 1.5, 2.0)
        for k, fut in futs.items():
            try:
                results[k] = fut.result(timeout=wait_limit)
            except Exception:
                results[k] = None

        feeds = LiveDiscoverFeeds()
        any_ok = False

        # Filter every API app_id against local mirror's catalog_apps to prevent mirror-sync-lag 404s!
        day_payload = results.get("day")
        if isinstance(day_payload, dict):
            day_id = str(day_payload.get("app_id") or "").strip()
            if day_id:
                any_ok = True
                if day_id in catalog_apps:
                    feeds.app_of_day_id = day_id

        week_payload = results.get("week")
        if isinstance(week_payload, dict) and isinstance(week_payload.get("apps"), list):
            any_ok = True
            feeds.apps_of_week_ids = [
                a["app_id"]
                for a in week_payload["apps"]
                if isinstance(a, dict) and a.get("app_id") in catalog_apps
            ]

        def _extract_hits(key: str) -> list[str]:
            nonlocal any_ok
            d = results.get(key)
            if not isinstance(d, dict) or not isinstance(d.get("hits"), list):
                return []
            any_ok = True
            out: list[str] = []
            seen: set[str] = set()
            for h in d["hits"]:
                if not isinstance(h, dict):
                    continue
                aid = h.get("app_id")
                if not aid or aid not in catalog_apps or aid in seen:
                    continue
                seen.add(aid)
                out.append(aid)
                try:
                    m = int(h.get("installs_last_month") or 0)
                except (TypeError, ValueError):
                    m = 0
                if m > 0:
                    feeds.monthly_counts[aid] = m
                    catalog_apps[aid].monthly_installs = m
            return out

        feeds.trending_ids = _extract_hits("trending")
        feeds.favorites_ids = _extract_hits("favorites")
        feeds.recently_added_ids = _extract_hits("added")
        feeds.recently_updated_ids = _extract_hits("updated")
        feeds.popular_ids = _extract_hits("popular")

        st = results.get("stats")
        if isinstance(st, dict) and isinstance(st.get("totals"), dict):
            totals = st["totals"]
            feeds.total_downloads = int(totals.get("downloads") or 0)
            feeds.verified_apps = int(totals.get("verified_apps") or 0)
            feeds.total_apps = int(totals.get("number_of_apps") or 0)
            any_ok = True

        # Fall back to yesterday's picks if today's rolled over empty (e.g. Monday UTC)
        # or is not yet synced on a regional mirror, whenever the API itself is reachable.
        if any_ok and (not feeds.app_of_day_id or not feeds.apps_of_week_ids):
            yesterday = (self._today() - datetime.timedelta(days=1)).isoformat()
            if not feeds.app_of_day_id:
                prev_day = self.fetch_json(f"/app-picks/app-of-the-day/{yesterday}")
                if isinstance(prev_day, dict):
                    prev_id = str(prev_day.get("app_id") or "").strip()
                    if prev_id in catalog_apps:
                        feeds.app_of_day_id = prev_id
            if not feeds.apps_of_week_ids:
                prev_week = self.fetch_json(f"/app-picks/apps-of-the-week/{yesterday}")
                if isinstance(prev_week, dict) and isinstance(prev_week.get("apps"), list):
                    feeds.apps_of_week_ids = [
                        a["app_id"]
                        for a in prev_week["apps"]
                        if isinstance(a, dict) and a.get("app_id") in catalog_apps
                    ]

        feeds.loaded_from_api = any_ok

        # Pre-fetch live 60-day sparkline for #1 Community Favorite present in local catalog
        fav_pick = ""
        for aid in feeds.favorites_ids + ["com.github.tchx84.Flatseal", "com.obsproject.Studio"]:
            app = catalog_apps.get(aid)
            if app is not None and (app.thumb_url or app.icon_path):
                fav_pick = aid
                break

        if fav_pick and any_ok:
            feeds.featured_fav_id = fav_pick
            fst = self.fetch_json(f"/stats/{urllib.parse.quote(fav_pick, safe='')}")
            if isinstance(fst, dict):
                feeds.featured_fav_total = int(fst.get("installs_total") or 0)
                per_day = fst.get("installs_per_day")
                if isinstance(per_day, dict) and per_day:
                    sorted_days = sorted(per_day.items())[-60:]
                    feeds.featured_fav_series = [int(v or 0) for _, v in sorted_days]
                    if feeds.featured_fav_series:
                        recent = feeds.featured_fav_series[-14:]
                        feeds.featured_fav_avg_daily = sum(recent) // max(1, len(recent))

        return feeds

    def fetch_discover_feeds_async(
        self,
        catalog_apps: Mapping[str, AppEntry],
        on_ready: Callable[[LiveDiscoverFeeds], None],
    ) -> None:
        def _worker() -> None:
            feeds = self.fetch_discover_feeds(catalog_apps)
            on_ready(feeds)

        threading.Thread(target=_worker, daemon=True, name="store-discover-feeds").start()

    def fetch_category_order(
        self,
        cat_key: str,
        catalog_apps: Mapping[str, AppEntry],
    ) -> list[str]:
        """Fetch live Flathub category ranking, intersected strictly with `catalog_apps`."""
        api_cats = FLATHUB_CATEGORY_API_MAP.get(cat_key, ())
        ids: list[str] = []
        seen: set[str] = set()
        for api_cat in api_cats:
            data = self.fetch_json(f"/collection/category/{urllib.parse.quote(api_cat, safe='')}?page=1&per_page=36")
            if isinstance(data, dict) and isinstance(data.get("hits"), list):
                for h in data["hits"]:
                    if not isinstance(h, dict):
                        continue
                    aid = h.get("app_id")
                    if not aid or aid in seen or aid not in catalog_apps:
                        continue
                    try:
                        m = int(h.get("installs_last_month") or 0)
                    except (TypeError, ValueError):
                        m = 0
                    if m > 0:
                        catalog_apps[aid].monthly_installs = m
                    ids.append(aid)
                    seen.add(aid)
        return ids

    def fetch_category_order_async(
        self,
        cat_key: str,
        catalog_apps: Mapping[str, AppEntry],
        on_ready: Callable[[str, list[str]], None],
    ) -> None:
        def _worker() -> None:
            ids = self.fetch_category_order(cat_key, catalog_apps)
            on_ready(cat_key, ids)

        threading.Thread(target=_worker, daemon=True, name=f"store-cat-{cat_key}").start()

    def fetch_chart_page(
        self,
        chart_key: str,
        page: int,
        catalog_apps: Mapping[str, AppEntry],
        *,
        per_page: int = 50,
    ) -> tuple[list[str], int, bool]:
        """Fetch one paginated page of a Flathub Top Chart (12h cached, intersected with local catalog)."""
        endpoint_map = {k: ep for k, _t, _s, ep in CHART_TABS}
        endpoint = endpoint_map.get(chart_key)
        if not endpoint:
            return [], 0, False

        page_num = max(1, int(page))
        size = max(1, min(100, int(per_page)))
        data = self.fetch_json(f"{endpoint}?page={page_num}&per_page={size}")
        if not isinstance(data, dict) or not isinstance(data.get("hits"), list):
            return [], 0, False

        out: list[str] = []
        seen: set[str] = set()
        for h in data["hits"]:
            if not isinstance(h, dict):
                continue
            aid = h.get("app_id")
            if not aid or aid not in catalog_apps or aid in seen:
                continue
            # Firefox ships natively via APT on AnduinOS; omit duplicate Flatpak from Top Charts
            if aid == "org.mozilla.firefox":
                continue
            seen.add(aid)
            out.append(aid)
            try:
                monthly = int(h.get("installs_last_month") or 0)
            except (TypeError, ValueError):
                monthly = 0
            if monthly > 0:
                catalog_apps[aid].monthly_installs = monthly

        try:
            total_pages = max(page_num, int(data.get("totalPages") or page_num))
        except (TypeError, ValueError):
            total_pages = page_num
        return out, total_pages, True

    def fetch_chart_page_async(
        self,
        chart_key: str,
        page: int,
        catalog_apps: Mapping[str, AppEntry],
        on_ready: Callable[[str, int, list[str], int, bool], None],
        *,
        per_page: int = 50,
    ) -> None:
        def _worker() -> None:
            ids, total_pages, ok = self.fetch_chart_page(
                chart_key, page, catalog_apps, per_page=per_page
            )
            on_ready(chart_key, max(1, int(page)), ids, total_pages, ok)

        threading.Thread(target=_worker, daemon=True, name=f"store-chart-{chart_key}-p{page}").start()

    def get_cached_detail(self, app_id: str) -> AppLiveDetail | None:
        with self._detail_lock:
            return self._detail_cache.get(app_id)

    def fetch_app_detail(
        self,
        app: AppEntry,
        catalog_apps: Mapping[str, AppEntry],
    ) -> AppLiveDetail:
        """Fetch live summary, 60-day stats, changelog, and same-developer apps for an AppEntry."""
        cached = self.get_cached_detail(app.app_id)
        if cached is not None:
            return cached

        aid_q = urllib.parse.quote(app.app_id, safe="")
        dev_name = app.developer or ""
        f_sum = self._api_pool.submit(self.fetch_json, f"/summary/{aid_q}")
        f_stat = self._api_pool.submit(self.fetch_json, f"/stats/{aid_q}")
        f_as = self._api_pool.submit(self.fetch_json, f"/appstream/{aid_q}")
        f_dev = (
            self._api_pool.submit(
                self.fetch_json,
                f"/collection/developer/{urllib.parse.quote(dev_name, safe='')}?page=1&per_page=8",
            )
            if dev_name
            else None
        )

        detail = AppLiveDetail(developer_label=dev_name)
        wait_limit = max(self.api_timeout + 1.0, 2.0)
        any_ok = False

        try:
            s = f_sum.result(timeout=wait_limit)
            if isinstance(s, dict):
                any_ok = True
                detail.download_bytes = int(s.get("download_size") or 0)
                detail.installed_bytes = int(s.get("installed_size") or 0)
                meta = s.get("metadata")
                if isinstance(meta, Mapping):
                    detail.real_permissions = parse_flathub_summary_permissions(meta)
        except Exception:
            pass

        try:
            st = f_stat.result(timeout=wait_limit)
            if isinstance(st, dict):
                any_ok = True
                detail.installs_total = int(st.get("installs_total") or 0)
                per_day = st.get("installs_per_day")
                if isinstance(per_day, dict) and per_day:
                    sorted_days = sorted(per_day.items())[-60:]
                    detail.daily_series = [int(v or 0) for _, v in sorted_days]
                    if detail.daily_series:
                        recent = detail.daily_series[-14:]
                        detail.avg_daily = sum(recent) // max(1, len(recent))
        except Exception:
            pass

        try:
            as_data = f_as.result(timeout=wait_limit)
            if isinstance(as_data, dict):
                any_ok = True
                rels = as_data.get("releases")
                if isinstance(rels, list) and rels and isinstance(rels[0], dict):
                    latest = rels[0]
                    detail.whats_new_version = str(latest.get("version") or app.version or "")
                    ts = latest.get("timestamp")
                    if ts:
                        try:
                            detail.whats_new_date = (
                                datetime.datetime.fromtimestamp(int(ts), tz=datetime.timezone.utc)
                                .date()
                                .isoformat()
                            )
                        except Exception:
                            pass
                    detail.whats_new_text = truncate_text_clean(
                        strip_html(str(latest.get("description") or "")),
                        max_chars=520,
                    )
        except Exception:
            pass

        if f_dev is not None:
            try:
                dd = f_dev.result(timeout=wait_limit)
                if isinstance(dd, dict) and isinstance(dd.get("hits"), list):
                    any_ok = True
                    detail.more_by_dev_ids = [
                        h["app_id"]
                        for h in dd["hits"]
                        if isinstance(h, dict)
                        and h.get("app_id")
                        and h["app_id"] != app.app_id
                        and h["app_id"] in catalog_apps
                    ][:6]
            except Exception:
                pass

        # Only cache in memory when at least one endpoint responded so transient offline
        # errors never poison the session cache after connectivity returns.
        if any_ok:
            with self._detail_lock:
                self._detail_cache[app.app_id] = detail
        return detail

    def fetch_app_detail_async(
        self,
        app: AppEntry,
        catalog_apps: Mapping[str, AppEntry],
        on_ready: Callable[[AppLiveDetail], None],
    ) -> None:
        cached = self.get_cached_detail(app.app_id)
        if cached is not None:
            on_ready(cached)
            return

        def _worker() -> None:
            detail = self.fetch_app_detail(app, catalog_apps)
            on_ready(detail)

        threading.Thread(target=_worker, daemon=True, name="store-app-detail").start()

    def get_cached_screenshot_path(self, url: str) -> str | None:
        """Return the local cached screenshot path synchronously if already downloaded."""
        if not url or not url.startswith(("https://", "http://")):
            return None
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        ext = ".webp" if ".webp" in url.lower() else ".png"
        local = self.shot_cache_dir / f"{digest}{ext}"
        try:
            if local.is_file() and local.stat().st_size > 200:
                return str(local)
        except OSError:
            pass
        return None

    def fetch_screenshot_sync(self, url: str) -> str | None:
        """Download & cache screenshot with 4s timeout and 3-consecutive-failure session circuit breaker."""
        if not url or not url.startswith(("https://", "http://")):
            return None

        cached_local = self.get_cached_screenshot_path(url)
        if cached_local is not None:
            return cached_local

        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        ext = ".webp" if ".webp" in url.lower() else ".png"
        local = self.shot_cache_dir / f"{digest}{ext}"

        with self._shot_lock:
            if self._shots_circuit_open:
                return None

        try:
            data = self._http_get(url, self.shot_timeout)
            if 200 < len(data) <= MAX_SCREENSHOT_BYTES:
                tmp = local.with_suffix(f".{threading.get_ident()}.tmp")
                tmp.write_bytes(data)
                tmp.replace(local)
                with self._shot_lock:
                    self._consecutive_shot_failures = 0
                return str(local)
        except Exception:
            pass

        with self._shot_lock:
            self._consecutive_shot_failures += 1
            if self._consecutive_shot_failures >= self.shot_circuit_threshold:
                self._shots_circuit_open = True
        return None

    def fetch_screenshot_async(self, url: str, callback: Callable[[str | None], None]) -> None:
        """Fetch screenshot asynchronously, coalescing concurrent callers for the same URL."""
        if not url:
            callback(None)
            return
        cached_local = self.get_cached_screenshot_path(url)
        if cached_local is not None:
            callback(cached_local)
            return
        with self._shot_lock:
            if self._shots_circuit_open:
                callback(None)
                return
            waiters = self._shot_waiters.get(url)
            if waiters is not None:
                waiters.append(callback)
                return
            self._shot_waiters[url] = [callback]

        def _worker() -> None:
            result = self.fetch_screenshot_sync(url)
            with self._shot_lock:
                callbacks = self._shot_waiters.pop(url, [])
            for cb in callbacks:
                cb(result)

        self._shot_pool.submit(_worker)
