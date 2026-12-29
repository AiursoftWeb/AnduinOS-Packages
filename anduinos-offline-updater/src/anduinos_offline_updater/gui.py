"""Unprivileged GTK frontend for verified, foreground offline updates."""
import gettext
import json
import os
from pathlib import Path
import sys
from datetime import datetime, timezone

from . import jobs
from .license_gate import is_pro_activated

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

PRO_PACKAGES_URL = "https://www.anduinos.com/pro/offline-update-package"
STYLE = """
/* ── AnduinOS Glass Card v1.3 — Obsidian Tier (Single-Page Pro Utility) ── */
window.offline-updater {
  --headerbar-bg-color: transparent;
  --headerbar-backdrop-color: transparent;
  --headerbar-shade-color: transparent;
  --headerbar-border-color: transparent;
  --view-bg-color: transparent;
  --card-shade-color: transparent;
}
window.offline-updater headerbar {
  background: transparent;
  box-shadow: none;
}

/* Obsidian Dark (Glass Card v1.2: 5% surface / 9% border / 25% top glint) */
window.offline-updater.ou-dark {
  background-image:
    radial-gradient(ellipse 68% 52% at 62% 22%, color-mix(in srgb, #c8a252 13%, transparent) 0%, transparent 72%),
    linear-gradient(220deg, color-mix(in srgb, #446292 26%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #171d2a 0%, #111621 56%, #0c1018 100%);
  --ou-surface: rgb(255 255 255 / 5%);
  --ou-surface-hover: rgb(255 255 255 / 9%);
  --ou-border: rgb(255 255 255 / 9%);
  --ou-border-gold: rgba(212, 178, 106, 0.34);
  --ou-glint: inset 0 1px 0 rgb(255 255 255 / 25%);
  --ou-btn-sec-bg: rgb(255 255 255 / 8%);
  --ou-btn-sec-border: rgb(255 255 255 / 16%);
  --ou-well-bg: rgb(0 0 0 / 26%);
  --ou-well-border: rgb(255 255 255 / 9%);
  --ou-gold-fg: #e9cf93;
  --ou-gold-bg: rgba(212, 178, 106, 0.16);
  --ou-gold-border: rgba(212, 178, 106, 0.42);
}

/* Obsidian Light (Glass Card v1.2: 78% surface / 8% border / 14% elevation + 92% glint) */
window.offline-updater.ou-light {
  background-image:
    radial-gradient(ellipse 68% 52% at 62% 20%, color-mix(in srgb, #d4b26a 15%, transparent) 0%, transparent 72%),
    linear-gradient(220deg, color-mix(in srgb, #cbd6e8 22%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #f3f1ec 0%, #f6f6f8 100%);
  --ou-surface: rgb(255 255 255 / 78%);
  --ou-surface-hover: rgb(255 255 255 / 94%);
  --ou-border: rgb(15 23 42 / 8%);
  --ou-border-gold: rgba(154, 117, 42, 0.36);
  --ou-glint: 0 1px 3px rgb(15 23 42 / 14%), inset 0 1px 0 rgb(255 255 255 / 92%);
  --ou-btn-sec-bg: rgb(255 255 255 / 86%);
  --ou-btn-sec-border: rgb(15 23 42 / 12%);
  --ou-well-bg: rgb(15 23 42 / 4%);
  --ou-well-border: rgb(15 23 42 / 9%);
  --ou-gold-fg: #7c5b16;
  --ou-gold-bg: rgba(176, 132, 42, 0.13);
  --ou-gold-border: rgba(154, 117, 42, 0.40);
}

/* Header Brand & PRO Badge */
.offline-updater .ou-header-title {
  font-size: 14.5px;
  font-weight: 700;
}
.offline-updater .ou-pro-tag {
  font-size: 10.5px;
  font-weight: 800;
  letter-spacing: 0.08em;
  padding: 2px 8px;
  border-radius: 999px;
  background-color: var(--ou-gold-bg);
  border: 1px solid var(--ou-gold-border);
  color: var(--ou-gold-fg);
}

/* Typography & Hero Glass Emblem (styled directly on Gtk.Image.result-icon) */
.offline-updater .title-1 {
  font-size: 27px;
  font-weight: 800;
  letter-spacing: -0.35px;
}
.offline-updater image.result-icon {
  padding: 18px;
  border-radius: 20px;
  background-color: var(--ou-surface);
  border: 1px solid var(--ou-border-gold);
  box-shadow: var(--ou-glint);
  transition: border-color 160ms ease, background-color 160ms ease;
}
.offline-updater.ou-drag-over image.result-icon {
  background-color: var(--ou-gold-bg);
  border-color: var(--ou-gold-border);
}
.offline-updater image.result-icon.accent {
  color: var(--ou-gold-fg);
}
.offline-updater image.result-icon.success {
  color: #57e389;
  border-color: rgba(46, 194, 126, 0.36);
}
.offline-updater.ou-light image.result-icon.success {
  color: #15803d;
  border-color: rgba(22, 163, 74, 0.34);
}
.offline-updater image.result-icon.warning {
  color: @warning_color;
  border-color: alpha(@warning_color, 0.38);
}
.offline-updater image.result-icon.error {
  color: @error_color;
  border-color: alpha(@error_color, 0.38);
}

/* Glass Cards & Adw.PreferencesGroup */
.offline-updater .ou-version-card,
.offline-updater .ou-benefit-card,
.offline-updater preferencesgroup list.boxed-list {
  background-color: var(--ou-surface);
  border: 1px solid var(--ou-border);
  box-shadow: var(--ou-glint);
  border-radius: 14px;
}
.offline-updater .ou-version-card {
  padding: 10px 14px;
}
.offline-updater .ou-version-card.is-target {
  border-color: var(--ou-border-gold);
}
.offline-updater .ou-version-arrow {
  color: var(--ou-gold-fg);
  opacity: 0.85;
}
.offline-updater .ou-benefit-card {
  padding: 14px 20px;
  margin-top: 20px;
}
.offline-updater preferencesgroup list.boxed-list > row {
  background-color: transparent;
  min-height: 44px;
}

/* Pills, Buttons, ProgressBar & Technical Details */
.offline-updater .ou-pill-success {
  border-radius: 999px;
  padding: 3px 10px;
  font-size: 11.5px;
  font-weight: 700;
  background-color: rgba(46, 194, 126, 0.16);
  color: #57e389;
}
.offline-updater.ou-light .ou-pill-success {
  background-color: rgba(22, 163, 74, 0.12);
  color: #15803d;
}
.offline-updater button.large-button {
  padding: 11px 30px;
  font-size: 14px;
  font-weight: 700;
}
.offline-updater button.ou-btn-secondary {
  background-color: var(--ou-btn-sec-bg);
  border: 1px solid var(--ou-btn-sec-border);
  padding: 7px 20px;
  font-weight: 600;
}
.offline-updater button.ou-btn-secondary:hover {
  background-color: var(--ou-surface-hover);
}
.offline-updater progressbar trough {
  min-height: 10px;
  border-radius: 999px;
  background-color: var(--ou-well-bg);
  border: 1px solid var(--ou-well-border);
}
.offline-updater progressbar progress {
  min-height: 10px;
  border-radius: 999px;
}
.offline-updater expander > title {
  padding: 6px 10px;
  border-radius: 10px;
}
.offline-updater .ou-code-block {
  background-color: var(--ou-well-bg);
  border: 1px solid var(--ou-well-border);
  border-radius: 10px;
  padding: 12px 14px;
}
.offline-updater .ou-footer-bar {
  opacity: 0.68;
}
"""
SOURCE_LOCALES = Path(__file__).resolve().parents[2] / "locale"
_ = gettext.translation("anduinos-offline-updater",
                        localedir=str(SOURCE_LOCALES) if SOURCE_LOCALES.is_dir() else "/usr/share/locale",
                        fallback=True).gettext


