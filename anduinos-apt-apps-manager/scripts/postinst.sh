#!/bin/sh
set -e
if [ "$1" = "configure" ]; then
    # Clear stale bytecode (reproducible .deb builds pin mtime=0, so equal-size .py upgrades
    # would otherwise load stale mtime-based .pyc) and pre-compile with PEP 552 hash validation.
    rm -rf /usr/lib/python3/dist-packages/anduinos_apt_apps_manager/__pycache__
    if command -v python3 >/dev/null 2>&1; then
        python3 -m compileall -q --invalidation-mode=checked-hash /usr/lib/python3/dist-packages/anduinos_apt_apps_manager 2>/dev/null || true
    fi
fi
#DEBHELPER#
exit 0
