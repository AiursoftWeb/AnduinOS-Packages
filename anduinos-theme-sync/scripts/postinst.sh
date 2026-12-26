#!/bin/sh
set -e
if [ "$1" = "configure" ]; then
    systemctl --global enable theme-sync.service || true
    if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
        for bus in /run/user/[0-9]*/bus; do
            [ -S "$bus" ] || continue
            uid=${bus%/bus}
            manager="--machine=${uid##*/}@.host"
            systemctl --user "$manager" daemon-reload >/dev/null 2>&1 || true
            systemctl --user "$manager" --quiet is-active graphical-session.target || continue
            case "$(systemctl --user "$manager" is-enabled theme-sync.service 2>/dev/null || true)" in
                disabled|masked|masked-runtime) continue ;;
            esac
            systemctl --user "$manager" try-restart theme-sync.service >/dev/null 2>&1 || true
        done
    fi
fi
#DEBHELPER#
exit 0
