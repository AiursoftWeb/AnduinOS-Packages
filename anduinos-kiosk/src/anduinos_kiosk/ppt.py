"""Non-mutating presentation kiosk runner (LibreOffice Impress) for .pptx / .ppsx / .odp."""

from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile

P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
PRES_PROPS_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/presProps"
PRES_PROPS_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presProps+xml"

ODF_OFFICE_NS = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
ODF_PRES_NS = "urn:oasis:names:tc:opendocument:xmlns:presentation:1.0"
ODF_STYLE_NS = "urn:oasis:names:tc:opendocument:xmlns:style:1.0"
ODF_DRAW_NS = "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"
ODF_CONFIG_NS = "urn:oasis:names:tc:opendocument:xmlns:config:1.0"


def _register_original_namespaces(xml_bytes: bytes) -> None:
    """Register all namespace prefixes declared in *xml_bytes* so ElementTree preserves them."""
    try:
        for _event, (prefix, uri) in ET.iterparse(io.BytesIO(xml_bytes), events=("start-ns",)):
            ET.register_namespace(prefix or "", uri)
    except ET.ParseError:
        pass


def _serialize_xml(root: ET.Element) -> bytes:
    buf = io.BytesIO()
    ET.ElementTree(root).write(buf, encoding="utf-8", xml_declaration=True)
    return buf.getvalue()


def _patch_pptx_pres_props(raw: bytes | None, *, loop: bool, use_timings: bool) -> bytes:
    ET.register_namespace("p", P_NS)
    ET.register_namespace("a", A_NS)
    ET.register_namespace("r", R_NS)
    if raw:
        _register_original_namespaces(raw)
        root = ET.fromstring(raw)
    else:
        root = ET.Element(f"{{{P_NS}}}presentationPr")

    show_pr = root.find(f"{{{P_NS}}}showPr")
    if show_pr is None:
        show_pr = ET.Element(f"{{{P_NS}}}showPr")
        root.insert(0, show_pr)

    show_pr.set("loop", "1" if loop else "0")
    if use_timings:
        show_pr.set("useTimings", "1")
    show_pr.set("showNarration", show_pr.get("showNarration", "1"))

    # Remove conflicting presentation mode children before setting <p:kiosk restart="0"/>
    for tag in ("present", "browse", "kiosk"):
        for existing in list(show_pr.findall(f"{{{P_NS}}}{tag}")):
            show_pr.remove(existing)
    if loop:
        kiosk_el = ET.Element(f"{{{P_NS}}}kiosk")
        kiosk_el.set("restart", "0")
        show_pr.insert(0, kiosk_el)
    else:
        show_pr.insert(0, ET.Element(f"{{{P_NS}}}present"))

    return _serialize_xml(root)


def _patch_pptx_slide_xml(raw: bytes, *, seconds: int) -> bytes:
    ET.register_namespace("p", P_NS)
    ET.register_namespace("a", A_NS)
    ET.register_namespace("r", R_NS)
    _register_original_namespaces(raw)
    root = ET.fromstring(raw)

    adv_ms = str(max(1, int(seconds)) * 1000)
    trans = root.find(f"{{{P_NS}}}transition")
    if trans is None:
        trans = ET.Element(f"{{{P_NS}}}transition")
        # ECMA-376 CT_Slide order: cSld, clrMapOvr?, transition?, timing?, extLst?
        insert_idx = 0
        for idx, child in enumerate(list(root)):
            if child.tag in (f"{{{P_NS}}}cSld", f"{{{P_NS}}}clrMapOvr"):
                insert_idx = idx + 1
        root.insert(insert_idx, trans)

    trans.set("advClick", "0")
    trans.set("advTm", adv_ms)
    return _serialize_xml(root)


