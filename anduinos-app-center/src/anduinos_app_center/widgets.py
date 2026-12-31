"""Reusable GTK4 + Cairo Glass Card widgets for AnduinOS App Center."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
import colorsys
import math
import pathlib
import re

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, Gdk, GdkPixbuf, GLib, Gtk, Pango

from .engine import StoreEngine
from .i18n import N_, _
from .models import AppEntry, format_count, format_license

# (cat_key, translatable_label, symbolic_icon, translatable_portal_subtitle)
CATEGORIES: tuple[tuple[str, str, str, str], ...] = (
    ("work", N_("Work & Office"), "x-office-document-symbolic", N_("Office, Notes & PDFs")),
    ("create", N_("Create & Media"), "applications-multimedia-symbolic", N_("Video, 3D, Art & Audio")),
    ("develop", N_("Develop"), "applications-engineering-symbolic", N_("IDEs, Containers & APIs")),
    ("play", N_("Play & Games"), "input-gaming-symbolic", N_("Steam, Emulators & Indie")),
    ("chat", N_("Chat & Web"), "mail-send-receive-symbolic", N_("Messengers, Mail & Web")),
    ("utilities", N_("Utilities"), "applications-utilities-symbolic", N_("Passwords, System & Files")),
)

VERIFIED_MEDAL_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24">
  <defs>
    <linearGradient id="mg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#60a5fa"/>
      <stop offset="100%" stop-color="#2563eb"/>
    </linearGradient>
  </defs>
  <path fill="url(#mg)" d="M12 1.8l2.3 1.7 2.8-.2 1.1 2.6 2.6 1.1-.2 2.8 1.7 2.2-1.7 2.3.2 2.8-2.6 1.1-1.1 2.6-2.8-.2L12 22.2l-2.3-1.7-2.8.2-1.1-2.6-2.6-1.1.2-2.8L1.7 12l1.7-2.2-.2-2.8 2.6-1.1 1.1-2.6 2.8.2z"/>
  <path fill="none" stroke="#ffffff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" d="M8.4 12.2l2.4 2.4 4.9-5.1"/>
</svg>"""

_ICON_CACHE: OrderedDict[str, Gdk.Texture] = OrderedDict()
_MAX_ICON_TEXTURES = 256
_DOMINANT_RGB_CACHE: OrderedDict[str, tuple[float, float, float]] = OrderedDict()
_MAX_DOMINANT_RGB_ENTRIES = 512
_SCREENSHOT_TEXTURE_CACHE: OrderedDict[str, Gdk.Texture] = OrderedDict()
_MAX_SCREENSHOT_TEXTURES = 48
_SCREENSHOT_TRAITS_CACHE: OrderedDict[str, tuple[bool, bool]] = OrderedDict()
_MAX_SCREENSHOT_TRAITS = 256
_MEDAL_TEXTURE: Gdk.Texture | None = None
_DEFAULT_ACCENT_RGB: tuple[float, float, float] = (0.24, 0.51, 0.94)


def _load_cached_icon_texture(icon_path: str) -> Gdk.Texture | None:
    tex = _ICON_CACHE.get(icon_path)
    if tex is not None:
        _ICON_CACHE.move_to_end(icon_path)
        return tex
    if not icon_path or not pathlib.Path(icon_path).is_file():
        return None
    try:
        tex = Gdk.Texture.new_from_filename(icon_path)
    except Exception:
        return None
    _ICON_CACHE[icon_path] = tex
    while len(_ICON_CACHE) > _MAX_ICON_TEXTURES:
        _ICON_CACHE.popitem(last=False)
    return tex


def _load_cached_screenshot_texture(local_path: str) -> Gdk.Texture | None:
    tex = _SCREENSHOT_TEXTURE_CACHE.get(local_path)
    if tex is not None:
        _SCREENSHOT_TEXTURE_CACHE.move_to_end(local_path)
        return tex
    if not local_path or not pathlib.Path(local_path).is_file():
        return None
    try:
        tex = Gdk.Texture.new_from_filename(local_path)
    except Exception:
        return None
    _SCREENSHOT_TEXTURE_CACHE[local_path] = tex
    while len(_SCREENSHOT_TEXTURE_CACHE) > _MAX_SCREENSHOT_TEXTURES:
        _SCREENSHOT_TEXTURE_CACHE.popitem(last=False)
    return tex


def ellipsize_label(
    text: str,
    *,
    lines: int = 1,
    css: list[str] | tuple[str, ...] | None = None,
    wrap: bool = False,
    max_chars: int = -1,
) -> Gtk.Label:
    lbl = Gtk.Label(label=text)
    lbl.set_xalign(0)
    lbl.set_ellipsize(Pango.EllipsizeMode.END)
    if max_chars > 0:
        lbl.set_max_width_chars(max_chars)
        lbl.set_width_chars(min(max_chars, 12))
    if lines > 1:
        lbl.set_wrap(True)
        lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl.set_lines(lines)
    elif wrap:
        lbl.set_wrap(True)
        lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    for cls in (css or ()):
        lbl.add_css_class(cls)
    return lbl


def make_brand_emblem(size: int = 30) -> Gtk.Image:
    """Load the bundled App Center SVG icon (source tree first, then installed hicolor theme)."""
    candidates = (
        pathlib.Path(__file__).resolve().parents[2] / "data" / "com.anduinos.AppCenter.svg",
        pathlib.Path("/usr/share/icons/hicolor/scalable/apps/com.anduinos.AppCenter.svg"),
    )
    for path in candidates:
        if path.is_file():
            try:
                tex = Gdk.Texture.new_from_filename(str(path))
                img = Gtk.Image.new_from_paintable(tex)
                img.set_pixel_size(size)
                return img
            except Exception:
                pass
    img = Gtk.Image.new_from_icon_name("system-software-install-symbolic")
    img.set_pixel_size(size)
    return img


