"""Deterministic CPU reference models and SVG generators for Batch 1 (5 articles).

Articles covered:
1. 01_数学与采样/空间变换 -> illustrations/spatial-mvp-frustum.svg
2. 01_数学与采样/旋转表示与插值 -> illustrations/rotation-slerp-gimbal.svg
3. 02_GPU与光栅化管线/渲染帧流程 -> illustrations/frame-pipeline-timeline.svg
4. 02_GPU与光栅化管线/光栅化与属性插值 -> illustrations/raster-perspective-quad.svg
5. 02_GPU与光栅化管线/光栅化可见性 -> illustrations/visibility-msaa-earlyz.svg

Python 3.10+, standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

Vec2 = tuple[float, float]
Vec3 = tuple[float, float, float]
Vec4 = tuple[float, float, float, float]
Quat = tuple[float, float, float, float]  # (x, y, z, w)


# ---------------------------------------------------------------------------
# 1. Spatial Transforms (MVP, Homogeneous Clipping, Inverse-Transpose Normal)
# ---------------------------------------------------------------------------

def project_view_to_clip_zero_one(
    pos_vs: Vec3, fov_y_rad: float, aspect: float, near_z: float, far_z: float
) -> Vec4:
    """View space (+Z forward) to [0, 1]-depth clip space."""
    inv_tan = 1.0 / math.tan(0.5 * fov_y_rad)
    a = far_z / (far_z - near_z)
    b = -(far_z * near_z) / (far_z - near_z)
    return (
        (inv_tan / aspect) * pos_vs[0],
        inv_tan * pos_vs[1],
        a * pos_vs[2] + b,
        pos_vs[2],
    )


def clip_segment_near_zero(a_clip: Vec4, b_clip: Vec4) -> tuple[float, Vec4]:
    """Clip segment a->b where a_z < 0 <= b_z against homogeneous near plane z_c = 0."""
    if not (a_clip[2] < 0.0 <= b_clip[2]):
        raise ValueError("Expected segment crossing from z_c < 0 into z_c >= 0")
    t = -a_clip[2] / (b_clip[2] - a_clip[2])
    hit = tuple(ac + t * (bc - ac) for ac, bc in zip(a_clip, b_clip))
    return t, hit  # type: ignore[return-value]


def transform_normal_inv_transpose(
    cols: tuple[Vec3, Vec3, Vec3], normal_os: Vec3
) -> Vec3:
    """Transform normal by cofactor / det = (M^-1)^T and normalize."""
    def cross(u: Vec3, v: Vec3) -> Vec3:
        return (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])

    c0, c1, c2 = cols
    r0, r1, r2 = cross(c1, c2), cross(c2, c0), cross(c0, c1)
    det = c0[0] * r0[0] + c0[1] * r0[1] + c0[2] * r0[2]
    if abs(det) <= 1e-8:
        return (0.0, 1.0, 0.0)
    nx = (r0[0] * normal_os[0] + r1[0] * normal_os[1] + r2[0] * normal_os[2]) / det
    ny = (r0[1] * normal_os[0] + r1[1] * normal_os[1] + r2[1] * normal_os[2]) / det
    nz = (r0[2] * normal_os[0] + r1[2] * normal_os[1] + r2[2] * normal_os[2]) / det
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    return (nx / length, ny / length, nz / length) if length > 1e-12 else (0.0, 1.0, 0.0)


# ---------------------------------------------------------------------------
# 2. Rotations (Quaternions, Shortest-Arc Slerp vs Nlerp, Exponential Damping)
# ---------------------------------------------------------------------------

def quat_from_axis_angle(axis: Vec3, angle_rad: float) -> Quat:
    length = math.sqrt(axis[0] ** 2 + axis[1] ** 2 + axis[2] ** 2)
    ux, uy, uz = axis[0] / length, axis[1] / length, axis[2] / length
    half = 0.5 * angle_rad
    s = math.sin(half)
    return (ux * s, uy * s, uz * s, math.cos(half))


def quat_mul(a: Quat, b: Quat) -> Quat:
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def quat_normalize(q: Quat) -> Quat:
    n = math.sqrt(sum(c * c for c in q))
    return (q[0] / n, q[1] / n, q[2] / n, q[3] / n)


def nlerp_shortest(a: Quat, b: Quat, t: float) -> Quat:
    dot = sum(x * y for x, y in zip(a, b))
    if dot < 0.0:
        b = (-b[0], -b[1], -b[2], -b[3])
    raw = tuple((1.0 - t) * x + t * y for x, y in zip(a, b))
    return quat_normalize(raw)  # type: ignore[return-value]


def slerp_shortest(a: Quat, b: Quat, t: float) -> Quat:
    dot = sum(x * y for x, y in zip(a, b))
    if dot < 0.0:
        b = (-b[0], -b[1], -b[2], -b[3])
        dot = -dot
    if dot > 0.9995:
        return nlerp_shortest(a, b, t)
    theta = math.acos(max(-1.0, min(1.0, dot)))
    sin_t = math.sin(theta)
    wa = math.sin((1.0 - t) * theta) / sin_t
    wb = math.sin(t * theta) / sin_t
    return tuple(wa * x + wb * y for x, y in zip(a, b))  # type: ignore[return-value]


def exp_smooth_factor(rate_k: float, dt: float) -> float:
    """Framerate-independent smoothing alpha = 1 - exp(-k * dt)."""
    return 1.0 - math.exp(-rate_k * dt)


# ---------------------------------------------------------------------------
# 3. Frame Dependencies (WAR + RAW + WAW) & Fixed-Step Accumulator
# ---------------------------------------------------------------------------

def build_pass_dependencies_with_war(
    passes: list[list[tuple[int, bool]]]
) -> list[tuple[int, int, int, str]]:
    """Build (src_pass, dst_pass, res_id, kind) edges including RAW, WAW, and WAR."""
    last_writer: dict[int, int] = {}
    readers_since_write: dict[int, list[int]] = {}
    edges: list[tuple[int, int, int, str]] = []

    for p_idx, accesses in enumerate(passes):
        for res_id, is_write in accesses:
            if not is_write:
                if res_id in last_writer and last_writer[res_id] != p_idx:
                    edges.append((last_writer[res_id], p_idx, res_id, "RAW"))
                readers_since_write.setdefault(res_id, [])
                if p_idx not in readers_since_write[res_id]:
                    readers_since_write[res_id].append(p_idx)
            else:
                active_readers = [r for r in readers_since_write.get(res_id, []) if r != p_idx]
                if active_readers:
                    for r in active_readers:
                        edges.append((r, p_idx, res_id, "WAR"))
                elif res_id in last_writer and last_writer[res_id] != p_idx:
                    edges.append((last_writer[res_id], p_idx, res_id, "WAW"))
                last_writer[res_id] = p_idx
                readers_since_write[res_id] = []
    return edges


# ---------------------------------------------------------------------------
# 4. Rasterization (Top-Left Edge Rule & Perspective-Correct Interpolation)
# ---------------------------------------------------------------------------

def edge_func(a: Vec2, b: Vec2, p: Vec2) -> float:
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def is_top_left_y_up(a: Vec2, b: Vec2) -> bool:
    """Screen +Y up, CCW winding: left edges go down (dy < 0), top edges are horizontal going left (dy == 0, dx < 0)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    return (dy < 0.0) or (dy == 0.0 and dx < 0.0)


