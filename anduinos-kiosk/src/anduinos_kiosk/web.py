"""Web Kiosk launcher with optional automatic full-viewport video maximization.

Supports:
  - Firefox: enables RAM-only stylesheet loading (via runtime policies.json) and
    injects a fenced CSS ``:has(video)`` block into the dedicated Kiosk profile's
    ``chrome/userContent.css`` so HTML5 players (live TV, streaming, CCTV, YouTube)
    fill 100% of the viewport with zero clicks and zero Fullscreen-API gesture blocks.
  - Chrome / Chromium (native or system Flatpak): loads the read-only MV3 extension
    from ``/usr/share/anduinos-kiosk/web-video-fs`` via ``--load-extension`` with
    zero writes to the user's home directory.
"""

from __future__ import annotations

import argparse
import configparser
import os
from pathlib import Path
import re
import shlex
import shutil
import sys

from .config import WEB_BROWSERS, resolve_browser_argv

CSS_BEGIN = "/* BEGIN ANDUINOS-KIOSK-FULLSCREEN-VIDEO */"
CSS_END = "/* END ANDUINOS-KIOSK-FULLSCREEN-VIDEO */"
CSS_FENCE_RE = re.compile(
    re.escape(CSS_BEGIN) + r".*?" + re.escape(CSS_END) + r"\n?",
    re.DOTALL,
)

FULLSCREEN_VIDEO_CSS = f"""{CSS_BEGIN}
html:has(video),
body:has(video) {{
  overflow: hidden !important;
  background: #000 !important;
}}
body:has(video)::before {{
  content: "" !important;
  position: fixed !important;
  inset: 0 !important;
  width: 100vw !important;
  height: 100vh !important;
  background: #000 !important;
  z-index: 2147483646 !important;
  pointer-events: none !important;
}}
*:has(video) {{
  overflow: visible !important;
  transform: none !important;
  filter: none !important;
  perspective: none !important;
  contain: none !important;
  clip: auto !important;
  clip-path: none !important;
  mask: none !important;
  z-index: auto !important;
}}
body:has(video) > *:not(:has(video)):not(video) {{
  visibility: hidden !important;
  opacity: 0 !important;
  pointer-events: none !important;
}}
video:not([hidden]):not([style*="display: none"]):not([style*="display:none"]) {{
  position: fixed !important;
  inset: 0 !important;
  top: 0 !important;
  left: 0 !important;
  right: 0 !important;
  bottom: 0 !important;
  width: 100vw !important;
  height: 100vh !important;
  max-width: 100vw !important;
  max-height: 100vh !important;
  min-width: 100vw !important;
  min-height: 100vh !important;
  margin: 0 !important;
  padding: 0 !important;
  border: 0 !important;
  object-fit: contain !important;
  background: transparent !important;
  z-index: 2147483647 !important;
  visibility: visible !important;
  opacity: 1 !important;
  cursor: none !important;
}}
{CSS_END}
"""

INSTALLED_EXT_DIR = Path("/usr/share/anduinos-kiosk/web-video-fs")
LOCAL_EXT_DIR = Path(__file__).resolve().parents[2] / "data" / "web-video-fs"


def find_web_video_ext_dir() -> Path | None:
    if (INSTALLED_EXT_DIR / "manifest.json").is_file():
        return INSTALLED_EXT_DIR
    if (LOCAL_EXT_DIR / "manifest.json").is_file():
        return LOCAL_EXT_DIR
    return None


