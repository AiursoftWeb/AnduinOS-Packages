#!/bin/sh
set -eu
umask 022
for po_file in po/*.po; do
    [ -f "$po_file" ] || continue
    locale_name="$(basename "$po_file" .po)"
    output_dir="locale/$locale_name/LC_MESSAGES"
    mkdir -p "$output_dir"
    chmod 755 "locale" "locale/$locale_name" "$output_dir"
    msgfmt --check --output-file="$output_dir/anduinos-kiosk.mo" "$po_file"
    chmod 644 "$output_dir/anduinos-kiosk.mo"
done
