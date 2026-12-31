"""Native slideshow data loaded from the historical AnduinOS presentation."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path


SLIDE_ORDER = ("welcome", "build", "apps", "gaming", "privacy", "root", "support")
PRO_SLIDE_KEYS = ("pro_encryption", "pro_recovery", "pro_offline", "pro_wallpapers")
SLIDE_IMAGES = {
    "welcome": "welcome.png",
    "pro_encryption": "pro_encryption.png",
    "pro_recovery": "pro_recovery.png",
    "pro_offline": "pro_offline.png",
    "pro_wallpapers": "pro_wallpapers.png",
    "build": "jb.png",
    "apps": "st.png",
    "gaming": "gaming.png",
    "privacy": "pv.png",
    "root": "sc.png",
    "support": "welcome.png",
}


@dataclass(frozen=True)
class Slide:
    key: str
    title: str
    body: str
    image: Path
    paragraphs_markup: tuple[str, ...] = ()


class _SlideParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.capture: str | None = None
        self.buffer: list[str] = []
        self.title = ""
        self.paragraphs: list[str] = []
        self.markup: list[str] = []
        self.paragraphs_markup: list[str] = []
        self._open_link = False

    def handle_starttag(self, tag, attrs):
        if tag in {"h1", "p"}:
            self.capture = tag
            self.buffer = []
            self.markup = []
            self._open_link = False
        elif self.capture and tag in {"strong", "em"}:
            self.markup.append("<b>" if tag == "strong" else "<i>")
        elif self.capture and tag == "a" and not self._open_link:
            href = dict(attrs).get("href", "").strip()
            if href.startswith(("https://", "http://")):
                self._open_link = True
                self.markup.append(f'<a href="{html.escape(href, quote=True)}">')

    def handle_endtag(self, tag):
        if self.capture and tag in {"strong", "em"}:
            self.markup.append("</b>" if tag == "strong" else "</i>")
        elif self.capture and tag == "a" and self._open_link:
            self.markup.append("</a>")
            self._open_link = False
        if tag != self.capture:
            return
        if self._open_link:
            self.markup.append("</a>")
            self._open_link = False
        text = re.sub(r"\s+", " ", "".join(self.buffer)).strip()
        if tag == "h1":
            self.title = text
        elif text:
            self.paragraphs.append(text)
            self.paragraphs_markup.append(
                re.sub(r"\s+", " ", "".join(self.markup)).strip()
            )
        self.capture = None
        self.buffer = []

    def handle_data(self, data):
        if self.capture:
            self.buffer.append(data)
            self.markup.append(html.escape(data, quote=False))


def slideshow_root() -> Path:
    source = Path(__file__).resolve().parent.parent / "assets/slideshow"
    if source.is_dir():
        return source
    installed = Path("/usr/share/anduinos-installer-beta/slideshow")
    return installed


def load_slides(
    language: str,
    root: Path | None = None,
    *,
    include_pro: bool = False,
    include_encryption: bool = True,
    include_recovery: bool = True,
) -> tuple[Slide, ...]:
    root = root or slideshow_root()
    localized = root / "l10n" / language
    if include_pro:
        pro_keys = tuple(
            key
            for key in PRO_SLIDE_KEYS
            if (key != "pro_encryption" or include_encryption)
            and (key != "pro_recovery" or include_recovery)
        )
        order = ("welcome", *pro_keys, *SLIDE_ORDER[1:])
    else:
        order = SLIDE_ORDER
    slides = []
    for key in order:
        source = localized / f"{key}.html"
        if not source.is_file():
            source = root / f"{key}.html"
        parser = _SlideParser()
        parser.feed(source.read_text(encoding="utf-8"))
        title = html.unescape(parser.title).strip()
        body = "\n\n".join(
            html.unescape(paragraph).strip()
            for paragraph in parser.paragraphs
            if paragraph.strip()
        )
        if not title or not body:
            raise RuntimeError(f"Invalid slideshow content: {source}")
        slides.append(
            Slide(
                key=key,
                title=title,
                body=body,
                image=root / "screenshots" / SLIDE_IMAGES[key],
                paragraphs_markup=tuple(parser.paragraphs_markup),
            )
        )
    return tuple(slides)
