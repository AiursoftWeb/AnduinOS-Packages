#!/bin/sh
set -eu

if [ "${1:-}" = configure ]; then
    py3clean -p anduinos-kiosk 2>/dev/null || true
    py3compile -p anduinos-kiosk 2>/dev/null || true

    if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
        systemctl daemon-reload 2>/dev/null || true
        systemctl enable anduinos-kiosk-boot.service anduinos-kiosk-hotkeyd.service 2>/dev/null || true
    fi

    # Ensure mountpoint exists for RAM-only Kiosk Firefox policy overlay (empty on normal boot)
    mkdir -p /etc/firefox/policies 2>/dev/null || true

    if command -v dracut >/dev/null 2>&1; then
        kver="$(uname -r 2>/dev/null || true)"
        if [ -n "$kver" ] && [ -d "/lib/modules/$kver" ] && [ -f "/boot/initrd.img-$kver" ]; then
            dracut --force --add anduinos-kiosk "/boot/initrd.img-$kver" "$kver" 2>/dev/null || true
        fi
    fi

    if command -v update-grub >/dev/null 2>&1 && [ -f /boot/grub/grub.cfg ]; then
        update-grub 2>/dev/null || true
    fi
fi
