"""Headless tests for multi-view retry decisions and paired execution."""

import unittest
from unittest.mock import patch

import numpy as np

from embodied_agent.retry_view import confirm_target
from scripts.evaluate_active_retry import EstimatedWorld, cases, render, run, summary
from scripts.evaluate_grasp_retry import execute


class ActiveRetryTests(unittest.TestCase):
    def test_two_views_stop_early(self):
        result = confirm_target(
            {"primary": (0.31, 0, 0.025), "left": (0.314, 0, 0.025)}.__getitem__
        )
        self.assertEqual(result["target"], (0.312, 0, 0.025))
        self.assertEqual(len(result["observations"]), 2)

    def test_outlier_is_excluded(self):
        result = confirm_target(
            {
                "primary": (0.38, 0, 0.025),
                "left": (0.31, 0, 0.025),
                "right": (0.31, 0, 0.025),
            }.__getitem__
        )
        self.assertEqual(result["pairs"], [("left", "right")])
        self.assertEqual(result["target"], (0.31, 0, 0.025))

    def test_bridge_is_ambiguous(self):
        result = confirm_target(
            {
                "primary": (0.30, 0, 0.025),
                "left": (0.31, 0, 0.025),
                "right": (0.305, 0, 0.025),
            }.__getitem__
        )
        self.assertEqual(result["status"], "ambiguous")
        self.assertIsNone(result["target"])

    def test_no_stale_or_invalid_target(self):
        for bad in (
            None,
            (0.31, 0),
            (0.31, 0.016, 0.025),
            (0.31, 0, 0.04),
            (0.6, 0, 0.025),
            (np.nan, 0, 0.025),
        ):
            result = confirm_target(
                lambda view, bad=bad: (0.31, 0, 0.025) if view == "primary" else bad
            )
            self.assertEqual(result["status"], "insufficient")
            self.assertIsNone(result["target"])

    def test_sensor_failure_restores_calibration(self):
        world = EstimatedWorld(perception="rgbd")
        self.addCleanup(world.close)
        camera = world.model.camera("perception")
        original = camera.pos.copy()
        with (
            patch(
                "scripts.evaluate_active_retry.PhysicsWorld.locate_block",
                side_effect=ValueError("missing"),
            ),
            self.assertRaises(ValueError),
        ):
            render(world, "left")
        np.testing.assert_array_equal(camera.pos, original)

    def test_same_post_failure_state_for_all_branches(self):
        world = EstimatedWorld(perception="rgbd")
        self.addCleanup(world.close)
        _, case = next(cases())
        starts = []

        def record(w, point):
            starts.append(np.r_[w.data.time, w.data.qpos, w.data.qvel, w.data.ctrl])
            return execute(w, point)

        def observe(w, view):
            w.data.qpos[5] = 0.65
            return np.array([0.314, 0, 0.025])

        with (
            patch("scripts.evaluate_active_retry.render", observe),
            patch("scripts.evaluate_active_retry.execute", record),
        ):
            row = run(world, case, {"near": {"index": 4}}, "biased")
        self.assertEqual(len(starts), 4)
        for state in starts[1:]:
            np.testing.assert_array_equal(starts[0], state)
        self.assertEqual(row["decision"]["pairs"], [("left", "right")])
        self.assertTrue(row["active"]["success"])

    def test_blackout_abstains_without_render_or_active_motion(self):
        world = EstimatedWorld(perception="rgbd")
        self.addCleanup(world.close)
        _, case = next(cases())
        with (
            patch("scripts.evaluate_active_retry.render", side_effect=AssertionError),
            patch("scripts.evaluate_active_retry.execute", wraps=execute) as calls,
        ):
            row = run(world, case, {"near": {"index": 4}}, "blackout")
        self.assertEqual(calls.call_count, 1)
        self.assertEqual(summary([row])["abstained"], 1)
        self.assertEqual(row["single"]["action"], "abstain")

    def test_fault_controls_share_scenes(self):
        groups = list(cases())[12:]
        self.assertEqual(len(groups), 96)
        for i in range(0, len(groups), 6):
            for _, case in groups[i : i + 6]:
                self.assertEqual(case, groups[i][1])
