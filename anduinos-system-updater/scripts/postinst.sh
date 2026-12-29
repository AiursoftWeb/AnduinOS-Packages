if [ "${1:-}" = "configure" ]; then
    rm -rf /usr/lib/python3/dist-packages/anduinos_system_updater/__pycache__
    if command -v python3 >/dev/null 2>&1; then
        python3 -m compileall -q --invalidation-mode=checked-hash /usr/lib/python3/dist-packages/anduinos_system_updater 2>/dev/null || true
    fi
    if command -v systemctl >/dev/null 2>&1; then
        systemctl --global enable anduinos-system-updater-notify.timer >/dev/null 2>&1 || true
        if [ -d /run/systemd/system ]; then
            for bus in /run/user/[0-9]*/bus; do
                [ -S "$bus" ] || continue
                uid=${bus%/bus}
                manager="--machine=${uid##*/}@.host"
                systemctl --user "$manager" daemon-reload >/dev/null 2>&1 || true
                systemctl --user "$manager" --quiet is-active graphical-session.target || continue
                case "$(systemctl --user "$manager" is-enabled anduinos-system-updater-notify.timer 2>/dev/null || true)" in
                    disabled|masked|masked-runtime) continue ;;
                esac
                systemctl --user "$manager" start anduinos-system-updater-notify.timer >/dev/null 2>&1 || true
            done
        fi
    fi
fi
