if [ "${1:-}" = "remove" ] || [ "${1:-}" = "purge" ]; then
    if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
        for bus in /run/user/[0-9]*/bus; do
            [ -S "$bus" ] || continue
            uid=${bus%/bus}
            manager="--machine=${uid##*/}@.host"
            systemctl --user "$manager" daemon-reload >/dev/null 2>&1 || true
        done
    fi
fi
if [ "${1:-}" = "purge" ]; then
    rm -rf /var/lib/anduinos-system-updater
    rm -f /etc/apt/apt.conf.d/99anduinos-system-updater-unattended
fi
