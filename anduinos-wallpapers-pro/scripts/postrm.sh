#!/bin/sh
set -e

case "$1" in
    remove|purge)
        rm -f /usr/share/gnome-background-properties/anduinos-pro.xml
        rm -rf /usr/share/backgrounds/anduinos-pro
        ;;
esac

exit 0
