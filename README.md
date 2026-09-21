# BlockBlend

Blender ↔ Blockbench 同步插件。

打开另一个 `.blend` 后同步会暂停，需重新点「开启」，避免跨文件误推。

面板入口已简化：未导入时只显示「导入模型与动画」；已有模型时显示确认后自动同步状态和「暂停 / 开始同步」。动画无需再次单独导入。手动完整推送、仅导入动画、另导入一套模型和网格工具放在默认折叠的「更多操作」。重复导入会新增对象，不是刷新或替换当前模型。

当前主工作流：从 Blockbench 拉取模型，在 Blender 编辑 cube、骨架与动画，**确认操作后**增量推回 Blockbench。拖动过程不发送几何/关键帧中间态，取消操作不改变对端。BB→BL 保持手动拉取。

2026-09-12：修复定时器重复注册、重试绕过确认门控、嵌套骨骼坐标、动画 rest/subframe/多圈旋转与重载身份映射。完整结论与边界见 [同步审计与验证记录](docs/specs/2026-09-12-confirm-sync-audit.md)。

2026-09-20：多模型场景增加可保存的「活动模型」选择。新导入的 armature 自动成为活动模型；完整序列化、Pose Preview 和动画面板共用同一选择，避免对象列表顺序变化导致推送错误模型。

**当前同步架构（2026-09-03 调整）**：**核心 = BL→BB 编辑完成增量推送**（depsgraph 监听 → 防抖 → POST /sync 增量，含几何与动画关键帧，**插帧自动推**）+ **可见性同步（按 H 隐藏/显示自动同步，也是核心行为，用户 2026-09-03 澄清）** + **BB→BL 手动**（在 Blender 点「同步到 Blender」才拉取）。**实验性实时附加项（2026-09-03，默认关）**：只有模式跟随（Pose Mode ↔ BB 动画模式自动切换），在偏好设置单独开启；核心的编辑完成增量推送与可见性同步不受影响。BB 端不自动推回，消除双向回声死循环。**纹理位图随 BB→BL 同步传输**（2026-08-18 起；拉取即应用，2026-08-21）。**动画同步双体系 BL→BB**（2026-08-23 起 mcblend/armature 场景也推送 pose bone 动画，见下）；**BB→BL 动画导入现役**（2026-09-06 S2/S3 起：拉取/「同步到 Blender」首导入即携带 payload animations → armature 动作库，另有面板「从 Blockbench 导入动画」受控按钮；loop hold 三态、2dp pre/post、Molang 表达式帧与动画级字段经 action sidecar `blockblend_kf` 原样保留并回推，见下与 CLAUDE.md 动画段）。

## 架构

```
BL (add-on)                    BB (plugin)
  depsgraph 监听                 HTTP server（:32456）
  ├─ 防抖（编辑中重置）           ├─ onSync：应用 BL 推送（核心方向）
  ├─ serialize_mc_scene           ├─ onSnapshot：响应手动拉取
  ├─ 模式轮询（Pose↔Object）      └─ onMode：切动画/编辑模式
  │   └─ 实验性（默认关）         （模式跟随为实验性附加项）
  └─ POST /sync → BB :32456            ▲
                                        │ GET /snapshot（「同步到 Blender」按钮）
                                   手动拉取 → payload_to_geometry → jsonimport（mcblend 构建）
```

- **BL→BB 核心**：Blender 编辑（depsgraph）→ 80ms 静默（偏好可调）→ 增量/全量 POST /sync → Blockbench apply。**单向**，BB 不自动推回。**动画关键帧在插帧时自动推送**（同一链路）。
- **可见性同步（核心）**：按 H 隐藏/显示不产生 depsgraph 事件，`_on_vis_poll` 轮询补盲区，变化走增量链路（只 upsert 该对象，不推全量）。不受实验性开关影响。
- **实验性实时附加项（默认关）**：模式跟随（Pose Mode ↔ BB 动画/编辑模式轮询）。关闭时不自动跟随（需要时在 BB 手动切模式，动画关键帧数据照常同步）。
- **BB→BL 手动**：Blender 点「同步到 Blender」→ GET /snapshot 拉取 Blockbench 全量工程 → mcblend 式导入进当前场景（BB 为权威源）。这是 BB→BL 的唯一通道。**注意：这是「导入」不是「合并」**——每次拉取新建一套对象（armature + cube），不查重、不删除既有对象（2026-08-19 迁移后的语义；旧 apply_snapshot 的按 id 合并/差集删除已不用于拉取）。
- 全量快照 + 按 id diff：无状态、无漂移、易调试。
- **坐标映射分两套**：拉取/JSON 导入走 **mcblend 语义 `[x,z,y]/16` 不翻 X**（与 Blockbench 显示一致，2026-08-19 定）；旧 apply_snapshot 同步路径（已不用于拉取）是 `[-x,z,y]` 翻 X（X 翻号 + swap，Blender 右手系 Z-up → Blockbench 右手系 Y-up）。两者差一个 X 镜像，不可混用。详见 CLAUDE.md 坐标系段。
- 动画同步（BL→BB）：双体系。旧 Empty 体系（二期）：Empty 动画（`action` + `fcurves`）采样式导出；**mcblend/armature 体系（2026-08-23，F3）**：pose bone 动画（fcurve data_path `pose.bones["名"].rotation_euler/location/scale`）→ keyframe delta，局部旋转用 `M_parent⁻¹ @ M_self`（父动画相消）、rest 用静态 matrix_local/head_local；插值 LINEAR→linear / CONSTANT→step；BEZIER、四元数与多圈旋转按场景帧率采样为 linear（保留原始子帧）；时间模式/播放范围/loop 两体系一致；动画 id = `action.blockblend_id`（改名稳定）。**BB→BL 动画导入（2026-09-06）**：受控按钮/首导入携带 animations → armature 动作库；loop hold 三态、2dp pre/post、Molang 表达式帧与动画级字段（anim_time_update 等）原样保留并回推（S2/S3，见 CLAUDE.md 动画段）。

