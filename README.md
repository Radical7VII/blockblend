# BlockBlend

BlockBlend 让你在 **Blender** 中独立制作并导出基岩版模型、动画、动画控制器与贴图。需要实时对照时，还可以连接 **Blockbench**，双向编辑 Bedrock 实体与 Generic 模型。

> **[方块建模、箱型 UV 与吸附](docs/modeling-workflow.md)** · **[动画、嵌套控制器与效果预览](docs/animation-workflow.md)** · **[双端实测及复现步骤](docs/preview-comparison.md)**
> 请使用当前源码或本次预览包体验方块面板、Molang、粒子、声音和负尺寸外壳。下文的 v0.2.0 历史发布包不含这些新增功能。

从默认 Cube 开始，或用 **Shift+A → 网格 → 立方体** 添加零件。在物体模式下按 `I` 插入关键帧，用原生动作编辑器和曲线编辑器修改动画。选中方块就能从 **文件 → 导出** 写出 `.bbmodel`、`.geo.json` 和 `.animation.json`。只有需要关节或控制器时才需要骨架。

---

## 核心特性

- **单端口双向实时联动（默认 `:32456`）**：
  - **Blender → Blockbench**：编辑几何、骨骼、材质 UV、隐藏状态与关键帧后，确认操作即增量推送；姿态模式下拖动骨骼不插帧也能实时预览，按 `I` 插帧平滑接管。
  - **Blockbench → Blender 原地热同步**：在 Blockbench 修改几何、骨骼、动画或使用画笔（Paint Mode）绘制贴图并确认后，原地更新 Blender 中的活动模型、动作库与同名打包图像。
  - **交互状态协同**：自动联动 **编辑/姿态模式**、**当前活动动画**、**时间轴播放头**、**选区**，以及可选的 **3D 视口视角**，并自动将 Blockbench 的多轨叠加动画与 Molang 变量带入 Blender 预览。
