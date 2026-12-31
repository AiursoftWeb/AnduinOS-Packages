if [ "${1:-}" = "configure" ]; then
    rm -rf /usr/lib/python3/dist-packages/anduinos_driver_center/__pycache__
    if command -v python3 >/dev/null 2>&1; then
        python3 -m compileall -q --invalidation-mode=checked-hash /usr/lib/python3/dist-packages/anduinos_driver_center 2>/dev/null || true
    fi
    if command -v systemctl >/dev/null 2>&1; then
        systemctl --global enable anduinos-driver-center-firmware-notify.timer >/dev/null 2>&1 || true
        if [ -d /run/systemd/system ]; then
            for bus in /run/user/[0-9]*/bus; do
                [ -S "$bus" ] || continue
                uid=${bus%/bus}
                manager="--machine=${uid##*/}@.host"
                systemctl --user "$manager" daemon-reload >/dev/null 2>&1 || true
                systemctl --user "$manager" --quiet is-active graphical-session.target || continue
                case "$(systemctl --user "$manager" is-enabled anduinos-driver-center-firmware-notify.timer 2>/dev/null || true)" in
                    disabled|masked|masked-runtime) continue ;;
                esac
                systemctl --user "$manager" start anduinos-driver-center-firmware-notify.timer >/dev/null 2>&1 || true
            done
        fi
    fi
fi
