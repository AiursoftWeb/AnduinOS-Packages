"""Fast APT desktop application scanner, AppStream enricher, and anti-self-destruct guard (ZERO GTK4 import)."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
import gettext
import pathlib
import subprocess
from typing import Any
import xml.etree.ElementTree as ET

from .i18n import _, _gettext_languages_for_tag, detect_locale_tag, locale_preference_chain, rank_xml_lang
from .models import PackageChange, RemovalImpact, SystemAppEntry
from .privileged import PROTECTED_CORE_PACKAGES

_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
_DEFAULT_DESKTOP_DIRS: tuple[pathlib.Path, ...] = (pathlib.Path("/usr/share/applications"),)
_DEFAULT_METAINFO_DIRS: tuple[pathlib.Path, ...] = (
    pathlib.Path("/usr/share/metainfo"),
    pathlib.Path("/usr/share/appdata"),
)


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


def format_protection_reason(protected_by: str) -> str:
    """Return a clear localized explanation of why an APT package cannot be removed."""
    if protected_by:
        return _("Required by %s. Removing it would break core desktop components.") % protected_by
    return _("Built-in core system component. Protected to keep your desktop working safely.")


@dataclass(frozen=True)
class _ParsedDesktop:
    desktop_id: str
    path: str
    name: str
    comment: str
    icon: str
    categories: tuple[str, ...]
    exec_line: str
    is_app: bool
    no_display: bool
    hidden: bool
    is_flatpak: bool


@dataclass(frozen=True)
class _AppStreamMeta:
    desktop_ids: tuple[str, ...]
    name: str = ""
    summary: str = ""
    description: str = ""
    developer: str = ""
    homepage: str = ""


_DOMAIN_TRANSLATORS: dict[tuple[str, tuple[str, ...]], gettext.NullTranslations] = {}


def _translate_desktop_domain(domain: str, text: str, locale_tag: str) -> str:
    """Resolve Ubuntu `X-Ubuntu-Gettext-Domain` localized Name/Comment from system langpacks."""
    if not domain or not text:
        return text
    langs = tuple(_gettext_languages_for_tag(locale_tag))
    if not langs:
        return text
    key = (domain, langs)
    tr = _DOMAIN_TRANSLATORS.get(key)
    if tr is None:
        tr = gettext.NullTranslations()
        for base_dir in ("/usr/share/locale-langpack", "/usr/share/locale"):
            try:
                found = gettext.translation(domain, base_dir, languages=list(langs))
                tr = found
                break
            except OSError:
                continue
        _DOMAIN_TRANSLATORS[key] = tr
    return tr.gettext(text)


def _pick_desktop_localized(
    values: dict[str, str],
    chain: Sequence[str],
    *,
    domain: str = "",
    locale_tag: str = "",
) -> str:
    for tag in chain:
        if tag in ("en_us", "en", ""):
            break
        if tag in values:
            return values[tag]
        alt = tag.replace("-", "_")
        if alt in values:
            return values[alt]
    base = values.get("", "")
    if base and domain and locale_tag:
        return _translate_desktop_domain(domain, base, locale_tag)
    return base


def _parse_desktop_file(
    path: pathlib.Path,
    chain: Sequence[str],
    *,
    locale_tag: str = "",
) -> _ParsedDesktop | None:
    """Parse the `[Desktop Entry]` section of one `.desktop` file cleanly."""
    names: dict[str, str] = {}
    comments: dict[str, str] = {}
    icon = ""
    exec_line = ""
    gettext_domain = ""
    categories: list[str] = []
    is_app = False
    no_display = False
    hidden = False
    is_flatpak = False
    in_main = False

    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    for raw in content.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            if in_main:
                break
            in_main = line == "[Desktop Entry]"
            continue
        if not in_main or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if key == "Type":
            is_app = val == "Application"
        elif key == "NoDisplay":
            no_display = val.lower() == "true"
        elif key == "Hidden":
            hidden = val.lower() == "true"
        elif key == "X-Flatpak" and val:
            is_flatpak = True
        elif key == "X-Ubuntu-Gettext-Domain" and val:
            gettext_domain = val
        elif key == "Exec":
            exec_line = val
            low_exec = val.lower()
            if low_exec.startswith(("flatpak run ", "/usr/bin/flatpak run ")) or " flatpak run " in low_exec:
                is_flatpak = True
        elif key == "Icon":
            icon = val
        elif key == "Categories":
            categories = [c.strip() for c in val.split(";") if c.strip()]
        elif key == "Name":
            names[""] = val
        elif key.startswith("Name[") and key.endswith("]"):
            names[key[5:-1].strip().lower()] = val
        elif key == "Comment":
            comments[""] = val
        elif key.startswith("Comment[") and key.endswith("]"):
            comments[key[8:-1].strip().lower()] = val

    return _ParsedDesktop(
        desktop_id=path.name,
        path=str(path),
        name=_pick_desktop_localized(names, chain, domain=gettext_domain, locale_tag=locale_tag) or path.stem,
        comment=_pick_desktop_localized(comments, chain, domain=gettext_domain, locale_tag=locale_tag),
        icon=icon,
        categories=tuple(categories),
        exec_line=exec_line,
        is_app=is_app,
        no_display=no_display,
        hidden=hidden,
        is_flatpak=is_flatpak,
    )


def _pick_xml_text(parent: ET.Element, tag: str, chain: Sequence[str]) -> str:
    best_rank: int | None = None
    best_text = ""
    for child in parent.findall(tag):
        txt = " ".join("".join(child.itertext()).split()).strip()
        if not txt:
            continue
        rank = rank_xml_lang(child.attrib.get(_XML_LANG, ""), chain)
        if rank is None:
            continue
        if best_rank is None or rank < best_rank:
            best_rank = rank
            best_text = txt
            if rank == 0:
                break
    return best_text


def _pick_xml_description(parent: ET.Element, chain: Sequence[str]) -> str:
    best_rank: int | None = None
    best_text = ""
    for desc in parent.findall("description"):
        rank = rank_xml_lang(desc.attrib.get(_XML_LANG, ""), chain)
        if rank is None:
            continue
        if best_rank is not None and rank >= best_rank:
            continue
        paras: list[str] = []
        for elem in desc:
            if elem.tag == "p":
                t = " ".join("".join(elem.itertext()).split())
                if t:
                    paras.append(t)
            elif elem.tag in ("ul", "ol"):
                for li in elem.findall("li"):
                    t = " ".join("".join(li.itertext()).split())
                    if t:
                        paras.append(f"• {t}")
        joined = "\n\n".join(paras).strip() or " ".join("".join(desc.itertext()).split())
        if not joined:
            continue
        best_rank = rank
        best_text = joined
        if rank == 0:
            break
    return best_text


def _load_metainfo_index(
    metainfo_dirs: Sequence[pathlib.Path],
    chain: Sequence[str],
) -> dict[str, _AppStreamMeta]:
    """Index local `/usr/share/metainfo/*.xml` files keyed by normalized `.desktop` ID."""
    index: dict[str, _AppStreamMeta] = {}
    for directory in metainfo_dirs:
        if not directory.is_dir():
            continue
        for xml_path in sorted(directory.glob("*.xml")):
            try:
                root = ET.parse(xml_path).getroot()
            except Exception:
                continue
            comp = root if root.tag == "component" else root.find("component")
            if comp is None:
                continue
            dids: list[str] = []
            for lnch in comp.findall("launchable"):
                if lnch.attrib.get("type") == "desktop-id" and lnch.text:
                    did = lnch.text.strip()
                    if did and did not in dids:
                        dids.append(did)
            raw_id = (comp.findtext("id") or "").strip()
            if raw_id:
                cand = raw_id if raw_id.endswith(".desktop") else f"{raw_id}.desktop"
                if cand not in dids:
                    dids.append(cand)
            if not dids:
                continue

            name = _pick_xml_text(comp, "name", chain)
            summary = _pick_xml_text(comp, "summary", chain)
            description = _pick_xml_description(comp, chain)
            developer = ""
            dev_el = comp.find("developer")
            if dev_el is not None:
                developer = _pick_xml_text(dev_el, "name", chain)
            if not developer:
                developer = _pick_xml_text(comp, "developer_name", chain)
            homepage = ""
            for url_el in comp.findall("url"):
                if url_el.attrib.get("type") == "homepage" and url_el.text:
                    homepage = url_el.text.strip()
                    break

            meta = _AppStreamMeta(
                desktop_ids=tuple(dids),
                name=name,
                summary=summary,
                description=description,
                developer=developer,
                homepage=homepage,
            )
            for did in dids:
                index.setdefault(did, meta)
                index.setdefault(did.lower(), meta)
    return index


def _map_desktop_files_to_packages(paths: Sequence[str]) -> dict[str, str]:
    """Batch-resolve `/usr/share/applications/*.desktop` paths to owning Debian package names."""
    if not paths:
        return {}
    try:
        proc = subprocess.run(
            ["/usr/bin/dpkg-query", "-S", *paths],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except OSError:
        return {}

    owned: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if ":" not in line:
            continue
        pkg_part, path_part = line.split(":", 1)
        pkg_name = pkg_part.strip().split(",", 1)[0].strip().split(":", 1)[0].strip()
        fpath = path_part.strip()
        if pkg_name and fpath:
            owned[fpath] = pkg_name
    return owned


def _compute_fast_protected_closure(cache: Any) -> dict[str, str]:
    """Compute `{pkg_name: protected_by}` in ~15ms via BFS over hard Depends/PreDepends of core packages.

    Root core/essential packages map to `""` (direct core component); transitively required
    packages map to the top-level core package name that depends on them.
    """
    protected: dict[str, str] = {}
    queue: deque[tuple[str, str]] = deque()

    for pkg in cache:
        if pkg.installed is None:
            continue
        base = pkg.name.split(":", 1)[0]
        if base in PROTECTED_CORE_PACKAGES or pkg.essential or getattr(pkg, "is_important", False):
            if base not in protected:
                protected[base] = ""
                queue.append((pkg.name, base))

    while queue:
        cur_key, root_core = queue.popleft()
        if cur_key not in cache or cache[cur_key].installed is None:
            continue
        inst = cache[cur_key].installed
        try:
            dep_groups = inst.get_dependencies("PreDepends", "Depends")
        except Exception:
            dep_groups = getattr(inst, "dependencies", ()) or ()
        for group in dep_groups:
            installed_alts: list[str] = []
            for dep in group:
                dname = dep.name
                if dname in cache and cache[dname].installed is not None:
                    installed_alts.append(dname)
            # Only a single-alternative installed dependency is unconditionally mandatory
            if len(installed_alts) == 1:
                dep_key = installed_alts[0]
                dep_base = dep_key.split(":", 1)[0]
                if dep_base not in protected:
                    protected[dep_base] = root_core
                    queue.append((dep_key, root_core))
    return protected


def _extract_pkg_origin(inst_ver: Any) -> str:
    try:
        for origin in getattr(inst_ver, "origins", ()) or ():
            label = (getattr(origin, "label", "") or getattr(origin, "origin", "") or "").strip()
            if label:
                return label
    except Exception:
        pass
    return ""


def _parse_apt_description(raw_desc: str) -> tuple[str, str]:
    text = (raw_desc or "").strip()
    if not text:
        return "", ""
    lines = text.splitlines()
    summary = lines[0].strip()
    body = "\n".join(ln.rstrip() for ln in lines[1:]).strip()
    return summary, body


def _pick_primary_desktop(pkg_name: str, items: list[_ParsedDesktop]) -> _ParsedDesktop:
    """Choose the best primary `.desktop` entry when one package ships multiple desktop files."""
    if len(items) == 1:
        return items[0]
    pkg_low = pkg_name.lower()

    def _score(d: _ParsedDesktop) -> tuple[int, int, str]:
        stem = d.desktop_id[:-8].lower() if d.desktop_id.lower().endswith(".desktop") else d.desktop_id.lower()
        exact = 0 if stem == pkg_low else (1 if stem.endswith(f".{pkg_low}") else 2)
        not_console = 1 if ("console" in stem or "terminal" in stem) else 0
        return (exact, not_console, d.desktop_id.lower())

    return sorted(items, key=_score)[0]


def simulate_removal(
    package_name: str,
    *,
    cache: Any | None = None,
) -> RemovalImpact:
    """Run exact in-memory `python3-apt` removal simulation to enforce the anti-self-destruct guard."""
    pkg_name = (package_name or "").strip()
    if not pkg_name:
        return RemovalImpact(package_name="", is_protected=True, protection_reason=_("Invalid package name."))

    if pkg_name in PROTECTED_CORE_PACKAGES:
        return RemovalImpact(
            package_name=pkg_name,
            is_protected=True,
            protected_by="",
            protection_reason=format_protection_reason(""),
        )

    import apt

    owns_cache = cache is None
    apt_cache: Any | None = None
    try:
        apt_cache = apt.Cache() if owns_cache else cache
        assert apt_cache is not None
        if not owns_cache:
            apt_cache.clear()

        if pkg_name not in apt_cache or apt_cache[pkg_name].installed is None:
            return RemovalImpact(
                package_name=pkg_name,
                is_protected=False,
                error_message=_("Package '%s' is not currently installed.") % pkg_name,
            )

        target_pkg = apt_cache[pkg_name]
        if target_pkg.essential or getattr(target_pkg, "is_important", False):
            return RemovalImpact(
                package_name=pkg_name,
                is_protected=True,
                protected_by="",
                protection_reason=format_protection_reason(""),
            )

        try:
            target_pkg.mark_delete(auto_fix=True, purge=False)
            changes = apt_cache.get_changes()
        except Exception as exc:
            return RemovalImpact(
                package_name=pkg_name,
                is_protected=True,
                protected_by="",
                protection_reason=format_protection_reason(""),
                error_message=str(exc),
            )

        also_removes: list[PackageChange] = []
        freed_bytes = 0
        protected_hit = ""

        for ch in changes:
            if not ch.marked_delete:
                continue
            base = ch.name.split(":", 1)[0]
            inst = ch.installed
            inst_size = int(getattr(inst, "installed_size", 0) or 0) if inst is not None else 0
            inst_ver = str(inst.version) if inst is not None else ""
            freed_bytes += max(0, inst_size)

            if base != pkg_name:
                also_removes.append(PackageChange(name=base, current_version=inst_ver, size_bytes=max(0, inst_size)))
                if not protected_hit and (
                    base in PROTECTED_CORE_PACKAGES or ch.essential or getattr(ch, "is_important", False)
                ):
                    protected_hit = base

        if protected_hit:
            return RemovalImpact(
                package_name=pkg_name,
                is_protected=True,
                protected_by=protected_hit,
                protection_reason=format_protection_reason(protected_hit),
                also_removes=tuple(sorted(also_removes, key=lambda c: c.name)),
                freed_bytes=freed_bytes,
            )

        return RemovalImpact(
            package_name=pkg_name,
            is_protected=False,
            protected_by="",
            protection_reason="",
            also_removes=tuple(sorted(also_removes, key=lambda c: c.name)),
            freed_bytes=freed_bytes,
        )
    finally:
        if apt_cache is not None:
            apt_cache.clear()
            if owns_cache:
                apt_cache.close()


def _build_entry(
    parsed: _ParsedDesktop,
    pkg_name: str,
    apt_cache: Any,
    metainfo: dict[str, _AppStreamMeta],
    protected_map: dict[str, str],
    all_desktop_ids: tuple[str, ...],
) -> SystemAppEntry | None:
    if pkg_name not in apt_cache or apt_cache[pkg_name].installed is None:
        return None

    pkg = apt_cache[pkg_name]
    inst = pkg.installed
    assert inst is not None

    meta = metainfo.get(parsed.desktop_id) or metainfo.get(parsed.desktop_id.lower())
    apt_summary, apt_body = _parse_apt_description(str(getattr(inst, "description", "") or ""))
    if not apt_summary:
        apt_summary = str(getattr(inst, "summary", "") or "").strip()

    name = (parsed.name or (meta.name if meta else "") or pkg_name).strip()
    summary = (parsed.comment or (meta.summary if meta else "") or apt_summary).strip()
    description = ((meta.description if meta else "") or apt_body or apt_summary).strip()
    maintainer = (meta.developer if meta and meta.developer else "") or str(getattr(inst, "record", {}).get("Maintainer", "") or "")
    homepage = (meta.homepage if meta and meta.homepage else "") or str(getattr(inst, "homepage", "") or "")
    section = str(getattr(inst, "section", "") or "")
    origin = _extract_pkg_origin(inst)
    installed_size = max(0, int(getattr(inst, "installed_size", 0) or 0))
    version = str(inst.version)
    arch = str(getattr(inst, "architecture", "") or "")

    is_protected = pkg_name in protected_map
    protected_by = protected_map.get(pkg_name, "")
    protection_reason = format_protection_reason(protected_by) if is_protected else ""

    return SystemAppEntry(
        desktop_id=parsed.desktop_id,
        package_name=pkg_name,
        name=name,
        summary=summary,
        description=description,
        icon_name=parsed.icon,
        version=version,
        architecture=arch,
        installed_size_bytes=installed_size,
        maintainer=maintainer,
        homepage=homepage,
        section=section,
        origin=origin,
        categories=parsed.categories,
        desktop_path=parsed.path,
        has_appstream=meta is not None,
        launchable=bool(parsed.exec_line) and not parsed.hidden,
        is_protected=is_protected,
        protected_by=protected_by,
        protection_reason=protection_reason,
        freed_bytes=installed_size,
        impact_verified=False,
        all_desktop_ids=all_desktop_ids,
    )


def scan_system_apps(
    *,
    desktop_dirs: Sequence[pathlib.Path] | None = None,
    metainfo_dirs: Sequence[pathlib.Path] | None = None,
    locale_tag: str | None = None,
    cache: Any | None = None,
    dpkg_map: dict[str, str] | None = None,
    include_hidden: bool = False,
) -> list[SystemAppEntry]:
    """Scan installed APT desktop applications quickly (<300ms) with core protection tags."""
    d_dirs = list(_DEFAULT_DESKTOP_DIRS) if desktop_dirs is None else [pathlib.Path(d) for d in desktop_dirs]
    m_dirs = list(_DEFAULT_METAINFO_DIRS) if metainfo_dirs is None else [pathlib.Path(d) for d in metainfo_dirs]
    active_locale = locale_tag or detect_locale_tag()
    chain = locale_preference_chain(active_locale)

    parsed_files: list[_ParsedDesktop] = []
    seen_ids: set[str] = set()
    for directory in d_dirs:
        if not directory.is_dir():
            continue
        for desktop_file in sorted(directory.glob("*.desktop")):
            if desktop_file.name in seen_ids:
                continue
            parsed = _parse_desktop_file(desktop_file, chain, locale_tag=active_locale)
            if parsed is None or not parsed.is_app or parsed.is_flatpak:
                continue
            if not include_hidden and (parsed.no_display or parsed.hidden):
                continue
            seen_ids.add(desktop_file.name)
            parsed_files.append(parsed)

    if not parsed_files:
        return []

    owner_map = (
        dict(dpkg_map)
        if dpkg_map is not None
        else _map_desktop_files_to_packages([p.path for p in parsed_files])
    )
    metainfo = _load_metainfo_index(m_dirs, chain)

    by_pkg: dict[str, list[_ParsedDesktop]] = {}
    for parsed in parsed_files:
        pkg_name = owner_map.get(parsed.path) or owner_map.get(parsed.desktop_id)
        if not pkg_name:
            continue
        by_pkg.setdefault(pkg_name, []).append(parsed)

    if not by_pkg:
        return []

    import apt

    owns_cache = cache is None
    apt_cache: Any | None = None
    try:
        apt_cache = apt.Cache() if owns_cache else cache
        assert apt_cache is not None
        protected_map = _compute_fast_protected_closure(apt_cache)

        entries: list[SystemAppEntry] = []
        for pkg_name, items in by_pkg.items():
            primary = _pick_primary_desktop(pkg_name, items)
            all_ids = tuple(sorted(d.desktop_id for d in items))
            entry = _build_entry(primary, pkg_name, apt_cache, metainfo, protected_map, all_ids)
            if entry is not None:
                entries.append(entry)

        entries.sort(key=lambda e: (e.is_protected, e.name.lower(), e.package_name))
        return entries
    finally:
        if owns_cache and apt_cache is not None:
            apt_cache.close()


def inspect_system_app(
    *,
    desktop_id: str | None = None,
    package_name: str | None = None,
    desktop_dirs: Sequence[pathlib.Path] | None = None,
    metainfo_dirs: Sequence[pathlib.Path] | None = None,
    locale_tag: str | None = None,
    cache: Any | None = None,
    dpkg_map: dict[str, str] | None = None,
) -> SystemAppEntry | None:
    """Resolve a single APT app (including `NoDisplay=true` apps) and run exact removal simulation."""
    raw_did = (desktop_id or "").strip()
    raw_pkg = (package_name or "").strip()
    if not raw_did and not raw_pkg:
        return None

    norm_did = ""
    if raw_did:
        base_did = pathlib.Path(raw_did).name
        norm_did = base_did if base_did.endswith(".desktop") else f"{base_did}.desktop"

    d_dirs = list(_DEFAULT_DESKTOP_DIRS) if desktop_dirs is None else [pathlib.Path(d) for d in desktop_dirs]
    m_dirs = list(_DEFAULT_METAINFO_DIRS) if metainfo_dirs is None else [pathlib.Path(d) for d in metainfo_dirs]
    active_locale = locale_tag or detect_locale_tag()
    chain = locale_preference_chain(active_locale)

    import apt

    owns_cache = cache is None
    apt_cache: Any | None = None
    try:
        apt_cache = apt.Cache() if owns_cache else cache
        assert apt_cache is not None
        metainfo = _load_metainfo_index(m_dirs, chain)

        matched_parsed: _ParsedDesktop | None = None
        resolved_pkg = raw_pkg

        if norm_did:
            for directory in d_dirs:
                cand = directory / norm_did
                if cand.is_file():
                    matched_parsed = _parse_desktop_file(cand, chain, locale_tag=active_locale)
                    break
            if matched_parsed is not None and not resolved_pkg:
                if dpkg_map is not None:
                    resolved_pkg = dpkg_map.get(matched_parsed.path) or dpkg_map.get(matched_parsed.desktop_id) or ""
                else:
                    resolved_pkg = _map_desktop_files_to_packages([matched_parsed.path]).get(matched_parsed.path, "")

        # If opened by `--package`, try finding its primary `.desktop` file via `dpkg -L` or desktop_dirs
        if resolved_pkg and matched_parsed is None:
            all_entries = scan_system_apps(
                desktop_dirs=d_dirs,
                metainfo_dirs=m_dirs,
                locale_tag=locale_tag,
                cache=apt_cache,
                dpkg_map=dpkg_map,
                include_hidden=True,
            )
            for item in all_entries:
                if item.package_name == resolved_pkg:
                    impact = simulate_removal(resolved_pkg, cache=apt_cache)
                    return item.with_impact(impact)

        if not resolved_pkg or resolved_pkg not in apt_cache or apt_cache[resolved_pkg].installed is None:
            return None

        protected_map = _compute_fast_protected_closure(apt_cache)
        if matched_parsed is None:
            # Pure APT package without a `.desktop` file: still inspectable via `--package`
            pkg = apt_cache[resolved_pkg]
            inst = pkg.installed
            assert inst is not None
            apt_summary, apt_body = _parse_apt_description(str(getattr(inst, "description", "") or ""))
            entry = SystemAppEntry(
                desktop_id="",
                package_name=resolved_pkg,
                name=resolved_pkg,
                summary=apt_summary or str(getattr(inst, "summary", "") or "").strip(),
                description=apt_body or apt_summary,
                icon_name="package-x-generic-symbolic",
                version=str(inst.version),
                architecture=str(getattr(inst, "architecture", "") or ""),
                installed_size_bytes=max(0, int(getattr(inst, "installed_size", 0) or 0)),
                maintainer=str(getattr(inst, "record", {}).get("Maintainer", "") or ""),
                homepage=str(getattr(inst, "homepage", "") or ""),
                section=str(getattr(inst, "section", "") or ""),
                origin=_extract_pkg_origin(inst),
                launchable=False,
            )
        else:
            entry = _build_entry(
                matched_parsed,
                resolved_pkg,
                apt_cache,
                metainfo,
                protected_map,
                (matched_parsed.desktop_id,),
            )
            if entry is None:
                return None

        impact = simulate_removal(resolved_pkg, cache=apt_cache)
        return entry.with_impact(impact)
    finally:
        if owns_cache and apt_cache is not None:
            apt_cache.close()