def make_app_icon(app: AppEntry, size: int = 48) -> Gtk.Widget:
    """Cached local AppStream 128px icon widget locked cleanly to requested pixel size."""
    if app.icon_path:
        tex = _load_cached_icon_texture(app.icon_path)
        if tex is not None:
            img = Gtk.Image.new_from_paintable(tex)
            img.set_pixel_size(size)
            img.set_halign(Gtk.Align.CENTER)
            img.set_valign(Gtk.Align.CENTER)
            return img
    img = Gtk.Image.new_from_icon_name("application-x-executable-symbolic")
    img.set_pixel_size(size)
    img.set_halign(Gtk.Align.CENTER)
    img.set_valign(Gtk.Align.CENTER)
    return img


def make_verified_medal(size: int = 16, tooltip: str = "") -> Gtk.Widget:
    """Custom scalloped blue gradient SVG verified-publisher medal."""
    global _MEDAL_TEXTURE
    if _MEDAL_TEXTURE is None:
        try:
            _MEDAL_TEXTURE = Gdk.Texture.new_from_bytes(GLib.Bytes.new(VERIFIED_MEDAL_SVG))
        except Exception:
            _MEDAL_TEXTURE = None
    tip = tooltip or _("Verified official publisher")
    if _MEDAL_TEXTURE is not None:
        img = Gtk.Image.new_from_paintable(_MEDAL_TEXTURE)
        img.set_pixel_size(size)
        img.set_valign(Gtk.Align.CENTER)
        img.set_tooltip_text(tip)
        return img
    fallback = Gtk.Image.new_from_icon_name("security-high-symbolic")
    fallback.set_pixel_size(size)
    fallback.set_valign(Gtk.Align.CENTER)
    fallback.set_tooltip_text(tip)
    return fallback


def extract_dominant_rgb(icon_path: str) -> tuple[float, float, float]:
    """Extract a harmonious dominant vibrant RGB (0..1) from an app's local 128px icon (zero Pillow)."""
    if not icon_path:
        return _DEFAULT_ACCENT_RGB
    cached = _DOMINANT_RGB_CACHE.get(icon_path)
    if cached is not None:
        _DOMINANT_RGB_CACHE.move_to_end(icon_path)
        return cached
    if not pathlib.Path(icon_path).is_file():
        return _DEFAULT_ACCENT_RGB

    try:
        pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(icon_path, 24, 24, True)
        pixels = pb.get_pixels()
        n_channels = pb.get_n_channels()
        rowstride = pb.get_rowstride()
        w = pb.get_width()
        h = pb.get_height()
        if n_channels < 3 or w <= 0 or h <= 0:
            return _DEFAULT_ACCENT_RGB

        sum_r = 0.0
        sum_g = 0.0
        sum_b = 0.0
        sum_w = 0.0
        has_alpha = n_channels >= 4

        for y in range(h):
            row_off = y * rowstride
            for x in range(w):
                idx = row_off + x * n_channels
                if has_alpha and pixels[idx + 3] < 120:
                    continue
                r = pixels[idx] / 255.0
                g = pixels[idx + 1] / 255.0
                b = pixels[idx + 2] / 255.0
                mx = max(r, g, b)
                mn = min(r, g, b)
                lum = 0.299 * r + 0.587 * g + 0.114 * b
                if lum < 0.07 or lum > 0.94:
                    continue
                sat = (mx - mn) / max(mx, 1e-4)
                # Prefer saturated brand colors while keeping graceful fallback for subtle icons
                weight = 0.15 + sat * sat * 3.2
                sum_r += r * weight
                sum_g += g * weight
                sum_b += b * weight
                sum_w += weight

        if sum_w > 0.0:
            rgb = (
                min(1.0, max(0.0, sum_r / sum_w)),
                min(1.0, max(0.0, sum_g / sum_w)),
                min(1.0, max(0.0, sum_b / sum_w)),
            )
            _DOMINANT_RGB_CACHE[icon_path] = rgb
            while len(_DOMINANT_RGB_CACHE) > _MAX_DOMINANT_RGB_ENTRIES:
                _DOMINANT_RGB_CACHE.popitem(last=False)
            return rgb
    except Exception:
        pass

    _DOMINANT_RGB_CACHE[icon_path] = _DEFAULT_ACCENT_RGB
    while len(_DOMINANT_RGB_CACHE) > _MAX_DOMINANT_RGB_ENTRIES:
        _DOMINANT_RGB_CACHE.popitem(last=False)
    return _DEFAULT_ACCENT_RGB


def normalize_brand_rgb(r: float, g: float, b: float) -> tuple[float, float, float]:
    """Clamp extracted brand RGB saturation/value into a lush gallery range (zero Pillow)."""
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    if s < 0.08:
        return (0.28, 0.50, 0.88)
    s = min(0.78, max(0.38, s))
    v = min(0.88, max(0.55, v))
    return colorsys.hsv_to_rgb(h, s, v)


def probe_screenshot_traits(local_path: str) -> tuple[bool, bool]:
    """Inspect a cached screenshot at 16x16 to detect (is_transparent_window, is_bright_white)."""
    if not local_path:
        return (False, False)
    cached = _SCREENSHOT_TRAITS_CACHE.get(local_path)
    if cached is not None:
        _SCREENSHOT_TRAITS_CACHE.move_to_end(local_path)
        return cached
    if not pathlib.Path(local_path).is_file():
        return (False, False)

    result = (False, False)
    try:
        pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(local_path, 16, 16, False)
        pixels = pb.get_pixels()
        n_channels = pb.get_n_channels()
        rowstride = pb.get_rowstride()
        w = pb.get_width()
        h = pb.get_height()
        if n_channels >= 3 and w > 0 and h > 0:
            has_alpha = pb.get_has_alpha() and n_channels >= 4
            transparent_corners = 0
            if has_alpha:
                for cx, cy in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
                    if pixels[cy * rowstride + cx * n_channels + 3] < 32:
                        transparent_corners += 1
            is_transparent_window = transparent_corners >= 3

            lum_sum = 0.0
            opaque_count = 0
            for y in range(h):
                row_off = y * rowstride
                for x in range(w):
                    idx = row_off + x * n_channels
                    if has_alpha and pixels[idx + 3] < 32:
                        continue
                    r = pixels[idx] / 255.0
                    g = pixels[idx + 1] / 255.0
                    b = pixels[idx + 2] / 255.0
                    lum_sum += 0.299 * r + 0.587 * g + 0.114 * b
                    opaque_count += 1
            is_bright_white = opaque_count > 0 and (lum_sum / opaque_count) > 0.78
            result = (is_transparent_window, is_bright_white)
    except Exception:
        result = (False, False)

    _SCREENSHOT_TRAITS_CACHE[local_path] = result
    while len(_SCREENSHOT_TRAITS_CACHE) > _MAX_SCREENSHOT_TRAITS:
        _SCREENSHOT_TRAITS_CACHE.popitem(last=False)
    return result


