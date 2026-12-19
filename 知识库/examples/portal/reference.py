"""Deterministic CPU reference models and SVG diagram generator for Portal Rendering.

Python 3.10+, standard library only.
Covers:
1. 180-degree Y-axis mirrored portal transform & scaled portal view matrix.
2. Screen-space UV sampling vs. Off-axis frustum projection equivalence.
3. Lengyel oblique near-plane projection matrix ([0, 1] D3D/Vulkan & [-1, 1] OpenGL/Unity).
4. Sub-frame segment crossing, aperture bounds with capsule radius, and velocity/yaw remapping.
5. Deterministic SVG generation for the 3 article illustrations.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

Mat4 = list[list[float]]
Vec3 = tuple[float, float, float]
Vec4 = tuple[float, float, float, float]


# ---------------------------------------------------------------------------
# Basic 4x4 column-vector linear algebra
# ---------------------------------------------------------------------------

def identity4() -> Mat4:
    return [[1.0 if i == j else 0.0 for j in range(4)] for i in range(4)]


def mat_mul(a: Mat4, b: Mat4) -> Mat4:
    return [
        [sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)]
        for i in range(4)
    ]


def mat_vec(m: Mat4, v: Vec4) -> Vec4:
    return tuple(sum(m[i][j] * v[j] for j in range(4)) for i in range(4))  # type: ignore[return-value]


def transpose4(m: Mat4) -> Mat4:
    return [[m[j][i] for j in range(4)] for i in range(4)]


def invert4(m: Mat4) -> Mat4:
    aug = [row[:] + [1.0 if i == j else 0.0 for j in range(4)] for i, row in enumerate(m)]
    for col in range(4):
        pivot = max(range(col, 4), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) <= 1e-12:
            raise ValueError("Singular 4x4 matrix")
        aug[col], aug[pivot] = aug[pivot], aug[col]
        div = aug[col][col]
        aug[col] = [val / div for val in aug[col]]
        for r in range(4):
            if r != col and aug[r][col] != 0.0:
                factor = aug[r][col]
                aug[r] = [aug[r][c] - factor * aug[col][c] for c in range(8)]
    return [row[4:] for row in aug]


def translate(tx: float, ty: float, tz: float) -> Mat4:
    m = identity4()
    m[0][3], m[1][3], m[2][3] = tx, ty, tz
    return m


def scale4(sx: float, sy: float, sz: float) -> Mat4:
    m = identity4()
    m[0][0], m[1][1], m[2][2] = sx, sy, sz
    return m


def rotate_y(rad: float) -> Mat4:
    c, s = math.cos(rad), math.sin(rad)
    return [
        [c, 0.0, s, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [-s, 0.0, c, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ]


def rotate_x(rad: float) -> Mat4:
    c, s = math.cos(rad), math.sin(rad)
    return [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, c, -s, 0.0],
        [0.0, s, c, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ]


def ry_pi() -> Mat4:
    """Exact 180-degree rotation around local +Y (det = +1, preserves handedness)."""
    return [
        [-1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, -1.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ]


def v_sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def v_dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def v_cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def v_norm(a: Vec3) -> Vec3:
    length = math.sqrt(v_dot(a, a))
    if length <= 1e-12:
        raise ValueError("Zero-length vector")
    return (a[0] / length, a[1] / length, a[2] / length)


def look_at_view_pos_z(eye: Vec3, target: Vec3, up_hint: Vec3 = (0.0, 1.0, 0.0)) -> Mat4:
    """View matrix matching 空间变换.md: +X right, +Y up, +Z forward (posVS.z > 0 in front).

    In a right-handed world, forward = normalize(target - eye), right = normalize(forward x up),
    true_up = right x forward.
    """
    fwd = v_norm(v_sub(target, eye))
    right = v_norm(v_cross(fwd, up_hint))
    up = v_cross(right, fwd)
    return [
        [right[0], right[1], right[2], -v_dot(right, eye)],
        [up[0], up[1], up[2], -v_dot(up, eye)],
        [fwd[0], fwd[1], fwd[2], -v_dot(fwd, eye)],
        [0.0, 0.0, 0.0, 1.0],
    ]


# ---------------------------------------------------------------------------
# 1. Portal Mirrored Transform & Virtual Camera View Matrix
# ---------------------------------------------------------------------------

def portal_mirror_matrix(model_a: Mat4, model_b: Mat4) -> Mat4:
    """Map world points/directions from Portal A (entry) to Portal B (exit): T = B * Ry(pi) * A^-1."""
    return mat_mul(model_b, mat_mul(ry_pi(), invert4(model_a)))


def virtual_camera_view_matrix(view_main: Mat4, model_a: Mat4, model_b: Mat4) -> Mat4:
    """Compute virtual camera view matrix V' = V * M_A * Ry(pi) * M_B^-1.

    Guarantees V' * (M_B * Ry(pi) * p_local) == V * (M_A * p_local) for every point on the portal,
    automatically handling position, orientation, and uniform scale differences between portals.
    """
    return mat_mul(view_main, mat_mul(model_a, mat_mul(ry_pi(), invert4(model_b))))


# ---------------------------------------------------------------------------
# 2. Perspective, Off-Axis Projection, and Screen-Space UV
# ---------------------------------------------------------------------------

def perspective_pos_z_zero_one(fov_y_rad: float, aspect: float, near_z: float, far_z: float) -> Mat4:
    """Symmetric perspective projection for posVS.z > 0 forward, NDC z in [0, 1]."""
    inv_tan = 1.0 / math.tan(0.5 * fov_y_rad)
    a = far_z / (far_z - near_z)
    b = -(far_z * near_z) / (far_z - near_z)
    return [
        [inv_tan / aspect, 0.0, 0.0, 0.0],
        [0.0, inv_tan, 0.0, 0.0],
        [0.0, 0.0, a, b],
        [0.0, 0.0, 1.0, 0.0],
    ]


def off_axis_pos_z_zero_one(
    left: float, right: float, bottom: float, top: float, near_z: float, far_z: float
) -> Mat4:
    """Off-axis perspective matrix for posVS.z > 0 forward, NDC x,y in [-1, 1], z in [0, 1].

    At z_v = near_z, x_v in [left, right] maps to NDC x in [-1, 1],
    and y_v in [bottom, top] maps to NDC y in [-1, 1].
    """
    w = right - left
    h = top - bottom
    a = far_z / (far_z - near_z)
    b = -(far_z * near_z) / (far_z - near_z)
    return [
        [2.0 * near_z / w, 0.0, -(right + left) / w, 0.0],
        [0.0, 2.0 * near_z / h, -(top + bottom) / h, 0.0],
        [0.0, 0.0, a, b],
        [0.0, 0.0, 1.0, 0.0],
    ]


def perspective_gl_neg_z(fov_y_rad: float, aspect: float, near_z: float, far_z: float) -> Mat4:
    """OpenGL / Unity Camera.projectionMatrix convention: looks along -Z_v, NDC z in [-1, 1]."""
    inv_tan = 1.0 / math.tan(0.5 * fov_y_rad)
    return [
        [inv_tan / aspect, 0.0, 0.0, 0.0],
        [0.0, inv_tan, 0.0, 0.0],
        [0.0, 0.0, -(far_z + near_z) / (far_z - near_z), -(2.0 * far_z * near_z) / (far_z - near_z)],
        [0.0, 0.0, -1.0, 0.0],
    ]


# ---------------------------------------------------------------------------
# 3. Lengyel Oblique Near-Plane Clipping
# ---------------------------------------------------------------------------

def _sgn(val: float) -> float:
    if val > 0.0:
        return 1.0
    if val < 0.0:
        return -1.0
    return 0.0


def transform_plane_to_view(plane_ws: Vec4, view: Mat4) -> Vec4:
    """Transform world plane p_w^T X_w = 0 to view space: p_v = V^{-T} p_w."""
    inv_t = transpose4(invert4(view))
    return mat_vec(inv_t, plane_ws)


def oblique_projection_zero_one(proj: Mat4, clip_plane_vs: Vec4) -> Mat4:
    """Modify [0, 1]-depth projection matrix so near plane (z_c = 0) coincides with clip_plane_vs.

    Points on the kept side satisfy clip_plane_vs . X_v >= 0.
    Scales clip_plane_vs so the opposite far-frustum corner Q lies on z'_c = w_c (NDC z = 1).
    """
    q_clip: Vec4 = (_sgn(clip_plane_vs[0]), _sgn(clip_plane_vs[1]), 1.0, 1.0)
    q_view = mat_vec(invert4(proj), q_clip)
    denom = sum(clip_plane_vs[i] * q_view[i] for i in range(4))
    if abs(denom) <= 1e-12:
        raise ValueError("Clip plane nearly parallel to opposite frustum ray")
    scale = 1.0 / denom
    out = [row[:] for row in proj]
    out[2] = [scale * c for c in clip_plane_vs]
    return out


def oblique_projection_neg_one_to_one(proj: Mat4, clip_plane_vs: Vec4) -> Mat4:
    """Modify [-1, 1]-depth projection (OpenGL / Unity CalculateObliqueMatrix) so z_c + w_c = 0 matches plane."""
    q_clip: Vec4 = (_sgn(clip_plane_vs[0]), _sgn(clip_plane_vs[1]), 1.0, 1.0)
    q_view = mat_vec(invert4(proj), q_clip)
    denom = sum(clip_plane_vs[i] * q_view[i] for i in range(4))
    if abs(denom) <= 1e-12:
        raise ValueError("Clip plane nearly parallel to opposite frustum ray")
    scale = 2.0 / denom
    out = [row[:] for row in proj]
    out[2] = [scale * clip_plane_vs[i] - proj[3][i] for i in range(4)]
    return out


# ---------------------------------------------------------------------------
# 4. Crossing Detection & Velocity / Controller Yaw Remapping
# ---------------------------------------------------------------------------

def detect_portal_crossing(
    p0_local: Vec3,
    p1_local: Vec3,
    half_width: float,
    half_height: float,
    capsule_radius: float,
    capsule_half_height: float,
) -> tuple[bool, float, Vec3]:
    """Check if segment p0->p1 crosses Portal A from front (z > 0) to back (z <= 0) within clear opening."""
    z0, z1 = p0_local[2], p1_local[2]
    if not (z0 > 0.0 and z1 <= 0.0):
        return False, 0.0, p0_local
    t = z0 / (z0 - z1)
    hit = (
        p0_local[0] + t * (p1_local[0] - p0_local[0]),
        p0_local[1] + t * (p1_local[1] - p0_local[1]),
        0.0,
    )
    inside = (
        abs(hit[0]) <= max(0.0, half_width - capsule_radius)
        and abs(hit[1]) <= max(0.0, half_height - capsule_half_height)
    )
    return inside, t, hit


def remap_direction(vec_ws: Vec3, mirror_mat: Mat4) -> Vec3:
    """Transform a direction/velocity vector (w = 0) across the portal."""
    r = mat_vec(mirror_mat, (vec_ws[0], vec_ws[1], vec_ws[2], 0.0))
    return (r[0], r[1], r[2])


# ---------------------------------------------------------------------------
# 5. Deterministic SVG Diagram Generation (Warm Paper Palette)
# ---------------------------------------------------------------------------

def _project_point_screen(
    pt_ws: Vec3, view: Mat4, proj: Mat4, rect: tuple[float, float, float, float]
) -> tuple[float, float, float] | None:
    """Project 3D point into SVG rect (x0, y0, w, h) where SVG y grows downward."""
    vc = mat_vec(view, (pt_ws[0], pt_ws[1], pt_ws[2], 1.0))
    if vc[2] <= 0.05:
        return None
    cc = mat_vec(proj, vc)
    if abs(cc[3]) <= 1e-8:
        return None
    ndc_x, ndc_y, ndc_z = cc[0] / cc[3], cc[1] / cc[3], cc[2] / cc[3]
    x0, y0, w, h = rect
    sx = x0 + (ndc_x * 0.5 + 0.5) * w
    sy = y0 + (0.5 - ndc_y * 0.5) * h
    return sx, sy, ndc_z


def _clip_line_view_z(
    a_ws: Vec3, b_ws: Vec3, view: Mat4, min_z: float = 0.2
) -> tuple[Vec3, Vec3] | None:
    va = mat_vec(view, (a_ws[0], a_ws[1], a_ws[2], 1.0))
    vb = mat_vec(view, (b_ws[0], b_ws[1], b_ws[2], 1.0))
    if va[2] < min_z and vb[2] < min_z:
        return None
    if va[2] < min_z:
        t = (min_z - va[2]) / (vb[2] - va[2])
        a_ws = (a_ws[0] + t * (b_ws[0] - a_ws[0]), a_ws[1] + t * (b_ws[1] - a_ws[1]), a_ws[2] + t * (b_ws[2] - a_ws[2]))
    elif vb[2] < min_z:
        t = (min_z - vb[2]) / (va[2] - vb[2])
        b_ws = (b_ws[0] + t * (a_ws[0] - b_ws[0]), b_ws[1] + t * (a_ws[1] - b_ws[1]), b_ws[2] + t * (a_ws[2] - b_ws[2]))
    return a_ws, b_ws


def _project_segment(
    a_ws: Vec3, b_ws: Vec3, view: Mat4, proj: Mat4, rect: tuple[float, float, float, float]
) -> tuple[float, float, float, float] | None:
    clipped = _clip_line_view_z(a_ws, b_ws, view, 0.25)
    if clipped is None:
        return None
    pa = _project_point_screen(clipped[0], view, proj, rect)
    pb = _project_point_screen(clipped[1], view, proj, rect)
    if pa is None or pb is None:
        return None
    return pa[0], pa[1], pb[0], pb[1]


def build_portal_setup_svg() -> str:
    """Figure 1: Target visual effect (left) + Top-down 180-deg mirrored sightlines (right)."""
    lines: list[str] = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 396" width="960" height="396" role="img" aria-labelledby="t1">',
        '<title id="t1">传送门目标画面与A/B门180度镜像观察几何</title>',
        '<defs>',
        '  <clipPath id="vpLeft"><rect x="34" y="62" width="416" height="270" rx="5"/></clipPath>',
        '  <clipPath id="vpRight"><rect x="498" y="62" width="428" height="270" rx="5"/></clipPath>',
        '  <marker id="arrBlue" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">',
        '    <path d="M 0 1 L 10 5 L 0 9 z" fill="#2c5b78"/>',
        '  </marker>',
        '  <marker id="arrRed" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">',
        '    <path d="M 0 1 L 10 5 L 0 9 z" fill="#9e4736"/>',
        '  </marker>',
        '  <marker id="arrInk" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">',
        '    <path d="M 0 1 L 10 5 L 0 9 z" fill="#49453e"/>',
        '  </marker>',
        '</defs>',
        '<rect width="960" height="396" fill="#fbf9f4"/>',
        '<g font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        '<text x="242" y="38" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">目标画面：站在 A 门偏右侧，望见 B 门左前方</text>',
        '<text x="712" y="38" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">俯视几何：绕门上方向轴旋转 180° 的镜像视点</text>',
    ]

    # --- Left Panel: 3D Perspective Viewport ---
    vp = (34.0, 62.0, 416.0, 270.0)
    eye_a: Vec3 = (0.95, 1.35, 3.6)
    target_a: Vec3 = (0.0, 1.25, 0.0)
    model_a = identity4()
    model_b = translate(10.0, 0.0, 0.0)
    view_a = look_at_view_pos_z(eye_a, target_a)
    proj_a = perspective_pos_z_zero_one(math.radians(52.0), vp[2] / vp[3], 0.25, 40.0)
    view_b = virtual_camera_view_matrix(view_a, model_a, model_b)

    # Compute Portal A screen polygon
    pw, ph = 1.15, 2.25
    door_corners_a: list[Vec3] = [(-pw, 0.0, 0.0), (pw, 0.0, 0.0), (pw, ph, 0.0), (-pw, ph, 0.0)]
    door_pts_2d = [_project_point_screen(p, view_a, proj_a, vp) for p in door_corners_a]
    assert all(p is not None for p in door_pts_2d)
    poly_pts = " ".join(f"{p[0]:.1f},{p[1]:.1f}" for p in door_pts_2d if p is not None)
    lines.append(f'<defs><clipPath id="doorClip"><polygon points="{poly_pts}"/></clipPath></defs>')

    # Horizon in main camera
    hz_pt = _project_point_screen((0.0, 1.35, -30.0), view_a, proj_a, vp)
    hz_y = hz_pt[1] if hz_pt else 185.0

    lines.append('<g clip-path="url(#vpLeft)">')
    lines.append(f'<rect x="34" y="62" width="416" height="{hz_y - 62:.1f}" fill="#e9e4d8"/>')
    lines.append(f'<rect x="34" y="{hz_y:.1f}" width="416" height="{332 - hz_y:.1f}" fill="#ded8c8"/>')
    wall_l = _project_point_screen((-5.0, 0.0, 0.0), view_a, proj_a, vp)
    wall_r = _project_point_screen((5.0, 0.0, 0.0), view_a, proj_a, vp)
    if wall_l and wall_r:
        lines.append(
            f'<polygon points="34,62 450,62 {wall_r[0]:.1f},{wall_r[1]:.1f} {wall_l[0]:.1f},{wall_l[1]:.1f}" fill="#ece7dc"/>'
        )
        lines.append(
            f'<line x1="{wall_l[0]:.1f}" y1="{wall_l[1]:.1f}" x2="{wall_r[0]:.1f}" y2="{wall_r[1]:.1f}" stroke="#b8b09f" stroke-width="1.2"/>'
        )

    for gx in range(-4, 5):
        seg = _project_segment((gx * 0.6, 0.0, 0.0), (gx * 0.6, 0.0, 4.5), view_a, proj_a, vp)
        if seg:
            lines.append(f'<line x1="{seg[0]:.1f}" y1="{seg[1]:.1f}" x2="{seg[2]:.1f}" y2="{seg[3]:.1f}" stroke="#c5beae" stroke-width="1"/>')
    for gz in range(1, 7):
        seg = _project_segment((-3.0, 0.0, gz * 0.6), (3.0, 0.0, gz * 0.6), view_a, proj_a, vp)
        if seg:
            lines.append(f'<line x1="{seg[0]:.1f}" y1="{seg[1]:.1f}" x2="{seg[2]:.1f}" y2="{seg[3]:.1f}" stroke="#c5beae" stroke-width="1"/>')

    # Inside Portal A: World B rendered with view_b & proj_a
    lines.append('<g clip-path="url(#doorClip)">')
    hz_b_pt = _project_point_screen((10.0, 1.35, 40.0), view_b, proj_a, vp)
    hz_b_y = hz_b_pt[1] if hz_b_pt else hz_y
    lines.append(f'<rect x="34" y="62" width="416" height="{hz_b_y - 62:.1f}" fill="#dce6ec"/>')
    lines.append(f'<rect x="34" y="{hz_b_y:.1f}" width="416" height="{332 - hz_b_y:.1f}" fill="#e6dfd0"/>')
    lines.append(f'<line x1="34" y1="{hz_b_y:.1f}" x2="450" y2="{hz_b_y:.1f}" stroke="#9db0bc" stroke-width="1.2"/>')

    for gx in range(-6, 7):
        wx = 10.0 - gx * 0.6
        seg = _project_segment((wx, 0.0, 0.0), (wx, 0.0, 9.6), view_b, proj_a, vp)
        if seg:
            lines.append(f'<line x1="{seg[0]:.1f}" y1="{seg[1]:.1f}" x2="{seg[2]:.1f}" y2="{seg[3]:.1f}" stroke="#b9964d" stroke-opacity="0.55" stroke-width="1.1"/>')
    for gz in range(1, 16):
        seg = _project_segment((6.4, 0.0, gz * 0.6), (13.6, 0.0, gz * 0.6), view_b, proj_a, vp)
        if seg:
            lines.append(f'<line x1="{seg[0]:.1f}" y1="{seg[1]:.1f}" x2="{seg[2]:.1f}" y2="{seg[3]:.1f}" stroke="#b9964d" stroke-opacity="0.45" stroke-width="1"/>')

    # Clearly separated far pillar (right-deeper in door view) & near red pillar (left-closer in door view)
    for px_w, pz_w, ph_w, rad_w, col_fill, col_stroke in [
        (11.45, 5.2, 2.05, 0.18, "#7b8b6f", "#4f5d46"),
        (10.12, 2.1, 1.50, 0.13, "#c46d56", "#8c3f2b"),
    ]:
        b0 = _project_point_screen((px_w - rad_w, 0.0, pz_w), view_b, proj_a, vp)
        b1 = _project_point_screen((px_w + rad_w, 0.0, pz_w), view_b, proj_a, vp)
        t1 = _project_point_screen((px_w + rad_w, ph_w, pz_w), view_b, proj_a, vp)
        t0 = _project_point_screen((px_w - rad_w, ph_w, pz_w), view_b, proj_a, vp)
        if b0 and b1 and t1 and t0:
            p_str = f"{b0[0]:.1f},{b0[1]:.1f} {b1[0]:.1f},{b1[1]:.1f} {t1[0]:.1f},{t1[1]:.1f} {t0[0]:.1f},{t0[1]:.1f}"
            lines.append(f'<polygon points="{p_str}" fill="{col_fill}" stroke="{col_stroke}" stroke-width="1.3"/>')
    lines.append('</g>')

    lines.append(f'<polygon points="{poly_pts}" fill="none" stroke="#2c5b78" stroke-width="4.5" stroke-linejoin="round"/>')
    top_mid = (
        0.5 * (door_pts_2d[2][0] + door_pts_2d[3][0]),  # type: ignore[index]
        0.5 * (door_pts_2d[2][1] + door_pts_2d[3][1]) - 10.0,  # type: ignore[index]
    )
    lines.append(f'<text x="{top_mid[0]:.1f}" y="{top_mid[1]:.1f}" text-anchor="middle" fill="#2c5b78" font-size="13.5" font-weight="600">A 门（触发门）</text>')
    lines.append('</g>')
    lines.append('<rect x="34" y="62" width="416" height="270" fill="none" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>')
    lines.append('<text x="242" y="362" text-anchor="middle" fill="#5b564d" font-size="12.5">地面格线跨过门槛连续延伸，门内呈现 B 门外近红柱与远绿柱的视差</text>')

    # --- Right Panel: Top-Down 180-deg Mirrored Blueprint ---
    lines.append('<g clip-path="url(#vpRight)">')
    lines.append('<rect x="498" y="62" width="428" height="270" fill="#f4f0e6"/>')
    for gx in range(526, 926, 32):
        lines.append(f'<line x1="{gx}" y1="62" x2="{gx}" y2="332" stroke="#e5dfd2" stroke-width="1"/>')
    for gy in range(86, 332, 32):
        lines.append(f'<line x1="498" y1="{gy}" x2="926" y2="{gy}" stroke="#e5dfd2" stroke-width="1"/>')

    ax, ay = 596.0, 192.0
    bx, by = 810.0, 192.0
    ex, ey = 622.0, 282.0   # E = (+26, +90) relative to A
    epx, epy = bx - 26.0, by - 90.0  # E' = (-26, -90) relative to B = (784, 102)

    lines.append(f'<polygon points="{ex},{ey} {ax - 34},{ay} {ax + 34},{ay}" fill="#2c5b78" fill-opacity="0.13"/>')
    lines.append(f'<polygon points="{epx},{epy} {bx - 34},{by} {bx + 34},{by}" fill="#9e4736" fill-opacity="0.07"/>')
    t_ext = (314.0 - epy) / (by - epy)
    bx_l_ext = epx + t_ext * ((bx - 34.0) - epx)
    bx_r_ext = epx + t_ext * ((bx + 34.0) - epx)
    lines.append(
        f'<polygon points="{bx - 34},{by} {bx + 34},{by} {bx_r_ext:.1f},314 {bx_l_ext:.1f},314" fill="#9e4736" fill-opacity="0.15"/>'
    )

    lines.append(f'<line x1="{ex}" y1="{ey}" x2="{ax - 34}" y2="{ay}" stroke="#2c5b78" stroke-width="1.5"/>')
    lines.append(f'<line x1="{ex}" y1="{ey}" x2="{ax + 34}" y2="{ay}" stroke="#2c5b78" stroke-width="1.5"/>')
    lines.append(f'<line x1="{ex}" y1="{ey}" x2="{ax}" y2="{ay}" stroke="#2c5b78" stroke-width="1.8" stroke-dasharray="4 3" marker-end="url(#arrBlue)"/>')

    lines.append(f'<line x1="{epx}" y1="{epy}" x2="{bx - 34}" y2="{by}" stroke="#9e4736" stroke-width="1.3" stroke-dasharray="4 3"/>')
    lines.append(f'<line x1="{epx}" y1="{epy}" x2="{bx + 34}" y2="{by}" stroke="#9e4736" stroke-width="1.3" stroke-dasharray="4 3"/>')
    lines.append(f'<line x1="{bx - 34}" y1="{by}" x2="{bx_l_ext:.1f}" y2="314" stroke="#9e4736" stroke-width="1.6"/>')
    lines.append(f'<line x1="{bx + 34}" y1="{by}" x2="{bx_r_ext:.1f}" y2="314" stroke="#9e4736" stroke-width="1.6"/>')
    bc_ext_x = epx + ((294.0 - epy) / (by - epy)) * (bx - epx)
    lines.append(f'<line x1="{epx}" y1="{epy}" x2="{bc_ext_x:.1f}" y2="294" stroke="#9e4736" stroke-width="1.8" stroke-dasharray="5 3" marker-end="url(#arrRed)"/>')

    lines.append(f'<line x1="{ax - 36}" y1="{ay}" x2="{ax + 36}" y2="{ay}" stroke="#2c5b78" stroke-width="5" stroke-linecap="round"/>')
    lines.append(f'<line x1="{ax}" y1="{ay}" x2="{ax}" y2="{ay + 28}" stroke="#2c5b78" stroke-width="1.8" marker-end="url(#arrBlue)"/>')
    lines.append(f'<text x="{ax - 30}" y="{ay + 22}" fill="#2c5b78" font-size="11.5" font-weight="600">+Z_A</text>')
    lines.append(f'<text x="{ax}" y="{ay - 12}" text-anchor="middle" fill="#2c5b78" font-size="13" font-weight="600">A 门（入口）</text>')

    lines.append(f'<line x1="{bx - 36}" y1="{by}" x2="{bx + 36}" y2="{by}" stroke="#9e4736" stroke-width="5" stroke-linecap="round"/>')
    lines.append(f'<line x1="{bx}" y1="{by}" x2="{bx}" y2="{by + 28}" stroke="#9e4736" stroke-width="1.8" marker-end="url(#arrRed)"/>')
    lines.append(f'<text x="{bx - 30}" y="{by + 22}" fill="#9e4736" font-size="11.5" font-weight="600">+Z_B</text>')
    lines.append(f'<text x="{bx + 28}" y="{by - 12}" text-anchor="middle" fill="#9e4736" font-size="13" font-weight="600">B 门（出口）</text>')

    lines.append(f'<circle cx="{bx + 6}" cy="{by + 42}" r="6" fill="#c46d56" stroke="#8c3f2b" stroke-width="1.4"/>')
    lines.append(f'<circle cx="{bx + 36}" cy="{by + 92}" r="7" fill="#7b8b6f" stroke="#4f5d46" stroke-width="1.4"/>')
    lines.append(f'<text x="{bx + 48}" y="{by + 96}" fill="#4f5d46" font-size="11.5">远绿柱</text>')
    lines.append(f'<text x="{bx + 17}" y="{by + 46}" fill="#8c3f2b" font-size="11.5">近红柱</text>')

    lines.append(f'<circle cx="{ex}" cy="{ey}" r="5.8" fill="#2c5b78"/>')
    lines.append(f'<text x="{ex}" y="{ey + 20}" text-anchor="middle" fill="#2c5b78" font-size="12" font-weight="600">玩家相机 E（门前偏右）</text>')

    lines.append(f'<circle cx="{epx}" cy="{epy}" r="5.8" fill="#fbf9f4" stroke="#9e4736" stroke-width="2.4"/>')
    lines.append(f'<text x="{epx}" y="{epy - 12}" text-anchor="middle" fill="#9e4736" font-size="12" font-weight="600">虚拟相机 E&apos;（门后镜像位）</text>')

    lines.append('<path d="M 638 156 Q 703 124 766 156" fill="none" stroke="#49453e" stroke-width="1.4" stroke-dasharray="3 3" marker-end="url(#arrInk)"/>')
    lines.append('<rect x="649" y="118" width="108" height="22" rx="4" fill="#fbf9f4" stroke="#d8d2c5"/>')
    lines.append('<text x="703" y="133" text-anchor="middle" fill="#49453e" font-size="11.5" font-weight="600">绕上轴转 180°</text>')
    lines.append('</g>')
    lines.append('<rect x="498" y="62" width="428" height="270" fill="none" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>')

    lines.append('<text x="712" y="362" text-anchor="middle" fill="#5b564d" font-size="12.5">右手俯视：两门 +Z 均向下，E 与 E&apos; 相对各自门心成 180° 旋转对称</text>')
    lines.append('</g></svg>')
    return "\n".join(lines) + "\n"


def _render_portal_comparison_panel(
    lines: list[str],
    panel_idx: int,
    vp: tuple[float, float, float, float],
    title: str,
    subtitle: str,
    mode: str,
) -> None:
    """Render one of the 3 comparison viewports: 'fixed', 'quad_uv', or 'screen_uv'."""
    x0, y0, w, h = vp
    clip_id = f"cmpVp{panel_idx}"
    door_id = f"cmpDoor{panel_idx}"

    eye_a: Vec3 = (1.05, 1.35, 3.5)
    target_a: Vec3 = (0.05, 1.20, 0.0)
    model_a = identity4()
    model_b = translate(10.0, 0.0, 0.0)
    view_a = look_at_view_pos_z(eye_a, target_a)
    proj_a = perspective_pos_z_zero_one(math.radians(52.0), w / h, 0.25, 40.0)

    pw, ph = 1.15, 2.25
    door_corners_a: list[Vec3] = [(-pw, 0.0, 0.0), (pw, 0.0, 0.0), (pw, ph, 0.0), (-pw, ph, 0.0)]
    door_pts = [_project_point_screen(p, view_a, proj_a, vp) for p in door_corners_a]
    assert all(p is not None for p in door_pts)
    poly_pts = " ".join(f"{p[0]:.1f},{p[1]:.1f}" for p in door_pts if p is not None)

    lines.append(f'<defs><clipPath id="{clip_id}"><rect x="{x0:.1f}" y="{y0:.1f}" width="{w:.1f}" height="{h:.1f}" rx="5"/></clipPath>')
    lines.append(f'<clipPath id="{door_id}"><polygon points="{poly_pts}"/></clipPath></defs>')

    lines.append(f'<text x="{x0 + w * 0.5:.1f}" y="{y0 - 14:.1f}" text-anchor="middle" fill="#1c1c1c" font-size="14.5" font-weight="600">{title}</text>')

    hz_pt = _project_point_screen((0.0, 1.35, -30.0), view_a, proj_a, vp)
    hz_y = hz_pt[1] if hz_pt else (y0 + h * 0.45)

    lines.append(f'<g clip-path="url(#{clip_id})">')
    lines.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{w:.1f}" height="{hz_y - y0:.1f}" fill="#eae5d9"/>')
    lines.append(f'<rect x="{x0:.1f}" y="{hz_y:.1f}" width="{w:.1f}" height="{y0 + h - hz_y:.1f}" fill="#ded8c8"/>')
    wall_l = _project_point_screen((-5.0, 0.0, 0.0), view_a, proj_a, vp)
    wall_r = _project_point_screen((5.0, 0.0, 0.0), view_a, proj_a, vp)
    if wall_l and wall_r:
        lines.append(
            f'<polygon points="{x0},{y0} {x0 + w},{y0} {wall_r[0]:.1f},{wall_r[1]:.1f} {wall_l[0]:.1f},{wall_l[1]:.1f}" fill="#ede8dd"/>'
        )
        lines.append(f'<line x1="{wall_l[0]:.1f}" y1="{wall_l[1]:.1f}" x2="{wall_r[0]:.1f}" y2="{wall_r[1]:.1f}" stroke="#b8b09f" stroke-width="1.1"/>')

    # Room A floor grid
    for gx in range(-4, 5):
        seg = _project_segment((gx * 0.55, 0.0, 0.0), (gx * 0.55, 0.0, 4.2), view_a, proj_a, vp)
        if seg:
            lines.append(f'<line x1="{seg[0]:.1f}" y1="{seg[1]:.1f}" x2="{seg[2]:.1f}" y2="{seg[3]:.1f}" stroke="#beb7a6" stroke-width="1.1"/>')
    for gz in range(1, 7):
        seg = _project_segment((-2.8, 0.0, gz * 0.55), (2.8, 0.0, gz * 0.55), view_a, proj_a, vp)
        if seg:
            lines.append(f'<line x1="{seg[0]:.1f}" y1="{seg[1]:.1f}" x2="{seg[2]:.1f}" y2="{seg[3]:.1f}" stroke="#c6bfb0" stroke-width="1"/>')

    # Choose how RT is captured and mapped onto Portal A
    if mode == "fixed":
        # Fixed camera standing directly behind B looking straight out along +Z_B, mapped into door bounding box
        view_rt = look_at_view_pos_z((10.0, 1.35, -3.2), (10.0, 1.25, 2.0))
        xs = [p[0] for p in door_pts if p is not None]
        ys = [p[1] for p in door_pts if p is not None]
        rt_rect = (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
    elif mode == "quad_uv":
        # Correct virtual camera view_b, full-screen proj_a, BUT stuffed into the door's [0,1] UV rect!
        view_rt = virtual_camera_view_matrix(view_a, model_a, model_b)
        xs = [p[0] for p in door_pts if p is not None]
        ys = [p[1] for p in door_pts if p is not None]
        rt_rect = (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
    else:
        # Exact Screen-Space UV / Off-Axis Projection: RT spans full viewport vp and is sampled at screenPos!
        view_rt = virtual_camera_view_matrix(view_a, model_a, model_b)
        rt_rect = vp

    lines.append(f'<g clip-path="url(#{door_id})">')
    hz_b = _project_point_screen((10.0, 1.35, 40.0), view_rt, proj_a, rt_rect)
    hz_by = hz_b[1] if hz_b else hz_y
    lines.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{w:.1f}" height="{hz_by - y0:.1f}" fill="#dce6ec"/>')
    lines.append(f'<rect x="{x0:.1f}" y="{hz_by:.1f}" width="{w:.1f}" height="{y0 + h - hz_by:.1f}" fill="#e6dfd0"/>')
    lines.append(f'<line x1="{x0:.1f}" y1="{hz_by:.1f}" x2="{x0 + w:.1f}" y2="{hz_by:.1f}" stroke="#95aab7" stroke-width="1.2"/>')

    for gx in range(-6, 7):
        wx = 10.0 - gx * 0.55
        seg = _project_segment((wx, 0.0, 0.0), (wx, 0.0, 9.0), view_rt, proj_a, rt_rect)
        if seg:
            lines.append(f'<line x1="{seg[0]:.1f}" y1="{seg[1]:.1f}" x2="{seg[2]:.1f}" y2="{seg[3]:.1f}" stroke="#b9964d" stroke-opacity="0.65" stroke-width="1.15"/>')
    for gz in range(1, 15):
        seg = _project_segment((6.7, 0.0, gz * 0.55), (13.3, 0.0, gz * 0.55), view_rt, proj_a, rt_rect)
        if seg:
            lines.append(f'<line x1="{seg[0]:.1f}" y1="{seg[1]:.1f}" x2="{seg[2]:.1f}" y2="{seg[3]:.1f}" stroke="#b9964d" stroke-opacity="0.45" stroke-width="1"/>')

    for px_w, pz_w, ph_w, rad_w, col_fill, col_stroke in [
        (11.45, 5.0, 2.05, 0.19, "#7b8b6f", "#4f5d46"),
        (10.10, 2.0, 1.50, 0.14, "#c46d56", "#8c3f2b"),
    ]:
        b0 = _project_point_screen((px_w - rad_w, 0.0, pz_w), view_rt, proj_a, rt_rect)
        b1 = _project_point_screen((px_w + rad_w, 0.0, pz_w), view_rt, proj_a, rt_rect)
        t1 = _project_point_screen((px_w + rad_w, ph_w, pz_w), view_rt, proj_a, rt_rect)
        t0 = _project_point_screen((px_w - rad_w, ph_w, pz_w), view_rt, proj_a, rt_rect)
        if b0 and b1 and t1 and t0:
            p_str = f"{b0[0]:.1f},{b0[1]:.1f} {b1[0]:.1f},{b1[1]:.1f} {t1[0]:.1f},{t1[1]:.1f} {t0[0]:.1f},{t0[1]:.1f}"
            lines.append(f'<polygon points="{p_str}" fill="{col_fill}" stroke="{col_stroke}" stroke-width="1.2"/>')

    if mode == "quad_uv":
        # Highlight the sub-rectangle inside the squished RT that actually belonged to the portal
        u_min = (min(p[0] for p in door_pts if p) - x0) / w
        u_max = (max(p[0] for p in door_pts if p) - x0) / w
        v_min = (min(p[1] for p in door_pts if p) - y0) / h
        v_max = (max(p[1] for p in door_pts if p) - y0) / h
        sub_x = rt_rect[0] + u_min * rt_rect[2]
        sub_y = rt_rect[1] + v_min * rt_rect[3]
        sub_w = (u_max - u_min) * rt_rect[2]
        sub_h = (v_max - v_min) * rt_rect[3]
        lines.append(
            f'<rect x="{sub_x:.1f}" y="{sub_y:.1f}" width="{sub_w:.1f}" height="{sub_h:.1f}" fill="none" stroke="#9e4736" stroke-width="1.6" stroke-dasharray="3 2"/>'
        )
    lines.append('</g>')

    frame_color = "#2c5b78" if mode == "screen_uv" else "#9e4736"
    lines.append(f'<polygon points="{poly_pts}" fill="none" stroke="{frame_color}" stroke-width="3.6" stroke-linejoin="round"/>')
    lines.append('</g>')
    lines.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{w:.1f}" height="{h:.1f}" fill="none" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>')
    lines.append(f'<text x="{x0 + w * 0.5:.1f}" y="{y0 + h + 23:.1f}" text-anchor="middle" fill="#5b564d" font-size="12.5">{subtitle}</text>')


def build_portal_uv_comparison_svg() -> str:
    """Figure 2: 3-panel CPU-projected visual comparison of fixed camera vs quad UV vs screen UV/off-axis."""
    lines: list[str] = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 352" width="960" height="352" role="img" aria-labelledby="t2">',
        '<title id="t2">传送门纹理采样的三种结果对比：固定相机错位、网格UV挤压与屏幕空间对齐</title>',
        '<rect width="960" height="352" fill="#fbf9f4"/>',
        '<g font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
    ]
    panels = [
        ((24.0, 52.0, 288.0, 222.0), "① B 门放固定相机", "格线在门槛处错开，横移无正确视差", "fixed"),
        ((336.0, 52.0, 288.0, 222.0), "② 镜像相机 + 门面 [0,1] UV", "全屏视野挤进窄门框（红框才是所需区域）", "quad_uv"),
        ((648.0, 52.0, 288.0, 222.0), "③ 屏幕空间 UV / 离轴投影", "地板格线、地平线与双柱透视严丝合缝", "screen_uv"),
    ]
    for idx, (vp, title, sub, mode) in enumerate(panels):
        _render_portal_comparison_panel(lines, idx, vp, title, sub, mode)

    lines.append('<text x="480" y="330" text-anchor="middle" fill="#766f63" font-size="12">同一观察位置 E = (1.05, 1.35, 3.5) m 下的三维透视投影计算结果</text>')
    lines.append('</g></svg>')
    return "\n".join(lines) + "\n"


def build_portal_oblique_svg() -> str:
    """Figure 3: Top-down comparison of standard near plane (obstacle blocks camera) vs Lengyel oblique near plane."""
    lines: list[str] = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 364" width="960" height="364" role="img" aria-labelledby="t3">',
        '<title id="t3">虚拟相机普通近裁剪面穿帮与斜近裁剪平面几何对比</title>',
        '<rect width="960" height="364" fill="#fbf9f4"/>',
        '<g font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        '<text x="246" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">普通近裁剪面：门后墙壁/障碍物挡住虚拟镜头</text>',
        '<text x="714" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">斜近裁剪平面：近平面贴合 B 门，门后物体被剔除</text>',
    ]

    eye: Vec3 = (-1.15, 0.0, -3.5)
    target: Vec3 = (0.25, 0.0, 1.5)
    view = look_at_view_pos_z(eye, target)
    proj = perspective_pos_z_zero_one(math.radians(42.0), 1.0, 1.0, 7.2)
    plane_ws: Vec4 = (0.0, 0.0, 1.0, 0.0)
    plane_vs = transform_plane_to_view(plane_ws, view)
    proj_oblique = oblique_projection_zero_one(proj, plane_vs)

    def unproject_xz(inv_vp: Mat4, ndc_x: float, ndc_z: float) -> tuple[float, float]:
        p = mat_vec(inv_vp, (ndc_x, 0.0, ndc_z, 1.0))
        return p[0] / p[3], p[2] / p[3]

    inv_vp_std = invert4(mat_mul(proj, view))
    inv_vp_obl = invert4(mat_mul(proj_oblique, view))

    # Compute exact world bounds across both frustums + eye so all corners & labels fit cleanly
    sample_pts = [
        (eye[0], eye[2]),
        (-2.2, 0.0),
        (2.2, 0.0),
        *[unproject_xz(inv_vp_std, nx, nz) for nx in (-1.0, 1.0) for nz in (0.0, 1.0)],
        *[unproject_xz(inv_vp_obl, nx, nz) for nx in (-1.0, 1.0) for nz in (0.0, 1.0)],
    ]
    min_wx = min(p[0] for p in sample_pts) - 0.8
    max_wx = max(p[0] for p in sample_pts) + 0.9
    min_wz = min(p[1] for p in sample_pts) - 1.1
    max_wz = max(p[1] for p in sample_pts) + 1.1

    q_sign_x = _sgn(plane_vs[0]) or 1.0

    for panel_idx, (ox, inv_vp, is_obl) in enumerate([(30.0, inv_vp_std, False), (498.0, inv_vp_obl, True)]):
        lines.append(f'<rect x="{ox}" y="54" width="432" height="258" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>')

        def to_svg(wx: float, wz: float, ox_local: float = ox) -> tuple[float, float]:
            sx = ox_local + 32.0 + (wx - min_wx) / (max_wx - min_wx) * 368.0
            sy = 290.0 - (wz - min_wz) / (max_wz - min_wz) * 214.0
            return sx, sy

        cid = f"oblPanel{panel_idx}"
        lines.append(f'<defs><clipPath id="{cid}"><rect x="{ox}" y="54" width="432" height="258" rx="5"/></clipPath></defs>')
        lines.append(f'<g clip-path="url(#{cid})">')

        # Portal B infinite plane dashed line z = 0
        p_line_l = to_svg(min_wx, 0.0)
        p_line_r = to_svg(max_wx, 0.0)
        lines.append(f'<line x1="{p_line_l[0]:.1f}" y1="{p_line_l[1]:.1f}" x2="{p_line_r[0]:.1f}" y2="{p_line_r[1]:.1f}" stroke="#cfc8b8" stroke-width="1.2" stroke-dasharray="5 4"/>')

        nl = to_svg(*unproject_xz(inv_vp, -1.0, 0.0))
        nr = to_svg(*unproject_xz(inv_vp, 1.0, 0.0))
        fr = to_svg(*unproject_xz(inv_vp, 1.0, 1.0))
        fl = to_svg(*unproject_xz(inv_vp, -1.0, 1.0))
        fill_col = "#2c5b78" if is_obl else "#9e4736"
        lines.append(
            f'<polygon points="{nl[0]:.1f},{nl[1]:.1f} {nr[0]:.1f},{nr[1]:.1f} {fr[0]:.1f},{fr[1]:.1f} {fl[0]:.1f},{fl[1]:.1f}" fill="{fill_col}" fill-opacity="0.13" stroke="{fill_col}" stroke-width="1.6"/>'
        )

        es = to_svg(eye[0], eye[2])
        lines.append(f'<line x1="{es[0]:.1f}" y1="{es[1]:.1f}" x2="{nl[0]:.1f}" y2="{nl[1]:.1f}" stroke="#7d7669" stroke-width="1.1" stroke-dasharray="3 3"/>')
        lines.append(f'<line x1="{es[0]:.1f}" y1="{es[1]:.1f}" x2="{nr[0]:.1f}" y2="{nr[1]:.1f}" stroke="#7d7669" stroke-width="1.1" stroke-dasharray="3 3"/>')

        near_col = "#2c5b78" if is_obl else "#9e4736"
        lines.append(f'<line x1="{nl[0]:.1f}" y1="{nl[1]:.1f}" x2="{nr[0]:.1f}" y2="{nr[1]:.1f}" stroke="{near_col}" stroke-width="3"/>')
        lines.append(f'<line x1="{fl[0]:.1f}" y1="{fl[1]:.1f}" x2="{fr[0]:.1f}" y2="{fr[1]:.1f}" stroke="{near_col}" stroke-width="2" stroke-dasharray="5 3"/>')

        # Portal B bar on z = 0, x in [-1.5, 1.5]
        pb_l = to_svg(-1.5, 0.0)
        pb_r = to_svg(1.5, 0.0)
        lines.append(f'<line x1="{pb_l[0]:.1f}" y1="{pb_l[1]:.1f}" x2="{pb_r[0]:.1f}" y2="{pb_r[1]:.1f}" stroke="#1c1c1c" stroke-width="4.5" stroke-linecap="round"/>')
        lines.append(f'<text x="{ox + 12:.1f}" y="{pb_l[1] + 16:.1f}" fill="#1c1c1c" font-size="11.5" font-weight="600">B 门平面 (z = 0)</text>')

        # Obstacle behind Portal B: x in [-1.05, -0.05], z in [-1.75, -1.25]
        ob0 = to_svg(-1.05, -1.25)
        ob1 = to_svg(-0.05, -1.75)
        ob_w = ob1[0] - ob0[0]
        ob_h = ob1[1] - ob0[1]
        if not is_obl:
            lines.append(f'<rect x="{ob0[0]:.1f}" y="{ob0[1]:.1f}" width="{ob_w:.1f}" height="{ob_h:.1f}" rx="3" fill="#c4513d" stroke="#8c2d1d" stroke-width="1.5"/>')
            lines.append(f'<text x="{ob1[0] + 9:.1f}" y="{ob0[1] + 8:.1f}" fill="#8c2d1d" font-size="11.5" font-weight="600">门后障碍物（被画进纹理）</text>')
            lines.append(f'<text x="{nl[0] - 8:.1f}" y="{nl[1] + 4:.1f}" text-anchor="end" fill="#9e4736" font-size="11.5" font-weight="600">普通近裁剪面</text>')
        else:
            lines.append(f'<rect x="{ob0[0]:.1f}" y="{ob0[1]:.1f}" width="{ob_w:.1f}" height="{ob_h:.1f}" rx="3" fill="#ded9cd" stroke="#9e9789" stroke-width="1.3" stroke-dasharray="3 2"/>')
            lines.append(f'<text x="{ob1[0] + 9:.1f}" y="{ob0[1] + 8:.1f}" fill="#766f63" font-size="11.5">门后障碍物（z_c &lt; 0 已剔除）</text>')
            q_pt = to_svg(*unproject_xz(inv_vp, q_sign_x, 1.0))
            lines.append(f'<circle cx="{q_pt[0]:.1f}" cy="{q_pt[1]:.1f}" r="4.8" fill="#b9964d" stroke="#1c1c1c" stroke-width="1.2"/>')
            lines.append(f'<text x="{q_pt[0] - 4:.1f}" y="{q_pt[1] - 10:.1f}" fill="#49453e" font-size="11.5" font-weight="600">对角远点 Q (z_ndc = 1)</text>')
            far_lbl_x = 0.30 * fl[0] + 0.70 * fr[0] - 6.0
            far_lbl_y = 0.30 * fl[1] + 0.70 * fr[1] - 10.0
            lines.append(f'<text x="{far_lbl_x:.1f}" y="{far_lbl_y:.1f}" text-anchor="middle" fill="#2c5b78" font-size="11.5">倾斜后的远平面</text>')

        tgt_s = to_svg(0.55, 2.2)
        lines.append(f'<circle cx="{tgt_s[0]:.1f}" cy="{tgt_s[1]:.1f}" r="6.8" fill="#7b8b6f" stroke="#4f5d46" stroke-width="1.5"/>')
        lines.append(f'<text x="{tgt_s[0] + 11:.1f}" y="{tgt_s[1] + 4:.1f}" fill="#4f5d46" font-size="11.5">门外目标景物</text>')

        lines.append(f'<circle cx="{es[0]:.1f}" cy="{es[1]:.1f}" r="5.5" fill="#fbf9f4" stroke="{near_col}" stroke-width="2.4"/>')
        lines.append(f'<text x="{es[0]:.1f}" y="{es[1] + 18:.1f}" text-anchor="middle" fill="#1c1c1c" font-size="12" font-weight="600">虚拟相机 E&apos;</text>')
        lines.append('</g>')

    lines.append('<text x="246" y="340" text-anchor="middle" fill="#5b564d" font-size="12.5">平推普通近平面到门心距离，斜视时仍会一侧留杂物、另一侧切掉门槛地板</text>')
    lines.append('<text x="714" y="340" text-anchor="middle" fill="#5b564d" font-size="12.5">替换投影矩阵第 3 行使 z_c = 0 贴合门面，并用对角点 Q 保住有效视锥</text>')
    lines.append('</g></svg>')
    return "\n".join(lines) + "\n"


def generate_all_svgs(assets_illustrations_dir: Path) -> dict[str, dict[str, str]]:
    assets_illustrations_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "portal-setup-overview": ("portal-setup-overview.svg", build_portal_setup_svg()),
        "portal-uv-comparison": ("portal-uv-comparison.svg", build_portal_uv_comparison_svg()),
        "portal-oblique-clipping": ("portal-oblique-clipping.svg", build_portal_oblique_svg()),
    }
    report: dict[str, dict[str, str]] = {}
    for asset_id, (filename, content) in files.items():
        path = assets_illustrations_dir / filename
        data = content.encode("utf-8")
        path.write_bytes(data)
        report[asset_id] = {
            "local_path": f"illustrations/{filename}",
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Portal rendering reference checks & SVG generator")
    parser.add_argument("--write-svg", type=Path, help="Output directory for SVG illustrations")
    args = parser.parse_args()

    result: dict[str, object] = {}
    if args.write_svg:
        result["svgs"] = generate_all_svgs(args.write_svg)

    # Quick numeric summary matching article examples
    model_a = identity4()
    model_b = translate(10.0, 0.0, 0.0)
    t_mat = portal_mirror_matrix(model_a, model_b)
    eye_mapped = mat_vec(t_mat, (0.8, 1.6, 5.0, 1.0))
    vel_mapped = remap_direction((0.0, 0.0, -2.0), t_mat)
    result["mirrored_eye"] = eye_mapped[:3]
    result["mirrored_velocity"] = vel_mapped
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
