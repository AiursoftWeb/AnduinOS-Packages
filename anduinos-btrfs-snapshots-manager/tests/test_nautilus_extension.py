#!/usr/bin/env python3
"""Unit tests for the zero-I/O Nautilus 4 File History extension."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from urllib.parse import quote


ROOT = Path(__file__).resolve().parents[1]
EXTENSION_PATH = ROOT / "data" / "anduinos_btrfs_snapshots_manager_file_history.py"


class _FakeLocation:
    def __init__(self, path: str | None, *, scheme: str = "file", native: bool = True):
        self._path = path
        self._scheme = scheme
        self._native = native

    def is_native(self) -> bool:
        return self._native

    def get_uri_scheme(self) -> str:
        return self._scheme

    def get_path(self) -> str | None:
        return self._path

    def get_uri(self) -> str:
        if self._scheme == "file" and self._path is not None:
            return "file://" + quote(self._path)
        return f"{self._scheme}://remote/item"


class _FakeFileInfo:
    def __init__(self, path: str | None, *, scheme: str = "file", native: bool = True):
        self._location = _FakeLocation(path, scheme=scheme, native=native)

    def get_location(self):
        return self._location


class _FakeMenuItem:
    def __init__(self, *, name: str, label: str, tip: str):
        self.name = name
        self.label = label
        self.tip = tip
        self._callbacks: list = []

    def connect(self, signal: str, callback):
        assert signal == "activate"
        self._callbacks.append(callback)

    def activate(self):
        for cb in self._callbacks:
            cb(self)


def _load_extension_module():
    fake_gi = types.ModuleType("gi")
    fake_gi.require_version = lambda _ns, _ver: None

    fake_gio = types.ModuleType("Gio")

    class _FakeGioFile:
        @staticmethod
        def new_for_path(path: str):
            return _FakeLocation(path)

    fake_gio.File = _FakeGioFile
    fake_gio.BusType = types.SimpleNamespace(SESSION=1)
    fake_gio.bus_get_sync = lambda *_args: None
    fake_gio.DBusActionGroup = types.SimpleNamespace(get=lambda *_args: None)

    fake_glib = types.ModuleType("GLib")
    fake_glib.Error = RuntimeError
    fake_glib.Variant = lambda sig, val: (sig, val)

    class _FakeGObject:
        pass

    class _FakeMenuProvider:
        pass

    fake_gobject = types.ModuleType("GObject")
    fake_gobject.GObject = _FakeGObject

    fake_nautilus = types.ModuleType("Nautilus")
    fake_nautilus.MenuProvider = _FakeMenuProvider
    fake_nautilus.FileInfo = _FakeFileInfo
    fake_nautilus.MenuItem = _FakeMenuItem

    fake_repo = types.ModuleType("gi.repository")
    fake_repo.Gio = fake_gio
    fake_repo.GLib = fake_glib
    fake_repo.GObject = fake_gobject
    fake_repo.Nautilus = fake_nautilus

    saved = {k: sys.modules.get(k) for k in ("gi", "gi.repository")}
    sys.modules["gi"] = fake_gi
    sys.modules["gi.repository"] = fake_repo
    try:
        spec = importlib.util.spec_from_file_location("test_nautilus_ext", EXTENSION_PATH)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for key, old in saved.items():
            if old is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = old


class NautilusExtensionTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_extension_module()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()

        self.home_parent = self.base / "home"
        self.home = self.home_parent / "alice"
        (self.home / "Documents/Sub").mkdir(parents=True)
        (self.home / "Documents/report.md").write_text("v1\n", encoding="utf-8")
        (self.home / "Documents/photo.png").write_bytes(b"PNG")
        (self.home / "Documents/Sub/nested.txt").write_text("v2\n", encoding="utf-8")
        (self.home / "Documents/link.md").symlink_to(self.home / "Documents/report.md")

        self.sysroot = self.base / "sysroot"
        for rel in ("etc/apt", "usr/share", "var/log", "tmp", "proc", "home/alice", ".snapshots"):
            (self.sysroot / rel).mkdir(parents=True)
        (self.sysroot / "etc/fstab").write_text("UUID=test / btrfs subvol=@root 0 0\n", encoding="utf-8")
        (self.sysroot / "etc/fstab.link").symlink_to(self.sysroot / "etc/fstab")
        (self.sysroot / "var/log/syslog").write_text("log\n", encoding="utf-8")
        (self.sysroot / "tmp/scratch").write_text("tmp\n", encoding="utf-8")
        os.mkfifo(self.sysroot / "etc/test.fifo")

    def test_home_single_file_folder_background_and_multiselect(self):
        # Single regular file -> Previous Versions…
        report = _FakeFileInfo(str(self.home / "Documents/report.md"))
        res = self.mod._local_home_target(report, home_override=str(self.home))
        self.assertIsNotNone(res)
        self.assertEqual(res[0], "file")

        # Single directory -> directory
        docs = _FakeFileInfo(str(self.home / "Documents"))
        res_dir = self.mod._local_home_target(docs, home_override=str(self.home))
        self.assertIsNotNone(res_dir)
        self.assertEqual(res_dir[0], "directory")

        # Multi-select in SAME folder -> resolves to common parent URI
        photo = _FakeFileInfo(str(self.home / "Documents/photo.png"))
        parent_uri = self.mod._common_home_parent_uri([report, photo], home_override=str(self.home))
        self.assertEqual(parent_uri, "file://" + quote(str(self.home / "Documents")))

        # Multi-select across DIFFERENT folders -> refused
        nested = _FakeFileInfo(str(self.home / "Documents/Sub/nested.txt"))
        self.assertIsNone(
            self.mod._common_home_parent_uri([report, nested], home_override=str(self.home))
        )

        # Symlink in Home -> refused (both single and multi-select)
        link = _FakeFileInfo(str(self.home / "Documents/link.md"))
        self.assertIsNone(self.mod._local_home_target(link, home_override=str(self.home)))
        self.assertIsNone(
            self.mod._common_home_parent_uri([report, link], home_override=str(self.home))
        )

        # Remote / Trash / non-native -> refused
        remote = _FakeFileInfo("/remote/file", scheme="sftp", native=False)
        trash = _FakeFileInfo(str(self.home / "Documents/report.md"), scheme="trash", native=False)
        self.assertIsNone(self.mod._local_home_target(remote, home_override=str(self.home)))
        self.assertIsNone(self.mod._local_home_target(trash, home_override=str(self.home)))

    def test_system_root_strict_path_filter(self):
        fstab = _FakeFileInfo(str(self.sysroot / "etc/fstab"))
        etc_dir = _FakeFileInfo(str(self.sysroot / "etc/apt"))

        # Allowed admin on real @root file & dir
        res_file = self.mod._local_system_target(
            fstab, root_override=str(self.sysroot), allow_system_override=True
        )
        self.assertIsNotNone(res_file)
        self.assertEqual(res_file[0], "file")

        res_dir = self.mod._local_system_target(
            etc_dir, root_override=str(self.sysroot), allow_system_override=True
        )
        self.assertIsNotNone(res_dir)
        self.assertEqual(res_dir[0], "directory")

        # Non-admin user -> hidden
        self.assertIsNone(
            self.mod._local_system_target(
                fstab, root_override=str(self.sysroot), allow_system_override=False
            )
        )

        # Different st_dev mount -> hidden
        real_dev = os.lstat(self.sysroot / "etc/fstab").st_dev
        self.assertIsNone(
            self.mod._local_system_target(
                fstab,
                root_override=str(self.sysroot),
                root_dev_override=real_dev + 1,
                allow_system_override=True,
            )
        )

        # Excluded virtual / separate subvolume prefixes -> hidden
        for excluded in (
            self.sysroot,
            self.sysroot / "var/log/syslog",
            self.sysroot / "tmp/scratch",
            self.sysroot / "proc",
            self.sysroot / "home/alice",
            self.sysroot / ".snapshots",
        ):
            self.assertIsNone(
                self.mod._local_system_target(
                    _FakeFileInfo(str(excluded)),
                    root_override=str(self.sysroot),
                    allow_system_override=True,
                ),
                f"expected {excluded} to be excluded",
            )

        # Symlink and FIFO on @root -> hidden
        self.assertIsNone(
            self.mod._local_system_target(
                _FakeFileInfo(str(self.sysroot / "etc/fstab.link")),
                root_override=str(self.sysroot),
                allow_system_override=True,
            )
        )
        self.assertIsNone(
            self.mod._local_system_target(
                _FakeFileInfo(str(self.sysroot / "etc/test.fifo")),
                root_override=str(self.sysroot),
                allow_system_override=True,
            )
        )

    def test_provider_menus_and_activation_modes(self):
        activated: list[tuple[str, str]] = []
        self.mod._activate_snapshots_manager = lambda mode, uri: activated.append((mode, uri))

        orig_home = self.mod._local_home_target
        orig_common = self.mod._common_home_parent_uri
        orig_sys = self.mod._local_system_target
        self.mod._local_home_target = lambda fi, home_override=None: orig_home(
            fi, home_override=home_override or str(self.home)
        )
        self.mod._common_home_parent_uri = lambda fs, home_override=None: orig_common(
            fs, home_override=home_override or str(self.home)
        )
        self.mod._local_system_target = lambda fi, **_kw: orig_sys(
            fi, root_override=str(self.sysroot), allow_system_override=True
        )

        provider = self.mod.SnapshotsManagerFileHistoryProvider()

        # 1. Home single file -> Previous Versions… -> selection
        items = provider.get_file_items([_FakeFileInfo(str(self.home / "Documents/report.md"))])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].name, "AnduinOSBtrfsSnapshotsManager::PreviousVersions")
        self.assertEqual(items[0].label, "Previous Versions…")
        items[0].activate()

        # 2. Home folder -> Restore Earlier or Deleted Files… -> folder
        items = provider.get_file_items([_FakeFileInfo(str(self.home / "Documents"))])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].name, "AnduinOSBtrfsSnapshotsManager::RestoreEarlierOrDeletedFiles")
        self.assertEqual(items[0].label, "Restore Earlier or Deleted Files…")
        items[0].activate()

        # 3. Home multi-select in same folder -> Restore Earlier or Deleted Files… -> folder (parent)
        items = provider.get_file_items([
            _FakeFileInfo(str(self.home / "Documents/report.md")),
            _FakeFileInfo(str(self.home / "Documents/photo.png")),
        ])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].label, "Restore Earlier or Deleted Files…")
        items[0].activate()

        # 4. Home background -> Restore Earlier or Deleted Files… -> folder
        items = provider.get_background_items(_FakeFileInfo(str(self.home / "Documents")))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].label, "Restore Earlier or Deleted Files…")
        items[0].activate()

        # 5. System @root regular file -> View System File History… -> system-selection
        items = provider.get_file_items([_FakeFileInfo(str(self.sysroot / "etc/fstab"))])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].name, "AnduinOSBtrfsSnapshotsManager::ViewSystemFileHistory")
        self.assertEqual(items[0].label, "View System File History…")
        items[0].activate()

        # 6. System @root directory background -> Browse System Folder in Snapshots… -> system-folder
        items = provider.get_background_items(_FakeFileInfo(str(self.sysroot / "etc/apt")))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].name, "AnduinOSBtrfsSnapshotsManager::BrowseSystemFolderHistory")
        items[0].activate()

        self.assertEqual(
            [mode for mode, _uri in activated],
            ["selection", "folder", "folder", "folder", "system-selection", "system-folder"],
        )


if __name__ == "__main__":
    unittest.main()