def resolve_firefox_profile_dir(home: Path | None = None, *, create: bool = True) -> Path:
    """Resolve the active Firefox profile directory, creating a clean default on first boot."""
    base_home = home if home is not None else Path.home()
    ff_root = base_home / ".mozilla" / "firefox"
    ini_path = ff_root / "profiles.ini"

    if ini_path.is_file():
        cp = configparser.RawConfigParser()
        try:
            cp.read(ini_path, encoding="utf-8")
        except Exception:
            cp = configparser.RawConfigParser()

        # 1. Check [Install*] Default=<relpath>
        for sec in cp.sections():
            if sec.startswith("Install") and cp.has_option(sec, "Default"):
                rel = cp.get(sec, "Default").strip()
                if rel:
                    cand = Path(rel) if Path(rel).is_absolute() else ff_root / rel
                    if cand.is_dir():
                        return cand

        # 2. Check [Profile*] with Default=1, else first [Profile*]
        first_cand: Path | None = None
        for sec in cp.sections():
            if not sec.startswith("Profile") or not cp.has_option(sec, "Path"):
                continue
            raw_path = cp.get(sec, "Path").strip()
            is_rel = cp.get(sec, "IsRelative", fallback="1").strip() != "0"
            cand = (ff_root / raw_path) if is_rel else Path(raw_path)
            if first_cand is None:
                first_cand = cand
            if cp.get(sec, "Default", fallback="0").strip() == "1":
                if create:
                    cand.mkdir(parents=True, exist_ok=True)
                return cand
        if first_cand is not None:
            if create:
                first_cand.mkdir(parents=True, exist_ok=True)
            return first_cand

    default_dir = ff_root / "kiosk.default-release"
    if create:
        default_dir.mkdir(parents=True, exist_ok=True)
        if not ini_path.exists():
            ini_path.write_text(
                "[General]\n"
                "StartWithLastProfile=1\n"
                "Version=2\n\n"
                "[Profile0]\n"
                "Name=default-release\n"
                "IsRelative=1\n"
                "Path=kiosk.default-release\n"
                "Default=1\n",
                encoding="utf-8",
            )
    return default_dir


def sync_firefox_fullscreen_css(profile_dir: Path, *, enabled: bool) -> Path:
    """Write or strip ONLY the fenced fullscreen-video CSS block in userContent.css."""
    chrome_dir = profile_dir / "chrome"
    css_path = chrome_dir / "userContent.css"
    existing = css_path.read_text(encoding="utf-8") if css_path.is_file() else ""
    stripped = CSS_FENCE_RE.sub("", existing).rstrip()

    if enabled:
        chrome_dir.mkdir(parents=True, exist_ok=True)
        body = f"{stripped}\n\n{FULLSCREEN_VIDEO_CSS}" if stripped else FULLSCREEN_VIDEO_CSS
        css_path.write_text(body, encoding="utf-8")
    elif css_path.is_file():
        css_path.write_text((stripped + "\n") if stripped else "", encoding="utf-8")
    return css_path


def build_web_launch_argv(
    browser: str,
    url: str,
    *,
    fullscreen_video: bool = False,
    home: Path | None = None,
    ext_dir: Path | None = None,
    prepare_profile: bool = True,
) -> list[str]:
    """Build concrete browser exec argv, preparing Firefox CSS or Chromium extension flags."""
    b = browser if browser in WEB_BROWSERS else "firefox"
    target_url = url.strip() or "about:blank"

    if b == "firefox":
        if fullscreen_video:
            prof = resolve_firefox_profile_dir(home=home, create=prepare_profile)
            if prepare_profile:
                sync_firefox_fullscreen_css(prof, enabled=True)
            return ["firefox", "--kiosk", "--profile", str(prof), target_url]
        return resolve_browser_argv("firefox", target_url)

    # Chrome / Chromium
    argv = resolve_browser_argv(b, target_url)
    if not fullscreen_video:
        return argv

    resolved_ext = ext_dir if ext_dir is not None else find_web_video_ext_dir()
    if resolved_ext is None:
        return argv

    ext_flag = f"--load-extension={resolved_ext}"
    if argv and argv[0] == "flatpak" and len(argv) >= 3 and argv[1] == "run":
        # Flatpak sandbox requires read-only filesystem grant before app ID
        return ["flatpak", "run", f"--filesystem={resolved_ext}:ro", argv[2], *argv[3:-1], ext_flag, argv[-1]]
    return [*argv[:-1], ext_flag, argv[-1]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="anduinos-kiosk-web",
        description="Launch a fullscreen Kiosk browser with optional automatic webpage video maximization.",
    )
    parser.add_argument(
        "--browser",
        default="firefox",
        choices=WEB_BROWSERS,
        help="Browser engine to launch (default: firefox).",
    )
    parser.add_argument(
        "--fullscreen-video",
        action="store_true",
        help="Automatically maximize the webpage's HTML5 video player to fill the entire screen.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the resolved browser command without launching it.",
    )
    parser.add_argument("url", help="Target http:// or https:// URL to open.")
    args = parser.parse_args(argv)

    cmd = build_web_launch_argv(
        args.browser,
        args.url,
        fullscreen_video=args.fullscreen_video,
        prepare_profile=not args.dry_run,
    )
    if args.dry_run:
        print(shlex.join(cmd))
        return 0

    binary = shutil.which(cmd[0])
    if not binary:
        print(f"anduinos-kiosk-web: executable not found: {cmd[0]}", file=sys.stderr)
        return 1
    os.execvp(binary, cmd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
