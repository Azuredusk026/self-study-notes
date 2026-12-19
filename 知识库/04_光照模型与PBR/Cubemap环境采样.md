# Cubemap环境采样

*[[00_知识库说明/知识地图#反射与环境光|专题与自测 · 反射与环境光]]*

抬头看天空时，太阳在右边。把一颗镜面球放进场景，怎样判断球上的太阳是否出现在正确位置？

这背后是**立方体贴图**（Cubemap）最基本也最容易藏错的一环：环境被拍成六张按方向索引的二维图，运行时必须把同一个世界方向查成同一个纹素。一旦面朝向、手性或坐标空间对不上，球面上的倒影就会左右翻转、接缝处地平线断开，或者整颗球的高光跟着相机转动。

先把符号约定摊平。$\mathbf C$ 为探针位置，$\mathbf P$ 为着色点，$\mathbf R$ 为反射方向，$\mathbf V$ 由表面指向相机，$\mathbf N$ 为朝外的表面法线，$\mathbf Q$ 为反射射线与房间盒子的交点。面索引按 `+X/-X/+Y/-Y/+Z/-Z` 顺序编号，面内坐标 $u,v$ 归一化到 $[0,1]$；方向向量一律归一化到单位长度，环境图按**线性 HDR** 读取，颜色不参与 sRGB 解码。

想象从立方体中心沿一条射线向外看。射线穿过哪一面、落在哪个纹素，就读到那个方向的环境光。天空用相机视线，镜面用反射方向，玻璃还要算折射方向。三者只要查的是同一世界方向，就该看到同一处景物。这条原则会牵出四个具体问题：

1. **硬件怎么用一根方向向量选面、算面内 UV**：方向 `(2,0,-1)` 命中正 X 面，横坐标靠 `-z/abs(x)` 算出来是 0.5，这笔账必须能对上。
2. **镜子离开中心，倒影为什么会错位**：探针在原点而镜面在 $(0.5,0,0)$，用 `reflect` 得到的 R 直接查询就读错了纹素——盒投影把差值从 64 个纹素拉回正确位置。
3. **天空盒和折射要怎么查同一张图**：去掉平移的视矩阵、`clip.xyww` 把深度顶到远平面，折射则要处理 Snell 全反射时 `refract` 返回零向量。
4. **动态捕获怎么不撕裂、不自反射**：六面分帧写入同一张纹理，一辆车可能在两个面上出现两次。

## 六面方向与采样地址

### 主轴选面与面内坐标映射

Cubemap 使用从立方体中心指向目标方向的三维向量作为采样地址（区别于二维纹理的平面 UV），以此索引六个二维面。硬件根据绝对值最大的分量选择面，再计算面内坐标。例如方向 `(2,0,-1)` 命中正 X 面；按 OpenGL 面朝向，其面内横坐标来自 `-z/abs(x)=0.5`，映射到 $[0,1]$ 后为 0.75，纵坐标为 0.5。方向整体乘任意正数不改变查询位置，零向量则没有有效方向。

下面按 OpenGL 的面朝向手算一次。`face` 的编号依次对应 `+X/-X/+Y/-Y/+Z/-Z`，近零方向返回 `valid=false`。

*按 OpenGL 坐标系将 3D 方向映射为 Cubemap 面索引与 UV（GLSL 片段）*

```glsl
// @title: 方向向量 → Cubemap 面索引与 UV | 按 OpenGL 面朝向手算
struct CubeFaceAddr {
    int  face; // 0:+X, 1:-X, 2:+Y, 3:-Y, 4:+Z, 5:-Z
    vec2 uv;
    bool valid;
};
CubeFaceAddr DirectionToOpenGLFaceUV(vec3 dir) {
    vec3 a = abs(dir);
    float ma = max(a.x, max(a.y, a.z));
    if (ma <= 1e-8) return CubeFaceAddr(0, vec2(0.5), false);
    int face; vec2 st;
    if (a.x >= a.y && a.x >= a.z) {
        bool pos = dir.x >= 0.0;
        face = pos ? 0 : 1; st = vec2(pos ? -dir.z : dir.z, -dir.y);
    } else if (a.y >= a.z) {
        bool pos = dir.y >= 0.0;
        face = pos ? 2 : 3; st = vec2(dir.x, pos ? dir.z : -dir.z);
    } else {
        bool pos = dir.z >= 0.0;
        face = pos ? 4 : 5; st = vec2(pos ? dir.x : -dir.x, -dir.y);
    }
    return CubeFaceAddr(face, 0.5 * (st / ma + 1.0), true);
}
```

六面索引算对了，只解决了“从一个固定中心看出去”的情况。真实场景里的镜面通常不装在探针位置，方向还得先修正。

### 镜子移到墙边，窗框该落在哪个纹素

设房间各轴范围都是 $[-1,1]$ 米，探针在原点 C。镜面上一点 P 位于 $(0.5,0,0)$，反射方向 R 沿正 Z。沿 R 走到墙面会碰到窗框 Q。环境图从 C 拍摄，因此要沿 CQ 看过去，才能读到 Q 的颜色。这种用房间盒子估计反射落点的做法叫**盒投影**。

```text
俯视    正 Z 墙    ──────────────Q──────
                            ／  ↑
                         ／     │ R
                      C         P       → 正 X
```

[盒投影例程](../examples/revision/gi_models.py)的 `box_direction` 逐轴解 $P_i+tR_i=b_i$。若 $R_i>0$，就取该轴上界作为 $b_i$，负方向取下界。平行于墙时沿该轴永远走不到新的边界，直接略过。起点在盒内，所有候选距离中最小的一项就是第一次出盒的位置。

```python
# @title: 盒投影求反射方向与墙面交点 | 镜面离开探针时修正查询方向
from gi_models import box_direction

d = box_direction((0.5, 0, 0), (0, 0, 1),
                  (-1, -1, -1), (1, 1, 1), (0, 0, 0))
u = 0.5 * (1 + d[0] / abs(d[2]))
print(u)
```

在 `知识库/examples/revision` 目录运行，只有 Z 轴提供候选值 $t=1$。$Q-C=(0.5,0,1)$，归一化后分量比不变。上面的 GLSL 走正 Z 分支，U 从直接使用 R 时的 0.5 变为 0.75。宽 256 的面上，两处相差 64 个纹素。P 回到 C 时差值归零。P 移出盒外时函数返回 `None`，要换用其他探针。若窗前摆了一把椅子，射线可能先遇到椅背，盒投影仍会取墙上的点。

方向算准了，还有一层问题：六张面本身能否拼成一张连续的图。这属于接缝和过滤。

### 接缝成因与查询流程

沿一条棱缓慢转动视线，先只看最高分辨率。地平线在棱两侧接不上，通常有一面旋转或翻转了。地形连续却突然变亮，多半是六面用了不同的曝光或颜色处理。

如果只有边缘一条细线，检查双线性过滤能否读到相邻面。若接缝随 Mip 级别升高而加宽，检查离线降采样时有没有跨面取样。运行时开启无缝过滤，修不回已烘进低分辨率纹理的断层。

```mermaid
flowchart LR
    Sky["天空盒查询\n去平移 View 旋转 + clip.xyww"] --> Dir["世界空间 3D 方向向量\n(非零且与 Cubemap 同空间)"]
    Refl["镜面反射方向\nR = reflect(-V, N)"] --> Dir
    Refr["介质折射方向\nrefract(I, N, eta)"] --> TIR{"全反射判定\ndot(R_t, R_t) 大于 0 ?"}
    TIR -->|"是（有效透射）"| Dir
    TIR -->|"否（零向量回退）"| Refl
    Dir --> Face["主轴选面（绝对值最大分量）\n投影计算面内 [0, 1] UV"]
    Face --> Sample["跨面无缝过滤与 Mip 查询\n输出线性 HDR 环境辐亮度"]
```
*画天空、倒影和折射时，先求的方向各不相同。确定方向以后，都可以取绝对值最大的分量来选立方体面。*

查询流程清楚了，接下来按用途分三块落地：先画天空，再谈反射与折射，最后是动态捕获。

## 天空绘制

### 去平移视矩阵与远平面深度

绘制天空时，相机转动会改变视线，平移却不该让远处的云靠近。用 `mat3(view)` 保留旋转、去掉平移，再用 `projection` 投影立方体顶点。相机位于立方体内部，剔除时要保留内侧面。

按 OpenGL 常规深度绘制，先把深度清为 1，画完不透明物体，再用 `LEQUAL` 画天空并关闭深度写入。这样天空只填入仍在远平面的像素。

*输出远平面天空盒裁剪坐标并采样世界空间环境贴图（GLSL 片段）*

```glsl
// @title: 天空盒顶点与采样 | 去平移视矩阵 + clip.xyww 顶到远平面
vec4 SkyboxPosition(vec3 cubePosition)
{
    mat4 viewRotation = mat4(mat3(view));
    vec4 clip = projection * viewRotation
              * vec4(cubePosition, 1.0);
    return clip.xyww;
}

vec3 SampleSkybox(vec3 directionWS)
{
    return texture(environmentMap, normalize(directionWS)).rgb;
}
```

`clip.xyww` 让透视除法后的 Z 等于 1。反向 Z 管线的深度值和比较函数不同，需要使用引擎提供的 Skybox 深度约定。

天空查的是视线方向。镜面玻璃查的是反射方向，折射还要多算一步。

## 反射与折射

### 环境反射与 Snell 折射回退

环境反射使用反射方向查询 Cubemap：

$$
\mathbf R=reflect(-\mathbf V,\mathbf N)
$$

$\mathbf V$ 和 $\mathbf N$ 必须处于 Cubemap 期望的同一空间。直接采样清晰环境只适合理想镜面；粗糙材质需要按 BRDF 预过滤后的环境 Mip。

`incidentWS` 沿视线指向界面，`normalWS` 指回入射介质。两者都在世界空间，`eta` 取入射侧与透射侧折射率之比。

*计算介质折射方向并在全反射时回退至镜面反射（GLSL 片段）*

```glsl
// @title: Snell 折射与全反射回退 | refract 返回零向量时改用反射
vec3 incidentWS = normalize(positionWS - cameraPositionWS);
float eta = etaIncident / etaTransmitted;
vec3 interfaceNormal = normalize(normalWS); // 指向入射介质一侧
vec3 refractedWS = refract(incidentWS, interfaceNormal, eta);
vec3 sampleDirection = dot(refractedWS, refractedWS) > 0.0
    ? refractedWS : reflect(incidentWS, interfaceNormal);
vec3 environment = texture(environmentMap, sampleDirection).rgb;
```

输入法线应朝入射介质一侧。光从空气进入玻璃与从玻璃离开时，需要交换两个折射率并相应翻转法线。依据 Snell 定律，根号内的 $k=1-\eta^2[1-(N\cdot I)^2]$ 小于零时无实数透射方向；当发生全反射时，`refract` 返回零向量，Shader 应改用反射方向。这个环境采样仅近似无限远背景，未建模物体厚度、吸收、局部遮挡和折射后的场景深度。

静态环境图只够做对照。想让车漆映出旁边那辆车，探针本身也要动态更新。

## 动态捕获与发布

### 双缓冲发布与自反射排除

探针从同一位置朝六个方向绘制场景。可以提交六个视图，也可以用分层渲染一次写入多个面。给车身捕获环境时，若探针放在车内，先排除会挡住视线的车壳。

每帧只画一个面可以摊开成本，但一辆经过的车可能在两个面上各出现一次。用第二张 Cubemap 接收新画面，等六面和预过滤完成再整体切换，能避免读到更新了一半的纹理。六面仍然来自不同时间，快速运动的场景需要缩短捕获间隔或固定捕获时的场景状态。

| 采样场景 / 常见缺陷 | 方向与管线状态约定 | 典型根因 | 排查与修复重点 |
| :--- | :--- | :--- | :--- |
| 天空盒深度或裁剪异常 | 去掉 `View` 平移，`clip.xyww` + 深度 `LEQUAL` 禁写入 | 反向 Z 深度比较写反或剔除掉立方体内侧面 | 按管线 Z 约定匹配远平面值，保留内侧面绘制 |
| 六面接缝与高 Mip 割裂 | 统一手性、面朝向、纹理原点与曝光标定 | 边缘 Texel 缺少跨面无缝过滤或逐面独立降采样 | 开启 Seamless Cubemap 并使用跨面 Mip 预过滤 |
| 反射或天空方向错位 | `V`、`N` 与环境图对齐同一坐标空间 | 坐标手性相反、面旋转错序或空间混用 | 六面放置正负轴方向标签，用已知向量逐面核对 |
| 折射全黑或方向穿帮 | 法线指向入射介质侧，离开介质时交换 $\eta$ 并翻法线 | 全反射时 `refract` 返回零向量直接拿去采样 | 检验 `dot(refractedWS, refractedWS) > 0` 后回退反射 |
| 动态捕获撕裂或自反射 | 前后台双缓冲完成六面与预过滤后整体发布 | 分帧更新读写同一纹理，或录进宿主近处外壳 | 全部六面及 Mip 完成后整体切换，捕获时排除宿主外壳 |

## 验证方法

在六面中心标出正负轴，在每条棱两侧画一条连续斜线。先查轴向，再沿斜线扫过面边界。保持相机朝向平移，远处天空应当静止。若镜面球转动时所有标记都跟着相机走，检查是否把观察空间中的反射向量传给了世界空间环境图。

[编译示例](../examples/revision/compile_lighting.py) 补齐了天空和折射代码的 GLSL 入口及资源声明。面顺序和过滤效果取决于引擎实际上传的纹理。

**试一试**　立方体房间各轴范围都是 $[-1,1]$ 米，探针在原点，镜面点 $P=(0.5,0,0)$、反射方向 $\mathbf R$ 沿正 Z。直接拿 $\mathbf R$ 去采样，窗框会偏到哪里？

> [!question]- 展开看推理
> 直接采样时方向沿 +Z 轴正中，落到正 Z 面上 U=0.5 的位置。但探针在原点、镜面在 $(0.5,0,0)$，反射射线打到正 Z 墙时的交点是 $Q=(0.5,0,1)$，环境图应当沿 $Q-C=(0.5,0,1)$ 去查。
>
> 盒投影逐轴解 $P_i+tR_i=b_i$：只有 Z 轴给出候选值 $t=1$，于是 $Q-C=(0.5,0,1)$。归一化后分量比为 $0.5:1$，走正 Z 分支算出 U 从 0.5 变成 0.75；在宽 256 的面上两者相差 64 个纹素。当 $P$ 回到探针位置时这个差值归零；当 $P$ 移出盒子时函数返回 `None`，此时该换用其他探针——盒投影本质上是用房间盒子估计反射落点。

## 相关主题

**接着读**　[[04_光照模型与PBR/IBL|基于图像的光照]]　·　[[00_知识库说明/知识地图#反射与环境光|回到专题自测]]

- [[04_光照模型与PBR/IBL|IBL]]
- [[01_数学与采样/空间变换|空间变换]]
- [[04_光照模型与PBR/法线贴图|法线贴图]]

## 参考资料

- [Khronos GLSL：refract](https://raw.githubusercontent.com/KhronosGroup/OpenGL-Refpages/main/gl4/refract.xml)，输入归一化、折射率比与全反射零向量。
- [Filament：Cubemaps coordinates system](https://google.github.io/filament/main/filament.html#imagingpipeline/coordinatessystems/cubemapscoordinatessystem)，说明环境方向与工具预处理必须共同定义；Filament 的镜像存储属于该工具链约定。
- [LearnOpenGL 作者示例：Cubemaps skybox](https://github.com/JoeyDeVries/LearnOpenGL/tree/master/src/4.advanced_opengl/6.1.cubemaps_skybox)，用于检查天空顶点深度和绘制状态。
- 知乎专栏，《[浅谈 IBL (Image-based Lighting)](https://zhuanlan.zhihu.com/p/659128090)》（从环境立方体贴图到微表面环境光照的衔接脉络）。