## 安装

### Blockbench 插件

1. 构建（首次或更新后）：
   ```bash
   cd blockbench_plugin
   npm install
   node build.mjs
   ```
   生成 `dist/blockblend.js`。
2. 打开 Blockbench desktop → File → Plugins → Load Plugin from File → 选 `blockbench_plugin/dist/blockblend.js`。
3. 打开/新建一个工程（任意格式：Bedrock、Generic Model 等均可；2026-08-16 起不再要求 Bedrock）。状态栏会提示「BlockBlend 监听 :32456」。

### Blender add-on

1. 把 `blender_addon/` 目录放入 Blender 的 addons 目录（macOS：`~/Library/Application Support/Blender/<版本>/scripts/addons/`），**推荐用软链直接指向仓库**（改完代码在 Blender 里刷新即生效，无需拷贝）：
   ```bash
   ln -s /path/to/blockblend/blender_addon ~/Library/Application\ Support/Blender/<版本>/scripts/addons/
   ```
   或使用 VSCode 的 Blender 扩展开发模式直接链接仓库目录。
2. Blender → Edit → Preferences → Add-ons → 找到 BlockBlend → 勾选启用。
3. N 面板（右侧侧栏）出现「BlockBlend」标签页。

## 使用

1. 两端都打开并加载插件。
*2. Blender N 面板 BlockBlend：点「开启」（端口/缩放/防抖在 偏好设置 > Add-ons > BlockBlend；默认端口 32456 需与 Blockbench 一致）。
3. 在 Blender 点「同步到 Blender」导入 Blockbench 模型，编辑导入的 cube 或 armature；可复制 cube、新增/重命名骨骼。绑定到这套 armature 的骨骼上的新 Blender mesh 会作为 poly mesh 同步；未绑定骨骼的任意新建 mesh/Empty 不会自动加入。
4. 拖动、旋转、缩放、增删、重命名——操作确认后（默认再防抖 80ms，偏好可调）自动同步到 Blockbench。
5. **Blender 原生功能同步（旧 Empty 与 mcblend/armature）**：在 Blender 里给 cube 展 UV（UV 编辑器）或指定材质（材质属性面板）→ 同步后 Blockbench 对应面的 UV 与纹理名跟随；多材质槽可表达面级纹理，单材质对象仍保留 Blockbench 原有面贴图；按 H 隐藏对象 → Blockbench 里该 cube 变为不可见；选中 mesh 在 N 面板设 inflate（外扩像素数，做盔甲层/外套层）→ Blockbench 生效。mcblend/armature 严格 cube 现在会从当前 UV 层反推六面 UV/rotation；无法识别的非盒子、扭曲 UV 或缺少纹理尺寸时返回 `uv:null`，Blockbench 保留原面数据。poly mesh 的 UV 从当前 Blender UV 层读取。已导入 cube 被改成非盒子网格（球/圆柱/细分过的）不会被近似成错误 UV；「吸附像素网格」可一键消除小数尺寸。
6. **动画同步（BL → BB，双体系）**：Empty 体系给 Empty 插关键帧；**mcblend 体系（2026-08-23）**：给 armature 骨骼（Pose Mode 选中 bone → 按 I 插 rotation/location/scale）→ Blockbench 出现同名 Animation（keyframe delta 相对骨骼 rest）。**动画编辑同步**：Pose Mode 编辑姿势后按 I 插关键帧，或在曲线编辑器确认关键帧修改 → Blockbench 更新动画数据。未插帧姿势和播放头的实时预览已停用。**BB→BL 动画导入**（2026-09-06 起：首导入携带 animations + 面板「从 Blockbench 导入动画」按钮）——BB 动画进 armature 动作库，loop hold 三态/2dp pre-post/Molang 表达式帧与动画级字段原样保留，可点选编辑并回推（S2/S3）。
7. **BB → Blender（手动）**：在 Blockbench 中建好/改好工程（增删 cube/bone、改 pivot/UV），**到 Blender 点「同步到 Blender」**拉取导入进当前场景（BB→BL 唯一通道，不再是自动推送）。**语义 = mcblend 式导入**：bone → armature 骨骼、cube → Mesh（armature 骨骼 + keep-transform parenting、SPHERE bone 表示、带纹理的 cube 还原每面 UV 层与材质名，enabled=false 的面跳过，负尺寸面翻转）。默认每次拉取新建一套对象；面板勾选「拉取时替换活动模型」后，会只删除当前活动的 BlockBlend 模型再导入，用户对象和其它模型不受影响。拉取后自动保持在线，Blender 编辑确认后增量同步回 BB（bone/cube id 沿 payload 透传，serialize_mc 输出与拉取一致的 id，BB 端反查不复制）。

### 面板控件

