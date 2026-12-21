import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from backend.builder.common_functions import BuildError
from backend.builder.xorg_nuitka import XorgNuitkaBuilder


class XorgAptSafetyTests(unittest.TestCase):
    def make_builder(self, aggressive=False):
        with tempfile.TemporaryDirectory() as temp:
            config = SimpleNamespace(
                chroot_dir=Path(temp) / "chroot",
                truwipe_build=Path(temp) / "payload",
                aggressive_debloat=aggressive,
            )
            return XorgNuitkaBuilder(config)

    def test_i386_removal_helper_refuses_unapproved_package_purge(self):
        builder = self.make_builder(aggressive=False)
        builder.run_chroot = Mock(
            side_effect=[
                subprocess.CompletedProcess([], 0, stdout="i386\n", stderr=None),
                subprocess.CompletedProcess(
                    [], 0, stdout="libdemo:i386\tinstalled\n", stderr=None
                ),
            ]
        )
        with self.assertRaisesRegex(BuildError, "legacy Phase 3 i386 purge is disabled"):
            builder.remove_i386_architecture()
        self.assertFalse(
            any("apt-get" in call.args[0] for call in builder.run_chroot.call_args_list)
        )

    def test_intel_driver_helper_refuses_unapproved_package_purge(self):
        builder = self.make_builder()
        builder.run_chroot = Mock(
            return_value=subprocess.CompletedProcess(
                [], 0, stdout="install ok installed", stderr=None
            )
        )
        with self.assertRaisesRegex(BuildError, "Automatic removal.*disabled"):
            builder.check_legacy_intel_driver()
        builder.run_chroot.assert_called_once()
        self.assertNotIn("apt-get", builder.run_chroot.call_args.args[0])

    def test_package_install_downloads_before_network_isolated_install(self):
        builder = self.make_builder()
        builder.run_chroot = Mock()

        builder.install_packages("picom")

        calls = builder.run_chroot.call_args_list
        self.assertEqual(len(calls), 4)
        for download_call, install_call in (calls[:2], calls[2:]):
            self.assertIn("--download-only", download_call.args[0])
            self.assertTrue(download_call.kwargs["share_network"])
            self.assertIn("--no-download", install_call.args[0])
            self.assertNotIn("share_network", install_call.kwargs)


if __name__ == "__main__":
    unittest.main()
