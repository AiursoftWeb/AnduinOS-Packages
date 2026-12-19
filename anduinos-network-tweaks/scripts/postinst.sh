#!/bin/sh
set -e
if [ "$1" = "configure" ]; then
    if command -v systemctl >/dev/null 2>&1; then
        if [ -d /run/systemd/system ]; then
            systemctl daemon-reload >/dev/null 2>&1 || true
        fi
        if [ -z "${2:-}" ]; then
            case "$(systemctl is-enabled iw-set-regdomain.path 2>/dev/null || true)" in
                masked|masked-runtime) ;;
                *)
                    systemctl enable iw-set-regdomain.path >/dev/null 2>&1 || true
                    ;;
            esac
        fi
        if [ -d /run/systemd/system ]; then
            case "$(systemctl is-enabled iw-set-regdomain.path 2>/dev/null || true)" in
                enabled|enabled-runtime|static|indirect)
                    systemctl start iw-set-regdomain.path >/dev/null 2>&1 || true
                    ;;
            esac
            if [ -z "${2:-}" ]; then
                systemctl start iw-set-regdomain.service >/dev/null 2>&1 || true
            fi
        fi
    fi
    if [ -S /run/udev/control ] && command -v udevadm >/dev/null 2>&1; then
        udevadm control --reload-rules >/dev/null 2>&1 || true
    fi
fi
