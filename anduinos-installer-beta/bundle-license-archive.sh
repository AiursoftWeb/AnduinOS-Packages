#!/usr/bin/env bash
set -euo pipefail
umask 022

cd "$(dirname "$0")"

ARCHIVE_BASE_URL="${ANDUINOS_LICENSE_ARCHIVE_URL:-https://licenses.anduinos.com/archive}"
OUT_DIR="obj/license-archive"
USER_AGENT="AnduinOS-PackageBuilder/1.0"

mkdir -p "$OUT_DIR"

sig_tmp="$OUT_DIR/licenses.bin.sig.tmp"
curl -fsSL --retry 3 --connect-timeout 15 --max-time 60 \
    -A "$USER_AGENT" \
    "$ARCHIVE_BASE_URL/licenses.bin.sig" \
    -o "$sig_tmp"
mv "$sig_tmp" "$OUT_DIR/licenses.bin.sig"

expected_sha256="$(python3 - "$OUT_DIR/licenses.bin.sig" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as stream:
    doc = json.load(stream)
sha = doc.get("sha256") or doc.get("archive_sha256", "")
if not isinstance(sha, str) or len(sha) != 64:
    raise SystemExit("Invalid archive_sha256 in licenses.bin.sig")
print(sha.lower())
PY
)"

need_download=1
if [[ -f "$OUT_DIR/licenses.bin" ]]; then
    current_sha256="$(sha256sum "$OUT_DIR/licenses.bin" | awk '{print $1}')"
    if [[ "$current_sha256" == "$expected_sha256" ]]; then
        need_download=0
    fi
fi

if [[ "$need_download" -eq 1 ]]; then
    bin_tmp="$OUT_DIR/licenses.bin.tmp"
    curl -fsSL --retry 3 --connect-timeout 15 --max-time 300 \
        -A "$USER_AGENT" \
        "$ARCHIVE_BASE_URL/licenses.bin" \
        -o "$bin_tmp"
    mv "$bin_tmp" "$OUT_DIR/licenses.bin"
fi

# Verify SHA-256 and Ed25519 signature against the pinned public key before packaging.
PYTHONPATH="../anduinos-license-client/src${PYTHONPATH:+:$PYTHONPATH}" \
    python3 -m anduinos_license.cli verify-archive "$OUT_DIR"
