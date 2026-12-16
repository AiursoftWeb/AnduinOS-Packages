from pathlib import Path
import unittest
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
UUID = "arcmenu@arcmenu.com"


def packaged_suites() -> tuple[str, ...]:
    project = ET.parse(ROOT / "gnome-shell-extension-arcmenu.aosproj")
    target_suites = project.findtext(".//TargetSuites")
    if not target_suites:
        raise AssertionError("The package does not declare TargetSuites")
    return tuple(suite.removesuffix("-addon") for suite in target_suites.split())


def split_top_level_args(call_body: str) -> list[str]:
    """Split a JS argument list at top-level commas, respecting nesting and strings."""
    args: list[str] = []
    current: list[str] = []
    depth = 0
    quote: str | None = None
    escaped = False
    i = 0
    while i < len(call_body):
        ch = call_body[i]
        if quote is not None:
            current.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch == "/" and i + 1 < len(call_body) and call_body[i + 1] == "/":
            nl = call_body.find("\n", i)
            if nl == -1:
                break
            i = nl + 1
            continue
        if ch == "/" and i + 1 < len(call_body) and call_body[i + 1] == "*":
            end = call_body.find("*/", i + 2)
            if end == -1:
                break
            i = end + 2
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            current.append(ch)
        elif ch in "([{":
            depth += 1
            current.append(ch)
        elif ch in ")]}":
            depth -= 1
            current.append(ch)
        elif ch == "," and depth == 0:
            arg = "".join(current).strip()
            if arg:
                args.append(arg)
            current = []
        else:
            current.append(ch)
        i += 1
    tail = "".join(current).strip()
    if tail:
        args.append(tail)
    return args


def find_untracked_connect_object_calls(js_path: Path) -> list[tuple[int, str]]:
    """Return (line_number, snippet) for connectObject() calls missing a tracking object."""
    text = js_path.read_text(encoding="utf-8")
    needle = ".connectObject("
    findings: list[tuple[int, str]] = []
    pos = 0
    while True:
        idx = text.find(needle, pos)
        if idx == -1:
            break
        start = idx + len(needle)
        depth = 1
        quote: str | None = None
        escaped = False
        i = start
        while i < len(text) and depth > 0:
            ch = text[i]
            if quote is not None:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == quote:
                    quote = None
            else:
                if ch in ("'", '"', "`"):
                    quote = ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
            i += 1
        body = text[start : i - 1]
        args = split_top_level_args(body)
        has_spread = any(arg.startswith("...") for arg in args[:-1])
        min_args = 2 if has_spread else 3
        # connectObject takes one or more (signal, handler[, ConnectFlags]) tuples
        # followed by a required trailing tracking object. An argument list whose
        # final argument is a function/arrow, ConnectFlags, or spread omits the tracker.
        if len(args) < min_args:
            line = text.count("\n", 0, idx) + 1
            findings.append((line, body.strip()))
        else:
            last = args[-1]
            if (
                "=>" in last
                or last.startswith("function")
                or last.startswith("...")
                or ".bind(" in last
                or "ConnectFlags" in last
            ):
                line = text.count("\n", 0, idx) + 1
                findings.append((line, body.strip()))
        pos = i
    return findings


class Gnome51PatchTests(unittest.TestCase):
    def test_all_connect_object_calls_pass_a_tracking_object(self):
        for suite in packaged_suites():
            ext_dir = ROOT / "deploy" / suite / UUID
            self.assertTrue(
                ext_dir.is_dir(),
                f"{suite}: extension directory missing; run download.sh first",
            )
            violations: list[str] = []
            for js_file in sorted(ext_dir.rglob("*.js")):
                for line, snippet in find_untracked_connect_object_calls(js_file):
                    rel = js_file.relative_to(ext_dir)
                    violations.append(f"{suite}/{rel}:{line}: {snippet}")
            self.assertEqual(
                violations,
                [],
                "Found connectObject() calls missing a tracking object "
                "(triggers GNOME Shell 51 'No object to track signals'):\n"
                + "\n".join(violations),
            )

    def test_search_entry_closes_entry_menu_without_animation(self):
        expected = (
            "this.menu.close("
            "ShellVersion >= 51 ? {animate: false} : BoxPointer.PopupAnimation.NONE);"
        )
        for suite in packaged_suites():
            menu_widgets = ROOT / "deploy" / suite / UUID / "menuWidgets.js"
            source = menu_widgets.read_text(encoding="utf-8")
            self.assertIn(
                expected,
                source,
                f"{suite}: SearchEntry popup-menu handler must close this.menu without animation",
            )


if __name__ == "__main__":
    unittest.main()
