"""Native Libadwaita 2-Tab Flathub software source settings dialog for App Center."""

from __future__ import annotations

from collections.abc import Callable
import subprocess
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from .flathub_source import (
    FLATHUB_HELPER,
    FLATHUB_SOURCES,
    MirrorMeasurement,
    current_flathub,
    measure_flathub_mirrors,
    system_architecture,
    validate_flathub_uri,
)
from .i18n import _


class FlathubSourceDialog(Adw.PreferencesDialog):
    """Native Libadwaita 2-Tab dialog (Automatic + Advanced) for configuring system Flathub."""

    def __init__(
        self,
        *,
        on_source_changed: Callable[[str], None] | None = None,
        auto_load: bool = True,
    ) -> None:
        super().__init__()
        self.set_title(_("Flathub Software Source"))
        self.set_content_width(640)
        self.set_content_height(540)
        self.set_search_enabled(False)

        self._busy = False
        self._destroyed = False
        self._flathub_loaded = False
        self._current_uri = ""
        self._active_toast: Adw.Toast | None = None
        self._confirm_dialog: Adw.AlertDialog | None = None
        self._flathub_measurements: dict[str, MirrorMeasurement] = {}
        self._flathub_options: tuple[str, ...] = tuple(FLATHUB_SOURCES.values())
        self._on_source_changed = on_source_changed
        self._syncing_dropdown = False

        # ── Tab 1: Automatic ────────────────────────────────────────────────
        self.automatic_page = Adw.PreferencesPage(
            name="automatic",
            title=_("Automatic"),
            icon_name="network-transmit-receive-symbolic",
        )

        auto_current_group = Adw.PreferencesGroup(title=_("Current mirror"))
        self.current_row_auto = Adw.ActionRow(
            title=_("Flathub software source"),
            subtitle="…",
        )
        self.current_row_auto.add_css_class("property")
        self.current_row_auto.set_subtitle_selectable(True)
        self.reset_official_btn = Gtk.Button(label=_("Reset to Official"))
        self.reset_official_btn.add_css_class("flat")
        self.reset_official_btn.set_valign(Gtk.Align.CENTER)
        self.reset_official_btn.set_sensitive(False)
        self.reset_official_btn.connect("clicked", self._reset_to_official)
        self.current_row_auto.add_suffix(self.reset_official_btn)
        auto_current_group.add(self.current_row_auto)
        self.automatic_page.add(auto_current_group)

        auto_select_group = Adw.PreferencesGroup(
            title=_("Automatic Selection"),
            description=_(
                "Benchmark built-in Flathub mirrors by latency and real AppStream download speed. "
                "Flatpak always verifies official Flathub signatures."
            ),
        )
        fastest_row = Adw.ActionRow(
            title=_("Fastest Mirror"),
            subtitle=_("Test Official Flathub, SJTU, and USTC mirrors and switch to the fastest one."),
        )
        self.flathub_fastest = Gtk.Button(label=_("Switch to Fastest Mirror"))
        self.flathub_fastest.add_css_class("suggested-action")
        self.flathub_fastest.set_valign(Gtk.Align.CENTER)
        self.flathub_fastest.connect("clicked", lambda _btn: self._measure_flathub(automatic=True))
        fastest_row.add_suffix(self.flathub_fastest)
        auto_select_group.add(fastest_row)
        self.automatic_page.add(auto_select_group)

        self.add(self.automatic_page)

        # ── Tab 2: Advanced ─────────────────────────────────────────────────
        self.advanced_page = Adw.PreferencesPage(
            name="advanced",
            title=_("Advanced"),
            icon_name="preferences-system-symbolic",
        )

        adv_current_group = Adw.PreferencesGroup(title=_("Current mirror"))
        self.current_row_adv = Adw.ActionRow(
            title=_("Flathub software source"),
            subtitle="…",
        )
        self.current_row_adv.add_css_class("property")
        self.current_row_adv.set_subtitle_selectable(True)
        adv_current_group.add(self.current_row_adv)
        self.advanced_page.add(adv_current_group)

        adv_select_group = Adw.PreferencesGroup(
            title=_("Mirror Selection"),
            description=_("Choose a built-in Flathub mirror or enter a custom HTTP or HTTPS mirror address."),
        )
        self.flathub_dropdown = Adw.ComboRow(title=_("Mirror"))
        self.flathub_dropdown.set_model(
            Gtk.StringList.new([_("Custom address…"), *self._flathub_labels()])
        )
        self.flathub_dropdown.set_selected(1)
        self.flathub_dropdown.connect("notify::selected", self._flathub_selection_changed)
        adv_select_group.add(self.flathub_dropdown)

        self.flathub_custom = Adw.EntryRow(title=_("Custom address"))
        self.flathub_custom.set_visible(False)
        self.flathub_custom.set_tooltip_text("https://mirror.example/flathub")
        adv_select_group.add(self.flathub_custom)
        self.advanced_page.add(adv_select_group)

        adv_actions_group = Adw.PreferencesGroup()
        flathub_buttons = Gtk.Box(spacing=12, halign=Gtk.Align.END)
        self.flathub_test = Gtk.Button(label=_("Test selected mirror"))
        self.flathub_test.connect("clicked", lambda _btn: self._measure_flathub(automatic=False))
        flathub_buttons.append(self.flathub_test)
        self.flathub_apply = Gtk.Button(label=_("Apply selected mirror"))
        self.flathub_apply.add_css_class("suggested-action")
        self.flathub_apply.connect("clicked", self._apply_flathub)
        flathub_buttons.append(self.flathub_apply)
        adv_actions_group.add(flathub_buttons)
        self.advanced_page.add(adv_actions_group)

        self.add(self.advanced_page)

        # ── Shared Live Status, Progress & Terminal Output ──────────────────
        self.feedback_group = Adw.PreferencesGroup(visible=False)
        feedback_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)

        self.status_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
            visible=False,
        )
        self.status_spinner = Gtk.Spinner(visible=False, valign=Gtk.Align.CENTER)
        self.status_box.append(self.status_spinner)
        self.status_icon = Gtk.Image(
            visible=False,
            pixel_size=16,
            valign=Gtk.Align.CENTER,
        )
        self.status_box.append(self.status_icon)
        self.status = Gtk.Label(wrap=True, xalign=0, hexpand=True, visible=False)
        self.status.add_css_class("dim-label")
        self.status_box.append(self.status)
        feedback_box.append(self.status_box)

        self.progress = Gtk.ProgressBar(visible=False)
        feedback_box.append(self.progress)

        self.output_expander = Gtk.Expander(label=_("Terminal Output"), visible=False)
        output_scroll = Gtk.ScrolledWindow(
            min_content_height=140,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
        )
        self.output = Gtk.TextView(
            editable=False,
            cursor_visible=False,
            monospace=True,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
        )
        self.output.add_css_class("card")
        output_scroll.set_child(self.output)
        self.output_expander.set_child(output_scroll)
        feedback_box.append(self.output_expander)

        self.feedback_group.add(feedback_box)
        self._feedback_owner: Adw.PreferencesPage = self.automatic_page
        self.automatic_page.add(self.feedback_group)

        self.connect("notify::visible-page", self._on_visible_page_changed)
        self.connect("closed", self._on_closed)

        if auto_load:
            self._load_current_flathub()

    # ── Lifecycle & Page Sync ───────────────────────────────────────────────
    def _on_closed(self, _dialog: Adw.PreferencesDialog) -> None:
        self._destroyed = True

    def _on_visible_page_changed(self, _dialog: Adw.PreferencesDialog, _prop) -> None:
        page = self.get_visible_page()
        if isinstance(page, Adw.PreferencesPage) and page is not self._feedback_owner:
            self._feedback_owner.remove(self.feedback_group)
            page.add(self.feedback_group)
            self._feedback_owner = page

    def _sync_feedback_group_visibility(self) -> None:
        self.feedback_group.set_visible(
            self.status_box.get_visible()
            or self.progress.get_visible()
            or self.output_expander.get_visible()
        )

    def _set_current_labels(self, text: str) -> None:
        self.current_row_auto.set_subtitle(text)
        self.current_row_adv.set_subtitle(text)

    @property
    def current_source_text(self) -> str:
        return self.current_row_auto.get_subtitle() or ""

    # ── Initial & Post-Switch Read ──────────────────────────────────────────
    def _load_current_flathub(self) -> None:
        if self._busy:
            return
        self._set_busy(True)
        self.status.set_label(_("Reading Flathub source…"))
        threading.Thread(target=self._read_flathub_worker, daemon=True).start()

    def _read_flathub_worker(self) -> None:
        try:
            uri = current_flathub()
        except (OSError, subprocess.TimeoutExpired, RuntimeError) as error:
            GLib.idle_add(self._append_output, f"{error}\n")
            GLib.idle_add(self._flathub_read_failed)
        else:
            GLib.idle_add(self._flathub_read_complete, uri)

    def _flathub_read_failed(self) -> bool:
        if self._destroyed:
            return GLib.SOURCE_REMOVE
        self._current_uri = ""
        self._set_current_labels(_("Could not read the Flathub source."))
        self.output_expander.set_visible(True)
        return self._finish(
            _("✗ Operation failed: ") + _("Review Terminal Output for details."),
            outcome="error",
            toast=True,
        )

    def _flathub_read_complete(
        self,
        uri: str,
        message: str = "",
        outcome: str | None = None,
        collapse_output: bool = False,
        toast: bool = False,
        notify_changed: bool = False,
    ) -> bool:
        if self._destroyed:
            return GLib.SOURCE_REMOVE
        self._flathub_loaded = True
        self._current_uri = uri
        self._set_current_labels(uri or _("Flathub is not configured."))
        normalized = uri.rstrip("/")
        known = normalized in self._flathub_options
        self._syncing_dropdown = True
        try:
            self.flathub_custom.set_text(uri if uri and not known else "")
            self.flathub_dropdown.set_selected(
                self._flathub_options.index(normalized) + 1 if known else 0 if uri else 1
            )
            self.flathub_custom.set_visible(self.flathub_dropdown.get_selected() == 0)
        finally:
            self._syncing_dropdown = False
        result = self._finish(
            message,
            outcome=outcome,
            collapse_output=collapse_output,
            toast=toast,
        )
        if notify_changed and self._on_source_changed is not None:
            self._on_source_changed(uri)
        return result

    # ── Selection & Labels ──────────────────────────────────────────────────
    def _flathub_labels(self) -> list[str]:
        names = [_("Official Flathub"), _("SJTU (China)"), _("USTC (China)")]
        for index, uri in enumerate(FLATHUB_SOURCES.values()):
            item = self._flathub_measurements.get(uri)
            if item:
                names[index] += f" — {item.latency_ms:.0f} ms · {item.bandwidth_mbps:.1f} Mbps"
        return names

    def _flathub_selection_changed(self, _dropdown, _property) -> None:
        if hasattr(self, "flathub_custom"):
            self.flathub_custom.set_visible(self.flathub_dropdown.get_selected() == 0)
        if hasattr(self, "flathub_apply"):
            self.flathub_apply.set_sensitive(not self._busy)

    def _selected_flathub_source(self) -> str:
        index = self.flathub_dropdown.get_selected()
        if index == 0:
            return validate_flathub_uri(self.flathub_custom.get_text())
        if index > len(self._flathub_options):
            raise ValueError("No Flathub source selected")
        return self._flathub_options[index - 1]

    # ── Actions: Benchmark, Reset, Apply, Confirm, Helper ───────────────────
    def _reset_to_official(self, _button: Gtk.Button) -> None:
        if self._busy:
            return
        official = FLATHUB_SOURCES["official"]
        self._confirm_flathub(self._flathub_measurements.get(official, official), automatic=False)

    def _apply_flathub(self, _button: Gtk.Button | None) -> None:
        if self._busy:
            return
        try:
            source = self._selected_flathub_source()
        except ValueError:
            self._finish(_("Enter a valid HTTP or HTTPS mirror address."), outcome="error")
            return
        self._confirm_flathub(self._flathub_measurements.get(source, source), automatic=False)

    def _measure_flathub(self, *, automatic: bool) -> None:
        if self._busy:
            return
        try:
            selected = None if automatic else self._selected_flathub_source()
        except ValueError:
            self._finish(_("Enter a valid HTTP or HTTPS mirror address."), outcome="error")
            return
        self._set_busy(True)
        self.status.set_label(_("Testing mirrors…"))
        self.output.get_buffer().set_text("")
        self.output_expander.set_visible(True)
        self.output_expander.set_expanded(True)
        self._sync_feedback_group_visibility()

        def progress(kind: str, uri: str, value: float) -> None:
            unit = "ms" if kind == "latency" else "Mbps"
            GLib.idle_add(self._append_output, f"  {uri} — {value:.1f} {unit}\n")

        def worker() -> None:
            try:
                measurements = measure_flathub_mirrors(
                    system_architecture(),
                    candidates=(selected,) if selected else None,
                    progress=progress,
                )
            except (OSError, ValueError, RuntimeError) as error:
                GLib.idle_add(self._append_output, f"{error}\n")
                GLib.idle_add(
                    self._finish,
                    _("✗ Mirror test failed: ") + _("Review Terminal Output for details."),
                    "error",
                    False,
                    True,
                )
                return
            GLib.idle_add(self._flathub_measured, measurements, automatic)

        threading.Thread(target=worker, daemon=True).start()

    def _flathub_measured(
        self,
        measurements: tuple[MirrorMeasurement, ...],
        automatic: bool,
    ) -> bool:
        if self._destroyed:
            return GLib.SOURCE_REMOVE
        self._flathub_measurements.update({item.uri: item for item in measurements})
        selected = self.flathub_dropdown.get_selected()
        self.flathub_dropdown.set_model(
            Gtk.StringList.new([_("Custom address…"), *self._flathub_labels()])
        )
        self.flathub_dropdown.set_selected(selected)
        item = measurements[0]
        self._finish(
            _("Mirror speed test complete.")
            + f" {item.uri} — {item.latency_ms:.0f} ms · {item.bandwidth_mbps:.1f} Mbps",
            outcome="info",
        )
        if automatic:
            self._confirm_flathub(item, automatic=True)
        return GLib.SOURCE_REMOVE

    def _confirm_flathub(
        self,
        measurement: MirrorMeasurement | str,
        *,
        automatic: bool = False,
    ) -> None:
        uri = measurement.uri if isinstance(measurement, MirrorMeasurement) else measurement
        details = (
            f"{_('Latency')}: {measurement.latency_ms:.0f} ms · "
            f"{_('Bandwidth')}: {measurement.bandwidth_mbps:.1f} Mbps"
            if isinstance(measurement, MirrorMeasurement)
            else ""
        )
        body = f"Flathub\n{uri}" + (f"\n{details}" if details else "")
        # A configured URL may belong to a disabled remote. Reapplying it must
        # still reach the helper, which enables the selected system remote.
        dialog = Adw.AlertDialog(
            heading=_("Fastest Mirror Found") if (automatic and details) else _("Apply selected mirror"),
            body=body,
        )
        dialog.add_response("keep", _("Keep Current"))
        dialog.add_response("switch", _("Switch"))
        dialog.set_close_response("keep")
        dialog.set_default_response("switch")
        dialog.set_response_appearance("switch", Adw.ResponseAppearance.SUGGESTED)
        self._confirm_dialog = dialog

        def response(_dialog: Adw.AlertDialog, answer: str) -> None:
            self._confirm_dialog = None
            if answer != "switch":
                self._finish("")
                return
            self._set_busy(True)
            self.status.set_label(_("Switching mirror…"))
            self.output_expander.set_visible(True)
            self.output_expander.set_expanded(True)
            self._sync_feedback_group_visibility()
            threading.Thread(target=self._flathub_worker, args=(uri,), daemon=True).start()

        dialog.connect("response", response)
        dialog.present(self)

    def _flathub_worker(self, source: str) -> None:
        code, output = self._run_helper("switch-flathub", source)
        if code:
            message = _("✗ Switch failed: ") + self._failure_message(code, output)
            outcome = "error"
        else:
            message = _("Flathub source switched.")
            outcome = "success"
        try:
            uri = current_flathub()
        except (OSError, subprocess.TimeoutExpired, RuntimeError) as error:
            GLib.idle_add(self._append_output, f"{error}\n")
            GLib.idle_add(self._flathub_read_failed)
        else:
            GLib.idle_add(
                self._flathub_read_complete,
                uri,
                message,
                outcome,
                code == 0,
                True,
                code == 0,
            )

    @staticmethod
    def _failure_message(return_code: int, output: str) -> str:
        if return_code in {126, 127}:
            return _("Authentication was cancelled.")
        if "official Flathub remains configured" in output:
            return _("The selected source failed; official Flathub remains configured.")
        if "original source was restored" in output:
            return _("The original source was restored.")
        return _("Review Terminal Output for details.")

    def _run_helper(self, action: str, *arguments: str) -> tuple[int, str]:
        lines: list[str] = []
        try:
            process = subprocess.Popen(
                ["/usr/bin/pkexec", FLATHUB_HELPER, action, *arguments],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            if process.stdout is not None:
                for line in process.stdout:
                    lines.append(line)
                    GLib.idle_add(self._append_output, line)
            return process.wait(), "".join(lines)
        except OSError as error:
            GLib.idle_add(self._append_output, f"{error}\n")
            return 1, str(error)

    # ── Status, Output & Busy UI State ──────────────────────────────────────
    def _append_output(self, text: str) -> bool:
        if self._destroyed:
            return GLib.SOURCE_REMOVE
        buffer = self.output.get_buffer()
        buffer.insert(buffer.get_end_iter(), text)
        mark = buffer.create_mark(None, buffer.get_end_iter(), False)
        self.output.scroll_to_mark(mark, 0.0, True, 0.0, 1.0)
        return GLib.SOURCE_REMOVE

    def _apply_status_style(self, mode: str, message: str = "") -> None:
        for css_class in ("dim-label", "heading", "success", "error"):
            self.status.remove_css_class(css_class)
        for css_class in ("success", "error"):
            self.status_icon.remove_css_class(css_class)
        if mode == "busy":
            self.status.add_css_class("dim-label")
            self.status_spinner.set_visible(True)
            self.status_spinner.set_spinning(True)
            self.status_icon.set_visible(False)
        elif mode == "success":
            self.status.add_css_class("heading")
            self.status.add_css_class("success")
            self.status_spinner.set_spinning(False)
            self.status_spinner.set_visible(False)
            self.status_icon.set_from_icon_name("object-select-symbolic")
            self.status_icon.add_css_class("success")
            self.status_icon.set_visible(not message.lstrip().startswith("✓"))
        elif mode == "error":
            self.status.add_css_class("heading")
            self.status.add_css_class("error")
            self.status_spinner.set_spinning(False)
            self.status_spinner.set_visible(False)
            self.status_icon.set_from_icon_name("dialog-error-symbolic")
            self.status_icon.add_css_class("error")
            self.status_icon.set_visible(True)
        else:
            self.status.add_css_class("dim-label")
            self.status_spinner.set_spinning(False)
            self.status_spinner.set_visible(False)
            self.status_icon.set_visible(False)

    def _dismiss_active_toast(self) -> None:
        if self._active_toast is not None:
            self._active_toast.dismiss()
            self._active_toast = None

    def _show_toast(self, message: str) -> None:
        self._dismiss_active_toast()
        toast = Adw.Toast.new(message)
        self._active_toast = toast
        self.add_toast(toast)

    def _update_reset_sensitivity(self) -> None:
        can_reset = (
            not self._busy
            and self._flathub_loaded
            and self._current_uri.rstrip("/") != FLATHUB_SOURCES["official"]
        )
        self.reset_official_btn.set_sensitive(can_reset)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        if busy:
            self._dismiss_active_toast()
            self._apply_status_style("busy")
            self.status_box.set_visible(True)
            self.status.set_visible(True)
        else:
            self.status_spinner.set_spinning(False)
            self.status_spinner.set_visible(False)
        self.flathub_fastest.set_sensitive(not busy)
        self.flathub_dropdown.set_sensitive(not busy)
        self.flathub_custom.set_sensitive(not busy)
        self.flathub_test.set_sensitive(not busy)
        self._flathub_selection_changed(None, None)
        self._update_reset_sensitivity()
        self.set_can_close(not busy)
        self.progress.set_visible(busy)
        self._sync_feedback_group_visibility()
        if busy:
            self.progress.pulse()
            GLib.timeout_add(100, self._pulse)

    def _pulse(self) -> bool:
        if not self._busy or self._destroyed:
            return GLib.SOURCE_REMOVE
        self.progress.pulse()
        return GLib.SOURCE_CONTINUE

    def _finish(
        self,
        message: str,
        outcome: str | None = None,
        collapse_output: bool = False,
        toast: bool = False,
    ) -> bool:
        if self._destroyed:
            return GLib.SOURCE_REMOVE
        resolved_outcome = outcome
        if resolved_outcome is None:
            if message.startswith("✗"):
                resolved_outcome = "error"
            elif message.startswith("✓"):
                resolved_outcome = "success"
            else:
                resolved_outcome = "info"
        self.status.set_label(message)
        self._set_busy(False)
        has_message = bool(message)
        self._apply_status_style(resolved_outcome, message)
        self.status.set_visible(has_message)
        self.status_box.set_visible(has_message)
        if collapse_output and resolved_outcome != "error":
            self.output_expander.set_expanded(False)
        elif resolved_outcome == "error" and self.output_expander.get_visible():
            self.output_expander.set_expanded(True)
        self._sync_feedback_group_visibility()
        if toast and has_message:
            self._show_toast(message)
        return GLib.SOURCE_REMOVE
