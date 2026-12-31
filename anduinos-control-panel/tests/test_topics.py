from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from anduinos_control_panel.topics import (  # noqa: E402
    get_topic,
    search_topics,
    topics,
)


class TopicCatalogTests(unittest.TestCase):
    def test_topic_ids_are_unique(self):
        identifiers = [topic.identifier for topic in topics()]
        self.assertEqual(len(identifiers), len(set(identifiers)))

    def test_resource_allocation_is_no_longer_a_root_topic(self):
        self.assertIsNone(get_topic("system.resource-allocation"))

    def test_shell_queries_find_expected_control_panel_topics(self):
        expected = {
            "swap": "system.virtual-memory",
            "firewall": "network.firewall",
            "yubikey": "accounts.yubikey",
            "grub": "system.startup-boot",
            "资源分配": "system.virtual-memory",
            "内存保留": "system.virtual-memory",
            "memory protection": "system.virtual-memory",
            "oom": "system.virtual-memory",
            "uresourced": "system.virtual-memory",
            "btrfs": "recovery.snapshots",
            "factory reset": "recovery.factory-reset",
            "scanner": "hardware.scanners",
            "扫描仪": "hardware.scanners",
            "高级网络": "network.advanced",
            "regdomain": "network.wireless-region",
            "监管域": "network.wireless-region",
            "软件源": "programs.software-source",
            "mirror": "programs.software-source",
            "app center": "programs.app-center",
            "应用中心": "programs.app-center",
            "system updates": "programs.system-updates",
            "系统更新": "programs.system-updates",
            "安全更新": "programs.system-updates",
            "system apps": "programs.system-apps",
            "系统应用": "programs.system-apps",
            "预装应用": "programs.system-apps",
            "about": "system.about",
            "关于": "system.about",
            "aosver": "system.about",
            "激活": "system.about",
            "gaming": "compatibility.gaming",
            "gamemode": "compatibility.gaming",
            "split-lock": "compatibility.gaming",
            "游戏模式": "compatibility.gaming",
            "disk encryption": "security.disk-encryption",
            "luks": "security.disk-encryption",
            "bitlocker": "security.disk-encryption",
            "磁盘加密": "security.disk-encryption",
            "recovery environment": "recovery.environment",
            "aos_recovery": "recovery.environment",
            "独立恢复环境": "recovery.environment",
            "恢复环境": "recovery.environment",
        }
        for query, identifier in expected.items():
            with self.subTest(query=query):
                results = search_topics([query])
                self.assertTrue(results)
            self.assertEqual(results[0].identifier, identifier)

    def test_multi_term_search_requires_every_term(self):
        results = search_topics(["secure", "boot"])
        self.assertEqual(results[0].identifier, "security.secure-boot")
        self.assertNotIn(
            "system.startup-boot", [topic.identifier for topic in results]
        )

    def test_subsearch_respects_previous_results(self):
        results = search_topics(
            ["zswap"], candidates=["network.firewall", "system.virtual-memory"]
        )
        self.assertEqual(
            [topic.identifier for topic in results], ["system.virtual-memory"]
        )

    def test_software_source_topic_is_apt_only(self):
        topic = get_topic("programs.software-source")
        self.assertIsNotNone(topic)
        self.assertEqual(topic.category, "components")
        self.assertNotIn("flathub", topic.keywords)
        self.assertNotIn("flatpak", topic.keywords)

    def test_all_topics_use_full_color_icons(self):
        for topic in topics():
            with self.subTest(topic=topic.identifier, icon=topic.icon):
                self.assertTrue(topic.icon)
                self.assertFalse(topic.icon.endswith("-symbolic"))


if __name__ == "__main__":
    unittest.main()
