"""Fast read-only `python3-apt` upgrade probe matching `apt-get upgrade --with-new-pkgs`."""

from __future__ import annotations

from typing import Any

from .environment import collect_environment_status, now_unix
from .models import EnvironmentStatus, SystemUpdateStatus, UpgradablePackage


def _version_origin_info(ver: Any) -> tuple[bool, str]:
    """Inspect candidate version origins for `-security` classification and human label."""
    is_security = False
    origin_label = ""
    try:
        file_list = ver.file_list
    except Exception:
        file_list = ()
    for pkg_file, _idx in file_list:
        archive = (getattr(pkg_file, "archive", "") or "").lower()
        site = (getattr(pkg_file, "site", "") or "").lower()
        label = (getattr(pkg_file, "label", "") or getattr(pkg_file, "origin", "") or "").strip()
        if label and not origin_label:
            origin_label = label
        if "-security" in archive or "security.ubuntu.com" in site or "security.debian.org" in site:
            is_security = True
    return is_security, origin_label


def _version_summary(records: Any, ver: Any) -> str:
    """Extract single-line short description from `apt_pkg.PackageRecords`."""
    try:
        file_list = ver.file_list
        if not file_list:
            return ""
        records.lookup(file_list[0])
        return (records.short_desc or "").strip()
    except Exception:
        return ""


def probe_upgradable_packages() -> tuple[tuple[UpgradablePackage, ...], tuple[str, ...]]:
    """Compute packages eligible for `apt-get upgrade --with-new-pkgs` without removing anything."""
    import apt_pkg

    apt_pkg.init()
    cache = apt_pkg.Cache(None)
    dep = apt_pkg.DepCache(cache)
    records = apt_pkg.PackageRecords(cache)

    # Phase 1: Standard safe upgrade (no new packages, no removals)
    dep.upgrade(False)

    # Phase 2: Try remaining upgradable packages allowing new dependencies (e.g. new kernels)
    # while strictly forbidding any package removals — identical to `apt upgrade` / `--with-new-pkgs`.
    accepted_extra: list[str] = []
    kept_back: list[str] = []

    deferred = [
        pkg
        for pkg in cache.packages
        if pkg.current_ver is not None and not dep.marked_upgrade(pkg) and dep.is_upgradable(pkg)
    ]
    for pkg in deferred:
        if dep.marked_upgrade(pkg):
            continue
        try:
            dep.mark_install(pkg, True, False)
            if dep.del_count == 0 and dep.broken_count == 0 and dep.marked_upgrade(pkg):
                accepted_extra.append(pkg.name)
                continue
        except Exception:
            pass
        # Revert cleanly so no rejected candidate can poison the DepCache state
        kept_back.append(pkg.name)
        dep.init()
        dep.upgrade(False)
        for ok_name in accepted_extra:
            try:
                dep.mark_install(cache[ok_name], True, False)
            except Exception:
                pass

    results: list[UpgradablePackage] = []
    seen: set[str] = set()
    for pkg in cache.packages:
        if pkg.current_ver is None or not dep.marked_upgrade(pkg):
            continue
        if pkg.name in seen:
            continue
        cand = dep.get_candidate_ver(pkg)
        if cand is None or cand.ver_str == pkg.current_ver.ver_str:
            continue
        seen.add(pkg.name)
        is_sec, origin = _version_origin_info(cand)
        summary = _version_summary(records, cand)
        results.append(
            UpgradablePackage(
                name=pkg.name,
                current_version=pkg.current_ver.ver_str,
                candidate_version=cand.ver_str,
                download_bytes=max(0, int(getattr(cand, "size", 0) or 0)),
                is_security=is_sec,
                summary=summary,
                origin=origin,
                section=(getattr(pkg, "section", "") or "").strip(),
            )
        )

    # Security updates first, then alphabetical by package name
    results.sort(key=lambda item: (not item.is_security, item.name))
    kept_sorted = tuple(sorted(set(kept_back)))
    return tuple(results), kept_sorted


def collect_system_update_status(
    *,
    env_status: EnvironmentStatus | None = None,
    probe_fn: Any = None,
) -> SystemUpdateStatus:
    """Build a complete schema-v1 `SystemUpdateStatus` snapshot."""
    env = env_status if env_status is not None else collect_environment_status()
    fn = probe_upgradable_packages if probe_fn is None else probe_fn
    upgradable, kept_back = fn()
    return SystemUpdateStatus(
        upgradable=tuple(upgradable),
        kept_back=tuple(kept_back),
        environment=env,
        checked_at=now_unix(),
    )