def raster_test_ccw_y_up(v0: Vec2, v1: Vec2, v2: Vec2, p: Vec2) -> tuple[bool, Vec3]:
    area2 = edge_func(v0, v1, v2)
    if area2 <= 1e-8:
        return False, (0.0, 0.0, 0.0)
    e0 = edge_func(v1, v2, p)
    e1 = edge_func(v2, v0, p)
    e2 = edge_func(v0, v1, p)
    ok0 = (e0 > 0.0) or (e0 == 0.0 and is_top_left_y_up(v1, v2))
    ok1 = (e1 > 0.0) or (e1 == 0.0 and is_top_left_y_up(v2, v0))
    ok2 = (e2 > 0.0) or (e2 == 0.0 and is_top_left_y_up(v0, v1))
    if not (ok0 and ok1 and ok2):
        return False, (0.0, 0.0, 0.0)
    inv = 1.0 / area2
    return True, (e0 * inv, e1 * inv, e2 * inv)


def interp_perspective(bary: Vec3, clip_w: Vec3, attrs: tuple[Vec2, Vec2, Vec2]) -> Vec2:
    c0, c1, c2 = bary[0] / clip_w[0], bary[1] / clip_w[1], bary[2] / clip_w[2]
    denom = c0 + c1 + c2
    return (
        (c0 * attrs[0][0] + c1 * attrs[1][0] + c2 * attrs[2][0]) / denom,
        (c0 * attrs[0][1] + c1 * attrs[1][1] + c2 * attrs[2][1]) / denom,
    )


# ---------------------------------------------------------------------------
# 5. Visibility & MSAA Subsample Evaluation
# ---------------------------------------------------------------------------

def msaa4_subsample_step(
    wall_depths: tuple[float, float, float, float],
    char_depth: float,
    char_covered: tuple[bool, bool, bool, bool],
    init_stencil: int = 0x03,
) -> dict[str, object]:
    """Simulate Reversed-Z (>=) 4x MSAA pixel where wall is already drawn and character draws next.

    Stencil write mask 0xF0:
    - Depth pass -> write 0x10 into high nibble, write character color (1.0)
    - Depth fail (occluded by wall) -> write 0x20 into high nibble (X-ray silhouette tag), keep wall color (0.0)
    """
    colors = [0.0, 0.0, 0.0, 0.0]
    depths = list(wall_depths)
    stencils = [init_stencil] * 4

    for i in range(4):
        if not char_covered[i]:
            continue
        if char_depth >= depths[i]:  # Reversed-Z GreaterEqual
            depths[i] = char_depth
            colors[i] = 1.0
            stencils[i] = (stencils[i] & 0x0F) | 0x10
        else:
            stencils[i] = (stencils[i] & 0x0F) | 0x20

    resolved_gray = sum(colors) / 4.0
    # Contrast with wrong pre-averaged single depth comparison
    avg_wall_depth = sum(wall_depths) / 4.0
    wrong_avg_color = 1.0 if char_depth >= avg_wall_depth else 0.0
    return {
        "colors": colors,
        "depths": depths,
        "stencils": stencils,
        "resolved_gray": resolved_gray,
        "wrong_avg_color": wrong_avg_color,
    }


# ---------------------------------------------------------------------------
# SVG 1: spatial-mvp-frustum.svg (空间变换)
# ---------------------------------------------------------------------------

