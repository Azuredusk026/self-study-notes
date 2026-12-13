# Stream Output

将预处理顶点流回灌下轮绘制或模拟时，数据截断或错位常源于步长与图元展开容量不匹配。先对齐输出声明字节步长、条带展开数量与资源状态转换，再交由 Stream Output 缓存。

## 流输出声明

### 跨 API 接口与布局声明

几何阶段的输出默认继续进入光栅化。若需要捕获处理后的顶点流（供后续绘制、粒子状态更新或调试），除在 Compute 中写缓冲或由 CPU 处理外，Stream Output 提供图形前端结果的直接捕获。

流输出（Direct3D 称 Stream Output，OpenGL 称 Transform Feedback）提供直接路径：声明要捕获的输出语义与写入布局，顶点处理结果按序写入缓冲区。在 D3D11 中，启用 Geometry Shader 时捕获其输出；省略 Geometry Shader 时可捕获 Vertex Shader 的输出。无论阶段是否生成新图元，流输出都会按声明原样记录流经该阶段的顶点数据。

Direct3D 用声明表描述捕获项（以流 0 上的齐次位置、法线与 UV 语义为输入，按 4+3+2 个 32 位浮点数紧密写入输出槽 0）：

```cpp
// @title: 声明位置、法线与 UV 交错流输出条目 (36 字节步长) | D3D11 接口声明
D3D11_SO_DECLARATION_ENTRY decl[] = {
    { 0, "SV_POSITION", 0, 0, 4, 0 },   // 流编号, 语义名, 索引, 起始分量, 分量数, 输出槽
    { 0, "NORMAL",      0, 0, 3, 0 },
    { 0, "TEXCOORD",    0, 0, 2, 0 },
};
```

本例捕获 4+3+2 个 32 位分量，每条记录为 36 字节。创建 Geometry Shader 的流输出声明时，输出槽 0 的 stride 应为 36；复用为顶点输入时，位置、法线和 UV 的偏移依次为 0、16、28 字节。声明描述的是选中字段的紧凑输出布局，stride 须严格按声明字段总字节数计算，避开带额外对齐填充的 CPU 结构体大小。

OpenGL 用 `glTransformFeedbackVaryings` 在链接程序前指定变量名列表，配合 `GL_INTERLEAVED_ATTRIBS`（交错写入同一缓冲）或 `GL_SEPARATE_ATTRIBS`（分缓冲写入）。支持 OpenGL 4.4 或 `ARB_enhanced_layouts` 扩展时，GLSL 还可用 `xfb_buffer`、`xfb_offset`、`xfb_stride` 布局限定符描述写入布局；接入时先核对版本与扩展。

以下 GLSL 4.4 机制片段以对象空间顶点位置、法线和纹理坐标为输入，通过显式 `xfb_*` 限定符按 36 字节步长交错写出齐次裁剪坐标、世界法线与 UV：

```glsl
// @title: 使用 xfb 布局限定符交错输出 36 字节顶点数据 | GLSL 4.4 机制片段
#version 440 core

layout(location = 0) in vec3 inPos;
layout(location = 1) in vec3 inNormal;
layout(location = 2) in vec2 inUv;

uniform mat4 uModelViewProj;
uniform mat3 uNormalMat;

// xfb_stride = 36 字节，与 D3D11 声明的 4+3+2 个 float 紧凑布局一致
layout(xfb_buffer = 0, xfb_stride = 36, xfb_offset = 0)  out vec4 outClipPos;
layout(xfb_buffer = 0, xfb_stride = 36, xfb_offset = 16) out vec3 outWorldNormal;
layout(xfb_buffer = 0, xfb_stride = 36, xfb_offset = 28) out vec2 outUv;

void main() {
    outClipPos     = uModelViewProj * vec4(inPos, 1.0);
    outWorldNormal = normalize(uNormalMat * inNormal);
    outUv          = inUv;
    gl_Position    = outClipPos;
}
```

### 输出数量与顺序

以 4 个顶点的三角形带为例，D3D11 流输出把条带展开为列表并只写完整图元：4 顶点展开为 2 个独立三角形，捕获结果为 6 条顶点记录；按前文 36 字节步长计算需分配至少 216 字节缓冲。把输入顶点数直接当作输出计数，会低估容量。

可变数量输出同时带来容量和调度问题。原子追加可以分配唯一位置，但并行执行下的完成顺序与输入图元顺序相互独立；需要稳定顺序的计算方案可先记录每项数量，再做前缀和分配连续区间。这个算法比较说明了顺序要求带来的额外工作，实际流输出硬件采用何种缓冲和调度方式仍需对应架构资料或计数器支持。

