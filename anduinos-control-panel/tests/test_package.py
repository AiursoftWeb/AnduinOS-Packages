import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from anduinos_control_panel import app


class PackageTests(unittest.TestCase):
    def test_boot_policy_module_and_grub_compatibility_contract_are_packaged(self):
        package = ET.parse(ROOT / "anduinos-control-panel.aosproj")
        deps = {
            node.attrib.get("Include", "")
            for node in package.findall(".//Dependency")
        }
        # Control Panel must upgrade cleanly on both anduinos-grub and stock
        # Ubuntu GRUB: depend on grub2-common (provided by both) and enforce
        # lockstep upgrades for anduinos-grub users via Breaks rather than a
        # hard Dependency on anduinos-grub.
        self.assertIn("grub2-common", deps)
        self.assertFalse(
            any(dep.startswith("anduinos-grub") for dep in deps),
            f"anduinos-control-panel must not hard-depend on anduinos-grub: {deps}",
        )
        breaks = [
            (node.text or "").strip()
            for node in package.findall(".//Breaks")
        ]
        self.assertIn("anduinos-grub (<< 2.1.0-9)", breaks)

        grub_package = ET.parse(ROOT.parent / "anduinos-grub/anduinos-grub.aosproj")
        grub_provides = [
            (node.text or "")
            for node in grub_package.findall(".//Provides")
        ]
        self.assertTrue(grub_provides)
        for provides in grub_provides:
            self.assertIn("grub2-common", {p.strip() for p in provides.split(",")})
        grub_breaks = [
            (node.text or "").strip()
            for node in grub_package.findall(".//Breaks")
        ]
        self.assertIn("anduinos-control-panel (<< 2.1.0-12)", grub_breaks)

        boot_policy_include = package.find(
            ".//IncludeFile[@Include='../lib/boot_policy.py']"
        )
        self.assertIsNotNone(boot_policy_include)
        self.assertEqual(
            boot_policy_include.attrib.get("Target"),
            "/usr/lib/python3/dist-packages/anduinos_control_panel/_boot_policy.py",
        )

    def test_prediction_package_is_optional_and_shared_settings_are_shipped(self):
        package = ET.parse(ROOT / 'anduinos-control-panel.aosproj')
        self.assertIsNotNone(package.find(".//Recommend[@Include='anduinos-bash-guess-command']"))
        self.assertIsNone(package.find(".//Dependency[@Include='anduinos-bash-guess-command']"))
        self.assertIsNotNone(package.find(".//IncludeFile[@Include='../lib/bash_prediction_settings.py']"))
        topic = app.get_topic('ai.bash-predictions')
        self.assertEqual(topic.handler, 'bash-predictions')

    def test_python_sources_compile_without_cache_files(self):
        for source in [
            ROOT / "src/anduinos-control-panel",
            ROOT / "src/anduinos-control-panel-search-provider",
            *sorted((ROOT / "src/anduinos_control_panel").glob("*.py")),
        ]:
            compile(source.read_text(), str(source), "exec")

    def test_polkit_authorizes_the_helper_used_by_the_client_without_gui_environment(self):
        policy = ET.parse(ROOT / "data/com.anduinos.ControlPanel.policy")
        paths = {
            node.text.strip()
            for node in policy.findall(".//annotate[@key='org.freedesktop.policykit.exec.path']")
        }
        self.assertEqual(paths, {
            app.BOOT_SETTINGS_HELPER,
            "/usr/libexec/anduinos-control-panel/software-source-helper",
            "/usr/libexec/anduinos-control-panel/wireless-region-helper",
            "/usr/libexec/anduinos-control-panel/gaming-helper",
        })
        self.assertFalse(policy.findall(".//annotate[@key='org.freedesktop.policykit.exec.allow_gui']"))

    def test_software_source_module_helper_and_icon_are_packaged(self):
        package = ET.parse(ROOT / "anduinos-control-panel.aosproj")
        includes = {
            node.attrib.get("Include")
            for node in package.findall(".//*[@Include]")
        }
        self.assertIn("src/anduinos_control_panel/software_sources.py", includes)
        self.assertIn("src/anduinos_control_panel/glass.py", includes)
        self.assertIn("scripts/software-source-helper", includes)
        self.assertTrue((ROOT / "resources/icons/yast-upgrade.svg").is_file())
        topic = app.get_topic("programs.software-source")
        self.assertEqual(topic.handler, "software-source")
        self.assertFalse(topic.command)

    def test_wireless_region_module_helper_and_optional_package_contract(self):
        package = ET.parse(ROOT / "anduinos-control-panel.aosproj")
        self.assertIsNotNone(package.find(".//Recommend[@Include='anduinos-network-tweaks']"))
        self.assertIsNone(package.find(".//Dependency[@Include='anduinos-network-tweaks']"))
        includes = {
            node.attrib.get("Include")
            for node in package.findall(".//*[@Include]")
        }
        self.assertIn("src/anduinos_control_panel/wireless_region.py", includes)
        self.assertIn("scripts/wireless-region-helper", includes)
        self.assertIn("src/anduinos_control_panel/gaming.py", includes)
        self.assertIn("scripts/gaming-helper", includes)
        topic = app.get_topic("network.wireless-region")
        self.assertIsNotNone(topic)
        self.assertEqual(topic.handler, "wireless-region")
        self.assertFalse(topic.command)
        gaming_topic = app.get_topic("compatibility.gaming")
        self.assertIsNotNone(gaming_topic)
        self.assertEqual(gaming_topic.handler, "gaming")
        self.assertFalse(gaming_topic.command)



    def test_store_dependency_allows_gnome_software_or_anduinos_app_center(self):
        package = ET.parse(ROOT / "anduinos-control-panel.aosproj")
        deps = {
            node.attrib.get("Include", "")
            for node in package.findall(".//Dependency")
        }
        self.assertIn("gnome-software | anduinos-app-center", deps)
        self.assertNotIn("gnome-software", deps)
        rec = package.find(".//Recommend[@Include='gnome-software']")
        self.assertIsNotNone(rec)
        condition = rec.attrib.get("Condition", "")
        self.assertIn("resolute-addon", condition)
        self.assertIn("stonking-addon", condition)

    def test_about_anduinos_depends_on_license_client_and_launches_aosver(self):
        package = ET.parse(ROOT / "anduinos-control-panel.aosproj")
        deps = {node.attrib.get("Include", "") for node in package.findall(".//Dependency")}
        self.assertTrue(any(dep.startswith("anduinos-about") for dep in deps))

        application = Mock()
        window = Mock(spec=app.ControlPanelWindow)
        application.get_active_window.return_value = window
        app.ControlPanelApplication._open_about_anduinos(application, Mock(), None)
        window._launch.assert_called_once_with(["aosver"])

        application.get_active_window.return_value = None
        with patch.object(app.Gio.Subprocess, "new") as spawn:
            app.ControlPanelApplication._open_about_anduinos(application, Mock(), None)
        spawn.assert_called_once_with(["aosver"], app.Gio.SubprocessFlags.NONE)