def build_spatial_mvp_svg() -> str:
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 366" width="960" height="366" role="img" aria-labelledby="ts1">',
        '<title id="ts1">观察变换的逆向对齐与视锥齐次近平面裁剪</title>',
        '<defs>',
        '  <marker id="sArrB" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#2c5b78"/></marker>',
        '  <marker id="sArrR" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#9e4736"/></marker>',
        '  <marker id="sArrK" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#49453e"/></marker>',
        '</defs>',
        '<rect width="960" height="366" fill="#fbf9f4"/>',
        '<g font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        '<text x="246" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">观察变换：相机连同布景一起搬回标准原点</text>',
        '<text x="714" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">投影与齐次裁剪：除法前在 z_c = 0 截断跨近面线段</text>',

        # Left panel box
        '<rect x="30" y="54" width="432" height="264" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
        # World axes on left sub-side
        '<line x1="66" y1="274" x2="188" y2="274" stroke="#9e9789" stroke-width="1.4" marker-end="url(#sArrK)"/>',
        '<line x1="66" y1="274" x2="66" y2="112" stroke="#9e9789" stroke-width="1.4" marker-end="url(#sArrK)"/>',
        '<text x="192" y="278" fill="#5b564d" font-size="11.5">+X_w</text>',
        '<text x="58" y="104" text-anchor="middle" fill="#5b564d" font-size="11.5">+Z_w</text>',
        '<text x="66" y="294" text-anchor="middle" fill="#5b564d" font-size="11.5">世界原点</text>',

        # Tilted camera in world space at (124, 224)
        '<circle cx="124" cy="224" r="5.5" fill="#2c5b78"/>',
        '<line x1="124" y1="224" x2="156" y2="176" stroke="#2c5b78" stroke-width="2" marker-end="url(#sArrB)"/>',
        '<line x1="124" y1="224" x2="172" y2="256" stroke="#9e4736" stroke-width="2" marker-end="url(#sArrR)"/>',
        '<text x="116" y="244" text-anchor="end" fill="#2c5b78" font-size="12" font-weight="600">相机 e</text>',
        '<text x="148" y="168" fill="#2c5b78" font-size="11.5">前轴 f</text>',
        '<text x="178" y="262" fill="#9e4736" font-size="11.5">右轴 r</text>',
        # Pillar P in world space at (176, 134)
        '<circle cx="176" cy="134" r="6.5" fill="#b9964d" stroke="#1c1c1c" stroke-width="1.2"/>',
        '<text x="176" y="121" text-anchor="middle" fill="#1c1c1c" font-size="12" font-weight="600">柱子 P_w</text>',
        '<line x1="124" y1="224" x2="176" y2="134" stroke="#49453e" stroke-width="1.2" stroke-dasharray="3 3"/>',

        # Curved arrow to standardized view space on right half of left panel
        '<path d="M 212 184 Q 254 152 294 184" fill="none" stroke="#49453e" stroke-width="1.5" stroke-dasharray="4 3" marker-end="url(#sArrK)"/>',
        '<rect x="206" y="138" width="96" height="22" rx="4" fill="#fbf9f4" stroke="#d8d2c5"/>',
        '<text x="254" y="153" text-anchor="middle" fill="#49453e" font-size="11.5" font-weight="600">p_v = Rᵀ(p_w − e)</text>',

        # View space axes at (342, 256)
        '<line x1="342" y1="256" x2="438" y2="256" stroke="#9e4736" stroke-width="1.8" marker-end="url(#sArrR)"/>',
        '<line x1="342" y1="256" x2="342" y2="108" stroke="#2c5b78" stroke-width="1.8" marker-end="url(#sArrB)"/>',
        '<circle cx="342" cy="256" r="5.5" fill="#2c5b78"/>',
        '<text x="444" y="274" text-anchor="end" fill="#9e4736" font-size="11.5">+X_v (右)</text>',
        '<text x="342" y="98" text-anchor="middle" fill="#2c5b78" font-size="11.5">+Z_v (前)</text>',
        '<text x="322" y="276" text-anchor="middle" fill="#2c5b78" font-size="11.5">相机归零</text>',
        # Pillar in view space at (368, 152)
        '<circle cx="368" cy="152" r="6.5" fill="#b9964d" stroke="#1c1c1c" stroke-width="1.2"/>',
        '<line x1="368" y1="152" x2="368" y2="256" stroke="#9e9789" stroke-width="1.1" stroke-dasharray="3 2"/>',
        '<line x1="342" y1="152" x2="368" y2="152" stroke="#9e9789" stroke-width="1.1" stroke-dasharray="3 2"/>',
        '<text x="378" y="156" fill="#1c1c1c" font-size="12" font-weight="600">P_v</text>',
        '<text x="246" y="342" text-anchor="middle" fill="#5b564d" font-size="12.5">先减相机位置 e，再与右、上、前三根单位轴做点积（等价于乘 Rᵀ）</text>',

        # Right panel: View frustum & homogeneous clipping of segment A(0, 0.5) -> B(1, 5)
        '<rect x="498" y="54" width="432" height="264" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
        '<polygon points="614,166 878,86 878,314 614,234" fill="#2c5b78" fill-opacity="0.11" stroke="#2c5b78" stroke-width="1.5"/>',
        '<line x1="548" y1="200" x2="614" y2="166" stroke="#9e9789" stroke-width="1.2" stroke-dasharray="3 3"/>',
        '<line x1="548" y1="200" x2="614" y2="234" stroke="#9e9789" stroke-width="1.2" stroke-dasharray="3 3"/>',
        '<line x1="532" y1="200" x2="906" y2="200" stroke="#cfc8b8" stroke-width="1.2" stroke-dasharray="4 3"/>',
        '<line x1="614" y1="136" x2="614" y2="266" stroke="#9e4736" stroke-width="2.8"/>',
        '<text x="614" y="126" text-anchor="middle" fill="#9e4736" font-size="12" font-weight="600">近裁剪面 z = 1 (z_c = 0)</text>',

        '<circle cx="548" cy="200" r="5.5" fill="#1c1c1c"/>',
        '<text x="548" y="222" text-anchor="middle" fill="#1c1c1c" font-size="12" font-weight="600">眼睛 (z=0)</text>',

        '<line x1="581" y1="200" x2="614" y2="192.4" stroke="#c4513d" stroke-width="3" stroke-dasharray="4 3"/>',
        '<line x1="614" y1="192.4" x2="862" y2="136" stroke="#2c5b78" stroke-width="3.2"/>',
        '<circle cx="581" cy="200" r="4.8" fill="#c4513d"/>',
        '<text x="576" y="186" text-anchor="middle" fill="#8c2d1d" font-size="11.5" font-weight="600">A (z=0.5)</text>',
        '<circle cx="614" cy="192.4" r="5.2" fill="#b9964d" stroke="#1c1c1c" stroke-width="1.3"/>',
        '<text x="626" y="212" fill="#49453e" font-size="11.5" font-weight="600">齐次交点 I (t = 1/9)</text>',
        '<circle cx="862" cy="136" r="5" fill="#2c5b78"/>',
        '<text x="854" y="123" text-anchor="end" fill="#2c5b78" font-size="11.5" font-weight="600">B (z=5, x=1)</text>',

        '<text x="742" y="252" text-anchor="middle" fill="#2c5b78" font-size="12" font-weight="600">视锥内部保留区：0 ≤ z_c ≤ w_c</text>',
        '<text x="742" y="272" text-anchor="middle" fill="#5b564d" font-size="11.5">裁剪后再统一除以 w_c 进入 NDC，避免跨过 w_c = 0 翻折</text>',
        '<text x="714" y="342" text-anchor="middle" fill="#5b564d" font-size="12.5">齐次裁剪让几何端点与纹理坐标 U 共用三维真实比例 t = 1/9</text>',
        '</g></svg>',
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# SVG 2: rotation-slerp-gimbal.svg (旋转表示与插值)
# ---------------------------------------------------------------------------