捕获结果只用于下次绘制时，D3D11的`DrawAuto`可消费记录的输出数量，避免CPU回读计数。输出缓冲按`D3D11_BIND_STREAM_OUTPUT`创建，作为顶点输入时还需相应绑定标志。取消输出绑定后再把它用作输入；D3D12的显式资源状态转换属于另一套接口契约。

下面的流程图梳理了三角形带展开写入、容量充足与截断分叉以及解除绑定后通过 `DrawAuto` 回流绘制的完整数据链路。

```mermaid
flowchart LR
    IA["Input Assembler\n(如 4 顶点 Triangle Strip)"] --> VS["Vertex / Geometry Shader\n(发射声明字段)"]
    VS -->|"条带展开为完整图元列表\n(4 顶点 → 6 条记录)"| SO["Stream Output 阶段\n(按 stride=36B 紧凑写入)"]
    SO --> Cap{"缓冲容量是否充足"}
    Cap -->|"充足 (≥ 216B)"| Buf["SO 与顶点输入双用途缓冲\n(同步记录有效顶点数)"]
    Cap -->|"不足 (如 144B)"| Trunc["截断写入部分记录\n(须由统计查询检出并处理)"]
    Buf -->|"解除 SO 绑定 / 显式状态转换"| NextIA["下一轮 Vertex Input\n(stride=36B, 偏移 0/16/28)"]
    NextIA -->|"DrawAuto 消费记录计数"| Draw["后续绘制或模拟阶段"]
```
*Fig. 01 · 流程图：三角形带经 Stream Output 展开写入、容量截断校验及解除绑定后回流 Vertex Input 的全链路。*

## 输出契约

### 缓冲步长与绑定状态转换

下面是Direct3D风格的机制伪代码，具体字段按目标API建立。目标缓冲有固定stride与容量，资源必须支持输出及后续输入用途：

```text
// @title: 流输出捕获与回流绘制的通用绑定及状态转换流程 | 机制伪代码
declaration = [(stream=0, semantic=POSITION, components=3)]
stride = 12
bindStreamOutput(buffer, offset=0)
draw(inputGeometry)
unbindStreamOutput()
transitionForNextConsumer(buffer)
bindVertexInput(buffer, stride)
drawCapturedGeometry()
```

计数与容量必须配套，发生输出溢出时须将其视为截断数据并做异常处理。Direct3D 的 Stream Output 与 OpenGL Transform Feedback 各自采用独立的绑定及计数接口，接入时按目标 API 版本核对对应对象与接口约定。

### 容量截断检测与 DrawAuto 回流

对两个三角形的带输入，先按前述声明分配至少 216 字节输出缓冲，并将其绑定到 SO 槽 0。绘制后取消 SO 目标绑定，再以 36 字节 stride 绑定顶点输入；顶点布局三个字段偏移为 0、16、28。`DrawAuto` 直接读取流输出记录的实际顶点计数，由 GPU 自动确定绘制规模，避免将原输入的 4 个顶点数误用作输出计数。

若只有 144 字节容量，缓冲空间只够存放四条记录，而条带展开需要六条。此时缓冲中仅留有部分截断记录，运行时应结合 SO 统计查询和容量策略决定扩容重试或拒绝该次结果。在显式 API 路径中需要单独建立资源状态依赖，本段展示的 D3D11 取消绑定仅适用于 D3D11 运行时模型，跨后端时需替换为目标 API 对应的显式状态转换。

以下 C++（D3D11）函数以兼具 `D3D11_BIND_STREAM_OUTPUT | D3D11_BIND_VERTEX_BUFFER` 标志的缓冲区、统计查询对象与输入顶点数为输入，执行几何捕获并在解除 SO 绑定后通过 `SO_STATISTICS` 返回容量是否未发生截断：

```cpp
// @title: 执行 D3D11 流输出捕获并校验容量溢出状态 | C++ 最小参考实现
bool CaptureStreamOutput(ID3D11DeviceContext* ctx, ID3D11Buffer* soVertexBuf,
                         ID3D11Query* soStatsQuery, UINT inputVertexCount) {
    UINT zeroOffset = 0;
    ID3D11Buffer* nullBuf = nullptr;

    // 1. 绑定流输出目标并开启统计查询，关闭像素着色器仅执行几何捕获
    ctx->Begin(soStatsQuery);
    ctx->SOSetTargets(1, &soVertexBuf, &zeroOffset);
    ctx->PSSetShader(nullptr, nullptr, 0);
    ctx->Draw(inputVertexCount, 0);
    ctx->SOSetTargets(1, &nullBuf, &zeroOffset); // 解除 SO 绑定后再转为输入
    ctx->End(soStatsQuery);

    // 2. 校验溢出状态（生产帧可延迟数帧读取或使用缓冲池以避免管线停顿）
    D3D11_QUERY_DATA_SO_STATISTICS stats{};
    while (ctx->GetData(soStatsQuery, &stats, sizeof(stats), 0) == S_FALSE) {}
    return stats.PrimitivesStorageNeeded <= stats.NumPrimitivesWritten;
}
```

