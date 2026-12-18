"""Glass Card v1.2 canonical tokens, live override CSS builder, and export formatter."""

from __future__ import annotations

from dataclasses import dataclass

ACCENT_COLORS: tuple[tuple[str, str, str, str, str], ...] = (
    # (key, label, bg_hex, dark_text_hex, light_text_hex)
    ("blue", "Blue", "#3584e4", "#62a0ea", "#1c71d8"),
    ("teal", "Teal", "#2190a4", "#4db8cc", "#167283"),
    ("green", "Green", "#3a944a", "#5bc26e", "#2b7a3a"),
    ("yellow", "Yellow", "#c88800", "#e6ac2e", "#9e6b00"),
    ("orange", "Orange", "#ed5b00", "#ff8533", "#c64600"),
    ("red", "Red", "#e62d42", "#f66151", "#c01c28"),
    ("pink", "Pink", "#d56199", "#ec8ab8", "#b43f78"),
    ("purple", "Purple", "#9141ac", "#c061cb", "#772e90"),
    ("slate", "Slate", "#6f8396", "#96aabf", "#4f6375"),
)

VALID_ACCENTS: tuple[str, ...] = tuple(item[0] for item in ACCENT_COLORS)
VALID_TIERS: tuple[str, ...] = ("airy", "focus", "obsidian")


@dataclass(frozen=True)
class TierSpec:
    key: str
    title: str
    summary: str
    dark_sidebar_pct: int
    dark_backdrop_pct: int
    dark_shade_pct: int
    dark_border: str
    dark_glint_pct: int
    light_sidebar_rgb: str  # "15 23 42" for recessed mist/slate, "255 255 255" for ivory
    light_sidebar_pct: int
    light_backdrop_pct: int
    light_shade: str
    light_border: str
    light_glint_pct: int


TIER_SPECS: dict[str, TierSpec] = {
    "airy": TierSpec(
        key="airy",
        title="Airy",
        summary="Content, welcome & visual apps (Torrent, Installer, Appearance, OOBE Standard)",
        dark_sidebar_pct=24,
        dark_backdrop_pct=20,
        dark_shade_pct=18,
        dark_border="rgb(255 255 255 / 7%)",
        dark_glint_pct=18,
        light_sidebar_rgb="15 23 42",
        light_sidebar_pct=4,
        light_backdrop_pct=3,
        light_shade="rgb(15 23 42 / 6%)",
        light_border="rgb(15 23 42 / 8%)",
        light_glint_pct=4,
    ),
    "focus": TierSpec(
        key="focus",
        title="Focus",
        summary="System configuration, hardware & rescue tools (Control Panel, Driver Center)",
        dark_sidebar_pct=44,
        dark_backdrop_pct=38,
        dark_shade_pct=26,
        dark_border="rgb(255 255 255 / 8%)",
        dark_glint_pct=11,
        light_sidebar_rgb="15 23 42",
        light_sidebar_pct=8,
        light_backdrop_pct=6,
        light_shade="rgb(15 23 42 / 9%)",
        light_border="rgb(15 23 42 / 10%)",
        light_glint_pct=9,
    ),
    "obsidian": TierSpec(
        key="obsidian",
        title="Obsidian",
        summary="Black-gold AnduinOS 2 Pro edition surfaces (OOBE Pro)",
        dark_sidebar_pct=64,
        dark_backdrop_pct=56,
        dark_shade_pct=34,
        dark_border="rgba(212, 178, 106, 0.16)",
        dark_glint_pct=25,
        light_sidebar_rgb="255 255 255",
        light_sidebar_pct=74,
        light_backdrop_pct=66,
        light_shade="rgb(0 0 0 / 6%)",
        light_border="rgba(154, 117, 42, 0.16)",
        light_glint_pct=14,
    ),
}


