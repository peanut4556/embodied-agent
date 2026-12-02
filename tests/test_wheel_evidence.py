import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from embodied_agent.wheel_evidence import ARTIFACTS, STAGES, verify


class WheelEvidenceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.wheel = self.root / "fixture.whl"
        self.wheel.write_bytes(b"fixture")
        self.report = {
            "passed": True,
            "wheel": self.wheel.name,
            "wheel_sha256": hashlib.sha256(b"fixture").hexdigest(),
            "managed_artifact_sha256": {},
            "steps": [],
        }
        for name in ARTIFACTS:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"{}")
            self.report["managed_artifact_sha256"][name] = hashlib.sha256(b"{}").hexdigest()
        for name in STAGES:
            code = 3 if name in ("conflicting-task", "installed-reject-repeat-recovery") else 0
            self.report["steps"].append(
                {
                    "name": name,
                    "exit_code": code,
                    "expected_exit_code": code,
                    "stdout": "",
                    "stderr": "",
                }
            )
        self.write()

    def write(self):
        (self.root / "wheel-verification.json").write_text(json.dumps(self.report))

    def test_valid_and_wrong_wheel(self):
        self.assertTrue(verify(self.root, self.wheel)["verified"])
        self.wheel.write_bytes(b"changed")
        self.assertFalse(verify(self.root, self.wheel)["wheel_matches"])

    def test_missing_and_changed_artifacts(self):
        (self.root / "managed-state/budget.json").unlink()
        (self.root / "managed-state/recovery-plan.json").write_text("changed")
        result = verify(self.root, self.wheel)
        self.assertFalse(result["verified"])
        self.assertEqual(
            {r["status"] for r in result["artifacts"]}, {"matched", "changed", "missing"}
        )

    def test_unexpected_paths_and_symlinks_rejected(self):
        self.report["managed_artifact_sha256"]["../escape"] = "0" * 64
        self.write()
        with self.assertRaises(ValueError):
            verify(self.root, self.wheel)
        del self.report["managed_artifact_sha256"]["../escape"]
        self.write()
        path = self.root / "managed-state/budget.json"
        path.unlink()
        path.symlink_to(self.wheel)
        with self.assertRaises(ValueError):
            verify(self.root, self.wheel)

    def test_wrong_stage_code_and_missing_stage(self):
        self.report["steps"][0]["exit_code"] = 1
        self.write()
        self.assertEqual(verify(self.root, self.wheel)["stage_issues"], ["install"])
        self.report["steps"].pop()
        self.write()
        with self.assertRaises(ValueError):
            verify(self.root, self.wheel)

    def test_new_scenario_requires_additional_stages_and_receipt(self):
        self.report["scenario"] = "recovered-task-v2"
        self.write()
        with self.assertRaises(ValueError):
            verify(self.root, self.wheel)
        receipt = (
            "managed-state/budget.json.operations/"
            + hashlib.sha256(b"installed-task-2").hexdigest()
            + ".json"
        )
        (self.root / receipt).write_bytes(b"{}")
        self.report["managed_artifact_sha256"][receipt] = hashlib.sha256(b"{}").hexdigest()
        for name in (
            "old-task-after-recovery",
            "new-task-after-recovery",
            "new-task-replay",
            "post-recovery-budget",
        ):
            self.report["steps"].append(
                {"name": name, "exit_code": 0, "expected_exit_code": 0, "stdout": "", "stderr": ""}
            )
        self.write()
        self.assertTrue(verify(self.root, self.wheel)["verified"])
        self.report["scenario"] = "unknown"
        self.write()
        with self.assertRaises(ValueError):
            verify(self.root, self.wheel)

    def test_denial_scenario_cannot_use_legacy_stage_list(self):
        self.report["scenario"] = "admission-denial-v3"
        self.write()
        with self.assertRaises(ValueError):
            verify(self.root, self.wheel)

    def test_interruption_scenario_complete_and_exit_code(self):
        self.report["scenario"] = "interrupted-task-v4"
        for operation in ("installed-task-2", "installed-denied-1", "installed-crash-1"):
            name = (
                "managed-state/budget.json.operations/"
                + hashlib.sha256(operation.encode()).hexdigest()
                + ".json"
            )
            (self.root / name).write_bytes(b"{}")
            self.report["managed_artifact_sha256"][name] = hashlib.sha256(b"{}").hexdigest()
        additional = [
            ("old-task-after-recovery", 0),
            ("new-task-after-recovery", 0),
            ("new-task-replay", 0),
            ("post-recovery-budget", 0),
            ("prepare-admission-denial", 0),
            ("denied-task", 1),
            ("denied-task-replay", 1),
            ("installed-process-exit", 23),
            ("installed-pending-retry", 0),
            ("installed-crash-budget", 0),
        ]
        for name, code in additional:
            self.report["steps"].append(
                {
                    "name": name,
                    "exit_code": code,
                    "expected_exit_code": code,
                    "stdout": "",
                    "stderr": "",
                }
            )
        self.write()
        self.assertTrue(verify(self.root, self.wheel)["verified"])
        self.report["steps"][-3]["exit_code"] = 0
        self.write()
        result = verify(self.root, self.wheel)
        self.assertFalse(result["verified"])
        self.assertEqual(result["stage_issues"], ["installed-process-exit"])

    def test_resolution_scenario_rejects_legacy_evidence(self):
        self.report["scenario"] = "resolved-task-v5"
        self.write()
        with self.assertRaises(ValueError):
            verify(self.root, self.wheel)

    def test_all_version_contracts_have_expected_sizes(self):
        from embodied_agent.wheel_scenarios import contract

        for scenario, count, artifacts in (
            (None, 17, 3),
            ("recovered-task-v2", 21, 4),
            ("admission-denial-v3", 24, 5),
            ("interrupted-task-v4", 27, 6),
            ("resolved-task-v5", 32, 6),
        ):
            names, files = contract(scenario)
            self.assertEqual(len(names), count)
            self.assertEqual(len(set(names)), count)
            self.assertEqual(len(files), artifacts)
            self.assertIsInstance(files, frozenset)

    def test_acceptance_guard_rejects_missing_reordered_and_wrong_codes(self):
        from embodied_agent.wheel_scenarios import (
            CURRENT_SCENARIO,
            assert_complete,
            contract,
            expected_exit,
        )

        names, _ = contract(CURRENT_SCENARIO)
        rows = [
            {"name": n, "exit_code": expected_exit(n), "expected_exit_code": expected_exit(n)}
            for n in names
        ]
        assert_complete(rows, CURRENT_SCENARIO)
        for changed in (
            rows[:-1],
            list(reversed(rows)),
            [dict(rows[0], exit_code=True), *rows[1:]],
        ):
            with self.assertRaises(ValueError):
                assert_complete(changed, CURRENT_SCENARIO)

    def test_explicit_null_scenario_not_legacy(self):
        self.report["scenario"] = None
        self.write()
        with self.assertRaises(ValueError):
            verify(self.root, self.wheel)
