#!/bin/sh
set -e
case "$1" in
    remove|upgrade|deconfigure)
        rm -rf /usr/lib/python3/dist-packages/anduinos_deb_installer/__pycache__
        ;;
esac
#DEBHELPER#
exit 0
