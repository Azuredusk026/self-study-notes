# OpenGL对象与状态

*[[00_知识库说明/知识地图#着色器与绘制状态|着色器与绘制状态专题]]　·　入门读 [[03_Shader编程/Shader接口与数据流|着色器接口与数据流]]*

用 `glBufferSubData` 改了三个顶点的位置，调用没有报错，三角形却留在原地。上传时改的是哪块缓冲？绘制时又从哪块缓冲取顶点？在 OpenGL 里，这两个问题要看不同的状态——上传看的是当前上下文里那个全局的 `GL_ARRAY_BUFFER` 绑定点，绘制看的是当前 VAO 里被 `glVertexAttribPointer` 当时记下来的那条引用。两者可能指向完全不同的缓冲对象，而 API 不会有任何抱怨。

缓冲对象保存字节，绑定点让命令找到对象。**顶点数组对象**（VAO，Vertex Array Object）还会记下每个顶点属性从哪里取数。先把这三者分清，切换对象时就能推断下一次绘制会读到什么。本文的约定是：所有偏移与步长以字节为单位；示例在 OpenGL 3.3 核心上下文下运行，容器对象（VAO、FBO）不可跨共享上下文共享，缓冲对象的数据可以共享但绑定点属于各上下文自己；像素坐标以左下角为原点，与 OpenGL 的窗口坐标一致。

从"为什么改了数据却看不见"这一个现象出发，下面依据的观察点是：

1. **`glBufferSubData` 明明写进去了，三角形却在原地**：`GL_ARRAY_BUFFER` 是上下文级全局绑定，而属性 0 的取数来源在 VAO 里，这两条线索分开走。
2. **同样的数据、不同的 VAO**：索引缓冲为什么与位置属性归属同一容器，切换 VAO 会同时换掉索引和顶点两个来源。
3. **`glDrawElements` 最后一个参数到底是不是"起点"**：它其实是字节偏移，填 2 而不是 6 会读出 `[1,2,2]`，三角形面积归零。
4. **为什么 API 不报错**：合法的状态组合不会触发错误回调，只能主动把程序、帧缓冲、VAO、缓冲与属性绑定点逐项抓下来比对。

## OpenGL 状态机与对象

OpenGL 上下文保存当前程序、Vertex Array、Framebuffer、纹理单元、深度测试和混合等状态。`glBind*`、`glUseProgram` 与 `glEnable` 修改当前上下文，后续 Draw 会读取当时的状态组合。对象句柄是当前上下文可识别的整数名称，仅用于标识驱动内部对象，其生效与否取决于当前绑定状态。

对象的常见生命周期是 `glGen*` 或 `glCreate*` 取得名称，绑定或直接状态访问完成初始化，再供 Draw 使用。删除操作需要能识别该对象的当前上下文：缓冲和纹理可由共享组内上下文使用；核心规范中的 VAO、FBO 等容器对象不共享，必须由所属上下文管理。应用按 OpenGL 删除语义释放名称，驱动管理尚未完成工作的底层引用；缓冲区内容覆盖和跨上下文访问仍要正确同步。显式 API 的资源销毁则由应用跟踪 GPU 完成。

## 顶点数组的绑定捕获

在 OpenGL 3.3 核心上下文中，`positions` 保存三个紧密排列的 `float3`，共 36 字节。调用 `glVertexAttribPointer` 时，VAO 将当时绑定的缓冲与属性 0 关联起来。

```cpp
// @title: VAO 捕获属性缓冲 | 改绑 otherBuffer 后属性 0 仍读 positions
// vao、positions、otherBuffer 已创建；positions 含紧密排列的 float3 (stride = 12 字节)
glBindVertexArray(vao);
glBindBuffer(GL_ARRAY_BUFFER, positions);
glVertexAttribPointer(0, 3, GL_FLOAT, GL_FALSE, 3 * sizeof(float), nullptr);
glEnableVertexAttribArray(0);
glBindBuffer(GL_ARRAY_BUFFER, otherBuffer);
// vao 的属性 0 仍读取 positions；glVertexAttribPointer 再次调用才会改接
```

随后切换 `GL_ARRAY_BUFFER`，再向这个目标上传数据，修改的是 `otherBuffer`。属性 0 仍从 `positions` 读取。VAO 记下了对缓冲的引用，缓冲里的字节仍可更新。

```mermaid
flowchart LR
    subgraph Ctx["OpenGL 当前上下文状态"]
        BindVAO["GL_VERTEX_ARRAY_BINDING"]
        BindVBO["GL_ARRAY_BUFFER_BINDING<br/>(全局绑定点)"]
    end
    subgraph VAOA["容器对象: VAO A"]
        Attr0A["Attribute 0 记录<br/>(glVertexAttribPointer 时捕获)"]
        EBOA["GL_ELEMENT_ARRAY_BUFFER 记录"]
    end
    subgraph Buf["缓冲对象 (实际数据存储)"]
        BufP["Buffer P<br/>(positions)"]
        BufQ["Buffer Q<br/>(otherBuffer)"]
    end
    BindVAO -->|"当前激活"| VAOA
    BindVBO -->|"切换后指向"| BufQ
    Attr0A -->|"持久化引用"| BufP
    Upload["glBufferSubData(GL_ARRAY_BUFFER)"] -->|"查询全局绑定并写入"| BufQ
    Draw["glDrawArrays / glDrawElements"] -->|"读取当前 VAO 属性槽"| Attr0A
```

索引缓冲的绑定方式不同。`GL_ELEMENT_ARRAY_BUFFER` 本身就是 VAO 状态，切换 VAO 也会换掉索引来源。

| 状态 / 对象类型 | 归属位置 | 跨共享上下文规则 | 查询方式 |
|---|---|---|---|
| `GL_ARRAY_BUFFER` 绑定点 | 当前上下文全局状态 | 缓冲数据可共享，绑定点属于各上下文 | 查询 `GL_ARRAY_BUFFER_BINDING` |
| 顶点属性源缓冲连接 | VAO 容器内部槽位（调用 `glVertexAttribPointer` 时捕获） | VAO 容器本身不可共享 | `glGetVertexAttribiv(..., GL_VERTEX_ATTRIB_ARRAY_BUFFER_BINDING)` |
| `GL_ELEMENT_ARRAY_BUFFER` | VAO 容器内部状态 | 索引缓冲数据可共享，VAO 槽位不可共享 | 绑定目标 VAO 后查询 `GL_ELEMENT_ARRAY_BUFFER_BINDING` |
| FBO（帧缓冲容器） | 独立容器对象（维护附件挂载） | FBO 容器不可共享，挂接纹理/RBO 可共享 | 查询 `GL_DRAW_FRAMEBUFFER_BINDING` 与附件完整性 |
| Shader Program / 纹理对象 | 全局程序槽 / 当前激活纹理单元 | 核心规范同共享组内可共享 | 查询 `GL_CURRENT_PROGRAM` 与 `GL_TEXTURE_BINDING_2D` |

拿 [[02_GPU与光栅化管线/渲染帧流程|8 × 8 的三角形]] 做一次区分。让顶点着色器给输入位置补上 $w=1$，关掉深度测试，把片元颜色固定成白色。原缓冲里的第三个点在左上角，新缓冲只把它降到左边中点。选左下为原点的像素中心 $(0.5,6.5)$，它只被旧三角形覆盖。

每次先清成黑色。仅切换当前数组缓冲，画完那里仍白。保持新缓冲绑定，在同一 VAO 上重新指定位置属性的指针，再画才变黑。这样只需检查一个像素，就能区分"更新了缓冲内容"和"改变了顶点来源"。若这一步已经符合预期，再恢复矩阵与纹理。

再给同一个 VAO 绑定索引缓冲。`glDrawElements` 的最后一个参数在这里表示**字节偏移**，从索引缓冲开头量到第一个待读的索引。假设缓冲按 `GL_UNSIGNED_SHORT` 存着 `[0,1,2,2,1,0]`，要单独画后三项，起点就要越过 $3×2=6$ 字节。

沿第一项追到顶点数据，字节 6 处读出编号 2。若位置属性仍从 `positions` 起点取三个紧排的浮点数，就从字节 $2×12=24$ 读到 35。把索引偏移误填为 2，取到的三项会变成 `[1,2,2]`，三角形面积为零。此时属性缓冲、程序和索引类型都可能查不出异常，逐项抄出这三个编号就能解释黑屏。

## 在绘制前查看状态

要复现开头的问题，先记录程序、帧缓冲和当前缓冲绑定，再单独记录属性 0 引用的缓冲与步长。

```cpp
// @title: 绘制前状态快照结构 | 全局绑定点与 VAO 内部槽位分开记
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

在核心上下文里，先确认有 VAO 绑定，再查询它的属性。若 `GL_ARRAY_BUFFER_BINDING` 与属性 0 的缓冲不同，就能解释为什么上传没有改变这次绘制。

```cpp
// @title: 抓取当前绘制绑定 | 先查当前 VAO，再查其属性槽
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

## 上下文版本和调试消息

使用 GLFW 创建并激活上下文、加载函数入口后，可以查询实际版本。核心版本达到 4.3 或提供 `GL_KHR_debug` 时，注册回调能帮助发现非法状态。合法地更新了另一块缓冲通常不会触发错误，仍要看上面的绑定值。

```cpp
// @title: 查询版本并注册调试回调 | 合法但错误的状态组合不会被报出来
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

## 相关主题

**试一试**　有两个缓冲区，先用甲设置顶点属性，再绑定乙上传数据。绘制时仍用原来的 VAO，读哪一个？

> [!question]- 展开看推理
> 在传统的 glVertexAttribPointer 用法中，设置属性时就记住了甲。后来改绑乙不会重写这条关联。

[[00_知识库说明/知识地图#着色器与绘制状态|返回专题，选择其他读法]]

- [[13_渲染架构/Render Pass与附件|Render Pass 与附件]]
- [[02_GPU与光栅化管线/渲染帧流程|渲染帧流程]]

## 参考资料

- [OpenGL 4.6 Core规范](https://registry.khronos.org/OpenGL/specs/gl/glspec46.core.pdf)
- [Khronos glVertexAttribPointer规范源文件](https://github.com/KhronosGroup/OpenGL-Refpages/blob/main/gl4/glVertexAttribPointer.xml)
- [Khronos glDebugMessageCallback](https://registry.khronos.org/OpenGL-Refpages/gl4/html/glDebugMessageCallback.xhtml)
- [Fabian Giesen: A trip through the Graphics Pipeline](https://fgiesen.wordpress.com/2011/07/09/a-trip-through-the-graphics-pipeline-2011-index/) 从驱动与硬件角度说明顶点拉取器如何使用这些状态。
- [从零开始软光栅04.在MVP之后 | 裁剪、三角形光栅化与深度测试](https://zhuanlan.zhihu.com/p/574019773) 对照理解顶点来源确定后，属性如何进入裁剪与光栅化。
