# OpenGL对象与状态

OpenGL 对象名称属于当前上下文内部的整数句柄，同时绑定操作会改变当前上下文状态。绘制失败时要同时核对对象生命周期与当时状态，仅凭句柄非零不足以确认资源已正确绑定并使用。

## OpenGL 状态机与对象

### 上下文状态与对象生命周期

OpenGL 上下文保存当前程序、Vertex Array、Framebuffer、纹理单元、深度测试和混合等状态。`glBind*`、`glUseProgram` 与 `glEnable` 修改当前上下文，后续 Draw 会读取当时的状态组合。对象句柄是当前上下文可识别的整数名称，仅用于标识驱动内部对象，其生效与否取决于当前绑定状态。

对象的常见生命周期是 `glGen*` 或 `glCreate*` 取得名称，绑定或直接状态访问完成初始化，再供 Draw 使用。删除操作需要能识别该对象的当前上下文：缓冲和纹理可由共享组内上下文使用；核心规范中的 VAO、FBO 等容器对象不共享，必须由所属上下文管理。应用按 OpenGL 删除语义释放名称，驱动管理尚未完成工作的底层引用；缓冲区内容覆盖和跨上下文访问仍要正确同步。显式 API 的资源销毁则由应用跟踪 GPU 完成。

### 运行时版本与调试回调探测

Core Profile 提供当前核心规范中的接口。固定管线矩阵、立即模式等兼容接口属于 Compatibility Profile。窗口库创建上下文后应查询实际版本和扩展，以运行时探测结果确认功能支持，避免直接将头文件声明视为运行环境能力（输入为当前激活的 OpenGL 上下文，输出为主次版本号及 `GL_KHR_debug` 调试回调状态）：

```cpp
// @title: 运行时探测 OpenGL 核心版本并启用调试回调 | C++ 机制片段
GLint major = 0, minor = 0;
glGetIntegerv(GL_MAJOR_VERSION, &major);
glGetIntegerv(GL_MINOR_VERSION, &minor);

bool hasCoreDebug = major > 4 || (major == 4 && minor >= 3);
bool hasDebugOutput = hasCoreDebug
    || glfwExtensionSupported("GL_KHR_debug") == GLFW_TRUE;
if (hasDebugOutput) {
    glEnable(GL_DEBUG_OUTPUT);
    glDebugMessageCallback(OnGLMessage, nullptr);
}
```

该探测片段依赖已经设为当前的有效 OpenGL 上下文。版本查询得到运行时能力，扩展查询还要结合相应函数入口是否成功加载。多个上下文并存时，对象共享范围与当前状态需要按规范和窗口库设置处理。逐通道记录着色程序、帧缓冲、深度和混合状态。对象绑定出错时，从第一条输出异常的绘制向前查找最近一次状态变更。

## 顶点数组的绑定捕获

### 绑定捕获与槽位分离

对象保存数据，绑定点决定下一条命令操作哪个对象，容器对象再保存对象间的连接。以 OpenGL 3.3 核心上下文的顶点输入为例：假设缓冲 `positions` 存有 36 字节（3 个 `float3` 顶点，步长 12 字节），调用 `glVertexAttribPointer` 时当前 `GL_ARRAY_BUFFER` 会被记录到当前 VAO 的属性 0 中；随后将全局 `GL_ARRAY_BUFFER` 切换为 `otherBuffer`，VAO 属性 0 的数据源仍保持 `positions`：

```cpp
// @title: 验证 VAO 属性槽捕获 GL_ARRAY_BUFFER 绑定而不跟随全局切换 | C++ 机制片段
// vao、positions、otherBuffer 已创建；positions 含紧密排列的 float3 (stride = 12 字节)
glBindVertexArray(vao);
glBindBuffer(GL_ARRAY_BUFFER, positions);
glVertexAttribPointer(0, 3, GL_FLOAT, GL_FALSE, 3 * sizeof(float), nullptr);
glEnableVertexAttribArray(0);
glBindBuffer(GL_ARRAY_BUFFER, otherBuffer);
// vao 的属性 0 仍读取 positions；glVertexAttribPointer 再次调用才会改接
```

