"""No renderer required for physical edge and stopping tests."""

import unittest
from unittest.mock import patch

import numpy as np

from embodied_agent.tactile_retry import corrected_target, probe
from scripts.evaluate_grasp_retry import EstimatedWorld, execute, first_attempt
from scripts.evaluate_tactile_retry import design, run, summarize


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.world = EstimatedWorld(perception="rgbd")
        self.addCleanup(self.world.close)
        self.target = (0.375, 0, 0.025)

    def test_center_and_geometry_gate(self):
        self.assertEqual(corrected_target(self.target, [0.27, 0.37]), (0.32, 0, 0.025))
        for edges in (
            [],
            [0.3],
            [0.30, 0.31],
            [0.37, 0.27],
            [0.22, 0.41],
            [0.18, 0.28],
            [np.nan, 0.37],
        ):
            self.assertIsNone(corrected_target(self.target, edges))

    def test_invalid_vision_never_moves(self):
        start = self.world.data.time
        for target in (None, (0.32, 0), (0.32, 0.04, 0.025), (np.nan, 0, 0.025)):
            self.assertEqual(probe(self.world, target)["status"], "invalid_vision")
        self.assertEqual(self.world.data.time, start)

    def test_busy_world(self):
        self.world.begin("locate", {"object": "box"})
        self.world.active = "place"
        with self.assertRaises(ValueError):
            probe(self.world, self.target)

    def test_stop_during_scan(self):
        start = self.world.data.time
        result = probe(self.world, self.target, stop=lambda: self.world.data.time - start >= 2.0)
        self.assertEqual(result["status"], "stopped")
        self.assertIsNone(result["target"])
        self.assertLess(result["seconds"], 2.003)
        np.testing.assert_array_equal(self.world.data.ctrl[:3], self.world.data.qpos[:3])

    def test_force_limit_cancels_retry(self):
        def overload(model, data, index, wrench):
            wrench[0] = 11.0

        with patch("embodied_agent.tactile_retry.mujoco.mj_contactForce", overload):
            result = probe(self.world, self.target)
        self.assertEqual(result["status"], "force_limit")
        self.assertIsNone(result["target"])

    def test_no_object_in_scan_path(self):
        self.world.data.qpos[6] = 0.20
        result = probe(self.world, self.target)
        self.assertEqual(result["status"], "no_contact")
        self.assertIsNone(result["target"])

    def test_probe_and_pick_continue_in_one_world(self):
        _, case, bias = next(design())
        first = first_attempt(self.world, case)
        self.assertTrue(first["eligible"])
        snapshot = self.world.data
        start = snapshot.time
        result = probe(self.world, (case["x"] + bias, 0, 0.025))
        self.assertEqual(result["status"], "confirmed")
        self.assertLess(abs(result["target"][0] - case["x"]), 0.006)
        self.assertTrue(execute(self.world, result["target"])["success"])
        self.assertIs(snapshot, self.world.data)
        self.assertGreater(snapshot.time, start + result["seconds"] + 9)

    def test_no_visual_consensus_no_probe(self):
        _, case, bias = next(design())
        with patch("scripts.evaluate_tactile_retry.render", side_effect=ValueError("missing")):
            row = run(self.world, case, bias)
        self.assertTrue(row["eligible"])
        self.assertEqual(summarize([row])["probed"], 0)

    def test_design_pairs(self):
        rows = list(design())[16:]
        self.assertEqual(len(rows), 48)
        for clean, shifted in zip(rows[::2], rows[1::2], strict=True):
            self.assertEqual(clean[1], shifted[1])
            self.assertEqual(clean[2], 0.0)
            self.assertTrue(0.035 <= abs(shifted[2]) <= 0.073)
