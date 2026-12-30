"""Nautilus 4 menu provider for Disk Snapshots Manager Personal & System File History.

This extension deliberately contains no snapshot or privileged operations. It
only validates local selections using in-process filesystem metadata and
activates the separately installed Disk Snapshots Manager application over the
user's session bus.
"""

from __future__ import annotations

import gettext
import grp
import logging
import os
import stat

import gi

try:
    # Nautilus 50 publishes the API-4 namespace as 4.1. Older supported
    # Nautilus releases publish the same extension API as 4.0.
    gi.require_version("Nautilus", "4.1")
except ValueError:
    gi.require_version("Nautilus", "4.0")
from gi.repository import Gio, GLib, GObject, Nautilus  # noqa: E402


DOMAIN = "anduinos-btrfs-snapshots-manager"
BUS_NAME = "org.anduinos.BtrfsSnapshotsManager"
OBJECT_PATH = "/org/anduinos/BtrfsSnapshotsManager"
ACTION_NAME = "file-history"
gettext.bindtextdomain(DOMAIN, "/usr/share/locale")

EXCLUDED_SYSTEM_PREFIXES = (
    "/home",
    "/proc",
    "/sys",
    "/dev",
    "/run",
    "/tmp",
    "/.snapshots",
    "/mnt",
    "/media",
    "/lost+found",
    "/cdrom",
    "/var/tmp",
    "/var/run",
    "/var/log",
    "/var/lib/containers",
    "/var/lib/libvirt",
    "/boot/efi",
)


def _(message: str) -> str:
    return gettext.dgettext(DOMAIN, message)


def _is_excluded_system_path(absolute_path: str) -> bool:
    if absolute_path == "/":
        return True
    for prefix in EXCLUDED_SYSTEM_PREFIXES:
        if absolute_path == prefix or absolute_path.startswith(prefix + "/"):
            return True
    return False


def _can_inspect_system_history() -> bool:
    """Return True when the current desktop account can reach admin helper methods."""
    if os.geteuid() == 0:
        return True
    try:
        sudo_gid = grp.getgrnam("sudo").gr_gid
    except KeyError:
        return False
    return sudo_gid == os.getegid() or sudo_gid in os.getgroups()


def _extract_native_local_path(file_info: Nautilus.FileInfo) -> tuple[str, str] | None:
    location = file_info.get_location()
    if location is None or not location.is_native():
        return None
    if location.get_uri_scheme() != "file":
        return None
    path = location.get_path()
    if path is None or not os.path.isabs(path):
        return None
    return os.path.normpath(os.path.abspath(path)), location.get_uri()


def _local_home_target(
    file_info: Nautilus.FileInfo,
    *,
    home_override: str | None = None,
) -> tuple[str, str, str] | None:
    extracted = _extract_native_local_path(file_info)
    if extracted is None:
        return None
    normalized, uri = extracted

    home = os.path.realpath(home_override if home_override is not None else os.path.expanduser("~"))
    if home_override is None and os.path.dirname(home) != "/home":
        return None
    try:
        resolved = os.path.realpath(normalized, strict=True)
        metadata = os.lstat(normalized)
        inside_home = os.path.commonpath((home, resolved)) == home
    except (FileNotFoundError, NotADirectoryError, OSError, ValueError):
        return None

    # Refuse symlinks, including symlinked parent components. Disk Snapshots Manager performs
    # the same validation again before turning this into a relative @home path.
    if resolved != normalized or stat.S_ISLNK(metadata.st_mode) or not inside_home:
        return None
    if stat.S_ISDIR(metadata.st_mode):
        return ("directory", normalized, uri)
    if stat.S_ISREG(metadata.st_mode):
        return ("file", normalized, uri)
    return None


def _local_system_target(
    file_info: Nautilus.FileInfo,
    *,
    root_override: str | None = None,
    root_dev_override: int | None = None,
    allow_system_override: bool | None = None,
) -> tuple[str, str, str] | None:
    allowed = _can_inspect_system_history() if allow_system_override is None else allow_system_override
    if not allowed:
        return None
    extracted = _extract_native_local_path(file_info)
    if extracted is None:
        return None
    normalized, uri = extracted

    root = os.path.realpath(root_override if root_override is not None else "/")
    try:
        root_dev = root_dev_override if root_dev_override is not None else os.lstat(root).st_dev
        resolved = os.path.realpath(normalized, strict=True)
        metadata = os.lstat(normalized)
        inside_root = os.path.commonpath((root, resolved)) == root
    except (FileNotFoundError, NotADirectoryError, OSError, ValueError):
        return None

    if resolved != normalized or stat.S_ISLNK(metadata.st_mode) or not inside_root:
        return None
    if resolved == root:
        return None
    if metadata.st_dev != root_dev:
        return None

    rel = os.path.relpath(resolved, root)
    logical_abs = "/" + rel.lstrip("/")
    if _is_excluded_system_path(logical_abs):
        return None

    if stat.S_ISDIR(metadata.st_mode):
        return ("directory", normalized, uri)
    if stat.S_ISREG(metadata.st_mode):
        return ("file", normalized, uri)
    return None


