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
    # Clear stale bytecode (reproducible .deb builds pin mtime=0, so equal-size .py upgrades
    # would otherwise load stale mtime-based .pyc) and pre-compile with PEP 552 hash validation.
    rm -rf /usr/lib/python3/dist-packages/anduinos_app_center/__pycache__
    if command -v python3 >/dev/null 2>&1; then
        python3 -m compileall -q --invalidation-mode=checked-hash /usr/lib/python3/dist-packages/anduinos_app_center 2>/dev/null || true
    fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1 && [ -d /usr/share/icons/hicolor ]; then
        gtk-update-icon-cache -q -f -t /usr/share/icons/hicolor 2>/dev/null || true
    fi
fi
#DEBHELPER#
exit 0
