"""Privileged Polkit helper for anduinos-kiosk (root-only mutations)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys

from .config import (
    CONFIG_PATH,
    PUBLIC_CONFIG_PATH,
    KioskConfig,
    load_config,
    save_configs,
    verify_exit_password,
)
from .license_gate import LicenseError, require_pro_license_exact
from .web import resolve_firefox_profile_dir, sync_firefox_fullscreen_css
from .system_ops import (
    detect_browser_installed,
    detect_gnome_kiosk_installed,
    detect_libreoffice_installed,
    find_kiosk_grubenv,
    has_separate_home_mount,
    has_system_flatpak,
    is_btrfs_root,
    is_kiosk_active,
    is_kiosk_boot,
    is_user_privileged,
    read_grubenv,
    validate_new_username,
    write_grubenv,
)

GOLDEN_SNAPSHOT_DIR = Path("/.snapshots/anduinos-kiosk")


def cleanup_kiosk_exit_artifacts(
    cfg: KioskConfig | None = None,
    *,
    snapshot_dir: Path = GOLDEN_SNAPSHOT_DIR,
    user_home: Path | None = None,
) -> dict[str, list[str]]:
    """Best-effort cleanup of kiosk golden snapshots and Firefox kiosk CSS on exit."""
    removed_snapshots: list[str] = []
    cleaned_css: list[str] = []

    for snap_name in ("golden-root", "golden-home"):
        target = snapshot_dir / snap_name
        if target.exists():
            res = subprocess.run(
                ["btrfs", "subvolume", "delete", str(target)],
                check=False,
                capture_output=True,
                text=True,
            )
            if res.returncode == 0:
                removed_snapshots.append(str(target))
    try:
        if snapshot_dir.is_dir() and not any(snapshot_dir.iterdir()):
            snapshot_dir.rmdir()
    except OSError:
        pass

    home_dir = user_home
    if home_dir is None and cfg and cfg.user:
        try:
            home_dir = Path(pwd.getpwnam(cfg.user).pw_dir)
        except KeyError:
            home_dir = None

    if home_dir is not None and home_dir.is_dir():
        try:
            prof = resolve_firefox_profile_dir(home=home_dir, create=False)
            css_path = prof / "chrome" / "userContent.css"
            if css_path.is_file():
                sync_firefox_fullscreen_css(prof, enabled=False)
                cleaned_css.append(str(css_path))
        except OSError:
            pass

    return {"removed_snapshots": removed_snapshots, "cleaned_css": cleaned_css}


def cmd_create_user(username: str, display_name: str, avatar_path: str | None) -> dict:
    clean = validate_new_username(username)
    gecos = (display_name or clean).replace(":", " ").replace(",", " ").strip() or clean
    subprocess.run(
        ["useradd", "-m", "-s", "/bin/bash", "-c", gecos, clean],
        check=True,
    )
    # Lock login password: Kiosk uses GDM AutomaticLogin; locking password blocks TTY/SSH brute force.
    subprocess.run(["passwd", "-l", clean], check=True)

    icon_dest: str | None = None
    if avatar_path:
        src = Path(avatar_path)
        if src.is_file():
            icons_dir = Path("/var/lib/AccountsService/icons")
            icons_dir.mkdir(parents=True, exist_ok=True)
            dest = icons_dir / clean
            shutil.copy2(src, dest)
            os.chmod(dest, 0o644)
            icon_dest = str(dest)

    users_dir = Path("/var/lib/AccountsService/users")
    users_dir.mkdir(parents=True, exist_ok=True)
    user_file = users_dir / clean
    lines = ["[User]", "SystemAccount=false"]
    if icon_dest:
        lines.append(f"Icon={icon_dest}")
    user_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(user_file, 0o600)

    pw = pwd.getpwnam(clean)
    return {
        "ok": True,
        "username": clean,
        "display_name": gecos,
        "uid": pw.pw_uid,
        "icon_path": icon_dest,
    }


def cmd_install_dep(dep: str) -> dict:
    env = os.environ.copy()
    env["DEBIAN_FRONTEND"] = "noninteractive"
    if dep == "firefox":
        subprocess.run(["apt-get", "update", "-qq"], check=True, env=env)
        subprocess.run(["apt-get", "install", "-y", "firefox-anduinos"], check=True, env=env)
    elif dep == "mpv":
        subprocess.run(["apt-get", "update", "-qq"], check=True, env=env)
        subprocess.run(["apt-get", "install", "-y", "mpv"], check=True, env=env)
    elif dep == "libreoffice":
        subprocess.run(["apt-get", "update", "-qq"], check=True, env=env)
        subprocess.run(["apt-get", "install", "-y", "libreoffice-impress", "libreoffice-gtk3"], check=True, env=env)
    elif dep == "chrome":
        subprocess.run(
            ["flatpak", "install", "--system", "-y", "--noninteractive", "flathub", "com.google.Chrome"],
            check=True,
        )
    elif dep == "chromium":
        subprocess.run(
            ["flatpak", "install", "--system", "-y", "--noninteractive", "flathub", "org.chromium.Chromium"],
            check=True,
        )
    else:
        raise ValueError(f"Unsupported dependency: {dep}")
    return {"ok": True, "dep": dep}


def _create_readonly_snapshot(source_mount: str, snapshot_name: str) -> Path:
    GOLDEN_SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    target = GOLDEN_SNAPSHOT_DIR / snapshot_name
    if target.exists():
        subprocess.run(["btrfs", "subvolume", "delete", str(target)], check=True)
    subprocess.run(
        ["btrfs", "subvolume", "snapshot", "-r", source_mount, str(target)],
        check=True,
    )
    return target


def _check_kiosk_user_can_read(username: str, path_str: str) -> None:
    target = Path(path_str)
    if not target.exists():
        raise RuntimeError(f"Target file or folder does not exist: {path_str}")
    if os.geteuid() != 0 or not username:
        return
    checks = [["runuser", "-u", username, "--", "test", "-r", path_str]]
    if target.is_dir():
        checks.append(["runuser", "-u", username, "--", "test", "-x", path_str])
    for cmd in checks:
        chk = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if chk.returncode != 0:
            raise PermissionError(
                f"Kiosk user '{username}' cannot read '{path_str}'. "
                f"Move it into '/home/{username}/' or a shared readable folder first."
            )


def _preflight_dependencies(cfg: KioskConfig) -> None:
    if cfg.session == "kiosk" and not detect_gnome_kiosk_installed():
        raise RuntimeError("gnome-kiosk is not installed. Reinstall the anduinos-kiosk package.")
    if cfg.launch_mode == "none":
        return
    argv = [tok for tok in cfg.command if tok.strip()]
    if not argv:
        raise RuntimeError("A launch command is required unless launch mode is 'none'.")
    bin0 = argv[0]
    if not Path(bin0).is_file() and not shutil.which(bin0):
        raise RuntimeError(f"Executable not found: {bin0}")
    bin_name = Path(bin0).name
    if bin_name == "anduinos-kiosk-ppt":
        if not detect_libreoffice_installed():
            raise RuntimeError("LibreOffice Impress is not installed. Install libreoffice-impress first.")
        target_arg = next((tok for tok in reversed(argv[1:]) if not tok.startswith("-")), "")
        if target_arg:
            _check_kiosk_user_can_read(cfg.user, target_arg)
    elif bin_name == "anduinos-kiosk-web":
        browser = "firefox"
        for idx, tok in enumerate(argv[1:], start=1):
            if tok == "--browser" and idx + 1 < len(argv):
                browser = argv[idx + 1]
                break
        if not detect_browser_installed(browser):
            raise RuntimeError(f"Selected Kiosk browser is not installed: {browser}")
    elif bin_name == "mpv":
        target_arg = next((tok for tok in reversed(argv[1:]) if not tok.startswith("-")), "")
        if target_arg and target_arg.startswith("/"):
            _check_kiosk_user_can_read(cfg.user, target_arg)
    if bin_name == "flatpak" and len(argv) >= 3 and argv[1] == "run":
        app_id = next((tok for tok in argv[2:] if not tok.startswith("-")), "")
        if app_id and not has_system_flatpak(app_id):
            raise RuntimeError(f"System Flatpak application is not installed: {app_id}")


def cmd_enable(raw_json: str, *, bypass_payment: bool = False, reboot: bool = False) -> dict:
    require_pro_license_exact(bypass_payment=bypass_payment)
    cfg = KioskConfig.from_dict(json.loads(raw_json))
    cfg.validate(require_password_hash=True)

    # Hard security invariant: Kiosk user MUST exist and MUST NOT be in sudo/privileged groups.
    try:
        pwd.getpwnam(cfg.user)
    except KeyError as exc:
        raise ValueError(f"Kiosk user '{cfg.user}' does not exist.") from exc
    if is_user_privileged(cfg.user):
        raise PermissionError(
            f"Refusing to enable Kiosk Mode for privileged/sudo user '{cfg.user}'. "
            "Select or create a dedicated non-sudo user."
        )

    _preflight_dependencies(cfg)

    btrfs_ok = is_btrfs_root()
    separate_home_ok = has_separate_home_mount()
    if cfg.storage.rollback_home and not btrfs_ok:
        raise ValueError(
            "Wiping user data on reboot (rollback_home) requires a Btrfs root filesystem."
        )
    if cfg.storage.system_protection == "btrfs_rollback" and not btrfs_ok:
        raise ValueError(
            "Btrfs root snapshot rollback (btrfs_rollback) requires a Btrfs root filesystem."
        )
    if cfg.storage.system_protection == "overlayfs" and not btrfs_ok and not separate_home_ok:
        raise ValueError(
            "OverlayFS read-only root protection requires a Btrfs root filesystem or a separate /home mount "
            "so user data is not silently wiped on reboot."
        )

    # Persist declarative configs BEFORE taking golden-root snapshot so snapshot freezes exact state.
    save_configs(cfg, private_path=CONFIG_PATH, public_path=PUBLIC_CONFIG_PATH)

    planned = cfg.planned_snapshots(btrfs_available=btrfs_ok)
    created_snaps: list[str] = []
    if "golden-root" in planned:
        created_snaps.append(str(_create_readonly_snapshot("/", "golden-root")))
    if "golden-home" in planned:
        created_snaps.append(str(_create_readonly_snapshot("/home", "golden-home")))

    env_values = {
        "anduinos_kiosk": "1",
        "anduinos_kiosk_overlay": "1" if cfg.storage.system_protection == "overlayfs" else "0",
        "anduinos_kiosk_rollback_root": (
            "1" if (cfg.storage.system_protection in ("btrfs_rollback", "overlayfs") and btrfs_ok) else "0"
        ),
        "anduinos_kiosk_rollback_home": "1" if cfg.storage.rollback_home else "0",
    }
    env_path = write_grubenv(env_values)

    if reboot:
        subprocess.run(["systemctl", "reboot"], check=True)

    return {
        "ok": True,
        "grubenv": str(env_path),
        "snapshots": created_snaps,
        "env": env_values,
    }


def cmd_disable(
    *,
    password: str | None = None,
    require_password: bool = True,
    reboot: bool = False,
) -> dict:
    cfg = load_config()
    if require_password:
        if cfg and cfg.exit_password_hash:
            if not verify_exit_password(password or "", cfg.exit_password_salt, cfg.exit_password_hash):
                raise PermissionError("Invalid Kiosk exit password.")

    env_path = write_grubenv({"anduinos_kiosk": "0"})
    cleaned = cleanup_kiosk_exit_artifacts(cfg)
    if reboot:
        subprocess.run(["systemctl", "reboot"], check=True)
    return {"ok": True, "grubenv": str(env_path), "reboot": reboot, **cleaned}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kiosk-helper")
    sub = parser.add_subparsers(dest="command", required=True)

    p_user = sub.add_parser("create-user")
    p_user.add_argument("--username", required=True)
    p_user.add_argument("--display-name", default="")
    p_user.add_argument("--avatar", default="")

    p_dep = sub.add_parser("install-dep")
    p_dep.add_argument("--dep", required=True, choices=("firefox", "chrome", "chromium", "mpv", "libreoffice"))

    p_en = sub.add_parser("enable")
    p_en.add_argument("--bypass-payment", action="store_true")
    p_en.add_argument("--reboot", action="store_true")

    p_dis = sub.add_parser("disable")
    p_dis.add_argument("--no-password", action="store_true")
    p_dis.add_argument("--reboot", action="store_true")

    sub.add_parser("status")

    args = parser.parse_args(argv)
    try:
        if args.command == "create-user":
            res = cmd_create_user(args.username, args.display_name, args.avatar or None)
        elif args.command == "install-dep":
            res = cmd_install_dep(args.dep)
        elif args.command == "enable":
            raw = sys.stdin.read()
            res = cmd_enable(raw, bypass_payment=args.bypass_payment, reboot=args.reboot)
        elif args.command == "disable":
            pw = None if args.no_password else sys.stdin.read().strip()
            res = cmd_disable(
                password=pw,
                require_password=not args.no_password,
                reboot=args.reboot,
            )
        elif args.command == "status":
            res = {
                "ok": True,
                "kiosk_boot": is_kiosk_boot(),
                "kiosk_active": is_kiosk_active(),
                "btrfs_root": is_btrfs_root(),
                "separate_home": has_separate_home_mount(),
                "grubenv_path": str(find_kiosk_grubenv()),
                "grubenv": read_grubenv(),
            }
        else:
            raise ValueError(f"Unknown command: {args.command}")
        print(json.dumps(res, ensure_ascii=False))
        return 0
    except (ValueError, PermissionError, LicenseError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