def make_hero_ambient_backdrop(app: AppEntry) -> Gtk.DrawingArea:
    """Full-card Cairo ambient glow backdrop tinted by the app icon's normalized brand color."""
    r, g, b = normalize_brand_rgb(*extract_dominant_rgb(app.icon_path))
    style_mgr = Adw.StyleManager.get_default()

    da = Gtk.DrawingArea()
    da.set_hexpand(True)
    da.set_vexpand(True)
    da.set_can_target(False)

    def _draw(_area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
        if w <= 2 or h <= 2:
            return
        is_dark = bool(style_mgr.get_dark())
        lin = cairo.LinearGradient(0.0, 0.0, float(w), float(h))
        if is_dark:
            lin.add_color_stop_rgba(0.0, r * 0.34 + 0.075, g * 0.34 + 0.090, b * 0.34 + 0.135, 0.96)
            lin.add_color_stop_rgba(0.52, r * 0.20 + 0.070, g * 0.20 + 0.090, b * 0.20 + 0.140, 0.94)
            lin.add_color_stop_rgba(1.0, r * 0.14 + 0.055, g * 0.14 + 0.075, b * 0.14 + 0.120, 0.96)
        else:
            lin.add_color_stop_rgba(0.0, 0.88 + r * 0.10, 0.90 + g * 0.08, 0.93 + b * 0.06, 0.96)
            lin.add_color_stop_rgba(0.55, 0.94 + r * 0.04, 0.95 + g * 0.035, 0.97 + b * 0.025, 0.94)
            lin.add_color_stop_rgba(1.0, 0.96, 0.97, 0.99, 0.96)
        cr.set_source(lin)
        cr.rectangle(0, 0, w, h)
        cr.fill()

        # Right-side screenshot stage spotlight
        rx, ry = w * 0.76, h * 0.46
        rad_r = max(w, h) * (0.56 if is_dark else 0.54)
        spot = cairo.RadialGradient(rx, ry, 4.0, rx, ry, rad_r)
        if is_dark:
            spot.add_color_stop_rgba(0.0, min(1.0, r * 1.12), min(1.0, g * 1.12), min(1.0, b * 1.12), 0.34)
            spot.add_color_stop_rgba(0.55, r, g, b, 0.14)
            spot.add_color_stop_rgba(1.0, r, g, b, 0.0)
        else:
            spot.add_color_stop_rgba(0.0, r, g, b, 0.20)
            spot.add_color_stop_rgba(1.0, r, g, b, 0.0)
        cr.set_source(spot)
        cr.rectangle(0, 0, w, h)
        cr.fill()

        # Left-side icon soft ambient halo
        lx, ly = w * 0.14, h * 0.36
        rad_l = h * (0.85 if is_dark else 0.80)
        glow = cairo.RadialGradient(lx, ly, 4.0, lx, ly, rad_l)
        glow.add_color_stop_rgba(0.0, r, g, b, 0.22 if is_dark else 0.12)
        glow.add_color_stop_rgba(1.0, r, g, b, 0.0)
        cr.set_source(glow)
        cr.rectangle(0, 0, w, h)
        cr.fill()

    da.set_draw_func(_draw)
    dark_hid = style_mgr.connect("notify::dark", lambda *_a: da.queue_draw())

    def _cleanup(*_args: object) -> None:
        nonlocal dark_hid
        if dark_hid:
            try:
                style_mgr.disconnect(dark_hid)
            except Exception:
                pass
            dark_hid = 0

    da.connect("destroy", _cleanup)
    return da


def _draw_gallery_backdrop(
    cr: cairo.Context,
    w: int,
    h: int,
    r: float,
    g: float,
    b: float,
    *,
    is_dark: bool,
) -> None:
    """Paint the permanent dominant-color gallery backdrop beneath framed screenshots."""
    lin = cairo.LinearGradient(0.0, 0.0, float(w), float(h))
    if is_dark:
        lin.add_color_stop_rgba(0.0, r * 0.44 + 0.08, g * 0.44 + 0.09, b * 0.44 + 0.13, 1.0)
        lin.add_color_stop_rgba(0.55, r * 0.24 + 0.06, g * 0.24 + 0.08, b * 0.24 + 0.12, 1.0)
        lin.add_color_stop_rgba(1.0, 0.075, 0.095, 0.155, 1.0)
    else:
        lin.add_color_stop_rgba(0.0, 0.84 + r * 0.13, 0.86 + g * 0.11, 0.90 + b * 0.09, 1.0)
        lin.add_color_stop_rgba(0.55, 0.91 + r * 0.06, 0.92 + g * 0.05, 0.95 + b * 0.04, 1.0)
        lin.add_color_stop_rgba(1.0, 0.95, 0.96, 0.98, 1.0)
    cr.set_source(lin)
    cr.rectangle(0, 0, w, h)
    cr.fill()

    cx, cy = w * 0.52, h * 0.44
    rad = max(w, h) * (0.64 if is_dark else 0.62)
    halo = cairo.RadialGradient(cx, cy, 4.0, cx, cy, rad)
    if is_dark:
        halo.add_color_stop_rgba(0.0, min(1.0, r * 1.12), min(1.0, g * 1.12), min(1.0, b * 1.12), 0.32)
        halo.add_color_stop_rgba(1.0, r, g, b, 0.0)
    else:
        halo.add_color_stop_rgba(0.0, r, g, b, 0.16)
        halo.add_color_stop_rgba(1.0, r, g, b, 0.0)
    cr.set_source(halo)
    cr.rectangle(0, 0, w, h)
    cr.fill()

    if is_dark:
        vig = cairo.LinearGradient(0.0, h * 0.62, 0.0, float(h))
        vig.add_color_stop_rgba(0.0, 0.0, 0.0, 0.0, 0.0)
        vig.add_color_stop_rgba(1.0, 0.0, 0.0, 0.0, 0.18)
        cr.set_source(vig)
        cr.rectangle(0, 0, w, h)
        cr.fill()


def _draw_placeholder_ornament(
    cr: cairo.Context,
    w: int,
    h: int,
    r: float,
    g: float,
    b: float,
    *,
    is_dark: bool,
    show_icon: bool,
) -> None:
    """Paint either a frosted icon medallion or calm abstract window silhouette while loading."""
    cx, cy = w * 0.5, h * 0.5
    if show_icon:
        plate_r = min(w, h) * 0.28
        cr.arc(cx, cy, plate_r, 0, 2 * math.pi)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.09 if is_dark else 0.64)
        cr.fill()
        cr.arc(cx, cy, plate_r, 0, 2 * math.pi)
        if is_dark:
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.18)
        else:
            cr.set_source_rgba(r * 0.6, g * 0.6, b * 0.6, 0.22)
        cr.set_line_width(1.2)
        cr.stroke()
        return

    pad_x, pad_y = w * 0.14, h * 0.18
    rw, rh = max(24.0, w - 2 * pad_x), max(24.0, h - 2 * pad_y)
    cr.rectangle(pad_x, pad_y, rw, rh)
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.05 if is_dark else 0.45)
    cr.fill()
    cr.rectangle(pad_x, pad_y, rw, rh)
    if is_dark:
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.11)
    else:
        cr.set_source_rgba(r * 0.5, g * 0.5, b * 0.5, 0.18)
    cr.set_line_width(1.0)
    cr.stroke()
    bar_w = rw * 0.44
    cr.rectangle(pad_x + rw * 0.10, pad_y + rh * 0.26, bar_w, max(6.0, rh * 0.08))
    cr.set_source_rgba(r, g, b, 0.42 if is_dark else 0.34)
    cr.fill()
    cr.rectangle(pad_x + rw * 0.10, pad_y + rh * 0.44, rw * 0.68, max(5.0, rh * 0.06))
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.12 if is_dark else 0.42)
    cr.fill()
    cr.rectangle(pad_x + rw * 0.10, pad_y + rh * 0.58, rw * 0.52, max(5.0, rh * 0.06))
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.08 if is_dark else 0.32)
    cr.fill()


