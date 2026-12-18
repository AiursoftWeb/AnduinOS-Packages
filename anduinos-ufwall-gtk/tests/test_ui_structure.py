import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class UiContainerStructureTests(unittest.TestCase):
    def test_entry_rows_are_not_nested_inside_action_rows(self):
        """AdwEntryRow is a GtkListBoxRow subclass and must not be added as a prefix/suffix."""
        entry_row_vars = re.compile(r"let\s+(\w+)\s*=\s*adw::EntryRow::")
        violations = []
        for source in (ROOT / "src").rglob("*.rs"):
            content = source.read_text(encoding="utf-8")
            for match in entry_row_vars.finditer(content):
                var = re.escape(match.group(1))
                nested = re.search(rf"\.add_(?:prefix|suffix)\(\s*&{var}\s*\)", content)
                if nested:
                    line = content.count("\n", 0, nested.start()) + 1
                    violations.append(f"{source.relative_to(ROOT)}:{line} ({match.group(1)})")
        self.assertEqual([], violations)


if __name__ == "__main__":
    unittest.main()
