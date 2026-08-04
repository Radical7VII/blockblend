# BlockBlend 设计文档：分域权威（BB 做模型、Blender 做动画、BB 导出）

- 状态：**已废弃（2026-08-04），被 `2026-08-04-blockblend-bidirectional-sync.md`（双向同步 v2）取代**——用户决策：不做单向权威，做真正双向 + 操作完成粒度。本文保留作历史参考。
- 日期：2026-08-04
- 阶段：四期（分域权威）
- 关联：一期几何同步 `2026-07-30-blockblend-design.md`；二期动画同步 `2026-08-01-blockblend-animation-sync.md`；三期反向同步 `2026-08-01-blockblend-reverse-sync.md`

## 1. 目标与非目标

### 目标

用户工作流：**Blockbench 做模型（建模/UV/贴图/整理），Blender 负责做动画（fcurve），Blockbench 最终导出资源包**。即：

- **模型域（bones/cubes/层级/命名/UV/贴图名）＝ BB 权威**：BB 编辑实时自动跟随进 Blender 舞台；Blender 中的模型对象是 BB 的投影（只读语义，Blender 侧几何改动不推回）。
- **动画域（Animation/Keyframe）＝ Blender 权威**：Blender 打关键帧实时推送 BB（二期现成链路，语义不变）。
- **交付 = BB 导出**（BB 原生能力，不在本 spec 范围）。

分域权威的核心收益：**两个方向不重叠，天然无双向冲突仲裁问题**。

### 非目标（本 spec 不做）

- 双向实时对同一域竞争编辑（如同时两边改模型）——模型域只允许 BB 侧编辑，Blender 侧改动被忽略/覆盖。
- 贴图位图传输（现状限制，BB 导出不受影响）。
- 动画域反向（BB 动画 → Blender 自动流）：动画域始终以 Blender 为权威，日常跟随只跟模型；「同步到 Blender」手动按钮是全量（含动画，BB 权威）——定位为一次性迁移/全量对齐（如首次打开 BB 工程把模型+现成动画带进 Blender），之后动画以 Blender 为准。
- BB 端事件驱动推送（`Blockbench.on('projectChanged')` 等）：一期用轮询，事件驱动留 M3 验证后可选。

## 2. 总体架构

```
┌─────────────────────┐   GET /snapshot?domains=model   ┌──────────────────────────┐
│   Blender (add-on)  │ ◄────── 轮询 1s + 指纹 ──────── │  Blockbench (plugin)     │
│                     │     （子线程 GET，主线程 apply） │  net server (:32456)     │
│  舞台 Empty/Mesh     │                                │  模型域权威（编辑源）      │
│  （BB 投影，只读）    │                                │  Animation（接收动画）    │
│                     │   POST /sync?domains=animation  │                          │
│  动画 fcurve/action  │ ────────── 80ms 防抖 ─────────► │  applier 仅应用动画域    │
│  （动画权威，源）     │     （二期链路，裁剪后复用）      │  几何 diff 恒空（保护）   │
└─────────────────────┘                                └──────────────────────────┘
```

- 模型跟随：Blender 轮询 BB 快照（模型域），FNV 指纹变化才 `apply_snapshot`（不应用动画域）。
- 动画推送：现状正向链路，但模型权威模式下 payload 只带动画域；BB 端在应用前把几何域替换为 BB 自身当前工程快照 → 几何 diff 恒空，**BB 模型永不被 Blender 覆盖**。
- 方向锁：模型权威模式下 Blender 的 `_has_relevant_change` 只放行动画相关变更（Action 数据块 / 有 action 引用的对象），几何变更不触发推送。

## 3. 协议扩展（向后兼容）

### 3.1 `SyncPayload.domains`

- 新增可选字段 `domains?: ('model'|'animation')[]`，缺省 = `['model','animation']`（旧 Blender 插件无此字段 → BB 全量应用，向后兼容）。
- `GET /snapshot?domains=model`：BB 端跳过 `AnimationItem.all` 遍历，`animations: []`（省 CPU 与带宽——动画 keyframe 是快照最重的部分）。
- 模型权威模式 Blender → BB：`domains: ['animation']`，`bones: []`、`cubes: []`。

### 3.2 BB 端接收端过滤（几何保护）

