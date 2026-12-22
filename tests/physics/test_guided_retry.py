"""Headless geometry, gating and physical scan checks."""

import unittest

import numpy as np

from embodied_agent.tactile_retry import probe
from embodied_agent.tray_reference import route, tray_offset
from scripts.evaluate_grasp_retry import EstimatedWorld, execute, first_attempt
from scripts.evaluate_guided_retry import design, summarize


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.depth = np.full((480, 640), 1.2)
        self.depth[:, 393:398] = 1.11
        self.depth[:, 492:497] = 1.11

    def test_shared_shift(self):
        for shift in (-0.055, 0, 0.055):
            value = tray_offset(self.depth, 0.4 + shift, 1.2, 45)
            self.assertAlmostEqual(value, shift, delta=0.002)

    def test_absent_extra_and_wrong_spacing(self):
        self.depth[:, 393:398] = np.nan
        self.assertIsNone(tray_offset(self.depth, 0.4, 1.2, 45))
        self.depth[:, 412:417] = 1.11
        self.assertIsNone(tray_offset(self.depth, 0.4, 1.2, 45))
        self.depth[:, 393:398] = 1.11
        self.assertIsNone(tray_offset(self.depth, 0.4, 1.2, 45))

    def test_routing_and_refusal(self):
        target = (0.38, 0, 0.025)
        self.assertEqual(route(target, 0.005, 0.45), ("direct", target))
        self.assertEqual(route(target, 0.06, 0.31), ("probe", (0.32, 0, 0.025)))
        for offset in (None, float("nan"), 0.09):
            self.assertEqual(route(target, offset, 0.31), ("abstain", None))
        self.assertEqual(route(None, 0.05, 0.31), ("abstain", None))
        self.assertEqual(route((0.21, 0, 0.025), 0.04, 0.31), ("abstain", None))

    def test_guide_cannot_silently_change_baseline(self):
        world = EstimatedWorld(perception="rgbd")
        self.addCleanup(world.close)
        for kwargs in ({"guide": 0.32}, {"guide": 0.47, "compliant": True}):
            with self.assertRaises(ValueError):
                probe(world, (0.31, 0, 0.025), **kwargs)

    def test_compliant_contact_and_retry(self):
        world = EstimatedWorld(perception="rgbd")
        self.addCleanup(world.close)
        case = {"x": 0.34, "y": 0, "yaw": 0, "estimates": [0.41, None]}
        self.assertTrue(first_attempt(world, case)["eligible"])
        gain = world.model.actuator_gainprm.copy()
        result = probe(world, (0.395, 0, 0.025), guide=0.34, compliant=True)
        self.assertEqual(result["status"], "confirmed")
        self.assertLess(result["peak_normal_n"], 10)
        self.assertTrue(execute(world, result["target"])["success"])
        np.testing.assert_array_equal(gain, world.model.actuator_gainprm)

    def test_design_is_reproducible(self):
        rows = list(design())
        self.assertEqual(rows, list(design()))
        self.assertEqual(sum(delta < 0 for _, delta, _ in rows), 10)

    def test_abstention_kept_in_denominator(self):
        rows = [
            {
                "case": {"eligible": True, "initial": {"success": False}},
                "conditions": {"clean": {"action": "abstain", "vision": True}},
            }
        ]
        scores = summarize(rows, "clean")
        self.assertEqual(scores["vision"], 1)
        self.assertEqual(scores["selected"], 0)
        self.assertEqual(scores["abstained"], 1)

    def test_correct_then_compare_to_failed_grasp(self):
        target = (0.38, 0, 0.025)
        self.assertEqual(route(target, 0.06, 0.38), ("direct", (0.32, 0, 0.025)))
        self.assertEqual(route(target, 0, 0.38), ("probe", target))
        self.assertEqual(route(target, 0, 0.24), ("probe", target))
        self.assertEqual(route(target, 0, float("nan")), ("abstain", None))

    def test_validation_positions_disjoint(self):
        self.assertTrue(
            {case["x"] for case, _, _ in design()}.isdisjoint(
                case["x"] for case, _, _ in design(True)
            )
        )

    def test_direct_route_does_not_count_shadow_probe(self):
        trial = {
            "action": "direct",
            "reference": True,
            "selected": True,
            "vision": False,
            "soft": {
                "success": False,
                "peak_normal_n": 12,
                "peak_mm": 1,
                "seconds": 5,
                "status": "force_limit",
            },
        }
        trial["original"] = trial["soft"].copy()
        scores = summarize(
            [{"case": {"initial": {"success": False}}, "conditions": {"drift": trial}}], "drift"
        )
        self.assertEqual(scores["selected"], 1)
        self.assertEqual(scores["soft_metrics"]["force_stops"], 1)
        self.assertEqual(scores["selected_metrics"]["total_seconds"], 0)
