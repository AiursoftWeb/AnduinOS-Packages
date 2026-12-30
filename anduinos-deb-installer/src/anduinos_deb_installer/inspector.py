"""Pure-Python + `python3-apt` local `.deb` inspector (ZERO GTK4 import).

Validates `.deb` integrity, extracts Debian control metadata, enforces host/foreign
architecture compatibility, compares against installed system versions, and previews
exact APT dependency additions, upgrades, and conflicting removals.
"""

from __future__ import annotations

from collections.abc import Sequence
import hashlib
import os
import pathlib
import shutil
import subprocess
from typing import Any
from urllib.parse import unquote, urlparse

from .i18n import _
from .models import DebReport, PackageChange
from .privileged import PROTECTED_CORE_PACKAGES

_AR_MAGIC = b"!<arch>\n"


def normalize_deb_path(raw: str) -> pathlib.Path:
    """Normalize a local path or `file://` URI into a filesystem `Path`."""
    text = (raw or "").strip()
    if text.lower().startswith("file://"):
        parsed = urlparse(text)
        text = unquote(parsed.path)
    return pathlib.Path(os.path.expanduser(text)).resolve() if text else pathlib.Path("")


def format_maintainer_name(raw: str) -> str:
    """Extract a clean human/organization name from a Debian Maintainer field (strip `<email>`)."""
    text = (raw or "").strip()
    if not text:
        return ""
    if "<" in text:
        name = text.split("<", 1)[0].strip().strip('"').strip()
        if name:
            return name
    return text


def format_bytes(size: int) -> str:
    """Format byte counts into concise, human-readable units."""
    val = max(0, int(size))
    if val < 1024:
        return f"{val} B"
    if val < 1024 * 1024:
        kb = val / 1024.0
        return f"{kb:.0f} KB" if kb >= 10 else f"{kb:.1f} KB"
    if val < 1024 * 1024 * 1024:
        mb = val / (1024.0 * 1024.0)
        return f"{mb:.1f} MB"
    gb = val / (1024.0 * 1024.0 * 1024.0)
    return f"{gb:.2f} GB"


def parse_debian_description(raw_desc: str) -> tuple[str, str]:
    """Split Debian `Description` field into `(one_line_summary, clean_body)`."""
    if not raw_desc:
        return "", ""
    lines = raw_desc.splitlines()
    summary = lines[0].strip() if lines else ""
    body_lines: list[str] = []
    for line in lines[1:]:
        stripped = line.strip()
        if stripped == ".":
            body_lines.append("")
        elif line.startswith(" "):
            body_lines.append(line[1:].rstrip())
        else:
            body_lines.append(stripped)
    body = "\n".join(body_lines).strip()
    return summary, body


def _compute_sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(262144)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _parse_installed_size_bytes(raw_value: str) -> int:
    text = (raw_value or "").strip()
    if not text:
        return 0
    try:
        kib = int(text)
    except ValueError:
        return 0
    return max(0, kib * 1024)


def _is_installed_protected(cache: Any, pkg_name: str, deb_arch: str, native_arch: str) -> bool:
    """Return True if removing the installed package would remove Essential/Core packages."""
    if pkg_name in PROTECTED_CORE_PACKAGES:
        return True
    keys = [f"{pkg_name}:{deb_arch}"] if (deb_arch and deb_arch != "all" and deb_arch != native_arch) else [pkg_name]
    target_pkg = None
    for key in keys:
        if key in cache and cache[key].installed is not None:
            target_pkg = cache[key]
            break
    if target_pkg is None:
        return False
    if target_pkg.essential or getattr(target_pkg, "is_important", False):
        return True

    # Mirror `_guard_safe_removal()` in memory so the UI hides Uninstall up front for
    # reverse-dependencies of Essential/Important/PROTECTED_CORE_PACKAGES (e.g. gnome-shell).
    try:
        target_pkg.mark_delete(auto_fix=True, purge=False)
        for ch in cache.get_changes():
            if not ch.marked_delete:
                continue
            base_name = ch.name.split(":", 1)[0]
            if base_name in PROTECTED_CORE_PACKAGES or ch.essential or getattr(ch, "is_important", False):
                return True
    except Exception:
        return True
    finally:
        cache.clear()
    return False