`server.ts` route POST /sync：`domains` 不含 `model` 时，用 `onSnapshot()`（= serializeProject，BB 自身当前工程）的 `bones/cubes` 填充 payload 再交给 applier。效果：

- 几何 diff 对比"BB 自身当前状态"→ 恒空 → applier 不触碰 BB 模型。
- 首次推送（applier 无 lastPayload）也安全：sceneChanged 全量 added 的是 BB 自己的节点，applier 按 uuid 复用既有节点，无操作。
- 数值一致性：BB 快照 pivot/origin/size 是原始像素，Blender 序列化也已乘 scale 成像素 → 同单位可比。

**不修改** `applier.ts` / `diff.ts`（applier 保持"全量对账"职责，域过滤在 server 层做，避免 applier↔snapshot 循环依赖）。

## 4. 关键设计决策

### D1 模型跟随用轮询而非事件

- blockbench-types **无 `projectChanged`/`project_opened` 类型定义**（事件系统是通用 EventSystem 字符串分发），运行时事件名未验证，不可依赖。
- 模型编辑是低频手势，1s 延迟无感；轮询天然覆盖 undo/redo、切工程、插件重载。
- BB server 每次响应后关连接（现状），轮询每秒一次三次握手在 loopback 下可忽略。
- 事件驱动留 M3（先验证 `Blockbench.on('projectChanged')` 运行时存在性）。

### D2 增量对账（跟随可用性前提）

`apply_snapshot` 目前对已有对象**无条件重建**（`_upsert_cube` 每拉一次全量 `_rebuild_mesh`；`_upsert_bone` 无条件写 transform）。跟随每 1s 触发时大模型不可接受。改为：

- `_upsert_bone`：已有 Empty 且 `(name, location, rotation)` 与目标一致 → 跳过写入（**rest 未变不写 transform，是动画不跳的前提**）。
- `_upsert_cube`：已有 Mesh 且 `(name, location, rotation, dimensions)` 与目标一致 → 跳过 `_rebuild_mesh` 与材质处理。dimensions 对比用近似容差；depsgraph 未刷新导致误判"变了"时多重建一次（性能损失），方向安全（不会漏更新）。
- `_delete_stale_objects` 语义不变（BB 删 → Blender 删）。

### D3 rest 重映射（模型变化时动画不跳）

- 问题：bone Empty 有 action（fcurve 值 = 旧 rest + delta）。BB 改 Group pivot → 跟随更新 rest → fcurve 绝对值不变 → Blender 动画视觉跳变，且下次导出 delta = fcurve − 新 rest ≠ 原 delta，**污染 BB 动画**。
- 方案：`_upsert_bone` 更新已有 Empty 的 rest 且该对象有动画引用时，对 action 内该对象的 fcurve **整体平移 (新 rest − 旧 rest)**：location fcurve 平移 Δloc；rotation fcurve 平移欧拉分量差 Δrot（delta 语义近似）；scale 不乘。delta 保持 → 动画相对模型的姿态不变（Minecraft "keyframe 相对 rest" 语义）。
- 触发时机：仅 rest 实际变化且有动画引用。

### D4 方向锁（watcher 域隔离）

模型权威模式（`scene.blockblend_bb_model_authority`）：

- `_has_relevant_change`：MESH/EMPTY 更新**只放行有 `animation_data.action` 引用的对象**（拖动 keyframe co 发 EMPTY 事件、动画相关变换）；无动画引用的几何变化忽略；Action 数据块照常放行。
- `_serialize`：`serialize_scene(..., domains=('animation',))` —— bones/cubes 发空 + `domains: ['animation']`。
- 效果：用户拖 Empty 摆 pose → 不推（模型域归 BB）✓；拖 keyframe/改插值 → 推 ✓；跟随自身 apply 触发的变化 → 不推 ✓；fcurve 重映射 → 推（动画域 Blender 权威，合理）✓。

### D5 回环分析（分域后安全）

| 事件链 | 结果 |
|---|---|
| BB 改模型 → 跟随 apply → depsgraph | 几何被 D4 过滤不推；无动画 bone 无重映射 → 终止 |
| BB 改模型 → 跟随 apply（bone 有动画）→ fcurve 重映射 → 推 BB | BB 动画域应用（合理）；若 BB 事件推送回 BL，Blender 忽略动画域 + 几何 diff 空 → 终止 |
| Blender 改动画 → 推 BB（动画域）| BB 应用；几何被 server 填充为 BB 自身 → diff 空 → 终止 |
| Blender 误拖模型 → 不推 | BB 不变；下次 BB 快照变化时跟随拉回（BB 说了算）|

