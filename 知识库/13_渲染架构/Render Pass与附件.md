# Render Pass与附件

*[[00_知识库说明/知识地图#渲染资源与同步|专题与自测 · 渲染资源与同步]]*

在 DX12 与 Vulkan 这类显式图形 API 里，一次绘制不再只是"把三角形画到屏幕上"：原本固定在管线里的渲染目标绑定，被换成了由应用自己描述的一组附件。Game 场景画完要叠一层 UI、透明物体要混合在已有背景之上、后处理要回头采样场景颜色、移动端 TBDR 芯片又希望整块画面的中间结果始终待在片上内存——这些诉求都压在同一个接口决定上：这次绘制开始前要读哪些旧值，结束后要把哪些新值留下。

为了让后文描述一致，先把两个词固定下来。**附件**（Attachment）指挂到一次渲染通道上的颜色、深度和模板目标，它们由尺寸、格式、样本数和子资源切片共同定义；**加载与存储操作**（LoadOp / StoreOp）则分别回答"绘制开始前这张目标的旧内容还要不要"和"绘制结束后这张目标的新内容要不要留"两个独立问题。前一个问题归输入侧，后一个问题归输出侧，二者的选择都必须从消费者倒推，而不是从生产者猜。

顺着实现往下推，会依次撞上四个让画面穿帮或白烧带宽的关口：

1. **顶部叠加为什么把整屏涂黑**：UI 通道写成 `CLEAR` 还是 `LOAD`，直接决定前面画好的场景还在不在；存储侧该不该丢弃，取决于后面还有没有后处理或显示系统要读它。
2. **局部写入为什么留下垃圾像素**：裁剪矩形、视口、深度测试和片元丢弃都会让"看起来全屏"的绘制实际只覆盖一部分，此时允许丢弃旧内容就没有可靠底色。
3. **混合公式为什么拿不到旧值**：即使十六个像素都写了，只要混合因子读了目标色，附件就仍然是一个读者，初始化策略必须跟着改。
4. **同一份深度为什么在一台设备上变成蓝雾**：当深度被塞进颜色槽位跨阶段传递，附件反馈（Framebuffer Fetch）的写掩码、输出槽声明和后端脏块行为就会互相牵制。

下面从最基础的加载与存储选择开始，逐段把这些关口拆开。

## 附件的加载与存储

### 附件的内容需求

颜色、深度和模板附件定义尺寸、格式、样本数与子资源。开始时有三种典型需求，包括保留已有内容、清为指定值、允许丢弃旧内容。结束时决定结果是否需要保留供后续使用。

加载与存储的选择来自消费者。需要叠加已有颜色时必须 load 或先准备底色。整张完整覆盖可以允许丢弃旧内容。仅当后续通道及回读路径均无消费需求时，才可将附件结束操作设为丢弃，深度拷贝、后处理和回读均属于有效使用者。

沿两条标有 Store 的箭头寻找后续读取者。第一份颜色由后处理读取，第二份由显示系统读取。

```mermaid
flowchart TD
    A["通道 A: 清除颜色与深度并写入场景"] -->|"Store: 保留场景颜色供采样"| B["通道 B: 读取场景颜色并写入后处理结果"]
    B -->|"Store: 保留最终呈现颜色"| C["显示系统: 呈现输出"]
```

*图 1　场景和后处理通道各自保留下一阶段需要的附件内容。*

### 局部写入与初始化

例如渲染区域覆盖一张 4 × 4 的附件，裁剪矩形却只允许中间 2 × 2 写入。若开始时允许丢弃旧值，外围 12 个像素就没有可靠内容。即使画的是全屏三角形，视口、深度测试和片元丢弃也可能留下未写入的位置。

下表总结常见通道附件的 Load/Store 组合及其误配风险。

| 附件使用场景 | 推荐 `LoadOp` | 推荐 `StoreOp` | 典型误配后果与排查要点 |
| --- | --- | --- | --- |
| 不透明主场景颜色与深度（首次绘制） | `CLEAR` | `STORE` | 多余的 `LOAD` 可能引入额外读取。后续仍需阴影/后处理采样时须保留 `STORE` |
| 透明物体、贴花或 UI 叠加绘制 | `LOAD` | `STORE` | 误用 `CLEAR` 或 `DONT_CARE` 导致底层场景颜色丢失 |
| 仅当前通道内消费的瞬态 GBuffer / 深度 | `CLEAR` 或 `DONT_CARE` | `DONT_CARE` | 多余的 `STORE` 可能使分块渲染器写回外部内存。若外部存在 SSAO/SSR 消费者须改回 `STORE` |
| 全屏后处理（整张目标无裁剪覆写） | `DONT_CARE` | `STORE` | 局部裁剪时，未覆盖区域内容无保证。调试时改用洋红清屏检查覆盖 |
| MSAA 多样本附件（通道末直接 Resolve） | `CLEAR` | `DONT_CARE`（Resolve 目标 `STORE`） | 保留多样本源附件可能增加外存写回量 |

回到那张 4 × 4 的附件。即使 16 个像素全都写了，也要检查写入公式是否读取旧值。把背景的一个线性颜色通道设为 0.2，界面颜色为 0.8，使用未预乘颜色，透明度参数取 0.25，源权重为 0.25。混合单元需要读出原背景，才能算出 `0.8×0.25 + 0.2×0.75 = 0.35`。

```text
着色器输出 0.8 ── ×0.25 ──┐
旧附件颜色 0.2 ── ×0.75 ──┴─ 相加 → 0.35 → 保存给后处理
```

```python
def blend(dst):
    return 0.8 * 0.25 + dst * 0.75

assert abs(blend(0.2) - 0.35) < 1e-6
assert blend(0) == 0.2
```

换成清黑时得到 0.2。若开始时直接丢弃内容，旧值没有保证，也就不能拿清黑的结果作预期。要保留上一通道的背景，先让它保存结果，本通道再加载。只有所有需要的通道和样本都被独立覆盖，才能靠覆盖省掉旧内容。表中的加载与存储描述内容要求，外存访问还受片上保留、压缩与驱动实现影响。

到这里，附件语义已经能用手算验证：谁读旧值、谁写新值、有没有漏写。接下来要看这些语义怎样落到具体 API 上——同样是"清除并保留颜色"，Vulkan 与 OpenGL 的表达方式不同，但都必须把布局、同步和完整性校验说清楚。

## 后端表达

### Vulkan 动态渲染示例

以下代码片段面向Vulkan 1.3。创建设备时须显式查询并启用dynamicRendering特性开关，仅声明Vulkan 1.3 API版本不足以开启该功能。片段只描述颜色附件开始信息。进入前已将图像转换到指定布局。之后还需要绘制、结束和后续资源同步。

*在 Vulkan 动态渲染中清除并保留颜色附件（C++ 片段）*

```cpp
// @title: Vulkan 动态渲染启用颜色附件 | 先转布局，再显式声明 load/store
VkRenderingAttachmentInfo color{};
color.sType = VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO;
color.imageView = colorView;
color.imageLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL;
color.loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR;
color.storeOp = VK_ATTACHMENT_STORE_OP_STORE;
color.clearValue.color = {{0.0f, 0.0f, 0.0f, 1.0f}};
VkRenderingInfo rendering{};
rendering.sType = VK_STRUCTURE_TYPE_RENDERING_INFO;
rendering.renderArea = {{0, 0}, extent};
rendering.layerCount = 1;
rendering.colorAttachmentCount = 1;
rendering.pColorAttachments = &color;
vkCmdBeginRendering(commandBuffer, &rendering);
DrawScene(commandBuffer);
vkCmdEndRendering(commandBuffer);
```

动态渲染省去部分预先建立的 render pass/framebuffer 对象，布局与同步仍由应用表达。传统 subpass、input attachment 与动态渲染 local read 是相关但不同的接口，支持能力要按版本和扩展核对。

### OpenGL 帧缓冲与对象状态

OpenGL 帧缓冲绑定颜色和深度附件，DSA 接口直接指定修改对象。下例输入已创建的纹理，输出完整的帧缓冲对象。使用 OpenGL 4.5 或相应扩展。

*创建 OpenGL 帧缓冲并检查附件完整性（C++ 片段）*

```cpp
// @title: OpenGL 4.5 DSA 帧缓冲 | 绑定附件后必须查完整性状态
GLuint framebuffer = 0;
glCreateFramebuffers(1, &framebuffer);
glNamedFramebufferTexture(framebuffer, GL_COLOR_ATTACHMENT0, colorTexture, 0);
glNamedFramebufferTexture(framebuffer, GL_DEPTH_ATTACHMENT, depthTexture, 0);
GLenum outputs[] = {GL_COLOR_ATTACHMENT0};
glNamedFramebufferDrawBuffers(framebuffer, 1, outputs);
GLenum status = glCheckNamedFramebufferStatus(framebuffer, GL_FRAMEBUFFER);
if (status != GL_FRAMEBUFFER_COMPLETE)
{
    ReportFramebufferError(framebuffer);
}
```

纹理尺寸、样本数和附件能力需兼容。DSA 接口改善了 CPU 侧的对象状态管理并减少隐式绑定误操作，绘制仍需设置 viewport、clear、深度和混合状态。写入后的采样遵循资源访问规则，附件带宽与 GPU 同步开销保持不变。

接口层面的差异清楚了，真正决定性能的下一个变量是屏幕外的物理内存往返。同一份 Load/Store 语义在独立显卡和移动端分块芯片上代价完全不同，这就引出平台与采样的问题。

## 平台与采样

### Tile GPU 与带宽

Tile GPU 在片上处理一块画面的附件。保留同一执行范围内的结果可以减少主存往返，但附件数量、样本数和总字节会限制片上容量。要求采样邻域的后处理通常需要已物化的图像内容，可能打断片上复用。

### 多样本解析

MSAA resolve 把多样本结果转换为单样本资源。普通颜色 resolve、深度 resolve 和具体样本规则有不同支持条件。分辨率、样本数和切片必须与相机目标匹配。

下面的代码演示 Vulkan 1.3 下配合 Tile GPU 片上 MSAA Resolve 与瞬态深度的动态渲染通道配置（输入 `targetExtent` 与 `renderArea` 单位均为像素，`depthClear` 为归一化深度清除值 `[0, 1]`，多样本颜色源在通道末 Resolve 至单样本目标 `resolveColorView` 后通过 `STORE_OP_DONT_CARE` 丢弃，减少外存写回）。

*设置多样本颜色附件与单样本解析目标（C++ 片段）*

```cpp
// @title: 片上 MSAA Resolve | 零碎写入源丢弃，只留单样本目标
bool BeginTileFriendlyMsaaPass(VkCommandBuffer cmd, VkExtent2D targetExtent, VkRect2D renderArea,
                               VkImageView msaaColorView, VkImageView resolveColorView,
                               VkImageView msaaDepthView, bool keepDepthForLater, float depthClear)
{
    if (renderArea.offset.x < 0 || renderArea.offset.y < 0 ||
        uint64_t(renderArea.offset.x) + renderArea.extent.width > targetExtent.width ||
        uint64_t(renderArea.offset.y) + renderArea.extent.height > targetExtent.height)
        return false; // 渲染区域越出附件边界，拒绝开始通道

    VkRenderingAttachmentInfo color{ VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO };
    color.imageView          = msaaColorView;
    color.imageLayout        = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL;
    color.loadOp             = VK_ATTACHMENT_LOAD_OP_CLEAR;
    color.storeOp            = VK_ATTACHMENT_STORE_OP_DONT_CARE; // 多样本源驻留片上，Resolve 后丢弃
    color.resolveMode        = VK_RESOLVE_MODE_AVERAGE_BIT;
    color.resolveImageView   = resolveColorView;
    color.resolveImageLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL;
    color.clearValue.color   = {{0.0f, 0.0f, 0.0f, 1.0f}};
```

颜色解析结果需要留给后续通道。深度若只供当前通道测试，结束时就可以丢弃多样本深度。

*配置临时深度附件并开始渲染（C++ 片段）*

```cpp
// @title: 瞬态多样本深度 | keepDepthForLater 决定是否写回外存
    VkRenderingAttachmentInfo depth{ VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO };
    depth.imageView               = msaaDepthView;
    depth.imageLayout             = VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL;
    depth.loadOp                  = VK_ATTACHMENT_LOAD_OP_CLEAR;
    depth.storeOp                 = keepDepthForLater ? VK_ATTACHMENT_STORE_OP_STORE : VK_ATTACHMENT_STORE_OP_DONT_CARE;
    depth.clearValue.depthStencil = { depthClear, 0u };

    VkRenderingInfo info{ VK_STRUCTURE_TYPE_RENDERING_INFO };
    info.renderArea = renderArea; info.layerCount = 1;
    info.colorAttachmentCount = 1; info.pColorAttachments = &color;
    info.pDepthAttachment = &depth;
    vkCmdBeginRendering(cmd, &info);
    return true;
}
```

附件的身份和生命周期安排妥当后，只剩一种情况会把上面的推算全部推翻：同一次绘制既要读附件、又要写附件。

## 采样快照与反馈回路

### 读写目标分离

普通全屏效果采样源颜色并写入另一子资源。需要保留原图时先建立快照。连续效果可在兼容资源间交替读写，是否能省拷贝由后续消费者决定。

### 附件反馈的限制

需要一边读背景一边叠加雾色时，先确认着色器要读的是当前像素还是相邻像素。当前像素可以考虑目标平台支持的 Framebuffer Fetch 或附件反馈机制，并按接口声明读写和同步。模糊要跨像素采样，通常应保留独立源图，避免相邻片元读到已改写的颜色。

### 为什么同一份深度在一台设备上变成了蓝雾

假设几何阶段向颜色槽 3 写入 `[0,1]` 的浮点设备深度。光照、天空和雾共用一组 MRT。要在雾里读取该深度，图需要保留生产者到消费者的关系，跨过天空阶段也不能丢失内容。宿主可以绑定完整的 0 至 3 号附件，着色器则只访问需要的槽位。下表描述一种支持稀疏输出的 Fetch 后端，`inout` 表示该后端生成的局部读取与输出接口。

| 绘制方式 | 颜色 0 | 颜色 1、2 | 颜色 3 | 硬件深度模板 |
|---|---|---|---|---|
| 单层雾，用固定功能混合 | `out`，保留混合所需的旧颜色 | 保持原值，无着色器输出 | `inout` 取深度，原值透传，关闭该槽混合 | 只读或禁用写入 |
| 远雾和近处水汽在着色器内合成 | `inout` 读取并替换，关闭混合 | 同上 | 同上 | 同上 |

单层路径的两槽声明不能照搬到合并入口，后者还需要读取目的颜色。图中深度数据在逻辑上只被消费，后端若产生物理写入，还要按真实附件访问处理依赖。对不保证未写槽保留的后端，使用有明确定义的透传、附件映射或纹理回退。

Pixel 6 的 Mali-G78 上有一组可辨认的反例。场景被蓝雾覆盖，像素调试中槽 3 返回 `-107374176.0`，超出了约定的深度范围，同类 Adreno 路径画面正常。把全部四个槽都改成 `inout` 仍异常。保持辅助槽混合关闭，去掉槽 1 至 3 的零写掩码，让透传值正常输出后，深度恢复。这个对照支持特定状态组合的兼容性问题，无法从单个调试值推断驱动内部如何处理脏块，也不能推广为所有 Fetch 接口都要求写回。

复现时用近、中、远三块平面和一块天空，先显示纹理路径的原始深度，再在每个中间绘制后检查槽 3。分别切换写掩码和输出槽数量，比较每块的深度差和最终颜色。只看天空会漏掉深度恒为清除值的错误。还要确认目标 API 的局部读取特性和必要的非一致性 Fetch 屏障已启用。合成次序及颜色反例见 [[10_VFX与模拟/雾渲染#先确定颜色顺序|远雾与近处水汽的合成]]。

## 验证方法

- 在捕获中检查实际附件、load/store、clear 值、样本数和 resolve 目标。
- 首次写入前填充高对比调试色，检查声明完整覆盖的通道是否残留旧内容。
- 将可丢弃附件改为保留，确认输出相同，并比较目标设备带宽。
- 测试 XR 数组切片、相机堆栈和动态分辨率，检查附件尺寸和生命周期。

**试一试**　一张深度附件只在本通道做深度测试，后面没有任何通道读取，可以设成 `DONT_CARE` 吗？

> [!question]- 展开看推理
> 可以。但前提是确认后续通道、深度拷贝与回读路径都没有消费者；一旦有 SSAO 或 SSR 要采样这张深度，就必须改回 `STORE`，否则读到的内容没有任何保证。

## 相关主题

**接着读**　[[13_渲染架构/GPU资源绑定|GPU 资源绑定]]　·　[[00_知识库说明/知识地图#渲染资源与同步|回到专题自测]]

- [[13_渲染架构/渲染命令的组织方式|渲染命令的组织方式]]
- [[13_渲染架构/GPU同步与屏障|GPU同步与屏障]]
- [[13_渲染架构/GBuffer布局|GBuffer布局]]

## 参考资料

- [Vulkan，动态渲染特性](https://docs.vulkan.org/refpages/latest/refpages/source/VkPhysicalDeviceDynamicRenderingFeatures.html) 说明设备创建时如何启用 `dynamicRendering`。

- [Khronos，Render Pass](https://docs.vulkan.org/spec/latest/chapters/renderpass.html)　附件加载/存储操作、动态渲染与局部读取。
- [Khronos，Subpasses](https://docs.vulkan.org/samples/latest/samples/performance/subpasses/README.html)　片上保留与依赖条件的官方示例。
- [理解 FrameGraph](https://zhuanlan.zhihu.com/p/639001043)　从图的角度看附件加载与存储怎样被统一描述和裁剪。
