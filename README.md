# BlockBlend

Blender ↔ Blockbench 实时同步插件。

- **一期（Blender → BB）**：Blender 中建模（mesh/empty 增删改、变换、重命名），近实时（防抖 80ms）同步到 Blockbench Bedrock 模型。
- **二期**：Empty 动画同步（action/fcurve → Blockbench Animation + Keyframe）。
- **三期（BB → Blender）**：点「同步到 Blender」把 Blockbench 工程全部内容（bones/cubes/animations）拉取合并进 Blender 当前场景（BB 为权威源）。
- **四期（分域权威，2026-08-04）**：**BB 做模型、Blender 做动画、BB 最终导出**。「BB 模型权威」开关：模型域（bones/cubes/UV/贴图）BB 编辑自动轮询跟随到 Blender 舞台（只读投影），Blender 只负责动画并实时推回 BB，导出在 BB。M2：动画 id 统一为 action.blockblend_id（改名不删旧建新、动画域双向 id 一致、BB 端按 uuid 复用原生 Animation）、孤儿 action 自动清理。

贴图同步在后续路线。

## 架构

```
Blender (add-on)  ──HTTP POST──►  Blockbench (plugin)
  depsgraph 监听                    net server :32456
  防抖 80ms + in-flight 去重         按 id diff
  几何/动画指纹缓存                  增删改 Group/Cube/Animation
  全量快照序列化                     单次 Undo 记录
  http.client 连接复用 (子线程)      ▲
                                   │ GET /snapshot（「同步到 Blender」按钮）
  importer.apply_snapshot ────────┘
  (BB 工程 → Empty/Mesh/action)

  ── 分域权威模式（BB 模型权威开关）──
  BB 改模型 ──GET /snapshot?domains=model──► Blender 舞台自动跟随
              （follow.py 轮询 1s + 指纹 + apply_snapshot 增量对账）
  Blender 动画 ──POST /sync?domains=animation──► BB 仅应用动画域
              （server 层用 BB 自身工程填充几何 → 几何 diff 恒空，模型不被覆盖）
```

- Blockbench 起 HTTP server，Blender 主动推送（或跟随轮询拉取）。
- 全量快照 + Blockbench 端 id diff：无状态、无漂移、易调试。
- 坐标映射 `[-x, z, y]`（X 翻号 + swap，Blender 右手系 Z-up → Blockbench 右手系 Y-up，保定向预览一致；旋转 X 分量翻号）。2026-08-04 从 mcblend 语义切回（mcblend 的 `[x,z,y]` 纯 swap 是镜像变换，Blockbench 里模型左右颠倒）。
- 动画同步（二期）：Blender 的 Empty 动画（`action` + `fcurves`）采样式导出为 Blockbench Animation；keyframe 值相对 rest pose 的 delta，坐标映射与几何一致；插值 LINEAR→linear / CONSTANT→step / BEZIER→catmullrom。
- 分域权威（四期）：模型域 BB 权威 + 动画域 Blender 权威，两个方向不重叠，天然无冲突仲裁。协议 `domains` 字段裁剪 + 接收端保护（详见 `docs/specs/2026-08-04-blockblend-bb-model-authority.md`）。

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
3. 新建 Bedrock 项目（File → New → Bedrock）。状态栏会提示「BlockBlend 监听 :32456」。

### Blender add-on

1. 把 `blender_addon/` 目录放入 Blender 的 addons 目录（macOS：`~/Library/Application Support/Blender/<版本>/scripts/addons/`），或在 VSCode 里用 Blender 扩展开发模式直接链接仓库目录。
2. Blender → Edit → Preferences → Add-ons → 找到 BlockBlend → 勾选启用。
3. N 面板（右侧侧栏）出现「BlockBlend」标签页。

## 使用