def _ensure_pptx_pres_props_rels(rels_raw: bytes) -> bytes:
    ET.register_namespace("", PKG_RELS_NS)
    _register_original_namespaces(rels_raw)
    root = ET.fromstring(rels_raw)
    used_ids: set[str] = set()
    for rel in root.findall(f"{{{PKG_RELS_NS}}}Relationship"):
        used_ids.add(rel.get("Id", ""))
        if rel.get("Type") == PRES_PROPS_REL_TYPE:
            return rels_raw
    rid_num = 1
    while f"rId{rid_num}" in used_ids:
        rid_num += 1
    rel = ET.SubElement(root, f"{{{PKG_RELS_NS}}}Relationship")
    rel.set("Id", f"rId{rid_num}")
    rel.set("Type", PRES_PROPS_REL_TYPE)
    rel.set("Target", "presProps.xml")
    return _serialize_xml(root)


def _ensure_pptx_pres_props_content_type(ct_raw: bytes) -> bytes:
    ET.register_namespace("", CT_NS)
    _register_original_namespaces(ct_raw)
    root = ET.fromstring(ct_raw)
    for ov in root.findall(f"{{{CT_NS}}}Override"):
        if ov.get("PartName") == "/ppt/presProps.xml":
            return ct_raw
    ov = ET.SubElement(root, f"{{{CT_NS}}}Override")
    ov.set("PartName", "/ppt/presProps.xml")
    ov.set("ContentType", PRES_PROPS_CONTENT_TYPE)
    return _serialize_xml(root)


def patch_pptx(src: Path, dst: Path, *, seconds: int, loop: bool) -> Path:
    """Write a non-mutating copy of *src* (.pptx/.ppsx) with kiosk loop and slide timings injected."""
    slide_re = re.compile(r"^ppt/slides/slide\d+\.xml$")
    dst.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        names = set(zin.namelist())
        has_pres_props = "ppt/presProps.xml" in names
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "ppt/presProps.xml":
                data = _patch_pptx_pres_props(data, loop=loop, use_timings=seconds > 0)
            elif seconds > 0 and slide_re.match(item.filename):
                data = _patch_pptx_slide_xml(data, seconds=seconds)
            elif not has_pres_props and item.filename == "ppt/_rels/presentation.xml.rels":
                data = _ensure_pptx_pres_props_rels(data)
            elif not has_pres_props and item.filename == "[Content_Types].xml":
                data = _ensure_pptx_pres_props_content_type(data)
            zout.writestr(item, data)
        if not has_pres_props:
            zout.writestr(
                "ppt/presProps.xml",
                _patch_pptx_pres_props(None, loop=loop, use_timings=seconds > 0),
            )
    return dst


