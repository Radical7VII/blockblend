# 在 Blender 里制作 Blockbench 基岩版动画

这套工作流面向 Minecraft 基岩版实体。建模使用 Blender 网格，关键帧保存在物体或骨架的 Action 和 F-Curve 中，动画控制器使用 Blender 节点编辑器。日常制作、预览、保存和导出都可以在 Blender 内完成。

## 先试一次完整流程

本次预览包在 Blender 5.1.2 上验证。先解压外层工作流包，在 Blender 的「编辑 → 偏好设置 → 插件 → 从磁盘安装」选择里面的 `BlockBlend-Blender.zip`，保持内层 ZIP 完整并启用 **BlockBlend**。已通过软链接安装源码的机器只需重启 Blender，避免同名插件加载两份。

连续预览、测试转移和 Molang 求值请使用本机 Node.js 18 或更新版本。插件会从 PATH、`/opt/homebrew/bin/node` 或 `/usr/local/bin/node` 查找。插件已包含 MolangJS 和 Wintersky，无需在工程目录安装 npm 包。制作、预览、保存和导出均无需启动 Blockbench。双端实时同步另需在 Blockbench 加载配套的 `blockblend.js`。

### 先用默认立方体

1. 选中默认 Cube，或者在物体模式用 **Shift+A → 网格 → 立方体**。在第 1 帧按 `I`，到第 13 帧按 `G`、`Z` 抬高后再按 `I`，到第 25 帧让它落地并按 `I`。播放和插值完全由 Blender 处理。
2. 打开 **摄影表 → 动作编辑器**，把自动创建的 Action 改名为 `animation.cube.jump`。要调整速度，切到曲线编辑器。需要贴图时再用 **N → 方块 → 生成箱型 UV 与贴图**。随包的 `Native-Cube.blend` 是一个带五个关键姿态的例子。
3. 选中要一起导出的立方体，点 **文件 → 导出 → BlockBlend · 完整工程 .bbmodel**。导出器把第 1 帧当作几何基准，按物体原点设置旋转中心。静态方块共用文件里的根组，带动画的物体各有一个组，原场景里不会增加骨架、父子关系或约束。
4. 需要基岩版文件时，用相同选区导出 `.geo.json` 和 `.animation.json`。多选方块的当前动作按场景时间合成一段，优先沿用活动物体的动作名和循环设置，结束点取各动作的最晚结束帧。取样使用当前动作槽和时间线求值结果，原始曲线留在 `.blend` 里。

### 需要关节时用原生骨架

用 **Shift+A → 骨架**，在编辑模式布置骨骼。选中方块后再选骨架，进入姿态模式选目标骨骼，用 **Ctrl+P → 骨骼** 做刚性绑定。给姿态骨骼按 `I` 插帧。导出时选择骨架或其直属方块，普通骨架导出当前 Action。方块格式要求一个物体对应一个规则长方体，不支持平滑蒙皮和剪切。骨架模式下请把动作打在骨骼上。

需要状态机时选骨架，在 **N → BlockBlend → 动画控制器** 点「新建」，或从 **文件 → 导入** 加载控制器。首次使用控制器、添加基岩版事件或导入动画时，插件会在现有骨架、骨骼和当前动作上记录关联，使用假用户保留动作。随后可在原生动作编辑器里切换其他需要登记的 Action。只选中、播放或导出普通骨架不会做这一步。场景中其他独立立方体仍可单独导出。

### 试用 Orbit-FX.blend

把 `Orbit-FX/` 与 `Orbit-FX.blend` 放在同一目录。左侧是模型，右上是父控制器，右下是原生动作编辑器。打开工程时启用「加载界面」。

1. 在右上方点「预览」。进入父图的 `online` 状态时，天线发光并播放开机音。子图从 `idle` 开始，约 1.2 秒后进入 `wave`，手部会发射粒子。
2. 预览时按主键区 `1` 模拟蹲下并提前挥手，再按一次取消。按 `2` 切到父图的 `pause`，再按一次重新进入子图。按空格或 `Esc` 还原姿态。当前状态路径和按键显示在编辑器标题栏。
3. 在左侧 3D 视图按 `N`，选择 **Molang** 调整「动作幅度」后重新播放。选 **BlockBlend → Molang 与效果预览** 可换粒子文件、音频或贴图。播放 Blender 自带时间轴时，预览的是当前动作。要连同父子图一起播放，用节点编辑器里的「预览」。
4. `Orbit-FX.bbmodel` 演示完整工程交换。若要加载客户端脚本和资源别名，导入后点击「关联客户端实体」，选择 `Orbit-FX/entity/orbit.entity.json`。这些文件用于编辑器演示，实际游戏还需对应的实体、材质、渲染控制器和资源包配置。