1. 两端都打开并加载插件。
*2. Blender N 面板 BlockBlend：点「开启」（端口/缩放/防抖在 偏好设置 > Add-ons > BlockBlend；默认端口 32456 需与 Blockbench 一致）。
3. 在 Blender 中建模：Add > Mesh > Cube（同步为 Blockbench cube），Add > Empty（同步为 bone/Group）。把 Cube parent 到 Empty 可建立 bone 层级。
4. 拖动、旋转、缩放、增删、重命名——Blockbench 实时跟随。
5. **动画同步**：给 Empty 添加关键帧动画（选中 Empty → 按 I 插入 location/rotation/scale keyframe），开启同步后 Blockbench 出现同名 Animation，可在 Blockbench 动画模式播放/编辑。
6. **反向同步（BB → Blender）**：在 Blockbench 中建好/改好工程，回 Blender N 面板点「同步到 Blender」——BB 工程全部内容（bone/Group → Empty、cube → Mesh、Animation → action）按 id 合并进当前场景（BB 为权威：BB 中删除的内容在 Blender 同步后也删除）。bone 组直接用 Empty 表示（顶层无父对象）；带纹理的 cube 还原每面 UV 层与材质名（enabled=false 的面跳过，负尺寸面翻转）；拉取只动带 BlockBlend ID 的对象，你自己建的无 id 对象不受影响。

### 面板控件

- **开启 / 停止 / 暂停**：单次按钮。「开启」= 启动同步并立即推送一次全量快照，之后实时跟随变更；已开启时再点「开启」= 手动对齐（重推一次）。「停止」= 停止同步（取消排队推送与重试，不再响应场景变更）；未开启时「停止/暂停」置灰。「暂停」= 暂停/恢复自动同步（暂停时编辑不影响 Blockbench，按钮变「继续」）。
- **BB 模型权威（自动跟随）**（四期）：开启后模型域归 Blockbench——BB 里建/改模型（cube/pivot/UV/层级/命名）在 ~1s 内自动跟随到 Blender 舞台；Blender 的几何改动不推回 BB（方向锁），Blender 只做动画（动画照常实时推 BB）。开启时正向推送自动裁剪为只推动画域。**注意：开启本开关时运行中的 Blockbench 插件需是新构建（含 domains 协议支持）。**
- **同步到 Blender**：从 Blockbench 拉取整个工程合并进当前场景（Blockbench 为权威源，**含动画**）。无需先「开启」；拉取后若「开启」已启用，随后推送同 id 到 BB 无变更（幂等）。**与导入 JSON 共用同一套构建算法**（mcblend 同步：pivot 绝对 + keep-transform、SPHERE bone、UV/材质）。模型权威模式下此按钮定位为**一次性迁移/全量对齐**（如首次打开 BB 工程把模型 + 现成动画带进 Blender）；日常模型对齐走「BB 模型权威」自动跟随（只模型域，不覆盖你正在做的动画）。
- **导入 JSON…**：本地选择 `.bbmodel` 或 Bedrock `geometry.json` 文件直接导入（与拉取同语义：BB 权威、按 id 合并、支持 UV/材质名）。构建技术对齐 mcblend 导入器：bone 组用 SPHERE 空对象显示（半径 0.2）、cube 顶点式重建（原点 = 枢轴）、pivot 绝对坐标；坐标映射 `[-x,z,y]` 与拉取/正向同步一致（2026-08-04 切回翻 X）。用于不启动 Blockbench 时排查模型结构；不支持动画（动画需经「同步到 Blender」…
- **时间模式**：动画 keyframe 时间映射——「帧号」= 相对 Blender 播放范围起点偏移（frame_start 映射到 Blockbench 帧 0，默认）；「时间换算」= 动画首帧归一化到 0。
- **状态框**：「已连接 / 未连接」+ 上次同步时间；失败时显示详细错误（HTTP 错误码 / 连接失败原因）；动画警告（如「N 个 mesh 动画未同步」）也在此显示。模型权威模式开启时额外显示模型跟随状态（跟随中 / 未连接 + 上次跟随时间 + 错误）。
- **对象 ID 自动管理**：无需手动指定。同步时插件为每个对象自动生成稳定 BlockBlend ID（随 .blend 保存，跨会话/重开文件不变），Blockbench 端按 id 增删改，不会因重开文件产生重复节点。

### 偏好设置（Preferences > Add-ons > BlockBlend）

- **端口**：HTTP 端口，需与 Blockbench 插件一致，默认 32456。
- **缩放**：Blender unit → block 比例，默认 16.0（1 Blender unit = 16px = 1 格）。
- **防抖(ms)**：操作后等待多久再推送，默认 80。