def make_dominant_fallback_canvas(
    app: AppEntry,
    width: int,
    height: int,
    *,
    frameless: bool = False,
    show_icon: bool = True,
) -> Gtk.Widget:
    """High-craft frosted gradient canvas tinted by the app icon's normalized brand color."""
    r, g, b = normalize_brand_rgb(*extract_dominant_rgb(app.icon_path))
    style_mgr = Adw.StyleManager.get_default()

    overlay = Gtk.Overlay()
    overlay.set_hexpand(True)
    overlay.set_vexpand(True)

    da = Gtk.DrawingArea()
    da.set_hexpand(True)
    da.set_vexpand(True)

    def _draw(_area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
        if w <= 2 or h <= 2:
            return
        is_dark = bool(style_mgr.get_dark())
        _draw_gallery_backdrop(cr, w, h, r, g, b, is_dark=is_dark)
        _draw_placeholder_ornament(cr, w, h, r, g, b, is_dark=is_dark, show_icon=show_icon)

    da.set_draw_func(_draw)
    dark_hid = style_mgr.connect("notify::dark", lambda *_a: da.queue_draw())

    def _cleanup(*_args: object) -> None:
        nonlocal dark_hid
        if dark_hid:
            try:
                style_mgr.disconnect(dark_hid)
            except Exception:
                pass
            dark_hid = 0

    da.connect("destroy", _cleanup)
    overlay.set_child(da)

    if show_icon:
        icon_px = max(40, min(68, int(min(width, height) * 0.38)))
        icon_widget = make_app_icon(app, icon_px)
        icon_widget.set_halign(Gtk.Align.CENTER)
        icon_widget.set_valign(Gtk.Align.CENTER)
        overlay.add_overlay(icon_widget)

    if not frameless:
        overlay.set_overflow(Gtk.Overflow.HIDDEN)
    return overlay


def make_async_media_frame(
    engine: StoreEngine,
    app: AppEntry,
    url: str,
    width: int,
    height: int,
    *,
    min_width: int = -1,
    min_height: int | None = None,
    frameless: bool = False,
    smart_fit: bool = True,
    content_fit: Gtk.ContentFit | None = None,
    fallback_show_icon: bool = True,
    hero_mode: bool = False,
) -> Gtk.Widget:
    """Permanent brand-tinted gallery stage with alpha-aware screenshot framing and zero-flicker cache."""
    r, g, b = normalize_brand_rgb(*extract_dominant_rgb(app.icon_path))
    style_mgr = Adw.StyleManager.get_default()

    frame = Gtk.Overlay()
    if hero_mode:
        frame.add_css_class("shot-frame-hero")
    else:
        frame.add_css_class("shot-frame-frameless" if frameless else "shot-frame")
    frame.set_size_request(min_width, height if min_height is None else min_height)
    frame.set_hexpand(True)
    frame.set_overflow(Gtk.Overflow.VISIBLE if hero_mode else Gtk.Overflow.HIDDEN)

    has_image = [False]

    da = Gtk.DrawingArea()
    da.set_hexpand(True)
    da.set_vexpand(True)

    def _draw(_area: Gtk.DrawingArea, cr: cairo.Context, w: int, h: int) -> None:
        if w <= 2 or h <= 2:
            return
        is_dark = bool(style_mgr.get_dark())
        if not hero_mode:
            _draw_gallery_backdrop(cr, w, h, r, g, b, is_dark=is_dark)
        if not has_image[0]:
            _draw_placeholder_ornament(
                cr, w, h, r, g, b, is_dark=is_dark, show_icon=fallback_show_icon
            )

    da.set_draw_func(_draw)
    dark_hid = style_mgr.connect("notify::dark", lambda *_a: da.queue_draw())

    def _cleanup(*_args: object) -> None:
        nonlocal dark_hid
        if dark_hid:
            try:
                style_mgr.disconnect(dark_hid)
            except Exception:
                pass
            dark_hid = 0

    da.connect("destroy", _cleanup)
    frame.set_child(da)

    icon_overlay: Gtk.Widget | None = None
    if fallback_show_icon:
        icon_px = max(40, min(68, int(min(width, height) * 0.38)))
        icon_overlay = make_app_icon(app, icon_px)
        icon_overlay.set_halign(Gtk.Align.CENTER)
        icon_overlay.set_valign(Gtk.Align.CENTER)
        frame.add_overlay(icon_overlay)

    if hero_mode:
        mt, mb, ms, me = 8, 8, 10, 10
    elif height >= 190:
        mt, mb, ms, me = 14, 14, 20, 20
    else:
        mt, mb, ms, me = 12, 12, 16, 16

    def _build_framed_picture(local_path: str) -> Gtk.Widget | None:
        tex = _load_cached_screenshot_texture(local_path)
        if tex is None:
            return None
        is_transparent_window, is_bright_white = probe_screenshot_traits(local_path)
        if is_transparent_window or (content_fit == Gtk.ContentFit.CONTAIN and not smart_fit):
            pic = Gtk.Picture.new_for_paintable(tex)
            pic.set_can_shrink(True)
            pic.set_hexpand(True)
            pic.set_vexpand(True)
            pic.set_content_fit(Gtk.ContentFit.CONTAIN)
            pic.add_css_class("shot-floating-alpha")
            if is_bright_white:
                pic.add_css_class("shot-bright-tamed")
            pic.set_margin_top(mt)
            pic.set_margin_bottom(mb)
            pic.set_margin_start(ms)
            pic.set_margin_end(me)
            return pic

        tw = max(1, tex.get_width())
        th = max(1, tex.get_height())
        ratio = max(0.55, min(2.25, tw / th))
        af = Gtk.AspectFrame(xalign=0.5, yalign=0.5, ratio=ratio, obey_child=False)
        af.set_hexpand(True)
        af.set_vexpand(True)
        af.set_margin_top(mt)
        af.set_margin_bottom(mb)
        af.set_margin_start(ms)
        af.set_margin_end(me)

        mount = Gtk.Box()
        mount.add_css_class("shot-window-mount-hero" if hero_mode else "shot-window-mount")
        mount.set_overflow(Gtk.Overflow.VISIBLE)
        mount.set_hexpand(True)
        mount.set_vexpand(True)

        clip = Gtk.Box()
        clip.add_css_class("shot-window-clip-hero" if hero_mode else "shot-window-clip")
        clip.set_overflow(Gtk.Overflow.HIDDEN)
        clip.set_hexpand(True)
        clip.set_vexpand(True)

        pic = Gtk.Picture.new_for_paintable(tex)
        pic.set_can_shrink(True)
        pic.set_hexpand(True)
        pic.set_vexpand(True)
        pic.set_content_fit(Gtk.ContentFit.COVER)
        if is_bright_white:
            pic.add_css_class("shot-bright-tamed")

        clip.append(pic)
        mount.append(clip)
        af.set_child(mount)
        return af

    def _attach_mounted(mounted: Gtk.Widget) -> None:
        nonlocal icon_overlay
        if icon_overlay is not None and icon_overlay.get_parent() is frame:
            frame.remove_overlay(icon_overlay)
            icon_overlay = None
        has_image[0] = True
        da.queue_draw()
        frame.add_overlay(mounted)

    # Fast-path: render already-cached screenshots synchronously on frame 0 (zero fallback flicker!)
    if url:
        cached_path = engine.api.get_cached_screenshot_path(url)
        if cached_path:
            mounted_now = _build_framed_picture(cached_path)
            if mounted_now is not None:
                _attach_mounted(mounted_now)
                return frame

    if not url or engine.api.screenshot_circuit_open:
        return frame

    detached = [False]
    frame.connect("unmap", lambda *_a: detached.__setitem__(0, True))
    frame.connect("map", lambda *_a: detached.__setitem__(0, False))

    def _on_loaded(local_path: str | None) -> None:
        def _apply() -> bool:
            if detached[0] or (not frame.get_root() and not frame.get_parent()):
                return False
            if local_path:
                mounted = _build_framed_picture(local_path)
                if mounted is not None:
                    _attach_mounted(mounted)
            return False

        GLib.idle_add(_apply)

    engine.api.fetch_screenshot_async(url, _on_loaded)
    return frame


def _resolve_accent_rgb(style_mgr: Adw.StyleManager, *, is_dark: bool) -> tuple[float, float, float]:
    """Read the live Libadwaita accent RGB with safe fallback for older runtimes."""
    try:
        rgba = style_mgr.get_accent_color_rgba()
        if rgba is not None and rgba.alpha > 0.0:
            return float(rgba.red), float(rgba.green), float(rgba.blue)
    except Exception:
        pass
    return (0.36, 0.67, 0.98) if is_dark else (0.15, 0.43, 0.92)


def make_sparkline_widget(series: list[int], height: int = 58) -> Gtk.DrawingArea:
    """Native Cairo 60-day install-trend sparkline following system accent color and dark/light mode."""
    da = Gtk.DrawingArea()
    da.set_content_height(height)
    da.set_hexpand(True)
    style_mgr = Adw.StyleManager.get_default()

    def _draw(_area: Gtk.DrawingArea, cr: cairo.Context, width: int, h: int) -> None:
        if not series or len(series) < 2 or width < 20 or h < 16:
            return
        is_dark = bool(style_mgr.get_dark())
        ar, ag, ab = _resolve_accent_rgb(style_mgr, is_dark=is_dark)
        pad_x, pad_y = 6.0, 8.0
        w = width - 2 * pad_x
        ch = h - 2 * pad_y
        mn = min(series)
        mx = max(series)
        span = max(1, mx - mn)

        pts: list[tuple[float, float]] = []
        n = len(series)
        for i, v in enumerate(series):
            x = pad_x + (w * i) / (n - 1)
            y = pad_y + ch * (1.0 - (v - mn) / span)
            pts.append((x, y))

        # Baseline hairline
        if is_dark:
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.10)
        else:
            cr.set_source_rgba(0.06, 0.09, 0.16, 0.10)
        cr.set_line_width(1.0)
        cr.move_to(pad_x, h - pad_y)
        cr.line_to(width - pad_x, h - pad_y)
        cr.stroke()

        # Accent-tinted gradient fill beneath curve
        pat = cairo.LinearGradient(0, pad_y, 0, h - pad_y)
        pat.add_color_stop_rgba(0.0, ar, ag, ab, 0.30 if is_dark else 0.22)
        pat.add_color_stop_rgba(1.0, ar, ag, ab, 0.0)
        cr.new_path()
        cr.move_to(pts[0][0], h - pad_y)
        for x, y in pts:
            cr.line_to(x, y)
        cr.line_to(pts[-1][0], h - pad_y)
        cr.close_path()
        cr.set_source(pat)
        cr.fill()

        # Accent curve stroke
        cr.new_path()
        cr.move_to(*pts[0])
        for x, y in pts[1:]:
            cr.line_to(x, y)
        stroke_r = min(1.0, ar * 1.12 + (0.08 if is_dark else 0.0))
        stroke_g = min(1.0, ag * 1.12 + (0.08 if is_dark else 0.0))
        stroke_b = min(1.0, ab * 1.12 + (0.08 if is_dark else 0.0))
        cr.set_source_rgba(stroke_r, stroke_g, stroke_b, 0.95)
        cr.set_line_width(2.2)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.stroke()

        # Highlight end-point dot
        ex, ey = pts[-1]
        cr.set_source_rgba(stroke_r, stroke_g, stroke_b, 0.30 if is_dark else 0.22)
        cr.arc(ex, ey, 6.0, 0, 2 * math.pi)
        cr.fill()
        cr.set_source_rgba(stroke_r, stroke_g, stroke_b, 1.0)
        cr.arc(ex, ey, 3.0, 0, 2 * math.pi)
        cr.fill()

    da.set_draw_func(_draw)
    dark_hid = style_mgr.connect("notify::dark", lambda *_a: da.queue_draw())
    accent_hid = 0
    try:
        accent_hid = style_mgr.connect("notify::accent-color", lambda *_a: da.queue_draw())
    except Exception:
        accent_hid = 0

    def _cleanup(*_args: object) -> None:
        nonlocal dark_hid, accent_hid
        for hid_name in ("dark", "accent"):
            hid = dark_hid if hid_name == "dark" else accent_hid
            if hid:
                try:
                    style_mgr.disconnect(hid)
                except Exception:
                    pass
        dark_hid = 0
        accent_hid = 0

    da.connect("destroy", _cleanup)
    return da


