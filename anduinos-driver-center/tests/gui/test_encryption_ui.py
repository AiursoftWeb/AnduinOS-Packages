import unittest
from types import SimpleNamespace
from unittest.mock import patch

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from anduinos_driver_center.encryption import EncryptionState, VolumeState
from anduinos_driver_center.encryption_ui import (
    AUTO_DECRYPTION_DOC_URL,
    confirm_open_auto_decryption_doc,
    create_encryption_page,
)


class _DummyWindow:
    def _page_shell(self, title: str, subtitle: str):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        page.append(content)
        return page, content

    def _add_state_row(self, group, title, subtitle, ok, action_label=None, callback=None):
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        if action_label and callback:
            button = Gtk.Button(label=action_label)
            button.connect("clicked", callback)
            row.add_suffix(button)
        group.add(row)

    def _select_page(self, name: str):
        self.selected_page = name


def _walk_widgets(widget: Gtk.Widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk_widgets(child)
        child = child.get_next_sibling()


class EncryptionUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Adw.init()

    def _recovery_stub(self):
        return SimpleNamespace(
            partition=True,
            package=SimpleNamespace(installed=True),
            grub_entry=True,
        )

    def _find_auto_decrypt_row(self, page: Gtk.Widget) -> Adw.ActionRow | None:
        for widget in _walk_widgets(page):
            if isinstance(widget, Adw.ActionRow) and "automatic decryption" in (widget.get_title() or "").lower():
                return widget
        return None

    def test_auto_decryption_info_row_present_for_encrypted_and_unencrypted_states(self):
        encrypted = EncryptionState(
            root=VolumeState("/dev/mapper/anduinos-root", "btrfs", True),
            home=VolumeState("/dev/mapper/anduinos-root", "btrfs", True),
            swaps=(),
            swap_known=True,
        )
        unencrypted = EncryptionState(
            root=VolumeState("/dev/vda2", "btrfs", False),
            home=VolumeState("/dev/vda2", "btrfs", False),
            swaps=(),
            swap_known=True,
        )
        for state in (encrypted, unencrypted):
            page = create_encryption_page(_DummyWindow(), state, self._recovery_stub())
            row = self._find_auto_decrypt_row(page)
            self.assertIsNotNone(row)
            assert row is not None
            self.assertTrue(row.get_activatable())

    def test_confirm_dialog_opens_doc_only_when_confirmed(self):
        win = _DummyWindow()
        with patch("anduinos_driver_center.encryption_ui._open_uri") as mock_open:
            dialog = confirm_open_auto_decryption_doc(win)
            self.assertIn(AUTO_DECRYPTION_DOC_URL, dialog.get_body())
            dialog.emit("response", "cancel")
            mock_open.assert_not_called()
            dialog.close()

            dialog2 = confirm_open_auto_decryption_doc(win)
            dialog2.emit("response", "open")
            mock_open.assert_called_once_with(win, AUTO_DECRYPTION_DOC_URL)
            dialog2.close()

    def test_activating_info_row_presents_confirmation_dialog(self):
        win = _DummyWindow()
        state = EncryptionState(
            root=VolumeState("/dev/mapper/anduinos-root", "btrfs", True),
            home=VolumeState("/dev/mapper/anduinos-root", "btrfs", True),
            swaps=(),
            swap_known=True,
        )
        page = create_encryption_page(win, state, self._recovery_stub())
        row = self._find_auto_decrypt_row(page)
        self.assertIsNotNone(row)
        assert row is not None
        with patch("anduinos_driver_center.encryption_ui.confirm_open_auto_decryption_doc") as mock_confirm:
            row.emit("activated")
            mock_confirm.assert_called_once_with(win)


if __name__ == "__main__":
    unittest.main()
