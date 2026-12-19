# Stream Output

*[[00_知识库说明/知识地图#着色器与绘制状态|着色器与绘制状态专题]]　·　入门读 [[03_Shader编程/Shader接口与数据流|着色器接口与数据流]]*

一群火花每帧都要更新位置和速度。GPU 算完这一帧后，下一帧还要把结果当作顶点输入。能否让处理过的顶点直接留在 GPU 上，省掉读回 CPU 再上传的过程？每次回读都要等 GPU 把前面排队的活干完，一张粒子表来回搬两趟，帧时间就被撕成几段。

Direct3D 的 **Stream Output** 和 OpenGL 的 **Transform Feedback** 都能把光栅化前的顶点属性写入缓冲。更新粒子时可以准备两块缓冲，这一帧读 A 写 B，下一帧交换用途。能否顺利接着读，取决于每条记录的布局和实际写入数量——这两处任何一处算错，都会表现为"粒子越跑越少"或者"读出来的是上一帧的残渣"。

规定几条贯穿全文的计量规则：一条**记录**指一个顶点在输出缓冲里占据的连续字节，步长 `stride` 严格等于声明字段的分量数乘 4（都是 32 位分量），不含任何对齐填充；缓冲容量按字节计，写入位置从绑定偏移开始累加；"图元数"指写入的完整图元数量，由统计查询给出，而非输入顶点数。

顺着"写进去—确认写全了—读回来"三步，全文依次拆解这四个坑：

1. **stride 到底填 36 还是 48**：声明只捕获 4+3+2 个 32 位分量，CPU 结构体的 `sizeof` 里那点对齐填充会让下一条记录整体错位。
2. **4 个顶点怎么会写出 6 条记录**：条带在流输出阶段被展开成独立完整图元，按输入顶点数算容量必然不够。
3. **只分配 144 字节时到底写进去几条**：第二个三角形放不下时，D3D11 是写一半还是整个丢掉，答案决定了溢出查询怎么读。
4. **两个输出槽各自留多大**：槽 0 够、槽 1 不够时，同一条流的所有槽在同一个完整图元处停下，需要换算回字节才知道该补哪个槽。

## 流输出声明

先用网格说明布局。假设要保存齐次位置、法线和 UV，Direct3D 通过语义名指定各字段，把它们写进同一个输出槽。

```cpp
// @title: D3D11 流输出声明 | 4+3+2 个 32 位分量 = 36 字节紧凑布局
D3D11_SO_DECLARATION_ENTRY decl[] = {
    { 0, "SV_POSITION", 0, 0, 4, 0 },   // 流编号, 语义名, 索引, 起始分量, 分量数, 输出槽
    { 0, "NORMAL",      0, 0, 3, 0 },
    { 0, "TEXCOORD",    0, 0, 2, 0 },
};
```

本例捕获 4+3+2 个 32 位分量，每条记录为 36 字节。创建 Geometry Shader 的流输出声明时，输出槽 0 的 stride 应为 36；复用为顶点输入时，位置、法线和 UV 的偏移依次为 0、16、28 字节。声明描述的是选中字段的紧凑输出布局，stride 须严格按声明字段总字节数计算，避开带额外对齐填充的 CPU 结构体大小。

OpenGL 用 `glTransformFeedbackVaryings` 在链接程序前指定变量名列表，配合 `GL_INTERLEAVED_ATTRIBS`（交错写入同一缓冲）或 `GL_SEPARATE_ATTRIBS`（分缓冲写入）。支持 OpenGL 4.4 或 `ARB_enhanced_layouts` 扩展时，GLSL 还可用 `xfb_buffer`、`xfb_offset`、`xfb_stride` 布局限定符描述写入布局；接入时先核对版本与扩展。

GLSL 4.4 也可以直接在着色器里标出各变量的字节偏移和 36 字节步长。

```glsl
// @title: GLSL xfb 布局限定符 | xfb_stride=36 与 D3D 声明一致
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

先让一个三角形原样通过，不扩展图元。按上面的声明，它在缓冲中留下三条记录，共 108 字节。第二个顶点的 UV 从第 $36+28=64$ 字节开始。把视口从 8 × 8 换成 800 × 800，覆盖的样本会大增，输出记录数仍然是三。由此可以判断流输出发生在 [[02_GPU与光栅化管线/光栅化与属性插值|光栅化]] 之前。

接着让每个输入点代表一颗火花。只保存下一帧要接着更新的位置和速度，就能把同一套方法用在粒子上。若先把火花展开成面向相机的四边形再捕获，缓冲中会留下展开后的顶点，下一帧再按一条记录一颗火花来读，数量就会出错。

### 输出数量与顺序

以 4 个顶点的三角形带为例，D3D11 流输出把条带展开为列表并只写**完整图元**：4 顶点展开为 2 个独立三角形，捕获结果为 6 条顶点记录；按前文 36 字节步长计算需分配至少 216 字节缓冲。把输入顶点数直接当作输出计数，会低估容量。

如果只分配 144 字节，虽然能装下四条记录，第二个三角形却放不下。D3D11 只写完整图元，因此这里只有第一个三角形的三条记录可用。

```mermaid
flowchart LR
    IA["Input Assembler<br/>(如 4 顶点 Triangle Strip)"] --> VS["Vertex / Geometry Shader<br/>(发射声明字段)"]
    VS -->|"条带展开为完整图元列表<br/>(4 顶点 → 6 条记录)"| SO["Stream Output 阶段<br/>(按 stride=36B 紧凑写入)"]
    SO --> Cap{"缓冲容量是否充足"}
    Cap -->|"充足 (≥ 216B)"| Buf["SO 与顶点输入双用途缓冲<br/>(同步记录有效顶点数)"]
    Cap -->|"不足 (如 144B)"| Trunc["截断写入部分记录<br/>(须由统计查询检出并处理)"]
    Buf -->|"解除 SO 绑定 / 显式状态转换"| NextIA["下一轮 Vertex Input<br/>(stride=36B, 偏移 0/16/28)"]
    NextIA -->|"DrawAuto 读取记录的顶点数"| Draw["后续绘制或模拟阶段"]
```

## 从写入目标切换到顶点输入

在 D3D11 中，缓冲创建时同时指定 `D3D11_BIND_STREAM_OUTPUT` 和 `D3D11_BIND_VERTEX_BUFFER`。写完后先解除输出绑定，再用匹配的布局读取。

```text
# @title: 写入到回用的状态切换序列 | 先解 SO 绑定再当顶点缓冲
declaration = [(stream=0, semantic=POSITION, components=3)]
stride = 12
bindStreamOutput(buffer, offset=0)
draw(inputGeometry)
unbindStreamOutput()
transitionForNextConsumer(buffer)
bindVertexInput(buffer, stride)
drawCapturedGeometry()
```

### 如何知道缓冲够不够大

统计查询返回所需图元数和写入图元数。下面用同步等待展示如何比较这两个数。实际连续绘制时，可以给查询留出几帧时间，避免 CPU 一直等 GPU。捕获用的几何着色器可在创建时指定 `D3D11_SO_NO_RASTERIZED_STREAM`，单独关闭像素着色器仍可能发生深度写入。

```cpp
// @title: 捕获并校验溢出 | PrimitivesStorageNeeded <= NumPrimitivesWritten
bool CaptureStreamOutput(ID3D11DeviceContext* ctx, ID3D11Buffer* soVertexBuf,
                         ID3D11Query* soStatsQuery, UINT inputVertexCount) {
    UINT zeroOffset = 0;
    ID3D11Buffer* nullBuf = nullptr;

    // 1. 绑定流输出目标并开启统计查询，关闭像素着色器
    ctx->Begin(soStatsQuery);
    ctx->SOSetTargets(1, &soVertexBuf, &zeroOffset);
    ctx->PSSetShader(nullptr, nullptr, 0);
    ctx->Draw(inputVertexCount, 0);
    ctx->SOSetTargets(1, &nullBuf, &zeroOffset); // 解除 SO 绑定后再转为输入
    ctx->End(soStatsQuery);

    // 2. 校验溢出状态（生产帧可延迟数帧读取或使用缓冲池以避免管线停顿）
    D3D11_QUERY_DATA_SO_STATISTICS stats{};
    HRESULT hr;
    do { hr = ctx->GetData(soStatsQuery, &stats, sizeof(stats), 0); } while (hr == S_FALSE);
    if (FAILED(hr)) return false;
    return stats.PrimitivesStorageNeeded <= stats.NumPrimitivesWritten;
}
```

把位置和法线、UV 分开存。对同一条输出流，槽 0 每个顶点写 16 字节位置，槽 1 写 20 字节法线和 UV。两槽分别留 96 和 100 字节，都从偏移 0 开始写。让上面的四顶点条带经过一次，展开后需要两组三角形，每组在两个槽里各占 48 和 60 字节。

槽 0 放得下两组，槽 1 只够一组。D3D11 让同一条流的各槽在同一个完整图元处停下，查询返回 `NumPrimitivesWritten = 1` 和 `PrimitivesStorageNeeded = 2`。上面函数末行的比较能发现溢出。要定位哪个槽短了，再把需求数分别乘以 48 和 60，得到 96 和 120 字节。只给第二个槽补 20 字节就能把两个三角形都写全。

### 用 DrawAuto 画出记录的顶点

流输出已在 GPU 上记录顶点数。调用 `DrawAuto` 时只需把输出缓冲放到顶点槽 0，并按三角形列表解释。开始重绘前还要恢复绘制所用的输入布局和着色器。

```cpp
// @title: 校验通过后 DrawAuto 重放 | 由 GPU 侧记录数决定顶点数
bool ReplayStreamOutputDrawAuto(ID3D11DeviceContext* ctx, ID3D11Buffer* soVertexBuf,
                                ID3D11Query* soStatsQuery, UINT inputVertexCount) {
    if (!CaptureStreamOutput(ctx, soVertexBuf, soStatsQuery, inputVertexCount)) {
        return false; // 发生容量截断，由调用方触发扩容重试或丢弃结果
    }
    UINT stride = 36;
    UINT zeroOffset = 0;
    ctx->IASetVertexBuffers(0, 1, &soVertexBuf, &stride, &zeroOffset);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    BindReplayPipeline(ctx); // 由应用设置输入布局、顶点与像素着色器，解除捕获用 GS
    ctx->DrawAuto();
    return true;
}
```

| 设置 | Direct3D 11 Stream Output | OpenGL Transform Feedback | 注意事项 |
|---|---|---|---|
| 输出声明方式 | `D3D11_SO_DECLARATION_ENTRY` 指定流、语义与分量 | 链接前 `glTransformFeedbackVaryings`，或 4.4 / `ARB_enhanced_layouts` 的 `xfb_*` 限定符 | Stride 按声明字段紧凑字节数求和，与读取时的偏移一致 |
| 缓冲组织模式 | 按输出槽位写入目标缓冲，支持多流分槽输出 | `GL_INTERLEAVED_ATTRIBS`（单缓冲交错）或 `GL_SEPARATE_ATTRIBS`（分缓冲） | 核对目标槽索引、偏移与顶点输入步长 |
| 图元展开语义 | 条带自动展开为独立完整图元列表，顶点数放大 | 按捕获模式写入完整图元，配合 TF 对象记录写入量 | 按展开后最大完整图元顶点数分配缓冲容量 |
| 直接使用捕获结果绘制 | 解除 SO 绑定后作顶点缓冲，用 `DrawAuto` 读取 GPU 计数 | 绑定缓冲作 VBO，用 `glDrawTransformFeedback` 系列接口绘制 | 显式 API（如 D3D12）须插入显式资源状态转换屏障 |
| 容量溢出处理 | 超容后停止写入剩余图元，通过 SO 统计查询判定 | 超容产生截断，通过写入图元数查询核对实际写入量 | 溢出结果按截断异常处理，触发扩容重试或拒绝 |

如果改用计算着色器实现可变长度输出，原子追加能分到独立位置，却不保证输入顺序。需要稳定顺序时，可以先计算每项的输出数量，再通过前缀和求写入起点。

## 相关主题

**试一试**　这一帧更新后的火花数据要作为下一帧的顶点输入，为什么常用两个缓冲交替？

> [!question]- 展开看推理
> 读旧位置和写新位置可以分离。写完后解除输出绑定，下一轮交换输入与输出，避免同一资源同时承担冲突用途。

[[00_知识库说明/知识地图#着色器与绘制状态|返回专题，选择其他读法]]

- [[02_GPU与光栅化管线/Geometry Shader|Geometry Shader]]
- [[13_渲染架构/GPU资源生命周期|GPU 资源的生命周期]]

## 参考资料

- [Khronos ARB_enhanced_layouts](https://github.com/KhronosGroup/OpenGL-Registry/blob/main/extensions/ARB/ARB_enhanced_layouts.txt)
- [Microsoft Stream-Output Stage](https://learn.microsoft.com/en-us/windows/win32/direct3d11/d3d10-graphics-programming-guide-output-stream-stage)
- [D3D11_SO_DECLARATION_ENTRY](https://learn.microsoft.com/en-us/windows/win32/api/d3d11/ns-d3d11-d3d11_so_declaration_entry)
- [Fabian Giesen: A trip through the Graphics Pipeline](https://fgiesen.wordpress.com/2011/07/09/a-trip-through-the-graphics-pipeline-2011-index/) 说明流输出在顶点管线中的位置及其与光栅化阶段的先后关系。
- [深入探索GPU图形架构笔记](https://zhuanlan.zhihu.com/p/545569145) 从硬件视角解释顶点重用与后变换缓存的取舍。