该调用片段省略上下文、函数加载和数据上传。排查时查询属性 0 的 `GL_VERTEX_ATTRIB_ARRAY_BUFFER_BINDING`，再查 stride、offset 和使能位；仅查询全局 `GL_ARRAY_BUFFER` 只能得到 `otherBuffer`，绘制真正读取的资源须以属性槽位的绑定记录为准。索引缓冲绑定则属于 VAO 状态，切换 VAO 时必须一并检查。

下面的架构图对比了 OpenGL 全局绑定点与 VAO 容器内部槽位的归属差异，请重点追踪数据上传命令与绘制命令分别读取的缓冲路径。

```mermaid
flowchart LR
    subgraph Ctx["OpenGL 当前上下文状态"]
        BindVAO["GL_VERTEX_ARRAY_BINDING"]
        BindVBO["GL_ARRAY_BUFFER_BINDING\n(全局绑定点)"]
    end
    subgraph VAOA["容器对象: VAO A"]
        Attr0A["Attribute 0 记录\n(glVertexAttribPointer 时捕获)"]
        EBOA["GL_ELEMENT_ARRAY_BUFFER 记录"]
    end
    subgraph Buf["缓冲对象 (实际数据存储)"]
        BufP["Buffer P\n(positions)"]
        BufQ["Buffer Q\n(otherBuffer)"]
    end
    BindVAO -->|"当前激活"| VAOA
    BindVBO -->|"切换后指向"| BufQ
    Attr0A -->|"持久化引用"| BufP
    Upload["glBufferSubData(GL_ARRAY_BUFFER)"] -->|"查询全局绑定并写入"| BufQ
    Draw["glDrawArrays / glDrawElements"] -->|"读取当前 VAO 属性槽"| Attr0A
```
*Fig. 01 · 架构图：OpenGL 全局绑定点 GL_ARRAY_BUFFER_BINDING 与 VAO 容器属性槽位的连接及读写分离关系。*

### 状态归属的逐项检查

例如，先绑定 VAO A 与 `GL_ARRAY_BUFFER` P（3 个顶点、步长 12 字节、共 36 字节），调用属性指针建立 A.attribute0 → P；再绑定 VAO B 与 `GL_ARRAY_BUFFER` Q（36 字节），建立 B.attribute0 → Q。切回 VAO A 时，顶点输入仍是 P，而当前全局 `GL_ARRAY_BUFFER` 绑定仍停留在 Q；此时向全局缓冲写入 36 字节新顶点会修改 Q，绘制却继续从 P 取顶点。

这解释了“上传函数成功、画面却没变化”的原因：数据更新写入了 Q，而绘制管线仍从 VAO A 记录的 P 读取顶点，写入对象与绘制对象指向了两个不同的缓冲。把每条操作记录为“修改哪个绑定点、哪个容器保存连接、Draw 最终读取谁”，比只打印最后一个句柄更有用。删除及共享上下文另需遵守本节前述生命周期规则，定位异常时应直接修正状态归属，避免通过删除重建来掩盖绑定错误。

| 状态 / 对象类型 | 归属位置 | 跨共享上下文规则 | 排查核对方式 |
|---|---|---|---|
| `GL_ARRAY_BUFFER` 绑定点 | 当前上下文全局状态 | 缓冲数据可共享，绑定点属于各上下文 | 查询 `GL_ARRAY_BUFFER_BINDING` |
| 顶点属性源缓冲连接 | VAO 容器内部槽位（调用 `glVertexAttribPointer` 时捕获） | VAO 容器本身不可共享 | `glGetVertexAttribiv(..., GL_VERTEX_ATTRIB_ARRAY_BUFFER_BINDING)` |
| `GL_ELEMENT_ARRAY_BUFFER` | VAO 容器内部状态 | 索引缓冲数据可共享，VAO 槽位不可共享 | 绑定目标 VAO 后查询 `GL_ELEMENT_ARRAY_BUFFER_BINDING` |
| FBO（帧缓冲容器） | 独立容器对象（维护附件挂载） | FBO 容器不可共享，挂接纹理/RBO 可共享 | 查询 `GL_DRAW_FRAMEBUFFER_BINDING` 与附件完整性 |
| Shader Program / 纹理对象 | 全局程序槽 / 当前激活纹理单元 | 核心规范同共享组内可共享 | 查询 `GL_CURRENT_PROGRAM` 与 `GL_TEXTURE_BINDING_2D` |

