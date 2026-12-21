import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.builder.chroot_debloat import (
    UNWANTED_DIRECTORIES,
    ChrootDebloatBuilder,
)
from backend.builder.common_functions import BuildError


def make_plan(builder, packages=("firefox",)):
    package_info = {
        package: {
            "version": "1.0",
            "architecture": "amd64",
            "essential": False,
            "protected": False,
        }
        for package in sorted(set(packages) | {"firefox"})
    }
    payload = {
        "schema": 1,
        "selected_packages": ["firefox"],
        "installation_packages": [],
        "protected_candidates": [],
        "removal_packages": sorted(packages),
        "installed_packages": package_info,
        "installed_size_kib": {
            package: 100 for package in sorted(packages)
        },
    }
    return {
        "payload": payload,
        "plan_hash": builder.hash_plan_payload(payload),
        "simulation_output": "Purg firefox [1.0]\n",
        "estimated_savings_kib": len(packages) * 100,
        "essential_removals": [],
        "protected_removals": [],
        "installation_packages": [],
        "essential_check": "passed",
        "protected_check": "passed",
        "safe_to_execute": True,
    }


class ChrootDebloatSafetyTests(unittest.TestCase):
    def make_builder(self, workspace=None):
        if workspace is None:
            workspace = Path(tempfile.mkdtemp(prefix="truwipe-debloat-test-"))
        config = SimpleNamespace(
            aggressive_debloat=True,
            workspace=Path(workspace),
            chroot_dir=Path(workspace) / "chroot",
        )
        return ChrootDebloatBuilder(config)

    def test_simulation_output_handles_merged_stderr_none(self):
        builder = self.make_builder()
        metadata = {
            "firefox": {
                "version": "1.0",
                "architecture": "amd64",
                "installed_size_kib": 100,
                "essential": False,
                "protected": False,
            }
        }
        simulation_text = "Purg firefox [1.0]\n"
        with (
            patch.object(builder, "get_installed_safety_metadata", return_value=metadata),
            patch.object(builder, "select_packages_for_removal", return_value=["firefox"]),
            patch.object(
                builder,
                "run_chroot",
                return_value=subprocess.CompletedProcess(
                    args=["apt-get"], returncode=0, stdout=simulation_text, stderr=None
                ),
            ),
        ):
            plan = builder.create_removal_plan()

        self.assertEqual(plan["simulation_output"], simulation_text)
        self.assertEqual(plan["payload"]["removal_packages"], ["firefox"])

    def test_package_owned_documentation_is_not_wiped_as_a_directory(self):
        self.assertNotIn("usr/share/doc", UNWANTED_DIRECTORIES)
        self.assertNotIn("usr/share/man", UNWANTED_DIRECTORIES)

    def test_apt_install_and_upgrade_actions_make_plan_unsafe(self):
        builder = self.make_builder()
        metadata = {
            "firefox": {
                "version": "1.0",
                "architecture": "amd64",
                "installed_size_kib": 100,
                "essential": False,
                "protected": False,
            }
        }
        # APT uses Inst for both a fresh installation and an in-place upgrade.
        output = "Inst helper-package (2.0 repo)\nInst firefox [1.0] (2.0 repo)\nPurg firefox [1.0]\n"
        with (
            patch.object(builder, "get_installed_safety_metadata", return_value=metadata),
            patch.object(builder, "select_packages_for_removal", return_value=["firefox"]),
            patch.object(
                builder,
                "run_chroot",
                return_value=subprocess.CompletedProcess(
                    args=["apt-get"], returncode=0, stdout=output, stderr=None
                ),
            ),
        ):
            plan = builder.create_removal_plan()

        self.assertEqual(
            plan["installation_packages"], ["firefox", "helper-package"]
        )
        self.assertEqual(
            plan["payload"]["installation_packages"],
            ["firefox", "helper-package"],
        )
        self.assertFalse(plan["safe_to_execute"])

    def test_essential_package_rejection(self):
        builder = self.make_builder()
        plan = make_plan(builder)
        plan["payload"]["installed_packages"]["firefox"]["essential"] = True
        plan["plan_hash"] = builder.hash_plan_payload(plan["payload"])
        plan["essential_removals"] = ["firefox"]
        plan["essential_check"] = "failed"
        plan["safe_to_execute"] = False
        with tempfile.TemporaryDirectory() as workspace:
            builder.config.workspace = Path(workspace)
            builder.approval_callback = Mock()
            with patch.object(builder, "create_removal_plan", return_value=plan):
                with self.assertRaisesRegex(BuildError, "Essential packages"):
                    builder.obtain_plan_approval()
        builder.approval_callback.assert_called_once()

    def test_protected_package_rejection(self):
        builder = self.make_builder()
        plan = make_plan(builder)
        plan["payload"]["installed_packages"]["firefox"]["protected"] = True
        plan["plan_hash"] = builder.hash_plan_payload(plan["payload"])
        plan["protected_removals"] = ["firefox"]
        plan["protected_check"] = "failed"
        plan["safe_to_execute"] = False
        with tempfile.TemporaryDirectory() as workspace:
            builder.config.workspace = Path(workspace)
            builder.approval_callback = Mock()
            with patch.object(builder, "create_removal_plan", return_value=plan):
                with self.assertRaisesRegex(BuildError, "Protected packages"):
                    builder.obtain_plan_approval()

    def test_persisted_plan_hash_mismatch_is_rejected(self):
        builder = self.make_builder()
        plan = make_plan(builder)
        with tempfile.TemporaryDirectory() as workspace:
            builder.config.workspace = Path(workspace)
            builder.persist_removal_plan(plan)
            document = json.loads(Path(plan["plan_path"]).read_text())
            document["payload"]["selected_packages"] = ["thunderbird"]
            Path(plan["plan_path"]).write_text(json.dumps(document))
            with self.assertRaisesRegex(BuildError, "changed after it was displayed"):
                builder.verify_persisted_plan(plan)

    def test_approval_rejection_stops_without_chroot_commands(self):
        builder = self.make_builder()
        plan = make_plan(builder)
        with tempfile.TemporaryDirectory() as workspace:
            builder.config.workspace = Path(workspace)
            builder.approval_callback = Mock(return_value=None)
            with (
                patch.object(builder, "create_removal_plan", return_value=plan),
                patch.object(builder, "run_chroot") as run_chroot,
            ):
                with self.assertRaisesRegex(BuildError, "not explicitly approved"):
                    builder.obtain_plan_approval()
            run_chroot.assert_not_called()

    def test_changed_simulation_requires_second_approval(self):
        builder = self.make_builder()
        first = make_plan(builder)
        second = make_plan(builder, packages=("firefox", "thunderbird"))
        callback = Mock(side_effect=[first["plan_hash"], second["plan_hash"]])
        builder.approval_callback = callback
        with tempfile.TemporaryDirectory() as workspace:
            builder.config.workspace = Path(workspace)
            with patch.object(
                builder,
                "create_removal_plan",
                side_effect=[first, second, second],
            ):
                builder.obtain_plan_approval()
        self.assertEqual(callback.call_count, 2)
        self.assertEqual(builder._approved_plan_hash, second["plan_hash"])

    def test_unexpected_removal_set_is_detected(self):
        with self.assertRaisesRegex(BuildError, "different from the approved"):
            ChrootDebloatBuilder.validate_actual_removals(
                {"firefox"}, {"firefox", "xinit"}
            )

    def test_changed_package_version_is_rejected(self):
        with self.assertRaisesRegex(BuildError, "versions, or architectures"):
            ChrootDebloatBuilder.validate_installed_snapshot(
                {"firefox": {"version": "1.0", "architecture": "amd64"}},
                {"firefox": {"version": "2.0", "architecture": "amd64"}},
            )

    def test_changed_package_architecture_is_rejected(self):
        with self.assertRaisesRegex(BuildError, "versions, or architectures"):
            ChrootDebloatBuilder.validate_installed_snapshot(
                {"libdemo:amd64": {"version": "1.0", "architecture": "amd64"}},
                {"libdemo:i386": {"version": "1.0", "architecture": "i386"}},
            )

    def test_post_transaction_inventory_rejects_unexpected_install(self):
        with self.assertRaisesRegex(BuildError, "unverified"):
            ChrootDebloatBuilder.validate_post_transaction_inventory(
                {"firefox": {"version": "1.0", "architecture": "amd64"}},
                set(),
                {
                    "firefox": {"version": "1.0", "architecture": "amd64"},
                    "helper": {"version": "1.0", "architecture": "amd64"},
                },
            )

    def test_post_transaction_inventory_rejects_unexpected_upgrade(self):
        with self.assertRaisesRegex(BuildError, "unverified"):
            ChrootDebloatBuilder.validate_post_transaction_inventory(
                {"firefox": {"version": "1.0", "architecture": "amd64"}},
                set(),
                {"firefox": {"version": "2.0", "architecture": "amd64"}},
            )

    def test_transaction_evidence_records_removal_install_and_upgrade_deltas(self):
        builder = self.make_builder()
        builder._approved_plan_hash = "approved-hash"
        initial = {
            "remove-me": {"version": "1", "architecture": "amd64"},
            "keep-me": {"version": "1", "architecture": "amd64"},
        }
        actual = {
            "keep-me": {"version": "2", "architecture": "amd64"},
            "unexpected": {"version": "1", "architecture": "amd64"},
        }
        with tempfile.TemporaryDirectory() as workspace:
            builder.config.workspace = Path(workspace)
            builder.write_transaction_evidence(
                "APT transaction output", initial, actual, {"remove-me"}
            )
            evidence = json.loads(
                (Path(workspace) / "debloat-actual-transaction.json").read_text()
            )
        self.assertEqual(evidence["approved_plan_hash"], "approved-hash")
        self.assertEqual(evidence["observed_removals"], ["remove-me"])
        self.assertEqual(evidence["observed_installations"], ["unexpected"])
        self.assertEqual(evidence["observed_upgrades"], ["keep-me"])

    def test_unexpected_package_installation_or_upgrade_is_unsafe(self):
        builder = self.make_builder()
        metadata = {
            "firefox": {
                "version": "1.0", "architecture": "amd64",
                "installed_size_kib": 100, "essential": False,
                "protected": False,
            }
        }
        output = "Inst helper:amd64 (2.0 repo)\nPurg firefox [1.0]\n"
        with (
            patch.object(builder, "get_installed_safety_metadata", return_value=metadata),
            patch.object(builder, "select_packages_for_removal", return_value=["firefox"]),
            patch.object(
                builder,
                "run_chroot",
                return_value=subprocess.CompletedProcess(
                    args=["apt-get"], returncode=0, stdout=output, stderr=None
                ),
            ),
        ):
            plan = builder.create_removal_plan()
        self.assertEqual(plan["installation_packages"], ["helper:amd64"])
        self.assertFalse(plan["safe_to_execute"])

    def test_unsupported_exact_transaction_never_invokes_apt(self):
        builder = self.make_builder()
        plan = make_plan(builder)
        builder.removal_plan = plan
        builder._approved_plan_hash = plan["plan_hash"]
        builder.run_chroot = Mock()
        with patch("backend.builder.chroot_debloat.APT_EXACT_TRANSACTION_ENFORCEMENT", False):
            with self.assertRaisesRegex(BuildError, "cannot enforce the exact"):
                builder.purge_unwanted_packages()
        builder.run_chroot.assert_not_called()

    def test_empty_approved_removal_plan_records_noop_without_apt(self):
        builder = self.make_builder()
        installed = {
            "demo:amd64": {"version": "1.0", "architecture": "amd64"}
        }
        payload = {
            "selected_packages": [],
            "removal_packages": [],
            "installed_packages": installed,
        }
        plan = {
            "payload": payload,
            "plan_hash": builder.hash_plan_payload(payload),
            "plan_path": "unused-plan.json",
            "safe_to_execute": True,
        }
        builder.removal_plan = plan
        builder._approved_plan_hash = plan["plan_hash"]
        builder.run_chroot = Mock()
        with tempfile.TemporaryDirectory() as workspace:
            builder.config.workspace = Path(workspace)
            with (
                patch.object(builder, "require_debloat_approval"),
                patch.object(builder, "verify_persisted_plan"),
                patch.object(builder, "create_removal_plan", return_value=plan),
            ):
                builder.purge_unwanted_packages()
            builder.run_chroot.assert_not_called()
            evidence = json.loads(
                (Path(workspace) / "debloat-actual-transaction.json").read_text()
            )
            self.assertEqual(evidence["before"], evidence["after"])
            self.assertEqual(evidence["approved_removals"], [])

    def test_host_isolation_gate_stays_closed_even_if_apt_gate_is_enabled(self):
        builder = self.make_builder()
        with (
            patch("backend.builder.chroot_debloat.APT_EXACT_TRANSACTION_ENFORCEMENT", True),
            patch("backend.builder.chroot_debloat.DEBLOAT_HOST_ISOLATION_ENFORCEMENT", False),
        ):
            with self.assertRaisesRegex(
                BuildError,
                "until privileged Bubblewrap host-isolation checks pass",
            ):
                builder.require_debloat_enabled()

    def test_exact_purge_uses_dpkg_simulation_and_exact_closure_when_gates_patched(self):
        builder = self.make_builder()
        plan = make_plan(builder, packages=("firefox", "thunderbird"))
        builder.removal_plan = plan
        builder._approved_plan_hash = plan["plan_hash"]
        initial_meta = {
            "firefox": {
                "version": "1.0",
                "architecture": "amd64",
                "installed_size_kib": 100,
                "essential": False,
                "protected": False,
            },
            "thunderbird": {
                "version": "1.0",
                "architecture": "amd64",
                "installed_size_kib": 100,
                "essential": False,
                "protected": False,
            },
        }
        calls = []

        def fake_run_chroot(args, check=True, share_network=False):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="purged\n", stderr=None)

        builder.run_chroot = fake_run_chroot
        with tempfile.TemporaryDirectory() as workspace:
            builder.config.workspace = Path(workspace)
            builder.persist_removal_plan(plan)
            with (
                patch("backend.builder.chroot_debloat.APT_EXACT_TRANSACTION_ENFORCEMENT", True),
                patch("backend.builder.chroot_debloat.DEBLOAT_HOST_ISOLATION_ENFORCEMENT", True),
                patch.object(builder, "create_removal_plan", return_value=plan),
                patch.object(
                    builder,
                    "get_installed_safety_metadata",
                    side_effect=[initial_meta, {}],
                ),
            ):
                builder.purge_unwanted_packages()

        self.assertEqual(
            calls,
            [
                ["dpkg", "--simulate", "--purge", "--", "firefox", "thunderbird"],
                ["dpkg", "--purge", "--", "firefox", "thunderbird"],
            ],
        )


if __name__ == "__main__":
    unittest.main()