### 单层控制器入门

随包提供了原创机器人 Orbit。启用插件后打开 `Orbit-Studio.blend`，使用文件保存的界面布局。左侧是模型，右上是控制器，右下是动作编辑器。

1. 在右上方节点编辑器点「预览」。初始状态为 `idle`，约两秒后转到 `wave`，挥手完成后返回待机。活动状态会变成青绿色。
2. 也可以在预览开始时按主键区 `1`，模拟 `q.is_sneaking` 提前触发挥手。再按一次关闭，按 `Esc` 或空格停止并恢复原姿势。顶部显示当前状态和可用按键。
3. 点 `wave` 节点动作旁的铅笔，右下方会切换到 `animation.orbit.wave`。拖动播放头，或进入姿态模式选中 `arm.R`，用 Blender 自己的曲线编辑器修改动作。
4. 另存一份 `.blend`，从 **文件 → 导出** 选择当前动作、分组、控制器或完整工程。

`Orbit.blend` 是只显示模型和控制器的双区版本。`Orbit.bbmodel` 可用来测试离线导入。示例中的几何、动作、贴图和控制器文件也可分开导入。实体引用片段需要合并到自己的资源包中。

## 新建和管理动作

选中模型骨架，打开 **物体属性 → BlockBlend · 动画**。面板只管理这套骨架的动作。切换模型时，先确认面板显示的骨架，避免写到其他模型上。动作编辑器和曲线编辑器继续使用 Blender 原生界面。

- 先在 Blender 时间轴设好开始帧和结束帧，再点「新建」设置名称、分组和播放方式。名称可以填 `animation.orbit.wave`，分组填 `orbit`，按组导出会产生 `orbit.animation.json`。也可以用 Blender 原生选择器切换、复制和重命名 Action。
- 文件夹按钮加载整份动画 JSON。已关联组件的模型还可点击资源库图标，搜索并加载同一资源包中的单条动作。重复选择会激活已加载的版本。上方搜索框按动作名、路径或分组筛选当前列表。
- 展开文件，点动作名切换，点播放按钮预览。每个动作会记住自己的帧范围和播放头。右键或用行末菜单修改循环、速度和属性。「更改动画速度」会一起缩放关键帧、曲线手柄、声音、粒子和时间轴事件。改动前先解锁受影响的曲线。只想调整一部分关键帧时，可以在原生动作编辑器中选中它们，用 `S` 缩放时间。
- 行内按钮写回单条，文件标题旁的按钮写回该文件全部已加载动作，顶部磁盘按钮保存当前骨架所有已关联动画，包含单独导入的目录外动画。多文件保存会在写入前统一检查冲突。模型和贴图可从组件资产编辑器另行保存。
- `Ctrl+S` 保存 Blender 工程。要更新工作目录里的动画 JSON，选中标为「有改动」的动作，点「保存动作」，确认状态变为「已保存」。首次显示「已关联」的旧工程还没有可比较的保存记录。「未选文件」的动作可通过「保存到…」指定文件。
- 「未保存」中的动作首次保存时选择新文件或现有动画 JSON。同名动作会阻止追加。新动作仍需按项目需要加入实体引用或控制器。改名后原文件保留原动作标识，可在右键「属性」核对。卸载保留 Blender 数据块，删除清理未被其他对象使用的数据块，源 JSON 都保留。
- 单次、循环、保持分别对应 Bedrock 的 `false`、`true` 和 `"hold_on_last_frame"`。循环预览会临时跳过重复的结束帧，停止后恢复原来的预览范围。
- **时间轴开始帧对应 0 秒**。编辑后导出的时长按 `(结束帧 - 开始帧) / (fps / fps_base)` 计算。24 FPS 下，第 1 到 25 帧和第 11 到 35 帧都是 1 秒。缩短时间轴会在导出时截取数值曲线并采样边界，Blender 内的关键帧仍保留。要改变动作快慢请使用变速。
- 导入保留原始节拍。例如在 24 FPS、开始帧为 1 时，0.12 秒的关键帧落在第 3.88 帧，0.45 秒落在第 11.8 帧。时间轴的结束帧向上取整至 12，保证能看到最后一个关键帧。未修改的关联动作不会仅因打开和保存就被重写。
- 点击「姿态」并选中骨骼，用 `I` 插入关键帧。在面板下方展开 **动画事件**，点击「在播放头添加事件」，设置脚本、声音或粒子。点击时间跳转，点击事件本身可以改时间、内容或删除。同一时刻允许多个事件。连续预览控制器时，播放头越过脚本事件会按顺序执行本地 Molang，结果可用于后续状态判断。
- 在同一面板的 **Molang 表达式** 中编辑选中骨骼的表达式关键帧。测试变量支持每行一个赋值，也可写成 `q.speed = 0.75; q.is_sneaking = 0`。离线导入的工程按模型保存预览变量。

