#!/bin/sh
set -eu
for po_file in po/*.po; do
    [ -f "$po_file" ] || continue
    locale_name="$(basename "$po_file" .po)"
    output_dir="locale/$locale_name/LC_MESSAGES"
    mkdir -p "$output_dir"
    msgfmt --check --output-file="$output_dir/anduinos-kiosk.mo" "$po_file"
done
