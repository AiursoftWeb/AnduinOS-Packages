"""Glass Card v1.3 Airy theme tokens, dark/light sync, and dynamic category tinting."""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gtk

TINT_KEYS: tuple[str, ...] = (
    "work",
    "create",
    "develop",
    "play",
    "chat",
    "utilities",
)

STORE_CSS = """
window.store-window {
  /* Consume Libadwaita native accent colors (supports all 9 GNOME accents + theme-sync) */
  --store-accent: var(--accent-bg-color);
  --store-accent-text: var(--accent-color);
  --headerbar-bg-color: transparent;
  --headerbar-backdrop-color: transparent;
  --headerbar-shade-color: transparent;
  --headerbar-border-color: transparent;
  --view-bg-color: transparent;
  --card-shade-color: transparent;
  --store-radius: 14px;
}

window.store-window headerbar {
  background: transparent;
  box-shadow: none;
}

/* ── Dark Mode Glass Card v1.3 Tier 1 (Airy) ── */
window.store-window.store-dark {
  --store-canvas-tint: #3b72cc;
  color: rgba(255, 255, 255, 0.94);
  background-image:
    linear-gradient(225deg, color-mix(in srgb, var(--store-canvas-tint) 24%, transparent) 0%, transparent 56%),
    linear-gradient(45deg, color-mix(in srgb, #0b1019 48%, transparent) 0%, transparent 60%),
    linear-gradient(
      155deg,
      color-mix(in srgb, var(--store-canvas-tint) 10%, #151e2e) 0%,
      color-mix(in srgb, var(--store-canvas-tint) 4%, #111827) 56%,
      color-mix(in srgb, var(--store-canvas-tint) 2%, #0d1320) 100%
    );
  /* Glass Card Tier 1 (Airy) sidebar tokens */
  --sidebar-bg-color: rgb(0 0 0 / 24%);
  --sidebar-backdrop-color: rgb(0 0 0 / 20%);
  --sidebar-shade-color: rgb(0 0 0 / 18%);
  --sidebar-border-color: rgb(255 255 255 / 7%);
  --popover-bg-color: #161d2b;
  --store-surface: rgb(255 255 255 / 5%);
  --store-surface-hover: rgb(255 255 255 / 9%);
  --store-surface-strong: rgb(255 255 255 / 8%);
  --store-border: rgb(255 255 255 / 9%);
  --store-border-hover: rgb(255 255 255 / 19%);
  --store-glint: inset 0 1px 0 rgb(255 255 255 / 14%);
  --store-muted: rgba(255, 255, 255, 0.64);
  --store-subtle: rgba(255, 255, 255, 0.46);
  --store-active-bg: color-mix(in srgb, var(--store-accent) 22%, rgb(255 255 255 / 4%));
  --store-active-border: color-mix(in srgb, var(--store-accent-text) 40%, transparent);
  --store-pill-bg: rgb(255 255 255 / 9%);
  --store-pill-hover: rgb(255 255 255 / 16%);
  --store-hairline: rgba(255, 255, 255, 0.08);
  --store-success: #4ade80;
  --store-warning: #fbbf24;
  --store-danger: #f87171;
}

/* ── Light Mode Glass Card v1.3 Tier 1 (Airy) ── */
window.store-window.store-light {
  --store-canvas-tint: #b7d3fa;
  color: rgba(15, 23, 42, 0.94);
  background-image:
    linear-gradient(225deg, color-mix(in srgb, var(--store-canvas-tint) 30%, transparent) 0%, transparent 56%),
    linear-gradient(
      155deg,
      color-mix(in srgb, var(--store-canvas-tint) 11%, #f1f4f9) 0%,
      color-mix(in srgb, var(--store-canvas-tint) 5%, #f6f7fb) 56%,
      color-mix(in srgb, var(--store-canvas-tint) 7%, #edf0f6) 100%
    );
  /* Glass Card Tier 1 (Airy) light sidebar tokens */
  --sidebar-bg-color: rgb(15 23 42 / 4%);
  --sidebar-backdrop-color: rgb(15 23 42 / 3%);
  --sidebar-shade-color: rgb(15 23 42 / 6%);
  --sidebar-border-color: rgb(15 23 42 / 8%);
  --popover-bg-color: #f8fafc;
  --store-surface: rgb(255 255 255 / 78%);
  --store-surface-hover: rgb(255 255 255 / 94%);
  --store-surface-strong: rgb(255 255 255 / 88%);
  --store-border: rgb(15 23 42 / 9%);
  --store-border-hover: rgb(15 23 42 / 18%);
  --store-glint: 0 1px 3px rgb(15 23 42 / 5%), inset 0 1px 0 rgb(255 255 255 / 92%);
  --store-muted: rgba(15, 23, 42, 0.66);
  --store-subtle: rgba(15, 23, 42, 0.48);
  --store-active-bg: color-mix(in srgb, var(--store-accent) 15%, rgb(255 255 255 / 66%));
  --store-active-border: color-mix(in srgb, var(--store-accent) 32%, transparent);
  --store-pill-bg: rgb(15 23 42 / 7%);
  --store-pill-hover: rgb(15 23 42 / 13%);
  --store-hairline: rgba(15, 23, 42, 0.08);
  --store-success: #15803d;
  --store-warning: #b45309;
  --store-danger: #b91c1c;
}

/* ── Per-Category Dynamic Ambient Canvas Tinting (Dark + Light) ── */
window.store-window.store-dark.tint-create    { --store-canvas-tint: #9333ea; }
window.store-window.store-dark.tint-develop   { --store-canvas-tint: #0891b2; }
window.store-window.store-dark.tint-play      { --store-canvas-tint: #10b981; }
window.store-window.store-dark.tint-work      { --store-canvas-tint: #d97706; }
window.store-window.store-dark.tint-chat      { --store-canvas-tint: #2563eb; }
window.store-window.store-dark.tint-utilities { --store-canvas-tint: #64748b; }

window.store-window.store-light.tint-create    { --store-canvas-tint: #d8c3fb; }
window.store-window.store-light.tint-develop   { --store-canvas-tint: #9ee0ee; }
window.store-window.store-light.tint-play      { --store-canvas-tint: #9fe4c6; }
window.store-window.store-light.tint-work      { --store-canvas-tint: #f2d19b; }
window.store-window.store-light.tint-chat      { --store-canvas-tint: #add1fa; }
window.store-window.store-light.tint-utilities { --store-canvas-tint: #c5d1e0; }

/* ── Sidebar & HeaderBar ── */
.store-sidebar {
  background-color: transparent;
}
.store-sidebar-controls {
  padding: 4px 0 0 0;
  min-height: 24px;
}
.store-sidebar-divider {
  background-color: var(--store-hairline);
  min-height: 1px;
  margin: 10px 6px 8px 6px;
}
.store-brand-title {
  font-size: 15px;
  font-weight: 800;
}
.store-header-title {
  font-size: 14px;
  font-weight: 700;
}
.spotlight-search {
  min-width: 300px;
}

list.store-nav-list {
  background-color: transparent;
  padding: 2px 0;
}
list.store-nav-list > row {
  border-radius: 10px;
  padding: 7px 10px;
  margin: 1px 0;
  border: 1px solid transparent;
  background-color: transparent;
  transition: background-color 130ms ease, border-color 130ms ease;
}
list.store-nav-list > row:hover:not(:selected) {
  background-color: var(--store-surface);
}
list.store-nav-list > row:selected {
  background-color: var(--store-active-bg);
  border-color: var(--store-active-border);
}
list.store-nav-list > row:selected .store-nav-label {
  font-weight: 700;
}
.store-nav-label {
  font-size: 13px;
  font-weight: 500;
}
.store-nav-cat-hdr {
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.08em;
  color: var(--store-subtle);
}

/* ── Glass Card Surfaces ── */
.glass-card {
  background-color: var(--store-surface);
  border: 1px solid var(--store-border);
  border-radius: var(--store-radius);
  box-shadow: var(--store-glint);
  transition: background-color 140ms ease, border-color 140ms ease;
}
.glass-card-interactive {
  background-color: var(--store-surface);
  border: 1px solid var(--store-border);
  border-radius: var(--store-radius);
  box-shadow: var(--store-glint);
  padding: 0;
  transition: background-color 140ms ease, border-color 140ms ease;
}
.glass-card-interactive:hover {
  background-color: var(--store-surface-hover);
  border-color: var(--store-border-hover);
}
.glass-card-interactive:focus-visible {
  border-color: color-mix(in srgb, var(--store-accent) 60%, var(--store-border-hover));
}

.hero-glass-card {
  background-image:
    linear-gradient(120deg, color-mix(in srgb, var(--store-accent) 26%, var(--store-surface-strong)) 0%, var(--store-surface) 62%);
  border: 1px solid var(--store-border-hover);
  border-radius: 20px;
  box-shadow: var(--store-glint);
}
.hero-glass-aotd {
  background-image:
    linear-gradient(122deg,
      color-mix(in srgb, var(--store-accent) 28%, var(--store-surface-strong)) 0%,
      color-mix(in srgb, #f59e0b 14%, var(--store-surface)) 54%,
      var(--store-surface) 100%);
  border: 1px solid var(--store-border-hover);
  border-radius: 20px;
  box-shadow: var(--store-glint);
}

.exe-banner-card {
  background-image:
    linear-gradient(110deg, color-mix(in srgb, #0ea5e9 22%, var(--store-surface)) 0%, var(--store-surface) 70%);
  border: 1px solid color-mix(in srgb, #38bdf8 38%, transparent);
  border-radius: 14px;
  box-shadow: var(--store-glint);
}

.drawer-glass-pane {
  background-color: color-mix(in srgb, var(--popover-bg-color) 95%, transparent);
  border-left: 1px solid var(--store-border-hover);
  box-shadow: -12px 0 36px rgb(0 0 0 / 32%);
}
window.store-window.store-light .drawer-glass-pane {
  box-shadow: -10px 0 28px rgb(15 23 42 / 14%);
}

/* ── Typography ── */
.store-section-title {
  font-size: 18px;
  font-weight: 700;
}
.store-hero-title {
  font-size: 26px;
  font-weight: 800;
  letter-spacing: -0.02em;
}
.store-card-title {
  font-size: 14px;
  font-weight: 600;
}
.store-card-summary {
  font-size: 12px;
  color: var(--store-muted);
}
.store-muted {
  color: var(--store-muted);
}
.store-subtle {
  font-size: 11px;
  color: var(--store-subtle);
}

/* ── Badges & Pills ── */
.badge-verified {
  color: var(--store-accent-text);
  font-size: 11px;
  font-weight: 700;
}
.badge-verified-pill {
  background-color: color-mix(in srgb, var(--store-accent) 18%, transparent);
  color: var(--store-accent-text);
  border: 1px solid color-mix(in srgb, var(--store-accent-text) 32%, transparent);
  border-radius: 999px;
  padding: 2px 8px;
  font-size: 11px;
  font-weight: 700;
}
.badge-installed-pill {
  background-color: color-mix(in srgb, var(--store-success) 16%, transparent);
  color: var(--store-success);
  border: 1px solid color-mix(in srgb, var(--store-success) 32%, transparent);
  border-radius: 999px;
  padding: 2px 9px;
  font-size: 11px;
  font-weight: 700;
}
.badge-tag-pill {
  background-color: var(--store-pill-bg);
  color: var(--store-muted);
  border-radius: 999px;
  padding: 2px 8px;
  font-size: 11px;
  font-weight: 600;
}
.badge-safe {
  background-color: color-mix(in srgb, var(--store-success) 15%, transparent);
  color: var(--store-success);
  border-radius: 999px;
  padding: 2px 8px;
  font-size: 11px;
  font-weight: 700;
}
.badge-standard {
  background-color: color-mix(in srgb, var(--store-accent) 16%, transparent);
  color: var(--store-accent-text);
  border-radius: 999px;
  padding: 2px 8px;
  font-size: 11px;
  font-weight: 700;
}
.badge-broad {
  background-color: color-mix(in srgb, var(--store-warning) 18%, transparent);
  color: var(--store-warning);
  border-radius: 999px;
  padding: 2px 8px;
  font-size: 11px;
  font-weight: 700;
}
.badge-aotd-pill {
  background-image: linear-gradient(90deg, rgba(245, 158, 11, 0.28), rgba(234, 88, 12, 0.24));
  color: #fbbf24;
  border: 1px solid rgba(251, 191, 36, 0.42);
  border-radius: 999px;
  padding: 3px 10px;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.04em;
}
window.store-window.store-light .badge-aotd-pill {
  color: #b45309;
  border-color: rgba(180, 83, 9, 0.35);
}
.badge-trend-pill {
  background-color: rgba(249, 115, 22, 0.16);
  color: #fb923c;
  border: 1px solid rgba(251, 146, 60, 0.32);
  border-radius: 999px;
  padding: 2px 8px;
  font-size: 11px;
  font-weight: 700;
}
window.store-window.store-light .badge-trend-pill {
  color: #c2410c;
}
.badge-fav-pill {
  background-color: rgba(244, 63, 94, 0.16);
  color: #fb7185;
  border: 1px solid rgba(251, 113, 133, 0.32);
  border-radius: 999px;
  padding: 2px 8px;
  font-size: 11px;
  font-weight: 700;
}
window.store-window.store-light .badge-fav-pill {
  color: #be123c;
}
.badge-new-pill {
  background-color: rgba(16, 185, 129, 0.16);
  color: #34d399;
  border: 1px solid rgba(52, 211, 153, 0.34);
  border-radius: 999px;
  padding: 2px 8px;
  font-size: 11px;
  font-weight: 700;
}
window.store-window.store-light .badge-new-pill {
  color: #047857;
}
.badge-live-dot {
  color: #34d399;
  font-size: 11px;
  font-weight: 700;
}
window.store-window.store-light .badge-live-dot {
  color: #047857;
}

/* ── Action Buttons ── */
button.btn-get-soft {
  background-color: var(--store-pill-bg);
  border: 1px solid var(--store-border);
  border-radius: 999px;
  padding: 4px 13px;
  min-height: 28px;
  font-size: 12px;
  font-weight: 700;
  box-shadow: none;
  transition: background-color 130ms ease, border-color 130ms ease;
}
button.btn-get-soft:hover {
  background-color: var(--store-pill-hover);
  border-color: var(--store-border-hover);
}
button.btn-primary-pill {
  background-color: var(--store-accent);
  color: #ffffff;
  border: 1px solid transparent;
  border-radius: 999px;
  padding: 6px 18px;
  min-height: 30px;
  font-size: 12px;
  font-weight: 700;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.24);
  transition: background-color 130ms ease;
}
button.btn-primary-pill:hover {
  background-color: color-mix(in srgb, var(--store-accent) 88%, #ffffff);
}
button.btn-danger-pill {
  background-color: color-mix(in srgb, var(--store-danger) 18%, transparent);
  color: var(--store-danger);
  border: 1px solid color-mix(in srgb, var(--store-danger) 35%, transparent);
  border-radius: 999px;
  padding: 6px 14px;
  font-weight: 700;
  box-shadow: none;
}

/* ── Quick-Jump Pill Ribbon ── */
button.quick-chip {
  background-color: var(--store-surface);
  border: 1px solid var(--store-border);
  border-radius: 999px;
  padding: 6px 14px;
  font-size: 12px;
  font-weight: 600;
  min-height: 32px;
  box-shadow: none;
  transition: background-color 140ms ease, border-color 140ms ease;
}
button.quick-chip:hover {
  background-color: var(--store-surface-hover);
  border-color: var(--store-border-hover);
}

/* ── Multi-Scale Cinema Poster Cards ── */
.cinema-poster-card {
  background-color: var(--store-surface);
  border: 1px solid var(--store-border-hover);
  border-radius: 18px;
  box-shadow: var(--store-glint);
  padding: 0;
  transition: background-color 140ms ease, border-color 140ms ease;
}
.cinema-poster-card:hover {
  background-color: var(--store-surface-hover);
  border-color: color-mix(in srgb, var(--store-accent-text) 46%, var(--store-border-hover));
}
.poster-footer {
  background-color: var(--store-surface-strong);
  border-top: 1px solid var(--store-border);
}
.poster-badge-floating {
  background-color: rgba(12, 16, 28, 0.80);
  color: #ffffff;
  border: 1px solid rgba(255, 255, 255, 0.22);
  border-radius: 999px;
  padding: 4px 11px;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.03em;
}
.poster-badge-flame {
  background-image: linear-gradient(90deg, rgba(234, 88, 12, 0.92), rgba(245, 158, 11, 0.90));
  color: #ffffff;
  border: 1px solid rgba(255, 255, 255, 0.28);
  border-radius: 999px;
  padding: 4px 11px;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.03em;
}
.poster-badge-violet {
  background-image: linear-gradient(90deg, rgba(124, 58, 237, 0.90), rgba(59, 130, 246, 0.90));
  color: #ffffff;
  border: 1px solid rgba(255, 255, 255, 0.26);
  border-radius: 999px;
  padding: 4px 11px;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.03em;
}
.poster-badge-gold {
  background-image: linear-gradient(90deg, rgba(217, 119, 6, 0.94), rgba(245, 158, 11, 0.92));
  color: #ffffff;
  border: 1px solid rgba(254, 243, 199, 0.45);
  border-radius: 999px;
  padding: 4px 11px;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.03em;
}
.poster-badge-silver {
  background-image: linear-gradient(90deg, rgba(71, 85, 105, 0.92), rgba(100, 116, 139, 0.90));
  color: #ffffff;
  border: 1px solid rgba(226, 232, 240, 0.36);
  border-radius: 999px;
  padding: 4px 11px;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.03em;
}
.poster-badge-bronze {
  background-image: linear-gradient(90deg, rgba(154, 52, 18, 0.92), rgba(194, 65, 12, 0.90));
  color: #ffffff;
  border: 1px solid rgba(254, 215, 170, 0.36);
  border-radius: 999px;
  padding: 4px 11px;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.03em;
}

/* ── Showcase View Hero & Masthead Accents (Dark + Light) ── */
.showcase-hero-create {
  background-image:
    linear-gradient(125deg, rgba(147, 51, 234, 0.28) 0%, rgba(217, 70, 239, 0.12) 44%, var(--store-surface) 100%);
  border: 1px solid rgba(192, 132, 252, 0.32);
  border-radius: 20px;
  box-shadow: var(--store-glint);
}
.showcase-hero-play {
  background-image:
    linear-gradient(125deg, rgba(16, 185, 129, 0.26) 0%, rgba(6, 182, 212, 0.12) 44%, var(--store-surface) 100%);
  border: 1px solid rgba(52, 211, 153, 0.32);
  border-radius: 20px;
  box-shadow: var(--store-glint);
}
.showcase-hero-chat {
  background-image:
    linear-gradient(125deg, rgba(37, 99, 235, 0.28) 0%, rgba(14, 165, 233, 0.12) 44%, var(--store-surface) 100%);
  border: 1px solid rgba(96, 165, 250, 0.34);
  border-radius: 20px;
  box-shadow: var(--store-glint);
}
.showcase-hero-develop {
  background-image:
    linear-gradient(125deg, rgba(8, 145, 178, 0.28) 0%, rgba(56, 189, 248, 0.12) 44%, var(--store-surface) 100%);
  border: 1px solid rgba(34, 211, 238, 0.32);
  border-radius: 20px;
  box-shadow: var(--store-glint);
}
.showcase-hero-work {
  background-image:
    linear-gradient(125deg, rgba(217, 119, 6, 0.26) 0%, rgba(245, 158, 11, 0.11) 44%, var(--store-surface) 100%);
  border: 1px solid rgba(251, 191, 36, 0.32);
  border-radius: 20px;
  box-shadow: var(--store-glint);
}
.showcase-hero-utilities {
  background-image:
    linear-gradient(125deg, rgba(100, 116, 139, 0.24) 0%, rgba(148, 163, 184, 0.10) 44%, var(--store-surface) 100%);
  border: 1px solid rgba(148, 163, 184, 0.30);
  border-radius: 20px;
  box-shadow: var(--store-glint);
}
window.store-window.store-light .showcase-hero-create {
  background-image:
    linear-gradient(125deg, rgba(147, 51, 234, 0.16) 0%, rgba(217, 70, 239, 0.06) 46%, rgba(255, 255, 255, 0.90) 100%);
}
window.store-window.store-light .showcase-hero-play {
  background-image:
    linear-gradient(125deg, rgba(16, 185, 129, 0.16) 0%, rgba(6, 182, 212, 0.06) 46%, rgba(255, 255, 255, 0.90) 100%);
}
window.store-window.store-light .showcase-hero-chat {
  background-image:
    linear-gradient(125deg, rgba(37, 99, 235, 0.16) 0%, rgba(14, 165, 233, 0.06) 46%, rgba(255, 255, 255, 0.90) 100%);
}
window.store-window.store-light .showcase-hero-develop {
  background-image:
    linear-gradient(125deg, rgba(8, 145, 178, 0.16) 0%, rgba(56, 189, 248, 0.06) 46%, rgba(255, 255, 255, 0.90) 100%);
}
window.store-window.store-light .showcase-hero-work {
  background-image:
    linear-gradient(125deg, rgba(217, 119, 6, 0.15) 0%, rgba(245, 158, 11, 0.06) 46%, rgba(255, 255, 255, 0.90) 100%);
}
window.store-window.store-light .showcase-hero-utilities {
  background-image:
    linear-gradient(125deg, rgba(100, 116, 139, 0.14) 0%, rgba(148, 163, 184, 0.05) 46%, rgba(255, 255, 255, 0.90) 100%);
}
.showcase-masthead-icon {
  min-width: 44px;
  min-height: 44px;
  border-radius: 13px;
}
button.showcase-nav-btn {
  background-color: var(--store-surface);
  border: 1px solid var(--store-border);
  border-radius: 999px;
  padding: 0;
  min-width: 30px;
  min-height: 30px;
  box-shadow: none;
  transition: background-color 130ms ease, border-color 130ms ease;
}
button.showcase-nav-btn:hover {
  background-color: var(--store-surface-hover);
  border-color: var(--store-border-hover);
}
button.showcase-slide-chip {
  background-color: var(--store-surface);
  border: 1px solid var(--store-border);
  border-radius: 999px;
  padding: 4px 11px;
  min-height: 28px;
  font-size: 12px;
  font-weight: 600;
  box-shadow: none;
  transition: background-color 130ms ease, border-color 130ms ease;
}
button.showcase-slide-chip:hover {
  background-color: var(--store-surface-hover);
  border-color: var(--store-border-hover);
}
button.showcase-slide-chip-active {
  background-color: var(--store-active-bg);
  border: 1px solid var(--store-active-border);
  border-radius: 999px;
  padding: 4px 11px;
  min-height: 28px;
  font-size: 12px;
  font-weight: 700;
  box-shadow: none;
}

/* ── Editorial Collection Gradient Story Cards ── */
.collection-card-purple {
  background-image:
    linear-gradient(142deg,
      rgba(139, 92, 246, 0.34) 0%,
      rgba(217, 70, 239, 0.16) 52%,
      var(--store-surface) 100%);
  border: 1px solid rgba(167, 139, 250, 0.34);
  border-radius: 18px;
  box-shadow: var(--store-glint);
  padding: 0;
}
.collection-card-green {
  background-image:
    linear-gradient(142deg,
      rgba(16, 185, 129, 0.32) 0%,
      rgba(6, 182, 212, 0.14) 52%,
      var(--store-surface) 100%);
  border: 1px solid rgba(52, 211, 153, 0.34);
  border-radius: 18px;
  box-shadow: var(--store-glint);
  padding: 0;
}
.collection-card-blue {
  background-image:
    linear-gradient(142deg,
      rgba(59, 130, 246, 0.34) 0%,
      rgba(14, 165, 233, 0.16) 52%,
      var(--store-surface) 100%);
  border: 1px solid rgba(96, 165, 250, 0.36);
  border-radius: 18px;
  box-shadow: var(--store-glint);
  padding: 0;
}
window.store-window.store-light .collection-card-purple {
  background-image:
    linear-gradient(142deg, rgba(139, 92, 246, 0.22) 0%, rgba(217, 70, 239, 0.09) 55%, rgba(255, 255, 255, 0.88) 100%);
}
window.store-window.store-light .collection-card-green {
  background-image:
    linear-gradient(142deg, rgba(16, 185, 129, 0.22) 0%, rgba(6, 182, 212, 0.08) 55%, rgba(255, 255, 255, 0.88) 100%);
}
window.store-window.store-light .collection-card-blue {
  background-image:
    linear-gradient(142deg, rgba(59, 130, 246, 0.22) 0%, rgba(14, 165, 233, 0.09) 55%, rgba(255, 255, 255, 0.88) 100%);
}
.collection-card-purple:hover,
.collection-card-green:hover,
.collection-card-blue:hover {
  border-color: var(--store-border-hover);
}
.collection-eyebrow {
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.08em;
  color: var(--store-muted);
}
.collection-title {
  font-size: 18px;
  font-weight: 800;
  letter-spacing: -0.02em;
}
.collection-icon-dock {
  background-color: rgba(0, 0, 0, 0.22);
  border: 1px solid rgba(255, 255, 255, 0.10);
  border-radius: 12px;
  padding: 6px 8px;
}
window.store-window.store-light .collection-icon-dock {
  background-color: rgba(255, 255, 255, 0.72);
  border-color: rgba(15, 23, 42, 0.09);
}

/* ── Community Favorites Sparkline Spotlight ── */
.fav-spotlight-card {
  background-image:
    linear-gradient(155deg, rgba(244, 63, 94, 0.18) 0%, var(--store-surface) 58%);
  border: 1px solid rgba(251, 113, 133, 0.30);
  border-radius: 18px;
  box-shadow: var(--store-glint);
}
window.store-window.store-light .fav-spotlight-card {
  background-image:
    linear-gradient(155deg, rgba(244, 63, 94, 0.12) 0%, rgba(255, 255, 255, 0.90) 60%);
}

/* ── Wrapped Tinted Glass Shelf Container ── */
.shelf-container-emerald {
  background-image:
    linear-gradient(160deg, rgba(16, 185, 129, 0.14) 0%, rgba(6, 182, 212, 0.05) 55%, var(--store-surface) 100%);
  border: 1px solid rgba(52, 211, 153, 0.25);
  border-radius: 20px;
  box-shadow: var(--store-glint);
}
window.store-window.store-light .shelf-container-emerald {
  background-image:
    linear-gradient(160deg, rgba(16, 185, 129, 0.12) 0%, rgba(255, 255, 255, 0.85) 65%);
}

/* ── Top Charts Ranked Leaderboard ── */
.chart-rank-num {
  font-size: 21px;
  font-weight: 800;
  color: var(--store-subtle);
  min-width: 26px;
}
.chart-rank-top {
  font-size: 22px;
  font-weight: 800;
  color: var(--store-accent-text);
  min-width: 26px;
}
.leaderboard-row {
  background-color: transparent;
  border: 1px solid transparent;
  border-radius: 10px;
  padding: 6px 8px;
  transition: background-color 130ms ease, border-color 130ms ease;
}
.leaderboard-row:hover {
  background-color: var(--store-surface-hover);
  border-color: var(--store-border);
}

/* ── Category Portal Tiles (Dark + Light) ── */
.cat-portal-create {
  background-image: linear-gradient(130deg, rgba(168, 85, 247, 0.24), var(--store-surface) 75%);
  border: 1px solid rgba(192, 132, 252, 0.28);
  border-radius: 14px;
  padding: 0;
}
.cat-portal-develop {
  background-image: linear-gradient(130deg, rgba(6, 182, 212, 0.24), var(--store-surface) 75%);
  border: 1px solid rgba(34, 211, 238, 0.28);
  border-radius: 14px;
  padding: 0;
}
.cat-portal-play {
  background-image: linear-gradient(130deg, rgba(16, 185, 129, 0.24), var(--store-surface) 75%);
  border: 1px solid rgba(52, 211, 153, 0.28);
  border-radius: 14px;
  padding: 0;
}
.cat-portal-work {
  background-image: linear-gradient(130deg, rgba(245, 158, 11, 0.22), var(--store-surface) 75%);
  border: 1px solid rgba(251, 191, 36, 0.28);
  border-radius: 14px;
  padding: 0;
}
.cat-portal-chat {
  background-image: linear-gradient(130deg, rgba(59, 130, 246, 0.24), var(--store-surface) 75%);
  border: 1px solid rgba(96, 165, 250, 0.28);
  border-radius: 14px;
  padding: 0;
}
.cat-portal-utilities {
  background-image: linear-gradient(130deg, rgba(148, 163, 184, 0.20), var(--store-surface) 75%);
  border: 1px solid rgba(148, 163, 184, 0.28);
  border-radius: 14px;
  padding: 0;
}
window.store-window.store-light .cat-portal-create {
  background-image: linear-gradient(130deg, rgba(168, 85, 247, 0.16), rgba(255, 255, 255, 0.86) 75%);
}
window.store-window.store-light .cat-portal-develop {
  background-image: linear-gradient(130deg, rgba(6, 182, 212, 0.16), rgba(255, 255, 255, 0.86) 75%);
}
window.store-window.store-light .cat-portal-play {
  background-image: linear-gradient(130deg, rgba(16, 185, 129, 0.16), rgba(255, 255, 255, 0.86) 75%);
}
window.store-window.store-light .cat-portal-work {
  background-image: linear-gradient(130deg, rgba(245, 158, 11, 0.16), rgba(255, 255, 255, 0.86) 75%);
}
window.store-window.store-light .cat-portal-chat {
  background-image: linear-gradient(130deg, rgba(59, 130, 246, 0.16), rgba(255, 255, 255, 0.86) 75%);
}
window.store-window.store-light .cat-portal-utilities {
  background-image: linear-gradient(130deg, rgba(100, 116, 139, 0.14), rgba(255, 255, 255, 0.86) 75%);
}

/* ── Screenshot & Dominant-Color Media Wells ── */
.shot-frame {
  background-color: rgb(0 0 0 / 24%);
  border: 1px solid var(--store-border);
  border-radius: 12px;
}
window.store-window.store-light .shot-frame {
  background-color: rgb(15 23 42 / 5%);
}
.shot-frame-frameless {
  background-color: rgb(0 0 0 / 20%);
  border: none;
  border-radius: 0px;
}
window.store-window.store-light .shot-frame-frameless {
  background-color: rgb(15 23 42 / 4%);
}
.shot-stage-contain {
  background-image:
    radial-gradient(circle at 50% 45%, rgb(255 255 255 / 12%) 0%, rgb(0 0 0 / 26%) 100%);
}
window.store-window.store-light .shot-stage-contain {
  background-image:
    radial-gradient(circle at 50% 45%, rgb(15 23 42 / 4%) 0%, rgb(15 23 42 / 11%) 100%);
}
.lightbox-btn {
  padding: 0;
  border: none;
  background: transparent;
  box-shadow: none;
}
.hero-dot-btn {
  padding: 2px 6px;
  min-height: 24px;
  min-width: 24px;
  border-radius: 999px;
}

/* ── 590px Glass Detail Drawer & Screenshot Lightbox ── */
.drawer-app-title {
  font-size: 22px;
  font-weight: 800;
  letter-spacing: -0.02em;
}
.drawer-section-title {
  font-size: 16px;
  font-weight: 700;
}
.drawer-stat-label {
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.06em;
  color: var(--store-subtle);
}
button.drawer-back-btn {
  background-color: var(--store-pill-bg);
  border: 1px solid var(--store-border);
  border-radius: 999px;
  padding: 3px 10px;
  min-height: 26px;
  font-size: 12px;
  font-weight: 600;
  box-shadow: none;
}
button.drawer-back-btn:hover {
  background-color: var(--store-pill-hover);
  border-color: var(--store-border-hover);
}

/* ── Unified Updates Page (Step 16: APT System Updates + Flatpak App Updates) ── */
.updates-reboot-banner {
  background-image:
    linear-gradient(125deg, rgba(245, 158, 11, 0.24) 0%, rgba(234, 88, 12, 0.12) 48%, var(--store-surface) 100%);
  border: 1px solid rgba(251, 191, 36, 0.42);
  border-radius: 16px;
  box-shadow: var(--store-glint);
}
window.store-window.store-light .updates-reboot-banner {
  background-image:
    linear-gradient(125deg, rgba(245, 158, 11, 0.16) 0%, rgba(251, 191, 36, 0.08) 50%, rgba(255, 255, 255, 0.90) 100%);
  border-color: rgba(217, 119, 6, 0.36);
}
.updates-security-pill {
  background-color: rgba(244, 63, 94, 0.18);
  border: 1px solid rgba(251, 113, 133, 0.36);
  color: #fda4af;
  border-radius: 999px;
  padding: 2px 9px;
  font-size: 11px;
  font-weight: 700;
}
window.store-window.store-light .updates-security-pill {
  background-color: rgba(225, 29, 72, 0.11);
  border-color: rgba(225, 29, 72, 0.28);
  color: #be123c;
}
.updates-btrfs-pill {
  background-color: rgba(16, 185, 129, 0.16);
  border: 1px solid rgba(52, 211, 153, 0.34);
  color: #6ee7b7;
  border-radius: 999px;
  padding: 3px 10px;
  font-size: 11.5px;
  font-weight: 700;
}
window.store-window.store-light .updates-btrfs-pill {
  background-color: rgba(5, 150, 105, 0.11);
  border-color: rgba(5, 150, 105, 0.28);
  color: #047857;
}
.updates-btrfs-icon {
  color: #34d399;
}
window.store-window.store-light .updates-btrfs-icon {
  color: #059669;
}
.updates-pkg-row {
  background-color: var(--store-surface);
  border: 1px solid var(--store-border);
  border-radius: 12px;
}
.updates-divider {
  min-height: 1px;
  background-color: var(--store-border);
}
.updates-log-well {
  background-color: rgba(0, 0, 0, 0.26);
  border: 1px solid var(--store-border);
  border-radius: 10px;
  padding: 8px 10px;
}
window.store-window.store-light .updates-log-well {
  background-color: rgba(15, 23, 42, 0.04);
  border-color: rgba(15, 23, 42, 0.10);
}
textview.updates-log-view,
textview.updates-log-view text {
  background-color: transparent;
  font-size: 11.5px;
}
.badge-updates-alert {
  background-color: color-mix(in srgb, var(--store-accent) 22%, transparent);
  border: 1px solid color-mix(in srgb, var(--store-accent-text) 42%, transparent);
  color: var(--store-accent-text);
  border-radius: 999px;
  padding: 1px 8px;
  font-size: 11px;
  font-weight: 700;
}
window.store-window.store-light .badge-updates-alert {
  background-color: color-mix(in srgb, var(--store-accent) 14%, rgba(255, 255, 255, 0.72));
  border-color: color-mix(in srgb, var(--store-accent) 36%, transparent);
  color: var(--store-accent-text);
}
button.updates-reboot-btn {
  background-color: rgba(245, 158, 11, 0.16);
  border: 1px solid rgba(251, 191, 36, 0.42);
  color: #fde68a;
  border-radius: 999px;
  padding: 4px 14px;
  min-height: 28px;
  font-size: 12px;
  font-weight: 700;
  box-shadow: none;
  transition: background-color 130ms ease, border-color 130ms ease;
}
button.updates-reboot-btn:hover {
  background-color: rgba(245, 158, 11, 0.26);
  border-color: rgba(251, 191, 36, 0.62);
}
window.store-window.store-light button.updates-reboot-btn {
  background-color: rgba(217, 119, 6, 0.12);
  border-color: rgba(217, 119, 6, 0.36);
  color: #92400e;
}
window.store-window.store-light button.updates-reboot-btn:hover {
  background-color: rgba(217, 119, 6, 0.20);
  border-color: rgba(217, 119, 6, 0.54);
}
"""