def build_rotation_svg() -> str:
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 366" width="960" height="366" role="img" aria-labelledby="ts2">',
        '<title id="ts2">欧拉角万向节死锁与四元数最短弧Slerp/Nlerp对比</title>',
        '<rect width="960" height="366" fill="#fbf9f4"/>',
        '<g font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        '<text x="246" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">万向节死锁：俯仰角 90° 时偏航与滚转共轴</text>',
        '<text x="714" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">单位四元数球面：符号对齐与 Nlerp / Slerp 步长</text>',

        # Left Panel: Normal Gimbal vs Pitch=90 Locked Gimbal
        '<rect x="30" y="54" width="432" height="264" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
        # Sub-diagram 1: Normal orthogonal gimbals (center 138, 180)
        '<text x="138" y="82" text-anchor="middle" fill="#1c1c1c" font-size="13" font-weight="600">常规姿态（三轴独立）</text>',
        '<line x1="138" y1="96" x2="138" y2="266" stroke="#2c5b78" stroke-width="2" stroke-dasharray="4 3"/>',
        '<ellipse cx="138" cy="180" rx="74" ry="74" fill="none" stroke="#2c5b78" stroke-width="3"/>',
        '<ellipse cx="138" cy="180" rx="62" ry="25" fill="none" stroke="#7b8b6f" stroke-width="3"/>',
        '<ellipse cx="138" cy="180" rx="22" ry="50" fill="none" stroke="#b9964d" stroke-width="3"/>',
        '<text x="138" y="286" text-anchor="middle" fill="#2c5b78" font-size="11.5">外环 Yaw · 中环 Pitch · 内环 Roll</text>',

        # Sub-diagram 2: Pitch = 90 deg -> Roll axis aligns vertically with Yaw axis! (center 354, 180)
        '<text x="354" y="82" text-anchor="middle" fill="#9e4736" font-size="13" font-weight="600">Pitch = 90°（两轴重合锁死）</text>',
        '<line x1="354" y1="94" x2="354" y2="268" stroke="#9e4736" stroke-width="2.6" stroke-dasharray="5 3"/>',
        '<ellipse cx="354" cy="180" rx="74" ry="74" fill="none" stroke="#2c5b78" stroke-width="3"/>',
        '<ellipse cx="354" cy="180" rx="62" ry="15" fill="none" stroke="#7b8b6f" stroke-width="2.6"/>',
        '<ellipse cx="354" cy="180" rx="52" ry="52" fill="none" stroke="#9e4736" stroke-width="3.2"/>',
        '<text x="354" y="152" text-anchor="middle" fill="#9e4736" font-size="11" font-weight="600">Yaw 与 Roll 共轴</text>',
        '<text x="354" y="286" text-anchor="middle" fill="#9e4736" font-size="11.5">仅剩 yaw − roll，丢一维自由度</text>',
        '<text x="246" y="342" text-anchor="middle" fill="#5b564d" font-size="12.5">奇点来自欧拉角参数化，换成单位四元数即可无奇点表达任意朝向</text>',

        # Right Panel: Unit Quaternion Circle (center 706, 192, radius 92)
        '<rect x="498" y="54" width="432" height="264" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
    ]

    cx, cy, r = 696.0, 194.0, 88.0
    lines.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="#fbf9f4" stroke="#bfb8a8" stroke-width="1.5"/>')

    # q0 at angle -20 deg (upper-right-ish? Let math angle a0 = 15 deg from top-left: let's use standard polar where 0 is right, -90 is up)
    # Put q0 at -115 deg (top-left) and +q1 at -15 deg (top-right): angle span = 100 deg!
    # Then -q1 is diametrically opposite +q1 at +165 deg (bottom-left): going q0 -> -q1 goes the long 260-deg arc!
    a0 = math.radians(-125.0)
    a1 = math.radians(-15.0)
    a1_neg = a1 + math.pi

    p0 = (cx + r * math.cos(a0), cy + r * math.sin(a0))
    p1 = (cx + r * math.cos(a1), cy + r * math.sin(a1))
    p1_neg = (cx + r * math.cos(a1_neg), cy + r * math.sin(a1_neg))

    # Long wrong arc from p0 counter-clockwise (downward through bottom) to p1_neg? Wait: from -125 deg going through +90 (bottom) to +165 deg is 125+165? No, -125 down to -180 (+180) to +165 is only 70 deg!
    #Wait! Good thing we checked the angle arithmetic!!
    # If q0 is at -125 deg and q1 is at -15 deg, their angle theta = 110 deg (> 90 deg, dot < 0)! Wait: for two unit quaternions in the SAME hemisphere, their quaternion angle theta is in [0, 90 deg] (since spatial rotation <= 180 deg corresponds to quaternion half-angle theta <= 90 deg)!!
    # YES!! Quaternion half-angle theta <= 90 deg when dot(q0, q1) >= 0!
    # Let's make theta = 72 deg (acute, dot > 0):
    # Put q0 at -110 deg (upper-left) and +q1 at -38 deg (upper-right): angle between q0 and +q1 is 72 deg (short arc across the top)!
    # Then -q1 is at -38 + 180 = +142 deg (lower-left): angle between q0 (-110 = +250 deg) and -q1 (+142 deg) is 108 deg (> 90 deg, dot < 0, representing 216-deg spatial rotation the wrong way)!
    a0 = math.radians(-116.0)
    a1 = math.radians(-36.0)  # theta = 80 deg (acute!)
    a1_neg = a1 + math.pi     # +144 deg (dot < 0, angle = 100 deg!)

    p0 = (cx + r * math.cos(a0), cy + r * math.sin(a0))
    p1 = (cx + r * math.cos(a1), cy + r * math.sin(a1))
    p1_neg = (cx + r * math.cos(a1_neg), cy + r * math.sin(a1_neg))

    # Diameter line connecting +q1 and -q1 through center
    lines.append(f'<line x1="{p1[0]:.1f}" y1="{p1[1]:.1f}" x2="{p1_neg[0]:.1f}" y2="{p1_neg[1]:.1f}" stroke="#cfc8b8" stroke-width="1.2" stroke-dasharray="3 3"/>')
    lines.append(f'<circle cx="{cx}" cy="{cy}" r="2.8" fill="#766f63"/>')

    # Wrong arc from p0 to p1_neg (counter-clockwise on screen = decreasing SVG angle from -116 to -216=+144, sweep-flag=0)
    lines.append(
        f'<path d="M {p0[0]:.1f} {p0[1]:.1f} A {r} {r} 0 0 0 {p1_neg[0]:.1f} {p1_neg[1]:.1f}" fill="none" stroke="#c4513d" stroke-width="2.2" stroke-dasharray="5 3"/>'
    )
    # Short Slerp arc from p0 to p1 (clockwise on screen = increasing angle -116 -> -36, sweep-flag=1)
    lines.append(
        f'<path d="M {p0[0]:.1f} {p0[1]:.1f} A {r} {r} 0 0 1 {p1[0]:.1f} {p1[1]:.1f}" fill="none" stroke="#2c5b78" stroke-width="3"/>'
    )
    # Nlerp chord from p0 to p1
    lines.append(f'<line x1="{p0[0]:.1f}" y1="{p0[1]:.1f}" x2="{p1[0]:.1f}" y2="{p1[1]:.1f}" stroke="#b9964d" stroke-width="2.2"/>')

    # Plot t = 0.25, 0.5, 0.75 points on chord -> radially projected vs Slerp arc points
    for t_step in (0.25, 0.5, 0.75):
        # Slerp uniform angle point
        ang_s = a0 + t_step * (a1 - a0)
        sx, sy = cx + r * math.cos(ang_s), cy + r * math.sin(ang_s)
        lines.append(f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="3.6" fill="#2c5b78"/>')
        # Chord point
        lx = (1.0 - t_step) * p0[0] + t_step * p1[0]
        ly = (1.0 - t_step) * p0[1] + t_step * p1[1]
        lines.append(f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="3.0" fill="#b9964d"/>')
        lines.append(f'<line x1="{cx}" y1="{cy}" x2="{lx:.1f}" y2="{ly:.1f}" stroke="#b9964d" stroke-opacity="0.45" stroke-width="1" stroke-dasharray="2 2"/>')

    # Endpoints
    lines.append(f'<circle cx="{p0[0]:.1f}" cy="{p0[1]:.1f}" r="5.5" fill="#1c1c1c"/>')
    lines.append(f'<text x="{p0[0] - 10:.1f}" y="{p0[1] - 8:.1f}" text-anchor="end" fill="#1c1c1c" font-size="12" font-weight="600">起点 q₀</text>')

    lines.append(f'<circle cx="{p1[0]:.1f}" cy="{p1[1]:.1f}" r="5.5" fill="#2c5b78"/>')
    lines.append(f'<text x="{p1[0] + 10:.1f}" y="{p1[1] - 4:.1f}" fill="#2c5b78" font-size="12" font-weight="600">+q₁ (点积 &gt; 0)</text>')

    lines.append(f'<circle cx="{p1_neg[0]:.1f}" cy="{p1_neg[1]:.1f}" r="5.2" fill="#fbf9f4" stroke="#c4513d" stroke-width="2.2"/>')
    lines.append(f'<text x="{p1_neg[0] + 10:.1f}" y="{p1_neg[1] + 16:.1f}" fill="#8c2d1d" font-size="11.5" font-weight="600">−q₁（同朝向，未翻转会绕远路）</text>')

    # Legend annotations on right side
    lines.append('<text x="706" y="84" text-anchor="middle" fill="#2c5b78" font-size="11.5" font-weight="600">蓝弧 Slerp：等时间转过等弧长</text>')
    lines.append('<text x="802" y="182" fill="#8b6d2c" font-size="11.5" font-weight="600">黄弦 Nlerp：弦上等分</text>')
    lines.append('<text x="802" y="199" fill="#8b6d2c" font-size="11.5">再投影（中段略快）</text>')
    lines.append('<text x="590" y="196" text-anchor="end" fill="#8c2d1d" font-size="11.5">点积 &lt; 0 反向弧</text>')

    lines.append('<text x="714" y="342" text-anchor="middle" fill="#5b564d" font-size="12.5">插值前先判断 q₀·q₁ 符号统一到同一半球，小夹角退化为 Nlerp 防除零</text>')
    lines.append('</g></svg>')
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# SVG 3: frame-pipeline-timeline.svg (渲染帧流程)
# ---------------------------------------------------------------------------

def build_frame_timeline_svg() -> str:
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 390" width="960" height="390" role="img" aria-labelledby="ts3">',
        '<title id="ts3">60FPS端到端帧流水线延迟时间轴与8x8视口单三角形采样</title>',
        '<defs>',
        '  <marker id="fArr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#9e4736"/></marker>',
        '</defs>',
        '<rect width="960" height="390" fill="#fbf9f4"/>',
        '<g font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        '<text x="322" y="34" text-anchor="middle" fill="#1c1c1c" font-size="15" font-weight="600">为什么稳跑 60 FPS 仍觉得延迟：吞吐量 vs 单次输入端到端耗时</text>',
        '<text x="790" y="34" text-anchor="middle" fill="#1c1c1c" font-size="15" font-weight="600">8 × 8 视口：覆盖与深度写入</text>',

        # Left wide panel: Pipeline swimlanes (x=28..616, y=50..344)
        '<rect x="28" y="50" width="588" height="294" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
    ]

    # Time scale: t = 0..36 ms mapped to x = 148..592 (12.33 px/ms)
    def tx(ms: float) -> float:
        return 148.0 + ms * 12.2

    # VSync vertical dashed lines at 0, 16.67, 33.33 ms
    for idx, v_ms in enumerate((0.0, 16.67, 33.33)):
        vx = tx(v_ms)
        lines.append(f'<line x1="{vx:.1f}" y1="68" x2="{vx:.1f}" y2="296" stroke="#b9964d" stroke-width="1.5" stroke-dasharray="4 3"/>')
        lines.append(f'<text x="{vx:.1f}" y="64" text-anchor="middle" fill="#8b6d2c" font-size="11" font-weight="600">VSync {v_ms:.1f}ms</text>')

    lanes = [
        ("输入与模拟", 94),
        ("CPU 录制提交", 148),
        ("GPU 队列绘制", 202),
        ("屏幕扫描呈现", 256),
    ]
    for label, ly in lanes:
        lines.append(f'<text x="138" y="{ly + 16}" text-anchor="end" fill="#1c1c1c" font-size="12" font-weight="600">{label}</text>')
        lines.append(f'<line x1="144" y1="{ly + 28}" x2="598" y2="{ly + 28}" stroke="#e2dcd0" stroke-width="1"/>')

    # Frame N ( Slate Blue #2c5b78 ): Input/Sim 0..2.5ms, CPU Record 2.5..6.0ms, GPU 6.0..15.0ms, Scanout 16.67..33.33ms (mid-screen @ 25ms)
    # Frame N+1 ( Olive #7b8b6f ): Sim 16.67..19.2ms, CPU 19.2..22.7ms, GPU 22.7..31.7ms
    # Also CPU Frame Ring pre-recording N+1 early option noted cleanly
    blocks = [
        # Frame N
        (tx(0.0), 94, tx(2.5) - tx(0.0), "#2c5b78", ""),
        (tx(2.5), 148, tx(6.0) - tx(2.5), "#2c5b78", ""),
        (tx(6.0), 202, tx(15.0) - tx(6.0), "#2c5b78", "帧 N 绘制 9ms"),
        (tx(16.67), 256, tx(33.33) - tx(16.67), "#2c5b78", "帧 N 逐行扫描 (中部 ≈ 25ms)"),
        # Frame N+1
        (tx(16.67), 94, tx(19.2) - tx(16.67), "#7b8b6f", ""),
        (tx(19.2), 148, tx(22.7) - tx(19.2), "#7b8b6f", ""),
        (tx(22.7), 202, tx(31.7) - tx(22.7), "#7b8b6f", "帧 N+1 绘制 9ms"),
    ]
    for bx, by, bw, col, txt in blocks:
        lines.append(f'<rect x="{bx:.1f}" y="{by}" width="{bw:.1f}" height="24" rx="3" fill="{col}" fill-opacity="0.86"/>')
        if txt:
            lines.append(f'<text x="{bx + bw * 0.5:.1f}" y="{by + 16}" text-anchor="middle" fill="#fbf9f4" font-size="11">{txt}</text>')
    lines.append(f'<text x="{tx(6.0) + 4:.1f}" y="164" fill="#2c5b78" font-size="11">6ms 提交</text>')
    lines.append(f'<text x="{tx(15.0) + 4:.1f}" y="218" fill="#2c5b78" font-size="10.5">15ms</text>')

    # End-to-end latency bracket from t = 0 to t = 25 ms (mid-screen photon)
    x0_lat, x1_lat = tx(0.0), tx(25.0)
    lines.append(f'<line x1="{x0_lat:.1f}" y1="312" x2="{x1_lat:.1f}" y2="312" stroke="#9e4736" stroke-width="2" marker-end="url(#fArr)"/>')
    lines.append(f'<line x1="{x0_lat:.1f}" y1="304" x2="{x0_lat:.1f}" y2="320" stroke="#9e4736" stroke-width="1.8"/>')
    lines.append(f'<line x1="{x1_lat:.1f}" y1="280" x2="{x1_lat:.1f}" y2="320" stroke="#9e4736" stroke-width="1.4" stroke-dasharray="3 2"/>')
    lines.append(f'<text x="{0.5 * (x0_lat + x1_lat):.1f}" y="330" text-anchor="middle" fill="#9e4736" font-size="12" font-weight="600">单次转向端到端延迟 ≈ 25 ms（若 GPU 涨到 11 ms 错过刷新，直接跳至 41.7 ms）</text>')

    # Right panel: 8x8 pixel grid (x=638..932, y=50..344)
    lines.append('<rect x="638" y="50" width="294" height="294" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>')
    gx0, gy0, cell = 677.0, 74.0, 27.0  # 8 * 27 = 216 px square; bottom-left origin at (gx0, gy0 + 216)

    def g2s(px: float, py: float) -> tuple[float, float]:
        return gx0 + px * cell, gy0 + (8.0 - py) * cell

    # Background grid & covered pixel cells
    for iy in range(8):
        for ix in range(8):
            cx_f, cy_f = ix + 0.5, iy + 0.5
            sx, sy = gx0 + ix * cell, gy0 + (7 - iy) * cell
            # Red chess piece covers (1..3, 1..3) with z = 0.2; triangle covers x + y <= 8
            in_piece = (1 <= ix <= 2) and (1 <= iy <= 2)
            in_tri = (cx_f + cy_f) < 8.0
            on_edge = abs((cx_f + cy_f) - 8.0) < 1e-6
            if in_piece:
                fill = "#c46d56"
                op = "0.65"
            elif in_tri:
                fill = "#2c5b78"
                op = "0.20"
            elif on_edge:
                fill = "#b9964d"
                op = "0.32"
            else:
                fill = "#fbf9f4"
                op = "0.85"
            lines.append(f'<rect x="{sx:.1f}" y="{sy:.1f}" width="{cell}" height="{cell}" fill="{fill}" fill-opacity="{op}" stroke="#cfc8b8" stroke-width="0.9"/>')
            dot_col = "#8c2d1d" if in_piece else ("#2c5b78" if in_tri else ("#8b6d2c" if on_edge else "#beb7a6"))
            lines.append(f'<circle cx="{sx + cell * 0.5:.1f}" cy="{sy + cell * 0.5:.1f}" r="2.2" fill="{dot_col}"/>')

    # Triangle outline A(0,0) - B(8,0) - C(0,8)
    ta, tb, tc = g2s(0, 0), g2s(8, 0), g2s(0, 8)
    lines.append(f'<polygon points="{ta[0]:.1f},{ta[1]:.1f} {tb[0]:.1f},{tb[1]:.1f} {tc[0]:.1f},{tc[1]:.1f}" fill="none" stroke="#2c5b78" stroke-width="2.4"/>')
    # Foreground piece outline (1..3, 1..3)
    pa, pb = g2s(1, 3), g2s(3, 1)
    lines.append(f'<rect x="{pa[0]:.1f}" y="{pa[1]:.1f}" width="{2 * cell:.1f}" height="{2 * cell:.1f}" fill="none" stroke="#9e4736" stroke-width="2.2"/>')

    lines.append(f'<text x="{ta[0] - 6:.1f}" y="{ta[1] + 15:.1f}" fill="#2c5b78" font-size="11" font-weight="600">A(0,0)</text>')
    lines.append(f'<text x="{tb[0] - 18:.1f}" y="{tb[1] + 15:.1f}" fill="#2c5b78" font-size="11" font-weight="600">B(8,0)</text>')
    lines.append(f'<text x="{tc[0] + 4:.1f}" y="{tc[1] - 6:.1f}" fill="#2c5b78" font-size="11" font-weight="600">C(0,8)</text>')
    lines.append('<text x="785" y="316" text-anchor="middle" fill="#8c2d1d" font-size="11.5" font-weight="600">红棋子 z=0.2 覆写棋盘 z=0.5</text>')
    lines.append('<text x="785" y="334" text-anchor="middle" fill="#8b6d2c" font-size="11">黄格中心恰好压在斜边上</text>')

    lines.append('<text x="480" y="372" text-anchor="middle" fill="#5b564d" font-size="12.5">帧率衡量每秒完成的帧数；输入延迟追踪同一次操作穿过四级流水的总耗时</text>')
    lines.append('</g></svg>')
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# SVG 4: raster-perspective-quad.svg (光栅化与属性插值 — REAL pixel rasterization!)
# ---------------------------------------------------------------------------

def _render_tilted_checkerboard(
    lines: list[str], ox: float, oy: float, w: float, h: float, perspective_correct: bool
) -> None:
    """Rasterize a tilted 3D quad split into 2 triangles onto a crisp pixel grid!

    Shows with 100% mathematical truth how screen-linear UV bends sharply across the diagonal,
    while perspective-correct UV (a/w / 1/w) keeps every checkerboard stripe straight!
    """
    # 3D tilted floor quad in view space: x in [-1.5, 1.5], y = -1.0, z from 1.4 (near) to 5.2 (far)
    verts_vs: list[Vec3] = [
        (-1.45, -0.95, 1.35),  # 0: near-left  (u=0, v=0)
        (1.45, -0.95, 1.35),   # 1: near-right (u=1, v=0)
        (1.45, -0.95, 5.40),   # 2: far-right  (u=1, v=1)
        (-1.45, -0.95, 5.40),  # 3: far-left   (u=0, v=1)
    ]
    uvs: list[Vec2] = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    fov = math.radians(62.0)
    aspect = w / h

    # Project to screen grid (nx x ny cells)
    nx, ny = 68, 52
    cw, ch = w / nx, h / ny
    proj_pts: list[tuple[Vec2, float]] = []
    for vx, vy, vz in verts_vs:
        cc = project_view_to_clip_zero_one((vx, vy, vz), fov, aspect, 0.2, 20.0)
        ndc_x, ndc_y = cc[0] / cc[3], cc[1] / cc[3]
        # Map NDC y in [-0.88, -0.10] generously to full panel height so floor fills the view!
        gx = (ndc_x * 0.52 + 0.5) * nx
        gy = ((ndc_y - (-0.86)) / 0.74) * ny
        proj_pts.append(((gx, gy), cc[3]))

    # Two CCW triangles in +Y-up grid: (0, 1, 2) and (0, 2, 3)
    tris = [(0, 1, 2), (0, 2, 3)]
    clip_id = "chkClipPC" if perspective_correct else "chkClipLin"
    lines.append(f'<defs><clipPath id="{clip_id}"><rect x="{ox:.1f}" y="{oy:.1f}" width="{w:.1f}" height="{h:.1f}" rx="5"/></clipPath></defs>')
    lines.append(f'<g clip-path="url(#{clip_id})">')
    lines.append(f'<rect x="{ox:.1f}" y="{oy:.1f}" width="{w:.1f}" height="{h:.1f}" fill="#e6e1d5"/>')

    for iy in range(ny):
        py = iy + 0.5
        sy = oy + (ny - 1 - iy) * ch
        for ix in range(nx):
            px = ix + 0.5
            sx = ox + ix * cw
            for i0, i1, i2 in tris:
                (p0, w0), (p1, w1), (p2, w2) = proj_pts[i0], proj_pts[i1], proj_pts[i2]
                hit, bary = raster_test_ccw_y_up(p0, p1, p2, (px, py))
                if not hit:
                    continue
                uv0, uv1, uv2 = uvs[i0], uvs[i1], uvs[i2]
                if perspective_correct:
                    u, v = interp_perspective(bary, (w0, w1, w2), (uv0, uv1, uv2))
                else:
                    u = bary[0] * uv0[0] + bary[1] * uv1[0] + bary[2] * uv2[0]
                    v = bary[0] * uv0[1] + bary[1] * uv1[1] + bary[2] * uv2[1]
                cell_u = int(math.floor(u * 6.0))
                cell_v = int(math.floor(v * 6.0))
                is_dark = ((cell_u + cell_v) & 1) == 0
                col = "#36332e" if is_dark else "#f7f4ec"
                lines.append(f'<rect x="{sx:.2f}" y="{sy:.2f}" width="{cw + 0.25:.2f}" height="{ch + 0.25:.2f}" fill="{col}"/>')
                break

    d0 = (ox + proj_pts[0][0][0] * cw, oy + (ny - proj_pts[0][0][1]) * ch)
    d2 = (ox + proj_pts[2][0][0] * cw, oy + (ny - proj_pts[2][0][1]) * ch)
    seam_col = "#c4513d" if not perspective_correct else "#2c5b78"
    lines.append(f'<line x1="{d0[0]:.1f}" y1="{d0[1]:.1f}" x2="{d2[0]:.1f}" y2="{d2[1]:.1f}" stroke="{seam_col}" stroke-width="2" stroke-dasharray="4 3"/>')
    lines.append('</g>')
    lines.append(f'<rect x="{ox:.1f}" y="{oy:.1f}" width="{w:.1f}" height="{h:.1f}" fill="none" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>')


def build_raster_perspective_svg() -> str:
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 356" width="960" height="356" role="img" aria-labelledby="ts4">',
        '<title id="ts4">Top-Left共享边归属、屏幕线性插值折断与透视校正插值及2x2 Quad差分</title>',
        '<rect width="960" height="356" fill="#fbf9f4"/>',
        '<g font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        '<text x="168" y="36" text-anchor="middle" fill="#1c1c1c" font-size="14.5" font-weight="600">① Top-Left 规则与 2×2 辅助线程</text>',
        '<text x="480" y="36" text-anchor="middle" fill="#9e4736" font-size="14.5" font-weight="600">② 屏幕线性插值（沿对角线折断）</text>',
        '<text x="792" y="36" text-anchor="middle" fill="#2c5b78" font-size="14.5" font-weight="600">③ 透视校正插值（格线笔直近大远小）</text>',

        '<rect x="24" y="52" width="288" height="224" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
    ]
    gx0, gy0, gs = 84.0, 78.0, 42.0  # 4x4 grid = 168x168
    lines.append(f'<polygon points="{gx0},{gy0 + 168} {gx0 + 168},{gy0 + 168} {gx0 + 168},{gy0}" fill="#2c5b78" fill-opacity="0.16"/>')
    lines.append(f'<polygon points="{gx0},{gy0 + 168} {gx0 + 168},{gy0} {gx0},{gy0}" fill="#b9964d" fill-opacity="0.16"/>')
    for r in range(4):
        for c in range(4):
            sx, sy = gx0 + c * gs, gy0 + r * gs
            lines.append(f'<rect x="{sx}" y="{sy}" width="{gs}" height="{gs}" fill="none" stroke="#cfc8b8" stroke-width="1"/>')
            cx_p, cy_p = sx + gs * 0.5, sy + gs * 0.5
            if r + c == 3:
                lines.append(f'<circle cx="{cx_p}" cy="{cy_p}" r="4.8" fill="#2c5b78" stroke="#fbf9f4" stroke-width="1.3"/>')
            elif r + c > 3:
                lines.append(f'<circle cx="{cx_p}" cy="{cy_p}" r="3.6" fill="#2c5b78"/>')
            else:
                lines.append(f'<circle cx="{cx_p}" cy="{cy_p}" r="3.6" fill="#b9964d"/>')

    lines.append(f'<rect x="{gx0 + 2 * gs}" y="{gy0}" width="{2 * gs}" height="{2 * gs}" fill="none" stroke="#9e4736" stroke-width="2.2" stroke-dasharray="4 2"/>')
    lines.append(f'<line x1="{gx0}" y1="{gy0 + 168}" x2="{gx0 + 168}" y2="{gy0}" stroke="#1c1c1c" stroke-width="2"/>')
    lines.append(f'<text x="{gx0 + 84}" y="{gy0 + 188}" text-anchor="middle" fill="#2c5b78" font-size="11.5" font-weight="600">压边圆点仅归左/上边所属三角形</text>')
    lines.append(f'<text x="{gx0 + 168}" y="{gy0 - 7}" text-anchor="end" fill="#9e4736" font-size="11" font-weight="600">2×2 Quad 求 ddx/ddy</text>')
    lines.append('<text x="168" y="298" text-anchor="middle" fill="#5b564d" font-size="12.5">共享边不漏不重；边外辅助线程补齐差分</text>')

    # Panel 2: Screen-linear interpolation (bent!)
    _render_tilted_checkerboard(lines, 336.0, 52.0, 288.0, 224.0, perspective_correct=False)
    lines.append('<text x="480" y="298" text-anchor="middle" fill="#8c2d1d" font-size="12.5">直接按屏幕重心混合 UV，格线在红虚线处弯折</text>')

    # Panel 3: Perspective-correct interpolation (straight!)
    _render_tilted_checkerboard(lines, 648.0, 52.0, 288.0, 224.0, perspective_correct=True)
    lines.append('<text x="792" y="298" text-anchor="middle" fill="#2c5b78" font-size="12.5">插值 (UV/w) ÷ (1/w)，跨对角线完全连续</text>')

    lines.append('<text x="480" y="334" text-anchor="middle" fill="#766f63" font-size="12">右两幅由软光栅参考函数逐像素计算生成（近端 z = 1.35 m，远端 z = 5.40 m）</text>')
    lines.append('</g></svg>')
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# SVG 5: visibility-msaa-earlyz.svg (光栅化可见性)
# ---------------------------------------------------------------------------