class LaunchTests(unittest.TestCase):
    def setUp(self):
        self.window = Mock()
        self.enterContext(patch.object(app, "_", side_effect=lambda text: text))

    def test_offline_update_entry_requires_pro_activation_and_package(self):
        self.window._activate_topic.side_effect = lambda identifier: (
            app.ControlPanelWindow._activate_topic(self.window, identifier)
        )
        for licensed in (False, True):
            for installed in (False, True):
                with self.subTest(licensed=licensed, installed=installed), \
                        patch.object(app, "is_system_licensed", return_value=licensed), \
                        patch.object(app, "package_installed", side_effect=lambda name: installed if name == "anduinos-offline-updater" else False), \
                        patch.object(app, "flatpak_installed", return_value=False), \
                        patch.object(app, "command_available", return_value=False):
                    self.window.reset_mock()
                    app.ControlPanelWindow._rebuild_categories(self.window)
                    actions = next(call.args[2] for call in self.window._append_category.call_args_list
                                   if call.args[0] == "System Components")
                    entries = [action for action in actions if action[0] == "Offline Update"]
                    if licensed and installed:
                        self.assertEqual(len(entries), 1)
                        entries[0][2]()
                        self.window._launch.assert_called_once_with(["anduinos-offline-updater", "gui"])
                    else:
                        self.assertEqual(entries, [])
                        app.ControlPanelWindow._activate_topic(self.window, "programs.offline-update")
                        self.window._launch.assert_not_called()
                        self.window._show_error.assert_called_once_with("Setting not found", "Offline Update")
                    self.window._offer_recommended_install.assert_not_called()

    def test_kiosk_mode_entry_requires_pro_activation_and_package_with_vendored_icon(self):
        package = ET.parse(ROOT / "anduinos-control-panel.aosproj")
        self.assertIsNone(package.find(".//Dependency[@Include='anduinos-kiosk']"))
        self.assertIsNone(package.find(".//Recommend[@Include='anduinos-kiosk']"))
        self.assertTrue((ROOT / "resources/icons/com.anduinos.Kiosk.svg").is_file())
        topic = app.get_topic("system.kiosk")
        self.assertIsNotNone(topic)
        self.assertEqual(topic.icon, "com.anduinos.Kiosk")

        self.window._activate_topic.side_effect = lambda identifier: (
            app.ControlPanelWindow._activate_topic(self.window, identifier)
        )
        for licensed in (False, True):
            for installed in (False, True):
                with self.subTest(licensed=licensed, installed=installed), \
                        patch.object(app, "is_system_licensed", return_value=licensed), \
                        patch.object(app, "package_installed", side_effect=lambda name: installed if name == "anduinos-kiosk" else False), \
                        patch.object(app, "flatpak_installed", return_value=False), \
                        patch.object(app, "command_available", return_value=False):
                    self.window.reset_mock()
                    app.ControlPanelWindow._rebuild_categories(self.window)
                    actions = next(
                        call.args[2]
                        for call in self.window._append_category.call_args_list
                        if call.args[0] == "System and Security"
                    )
                    entries = [action for action in actions if action[0] == "Kiosk Mode"]
                    if licensed and installed:
                        self.assertEqual(len(entries), 1)
                        self.assertEqual(
                            self.window._action_badges.get("Kiosk Mode"),
                            ("PRO", "cp-pill-pro"),
                        )
                        entries[0][2]()
                        self.window._launch.assert_called_once_with(["anduinos-kiosk", "gui"])
                    else:
                        self.assertEqual(entries, [])
                        app.ControlPanelWindow._activate_topic(self.window, "system.kiosk")
                        self.window._launch.assert_not_called()
                        self.window._show_error.assert_called_once_with("Setting not found", "Kiosk Mode")
                    self.window._offer_recommended_install.assert_not_called()

    def test_pro_disk_encryption_and_recovery_environment_require_pro_activation(self):
        self.window._activate_topic.side_effect = lambda identifier: (
            app.ControlPanelWindow._activate_topic(self.window, identifier)
        )
        self.window._backup_actions.side_effect = (
            lambda deja_dup_installed, *, pro_licensed=None: (
                app.ControlPanelWindow._backup_actions(
                    self.window,
                    deja_dup_installed,
                    pro_licensed=pro_licensed,
                )
            )
        )
        cases = (
            (
                "System and Security",
                "security.disk-encryption",
                "Disk Encryption",
                ["anduinos-driver-center", "--page", "encryption"],
            ),
            (
                "Backup and Recovery",
                "recovery.environment",
                "Recovery Environment",
                ["anduinos-driver-center", "--page", "recovery"],
            ),
        )
        for licensed in (False, True):
            with self.subTest(licensed=licensed), \
                    patch.object(app, "is_system_licensed", return_value=licensed), \
                    patch.object(app, "package_installed", return_value=False), \
                    patch.object(app, "flatpak_installed", return_value=False), \
                    patch.object(app, "command_available", return_value=False):
                self.window.reset_mock()
                app.ControlPanelWindow._rebuild_categories(self.window)
                for category_title, identifier, title, command in cases:
                    actions = next(
                        call.args[2]
                        for call in self.window._append_category.call_args_list
                        if call.args[0] == category_title
                    )
                    entries = [action for action in actions if action[0] == title]
                    if licensed:
                        self.assertEqual(len(entries), 1)
                        self.assertEqual(
                            self.window._action_badges.get(title),
                            ("PRO", "cp-pill-pro"),
                        )
                        self.window._launch.reset_mock()
                        self.window._show_error.reset_mock()
                        entries[0][2]()
                        self.window._launch.assert_called_once_with(command)
                        self.window._show_error.assert_not_called()
                    else:
                        self.assertEqual(entries, [])
                        self.window._launch.reset_mock()
                        self.window._show_error.reset_mock()
                        app.ControlPanelWindow._activate_topic(self.window, identifier)
                        self.window._launch.assert_not_called()
                        self.window._show_error.assert_called_once_with(
                            "Setting not found", title
                        )

    def test_launch_reports_failed_process_output_but_not_success(self):
        for successful, stdout, stderr, detail in (
            (True, "", "harmless warning", None),
            (False, "output details", "failure details", "failure details"),
            (False, "output details", "", "output details"),
            (False, "", "", "The application exited before it could be opened."),
        ):
            with self.subTest(successful=successful, stderr=stderr):
                self.window.reset_mock()
                process = Mock()
                process.get_successful.return_value = successful
                process.communicate_utf8_finish.return_value = (True, stdout, stderr)
                with patch.object(app.Gio.Subprocess, "new", return_value=process):
                    app.ControlPanelWindow._launch(self.window, ["test-app", "literal; argument"])
                callback = process.communicate_utf8_async.call_args.args[2]
                callback(process, Mock())
                if detail is None:
                    self.window._show_error.assert_not_called()
                else:
                    self.window._show_error.assert_called_once_with("Could not open this setting", detail)

    def test_launch_reports_spawn_and_async_transport_errors(self):
        error = app.GLib.Error("permission denied")
        for spawn_error in (False, True):
            with self.subTest(spawn_error=spawn_error):
                self.window.reset_mock()
                process = Mock()
                process.communicate_utf8_finish.side_effect = error
                with patch.object(app.Gio.Subprocess, "new", return_value=process,
                                  side_effect=error if spawn_error else None):
                    app.ControlPanelWindow._launch(self.window, ["test-app"])
                if not spawn_error:
                    process.communicate_utf8_async.call_args.args[2](process, Mock())
                self.assertIn("permission denied", self.window._show_error.call_args.args[1])

    def test_missing_optional_application_offers_install_instead_of_launching(self):
        topic = app.get_topic("hardware.scanners")
        for installed in (False, True):
            with self.subTest(installed=installed):
                self.window.reset_mock()
                with patch.object(app, "command_available", return_value=installed):
                    app.ControlPanelWindow._activate_topic(self.window, topic.identifier)
                if installed:
                    self.window._launch.assert_called_once_with(list(topic.command))
                    self.window._offer_recommended_install.assert_not_called()
                else:
                    self.window._offer_recommended_install.assert_called_once_with(topic)
                    self.window._launch.assert_not_called()

    def test_cancelling_recommended_install_never_starts_a_command(self):
        with patch.object(app.Adw, "MessageDialog") as dialog_type:
            app.ControlPanelWindow._offer_recommended_install(
                self.window, app.get_topic("hardware.scanners")
            )
        dialog = dialog_type.return_value
        response = dialog.connect.call_args.args[1]
        with patch.object(app.subprocess, "Popen") as start:
            for name in ("cancel", "close", "unexpected"):
                response(dialog, name)
            start.assert_not_called()
        self.window._run_streaming_package_change.assert_not_called()
        self.window._launch.assert_not_called()

    def test_factory_reset_delegates_to_snapshots_manager_or_explains_support(self):
        with patch.object(app, "command_available", return_value=True):
            app.ControlPanelWindow._open_factory_reset(self.window)
        self.window._launch.assert_called_once_with(
            ["anduinos-btrfs-snapshots-manager", "--factory-reset"]
        )
        self.window._show_error.assert_not_called()

        self.window.reset_mock()
        with (
            patch.object(app, "command_available", return_value=False),
            patch.object(app, "is_btrfs_root", return_value=False),
        ):
            app.ControlPanelWindow._open_factory_reset(self.window)
        self.window._launch.assert_not_called()
        self.window._show_error.assert_called_once_with(
            "Factory Reset Is Not Available",
            "This system does not support factory reset. Reinstall AnduinOS and choose the Btrfs filesystem to enable it.",
        )

        self.window.reset_mock()
        with (
            patch.object(app, "command_available", return_value=False),
            patch.object(app, "is_btrfs_root", return_value=True),
        ):
            app.ControlPanelWindow._open_factory_reset(self.window)
        self.window._launch.assert_not_called()
        self.window._show_error.assert_called_once_with(
            "Factory Reset Is Not Available",
            "This system uses Btrfs, but anduinos-btrfs-snapshots-manager is not installed. Install or repair it to enable factory reset.",
        )

    def test_flatseal_supports_both_flatpak_and_apt(self):
        with (
            patch.object(app, "flatpak_installed", return_value=True),
            patch.object(app, "package_installed", return_value=False),
        ):
            app.ControlPanelWindow._open_flatseal(self.window)
        self.window._launch.assert_called_once_with(
            ["flatpak", "run", app.FLATSEAL_APP_ID]
        )

        self.window.reset_mock()
        with (
            patch.object(app, "flatpak_installed", return_value=False),
            patch.object(app, "package_installed", return_value=True),
        ):
            app.ControlPanelWindow._open_flatseal(self.window)
        self.window._launch.assert_called_once_with(["com.github.tchx84.Flatseal"])

    def test_deja_dup_prefers_flatpak_then_native_then_store(self):
        with (
            patch.object(app, "command_available") as native,
            patch.object(app, "flatpak_installed", return_value=True),
        ):
            app.ControlPanelWindow._open_deja_dup(self.window)
        self.window._launch.assert_called_once_with(
            ["flatpak", "run", app.DEJA_DUP_APP_ID]
        )
        native.assert_not_called()

        self.window.reset_mock()
        with (
            patch.object(app, "command_available", return_value=True),
            patch.object(app, "flatpak_installed", return_value=False),
        ):
            app.ControlPanelWindow._open_deja_dup(self.window)
        self.window._launch.assert_called_once_with(["deja-dup"])

        self.window.reset_mock()
        with (
            patch.object(app, "command_available", return_value=False),
            patch.object(app, "flatpak_installed", return_value=False),
        ):
            app.ControlPanelWindow._open_deja_dup(self.window)
        self.window._launch.assert_not_called()
        self.window._show_store_prompt.assert_called_once_with(
            "Deja Dup Backups", f"{app.DEJA_DUP_APP_ID}.desktop"
        )

    def test_app_center_entry_prefers_app_center_and_falls_back_to_gnome_software(self):
        from anduinos_control_panel import model

        self.assertEqual(model.ANDUINOS_APP_CENTER_EXECUTABLE, "anduinos-app-center")
        self.assertFalse(hasattr(model, "ANDUINOS_STORE_EXECUTABLE"))
        self.assertTrue((ROOT / "resources/icons/com.anduinos.AppCenter.svg").is_file())

        self.window._open_app_center.side_effect = lambda: (
            app.ControlPanelWindow._open_app_center(self.window)
        )
        cases = [
            ({"anduinos-app-center"}, "App Center", ["anduinos-app-center"]),
            ({"anduinos-app-center", "gnome-software"}, "App Center", ["anduinos-app-center"]),
            ({"gnome-software"}, "Software", ["gnome-software"]),
            (set(), "Software", ["gnome-software"]),
        ]
        for available, expected_title, expected_cmd in cases:
            with self.subTest(available=sorted(available)):
                self.window.reset_mock()
                self.window._topic_icons_by_title = {}
                with (
                    patch.object(app, "is_system_licensed", return_value=False),
                    patch.object(app, "package_installed", return_value=False),
                    patch.object(app, "flatpak_installed", return_value=False),
                    patch.object(
                        app,
                        "command_available",
                        side_effect=lambda cmd, av=available: cmd in av,
                    ),
                    patch(
                        "anduinos_control_panel.model.shutil.which",
                        side_effect=lambda cmd, av=available: f"/usr/bin/{cmd}" if cmd in av else None,
                    ),
                ):
                    app.ControlPanelWindow._rebuild_categories(self.window)
                    actions = next(
                        call.args[2]
                        for call in self.window._append_category.call_args_list
                        if call.args[0] == "User Applications"
                    )
                    self.assertEqual(actions[0][0], expected_title)
                    app.ControlPanelWindow._activate_topic(self.window, "programs.app-center")
                self.window._launch.assert_called_once_with(expected_cmd)

    def test_uninstall_applications_uses_gnome_software_or_anduinos_app_center(self):
        self.window._open_uninstall_applications.side_effect = lambda: (
            app.ControlPanelWindow._open_uninstall_applications(self.window)
        )
        cases = [
            ({"gnome-software"}, ["gnome-software", "--mode=installed"]),
            ({"gnome-software", "anduinos-app-center"}, ["gnome-software", "--mode=installed"]),
            ({"anduinos-app-center"}, ["anduinos-app-center", "--page=installed"]),
            (set(), ["gnome-software", "--mode=installed"]),
        ]
        for available, expected in cases:
            with self.subTest(available=sorted(available)):
                self.window.reset_mock()
                with patch(
                    "anduinos_control_panel.model.shutil.which",
                    side_effect=lambda cmd, av=available: f"/usr/bin/{cmd}" if cmd in av else None,
                ):
                    app.ControlPanelWindow._activate_topic(self.window, "programs.uninstall")
                self.window._launch.assert_called_once_with(expected)

    def test_store_prompt_routes_details_to_active_store(self):
        cases = [
            ({"gnome-software"}, ["gnome-software", "--details=org.gnome.DejaDup.desktop"]),
            ({"anduinos-app-center"}, ["anduinos-app-center", "--details=org.gnome.DejaDup.desktop"]),
            (set(), ["gnome-software", "--details=org.gnome.DejaDup.desktop"]),
        ]
        for available, expected in cases:
            with self.subTest(available=sorted(available)):
                self.window.reset_mock()
                with (
                    patch.object(app.Adw, "MessageDialog") as dialog_type,
                    patch(
                        "anduinos_control_panel.model.shutil.which",
                        side_effect=lambda cmd, av=available: f"/usr/bin/{cmd}" if cmd in av else None,
                    ),
                ):
                    app.ControlPanelWindow._show_store_prompt(
                        self.window, "Deja Dup Backups", "org.gnome.DejaDup.desktop"
                    )
                    dialog = dialog_type.return_value
                    response_cb = dialog.connect.call_args.args[1]
                    response_cb(dialog, "cancel")
                    self.window._launch.assert_not_called()
                    response_cb(dialog, "store")
                self.window._launch.assert_called_once_with(expected)

    def test_system_apps_topic_tracks_availability_command_with_zero_hard_deps(self):
        package = ET.parse(ROOT / "anduinos-control-panel.aosproj")
        self.assertIsNone(package.find(".//Dependency[@Include='anduinos-apt-apps-manager']"))
        self.assertIsNone(package.find(".//Recommend[@Include='anduinos-apt-apps-manager']"))

        self.window.reset_mock()
        with patch.object(app, "command_available", return_value=False):
            app.ControlPanelWindow._activate_topic(self.window, "programs.system-apps")
        self.window._launch.assert_not_called()
        self.window._show_error.assert_called_once()

        self.window.reset_mock()
        with patch.object(app, "command_available", return_value=True):
            app.ControlPanelWindow._activate_topic(self.window, "programs.system-apps")
        self.window._launch.assert_called_once_with(["anduinos-apt-apps-manager"])
        self.window._show_error.assert_not_called()

    def test_system_updates_topic_tracks_availability_with_zero_hard_deps(self):
        package = ET.parse(ROOT / "anduinos-control-panel.aosproj")
        self.assertIsNone(package.find(".//Dependency[@Include='anduinos-system-updater']"))
        self.assertIsNone(package.find(".//Recommend[@Include='anduinos-system-updater']"))
        self.assertTrue((ROOT / "resources/icons/system-software-update.svg").is_file())

        self.window._activate_topic.side_effect = lambda identifier: (
            app.ControlPanelWindow._activate_topic(self.window, identifier)
        )
        cases = (
            (set(), False),
            ({"anduinos-system-updater"}, False),
            ({"anduinos-app-center"}, False),
            ({"anduinos-system-updater", "anduinos-app-center"}, True),
        )
        for available, expected in cases:
            with self.subTest(available=sorted(available)), \
                    patch.object(app, "is_system_licensed", return_value=False), \
                    patch.object(app, "package_installed", return_value=False), \
                    patch.object(app, "flatpak_installed", return_value=False), \
                    patch.object(app, "command_available", side_effect=lambda cmd, av=available: cmd in av):
                self.window.reset_mock()
                app.ControlPanelWindow._rebuild_categories(self.window)
                actions = next(
                    call.args[2]
                    for call in self.window._append_category.call_args_list
                    if call.args[0] == "System Components"
                )
                titles = [action[0] for action in actions]
                entries = [action for action in actions if action[0] == "System Updates"]
                if expected:
                    self.assertEqual(len(entries), 1)
                    # Placed right next to Software Source inside System Components
                    self.assertEqual(
                        titles.index("System Updates"),
                        titles.index("Software Source") + 1,
                    )
                    entries[0][2]()
                    self.window._launch.assert_called_once_with(
                        ["anduinos-app-center", "--page=updates"]
                    )
                    self.window._show_error.assert_not_called()
                else:
                    self.assertEqual(entries, [])
                    app.ControlPanelWindow._activate_topic(self.window, "programs.system-updates")
                    self.window._launch.assert_not_called()
                    self.window._show_error.assert_called_once_with(
                        "Setting not found", "System Updates"
                    )


