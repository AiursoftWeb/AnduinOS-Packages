"""Incremental local AppStream XML.gz parser + SQLite FTS5 catalog for App Center."""

from __future__ import annotations

from collections.abc import Sequence
import gzip
import json
import pathlib
import re
import sqlite3
import threading
import xml.etree.ElementTree as ET

from .flatpak_env import AppStreamSource
from .i18n import detect_locale_tag, locale_preference_chain, rank_xml_lang
from .models import AppEntry, CATEGORY_MAP, CURATED_CATEGORY_BOOST

_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
_SCHEMA_VERSION = "4"
_FTS_TOKEN_RE = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)
_KW_SPLIT_RE = re.compile(r"[;；,，]+")


def _pick_localized_text(parent: ET.Element, tag: str, chain: Sequence[str]) -> str:
    best_rank: int | None = None
    best_text = ""
    for child in parent.findall(tag):
        txt = "".join(child.itertext()).strip()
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


def _pick_description(parent: ET.Element, chain: Sequence[str]) -> str:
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


def _resolve_icon(icons_dir: pathlib.Path | None, app_id: str, comp: ET.Element) -> str:
    if not icons_dir:
        return ""
    cached_names = [
        icon.text.strip()
        for icon in comp.findall("icon")
        if icon.attrib.get("type") == "cached" and icon.text
    ]
    cached_names.append(f"{app_id}.png")
    for size in ("128x128", "64x64"):
        size_dir = icons_dir / size
        if not size_dir.is_dir():
            continue
        for fname in cached_names:
            p = size_dir / fname
            if p.is_file():
                return str(p)
    return ""


def _extract_screenshots(comp: ET.Element) -> tuple[str, list[str]]:
    thumbs: list[str] = []
    for shot in comp.findall("./screenshots/screenshot"):
        best_thumb = ""
        best_full = ""
        for img in shot.findall("image"):
            url = (img.text or "").strip()
            if not url.startswith("http"):
                continue
            itype = img.attrib.get("type", "")
            try:
                width = int(img.attrib.get("width", "0") or "0")
            except ValueError:
                width = 0
            if itype == "source" or "_orig." in url:
                if not best_full:
                    best_full = url
            elif 600 <= width <= 900 or "_752x" in url:
                best_thumb = url
            elif not best_thumb:
                best_thumb = url
        chosen = best_thumb or best_full
        if chosen:
            thumbs.append(chosen)
        if len(thumbs) >= 5:
            break
    return (thumbs[0] if thumbs else ""), thumbs


def _extract_localized_keywords(comp: ET.Element, chain: Sequence[str]) -> list[str]:
    """Extract keywords matching the active locale chain plus default English (ignoring other languages)."""
    matched_by_rank: list[tuple[int, str]] = []
    for kw_group in comp.findall("keywords"):
        group_lang = kw_group.attrib.get(_XML_LANG, "")
        for kw_elem in kw_group.findall("keyword"):
            raw = (kw_elem.text or "").strip()
            if not raw:
                continue
            lang = kw_elem.attrib.get(_XML_LANG, group_lang)
            rank = rank_xml_lang(lang, chain)
            if rank is None:
                continue
            for piece in _KW_SPLIT_RE.split(raw):
                piece = piece.strip()
                if piece:
                    matched_by_rank.append((rank, piece))

    matched_by_rank.sort(key=lambda item: item[0])
    out: list[str] = []
    seen: set[str] = set()
    for _rank, kw in matched_by_rank:
        key = kw.lower()
        if key not in seen:
            seen.add(key)
            out.append(kw)
            if len(out) >= 40:
                break
    return out


def _compute_sources_signature(sources: Sequence[AppStreamSource], locale_tag: str) -> str:
    parts = [f"v={_SCHEMA_VERSION}", f"loc={locale_tag}"]
    for src in sources:
        try:
            st = src.xml_path.stat()
            parts.append(f"{src.remote_name}:{src.scope}:{src.xml_path}:{st.st_size}:{int(st.st_mtime)}")
        except OSError:
            continue
    return "|".join(parts)


