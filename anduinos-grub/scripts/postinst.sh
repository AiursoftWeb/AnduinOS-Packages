#!/bin/sh
set -eu

in_virtual_build_root() {
    if [ -x /usr/bin/systemd-detect-virt ]; then
        if /usr/bin/systemd-detect-virt --quiet --chroot \
            || /usr/bin/systemd-detect-virt --quiet --container; then
            return 0
        fi
    fi
    return 1
}

case "$1" in
  configure)
    # Ubuntu manages this file with ucf, not dpkg conffiles. Taking it over as
    # a new conffile would prompt (or fail noninteractively) and risk replacing
    # the existing kernel command line. Initialize only genuinely new systems.
    if [ ! -e /etc/default/grub ] && [ ! -L /etc/default/grub ]; then
        install -m 0644 /usr/share/grub/default/grub /etc/default/grub
    fi
    # dpkg preserves an existing directory's mode across package upgrades.
    # Keep this package-owned signing input inaccessible to non-root writers.
    test ! -L /usr/lib/anduinos-grub
    chmod 0755 /usr/lib/anduinos-grub
    if ! in_virtual_build_root; then
        python3 -m anduinos_boot_policy migrate-system
    fi
    if [ -s /boot/grub/grub.cfg ] && ! in_virtual_build_root \
        && /usr/sbin/grub-probe --target=device /boot/grub >/dev/null 2>&1; then
        # Preserve any existing os-prober entries without mounting foreign
        # partitions during noninteractive package upgrades.
        ANDUINOS_OS_PROBER_CACHE_ONLY=1 /usr/sbin/update-grub
    fi
    if [ -s /boot/grub/grub.cfg ] && mountpoint -q /boot/efi; then
        /usr/libexec/anduinos-grub-update prepare
    fi
    dpkg-trigger --no-await anduinos-boot-chain-update
    ;;
esac
