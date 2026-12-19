#!/bin/sh
set -e
case "${1:-}" in
    remove|deconfigure)
        if command -v systemctl >/dev/null 2>&1; then
            systemctl disable --now iw-set-regdomain.path >/dev/null 2>&1 || true
            systemctl stop iw-set-regdomain.service >/dev/null 2>&1 || true
        fi
        ;;
esac