class StreamingCommandTests(unittest.TestCase):
    def setUp(self):
        self.window = Mock()
        self.success, self.failure = Mock(), Mock()
        self.buffer, self.output = Mock(), Mock()
        self.enterContext(patch.object(app, "_", side_effect=lambda text: text))
        self.enterContext(patch.object(app.threading, "Thread",
                                      side_effect=lambda *, target, **kw: Mock(start=target)))
        self.enterContext(patch.object(app.GLib, "idle_add",
                                      side_effect=lambda function, *args: function(*args)))

    def execute(self, commands):
        app.ControlPanelWindow._run_streaming_commands(
            self.window, commands, self.buffer, self.output, self.success, self.failure
        )

    def test_failed_first_command_streams_details_and_prevents_later_changes(self):
        process = Mock(stdout=io.StringIO("download started\ndependency unavailable\n"))
        process.wait.return_value = 100
        commands = [["test-package-manager", "install"], ["must-not-run"]]
        with patch.object(app.subprocess, "Popen", return_value=process) as popen:
            self.execute(commands)
        popen.assert_called_once()
        self.assertEqual(popen.call_args.args[0], commands[0])
        self.assertFalse(popen.call_args.kwargs.get("shell", False))
        streamed = "".join(call.args[-1] for call in self.window._append_package_output.call_args_list)
        self.assertIn("dependency unavailable", streamed)
        self.success.assert_not_called()
        self.failure.assert_called_once()
        self.assertIn("100", self.failure.call_args.args[0])

    def test_success_requires_every_command_to_finish_and_preserves_literal_arguments(self):
        commands = [["test-app", "$(do-not-expand); x"], ["second-app"]]
        processes = [Mock(stdout=io.StringIO("done\n")), Mock(stdout=io.StringIO(""))]
        for process in processes:
            process.wait.return_value = 0
        with patch.object(app.subprocess, "Popen", side_effect=processes) as popen:
            self.execute(commands)
        self.assertEqual([call.args[0] for call in popen.call_args_list], commands)
        self.assertTrue(all(not call.kwargs.get("shell", False) for call in popen.call_args_list))
        for process in processes:
            process.wait.assert_called_once()
        self.success.assert_called_once_with()
        self.failure.assert_not_called()

    def test_spawn_failure_is_reported_without_claiming_success(self):
        with patch.object(app.subprocess, "Popen", side_effect=OSError("cannot start")):
            self.execute([["test-app"], ["must-not-run"]])
        self.failure.assert_called_once_with("cannot start")
        self.success.assert_not_called()