@dataclass(frozen=True)
class GlassTuning:
    """Interactive baseline parameters editable in the Live Token Lab."""

    sidebar_pct: int
    surface_pct: int
    border_pct: int
    glint_pct: int
    card_radius_px: int = 14

    @classmethod
    def baseline(cls, *, is_dark: bool, tier: str) -> "GlassTuning":
        spec = TIER_SPECS.get(tier, TIER_SPECS["focus"])
        if is_dark:
            return cls(
                sidebar_pct=spec.dark_sidebar_pct,
                surface_pct=5,
                border_pct=9,
                glint_pct=spec.dark_glint_pct,
                card_radius_px=14,
            )
        return cls(
            sidebar_pct=spec.light_sidebar_pct,
            surface_pct=78,
            border_pct=8,
            glint_pct=spec.light_glint_pct,
            card_radius_px=14,
        )


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, int(round(value))))


def build_override_css(*, is_dark: bool, tier: str, tuning: GlassTuning) -> str:
    """Build live CSS overrides applied at USER priority when tuning sliders move."""
    spec = TIER_SPECS.get(tier, TIER_SPECS["focus"])
    sidebar_pct = _clamp(tuning.sidebar_pct, 0, 90)
    surface_pct = _clamp(tuning.surface_pct, 0, 100)
    border_pct = _clamp(tuning.border_pct, 0, 40)
    glint_pct = _clamp(tuning.glint_pct, 0, 35)
    radius_px = _clamp(tuning.card_radius_px, 4, 24)

    if is_dark:
        hover_pct = _clamp(surface_pct + 4, 0, 100)
        backdrop_pct = _clamp(int(round(sidebar_pct * 0.85)), 0, 90)
        selector = f"window.gcd-window.gcd-dark.gcd-tier-{spec.key}"
        return (
            f"{selector} {{\n"
            f"  --sidebar-bg-color: rgb(0 0 0 / {sidebar_pct}%);\n"
            f"  --sidebar-backdrop-color: rgb(0 0 0 / {backdrop_pct}%);\n"
            f"  --gcd-surface: rgb(255 255 255 / {surface_pct}%);\n"
            f"  --gcd-surface-hover: rgb(255 255 255 / {hover_pct}%);\n"
            f"  --gcd-surface-border: rgb(255 255 255 / {border_pct}%);\n"
            f"  --gcd-glint: inset 0 1px 0 rgb(255 255 255 / {glint_pct}%);\n"
            f"  --gcd-radius: {radius_px}px;\n"
            f"}}\n"
            f"window.gcd-modal.gcd-dark {{\n"
            f"  --gcd-surface: rgb(255 255 255 / {surface_pct}%);\n"
            f"  --gcd-surface-hover: rgb(255 255 255 / {hover_pct}%);\n"
            f"  --gcd-surface-border: rgb(255 255 255 / {border_pct}%);\n"
            f"  --gcd-glint: inset 0 1px 0 rgb(255 255 255 / {glint_pct}%);\n"
            f"  --gcd-radius: {radius_px}px;\n"
            f"}}\n"
        )

    hover_pct = _clamp(surface_pct + 16, 0, 100)
    backdrop_pct = _clamp(int(round(sidebar_pct * 0.80)), 0, 90)
    selector = f"window.gcd-window.gcd-light.gcd-tier-{spec.key}"
    return (
        f"{selector} {{\n"
        f"  --sidebar-bg-color: rgb({spec.light_sidebar_rgb} / {sidebar_pct}%);\n"
        f"  --sidebar-backdrop-color: rgb({spec.light_sidebar_rgb} / {backdrop_pct}%);\n"
        f"  --gcd-surface: rgb(255 255 255 / {surface_pct}%);\n"
        f"  --gcd-surface-hover: rgb(255 255 255 / {hover_pct}%);\n"
        f"  --gcd-surface-border: rgb(15 23 42 / {border_pct}%);\n"
        f"  --gcd-glint: 0 1px 3px rgb(15 23 42 / {glint_pct}%), inset 0 1px 0 rgb(255 255 255 / 92%);\n"
        f"  --gcd-radius: {radius_px}px;\n"
        f"}}\n"
        f"window.gcd-modal.gcd-light {{\n"
        f"  --gcd-surface: rgb(255 255 255 / {surface_pct}%);\n"
        f"  --gcd-surface-hover: rgb(255 255 255 / {hover_pct}%);\n"
        f"  --gcd-surface-border: rgb(15 23 42 / {border_pct}%);\n"
        f"  --gcd-glint: 0 1px 3px rgb(15 23 42 / {glint_pct}%), inset 0 1px 0 rgb(255 255 255 / 92%);\n"
        f"  --gcd-radius: {radius_px}px;\n"
        f"}}\n"
    )


