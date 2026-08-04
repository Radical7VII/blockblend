# BlockBlend 设计文档：双向同步 v2（操作完成粒度）

- 状态：**设计已确认（2026-08-04），实现中**
- 日期：2026-08-04
- 取代：`2026-08-04-blockblend-bb-model-authority.md` 的分域权威模式（用户决策：不做单向权威，做真正双向）

## 1. 目标与非目标

### 目标

**真正的双向同步，触发粒度 = 操作完成（编辑确认），不是拖拽过程实时同步**。用户工作流：在两个软件中来回修改模型与动画，每次"完成某个操作"后把改动同步到对方，整体体感优于实时同步（无噪音、无拖拽过程推送）。

- 双向通道：BL → BB（现有 POST /sync，防抖窗口提到操作粒度）；BB → BL（新增：BB 变化检测 + POST 到 BL 本地 server）。
- 触发语义：**静默窗口**——连续编辑期间计时器持续重置，停止编辑 N ms（默认 500）后推送一次，合并窗口内全部变更。
- 冲突仲裁：**后改者赢（last-write-wins）**——接收端直接 apply 对方快照，天然后到者覆盖。用户决策（2026-08-04）。
- 动画双向：BL fcurve ↔ BB Animation，同样后改者赢。
- **界面极简**：删掉分域权威开关、模型跟随状态、导入 JSON 等无关功能，只保留「开启/停止/暂停 + 同步到 Blender（手动对齐兜底）+ 时间模式 + 状态框」。

### 非目标

- 冲突检测/提示（后改者赢，不弹窗）。
- 增量传输（仍全量快照 + 两端 diff；增量留后续）。
- BB 事件驱动推送（无轮询）：`Blockbench.on('finished_edit')`（`Undo.finishEdit()` 派发，一次拖动/编辑 = 一次事件，源码 `js/undo.js` 验证）+ `load_project`/`new_project` 触发对齐；不走 Undo 的修改不触发（已知限制）。
- 纹理位图传输（现状限制）。

## 2. 总体架构

```
操作完成（静默 500ms）后推送，两端对称：

BL (add-on)                        BB (plugin)
  depsgraph 监听                     事件驱动（finished_edit → 500ms 静默）
  ├─ 防抖 500ms（编辑中重置）          ├─ serializeProject 全量快照
  ├─ serialize_scene 全量            ├─ POST /sync-reverse → BL :32457
  └─ POST /sync → BB :32456          └─ apply（收到 BL 推送后重置指纹基线）
        ▲                                  │
        │  receiver.py（本地 HTTP server）  │
        │  线程收包 → 主线程 timer →        │
        └──── apply_snapshot（增量对账）────┘
```

- BL 侧新增 `receiver.py`：threading `http.server` 监听 `:32457`，`POST /sync-reverse` 收全量快照入缓冲；主线程 timer 消费 → `apply_snapshot`（增量对账，不动用户自建无 id 对象）。
- BB 侧变化检测：**事件驱动**（`finished_edit`——`Undo.finishEdit()` 派发，一次拖动/编辑 = 一次事件；`load_project`/`new_project` 覆盖打开/新建工程；源码 `js/undo.js` + 类型 `custom/misc.d.ts` 双验证）→ `markDirty` 重置 500ms 静默窗口 → `serializeIncremental()` 只带变化对象 POST 到 BL（首推/手动 = 全量）。**收到 BL 推送 apply 成功后重置指纹基线**（不推自己 apply 的结果，防回环）。
- 回环终止（方向感知，2026-08-05 定稿）：两端各自只在自己侧真实编辑时推。BB 端靠 apply 后基线重置；BL 端靠 **ack 基线**（`watcher._last_acked_fp` = 最后确认的序列化指纹，`coord.payload_fingerprint`；`_timer_callback` 序列化后对比，相同 = 内容与 BB 推来一致 → 不推，不同 = BL 编辑 → 推；推送成功才前移基线）。无定时抑制窗口。

## 3. 触发粒度（静默窗口）

- BL：`watcher._debounce_ms` 默认 80 → **500ms**（偏好设置可配）。连续编辑（拖动/改 keyframe）期间 depsgraph 持续置 `_dirty`、timer 每次重注册，停止编辑静默 500ms 后推送一次。Blender 无「操作完成」原生事件，静默窗口是标准等价物。
- BB：`finished_edit` 事件（操作完成）→ `markDirty` 重置 500ms 静默窗口 → 静默后 `serializeProject()` 全量推送一次；`load_project`/`new_project` 打开/新建工程立即对齐。无轮询（几何/动画编辑均经 Undo 系统，事件全覆盖）。

## 4. 冲突仲裁（后改者赢）

- 接收端直接 apply：A 推送的改动被 B 推送覆盖（后到者赢），两端最终收敛到「最后推送的快照」。
- 不弹窗、不检测同对象冲突。面板状态框显示最近一次同步方向/时间与错误。
- 风险（接受）：快速交替编辑同一对象时可能覆盖对方未推送的改动——静默窗口让冲突概率降到「双方同时编辑且都在 500ms 内推送」，可接受。

