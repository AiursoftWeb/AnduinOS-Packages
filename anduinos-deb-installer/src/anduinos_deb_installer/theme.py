"""Glass Card v1.3 (`focus` tier) CSS stylesheet for anduinos-deb-installer.

Synchronizes automatically with system light/dark mode and `anduinos-theme-sync`
via native Libadwaita `--accent-bg-color` CSS tokens with zero deprecated GTK4 syntax.
"""

from __future__ import annotations

GLASS_FOCUS_CSS = """
/* ── AnduinOS Glass Card v1.3 — Focus Tier (Single-Window Utility) ─────── */
window.deb-installer {
  --headerbar-bg-color: transparent;
  --headerbar-backdrop-color: transparent;
  --headerbar-shade-color: transparent;
  --headerbar-border-color: transparent;
  --view-bg-color: transparent;
  --card-shade-color: transparent;
}
window.deb-installer headerbar {
  background: transparent;
  box-shadow: none;
}

/* Focus Dark (Glass Card v1.3: 5% surface / 9% border / 11% top glint) */
window.deb-installer.deb-dark {
  background-image:
    radial-gradient(ellipse 68% 52% at 60% 18%, color-mix(in srgb, var(--accent-bg-color) 18%, transparent) 0%, transparent 72%),
    linear-gradient(220deg, color-mix(in srgb, #446292 22%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #161c28 0%, #101520 56%, #0c1018 100%);
  --deb-surface: rgb(255 255 255 / 5%);
  --deb-surface-hover: rgb(255 255 255 / 9%);
  --deb-border: rgb(255 255 255 / 9%);
  --deb-border-accent: color-mix(in srgb, var(--accent-bg-color) 46%, transparent);
  --deb-glint: inset 0 1px 0 rgb(255 255 255 / 11%);
  --deb-well-bg: rgb(0 0 0 / 26%);
  --deb-well-border: rgb(255 255 255 / 9%);
  --deb-btn-sec-bg: rgb(255 255 255 / 8%);
  --deb-btn-sec-border: rgb(255 255 255 / 16%);
  --deb-ok-bg: rgba(46, 194, 126, 0.16);
  --deb-ok-border: rgba(46, 194, 126, 0.36);
  --deb-ok-fg: #57e389;
  --deb-info-bg: color-mix(in srgb, var(--accent-bg-color) 18%, transparent);
  --deb-info-border: color-mix(in srgb, var(--accent-bg-color) 42%, transparent);
  --deb-info-fg: color-mix(in srgb, var(--accent-bg-color) 45%, white);
  --deb-warn-bg: rgba(245, 166, 35, 0.16);
  --deb-warn-border: rgba(245, 166, 35, 0.42);
  --deb-warn-fg: #f8c663;
  --deb-err-bg: rgba(239, 68, 68, 0.16);
  --deb-err-border: rgba(239, 68, 68, 0.42);
  --deb-err-fg: #ff8080;
  --deb-muted-bg: rgb(255 255 255 / 8%);
  --deb-muted-fg: rgb(255 255 255 / 72%);
}

/* Focus Light (Glass Card v1.3: 78% surface / 8% border / 9% elevation + 92% glint) */
window.deb-installer.deb-light {
  background-image:
    radial-gradient(ellipse 68% 52% at 60% 16%, color-mix(in srgb, var(--accent-bg-color) 13%, transparent) 0%, transparent 72%),
    linear-gradient(220deg, color-mix(in srgb, #cbd6e8 22%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #f3f5fa 0%, #f7f8fc 100%);
  --deb-surface: rgb(255 255 255 / 78%);
  --deb-surface-hover: rgb(255 255 255 / 94%);
  --deb-border: rgb(15 23 42 / 8%);
  --deb-border-accent: color-mix(in srgb, var(--accent-bg-color) 44%, transparent);
  --deb-glint: 0 1px 3px rgb(15 23 42 / 9%), inset 0 1px 0 rgb(255 255 255 / 92%);
  --deb-well-bg: rgb(15 23 42 / 4%);
  --deb-well-border: rgb(15 23 42 / 9%);
  --deb-btn-sec-bg: rgb(255 255 255 / 86%);
  --deb-btn-sec-border: rgb(15 23 42 / 12%);
  --deb-ok-bg: rgba(22, 163, 74, 0.12);
  --deb-ok-border: rgba(22, 163, 74, 0.32);
  --deb-ok-fg: #15803d;
  --deb-info-bg: color-mix(in srgb, var(--accent-bg-color) 13%, transparent);
  --deb-info-border: color-mix(in srgb, var(--accent-bg-color) 38%, transparent);
  --deb-info-fg: color-mix(in srgb, var(--accent-bg-color) 82%, black);
  --deb-warn-bg: rgba(217, 119, 6, 0.12);
  --deb-warn-border: rgba(217, 119, 6, 0.36);
  --deb-warn-fg: #92400e;
  --deb-err-bg: rgba(220, 38, 38, 0.11);
  --deb-err-border: rgba(220, 38, 38, 0.34);
  --deb-err-fg: #b91c1c;
  --deb-muted-bg: rgb(15 23 42 / 6%);
  --deb-muted-fg: rgb(15 23 42 / 66%);
}

/* Header & Typography */
.deb-installer .deb-header-title {
  font-size: 14.5px;
  font-weight: 700;
}
.deb-installer .deb-hero-title {
  font-size: 26px;
  font-weight: 800;
  letter-spacing: -0.4px;
}
.deb-installer .deb-hero-summary {
  font-size: 14px;
  opacity: 0.78;
}
.deb-installer .deb-spec-line {
  font-size: 12.5px;
  font-weight: 600;
  opacity: 0.64;
  letter-spacing: 0.01em;
}

/* Frosted Hero Emblem */
.deb-installer image.deb-hero-icon {
  padding: 13px;
  border-radius: 18px;
  background-color: var(--deb-surface);
  border: 1px solid var(--deb-border-accent);
  box-shadow: var(--deb-glint);
  color: var(--deb-info-fg);
  transition: border-color 160ms ease, background-color 160ms ease;
}
.deb-installer.deb-drag-over image.deb-hero-icon {
  background-color: var(--deb-info-bg);
  border-color: var(--deb-info-border);
}
.deb-installer image.deb-hero-icon.is-ok {
  color: var(--deb-ok-fg);
  border-color: var(--deb-ok-border);
}
.deb-installer image.deb-hero-icon.is-warn {
  color: var(--deb-warn-fg);
  border-color: var(--deb-warn-border);
}
.deb-installer image.deb-hero-icon.is-err {
  color: var(--deb-err-fg);
  border-color: var(--deb-err-border);
}

/* Glass Cards & PreferencesGroup */
.deb-installer .deb-glass-card,
.deb-installer .deb-version-card,
.deb-installer preferencesgroup list.boxed-list {
  background-color: var(--deb-surface);
  border: 1px solid var(--deb-border);
  box-shadow: var(--deb-glint);
  border-radius: 14px;
}
.deb-installer .deb-version-card {
  padding: 10px 14px;
}
.deb-installer .deb-version-card.is-target {
  border-color: var(--deb-border-accent);
}
.deb-installer .deb-version-card.is-warn {
  border-color: var(--deb-warn-border);
}
.deb-installer .deb-version-card.is-err {
  border-color: var(--deb-err-border);
}
.deb-installer .deb-version-num {
  font-size: 19px;
  font-weight: 800;
  letter-spacing: -0.25px;
}
.deb-installer .deb-version-arrow {
  color: var(--deb-info-fg);
  opacity: 0.85;
}
.deb-installer .deb-version-arrow.is-warn {
  color: var(--deb-warn-fg);
}
.deb-installer .deb-version-arrow.is-err {
  color: var(--deb-err-fg);
}
.deb-installer .deb-bottom-dock {
  border-top: 1px solid var(--deb-border);
  background-color: color-mix(in srgb, var(--deb-surface) 70%, transparent);
}

/* Alert / Banner Glass Cards */
.deb-installer .deb-banner-warn {
  background-color: var(--deb-warn-bg);
  border: 1px solid var(--deb-warn-border);
  color: var(--deb-warn-fg);
  border-radius: 14px;
  padding: 12px 16px;
}
.deb-installer .deb-banner-err {
  background-color: var(--deb-err-bg);
  border: 1px solid var(--deb-err-border);
  color: var(--deb-err-fg);
  border-radius: 14px;
  padding: 12px 16px;
}

.deb-installer preferencesgroup list.boxed-list > row {
  background-color: transparent;
  min-height: 44px;
}

/* Semantic Status Pills */
.deb-installer .deb-pill {
  border-radius: 999px;
  padding: 3px 11px;
  font-size: 11.5px;
  font-weight: 700;
}
.deb-installer .deb-pill-ok {
  background-color: var(--deb-ok-bg);
  color: var(--deb-ok-fg);
}
.deb-installer .deb-pill-info {
  background-color: var(--deb-info-bg);
  color: var(--deb-info-fg);
}
.deb-installer .deb-pill-warn {
  background-color: var(--deb-warn-bg);
  color: var(--deb-warn-fg);
}
.deb-installer .deb-pill-err {
  background-color: var(--deb-err-bg);
  color: var(--deb-err-fg);
}
.deb-installer .deb-pill-muted {
  background-color: var(--deb-muted-bg);
  color: var(--deb-muted-fg);
}

/* Technical Details Well & Buttons */
.deb-installer .deb-tech-well {
  background-color: var(--deb-well-bg);
  border: 1px solid var(--deb-well-border);
  border-radius: 10px;
  padding: 12px 14px;
}
.deb-installer button.deb-primary-btn {
  padding: 11px 30px;
  font-size: 14px;
  font-weight: 700;
}
.deb-installer button.deb-secondary-btn {
  background-color: var(--deb-btn-sec-bg);
  border: 1px solid var(--deb-btn-sec-border);
  padding: 9px 22px;
  font-weight: 600;
}
.deb-installer button.deb-secondary-btn:hover {
  background-color: var(--deb-surface-hover);
}
.deb-installer .deb-footer-note {
  opacity: 0.65;
}

/* Live Progress Bar & Monospace APT Log */
.deb-installer progressbar.deb-progress-bar trough {
  min-height: 7px;
  border-radius: 999px;
  background-color: var(--deb-well-bg);
}
.deb-installer progressbar.deb-progress-bar progress {
  min-height: 7px;
  border-radius: 999px;
}
.deb-installer textview.deb-log-view,
.deb-installer textview.deb-log-view text {
  background-color: transparent;
  font-size: 11.5px;
}
"""
