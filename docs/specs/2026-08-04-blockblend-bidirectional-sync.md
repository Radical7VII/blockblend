# BlockBlend 设计文档：双向同步 v2（操作完成粒度）

- 状态：**已实现**（四期 v2 + 增量 v3 + 确认协议，2026-08-04 ~ 08-07；正向 UV/材质/inflate/可见性，2026-08-13）。**2026-08-18 起 BB→BL 自动推送已停用**——架构改为「BL→BB 实时 + BB→BL 手动（点「同步到 Blender」拉取）」，消除双向回声死循环。本文 §2/§8 的 `finished_edit` 事件驱动推送与 `receiver.py` 不再运行（代码保留潜在复用），详见 README「当前同步架构」。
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

## 7. 增量同步（v3，两端对称）

- **原则：自动同步只传变化的对象，手动按钮全量对齐**。「同步到 Blender」按钮（GET /snapshot）仍全量；两个方向的自动推送都走增量。
- **协议 version 3**：`SyncPayload.deleted: string[]`——字段存在（含空数组）= 增量快照（接收端只 upsert payload 内对象 + 删 deleted 列表，**不做 keep_ids 差集删除**）；缺失 = 全量（旧行为）。旧端（v2）校验 version ≠ 2 → 400 拒绝 v3——增量绝不会被旧端当全量误删。
- **per-object 指纹**：bone/cube 的 name/变换/尺寸/inflate/**parent id**（层级变化触发）+ 动画 name/length/loop/keyframe 细节；id 用 applier 持久 id（payload 同源）。bb_root 是合成根，不进指纹表。**cube 指纹含 UV 面矩形/旋转 + 纹理**（`texSig` = name+w×h，纹理改名/改尺寸也触发增量，不只 uuid）；整体 `projectFingerprint()` = 所有 per-object 指纹拼接 hash。
- **BB → GL 增量**（`index.ts sentFps` / `serializeIncremental`）：空表 → 全量；否则只带指纹变化对象 + deleted。推送成功才更新 sentFps；GL apply 成功后 sentFps 重置（防把 GL 应用内容当变化重发）。增量加**父链锚点展开**（`expandAncestors`：变化对象的父 bone/祖先即使未变化也进 payload，GL 端 parenting 找得到父，不摘挂到根）。
- **GL → BB 增量**（`watcher._sent_fps` / `serializer.to_incremental`，与 BB→GL 对称）：watcher 维护 per-object 指纹表基线（`object_fingerprints`，键约定 b:/c:/a: 前缀），`to_incremental` 只发变化对象 + deleted；首推/场景切换全量（不带 deleted）。**`_sent_fps` 必须绑 scene_id**：切换场景（blockblend_id 保留）后旧指纹表当基线 → 旧对象全进 deleted 被误删，故 scene_id 变化强制 `_sent_fps=None` 全量首推。
- **GL → BB 正向上行字段（2026-08-13 补齐）**：cube payload 的 `uv`（各面像素矩形 + rotation）/ `texture`（材质名，位图不过协议）/ `texture_size`（归一化换算用）/ `visibility`（Blender 隐藏 → BB 不可见）/ `inflate`（对象属性 `blockblend_inflate`）——协议字段早期就有，但一度只有反向实现（BB→GL snapshot.ts 产出、importer 消费），正向不产出、applier 也不消费。现在正向提取是 importer 写 UV 的严格逆（面靠局部法线定位、角点靠 BB 空间极值位、rotation 规范化取未翻转矩形；角表唯一事实源在 `coord`）。`uv=null` 是「别碰」信号：applier 完全跳过面数据，不清空 BB 已展好的 UV。
- **GL 端 apply**：增量模式 `_delete_named_objects`（deleted id，子先于父）与 `_delete_named_actions`（deleted 动画 id → 删对应 action，只碰有 blockblend_id 的）。**增量动画 bone 查找回退场景**：增量 payload bones 只含变化对象，但动画全量序列化 → `_apply_animations` 的 bone_objs miss 时回退 `_find_by_id`（纯动画编辑 bones 空，否则 keyframe 全丢）；全量模式不回退（bones 覆盖全部，避免命中删除竞态旧对象）。
- 验证：真实 Blender 5.1 headless 冒烟（首推全量 → 移动增量只含变化 cube → 删除进 deleted → 无变化全空）；事件链路模拟 6 场景。自动化：Python 195 / TS 79。

## 8. BB → GL 推送确认协议（2026-08-07）

- **单调 seq 防乱序/重复**：BB 推送带单调 `seq`（`index.ts nextSeq()`，**localStorage 持久化**——插件重载后继续递增，否则归零会被 GL 端 `_last_seq` 判 stale 全拒）。receiver 在 `_pending_lock` 内 check-then-set 原子拒绝 ≤ 已处理序号的旧包，被拒回 **200 + `stale:true`**（BB 端基线不动、不重试，旧包内容已被更新推送覆盖）。
- **apply 确认**：带 seq 的推送，receiver 主线程 apply 完成后经 threading.Event 通知 handler 线程——**200 = 已应用**（BB 增量基线 sentFps 可安全前移）；**500 = 应用失败/同步禁用/超时**（`APPLY_CONFIRM_TIMEOUT=8s`）→ BB 端基线不动。apply 异常的具体错误透传给 BB（不再笼统报 apply failed）。
- **BB 端失败退避重试**：推送失败/被拒 → 1s→2s→4s→8s→10s 指数退避重发**最新增量**（sentFps 未前移 → 重发全部未确认变化），GL 未启动/禁用/apply 失败时恢复后自动补发，不丢编辑；成功 `clearRetry`。被更新推送覆盖的排队包立即 `superseded` 失败，不干等 8s 超时。
- **fetch 在途去重**：`pushing` 标志 + `repushPending`——在途期间的编辑完成后立即重推（receiver 后写者赢 + seq 拒绝兜底）。
- **BB 端基线 = 序列化快照时刻指纹**（`fnv1a([...nextFps].join('|'))`，非完成时 `projectFingerprint()`）：fetch 在途期间用户继续编辑时，完成时指纹把新编辑并入基线 → 静默检测误判「已推送」→ 该编辑永久丢失。与 GL 端 `_outgoing_fp`（payload 快照指纹）语义一致。
- **GL 端 ack 基线**：`watcher._last_acked_fp` = 最后确认的序列化指纹（`coord.payload_fingerprint`）；`_timer_callback` 序列化后对比——相同（内容与 BB 推来一致，回声/幂等）→ 不推，不同（GL 真实编辑）→ 推；推送成功才前移基线。`receiver.apply` 成功后调 `watcher.ack_fingerprint()`。
  - **apply 并发语义（2026-08-13 修）**：防抖窗口内有挂起本地编辑（`_dirty`/`_timer`）时，`ack_fingerprint` 只用 apply payload 涉及的对象合并 `_sent_fps`（`_merge_acked`），**不**用「apply 后整场景」覆盖 `_last_acked_fp`——否则未推送的本地编辑被记为已确认而吞掉。同时 `_apply_epoch` 递增作废在途 BL→BB 发送的基线前移（其 `_update_ui` 发现 epoch 变则丢弃但清 `_sending`）。BB 侧 `onSync` 对称：apply 前捕获 `hadPending`，有挂起编辑只 `mergeAckedObjects` + `applyEpoch` 递增。
- **client 超时 3s**（从 1s 调大）：BB 端 apply 大 payload（几何+动画重建、UV 求解）可能 >1s，1s 把「服务器仍在处理」误判失败 → 面板误报未连接 + 重试风暴。

## 9. 已知限制

- 已知限制：不走 Undo 的 BB 修改（控制台/脚本直接改属性、纹理绘制位图）不触发 BB → BL 同步；纹理位图本来就不在同步内容里，几何/动画全部编辑路径均经 Undo 已验证（拖动、旋转、缩放、属性面板、keyframe、动画增删改/重命名、节点增删、Outliner 操作）。
- 后改者赢：极端并发编辑丢改动，无冲突提示。
- 动画整条重建（BB 端 updateAnimation）与 BEZIER 降级等现状限制不变。
