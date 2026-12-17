set -eu

in_chroot() {
    [ -x /usr/bin/systemd-detect-virt ] \
        && /usr/bin/systemd-detect-virt --chroot --quiet
}

if { [ "${1:-}" = remove ] || [ "${1:-}" = purge ]; } && \
    [ -d /lib/modules ]; then
    if command -v update-initramfs >/dev/null 2>&1; then
        update-initramfs -u
    else
        # Dependencies need not survive postrm. Leave existing boot images
        # intact when the generator has already been removed.
        echo 'anduinos-btrfs-snapshots-manager: update-initramfs unavailable during removal; existing boot images retained' >&2
    fi
fi

if [ "${1:-}" = "purge" ]; then
    rm -f -- /etc/anduinos-btrfs-snapshots-manager/apt-snapshots.toml
    rm -f -- /etc/anduinos-btrfs-snapshots-manager/automation.toml
    rm -f -- /var/lib/anduinos-btrfs-snapshots-manager/integrity-state.json
    rmdir -- /etc/anduinos-btrfs-snapshots-manager 2>/dev/null || true
    rmdir -- /var/lib/anduinos-btrfs-snapshots-manager 2>/dev/null || true

    if mountpoint -q /boot/efi && [ -d /boot/efi/EFI ]; then
        efi_dir="$(find /boot/efi/EFI -maxdepth 1 -mindepth 1 -type d -iname anduinos 2>/dev/null | head -n 1 || true)"
        if [ -n "$efi_dir" ]; then
            rm -f -- "$efi_dir/btrfs-snapshots-manager-grubenv"
            rmdir -- "$efi_dir" 2>/dev/null || true
        fi
    fi
fi

if ! in_chroot \
    && { [ -x /usr/libexec/anduinos-dracut-verify ] || [ -x /usr/sbin/update-grub ]; }; then
    prober_stub_dir="$(mktemp -d /run/anduinos-btrfs-snapshots-manager-grub.XXXXXX)" || prober_stub_dir=""
    case "$prober_stub_dir" in
        /run/anduinos-btrfs-snapshots-manager-grub.*)
            ln -s /bin/true "$prober_stub_dir/os-prober"
            ln -s /bin/true "$prober_stub_dir/linux-boot-prober"
            if [ -x /usr/libexec/anduinos-dracut-verify ]; then
                ANDUINOS_OS_PROBER_CACHE_ONLY=1 \
                PATH="$prober_stub_dir:/usr/sbin:/usr/bin:/sbin:/bin" \
                    /usr/libexec/anduinos-dracut-verify --update-grub
            else
                ANDUINOS_OS_PROBER_CACHE_ONLY=1 \
                PATH="$prober_stub_dir:/usr/sbin:/usr/bin:/sbin:/bin" \
                    /usr/sbin/update-grub || \
                    echo "Warning: Disk Snapshots Manager could not refresh the GRUB configuration" >&2
            fi
            rm -f -- "$prober_stub_dir/os-prober" "$prober_stub_dir/linux-boot-prober"
            rmdir -- "$prober_stub_dir" || true
            ;;
        *)
            echo "Warning: Disk Snapshots Manager could not create a private GRUB refresh directory" >&2
            ;;
    esac
fi
