#!/bin/sh
set -e
if [ "$1" = "configure" ]; then
    # Keep this directory even when no Flatpak application is installed yet.
    # dbus-broker skips missing service directories when the user bus starts;
    # creating it ahead of time ensures newly installed DBusActivatable Flatpaks
    # can launch immediately without re-logging in.
    # Related upstream history: https://github.com/flatpak/flatpak/issues/3342
    install -d -m 755 /var/lib/flatpak/exports/share/dbus-1/services
    if command -v flatpak >/dev/null 2>&1; then
        flatpak remote-add --if-not-exists --system flathub https://dl.flathub.org/repo/flathub.flatpakrepo || \
            echo "Warning: Failed to ensure Flathub remote. You may configure it manually." >&2
    fi
fi
#DEBHELPER#
exit 0