以下 C++ 诊断数据结构定义异常绘制前需要核验的 OpenGL 状态句柄字段（覆盖全局绑定与 VAO 内部属性槽字段，均为整数句柄或字节步长）：

```cpp
// @title: 定义异常绘制前的 OpenGL 绑定状态快照结构 | C++ 最小参考实现
struct DrawBindingSnapshot {
    GLint program = 0;
    GLint drawFbo = 0;
    GLint vao = 0;
    GLint globalArrayBuf = 0;
    GLint attribArrayBuf = 0;
    GLint attribEnabled = 0;
    GLint attribStride = 0;
    GLint elementArrayBuf = 0;
    GLint tex2D = 0;
};
```

将数据结构与采样查询分离，是因为全局状态可直接通过 `glGetIntegerv` 读取，而顶点属性槽位记录归属于当前绑定的 VAO 容器，必须先确认 `s.vao != 0` 后才能安全查询。以下抓取函数以属性槽索引 `attribIndex` 为输入，返回当前上下文与激活 VAO 的完整绑定快照：

```cpp
// @title: 同步抓取全局绑定点与 VAO 属性槽位状态快照 | C++ 最小参考实现
DrawBindingSnapshot CaptureDrawBindingState(GLuint attribIndex) {
    DrawBindingSnapshot s{};
    glGetIntegerv(GL_CURRENT_PROGRAM, &s.program);
    glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &s.drawFbo);
    glGetIntegerv(GL_VERTEX_ARRAY_BINDING, &s.vao);
    glGetIntegerv(GL_ARRAY_BUFFER_BINDING, &s.globalArrayBuf);
    glGetIntegerv(GL_ELEMENT_ARRAY_BUFFER_BINDING, &s.elementArrayBuf);
    glGetIntegerv(GL_TEXTURE_BINDING_2D, &s.tex2D);
    if (s.vao != 0) {
        glGetVertexAttribiv(attribIndex, GL_VERTEX_ATTRIB_ARRAY_BUFFER_BINDING, &s.attribArrayBuf);
        glGetVertexAttribiv(attribIndex, GL_VERTEX_ATTRIB_ARRAY_ENABLED, &s.attribEnabled);
        glGetVertexAttribiv(attribIndex, GL_VERTEX_ATTRIB_ARRAY_STRIDE, &s.attribStride);
    }
    return s;
}
```

## 验证方法

查询真实版本与扩展，检查函数加载、共享上下文和第一条异常绘制前的状态。删除名称语义由驱动管理未完成引用，覆盖缓冲内容仍需同步。

实现状态：版本查询和VAO绑定均为需要有效上下文的C++片段，未在OpenGL上下文中执行。绑定捕获语义已核对规范；运行验收需按查询值确认属性0仍指向positions，并检查调试回调输出。

## 相关主题

- [[13_渲染架构/Render Pass与附件]]
- [[02_GPU与光栅化管线/渲染帧流程]]

## 参考资料

- [OpenGL 4.6 Core规范](https://registry.khronos.org/OpenGL/specs/gl/glspec46.core.pdf)：2026-10-22核读2.6.9—2.6.11的容器对象定义，FBO、VAO与Transform Feedback对象均不共享；范围限定核心规范。
- [Khronos glVertexAttribPointer规范源文件](https://github.com/KhronosGroup/OpenGL-Refpages/blob/main/gl4/glVertexAttribPointer.xml)：2026-10-22核读Description中的GL_ARRAY_BUFFER_BINDING捕获及vertex array state段，限定传统属性指针接口。
- [Khronos glDebugMessageCallback](https://registry.khronos.org/OpenGL-Refpages/gl4/html/glDebugMessageCallback.xhtml)：调试回调接口入口，本轮未运行上下文验证。
