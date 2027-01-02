import ast
import gettext
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

from i18n import DOMAIN, _, clear_translation_cache
from languages import DEFAULT_LANGUAGE, KEYBOARD_LAYOUTS, LANGUAGES
from installer_core.ntfs_resize import NtfsResizeBlockReason


PACKAGE = Path(__file__).resolve().parents[1]
PO_DIR = PACKAGE / "po"
LOCALE_DIR = PACKAGE / "locale"


class LocalizationTests(unittest.TestCase):
    def test_esp_help_is_translated_in_all_supported_languages(self):
        tree = ast.parse((PACKAGE / "src/pages.py").read_text(encoding="utf-8"))
        messages = ["Compare ESP options", "Separate ESP", "Shared ESP"]
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id.startswith("_ESP_HELP_")
                for target in node.targets
            ):
                messages.append(ast.literal_eval(node.value.args[0]))
        self.assertEqual(6, len(messages))
        for language in LANGUAGES:
            with self.subTest(language=language.code):
                for source in messages:
                    translated = _(source, language.code)
                    self.assertTrue(translated)
                    if language.code not in {DEFAULT_LANGUAGE, "en_GB"}:
                        self.assertNotEqual(source, translated)
                    for token in ("512 MiB", "FAT32", "EFI/AnduinOS", "UEFI", "GRUB"):
                        if token in source:
                            self.assertIn(token, translated)

    def test_disk_check_error_uses_selected_language_instead_of_raw_force_advice(self):
        tree = ast.parse((PACKAGE / "src/pages.py").read_text(encoding="utf-8"))
        function = next(node for node in ast.walk(tree)
                        if isinstance(node, ast.FunctionDef)
                        and node.name == "_resize_block_message")
        code = compile(ast.Module(body=[function], type_ignores=[]), "pages.py", "exec")
        source = (
            "This NTFS volume requires a disk check. In Windows, back up "
            "important files and run 'chkdsk X: /f' as administrator "
            "(replace X with this volume's drive letter). If prompted, "
            "schedule the check, then restart into Windows. Let the check "
            "finish and fully shut down Windows before trying again."
        )
        inspection = SimpleNamespace(
            filesystem="ntfs",
            block_reason=NtfsResizeBlockReason.CHECK_REQUIRED,
            message="Run chkdsk /f and please try again, or see option -f.",
        )
        self.assertEqual(len(LANGUAGES), 29)
        for language in LANGUAGES:
            with self.subTest(language=language.code):
                namespace = {"_": _, "lang": language.code,
                             "NtfsResizeBlockReason": NtfsResizeBlockReason}
                exec(code, namespace)
                message = namespace["_resize_block_message"](inspection)
                self.assertTrue(message)
                self.assertNotIn("option -f", message)
                self.assertIn("chkdsk X: /f", message)
                self.assertNotIn("chkdsk C:", message)
                self.assertEqual(message, _(source, language.code))
                if language.code not in {DEFAULT_LANGUAGE, "en_GB"}:
                    self.assertNotEqual(message, source)
        self.assertEqual(_(source, "zh_CN"),
                         "此 NTFS 分区需要磁盘检查。请进入 Windows，备份重要文件，"
                         "以管理员身份运行“chkdsk X: /f”（将 X 替换为此分区的盘符）。"
                         "如提示安排检查，请确认，然后重启进入 Windows。"
                         "等待检查完成并彻底关闭 Windows 后，再重试。")

    def tearDown(self):
        clear_translation_cache()

    def test_every_non_source_language_has_po_and_compiled_catalog(self):
        expected = {
            language.code
            for language in LANGUAGES
            if language.code != DEFAULT_LANGUAGE
        }
        po_languages = {path.stem for path in PO_DIR.glob("*.po")}
        compiled_languages = {
            path.parent.parent.name
            for path in LOCALE_DIR.glob(f"*/LC_MESSAGES/{DOMAIN}.mo")
        }

        self.assertEqual(po_languages, expected)
        self.assertEqual(compiled_languages, expected)

    def test_every_catalog_loads_and_translates_interface_text(self):
        for language in LANGUAGES:
            if language.code == DEFAULT_LANGUAGE:
                continue
            with self.subTest(language=language.code):
                catalog_path = (
                    LOCALE_DIR
                    / language.code
                    / "LC_MESSAGES"
                    / f"{DOMAIN}.mo"
                )
                with catalog_path.open("rb") as stream:
                    catalog = gettext.GNUTranslations(stream)
                translations = [
                    catalog.gettext("Next"),
                    catalog.gettext("Installation Complete"),
                    catalog.gettext("Select Timezone"),
                ]
                self.assertTrue(all(translations))
                if language.code != "en_GB":
                    self.assertTrue(
                        any(
                            translated != source
                            for translated, source in zip(
                                translations,
                                (
                                    "Next",
                                    "Installation Complete",
                                    "Select Timezone",
                                ),
                            )
                        )
                    )

    def test_runtime_language_selection_uses_selected_catalog(self):
        clear_translation_cache()
        self.assertEqual(_("Next", DEFAULT_LANGUAGE), "Next")
        self.assertNotEqual(_("Next", "zh_CN"), "Next")
        self.assertNotEqual(_("Next", "de"), "Next")
        self.assertEqual(_("Next", "hr"), "Dalje")
        self.assertEqual(_("Croatian", "hr"), "Hrvatski")

    def test_croatian_unencrypted_installation_warning_is_localized(self):
        source = (
            "Anyone with physical access to this computer will be able to access "
            "your data. Set a disk password to protect your data."
        )
        self.assertEqual(
            _(source, "hr"),
            "Svatko tko ima fizički pristup ovom računalu moći će pristupiti "
            "vašim podacima. Postavite lozinku diska kako biste zaštitili "
            "svoje podatke.",
        )

    def test_bypass_payment_notice_is_localized_in_all_supported_languages(self):
        source = (
            "Friend, using this option lets you skip payment and use AnduinOS's "
            "paid features directly, and doing so is completely legal. AnduinOS "
            "itself respects the GPL license. If you are going through hard times "
            "or urgently need these features, you are welcome to do this. "
            "However, it leaves our team without return for our development work. "
            "So if things go better for you in the future, please come back and "
            "purchase a Pro license (https://www.anduinos.com/pro). We truly "
            "thank you for choosing our system."
        )
        for language in LANGUAGES:
            with self.subTest(language=language.code):
                translated = _(source, language.code)
                self.assertTrue(translated)
                self.assertIn("https://www.anduinos.com/pro", translated)
                if language.code not in {DEFAULT_LANGUAGE, "en_GB"}:
                    self.assertNotEqual(translated, source)
        self.assertEqual(
            _(source, "zh_CN"),
            "朋友，使用这个参数，可以跳过付费，直接使用 AnduinOS 的付费功能，"
            "而且是完全合法的。AnduinOS 本身也尊重 GPL 协议。如果你的生活有困难，"
            "或急需这个功能，你可以这么做。但这会让我们团队无法得到开发的回报。"
            "所以，如果将来你的生活顺利了，请回头再买一份 Pro 版本的授权"
            "（https://www.anduinos.com/pro）。我们非常感谢你选择我们的系统。",
        )

    def test_external_drive_mode_explanation_is_localized(self):
        source = (
            "External drive mode — AnduinOS will add a portable UEFI boot "
            "path so this drive can boot on another UEFI computer without "
            "an existing AnduinOS firmware boot entry."
        )
        for language in LANGUAGES:
            with self.subTest(language=language.code):
                translated = _(source, language.code)
                self.assertTrue(translated)
                if language.code not in {DEFAULT_LANGUAGE, "en_GB"}:
                    self.assertNotEqual(translated, source)

    def test_catalog_message_set_matches_source_and_policy(self):
        source_messages = set(KEYBOARD_LAYOUTS.values())
        for desktop in sorted((PACKAGE / "assets").glob("*.desktop")):
            for line in desktop.read_text(encoding="utf-8").splitlines():
                key, separator, value = line.partition("=")
                if separator and key in {"Name", "GenericName", "Comment", "Keywords"}:
                    if value:
                        source_messages.add(value)
        for policy in sorted((PACKAGE / "assets").glob("*.policy")):
            root = ET.parse(policy).getroot()
            for action in root.findall("action"):
                for tag in ("description", "message"):
                    for element in action.findall(tag):
                        if "{http://www.w3.org/XML/1998/namespace}lang" not in element.attrib:
                            value = (element.text or "").strip()
                            if value:
                                source_messages.add(value)
        for source in sorted((PACKAGE / "src").rglob("*.py")):
            tree = ast.parse(source.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not node.args:
                    continue
                name = (
                    node.func.id
                    if isinstance(node.func, ast.Name)
                    else (
                        node.func.attr
                        if isinstance(node.func, ast.Attribute)
                        else None
                    )
                )
                expressions = []
                if name in {
                    "_",
                    "N_",
                    "_page_title",
                    "_page_subtitle",
                    "_nav_btn",
                }:
                    expressions.append(node.args[0])
                elif name == "_page_header":
                    expressions.extend(node.args[:2])
                elif name == "_nav_box":
                    expressions.extend(
                        keyword.value
                        for keyword in node.keywords
                        if keyword.arg == "next_label"
                    )
                for expression in expressions:
                    source_messages.update(
                        self._literal_messages(expression)
                    )

        catalog_path = (
            LOCALE_DIR / "en_GB" / "LC_MESSAGES" / f"{DOMAIN}.mo"
        )
        with catalog_path.open("rb") as stream:
            catalog = gettext.GNUTranslations(stream)
        catalog_messages = {
            message
            for message in catalog._catalog
            if isinstance(message, str) and message
        }
        self.assertEqual(catalog_messages, source_messages)

    def test_ko_th_tr_catalogs_have_no_foreign_script_leaks(self):
        import re

        checks = (
            ("ko", re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]"), "Japanese/Han"),
            ("th", re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]"), "CJK"),
            ("tr", re.compile(r"[\u0400-\u04ff]"), "Cyrillic"),
        )
        for lang, pattern, label in checks:
            catalog_path = LOCALE_DIR / lang / "LC_MESSAGES" / f"{DOMAIN}.mo"
            with catalog_path.open("rb") as stream:
                catalog = gettext.GNUTranslations(stream)
            leaks = [
                (msgid, msgstr)
                for msgid, msgstr in catalog._catalog.items()
                if isinstance(msgid, str)
                and msgid
                and isinstance(msgstr, str)
                and pattern.search(msgstr)
            ]
            self.assertEqual(leaks, [], f"{lang} catalog contains {label} leaks: {leaks}")

        clear_translation_cache()
        self.assertEqual(_("Apply this manual disk layout?", "ko"), "이 수동 디스크 레이아웃을 적용하시겠습니까?")
        self.assertEqual(_("Apply Layout and Install", "ko"), "레이아웃 적용 및 설치")
        self.assertEqual(
            _("New empty GPT — every existing partition will be deleted", "th"),
            "GPT ว่างใหม่ — พาร์ติชันที่มีอยู่ทั้งหมดจะถูกลบออก",
        )
        self.assertEqual(_("Deploy recovery environment", "tr"), "Kurtarma ortamını kur")

    @classmethod
    def _literal_messages(cls, expression):
        if isinstance(expression, ast.Constant) and isinstance(
            expression.value, str
        ):
            return {expression.value}
        if isinstance(expression, ast.IfExp):
            return cls._literal_messages(
                expression.body
            ) | cls._literal_messages(expression.orelse)
        return set()