- **开始同步 / 暂停**：核心同步开关（编辑完成增量推送，几何 + 动画关键帧）。「开启」= 启动同步并立即推送一次全量快照，之后编辑完成后自动增量推送（BL → BB 80ms 静默，偏好可调），**插帧自动推动画关键帧**；已开启时主面板只显示「暂停」；手动完整对齐在「更多操作」中。「停止」= 取消排队推送与重试、不再响应场景变更；BB→BL 手动拉取与「推送到 Blockbench」手动推送不受影响；未开启时置灰。面板会提示实验性实时同步的开关状态。
- **导入模型与动画 / 更多操作**：手动同步方向对。**同步到 Blender**：从 Blockbench 拉取整个工程导入进当前场景（每次新建一套对象，不查重；这是 BB→BL 的唯一通道，Blockbench 为权威源）。**与导入 JSON 共用同一套构建算法**（mcblend 原版：armature 骨骼 + keep-transform parenting、SPHERE bone、UV/材质）。**modal 分块导入（2026-08-21）**：网络拉取在后台线程、bpy 构建在主线程分块执行（每 tick 一块），导入期间视口/面板照常响应、状态栏显示进度、ESC 可取消（已建对象清理干净）、完成后整个导入为单步撤销。导入期间自动挂起 BL→BB 推送，不会把半成品场景推给 Blockbench。**推送到 Blockbench**：手动完整对齐当前几何与动画，不依赖自动同步开关；若已有发送或模态编辑正在进行，会排队到其结束后执行。动画库操作仍走增量数据同步。
- **导入 JSON 模型（File > Import > BlockBlend，2026-08-23 起不在 N 面板）**：从 .bbmodel / Bedrock geometry json 离线导入（不连 BB，不开启实时同步；若已开启先停止）。与「同步到 Blender」同为 modal 分块执行（UI 不卡死、ESC 取消、单步撤销）。
- **模式跟随（2026-08-22；2026-09-03 起为实验性实时附加项，默认关）**：Blender 进入 **Pose Mode** → Blockbench 自动切到**动画模式**；切回 Object/其它 → 切回**编辑模式**。常驻轻量轮询（每 0.25s），在同步开启且「实验性:实时同步附加项」偏好开启时生效；关闭时不自动跟随（需要时在 BB 手动切模式，动画关键帧数据照常同步）。模式切换是控制消息（`POST /mode`），失败只记日志不重试。依赖新版 Blockbench 插件（含 `/mode` 路由；旧插件忽略）。
- **状态框**：「已连接 / 未连接」+ 上次同步时间；失败时显示详细错误（HTTP 错误码 / 连接失败原因）；动画警告（如「N 个 mesh 动画未同步」）也在此显示。
- **对象 ID 自动管理**：无需手动指定。mcblend 体系下每个对象按**名字哈希**生成稳定 id（`serialize_mc._stable_id`）；从 BB 拉取导入的对象沿用 payload 里的原始 id（存在 `blockblend_bb.id`），推回 BB 时 BB 端按 id 反查命中、不会复制。两端按 id 增删改，不会因重开文件产生重复节点。
- **吸附像素网格**：把选中对象（未选中则全场景 mesh）的位置与尺寸吸附到 Bedrock 像素网格（步长 1/缩放系数），消除 0.37 这类小数尺寸。会把某个分量吸附成 0 的情况保留原值，不会把对象压成平面。小数尺寸在 Bedrock 里是合法的（不强制取整），这个按钮只在你想要整数像素时用。
- **cube 属性（选中 mesh 时显示）**：**inflate**（Bedrock 沿法线整体外扩的像素数，做盔甲层/外套层用；存对象自定义属性，随 .blend 保存）与**隐藏**开关（Blender 里隐藏 → Blockbench 里同步为不可见）。

### 偏好设置（Preferences > Add-ons > BlockBlend）

- **端口**：HTTP 端口，需与 Blockbench 插件一致，默认 32456。
- **缩放**：Blender unit → block 比例，默认 16.0（1 Blender unit = 16px = 1 格）。
- **防抖(ms)**：操作后等待多久再推送，默认 80。
- **实验性:实时同步附加项**：默认关。开启后启用实时附加同步——模式跟随（Blender Pose Mode ↔ Blockbench 动画模式自动切换）。核心的编辑完成增量推送（几何+动画关键帧）与可见性同步（按 H 隐藏/显示）不受此开关影响。
- **调试日志**：打印两端同步数据（位置/旋转/尺寸/指纹）到控制台，默认开（排查同步错位时对照两端数值；Blockbench 端开关在 File > Preferences > Settings > BlockBlend）。
- **调试:只同步前N个cube**：限流同步范围用于定位问题（两端设同值；接收端自动跳过全量差集删除，避免误删未同步对象）。

## 验证状态

端到端手动测试全过（2026-07-31，一期几何）：

1. Empty 作为 bone，cube parent 到它——Group 创建并跟随移动
2. 删除 cube——Blockbench 对应 cube 消失
3. 重命名——cube 名同步
4. 旋转——方向一致（含 X 翻号补偿）
5. 多 cube——不同位置/尺寸都正确

删除同步（2026-08-04 补验）：删 cube → BB 对应 cube 消失；删 Empty（bone）但其下 cube 保留 → BB Group 消失、cube 重挂 outliner 根不丢失；删 bone + 其下 cube 一起删 → BB 两者都消失。

动画同步已在真实 Blender 5.1 冒烟验证（2026-08-01）：Empty 关键帧动画 → Blockbench Animation 创建/更新/删除、时间模式切换、播放范围变更触发重新同步（length 跟随）。

反向同步已在真实 Blender 5.1 冒烟验证（2026-08-01）：BB 快照 → Empty（含 XZY 旋转映射）/Mesh（含非居中枢轴）/action（rest + delta 的 fcurve 值、插值、帧号、循环）全部正确；幂等重放不重复建对象、fcurve 不叠加；stale 对象删除、无 id 对象不动。跨语言联调：Python client GET /snapshot 拉到 BB 快照通过。

双向同步 v2（2026-08-04 ~ 08-07 真实 Blender 5.1 冒烟）：receiver 端到端（POST /sync-reverse → apply → 幂等重放不重复、非法 payload 400、receiver 随 addon 启动 /health 200）；增量 v3 两端对称（GL `_sent_fps`/`to_incremental` ↔ BB `sentFps`/`serializeIncremental`：编辑一个 cube → 增量只含它，删除 → deleted 列表，首推/场景切换全量）；BB→GL 确认协议（单调 seq 防乱序、apply 完成回 200/失败回 500、失败退避重试、fetch 在途去重）；方向感知回环终止（ack 基线，回声不推、GL 编辑推）。父子/坐标语义：标准 parent（子随父移动/旋转，与 BB 一致）+ 模型坐标序列化 + 左乘局部变换（详见 reverse-sync spec §10.11-10.12）；round-trip 无损（移动/旋转/缩放/动画 delta）。