## 控制器怎样接线

1. 在 **3D 视图 → N → BlockBlend → 动画控制器** 新建控制器，或从 **文件 → 导入** 加载 JSON。控制器名称可用 `controller.animation.orbit`。点击已有名称打开节点图。选择节点后用 **N → BlockBlend** 查看全部属性。
2. 新建时自带 `default`。可直接改名，用节点右侧的圆点或侧栏的「设为初始状态」指定入口。用 `Shift+A` 或「添加状态」继续添加节点。
3. 点「动作」增加一个动作槽。选择 Blender Action 后，短名通常会自动填入游戏别名。资源包中另有命名时，请把别名改成客户端实体声明的键。权重留空为 1，也可以填写 Molang。一个状态可以叠加多个动作。
4. 点「转移」，从右侧条件插口拖到目标状态左侧的「进入」。条件按输出插口从上到下判断，每次取第一条成立的转移。侧栏的上下箭头用来调整优先级。拖动节点位置不会改变优先级。
5. 反向接线形成闭环时，插件会将闭环边显示成「返回 · 目标名」。这是为了适应 Blender 对节点依赖循环的限制。点击「定位」查看目标。导出时仍写正常的目标状态名。删除目标后需重新连线。
6. 侧栏可以添加进入和退出脚本、声音和粒子。离开状态时使用该状态的混合秒数。需要非匀速过渡时可填写混合曲线，例如 `{"0.0":1,"0.1":0.7,"0.3":0}` 表示旧状态的剩余权重。曲线优先于秒数。
7. 「重置」回到初始状态。「测试转移」按当前播放头和变量判断一次，方便检查分支。连续预览按实际经过时间推进，支持 `q.state_time`、`q.any_animation_finished` 和 `q.all_animations_finished` 等常用条件。外部查询按名称排序，前九个可在预览中用 `1` 到 `9` 切换。快捷键只影响这次预览。
8. 先导控制器后导动作时，点「匹配未绑定动作」。只在当前骨架内匹配完整名称或唯一同名后缀。别名不匹配或存在歧义时需手动选择。只保存 JSON 可以留着外部别名，本地预览需要绑定可播放的动作。

9. 点「子图」增加控制器槽，选择同一骨架上的另一个控制器并填入实体别名，也可以单独设置权重。父图和子图各自推进计时与过渡，同一张图被不同槽引用时各自保存状态。父状态退出会触发子图退出，重新进入时从初始状态开始。状态之间可以回转，控制器之间的递归引用会被拦截。

节点图随 `.blend` 保存。控制器标题栏的导出按钮写当前控制器和它引用的所有子图，3D 视图里的「导出全部」写当前骨架的全部控制器。「复制实体动画引用」会生成动作、子控制器、效果别名和根入口。把引用合并到资源包的 `minecraft:client_entity.description`，保留其他脚本和引用。以下是单层 Orbit 示例。

```json
{
  "animations": {
    "idle": "animation.orbit.idle",
    "wave": "animation.orbit.wave",
    "orbit": "controller.animation.orbit"
  },
  "scripts": { "animate": ["orbit"] }
}
```

## Molang 输入和脚本