def attach_card_activation(widget: Gtk.Widget, on_activate: Callable[[], None]) -> None:
    """Attach clean mouse click + Enter/Space keyboard activation to a non-Button card container."""
    widget.set_focusable(True)
    widget.set_cursor(Gdk.Cursor.new_from_name("pointer"))

    click = Gtk.GestureClick.new()
    click.connect("released", lambda _g, _n, _x, _y: on_activate())
    widget.add_controller(click)

    key_ctrl = Gtk.EventControllerKey.new()

    def _on_key(_ctrl: Gtk.EventControllerKey, keyval: int, _code: int, _state: Gdk.ModifierType) -> bool:
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            on_activate()
            return True
        return False

    key_ctrl.connect("key-pressed", _on_key)
    widget.add_controller(key_ctrl)


def make_status_or_action_widget(
    app: AppEntry,
    *,
    on_action: Callable[[AppEntry], None],
    primary: bool = False,
    active_progress: int | None = None,
    task_status: str | None = None,
    installed_as_open: bool = False,
) -> Gtk.Widget:
    """Render Installed badge / Open button, queued/running progress pill, or Get button."""
    if task_status == "queued":
        pill = Gtk.Label(label=_("Queued"))
        pill.set_name(f"tx-prog:{app.app_id}")
        pill.add_css_class("badge-tag-pill")
        pill.set_tooltip_text(_("Waiting in download queue — click the bottom-left progress card to manage"))
        pill.set_valign(Gtk.Align.CENTER)
        return pill
    if active_progress is not None:
        pill = Gtk.Label(label=f"{active_progress}%")
        pill.set_name(f"tx-prog:{app.app_id}")
        pill.add_css_class("badge-standard")
        pill.set_valign(Gtk.Align.CENTER)
        return pill
    if app.installed:
        if installed_as_open:
            btn = Gtk.Button(label=_("Open"))
            btn.add_css_class("btn-primary-pill" if primary else "btn-get-soft")
            btn.set_tooltip_text(_("Open %s") % app.name)
            btn.set_valign(Gtk.Align.CENTER)
            btn.connect("clicked", lambda _b, a=app: on_action(a))
            return btn
        pill = Gtk.Label(label=_("Installed"))
        pill.add_css_class("badge-installed-pill")
        pill.set_valign(Gtk.Align.CENTER)
        return pill
    btn = Gtk.Button(label=_("Get"))
    btn.add_css_class("btn-primary-pill" if primary else "btn-get-soft")
    btn.set_valign(Gtk.Align.CENTER)
    btn.connect("clicked", lambda _b, a=app: on_action(a))
    return btn


