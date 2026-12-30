"""Dynamic Flatpak environment inspection (remotes, AppStream paths, installed apps, updates)."""

from __future__ import annotations

from dataclasses import dataclass
import glob
import os
import pathlib
import subprocess
from typing import Callable

from .i18n import _
from .models import FlatpakRemote, InstalledFlatpak, PermissionBadge

SYSTEM_FLATPAK_ROOT = pathlib.Path("/var/lib/flatpak")


@dataclass(frozen=True)
class AppStreamSource:
    remote_name: str
    scope: str  # "system" or "user"
    xml_path: pathlib.Path
    icons_dir: pathlib.Path | None


RunCommand = Callable[[list[str], float], subprocess.CompletedProcess[str]]


def _default_run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


class FlatpakEnvironment:
    """Inspects host Flatpak remotes, AppStream catalogs, installed apps, and pending updates."""

    def __init__(
        self,
        *,
        system_root: pathlib.Path = SYSTEM_FLATPAK_ROOT,
        user_root: pathlib.Path | None = None,
        runner: RunCommand | None = None,
    ) -> None:
        self.system_root = pathlib.Path(system_root)
        if user_root is None:
            xdg_data = os.environ.get("XDG_DATA_HOME")
            base = pathlib.Path(xdg_data) if xdg_data else (pathlib.Path.home() / ".local/share")
            self.user_root = base / "flatpak"
        else:
            self.user_root = pathlib.Path(user_root)
        self._run = runner or _default_run

    def list_remotes(self, *, include_user: bool = True, include_disabled: bool = False) -> list[FlatpakRemote]:
        """Dynamically enumerate Flatpak remotes via `flatpak remotes --system` (and `--user`)."""
        remotes: list[FlatpakRemote] = []
        seen: set[tuple[str, str]] = set()
        scopes = ["system", "user"] if include_user else ["system"]

        for scope in scopes:
            cmd = [
                "flatpak",
                "remotes",
                f"--{scope}",
                "--show-disabled",
                "--columns=name,url,title,options",
            ]
            try:
                proc = self._run(cmd, 5.0)
            except Exception:
                continue
            if proc.returncode != 0:
                continue

            for line in proc.stdout.splitlines():
                if not line.strip():
                    continue
                parts = line.split("\t")
                name = parts[0].strip()
                if not name:
                    continue
                url = parts[1].strip() if len(parts) > 1 else ""
                title = parts[2].strip() if len(parts) > 2 else ""
                options = parts[3].strip().lower() if len(parts) > 3 else ""
                disabled = "disabled" in options.split(",") or "disabled" in options.split()
                if disabled and not include_disabled:
                    continue
                key = (scope, name)
                if key in seen:
                    continue
                seen.add(key)
                remotes.append(
                    FlatpakRemote(
                        name=name,
                        url=url,
                        title=title,
                        scope=scope,
                        disabled=disabled,
                    )
                )

        # Fallback: if flatpak CLI is unavailable or returned nothing, scan filesystem remotes
        if not remotes:
            for scope, root in (("system", self.system_root), ("user", self.user_root)):
                if scope == "user" and not include_user:
                    continue
                as_root = root / "appstream"
                if not as_root.is_dir():
                    continue
                for child in sorted(as_root.iterdir()):
                    if child.is_dir() and (scope, child.name) not in seen:
                        seen.add((scope, child.name))
                        remotes.append(FlatpakRemote(name=child.name, url="", scope=scope))

        return remotes

    def find_appstream_sources(self, *, include_user: bool = True) -> list[AppStreamSource]:
        """Locate active `appstream.xml.gz` files for all enabled remotes (preferring system scope)."""
        remotes = self.list_remotes(include_user=include_user, include_disabled=False)
        sources: list[AppStreamSource] = []
        seen_paths: set[pathlib.Path] = set()

        # Put Flathub-compatible system remotes first so Flathub metadata wins ties
        ordered = sorted(
            remotes,
            key=lambda r: (0 if r.scope == "system" else 1, 0 if r.is_flathub_compatible else 1, r.name),
        )

        for remote in ordered:
            root = self.system_root if remote.scope == "system" else self.user_root
            as_base = root / "appstream" / remote.name
            if not as_base.is_dir():
                continue

            patterns = [
                str(as_base / "*" / "active" / "appstream.xml.gz"),
                str(as_base / "*" / "*" / "appstream.xml.gz"),
            ]
            found_xml: pathlib.Path | None = None
            for pat in patterns:
                matches = sorted(glob.glob(pat))
                if matches:
                    found_xml = pathlib.Path(matches[0])
                    break

            if found_xml is None or found_xml in seen_paths or not found_xml.is_file():
                continue
            seen_paths.add(found_xml)
            icons_dir = found_xml.parent / "icons"
            sources.append(
                AppStreamSource(
                    remote_name=remote.name,
                    scope=remote.scope,
                    xml_path=found_xml,
                    icons_dir=icons_dir if icons_dir.is_dir() else None,
                )
            )

        return sources

    def sync_appstream(self, *, timeout: float = 120.0) -> tuple[bool, str]:
        """Download/refresh Flatpak AppStream metadata for enabled remotes (passwordless on active desktop)."""
        remotes = self.list_remotes(include_user=True, include_disabled=False)
        if not remotes:
            return False, _("No Flatpak remotes configured.")

        scopes: list[str] = []
        for scope in ("system", "user"):
            if any(r.scope == scope for r in remotes):
                scopes.append(scope)

        any_ok = False
        last_err = ""
        for scope in scopes:
            cmd = ["flatpak", "update", "--appstream", f"--{scope}", "--noninteractive"]
            try:
                proc = self._run(cmd, timeout)
            except subprocess.TimeoutExpired:
                last_err = _("Timed out while downloading the Flatpak catalog.")
                continue
            except Exception as exc:
                last_err = str(exc)
                continue
            if proc.returncode == 0:
                # `flatpak update --appstream` prints localized `...: Error updating appstream2: ...`
                # to stderr while still exiting 0 when offline or unable to reach the remote.
                stderr_lines = [ln.strip() for ln in (proc.stderr or "").splitlines() if ln.strip()]
                stdout_err = [
                    ln.strip()
                    for ln in (proc.stdout or "").splitlines()
                    if "error updating" in ln.lower() or ln.strip().lower().startswith("error:")
                ]
                soft_err = ""
                for ln in reversed(stderr_lines + stdout_err):
                    low = ln.lower()
                    if "error updating appstream" in low:
                        # Hide low-level half-English libostree ref jargon (`appstream2/x86_64`) behind clean localized copy
                        soft_err = _("Could not download the Flathub catalog.")
                        break
                    if (
                        "error updating" in low
                        or low.startswith("error:")
                        or "unable to" in low
                        or "could not" in low
                        or "failed" in low
                    ):
                        soft_err = ln[:180]
                        break
                if soft_err:
                    last_err = soft_err
                else:
                    any_ok = True
            else:
                raw = (proc.stderr or proc.stdout or "").strip()
                lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
                if lines:
                    last_err = lines[-1][:180]
                elif not last_err:
                    last_err = _("Flatpak catalog sync failed (exit %d).") % proc.returncode

        if any_ok:
            return True, ""
        return False, last_err or _("Could not download the Flathub catalog.")

    def list_installed_apps(self) -> dict[str, InstalledFlatpak]:
        """Return installed Flatpak apps across system + user, deduplicated (system wins ties)."""
        found: dict[str, InstalledFlatpak] = {}
        try:
            proc = self._run(
                [
                    "flatpak",
                    "list",
                    "--app",
                    "--columns=application,installation,version,size,origin",
                ],
                8.0,
            )
            if proc.returncode != 0:
                return found
            for line in proc.stdout.splitlines():
                if not line.strip():
                    continue
                parts = line.split("\t")
                app_id = parts[0].strip()
                if not app_id:
                    continue
                raw_scope = parts[1].strip().lower() if len(parts) > 1 else "system"
                scope = "user" if raw_scope.startswith("user") else "system"
                version = parts[2].strip() if len(parts) > 2 else ""
                size = parts[3].strip() if len(parts) > 3 else ""
                origin = parts[4].strip() if len(parts) > 4 else "flathub"

                existing = found.get(app_id)
                if existing is not None and existing.scope == "system" and scope == "user":
                    continue
                found[app_id] = InstalledFlatpak(
                    app_id=app_id,
                    scope=scope,
                    version=version,
                    size=size,
                    origin=origin or "flathub",
                )
        except Exception:
            pass
        return found

    def check_available_updates(self) -> tuple[set[str], bool]:
        """Return `(app_ids, ok)` for pending Flatpak updates (best-effort, zero daemon).

        `ok` is False when any scope's remote query fails (e.g. offline/DNS failure) so the UI
        never misleadingly claims apps are up to date when Flathub could not be reached.
        """
        updates: set[str] = set()
        any_error = False
        for scope_flag in ("--system", "--user"):
            try:
                proc = self._run(
                    ["flatpak", "remote-ls", scope_flag, "--updates", "--app", "--columns=application"],
                    12.0,
                )
                if proc.returncode != 0:
                    any_error = True
                    continue
                for line in proc.stdout.splitlines():
                    aid = line.strip()
                    if aid:
                        updates.add(aid)
            except Exception:
                any_error = True
                continue
        return updates, (not any_error)

    def list_available_updates(self) -> set[str]:
        """Return app_ids with pending Flatpak updates (best-effort, zero daemon)."""
        updates, _ok = self.check_available_updates()
        return updates

    def get_installed_permissions(self, app_id: str) -> list[PermissionBadge]:
        """Parse `flatpak info --show-permissions` into human-readable PermissionBadges."""
        try:
            proc = self._run(["flatpak", "info", "--show-permissions", app_id], 4.0)
            if proc.returncode != 0 or not proc.stdout.strip():
                return []
        except Exception:
            return []
        return parse_flatpak_keyfile_permissions(proc.stdout)