## 验证状态

端到端手动测试全过（2026-07-31，一期几何）：

1. Empty 作为 bone，cube parent 到它——Group 创建并跟随移动
2. 删除 cube——Blockbench 对应 cube 消失
3. 重命名——cube 名同步
4. 旋转——方向一致（含 X 翻号补偿）
*5. 暂停——点「暂停」后操作不影响 Blockbench，点「继续」恢复
6. 多 cube——不同位置/尺寸都正确

删除同步（2026-08-04 补验）：删 cube → BB 对应 cube 消失；删 Empty（bone）但其下 cube 保留 → BB Group 消失、cube 重挂 outliner 根不丢失；删 bone + 其下 cube 一起删 → BB 两者都消失。

动画同步已在真实 Blender 5.1 冒烟验证（2026-08-01）：Empty 关键帧动画 → Blockbench Animation 创建/更新/删除、时间模式切换、播放范围变更触发重新同步（length 跟随）。

反向同步已在真实 Blender 5.1 冒烟验证（2026-08-01）：BB 快照 → Empty（含 XZY 旋转映射）/Mesh（含非居中枢轴）/action（rest + delta 的 fcurve 值、插值、帧号、循环）全部正确；幂等重放不重复建对象、fcurve 不叠加；stale 对象删除、无 id 对象不动。跨语言联调：Python client GET /snapshot 拉到 BB 快照通过。

分域权威已在真实 Blender 5.1 冒烟验证（2026-08-04）：apply_snapshot(domains=('model',)) 只应用几何不创建 action；rest 重映射（BB 改 pivot → fcurve 平移、动画 delta 保持）；增量对账（同 payload 重复 apply 不重建 mesh）。跨语言联调（Node harness 32457）：POST /sync domains=['animation'] 几何被 BB 自身快照填充（bones=4 cubes=1，保护生效）、无 domains 不填充；GET /snapshot?domains=model 正常解析。M2（2026-08-04）：动画 id = blockblend_id 改名稳定（真实 Blender 5.1：id 不变 name 更新）、prune 清理孤儿 action、用户 action 保留。

自动化测试：Python 145 + TypeScript 49，全部通过（3 个 importer 用例需真实 Blender，离线跳过）。

## 已知限制

- 仅同步几何（cube 的 from/to/rotation/pivot/name + bone 层级）、UV 层与材质名、Empty 动画。**纹理位图不随快照传输**（体积/URL 不可靠）：材质名与 UV 已精确还原，贴图需在 Blender 里手动指定图像文件；per-face 纹理差异（BB 高级用法）暂按 cube 主纹理归一化。
- **动画仅 Empty（bone）可同步**：Bedrock 格式只有 bone 能动画，mesh 的动画被忽略并在面板提示（Blockbench 官方约束）。
- **动画只读活动 action（NLA 多轨道不展开）；共享 action 的多个 Empty 合并为一个 Blockbench Animation。**动画 id = `action.blockblend_id`（首次序列化生成 uuid 写回，随 .blend 保存）——改名不删旧建新；反向拉取按同一 id 复用 action（动画域双向 id 一致）。无引用的插件管理 action 在动画推送时自动清理（`prune_orphan_actions`）；用户自建 action（无 blockblend_id）不碰。
- **动画 length 跟随 Blender 播放范围**（`(frame_end−frame_start)/fps`），不是 keyframe 覆盖范围；改 Blender 时间轴起止帧会触发重新同步。keyframe 时间相对播放范围起点偏移（帧 0 < frame_start 时 clamp 到 0）。
- Blender BEZIER 插值降级为 Blockbench catmullrom（视觉近似，非精确贝塞尔）。
- 动画级 diff 整条重建：在 Blockbench 手动编辑的动画会被下次同步覆盖（Blender 是权威，与几何一致）。
- **反向同步为手动拉取**（BB 编辑不自动推 BL）；拉取后播放范围只扩不缩（保证动画可完整播放）。
- **反向同步动画时间**：frame 模式精确 round-trip（帧号直映）；normalized 模式 lossy（BB 无首帧信息，首帧归 0）。
- **全新 BB 工程（从未经 Blender 推送）拉取后再开启正向同步**：BB 端会产生同名重复节点（id 反查无记录）；经 Blender 推送过的工程无此问题。
- 拉取只动带 BlockBlend ID 的对象：BB 中删除的内容在 Blender 侧对应对象被删除；用户自建无 id 对象不受影响。
- Blockbench 端整次 diff 合并为单条 Undo（设计决策，避免拖动产生几百条 undo）。
- cube 的 `size` 保留小数，不强制取整。
- Blockbench 格式必须是 Bedrock；切到其他格式会提示并跳过应用。
- 单窗口同步（连一个 Blockbench 实例）。
- 断连后自动重试：发送失败按 1s→2s→4s→8s→10s 指数退避（封顶 10s），成功后清零；无需手动干预。
- **分域权威模式（四期）**：模型权威模式下 Blender 手动编辑模型对象（拖 Empty 摆 pose）不推回 BB，且在下一次 BB 快照变化时被覆盖（Blender 侧无「只读」强制，仅靠方向锁忽略；漂移提示留 M2）；跟随删除 bone 时其 action 绑定不自动解除（孤儿引用，动作数据仍保留在 data.actions，留 M2）；模型跟随用 1s 轮询（BB 端无类型化工程变化事件），编辑延迟 ~1s。

