"""Unit tests for Batch 1 (5 articles) mathematical contracts and worked examples."""
from __future__ import annotations

import math
import unittest

import reference as b1


class Batch1MathTests(unittest.TestCase):
    def test_spatial_projection_and_homogeneous_clipping(self) -> None:
        # FOV 90 deg, aspect 1, near=1, far=11 -> view (1, 0, 5) -> clip (1, 0, 4.4, 5)
        clip_b = b1.project_view_to_clip_zero_one((1.0, 0.0, 5.0), math.pi * 0.5, 1.0, 1.0, 11.0)
        self.assertAlmostEqual(clip_b[0], 1.0)
        self.assertAlmostEqual(clip_b[2], 4.4)
        self.assertAlmostEqual(clip_b[3], 5.0)

        # Near endpoint A at (0, 0, 0.5) -> clip (0, 0, -0.55, 0.5)
        clip_a = b1.project_view_to_clip_zero_one((0.0, 0.0, 0.5), math.pi * 0.5, 1.0, 1.0, 11.0)
        self.assertAlmostEqual(clip_a[2], -0.55)
        t, hit = b1.clip_segment_near_zero(clip_a, clip_b)
        self.assertAlmostEqual(t, 1.0 / 9.0)
        self.assertAlmostEqual(hit[3], 1.0)
        screen_x = 50.0 * (1.0 + hit[0] / hit[3])
        self.assertAlmostEqual(screen_x, 55.5555556, places=5)

    def test_normal_inverse_transpose_under_nonuniform_scale(self) -> None:
        # Scale X by 2: tangent (1, 1, 0) becomes (2, 1, 0).
        # Normal (1, -1, 0) transformed via inverse-transpose becomes normalized (0.5, -1, 0), perpendicular to (2, 1, 0)!
        n_ws = b1.transform_normal_inv_transpose(((2.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)), (1.0, -1.0, 0.0))
        dot_tangent = n_ws[0] * 2.0 + n_ws[1] * 1.0 + n_ws[2] * 0.0
        self.assertAlmostEqual(dot_tangent, 0.0, places=7)

    def test_quaternion_shortest_arc_slerp_vs_nlerp_and_exp_smoothing(self) -> None:
        q0 = (0.0, 0.0, 0.0, 1.0)
        q1 = b1.quat_from_axis_angle((0.0, 0.0, 1.0), math.radians(120.0))
        q1_neg = (-q1[0], -q1[1], -q1[2], -q1[3])

        # Slerp at t=0.25 rotates exact 30 deg even if q1 is negated!
        s_pos = b1.slerp_shortest(q0, q1, 0.25)
        s_neg = b1.slerp_shortest(q0, q1_neg, 0.25)
        for c_pos, c_neg in zip(s_pos, s_neg):
            self.assertAlmostEqual(c_pos, c_neg, places=7)
        spatial_deg_slerp = math.degrees(2.0 * math.acos(s_pos[3]))
        self.assertAlmostEqual(spatial_deg_slerp, 30.0, places=5)

        # Nlerp at t=0.25 lags slightly (~27.7958 deg), matches exact 60 deg at midpoint t=0.5
        n_qtr = b1.nlerp_shortest(q0, q1, 0.25)
        spatial_deg_nlerp = math.degrees(2.0 * math.acos(n_qtr[3]))
        self.assertAlmostEqual(spatial_deg_nlerp, 27.79577, places=4)
        n_mid = b1.nlerp_shortest(q0, q1, 0.5)
        self.assertAlmostEqual(math.degrees(2.0 * math.acos(n_mid[3])), 60.0, places=5)

        # Exponential smoothing: two 8.33ms steps @ 120Hz equal one 16.67ms step @ 60Hz!
        k = math.log(2.0) / 0.2
        rem_60 = 1.0 - b1.exp_smooth_factor(k, 1.0 / 60.0)
        rem_120_twice = (1.0 - b1.exp_smooth_factor(k, 1.0 / 120.0)) ** 2
        self.assertAlmostEqual(rem_60, rem_120_twice, places=9)

    def test_frame_war_dependency_prevents_premature_depth_overwrite(self) -> None:
        # Pass 0 writes Depth(0), Pass 1 reads Depth(0), Pass 2 overwrites Depth(0)
        edges = b1.build_pass_dependencies_with_war(
            [[(0, True)], [(0, False)], [(0, True)]]
        )
        self.assertIn((0, 1, 0, "RAW"), edges)
        self.assertIn((1, 2, 0, "WAR"), edges)

    def test_top_left_shared_edge_unique_ownership_and_perspective_uv(self) -> None:
        a, b, c, d = (0.0, 0.0), (2.0, 0.0), (2.0, 2.0), (0.0, 2.0)
        hit1, _ = b1.raster_test_ccw_y_up(a, b, c, (1.0, 1.0))  # Shared edge is C->A (dy = -2 < 0 -> owned!)
        hit2, _ = b1.raster_test_ccw_y_up(a, c, d, (1.0, 1.0))  # Shared edge is A->C (dy = +2 > 0 -> excluded!)
        self.assertEqual(hit1 + hit2, 1)

        # Midpoint between w=1 (u=0) and w=2 (u=1) gives u = 1/3, not 0.5
        u, _ = b1.interp_perspective((0.5, 0.5, 0.0), (1.0, 2.0, 1.0), ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0)))
        self.assertAlmostEqual(u, 1.0 / 3.0)

    def test_msaa_subsample_depth_and_stencil_vs_wrong_preaverage(self) -> None:
        res = b1.msaa4_subsample_step(
            wall_depths=(0.05, 0.05, 0.05, 0.0),
            char_depth=0.02,
            char_covered=(True, True, True, True),
            init_stencil=0x03,
        )
        self.assertAlmostEqual(res["resolved_gray"], 0.25)
        self.assertAlmostEqual(res["wrong_avg_color"], 0.0)
        self.assertEqual(res["stencils"], [0x23, 0x23, 0x23, 0x13])


if __name__ == "__main__":
    unittest.main()