def parse_flatpak_keyfile_permissions(keyfile_text: str) -> list[PermissionBadge]:
    """Convert `flatpak info --show-permissions` INI text into 3-tier PermissionBadges."""
    if not keyfile_text.strip():
        return []

    context: dict[str, list[str]] = {}
    session_bus_talk: list[str] = []
    system_bus_talk: list[str] = []
    section = ""
    for line in keyfile_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped
            continue
        if "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        k = k.strip()
        v = v.strip()
        if section == "[Context]":
            values = [item.strip() for item in v.split(";") if item.strip()]
            context[k] = values
        elif section == "[Session Bus Policy]" and v in ("talk", "own"):
            session_bus_talk.append(k)
        elif section == "[System Bus Policy]" and v in ("talk", "own"):
            system_bus_talk.append(k)

    if not context and not session_bus_talk and not system_bus_talk:
        # Fallback if simplified output without [Context] header was passed
        text = keyfile_text
        badges: list[PermissionBadge] = []
        if "filesystems=" in text:
            if "host" in text:
                badges.append(
                    PermissionBadge(
                        "broad",
                        _("Full system files"),
                        _("Can read or write files across your computer"),
                        "drive-harddisk-symbolic",
                    )
                )
            elif "home" in text:
                badges.append(
                    PermissionBadge(
                        "standard",
                        _("Home folder access"),
                        _("Can access files inside your personal home directory"),
                        "user-home-symbolic",
                    )
                )
            else:
                badges.append(
                    PermissionBadge(
                        "safe",
                        _("Scoped folder access"),
                        _("Limited to specific user folders only"),
                        "folder-symbolic",
                    )
                )
        else:
            badges.append(
                PermissionBadge(
                    "safe",
                    _("Sandboxed storage"),
                    _("Only sees files you explicitly open via file picker"),
                    "security-high-symbolic",
                )
            )
        if "network" in text:
            badges.append(
                PermissionBadge(
                    "standard",
                    _("Network access"),
                    _("Can connect to the internet"),
                    "network-wireless-symbolic",
                )
            )
        else:
            badges.append(
                PermissionBadge(
                    "safe",
                    _("Offline sandbox"),
                    _("No internet access requested"),
                    "network-offline-symbolic",
                )
            )
        return badges

    return build_permission_badges(
        filesystems=context.get("filesystems", []),
        shared=context.get("shared", []),
        sockets=context.get("sockets", []),
        devices=context.get("devices", []),
        features=context.get("features", []),
        session_bus_talk=session_bus_talk,
        system_bus_talk=system_bus_talk,
    )


