#!/usr/bin/env bash
# Pin the last GTK 3 DING release advertised for GNOME Shell 50.
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/../lib/build-guards.sh"
need_cmd patch patch

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
archive="$(mktemp)"
trap 'rm -f "$archive"' EXIT

curl --fail --location --silent --show-error --retry 3 \
    'https://extensions.gnome.org/review/download/72024.shell-extension.zip' \
    --output "$archive"
printf '%s  %s\n' \
    '429171dda75a6d449650679c77370fb7edd17b9b183d68e54ab6892ab478a3f3' \
    "$archive" | sha256sum --check --status

for suite in noble resolute stonking; do
    destination="$script_dir/deploy/$suite/ding@rastersoft.com"
    rm -rf "$destination"
    mkdir -p "$destination"
    unzip -q "$archive" -d "$destination"
    # The upstream ZIP marks metadata.json private; system extensions must be
    # readable by every desktop user after dpkg installs them as root.
    find "$destination" -type d -exec chmod 755 {} +
    find "$destination" -type f -exec chmod 644 {} +
    python3 - "$destination/metadata.json" "$suite" <<'PY'
import json
import sys

from pathlib import Path

metadata = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
shell = {"noble": "46", "resolute": "50", "stonking": "51"}[sys.argv[2]]
if (metadata.get("uuid"), metadata.get("version")) != ("ding@rastersoft.com", 85):
    raise SystemExit("Downloaded DING is not version 85")
if shell == "51":
    # Keep the GTK 3 variant; validate this compatibility target in GNOME 51.
    metadata["shell-version"].append(shell)
    Path(sys.argv[1]).write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
if shell not in metadata.get("shell-version", []):
    raise SystemExit(f"DING v85 does not declare GNOME Shell {shell} support")
PY
    patch --batch --forward --fuzz=0 --directory="$destination" --strip=1 \
        < "$script_dir/patches/require-dual-gpu-for-discrete-gpu-menu.patch"
    patch --batch --forward --fuzz=0 --directory="$destination" --strip=1 \
        < "$script_dir/patches/activate-settings-panels-without-token-loss.patch"
    # Retain GTK 3 on GNOME 50/51; do not switch desktop implementations.
    if [[ "$suite" == resolute || "$suite" == stonking ]]; then
        patch --batch --forward --fuzz=0 --directory="$destination" --strip=1 \
            < "$script_dir/patches/skip-unmapped-focus-targets.patch"
    fi
    chmod 755 "$destination/app/ding.js"
    glib-compile-schemas "$destination/schemas"
    chmod 644 "$destination/schemas/gschemas.compiled"
done
