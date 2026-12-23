#!/bin/sh
set -e

case "${1:-}" in
    configure|triggered)
        if [ -x /usr/libexec/anduinos-fingerprint-policy/pam-sync ]; then
            /usr/libexec/anduinos-fingerprint-policy/pam-sync apply \
                --pam-dir "${DPKG_ROOT:-}/etc/pam.d" \
                --vendor-pam-dir "${DPKG_ROOT:-}/usr/lib/pam.d"
        fi
        ;;
esac

#DEBHELPER#
exit 0