class ControlPanelBypassPaymentTests(unittest.TestCase):
    def test_bypass_payment_emits_gpl_notice_unlocks_pro_topics_and_forwards_flag(self):
        err = io.StringIO()
        app._emit_bypass_payment_notice(err)
        self.assertIn("https://www.anduinos.com/pro", err.getvalue())
        self.assertIn("GPL", err.getvalue())

        window = Mock()
        window._bypass_payment = True
        window._action_badges = {}
        window._activate_topic.side_effect = lambda identifier: (
            app.ControlPanelWindow._activate_topic(window, identifier)
        )
        with patch.object(app, "is_system_licensed", return_value=False), \
                patch.object(app, "package_installed", return_value=True), \
                patch.object(app, "flatpak_installed", return_value=False), \
                patch.object(app, "command_available", return_value=True):
            app.ControlPanelWindow._activate_topic(window, "security.disk-encryption")
            window._launch.assert_called_with(
                ["anduinos-driver-center", "--page", "encryption", "--bypass-payment"]
            )
            window._launch.reset_mock()
            app.ControlPanelWindow._activate_topic(window, "system.kiosk")
            window._launch.assert_called_with(
                ["anduinos-kiosk", "gui", "--bypass-payment"]
            )
            window._launch.reset_mock()
            app.ControlPanelWindow._activate_topic(window, "programs.offline-update")
            window._launch.assert_called_with(
                ["anduinos-offline-updater", "gui", "--bypass-payment"]
            )

        err2 = io.StringIO()
        fake_app = Mock()
        fake_app.run.return_value = 0
        with patch("sys.stderr", err2), \
                patch.object(app.Adw, "init"), \
                patch.object(app, "ControlPanelApplication", return_value=fake_app) as m_cls:
            rc = app.main(["anduinos-control-panel", "--bypass-payment", "--topic", "security.disk-encryption"])
        self.assertEqual(rc, 0)
        self.assertIn("https://www.anduinos.com/pro", err2.getvalue())
        m_cls.assert_called_once_with(bypass_payment=True)
        fake_app.run.assert_called_once_with(
            ["anduinos-control-panel", "--topic", "security.disk-encryption"]
        )


if __name__ == "__main__":
    unittest.main()
