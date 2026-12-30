#!/bin/sh

command -v getarg >/dev/null 2>&1 || . /lib/dracut-lib.sh
command -v det_fs >/dev/null 2>&1 || . /lib/fs-lib.sh

# Fast path: normal boot (anduinos.kiosk=1 absent) -> DO NOTHING (0.1ms)
getargbool 0 anduinos.kiosk || return 0

kiosk_overlay=0
getargbool 0 anduinos.kiosk.overlay && kiosk_overlay=1
kiosk_rb_root=0
getargbool 0 anduinos.kiosk.rollback_root && kiosk_rb_root=1
kiosk_rb_home=0
getargbool 0 anduinos.kiosk.rollback_home && kiosk_rb_home=1

[ "$kiosk_overlay" -eq 1 ] || [ "$kiosk_rb_root" -eq 1 ] || [ "$kiosk_rb_home" -eq 1 ] || return 0

root_spec="${root:-$(getarg root= 2>/dev/null || true)}"
case "$root_spec" in
    live:*) return 0 ;;
    block:*) root_spec="${root_spec#block:}" ;;
esac
case "$root_spec" in
    LABEL=*|UUID=*|PARTLABEL=*|PARTUUID=*)
        root_spec="$(label_uuid_to_dev "$root_spec")"
        ;;
esac
root_dev="$(readlink -f "$root_spec" 2>/dev/null || true)"
[ -b "$root_dev" ] || return 0

root_fstype="$(det_fs "$root_dev" 2>/dev/null || true)"
info "anduinos-kiosk: storage protection (fstype=$root_fstype overlay=$kiosk_overlay rb_root=$kiosk_rb_root rb_home=$kiosk_rb_home)"

# Helper: atomically reset a Btrfs subvolume (@root or @home) from a read-only golden snapshot
reset_btrfs_subvol() {
    _subvol="$1"
    _snap="$2"
    _top=/run/anduinos-kiosk/btrfs-top
    mkdir -p "$_top"
    mount -t btrfs -o rw,subvolid=5 "$root_dev" "$_top" || return 1
    if [ -d "$_top/$_snap" ] && [ -d "$_top/$_subvol" ]; then
        _prev="${_subvol}.kiosk-prev"
        if [ -d "$_top/$_prev" ]; then
            btrfs subvolume delete "$_top/$_prev" >/dev/null 2>&1 || true
        fi
        mv "$_top/$_subvol" "$_top/$_prev" || { umount "$_top"; return 1; }
        if btrfs subvolume snapshot "$_top/$_snap" "$_top/$_subvol" >/dev/null 2>&1; then
            btrfs subvolume delete "$_top/$_prev" >/dev/null 2>&1 || true
            info "anduinos-kiosk: rolled back $_subvol to $_snap"
        else
            mv "$_top/$_prev" "$_top/$_subvol" || true
            warn "anduinos-kiosk: failed to snapshot $_snap; restored previous $_subvol"
        fi
    else
        warn "anduinos-kiosk: golden snapshot $_snap not found; skipping $_subvol rollback"
    fi
    umount "$_top" || true
}

# 1. Optional @home rollback (independent of @root OverlayFS / rollback)
if [ "$kiosk_rb_home" -eq 1 ] && [ "$root_fstype" = "btrfs" ]; then
    reset_btrfs_subvol "@home" "@snapshots/anduinos-kiosk/golden-home" || true
fi

# 2. System root protection: OverlayFS (read-only root) vs Btrfs @root rollback
if [ "$kiosk_overlay" -eq 1 ]; then
    modprobe overlay 2>/dev/null || true
    mkdir -p /run/anduinos-kiosk/lower /run/anduinos-kiosk/rw
    mount -t tmpfs -o mode=0755,size=50% tmpfs /run/anduinos-kiosk/rw
    mkdir -p /run/anduinos-kiosk/rw/upper /run/anduinos-kiosk/rw/work

    lower_mounted=0
    if [ "$root_fstype" = "btrfs" ]; then
        if mount -t btrfs -o ro,subvol=@snapshots/anduinos-kiosk/golden-root "$root_dev" /run/anduinos-kiosk/lower 2>/dev/null; then
            info "anduinos-kiosk: mounted ro golden-root snapshot as OverlayFS lowerdir (RAM upperdir)"
            lower_mounted=1
        elif mount -t btrfs -o ro,subvol=@root "$root_dev" /run/anduinos-kiosk/lower 2>/dev/null; then
            warn "anduinos-kiosk: golden-root missing, mounted ro @root as OverlayFS lowerdir"
            lower_mounted=1
        fi
    else
        if mount -o ro "$root_dev" /run/anduinos-kiosk/lower 2>/dev/null; then
            info "anduinos-kiosk: mounted non-Btrfs ro root as OverlayFS lowerdir"
            lower_mounted=1
        fi
    fi

    if [ "$lower_mounted" -eq 1 ]; then
        umount "$NEWROOT" 2>/dev/null || true
        mount -t overlay anduinos_kiosk_root \
            -o lowerdir=/run/anduinos-kiosk/lower,upperdir=/run/anduinos-kiosk/rw/upper,workdir=/run/anduinos-kiosk/rw/work \
            "$NEWROOT"

        # Rewrite volatile RAM /etc/fstab: skip remounting / and redirect /var/log to RAM tmpfs
        if [ -f "$NEWROOT/etc/fstab" ]; then
            sed -i -E \
                -e 's@^([^#].*[[:space:]]/[[:space:]]+(btrfs|ext4).*)$@# [kiosk-overlay] \1@' \
                -e 's@^([^#].*[[:space:]]/var/log[[:space:]]+btrfs.*)$@# [kiosk-overlay] \1\ntmpfs /var/log tmpfs defaults,nosuid,nodev,size=256M 0 0@' \
                "$NEWROOT/etc/fstab"
        fi
    fi
elif [ "$kiosk_rb_root" -eq 1 ] && [ "$root_fstype" = "btrfs" ]; then
    umount "$NEWROOT" 2>/dev/null || true
    reset_btrfs_subvol "@root" "@snapshots/anduinos-kiosk/golden-root" || true
    mount -t btrfs -o rw,subvol=@root "$root_dev" "$NEWROOT" || true
fi
