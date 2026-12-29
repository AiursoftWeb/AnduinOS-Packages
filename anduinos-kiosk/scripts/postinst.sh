#!/bin/sh
set -eu

# Optional path overrides (used by unit tests; default to real system paths)
STATE_DIR="${KIOSK_POSTINST_STATE_DIR:-/var/lib/anduinos-kiosk}"
DRACUT_MOD_DIR="${KIOSK_POSTINST_DRACUT_DIR:-/usr/lib/dracut/modules.d/93anduinos-kiosk}"
BOOT_DIR="${KIOSK_POSTINST_BOOT_DIR:-/boot}"
MODULES_DIR="${KIOSK_POSTINST_MODULES_DIR:-/lib/modules}"
GRUB_CFG="${KIOSK_POSTINST_GRUB_CFG:-/boot/grub/grub.cfg}"
GRUB_D_DIR="${KIOSK_POSTINST_GRUB_D_DIR:-/etc/grub.d}"
GRUB_DEFAULT_D_DIR="${KIOSK_POSTINST_GRUB_DEFAULT_D_DIR:-/etc/default/grub.d}"

hash_files() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$@" 2>/dev/null | sha256sum | awk '{print $1}'
    else
        cksum "$@" 2>/dev/null | cksum | awk '{print $1}'
    fi
}

in_chroot() {
    [ -z "${KIOSK_POSTINST_STATE_DIR:-}" ] \
        && [ -x /usr/bin/systemd-detect-virt ] \
        && /usr/bin/systemd-detect-virt --chroot --quiet
}

if [ "${1:-}" = configure ]; then
    if [ -z "${KIOSK_POSTINST_STATE_DIR:-}" ]; then
        py3clean -p anduinos-kiosk 2>/dev/null || true
        py3compile -p anduinos-kiosk 2>/dev/null || true

        if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
            systemctl daemon-reload 2>/dev/null || true
            systemctl enable anduinos-kiosk-boot.service anduinos-kiosk-hotkeyd.service 2>/dev/null || true
        fi

        # Ensure mountpoint exists for RAM-only Kiosk Firefox policy overlay (empty on normal boot)
        mkdir -p /etc/firefox/policies 2>/dev/null || true
    fi

    mkdir -p "$STATE_DIR" 2>/dev/null || true

    # 1. Rebuild initramfs ONLY when 93anduinos-kiosk changed or current initrd lacks it.
    if ! in_chroot && command -v dracut >/dev/null 2>&1; then
        kver="${KIOSK_POSTINST_KVER:-$(uname -r 2>/dev/null || true)}"
        initrd_img="$BOOT_DIR/initrd.img-$kver"
        if [ -n "$kver" ] \
            && [ -d "$MODULES_DIR/$kver" ] \
            && [ -f "$initrd_img" ] \
            && [ -f "$DRACUT_MOD_DIR/module-setup.sh" ] \
            && [ -f "$DRACUT_MOD_DIR/kiosk-pre-pivot.sh" ]; then
            dracut_hash="$(hash_files "$DRACUT_MOD_DIR/module-setup.sh" "$DRACUT_MOD_DIR/kiosk-pre-pivot.sh")"
            dracut_stamp="$STATE_DIR/dracut.sha256"
            prev_kver=""
            prev_hash=""
            if [ -f "$dracut_stamp" ]; then
                read -r prev_kver prev_hash < "$dracut_stamp" || true
            fi

            need_dracut=1
            if [ -n "$dracut_hash" ] && [ "$prev_hash" = "$dracut_hash" ]; then
                if [ "$prev_kver" = "$kver" ]; then
                    # Same kernel + unchanged 93anduinos-kiosk module: skip costly rebuild
                    need_dracut=0
                elif command -v lsinitrd >/dev/null 2>&1 \
                    && lsinitrd --mod "$initrd_img" 2>/dev/null | grep -qx 'anduinos-kiosk'; then
                    # Kernel upgraded and already pulled in unchanged 93anduinos-kiosk automatically
                    printf '%s %s\n' "$kver" "$dracut_hash" > "$dracut_stamp" 2>/dev/null || true
                    need_dracut=0
                fi
            fi

            if [ "$need_dracut" = 1 ]; then
                printf '%s\n' "anduinos-kiosk: updating initramfs for $kver..."
                if dracut --force --add anduinos-kiosk "$initrd_img" "$kver"; then
                    printf '%s %s\n' "$kver" "$dracut_hash" > "$dracut_stamp" 2>/dev/null || true
                fi
            fi
        fi
    fi

    # 2. Run update-grub ONLY when Kiosk GRUB scripts changed or grub.cfg lacks our sections.
    if ! in_chroot && command -v update-grub >/dev/null 2>&1 && [ -f "$GRUB_CFG" ] \
        && [ -f "$GRUB_D_DIR/02_anduinos_kiosk_env" ] \
        && [ -f "$GRUB_D_DIR/43_anduinos_kiosk_escape" ] \
        && [ -f "$GRUB_DEFAULT_D_DIR/95-anduinos-kiosk.cfg" ]; then
        grub_hash="$(hash_files \
            "$GRUB_D_DIR/02_anduinos_kiosk_env" \
            "$GRUB_D_DIR/43_anduinos_kiosk_escape" \
            "$GRUB_DEFAULT_D_DIR/95-anduinos-kiosk.cfg")"
        grub_stamp="$STATE_DIR/grub.sha256"
        prev_grub_hash=""
        if [ -f "$grub_stamp" ]; then
            read -r prev_grub_hash < "$grub_stamp" || true
        fi

        need_grub=1
        if [ -n "$grub_hash" ] \
            && [ "$prev_grub_hash" = "$grub_hash" ] \
            && grep -Fq '02_anduinos_kiosk_env' "$GRUB_CFG" 2>/dev/null \
            && grep -Fq '43_anduinos_kiosk_escape' "$GRUB_CFG" 2>/dev/null; then
            need_grub=0
        fi

        if [ "$need_grub" = 1 ]; then
            printf '%s\n' "anduinos-kiosk: updating GRUB configuration..."
            if ANDUINOS_OS_PROBER_CACHE_ONLY=1 update-grub; then
                printf '%s\n' "$grub_hash" > "$grub_stamp" 2>/dev/null || true
            fi
        fi
    fi

    if [ -z "${KIOSK_POSTINST_STATE_DIR:-}" ]; then
        if command -v gtk-update-icon-cache >/dev/null 2>&1 && [ -d /usr/share/icons/hicolor ]; then
            gtk-update-icon-cache -q -f -t /usr/share/icons/hicolor 2>/dev/null || true
        fi
        if command -v update-desktop-database >/dev/null 2>&1 && [ -d /usr/share/applications ]; then
            update-desktop-database -q /usr/share/applications 2>/dev/null || true
        fi
    fi
fi
