#!/bin/bash

check() {
    return 0
}

depends() {
    echo "btrfs"
    return 0
}

installkernel() {
    instmods overlay
}

install() {
    inst_multiple mount umount mkdir mv cp sed grep btrfs readlink
    inst_hook pre-pivot 60 "$moddir/kiosk-pre-pivot.sh"
}
