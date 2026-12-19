"""Unit tests for Portal Rendering mathematical contracts."""
from __future__ import annotations

import math
import unittest

import reference as portal


class PortalMathTests(unittest.TestCase):
    def test_mirror_matrix_preserves_right_handed_basis(self) -> None:
        model_a = portal.identity4()
        model_b = portal.translate(10.0, 0.0, 0.0)
        t = portal.portal_mirror_matrix(model_a, model_b)

        # Eye at (0.8, 1.6, 5.0) in front-right of Portal A -> (9.2, 1.6, -5.0) behind Portal B
        eye_b = portal.mat_vec(t, (0.8, 1.6, 5.0, 1.0))
        self.assertAlmostEqual(eye_b[0], 9.2)
        self.assertAlmostEqual(eye_b[1], 1.6)
        self.assertAlmostEqual(eye_b[2], -5.0)

        # Walking into Portal A along (0, 0, -2) -> walking out of Portal B along (0, 0, +2)
        vel_b = portal.remap_direction((0.0, 0.0, -2.0), t)
        self.assertAlmostEqual(vel_b[0], 0.0)
        self.assertAlmostEqual(vel_b[1], 0.0)
        self.assertAlmostEqual(vel_b[2], 2.0)

    def test_virtual_view_matrix_matches_screen_uv_with_rotation_and_scale(self) -> None:
        # Portal A tilted and shifted; Portal B rotated 37 deg and uniformly scaled 2x
        model_a = portal.mat_mul(portal.translate(-2.0, 0.5, 1.0), portal.rotate_y(math.radians(18.0)))
        model_b = portal.mat_mul(
            portal.translate(12.0, -1.0, 4.0),
            portal.mat_mul(portal.rotate_y(math.radians(-37.0)), portal.scale4(2.0, 2.0, 2.0)),
        )
        view_a = portal.look_at_view_pos_z((-1.2, 1.9, 5.2), (-2.1, 1.4, 1.0))
        view_b = portal.virtual_camera_view_matrix(view_a, model_a, model_b)
        proj = portal.perspective_pos_z_zero_one(math.radians(60.0), 16.0 / 9.0, 0.2, 100.0)

        # Every local point (lx, ly, 0) on Portal A must project to the EXACT same NDC as
        # its 180-deg mirrored point (-lx, ly, 0) on Portal B!
        for lx, ly in [(-1.0, 0.0), (1.0, 0.0), (1.0, 2.0), (-1.0, 2.0), (0.3, 1.1)]:
            world_a = portal.mat_vec(model_a, (lx, ly, 0.0, 1.0))
            world_b = portal.mat_vec(model_b, (-lx, ly, 0.0, 1.0))
            clip_a = portal.mat_vec(proj, portal.mat_vec(view_a, world_a))
            clip_b = portal.mat_vec(proj, portal.mat_vec(view_b, world_b))
            self.assertAlmostEqual(clip_a[0] / clip_a[3], clip_b[0] / clip_b[3], places=6)
            self.assertAlmostEqual(clip_a[1] / clip_a[3], clip_b[1] / clip_b[3], places=6)

    def test_off_axis_projection_maps_portal_corners_to_unit_ndc(self) -> None:
        # Eye shifted +0.8m right, 5m away from 2.8m-wide, 2.4m-tall portal:
        # Portal bounds in eye-aligned frame at z_v = d = 5: x in [-2.2, 0.6], y in [-1.2, 1.2]
        d = 5.0
        n, f = 5.002, 50.0
        xl, xr, yb, yt = -2.2, 0.6, -1.2, 1.2
        scale = n / d
        proj = portal.off_axis_pos_z_zero_one(xl * scale, xr * scale, yb * scale, yt * scale, n, f)

        for xv, yv, exp_x, exp_y in [
            (xl, yb, -1.0, -1.0),
            (xr, yb, 1.0, -1.0),
            (xr, yt, 1.0, 1.0),
            (xl, yt, -1.0, 1.0),
            (-0.8, 0.0, 0.0, 0.0),  # Portal center (-0.8) maps to exact texture center (NDC 0)!
        ]:
            clip = portal.mat_vec(proj, (xv, yv, d, 1.0))
            self.assertAlmostEqual(clip[0] / clip[3], exp_x, places=6)
            self.assertAlmostEqual(clip[1] / clip[3], exp_y, places=6)

    def test_oblique_near_plane_zero_one_and_gl(self) -> None:
        eye = (-1.1, 0.4, -4.2)
        target = (0.3, 0.1, 1.5)
        view = portal.look_at_view_pos_z(eye, target)
        proj = portal.perspective_pos_z_zero_one(math.radians(55.0), 16.0 / 9.0, 0.3, 40.0)

        # Portal B sits on z_w = 0, visible side is z_w >= 0 -> plane_ws = (0, 0, 1, 0)
        plane_vs = portal.transform_plane_to_view((0.0, 0.0, 1.0, 0.0), view)
        obl = portal.oblique_projection_zero_one(proj, plane_vs)

        # 1. Any point on Portal B (z_w = 0) has clip.z == 0 (NDC z == 0)
        for wx, wy in [(-1.4, -1.0), (0.0, 0.0), (1.4, 1.8)]:
            pv = portal.mat_vec(view, (wx, wy, 0.0, 1.0))
            cc = portal.mat_vec(obl, pv)
            self.assertAlmostEqual(cc[2] / cc[3], 0.0, places=6)

        # 2. Obstacle behind Portal B (z_w = -1.5, between E' and Portal B) has clip.z < 0 (clipped!)
        obs_v = portal.mat_vec(view, (-0.4, 0.2, -1.5, 1.0))
        obs_c = portal.mat_vec(obl, obs_v)
        self.assertLess(obs_c[2], 0.0)

        # 3. Visible object in front of Portal B (z_w = +2.5) has 0 < NDC z < 1 and unchanged NDC x, y
        vis_v = portal.mat_vec(view, (0.2, 0.3, 2.5, 1.0))
        std_c = portal.mat_vec(proj, vis_v)
        obl_c = portal.mat_vec(obl, vis_v)
        self.assertAlmostEqual(std_c[0] / std_c[3], obl_c[0] / obl_c[3], places=6)
        self.assertAlmostEqual(std_c[1] / std_c[3], obl_c[1] / obl_c[3], places=6)
        self.assertGreater(obl_c[2] / obl_c[3], 0.0)
        self.assertLess(obl_c[2] / obl_c[3], 1.0)

        # 4. Also verify OpenGL / Unity [-1, 1] CalculateObliqueMatrix convention
        proj_gl = portal.perspective_gl_neg_z(math.radians(55.0), 16.0 / 9.0, 0.3, 40.0)
        # In GL eye space (-Z forward), suppose portal plane is (0.2, -0.1, -1.0, -4.0) (satisfied by z_e <= -4)
        plane_gl = (0.2, -0.1, -1.0, -4.0)
        obl_gl = portal.oblique_projection_neg_one_to_one(proj_gl, plane_gl)
        # Point on plane: x=1, y=0 -> 0.2 - z_e - 4 = 0 => z_e = -3.8
        cc_gl = portal.mat_vec(obl_gl, (1.0, 0.0, -3.8, 1.0))
        self.assertAlmostEqual(cc_gl[2] / cc_gl[3], -1.0, places=6)

    def test_subframe_crossing_and_capsule_clearance(self) -> None:
        # Frame step from z = +0.3m to z = -0.2m across 2.8m-wide (half 1.4m) door with 0.3m capsule radius
        crossed, t, hit = portal.detect_portal_crossing(
            (0.9, 0.0, 0.3), (1.0, 0.0, -0.2), half_width=1.4, half_height=1.2, capsule_radius=0.3, capsule_half_height=0.9
        )
        self.assertTrue(crossed)
        self.assertAlmostEqual(t, 0.6)
        self.assertAlmostEqual(hit[0], 0.96)

        # Offset 1.2m exceeds clear half-width (1.4 - 0.3 = 1.1m) -> collides with door frame
        blocked, _, _ = portal.detect_portal_crossing(
            (1.2, 0.0, 0.3), (1.2, 0.0, -0.2), half_width=1.4, half_height=1.2, capsule_radius=0.3, capsule_half_height=0.9
        )
        self.assertFalse(blocked)


if __name__ == "__main__":
    unittest.main()