def build_visibility_msaa_svg() -> str:
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 366" width="960" height="366" role="img" aria-labelledby="ts5">',
        '<title id="ts5">4x MSAA子采样独立深度模板测试与Early-Z/Late-Z硬件路径对比</title>',
        '<defs>',
        '  <marker id="vArrB" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#2c5b78"/></marker>',
        '  <marker id="vArrR" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#9e4736"/></marker>',
        '</defs>',
        '<rect width="960" height="366" fill="#fbf9f4"/>',
        '<g font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        '<text x="256" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">4× MSAA 墙边像素：着色一次，4 个子样本各自比深度</text>',
        '<text x="722" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">Early-Z 提前剔除 vs 着色器副作用触发 Late-Z</text>',

        # Left Panel (x=28..484, y=54..316)
        '<rect x="28" y="54" width="456" height="262" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
        # Zoomed single pixel box (x=54..242, y=78..266, 188x188)
        '<rect x="54" y="78" width="188" height="188" fill="#fbf9f4" stroke="#1c1c1c" stroke-width="1.8"/>',
        # Wall polygon covers left/bottom 3 subsamples (dark warm gray)
        '<polygon points="54,78 192,78 152,266 54,266" fill="#49453e" fill-opacity="0.78"/>',
        '<text x="64" y="98" fill="#fbf9f4" font-size="11.5" font-weight="600">矮墙 (z = 0.05)</text>',
        '<text x="234" y="254" text-anchor="end" fill="#2c5b78" font-size="12" font-weight="600">角色隙缝</text>',
        '<text x="234" y="238" text-anchor="end" fill="#2c5b78" font-size="11.5">(z = 0.02)</text>',

        # Pixel center (142, 168) - shaded ONCE!
        '<rect x="136" y="162" width="12" height="12" fill="#b9964d" stroke="#1c1c1c" stroke-width="1.3"/>',
        '<text x="114" y="156" text-anchor="middle" fill="#fbf9f4" font-size="10.5" font-weight="600">中心着色 1 次</text>',

        '<circle cx="118" cy="126" r="6.8" fill="#c4513d" stroke="#fbf9f4" stroke-width="1.5"/>',
        '<text x="130" y="130" fill="#fbf9f4" font-size="11">S0 挡</text>',
        '<circle cx="82" cy="194" r="6.8" fill="#c4513d" stroke="#fbf9f4" stroke-width="1.5"/>',
        '<text x="94" y="198" fill="#fbf9f4" font-size="11">S1 挡</text>',
        '<circle cx="128" cy="236" r="6.8" fill="#c4513d" stroke="#fbf9f4" stroke-width="1.5"/>',
        '<text x="114" y="254" text-anchor="end" fill="#fbf9f4" font-size="11">S2 挡</text>',
        '<circle cx="210" cy="138" r="7.2" fill="#2c5b78" stroke="#fbf9f4" stroke-width="1.6"/>',
        '<text x="210" y="122" text-anchor="middle" fill="#2c5b78" font-size="11.5" font-weight="600">S3 通过!</text>',

        # Right half of left panel: Resolve comparison cards (x=258..470)
        '<rect x="258" y="82" width="212" height="104" rx="4" fill="#fbf9f4" stroke="#2c5b78" stroke-width="1.4"/>',
        '<text x="364" y="103" text-anchor="middle" fill="#2c5b78" font-size="12.5" font-weight="600">逐子样本深度 + Resolve</text>',
        '<text x="268" y="125" fill="#1c1c1c" font-size="11">S0..S2: 0.02 &lt; 0.05 → dpfail(0x23)</text>',
        '<text x="268" y="145" fill="#1c1c1c" font-size="11">S3: 0.02 ≥ 0.00 → 写入角色色 1.0</text>',
        '<rect x="268" y="156" width="22" height="18" fill="#404040" stroke="#1c1c1c"/>',
        '<text x="298" y="169" fill="#2c5b78" font-size="11.5" font-weight="600">平均亮度 = 0.25（平滑过渡）</text>',

        '<rect x="258" y="200" width="212" height="66" rx="4" fill="#fbf9f4" stroke="#9e4736" stroke-width="1.3" stroke-dasharray="4 2"/>',
        '<text x="364" y="220" text-anchor="middle" fill="#9e4736" font-size="12" font-weight="600">错误：先把墙深度平均为 0.0375</text>',
        '<rect x="268" y="232" width="22" height="18" fill="#050505" stroke="#1c1c1c"/>',
        '<text x="298" y="245" fill="#8c2d1d" font-size="11.5">0.02 &lt; 0.0375 → 整颗变黑锯齿</text>',

        '<text x="256" y="296" text-anchor="middle" fill="#5b564d" font-size="11.5">反向 Z (GreaterEqual)：被挡子样本用 dpfail 标出隔墙轮廓，可见子样本共享一次着色</text>',

        # Right Panel (x=508..932, y=54..316): Early-Z vs Late-Z flow
        '<rect x="508" y="54" width="424" height="262" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',

        # Track 1: Early-Z Fast Path (y=82..166)
        '<text x="526" y="84" fill="#2c5b78" font-size="12.5" font-weight="600">常规不透明几何（Early-Z 生效）</text>',
        '<rect x="526" y="96" width="84" height="38" rx="4" fill="#fbf9f4" stroke="#2c5b78" stroke-width="1.4"/>',
        '<text x="568" y="119" text-anchor="middle" fill="#1c1c1c" font-size="11.5">光栅化覆盖</text>',
        '<line x1="610" y1="115" x2="634" y2="115" stroke="#2c5b78" stroke-width="1.6" marker-end="url(#vArrB)"/>',

        '<rect x="636" y="96" width="112" height="38" rx="4" fill="#2c5b78"/>',
        '<text x="692" y="114" text-anchor="middle" fill="#fbf9f4" font-size="11.5" font-weight="600">Early-Z / 模板</text>',
        '<text x="692" y="128" text-anchor="middle" fill="#dce6ec" font-size="10.5">被墙挡住直接丢弃</text>',
        '<line x1="748" y1="115" x2="774" y2="115" stroke="#2c5b78" stroke-width="1.6" marker-end="url(#vArrB)"/>',

        '<rect x="776" y="96" width="138" height="38" rx="4" fill="#fbf9f4" stroke="#2c5b78" stroke-width="1.4"/>',
        '<text x="845" y="114" text-anchor="middle" fill="#2c5b78" font-size="11.5" font-weight="600">片元着色 + 写附件</text>',
        '<text x="845" y="128" text-anchor="middle" fill="#5b564d" font-size="10.5">仅存活样本算光照</text>',

        # Divider
        '<line x1="526" y1="168" x2="914" y2="168" stroke="#d8d2c5" stroke-width="1.2" stroke-dasharray="4 3"/>',

        # Track 2: Late-Z Fallback Path (y=188..280)
        '<text x="526" y="194" fill="#9e4736" font-size="12.5" font-weight="600">含 clip / discard 或改写 SV_Depth（退回 Late-Z）</text>',
        '<rect x="526" y="208" width="84" height="42" rx="4" fill="#fbf9f4" stroke="#9e4736" stroke-width="1.4"/>',
        '<text x="568" y="233" text-anchor="middle" fill="#1c1c1c" font-size="11.5">光栅化覆盖</text>',
        '<line x1="610" y1="229" x2="634" y2="229" stroke="#9e4736" stroke-width="1.6" marker-end="url(#vArrR)"/>',

        '<rect x="636" y="208" width="144" height="42" rx="4" fill="#c4513d" fill-opacity="0.15" stroke="#9e4736" stroke-width="1.5"/>',
        '<text x="708" y="226" text-anchor="middle" fill="#8c2d1d" font-size="11.5" font-weight="600">被迫先跑片元着色器</text>',
        '<text x="708" y="242" text-anchor="middle" fill="#8c2d1d" font-size="10.5">被挡草叶也得算完采样与裁剪</text>',
        '<line x1="780" y1="229" x2="804" y2="229" stroke="#9e4736" stroke-width="1.6" marker-end="url(#vArrR)"/>',

        '<rect x="806" y="208" width="108" height="42" rx="4" fill="#9e4736"/>',
        '<text x="860" y="226" text-anchor="middle" fill="#fbf9f4" font-size="11.5" font-weight="600">Late-Z 深度写回</text>',
        '<text x="860" y="242" text-anchor="middle" fill="#f4e3de" font-size="10.5">此时才能确定遮挡</text>',

        '<text x="720" y="286" text-anchor="middle" fill="#5b564d" font-size="11.5">镂空材质可先跑极简 Depth Prepass 写定深度，主光照改用 Equal 恢复 Early-Z</text>',

        '<text x="480" y="344" text-anchor="middle" fill="#5b564d" font-size="12.5">MSAA 解耦了着色频率与可见性采样率；Early-Z 依赖“着色前深度与覆盖已知”</text>',
        '</g></svg>',
    ]
    return "\n".join(lines) + "\n"


def generate_batch1_svgs(out_dir: Path) -> dict[str, dict[str, str]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    specs = {
        "spatial-mvp-frustum": ("spatial-mvp-frustum.svg", build_spatial_mvp_svg()),
        "rotation-slerp-gimbal": ("rotation-slerp-gimbal.svg", build_rotation_svg()),
        "frame-pipeline-timeline": ("frame-pipeline-timeline.svg", build_frame_timeline_svg()),
        "raster-perspective-quad": ("raster-perspective-quad.svg", build_raster_perspective_svg()),
        "visibility-msaa-earlyz": ("visibility-msaa-earlyz.svg", build_visibility_msaa_svg()),
    }
    report: dict[str, dict[str, str]] = {}
    for asset_id, (fname, svg_text) in specs.items():
        p = out_dir / fname
        raw = svg_text.encode("utf-8")
        p.write_bytes(raw)
        report[asset_id] = {
            "local_path": f"illustrations/{fname}",
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write-svg", type=Path)
    args = parser.parse_args()
    out: dict[str, object] = {}
    if args.write_svg:
        out["svgs"] = generate_batch1_svgs(args.write_svg)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