同步正确性审计与修复（2026-08-13）：全链路审计发现并修复 11 个缺陷，其中 1 个致命——`watcher._start_send` 启动发送线程时漏传 `args`，`_send` 的 6 个必填参数缺失 → 线程 TypeError、`_sending` 永久卡 True，**BL→BB 同步在首次编辑后彻底静默**（旧测试 mock 掉 `Thread.start` 故漏检）。其余：applier 父/子/动画的 bone 引用缺持久化回退（BB 插件重载后增量同步把层级摘挂到根）、增量删 action 漏解绑（删除被回环复活）、材质槽不替换（改纹理后材质名不跟随）、BB 端 `onunload` 漏清退避定时器与在途标志、工程切换碰上在途推送导致基线错乱、server 缺 `on('error')`（端口占用无提示）、序列化失败静默丢变化、supersede 回 500 触发冗余重试、非法 JSON 回 500。每项均配回归测试（注入原 bug 必失败）。自动化测试：Python 201 + TypeScript 81 全过（3 个 importer 用例需真实 Blender，离线跳过）；跨语言联调（真线程 + 真 socket → BlockBlendServer）推送成功、ack/增量基线正确前移。

Blender 原生功能正向迁移（2026-08-13，分支 `feat/native-blender-to-bb`）：补齐 BL→BB 长期缺失的一整块——协议早就定义了 cube 的 `uv`/`texture`/`texture_size`，但**正向两端都没实现**（serializer 不产出、applier 不消费），在 Blender 里展 UV、指定材质全部同步不出去。现在正向 UV 提取是 importer 写 UV 的严格逆：72 组（6 面 × 3 矩形 × 4 旋转）round-trip 逐一验证互逆，面靠局部法线定位故与网格面序无关，镜像面与扭曲 UV 均有兜底。同时新增 inflate、可见性（Blender 按 H 隐藏 → BB 不可见）的双向映射，以及建模校验器与像素网格吸附算子。修掉两个「改了不同步」缺陷：`diff.cubeSig` 全量 diff 漏比 UV/纹理/可见性、`_uv_sig` 把对象级属性和 mesh 存在性耦合。自动化测试：Python 267 + TypeScript 91 全过；跨语言联调（真线程 + 真 socket → BlockBlendServer）确认 UV/rotation/纹理/面启用逐面正确落地。

模型错位四修复与格式放宽（2026-08-16）：**BB 打开新模型 → BL 导入错位**根因 = mc 网格路径 X 翻号缺失（`_mc_translate` size 半偏移未随翻号取负），真实 Blender 4.4 全量 round-trip origin 漂移 0/60、5.2 single cube bound_box 精确；父缩放烘进子几何（`matrix.decompose()` 不除缩放，含 round-trip 测试）。格式门禁三处放宽（serializeAll / applier / detectAndPush 不再要求 Bedrock，只要求 Outliner 就绪）——非 Bedrock 工程（Generic 等）打开模型、开启同步即可双向连接；同时修复放宽后暴露的 applier 崩溃（`Outliner.nodes` 是 getter = `Project.groups.concat(Project.elements)`，非 Bedrock 工程下 undefined.concat → HTTP 500 无限重试，改走 `outlinerNodes()` 校验 + root 树遍历回退）。BB 打开工程推全量时 BL 自动开启同步链接（无需先手动点「开启」）。自动化测试：Python 294（291 通过/3 跳过）+ TypeScript 94 全过。

手动模式改造与模型适配（2026-08-18）：**同步架构改为 BL→BB 实时 + BB→BL 手动**——BB 端移除 finished_edit/load_project/new_project 自动推送监听（消除双向回声死循环），BL 端停用 receiver 自动接收，「同步到 Blender」成为 BB→BL 唯一通道。同时修复「史山」模型（937 cube）真机暴露的两处崩溃：父 Empty 矩阵奇异（scale 轴 0）→ `matrix.inverted()` 抛 ValueError 崩溃（`_safe_inverse` 三处回退）；0 尺寸轴 cube（瞳孔贴片 z=0）→ CubePolygons.build 抛 "is not a cube"（分派加 degenerate 条件走 legacy）。headless Blender 5.1 真机验证：937 cube + 240 bone 全部 apply 成功，round-trip 937 cube 中 79 个数值差异**全部视觉等效**（31 个 rotation 是欧拉表示歧义矩阵差<1e-3、24 个 origin/size 是镜像 size 符号翻转 8 角点匹配）；欧拉 rotation 多轮往返第 2 轮起完全收敛（无死循环）。自动化测试：Python 296（293 通过/3 跳过）+ TypeScript 83 全过。

导入不卡主进程（2026-08-21）：**拉取/JSON 导入改 modal 分块**——网络拉取与文件解析放后台线程（纯 IO），bpy 构建在主线程按 `GeometryImport.step()` 分块执行（每块 ≤ 数十 ms，timer 驱动），导入期间事件循环持续运转（GUI 探针实测 40+ 次 tick）、视口/面板照常响应、ESC 取消（清理已建对象）、整个导入单步撤销。同日内核优化：`view_layer.update()` 从每对象一次降为阶段级 3 次（keep-transform 下 parenting 不改父矩阵，单次 flush 与逐对象 flush 读到相同值）——**937 cube / 240 bone 导入 53.7s → 1.06s（50×）**。headless 真机逐对象对比：旧实现 / 新同步包装 / 新分块三路输出（world 矩阵、parent、parentinv、顶点、骨骼层级、材质）完全一致。导入期间 `watcher.suspend()` 挂起推送，防半成品同步。自动化测试：Python 332 通过/3 跳过（+26：plan 分块计划、pull modal 流程、suspend 守卫、test_validate 桩修复） + TypeScript 87 全过。

