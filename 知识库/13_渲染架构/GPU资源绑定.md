# GPU资源绑定

*[[00_知识库说明/知识地图#渲染资源与同步|渲染资源与同步专题]]　·　入门读 [[13_渲染架构/Render Pass与附件|渲染通道与附件]]*

画一张木桌时，顶点着色器需要相机和桌子的变换，片元着色器需要木纹贴图和采样器。**资源绑定**把着色器声明的读取位置与这次绘制使用的缓冲区间、纹理视图和采样器对应起来。在现代图形 API 里，这套对应关系不再藏在管线内部：DX12 用根签名与描述符堆，Vulkan 用描述符集合与管线布局，Metal 用 argument buffer，宿主必须自己把"哪个字节、哪张图像、哪个采样器"填进描述符，GPU 才找得到数据。

为了术语统一，下文把三类东西分开讲：**描述符**（Descriptor）是"怎么访问一份资源"的小结构，记录类型、视图和范围；**布局**（Layout）是描述符在一组里的编号、类型与阶段可见性约定，必须是着色器接口的镜像；**偏移**（Offset）则可能同时存在三份——描述符里的基础偏移、绑定时传入的动态偏移、以及相对内存对象的映射偏移，三者的原点不同，混用就是最常见的一类错读。

顺着实现往下推，材质已经上传、桌面却贴成石头的场景会依次穿过四个关节：

1. **布局与着色器接口对不上**：set 号、binding 号、数组长度、资源类型和允许阶段必须逐项核对，材质块声明成 uniform 却建成 storage buffer，地址再对也读不出正确结果。
2. **偏移加了两次或越界**：动态偏移与基础偏移相加，范围要同时满足设备对齐和"基础偏移 + 动态偏移 + range 不大于缓冲大小"，只查起点会漏掉尾部越界。
3. **三个原点打架**：缓冲绑定偏移、内存映射起点、记录偏移混在一起时，CPU 写对了地址、GPU 却读到另一条记录，非一致内存的刷新粒度还会把两帧写进同一块刷新区间。
4. **换材质就像换了一整套接口**：要么逐材质重建描述符集合，要么把纹理放进描述符数组、用索引选槽，后者还要处理页的不可变发布与三方引用回收。

下面从寻址与布局的约定开始。

## 寻址与布局

### API 暴露方式

| API | 主要对象 | 必须核对的条件 |
|---|---|---|
| Vulkan | descriptor set layout、descriptor set、pipeline layout | descriptor 类型、阶段范围、动态偏移和布局兼容 |
| D3D12 | root signature、descriptor heap、descriptor table | 根参数预算、堆寿命、视图与状态 |
| Metal | buffer/texture 绑定、argument buffer | 平台能力、资源使用声明和寿命 |

### 按访问和更新频率组织

一台相机画许多张桌子时，投影矩阵可以整段共用。木纹随材质更换，每张桌子的变换又各不相同。按更新频率分组，可以只改动这次绘制发生变化的部分。

一组材质参数可放进共享缓冲，以索引或动态偏移选择记录。Vulkan 动态 uniform/storage 描述符使用对应类型和设备对齐限制。D3D12 常用 CBV、root descriptor 或结构化缓冲索引实现动态参数寻址，其根签名模型与 Vulkan 动态偏移接口各自独立。

### 从着色器接口建立布局

这条 Vulkan 图形管线需要两个描述符集合。顶点着色器从 `set0/binding0` 读取相机参数。宿主为 set0 创建布局，声明一个 `UNIFORM_BUFFER`，允许 `VERTEX` 阶段访问。

片元着色器从 `set1/binding0` 读取材质参数，从 `set1/binding1` 采样纹理。宿主在 set1 的布局中依次声明一个 `UNIFORM_BUFFER_DYNAMIC` 和一个 `COMBINED_IMAGE_SAMPLER`，两项都允许 `FRAGMENT` 阶段访问。

创建管线布局时，按 set0、set1 的顺序传入两个集合布局。用着色器反射结果逐项核对集合号、绑定号、数组长度和资源类型。材质块在着色器里声明为 uniform，宿主选择动态描述符，绘制时就能指定记录偏移。

随后从能容纳这些类型与数量的描述符池分配集合，更新相机缓冲视图、材质缓冲视图和纹理采样视图。更新材质binding0时描述符基础偏移取0、range取80字节。bind调用绑定set1并传一项动态偏移，决定本次读取哪条80字节记录。这里着色器仍声明普通uniform块，动态寻址由描述符类型与绑定参数决定。把它误建为STORAGE_BUFFER，或将纹理写到binding0，即使传入正确地址也会因着色器解释方式错配而失效。

80字节记录也需要两端有相同字段布局。可用std140块包含一个列主序mat4和一个vec4，矩阵在偏移0占64字节，向量在偏移64占16字节。CPU端严格按这份反射布局逐字段核对偏移并填充数据，除确认总大小为80字节外还须校验成员对齐。矩阵上传转置与否沿两端列向量约定确定。偏移正确却矩阵主序相反，仍会得到合法读取下的错误变换。具体布局规则见[[03_Shader编程/Shader接口与数据流|Shader接口与数据流]]。

### 管线切换与兼容性

设管线P使用上述set1，管线Q却把set1/binding1改成采样图像数组，并另加独立sampler。即使两个布局都有binding1，它们的类型、数量与其他绑定不同，P的材质集合无法直接交给Q。为Q分配按Q布局创建的集合，更新其数组与sampler，再显式绑定。两套管线可以共享同一份底层图像资源，但描述符集合必须严格匹配各自管线布局的接口签名。

Vulkan 集合能否复用还取决于此前各集合的布局和推送常量范围。最容易排查的做法是切换管线时按新布局绑定所需集合，重新写入它会读取的推送常量。准备省略重绑时，逐集合核对兼容前缀和常量范围。即使布局兼容，仍要检查资源版本、访问状态和寿命。

布局问题解决后，剩下的就是数值问题：同一个缓冲里有多条记录时，究竟用哪条。

## 动态数据与索引

### Vulkan 动态 uniform 示例

缓冲记录按 `minUniformBufferOffsetAlignment` 对齐，每个帧使用独立的未完成区间。示例绑定已创建的descriptor set，基础偏移固定为0，bufferSize为实际缓冲字节数。宿主先验证记录大小不超过maxUniformBufferRange，并提供`<cstdint>`、`<limits>`、`<stdexcept>`及Vulkan头文件。所有偏移和长度以字节计。参数无效时在记录绑定命令前报告错误。

*验证材质常量偏移并绑定动态描述符（C++ 片段）*

```cpp
// @title: 动态 uniform 绑定前校验 | 乘加溢出、对齐与范围三道闸
VkDeviceSize alignment = limits.minUniformBufferOffsetAlignment;
VkDeviceSize recordSize = sizeof(MaterialConstants);
const VkDeviceSize maxSize = std::numeric_limits<VkDeviceSize>::max();
if (alignment == 0 || recordSize == 0 ||
    recordSize > maxSize - (alignment - 1))
    throw std::invalid_argument("invalid record size or alignment");
VkDeviceSize stride = ((recordSize + alignment - 1) / alignment) * alignment;
if (frameBase % alignment != 0 || frameBase > bufferSize ||
    materialIndex > (maxSize - frameBase) / stride)
    throw std::out_of_range("material address overflow");
VkDeviceSize offset = frameBase + materialIndex * stride;
if (offset > UINT32_MAX || offset > bufferSize ||
    recordSize > bufferSize - offset)
    throw std::out_of_range("material range exceeds buffer");
uint32_t dynamicOffset = static_cast<uint32_t>(offset);
vkCmdBindDescriptorSets(commandBuffer,
    VK_PIPELINE_BIND_POINT_GRAPHICS,
    pipelineLayout, materialSetIndex,
    1, &materialSet,
    1, &dynamicOffset);
```

绑定时的动态偏移与描述符中保存的基础偏移相加。范围需在实际缓冲内，描述符类型需为动态缓冲，offset 数量和顺序由布局决定。设备限制应查询，256 字节仅是部分场景的常见值。

例如记录大小 80 字节、设备要求 256 字节对齐，步长取 256。第 3 条记录偏移为 768 字节。描述符基础偏移若已包含 `frameBase`，动态偏移就只加记录内偏移，否则帧基址会加两次。绑定范围需同时满足对齐约束与“基础偏移 + 动态偏移 + range ≤ 缓冲大小”边界检查，两项条件均成立才保证地址有效。

CPU 等上一次使用该帧区间的 GPU 工作完成，再把材质记录复制到缓冲内偏移 `frameBase+materialIndex*stride` 处。提交前要完成宿主写入与队列提交之间的同步。非一致映射内存还需按设备的 `nonCoherentAtomSize` 向外对齐刷新范围并刷新。

绑定时让 `range` 覆盖一条记录。基础偏移为 0 时，动态偏移包含帧基址和记录偏移。若描述符已保存帧基址，动态偏移只传 `materialIndex*stride`。提交后保持该区间只读，等队列达到对应完成值再复用，详见 [[13_渲染架构/GPU资源生命周期|GPU 资源的生命周期]] 和 [[13_渲染架构/GPU同步与屏障|GPU同步与屏障]]。

每帧预留 4096 字节，第二个帧区间里下标为 3 的记录从 `4096+3*256=4864` 开始。描述符基础偏移为零、范围为 80 时，GPU 读取 `[4864,4944)`。若基础偏移也加上 4096，就把帧起点加了两次。地址正确仍读到旧内容时，再检查非一致内存的刷新。

将描述符的基础偏移改为 256，设备要求 256 字节对齐，每条记录有效载荷 80 字节，描述符的 `range` 也设成 80。第 3 条记录的下标为 2，动态偏移为 `2×256 = 512`。两项相加后实际读取 `[768,848)`。缓冲若只有 832 字节，虽然起点合法，最后 16 字节仍会越界。

绑定时传 512 就够了。若把已加过基础偏移的 768 再传进去，有效起点会落在 1024。检查抓帧中的描述符时把基础偏移、动态偏移、范围分三列记下，才能区分重复加偏移和分配过小。

### 缓冲偏移与映射偏移

描述符寻址相对缓冲开头，内存刷新相对`VkDeviceMemory`开头，CPU指针则相对映射起点。这三个原点必须先对齐。设缓冲绑定在内存对象的字节偏移B，映射从内存偏移M开始，记录在缓冲内的偏移为O，则CPU写入地址是`mappedPointer+(B+O-M)`。刷新使用内存偏移`B+O`，描述符仍使用缓冲偏移O。把B再次加到描述符里，会把GPU读址推向另一份记录。

例如B=8192、M=4096、O=4864，CPU指针偏移为8960，内存写入区间为`[13056,13136)`，描述符读取的缓冲区间仍为`[4864,4944)`。非一致原子大小若为256字节，刷新区间扩为`[13056,13312)`。分配器保证扩张区间处于映射内。到内存分配末尾的范围按API允许的末尾规则处理，不能越界刷新。

两帧写入的记录没有重叠，为什么刷新时还会冲突？假设缓冲绑定偏移 `B=128`，非一致内存的刷新粒度为 256 字节。即使帧边界 `frameBase=256`，它在内存中也位于 `128+256=384`，正好落在 `[256,512)` 中间。CPU 刷新这一整块时，GPU 可能还在读上一帧占用的部分。

分配器先让 B 同时满足缓冲绑定和非一致内存的对齐要求，再将帧起点和预留容量向上取整到动态缓冲对齐量与刷新粒度的公倍数。也可以直接按内存偏移为每帧预留完整的刷新区间。

检查 GPU 还在使用哪些内存时，要计入刷新范围向外扩展的部分。同一帧的多条记录可以共用一个刷新区间，前提是全部写完后统一刷新，再提交命令。

### 小参数与推送常量

Vulkan push constants 把少量值记录在命令里，适合对象索引与标志。Vulkan 1.0 核心保证至少 128 字节，实际容量查询 `maxPushConstantsSize`。范围、阶段和管线布局需要匹配。

D3D12 root constants 受根签名 DWORD 预算约束，Metal 采用其绑定模型。小参数通道可减少缓冲更新，但实际延迟和驱动开销仍需测量。

### 描述符数组与材质索引

动态偏移解决同一缓冲中选择哪条记录，纹理选择仍由逐材质集合的CPU绑定调用决定。材质种类很多时，可以把纹理放进同一个描述符数组，让材质记录保存数组下标。下面固定采用Vulkan 1.2、GLSL 4.50和容量64的数组，将创建端与着色器接口对应起来。容量由同一配置生成到宿主与着色器。

set0/binding0仍保存相机uniform。新的set1包含四个绑定，并配合8字节推送常量传递索引。

- `set1/binding0`　对象表 `STORAGE_BUFFER`（数量 1，顶点阶段），采用 `std430` 的 `mat4` 数组，步长 64 字节。
- `set1/binding1`　材质表 `STORAGE_BUFFER`（数量 1，片元阶段），采用 `uvec4` 数组，步长 16 字节，`x` 保存纹理下标，其余分量预留。
- `set1/binding2`　采样图像数组 `SAMPLED_IMAGE`（数量 64，片元阶段）。
- `set1/binding3`　独立采样器 `SAMPLER`（数量 1，片元阶段）。
- `push_constant`　偏移 0、大小 8 字节、`VERTEX|FRAGMENT`，两个 `uint` 分别为对象下标与材质下标，宿主按反射逐项核对偏移。

这条 Vulkan 1.2 管线允许同一组片元使用不同的纹理下标。按 [索引能力](https://docs.vulkan.org/guide/latest/extensions/VK_EXT_descriptor_indexing.html) 的要求，在创建设备前查询 `shaderSampledImageArrayNonUniformIndexing`，创建时启用它。

核对每个着色阶段和整个管线布局允许的采样图像、采样器、存储缓冲及资源总数。着色器和集合布局都声明 64 槽，数组长度的设置见 [Vulkan描述符数组](https://docs.vulkan.org/guide/latest/descriptor_arrays.html)。

固定长度的数组无需启用 `runtimeDescriptorArray` 或可变描述符数量。发布前为每个槽写入有效视图，发布后保持集合只读，也就无需部分绑定和绑定后更新。

设备缺少所需能力或容量不足时，改用前面的逐材质集合管线。为它单独创建匹配的布局，保留相同的纹理和材质参数，按材质排序后逐次绑定。

每个不可变页分配一个set1，按以下约定完成池预留与描述符写入。

- **池容量预留**　按同时存活的页数P预留2P个STORAGE_BUFFER、64P个SAMPLED_IMAGE、P个SAMPLER，以及P个集合。
- **整页写入与布局边界**　对binding2的VkWriteDescriptorSet设置dstArrayElement=0、descriptorCount=64，并提供64项图像视图和实际消费布局。未加载项填回退图像。binding3单独写sampler，对象表与材质表分别写各自缓冲范围。记录时绑定同一页的set1。图像的上传完成等待和布局转换仍按后文快照依赖执行，写入描述符的SHADER_READ_ONLY_OPTIMAL仅声明着色器消费时的预期布局，实际布局转换仍由命令列表中的图像屏障完成。

以下为两个阶段的接口片段，宿主将相机块与网格输入接入顶点入口。

*用绘制索引选择模型矩阵（GLSL 片段）*

```glsl
// @title: 顶点阶段取对象矩阵 | 推送常量给出对象下标
// 对象数组按 std430 布局。
// 顶点阶段
// 矩阵索引必须落在已上传的范围内。
layout(set=1,binding=0,std430) readonly buffer Objects {
    // 推送常量由宿主在绘制前设置。
    mat4 model[];
};
// 两个索引分别选择对象与材质。
layout(push_constant) uniform Draw { uint objectIndex; uint materialIndex; } draw;
// 顶点入口另行提供位置和相机矩阵。
// gl_Position = viewProjection * model[draw.objectIndex] * vec4(position,1);
```

片元阶段使用绘制参数中的材质索引选择纹理。索引要对应本次绘制绑定的描述符数组。

*根据材质索引从描述符数组采样纹理（GLSL 片段）*

```glsl
// @title: 片元阶段按材质下标采样 | 64 槽数组 + nonuniformEXT
// 片元阶段
#extension GL_EXT_nonuniform_qualifier : require
layout(set=1,binding=1,std430) readonly buffer Materials { uvec4 material[]; };
layout(set=1,binding=2) uniform texture2D images[64];
layout(set=1,binding=3) uniform sampler imageSampler;
layout(push_constant) uniform Draw { uint objectIndex; uint materialIndex; } draw;
vec4 ReadBaseColor(vec2 uv) {
    uint slot = material[draw.materialIndex].x;
    return texture(sampler2D(images[nonuniformEXT(slot)],imageSampler),uv);
}
```

宿主在绘制前检查对象和材质下标小于对应表长度，材质记录的slot小于64。示例每Draw固定材质下标。非一致索引能力与标记使后续扩展为逐实例或逐片元材质选择时仍有明确接口。若一帧需要超过64种纹理，把绘制按页分组，每页配套生成局部材质表并在页切换时重绑。CPU资源ID保持全局身份，着色器只消费当前页内下标。页分组减少了可共享批次，容量扩大又增加描述符占用，二者由实际材质集合决定。

### 资源索引的生产与发布

索引首先来自CPU资源注册表。表项保存资源ID、资源版本号、描述符槽位、加载状态和强引用。材质计划保存资源ID，在生成渲染快照时解析成有效槽位。未就绪纹理指向永久有效的回退槽位0，着色器不会拿尚未分配的槽位猜测资源是否可用。索引范围由实际数组容量检查，空洞也写合法回退描述符，保持前述64项布局全部有效。

纹理 B 加载后，先创建兼容的图像与视图，发起数据上传。旧快照可能还在录制命令，已发布的描述符页要保持不变。另建尚无录制任务引用的集合或堆页，把 B 的描述符写到新页的槽位 8。

只写槽位 8 会让其他材质贴错图。它们保存的下标在新页上可能指向空槽或另一张纹理。可以根据 CPU 保存的视图信息重建整页，沿用原来的槽位分配。若重排槽位，就要同步重建材质索引表。未使用的槽位也要填入回退视图。

整页写好后停止修改，在 B 的材质记录中保存 `textureIndex=8` 和所属页的标识。描述符告诉着色器去哪里取纹理。为保证取到的像素已上传，还要在快照里记录上传完成信号，让使用 B 的队列在采样前等待该信号。

从对象索引和材质索引分别出发，沿材质记录找到描述符页。再看已发布快照、正在录制的命令和已提交工作各自何时释放引用。

```mermaid
flowchart LR
    Reg["CPU 资源注册表\n(资源 ID / 代次 / 加载状态)"]
    Snap["不可变渲染快照发布\n(对象表 + 材质表 + 64 槽不可变页 + 上传依赖)"]
    PC["Push Constant (8B)\n(objectIndex, materialIndex)"]
    ObjT["set1/binding0 对象表\n(std430 mat4 变换)"]
    MatT["set1/binding1 材质表\n(读取 textureIndex)"]
    DescP["set1/binding2 描述符页\n(64 槽采样图像数组, nonuniformEXT 索引)"]
    Retain["三方引用存活检查\n(发布引用 / 录制保留令牌 / 队列完成值)"]
    Free["三者均归零后回收\n(释放旧描述符页与纹理)"]

    Reg -->|"校验整页读取集合一致"| Snap
    Snap -->|"录制期绑定同一页与版本表"| PC
    PC -->|"objectIndex"| ObjT
    PC -->|"materialIndex"| MatT
    MatT -->|"slot (0..63)"| DescP
    Snap -->|"发布引用与令牌交接"| Retain
    Retain -->|"所有消费队列 Fence 达标"| Free
```

*图 1　对象表与材质表随描述符页一起发布，页面回收受录制引用及队列完成值约束。*

后台生成快照时，任务固定整页读取集合，所有被引用资源的ID、期望内容哈希与请求代次，全部材质记录和对象表的目标版本，以及布局、设备和资源集合代次。空槽的回退选择也来自这份集合，新增或移除材质会改变集合代次。注册表、材质目标和快照发布通过同一发布入口排序。入口比较整个读取集合仍符合当前目标，再共同切换对象表、材质表和描述符页。细粒度版本不便维护时，用整份渲染输入快照代次作保守比较。

若B版本1的上传晚于版本2完成，或B仍未变而同页的A已经热更新，旧页可以结清自己的GPU工作，但退出当前快照竞争。未发布页同样按录制引用与上传完成条件退休，确保仍在GPU写入阶段的图像在传输结束前保持存活。已发布旧快照保持不可变，已有绘制继续消费它。是否成为新快照与旧绘制是否仍可使用是两个判断。

CPU在快照发布锁内把新材质记录、描述符页、资源引用和上传依赖一起发布。录制者先取得这一整份不可变快照，再写绘制命令。它绑定快照所属的页，上传同版本的材质表，并把对象索引与材质索引交给着色器。若页A的槽位8为红、页B的槽位8为蓝，来自页A的记录须与页A配套绑定，单独保存整数8会丢失跨页版本关联。需要按设备能力在已绑定页内更新时，另按update-after-bind等规则设计，本条基线通过页不可变避免在途修改。

例如绘制参数中偏移 0 的对象索引 12 用来取变换矩阵，偏移 4 的材质索引 3 用来查材质表。材质记录给出 `textureIndex=8`，着色器才去当前描述符页取第 8 号槽。若旧页的这个槽指向木纹，新页却指向石材，把旧材质表和新页一起绑定就会贴错图，所有下标仍然合法。

### 录制引用、提交与回收

资源从快照发布开始就可能被命令使用，回收条件必须覆盖尚未提交的录制。这复用[[13_渲染架构/GPU资源生命周期|GPU 资源的生命周期]]的保留、提交、完成三态，绑定层再把描述符页、材质版本与纹理绑定成同一个保留单位。资源管理器为每份快照保存发布引用，录制任务在同一锁内取得保留令牌，令牌持有材质表、描述符页、纹理及上传区间。发布新快照只释放旧快照的发布引用。旧录制令牌仍保持旧页和旧纹理存活。

假设旧页槽位7指向A，录制线程R已取得旧快照，但尚未提交。CPU发布B后，图形队列当前完成值已经追上所有已提交工作，也不能回收A，因为R仍可能提交引用7的命令。回收器必须确认以下三类引用全部归零，才释放页或资源（槽位随所属页一起回收，页内局部复用需要同样证明没有任何旧记录可达该槽位）。

- **发布引用**　当前全局快照已切换至新版本，旧快照发布引用释放。
- **录制保留令牌**　所有持有旧快照的录制任务已移交提交记录或完成取消清理。
- **队列在途引用**　所有消费队列的提交记录对应的完成值均已达标。

提交协调器把R的令牌移交给提交记录，整个交接期间至少有一方持有。成功提交并登记完成值之后，提交记录接替录制任务保留引用。多队列访问保存各队列最后值，或使用覆盖全部访问的汇合完成值。GPU完成后释放提交引用，才可能满足回收条件。提交后若Signal失败，仍须保持提交引用并进入设备故障处理路径，防止在GPU可能已消费命令时将其按“未提交”误释放，详见[[13_渲染架构/Command Buffer与帧提交|Command Buffer与帧提交]]。

取消录制则先让所有记录任务停止并确认该列表永远不会再提交，再丢弃命令并释放录制令牌。取消与提交竞争时，由同一个状态锁把Recorded原子转为Submitting或Cancelled。取消看到Submitting就交给提交路径完成回收。工作线程尚在读取快照时只设置取消请求，待读取彻底结束后再释放令牌。这样首次录制、延迟提交、取消与设备故障都有对应的持有者。

设备重建后，旧页和新页的槽位 8 可能指向完全不同的资源。每份快照和提交令牌都记录设备代次。提交和关闭共用一把锁，只有设备处于 `Running` 且代次匹配时，协调器才在锁内将批次改为 `Submitting`，登记到该设备已接受的批次中。

设备转入 `Closing` 后停止接收新批次。已接受的批次一直持有原设备引用，即使全局设备指针已切换，仍由原设备完成提交或处理故障。尚未被接受的旧录制结果只能取消并清理。故障处理期间单独保留旧设备上仍在使用的资源，队列完成值只在同一设备代次内比较。

新设备根据 CPU 保存的资源 ID 和资产内容重建图像、描述符和材质表，等相关上传完成后再发布整份快照。旧设备上的在途引用由故障路径隔离，完成值不能跨设备代次比较。

下面的参考实现演示不可变绑定快照的设备代次校验、录制令牌向提交记录的安全交接以及三方引用回收判定（输入 `activeDeviceGen` 与 `batch.deviceGen` 为单调递增设备代次，`submitFence` 与 `completedFence` 为队列单调递增完成值，所有状态变更均须在设备提交锁内执行，提交后若 Signal 失败则转入设备故障路径保持引用存活）。

*记录绑定快照与录制批次的持有关系（C++ 片段）*

```cpp
// @title: 快照与批次的持有结构 | 设备代次 + 录制令牌 + 在途完成值
enum class BatchState { Recorded, Submitting, Cancelled };

struct BindingSnapshot {
    uint64_t deviceGen       = 0;
    uint32_t recordingTokens = 0; // 尚未移交提交或取消的录制任务数
    uint64_t lastSubmitFence = 0; // 所有消费提交中的最大完成值
    bool     isPublished     = true;
};

struct RecordedBatch {
    BindingSnapshot* snapshot  = nullptr;
    uint64_t         deviceGen = 0;
    BatchState       state     = BatchState::Recorded;
};
```

提交前，在设备锁内检查设备代次和批次状态。提交完成值登记后，才允许减少录制引用。

*移交快照引用并判断能否回收（C++ 片段）*

```cpp
// @title: 交接与回收判定 | 先登记完成值，再扣录制令牌，避免无持有者窗口
bool TryTransitionToSubmit(RecordedBatch& batch, uint64_t activeDeviceGen, bool deviceRunning)
{
    // 须在设备状态锁内调用：校验设备状态与代次后再完成状态切换
    if (!deviceRunning || batch.deviceGen != activeDeviceGen) return false;
    if (batch.state != BatchState::Recorded) return false;
    batch.state = BatchState::Submitting;
    return true;
}

void CompleteSubmitHandoff(RecordedBatch& batch, uint64_t submitFence)
{
    // 交接顺序：先登记在途完成值，再扣减录制令牌，避免出现无持有者窗口
    if (submitFence > batch.snapshot->lastSubmitFence)
        batch.snapshot->lastSubmitFence = submitFence;
    batch.snapshot->recordingTokens -= 1;
}

bool CanReclaimSnapshot(const BindingSnapshot& snap, uint64_t completedFence)
{
    return !snap.isPublished && snap.recordingTokens == 0 && snap.lastSubmitFence <= completedFence;
}
```

## 绑定成本

100次绘制若共用一页，逐材质方案可能重复绑定100次，数组方案只在页切换时绑定并逐Draw写索引。对象变换和材质值仍需要上传。只改变颜色时重建参数版本，替换纹理时重建描述符页及其索引表，改变静态关键字则选择另一PSO。三种更新分别计数，才能知道节省的是绑定调用还是实际工作。

大量不相干的纹理访问会降低局部性。材质排序仍可能有价值。更新仍在使用的描述符需遵守 API 的 update-after-bind、堆和可见性限制。

## 验证方法

- 以高对比纹理给每个索引编号，批量切换材质，观察是否串读。
- 把 GPU 人为延迟，快速销毁并重建材质，检查描述符是否等完成后才复用。
- 记录每帧描述符更新数、绑定调用数和上传字节，比较分组前后 CPU 时间。
- 使用不同设备对齐要求构建参数表，并检查范围和偏移验证消息。

[宿主检查](../examples/remaining_review/verify.py) 用 Clang 和 C++17 编译动态偏移片段。8 类边界用例覆盖乘加溢出、对齐、32 位偏移及记录完整范围。Vulkan 类型与绑定函数使用桩，设备上的描述符可见性仍需通过实际绘制检查。

**试一试**　描述符基础偏移已经是 0，记录大小 80 字节、对齐 256 字节，下标为 3 的记录，动态偏移该传多少？

> [!question]- 展开看推理
> 传 `3×256 = 768`。若描述符里已经把帧基址写进基础偏移，动态偏移就只能加 `materialIndex*stride`，否则帧起点会被加两次，GPU 读到另一条记录。

## 相关主题

**接着读**　[[13_渲染架构/GPU资源生命周期|GPU 资源生命周期]]　·　[[00_知识库说明/知识地图#渲染资源与同步|回到专题自测]]

- [[13_渲染架构/GPU资源生命周期|GPU 资源的生命周期]]
- [[26_GPU驱动与虚拟几何/GPU-Driven Rendering|GPU-Driven Rendering]]
- [[03_Shader编程/Shader接口与数据流|Shader接口与数据流]]

## 参考资料

- [Vulkan vkCmdBindDescriptorSets](https://docs.vulkan.org/refpages/latest/refpages/source/vkCmdBindDescriptorSets.html)　动态偏移采用32位整数，满足设备对齐，最终偏移加范围受缓冲大小约束。

- [Vulkan VkMappedMemoryRange](https://docs.vulkan.org/refpages/latest/refpages/source/VkMappedMemoryRange.html)　刷新偏移相对内存对象，范围受映射与非一致原子对齐约束。
- [Vulkan Resource Descriptors](https://docs.vulkan.org/spec/latest/chapters/descriptorsets.html)。
- [D3D12 Root Signatures](https://learn.microsoft.com/en-us/windows/win32/direct3d12/root-signatures)。
- [NonUniformResourceIndex](https://learn.microsoft.com/en-us/windows/win32/direct3d12/resource-binding-in-hlsl)，动态索引与资源绑定。
- [理解 FrameGraph](https://zhuanlan.zhihu.com/p/639001043)　资源句柄与描述符绑定在声明式图里的组织方式。