在 **3D 视图 → N → Molang** 点「从动作生成控件」。插件扫描当前动作使用的未赋值变量，给布尔值生成开关，多选表情生成整数滑块，速度等连续量生成数值控件。已有测试表达式会保留。需要手动接管某个自动变化的变量时，先清除该行表达式，再生成控件。预览不会向 Action 插入关键帧。

```text
q.is_sneaking = toggle('蹲下')
q.speed = slider('速度', 0.05, 0, 2)
v.eye = slider('表情', 1, 0, 2)
v.hit = impulse('受击', 0.25)
q.property('pack:variant') = 2
```

滑块参数依次为名称、步长、最小值、最大值。脉冲第二项是持续秒数。勾选「跟随时间轴」后，可直接拖动播放头检查表达式。若需要连续状态、进入退出事件或声音，建议从起始帧连续播放。中途跳转无法推导所有依赖历史的输入。

运行时按实体保存变量，按表达式重置临时量，支持 `this`、`q.anim_time`、`q.state_time`、`q.delta_time`、`q.life_time`、完成查询、默认骨骼枢轴及部分相机查询。可读取实体的 `initialize` 和 `pre_animation`，执行本地时间轴脚本、控制器进入退出脚本、状态变量重映射和动作时钟。世界环境、装备、玩家输入等需提供测试值。界面会提示部分未提供的查询。不会运行游戏命令。

