#!/usr/bin/env python3
"""Verify all ALSA UCM2 configuration files stay within supported Syntax level."""
import argparse
from pathlib import Path
import re
import sys


SYNTAX_RE = re.compile(r"^\s*Syntax\s+(\d+)\b")


def scan_ucm2_tree(ucm2_dir: Path, max_syntax: int) -> tuple[int, int, list[tuple[Path, int, int]]]:
    checked_files = 0
    max_found = 0
    violations: list[tuple[Path, int, int]] = []

    for conf in sorted(ucm2_dir.rglob("*.conf")):
        if not conf.is_file() or conf.is_symlink():
            continue
        checked_files += 1
        text = conf.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.lstrip()
            if not stripped or stripped.startswith("#"):
                continue
            m = SYNTAX_RE.match(line)
            if not m:
                continue
            version = int(m.group(1))
            if version > max_found:
                max_found = version
            if version > max_syntax:
                violations.append((conf.relative_to(ucm2_dir), lineno, version))

    return checked_files, max_found, violations


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate ALSA UCM2 Syntax versions.")
    parser.add_argument("ucm2_dir", type=Path, help="Path to the ucm2 directory")
    parser.add_argument("--max-syntax", type=int, default=8, help="Maximum allowed UCM2 Syntax version")
    args = parser.parse_args()

    if not args.ucm2_dir.is_dir():
        print(f"ERROR: UCM2 directory does not exist: {args.ucm2_dir}", file=sys.stderr)
        return 1

    checked_files, max_found, violations = scan_ucm2_tree(args.ucm2_dir, args.max_syntax)
    if checked_files == 0 or max_found == 0:
        print(
            f"ERROR: No UCM2 Syntax declarations found under {args.ucm2_dir} (checked {checked_files} .conf files).",
            file=sys.stderr,
        )
        return 1

    if violations:
        print(
            f"ERROR: Found {len(violations)} UCM2 file(s) exceeding max supported Syntax {args.max_syntax}:",
            file=sys.stderr,
        )
        for rel_path, lineno, version in violations:
            print(f"  - {rel_path}:{lineno}: Syntax {version} (> {args.max_syntax})", file=sys.stderr)
        return 1

    print(
        f"OK: Verified {checked_files} UCM2 .conf files under {args.ucm2_dir} "
        f"(max Syntax found: {max_found} <= allowed {args.max_syntax})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
