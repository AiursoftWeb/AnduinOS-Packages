#!/bin/sh
set -e
case "$1" in
    remove|upgrade|deconfigure)
        rm -rf /usr/lib/python3/dist-packages/anduinos_app_center/__pycache__
        ;;
esac
#DEBHELPER#
exit 0
