import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.builder.common_functions import BuildError
from backend.builder.recompress_iso import (
    MAX_FINAL_ISO_BYTES,
    RecompressIsoBuilder,
)


class RecompressSafetyTests(unittest.TestCase):
    def make_builder(self, root):
        root = Path(root)
        config = SimpleNamespace(
            chroot_dir=root / "chroot",
            iso_extract=root / "iso-extract",
            source_iso=root / "source.iso",
            output_iso=root / "output.iso",
            build_output=root / "build-output",
            truwipe_build=root / "payload",
        )
        config.build_output.mkdir(exist_ok=True)
        return RecompressIsoBuilder(config)

    def test_iso_limit_measures_entire_file_and_is_strict(self):
        with tempfile.TemporaryDirectory() as temp:
            iso = Path(temp) / "candidate.iso"
            iso.write_bytes(b"x" * 32)
            self.assertEqual(RecompressIsoBuilder.validate_final_iso_size(iso), 32)
            iso.write_bytes(b"")
            with iso.open("wb") as stream:
                stream.truncate(MAX_FINAL_ISO_BYTES)
            with self.assertRaisesRegex(BuildError, "was not published"):
                RecompressIsoBuilder.validate_final_iso_size(iso)

    def test_casper_single_layer_config_resolves_to_one_expected_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            builder = self.make_builder(root)
            initrd = root / "initrd"
            initrd.write_bytes(b"fixture")

            def unpack_fixture(command, **_kwargs):
                destination = Path(command[-1])
                conf = destination / "main/conf/conf.d/default-layer.conf"
                conf.parent.mkdir(parents=True)
                conf.write_text("LAYERFS_PATH=truwipe.squashfs\n")

            with patch("backend.builder.recompress_iso.run_command", side_effect=unpack_fixture):
                primary, layers = builder.read_casper_layer_paths(initrd)

            self.assertEqual(primary, "casper/truwipe.squashfs")
            self.assertEqual(layers, ["casper/truwipe.squashfs"])

    def test_casper_verifier_checks_single_layer_at_configured_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            builder = self.make_builder(root)
            builder.staging_dir = root / "staging"
            builder.primary_casper_layer = "casper/truwipe.squashfs"
            image = builder.staging_dir / builder.primary_casper_layer
            image.parent.mkdir(parents=True)
            image.write_bytes(b"squashfs-fixture")
            (builder.staging_dir / "casper/initrd").write_bytes(b"initrd-fixture")
            with (
                patch.object(
                    builder,
                    "read_casper_layer_paths",
                    return_value=("casper/truwipe.squashfs", ["casper/truwipe.squashfs"]),
                ),
                patch.object(builder, "verify_squashfs") as verify_squashfs,
                patch.object(builder, "verify_empty_squashfs") as verify_empty,
            ):
                builder.verify_casper_layers()
            verify_squashfs.assert_called_once_with(image)
            verify_empty.assert_not_called()

    def test_casper_verifier_rejects_stale_layer_reference(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            builder = self.make_builder(root)
            builder.staging_dir = root / "staging"
            builder.primary_casper_layer = "casper/truwipe.squashfs"
            image = builder.staging_dir / builder.primary_casper_layer
            image.parent.mkdir(parents=True)
            image.write_bytes(b"squashfs-fixture")
            (builder.staging_dir / "casper/initrd").write_bytes(b"initrd-fixture")
            with (
                patch.object(
                    builder,
                    "read_casper_layer_paths",
                    return_value=(
                        "casper/truwipe.squashfs",
                        ["casper/truwipe.squashfs", "casper/minimal.squashfs"],
                    ),
                ),
                patch.object(builder, "verify_squashfs"),
            ):
                with self.assertRaisesRegex(BuildError, "no corresponding file"):
                    builder.verify_casper_layers()

    def test_truwipe_payload_hashes_must_match(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            builder = self.make_builder(root)
            source = root / "payload"
            dest = root / "chroot/opt/.phoenix/TruWipe"
            source.mkdir()
            dest.mkdir(parents=True)
            for folder in (source, dest):
                exe = folder / "TruWipe"
                exe.write_bytes(b"unchanged executable")
                exe.chmod(0o755)
                (folder / "qt.conf").write_text("plugins=plugins\n")
                (folder / "plugins").mkdir()
                (folder / "plugins/platforms").write_bytes(b"platform plugin")
            builder.chroot_dir = root / "chroot"
            builder.config.truwipe_build = source
            builder.verify_truwipe_payload()
            (dest / "plugins/platforms").write_bytes(b"changed")
            with self.assertRaisesRegex(BuildError, "does not exactly match"):
                builder.verify_truwipe_payload()

    def test_truwipe_payload_mode_changes_are_detected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            builder = self.make_builder(root)
            source = root / "payload"
            dest = root / "chroot/opt/.phoenix/TruWipe"
            source.mkdir()
            dest.mkdir(parents=True)
            for folder in (source, dest):
                executable = folder / "TruWipe"
                executable.write_bytes(b"executable")
                executable.chmod(0o755)
            builder.chroot_dir = root / "chroot"
            builder.config.truwipe_build = source
            builder.verify_truwipe_payload()
            (dest / "TruWipe").chmod(0o644)
            with self.assertRaisesRegex(BuildError, "does not exactly match"):
                builder.verify_truwipe_payload()


if __name__ == "__main__":
    unittest.main()
