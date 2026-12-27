#!/usr/bin/env bash
# Compile the AnduinOS License Client / aosver gettext catalogs for packaging.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
domain="anduinos-about"
po_dir="$root/po"
pot_file="$po_dir/$domain.pot"
locale_dir="$root/locale"

if [[ ! -s "$pot_file" ]] || ! grep -q '^msgid ".' "$pot_file"; then
    echo "Translation template $pot_file is missing or empty." >&2
    exit 1
fi

rm -rf "$locale_dir"
shopt -s nullglob
catalogs=("$po_dir"/*.po)
if (( ${#catalogs[@]} == 0 )); then
    echo "No license-client translation catalogs found." >&2
    exit 1
fi
for catalog in "${catalogs[@]}"; do
    locale="$(basename "$catalog" .po)"
    if [[ "$locale" != "en_US" ]]; then
        msgcmp --use-untranslated --no-fuzzy-matching \
            "$catalog" "$pot_file"
        if ! msgattrib --translated --no-obsolete "$catalog" \
            | awk '/^msgid "./ { found = 1 } END { exit found ? 0 : 1 }'; then
            echo "No active translated messages in $catalog." >&2
            exit 1
        fi
        if msgattrib --untranslated --no-obsolete "$catalog" \
            | awk '/^msgid / { count += 1 } END { exit count > 1 ? 0 : 1 }'; then
            echo "Untranslated messages remain in $catalog." >&2
            exit 1
        fi
        if msgattrib --only-fuzzy --no-obsolete "$catalog" \
            | awk '/^msgid / { count += 1 } END { exit count > 1 ? 0 : 1 }'; then
            echo "Fuzzy messages remain in $catalog." >&2
            exit 1
        fi
    fi
    target="$locale_dir/$locale/LC_MESSAGES"
    mkdir -p "$target"
    msgfmt --check --check-format "$catalog" -o "$target/$domain.mo"
done