外部模组的 `ysm.second_order` 默认按原版 Blockbench 的未绑定函数处理。「YSM 二阶弹簧近似（实验）」用于观察发梢等部位的惯性。它按名称保存历史，参数参见 [YSM Molang 参考](https://ysm.cfpa.team/wiki/molang/ref/)。与原版对照时请关闭，游戏内表现还要用对应模组核验。

## 粒子和音效

- **从资源包关联**。选择 `entity/*.entity.json`，插件读取动画别名、粒子标识和声音定义。粒子按 `particles/**/*.json` 的标识匹配，纹理由 `basic_render_parameters.texture` 查找。音效读取 `sounds/sound_definitions.json`，使用首个可用文件，音量或音高区间取中间值。
- **单独选择文件**。在「Molang 与效果预览」点「粒子」或「声音」。事件别名和动作或状态里的 `effect` 保持一致。可为粒子指定 PNG，声音可调音量和音高。预览支持本机 Blender 能解码的 WAV、OGG 等音频。文件缺失会给出提示。
- **设置位置**。粒子可绑定挂点或骨骼，配置 `pre_effect_script`。不跟随实体时保留初始发射位置。状态音效在退出时停止，已发出的粒子可继续存活至寿命结束。粒子内部的声音事件也可绑定到声音库。
- **交换文件**。资源和相对路径随 `.blend` 一起管理，声音和粒子文件保留在外部。`.bbmodel` 默认只写别名。需要分发时，将资源放在导出工程旁，勾选「工程导出包含效果文件路径」和「仅写入工程目录内的相对路径」，连同文件夹一起复制。只勾选第一项可能把本机绝对路径写入工程。

粒子使用 Wintersky 模拟，由 Blender 的 3D 视口绘制带贴图的面片，音效通过 Blender 的 AUD 播放。预览按 30 Hz 模拟，最多同时保留 64 个根发射器，绘制 2048 个粒子。大幅跳转时会限制补算。粒子与音频目前用于交互预览，不会自动进入 F12 渲染、视频序列编辑器或离线音轨。

## 负尺寸和光照

导入时保留 `from`、`to` 的顺序。每轴用 `to - from + 2 × inflate` 判断有效方向，包括跨过零的情况。负尺寸网格的几何、UV 和贴图面向要一起看。

1. 物体模式选中方块，切换为材质预览或渲染模式。在 **N → BlockBlend → 贴图面向** 选择「双面」或「仅正面」。同一材质的方块一起更新。基岩版自动模式默认双面。仅正面时，奇数个负轴会显示内壳，两个负轴仍显示外侧。贴图设置随 `.bbmodel` 保存。
2. 选择 **Blockbench 光照**，生成 Blender 原生材质节点，并将场景颜色变换切换为 Standard。该模式模拟默认方向与亮度，适合对照。选择 **场景光照** 恢复原有渲染着色和颜色变换。共享材质也会受影响。自定义材质、特殊光源方向和 PBR 需要手动调节。
3. 打开包中的 `SignedCubes.blend` 或 `SignedFront.blend`，按 F12 对照两种面向。示例使用六色非对称贴图，箭头和角标可同时观察旋转和镜像。Blender 的实体着色模式使用自己的背面剔除设置，可能看不到完整材质效果。

## 文件与保真范围

| 目标 | 建议操作 | 结果 |
|---|---|---|
| 继续在 Blender 创作 | 保存 `.blend` | 保留工作区、节点位置、Action、手柄、控制骨和约束 |
| 交给 Blockbench 继续编辑 | 导出「完整工程 .bbmodel」 | 包含骨骼动作、效果轨、控制器的状态及 UUID 引用、预览变量和嵌入贴图。会重新生成图的布局 |
| 导出基岩动作 | 默认关闭「烘焙为纯数值关键帧」 | 尽量保留表达式、双值关键帧和 Catmull-Rom。基岩无法直接存储的贝塞尔手柄转换为自适应采样点 |
| 只接受数值三轴向量的工具 | 打开纯数值烘焙 | 用当前变量求值，复杂曲线和不连续点采用近似采样。脚本和效果事件仍会单独保留 |
| 导出状态机 | 导出一个或全部控制器 | 输出 `.animation_controllers.json`，与 `.animation.json` 分别放入资源包的 `animation_controllers` 和 `animations` 目录 |

导入时会为 Catmull-Rom 和贝塞尔生成可编辑的 F-Curve 手柄，必要时给双值帧补一个很近的子帧。原始轨道与原生曲线签名一并保存。未改动时优先复用原始关键帧。修改后按当前曲线导出，三轴时间对齐且可以直接表达的贝塞尔优先写手柄。涉及非零静止旋转、约束、驱动器、四元数、NLA 或不兼容手柄时按求值结果采样。带表达式的贝塞尔导到基岩 JSON 时需要选纯数值烘焙，或先导出工程保留表达式。

纯数值模式在普通阶跃前最多提前 0.001 秒添加前值，在同一帧有两个值时最多提前 0.0001 秒添加前值。Blockbench 插值器会优先选中距离播放头小于 1/1200 秒的前一个点，两种间隔用来区分跳变时刻应显示的值。极密集的帧和不同运行时仍可能有差异。

## 如何复核播放差异

[双端实测及复现步骤](preview-comparison.md) 提供独立 Blockbench 采样插件和 Blender 的 `compare-pose` 命令，另列出 Kipfel 原动作、追加动作、负尺寸渲染和声音粒子的验证结果。下方的固定曲线样本用于开发回归。

参考版本为 Blender 5.1.2 和 [Blockbench 5.2.4 源码](https://github.com/JannisX11/blockbench/tree/a9603c8f144de07ef2fad03102fe0ef648ff014e)。测试使用该版本锁定的 Three.js 0.129.0。对照程序读取指定的可信本地源码，实际调用 Blockbench 的关键帧插值、Bedrock 动画载入、骨骼显示、层级变换和控制器编译方法。它省略了应用外壳、场景渲染和游戏环境，样本中的数值转换由测试桩完成。

测试对 1 秒动作按 1/96 秒间隔取 97 个时刻。样本含根骨骼、带静止旋转的子骨骼、非均匀缩放、双值、阶跃、Catmull-Rom 与分轴贝塞尔。下表给出最大单轴绝对差，像素指模型坐标单位。测试点是固定在两根骨骼上的局部点，比较时已计入父级运动。

| 比较对象 | 旋转（度） | 位移（像素） | 缩放 | 测试点（像素） |
|---|---:|---:|---:|---:|
| 原始动作与 Blender 播放 | 0.051785 | 0.000281 | 0.000817 | 0.003794 |
| 原始动作与未改动的工程往返 | 0 | 0 | 0 | 0 |
| 原始动作与默认导出的基岩 JSON | 0 | 0 | 0 | 0 |
| 原始动作与纯数值基岩 JSON | 0.007067 | 0 | 0.000383 | 0.002036 |
| 手动修改后 Blender 播放与新工程 | 0.051785 | 0.000397 | 0.000817 | 0.003756 |
| 手动修改后 Blender 播放与基岩 JSON | 0.051785 | 0.000397 | 0.000817 | 0.003756 |

数值只代表该样本。控制器另有优先级、重命名、混合、查询切换、跨骨架同名动作、撤销预览、保存重开与 JSON 引用检查。

在仓库根目录运行以下命令。测试会在本地执行所指版本的 JavaScript 方法，请使用可信源码。

```bash
git clone --depth 1 --branch v5.2.4 https://github.com/JannisX11/blockbench.git /tmp/blockbench-5.2.4
npm ci --prefix blockbench_plugin
blender --background --factory-startup --python-exit-code 1 --python tests/headless_blockbench_reference.py -- /tmp/blockbench-5.2.4
blender --background --factory-startup --python-exit-code 1 --python tests/headless_controller_rt.py
blender --background --factory-startup --python-exit-code 1 --python tests/headless_nested_preview_rt.py
blender --background --factory-startup --python-exit-code 1 --python tests/headless_signed_cube_rt.py
```

实现依据可从 [Keyframe](https://github.com/JannisX11/blockbench/blob/v5.2.4/js/animations/keyframe.js)、[BoneAnimator](https://github.com/JannisX11/blockbench/blob/v5.2.4/js/animations/timeline_animators.js)、[Bedrock 动画格式](https://github.com/JannisX11/blockbench/blob/v5.2.4/js/formats/bedrock/bedrock_animation.js)、[控制器](https://github.com/JannisX11/blockbench/blob/v5.2.4/js/animations/animation_controllers.js)和 [Blender 节点树更新逻辑](https://github.com/blender/blender/blob/v5.1.2/source/blender/blenkernel/intern/node_tree_update.cc)查阅。插件运行时无需下载上述源码。

## 批量处理

命令行导入先指定已有骨架的工程。若插件已安装，可在 `.blend` 路径前加入 `--addons blender_addon`，先注册自定义节点类型再读入工程。

```bash
blender -b --addons blender_addon animated.blend --python-exit-code 1 -P tools/blockblend_cli.py -- import-controllers orbit.animation_controllers.json -o with-graph.blend
blender -b --addons blender_addon with-graph.blend --python-exit-code 1 -P tools/blockblend_cli.py -- export-controllers --controller controller.animation.orbit -o saved.animation_controllers.json
blender -b --addons blender_addon with-graph.blend --python-exit-code 1 -P tools/blockblend_cli.py -- export-anim --group orbit --keep-molang -o saved.animation.json
```

省略 `--controller` 导出当前模型全部控制器。命令行保留原有纯数值默认行为，使用 `--keep-molang` 选择与新版界面默认值相同的保留模式。

## 预览范围

- 当前重点是基岩实体的离线动画制作和交付。普通骨骼动画可双向同步。控制器和动画事件以文件交换为主，跨端实时编辑前请先保存工程。
- 本地播放从当前选中的控制器开始。支持父子图、延迟、独立时钟、全局旋转与最短路径混合等常用行为。实体脚本入口列表、游戏查询、随机数、第三方扩展和复杂多层叠加仍要在目标游戏中核验。场景没有对应骨骼的动画轨保留原名和引用，不额外创建骨骼。
- 工程转换针对已支持的骨架、动作和状态字段。外部资源、图层绘画、非基岩格式的专用行为和自定义材质需要单独验证。编辑时请保留原始文件，优先另存为新工程。

基岩格式依据包括 [动画层级](https://learn.microsoft.com/en-us/minecraft/creator/reference/content/animationsreference/generated/animationgettingstarted?view=minecraft-bedrock-stable)、[控制器与变量重映射](https://learn.microsoft.com/en-us/minecraft/creator/documents/animations/animationcontroller?view=minecraft-bedrock-stable)及[动画字段](https://learn.microsoft.com/en-us/minecraft/creator/reference/content/visualreference/actor_animation.v1.8.0?view=minecraft-bedrock-stable)。渲染对照使用 [Blockbench 方块更新](https://github.com/JannisX11/blockbench/blob/v5.2.4/js/outliner/types/cube.js)、[面向设置](https://github.com/JannisX11/blockbench/blob/v5.2.4/js/preview/canvas.js)和[默认纹理着色器](https://github.com/JannisX11/blockbench/tree/v5.2.4/js/shaders)。
