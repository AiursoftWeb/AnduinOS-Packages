#!/bin/sh
set -e

if [ "$1" = "remove" ] || [ "$1" = "purge" ]; then
    if [ -S /run/udev/control ] && command -v udevadm >/dev/null 2>&1; then
        udevadm control --reload-rules >/dev/null 2>&1 || true
        if [ -d /run/systemd/system ]; then
            udevadm trigger --action=change --subsystem-match=hidraw >/dev/null 2>&1 || true
            udevadm trigger --action=change --subsystem-match=misc --sysname-match=uinput >/dev/null 2>&1 || true
        fi
    fi
fi

#DEBHELPER#
exit 0