def _common_home_parent_uri(
    files,
    *,
    home_override: str | None = None,
) -> str | None:
    if len(files) < 2:
        return None
    home = os.path.realpath(home_override if home_override is not None else os.path.expanduser("~"))
    if home_override is None and os.path.dirname(home) != "/home":
        return None

    common_parent: str | None = None
    for file_info in files:
        target = _local_home_target(file_info, home_override=home_override)
        if target is None:
            return None
        _kind, path, _uri = target
        parent = os.path.dirname(path)
        if common_parent is None:
            common_parent = parent
        elif parent != common_parent:
            return None

    if common_parent is None:
        return None
    try:
        resolved_parent = os.path.realpath(common_parent, strict=True)
        parent_meta = os.lstat(common_parent)
        inside_home = os.path.commonpath((home, resolved_parent)) == home
    except (FileNotFoundError, NotADirectoryError, OSError, ValueError):
        return None

    if (
        resolved_parent != common_parent
        or stat.S_ISLNK(parent_meta.st_mode)
        or not stat.S_ISDIR(parent_meta.st_mode)
        or not inside_home
    ):
        return None
    return Gio.File.new_for_path(common_parent).get_uri()


def _activate_snapshots_manager(mode: str, uri: str) -> None:
    try:
        connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        actions = Gio.DBusActionGroup.get(connection, BUS_NAME, OBJECT_PATH)
        actions.activate_action(ACTION_NAME, GLib.Variant("(ss)", (mode, uri)))
    except GLib.Error as error:
        logging.getLogger(__name__).warning("Could not activate Disk Snapshots Manager: %s", error)


class SnapshotsManagerFileHistoryProvider(GObject.GObject, Nautilus.MenuProvider):
    """Expose focused history actions only for safe local @home and @root paths."""

    def get_file_items(self, files):
        if not files:
            return ()

        if len(files) > 1:
            parent_uri = _common_home_parent_uri(files)
            if parent_uri is None:
                return ()
            item = Nautilus.MenuItem(
                name="AnduinOSBtrfsSnapshotsManager::RestoreEarlierOrDeletedFiles",
                label=_("Restore Earlier or Deleted Files…"),
                tip=_("Browse snapshots and recover earlier or deleted files in this folder"),
            )
            item.connect("activate", lambda _item: _activate_snapshots_manager("folder", parent_uri))
            return (item,)

        home_target = _local_home_target(files[0])
        if home_target is not None:
            kind, _path, uri = home_target
            if kind == "file":
                item = Nautilus.MenuItem(
                    name="AnduinOSBtrfsSnapshotsManager::PreviousVersions",
                    label=_("Previous Versions…"),
                    tip=_("View earlier versions and compare changes for this file"),
                )
                item.connect("activate", lambda _item: _activate_snapshots_manager("selection", uri))
                return (item,)
            item = Nautilus.MenuItem(
                name="AnduinOSBtrfsSnapshotsManager::RestoreEarlierOrDeletedFiles",
                label=_("Restore Earlier or Deleted Files…"),
                tip=_("Browse snapshots and recover earlier or deleted files in this folder"),
            )
            item.connect("activate", lambda _item: _activate_snapshots_manager("folder", uri))
            return (item,)

        system_target = _local_system_target(files[0])
        if system_target is not None:
            kind, _path, uri = system_target
            if kind == "file":
                item = Nautilus.MenuItem(
                    name="AnduinOSBtrfsSnapshotsManager::ViewSystemFileHistory",
                    label=_("View System File History…"),
                    tip=_("Inspect earlier system snapshot versions of this file (administrator authorization required)"),
                )
                item.connect(
                    "activate",
                    lambda _item: _activate_snapshots_manager("system-selection", uri),
                )
                return (item,)
            item = Nautilus.MenuItem(
                name="AnduinOSBtrfsSnapshotsManager::BrowseSystemFolderHistory",
                label=_("Browse System Folder in Snapshots…"),
                tip=_("Browse earlier system snapshot versions of this folder (administrator authorization required)"),
            )
            item.connect(
                "activate",
                lambda _item: _activate_snapshots_manager("system-folder", uri),
            )
            return (item,)

        return ()

    def get_background_items(self, current_folder):
        home_target = _local_home_target(current_folder)
        if home_target is not None:
            kind, _path, uri = home_target
            if kind != "directory":
                return ()
            item = Nautilus.MenuItem(
                name="AnduinOSBtrfsSnapshotsManager::RestoreEarlierOrDeletedFiles",
                label=_("Restore Earlier or Deleted Files…"),
                tip=_("Browse snapshots and recover earlier or deleted files in this folder"),
            )
            item.connect("activate", lambda _item: _activate_snapshots_manager("folder", uri))
            return (item,)

        system_target = _local_system_target(current_folder)
        if system_target is not None:
            kind, _path, uri = system_target
            if kind != "directory":
                return ()
            item = Nautilus.MenuItem(
                name="AnduinOSBtrfsSnapshotsManager::BrowseSystemFolderHistory",
                label=_("Browse System Folder in Snapshots…"),
                tip=_("Browse earlier system snapshot versions of this folder (administrator authorization required)"),
            )
            item.connect(
                "activate",
                lambda _item: _activate_snapshots_manager("system-folder", uri),
            )
            return (item,)

        return ()
