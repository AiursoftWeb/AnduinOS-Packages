#!/bin/sh
set -e

case "$1" in
    configure)
        if [ -x /usr/libexec/anduinos-wallpapers-pro/sync-wallpapers ]; then
            /usr/libexec/anduinos-wallpapers-pro/sync-wallpapers || true
        fi
        ;;
esac

exit 0
