"""Counterfactual policy and physical replay checks."""

import unittest
from unittest.mock import patch

import numpy as np

from embodied_agent.grasp_retry import WEIGHTS, band, fit_retries, retry_index
from scripts.evaluate_grasp_retry import run, scenes, summarize


def sample(gap, wins):
    return {
        "eligible": True,
        "estimates": [0.30, 0.30 + gap],
        "branches": [{"success": i in wins} for i in range(len(WEIGHTS))],
    }


class GraspRetryTests(unittest.TestCase):
    def test_frozen_selection_and_tie_break(self):
        rows = [sample(0.04, [3, 4]), sample(0.11, [2])] * 4 + [{"eligible": False}]
        policy = fit_retries(rows)
        self.assertEqual(retry_index(policy, 0.31, 0.35), 3)
        self.assertEqual(retry_index(policy, 0.41, 0.30), 2)
        self.assertEqual(policy["wide"]["samples"], 4)

    def test_fallback_small_group_or_no_gain(self):
        policy = fit_retries([sample(0.03, [4])] * 3 + [sample(0.1, [0, 2])] * 5)
        self.assertEqual(policy["near"]["index"], 0)
        self.assertEqual(policy["wide"]["index"], 0)

    def test_invalid_measurements(self):
        for x in (float("nan"), float("inf"), 0.19, 0.50):
            with self.assertRaises(ValueError):
                band(0.33, x)

    def test_disjoint_layouts(self):
        train, test, stress = list(scenes(True)), list(scenes(False)), list(scenes(False, True))
        self.assertEqual([len(train), len(test), len(stress)], [48, 96, 24])
        for first, second in ((train, test), (train, stress), (stress, test)):
            self.assertTrue({r["x"] for r in first}.isdisjoint(r["x"] for r in second))
        self.assertEqual(test, list(scenes(False)))

    def test_success_never_retried(self):
        row = run(next(scenes(False)), {})
        self.assertTrue(row["initial"]["success"])
        self.assertFalse(row["eligible"])
        self.assertNotIn("branches", row)

    def test_every_branch_restores_failed_physics(self):
        case = next(r for r in scenes(False) if r["profile"] == "opposed")
        from scripts.evaluate_grasp_retry import execute

        starts = []

        def record(world, estimate):
            starts.append(np.r_[world.data.time, world.data.qpos, world.data.qvel, world.data.ctrl])
            return execute(world, estimate)

        with patch("scripts.evaluate_grasp_retry.execute", record):
            row = run(case, {"wide": {"index": 2}})
        self.assertEqual(len(starts), 6)
        self.assertGreater(starts[1][0], starts[0][0])
        for state in starts[2:]:
            np.testing.assert_array_equal(state, starts[1])
        self.assertTrue(row["branches"][2]["quality"]["intentional_release"])
        self.assertEqual(summarize([row])["fixed"]["0.0"]["rescued"], 1)

    def test_paired_losses_not_hidden_by_net_score(self):
        rows = [sample(0.04, [0]), sample(0.04, [2])]
        for row in rows:
            row.update(initial={"success": False}, selected=2)
        self.assertEqual(
            summarize(rows)["fixed"]["0.0"], {"success": 1, "rescued": 1, "regressed": 1}
        )