def make_app_card(
    app: AppEntry,
    *,
    on_open: Callable[[AppEntry], None],
    on_action: Callable[[AppEntry], None],
    show_monthly: bool = False,
    show_version: bool = False,
    rank_num: int | None = None,
    icon_size: int = 48,
    active_progress: int | None = None,
    task_status: str | None = None,
    installed_as_open: bool = False,
) -> Gtk.Widget:
    """Breathing Glass Card row with non-nested card click area and clean action button."""
    outer = Gtk.Box(spacing=10)
    outer.add_css_class("glass-card-interactive")
    outer.set_hexpand(True)

    main_area = Gtk.Box(spacing=12)
    pad_v = 12 if icon_size <= 42 else 13
    main_area.set_margin_top(pad_v)
    main_area.set_margin_bottom(pad_v)
    main_area.set_margin_start(14)
    main_area.set_hexpand(True)
    main_area.set_size_request(-1, 58 if icon_size <= 42 else 66)
    attach_card_activation(main_area, lambda a=app: on_open(a))

    if rank_num is not None:
        rl = Gtk.Label(label=f"#{rank_num}")
        rl.add_css_class("chart-rank-num")
        rl.set_valign(Gtk.Align.CENTER)
        main_area.append(rl)

    main_area.append(make_app_icon(app, icon_size))

    text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
    text_col.set_hexpand(True)
    text_col.set_valign(Gtk.Align.CENTER)

    name_row = Gtk.Box(spacing=5)
    name_row.append(ellipsize_label(app.name, css=["store-card-title"]))
    if app.verified:
        name_row.append(make_verified_medal(15, format_verified_publisher(app)))
    text_col.append(name_row)

    sub = app.summary or app.app_id
    if show_version and (app.installed_version or app.version):
        ver = app.installed_version or app.version
        sub = f"{sub} · {ver}"
    elif show_monthly and app.monthly_installs >= 100:
        sub = f"{_('%s/mo') % format_count(app.monthly_installs)} · {sub}"
    text_col.append(ellipsize_label(sub, lines=1 if show_version else 2, css=["store-card-summary"]))
    main_area.append(text_col)
    outer.append(main_area)

    action_wrap = Gtk.Box()
    action_wrap.set_margin_end(14)
    action_wrap.set_valign(Gtk.Align.CENTER)
    action_wrap.append(
        make_status_or_action_widget(
            app,
            on_action=on_action,
            primary=False,
            active_progress=active_progress,
            task_status=task_status,
            installed_as_open=installed_as_open,
        )
    )
    outer.append(action_wrap)
    return outer