同步错位三根因修复（2026-08-18 同日，用户真机验证）：**cube 的 origin/pivot/size 都是模型坐标**（snapshot.ts 无烘焙发 BB 内部值，实测含 bone 位置）——02fac80「cube 局部坐标」方案用户实测 BB 错位已两次回退（性能优化不得改坐标语义）；importer pivots 直接映射 payload pivot、**不加 bone 偏移**（加了双重 → BL cube 错位、empty 对）；镜像 cube（cat 24 个）Blender dimensions 恒正丢负号 → 记 `blockblend_mirror` 恢复 + bbox 负轴取 max 角；Pull 后 apply 触发防抖回声推全量 → `ack_fingerprint(force=True)` 清 dirty + BL serialize 基线（拉取后静默）。验证（937 cube/240 bone headless）：BL cube location 全局部（0/937 超阈值）、BL serialize vs BB payload origin/size/pivot 数值 0 失配、BB 渲染 0/937 错位、移动 bone serialize 11ms（UV 缓存上限 256→8192，937 cube 全命中）。自动化测试：Python 299 通过/3 跳过 + TypeScript 83 全过。

cube 导入/同步修复（2026-08-18/19）：① **单部件增量推送**（38fb4aa）——对象指纹改用**相对父的世界轴偏移**（父 bone 平移不再把整棵子树当变化全量 POST），序列化按对象缓存 UV/尺寸、发出的仍是 BB 需要的绝对 pivot/origin，BB 端 applier 对未进增量 payload 的子孙按 bone 平移 delta 跟随；② **parent inverse 清零**（f4d7437）——`obj.parent = x` 在 Blender 5.x 默认 Keep Transform 写非单位 `matrix_parent_inverse` 抵消父旋转（胳膊/耳朵像没转过、回写 BB 再叠旋转「炸开」），`_parent_bone` 先挂父再写局部 + `_reset_parent_inverse` 挂前/写后各清一遍（`.identity()` 优先，5.2 赋值可能被 depsgraph 覆盖）；③ **隐藏 cube matrix_world 恒原点**（8135821）——隐藏对象（hide_viewport）不在 depsgraph，`view_layer.update()` 不刷新 → matrix_world 恒 (0,0,0)，序列化把隐藏 cube pivot/origin 推成 0 → 回推 BB 错位（用户实测「同步回去的位置导致模型错误」）；`_refresh_matrices` 临时显示全部隐藏 → update（Blender 缓存可见期求值结果）→ 恢复隐藏。新增 `tests/headless_rt.py` round-trip 回归脚本（含隐藏 cube 断言）。

收尾与手动同步（2026-08-22）：① **cube 反推偏移修复**——jsonimport 的 keep-transform + head−tail 校正会在 cube 的 BONE 空间 location 残留 −tail（恒 0.3，与骨旋转轴无关），serialize_mc 反推 pivot 前补回 `BONE_TAIL_LENGTH`（否则推回 BB 的 pivot/origin 整体偏 −4.8px；真实 Blender 五种旋转 + 嵌套 + 镜像 + inflate 实测全等）。② **移除「检查模型」**（像素不对齐是正常现象非错误，其余提示价值低；`snap_value` 迁入 coord.py，「吸附像素网格」保留）。③ **「推送到 Blockbench」手动按钮**——`watcher.sync_now(manual=True)` 全量整包推送，不等防抖、不依赖同步开关（`_update_ui` 的 enabled 门对 manual 放行，失败不静默）。④ **模式跟随**——BL 进 Pose Mode → BB 切动画模式、回 Object 切编辑模式（0.25s 轮询 + `POST /mode` 控制消息，BB 端 `Modes.options[id].select()`）。自动化测试：Python 310 通过/3 跳过 + TypeScript 89 全过；headless 真机 round-trip 0 差异、手动推送与模式切换端到端通过。

动画模式操作同步修复链（2026-08-23，用户真机逐项验证）：**F3.10 pose 预览全链路**——BL Pose Mode 移动/旋转骨骼（不插帧）→ BB 动画模式实时预览、按 I 插帧落 keyframe、播放头跟随 BL 当前帧。五处真机修复：① 父空间 position delta（绝对 head 差把父旋转位移当子移动 → 转父骨子 cube 飘移）；② evaluated depsgraph 改用 `id_eval_get`（`dg.objects.get` 不可靠 → 操作全 0）；③ Edit Mode 读 edit_bones（Edit Mode 编辑未提交 data bones → 编辑模式操作无效）；④ keep-transform 校正改 BONE 空间 location（世界平移在带 X/Z 旋转父下有 R 依赖误差 → 肩膀偏移）；⑤ 归零跟踪（ESC/复位发归零值 → BB 恢复 rest）。**空场景防刷屏（2026-08-23）**：evaluated pose 的 float32 噪声（~1e-7）被 1e-9 阈值当「变化」→ BL 无内容时每个 ARMATURE 事件都发一次噪声 pose 预览 + 主同步回声刷屏——`_pose_delta_zero` 改相对 rest 的 1e-6 阈值，纯 pose 事件不进主同步，pose 预览内容指纹幂等，同 fp 回声日志去重。自动化测试：Python 343 通过/3 跳过 + TypeScript 95 全过；真机 6 组旋转反推 pivot 精确（X/Y/Z 30°/15°）。