- **Blender 原生建模与属性面板**：
  - **N → BlockBlend → 方块建模** 提供像素边长和[箱型 UV 与贴图](docs/modeling-workflow.md#贴图模板)。原生 `S` 与缩放手柄可按每个方块的边长取整。生成时可选 16× 至 512× 像素密度并预览 UV 和 PNG 尺寸。默认贴合实际宽高，可勾选正方形（1:1）、2 的幂或 16 的倍数。缩放确认后可自动扩图或裁掉透明边。移动使用原生增量或绝对网格，UV 编辑器按图像像素角点对齐，绘制使用 Texture Paint。
  - 支持普通立方体、`Shift+D` 副本和通过 `Ctrl+P → 骨骼` 刚性绑定的方块。
  - **物体属性 / 骨骼属性** 直接集成 `外扩 (px)`、`镜像 UV`、Poly Mesh `着色` 与 `在 Blockbench 中隐藏`。
  - 支持将绑定到骨架的新网格以 **Poly Mesh**（基岩版 Blockbench 需搭配 MesHY）同步或导出。
- **高保真动画与 Molang 工作流**：
  - 在 **物体属性 → BlockBlend · 动画** 中按文件管理骨架动作，支持新建、复制、重命名、变速和逐条写回。关键帧使用 Blender 原生的动作编辑器和曲线编辑器。
  - **插值与烘焙**保留未改动的 Catmull-Rom、贝塞尔手柄和双值关键帧。IK、骨骼约束、驱动器、F-Curve 修改器、用户 NLA 等复杂动画按求值结果采样。
  - **节点式动画控制器**支持动作和子图槽、独立播放时钟、条件转移、权重、混合及进入退出脚本。播放时可用数字键测试分支，导出父图会带上引用的子图。
  - **Molang 与效果预览**支持从动作生成开关和滑块，在时间轴或控制器里看挂点粒子、听音效。可关联客户端实体解析资源和动画别名。
  - **负尺寸渲染**保留有符号的方块、膨胀、镜像 UV 和反向外壳。选中方块后在 N → BlockBlend 切换贴图面向。点击「Blockbench 光照」可在材质预览和渲染时使用默认方向光照近似。

---

## 组件资产编辑器

从任意区域左上角的 **编辑器类型 → BlockBlend 组件资产** 切换，或用 **3D 视图 → N → BlockBlend → 组件资产编辑器** 在旁边分屏。**文件 → 导入 → BlockBlend 组件资产浏览器** 也会打开同一编辑器。插件通过 Blender 的自定义节点编辑器子类型提供独立区域，不需要生成节点或把整个目录导入场景。

1. 点击左上方的 **选择组件目录**，指定组件或资源包。未绑定目录的场景首次打开时会读取首选项里的默认组件目录。左栏按模型文件夹列出目录，可折叠和拖动分隔线。切换目录、刷新工作目录也可用 **库（Library）** 菜单。目录和扫描结果随 `.blend` 保存，插件不向 Blender 原生资产库添加条目，也不在资源包生成资产索引。
2. 用顶部搜索框按标识或相对路径查找，用漏斗按贴图、动画关联情况筛选。显示菜单可切换缩略图或列表、调整大小和排序、开关透明棋盘格。缩略图显示默认贴图、透明裁切与半透明叠层。默认目录、缩略图大小、模型切换时的可见性、材质预览和视口取景都在 **编辑 → 首选项 → 插件 → BlockBlend** 设置。
3. 在物体模式下，把缩略图拖到同一窗口的 **3D 视口**，松开鼠标加载模型、已识别的 PNG 和骨骼动作。拖动中按 **Esc** 取消。初次放置的位置只用于场景摆放，写回时不会改变模型原点。再次打开同一模型会切回已有骨架并保留编辑和位置。也可以双击或按 **Enter** 打开并取景。
4. 回到物体模式，确认活动模型后点击 **资产（Asset）→ 写回活动模型**，也可在右侧详情或 3D 视图的 **N → BlockBlend** 保存。仅选中缩略图不会更换写回对象。打开与写回前请暂停 Blockbench 实时同步。

| 默认操作 | 功能 |
|---|---|
| 滚轮、中键拖动 | 上下浏览，鼠标在目录区域时可用滚轮单独滚动目录 |
| Ctrl + 滚轮、触控板捏合、小键盘加减 | 改变缩略图大小，自动调整每行数量 |
| Shift + 滚轮、Page Up、Page Down | 翻页 |
| 方向键、Home、End | 选择相邻、首个或末尾的模型 |
| Ctrl / Shift + 单击、B | 加选、连续选择或框选 |
| A、Alt + A、Ctrl + I | 全选、取消选择、反选 |
| Ctrl + C、Ctrl + Shift + C | 复制选中项的模型标识或文件路径 |
| R、退格键、小键盘句号 | 刷新工作目录、回到上级目录、定位选中项 |
| 左键拖入 3D 视口 | 按鼠标落点放置，默认使用 3D 游标所在的水平面，侧视时使用游标深度 |
| T、N | 分别显示或隐藏左侧目录与右侧资产详情 |

插件识别标准 UTF-8 JSON 的 `minecraft:geometry`。按同一资源包内客户端实体或附加物的几何标识查找关联，优先选择同别名贴图，其次为默认贴图。单几何实体可在侧栏切换多张 PNG。动画按标识在 `animations/` 内定位。无实体关联时尝试同文件名的 PNG 与动画文件。动态渲染控制器的条件选择、动画控制器和非 PNG 图像不自动写回。新动作先在物体属性里选择保存位置。文件移动或关联改变后请重新扫描。

写回会保留原几何标识、贴图尺寸和可见边界，以及同文件内其他模型、其他动画。共享资源改动会影响其他引用它的模型。改动过的 JSON 会重新排版。写入前检查冲突，并在原文件旁保留上一版 `.blockblend.bak`。若发生冲突，可以用 **资产（Asset）→ 解除活动模型关联** 保留场景副本，再打开磁盘版本。Blender 撤销不会撤销磁盘写入，游戏端生效时间取决于资源包重新加载。

## 环境要求

- **Blender**：3.6 及以上（推荐 4.4 – 5.3）
- **Blockbench**：仅对比预览需要桌面版（插件需使用桌面端 `net` 模块监听本地端口）
- **Node.js 18 或更新版本** 用于本地运行 MolangJS 1.7.1、Wintersky 1.4.0、控制器和表达式数值烘焙。依赖已随 Blender 插件打包。普通关键帧编辑和控制器文件读写无需启动 Node.js。

---

## 安装指南

### 方式一：下载 Release 安装包（推荐）

前往 [GitHub Releases](https://github.com/Radical7VII/blockblend/releases) 下载对应版本的两个产物：

1. **安装 Blender 插件**：
   - 下载 `blockblend-blender-addon-v0.2.0.zip`（**不要解压**）。
   - 打开 Blender → `编辑（Edit） → 偏好设置（Preferences） → 插件（Add-ons） → 从磁盘安装（Install from Disk...）`，选择该 `.zip` 文件并勾选启用 **BlockBlend**。
2. **安装 Blockbench 插件**：
   - 下载 `blockblend.js`。
   - 打开桌面版 Blockbench → `文件（File） → 插件（Plugins） → 从文件加载插件（Load Plugin from File）`，选择 `blockblend.js`。
   - 加载成功后，打开或新建任意模型工程，底部状态栏会显示 `BlockBlend 监听 :32456`。

### 方式二：从源码安装（适合开发与调试）

1. **构建 Blockbench 插件**：
   ```bash
   cd blockbench_plugin
   npm install
   node build.mjs
   ```
   构建产物输出到 `blockbench_plugin/dist/blockblend.js`，按上述方式在 Blockbench 中加载即可。

2. **链接 Blender 插件**（推荐软链，修改源码后在 Blender 重载插件即可生效）：
   ```bash
   # macOS 示例（请将 <版本> 替换为你的 Blender 版本号，如 5.3）
   ln -s /path/to/blockblend/blender_addon ~/Library/Application\ Support/Blender/<版本>/scripts/addons/blender_addon
   ```
   然后在 Blender 的 `偏好设置 → 插件` 中搜索并启用 **BlockBlend**。

---

## 从模型到资源包

1. 选默认立方体或按 **Shift+A → 网格 → 立方体**，打开 **N → BlockBlend → 方块建模**。要修改现有资源，可从 **文件 → 导入** 导入 `.geo.json` 或 `.bbmodel`。
2. 用 `S` 缩放、`G` 移动方块。新模型可点「生成箱型 UV 与贴图」，再点「编辑 UV」进入原生 UV 编辑器。已有逐面 UV 的模型可以沿用原图。选中骨骼后点「新建挂点」创建可移动、可旋转的 Locator。
3. 给独立方块在物体模式按 `I`，或给绑定后的姿态骨骼按 `I`。也可以选中现有骨架，从 **文件 → 导入** 追加 `.animation.json`。
4. 需要状态机时选骨架，在 **N → BlockBlend → 动画控制器** 新建状态图，或从 **文件 → 导入** 加载控制器。点击状态里的铅笔按钮打开对应动作，用节点顶栏「预览」检查过渡。
5. 从 **文件 → 导出** 选择目标。普通立方体按选区导出，普通骨架按当前动作导出。使用了动作库的模型还可按组批量导出、记录路径和重新导出。

| 输出 | 选择 |
|---|---|
| `.geo.json` 1.12.0 | 默认 `geometry.<骨架名>`，可改标识符。默认按旋转、外扩后的方块和网格包围盒计算可见范围，也可手填宽、高、中心偏移。整体平移箱型 UV 后保留新偏移，单独修改矩形面后按面输出。 |
| `.animation.json` 1.8.0 | 导出当前 Action、指定分组或按组批量输出。界面默认保留 `pre/post`、Catmull-Rom、表达式和动画级 Molang 字段。可勾选纯数值烘焙，复杂曲线和跳变使用采样近似，表达式取决于测试变量。 |
| `.animation_controllers.json` | 文件菜单可导出当前模型全部控制器，节点顶栏导出当前图和引用的子图。 |
| `.hitbox.json` 1.0 | 随动画自动配对，或只导出当前动作的判定框与刀光轨。只写有生效标记的动作与 tick。 |
| `.bbmodel` 5.0 / PNG | 工程含骨架、挂点、动作、动画事件、控制器、预览变量和内嵌贴图。也可把引用的图像单独导出到资源包贴图目录。 |

跨型号共用的动画可能引用当前模型没有的骨骼。这些轨道保存在 Action 中，不能在当前骨架上摆姿；导出动画仍会还原。工程中用不参与模型导出的空组承接它们，原始几何不增加骨骼。

### 判定框与刀光轨

在 **N → BlockBlend** 或 3D 视图菜单新建 Hitbox / Blade Trail。选中的骨骼是父级，未选骨骼时挂到骨架根。它们是立方体 Empty，不进入模型、工程、基岩动画或实时同步。移动、旋转、缩放线框来定位；刀光默认沿缩放后最长的局部轴，也可指定 X、Y、Z，负端为根，正端为尖。

选中标记可编辑生效开关、命中分组、伤害与冲击倍率、停顿 tick 和特效标签。鼠标放在开关上按 I，或点开启/关闭插帧。第 3–7 帧生效时，在第 2 帧关、第 3 帧开、第 8 帧关。生效时名称与线框置前显示。新建标记绑定当前动作，无当前动作时通用；可改绑或设为全部动作。不同动作需要不同窗口时，分别建标记。

导出当前、分组或批量动画时，默认在动画旁写同名 `.hitbox.json`，可在骨架上指定单独目录和采样率。全部未生效时不写文件，也不会删除以前的文件。默认每秒 30 tick，帧 1 是 tick 0；非 30 fps 工程按秒换算并求值子帧。

脚本示例（`arm` 是已导入的骨架，`action` 是其托管 Action）：

```python
from blender_addon.exporter_hitbox import create_marker

for kind in ('hitbox', 'trail'):
    create_marker(arm, kind, bone='hand', action=action, active_frames=(3, 7),
                  location=(0, .5, 0), rotation=(0, 0, 0), scale=(.5, 2, .5),
                  display_size=.25, trail_axis='Y', hit_group='swing',
                  damage_mult=1., impact_mult=1., stop_ticks=2, vfx_tag='glow')
```

`location` 从骨头起点算起，使用 Blender 局部单位；旋转是 XZY 欧拉弧度。省略 `action` 表示所有动作，省略 `active_frames` 表示始终生效。`key_active(obj, frame, active)` 可追加窗口。

读取协议：顶层 `format_version: "1.0"`、`fps`、`units: "blocks"`、`scale_applied`（默认 1）。`animations[完整动画名]` 下有 `animation_length`（秒）和 `frames[十进制 tick 字符串]`。缺帧即未激活，不能延用上一帧。每帧含 `hitboxes` 和 `trails` 两个数组；每项有 `name`、`hit_group`（空时用完整动画名）、`damage_mult`、`impact_mult`、`stop_ticks`、`vfx_tag`。框另有 `center`、`half_extents` 和与半长一一对应的三条右手正交单位向量 `axes`；轨另有 `base`、`tip`。点相对骨架原点，16 像素为 1 方块，+X 模型左、+Y 上、−Z 前。`--scale` 已乘入点和半长，不要重复缩放。

## Blender 无头制作

在仓库根目录运行。`blender` 可换成 Blender 5.2 可执行文件的完整路径；已有 `.blend` 要放在 `--python` 之前。动画输入可以是目录或多个文件。多骨架时用 `--armature 名称` 选择。

```sh
blender -b --python-exit-code 1 -P tools/blockblend_cli.py -- import-geo rig.geo.json --texture paint.png -o rig.blend
blender -b rig.blend --python-exit-code 1 -P tools/blockblend_cli.py -- import-anim animations/ -o animated.blend
blender -b animated.blend --python-exit-code 1 -P tools/blockblend_cli.py -- export-geo --identifier geometry.rig -o out/rig.geo.json
blender -b animated.blend --python-exit-code 1 -P tools/blockblend_cli.py -- export-anim -o out/current.animation.json
blender -b animated.blend --python-exit-code 1 -P tools/blockblend_cli.py -- export-anim --group walk --keep-molang -o out/walk.animation.json
blender -b animated.blend --python-exit-code 1 -P tools/blockblend_cli.py -- export-anim --batch -o out/animations
blender -b animated.blend --python-exit-code 1 -P tools/blockblend_cli.py -- export-anim --with-hitbox --hitbox-dir behavior/ --batch -o out/animations
blender -b animated.blend --python-exit-code 1 -P tools/blockblend_cli.py -- export-hitbox --group walk --fps 30 --scale 1 -o behavior/walk.hitbox.json
blender -b animated.blend --python-exit-code 1 -P tools/blockblend_cli.py -- export-bbmodel -o out/rig.bbmodel
blender -b animated.blend --python-exit-code 1 -P tools/blockblend_cli.py -- export-png -o out/textures/entity
blender -b --addons blender_addon animated.blend --python-exit-code 1 -P tools/blockblend_cli.py -- compare-pose walk.bbpose.json -o out/walk.report.json
blender -b --python-exit-code 1 -P tools/blockblend_cli.py -- roundtrip-check rig.geo.json animations/ --texture paint.png
```

`export-hitbox` 与 `export-anim` 都支持当前动作、`--group` 或 `--batch`；批量时 `-o` 为目录。`export-anim --no-hitbox` 只写基岩动画。`--fps` 和 `--scale` 只影响标记文件。

`roundtrip-check` 适用于数值向量轨：只在临时目录写出，核对几何、分组、关键帧、工程引用与 PNG，打印各项最大误差（要求小于 0.001）。有意改变采样点的烘焙不属于等值往返。

## 可选：3 步开始双向对比预览

1. **准备 Blockbench 端**：确认 Blockbench 已加载插件且处于打开了某个模型工程的状态（状态栏提示 `BlockBlend 监听 :32456`）。
2. **导入模型到 Blender**：选择 **文件 → 导入 → Blockbench 在线模型和动画**。
   - 若你只是想从空场景或离线文件开始，也可以通过 `文件 → 导入 → BlockBlend` 导入 `.bbmodel` 或 `.geo.json`。
3. **开始创作**：
   - 从 Blockbench 拉取后自动开启双向联动。从文件导入模型则暂停联动。
   - **建模**：移动、旋转、缩放、添加方块、展开 UV 或设置外扩，松手确认操作后自动增量同步到 Blockbench。
   - **动画**：切换到骨架的 **姿态模式（Pose Mode）**，Blockbench 会同步切到 **动画模式（Animate）**；摆动骨骼即可在 Blockbench 实时预览，按 `I` 插入关键帧后自动推送关键帧数据。

> **安全提示**：切换到另一个 `.blend` 文件时，自动同步会自动暂停，防止误把新文件覆盖到当前 Blockbench 工程；需要同步时再点击「开始同步」即可。

---

## 功能与使用说明

### 1. 3D 视口侧栏（N 面板 → BlockBlend）

打开 3D 视口右侧边栏 `BlockBlend`：

- **活动模型选择器**：当场景中有多套 BlockBlend 模型时，在此选择当前参与同步与动画编辑的「活动模型」（新导入的模型会自动设为活动模型）。
- 选中普通立方体会显示导出选区和原生动作编辑器入口。选中已登记模型时还会显示当前动作、基岩版循环状态和 X 镜像复制。

- **文件与网格工具**可用于导入模型和动画、编辑分组、位置与尺寸取整、创建挂点、独立导出和重导。原有「导出基岩版 Poly Mesh」可单独输出 MesHY 网格。

#### 折叠子面板：Blockbench 实时对比预览（可选）

- **顶部状态栏**：显示当前同步状态（`确认后自动同步` / `自动同步已暂停` / `编辑中，等待确认…` / `同步冲突` 等）、**「暂停 / 开始同步」** 按钮，以及右侧的 **齿轮图标**（一键打开插件偏好设置）。
- **视角同步（实验）**：勾选后可双向同步 Blender 主 3D 视口与 Blockbench 的观察视角。
- **目标工程与冲突处理**：显示当前绑定的 Blockbench 工程名称及版本；如果两边工程被切换导致不匹配或版本过期，面板会提示并给出 **「重新拉取当前工程」** 或 **「强制同步并重新绑定」** 按钮。
- **完整推送到 Blockbench**：手动强制推送一次完整模型与动画（不依赖自动同步开关）。
- **仅从 Blockbench 导入动画**：仅拉取更新动画库而不重建模型几何。
- **另导入一套模型与动画 / 拉取并替换当前模型**：手动全量拉取 Blockbench 当前工程；默认在场景中新增一套模型，若在偏好设置中开启「拉取时替换活动模型」则会先替换当前活动模型再导入。

---

### 2. 建模、UV 与显隐控制

- **添加方块**用 Blender 原生的 `Shift+A → 网格 → 立方体`。1 Blender 单位等于 16 个模型像素。每个物体保持八个角、六个矩形面。需要关节时选方块，再选骨架并在姿态模式选择骨骼，用 `Ctrl+P → 骨骼` 绑定。
- **X 镜像复制**：
  - 选中一个或多个对象，在 N 面板点击 **「X 镜像复制」**，自动以 X 轴镜像生成对称方块或网格，并智能替换命名（如 `left` ↔ `right`、`Left` ↔ `Right`、`.L` ↔ `.R`）。
- **方块与 Poly Mesh 属性**（`属性面板 → 物体属性 → BlockBlend`）：
  - **Cube（方块）**：可调 `外扩 (px)`（制作盔甲层/外套层）与 `镜像 UV`。
  - **Poly Mesh（普通多边形网格）**：可切换 `着色`（`平直` / `平滑`）。
- **骨骼显隐与属性**（`属性面板 → 骨骼属性 → BlockBlend 骨骼组`）：
  - 可切换 **「在 Blockbench 中隐藏」**，并查看该骨骼组对应的 `Pivot (px)` 与 `Rotation (°)`；在 Blender 3D 视口直接按 `H` 键隐藏/显示骨骼或网格同样会实时同步到 Blockbench。
- **UV 与贴图热重载**：
  - 严格方块会按 Blender 当前 UV 层反算六面 UV 矩形与 0/90/180/270° 旋转；支持多材质槽映射 Blockbench 的逐面贴图。
  - 在 Blockbench **Paint Mode** 中绘制贴图后，Blender 中同名打包图像会自动原地刷新（无需重新导入模型）。
- **Poly Mesh 同步注意**：
  - 绑定到已导入模型骨骼的新网格，规则长方体走方块通道，其他拓扑走 Poly Mesh 通道。若你的 Blockbench 工程为基岩版格式，使用 Poly Mesh 需要在 Blockbench 安装并启用 [MesHY](https://github.com/Shadowkitten47/Meshy) 插件。

---

### 3. 动画与多动画管理

选中骨架，打开 **物体属性（橙色方框图标）→ BlockBlend · 动画**。面板在「变换」等原生栏目下方。选到模型的子网格时，点面板里的「编辑 … 的动作」切到对应骨架。普通骨架可在这里选择「启用基岩版动画」。

#### 创建与管理多个动画

1. **新建** 设置名称、分组和循环方式，沿用时间轴的开始帧和结束帧。文件夹按钮导入动画 JSON，资源库按钮搜索当前资源包 `animations/` 下的其他动作。搜索框只筛选当前骨架已加载的动作。
2. 点名称切换动作，恢复它的播放头和起止帧。点三角形预览。点「姿态」进入姿态模式，选中骨骼按 `I` 插帧。「打开动作编辑器」会复用已有编辑器，或在视口下方新开一个。动作、时间轴和曲线编辑器保留 Blender 原生界面。
3. 右键动作或点行末箭头，选择复制、粘贴、创建副本、循环方式、变速、重命名、卸载、删除或属性。起止帧控制导出时长。点「变速」按倍数调整关键帧、曲线手柄和事件。
4. **Ctrl+S** 保存 Blender 工程。动作名前出现 `*` 表示有改动。点击 **保存动作** 写回该条动画 JSON，成功后显示「已保存」。首次可新建文件或追加到已有文件。文件名旁的按钮保存该文件中已加载的动作，顶部磁盘按钮确认后保存当前骨架已关联的全部动画。组件内的动画也可随模型一起写回。单独导入的目录外文件只从动画面板保存。

重命名保留源 JSON 中的动作标识。卸载保留 Blender Action，删除会移除未被其他对象使用的 Action，两者都保留磁盘文件。新动作写入动画文件后仍需在客户端实体或控制器里引用。保存 `.blend` 可保留当前关联。详见[动画工作流](docs/animation-workflow.md)。

多选独立方块时，把各自当前动作按时间线合并为一段，活动物体的动作名优先。导出使用第 1 帧作为几何基准，在文件中按物体原点分组，场景里保留原始对象和可编辑曲线。

#### 实时摆骨与动画烘焙
- 对导入的模型，「自动切换 REST/POSE」会在姿态模式显示 `POSE`，在物体和编辑模式显示 `REST`。原生骨架继续使用 Blender 自己的姿态显示设置。
- **实时摆骨预览**：在姿态模式下拖动骨骼（不插帧）会在 Blockbench 实时预览当前帧姿势；随后按 `I` 插帧时预览平滑移交给真实关键帧，不会跳回上一帧。
- **复杂动画自适应烘焙**会对 IK 约束、复制旋转或位置、驱动器、未受管控制骨、F-Curve 修改器、用户 NLA、四元数及多圈旋转等通道细分采样和简化。采样误差与素材有关，详见[开源对照测试](docs/animation-workflow.md#如何复核播放差异)。

#### Molang 表达式帧与本地预览
- **编辑表达式** 在 **物体属性 → BlockBlend · 动画 → Molang 表达式** 中操作。
  1. 在姿态模式选中骨骼并把时间轴移到目标帧；
  2. 点击 **「编辑选中骨骼当前时间的表达式」**，选择 `rotation / position / scale` 并填入 X/Y/Z Molang 表达式（如 `math.sin(query.anim_time * 360) * 15`）；勾选「删除这个表达式帧」可清除当前帧表达式。
  3. 面板会列出当前骨骼已有的表达式帧，点击时间即可跳转。
- **在 Blender 中预览**：勾选 **「在 Blender 中预览」**，可在 **预览变量** 中按行填入 `query.foo = 1` 或 `variable.foo = 1`（也会自动跟随 Blockbench 当前叠加动画与变量）；修改数值关键帧后可点击 **「更新预览曲线」** 刷新。本地预览仅修改临时叠加姿态，不会覆盖你原有的关键帧。

---

## 插件偏好设置

低频及全局行为开关统一收纳在插件偏好设置中。

### Blender 端设置
入口：`编辑 → 偏好设置 → 插件 → BlockBlend`（也可直接点击 N 面板右上角的 **齿轮按钮** 直达）：

- **连接与同步**
  - **端口**：HTTP 通信端口，默认 `32456`（需与 Blockbench 一致）。
  - **缩放(Blender→Block)**：比例换算系数，默认 `16.0`（`1 Blender unit = 16 px = 1 格`）。
  - **防抖(ms)**：操作确认后等待推送的延迟，默认 `80`。
  - **BB→BL 原地热同步**：新场景默认开启，接收来自 Blockbench 的模型与贴图增量更新（默认开启）。
  - **拉取时替换活动模型**：手动全量拉取前是否先删除当前活动模型再导入（默认关闭，即另导入一套）。
- **交互联动**
  - **自动切换 REST/POSE**：在对象/编辑模式显示静止姿态，在姿态模式显示当前动画（默认开启）。
  - **实时摆骨预览**：姿态模式下移动骨骼未插帧时实时同步预览到 Blockbench（默认开启）。
  - **双向选区联动**：双向同步当前选中的骨骼、方块与网格（默认开启）。
  - **视角同步（实验）**：新场景默认双向同步主 3D 视口视角（默认关闭）。
- **调试**
  - **调试日志**：打印详细同步数据到终端控制台，默认开启。
  - **调试:只同步前N个cube**：限流同步数量排查大模型问题，`0` 表示不限制。

### Blockbench 端设置
入口：`文件 → 偏好设置 → 设置 → BlockBlend`：
- **BlockBlend 调试日志**：控制 Blockbench 控制台调试输出（默认开启）。
- **调试:只同步前N个cube**：限流测试用，默认 `0`。
- 如需自定义端口，可在 Blockbench 设置中配置 `blockblend_port`（默认 `32456`）。

---

## 常见问题与注意事项

1. **为什么 Blender 的网格是隐藏/显示的，或者没切进动画？**
   - 检查是否启用了「自动切换 REST/POSE」以及当前是否处于姿态模式（Pose Mode）。在对象/编辑模式下骨架会自动切为 `REST` 以便精确建模。
2. **为什么 Poly Mesh 在 Blockbench 基岩版工程中同步失败？**
   - Blockbench 官方基岩版格式默认不支持 `poly_mesh`，需在 Blockbench 安装并启用 [MesHY](https://github.com/Shadowkitten47/Meshy) 插件。
3. **为什么 Java 模型（非居中坐标系 `0..16`）导入 Blender 后位置居中了？**
   - 插件在拉取时会自动对角点原点模型做 X/Z `-8` 居中以对齐 Blockbench 视口与 Bedrock 预览习惯，回推 Blockbench 时会自动对称还原。
4. **动画长度和 Blockbench 不一致？**
   - 对于动作列表中的基岩版骨骼动作，开始帧就是 `0` 秒。导出时长为 `(结束帧 − 开始帧) / (fps / fps_base)`。例如 24 FPS 下，第 1 到 25 帧和第 11 到 35 帧都是 1 秒。导入时保留非整数帧，避免改变已有动作的节奏。
5. **开启「在 Blender 中预览」Molang 报错提示找不到 Node？**
   - Molang 本地预览使用与 Blockbench 同版本的 MolangJS 引擎（通过 `node` 进程调用），请确认系统已安装 Node.js 且在 `PATH` 中可见；未安装时不影响 Molang 表达式本身往 Blockbench 同步。

---

## 开发与测试

### 目录结构

```text
blockblend/
├── blender_addon/        # Blender 插件（Python）
├── blockbench_plugin/    # Blockbench 插件（TypeScript + esbuild，构建输出 dist/blockblend.js）
├── protocol/schema.json  # BL ↔ BB 同步协议定义
├── tests/                # Python 单元测试与 Blender 无头真机回归脚本
├── tools/                # Blender 命令行、逐帧比对和插件打包
└── docs/                 # 设计文档与 Blockbench 源码研究笔记
```

### 运行测试

```bash
# Python 测试（需要 Python 3.10+、NumPy、pytest 和本机 Node.js）
python3 -m pytest tests/ -q

# 在一次性的 Blender 出厂场景验证箱型贴图、原生缩放和 UV 编辑器
blender -b --factory-startup --python-exit-code 1 -P tests/headless_texture_growth_rt.py
blender --factory-startup --enable-event-simulate -p 16 50 1600 970 -P tests/gui_pixel_snap_rt.py

# TypeScript 类型检查、单测与打包（在 blockbench_plugin/ 下）
cd blockbench_plugin
npm ci
npm test
npx tsc --noEmit
npm run build
npm run build:preview
cd ..
python3 tools/package_addon.py
```

安装包生成在 `dist/BlockBlend-Blender.zip`。仓库已包含本地预览依赖，仅重新打包时可直接执行最后一条。修改依赖时先运行 `build:preview`，以便同步生成运行库和四份开源许可。

更多底层协议、坐标系与设计细节可查阅 [docs/specs/](docs/specs/) 与 [docs/blockbench/README.md](docs/blockbench/README.md)。
