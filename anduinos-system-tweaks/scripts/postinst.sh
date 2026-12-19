#!/bin/sh
set -e
if [ "$1" = "configure" ]; then
    sysctl --system >/dev/null 2>&1 || true
    if command -v systemd-tmpfiles >/dev/null 2>&1; then
        systemd-tmpfiles --create /usr/lib/tmpfiles.d/20-anduinos-btrfs-nocow.conf >/dev/null 2>&1 || true
    fi
    if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
        systemctl daemon-reload >/dev/null 2>&1 || true
        systemctl try-restart systemd-journald.service >/dev/null 2>&1 || true
    fi
    if [ -f /usr/lib/modules-load.d/anduinos-ntsync.conf ] && [ -d /run/systemd/system ] && command -v modprobe >/dev/null 2>&1; then
        modprobe ntsync >/dev/null 2>&1 || true
    fi
    if [ -S /run/udev/control ] && command -v udevadm >/dev/null 2>&1; then
        udevadm control --reload-rules >/dev/null 2>&1 || true
    fi
fi
#DEBHELPER#
exit 0