_SENSITIVE_FS_EXACT = frozenset(
    {
        "xdg-config",
        "xdg-data",
        "~/.config",
        "~/.local/share",
    }
)

_SENSITIVE_FS_PREFIXES = (
    "~/.ssh",
    "~/.gnupg",
    "~/.local/share/flatpak",
    "xdg-config/autostart",
    "xdg-data/flatpak",
    "/etc",
    "/boot",
    "/root",
    "/usr",
    "/var",
)


def _fs_base_path(entry: str) -> str:
    base = entry.split(":", 1)[0].strip()
    if len(base) > 1:
        base = base.rstrip("/")
    return base


def _is_full_system_fs(entry: str) -> bool:
    base = _fs_base_path(entry)
    return base in ("host", "host-os", "host-etc", "host-reset", "/")


def _is_home_fs(entry: str) -> bool:
    base = _fs_base_path(entry)
    return base in ("home", "~")


def _is_sensitive_fs(entry: str) -> bool:
    base = _fs_base_path(entry)
    if base in _SENSITIVE_FS_EXACT:
        return True
    return any(base == p or base.startswith(f"{p}/") for p in _SENSITIVE_FS_PREFIXES)


def _format_path_list(items: list[str], limit: int = 2) -> str:
    shown = ", ".join(items[:limit])
    extra = len(items) - limit
    if extra > 0:
        return _("%s (+%d more)") % (shown, extra)
    return shown