def _patch_odp_content_xml(raw: bytes, *, seconds: int, loop: bool) -> bytes:
    _register_original_namespaces(raw)
    ET.register_namespace("office", ODF_OFFICE_NS)
    ET.register_namespace("presentation", ODF_PRES_NS)
    ET.register_namespace("style", ODF_STYLE_NS)
    ET.register_namespace("draw", ODF_DRAW_NS)
    root = ET.fromstring(raw)

    # 1. Inject automatic slide transition duration on drawing-page styles & ensure every draw:page uses one
    if seconds > 0:
        duration_iso = f"PT{max(1, int(seconds))}S"
        auto_styles = root.find(f"{{{ODF_OFFICE_NS}}}automatic-styles")
        if auto_styles is None:
            auto_styles = ET.Element(f"{{{ODF_OFFICE_NS}}}automatic-styles")
            root.insert(0, auto_styles)

        dp_styles: dict[str, ET.Element] = {}
        for st in auto_styles.findall(f"{{{ODF_STYLE_NS}}}style"):
            if st.get(f"{{{ODF_STYLE_NS}}}family") == "drawing-page":
                sname = st.get(f"{{{ODF_STYLE_NS}}}name", "")
                dp_styles[sname] = st
                props = st.find(f"{{{ODF_STYLE_NS}}}drawing-page-properties")
                if props is None:
                    props = ET.SubElement(st, f"{{{ODF_STYLE_NS}}}drawing-page-properties")
                props.set(f"{{{ODF_PRES_NS}}}transition-type", "automatic")
                props.set(f"{{{ODF_PRES_NS}}}duration", duration_iso)

        # Ensure pages lacking a drawing-page style get a synthesized automatic style
        kiosk_style_name = "kiosk_dp_auto"
        needs_synth = False
        pres_body = root.find(f"{{{ODF_OFFICE_NS}}}body/{{{ODF_OFFICE_NS}}}presentation")
        if pres_body is not None:
            for page in pres_body.findall(f"{{{ODF_DRAW_NS}}}page"):
                sname = page.get(f"{{{ODF_DRAW_NS}}}style-name", "")
                if not sname or sname not in dp_styles:
                    page.set(f"{{{ODF_DRAW_NS}}}style-name", kiosk_style_name)
                    needs_synth = True
        if needs_synth and kiosk_style_name not in dp_styles:
            st = ET.SubElement(auto_styles, f"{{{ODF_STYLE_NS}}}style")
            st.set(f"{{{ODF_STYLE_NS}}}name", kiosk_style_name)
            st.set(f"{{{ODF_STYLE_NS}}}family", "drawing-page")
            props = ET.SubElement(st, f"{{{ODF_STYLE_NS}}}drawing-page-properties")
            props.set(f"{{{ODF_PRES_NS}}}transition-type", "automatic")
            props.set(f"{{{ODF_PRES_NS}}}duration", duration_iso)

    # 2. Set presentation:settings endless + 0s pause + fullscreen in office:presentation
    pres_body = root.find(f"{{{ODF_OFFICE_NS}}}body/{{{ODF_OFFICE_NS}}}presentation")
    if pres_body is not None:
        settings_el = pres_body.find(f"{{{ODF_PRES_NS}}}settings")
        if settings_el is None:
            settings_el = ET.SubElement(pres_body, f"{{{ODF_PRES_NS}}}settings")
        settings_el.set(f"{{{ODF_PRES_NS}}}full-screen", "true")
        settings_el.set(f"{{{ODF_PRES_NS}}}endless", "true" if loop else "false")
        settings_el.set(f"{{{ODF_PRES_NS}}}pause", "PT0S")
        if seconds > 0:
            settings_el.set(f"{{{ODF_PRES_NS}}}force-manual", "false")

    return _serialize_xml(root)