BL 侧稳定性（2026-08-23，用户决策「BL 性能稳定优先，BB 无所谓」）：**① pose 发送改常驻 worker + 最新值合并**——原每发一线程，高频拖骨 + BB 响应慢时线程无界堆积；现单一 daemon 线程消费 `_pose_pending`（在途覆盖为最新，pose 是状态流，丢中间帧语义正确），指纹去重仍在 timer 回调。**② `_collect_bone_rest` 单槽内容指纹缓存**——key 含 bone 集 + matrix/head 值 + 存值 + centered_grid，任何 rest/结构变化自动 miss（Edit Mode 编辑天然失效）；命中共享 dict 基准、bones 列表每次重建。**③ 几何 size/center 缓存**——key = data id + name + scale + sign + inflate（**不含 verts 内容访问**，读 verts 会吃掉收益），顶点编辑由 watcher 在 MESH depsgraph 事件清缓存兜底（与 UV 缓存同契约），center 与 pivot 解耦（location 变化只重算 origin）；热路径 verts 读取 0 次（计数代理验证）——README 实测 937 cube 单次序列化 ≈11ms 中，8 verts 读取 + numpy 是主要分量，命中后消除。清空点：MESH 事件 / 场景切换 / stop / unregister。**BB 侧零改动**（keep-alive/索引缓存/throttle 未做——用户不要求）。自动化测试：Python 346 通过/3 跳过 + TypeScript 95 全过。

S2/S3 动画反向补全（2026-09-06，ae1e63d）：BB→BL 动画导入全面打通——loop 三态 hold 端到端（BB snapshot 不再压 once、applier 原生三态）；关键帧 2dp pre/post 与 Molang 表达式帧走 action sidecar `blockblend_kf` 原样保留并可回推（表达式-only 动画算非空照发，不再被空轨保护吞掉）；动画级字段（anim_time_update/blend_weight/start_delay/loop_delay）随注册表 entry 原样回推。拉取/「同步到 Blender」首导入即携带 payload animations 建动作库（不再依赖手动按钮）。附带修复：jsonimport 动画 rotation 槽位逆映射（XZY 槽 → 写 (−r0,r2,r1)，headless 实测旧公式 [0,10,0] 落成 [0,0,10] 已锁回归）。自动化测试：Python 400 通过/3 跳过 + TypeScript 97 全过。

## 已知限制