def text(value, *classes):
    widget = Gtk.Label(label=value, wrap=True, justify=Gtk.Justification.CENTER)
    for name in classes:
        widget.add_css_class(name)
    return widget


class UpdateWindow(Adw.ApplicationWindow):
    def __init__(self, application, *, bypass_payment=False):
        super().__init__(application=application, title=_("Offline Updater"),
                         default_width=740, default_height=790)
        self.add_css_class("offline-updater")
        self.bypass_payment = bool(bypass_payment)
        self.busy = False
        self.closed = False
        self.report = None
        self.file = None
        self.job = None
        self.poll_source = None
        self.command_pending = False
        self.cache = Path(GLib.get_user_cache_dir()) / "anduinos-offline-updater"
        self._style_manager = Adw.StyleManager.get_default()
        self._style_handler_id = self._style_manager.connect("notify::dark", self._sync_theme_class)
        self._sync_theme_class()
        self.connect("close-request", self.on_close)
        self.connect("destroy", self._on_destroy)
        toolbar = Adw.ToolbarView()
        self.set_content(toolbar)
        header = Adw.HeaderBar()
        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.CENTER)
        title_label = Gtk.Label(label=_("Offline Updater"))
        title_label.add_css_class("ou-header-title")
        pro_badge = Gtk.Label(label="PRO", valign=Gtk.Align.CENTER)
        pro_badge.add_css_class("ou-pro-tag")
        title_box.append(title_label)
        title_box.append(pro_badge)
        header.set_title_widget(title_box)
        self.back = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text=_("Choose another file"))
        self.back.connect("clicked", lambda *_: self.home())
        header.pack_start(self.back)
        toolbar.add_top_bar(header)
        self.scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        toolbar.set_content(self.scroller)
        self.clamp = Adw.Clamp(maximum_size=580, tightening_threshold=580)
        self.clamp.set_margin_start(24)
        self.clamp.set_margin_end(24)
        self.scroller.set_child(self.clamp)
        footer = text(_("Keep an independent backup of important files."), "caption", "dim-label", "ou-footer-bar")
        footer.set_margin_start(24)
        footer.set_margin_end(24)
        footer.set_margin_top(10)
        footer.set_margin_bottom(16)
        toolbar.add_bottom_bar(footer)
        self.footer = footer
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", self.on_drop)
        drop.connect("enter", self._on_drag_enter)
        drop.connect("leave", self._on_drag_leave)
        self.add_controller(drop)
        self.open_updater()

    def _sync_theme_class(self, *_args):
        is_dark = self._style_manager.get_dark()
        if is_dark:
            self.add_css_class("ou-dark")
            self.remove_css_class("ou-light")
        else:
            self.add_css_class("ou-light")
            self.remove_css_class("ou-dark")

    def _on_destroy(self, *_args):
        if self._style_handler_id:
            self._style_manager.disconnect(self._style_handler_id)
            self._style_handler_id = 0

    def _on_drag_enter(self, *_args):
        self.add_css_class("ou-drag-over")
        return Gdk.DragAction.COPY

    def _on_drag_leave(self, *_args):
        self.remove_css_class("ou-drag-over")

    def _pro_ok(self):
        return is_pro_activated(bypass_payment=self.bypass_payment) if self.bypass_payment else is_pro_activated()

    def open_updater(self, *_args):
        if not self._pro_ok():
            self.show_pro_required()
            return
        try:
            # Older clients saved the last job in the user's persistent state.
            old_bookmark = Path(GLib.get_user_state_dir()) / "anduinos-offline-updater" / "job.json"
            old_bookmark.unlink(missing_ok=True)
            if not (jobs.needs_cleanup(self.cache) or jobs.needs_cleanup(jobs.ROOT)):
                self.busy = False
                self.home()
                return
        except OSError as error:
            self.opened(None, str(error))
            return
        self.busy = True
        self.back.set_visible(False)
        self.page(_("Removing the imported file…"))
        self.command(["cleanup"], self.opened)

    def opened(self, _report, error):
        self.busy = False
        if error:
            self.busy = True
            self.back.set_visible(False)
            self.page(_("Removing the imported file…"), error)
            self.button(_("Continue"), self.open_updater, True)
            self.button(_("Close"), lambda *_: self.close())
        else:
            self.home()

    def page(self, title, description=None, icon=None, icon_class="accent"):
        self.progress_bar = None
        self.footer.set_visible(True)
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                               valign=Gtk.Align.CENTER, vexpand=True)
        self.content.set_margin_top(10)
        self.content.set_margin_bottom(16)
        self.clamp.set_child(self.content)
        self.scroller.get_vadjustment().set_value(0)
        if icon:
            image = Gtk.Image.new_from_icon_name(icon)
            image.set_pixel_size(40)
            image.set_halign(Gtk.Align.CENTER)
            image.add_css_class("result-icon")
            image.add_css_class(icon_class)
            image.set_margin_bottom(6)
            self.content.append(image)
        self.content.append(text(title, "title-1"))
        if description:
            self.content.append(text(description, "dim-label"))

    def show_pro_required(self):
        self.busy = False
        self.report = None
        self.back.set_visible(False)
        self.page(
            _("AnduinOS 2 Pro Required"),
            _("Offline Updater is only available on an activated AnduinOS 2 Pro system. Open About AnduinOS to activate your license."),
            "changes-prevent-symbolic",
            "warning",
        )
        self.footer.set_visible(False)
        self.button(_("Open About AnduinOS"), self.open_about_anduinos, True)
        self.button(_("Check Again"), self.open_updater)

    def open_about_anduinos(self, *_args):
        try:
            Gio.Subprocess.new(["aosver"], Gio.SubprocessFlags.NONE)
        except GLib.Error:
            pass

    def home(self):
        if self.busy or self.job:
            return
        if not self._pro_ok():
            self.show_pro_required()
            return
        self.report = None
        self.back.set_visible(False)
        self.page(_("Update from a file"),
                  _("Choose an AnduinOS update package.\nNo internet connection needed to check the file."),
                  "folder-download-symbolic")
        choose = Gtk.Button(label=_("Choose Update File"), halign=Gtk.Align.CENTER)
        choose.add_css_class("suggested-action")
        choose.add_css_class("pill")
        choose.add_css_class("large-button")
        choose.set_margin_top(12)
        choose.connect("clicked", self.choose_file)
        self.content.append(choose)
        self.content.append(text(_("or drop an .atgz file here"), "caption", "dim-label"))
        benefit_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        benefit_card.add_css_class("ou-benefit-card")
        notice = text(_("Official .atgz update packages are a paid AnduinOS 2 Pro benefit."), "caption", "dim-label")
        benefit_card.append(notice)
        self.package_link = Gtk.LinkButton.new_with_label(PRO_PACKAGES_URL, _("Get updates from your Pro benefits center"))
        self.package_link.set_halign(Gtk.Align.CENTER)
        self.package_link.get_child().set_wrap(True)
        self.package_link.get_child().set_justify(Gtk.Justification.CENTER)
        self.package_link.connect("activate-link", self.open_packages)
        benefit_card.append(self.package_link)
        self.content.append(benefit_card)

    def open_packages(self, *_):
        launcher = Gtk.UriLauncher.new(PRO_PACKAGES_URL)
        launcher.launch(self, None, self.link_opened)
        return True

    def link_opened(self, launcher, result):
        try:
            launcher.launch_finish(result)
        except GLib.Error:
            if not self.closed:
                dialog = Adw.AlertDialog(heading=_("Could not open the website"), body=PRO_PACKAGES_URL)
                dialog.add_response("close", _("Close"))
                dialog.present(self)

    def choose_file(self, *_args):
        if self.busy or not self._pro_ok():
            return
        filters = Gio.ListStore.new(Gtk.FileFilter)
        file_filter = Gtk.FileFilter(name=_("AnduinOS update packages"))
        file_filter.add_pattern("*.atgz")
        filters.append(file_filter)
        dialog = Gtk.FileDialog(title=_("Choose Update File"), filters=filters, modal=True)
        dialog.open(self, None, self.file_chosen)

    def file_chosen(self, dialog, result):
        try:
            file = dialog.open_finish(result)
        except GLib.Error as error:
            if not error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED) and not self.closed:
                self.error(_("Could not open the file"))
            return
        if not self.closed:
            self.inspect_files([file])

    def on_drop(self, _target, value, _x, _y):
        self.remove_css_class("ou-drag-over")
        return self.inspect_files(value.get_files())

    def inspect_files(self, files):
        if self.busy or self.closed or self.job or not self._pro_ok():
            return False
        if len(files) != 1 or not files[0].is_native() or not files[0].get_path():
            self.error(_("Choose one local .atgz file."))
            return False
        file = Path(files[0].get_path())
        if file.suffix.lower() != ".atgz" or not file.is_file():
            self.error(_("Choose one local .atgz file."))
            return False
        self.busy = True
        self.back.set_visible(False)
        self.page(_("Checking your update…"), _("Verifying the signature and checking your system. This may take a few minutes."))
        spinner = Gtk.Spinner(spinning=True, halign=Gtk.Align.CENTER, width_request=40, height_request=40)
        self.content.append(spinner)
        # A separate process isolates python-apt's global configuration from GTK.
        # Nothing is elevated, and the child uses only the existing read-only CLI.
        app = self.get_application()
        try:
            self.cache.mkdir(mode=0o700, parents=True, exist_ok=True)
            jobs.clean_previous_boot(self.cache, jobs.PREVIEW_NAME, os.getuid())
            inspect_argv = [sys.executable, "-m", "anduinos_offline_updater.cli"]
            if self.bypass_payment:
                inspect_argv.append("--bypass-payment")
            inspect_argv.extend(["inspect", str(file), "--work-directory", str(self.cache), "--json"])
            process = Gio.Subprocess.new(
                inspect_argv,
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE)
        except (OSError, ValueError, GLib.Error) as error:
            self.busy = False
            self.error(str(error))
            return False
        # Let verification clean its temporary files even if the window closes.
        app.hold()
        process.communicate_utf8_async(None, None, self.inspected, (app, file))
        return True

    def inspected(self, process, result, data):
        app, file = data
        self.busy = False
        try:
            _communicated, output, _stderr = process.communicate_utf8_finish(result)
            if not process.get_if_exited() or process.get_exit_status() not in (0, 2):
                raise ValueError(_("The update could not be checked. Try choosing the file again."))
            report = json.loads(output)
            if report.get("read_only") is not True or report.get("can_install") is not False:
                raise ValueError(_("The update could not be checked. Try choosing the file again."))
            if not self.closed:
                self.show_report(file, report)
        except (GLib.Error, ValueError, TypeError, KeyError, AttributeError) as error:
            if not self.closed:
                self.error(str(error))
        finally:
            app.release()

    def error(self, reason):
        self.report = None
        self.back.set_visible(True)
        self.page(_("Cannot preview this update"), _("No system packages were changed."), "dialog-warning-symbolic", "warning")
        # Treat bundle filenames and verifier diagnostics as plain text, never markup.
        detail = text(reason, "dim-label")
        detail.set_selectable(True)
        self.content.append(detail)
        self.button(_("Choose another file"), self.choose_file, True)
        self.button(_("Close"), lambda *_: self.close())

    def package_information(self, file, report):
        bundle = report.get("bundle", {})
        system = report.get("current_system", {})
        versions = Gtk.Box(spacing=12)
        size_group = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        cards = [
            (_("This computer"), report.get("current_version"), system, False),
            (_("Update package"), report["target_version"], bundle, True),
        ]
        for idx, (caption, version, information, is_target) in enumerate(cards):
            if idx == 1:
                arrow = Gtk.Image.new_from_icon_name("go-next-symbolic")
                arrow.set_pixel_size(20)
                arrow.set_valign(Gtk.Align.CENTER)
                arrow.add_css_class("ou-version-arrow")
                versions.append(arrow)
            column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True)
            column.add_css_class("ou-version-card")
            if is_target:
                column.add_css_class("is-target")
            column.append(text(caption, "caption", "dim-label"))
            column.append(text(version or _("Unknown"), "title-1"))
            if bundle:
                column.append(text(" · ".join(information.get(key) or _("Unknown")
                                              for key in ("suite", "architecture")), "caption", "dim-label"))
            size_group.add_widget(column)
            versions.append(column)
        self.content.append(versions)
        name = text(file.name, "caption", "dim-label")
        name.set_wrap(False)
        name.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        name.set_tooltip_text(file.name)
        name.set_selectable(True)
        self.content.append(name)
        if not bundle or report.get("verification") != "verified":
            return
        group = Adw.PreferencesGroup()
        built = datetime.fromisoformat(bundle["created_utc"]).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")
        for title, value, is_verified in ((_("Built (UTC)"), built, False),
                                          (_("File size"), GLib.format_size(report["archive_bytes"]), False),
                                          (_("Signature"), _("Verified"), True)):
            row = Adw.ActionRow(title=title)
            if is_verified:
                suffix = text(value, "ou-pill-success")
                suffix.set_valign(Gtk.Align.CENTER)
            else:
                suffix = text(value, "dim-label")
            suffix.set_wrap(False)
            row.add_suffix(suffix)
            group.add(row)
        self.content.append(group)

    def incompatibility(self, report):
        system = report.get("current_system", {})
        messages = {
            "downgrade": _("Your system is newer than this update. Choose an update for {version} or later.").format(
                version=report.get("current_version") or _("Unknown")),
            "architecture": _("This package is for a different architecture. Choose a package for {architecture}.").format(
                architecture=system.get("architecture") or _("Unknown")),
            "suite": _("This package is for a different system branch. Choose an update for {suite}.").format(
                suite=system.get("suite") or _("Unknown")),
            "release-line": _("This package is for a different AnduinOS series. Choose an update for your system version."),
            "system": _("This update requires AnduinOS."),
            "system-version": _("The current system version could not be determined. Check your system before updating."),
        }
        issues = report.get("compatibility_issues", [])
        if "system" in issues:
            issues = ["system"]
        elif "suite" in issues or "release-line" in issues:
            # A different OS series is not a same-series downgrade. Avoid
            # repeating that mismatch three ways in the primary explanation.
            issues = [code for code in issues if code != "downgrade" and
                      not (code == "release-line" and "suite" in issues)]
        return "\n".join(messages[code] for code in issues if code in messages) or "\n".join(report.get("blockers", []))

    def show_report(self, file, report):
        state = report["state"]
        if state == "blocked" and report.get("verification") != "verified":
            self.error("\n".join(report.get("blockers", [])))
            self.content.prepend(text(_("This file has not passed verification."), "dim-label"))
            return
        headings = {"update-available": _("Review your update"),
                    "already-installed": _("You already have this update"),
                    "updater-update-required": _("A newer updater is required"),
                    "blocked": _("Cannot install this update"),
                    "foreign-removal-required": _("Some software must be removed to continue")}
        if state not in headings:
            raise ValueError(_("The update could not be checked. Try choosing the file again."))
        self.report = report
        self.file = file
        self.back.set_visible(not self.job)
        self.page(headings[state])
        if state == "blocked":
            self.content.append(text(self.incompatibility(report), "dim-label"))
        self.package_information(file, report)
        if report.get("foreign_removals"):
            self.content.append(text(
                _("This update cannot update the following software for another architecture. Removing it may affect your applications or development tools."),
                "warning"))
            removals = Adw.PreferencesGroup(title=_("Packages to remove"))
            for package in report["foreign_removals"]:
                removals.add(Adw.ActionRow(title=package["name"] + ":" + package["architecture"],
                                          subtitle=package["before"]))
            self.content.append(removals)
        if state == "foreign-removal-required":
            self.button(_("Review removal and update"), self.prepare, True)
            self.button(_("Cancel"), lambda *_: self.home())
            self.details(report)
            return
        if state == "blocked":
            self.button(_("Choose another file"), self.choose_file, True)
            self.button(_("Close"), lambda *_: self.close())
            self.details(report)
            return
        changes = sum(len(stage["changes"]) for stage in report["stages"])
        space = report["space"]
        group = Adw.PreferencesGroup()
        snapshot = report.get("snapshot", {}).get("state")
        snapshot_text = {"disabled": _("Disabled"), "unavailable": _("Unavailable")}.get(snapshot, _("Check required"))
        def size(key):
            value = space.get(key)
            return GLib.format_size(value) if isinstance(value, int) and value >= 0 else _("Unknown")
        for title, value in ((_("Package changes"), str(changes)),
                             (_("Temporary storage"), size("staging_bytes")),
                             (_("Package expansion estimate"), size("package_expansion_upper_estimate_bytes")),
                             (_("System snapshot"), snapshot_text)):
            row = Adw.ActionRow(title=title)
            suffix = text(value, "dim-label")
            suffix.set_wrap(False)
            row.add_suffix(suffix)
            group.add(row)
        self.content.append(group)
        self.content.append(text(_("Installation space and snapshot availability must be checked again before installing."), "caption", "dim-label"))
        if state != "already-installed" and not self.job:
            self.button(_("Continue"), self.prepare, True)
        self.details(report)

    def button(self, label, callback, primary=False):
        button = Gtk.Button(label=label, halign=Gtk.Align.CENTER)
        button.add_css_class("pill")
        if primary:
            button.add_css_class("suggested-action")
            button.add_css_class("large-button")
        else:
            button.add_css_class("ou-btn-secondary")
        button.connect("clicked", callback)
        self.content.append(button)
        return button

    def command(self, arguments, callback):
        # GTK stays responsive while the foreground CLI waits for its authorized helper.
        if self.command_pending:
            return
        app = self.get_application()
        try:
            cmd_argv = [sys.executable, "-m", "anduinos_offline_updater.cli"]
            if self.bypass_payment:
                cmd_argv.append("--bypass-payment")
            cmd_argv.extend(arguments)
            process = Gio.Subprocess.new(
                cmd_argv,
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE)
        except GLib.Error as error:
            callback(None, str(error))
            return
        app.hold()
        self.command_pending = True
        def finished(child, result):
            self.command_pending = False
            try:
                _ok, output, _stderr = child.communicate_utf8_finish(result)
                if not child.get_if_exited() or child.get_exit_status() != 0:
                    try:
                        failure = json.loads(output)
                        message = failure.get("error") or "; ".join(failure.get("blockers", []))
                    except (ValueError, AttributeError, TypeError):
                        message = ""
                    raise ValueError(message or _("The request did not complete. Authorization may have been cancelled."))
                report = json.loads(output)
                if not isinstance(report, dict):
                    raise ValueError(_("Unexpected update response."))
            except (GLib.Error, ValueError, TypeError) as error:
                callback(None, str(error))
            else:
                callback(report, None)
            finally:
                app.release()
        process.communicate_utf8_async(None, None, finished)

    def prepare(self, *_args):
        if not self._pro_ok():
            self.show_pro_required()
            return
        if (self.busy or self.job or not self.file or not self.report or
                self.report["state"] not in ("update-available", "updater-update-required", "foreign-removal-required")):
            return
        self.busy = True
        self.back.set_visible(False)
        self.page(_("Preparing your update…"),
                  _("Authorize importing the file and checking the installation plan. No packages are installed yet."))
        self.content.append(Gtk.Spinner(spinning=True, halign=Gtk.Align.CENTER))
        arguments = ["prepare", str(self.file)]
        if self.report.get("foreign_removals"):
            arguments.append("--allow-foreign-removals")
        self.command(arguments, self.prepared)

    def prepared(self, report, error):
        self.busy = False
        if error:
            if not self.closed:
                self.error(error)
            return
        self.job = report["job_id"]
        if not self.closed:
            self.show_job(report)

    def start_update(self, *_args):
        if not self._pro_ok():
            self.show_pro_required()
            return
        if self.busy or not self.job or not self.report:
            return
        if self.report.get("foreign_removals"):
            packages = "\n".join(p["name"] + ":" + p["architecture"]
                                  for p in self.report["foreign_removals"])
            dialog = Adw.AlertDialog(
                heading=_("Remove the listed software and update?"),
                body=_("These packages will be removed. Applications or development tools that depend on them may stop working."))
            package_list = Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_height=64,
                max_content_height=240, propagate_natural_height=True)
            package_list.set_child(text(packages))
            dialog.set_extra_child(package_list)
            dialog.add_response("cancel", _("Cancel"))
            dialog.add_response("remove", _("Remove and update"))
            dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")
            dialog.connect("response", lambda _dialog, response: self.start_confirmed() if response == "remove" else None)
            dialog.present(self)
            return
        self.start_confirmed()

    def start_confirmed(self):
        if self.busy or not self.job or not self.report:
            return
        self.busy = True
        self.show_job({"state": "queued"})
        self.command(["install", self.job, "--confirm-plan", self.plan_hash], self.started)

    def started(self, report, error):
        if self.closed:
            return
        if error:
            try:
                report = jobs.status(self.job, os.getuid())
            except (OSError, ValueError):
                report = None
            if not report or report.get("state") not in jobs.TERMINAL | {"prepared"}:
                report = {"state": "interrupted", "error": error}
        self.show_job(report)
        if error:
            self.content.append(text(error, "dim-label"))

    def poll_job(self):
        self.poll_source = None
        if not self.closed and self.command_pending:
            try:
                report = jobs.status(self.job, os.getuid())
            except (ValueError, OSError):
                report = {}
            if report.get("state") in {"queued", "checking", "installing", "handoff"}:
                self.show_job(report)
            else:
                self.poll_source = GLib.timeout_add_seconds(1, self.poll_job)
        return GLib.SOURCE_REMOVE

    def discard(self, *_args):
        if self.busy or not self.job:
            return
        self.busy = True
        self.page(_("Removing the imported file…"))
        self.command(["discard", self.job], self.discarded)

    def discarded(self, report, error):
        self.busy = False
        if error:
            if not self.closed:
                self.started(None, error)
            return
        self.job = None
        if not self.closed:
            self.home()

    def show_job(self, report):
        if self.closed:
            return
        if self.poll_source:
            GLib.source_remove(self.poll_source)
            self.poll_source = None
        self.back.set_visible(False)
        state = report["state"]
        self.busy = state not in {"prepared", "complete", "already-installed", "blocked", "partial", "failed", "interrupted"}
        if state == "prepared":
            preview = report.get("preview")
            if not preview:
                self.page(_("This update needs review"),
                          _("Use the command line to review this older update session, or remove its imported file and choose it again."))
            else:
                self.plan_hash = report["plan_sha256"]
                self.show_report(self.file or Path("bundle.atgz"), preview)
                self.back.set_visible(False)
                if report.get("confirmation_required"):
                    self.content.prepend(text(_("The updater has been upgraded. Review and confirm the remaining update."), "accent"))
                if preview["state"] != "already-installed":
                    self.button(_("Start Update"), self.start_update, True)
                    self.content.append(text(_("Keep this window open until the update finishes."), "caption", "dim-label"))
            self.button(_("Remove Imported File"), self.discard)
            return
        if self.busy:
            title = _("Installing your update…") if state == "installing" else _("Checking the installation…")
            if state == "handoff":
                title = _("Restarting the updater…")
            if self.progress_bar is None:
                self.page(title, _("Keep this window open until the update finishes."))
                self.progress_bar = Gtk.ProgressBar(show_text=True)
                self.content.append(self.progress_bar)
                self.package_status = text("", "dim-label")
                self.content.append(self.package_status)
                self.job_detail = self.details(report)
            else:
                self.content.get_first_child().set_label(title)
            progress = report.get("progress") or {}
            bar = self.progress_bar
            if state == "installing" and progress.get("phase") == "dpkg":
                percent = max(0, min(float(progress.get("percent", 0)), 100))
                bar.set_fraction(percent / 100)
                bar.set_text(_("Stage {current} of {total}").format(current=report.get("stage", 1), total=report.get("stage_count", 1)))
            else:
                bar.set_text(_("Working…"))
                bar.pulse()
            self.package_status.set_label(progress.get("package", ""))
            self.job_detail.set_label(json.dumps(report, indent=2, ensure_ascii=False))
            self.poll_source = GLib.timeout_add_seconds(1, self.poll_job)
            return
        success = state in {"complete", "already-installed"}
        blocked = state == "blocked"
        self.page(_("Update complete") if state == "complete" else
                  _("You already have this update") if success else
                  _("Update could not start") if blocked else _("Update failed"),
                  icon="object-select-symbolic" if success else
                  "dialog-warning-symbolic" if blocked else "dialog-error-symbolic",
                  icon_class="success" if success else "warning" if blocked else "error")
        self.footer.set_visible(False)
        source, target = report.get("source_version"), report.get("target_version")
        if source and target and state != "already-installed":
            summary = (_("AnduinOS {source} → {target}") if success else
                       _("Planned update: {source} → {target}")).format(source=source, target=target)
            self.content.append(text(summary, "title-2"))
        elif target:
            self.content.append(text(_("AnduinOS {version}").format(version=target), "title-2"))
        next_step = (_("Restart your computer to finish applying the update.") if report.get("reboot_required") else
                     _("You can keep using your computer.")) if success else _("Check the details before trying again.")
        self.content.append(text(next_step, "dim-label"))
        self.button(_("Done") if success else _("Close"), lambda *_: self.close(), True)
        self.details(report, cleanup=True)

    def details(self, report, cleanup=False):
        details = Gtk.Expander(label=_("Technical details"))
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        content.set_margin_top(10)
        detail = Gtk.Label(label=json.dumps(report, indent=2, ensure_ascii=False),
                           wrap=True, selectable=True, xalign=0)
        detail.add_css_class("monospace")
        detail.add_css_class("caption")
        detail.add_css_class("ou-code-block")
        content.append(detail)
        if cleanup:
            button = Gtk.Button(label=_("Remove Imported File"), halign=Gtk.Align.CENTER)
            button.add_css_class("pill")
            button.add_css_class("ou-btn-secondary")
            button.connect("clicked", self.discard)
            content.append(button)
            content.append(text(_("This removes the imported copy and job history, not your original download."), "caption", "dim-label"))
        details.set_child(content)
        self.content.append(details)
        return detail

    def on_close(self, *_):
        if self.command_pending:
            return True
        self.closed = True
        if self.poll_source:
            GLib.source_remove(self.poll_source)
            self.poll_source = None
        return False


class Application(Adw.Application):
    def __init__(self, *, bypass_payment=False):
        self.bypass_payment = bool(bypass_payment)
        flags = (
            Gio.ApplicationFlags.NON_UNIQUE
            if self.bypass_payment
            else Gio.ApplicationFlags.FLAGS_NONE
        )
        super().__init__(application_id="com.anduinos.offlineupdater", flags=flags)

    def do_startup(self):
        Adw.Application.do_startup(self)
        css = Gtk.CssProvider()
        css.load_from_data(STYLE.encode())
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self):
        window = self.get_active_window() or UpdateWindow(self, bypass_payment=self.bypass_payment)
        window.present()


def main(*, bypass_payment=False):
    return Application(bypass_payment=bypass_payment).run([])
