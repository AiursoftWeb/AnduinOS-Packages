# anduinos-fingerprint-policy

Standalone, independently removable AnduinOS package that enables local
fingerprint authentication (`pam_fprintd.so`) for **Polkit** administrator
dialogs (`/etc/pam.d/polkit-1`) and local **`sudo` / `sudo -i`**
(`/etc/pam.d/sudo`, `/etc/pam.d/sudo-i`) once a user enrolls a fingerprint in
GNOME Settings.

## Design principles

- **Never touches `/etc/pam.d/common-auth`, `/etc/pam.d/gdm-password`, or `/etc/pam.d/sshd`:**
  - GDM runs `gdm-fingerprint` and `gdm-password` in parallel on the lock screen;
    enabling `pam_fprintd.so` globally in `common-auth` causes D-Bus contention
    and breaks GNOME's fingerprint toggle and keyring unlock behavior.
  - `pam_fprintd` natively skips remote/SSH sessions (`PAM_RHOST` and
    `sd_session_is_remote()`) and returns immediately (`<10 ms`) when no
    fingerprint reader or enrolled print is present.
- **No static `/etc/pam.d/polkit-1` conffile conflict:**
  - Derives `/etc/pam.d/polkit-1` dynamically from Ubuntu's
    `/usr/lib/pam.d/polkit-1` with a bounded managed block, so `apt remove`
    (without `--purge`) cleanly deletes the generated override if unmodified
    while preserving any local administrator customizations.
- **Zero-lockout safety:**
  - Uses `auth [success=done new_authtok_reqd=done module_unknown=ignore default=ignore] pam_fprintd.so max-tries=2 timeout=10`
    so missing `libpam-fprintd` or failed scans always fall back cleanly to password.
  - Skips modification if `/etc/pam.d/common-auth` or the target service already
    has an active `pam_fprintd.so` directive.
- **Coexists with `anduinos-yubikey-manager`:**
  - Uses explicit `# Managed by anduinos-fingerprint-policy` /
    `# End managed by anduinos-fingerprint-policy` markers anchored before
    `@include common-auth`, independent of YubiKey's managed blocks.
- **Zero lock-in:**
  - Recommended (`Recommends`), not required (`Depends`), by `anduinos-desktop`.
  - Removing with `sudo apt remove anduinos-fingerprint-policy` restores
    `/etc/pam.d/sudo`, `/etc/pam.d/sudo-i`, and `/etc/pam.d/polkit-1` cleanly.