def _lookup_installed_version(
    cache: Any,
    pkg_name: str,
    deb_arch: str,
    native_arch: str = "",
) -> str:
    """Look up the installed version of `pkg_name` for `deb_arch` without cross-arch confusion."""
    if deb_arch and deb_arch != "all" and native_arch and deb_arch != native_arch:
        candidates = [f"{pkg_name}:{deb_arch}"]
    elif deb_arch and deb_arch != "all":
        candidates = [f"{pkg_name}:{deb_arch}", pkg_name]
    else:
        candidates = [pkg_name]
    for key in candidates:
        if key in cache:
            pkg = cache[key]
            if pkg.installed is not None:
                return str(pkg.installed.version)
    return ""


def _read_control_fields(path: pathlib.Path) -> dict[str, str]:
    import apt_inst
    import apt_pkg

    deb_file = apt_inst.DebFile(str(path))
    raw_bytes = deb_file.control.extractdata("control")
    raw_text = raw_bytes.decode("utf-8", errors="replace").rstrip() + "\n"
    section = apt_pkg.TagSection(raw_text)
    fields: dict[str, str] = {}
    for key in (
        "Package",
        "Version",
        "Architecture",
        "Maintainer",
        "Description",
        "Homepage",
        "Section",
        "Installed-Size",
        "Depends",
        "Pre-Depends",
        "Conflicts",
        "Breaks",
    ):
        if key in section:
            fields[key] = str(section[key]).strip()
    return fields


def _host_architectures(
    host_arch: str | None,
    supported_archs: Sequence[str] | None,
) -> tuple[str, tuple[str, ...]]:
    import apt_pkg

    apt_pkg.init_config()
    native = (host_arch or apt_pkg.config.get("APT::Architecture") or "amd64").strip()
    if supported_archs is not None:
        supported = tuple(dict.fromkeys(a.strip() for a in supported_archs if a and a.strip()))
    else:
        raw_list = [a.strip() for a in apt_pkg.get_architectures() if a and a.strip()]
        if native not in raw_list:
            raw_list.insert(0, native)
        supported = tuple(dict.fromkeys(raw_list))
    return native, supported


def _or_group_has_candidate(
    or_group: Sequence[tuple[str, str, str]],
    apt_cache: Any,
) -> bool:
    import apt_pkg

    for name, ver, op in or_group:
        if name not in apt_cache:
            continue
        pkg = apt_cache[name]
        cand = pkg.candidate or pkg.installed
        if cand is None:
            continue
        if not op or not ver:
            return True
        if apt_pkg.check_dep(str(cand.version), op, ver):
            return True
    return False