def make_cinema_poster_card(
    engine: StoreEngine,
    app: AppEntry,
    *,
    shot_w: int,
    shot_h: int,
    floating_badge: str,
    floating_css: str = "poster-badge-floating",
    subtitle_override: str = "",
    on_open: Callable[[AppEntry], None],
    on_action: Callable[[AppEntry], None],
    active_progress: int | None = None,
    task_status: str | None = None,
) -> Gtk.Widget:
    """Large 16:9 cinema poster card with floating pill badge and frosted glass footer."""
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    card.add_css_class("cinema-poster-card")
    card.set_overflow(Gtk.Overflow.HIDDEN)
    card.set_hexpand(True)

    overlay = Gtk.Overlay()
    overlay.set_child(
        make_async_media_frame(
            engine, app, app.thumb_url, shot_w, shot_h, frameless=True, fallback_show_icon=False
        )
    )
    attach_card_activation(overlay, lambda a=app: on_open(a))

    badge = Gtk.Label(label=floating_badge)
    badge.add_css_class(floating_css)
    badge.set_halign(Gtk.Align.START)
    badge.set_valign(Gtk.Align.START)
    badge.set_margin_top(12)
    badge.set_margin_start(12)
    overlay.add_overlay(badge)
    card.append(overlay)

    footer = Gtk.Box(spacing=10)
    footer.add_css_class("poster-footer")

    info_click = Gtk.Box(spacing=12)
    info_click.set_margin_top(12)
    info_click.set_margin_bottom(12)
    info_click.set_margin_start(14)
    info_click.set_hexpand(True)
    attach_card_activation(info_click, lambda a=app: on_open(a))
    info_click.append(make_app_icon(app, 44))

    tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    tc.set_hexpand(True)
    tc.set_valign(Gtk.Align.CENTER)
    nr = Gtk.Box(spacing=5)
    nr.append(ellipsize_label(app.name, css=["store-card-title"]))
    if app.verified:
        nr.append(make_verified_medal(15, format_verified_publisher(app)))
    tc.append(nr)
    sub_txt = subtitle_override or (app.summary or app.app_id)
    tc.append(ellipsize_label(sub_txt, lines=1, css=["store-card-summary"]))
    info_click.append(tc)
    footer.append(info_click)

    act_wrap = Gtk.Box()
    act_wrap.set_margin_end(14)
    act_wrap.set_valign(Gtk.Align.CENTER)
    act_wrap.append(
        make_status_or_action_widget(
            app,
            on_action=on_action,
            primary=True,
            active_progress=active_progress,
            task_status=task_status,
        )
    )
    footer.append(act_wrap)
    card.append(footer)
    return card


def make_leaderboard_row(
    app: AppEntry,
    rank: int,
    *,
    on_open: Callable[[AppEntry], None],
    on_action: Callable[[AppEntry], None],
    active_progress: int | None = None,
    task_status: str | None = None,
) -> Gtk.Widget:
    """Single numbered row inside a Top Charts 3-column glass leaderboard."""
    row = Gtk.Box(spacing=8)
    row.add_css_class("leaderboard-row")

    click_area = Gtk.Box(spacing=8)
    click_area.set_hexpand(True)
    click_area.set_margin_top(2)
    click_area.set_margin_bottom(2)
    attach_card_activation(click_area, lambda a=app: on_open(a))

    rl = Gtk.Label(label=str(rank))
    rl.add_css_class("chart-rank-top" if rank <= 3 else "chart-rank-num")
    rl.set_valign(Gtk.Align.CENTER)
    click_area.append(rl)

    click_area.append(make_app_icon(app, 38))

    tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    tc.set_hexpand(True)
    tc.set_valign(Gtk.Align.CENTER)
    nr = Gtk.Box(spacing=4)
    nr.append(ellipsize_label(app.name, css=["store-card-title"]))
    if app.verified:
        nr.append(make_verified_medal(14, format_verified_publisher(app)))
    tc.append(nr)
    metric = (
        _("%s/mo") % format_count(app.monthly_installs)
        if app.monthly_installs >= 100
        else (app.developer or "Flathub")
    )
    tc.append(ellipsize_label(metric, css=["store-subtle"]))
    click_area.append(tc)
    row.append(click_area)

    act = make_status_or_action_widget(
        app,
        on_action=on_action,
        primary=False,
        active_progress=active_progress,
        task_status=task_status,
    )
    row.append(act)
    return row