将捕获与溢出校验从回流绘制拆出，是因为只有确认 `PrimitivesStorageNeeded <= NumPrimitivesWritten` 且 `SOSetTargets` 已解绑后，缓冲区才能安全切换至顶点输入阶段。以下 C++（D3D11）函数在捕获校验通过后，以 36 字节步长重绑缓冲区并调用 `DrawAuto` 消费 GPU 记录的顶点数：

```cpp
// @title: 解除 SO 绑定后以 36 字节步长执行 DrawAuto 回流绘制 | C++ 最小参考实现
bool ReplayStreamOutputDrawAuto(ID3D11DeviceContext* ctx, ID3D11Buffer* soVertexBuf,
                                ID3D11Query* soStatsQuery, UINT inputVertexCount) {
    if (!CaptureStreamOutput(ctx, soVertexBuf, soStatsQuery, inputVertexCount)) {
        return false; // 发生容量截断，由调用方触发扩容重试或丢弃结果
    }
    UINT stride = 36;
    UINT zeroOffset = 0;
    ctx->IASetVertexBuffers(0, 1, &soVertexBuf, &stride, &zeroOffset);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->DrawAuto();
    return true;
}
```

| 契约维度 | Direct3D 11 Stream Output | OpenGL Transform Feedback | 工程核对要点 |
|---|---|---|---|
| 输出声明方式 | `D3D11_SO_DECLARATION_ENTRY` 指定流、语义与分量 | 链接前 `glTransformFeedbackVaryings`，或 4.4 / `ARB_enhanced_layouts` 的 `xfb_*` 限定符 | Stride 按声明字段紧凑字节数求和，与消费端偏移一致 |
| 缓冲组织模式 | 按输出槽位写入目标缓冲，支持多流分槽输出 | `GL_INTERLEAVED_ATTRIBS`（单缓冲交错）或 `GL_SEPARATE_ATTRIBS`（分缓冲） | 核对目标槽索引、偏移与消费端输入步长 |
| 图元展开语义 | 条带自动展开为独立完整图元列表，顶点数放大 | 按捕获模式写入完整图元，配合 TF 对象记录写入量 | 按展开后最大完整图元顶点数分配缓冲容量 |
| 回流与免回读绘制 | 解除 SO 绑定后作顶点缓冲，用 `DrawAuto` 消费 GPU 计数 | 绑定缓冲作 VBO，用 `glDrawTransformFeedback` 系列接口绘制 | 显式 API（如 D3D12）须插入显式资源状态转换屏障 |
| 容量溢出处理 | 超容后停止写入剩余图元，通过 SO 统计查询判定 | 超容产生截断，通过写入图元数查询核对实际写入量 | 溢出结果按截断异常处理，触发扩容重试或拒绝 |

## 验证方法

用三个已知位置捕获结果并检查stride、元素数与顺序。把缓冲作为下一次顶点输入，对比直接绘制；读回只在GPU复制完成后进行。测试输出容量不足和多流绑定。

实现状态：D3D11声明和输出流程是宿主片段，36字节stride及条带六记录可按字段数复算。未创建D3D设备或执行捕获；运行验收需检查SO统计、容量不足行为和读回记录。

## 相关主题

- [[02_GPU与光栅化管线/Geometry Shader]]
- [[13_渲染架构/GPU资源生命周期]]

## 参考资料

- [Khronos ARB_enhanced_layouts](https://github.com/KhronosGroup/OpenGL-Registry/blob/main/extensions/ARB/ARB_enhanced_layouts.txt)：2026-10-22核读Overview第5项及Transform Feedback布局条款；显式xfb限定符的能力范围与字节偏移定义。
- [Microsoft Stream-Output Stage](https://learn.microsoft.com/en-us/windows/win32/direct3d11/d3d10-graphics-programming-guide-output-stream-stage)：2026-10-22核读条带转列表、完整图元写入、DrawAuto与绑定要求。
- [D3D11_SO_DECLARATION_ENTRY](https://learn.microsoft.com/en-us/windows/win32/api/d3d11/ns-d3d11-d3d11_so_declaration_entry)：声明字段顺序，既有2026-10-07核读记录。