def _simulate_apt_conflicts(
    path: pathlib.Path,
    native_arch: str,
) -> tuple[bool, set[str], set[str], str]:
    """Run read-only `apt-get -s` to resolve `Conflicts`/`Breaks`/`Replaces` accurately.

    `python3-apt`'s `DebPackage.check()` can skip removals when a `.deb` declares both
    `Conflicts` and `Replaces` (or `Breaks`). Running `apt-get -s` requires no root
    privileges or dpkg lock and matches the exact C++ APT solver that will execute the
    transaction.
    """
    apt_bin = shutil.which("apt-get")
    if not apt_bin:
        return True, set(), set(), ""

    env = dict(os.environ)
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    try:
        proc = subprocess.run(
            [apt_bin, "-s", "--allow-downgrades", "--no-install-recommends", "install", str(path)],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return True, set(), set(), ""

    if proc.returncode != 0:
        err_lines = [
            ln.strip()
            for ln in (proc.stderr or proc.stdout).splitlines()
            if ln.strip() and not ln.startswith("NOTE:")
        ]
        summary = " ".join(err_lines[:4]).strip()
        return False, set(), set(), summary

    def _norm(tok: str) -> str:
        suffix = f":{native_arch}"
        if native_arch and tok.endswith(suffix):
            return tok[: -len(suffix)]
        return tok

    sim_install: set[str] = set()
    sim_remove: set[str] = set()
    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        if parts[0] == "Remv":
            sim_remove.add(_norm(parts[1]))
        elif parts[0] == "Inst":
            sim_install.add(_norm(parts[1]))
    return True, sim_install, sim_remove, ""


def _find_unsatisfiable_depends(deb_pkg: Any, apt_cache: Any) -> tuple[str, ...]:
    """Return every dependency OR-group in `deb_pkg.depends` that APT cannot satisfy."""
    missing: list[str] = []
    for or_group in getattr(deb_pkg, "depends", ()) or ():
        try:
            if deb_pkg._is_or_group_satisfied(or_group):
                continue
        except Exception:
            pass
        if _or_group_has_candidate(or_group, apt_cache):
            continue
        formatted = " | ".join(
            f"{name} ({op} {ver})" if op and ver else name
            for name, ver, op in or_group
        )
        if formatted and formatted not in missing:
            missing.append(formatted)
    return tuple(missing)


def inspect_deb(
    raw_path: str | pathlib.Path,
    *,
    cache: Any | None = None,
    host_arch: str | None = None,
    supported_archs: Sequence[str] | None = None,
    compute_checksum: bool = True,
) -> DebReport:
    """Inspect a local `.deb` file and produce a complete `DebReport`."""
    path = normalize_deb_path(str(raw_path))
    file_name = path.name or str(raw_path)

    # 1. File existence & basic archive magic validation
    if not str(raw_path).strip() or not path.exists():
        return DebReport(
            file_path=str(path),
            file_name=file_name,
            file_size_bytes=0,
            status="invalid",
            error_message=_("The selected package file could not be found."),
        )
    if not path.is_file():
        return DebReport(
            file_path=str(path),
            file_name=file_name,
            file_size_bytes=0,
            status="invalid",
            error_message=_("The selected path is not a regular .deb package file."),
        )

    try:
        file_size = path.stat().st_size
        with path.open("rb") as fh:
            magic = fh.read(len(_AR_MAGIC))
    except OSError as exc:
        return DebReport(
            file_path=str(path),
            file_name=file_name,
            file_size_bytes=0,
            status="invalid",
            error_message=_("Could not read package file: %s") % str(exc),
        )

    if file_size == 0 or magic != _AR_MAGIC:
        return DebReport(
            file_path=str(path),
            file_name=file_name,
            file_size_bytes=file_size,
            status="invalid",
            error_message=_("This file is not a valid Debian (.deb) package archive."),
        )

    # 2. Extract Debian control metadata safely via apt_inst
    try:
        fields = _read_control_fields(path)
    except Exception as exc:
        return DebReport(
            file_path=str(path),
            file_name=file_name,
            file_size_bytes=file_size,
            status="invalid",
            error_message=_("This .deb package appears to be corrupted or incomplete (%s).") % str(exc),
        )

    pkg_name = fields.get("Package", "").strip()
    deb_version = fields.get("Version", "").strip()
    deb_arch = fields.get("Architecture", "").strip()
    if not pkg_name or not deb_version or not deb_arch:
        return DebReport(
            file_path=str(path),
            file_name=file_name,
            file_size_bytes=file_size,
            status="invalid",
            package_name=pkg_name,
            version=deb_version,
            architecture=deb_arch,
            error_message=_("This package is missing required Debian metadata (Package, Version, or Architecture)."),
        )

    summary, description = parse_debian_description(fields.get("Description", ""))
    maintainer = fields.get("Maintainer", "")
    homepage = fields.get("Homepage", "")
    section = fields.get("Section", "")
    installed_size = _parse_installed_size_bytes(fields.get("Installed-Size", ""))
    sha256 = _compute_sha256(path) if compute_checksum else ""

    native_arch, supported = _host_architectures(host_arch, supported_archs)

    # 3. Strict architecture compatibility gate (before touching APT dependency solver)
    if deb_arch != "all" and deb_arch != native_arch and deb_arch not in supported:
        return DebReport(
            file_path=str(path),
            file_name=file_name,
            file_size_bytes=file_size,
            status="incompatible_arch",
            package_name=pkg_name,
            version=deb_version,
            architecture=deb_arch,
            host_architecture=native_arch,
            supported_architectures=supported,
            summary=summary,
            description=description,
            maintainer=maintainer,
            homepage=homepage,
            section=section,
            sha256=sha256,
            installed_size_bytes=installed_size,
            error_message=_(
                "This package is built for %(pkg_arch)s, which is not compatible with this computer (%(host_arch)s)."
            )
            % {"pkg_arch": deb_arch, "host_arch": native_arch},
        )

    # 4. Open APT cache, compare against installed version, and preview dependency resolution
    import apt
    import apt.debfile
    import apt_pkg

    owns_cache = cache is None
    apt_cache: Any | None = None
    installed_version = ""
    is_protected = False
    try:
        apt_cache = apt.Cache() if owns_cache else cache
        assert apt_cache is not None
        if not owns_cache:
            apt_cache.clear()

        installed_version = _lookup_installed_version(apt_cache, pkg_name, deb_arch, native_arch)
        is_protected = bool(installed_version) and _is_installed_protected(apt_cache, pkg_name, deb_arch, native_arch)
        if not installed_version:
            base_status = "install"
        else:
            cmp_res = apt_pkg.version_compare(deb_version, installed_version)
            if cmp_res > 0:
                base_status = "upgrade"
            elif cmp_res == 0:
                base_status = "reinstall"
            else:
                base_status = "downgrade"

        deb_pkg = apt.debfile.DebPackage(str(path), cache=apt_cache)
        # Allow downgrades through the solver so we still validate real conflicts,
        # reverse-dependency breakage, and dependency satisfaction while showing an
        # explicit downgrade warning to the user.
        deps_ok = bool(deb_pkg.check(allow_downgrade=True))

        if not deps_ok:
            missing = _find_unsatisfiable_depends(deb_pkg, apt_cache)
            raw_failure = str(getattr(deb_pkg, "_failure_string", "") or "").strip()
            if missing:
                err_msg = _("Required dependencies could not be satisfied: %s") % ", ".join(missing)
            elif raw_failure:
                err_msg = _("Dependency check failed: %s") % raw_failure
            else:
                err_msg = _("This package cannot be installed because of unsatisfied dependencies or package conflicts.")
            return DebReport(
                file_path=str(path),
                file_name=file_name,
                file_size_bytes=file_size,
                status="broken_deps",
                package_name=pkg_name,
                version=deb_version,
                architecture=deb_arch,
                host_architecture=native_arch,
                supported_architectures=supported,
                installed_version=installed_version,
                is_protected=is_protected,
                summary=summary,
                description=description,
                maintainer=maintainer,
                homepage=homepage,
                section=section,
                sha256=sha256,
                installed_size_bytes=installed_size,
                missing_deps=missing,
                error_message=err_msg,
            )

        req_install_raw, req_remove_raw, _unauth = deb_pkg.required_changes
        req_install: set[str] = set(req_install_raw)
        req_remove: set[str] = set(req_remove_raw)

        # Cross-check with real read-only `apt-get -s` whenever Conflicts/Breaks are declared
        # so `Conflicts + Replaces` / `Breaks` removals (and Essential conflicts) are never missed.
        if fields.get("Conflicts") or fields.get("Breaks"):
            sim_ok, sim_install, sim_remove, sim_err = _simulate_apt_conflicts(path, native_arch)
            if not sim_ok:
                err_msg = (
                    _("Dependency check failed: %s") % sim_err
                    if sim_err
                    else _("This package cannot be installed because of unsatisfied dependencies or package conflicts.")
                )
                return DebReport(
                    file_path=str(path),
                    file_name=file_name,
                    file_size_bytes=file_size,
                    status="broken_deps",
                    package_name=pkg_name,
                    version=deb_version,
                    architecture=deb_arch,
                    host_architecture=native_arch,
                    supported_architectures=supported,
                    installed_version=installed_version,
                    is_protected=is_protected,
                    summary=summary,
                    description=description,
                    maintainer=maintainer,
                    homepage=homepage,
                    section=section,
                    sha256=sha256,
                    installed_size_bytes=installed_size,
                    error_message=err_msg,
                )
            req_install.update(sim_install)
            req_remove.update(sim_remove)

        self_names = {pkg_name}
        if deb_arch and deb_arch != "all":
            self_names.add(f"{pkg_name}:{deb_arch}")

        to_install: list[PackageChange] = []
        to_upgrade: list[PackageChange] = []
        to_remove: list[PackageChange] = []
        download_bytes = 0

        for dep_name in sorted(req_install):
            if dep_name in self_names:
                continue
            cand_ver = ""
            inst_ver = ""
            dl_size = 0
            if dep_name in apt_cache:
                p = apt_cache[dep_name]
                if p.installed is not None:
                    inst_ver = str(p.installed.version)
                if p.candidate is not None:
                    cand_ver = str(p.candidate.version)
                    dl_size = int(getattr(p.candidate, "size", 0) or 0)
            download_bytes += dl_size
            if inst_ver:
                to_upgrade.append(
                    PackageChange(
                        name=dep_name,
                        action="upgrade",
                        current_version=inst_ver,
                        target_version=cand_ver,
                        size_bytes=dl_size,
                    )
                )
            else:
                to_install.append(
                    PackageChange(
                        name=dep_name,
                        action="install",
                        target_version=cand_ver,
                        size_bytes=dl_size,
                    )
                )

        for rem_name in sorted(req_remove):
            if rem_name in self_names:
                continue
            inst_ver = ""
            if rem_name in apt_cache and apt_cache[rem_name].installed is not None:
                inst_ver = str(apt_cache[rem_name].installed.version)
            to_remove.append(PackageChange(name=rem_name, action="remove", current_version=inst_ver))

        try:
            extra_disk = max(0, int(apt_cache.required_space))
        except Exception:
            extra_disk = 0

        warnings: list[str] = []
        if to_remove:
            warnings.append(
                _(
                    "Installing this package will remove %d existing package(s). Review the package changes before continuing."
                )
                % len(to_remove)
            )
        if base_status == "downgrade":
            warnings.append(
                _("Installing an older version than the one currently installed may cause compatibility issues.")
            )
        warning = "\n".join(warnings)

        return DebReport(
            file_path=str(path),
            file_name=file_name,
            file_size_bytes=file_size,
            status=base_status,
            package_name=pkg_name,
            version=deb_version,
            architecture=deb_arch,
            host_architecture=native_arch,
            supported_architectures=supported,
            installed_version=installed_version,
            is_protected=is_protected,
            summary=summary,
            description=description,
            maintainer=maintainer,
            homepage=homepage,
            section=section,
            sha256=sha256,
            installed_size_bytes=installed_size,
            download_size_bytes=download_bytes,
            extra_disk_bytes=extra_disk,
            to_install=tuple(to_install),
            to_upgrade=tuple(to_upgrade),
            to_remove=tuple(to_remove),
            warning_message=warning,
        )
    except Exception as exc:
        return DebReport(
            file_path=str(path),
            file_name=file_name,
            file_size_bytes=file_size,
            status="broken_deps",
            package_name=pkg_name,
            version=deb_version,
            architecture=deb_arch,
            host_architecture=native_arch,
            supported_architectures=supported,
            installed_version=installed_version,
            is_protected=is_protected,
            summary=summary,
            description=description,
            maintainer=maintainer,
            homepage=homepage,
            section=section,
            sha256=sha256,
            installed_size_bytes=installed_size,
            error_message=_("Dependency check failed: %s") % str(exc),
        )
    finally:
        if owns_cache and apt_cache is not None:
            apt_cache.close()


def simulate_remove_dependents(package_name: str) -> list[str]:
    """Run `apt-get -s remove` to find extra packages removed alongside `package_name`."""
    if not package_name:
        return []
    target_base = package_name.split(":", 1)[0]
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    env["DEBIAN_FRONTEND"] = "noninteractive"
    try:
        res = subprocess.run(
            ["apt-get", "-s", "remove", "--", package_name],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0:
        return []
    removed: list[str] = []
    seen: set[str] = set()
    for line in res.stdout.splitlines():
        if not line.startswith("Remv "):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        pkg = parts[1].split(":", 1)[0]
        if pkg == target_base or pkg in seen:
            continue
        seen.add(pkg)
        removed.append(pkg)
    return removed