_INSTALLED_DISPLAYS: set[int] = set()


def build_css_provider(*, error_sink: list[str] | None = None) -> Gtk.CssProvider:
    """Create a Gtk.CssProvider loaded with STORE_CSS, capturing any parser diagnostics."""
    provider = Gtk.CssProvider()

    def _on_parsing_error(_prov: Gtk.CssProvider, section: Gtk.CssSection, err: object) -> None:
        msg = f"{section.to_string()}: {err}"
        if error_sink is not None:
            error_sink.append(msg)

    provider.connect("parsing-error", _on_parsing_error)
    provider.load_from_string(STORE_CSS)
    return provider


def install_store_css(
    display: Gdk.Display | None = None,
    *,
    error_sink: list[str] | None = None,
) -> Gtk.CssProvider | None:
    """Install the Glass Card v1.3 Airy stylesheet once per GDK display."""
    target = display or Gdk.Display.get_default()
    if target is None:
        return None
    display_key = hash(target)
    if display_key in _INSTALLED_DISPLAYS and error_sink is None:
        return None
    provider = build_css_provider(error_sink=error_sink)
    if display_key not in _INSTALLED_DISPLAYS:
        Gtk.StyleContext.add_provider_for_display(
            target, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        _INSTALLED_DISPLAYS.add(display_key)
    return provider


def set_window_category_tint(window: Gtk.Window, cat_key: str | None) -> str | None:
    """Apply one per-category ambient canvas tint class, clearing any previous tint."""
    resolved = cat_key if cat_key in TINT_KEYS else None
    target_cls = f"tint-{resolved}" if resolved else None
    for key in TINT_KEYS:
        cls = f"tint-{key}"
        if cls == target_cls:
            window.add_css_class(cls)
        else:
            window.remove_css_class(cls)
    return resolved


def apply_store_theme(window: Gtk.Window) -> Callable[[], None]:
    """Attach Glass Card v1.3 Airy styling and live dark/light sync to a window."""
    install_store_css(window.get_display())
    window.add_css_class("store-window")

    style_manager = Adw.StyleManager.get_default()

    def _sync_dark(*_args: object) -> None:
        if style_manager.get_dark():
            window.add_css_class("store-dark")
            window.remove_css_class("store-light")
        else:
            window.add_css_class("store-light")
            window.remove_css_class("store-dark")

    _sync_dark()
    handler_id = style_manager.connect("notify::dark", _sync_dark)

    def _cleanup(*_args: object) -> None:
        nonlocal handler_id
        if handler_id:
            try:
                style_manager.disconnect(handler_id)
            except Exception:
                pass
            handler_id = 0

    window.connect("destroy", _cleanup)
    return _sync_dark