def export_css_snippet(*, is_dark: bool, tier: str, tuning: GlassTuning) -> str:
    """Format a clean, copy-ready Glass Card CSS token snippet for developers."""
    spec = TIER_SPECS.get(tier, TIER_SPECS["focus"])
    mode_label = "Dark" if is_dark else "Light"
    mode_cls = "is-dark" if is_dark else "is-light"
    sidebar_pct = _clamp(tuning.sidebar_pct, 0, 90)
    surface_pct = _clamp(tuning.surface_pct, 0, 100)
    border_pct = _clamp(tuning.border_pct, 0, 40)
    glint_pct = _clamp(tuning.glint_pct, 0, 35)
    radius_px = _clamp(tuning.card_radius_px, 4, 24)

    if is_dark:
        hover_pct = _clamp(surface_pct + 4, 0, 100)
        backdrop_pct = _clamp(int(round(sidebar_pct * 0.85)), 0, 90)
        return (
            f"/* Glass Card ({mode_label} · {spec.title} tier) */\n"
            f"window.my-glass-window.{mode_cls} {{\n"
            f"  --sidebar-bg-color: rgb(0 0 0 / {sidebar_pct}%);\n"
            f"  --sidebar-backdrop-color: rgb(0 0 0 / {backdrop_pct}%);\n"
            f"  --sidebar-shade-color: rgb(0 0 0 / {spec.dark_shade_pct}%);\n"
            f"  --sidebar-border-color: {spec.dark_border};\n"
            f"  --glass-surface: rgb(255 255 255 / {surface_pct}%);\n"
            f"  --glass-surface-hover: rgb(255 255 255 / {hover_pct}%);\n"
            f"  --glass-surface-border: rgb(255 255 255 / {border_pct}%);\n"
            f"  --glass-glint: inset 0 1px 0 rgb(255 255 255 / {glint_pct}%);\n"
            f"  --glass-radius: {radius_px}px;\n"
            f"}}\n"
        )

    hover_pct = _clamp(surface_pct + 16, 0, 100)
    backdrop_pct = _clamp(int(round(sidebar_pct * 0.80)), 0, 90)
    return (
        f"/* Glass Card ({mode_label} · {spec.title} tier) */\n"
        f"window.my-glass-window.{mode_cls} {{\n"
        f"  --sidebar-bg-color: rgb({spec.light_sidebar_rgb} / {sidebar_pct}%);\n"
        f"  --sidebar-backdrop-color: rgb({spec.light_sidebar_rgb} / {backdrop_pct}%);\n"
        f"  --sidebar-shade-color: {spec.light_shade};\n"
        f"  --sidebar-border-color: {spec.light_border};\n"
        f"  --glass-surface: rgb(255 255 255 / {surface_pct}%);\n"
        f"  --glass-surface-hover: rgb(255 255 255 / {hover_pct}%);\n"
        f"  --glass-surface-border: rgb(15 23 42 / {border_pct}%);\n"
        f"  --glass-glint: 0 1px 3px rgb(15 23 42 / {glint_pct}%), inset 0 1px 0 rgb(255 255 255 / 92%);\n"
        f"  --glass-radius: {radius_px}px;\n"
        f"}}\n"
    )


