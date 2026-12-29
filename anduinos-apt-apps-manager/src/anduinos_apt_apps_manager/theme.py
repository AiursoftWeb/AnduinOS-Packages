"""Glass Card v1.3 (`focus` tier) CSS stylesheet for anduinos-apt-apps-manager.

Synchronizes automatically with system light/dark mode and `anduinos-theme-sync`
via native Libadwaita `--accent-bg-color` CSS tokens with zero deprecated GTK4 syntax.
"""

from __future__ import annotations

GLASS_FOCUS_CSS = """
/* ── AnduinOS Glass Card v1.3 — Focus Tier (System Apps Manager) ───────── */
window.apt-apps-manager {
  --headerbar-bg-color: transparent;
  --headerbar-backdrop-color: transparent;
  --headerbar-shade-color: transparent;
  --headerbar-border-color: transparent;
  --view-bg-color: transparent;
  --card-shade-color: transparent;
}
window.apt-apps-manager headerbar {
  background: transparent;
  box-shadow: none;
}

/* Focus Dark (Glass Card v1.3: 5% surface / 9% border / 11% top glint) */
window.apt-apps-manager.apt-dark {
  background-image:
    radial-gradient(ellipse 68% 52% at 60% 18%, color-mix(in srgb, var(--accent-bg-color) 18%, transparent) 0%, transparent 72%),
    linear-gradient(220deg, color-mix(in srgb, #446292 22%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #161c28 0%, #101520 56%, #0c1018 100%);
  --apt-surface: rgb(255 255 255 / 5%);
  --apt-surface-hover: rgb(255 255 255 / 9%);
  --apt-border: rgb(255 255 255 / 9%);
  --apt-border-accent: color-mix(in srgb, var(--accent-bg-color) 46%, transparent);
  --apt-glint: inset 0 1px 0 rgb(255 255 255 / 11%);
  --apt-well-bg: rgb(0 0 0 / 26%);
  --apt-well-border: rgb(255 255 255 / 9%);
  --apt-btn-sec-bg: rgb(255 255 255 / 8%);
  --apt-btn-sec-border: rgb(255 255 255 / 16%);
  --apt-ok-bg: rgba(46, 194, 126, 0.16);
  --apt-ok-border: rgba(46, 194, 126, 0.36);
  --apt-ok-fg: #57e389;
  --apt-info-bg: rgba(96, 165, 250, 0.14);
  --apt-info-border: rgba(96, 165, 250, 0.34);
  --apt-info-fg: #93c5fd;
  --apt-accent-bg: color-mix(in srgb, var(--accent-bg-color) 22%, transparent);
  --apt-accent-border: color-mix(in srgb, var(--accent-bg-color) 52%, transparent);
  --apt-accent-fg: color-mix(in srgb, var(--accent-bg-color) 38%, white);
  --apt-warn-bg: rgba(245, 166, 35, 0.16);
  --apt-warn-border: rgba(245, 166, 35, 0.42);
  --apt-warn-fg: #f8c663;
  --apt-err-bg: rgba(239, 68, 68, 0.16);
  --apt-err-border: rgba(239, 68, 68, 0.42);
  --apt-err-fg: #ff8080;
  --apt-muted-bg: rgb(255 255 255 / 8%);
  --apt-muted-fg: rgb(255 255 255 / 72%);
}

/* Focus Light (Glass Card v1.3: 78% surface / 8% border / 9% elevation + 92% glint) */
window.apt-apps-manager.apt-light {
  background-image:
    radial-gradient(ellipse 68% 52% at 60% 16%, color-mix(in srgb, var(--accent-bg-color) 13%, transparent) 0%, transparent 72%),
    linear-gradient(220deg, color-mix(in srgb, #cbd6e8 22%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #f3f5fa 0%, #f7f8fc 100%);
  --apt-surface: rgb(255 255 255 / 78%);
  --apt-surface-hover: rgb(255 255 255 / 94%);
  --apt-border: rgb(15 23 42 / 8%);
  --apt-border-accent: color-mix(in srgb, var(--accent-bg-color) 44%, transparent);
  --apt-glint: 0 1px 3px rgb(15 23 42 / 9%), inset 0 1px 0 rgb(255 255 255 / 92%);
  --apt-well-bg: rgb(15 23 42 / 4%);
  --apt-well-border: rgb(15 23 42 / 9%);
  --apt-btn-sec-bg: rgb(255 255 255 / 86%);
  --apt-btn-sec-border: rgb(15 23 42 / 12%);
  --apt-ok-bg: rgba(22, 163, 74, 0.12);
  --apt-ok-border: rgba(22, 163, 74, 0.32);
  --apt-ok-fg: #15803d;
  --apt-info-bg: rgba(37, 99, 235, 0.10);
  --apt-info-border: rgba(37, 99, 235, 0.28);
  --apt-info-fg: #1d4ed8;
  --apt-accent-bg: color-mix(in srgb, var(--accent-bg-color) 16%, transparent);
  --apt-accent-border: color-mix(in srgb, var(--accent-bg-color) 46%, transparent);
  --apt-accent-fg: color-mix(in srgb, var(--accent-bg-color) 82%, black);
  --apt-warn-bg: rgba(217, 119, 6, 0.12);
  --apt-warn-border: rgba(217, 119, 6, 0.36);
  --apt-warn-fg: #92400e;
  --apt-err-bg: rgba(220, 38, 38, 0.11);
  --apt-err-border: rgba(220, 38, 38, 0.34);
  --apt-err-fg: #b91c1c;
  --apt-muted-bg: rgb(15 23 42 / 6%);
  --apt-muted-fg: rgb(15 23 42 / 66%);
}

/* Header & Typography */
.apt-apps-manager .apt-header-title {
  font-size: 14.5px;
  font-weight: 700;
}
.apt-apps-manager .apt-hero-title {
  font-size: 26px;
  font-weight: 800;
  letter-spacing: -0.4px;
}
.apt-apps-manager .apt-hero-summary {
  font-size: 14px;
  opacity: 0.78;
}
.apt-apps-manager .apt-spec-line {
  font-size: 12.5px;
  font-weight: 600;
  opacity: 0.64;
  letter-spacing: 0.01em;
}

/* Search & Filter Strip */
.apt-apps-manager searchentry.apt-search-entry {
  background-color: var(--apt-surface);
  border: 1px solid var(--apt-border);
  box-shadow: var(--apt-glint);
  border-radius: 999px;
  min-height: 40px;
  padding-left: 10px;
  padding-right: 10px;
}
.apt-apps-manager searchentry.apt-search-entry:focus-within {
  border-color: var(--apt-border-accent);
}
window.apt-apps-manager togglebutton.apt-filter-pill {
  border-radius: 999px;
  padding: 5px 14px;
  font-size: 12.5px;
  font-weight: 600;
  background-image: none;
  background-color: var(--apt-surface);
  border: 1px solid var(--apt-border);
  box-shadow: var(--apt-glint);
}
window.apt-apps-manager togglebutton.apt-filter-pill:hover {
  background-color: var(--apt-surface-hover);
}
window.apt-apps-manager togglebutton.apt-filter-pill:checked {
  background-image: none;
  background-color: var(--apt-accent-bg);
  border-color: var(--apt-accent-border);
  color: var(--apt-accent-fg);
}

/* Frosted Hero Icon Tile */
.apt-apps-manager .apt-hero-icon-box {
  padding: 12px;
  border-radius: 20px;
  background-color: var(--apt-surface);
  border: 1px solid var(--apt-border-accent);
  box-shadow: var(--apt-glint);
}
.apt-apps-manager .apt-hero-icon-box.is-ok {
  border-color: var(--apt-ok-border);
  color: var(--apt-ok-fg);
}
.apt-apps-manager .apt-hero-icon-box.is-muted {
  border-color: var(--apt-border);
}
.apt-apps-manager .apt-hero-icon-box.is-err {
  border-color: var(--apt-err-border);
  color: var(--apt-err-fg);
}

/* Glass Cards & Lists */
.apt-apps-manager .apt-glass-card,
.apt-apps-manager preferencesgroup list.boxed-list {
  background-color: var(--apt-surface);
  border: 1px solid var(--apt-border);
  box-shadow: var(--apt-glint);
  border-radius: 14px;
}
.apt-apps-manager preferencesgroup list.boxed-list > row {
  background-color: transparent;
  min-height: 48px;
}
.apt-apps-manager .apt-app-row {
  min-height: 58px;
}
.apt-apps-manager .apt-row-chevron {
  opacity: 0.45;
}
.apt-apps-manager .apt-bottom-dock {
  border-top: 1px solid var(--apt-border);
  background-color: color-mix(in srgb, var(--apt-surface) 70%, transparent);
}

/* Semantic Glass Banners */
.apt-apps-manager .apt-banner-info {
  background-color: var(--apt-info-bg);
  border: 1px solid var(--apt-info-border);
  color: var(--apt-info-fg);
  border-radius: 14px;
  padding: 12px 16px;
}
.apt-apps-manager .apt-banner-warn {
  background-color: var(--apt-warn-bg);
  border: 1px solid var(--apt-warn-border);
  color: var(--apt-warn-fg);
  border-radius: 14px;
  padding: 12px 16px;
}
.apt-apps-manager .apt-banner-err {
  background-color: var(--apt-err-bg);
  border: 1px solid var(--apt-err-border);
  color: var(--apt-err-fg);
  border-radius: 14px;
  padding: 12px 16px;
}

/* Semantic Status Pills */
.apt-apps-manager .apt-pill {
  border-radius: 999px;
  padding: 3px 11px;
  font-size: 11.5px;
  font-weight: 700;
}
.apt-apps-manager .apt-pill-ok {
  background-color: var(--apt-ok-bg);
  color: var(--apt-ok-fg);
}
.apt-apps-manager .apt-pill-info {
  background-color: var(--apt-info-bg);
  color: var(--apt-info-fg);
}
.apt-apps-manager .apt-pill-warn {
  background-color: var(--apt-warn-bg);
  color: var(--apt-warn-fg);
}
.apt-apps-manager .apt-pill-err {
  background-color: var(--apt-err-bg);
  color: var(--apt-err-fg);
}
.apt-apps-manager .apt-pill-muted {
  background-color: var(--apt-muted-bg);
  color: var(--apt-muted-fg);
}

/* Technical Details Well & Buttons */
.apt-apps-manager .apt-tech-well {
  background-color: var(--apt-well-bg);
  border: 1px solid var(--apt-well-border);
  border-radius: 10px;
  padding: 12px 14px;
}
.apt-apps-manager button.apt-primary-btn {
  padding: 11px 28px;
  font-size: 14px;
  font-weight: 700;
}
.apt-apps-manager button.apt-secondary-btn {
  background-color: var(--apt-btn-sec-bg);
  border: 1px solid var(--apt-btn-sec-border);
  padding: 9px 22px;
  font-weight: 600;
}
.apt-apps-manager button.apt-secondary-btn:hover {
  background-color: var(--apt-surface-hover);
}
.apt-apps-manager .apt-footer-note {
  opacity: 0.65;
}

/* Live Progress Bar & Monospace APT Log */
.apt-apps-manager progressbar.apt-progress-bar trough {
  min-height: 7px;
  border-radius: 999px;
  background-color: var(--apt-well-bg);
}
.apt-apps-manager progressbar.apt-progress-bar progress {
  min-height: 7px;
  border-radius: 999px;
}
.apt-apps-manager textview.apt-log-view,
.apt-apps-manager textview.apt-log-view text {
  background-color: transparent;
  font-size: 11.5px;
}
"""
