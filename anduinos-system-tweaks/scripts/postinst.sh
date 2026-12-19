#!/bin/sh
set -e
if [ "$1" = "configure" ]; then
    sysctl --system >/dev/null 2>&1 || true
    if command -v systemd-tmpfiles >/dev/null 2>&1; then
        systemd-tmpfiles --create /usr/lib/tmpfiles.d/20-anduinos-btrfs-nocow.conf >/dev/null 2>&1 || true
    fi
    if command -v systemctl >/dev/null 2>&1; then
        if [ -d /run/systemd/system ]; then
            systemctl daemon-reload >/dev/null 2>&1 || true
        fi
        if [ -z "${2:-}" ] || dpkg --compare-versions "$2" lt "2.1.1-3"; then
            case "$(systemctl is-enabled iw-set-regdomain.path 2>/dev/null || true)" in
                masked|masked-runtime) ;;
                *)
                    systemctl enable iw-set-regdomain.path >/dev/null 2>&1 || true
                    ;;
            esac
        fi
        if [ -d /run/systemd/system ]; then
            systemctl try-restart systemd-journald.service >/dev/null 2>&1 || true
            case "$(systemctl is-enabled iw-set-regdomain.path 2>/dev/null || true)" in
                enabled|enabled-runtime|static|indirect)
                    systemctl start iw-set-regdomain.path >/dev/null 2>&1 || true
                    ;;
            esac
            if [ -z "${2:-}" ] || dpkg --compare-versions "$2" lt "2.1.1-3"; then
                systemctl start iw-set-regdomain.service >/dev/null 2>&1 || true
            fi
        fi
    fi
    if [ -f /usr/lib/modules-load.d/anduinos-ntsync.conf ] && [ -d /run/systemd/system ] && command -v modprobe >/dev/null 2>&1; then
        modprobe ntsync >/dev/null 2>&1 || true
    fi
    if [ -S /run/udev/control ] && command -v udevadm >/dev/null 2>&1; then
        udevadm control --reload-rules >/dev/null 2>&1 || true
    fi
fi