### D6 模式开关与现状兼容

- 新增独立开关 `Scene.blockblend_bb_model_authority`（面板「BB 模型权威」）。
- OFF（默认）＝ 现状：Blender 全量权威正向 + 手动「同步到 Blender」（BB 全量权威）。
- ON ＝ 模型域 BB 权威：正向推送自动裁剪为动画域 + 模型跟随自动开启；手动「同步到 Blender」**保持全量**（含动画，BB 权威）——定位为一次性迁移/全量对齐（首次打开 BB 工程时把模型 + 现成动画带进 Blender），日常模型对齐走 follow（只模型域，不动动画）。
- 开关切换安全：模型权威 → Blender 权威时，Blender 重新全量推几何，BB diff 对比 lastPayload 几何（= BB 自身快照，与 Blender 当前一致）→ 无变化。

## 5. 改造清单

### BB 端（TypeScript）

| 文件 | 改动 |
|---|---|
| `types.ts` | `SyncPayload.domains?: ('model'\|'animation')[]` |
| `snapshot.ts` | `serializeProject(domains?)`：不含 `animation` 时跳过 AnimationItem 遍历，`animations: []` |
| `server.ts` | route 解析 `domains` query（GET /snapshot）与 payload 字段（POST /sync）；POST 时几何域填充 BB 自身快照 |
| `index.ts` | onSnapshot 回调传 domains（server 层决定） |

### Blender 端（Python）

| 文件 | 改动 |
|---|---|
| `client.py` | `get_snapshot(domains=None)` → path `/snapshot?domains=model` |
| `serializer.py` | `serialize_scene(..., domains)`：模型权威只序列化动画域；payload 带 `domains` |
| `importer.py` | `apply_snapshot(..., domains=('model','animation'))`：模型跟随传 `('model',)`（不应用动画）；D2 增量对账；D3 rest 重映射 |
| `follow.py`（新） | 子线程 GET + 主线程 timer apply + 模型域指纹；状态字段 |
| `watcher.py` | D4 方向锁 + `_serialize` 按模式裁剪 |
| `props.py` | `blockblend_bb_model_authority`（update 回调启停 follow）+ 跟随状态字段 |
| `ui.py` | 「BB 模型权威」开关 + 跟随状态行 |

## 6. 里程碑

- **M1（已落地 2026-08-04）**：协议 domains + BB 端几何保护 + Blender 端跟随/增量对账/方向锁/UI + rest 重映射。交付闭环：BB 改模型 → Blender 实时跟随；Blender 打动画 → BB 实时；模型变化动画不跳。
- **M2（已落地 2026-08-04）**：孤儿 action 清理（`prune_orphan_actions`，动画推送路径自动清理无引用插件 action）；动画 id 语义统一（action.blockblend_id 稳定标识，改名不删旧建新；applier 动画按 AnimationItem uuid 复用原生 Animation，动画域双向 id 一致）。
- **M3（可选）**：BB 事件驱动替代轮询；本地几何漂移检测提示。

## 7. 测试计划

- Python（离线）：serializer domains 裁剪；apply_snapshot `domains=('model',)` 不应用动画；增量对账跳过分支（构造未变对象断言不重建）；follow 指纹纯函数。
- TypeScript：serializeProject domains 过滤（复用现有 mock）；server 几何域填充（fake net + onSnapshot/onSync）。
- 真实 Blender 冒烟：① BB 改模型 → Blender 跟随；② Blender 打动画 → BB 实时；③ BB 改 pivot → Blender 动画不跳（rest 重映射）。

## 8. 已知限制（M1 接受）

- 模型权威模式下 Blender 手动编辑模型对象（拖 Empty 摆 pose）不推回 BB，且在下一次 BB 快照变化时被覆盖——Blender 侧无"只读"强制，仅靠方向锁忽略；漂移提示留 M3。
- 跟随删除 bone（BB 删 Group）时，其 action 绑定不自动解除（孤儿引用），需 M2 处理；动作数据仍保留在 data.actions，不丢。
- 轮询 TCP 开销：每秒一次握手（BB 端 Connection: close），loopback 可忽略。
