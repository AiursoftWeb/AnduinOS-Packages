#!/bin/sh
set -e
if [ "$1" = "configure" ]; then
    sysctl --system >/dev/null 2>&1 || true
    if command -v systemd-tmpfiles >/dev/null 2>&1; then
        systemd-tmpfiles --create /usr/lib/tmpfiles.d/20-anduinos-btrfs-nocow.conf >/dev/null 2>&1 || true
    fi
    if [ -n "${2:-}" ] && dpkg --compare-versions "$2" lt "2.1.1-4"; then
        # Clean up any dangling enablement symlink left by 2.1.1-3 if
        # anduinos-network-tweaks was not installed to take over the unit.
        if [ ! -e /lib/systemd/system/iw-set-regdomain.path ] && [ ! -e /usr/lib/systemd/system/iw-set-regdomain.path ]; then
            if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
                systemctl stop iw-set-regdomain.path iw-set-regdomain.service >/dev/null 2>&1 || true
            fi
            rm -f /etc/systemd/system/multi-user.target.wants/iw-set-regdomain.path
        fi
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