## 5. 代码改动清单

### Blender 端

| 文件 | 改动 |
|---|---|
| `receiver.py`（新） | 本地 HTTP server :32457 + 缓冲 + 主线程 timer apply；register 启动 / unregister 停止 |
| `watcher.py` | 删方向锁分支（模型权威判断）；防抖默认 500ms；`_serialize` 恢复全量（不裁剪 domains） |
| `follow.py` | **删除**（被 BB 推送取代） |
| `props.py` | 删 `blockblend_bb_model_authority` + 跟随状态字段；加 receiver 端口偏好（默认 32457） |
| `ui.py` | 删模型权威开关/跟随状态框/导入 JSON 行；保留 开启/停止/暂停/同步到 Blender/时间模式/状态框 |
| `__init__.py` | register/unregister 接 receiver |

### Blockbench 端

| 文件 | 改动 |
|---|---|
| `snapshot.ts` | 新增轻量 `projectFingerprint()`（节点 key 值 hash，不含动画 keyframe 细节） |
| `index.ts` | `finished_edit`/`load_project`/`new_project` 事件驱动（无轮询）+ 500ms 静默窗口 + `serializeIncremental()`（sentFps 增量，首推全量）POST 到 BL :32457；`onSync` apply 成功后重置指纹基线 |
| `server.ts` | `protectModelDomain` 保留（旧 BL 客户端兼容，新客户端不裁剪不触发） |

### 协议

- 新增 `POST /sync-reverse`（BL 本地 server，BB → BL）：body = SyncPayload（source='blockbench'）。
- 既有 `POST /sync` / `GET /snapshot` / `GET /health` 不变（兼容旧端）。

## 6. 测试计划

- TS：`projectFingerprint` 稳定性/变化；变化检测静默逻辑（fake 时钟）；推送目标 URL。
- Python：receiver 的请求解析/校验（纯逻辑部分）；apply 路径复用现有 apply_snapshot 测试。
- 真实 Blender 冒烟：起 receiver → 模拟 BB POST /sync-reverse → 场景更新（增量、幂等）。
- 跨语言联调：Node harness 模拟 BB 变化检测推送 → BL receiver 接收 → apply；BL 推送 → BB apply → BB 不反向自推（基线重置）。

## 7. 增量同步（2026-08-04 增量 v3）

- **原则：自动同步只传变化的对象，手动按钮全量对齐**。BB → BL 自动推送（finished_edit 事件）走增量；「同步到 Blender」按钮（GET /snapshot）与 BL → BB 推送（watcher）仍全量（BL 端编辑频率低，动画全量体积可控）。
- **协议 version 3**：`SyncPayload.deleted: string[]`——字段存在（含空数组）= 增量快照（接收端只 upsert payload 内对象 + 删 deleted 列表，**不做 keep_ids 差集删除**）；字段缺失 = 全量（旧行为）。旧端（v2）校验 version ≠ 2 → 400 拒绝 v3——增量绝不会被旧端当全量误删。
- **per-object 指纹**（`objectFingerprints()`）：bone/cube 的 name/变换/尺寸/inflate/**parent id**（层级变化触发）+ 动画 name/length/loop/keyframe 细节；id 用 applier 持久 id（payload 同源）。bb_root 是合成根，不进指纹表、不参与增量。整体 `projectFingerprint()` = 所有 per-object 指纹拼接 hash（两者一致）。
- **index.ts `sentFps`**：上次成功推送的对象指纹表。`serializeIncremental(prevFps)`：空表 → 全量（首推/插件重载）；否则只带指纹变化对象 + deleted（上次有、当前无的 id）。推送成功才更新 sentFps（失败重试会重发变化对象）；BB apply BL 推送成功后 sentFps 重置为当前（防把 BL 应用内容当变化重发）。
- **BL 端**：`apply_snapshot` 增量模式删 `_delete_named_objects`（deleted id，子先于父）与 `_delete_named_actions`（deleted 里的动画 id → 删对应 action，只碰有 blockblend_id 的）。
- 验证：TS 58 / Python 155 全过；真实 Blender 5.1 冒烟（v2 拒绝、增量删 b1 留 b2、空列表不碰）；事件链路模拟 6 场景（编辑一个 cube → 增量只含它；删除 → deleted 列表）。方向感知 ack 基线真实 Blender 冒烟（回声不推、BL 编辑推）。

## 8. 已知限制

- 已知限制：不走 Undo 的 BB 修改（控制台/脚本直接改属性、纹理绘制位图）不触发 BB → BL 同步；纹理位图本来就不在同步内容里，几何/动画全部编辑路径均经 Undo 已验证（拖动、旋转、缩放、属性面板、keyframe、动画增删改/重命名、节点增删、Outliner 操作）。
- 后改者赢：极端并发编辑丢改动，无冲突提示。
- 动画整条重建（BB 端 updateAnimation）与 BEZIER 降级等现状限制不变。