def _accent_css_rules() -> str:
    lines: list[str] = []
    for key, _label, bg, dark_fg, light_fg in ACCENT_COLORS:
        lines.append(
            f"window.gcd-window.gcd-accent-{key}, window.gcd-modal.gcd-accent-{key} "
            f"{{ --gcd-accent: {bg}; --accent-bg-color: {bg}; --accent-color: {dark_fg}; }}"
        )
        lines.append(
            f"window.gcd-window.gcd-light.gcd-accent-{key}, window.gcd-modal.gcd-light.gcd-accent-{key} "
            f"{{ --accent-color: {light_fg}; }}"
        )
        lines.append(f"button.gcd-accent-dot.dot-{key} {{ background-color: {bg}; }}")
    return "\n".join(lines)


BASE_CSS = (
    """
window.gcd-window,
window.gcd-modal {
  --gcd-accent: #3584e4;
  --accent-bg-color: #3584e4;
  --accent-color: #62a0ea;
  --gcd-radius: 14px;
  --headerbar-bg-color: transparent;
  --headerbar-backdrop-color: transparent;
  --headerbar-shade-color: transparent;
  --headerbar-border-color: transparent;
  --view-bg-color: transparent;
  --card-shade-color: transparent;
}
window.gcd-window.gcd-light,
window.gcd-modal.gcd-light {
  --accent-color: #1c71d8;
}
window.gcd-window headerbar,
window.gcd-modal headerbar {
  background: transparent;
  box-shadow: none;
}
/* Native 1px Libadwaita split-view border bound directly to --sidebar-border-color */
window.gcd-window overlay-split-view > border {
  background: var(--sidebar-border-color);
}
.gcd-sidebar {
  background-color: transparent;
  padding: 0 12px 12px 12px;
}

/* ── Shared Glass Card v1.2 Surface Tokens (Dark) ──────────────────────── */
window.gcd-window.gcd-dark,
window.gcd-modal.gcd-dark {
  background-image:
    linear-gradient(225deg, color-mix(in srgb, #3d69a1 22%, transparent) 0%, transparent 54%),
    linear-gradient(45deg, color-mix(in srgb, #0b1019 46%, transparent) 0%, transparent 60%),
    linear-gradient(155deg, #182334 0%, #121a28 56%, #0f1521 100%);
  --gcd-surface: rgb(255 255 255 / 5%);
  --gcd-surface-hover: rgb(255 255 255 / 9%);
  --gcd-surface-border: rgb(255 255 255 / 9%);
  --gcd-surface-border-hover: rgba(255, 255, 255, 0.18);
  --gcd-glint: inset 0 1px 0 rgb(255 255 255 / 11%);
  --gcd-active-bg: color-mix(in srgb, var(--accent-bg-color) 22%, rgb(255 255 255 / 4%));
  --gcd-active-border: color-mix(in srgb, var(--accent-color) 32%, transparent);
  --gcd-btn-sec-bg: rgb(255 255 255 / 8%);
  --gcd-btn-sec-border: rgb(255 255 255 / 16%);
  --gcd-well-bg: rgb(255 255 255 / 6%);
  --gcd-well-border: rgb(255 255 255 / 9%);
}

/* ── Shared Glass Card v1.2 Surface Tokens (Light) ─────────────────────── */
window.gcd-window.gcd-light,
window.gcd-modal.gcd-light {
  background-image:
    linear-gradient(225deg, color-mix(in srgb, #bfd6f6 22%, transparent) 0%, transparent 54%),
    linear-gradient(155deg, #eef2f8 0%, #f5f7fb 58%, #edf1f7 100%);
  --gcd-surface: rgb(255 255 255 / 78%);
  --gcd-surface-hover: rgb(255 255 255 / 94%);
  --gcd-surface-border: rgb(15 23 42 / 8%);
  --gcd-surface-border-hover: rgba(15, 23, 42, 0.16);
  --gcd-glint: 0 1px 3px rgb(15 23 42 / 9%), inset 0 1px 0 rgb(255 255 255 / 92%);
  --gcd-active-bg: color-mix(in srgb, var(--accent-bg-color) 13%, rgb(255 255 255 / 78%));
  --gcd-active-border: color-mix(in srgb, var(--accent-bg-color) 28%, transparent);
  --gcd-btn-sec-bg: rgb(255 255 255 / 86%);
  --gcd-btn-sec-border: rgb(15 23 42 / 12%);
  --gcd-well-bg: rgb(15 23 42 / 5%);
  --gcd-well-border: rgb(15 23 42 / 8%);
}

/* ── Three-Tier Sidebar Opacity & Glint / Elevation (Airy / Focus / Obsidian) ── */
window.gcd-window.gcd-dark.gcd-tier-airy,
window.gcd-modal.gcd-dark.gcd-tier-airy {
  --sidebar-bg-color: rgb(0 0 0 / 24%);
  --sidebar-backdrop-color: rgb(0 0 0 / 20%);
  --sidebar-shade-color: rgb(0 0 0 / 18%);
  --sidebar-border-color: rgb(255 255 255 / 7%);
  --gcd-glint: inset 0 1px 0 rgb(255 255 255 / 18%);
}
window.gcd-window.gcd-light.gcd-tier-airy,
window.gcd-modal.gcd-light.gcd-tier-airy {
  --sidebar-bg-color: rgb(15 23 42 / 4%);
  --sidebar-backdrop-color: rgb(15 23 42 / 3%);
  --sidebar-shade-color: rgb(15 23 42 / 6%);
  --sidebar-border-color: rgb(15 23 42 / 8%);
  --gcd-glint: 0 1px 3px rgb(15 23 42 / 4%), inset 0 1px 0 rgb(255 255 255 / 92%);
}

window.gcd-window.gcd-dark.gcd-tier-focus,
window.gcd-modal.gcd-dark.gcd-tier-focus {
  --sidebar-bg-color: rgb(0 0 0 / 44%);
  --sidebar-backdrop-color: rgb(0 0 0 / 38%);
  --sidebar-shade-color: rgb(0 0 0 / 26%);
  --sidebar-border-color: rgb(255 255 255 / 8%);
  --gcd-glint: inset 0 1px 0 rgb(255 255 255 / 11%);
}
window.gcd-window.gcd-light.gcd-tier-focus,
window.gcd-modal.gcd-light.gcd-tier-focus {
  --sidebar-bg-color: rgb(15 23 42 / 8%);
  --sidebar-backdrop-color: rgb(15 23 42 / 6%);
  --sidebar-shade-color: rgb(15 23 42 / 9%);
  --sidebar-border-color: rgb(15 23 42 / 10%);
  --gcd-glint: 0 1px 3px rgb(15 23 42 / 9%), inset 0 1px 0 rgb(255 255 255 / 92%);
}

window.gcd-window.gcd-dark.gcd-tier-obsidian,
window.gcd-modal.gcd-dark.gcd-tier-obsidian {
  background-image:
    radial-gradient(ellipse 68% 52% at 62% 24%, color-mix(in srgb, #c8a252 13%, transparent) 0%, transparent 72%),
    linear-gradient(220deg, color-mix(in srgb, #446292 26%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #171d2a 0%, #111621 56%, #0c1018 100%);
  --sidebar-bg-color: rgb(0 0 0 / 64%);
  --sidebar-backdrop-color: rgb(0 0 0 / 56%);
  --sidebar-shade-color: rgb(0 0 0 / 34%);
  --sidebar-border-color: rgba(212, 178, 106, 0.16);
  --gcd-glint: inset 0 1px 0 rgb(255 255 255 / 25%);
  --gcd-active-bg: color-mix(in srgb, #c8a252 14%, rgb(255 255 255 / 4%));
  --gcd-active-border: rgba(212, 178, 106, 0.34);
}
window.gcd-window.gcd-light.gcd-tier-obsidian,
window.gcd-modal.gcd-light.gcd-tier-obsidian {
  background-image:
    radial-gradient(ellipse 68% 52% at 62% 22%, color-mix(in srgb, #d4b26a 15%, transparent) 0%, transparent 72%),
    linear-gradient(220deg, color-mix(in srgb, #cbd6e8 22%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #f3f1ec 0%, #f6f6f8 100%);
  --sidebar-bg-color: rgb(255 255 255 / 74%);
  --sidebar-backdrop-color: rgb(255 255 255 / 66%);
  --sidebar-shade-color: rgb(0 0 0 / 6%);
  --sidebar-border-color: rgba(154, 117, 42, 0.16);
  --gcd-glint: 0 1px 3px rgb(15 23 42 / 14%), inset 0 1px 0 rgb(255 255 255 / 92%);
  --gcd-active-bg: color-mix(in srgb, #c8a252 14%, rgb(255 255 255 / 72%));
  --gcd-active-border: rgba(154, 117, 42, 0.34);
}

/* ── Sidebar Chrome, Controls & Nav Rows ───────────────────────────────── */
.gcd-sidebar-controls {
  padding: 8px 0 2px 0;
  min-height: 36px;
}
.gcd-sidebar-header {
  padding: 18px 8px 12px 8px;
}
.gcd-sidebar.has-start-controls .gcd-sidebar-header {
  padding-top: 6px;
}
.gcd-sidebar-title {
  font-size: 15.5px;
  font-weight: 800;
}
.gcd-sidebar-subtitle {
  font-size: 11.5px;
  opacity: 0.64;
}
.gcd-sidebar-search {
  background-color: var(--gcd-surface);
  border: 1px solid var(--gcd-surface-border);
  box-shadow: var(--gcd-glint);
  border-radius: 10px;
  margin: 0 2px 10px 2px;
}
button.gcd-nav-row {
  border-radius: 12px;
  padding: 9px 10px;
  border: 1px solid transparent;
  background: transparent;
  box-shadow: none;
  font-weight: 600;
  transition: background-color 150ms ease, border-color 150ms ease;
}
button.gcd-nav-row:hover {
  background-color: var(--gcd-surface);
}
button.gcd-nav-row.is-active {
  background-color: var(--gcd-active-bg);
  border-color: var(--gcd-active-border);
}
.gcd-nav-icon {
  min-width: 30px;
  min-height: 30px;
  border-radius: 9px;
  background-color: var(--gcd-well-bg);
}
button.gcd-nav-row.is-active .gcd-nav-icon {
  background-color: var(--accent-bg-color);
  color: #ffffff;
}
window.gcd-window.gcd-tier-obsidian button.gcd-nav-row.is-active .gcd-nav-icon {
  background-color: #c8a252;
  color: #11151d;
}
.gcd-sidebar-footer {
  padding: 10px 10px 2px 10px;
  font-size: 11.5px;
  opacity: 0.56;
}

/* ── Glass Cards, Icon Trays, Choice Cards & PreferencesGroup ──────────── */
.gcd-card,
window.gcd-window preferencesgroup list.boxed-list,
window.gcd-modal preferencesgroup list.boxed-list {
  background-color: var(--gcd-surface);
  border: 1px solid var(--gcd-surface-border);
  box-shadow: var(--gcd-glint);
  border-radius: var(--gcd-radius);
}
window.gcd-window preferencesgroup list.boxed-list > row,
window.gcd-modal preferencesgroup list.boxed-list > row {
  background-color: transparent;
}
.gcd-card {
  padding: 16px 18px;
  transition: background-color 150ms ease, border-color 150ms ease;
}
.gcd-card.is-interactive:hover {
  background-color: var(--gcd-surface-hover);
  border-color: var(--gcd-surface-border-hover);
}
.gcd-icon-well {
  min-width: 38px;
  min-height: 38px;
  border-radius: 10px;
  background-color: var(--gcd-well-bg);
  border: 1px solid var(--gcd-well-border);
}

button.gcd-choice-card {
  background-color: var(--gcd-surface);
  border: 1.5px solid var(--gcd-surface-border);
  box-shadow: var(--gcd-glint);
  border-radius: var(--gcd-radius);
  padding: 12px 14px;
  transition: background-color 150ms ease, border-color 150ms ease;
}
button.gcd-choice-card:hover {
  background-color: var(--gcd-surface-hover);
}
button.gcd-choice-card.is-selected {
  background-color: var(--gcd-active-bg);
  border-color: var(--accent-bg-color);
}
window.gcd-window.gcd-tier-obsidian button.gcd-choice-card.is-selected {
  border-color: #c8a252;
}
.gcd-choice-check {
  min-width: 20px;
  min-height: 20px;
  border-radius: 999px;
  border: 1.5px solid alpha(@window_fg_color, 0.24);
  background-color: transparent;
  color: #ffffff;
}
button.gcd-choice-card.is-selected .gcd-choice-check {
  border-color: transparent;
  background-color: var(--accent-bg-color);
}
window.gcd-window.gcd-tier-obsidian button.gcd-choice-card.is-selected .gcd-choice-check {
  background-color: #c8a252;
  color: #11151d;
}

/* ── Pills, Buttons, Accent Dots & Code Preview ────────────────────────── */
.gcd-pill {
  border-radius: 999px;
  padding: 3px 10px;
  font-size: 11.5px;
  font-weight: 700;
}
.gcd-pill-success {
  background-color: rgba(46, 194, 126, 0.16);
  color: #57e389;
}
.gcd-light .gcd-pill-success {
  background-color: rgba(22, 163, 74, 0.12);
  color: #15803d;
}
.gcd-pill-warning {
  background-color: alpha(@warning_color, 0.18);
  color: @warning_color;
}
.gcd-pill-accent {
  background-color: color-mix(in srgb, var(--accent-bg-color) 18%, transparent);
  color: var(--accent-color);
}
.gcd-pill-pro {
  background-color: rgba(212, 178, 106, 0.18);
  border: 1px solid rgba(212, 178, 106, 0.42);
  color: #e9cf93;
}
.gcd-light .gcd-pill-pro {
  background-color: rgba(176, 132, 42, 0.14);
  border-color: rgba(154, 117, 42, 0.42);
  color: #7c5b16;
}

button.gcd-btn-secondary {
  border-radius: 999px;
  padding: 6px 16px;
  font-weight: 600;
  background-color: var(--gcd-btn-sec-bg);
  border: 1px solid var(--gcd-btn-sec-border);
}
button.gcd-btn-secondary:hover {
  background-color: var(--gcd-surface-hover);
}
button.gcd-btn-pro {
  border-radius: 999px;
  padding: 6px 16px;
  font-weight: 700;
  background-color: #d4b26a;
  color: #11151d;
}
button.gcd-btn-pro:hover {
  background-color: #dfc17f;
}
.gcd-light button.gcd-btn-pro {
  background-color: #9e7523;
  color: #ffffff;
}
.gcd-light button.gcd-btn-pro:hover {
  background-color: #896319;
}

button.gcd-accent-dot {
  min-width: 26px;
  min-height: 26px;
  padding: 0;
  border-radius: 999px;
  border: 2px solid transparent;
  color: #ffffff;
}
button.gcd-accent-dot.is-selected {
  border-color: @window_fg_color;
}

.gcd-tier-seg button {
  min-height: 34px;
  padding: 4px 14px;
  font-weight: 600;
}
.gcd-code-view {
  background-color: transparent;
  font-family: monospace;
  font-size: 12px;
}
.gcd-code-box {
  background-color: var(--gcd-well-bg);
  border: 1px solid var(--gcd-well-border);
  border-radius: 10px;
  padding: 10px 12px;
}
.gcd-header-badge {
  border-radius: 999px;
  padding: 3px 10px;
  font-size: 11.5px;
  font-weight: 700;
  background-color: var(--gcd-well-bg);
  border: 1px solid var(--gcd-well-border);
}
"""
    + "\n"
    + _accent_css_rules()
)
