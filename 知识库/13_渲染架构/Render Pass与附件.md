# Render Pass与附件

叠加效果只改了局部像素，画面其余区域却被清空。渲染通道开始时要保留哪些旧内容，取决于本次写入覆盖的范围。

例如一张 4 × 4 的附件有 16 个像素，裁剪矩形只允许中间 2 × 2 的区域写入。
若开始时丢弃整张附件，结束时仍有 12 个像素没有定义。后续需要整张图，就要事先保留或初始化这 12 个像素。

## 附件契约

### 附件的内容需求

颜色、深度和模板附件定义尺寸、格式、样本数与子资源。开始时有三种典型需求：保留已有内容、清为指定值、允许丢弃旧内容。结束时决定结果是否需要保留供后续使用。

加载与存储的选择来自消费者。需要叠加已有颜色时必须 load 或先准备底色；整张完整覆盖可以允许丢弃旧内容。仅当后续通道及回读路径均无消费需求时，才可将附件结束操作设为丢弃，深度拷贝、后处理和回读均属于有效使用者。

沿两条标有 Store 的箭头寻找后续读取者。第一份颜色由后处理读取，第二份由显示系统读取。

```mermaid
flowchart TD
    A["通道 A: 清除颜色与深度并写入场景"] -->|"Store: 保留场景颜色供采样"| B["通道 B: 读取场景颜色并写入后处理结果"]
    B -->|"Store: 保留最终呈现颜色"| C["显示系统: 呈现输出"]
```

*Fig. 01 · 流程图：场景和后处理通道各自保留下一阶段需要的附件内容。*

### 局部写入与初始化

“完整覆盖”还受 viewport、scissor、裁剪和深度测试影响。全屏三角形只覆盖一个小 scissor 时，附件其他区域仍未初始化；如果后续要采样整张纹理，必须先清除或由其他写入覆盖这些像素。将目标预填成洋红色，再执行该通道，可以直接发现错误的丢弃声明。

下表总结常见通道附件的 Load/Store 组合及其误配风险：

| 附件使用场景 | 推荐 `LoadOp` | 推荐 `StoreOp` | 典型误配后果与排查要点 |
| --- | --- | --- | --- |
| 不透明主场景颜色与深度（首次绘制） | `CLEAR` | `STORE` | 误用 `LOAD` 触发额外主存读；后续仍需阴影/后处理采样时须保留 `STORE` |
| 透明物体、贴花或 UI 叠加绘制 | `LOAD` | `STORE` | 误用 `CLEAR` 或 `DONT_CARE` 导致底层场景颜色丢失 |
| 仅当前通道内消费的瞬态 GBuffer / 深度 | `CLEAR` 或 `DONT_CARE` | `DONT_CARE` | 误用 `STORE` 迫使 Tile GPU 写回外部内存；若外部存在 SSAO/SSR 消费者须改回 `STORE` |
| 全屏后处理（整张目标无裁剪覆写） | `DONT_CARE` | `STORE` | 开启局部 `scissor` 时未覆写区域残留旧内容，可用洋红预填充暴露 |
| MSAA 多样本附件（通道末直接 Resolve） | `CLEAR` | `DONT_CARE`（Resolve 目标 `STORE`） | 对多样本源附件误设 `STORE` 产生倍增外存写回流量 |

## 后端表达

### Vulkan 动态渲染示例

以下机制片段面向Vulkan 1.3；创建设备时须显式查询并启用dynamicRendering特性开关，仅声明Vulkan 1.3 API版本不足以开启该功能。片段只描述颜色附件开始信息。进入前已将图像转换到指定布局；之后还需要绘制、结束和后续资源同步。

```cpp
// @title: 在 Vulkan 动态渲染中清除并保留颜色附件 | C++ 机制片段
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

OpenGL 帧缓冲绑定颜色和深度附件，DSA 接口直接指定修改对象。下例输入已创建的纹理，输出完整的帧缓冲对象；使用 OpenGL 4.5 或相应扩展。

```cpp
// @title: 创建 OpenGL 帧缓冲并检查附件完整性 | C++ 机制片段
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

纹理尺寸、样本数和附件能力需兼容。DSA 接口改善了 CPU 侧的对象状态管理并减少隐式绑定误操作，绘制仍需设置 viewport、clear、深度和混合状态；写入后的采样遵循资源访问规则，附件带宽与 GPU 同步开销保持不变。

## 平台与采样

### Tile GPU 与带宽

Tile GPU 在片上处理一块画面的附件。保留同一执行范围内的结果可以减少主存往返，但附件数量、样本数和总字节会限制片上容量。要求采样邻域的后处理通常需要已物化的图像内容，可能打断片上复用。

### 多样本解析

MSAA resolve 把多样本结果转换为单样本资源。普通颜色 resolve、深度 resolve 和具体样本规则有不同支持条件。分辨率、样本数和切片必须与相机目标匹配。

下面的机制片段演示 Vulkan 1.3 下配合 Tile GPU 片上 MSAA Resolve 与瞬态深度的动态渲染通道配置（输入 `targetExtent` 与 `renderArea` 单位均为像素，`depthClear` 为归一化深度清除值 `[0, 1]`；多样本颜色源在通道末 Resolve 至单样本目标 `resolveColorView` 后通过 `STORE_OP_DONT_CARE` 丢弃，减少外存写回）：

```cpp
// @title: 设置多样本颜色附件与单样本解析目标 | C++ 机制片段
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

```cpp
// @title: 配置临时深度附件并开始渲染 | C++ 机制片段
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

## 采样快照与反馈回路

### 读写目标分离

普通全屏效果采样源颜色并写入另一子资源。需要保留原图时先建立快照；连续效果可在兼容资源间交替读写，是否能省拷贝由后续消费者决定。

### 附件反馈的限制

Framebuffer Fetch 或附件反馈扩展允许的访问受限于专门的API能力与同步契约，常规路径须通过独立快照或交替资源避免同资源无同步反馈。图必须知道真实读写，才能生成同步与分配。

## 验证方法

- 在捕获中检查实际附件、load/store、clear 值、样本数和 resolve 目标。
- 首次写入前填充高对比调试色，检查声明完整覆盖的通道是否残留旧内容。
- 将可丢弃附件改为保留，确认输出相同，并比较目标设备带宽。
- 测试 XR 数组切片、相机堆栈和动态分辨率，检查附件尺寸和生命周期。


## 相关主题

- [[13_渲染架构/渲染命令的组织方式]]
- [[13_渲染架构/GPU同步与屏障]]
- [[13_渲染架构/GBuffer布局]]

示例状态：本页代码用于解释对应的数据和调用约束，完整资源创建、类型与调用环境由项目提供。除文中另列的实际实验外，本页未执行目标引擎编译、GPU捕获或性能计时。

## 参考资料

- [Vulkan：动态渲染特性](https://docs.vulkan.org/refpages/latest/refpages/source/VkPhysicalDeviceDynamicRenderingFeatures.html)：设备创建时启用dynamicRendering；2026年10月24日核读。

- [Khronos：Render Pass](https://docs.vulkan.org/spec/latest/chapters/renderpass.html)：附件加载/存储操作、动态渲染与局部读取。
- [Khronos：Subpasses](https://docs.vulkan.org/samples/latest/samples/performance/subpasses/README.html)：片上保留与依赖条件的官方示例。
