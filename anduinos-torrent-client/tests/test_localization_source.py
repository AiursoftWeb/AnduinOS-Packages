import gettext
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUST_STRING = r'"(?:[^"\\]|\\.)*"'


class LocalizationSourceTests(unittest.TestCase):
    def test_ui_text_is_not_a_raw_rust_literal(self):
        pattern = re.compile(
            rf"\.(?:set_)?(?:label|title|subtitle|heading|body|description|"
            rf"placeholder_text|tooltip_text)\s*\(\s*(?:Some\s*\(\s*)?&?({RUST_STRING})",
            re.DOTALL,
        )
        violations = []
        for source in (ROOT / "crates/app/src").rglob("*.rs"):
            if source.name == "i18n.rs":
                continue
            content = source.read_text(encoding="utf-8")
            for match in pattern.finditer(content):
                if not any(character.isalpha() for character in match.group(1)):
                    continue
                line = content.count("\n", 0, match.start()) + 1
                violations.append(f"{source.relative_to(ROOT)}:{line}")
        self.assertEqual([], violations)

    def test_gettext_calls_exist_in_pot_template(self):
        pot = (ROOT / "po/anduinos-torrent-client.pot").read_text(encoding="utf-8")
        pot_ids = set(re.findall(r'^msgid "((?:[^"\\]|\\.)*)"$', pot, re.MULTILINE))
        pot_plurals = set(
            re.findall(
                r'^msgid "((?:[^"\\]|\\.)*)"\nmsgid_plural "((?:[^"\\]|\\.)*)"$',
                pot,
                re.MULTILINE,
            )
        )
        missing = []
        call_re = re.compile(r'\bi18n(?:_f)?\(\s*"((?:[^"\\]|\\.)*)"')
        plural_re = re.compile(
            r'\bni18n(?:_f)?\(\s*"((?:[^"\\]|\\.)*)"\s*,\s*"((?:[^"\\]|\\.)*)"',
            re.DOTALL,
        )
        for source in (ROOT / "crates/app/src").rglob("*.rs"):
            if source.name == "i18n.rs":
                continue
            text = source.read_text(encoding="utf-8")
            # Ignore #[cfg(test)] sections when checking production catalog coverage
            prod_text = text.split("#[cfg(test)]", 1)[0]
            for match in call_re.finditer(prod_text):
                if match.group(1) not in pot_ids:
                    line = prod_text.count("\n", 0, match.start()) + 1
                    missing.append(f"{source.relative_to(ROOT)}:{line}: {match.group(1)}")
            for match in plural_re.finditer(prod_text):
                pair = (match.group(1), match.group(2))
                if pair not in pot_plurals:
                    line = prod_text.count("\n", 0, match.start()) + 1
                    missing.append(
                        f"{source.relative_to(ROOT)}:{line}: plural {pair[0]!r} / {pair[1]!r}"
                    )
        blp_re = re.compile(r'_\(\s*"((?:[^"\\]|\\.)*)"\s*\)')
        for blp in (ROOT / "crates/app/src/ui").rglob("*.blp"):
            text = blp.read_text(encoding="utf-8")
            for match in blp_re.finditer(text):
                if match.group(1) not in pot_ids:
                    line = text.count("\n", 0, match.start()) + 1
                    missing.append(f"{blp.relative_to(ROOT)}:{line}: {match.group(1)}")
        for dynamic_status in ("Idle", "Working", "Updating", "Error"):
            if dynamic_status not in pot_ids:
                missing.append(f"tracker status missing from POT: {dynamic_status}")
        self.assertEqual([], missing)

    def test_compiled_mo_plurals_and_eta_render_correctly(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)

            def load_mo(locale_name: str) -> gettext.GNUTranslations:
                po = ROOT / f"po/{locale_name}.po"
                mo = tmp / f"{locale_name}.mo"
                subprocess.run(
                    ["msgfmt", "--check", str(po), "-o", str(mo)],
                    check=True,
                )
                with mo.open("rb") as fh:
                    return gettext.GNUTranslations(fh)

            ru = load_mo("ru_RU")
            self.assertEqual(ru.ngettext("{count} transfer", "{count} transfers", 1), "{count} передача")
            self.assertEqual(ru.ngettext("{count} transfer", "{count} transfers", 2), "{count} передачи")
            self.assertEqual(ru.ngettext("{count} transfer", "{count} transfers", 5), "{count} передач")
            self.assertEqual(ru.ngettext("{count} transfer", "{count} transfers", 21), "{count} передача")
            self.assertEqual(ru.gettext("{hours}h {mins}m"), "{hours} ч {mins} мин")

            pl = load_mo("pl_PL")
            self.assertEqual(pl.ngettext("{count} peer", "{count} peers", 1), "{count} peer")
            self.assertEqual(pl.ngettext("{count} peer", "{count} peers", 3), "{count} peery")
            self.assertEqual(pl.ngettext("{count} peer", "{count} peers", 5), "{count} peerów")

            ar = load_mo("ar_SA")
            self.assertEqual(ar.ngettext("{count} peer", "{count} peers", 2), "قرينان ({count})")
            self.assertEqual(ar.ngettext("{count} peer", "{count} peers", 5), "{count} أقران")

            zh = load_mo("zh_CN")
            self.assertEqual(zh.gettext("{days}d {hours}h"), "{days}天 {hours}小时")
            self.assertEqual(zh.gettext("{mins}m {secs}s"), "{mins}分 {secs}秒")

            en_gb = load_mo("en_GB")
            self.assertEqual(
                en_gb.ngettext(
                    "This removes the transfer from your list.",
                    "This removes these transfers from your list.",
                    1,
                ),
                "This removes the transfer from your list.",
            )
            self.assertEqual(
                en_gb.ngettext(
                    "This removes the transfer from your list.",
                    "This removes these transfers from your list.",
                    5,
                ),
                "This removes these transfers from your list.",
            )
            self.assertEqual(
                en_gb.ngettext("Removed {count} transfer", "Removed {count} transfers", 5),
                "Removed {count} transfers",
            )
            self.assertEqual(
                en_gb.ngettext("Paused {count} transfer", "Paused {count} transfers", 1),
                "Paused {count} transfer",
            )
            self.assertEqual(
                en_gb.ngettext("Paused {count} transfer", "Paused {count} transfers", 3),
                "Paused {count} transfers",
            )
            self.assertEqual(
                ru.ngettext("Removed {count} transfer", "Removed {count} transfers", 5),
                "Удалено {count} передач",
            )


if __name__ == "__main__":
    unittest.main()
