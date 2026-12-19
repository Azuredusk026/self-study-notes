"""Deterministic SVG diagram generator for 5 flagship KB domain articles.

Generates:
1. illustrations/brdf-ggx-lobes.svg          -> 04_光照模型与PBR/BRDF与微表面模型
2. illustrations/shadow-acne-pcss.svg        -> 05_光照阴影与GI/Shadow Map
3. illustrations/taa-neighborhood-clamp.svg  -> 02_GPU与光栅化管线/时域历史校验
4. illustrations/rendergraph-lifetime-aliasing.svg -> 13_渲染架构/Render Graph
5. illustrations/netcode-prediction-reconcile.svg  -> 21_游戏网络/客户端预测
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path


def ggx_ndf(cos_theta: float, alpha: float) -> float:
    a2 = alpha * alpha
    d = cos_theta * cos_theta * (a2 - 1.0) + 1.0
    return a2 / (math.pi * d * d)


def build_brdf_ggx_svg() -> str:
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 360" width="960" height="360" role="img" aria-labelledby="fg1">',
        '<title id="fg1">GGX法线分布长尾展宽与微表面遮蔽及多次散射示意</title>',
        '<defs>',
        '  <marker id="gArrB" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#2c5b78"/></marker>',
        '  <marker id="gArrR" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#9e4736"/></marker>',
        '  <marker id="gArrG" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#b9964d"/></marker>',
        '</defs>',
        '<rect width="960" height="360" fill="#fbf9f4"/>',
        '<g font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        '<text x="246" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">GGX 法线分布 D(H)：峰值随粗糙度降低，但长尾托住总能量</text>',
        '<text x="714" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">微表面几何遮蔽 G 与单次散射丢掉的二次反弹</text>',

        # Left Panel: Exact plotted GGX curves over theta_H in [-75 deg, +75 deg]
        '<rect x="30" y="54" width="432" height="258" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
        '<line x1="68" y1="268" x2="428" y2="268" stroke="#766f63" stroke-width="1.4"/>',
        '<line x1="248" y1="268" x2="248" y2="78" stroke="#cfc8b8" stroke-width="1.2" stroke-dasharray="4 3"/>',
        '<text x="248" y="288" text-anchor="middle" fill="#5b564d" font-size="11.5">半角偏离 θ_H = 0° (H = N)</text>',
        '<text x="86" y="288" text-anchor="middle" fill="#5b564d" font-size="11">−70°</text>',
        '<text x="410" y="288" text-anchor="middle" fill="#5b564d" font-size="11">+70°</text>',
    ]

    # Plot GGX alpha=0.28 (tall narrow + long tail), GGX alpha=0.60 (broad), and Blinn-Phong p=22 (no tail)
    def plot_curve(fn, stroke: str, width_px: float, dash: str = "") -> str:
        pts = []
        for i in range(-70, 71, 2):
            rad = math.radians(i)
            val = fn(rad)
            sx = 248.0 + (i / 70.0) * 166.0
            sy = 268.0 - min(val, 4.1) * 43.0
            pts.append(f"{sx:.1f},{sy:.1f}")
        extra = f' stroke-dasharray="{dash}"' if dash else ""
        return f'<polyline points="{" ".join(pts)}" fill="none" stroke="{stroke}" stroke-width="{width_px}"{extra}/>'

    lines.append(plot_curve(lambda r: ggx_ndf(math.cos(r), 0.28), "#2c5b78", 2.6))
    lines.append(plot_curve(lambda r: ggx_ndf(math.cos(r), 0.58), "#b9964d", 2.6))
    lines.append(plot_curve(lambda r: ((22.0 + 2.0) / (2.0 * math.pi)) * (max(math.cos(r), 0.0) ** 22), "#9e4736", 1.8, "5 3"))

    lines.append('<text x="260" y="96" fill="#2c5b78" font-size="12" font-weight="600">GGX α = 0.28（尖峰 + 柔和长尾）</text>')
    lines.append('<text x="304" y="196" fill="#8b6d2c" font-size="12" font-weight="600">GGX α = 0.58（宽亮斑）</text>')
    lines.append('<text x="76" y="146" fill="#9e4736" font-size="11.5">Blinn-Phong（边缘骤降无长尾）</text>')
    lines.append('<text x="246" y="338" text-anchor="middle" fill="#5b564d" font-size="12.5">投影半球积分 ∫ D(H)(N·H) dω_H ≡ 1，粗糙度只重分配角度而不凭空吞吐能量</text>')

    # Right Panel: Microfacet V-cavity profile
    lines.extend([
        '<rect x="498" y="54" width="432" height="258" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
        # Macroscopic normal N dashed line
        '<line x1="526" y1="214" x2="902" y2="214" stroke="#9e9789" stroke-width="1.2" stroke-dasharray="4 3"/>',
        '<text x="896" y="206" text-anchor="end" fill="#5b564d" font-size="11">宏观平面 N</text>',
        # Sawtooth microfacets
        '<polyline points="530,224 592,168 666,252 748,162 824,244 896,178" fill="none" stroke="#1c1c1c" stroke-width="3" stroke-linejoin="round"/>',

        # Ray 1: Single bounce unobstructed (Blue L -> V) on left ridge
        '<line x1="544" y1="104" x2="574" y2="184" stroke="#2c5b78" stroke-width="2" marker-end="url(#gArrB)"/>',
        '<line x1="574" y1="184" x2="626" y2="98" stroke="#2c5b78" stroke-width="2" marker-end="url(#gArrB)"/>',
        '<text x="582" y="94" text-anchor="middle" fill="#2c5b78" font-size="11.5" font-weight="600">单次有效镜面反射</text>',

        # Ray 2: Masking (hits slope at 636,218, reflected ray blocked by right ridge 748,162!)
        '<line x1="608" y1="112" x2="640" y2="222" stroke="#9e4736" stroke-width="1.8" marker-end="url(#gArrR)"/>',
        '<line x1="640" y1="222" x2="704" y2="204" stroke="#9e4736" stroke-width="1.8" stroke-dasharray="4 2"/>',
        '<circle cx="704" cy="204" r="4.5" fill="#c4513d"/>',
        '<text x="698" y="276" text-anchor="middle" fill="#8c2d1d" font-size="11.5" font-weight="600">几何掩蔽（出射被邻坡挡住 → G 衰减）</text>',

        # Ray 3: Multiple bounce (Gold dashed secondary bounce escaping!)
        '<line x1="704" y1="204" x2="758" y2="98" stroke="#b9964d" stroke-width="2" stroke-dasharray="5 3" marker-end="url(#gArrG)"/>',
        '<text x="808" y="112" text-anchor="middle" fill="#8b6d2c" font-size="11.5" font-weight="600">二次反弹逃逸能量</text>',
        '<text x="808" y="129" text-anchor="middle" fill="#8b6d2c" font-size="11">（单散射模型漏算 → 高粗糙变暗）</text>',

        '<text x="714" y="338" text-anchor="middle" fill="#5b564d" font-size="12.5">高度相关 Smith 考虑进出同一山谷的相关性；多散射项补回凹槽二次反弹能量</text>',
        '</g></svg>',
    ])
    return "\n".join(lines) + "\n"


def build_shadow_pcss_svg() -> str:
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 360" width="960" height="360" role="img" aria-labelledby="fg2">',
        '<title id="fg2">阴影粉刺与彼得潘偏置权衡及PCSS相似三角形半影估算</title>',
        '<rect width="960" height="360" fill="#fbf9f4"/>',
        '<g font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        '<text x="246" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">离散深度纹素：自阴影条纹 vs 偏置过大悬浮漏光</text>',
        '<text x="714" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">PCSS 软阴影：半影宽度 w_p = w_l · (d_r − d_b) / d_b</text>',

        # Left Panel: Shadow Acne staircase vs Peter Panning
        '<rect x="30" y="54" width="432" height="258" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
        # Slanted ground receiver line from (64, 246) to (256, 178)
        '<line x1="60" y1="248" x2="256" y2="176" stroke="#1c1c1c" stroke-width="2.6"/>',
        # Discrete shadow map texel depth steps along light rays (vertical light from top)
        '<line x1="84" y1="239" x2="128" y2="239" stroke="#9e4736" stroke-width="3"/>',
        '<line x1="128" y1="223" x2="172" y2="223" stroke="#9e4736" stroke-width="3"/>',
        '<line x1="172" y1="207" x2="216" y2="207" stroke="#9e4736" stroke-width="3"/>',
        # Light rays
        '<line x1="106" y1="86" x2="106" y2="239" stroke="#b9964d" stroke-width="1.3" stroke-dasharray="3 3"/>',
        '<line x1="150" y1="86" x2="150" y2="223" stroke="#b9964d" stroke-width="1.3" stroke-dasharray="3 3"/>',
        '<line x1="194" y1="86" x2="194" y2="207" stroke="#b9964d" stroke-width="1.3" stroke-dasharray="3 3"/>',
        # Highlight self-occluded half-texels where surface z_r > step z_s
        '<line x1="84" y1="240" x2="106" y2="231" stroke="#c4513d" stroke-width="5"/>',
        '<line x1="128" y1="224" x2="150" y2="215" stroke="#c4513d" stroke-width="5"/>',
        '<line x1="172" y1="208" x2="194" y2="199" stroke="#c4513d" stroke-width="5"/>',
        '<text x="154" y="106" text-anchor="middle" fill="#8b6d2c" font-size="11.5" font-weight="600">光源纹素中心采样</text>',
        '<text x="154" y="276" text-anchor="middle" fill="#8c2d1d" font-size="11.5" font-weight="600">红段 z_r &gt; z_s 误判自遮挡（条纹）</text>',

        # Divider inside left panel -> Peter Panning on right sub-side (x=282..442)
        '<line x1="272" y1="74" x2="272" y2="294" stroke="#d8d2c5" stroke-width="1.2" stroke-dasharray="4 3"/>',
        # Ground + Vertical Pillar standing on ground at (344, 240)
        '<line x1="290" y1="242" x2="444" y2="242" stroke="#1c1c1c" stroke-width="2.4"/>',
        '<rect x="322" y="132" width="26" height="110" fill="#2c5b78" fill-opacity="0.82" stroke="#1c1c1c" stroke-width="1.3"/>',
        # Slanted light ray past pillar foot, pushed down by huge bias -> gap between foot (348) and shadow start (380)!
        '<line x1="306" y1="92" x2="404" y2="242" stroke="#b9964d" stroke-width="1.4" stroke-dasharray="4 2"/>',
        '<line x1="348" y1="242" x2="378" y2="242" stroke="#f7d58b" stroke-width="5"/>',
        '<line x1="378" y1="242" x2="434" y2="242" stroke="#49453e" stroke-width="5"/>',
        '<text x="366" y="268" text-anchor="middle" fill="#8c2d1d" font-size="11.5" font-weight="600">偏置过大：柱脚漏光脱节</text>',
        '<text x="246" y="338" text-anchor="middle" fill="#5b564d" font-size="12.5">结合表面斜率与法线偏移按纹素世界尺寸自适应，才能兼顾防条纹与接地感</text>',

        # Right Panel: PCSS Similar Triangles
        '<rect x="498" y="54" width="432" height="258" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
        # Area light at y = 90, x = 668..756 (w_l = 88)
        '<line x1="668" y1="90" x2="756" y2="90" stroke="#b9964d" stroke-width="6" stroke-linecap="round"/>',
        '<text x="712" y="76" text-anchor="middle" fill="#8b6d2c" font-size="12" font-weight="600">面光源宽度 w_l</text>',

        # Blocker edge at (712, 172) -> d_b from 90 to 172
        '<line x1="712" y1="172" x2="824" y2="172" stroke="#2c5b78" stroke-width="5" stroke-linecap="round"/>',
        '<text x="830" y="176" fill="#2c5b78" font-size="12" font-weight="600">遮挡物 (深度 d_b)</text>',

        # Receiver ground at y = 266 -> d_r from 90 to 266
        '<line x1="560" y1="266" x2="890" y2="266" stroke="#1c1c1c" stroke-width="2.6"/>',

        # Cross rays from light left (668,90) and right (756,90) through blocker edge (712,172) to y=266:
        # t = (266 - 90) / (172 - 90) = 176 / 82 = 2.14634
        # From 668 -> 668 + 2.14634 * 44 = 762.4; From 756 -> 756 - 2.14634 * 44 = 661.6!
        '<polygon points="661.6,266 762.4,266 712,172" fill="#9e4736" fill-opacity="0.15"/>',
        '<line x1="668" y1="90" x2="762.4" y2="266" stroke="#9e4736" stroke-width="1.5" stroke-dasharray="4 3"/>',
        '<line x1="756" y1="90" x2="661.6" y2="266" stroke="#9e4736" stroke-width="1.5" stroke-dasharray="4 3"/>',
        # Penumbra bar on receiver
        '<line x1="661.6" y1="266" x2="762.4" y2="266" stroke="#9e4736" stroke-width="5"/>',
        '<line x1="762.4" y1="266" x2="878" y2="266" stroke="#49453e" stroke-width="5"/>',
        '<text x="712" y="290" text-anchor="middle" fill="#9e4736" font-size="12" font-weight="600">半影过滤宽度 w_p</text>',
        '<text x="826" y="290" text-anchor="middle" fill="#49453e" font-size="11.5">本影区</text>',

        # Vertical depth dimension markers on left (x = 544 & 584)
        '<line x1="588" y1="90" x2="588" y2="172" stroke="#2c5b78" stroke-width="1.4"/>',
        '<text x="582" y="136" text-anchor="end" fill="#2c5b78" font-size="11.5" font-weight="600">d_b</text>',
        '<line x1="544" y1="90" x2="544" y2="266" stroke="#1c1c1c" stroke-width="1.4"/>',
        '<text x="538" y="182" text-anchor="end" fill="#1c1c1c" font-size="11.5" font-weight="600">d_r</text>',

        '<text x="714" y="338" text-anchor="middle" fill="#5b564d" font-size="12.5">遮挡物贴近地面 (d_r → d_b) 时半影自动收窄变实，远离地面时自然散开变软</text>',
        '</g></svg>',
    ]
    return "\n".join(lines) + "\n"


def build_taa_clamp_svg() -> str:
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 356" width="960" height="356" role="img" aria-labelledby="fg3">',
        '<title id="fg3">TAA遮挡暴露深度拒绝与YCoCg颜色包围盒Clamp对Clip矫正几何对比</title>',
        '<defs>',
        '  <marker id="tArrB" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#2c5b78"/></marker>',
        '  <marker id="tArrR" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#9e4736"/></marker>',
        '</defs>',
        '<rect width="960" height="356" fill="#fbf9f4"/>',
        '<g font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        '<text x="246" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">深度拒绝：新露出的草地反投撞上上一帧的角色衣服</text>',
        '<text x="714" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">YCoCg 邻域颜色盒矫正：独立钳制 Clamp vs 盒心截断 Clip</text>',

        # Left Panel: Frame t-1 vs Frame t disocclusion
        '<rect x="30" y="54" width="432" height="254" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
        # Frame t-1 box (x=54..222, y=84..256)
        '<rect x="54" y="84" width="168" height="172" rx="4" fill="#dce6ec" stroke="#9e9789"/>',
        '<rect x="54" y="176" width="168" height="80" fill="#7b8b6f" fill-opacity="0.45"/>',
        '<text x="138" y="76" text-anchor="middle" fill="#1c1c1c" font-size="12.5" font-weight="600">上一帧 (t − 1)</text>',
        # Character red coat at x=106..158 in frame t-1 (z = 2m)
        '<rect x="106" y="122" width="52" height="112" rx="6" fill="#c4513d" stroke="#8c2d1d" stroke-width="1.5"/>',
        '<circle cx="132" cy="198" r="5" fill="#fbf9f4" stroke="#1c1c1c" stroke-width="1.5"/>',
        '<text x="132" y="152" text-anchor="middle" fill="#fbf9f4" font-size="11" font-weight="600">衣服 z=2m</text>',

        # Frame t box (x=270..438, y=84..256) - character moved right to x=358..410!
        '<rect x="270" y="84" width="168" height="172" rx="4" fill="#dce6ec" stroke="#9e9789"/>',
        '<rect x="270" y="176" width="168" height="80" fill="#7b8b6f" fill-opacity="0.45"/>',
        '<text x="354" y="76" text-anchor="middle" fill="#1c1c1c" font-size="12.5" font-weight="600">当前帧 (t)</text>',
        '<rect x="362" y="122" width="52" height="112" rx="6" fill="#c4513d" stroke="#8c2d1d" stroke-width="1.5"/>',
        # Newly exposed grass pixel at (348, 198) -> z = 5m
        '<circle cx="322" cy="198" r="5.5" fill="#2c5b78" stroke="#fbf9f4" stroke-width="1.5"/>',
        '<text x="322" y="222" text-anchor="middle" fill="#2c5b78" font-size="11" font-weight="600">草地 z=5m</text>',

        # Reprojection arrow from (322, 198) back to (132, 198)
        '<path d="M 316 192 Q 228 148 140 192" fill="none" stroke="#9e4736" stroke-width="1.8" stroke-dasharray="4 3" marker-end="url(#tArrR)"/>',
        '<text x="246" y="286" text-anchor="middle" fill="#8c2d1d" font-size="11.5" font-weight="600">|预测 5 m − 历史 2 m| = 3 m &gt; 0.1 m → 整条拒绝，防红衣鬼影</text>',
        '<text x="246" y="334" text-anchor="middle" fill="#5b564d" font-size="12.5">比较前须将当前点变换到上一帧观察空间，排除相机自身前后移动</text>',

        # Right Panel: 2D Chroma/Luma AABB Clamp vs Clip
        '<rect x="498" y="54" width="432" height="254" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
        # Axes Y (horizontal) & Co/Cg (vertical)
        '<line x1="544" y1="268" x2="888" y2="268" stroke="#766f63" stroke-width="1.3"/>',
        '<line x1="544" y1="268" x2="544" y2="82" stroke="#766f63" stroke-width="1.3"/>',
        '<text x="886" y="286" text-anchor="end" fill="#5b564d" font-size="11">亮度 Y</text>',
        '<text x="536" y="92" text-anchor="end" fill="#5b564d" font-size="11">色度</text>',

        # 3x3 Neighborhood AABB box (x=586..734, y=144..242), center = (660, 193)
        '<rect x="586" y="144" width="148" height="98" fill="#2c5b78" fill-opacity="0.11" stroke="#2c5b78" stroke-width="2"/>',
        '<text x="660" y="258" text-anchor="middle" fill="#2c5b78" font-size="11.5" font-weight="600">当前 3×3 邻域颜色包围盒</text>',
        # Sample dots inside box
        '<circle cx="612" cy="176" r="3.2" fill="#7b8b6f"/><circle cx="644" cy="216" r="3.2" fill="#7b8b6f"/>',
        '<circle cx="688" cy="164" r="3.2" fill="#7b8b6f"/><circle cx="712" cy="208" r="3.2" fill="#7b8b6f"/>',
        '<circle cx="660" cy="193" r="4.5" fill="#1c1c1c"/>',
        '<text x="652" y="188" text-anchor="end" fill="#1c1c1c" font-size="11" font-weight="600">盒心 C</text>',

        # Stale History H outside at (856, 98)
        '<circle cx="856" cy="98" r="5.5" fill="#c4513d"/>',
        '<text x="856" y="84" text-anchor="middle" fill="#8c2d1d" font-size="11.5" font-weight="600">旧历史颜色 H</text>',

        # 1) Ray from H(856, 98) toward Center(660, 193): dx = -196, dy = +95
        # Hits right face x = 734 at t = (856-734)/196 = 0.6224 -> y = 98 + 0.6224*95 = 157.1 (inside [144, 242]!)
        '<line x1="856" y1="98" x2="660" y2="193" stroke="#2c5b78" stroke-width="1.6" stroke-dasharray="4 3"/>',
        '<circle cx="734" cy="157.1" r="5.5" fill="#2c5b78" stroke="#fbf9f4" stroke-width="1.4"/>',
        '<text x="746" y="164" fill="#2c5b78" font-size="11.5" font-weight="600">Clip 落点（保住色相方向）</text>',

        # 2) Independent per-axis Clamp of H(856, 98) onto [586..734] x [144..242] -> lands right on corner (734, 144)!
        '<polyline points="856,98 856,144 734,144" fill="none" stroke="#b9964d" stroke-width="1.8" stroke-dasharray="3 2" marker-end="url(#tArrR)"/>',
        '<circle cx="734" cy="144" r="5" fill="#b9964d" stroke="#1c1c1c" stroke-width="1.2"/>',
        '<text x="734" y="132" text-anchor="middle" fill="#8b6d2c" font-size="11.5" font-weight="600">Clamp 撞上盒角（色度偏移）</text>',

        '<text x="714" y="334" text-anchor="middle" fill="#5b564d" font-size="12.5">Clip 沿 H → C 等比缩放至首次穿盒处，避免各分量各自卡死在顶角</text>',
        '</g></svg>',
    ]
    return "\n".join(lines) + "\n"


def build_rendergraph_lifetime_svg() -> str:
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 340" width="960" height="340" role="img" aria-labelledby="fg4">',
        '<title id="fg4">Render Graph编译期无消费通道反向剔除与寿命闭区间物理显存别名复用</title>',
        '<rect width="960" height="340" fill="#fbf9f4"/>',
        '<g font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        '<text x="480" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">编译后执行序号上的逻辑资源寿命区间 [FirstUse, LastUse] 与物理显存堆复用</text>',

        '<rect x="32" y="54" width="896" height="242" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
    ]

    # Pass columns 0..4 along top (x = 220, 355, 490, 625, 760)
    passes = [
        (228, "Pass 0: 降采样"),
        (376, "Pass 1: 横向模糊"),
        (524, "Pass 2: 纵向模糊"),
        (672, "Pass 3: 暗角提取"),
        (820, "Pass 4: 最终合成"),
    ]
    for px, pname in passes:
        lines.append(f'<line x1="{px}" y1="82" x2="{px}" y2="236" stroke="#ded8ca" stroke-width="1.4" stroke-dasharray="4 3"/>')
        lines.append(f'<rect x="{px - 62}" y="68" width="124" height="26" rx="4" fill="#fbf9f4" stroke="#bfb8a8"/>')
        lines.append(f'<text x="{px}" y="85" text-anchor="middle" fill="#1c1c1c" font-size="11.5" font-weight="600">{pname}</text>')

    # Lifetimes:
    # Row 1 (y=118): Texture A `HalfColor` [Pass 0 .. Pass 1] -> Heap Block #0 (#2c5b78)
    # Row 2 (y=162): Texture B `BlurTemp`  [Pass 1 .. Pass 2] -> Heap Block #1 (#9e4736) -- overlaps Pass 1 with HalfColor!
    # Row 3 (y=206): Texture C `VignetteMask` [Pass 2 .. Pass 4]? Wait: [Pass 3 .. Pass 4] -> disjoint from HalfColor [0..1], reuses Heap Block #0 (#2c5b78)!
    rows = [
        ("逻辑纹理 HalfColor", 118, 228, 376, "#2c5b78", "物理内存块 #0  ·  区间 [0, 1]"),
        ("逻辑纹理 BlurTemp", 162, 376, 524, "#9e4736", "物理内存块 #1  ·  区间 [1, 2]（在 Pass 1 与 HalfColor 同时活跃，不可共享）"),
        ("逻辑纹理 Vignette", 206, 672, 820, "#2c5b78", "复用物理内存块 #0  ·  区间 [3, 4]（1 < 3 寿命不重叠，插入别名屏障后原地复用）"),
    ]
    for rname, ry, x0, x1, col, note in rows:
        lines.append(f'<text x="152" y="{ry + 16}" text-anchor="end" fill="#1c1c1c" font-size="12" font-weight="600">{rname}</text>')
        bw = x1 - x0 + 24
        lines.append(f'<rect x="{x0 - 12}" y="{ry}" width="{bw}" height="24" rx="4" fill="{col}" fill-opacity="0.86"/>')
        lines.append(f'<circle cx="{x0}" cy="{ry + 12}" r="3.5" fill="#fbf9f4"/>')
        lines.append(f'<circle cx="{x1}" cy="{ry + 12}" r="3.5" fill="#fbf9f4"/>')

    lines.append('<text x="404" y="135" fill="#2c5b78" font-size="11.5" font-weight="600">← 物理内存块 #0 [0, 1]</text>')
    lines.append('<text x="552" y="179" fill="#9e4736" font-size="11.5" font-weight="600">← 物理内存块 #1 [1, 2]（Pass 1 读写重叠）</text>')
    lines.append('<text x="646" y="223" text-anchor="end" fill="#2c5b78" font-size="11.5" font-weight="600">复用内存块 #0 [3, 4]（首用前完整覆写或清除） →</text>')

    lines.append('<text x="480" y="274" text-anchor="middle" fill="#49453e" font-size="12" font-weight="600">三张同规格临时纹理仅分配两份物理内存；若 Pass 4 停止读取 BlurTemp，Pass 0/1/2 在寿命统计前即被整链剔除</text>')
    lines.append('<text x="480" y="320" text-anchor="middle" fill="#5b564d" font-size="12.5">闭区间判据：仅当 last_use &lt; next.first_use（且跨队列已完成同步）时允许共享同一物理分配</text>')
    lines.append('</g></svg>')
    return "\n".join(lines) + "\n"


def build_netcode_prediction_svg() -> str:
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 356" width="960" height="356" role="img" aria-labelledby="fg5">',
        '<title id="fg5">客户端预测权威快照重放与显示层指数平滑纠偏对比</title>',
        '<defs>',
        '  <marker id="nArrB" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#2c5b78"/></marker>',
        '  <marker id="nArrR" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#9e4736"/></marker>',
        '</defs>',
        '<rect width="960" height="356" fill="#fbf9f4"/>',
        '<g font-family="Microsoft YaHei, PingFang SC, Noto Sans CJK SC, sans-serif">',
        '<text x="252" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">权威和解（Reconciliation）：回退至确认点并重放未确认输入</text>',
        '<text x="720" y="36" text-anchor="middle" fill="#1c1c1c" font-size="15.5" font-weight="600">误差消除：逻辑坐标瞬时归位 vs 表现层偏移平滑衰减</text>',

        # Left Panel: Client & Server timelines
        '<rect x="28" y="54" width="448" height="254" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
        '<line x1="68" y1="112" x2="442" y2="112" stroke="#2c5b78" stroke-width="2" marker-end="url(#nArrB)"/>',
        '<line x1="68" y1="214" x2="442" y2="214" stroke="#9e4736" stroke-width="2" marker-end="url(#nArrR)"/>',
        '<text x="68" y="96" fill="#2c5b78" font-size="12" font-weight="600">客户端本地预测时间轴</text>',
        '<text x="68" y="238" fill="#9e4736" font-size="12" font-weight="600">服务端权威模拟时间轴</text>',

        # Client inputs #16, #17, #18 sent diagonal down to server
        '<circle cx="104" cy="112" r="4.8" fill="#2c5b78"/><text x="104" y="130" text-anchor="middle" fill="#2c5b78" font-size="11">#16</text>',
        '<circle cx="176" cy="112" r="4.8" fill="#2c5b78"/><text x="176" y="130" text-anchor="middle" fill="#2c5b78" font-size="11">#17</text>',
        '<circle cx="248" cy="112" r="4.8" fill="#2c5b78"/><text x="248" y="130" text-anchor="middle" fill="#2c5b78" font-size="11">#18</text>',

        '<line x1="104" y1="116" x2="188" y2="210" stroke="#7d7669" stroke-width="1.2" stroke-dasharray="3 2" marker-end="url(#nArrR)"/>',
        # Server snapshot (ack=16, x=8m) sent diagonal up to client @ x=316!
        '<circle cx="192" cy="214" r="5.2" fill="#9e4736"/>',
        '<text x="192" y="256" text-anchor="middle" fill="#9e4736" font-size="11" font-weight="600">权威确认 ack=16 (8 m)</text>',
        '<line x1="196" y1="209" x2="312" y2="118" stroke="#9e4736" stroke-width="1.8" marker-end="url(#nArrR)"/>',

        # Reconciliation replay box at client x=316
        '<circle cx="316" cy="112" r="5.8" fill="#b9964d" stroke="#1c1c1c" stroke-width="1.3"/>',
        '<rect x="256" y="142" width="198" height="48" rx="4" fill="#fbf9f4" stroke="#2c5b78" stroke-width="1.3"/>',
        '<text x="355" y="160" text-anchor="middle" fill="#2c5b78" font-size="11" font-weight="600">收到 ack=16：逻辑状态回载 8 m</text>',
        '<text x="355" y="178" text-anchor="middle" fill="#1c1c1c" font-size="11">同帧按序重放未确认 #17 → #18</text>',
        '<text x="252" y="288" text-anchor="middle" fill="#5b564d" font-size="11.5">逐条重跑 Simulate 保住中途撞 10m 墙再退回 9m 的非线性碰撞</text>',
        '<text x="252" y="334" text-anchor="middle" fill="#5b564d" font-size="12.5">重放只改本地预测状态，绝不向网络重发新的射击事件</text>',

        # Right Panel: Step Correction vs Exponential Visual Offset Decay
        '<rect x="500" y="54" width="432" height="254" fill="#f4f0e6" stroke="#bfb8a8" stroke-width="1.2" rx="5"/>',
        '<line x1="544" y1="262" x2="896" y2="262" stroke="#766f63" stroke-width="1.3"/>',
        '<line x1="544" y1="262" x2="544" y2="86" stroke="#766f63" stroke-width="1.3"/>',
        '<text x="894" y="280" text-anchor="end" fill="#5b564d" font-size="11">渲染帧时间 t</text>',
        '<text x="536" y="96" text-anchor="end" fill="#5b564d" font-size="11">位置 X</text>',

        # Correction moment vertical dashed line at x = 668
        '<line x1="668" y1="86" x2="668" y2="262" stroke="#9e4736" stroke-width="1.3" stroke-dasharray="4 3"/>',
        '<text x="668" y="80" text-anchor="middle" fill="#9e4736" font-size="11" font-weight="600">快照纠偏时刻</text>',

        # Logical position step jump (Red dashed step down from y=176 to y=126 at x=668, then continues moving)
        '<polyline points="556,222 668,166 668,116 878,94" fill="none" stroke="#9e4736" stroke-width="2.2" stroke-dasharray="5 3"/>',
        '<text x="912" y="128" text-anchor="end" fill="#9e4736" font-size="11.5" font-weight="600">逻辑位置（立即跳正，保后续物理）</text>',

        # Smooth visual render curve: starts continuous at (668, 166) and exponentially converges to logical line!
        '<path d="M 556 222 L 668 166 C 708 136, 764 108, 878 94" fill="none" stroke="#2c5b78" stroke-width="3"/>',
        '<text x="912" y="182" text-anchor="end" fill="#2c5b78" font-size="11.5" font-weight="600">显示位置 = 逻辑位置 + 衰减偏移</text>',
        '<text x="912" y="200" text-anchor="end" fill="#5b564d" font-size="11">offset *= pow(0.5, dt / halfLife)</text>',

        '<text x="716" y="334" text-anchor="middle" fill="#5b564d" font-size="12.5">若超出大距离传送阈值则直接归零偏移，避免角色穿墙滑行</text>',
        '</g></svg>',
    ]
    return "\n".join(lines) + "\n"


def generate_flagship_svgs(out_dir: Path) -> dict[str, dict[str, str]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    specs = {
        "brdf-ggx-lobes": ("brdf-ggx-lobes.svg", build_brdf_ggx_svg()),
        "shadow-acne-pcss": ("shadow-acne-pcss.svg", build_shadow_pcss_svg()),
        "taa-neighborhood-clamp": ("taa-neighborhood-clamp.svg", build_taa_clamp_svg()),
        "rendergraph-lifetime-aliasing": ("rendergraph-lifetime-aliasing.svg", build_rendergraph_lifetime_svg()),
        "netcode-prediction-reconcile": ("netcode-prediction-reconcile.svg", build_netcode_prediction_svg()),
    }
    report: dict[str, dict[str, str]] = {}
    for asset_id, (fname, text) in specs.items():
        p = out_dir / fname
        raw = text.encode("utf-8")
        p.write_bytes(raw)
        report[asset_id] = {
            "local_path": f"illustrations/{fname}",
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write-svg", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(generate_flagship_svgs(args.write_svg), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