def build_permission_badges(
    *,
    filesystems: list[str],
    shared: list[str],
    sockets: list[str],
    devices: list[str],
    features: list[str] = (),
    session_bus_talk: list[str] = (),
    system_bus_talk: list[str] = (),
) -> list[PermissionBadge]:
    """Shared 3-tier plain-language sandbox permission classifier."""
    badges: list[PermissionBadge] = []
    # Filter negated permissions like '!host'
    fs_active = [x for x in filesystems if not x.startswith("!")]
    shared_active = [x for x in shared if not x.startswith("!")]
    sockets_active = [x for x in sockets if not x.startswith("!")]
    devices_active = [x for x in devices if not x.startswith("!")]
    features_active = [x for x in features if not x.startswith("!")]

    full_fs = [x for x in fs_active if _is_full_system_fs(x)]
    sensitive_fs = [_fs_base_path(x) for x in fs_active if not _is_full_system_fs(x) and _is_sensitive_fs(x)]
    home_fs = [x for x in fs_active if _is_home_fs(x)]
    scoped_fs = [
        _fs_base_path(x)
        for x in fs_active
        if not _is_full_system_fs(x) and not _is_sensitive_fs(x) and not _is_home_fs(x)
    ]

    if full_fs:
        badges.append(
            PermissionBadge(
                "broad",
                _("Full system files"),
                _("Can read or write files across your computer"),
                "drive-harddisk-symbolic",
            )
        )
    else:
        if sensitive_fs:
            badges.append(
                PermissionBadge(
                    "broad",
                    _("Sensitive folder access"),
                    _("Can access sensitive folders (%s)") % _format_path_list(sensitive_fs),
                    "dialog-warning-symbolic",
                )
            )
        if home_fs:
            badges.append(
                PermissionBadge(
                    "standard",
                    _("Home folder access"),
                    _("Can access files inside your personal home directory"),
                    "user-home-symbolic",
                )
            )
        elif scoped_fs:
            badges.append(
                PermissionBadge(
                    "safe",
                    _("Scoped folder access"),
                    _("Limited to specific folders (%s)") % _format_path_list(scoped_fs),
                    "folder-symbolic",
                )
            )
        elif not sensitive_fs:
            badges.append(
                PermissionBadge(
                    "safe",
                    _("Sandboxed storage"),
                    _("Only sees files you explicitly open via file picker"),
                    "security-high-symbolic",
                )
            )

    host_bus_hits: list[str] = []
    for name in session_bus_talk:
        if name == "org.freedesktop.Flatpak" or name.startswith("org.freedesktop.Flatpak.") or name == "*":
            host_bus_hits.append(name)
    for name in system_bus_talk:
        if name and name not in host_bus_hits:
            host_bus_hits.append(name)
    for sock in ("session-bus", "system-bus"):
        if sock in sockets_active and sock not in host_bus_hits:
            host_bus_hits.append(sock)
    if host_bus_hits:
        badges.append(
            PermissionBadge(
                "broad",
                _("Host & bus access"),
                _("Can talk to host services (%s)") % _format_path_list(host_bus_hits),
                "dialog-warning-symbolic",
            )
        )

    if "ssh-auth" in sockets_active or "gpg-agent" in sockets_active:
        badges.append(
            PermissionBadge(
                "broad",
                _("Credential agent access"),
                _("Can access SSH or GPG agents"),
                "dialog-password-symbolic",
            )
        )

    if "devel" in features_active:
        badges.append(
            PermissionBadge(
                "broad",
                _("Debugging & tracing"),
                _("Allows low-level process inspection"),
                "utilities-terminal-symbolic",
            )
        )

    if "network" in shared_active:
        badges.append(
            PermissionBadge(
                "standard",
                _("Network access"),
                _("Can connect to the internet"),
                "network-wireless-symbolic",
            )
        )
    else:
        badges.append(
            PermissionBadge(
                "safe",
                _("Offline sandbox"),
                _("No internet access requested"),
                "network-offline-symbolic",
            )
        )

    if "all" in devices_active:
        badges.append(
            PermissionBadge(
                "standard",
                _("Hardware & USB devices"),
                _("Can access webcams, controllers, capture cards, or USB"),
                "computer-symbolic",
            )
        )
    elif "dri" in devices_active:
        badges.append(
            PermissionBadge(
                "safe",
                _("GPU acceleration"),
                _("Uses graphics hardware for smooth rendering"),
                "video-display-symbolic",
            )
        )

    if "wayland" in sockets_active or "fallback-x11" in sockets_active:
        badges.append(
            PermissionBadge(
                "safe",
                _("Wayland display"),
                _("Native isolated display protocol"),
                "preferences-desktop-display-symbolic",
            )
        )
    if "x11" in sockets_active:
        badges.append(
            PermissionBadge(
                "standard",
                _("Legacy X11 windowing"),
                _("Uses XWayland compatibility layer"),
                "preferences-desktop-display-symbolic",
            )
        )

    return badges
