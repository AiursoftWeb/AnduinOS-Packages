#!/bin/sh
set -e

case "${1:-}" in
    remove|deconfigure)
        if [ -x /usr/libexec/anduinos-fingerprint-policy/pam-sync ]; then
            /usr/libexec/anduinos-fingerprint-policy/pam-sync remove \
                --pam-dir "${DPKG_ROOT:-}/etc/pam.d" \
                --vendor-pam-dir "${DPKG_ROOT:-}/usr/lib/pam.d"
        fi
        ;;
    upgrade|failed-upgrade)
        # Preserve managed PAM entries across package upgrades.
        ;;
esac

#DEBHELPER#
exit 0