## 开发

### 项目结构

```
blockblend/
├── blender_addon/        # Blender add-on（纯 Python）
│   ├── coord.py          # 坐标转换纯函数（可单测，无 bpy 依赖）
│   ├── serializer.py     # 场景 → 协议 payload（含 domains 域裁剪）
│   ├── client.py         # HTTP POST/GET（子线程；get_snapshot 支持 domains query）
│   ├── watcher.py        # depsgraph + 防抖 timer（模型权威模式方向锁）
│   ├── follow.py         # BB 模型权威跟随：轮询 GET /snapshot?domains=model + 指纹
│   ├── props.py / ui.py  # 属性与 N 面板（含「BB 模型权威」开关）
│   └── __init__.py
├── blockbench_plugin/    # Blockbench 插件（TypeScript + esbuild）
│   ├── types.ts          # 协议类型（含 domains 字段）
│   ├── diff.ts           # 快照 diff（纯函数，可单测）
│   ├── server.ts         # net TCP + 极简 HTTP（GET /snapshot?domains=、POST 模型域保护）
│   ├── applier.ts        # 应用 diff 到 Blockbench
│   ├── index.ts          # BBPlugin.register 入口
│   └── build.mjs
├── protocol/schema.json  # 协议 JSON Schema
├── tests/                # Python 单测
└── docs/                 # 设计文档与实现计划
```

### 跑测试

```bash
# Python（需 pytest）
python -m venv .venv && .venv/bin/pip install pytest
.venv/bin/python -m pytest tests/

# TypeScript（在 blockbench_plugin/ 下）
node --test --experimental-strip-types *.test.ts
```

### 跨语言联调（无需 GUI）

```bash
# 终端 1：起 Node server（mock Blockbench 全局）
node --experimental-strip-types blockbench_plugin/e2e_harness.mjs

# 终端 2：用 Python 序列化器 + client 打它
.venv/bin/python -c "..."   # 见 blockbench_plugin/e2e_harness.mjs 顶部注释
```

## 设计文档

- [设计 spec](docs/specs/2026-07-30-blockblend-design.md)
- [动画同步 spec（二期）](docs/specs/2026-08-01-blockblend-animation-sync.md)
- [反向同步 spec（三期）](docs/specs/2026-08-01-blockblend-reverse-sync.md)
- [分域权威 spec（四期：BB 做模型、Blender 做动画、BB 导出）](docs/specs/2026-08-04-blockblend-bb-model-authority.md)
- [实现计划](docs/plans/2026-07-30-blockblend.md)
- [二期动画实现计划](docs/plans/2026-08-01-blockblend-animation-sync.md)

## 后续路线

1. 纹理位图传输（材质名 + UV 已就绪，缺位图与 per-face 材质差异）
2. 分域权威 M3（可选）：BB 事件驱动替代轮询、本地几何漂移检测提示
3. 协议级增量推送（Blender 端几何指纹缓存已落地，仅剩未变化对象的网络传输优化）
4. 多会话（同时连多个 Blockbench 窗口）
