if [ "${1:-}" = "remove" ] || [ "${1:-}" = "deconfigure" ]; then
    if command -v systemctl >/dev/null 2>&1; then
        systemctl --global disable anduinos-driver-center-firmware-notify.timer >/dev/null 2>&1 || true
        if [ -d /run/systemd/system ]; then
            for bus in /run/user/[0-9]*/bus; do
                [ -S "$bus" ] || continue
                uid=${bus%/bus}
                manager="--machine=${uid##*/}@.host"
                systemctl --user "$manager" stop anduinos-driver-center-firmware-notify.timer anduinos-driver-center-firmware-notify.service >/dev/null 2>&1 || true
            done
        fi
    fi
    rm -rf /usr/lib/python3/dist-packages/anduinos_driver_center/__pycache__
fi
