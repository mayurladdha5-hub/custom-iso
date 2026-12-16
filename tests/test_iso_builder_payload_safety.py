import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.builder.common_functions import BuildError
from backend.iso_builder import IsoBuilder


class IsoBuilderPayloadSafetyTests(unittest.TestCase):
    def make_builder(self, root):
        root = Path(root)
        payload = root / "payload"
        payload.mkdir()
        (payload / "TruWipe").write_bytes(b"original executable")
        (payload / "TruWipe").chmod(0o755)
        config = SimpleNamespace(
            source_iso=root / "source.iso",
            output_iso=root / "output.iso",
            truwipe_build=payload,
            workspace=root / "workspace",
            aggressive_debloat=False,
            logs_dir=root / "logs",
        )
        return IsoBuilder(config), payload

    def run_mocked_build(self, builder, phase5):
        with (
            patch.object(builder, "validate_environment"),
            patch("backend.iso_builder.create_workspace"),
            patch("backend.iso_builder.create_logger", return_value=None),
            patch.object(builder, "run_phase1"),
            patch.object(builder, "run_chroot_phases"),
            patch.object(builder, "run_phase5", side_effect=phase5),
        ):
            return builder.build()

    def test_selected_payload_must_remain_unchanged_after_success(self):
        with tempfile.TemporaryDirectory() as temp:
            builder, payload = self.make_builder(temp)
            output_iso = Path(temp) / "output.iso"

            def phase5():
                output_iso.write_bytes(b"iso")
                (payload / "TruWipe").write_bytes(b"modified")
                return output_iso

            with self.assertRaisesRegex(BuildError, "changed after the build started"):
                self.run_mocked_build(builder, phase5)

    def test_payload_change_is_reported_when_an_earlier_phase_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            builder, payload = self.make_builder(temp)

            def fail_phase1():
                (payload / "TruWipe").write_bytes(b"modified")
                raise RuntimeError("phase failed")

            with (
                patch.object(builder, "validate_environment"),
                patch("backend.iso_builder.create_workspace"),
                patch("backend.iso_builder.create_logger", return_value=None),
                patch.object(builder, "run_phase1", side_effect=fail_phase1),
            ):
                with self.assertRaisesRegex(
                    BuildError,
                    "(?s)phase failed.*selected TruWipe build was modified",
                ):
                    builder.build()

    def test_unchanged_payload_allows_successful_build(self):
        with tempfile.TemporaryDirectory() as temp:
            builder, _payload = self.make_builder(temp)
            output_iso = Path(temp) / "output.iso"

            def phase5():
                output_iso.write_bytes(b"iso")
                return output_iso

            self.assertEqual(self.run_mocked_build(builder, phase5), output_iso)

    def test_non_aggressive_build_still_requires_fresh_isolated_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            builder, _payload = self.make_builder(temp)
            with (
                patch("backend.iso_builder.require_root"),
                patch("backend.iso_builder.validate_config"),
            ):
                with self.assertRaisesRegex(BuildError, "dedicated per-build workspace"):
                    builder.validate_environment()


if __name__ == "__main__":
    unittest.main()