def patch_odp(src: Path, dst: Path, *, seconds: int, loop: bool) -> Path:
    """Write a non-mutating copy of *src* (.odp) with endless loop and slide timings injected."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "content.xml":
                data = _patch_odp_content_xml(data, seconds=seconds, loop=loop)
            # Keep ODF uncompressed mimetype header compliant
            if item.filename == "mimetype":
                zout.writestr(item, data, compress_type=zipfile.ZIP_STORED)
            else:
                zout.writestr(item, data)
    return dst


def resolve_libreoffice_argv(deck_path: Path) -> list[str]:
    """Build the LibreOffice Impress --show command for native APT or system Flatpak."""
    for bin_name in ("libreoffice", "soffice"):
        found = shutil.which(bin_name)
        if found:
            return [found, "--norestore", "--nologo", "--show", str(deck_path)]
    if shutil.which("flatpak"):
        chk = subprocess.run(
            ["flatpak", "info", "org.libreoffice.LibreOffice"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if chk.returncode == 0:
            return [
                "flatpak",
                "run",
                "--file-forwarding",
                "org.libreoffice.LibreOffice",
                "--norestore",
                "--nologo",
                "--show",
                "@@",
                str(deck_path),
                "@@",
            ]
    raise FileNotFoundError(
        "LibreOffice Impress is not installed. Install libreoffice-impress (apt) or org.libreoffice.LibreOffice (Flatpak)."
    )


def _convert_to_odp(src: Path, work_dir: Path) -> Path:
    """Convert .pptx/.ppsx/.ppt to LibreOffice's native .odp so Impress honors timings and 0s loop."""
    lo_bin = shutil.which("libreoffice") or shutil.which("soffice")
    if lo_bin:
        profile_dir = work_dir / "lo-convert-profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            lo_bin,
            f"-env:UserInstallation=file://{profile_dir}",
            "--headless",
            "--norestore",
            "--nologo",
            "--convert-to",
            "odp",
            "--outdir",
            str(work_dir),
            str(src),
        ]
    elif shutil.which("flatpak"):
        cmd = [
            "flatpak",
            "run",
            "--file-forwarding",
            "org.libreoffice.LibreOffice",
            "--headless",
            "--norestore",
            "--nologo",
            "--convert-to",
            "odp",
            "--outdir",
            "@@",
            str(work_dir),
            "@@",
            "@@",
            str(src),
            "@@",
        ]
    else:
        raise FileNotFoundError(
            "LibreOffice Impress is not installed. Install libreoffice-impress (apt) or org.libreoffice.LibreOffice (Flatpak)."
        )

    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    converted = work_dir / f"{src.stem}.odp"
    if not converted.is_file():
        candidates = sorted(work_dir.glob("*.odp"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not candidates:
            raise RuntimeError(f"LibreOffice did not produce an .odp file for {src}")
        converted = candidates[0]
    return converted


def prepare_presentation_copy(
    src: Path,
    *,
    seconds: int,
    loop: bool,
    work_dir: Path | None = None,
) -> Path:
    """Prepare a non-mutating runtime copy of *src* with loop & slide-duration XML injected.

    LibreOffice Impress reliably enforces automatic slide advance and zero-pause endless looping
    in its native ODF (.odp) representation; .pptx/.ppsx/.ppt inputs are therefore converted to a
    volatile .odp copy in *work_dir* (preserving animations, media, and original source file) before
    injecting ODF timings and loop settings.
    """
    src_resolved = src.expanduser().resolve()
    if not src_resolved.is_file():
        raise FileNotFoundError(f"Presentation file not found: {src_resolved}")

    suffix = src_resolved.suffix.lower()
    if work_dir is None:
        cache_base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        work_dir = cache_base / "anduinos-kiosk-ppt"
    work_dir.mkdir(parents=True, exist_ok=True)

    if suffix == ".odp":
        return patch_odp(src_resolved, work_dir / "deck.odp", seconds=seconds, loop=loop)

    if suffix in (".pptx", ".ppsx", ".ppt"):
        conv_dir = work_dir / "converted"
        conv_dir.mkdir(parents=True, exist_ok=True)
        converted_odp = _convert_to_odp(src_resolved, conv_dir)
        return patch_odp(converted_odp, work_dir / "deck.odp", seconds=seconds, loop=loop)

    dst = work_dir / f"deck{suffix or '.odp'}"
    shutil.copy2(src_resolved, dst)
    return dst


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="anduinos-kiosk-ppt",
        description="Launch a PowerPoint (.pptx/.ppsx) or ODP presentation in looping fullscreen Kiosk mode via LibreOffice Impress without modifying the source file.",
    )
    parser.add_argument(
        "--seconds",
        type=int,
        default=8,
        help="Seconds per slide (0 keeps the presentation's built-in timings; default: 8).",
    )
    loop_grp = parser.add_mutually_exclusive_group()
    loop_grp.add_argument("--loop", dest="loop", action="store_true", default=True, help="Loop presentation continuously (default).")
    loop_grp.add_argument("--no-loop", dest="loop", action="store_false", help="Play presentation once without looping.")
    parser.add_argument("--dry-run", action="store_true", help="Prepare patched copy and print LibreOffice argv as JSON without executing.")
    parser.add_argument("presentation", help="Path to the .pptx, .ppsx, .odp, or .ppt presentation file.")

    args = parser.parse_args(argv)
    if args.seconds < 0:
        parser.error("--seconds must be >= 0")

    try:
        deck_copy = prepare_presentation_copy(
            Path(args.presentation),
            seconds=args.seconds,
            loop=args.loop,
        )
        cmd = resolve_libreoffice_argv(deck_copy)
    except (OSError, ValueError, zipfile.BadZipFile, ET.ParseError) as exc:
        print(f"anduinos-kiosk-ppt: {exc}", file=sys.stderr)
        return 1

    if args.dry_run:
        print(json.dumps({"deck": str(deck_copy), "command": cmd}))
        return 0

    # Ensure LibreOffice uses native GTK3 Wayland VCL inside Wayland Kiosk sessions
    if os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("SAL_USE_VCLPLUGIN"):
        os.environ["SAL_USE_VCLPLUGIN"] = "gtk3"

    os.execvp(cmd[0], cmd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
