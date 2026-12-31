from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from gi.repository import Gio, GLib


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from anduinos_control_panel.search_provider import (  # noqa: E402
    CONTROL_PANEL_EXECUTABLE,
    ControlPanelSearchProvider,
    SEARCH_PROVIDER_XML,
    _activation_arguments,
    _result_ids,
    _result_metas,
)


class SearchProviderTests(unittest.TestCase):
    def test_exports_the_complete_search_provider_two_contract(self):
        node = Gio.DBusNodeInfo.new_for_xml(SEARCH_PROVIDER_XML)
        interface = node.interfaces[0]
        self.assertEqual(interface.name, "org.gnome.Shell.SearchProvider2")
        self.assertEqual(
            {method.name for method in interface.methods},
            {
                "GetInitialResultSet",
                "GetSubsearchResultSet",
                "GetResultMetas",
                "ActivateResult",
                "LaunchSearch",
            },
        )

    def test_search_results_are_topic_ids_with_shell_metadata(self):
        identifiers = _result_ids(["swap"])
        self.assertEqual(identifiers, ["system.virtual-memory"])
        metas = _result_metas(identifiers)
        serialized = GLib.Variant("(aa{sv})", (metas,)).unpack()[0]
        self.assertEqual(serialized[0]["id"], "system.virtual-memory")
        self.assertEqual(serialized[0]["name"], "Virtual Memory Settings")
        self.assertIn("swap", serialized[0]["description"].lower())
        self.assertEqual(serialized[0]["gicon"], "com.anduinos.swapcontrol")

    def test_about_anduinos_is_searchable_with_icon_and_launches_aosver(self):
        for query in ("about", "关于", "aosver", "激活", "pro"):
            with self.subTest(query=query):
                identifiers = _result_ids([query])
                self.assertIn("system.about", identifiers)
        metas = _result_metas(["system.about"])
        serialized = GLib.Variant("(aa{sv})", (metas,)).unpack()[0]
        self.assertEqual(serialized[0]["id"], "system.about")
        self.assertEqual(serialized[0]["name"], "About AnduinOS")
        self.assertEqual(serialized[0]["gicon"], "com.anduinos.AboutAnduinOS")
        self.assertEqual(_activation_arguments("system.about"), ["aosver"])

    def test_subsearch_can_only_refine_previous_results(self):
        previous = _result_ids(["memory"])
        refined = _result_ids(["virtual", "memory"], previous)
        self.assertEqual(refined, ["system.virtual-memory"])

    def test_snapshots_are_hidden_until_the_package_is_installed(self):
        identifier = "recovery.snapshots"
        with patch(
            "anduinos_control_panel.search_provider.package_installed",
            return_value=False,
        ) as installed:
            for query in ("btrfs", "snapshot", "快照"):
                self.assertNotIn(identifier, _result_ids([query]))
            self.assertEqual(_result_ids(["btrfs"], [identifier]), [])
            self.assertEqual(_result_metas([identifier]), [])
            self.assertIsNone(_activation_arguments(identifier))
            installed.assert_called_with("anduinos-btrfs-snapshots-manager")

            # Installation must take effect without restarting the provider.
            installed.return_value = True
            self.assertIn(identifier, _result_ids(["btrfs"]))
            self.assertEqual(_result_ids(["btrfs"], [identifier]), [identifier])
            self.assertEqual(_result_metas([identifier])[0]["id"].unpack(), identifier)
            self.assertEqual(
                _activation_arguments(identifier), ["anduinos-btrfs-snapshots-manager"]
            )

    def test_removing_snapshots_invalidates_previous_results(self):
        with patch(
            "anduinos_control_panel.search_provider.package_installed",
            return_value=True,
        ) as installed:
            previous = _result_ids(["snapshot"])
            self.assertIn("recovery.snapshots", previous)

            installed.return_value = False
            self.assertEqual(_result_ids(["snapshots"], previous), [])
            self.assertEqual(_result_metas(previous), [])
            self.assertIsNone(_activation_arguments("recovery.snapshots"))

    def test_subsearch_recovers_after_cancelled_initial_query(self):
        # Shell can turn a cancelled cold-start query into an empty result set
        # and pass it back while the user continues typing.
        provider = ControlPanelSearchProvider.__new__(ControlPanelSearchProvider)
        provider._touch = Mock()
        invocation = Mock()
        provider._handle_method_call(
            None, None, None, None,
            "GetSubsearchResultSet",
            GLib.Variant("(asas)", ([], ["driver"])),
            invocation,
        )
        invocation.return_dbus_error.assert_not_called()
        invocation.return_value.assert_called_once()
        results = invocation.return_value.call_args.args[0].unpack()[0]
        self.assertEqual(results, ["hardware.drivers", "security.secure-boot"])

    def test_offline_update_search_tracks_pro_activation_and_package_installation(self):
        identifier = "programs.offline-update"
        with patch("anduinos_control_panel.search_provider.is_system_licensed", return_value=False) as licensed, \
                patch("anduinos_control_panel.search_provider.package_installed", return_value=True) as installed:
            # Hidden when system is not Pro-activated even if the package is installed.
            self.assertEqual(_result_ids(["atgz"]), [])
            self.assertEqual(_result_metas([identifier]), [])
            self.assertIsNone(_activation_arguments(identifier))

            # Visible once Pro-activated and installed.
            licensed.return_value = True
            results = _result_ids(["atgz"])
            self.assertEqual(results, [identifier])
            self.assertEqual(_result_metas(results)[0]["name"].unpack(), "Offline Update")
            self.assertEqual(_activation_arguments(identifier), ["anduinos-offline-updater", "gui"])

            # Hidden again if the package is removed or license becomes inactive.
            installed.return_value = False
            self.assertEqual(_result_ids(["atgz"], results), [])
            self.assertEqual(_result_metas(results), [])
            self.assertIsNone(_activation_arguments(identifier))
            installed.return_value = True
            licensed.return_value = False
            self.assertEqual(_result_ids(["atgz"], results), [])
            self.assertEqual(_result_metas(results), [])
            self.assertIsNone(_activation_arguments(identifier))

    def test_kiosk_mode_search_tracks_pro_activation_and_package_installation(self):
        identifier = "system.kiosk"
        with patch("anduinos_control_panel.search_provider.is_system_licensed", return_value=False) as licensed, \
                patch("anduinos_control_panel.search_provider.package_installed", return_value=True) as installed:
            self.assertEqual(_result_ids(["kiosk"]), [])
            self.assertEqual(_result_metas([identifier]), [])
            self.assertIsNone(_activation_arguments(identifier))

            licensed.return_value = True
            results = _result_ids(["kiosk"])
            self.assertEqual(results, [identifier])
            meta = _result_metas(results)[0]
            self.assertEqual(meta["name"].unpack(), "Kiosk Mode")
            self.assertEqual(meta["gicon"].unpack(), "com.anduinos.Kiosk")
            self.assertEqual(_activation_arguments(identifier), ["anduinos-kiosk", "gui"])

            installed.return_value = False
            self.assertEqual(_result_ids(["kiosk"], results), [])
            self.assertEqual(_result_metas(results), [])
            self.assertIsNone(_activation_arguments(identifier))
            installed.return_value = True
            licensed.return_value = False
            self.assertEqual(_result_ids(["kiosk"], results), [])
            self.assertEqual(_result_metas(results), [])
            self.assertIsNone(_activation_arguments(identifier))

    def test_pro_disk_encryption_and_recovery_environment_track_pro_activation(self):
        cases = (
            (
                "security.disk-encryption",
                "luks",
                "Disk Encryption",
                ["anduinos-driver-center", "--page", "encryption"],
            ),
            (
                "recovery.environment",
                "aos_recovery",
                "Recovery Environment",
                ["anduinos-driver-center", "--page", "recovery"],
            ),
        )
        for identifier, query, title, command in cases:
            with self.subTest(identifier=identifier), patch(
                "anduinos_control_panel.search_provider.is_system_licensed",
                return_value=False,
            ) as licensed:
                # Hidden on Community installations.
                self.assertEqual(_result_ids([query]), [])
                self.assertEqual(_result_metas([identifier]), [])
                self.assertIsNone(_activation_arguments(identifier))

                # Visible once Pro-activated and routes directly to Driver Center page.
                licensed.return_value = True
                results = _result_ids([query])
                self.assertEqual(results, [identifier])
                self.assertEqual(_result_metas(results)[0]["name"].unpack(), title)
                self.assertEqual(_activation_arguments(identifier), command)

                # Hidden again immediately if Pro license becomes inactive.
                licensed.return_value = False
                self.assertEqual(_result_ids([query], results), [])
                self.assertEqual(_result_metas(results), [])
                self.assertIsNone(_activation_arguments(identifier))

    def test_external_results_open_directly_and_internal_results_deep_link(self):
        self.assertEqual(_activation_arguments("network.firewall"), ["ufwall-gtk"])
        self.assertEqual(
            _activation_arguments("system.startup-boot"),
            [CONTROL_PANEL_EXECUTABLE, "--topic", "system.startup-boot"],
        )
        self.assertIsNone(_activation_arguments("unknown.topic"))

    def test_missing_recommended_tool_routes_to_the_install_prompt(self):
        with patch(
            "anduinos_control_panel.search_provider.shutil.which",
            return_value=None,
        ):
            self.assertEqual(
                _activation_arguments("network.advanced"),
                [CONTROL_PANEL_EXECUTABLE, "--topic", "network.advanced"],
            )
            self.assertEqual(
                _activation_arguments("hardware.scanners"),
                [CONTROL_PANEL_EXECUTABLE, "--topic", "hardware.scanners"],
            )

        with patch(
            "anduinos_control_panel.search_provider.shutil.which",
            return_value="/usr/bin/tool",
        ):
            self.assertEqual(
                _activation_arguments("network.advanced"),
                ["nm-connection-editor"],
            )
            self.assertEqual(
                _activation_arguments("hardware.scanners"), ["simple-scan"]
            )

    def test_uninstall_applications_result_routes_to_active_store(self):
        cases = [
            ({"gnome-software"}, ["gnome-software", "--mode=installed"]),
            ({"gnome-software", "anduinos-app-center"}, ["gnome-software", "--mode=installed"]),
            ({"anduinos-app-center"}, ["anduinos-app-center", "--page=installed"]),
            (set(), ["gnome-software", "--mode=installed"]),
        ]
        for available, expected in cases:
            with self.subTest(available=sorted(available)):
                with patch(
                    "anduinos_control_panel.search_provider.shutil.which",
                    side_effect=lambda cmd, av=available: f"/usr/bin/{cmd}" if cmd in av else None,
                ):
                    self.assertEqual(
                        _activation_arguments("programs.uninstall"), expected
                    )

    def test_bottles_search_hidden_on_arm64_unless_installed(self):
        identifier = "compatibility.windows"
        with (
            patch(
                "anduinos_control_panel.search_provider.is_x86_64_host",
                return_value=False,
            ) as is_x86,
            patch(
                "anduinos_control_panel.search_provider.flatpak_installed",
                return_value=False,
            ) as installed,
        ):
            self.assertNotIn(identifier, _result_ids(["bottles"]))
            self.assertEqual(_result_metas([identifier]), [])
            self.assertIsNone(_activation_arguments(identifier))

            installed.return_value = True
            self.assertIn(identifier, _result_ids(["bottles"]))
            self.assertEqual(
                _activation_arguments(identifier),
                [CONTROL_PANEL_EXECUTABLE, "--topic", identifier],
            )

            installed.return_value = False
            is_x86.return_value = True
            self.assertIn(identifier, _result_ids(["bottles"]))

    def test_system_apps_is_dynamically_discovered_by_command_availability(self):
        identifier = "programs.system-apps"
        with patch(
            "anduinos_control_panel.search_provider.shutil.which",
            return_value=None,
        ) as which_mock:
            # Hidden completely when anduinos-apt-apps-manager is not installed (0 disturbance on 2.0/2.1).
            for query in ("system apps", "系统应用", "预装应用", "apt"):
                self.assertNotIn(identifier, _result_ids([query]))
            self.assertEqual(_result_ids(["system apps"], [identifier]), [])
            self.assertEqual(_result_metas([identifier]), [])
            self.assertIsNone(_activation_arguments(identifier))

            # Visible immediately once anduinos-apt-apps-manager is installed without restarting provider.
            which_mock.side_effect = (
                lambda cmd: "/usr/bin/anduinos-apt-apps-manager"
                if cmd == "anduinos-apt-apps-manager"
                else None
            )
            results = _result_ids(["system apps"])
            self.assertIn(identifier, results)
            self.assertIn(identifier, _result_ids(["系统应用"]))
            metas = _result_metas([identifier])
            self.assertEqual(len(metas), 1)
            self.assertEqual(metas[0]["name"].unpack(), "System Apps")
            self.assertEqual(metas[0]["gicon"].unpack(), "com.anduinos.AptAppsManager")
            self.assertEqual(
                _activation_arguments(identifier),
                ["anduinos-apt-apps-manager"],
            )

            # Disappears immediately upon removal.
            which_mock.side_effect = None
            which_mock.return_value = None
            self.assertEqual(_result_ids(["system apps"], results), [])
            self.assertEqual(_result_metas(results), [])
            self.assertIsNone(_activation_arguments(identifier))

    def test_system_updates_is_dynamically_discovered_by_command_availability(self):
        identifier = "programs.system-updates"
        with patch(
            "anduinos_control_panel.search_provider.shutil.which",
            return_value=None,
        ) as which_mock:
            # Hidden completely when anduinos-system-updater is not installed (0 disturbance on 2.0/2.1).
            for query in ("system updates", "系统更新", "安全更新"):
                self.assertNotIn(identifier, _result_ids([query]))
            self.assertEqual(_result_ids(["system updates"], [identifier]), [])
            self.assertEqual(_result_metas([identifier]), [])
            self.assertIsNone(_activation_arguments(identifier))

            # Also hidden if only one of (anduinos-system-updater, anduinos-app-center) is present.
            for single in ("anduinos-system-updater", "anduinos-app-center"):
                which_mock.side_effect = (
                    lambda cmd, s=single: f"/usr/bin/{cmd}" if cmd == s else None
                )
                self.assertNotIn(identifier, _result_ids(["system updates"]))
                self.assertEqual(_result_metas([identifier]), [])
                self.assertIsNone(_activation_arguments(identifier))

            # Visible immediately once both anduinos-system-updater and anduinos-app-center exist.
            which_mock.side_effect = (
                lambda cmd: f"/usr/bin/{cmd}"
                if cmd in {"anduinos-system-updater", "anduinos-app-center"}
                else None
            )
            results = _result_ids(["system updates"])
            self.assertIn(identifier, results)
            self.assertIn(identifier, _result_ids(["系统更新"]))
            self.assertIn(identifier, _result_ids(["安全更新"]))
            metas = _result_metas([identifier])
            self.assertEqual(len(metas), 1)
            self.assertEqual(metas[0]["name"].unpack(), "System Updates")
            self.assertEqual(metas[0]["gicon"].unpack(), "system-software-update")
            self.assertEqual(
                _activation_arguments(identifier),
                ["anduinos-app-center", "--page=updates"],
            )

            # Disappears immediately upon removal.
            which_mock.side_effect = None
            which_mock.return_value = None
            self.assertEqual(_result_ids(["system updates"], results), [])
            self.assertEqual(_result_metas(results), [])
            self.assertIsNone(_activation_arguments(identifier))

    def test_app_center_topic_switches_between_app_center_and_software_and_excludes_deb_installer(self):
        from anduinos_control_panel.topics import topics as all_topics

        store_topics = [t for t in all_topics() if t.command and t.command[0] == "anduinos-app-center"]
        self.assertEqual([t.identifier for t in store_topics], ["programs.system-updates"])
        self.assertEqual(store_topics[0].command, ("anduinos-app-center", "--page=updates"))
        self.assertEqual(store_topics[0].availability_command, "anduinos-system-updater")

        commands = {t.command[0] for t in all_topics() if t.command}
        self.assertNotIn("anduinos-deb-installer", commands)

        identifier = "programs.app-center"
        with patch("anduinos_control_panel.search_provider.shutil.which") as which_mock:
            # 2.2+ with App Center installed
            which_mock.side_effect = (
                lambda cmd: f"/usr/bin/{cmd}" if cmd == "anduinos-app-center" else None
            )
            self.assertIn(identifier, _result_ids(["app center"]))
            metas = _result_metas([identifier])
            self.assertEqual(len(metas), 1)
            self.assertEqual(metas[0]["name"].unpack(), "App Center")
            self.assertEqual(metas[0]["gicon"].unpack(), "com.anduinos.AppCenter")
            self.assertEqual(_activation_arguments(identifier), ["anduinos-app-center"])

            # 2.0/2.1 fallback without App Center -> GNOME Software ("Software")
            which_mock.side_effect = (
                lambda cmd: f"/usr/bin/{cmd}" if cmd == "gnome-software" else None
            )
            self.assertIn(identifier, _result_ids(["software"]))
            metas = _result_metas([identifier])
            self.assertEqual(len(metas), 1)
            self.assertEqual(metas[0]["name"].unpack(), "Software")
            self.assertEqual(metas[0]["gicon"].unpack(), "org.gnome.Software")
            self.assertEqual(_activation_arguments(identifier), ["gnome-software"])


if __name__ == "__main__":
    unittest.main()
