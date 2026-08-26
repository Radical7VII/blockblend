# BlockBlend 设计文档：动画同步（二期）

- 状态：**已实现（2026-08-01，旧 Empty 体系：`serializer.serialize_animations` 采样式导出 + rest delta）**。**mcblend/armature 场景 BL→BB 已迁移（2026-08-23，F3）**：现役 `serialize_mc` 输出 pose bone keyframe delta + pose 预览（见 `docs/specs/2026-08-23-blockblend-features.md` D3）。**BB→BL 拉取动画导入（jsonimport 建 action/fcurve）仍待做**。现役架构见 `CLAUDE.md`「同步架构」段。
- 日期：2026-08-01
- 阶段：二期（Blender → Blockbench 动画数据同步）
- 关联：一期几何同步见 `2026-07-30-blockblend-design.md`；本 spec 是其协议扩展与实现延续
- 参考实现：
  - [mcblend](https://github.com/Nusiq/mcblend) 的动画导出（采样式导出 + rest pose delta 语义），核心逻辑见 `mcblend/operator_func/animation.py`、`animation_utils.py`、`common.py:get_mcrotation/get_local_matrix`
  - Blockbench 插件 API（`Animation` / `BoneAnimator` / `Keyframe`），类型定义见 `blockbench-types/custom/animation.d.ts`、`keyframe.d.ts`

## 1. 目标与非目标

### 目标
- 把 Blender 场景中 Empty 对象（→ bone/Group）的动画数据（`action` + `fcurves`）同步为 Blockbench 的 Animation + Keyframe。
- 同步后 Blockbench 中可见完整动画轨道，可播放、可继续编辑。
- 与一期几何同步同构：全量快照 + 按 id diff、无状态、无漂移、断连重连幂等。
- 沿用一期坐标映射 `[-x, z, y]`，动画变换与静态几何在同一坐标系下视觉一致。

### 非目标（二期明确不做）
- Blockbench → Blender 的反向同步（后续路线）。
- 姿态同步 / 实时播放流（仅同步静态动画数据）。
- **cube（mesh 对象）的动画**：Bedrock 格式只有 bone（Group）能动画，cube 不能直接动画（Blockbench 官方约束，见 wiki「Bones are the part of the model that can be animated」）。mesh 有 action 时忽略并在 Blender 面板提示。
- NLA 多轨道：只读 `obj.animation_data.action`（活动 action），不展开 NLA strips。
- armature / pose bone 动画：不在同步范围（本插件骨骼模型为 Empty 代理）。
- 动画优化（冗余 keyframe 裁剪）：mcblend 有 prev/curr/next 三连裁剪，二期**不做**，保留全部采样帧（Blockbench 端 diff 按指纹重建，体积本地可接受）。

## 2. 已确认的决策

| 维度 | 决定 |
|---|---|
| 同步形态 | 数据同步（action/fcurve → Animation/Keyframe），非姿态流 |
| 同步对象 | 仅 Empty（→ bone）。mesh 动画忽略并提示 |
| 数据源 | 每个 Empty 的 `animation_data.action`；多对象共享同一 action → 合并为一个 Blockbench Animation |
| 动画 id | action 名（Blender data-block 名全局唯一） |
| 导出方式 | **采样式**（mcblend 同款）：收集 keyframe 帧 → 逐帧 `frame_set` → 重采样局部矩阵 |
| 变换语义 | **相对 rest pose 的 delta**（mcblend 同款）：`pose − rest`，非绝对值 |
| 插值映射 | `LINEAR→linear`、`CONSTANT→step`、`BEZIER→catmullrom`（不做 bezier handle 转换） |
| 时间 | Blender 帧 → 秒，在 Blender 端换算：`time=frame/fps`（**帧号直映**，默认）/ `time=(frame−首帧)/fps`（归一化）；两种模式由面板「时间模式」开关选择 |
| 循环 | `action.use_cyclic → loop:'loop'`，否则 `'once'` |
| 同步开关 | 无独立开关，随主「启用同步」；序列化始终携带 animations（无动画时为空数组） |
| 协议版本 | 1 → 2，双端同步升级 |

## 3. 总体架构

```
┌─────────────────────┐     HTTP POST (loopback)      ┌──────────────────────────┐
│   Blender (add-on)  │ ───────────────────────────►  │  Blockbench (plugin)     │
│                     │  JSON { bones, cubes,         │                          │
│  depsgraph 监听     │        animations }           │  net server (:32456)     │
│  → 防抖 80ms        │                               │  → diff by id (含动画)    │
│  → 序列化快照       │  ◄─────────────────────────  │  → 增删改 Group/Cube     │
│    (几何+动画)       │     200 OK / 错误码           │  → 增删改 Animation/     │
│  → urllib POST      │                               │    Keyframe              │
└─────────────────────┘                               └──────────────────────────┘
```

- 动画数据随几何快照一起推送：`SyncPayload` 增加 `animations` 数组，`version` 升 2。
- Blockbench 端按 animation id（action 名）diff，变更时**整条 animation 重建**（不做 keyframe 级 diff）。
- 用户后续可在 Blockbench 手动编辑动画；下次同步若指纹变化会被覆盖（与几何同步「Blender 是权威」语义一致）。

## 4. 传输协议扩展

### 4.1 版本
- `version`：`1` → `2`。旧插件收到 400（协议不匹配），提示升级。

### 4.2 新增字段 `animations`

```json
{
  "protocol": "blockblend",
  "version": 2,
  "source": "blender",
  "scene_id": "<blend 文件名>",
  "scale": 16.0,
  "bones": [ ... ],
  "cubes": [ ... ],
  "animations": [
    {
      "id": "<action 名>",
      "name": "<action 名>",
      "length": 2.5,
      "loop": "loop",
      "fps": 24,
      "bones": {
        "<bone_id>": {
          "rotation": [
            { "time": 0.0, "value": [0.0, 0.0, 0.0], "interpolation": "linear" }
          ],
          "position": [
            { "time": 0.0, "value": [0.0, 0.0, 0.0], "interpolation": "catmullrom" }
          ],
          "scale": []
        }
      }
    }
  ]
}
```

### 4.3 字段语义

- `animations`：完整动画集合（全量快照）。无动画时为空数组 `[]`。
- `id` / `name`：action 名。Blender data-block 名全局唯一，重命名 action = 删旧建新。
- `length`：动画时长（秒），`(scene.frame_end − scene.frame_start) / fps`——跟随 Blender 时间轴播放范围（起始/结束帧），非 keyframe 覆盖范围。非负（`minimum: 0`）。
- `loop`：`'loop'`（use_cyclic）或 `'once'`。
- `fps`：场景 `scene.render.fps`，供 Blockbench 端展示/换算参考。正数（`exclusiveMinimum: 0`）。
- `bones`：**按 bone_id 分组**的通道字典。key：bone id（即一期 bones 数组中的 id，`bb_root` 或 Empty 的 blockblend_id）；value：`rotation` / `position` / `scale` 三个通道数组。
- 通道数组：每项为 keyframe `{ time, value, interpolation }`。
  - `time`：秒。`frame` 模式 = `max(frame − scene.frame_start, 0) / fps`（相对播放范围起点偏移，负帧 clamp 到 0）；`normalized` 模式 = `(frame − 首帧) / fps`。
  - `value`：`[x, y, z]`，**相对 rest pose 的 delta**（mcblend 语义），已套 `[-x, z, y]` 映射与 scale 换算。
  - `interpolation`：`'linear' | 'step' | 'catmullrom'`。
- 某一通道无 keyframe 时为空数组 `[]`。**三通道（rotation/position/scale）必填**（serializer 始终输出三通道，Blockbench 端按必填处理，不兼容缺失）。

## 5. 坐标与变换规则（动画）

动画 keyframe 的变换语义与一期几何同步完全一致（都是「相对父 bone 的局部值」），映射规则直接复用：

| 量 | 转换 |
|---|---|
| rotation | 局部矩阵 `obj.matrix_world @ ancestor.matrix_world.inverted()` → `.to_euler('XZY')` → 分量 `[bx, by, bz]` → `[-deg(bx), deg(bz), deg(by)]` |
| position | 局部 translation → `[-x, z, y]`，再乘 `scale`（米 → 像素） |
| scale | 局部 scale → `[sx, sz, sy]` **不翻号** |

> 与 mcblend 的差异：mcblend 用 `get_mcrotation` 翻 Y 号（`[1,-1,1]`），因为它写文件给引擎解析；我们要求 Blockbench 预览视觉一致，沿用一期实测的 X 翻号。**绝不可混用**，否则动画方向与静止姿态镜像。

### 5.1 rest pose delta（mcblend 语义，必须）

Bedrock 动画的 bone 通道值是**相对模型静止姿态的偏移**，不是绝对值。Blender 的 fcurve 值同理（相对对象静止状态）。因此每个采样帧的变换必须减去 rest pose：

- `rotation_delta = rotation(pose) − rotation(rest)`，并用「就近旋转」消除 ±360° 缠绕（mcblend `pick_closest_rotation` 同款逻辑：对每个轴加减 360° 取欧氏距离最近者）。
- `position_delta = position(pose) − position(rest)`（不做额外乘父 scale）。
- `scale_delta = scale(pose) / scale(rest)`。

> **关于父 scale**：mcblend 用完整逆矩阵 `parent⁻¹ @ child`（包含 scale 除法），故其 `_json_bone` 需把父 rest scale 乘回去补偿（issue #71/#76）。我们一期 `_local_matrix_parts` 只反旋转不除 scale（`_apply_rot_inv`），父 scale 已自然含在子世界位置差中，**不可再乘**——照抄 mcblend 会双倍放大。动画采样必须复用一期同一条路径，保证动画 time 0 的 pose 与静止几何完全一致。

> 不做 delta 的后果：bone 静止旋转 45°、动画 keyframe 也是 45° 时，Blockbench 端会叠加成 90°（与一期「转 45 变 90」同源问题）。

### 5.2 采样法（mcblend 同款）

不解析 fcurve 的贝塞尔曲线数学：

1. 收集 action 下所有 fcurve 的 keyframe 帧号并集，去重排序（**不做 scene.frame range 裁剪**：keyframe 是 action 固有数据，Blender 默认 frame_start=1 会吞掉帧 0 的 keyframe；action.frame_range 才是权威范围）。
2. 采样 rest pose：`frame_set(rest_frame)`，`rest_frame = max(first − 1, 0)`，`first = min(frame_range[0], 首 keyframe 帧)`——动画开始前的静止帧。**rest 采样帧不取 scene.frame_start**（它只参与 §5.4 的 length 与 keyframe time 偏移，不参与 rest 帧）：frame_set 任意帧 Blender 均允许，fcurve 在首 keyframe 前取首 keyframe 值（静止）；若用 `frame_start − 1` 会把 rest 帧推进动画区间，取到插值而非静止姿态（实现时已实测修正，见实现计划快照 #7）。
3. 对每个 keyframe 帧 `frame_set(frame, subframe)`，重采样每个绑定 Empty 的局部矩阵，套 §5 映射，再套 §5.1 delta。
4. 帧间过渡由 Blockbench 的 interpolation 字段决定，Blender 引擎的插值在采样点已被正确计算。

### 5.3 插值映射

| Blender fcurve keyframe.interpolation | Blockbench interpolation |
|---|---|
| `LINEAR` | `linear` |
| `CONSTANT` | `step` |
| `BEZIER` | `catmullrom` |

> 不做 BEZIER→bezier handle 转换：Blender 的 handle 是 3D 向量（相对 keyframe 的空间偏移），Blockbench 的 bezier 是 time/value 二维 handle，语义不对应；mcblend 实战选择 catmullrom 近似。二期不做重采样加密（若用户后续要求保真，可加「BEZIER 重采样为密集 linear」开关）。

### 5.4 时间换算（可配置）

面板「时间模式」开关控制两种映射：

- `'frame'`（默认，帧号直映）：`time = max(frame − scene.frame_start, 0) / fps`，**相对 Blender 播放范围起点偏移**（帧 < frame_start 时 clamp 到 0，保住帧 0 keyframe）。Blockbench 时间轴按 fps 显示帧号时，Blender 播放范围首帧即 Blockbench 帧 0。
- `'normalized'`（时间归一化）：`time = (frame − 首帧) / fps`，动画首帧映射到 0。

- `length`：**两种模式统一 = (scene.frame_end − scene.frame_start) / fps**，跟随 Blender 时间轴播放长度（起始/结束帧同步）。
- 小数精度：固定 4 位小数（round），避免 JSON 浮点抖动导致 diff 误判。
- rest pose 采样帧不受模式影响：`rest_frame = max(first − 1, 0)`，first = min(frame_range 首帧, 首 keyframe 帧)。
- 模式属于动画指纹的一部分：切换模式触发重新采样（不依赖缓存）。

## 6. Blender add-on 变更

### 6.1 serializer.py

- 新增 `serialize_animations(scene, scale)`，返回 `animations` 列表。
- 新增 `_action_fcurves(action, obj)` 适配层：**Blender 4.4+ 的 Action 没有 `.fcurves` 属性**（keyframe 数据移到 action slots，经 `bpy_extras.anim_utils.action_get_channelbag_for_slot(action, action_slot)` 取 channelbag）；4.3 及更早回退 `action.fcurves`。真实 Blender 5.1 冒烟实测确认（2026-08-01）。
- **`scene.frame_set()` 要求 int 参数**（Blender 5.1 拒绝 float）——rest 帧与采样帧均需 `int()` 转换。
- 流程：
  1. 遍历 `scene.objects`，只处理 Empty；取 `obj.animation_data.action`，无则跳过。
  2. 按 action 名分组（共享 action 合并）。记录每个 action 绑定的 Empty 列表与各自 bone_id。
  3. 对每个 action：收集采样帧集合 → 采 rest pose → 逐帧采样局部矩阵（复用 `_local_matrix_parts` / 新加动画专用函数）→ 套映射与 delta。
  4. 检测 mesh 对象有 action 的数量，写入返回信息供面板提示（不中断同步）。
- `serialize_scene` 返回值增加 `"animations": serialize_animations(...)`、`"version": 2`。

### 6.2 coord.py

- 新增纯函数（可单测，无 bpy 依赖）：
  - `rotation_delta_near(pose, rest)`：就近旋转（±360° 缠绕消除）。
  - 动画 keyframe 值组装（rotation/position/scale 的 delta 计算）——优先用纯函数封装，输入输出均为 tuple/float。

### 6.3 watcher.py

- fcurve 编辑（拖动 `keyframe_points[i].co` / 改 `interpolation`）会连带发对象 transform 事件 → 现有 `depsgraph_update_post` 自动捕获。**但增删 keyframe（`keyframe_insert` 第二个起、`keyframe_delete`）的 depsgraph 事件里只有 Action 数据块（type=None），会被 MESH/EMPTY 过滤吞掉** → `_has_relevant_change` 加 `isinstance(id, bpy.types.Action)` 分支修复。Blender 5.1 headless 实测（2026-08-01）。
- **播放范围触发（实测 2026-08-01）**：改 `scene.frame_start/end` 会触发 depsgraph 更新，但更新里 id 是 scene 自身（type None），会被 `_has_relevant_change` 的 MESH/EMPTY 过滤吞掉 → 需跟踪上次播放范围（`_last_frame_range`），变化即视为相关变更。否则动画 length（跟随播放范围）改不动。
- **动画编辑触发（实测 2026-08-01）**：拖动 keyframe / 改插值能触发（连带发 EMPTY 事件）；增删 keyframe 只发 Action 事件，已用 `isinstance(id, bpy.types.Action)` 修复；`frame_set`（播放/拖时间轴）**完全不触发 depsgraph**（fired=0）——播放联动需另做，不在二期范围。**无需 action 指纹轮询**（原「风险点」假设已证伪）。

### 6.4 ui.py

- 状态框错误摘要追加动画相关提示：mesh 动画被忽略的数量、采样/序列化异常。
- 不新增控件（无独立开关，决策已定）。

## 7. Blockbench plugin 变更

### 7.1 types.ts

- `SyncPayload.version: 2`。
- 新增 `KeyframePayload { time: number; value: [number,number,number]; interpolation: 'linear'|'step'|'catmullrom' }`、`BoneChannel { rotation: KeyframePayload[]; position: KeyframePayload[]; scale: KeyframePayload[] }`、`AnimationPayload { id; name; length; loop; fps; bones: Record<string, BoneChannel> }`。
- `SyncPayload` 增加 `animations: AnimationPayload[]`。

### 7.2 diff.ts

- 新增 `AnimationDiff { added; removed; updated }`。
- 按 id 比对：新增/删除；updated 判定 = name/length/loop/bones keyframe 数据指纹（JSON 序列化 hash）变化。
- **不做 keyframe 级 diff**：updated 时整条重建。

### 7.3 applier.ts

- 维护 `animNodes: Record<string, _Animation>`（按 animation id）。
- added：`new Animation({ name, length, loop })` → `anim.getBoneAnimator(group)`（group 为对应 bone 的 Group 节点）→ 按通道 `animator.addKeyframe({ channel, time, data_points: [{ x, y, z }], interpolation })`。
- updated：`anim.removeAnimator(id)` 清理旧 animators → 重建 keyframes（保持同一 Animation 对象，避免动画面板选中态丢失）。
- removed：`anim.remove(false, false)`（不写文件）。
- 全部包进单次 `Undo.initEdit/finishEdit('BlockBlend sync')`。
- 无对应 bone（Group 不存在，如动画引用了被删除的 bone）→ 跳过该 bone 通道并记录 warning，不报 500。

### 7.4 server.ts

- 路由不变。仅校验 `version === 2`。

## 8. 错误处理与边界

| 情况 | 处理 |
|---|---|
| mesh 有 action | 忽略动画，Blender 面板提示「N 个 mesh 动画未同步（Bedrock cube 不能动画）」 |
| armature / 其他类型有 action | 忽略（不在同步范围） |
| action 引用的 bone 不存在于快照 | Blockbench 端跳过该通道，记录 warning，不报 500 |
| NLA 多轨道 | 只读活动 action，不展开 strips（二期明确不做） |
| keyframe 帧 < scene.frame_start（如帧 0，默认 frame_start=1） | **不裁剪**：keyframe 是 action 固有数据，scene 播放范围只决定 length 与 time 偏移；帧 0 的 keyframe 保留，time clamp 到 0 |
| 无动画 | `animations: []`，diff 无变更 |
| 动画在 Blockbench 被手动编辑 | 下次同步指纹变化 → 整条重建覆盖（Blender 是权威，与几何一致） |
| 协议 version 不匹配 | 400，Blender 端面板显示并退避重试 |

## 9. 项目结构与文件变更

```
blender_addon/
├── coord.py          # + rotation_delta_near 等纯函数
├── serializer.py     # + serialize_animations；serialize_scene 升 version 2
├── ui.py             # + mesh 动画忽略提示（状态框）
blockbench_plugin/
├── types.ts          # + AnimationPayload/KeyframePayload/BoneChannel；version 2
├── diff.ts           # + AnimationDiff 与指纹比对
├── applier.ts        # + 动画 added/updated/removed 应用
protocol/
└── schema.json       # version 2 + animations 定义
tests/
├── test_serializer.py  # + 动画序列化用例（fake action/fcurve）
├── test_coord.py       # + rest delta / 就近旋转用例
└── (blockbench_plugin) diff.test.ts / applier.test.ts + 动画用例
```

## 10. 测试策略

- **coord.py 单测**（纯 Python）：`rotation_delta_near` 的 ±360° 缠绕、多轴组合；动画 keyframe 值组装（rest delta 正确性）。
- **serializer 快照测试**（mock bpy）：fake action/fcurve/keyframe 对象 → 断言 animations 结构与值；覆盖：共享 action 合并、多通道、CONSTANT/LINEAR/BEZIER 插值映射、帧范围裁剪、mesh 忽略计数、无动画空数组。
- **diff.test.ts**：animation added/removed/updated 判定；指纹变化触发 updated；内容相同不触发。
- **applier.test.ts**（mock Animation/Keyframe/Group）：added 创建、updated 重建、removed 删除、缺 bone 跳过不抛错。
- **e2e_harness.mjs**：payload 带 animations 跑通 Python→Node roundtrip。
- **端到端手动验证**：
  1. Blender 给 Empty 做关键帧动画（位置/旋转/缩放混合,含 CONSTANT 与 BEZIER 段）。
  2. 开启同步 → Blockbench 出现同名 Animation,播放一致。
  3. 修改 keyframe → Blockbench 更新。
  4. 删除 action → Blockbench 动画消失。
  5. 共享 action 多对象 → 单 Animation 多 bone 通道。
  6. mesh 动画 → 面板提示、Blockbench 无对应动画。

## 11. 决策记录

1. **采样式导出而非解析 fcurve 插值**（mcblend 同款）：Blender 引擎在采样点已算好插值值,绕开贝塞尔 handle 转换,实现简单可靠。
2. **rest pose delta 而非绝对值**:Bedrock 动画语义要求相对静止姿态偏移;否则与一期「转 45 变 90」同源的叠加问题复发。
3. **BEZIER→catmullrom 而非 bezier/重采样**:handle 语义不兼容;重采样会增加 keyframe 数量与实现复杂度,二期不做。
4. **动画级 diff + 整条重建而非 keyframe 级 diff**:动画数量少(通常 1-2 个),重建成本低;与几何同步「全量快照 + 块级重建」哲学一致。
5. **action 名作 id**:Blender data-block 名唯一;重命名=删旧建新,符合全量快照语义。
6. **共享 action 合并**:Blender 常见工作流(一个角色的多 Empty 共用一套动画),天然映射到 Blockbench 单 Animation 多 bone 通道。
7. **无独立开关**:动画数据随几何快照携带,空数组开销可忽略;UI 不加控件。

## 12. 实现踩坑预告（供实现计划参考）

1. **`frame_set` 必须在主线程**:与一期序列化同约束;采样循环在 watcher timer 内完成,完成后把纯 dict 丢子线程发送。
2. **采样前后必须恢复 `frame_current`**(mcblend 用 try/finally):否则用户当前帧被改掉。
3. **`bpy.types.Action` 无 `uuid`**(与 Object 同):用 name 作 id 即可。
4. **action 绑定可能在 `obj.animation_data` 上,对象可能无 animation_data**:先判空。
5. **Blockbench `getBoneAnimator` 返回 null 的情形**(scope 不同):判空后跳过该通道,不抛异常。
6. **fcurve 的 `data_path` 需解析**:Empty 的 fcurve data_path 是 `location`/`rotation_euler`/`scale`(对象级,非 pose bone),按此匹配通道;其余 data_path(如 custom property)忽略。
