from pathlib import Path
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
PKG = HERE.parent


class RecoveryInputRouterTests(unittest.TestCase):
    def test_evdev_input_router_state_machine(self):
        with tempfile.TemporaryDirectory(prefix="recovery-input-test-") as tmp:
            binary = Path(tmp) / "test_input"
            subprocess.run(
                [
                    "gcc",
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-DRECOVERY_INPUT_NO_LVGL",
                    str(PKG / "src/input.c"),
                    str(HERE / "test_input.c"),
                    "-o",
                    str(binary),
                ],
                check=True,
            )
            result = subprocess.run([str(binary)], check=True, capture_output=True, text=True)
            self.assertIn("All recovery input unit tests passed.", result.stdout)


if __name__ == "__main__":
    unittest.main()
