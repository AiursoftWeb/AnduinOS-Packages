import re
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
        missing = []
        call_re = re.compile(r'\bi18n(?:_f)?\(\s*"((?:[^"\\]|\\.)*)"')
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


if __name__ == "__main__":
    unittest.main()
