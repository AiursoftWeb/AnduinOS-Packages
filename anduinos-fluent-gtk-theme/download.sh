#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ── Build-time dependency guards ──
source "$SCRIPT_DIR/../lib/build-guards.sh"
need_cmd git
need_cmd patch patch
need_cmd sassc

FLUENT_GTK_COMMIT="7a49a464b0188c340101c52965c18190b1c694cf"

rm -rf "$SCRIPT_DIR/deploy" /tmp/Fluent-gtk-theme
git clone https://github.com/vinceliuice/Fluent-gtk-theme.git /tmp/Fluent-gtk-theme
git -C /tmp/Fluent-gtk-theme checkout --detach "$FLUENT_GTK_COMMIT"

echo "Applying AnduinOS patches (upstream PR #240)..."
patch --batch --forward --fuzz=0 --directory="/tmp/Fluent-gtk-theme" --strip=1 \
    < "$SCRIPT_DIR/patches/popup-separator-min-height.patch"

echo "Building Fluent GTK theme (all colors, noborder + round)..."
mkdir -p "$SCRIPT_DIR/deploy/themes"
(
    cd /tmp/Fluent-gtk-theme
    # sassc is required at build time; GS_VERSION defaults to 48-0 when
    # gnome-shell is not installed on the build server.
    ./install.sh --tweaks noborder round --theme all -d "$SCRIPT_DIR/deploy/themes"
)

# Verify sassc actually produced output — install.sh has no set -e and
# may silently continue if sassc crashes or is missing.
echo "Verifying built CSS files..."
missing=0
unpatched=0
for theme_dir in "$SCRIPT_DIR"/deploy/themes/*/; do
    theme_name="$(basename "$theme_dir")"
    for css in gtk-3.0/gtk.css gtk-3.0/gtk-dark.css gtk-4.0/gtk.css gtk-4.0/gtk-dark.css gnome-shell/gnome-shell.css; do
        if [ ! -f "$theme_dir/$css" ]; then
            echo "ERROR: $css missing in $theme_name" >&2
            missing=$((missing + 1))
        fi
    done
    shell_css="$theme_dir/gnome-shell/gnome-shell.css"
    if [ -f "$shell_css" ]; then
        if ! awk '/^\.popup-separator-menu-item \{/{in_block=1} in_block && /min-height:/{ok=1} in_block && /\}/{in_block=0} END{exit !ok}' "$shell_css"; then
            echo "ERROR: .popup-separator-menu-item missing min-height in $theme_name" >&2
            unpatched=$((unpatched + 1))
        fi
    fi
done
if [ "$missing" -gt 0 ] || [ "$unpatched" -gt 0 ]; then
    echo "ERROR: $missing missing CSS file(s), $unpatched unpatched shell theme(s) — build is incomplete." >&2
    exit 1
fi

install -m 644 /tmp/Fluent-gtk-theme/COPYING "$SCRIPT_DIR/deploy/COPYING"
rm -rf /tmp/Fluent-gtk-theme
echo "Done. Pre-built GTK themes are in deploy/themes/."