def format_verified_publisher(app: AppEntry) -> str:
    """Return a clear verified-publisher label without inverting verification voice."""
    pub = (app.verified_by or app.developer or "").strip()
    if pub:
        return _("Verified · %s") % pub
    return _("Verified Publisher")


def _clean_blurb_line(raw: str) -> str:
    """Strip bullet markers and stray Markdown emphasis from a single AppStream paragraph."""
    s = raw.strip().lstrip("•-* ").strip()
    s = re.sub(r"\*\*|__|``", "", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = s.strip("*_ ").strip()
    return " ".join(s.split())


def extract_appstream_blurb(app: AppEntry, *, prefer_rich: bool = True) -> str:
    """Build a crisp AppStream summary/description blurb with Markdown stripped."""
    summary = _clean_blurb_line(app.summary or "")
    if not prefer_rich or len(summary) >= 26:
        return summary or app.app_id
    desc = (app.description or "").strip()
    if desc:
        first_para = ""
        for raw_line in desc.splitlines():
            cleaned = _clean_blurb_line(raw_line)
            if len(cleaned) < 18:
                continue
            first_para = cleaned
            break
        if first_para and summary and first_para.lower() != summary.lower():
            if first_para.lower().startswith(summary.lower()):
                return first_para
            return f"{summary} — {first_para}"
        if first_para and not summary:
            return first_para
    return summary or app.app_id


def build_appstream_meta_line(app: AppEntry) -> str:
    """Format concise AppStream developer / license / version metadata for showcase cards."""
    parts: list[str] = []
    dev = (app.developer or "").strip()
    if dev:
        parts.append(dev)
    lic = format_license(app.license)
    if lic and len(lic) <= 24:
        parts.append(lic)
    if len(parts) < 2 and app.version:
        ver = app.version.strip()
        parts.append(ver if ver.startswith("v") else f"v{ver}")
    return " · ".join(parts[:2])


def make_showcase_card(
    engine: StoreEngine,
    app: AppEntry,
    *,
    shot_w: int = 420,
    shot_h: int = 196,
    floating_badge: str = "",
    floating_css: str = "poster-badge-floating",
    secondary_badge: str = "",
    summary_lines: int = 2,
    show_meta_line: bool = True,
    primary_action: bool = False,
    on_open: Callable[[AppEntry], None],
    on_action: Callable[[AppEntry], None],
    active_progress: int | None = None,
    task_status: str | None = None,
) -> Gtk.Widget:
    """Rich AppStream visual showcase card with 16:9 screenshot, multi-line blurb, and metadata."""
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    card.add_css_class("cinema-poster-card")
    card.set_overflow(Gtk.Overflow.HIDDEN)
    card.set_hexpand(True)

    overlay = Gtk.Overlay()
    overlay.set_child(
        make_async_media_frame(
            engine, app, app.thumb_url, shot_w, shot_h, frameless=True, fallback_show_icon=False
        )
    )
    attach_card_activation(overlay, lambda a=app: on_open(a))

    if floating_badge:
        badge = Gtk.Label(label=floating_badge)
        badge.add_css_class(floating_css)
        badge.set_halign(Gtk.Align.START)
        badge.set_valign(Gtk.Align.START)
        badge.set_margin_top(10)
        badge.set_margin_start(10)
        overlay.add_overlay(badge)

    if secondary_badge:
        sec_badge = Gtk.Label(label=secondary_badge)
        sec_badge.add_css_class("poster-badge-floating")
        sec_badge.set_halign(Gtk.Align.END)
        sec_badge.set_valign(Gtk.Align.START)
        sec_badge.set_margin_top(10)
        sec_badge.set_margin_end(10)
        overlay.add_overlay(sec_badge)

    card.append(overlay)

    footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    footer.add_css_class("poster-footer")
    footer.set_vexpand(True)

    inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
    inner.set_margin_top(11)
    inner.set_margin_bottom(12)
    inner.set_margin_start(13)
    inner.set_margin_end(13)

    top_row = Gtk.Box(spacing=10)
    info_click = Gtk.Box(spacing=10)
    info_click.set_hexpand(True)
    attach_card_activation(info_click, lambda a=app: on_open(a))
    info_click.append(make_app_icon(app, 40))

    title_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    title_col.set_hexpand(True)
    title_col.set_valign(Gtk.Align.CENTER)

    name_row = Gtk.Box(spacing=5)
    name_row.append(ellipsize_label(app.name, css=["store-card-title"]))
    if app.verified:
        name_row.append(make_verified_medal(14, format_verified_publisher(app)))
    title_col.append(name_row)

    if show_meta_line:
        meta_txt = build_appstream_meta_line(app)
        if meta_txt:
            title_col.append(ellipsize_label(meta_txt, css=["store-subtle"]))
    info_click.append(title_col)
    top_row.append(info_click)

    top_row.append(
        make_status_or_action_widget(
            app,
            on_action=on_action,
            primary=primary_action,
            active_progress=active_progress,
            task_status=task_status,
        )
    )
    inner.append(top_row)

    blurb_box = Gtk.Box()
    blurb_box.set_hexpand(True)
    attach_card_activation(blurb_box, lambda a=app: on_open(a))
    blurb = extract_appstream_blurb(app, prefer_rich=True)
    blurb_lbl = ellipsize_label(blurb, lines=summary_lines, css=["store-card-summary"])
    blurb_lbl.set_hexpand(True)
    blurb_box.append(blurb_lbl)
    inner.append(blurb_box)

    footer.append(inner)
    card.append(footer)
    return card