class AppStreamCatalog:
    """Thread-safe local AppStream catalog backed by SQLite WAL + FTS5."""

    def __init__(self, db_path: pathlib.Path, *, locale_tag: str | None = None) -> None:
        self.db_path = pathlib.Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.locale_tag = locale_tag or detect_locale_tag()
        self.locale_chain = locale_preference_chain(self.locale_tag)
        self.apps: dict[str, AppEntry] = {}
        self._keywords_by_id: dict[str, str] = {}
        self.last_rebuilt: bool = False
        self._lock = threading.Lock()

    def _remove_db_files(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            p = pathlib.Path(f"{self.db_path}{suffix}")
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass

    def ensure_loaded(self, sources: Sequence[AppStreamSource]) -> int:
        """Load apps from SQLite cache, self-healing corrupted DBs and rebuilding only on change."""
        if not sources:
            with self._lock:
                self.apps.clear()
                self._keywords_by_id.clear()
                self.last_rebuilt = False
            return 0

        sig = _compute_sources_signature(sources, self.locale_tag)
        with self._lock:
            for attempt in range(2):
                conn: sqlite3.Connection | None = None
                try:
                    conn = sqlite3.connect(str(self.db_path))
                    conn.execute("PRAGMA journal_mode=WAL;")
                    conn.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
                    row = conn.execute("SELECT v FROM meta WHERE k='sig'").fetchone()
                    if row and row[0] == sig:
                        self._load_from_db(conn)
                        if self.apps:
                            self.last_rebuilt = False
                            return len(self.apps)
                    self._rebuild_db(conn, sources, sig)
                    self._load_from_db(conn)
                    self.last_rebuilt = True
                    return len(self.apps)
                except sqlite3.DatabaseError:
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
                        conn = None
                    if attempt == 0:
                        self._remove_db_files()
                        continue
                    raise
                finally:
                    if conn is not None:
                        conn.close()
        return len(self.apps)

    def _rebuild_db(
        self,
        conn: sqlite3.Connection,
        sources: Sequence[AppStreamSource],
        sig: str,
    ) -> None:
        conn.execute("PRAGMA synchronous=OFF;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("DROP TABLE IF EXISTS apps")
        conn.execute("DROP TABLE IF EXISTS apps_fts")
        conn.execute(
            """CREATE TABLE apps (
                app_id TEXT PRIMARY KEY,
                name TEXT,
                summary TEXT,
                description TEXT,
                developer TEXT,
                license TEXT,
                homepage TEXT,
                version TEXT,
                release_date TEXT,
                verified INTEGER,
                verified_by TEXT,
                remote_name TEXT,
                categories TEXT,
                icon_path TEXT,
                thumb_url TEXT,
                screenshots TEXT,
                keywords TEXT
            )"""
        )
        conn.execute(
            """CREATE VIRTUAL TABLE apps_fts USING fts5(
                app_id UNINDEXED,
                name,
                summary,
                keywords,
                developer,
                tokenize='unicode61'
            )"""
        )

        rows: list[tuple] = []
        fts_rows: list[tuple] = []
        seen_ids: set[str] = set()
        en_chain = ("",)

        for src in sources:
            try:
                opener = gzip.open if src.xml_path.suffix == ".gz" else open
                with opener(src.xml_path, "rb") as stream:
                    for _ev, elem in ET.iterparse(stream, events=("end",)):
                        if elem.tag != "component":
                            continue
                        if elem.attrib.get("type", "") not in ("desktop", "desktop-application"):
                            elem.clear()
                            continue
                        raw_id = (elem.findtext("id") or "").strip()
                        if not raw_id:
                            elem.clear()
                            continue
                        app_id = raw_id[:-8] if raw_id.endswith(".desktop") else raw_id
                        if app_id in seen_ids:
                            elem.clear()
                            continue
                        seen_ids.add(app_id)

                        name = _pick_localized_text(elem, "name", self.locale_chain) or app_id.split(".")[-1]
                        en_name = _pick_localized_text(elem, "name", en_chain)
                        summary = _pick_localized_text(elem, "summary", self.locale_chain)
                        en_summary = _pick_localized_text(elem, "summary", en_chain)
                        description = _pick_description(elem, self.locale_chain)

                        developer = ""
                        dev_elem = elem.find("developer")
                        if dev_elem is not None:
                            developer = _pick_localized_text(dev_elem, "name", en_chain) or _pick_localized_text(
                                dev_elem, "name", self.locale_chain
                            )
                        if not developer:
                            developer = _pick_localized_text(elem, "developer_name", en_chain) or _pick_localized_text(
                                elem, "developer_name", self.locale_chain
                            )

                        lic = (elem.findtext("project_license") or "").strip()
                        homepage = ""
                        for url_elem in elem.findall("url"):
                            if url_elem.attrib.get("type") == "homepage" and url_elem.text:
                                homepage = url_elem.text.strip()
                                break

                        rel = elem.find("./releases/release")
                        version = rel.attrib.get("version", "") if rel is not None else ""
                        release_date = rel.attrib.get("date", "") if rel is not None else ""

                        custom = {
                            v.attrib.get("key", ""): (v.text or "").strip()
                            for v in elem.findall("./custom/value")
                        }
                        verified = 1 if custom.get("flathub::verification::verified") == "true" else 0
                        verified_by = (
                            custom.get("flathub::verification::website")
                            or custom.get("flathub::verification::login_name")
                            or ""
                        )

                        cats = [c.text.strip() for c in elem.findall("./categories/category") if c.text]
                        kws = _extract_localized_keywords(elem, self.locale_chain)
                        if en_name and en_name != name:
                            kws.append(en_name)
                        kws.append(app_id)
                        kw_blob = " ".join(kws)

                        icon_path = _resolve_icon(src.icons_dir, app_id, elem)
                        thumb_url, shots = _extract_screenshots(elem)

                        rows.append(
                            (
                                app_id,
                                name,
                                summary,
                                description,
                                developer,
                                lic,
                                homepage,
                                version,
                                release_date,
                                verified,
                                verified_by,
                                src.remote_name,
                                json.dumps(cats),
                                icon_path,
                                thumb_url,
                                json.dumps(shots),
                                kw_blob,
                            )
                        )
                        fts_summary = f"{summary} {en_summary}" if (en_summary and en_summary != summary) else summary
                        fts_name = f"{name} {en_name}" if (en_name and en_name != name) else name
                        fts_rows.append((app_id, fts_name, fts_summary, kw_blob, developer))
                        elem.clear()
            except Exception:
                continue

        conn.executemany(
            "INSERT OR REPLACE INTO apps VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        conn.executemany("INSERT INTO apps_fts VALUES (?,?,?,?,?)", fts_rows)
        conn.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('sig', ?)", (sig,))
        conn.commit()

    def _load_from_db(self, conn: sqlite3.Connection) -> None:
        self.apps.clear()
        self._keywords_by_id.clear()
        cur = conn.execute(
            "SELECT app_id, name, summary, description, developer, license, homepage, "
            "version, release_date, verified, verified_by, remote_name, categories, "
            "icon_path, thumb_url, screenshots, keywords FROM apps"
        )
        for r in cur:
            self.apps[r[0]] = AppEntry(
                app_id=r[0],
                name=r[1],
                summary=r[2],
                description=r[3],
                developer=r[4],
                license=r[5],
                homepage=r[6],
                version=r[7],
                release_date=r[8],
                verified=bool(r[9]),
                verified_by=r[10],
                remote_name=r[11] or "flathub",
                categories=json.loads(r[12] or "[]"),
                icon_path=r[13] or "",
                thumb_url=r[14] or "",
                screenshots=json.loads(r[15] or "[]"),
            )
            self._keywords_by_id[r[0]] = (r[16] or "").lower()

    def get_by_ids(self, app_ids: Sequence[str]) -> list[AppEntry]:
        """Return catalog AppEntries matching `app_ids` in order, filtering out missing IDs."""
        out: list[AppEntry] = []
        seen: set[str] = set()
        for aid in app_ids:
            app = self.apps.get(aid)
            if app is not None and aid not in seen:
                out.append(app)
                seen.add(aid)
        return out

    def get_category_apps(
        self,
        cat_key: str,
        *,
        live_order: Sequence[str] | None = None,
        limit: int = 36,
    ) -> list[AppEntry]:
        if live_order:
            live = self.get_by_ids(live_order)
            if live:
                return live[:limit]
        tags = set(CATEGORY_MAP.get(cat_key, ()))
        boosted = self.get_by_ids(CURATED_CATEGORY_BOOST.get(cat_key, ()))
        seen = {a.app_id for a in boosted}
        rest = [
            a
            for a in self.apps.values()
            if a.app_id not in seen and any(c in tags for c in a.categories)
        ]
        rest.sort(key=lambda a: (-a.monthly_installs, not a.verified, not bool(a.icon_path), a.name.lower()))
        return (boosted + rest)[:limit]

    def search(self, query: str, *, limit: int = 48) -> list[AppEntry]:
        """Search apps via SQLite FTS5 prefix tokens with safe substring fallback."""
        q = (query or "").strip()
        if not q:
            return []

        tokens = [_FTS_TOKEN_RE.sub("", t) for t in q.split()]
        tokens = [t for t in tokens if t]
        results: list[AppEntry] = []
        seen: set[str] = set()

        if tokens and self.db_path.is_file():
            # Quote each token safely before prefix wildcard so FTS5 operators cannot error
            fts_query = " AND ".join(f'"{t}"*' for t in tokens)
            try:
                with self._lock:
                    conn = sqlite3.connect(str(self.db_path))
                    try:
                        cur = conn.execute(
                            "SELECT app_id FROM apps_fts WHERE apps_fts MATCH ? LIMIT ?",
                            (fts_query, limit * 2),
                        )
                        for (aid,) in cur:
                            app = self.apps.get(aid)
                            if app is not None and aid not in seen:
                                results.append(app)
                                seen.add(aid)
                    finally:
                        conn.close()
            except sqlite3.Error:
                pass

        if len(results) < 12:
            ql = q.lower()
            for app in self.apps.values():
                if app.app_id in seen:
                    continue
                if (
                    ql in app.name.lower()
                    or ql in app.summary.lower()
                    or ql in app.app_id.lower()
                    or ql in self._keywords_by_id.get(app.app_id, "")
                    or ql in app.developer.lower()
                ):
                    results.append(app)
                    seen.add(app.app_id)
                    if len(results) >= limit:
                        break

        ql = q.lower()
        results.sort(
            key=lambda a: (
                0 if a.name.lower() == ql else (1 if a.name.lower().startswith(ql) else 2),
                -a.monthly_installs,
                not a.verified,
                not a.installed,
                a.name.lower(),
            )
        )
        return results[:limit]
