# OpenGL对象与状态

OpenGL 对象名称属于当前上下文内部的整数句柄，同时绑定操作会改变当前上下文状态。绘制失败时要同时核对对象生命周期与当时状态，仅凭句柄非零不足以确认资源已正确绑定并使用。

## OpenGL 状态机与对象

OpenGL 上下文保存当前程序、Vertex Array、Framebuffer、纹理单元、深度测试和混合等状态。`glBind*`、`glUseProgram` 与 `glEnable` 修改当前上下文，后续 Draw 会读取当时的状态组合。对象句柄是当前上下文可识别的整数名称，仅用于标识驱动内部对象，其生效与否取决于当前绑定状态。

对象的常见生命周期是 `glGen*` 或 `glCreate*` 取得名称，绑定或直接状态访问完成初始化，再供 Draw 使用。删除操作需要能识别该对象的当前上下文：缓冲和纹理可由共享组内上下文使用；核心规范中的 VAO、FBO 等容器对象不共享，必须由所属上下文管理。应用按 OpenGL 删除语义释放名称，驱动管理尚未完成工作的底层引用；缓冲区内容覆盖和跨上下文访问仍要正确同步。显式 API 的资源销毁则由应用跟踪 GPU 完成。

Core Profile 提供当前核心规范中的接口。固定管线矩阵、立即模式等兼容接口属于 Compatibility Profile。窗口库创建上下文后应查询实际版本和扩展，以运行时探测结果确认功能支持，避免直接将头文件声明视为运行环境能力：

```cpp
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

这段代码依赖已经设为当前的有效 OpenGL 上下文。版本查询得到运行时能力，扩展查询还要结合相应函数入口是否成功加载。多个上下文并存时，对象共享范围与当前状态需要按规范和窗口库设置处理。逐通道记录着色程序、帧缓冲、深度和混合状态。对象绑定出错时，从第一条输出异常的绘制向前查找最近一次状态变更。

## 顶点数组的绑定捕获

对象保存数据，绑定点决定下一条命令操作哪个对象，容器对象再保存对象间的连接。以OpenGL 3.3核心上下文的顶点输入为例，调用`glVertexAttribPointer`时，当前`GL_ARRAY_BUFFER`会被记录到当前VAO的对应属性中。之后切换ARRAY_BUFFER不会自动改变这条连接。

```cpp
// vao、positions、otherBuffer已创建；positions含紧密排列的float3
glBindVertexArray(vao);
glBindBuffer(GL_ARRAY_BUFFER, positions);
glVertexAttribPointer(0, 3, GL_FLOAT, GL_FALSE, 3 * sizeof(float), nullptr);
glEnableVertexAttribArray(0);
glBindBuffer(GL_ARRAY_BUFFER, otherBuffer);
// vao的属性0仍读取positions；glVertexAttribPointer再次调用才会改接
```

这段 C++ 调用片段省略上下文、函数加载和数据上传。排查时查询属性 0 的 `GL_VERTEX_ATTRIB_ARRAY_BUFFER_BINDING`，再查 stride、offset 和使能位；仅查询全局 `GL_ARRAY_BUFFER` 只能得到 `otherBuffer`，绘制真正读取的资源须以属性槽位的绑定记录为准。索引缓冲绑定则属于 VAO 状态，切换 VAO 时必须一并检查。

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

### 状态归属的逐项检查

先绑定VAO A、ARRAY_BUFFER P，调用属性指针建立A.attribute0→P；再绑定VAO B、ARRAY_BUFFER Q，建立B.attribute0→Q。切回A时，顶点输入仍是P，但当前全局ARRAY_BUFFER绑定可以仍是Q。接着执行针对ARRAY_BUFFER的更新会操作Q，绘制却从P取顶点。

这解释了“上传函数成功、画面却没变化”的原因：数据更新写入了 Q，而绘制管线仍从 VAO A 记录的 P 读取顶点，写入对象与绘制对象指向了两个不同的缓冲。把每条操作记录为“修改哪个绑定点、哪个容器保存连接、Draw 最终读取谁”，比只打印最后一个句柄更有用。删除及共享上下文另需遵守本节前述生命周期规则，定位异常时应直接修正状态归属，避免通过删除重建来掩盖绑定错误。

| 状态 / 对象类型 | 归属位置 | 跨共享上下文规则 | 排查核对方式 |
|---|---|---|---|
| `GL_ARRAY_BUFFER` 绑定点 | 当前上下文全局状态 | 缓冲数据可共享，绑定点属于各上下文 | 查询 `GL_ARRAY_BUFFER_BINDING` |
| 顶点属性源缓冲连接 | VAO 容器内部槽位（调用 `glVertexAttribPointer` 时捕获） | VAO 容器本身不可共享 | `glGetVertexAttribiv(..., GL_VERTEX_ATTRIB_ARRAY_BUFFER_BINDING)` |
| `GL_ELEMENT_ARRAY_BUFFER` | VAO 容器内部状态 | 索引缓冲数据可共享，VAO 槽位不可共享 | 绑定目标 VAO 后查询 `GL_ELEMENT_ARRAY_BUFFER_BINDING` |
| FBO（帧缓冲容器） | 独立容器对象（维护附件挂载） | FBO 容器不可共享，挂接纹理/RBO 可共享 | 查询 `GL_DRAW_FRAMEBUFFER_BINDING` 与附件完整性 |
| Shader Program / 纹理对象 | 全局程序槽 / 当前激活纹理单元 | 核心规范同共享组内可共享 | 查询 `GL_CURRENT_PROGRAM` 与 `GL_TEXTURE_BINDING_2D` |

以下 C++ 诊断参考实现以待核查的顶点属性槽索引 `attribIndex` 为输入，在当前 OpenGL 上下文中同步抓取全局绑定点与 VAO 容器内部槽位快照，便于在异常绘制前对照核验状态归属：

```cpp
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
