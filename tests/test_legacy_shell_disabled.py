import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
LEGACY_ENTRY_POINTS = (
    "iso_build/24-noble/build.sh",
    "iso_build/24-noble/01-extract-mount.sh",
    "iso_build/24-noble/02-chroot-debloat.sh",
    "iso_build/24-noble/03-xorg-nuitka-integration.sh",
    "iso_build/24-noble/04-kiosk-autostart.sh",
    "iso_build/24-noble/05-recompress-build-iso.sh",
    "iso_build/24-noble/payloads/debloat-payload.sh",
    "iso_build/24-noble/payloads/xorg-nuitka-payload.sh",
    "iso_build/24-noble/payloads/final-cleanup-payload.sh",
    "iso_build/24-noble/payloads/kiosk-autostart-payload.sh",
)


class LegacyShellDisabledTests(unittest.TestCase):
    def test_legacy_mutating_scripts_exit_before_workflow_commands(self):
        for relative in LEGACY_ENTRY_POINTS:
            with self.subTest(script=relative):
                content = (PROJECT_ROOT / relative).read_text(encoding="utf-8")
                lines = content.splitlines()
                guard_lines = [
                    index for index, line in enumerate(lines)
                    if line.strip() == "exit 78"
                ]
                self.assertEqual(len(guard_lines), 1)
                guard_index = guard_lines[0]
                executable_lines = [
                    line.strip()
                    for line in lines
                    if line.strip()
                    and not line.lstrip().startswith("#")
                ]
                self.assertEqual(executable_lines[0], "set -euo pipefail")
                self.assertTrue(executable_lines[1].startswith("echo "))
                self.assertEqual(executable_lines[2], "exit 78")
                self.assertTrue(
                    any("disabled" in line.lower() for line in lines[:guard_index])
                )
                for unsafe in ("apt-get purge", "apt-get autoremove", "xorriso -as mkisofs"):
                    if unsafe in content:
                        self.assertLess(content.index("exit 78"), content.index(unsafe))


if __name__ == "__main__":
    unittest.main()
