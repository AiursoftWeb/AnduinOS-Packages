#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

# Updating this trust anchor requires a reviewed source change.
readonly key_sha256=a9722cf829803652c923a2fc5ecabc9212bab40b397d4698a31411ee9ce82ba6
readonly key_url=https://esrp-sign.aiursoft.com/SigningKeys/PublicKey/fbf98d09-7062-486d-bbb0-19f4aae2c20e
mkdir -p deploy
temporary=$(mktemp deploy/.signing-key.XXXXXX)
trap 'rm -f "$temporary"' EXIT
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --connect-timeout 15 --max-time 120 --retry 3 --output "$temporary" "$key_url"
if ! printf '%s  %s\n' "$key_sha256" "$temporary" | sha256sum --check --status; then
    echo 'Official offline-update signing key checksum mismatch; refusing to build.' >&2
    exit 1
fi
chmod 0644 "$temporary"
mv "$temporary" deploy/anduinos-offline-updates.gpg
