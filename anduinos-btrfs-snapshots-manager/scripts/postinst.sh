set -eu

[ "${1:-}" = configure ] || exit 0

in_chroot() {
    [ -x /usr/bin/systemd-detect-virt ] \
        && /usr/bin/systemd-detect-virt --chroot --quiet
}

if [ ! -x /usr/libexec/anduinos-dracut-verify ]; then
    echo 'anduinos-btrfs-snapshots-manager: required initrd writer is missing; reinstall anduinos-boot-tools' >&2
    exit 1
fi
# Let dpkg finish configuring newly unpacked kernels before generating images.
update-initramfs -u

systemd-tmpfiles --create /usr/lib/tmpfiles.d/anduinos-btrfs-snapshots-manager.conf || true

for config_name in apt-snapshots.toml automation.toml; do
    target="/etc/anduinos-btrfs-snapshots-manager/$config_name"
    if [ -L "$target" ]; then
        echo "Refusing unsafe configuration symlink: $target" >&2
        exit 1
    fi
    if [ ! -e "$target" ]; then
        install -m644 -- \
            "/usr/share/anduinos-btrfs-snapshots-manager/defaults/$config_name" \
            "$target"
    fi
done

# GRUB cannot safely rewrite an environment block stored on Btrfs. Keep only
# Disk Snapshots Manager's one-shot selector on the EFI System Partition, where GRUB can
# clear it before entering the selected recovery entry.
if mountpoint -q /boot/efi; then
    efi_dir=""
    if [ -d /boot/efi/EFI ]; then
        efi_dir="$(find /boot/efi/EFI -maxdepth 1 -mindepth 1 -type d -iname anduinos 2>/dev/null | head -n 1 || true)"
    fi
    if [ -z "$efi_dir" ]; then
        efi_dir="/boot/efi/EFI/anduinos"
        mkdir -p "$efi_dir"
    fi
    if [ ! -e "$efi_dir/btrfs-snapshots-manager-grubenv" ]; then
        /usr/bin/grub-editenv "$efi_dir/btrfs-snapshots-manager-grubenv" create
    fi
fi

if [ -x /usr/libexec/anduinos-dracut-verify ] && ! in_chroot; then
    # Disk Snapshots Manager must not inspect or mount unrelated disks while installing.
    # Replay cached os-prober entries so existing dual-boot entries remain intact.
    ANDUINOS_OS_PROBER_CACHE_ONLY=1 \
    PATH="/usr/libexec/anduinos-btrfs-snapshots-manager/no-os-prober:/usr/sbin:/usr/bin:/sbin:/bin" \
        /usr/libexec/anduinos-dracut-verify --update-grub
fi

# A recovery boot may have installed a one-boot unit under /run to shadow an
# older root's packaged service. Once this package is installed, that exact
# generated unit is stale and would continue to outrank the vendor unit even
# after daemon-reload. Remove only our two transient paths; preserve any admin
# overrides under /etc/systemd/system.
rm -f -- \
    /run/systemd/system/anduinos-btrfs-snapshots-manager-confirm.service \
    /run/systemd/system/multi-user.target.wants/anduinos-btrfs-snapshots-manager-confirm.service
systemctl daemon-reload || true
if [ -d /run/systemd/system ]; then
    systemctl enable --now anduinos-btrfs-snapshots-manager-scheduler.timer || true
    systemctl enable --now anduinos-btrfs-snapshots-manager-scrub.timer || true
    systemctl enable anduinos-btrfs-snapshots-manager-confirm.service || true
    systemctl start anduinos-btrfs-snapshots-manager-confirm.service || true
fi
dbus-send --system --type=method_call \
    --dest=org.freedesktop.DBus /org/freedesktop/DBus \
    org.freedesktop.DBus.ReloadConfig >/dev/null 2>&1 || true
