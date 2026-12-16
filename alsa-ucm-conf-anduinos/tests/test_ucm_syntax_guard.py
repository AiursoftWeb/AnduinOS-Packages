"""Verify ALSA UCM2 Syntax compatibility guard and download.sh contract."""
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
VERIFIER = ROOT / "scripts" / "verify-ucm-syntax.py"
DOWNLOAD_SH = ROOT / "download.sh"


class UcmSyntaxGuardTests(unittest.TestCase):
    def test_download_script_pins_commit_and_enforces_max_syntax_8(self):
        script = DOWNLOAD_SH.read_text(encoding="utf-8")
        commit_match = re.search(r'^ALSA_COMMIT="([0-9a-f]{40})"', script, re.MULTILINE)
        self.assertIsNotNone(commit_match, "download.sh must pin a 40-char ALSA_COMMIT")

        syntax_match = re.search(r"^MAX_UCM_SYNTAX=(\d+)\b", script, re.MULTILINE)
        self.assertIsNotNone(syntax_match, "download.sh must declare MAX_UCM_SYNTAX")
        self.assertLessEqual(
            int(syntax_match.group(1)),
            8,
            "MAX_UCM_SYNTAX must not exceed 8 until all target suites ship alsa-lib supporting higher Syntax",
        )
        self.assertIn("scripts/verify-ucm-syntax.py", script)

    def _run_verifier(self, ucm2_dir: Path, max_syntax: int = 8) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(VERIFIER), str(ucm2_dir), "--max-syntax", str(max_syntax)],
            capture_output=True,
            text=True,
        )

    def test_verifier_accepts_syntax_up_to_8_and_ignores_comments(self):
        with tempfile.TemporaryDirectory() as td:
            ucm2 = Path(td) / "ucm2"
            (ucm2 / "HDA").mkdir(parents=True)
            (ucm2 / "ucm.conf").write_text("Syntax 4\n", encoding="utf-8")
            (ucm2 / "HDA" / "HDA.conf").write_text(
                "# Syntax 10 in comment must be ignored\nSyntax 8\n",
                encoding="utf-8",
            )
            res = self._run_verifier(ucm2, max_syntax=8)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("max Syntax found: 8 <= allowed 8", res.stdout)

    def test_verifier_rejects_syntax_10(self):
        with tempfile.TemporaryDirectory() as td:
            ucm2 = Path(td) / "ucm2"
            (ucm2 / "HDA").mkdir(parents=True)
            (ucm2 / "Intel" / "sof-hda-dsp").mkdir(parents=True)
            (ucm2 / "HDA" / "HDA.conf").write_text("Syntax 10\n", encoding="utf-8")
            (ucm2 / "Intel" / "sof-hda-dsp" / "sof-hda-dsp.conf").write_text("Syntax 10\n", encoding="utf-8")
            res = self._run_verifier(ucm2, max_syntax=8)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("HDA/HDA.conf:1: Syntax 10", res.stderr)
            self.assertIn("Intel/sof-hda-dsp/sof-hda-dsp.conf:1: Syntax 10", res.stderr)

    def test_verifier_rejects_empty_tree(self):
        with tempfile.TemporaryDirectory() as td:
            ucm2 = Path(td) / "ucm2"
            ucm2.mkdir()
            res = self._run_verifier(ucm2, max_syntax=8)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("No UCM2 Syntax declarations found", res.stderr)


if __name__ == "__main__":
    unittest.main()
