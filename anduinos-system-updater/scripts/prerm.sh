if [ "${1:-}" = "remove" ] || [ "${1:-}" = "deconfigure" ]; then
    if command -v systemctl >/dev/null 2>&1; then
        systemctl --global disable anduinos-system-updater-notify.timer >/dev/null 2>&1 || true
        if [ -d /run/systemd/system ]; then
            systemctl disable --now anduinos-system-updater-refresh.timer >/dev/null 2>&1 || true
            systemctl stop anduinos-system-updater-refresh.service >/dev/null 2>&1 || true
            for bus in /run/user/[0-9]*/bus; do
                [ -S "$bus" ] || continue
                uid=${bus%/bus}
                manager="--machine=${uid##*/}@.host"
                systemctl --user "$manager" stop anduinos-system-updater-notify.timer anduinos-system-updater-notify.service >/dev/null 2>&1 || true
            done
        fi
    fi
    rm -rf /usr/lib/python3/dist-packages/anduinos_system_updater/__pycache__
fi