- **同步几何（cube 的 from/to/rotation/pivot/name + bone 层级）、UV 层与材质、纹理位图（BB→BL：payload 带 PNG base64，**拉取即应用**——`_apply_textures` 创建 image，jsonimport 建材质节点时按纹理名赋图并内嵌 .blend，2026-08-21）、inflate、可见性。**动画 BL→BB 双体系**（2026-08-23：mcblend/armature 场景也推送 pose bone 动画）；**BB→BL 动画导入**（2026-09-06：首导入携带 + 受控按钮，见上）。**拉取/JSON 导入为有纹理 cube 建 Image Texture 节点并设 Closest（最近邻）采样**，拖入图像后保持 Closest——无「材质采样 Closest」按钮（2026-08-21 删）…。**per-face 贴图（BB 六面各贴不同纹理）在 BL→BB 方向被保留**——单材质 Blender 对象仍只在面无纹理时指派，多材质槽对象会按面同步纹理名；BB→BL 导入方向会按面建立材质槽，无法表达时保留原有面贴图。
- **cube 与 poly mesh 分开同步**：已导入 cube 仍按盒子处理（编辑模式挤出/细分只回推包围盒）；来自 Blockbench Mesh / Bedrock `poly_mesh` / `.bbmodel` Mesh 的对象，以及绑定到受管理 armature 骨骼的新网格，走 poly mesh 顶点、三/四边面与逐角 UV 通道。Blender UV 编辑器中的每个面角独立保留接缝，v4 同步会发送当前 UV 而不是导入时的存值；n-gon 导出时扇形三角化。基岩 Blockbench 接收端需先启用 [MesHY](https://github.com/Shadowkitten47/Meshy)，否则会明确拒绝而非静默丢失。更多操作里「导出基岩版 Poly Mesh」可直接输出 MesHY 兼容的 `.geo.json`（`normalized_uvs=true`）；源文件只有几何没有位图时，请在 Blender 手动给网格指定纹理。导出法线按当前面重算，不保留源文件自定义法线或骨骼顶点权重；游戏内最终显示仍需在 Minecraft 验证。
- **正向 UV 需要纹理尺寸**：Blender 的 UV 是 0..1 归一化的，换算成 Bedrock 像素坐标需要知道纹理尺寸。优先读材质里图像纹理节点的实际尺寸；没有图像时回退对象属性 `blockblend_texture_size`（BB→BL 导入时自动记下）。两者都没有时正向发 `uv: null`，Blockbench 端**保持原有 UV 不动**（不会被清空）。**mcblend 场景（serialize_mc）严格 cube 会提取 Blender 当前网格 UV**，使用 `CubePolygons` 反解六面 UV/rotation；无法确认拓扑、纹理尺寸或矩形约束时发 `uv: null`，Blockbench 保留原面数据。
- **inflate 会在 BB→BL 方向被烘焙**：Blockbench 序列化时把 inflate 烘进 origin/size 并发 `inflate: 0`。所以在 Blender 设了 inflate 推给 BB 后，若再从 BB 推回来，该值会变成几何尺寸、`blockblend_inflate` 归零。视觉结果始终一致，只是失去参数化手柄。
- **cube 镜像 UV（BB `mirror_uv`）随 BB→BL 保留**：拉取/导入时按 mirror 展开 UV（与 .bbmodel 的 `mirror_uv` 同源）；无纹理 cube 的显式 UV 也保留，与 JSON 导入一致。
- **动画 BL→BB 双体系（2026-08-23 起）**：Empty 动画（旧体系）与 armature pose bone 动画（mcblend 体系）都推送；Bedrock 格式只有 bone 能动画，mesh 的动画被忽略并在面板提示（Blockbench 官方约束）。**BB→BL 动画导入（2026-09-06，S2/S3）**：loop hold 三态端到端（BB snapshot 不再压 once、applier 原生）；Molang 表达式关键帧与 2dp pre/post 走 action sidecar（`blockblend_kf`）原样保留/回推——**表达式帧在 Blender 里不可见不可编辑**（透明载体，删除 = 删整条动画或回 BB 改）；动画级 Molang 字段（anim_time_update/blend_weight/start_delay/loop_delay）随注册表 entry 原样回推；uniform 不传输（BB Keyframe 自愈，仅 UI 手感/标量压缩差异）。
- 动画目前导出受管理的 Active Action 与动作库 Action；Blender 4.4+ 多 Action Slot 会按对应 slot 采样。NLA 多轨道仍不展开，复杂混合需先烘焙为独立 Action；共享 action 的多个 Empty 合并为一个 Blockbench Animation。**动画 id = `action.blockblend_id`**（首次序列化生成 uuid 写回，随 .blend 保存）——改名不删旧建新；反向按同一 id 复用 action。无引用的插件管理 action 在动画推送时自动清理（`prune_orphan_actions`）；用户自建 action（无 blockblend_id）不碰。
- **动画 length 对齐 mcblend**（`(frame_end−1)/fps`），不是 keyframe 覆盖范围；改结束帧会触发重新同步。keyframe 时间 `time=(frame−1)/场景fps`（帧 1 = 0 秒；不必 24fps）。
- Blender BEZIER 插值降级为 Blockbench catmullrom（视觉近似，非精确贝塞尔）。
- 动画级 diff 整条重建：在 Blockbench 手动编辑的动画会被下次同步覆盖（后改者赢语义，与几何一致）。
- **同步触发粒度（2026-09-03 起）**：**核心 = BL→BB 编辑完成增量推送**——操作完成后同步（BL 防抖默认 80ms，偏好可调；不是拖拽过程实时），几何/动画关键帧/按 H 可见性都走这条链路；**BB→BL 手动**——只在 Blender 点「同步到 Blender」时拉取。**实验性实时附加项（默认关）**：模式跟随（Pose Mode ↔ BB 动画模式自动切换）需在偏好设置开启。BB 端不再自动推送（finished_edit 等事件监听已移除）。**冲突仲裁 = 后改者赢**：快速交替编辑同一对象可能覆盖对方未推送的改动（无冲突提示）。不走 Undo 的修改（控制台/脚本直接改属性、纹理绘制位图）不触发 BL→BB（已知限制）。
- ~~全新 BB 工程（从未经 Blender 推送）拉取后再开启正向同步：BB 端会产生同名重复节点~~（2026-08-21 修：bone/cube id 沿拉取 payload 透传，serialize_mc 输出与拉取一致的 id，BB 端 id 反查命中、不再复制；拉取后自动保持在线，Blender 编辑确认后增量同步回 BB）。
- **拉取 = 导入不是合并（2026-08-19 迁移后）**：每次「同步到 Blender」默认新建一套 armature + cube；勾选「拉取时替换活动模型」后，只删除当前活动的 BlockBlend 模型再导入，普通 Blender 对象和其它模型不受影响。旧 apply_snapshot 的按 id 合并语义不用于拉取。mcblend 体系下所有对象按名字哈希/存值 id 参与对账，无「无 id 对象」概念。
- Blockbench 端整次 diff 合并为单条 Undo（设计决策，避免拖动产生几百条 undo）。
- cube 的 `size` 保留小数，不强制取整。
- 不要求 Blockbench 工程必须是 Bedrock 格式（2026-08-16 放宽）：非 Bedrock 工程（Generic 等）也能同步，只需打开工程（Outliner 就绪）。仅当 Blockbench 无工程打开时同步被跳过。
- **Java 工程（centered_grid=false，角点原点 0..16）拉取时坐标自动 X/Z −8 居中**（2026-08-23，F2.6）：与 Blockbench 预览及 Bedrock 工程（−8..8）统一；推回时对称还原（armature 记 `blockblend_centered_grid` 标记）。旧版 Blockbench 插件不发 `centered_grid` → 按居中处理（不偏移，旧行为）。
- 单窗口同步（连一个 Blockbench 实例）。
- 断连后自动重试：发送失败按 1s→2s→4s→8s→10s 指数退避（封顶 10s），成功后清零；无需手动干预。

## 开发

### 项目结构

```
blockblend/
├── blender_addon/        # Blender add-on（纯 Python）
│   ├── coord.py          # 坐标转换纯函数（可单测，无 bpy 依赖）
│   ├── serialize_mc.py   # 当前 BL→BB 序列化主路径（mcblend 场景编辑检测）
│   ├── jsonimport.py     # mcblend 式导入（拉取/JSON 共用；GeometryImport 分块）
│   ├── serializer.py     # 旧体系序列化（动画/UV 缓存；拉取不再使用，勿混用）
│   ├── client.py         # HTTP POST/GET（子线程；keep-alive 复用）
│   ├── watcher.py        # depsgraph + 防抖 timer（操作完成粒度，默认 80ms）
│   ├── receiver.py       # BB→BL 接收端（2026-08-18 起未启动，保留潜在复用）
│   ├── props.py / ui.py  # 属性与 N 面板
│   └── __init__.py
├── blockbench_plugin/    # Blockbench 插件（TypeScript + esbuild）
│   ├── types.ts          # 协议类型
│   ├── diff.ts           # 快照 diff（纯函数，可单测）
│   ├── server.ts         # net TCP + 极简 HTTP
│   ├── applier.ts        # 应用 diff 到 Blockbench
│   ├── snapshot.ts       # 工程序列化 + 轻量指纹 + 静默窗口判定
│   ├── index.ts          # BBPlugin.register 入口（server 路由 + apply；2026-08-18 起不再自动推送）
│   └── build.mjs
├── protocol/schema.json  # 协议 JSON Schema
├── tests/                # Python 单测
└── docs/                 # 设计文档与实现计划
```

### 跑测试

```bash
# Python（需 pytest；**Python ≥ 3.10**——代码用了 `X | None` 语法，3.9 跑不了）。
# macOS 本机没有独立新版 Python 时可用 Blender 自带解释器（实测可用）：
#   /Applications/Blender.app/Contents/Resources/<版本>/python/bin/python3.13
python3.11+ -m venv .venv && .venv/bin/pip install pytest
.venv/bin/python -m pytest tests/

# TypeScript（在 blockbench_plugin/ 下）
node --test --experimental-strip-types *.test.ts
```

### 跨语言联调（无需 GUI）

```bash
# 终端 1：起 Node server（mock Blockbench 全局）
node --experimental-strip-types blockbench_plugin/e2e_harness.mjs

# 终端 2：用 Python client 打它。需 Python ≥ 3.10（serializer 用 `X | None`；
# 本机系统 python3.9 跑不了，用 Blender 自带解释器）。构造 payload 的参考
# 见 tests/test_client.py::test_post_payload_reaches_server。
/Applications/Blender.app/Contents/Resources/5.2/python/bin/python3.13 - <<'PY'
import json, urllib.request
body = json.dumps({"protocol": "blockblend", "version": 3, "source": "blender",
                   "scene_id": "m", "scale": 16.0, "bones": [], "cubes": [],
                   "animations": []}).encode()
req = urllib.request.Request("http://127.0.0.1:32456/sync", data=body,
                             headers={"Content-Type": "application/json"})
print(urllib.request.urlopen(req).read().decode())
PY
```

## 设计文档

- [设计 spec](docs/specs/2026-07-30-blockblend-design.md)
- [动画同步 spec（二期）](docs/specs/2026-08-01-blockblend-animation-sync.md)
- [反向同步 spec（三期）](docs/specs/2026-08-01-blockblend-reverse-sync.md)
- [分域权威 spec（四期，已废弃，被双向同步取代）](docs/specs/2026-08-04-blockblend-bb-model-authority.md)
- [双向同步 spec（四期 v2：操作完成粒度、后改者赢）](docs/specs/2026-08-04-blockblend-bidirectional-sync.md)
- [功能设计总览（依据 `docs/blockbench/` 源码原理文档：全功能域现状/待迁移/待做 + 协议扩展 + 分期路线）](docs/specs/2026-08-23-blockblend-features.md)
- [实现计划](docs/plans/2026-07-30-blockblend.md)
- [Blockbench 源码原理与算法文档（改同步前必看）](docs/blockbench/README.md)（01 数据模型 / 02 坐标变换 / 03 动画 / 04 UV / 05 纹理 / 06 文件格式 / 07 预览 / 08 网格 / 09 编辑基础设施）

## 后续路线

1. 工程绑定与 revision/session 校验，拒绝过期或错工程请求
2. mcblend/armature 场景的 UV 与材质编辑反推，随后补齐 per-face 材质差异传输
3. 冲突提示和显式重新拉取基线（当前后改者赢无提示）
4. 多会话（同时连接多个 Blockbench 窗口）


### 动画长度同步

修改场景结束帧会更新当前受管理动画保存的范围，其他 Action 保持自己的范围。Action 启用 Blender 的 Manual Frame Range（`use_frame_range`）时，优先使用该 Action 的结束帧；关闭后恢复动作库保存的范围。长度仍遵循项目的固定时间原点：`(结束帧 − 1) / FPS`，开始帧是播放范围，不把已有关键帧重新归零。长度与 FPS 元数据变化经过确认门控后增量推送；播放头移动不发送。缩短长度不会删除范围之外的关键帧。


### 使用 Blender 原生 Action 操作

在 Dope Sheet → Action Editor 中新建 Action、点击用户数/复制按钮制作单独副本、直接修改 Action 名称即可。将 Action 指派给导入的骨架后，插件在确认编辑时自动登记：空 Action 也可同步，副本获得独立动画 ID，改名保留同一动画身份。主面板不再提供重复的新建/复制/重命名按钮；动画列表单击选中动作、双击名称原地重命名（Enter 确认、Esc 取消），并保留 Blockbench 循环设置。

解除 Action 关联（X）只取消当前编辑，不删除已同步动画。需要删除同步动画时使用「更多操作 → 删除当前同步动画」。未绑定到受管理骨架的其他 Action 不会因新建而自动导入。动画同步暂停时，改动在再次开始同步后生效。

### 在 Blender 中编写 Molang（首版）

先导入模型并选中一个动画，在骨架的姿态模式选中骨骼，把时间轴移到目标时间；打开 BlockBlend → Molang 动画，点击「编辑选中骨骼当前时间的表达式」，选择旋转、位置或缩放，填写 X/Y/Z 表达式。确认后原始公式存入该 Action，开启同步时按现有确认门控推送到 Blockbench。同一通道同一时间若已有普通关键帧，先移走它以免产生重叠。表达式帧保存在 Action 附加数据中，普通 Blender 动画曲线上不会出现它。

面板会列出选中骨骼的表达式帧；点击时间可跳转，再打开编辑框修改。要删除当前时间某个通道的表达式帧，勾选编辑框中的「删除这个表达式帧」。

打开「在 Blender 中预览」即可在本地随时间轴计算姿态；可在「预览变量」填入每行一个 `query.foo = 1` 或 `variable.foo = 1`。如果在曲线编辑器更改了相邻数值帧，点击「更新预览曲线」。预览只改变显示的骨骼姿态，不插帧；关闭后恢复 Action 原有姿态。需要本机安装 Node.js（用于运行与 Blockbench 同版本的 MolangJS 1.7.0；插件附带 MIT 许可）。

目前预览支持单条动画、骨骼位置/旋转/缩放、线性/阶梯及数值与表达式关键帧混用；复杂动画控制器、Catmull-Rom/Bezier 表达式通道、动画时间自定义更新、粒子/效果轨尚未做本地预览。随机数、相机查询、变量赋值等依赖预览上下文或逐帧状态，不能保证与另一窗口独立播放时逐帧一致；这些表达式仍会原样同步到 Blockbench。
