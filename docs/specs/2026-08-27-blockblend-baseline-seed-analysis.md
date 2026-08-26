# BlockBlend 同步基线 seed 方案问题分析（dcadc6e 回退记录）

- 日期：2026-08-27
- 提交：`dcadc6e`（fix(sync): 杜绝 reload/全量同步后 BB 突然偏移）——已 `git reset --hard` 回退，仅存于 reflog
- 回退后基线：`faac9d0`（feat(animation): 「推送到 Blockbench」改为纯数据增量推送）
- 结论：`dcadc6e` 的「seed 基线」机制存在结构性 id 空间错配，**下一次 apply 几乎必然被误判成场景切换 → clearAll(true) 摧毁全部已同步节点与持久化绑定 → 全量重建**，视觉偏移 + 反向推送把重建节点当新增灌回 Blender（叠 Armature）。用户实测「修改后同步更是有问题」，回退后恢复正常。
- 状态：本文档仅记录问题分析，**不实现修复**。修复方向见 §5 供未来参考。

---

## 1. 提交想修的问题（4 条）

1. 再拉/再导叠 `Armature.001`，`serialize_mc` 取 `armatures[0]`（旧 rest）推回 BB → 整模偏移。
2. 插件重载后 `lastPayload=null`，下一次全量 apply 把每个节点当 added 重写（复用链失效）。
3. resolve miss（重载后增量/过期 id）把节点摘到 root，位置/层级错。
4. 导入不拆上一套，残留对象被当成权威推回。

修复手段：BL 端 `purge_previous_import` + `_pick_sync_armature`；BB 端 `seedFromProject`/`resetSession` + 名字兜底 + resolve miss 保持原父；重新挂上 `load_project`/`new_project` 监听器。

---

## 2. 根因分析

### R1（核心，结构性）seed 基线 scene_id 与 BL 推送不在同一 id 空间 → 必然误判 sceneChanged

**证据链：**

- BL 端 payload `scene_id`：dict 分支 `scene.get("blockblend_id","") or scene_name`（`serializer.py:1206`）；真实场景走 `_scene_id`（`serializer.py:622`）——`blockblend_id` 优先，**为空自动生成 uuid4 写回**（随 .blend 保存），仅只读/异常才回退场景名。均为 Blender 侧稳定 id，与 BB 工程名几乎不可能相等。
- BB 端 seed 基线来源 `serializeProject()`：`scene_id: Project?.name ?? 'untitled'`（`blockbench_plugin/snapshot.ts:519`）——BB 工程名。`serializeIncremental` 同（`snapshot.ts:256,330`）。
- 判定路径（三条独立代码，全部同条件）：
  - 增量推送 → `incrementalDiff`（`applier.ts`）：`sceneChanged = lastPayload !== null && lastPayload.scene_id !== payload.scene_id`
  - 全量推送 → `computeDiff`（`diff.ts` 首行）：`prevPayload.scene_id !== next.scene_id` → sceneChanged=true
  - apply：`sceneSwitched = lastPayload !== null && lastPayload.scene_id !== payload.scene_id` → `clearAll(sceneSwitched)`（`applier.ts`）

**触发链：** 插件重载或 BB 切工程 → `resetSession()`（`lastPayload=null`）→ `seedFromProject(serializeProject())`（垫入 BB 工程快照，`scene_id` = 工程名）→ BL 下一次推送（增量或全量）的 `scene_id` 是 Blender 侧 id → **两者不相等** → `sceneChanged=true` 且 `sceneSwitched=true` → `clearAll(true)`：

- 删除 `boneNodes`/`cubeNodes`/`animNodes` 全部节点（`applier.ts` clearAll）
- **清空 localStorage 当前 scene 分区**（持久化绑定销毁，`applier.ts` clearAll(clearPersisted) 分支）
- 复用链（会话表/uuid/idMap）全空 → 每个对象走新建分支，uuid 全新 → `persist()` 落盘新绑定 → 下一次 BB→BL 反向推送把重建节点当「新增」推回 Blender → 叠对象。

**即：该提交在自己路径上重新制造了它想修的「叠 Armature + 偏移」。**

**前提修正（ui.py 的掩盖）：** `dcadc6e` 的 `ui.py` 在拉取后写 `scene.blockblend_id = BB 工程名`，所以「先拉取 → 插件重载 → 再推」这条路径上两端 scene_id 碰巧一致，R1 不触发。R1 在以下常见路径触发：

- 插件重载时 BB 工程名 ≠ BL 当前 `blockblend_id`（旧体系写入的稳定 id / 场景名兜底 / 用户改过场景名）。
- BB 端 `load_project`/`new_project` 切到另一工程：seed 的是新工程名，BL 还在推旧场景。
- BL 多场景切换推送，BB 打开的工程名与之不一致。

### R2 重新启用了 load_project/new_project 监听器 —— 2026-08-18 明确禁用的设计决策被静默回退

`index.ts` 现基线（`faac9d0`）长注释：2026-08-18 起禁用 `finished_edit`/`load_project`/`new_project` 监听器（双向回声死循环；BB→BL 改为手动拉取）。`dcadc6e` 重新注册了后两者，回调做 `resetSession() + serializeProject() + seedFromProject()`。

**问题：** BB 工程事件与 Blender 状态无关——用户切工程时 BL 端既不感知也不重置（`_sent_fps` 仍在），下一次推送必然基于旧场景。这恰好把「最易与 BL 状态不同步的时刻」接进了「最易误判 sceneChanged 的操作」（R1 的触发条件之一）。

### R3 seed 只垫 lastPayload，内容/结构不对齐

`resetSession` 清空了 `boneNodes`/`cubeNodes`/`animNodes`/`boneIds`/`cubeIds`/`animIds`/`idMap`/`sceneId`/`persisted`；`seedFromProject` 只把快照塞进 `lastPayload`。即使 scene_id 碰巧一致，仍有问题：

- **id 空间不对齐（无持久化绑定/首次同步）：** seed 基线里节点的 `id` = `getBoneId ?? uuid`，uuid 是 BB 侧锚点；BL 推送的 id 是 Blender 侧 id。`computeDiff` 按 id 做差集 → 全部 added + 全部 removed（removed 因会话表已清空而 no-op，added 走复用链）→ 名字不唯一时（正是 Armature.001 场景）新建 → 复制。
- **BB 端本地对象被误删：** seed 基线含 BB 工程全部节点；BL 全量推送只含 BL 场景对象。BB 端独有对象 → 差集判 removed → applyBones/applyCubes 删除（会话表里有它时）。回退前行为（`lastPayload=null` → sceneChanged=true → removed=[]）**不删除** BB 端本地对象；seed 后开始删。BB 端未同步的本地新增有数据丢失风险。
- **语义冒充：** seed 用「BB 工程快照」冒充「BL 上次发送的内容」。BL 侧对已同步内容的记忆在 `_sent_fps`（watcher），BB 侧记忆在 `lastPayload`——两者必须由同一来源（BL 上次实际发送的 payload）维护，seed 打破了这个契约。

### R4 名字兜底（findUniqueBoneByName / findUniqueCubeByName）匹配错节点 + 不补会话表

- **唯一重名匹配错节点：** 兜底在 resolveBone 之外单独调用（`resolveBone(b.id, uuidBones) ?? findUniqueBoneByName(b.name, uuidBones)`）。在「再导叠 Armature.001」场景里，新 armature 的 bone 与旧残留同名的概率极高——若名字唯一，会复用**旧 armature 残留节点**（旧 rest/旧层级），把新数据写进错节点 → 坐标/层级错；若重名则返回 undefined（保守，退回旧行为）。
- **不补会话表：** `resolveBone` 命中回退时会把绑定补回 `boneNodes`（快路径）；名字兜底绕过该逻辑。后续以该 bone 为父的引用（`applyCubes` 的 `c.bone` 解析只走 `resolveBone`，无名字兜底）仍 miss → 触发 R5。

### R5 resolve miss 保持原父 —— 与旧代码明确记载的必需行为矛盾

旧代码（`faac9d0`）对 bone/cube 一律「无条件校正挂载」，注释明确：bone 删除后 cube 可能被连带脱离 Outliner，必须恢复重挂；换父必须重挂否则留在旧父下。`dcadc6e` 改为 miss 时保持原父：

- 父真被删除（BL 侧删除后增量未带该 bone）→ 节点挂在已删除/过期父组下，层级腐烂，不再自愈。
- 与 R4 叠加：cube 父解析 miss → 保持原父 → 挂在旧 armature 残留层级下。

### R6 BL 端次要变化（非回归，记录备查）

- `_pick_sync_armature`：多套 tagged armature 时取 `pool[-1]`（最后导入）而非旧 `armatures[0]`。配合 purge 后通常只剩一套，风险低；但 purge 不覆盖「用户复制带存值的 armature」（存值属性随对象复制）的路径。
- `_cube_is_visible` 替代恒 `True`：行为变更（隐藏 cube 不再推送为可见），语义正确性提升，但改变了既有契约。
- `purge_previous_import` 是破坏性操作：删所有带存值（`blockblend_bb_bones`/`blockblend_bb`）的对象，**包括用户对导入结果做过的编辑副本**。再拉/再导会丢这些修改，需用户确认边界。

---

## 3. 测试为何没拦住

`dcadc6e` 新增测试（`applier.test.ts`）全部通过，因为：

1. `'无 idMap 重载后增量：cube 仍保持原父'`：两次 apply 用**同一个 `scene_id`**（`'reload-no-idmap'`），从构造上排除了 R1 的 id 空间错配——而 R1 恰是真实环境的常态。
2. seed 路径（`seedFromProject`/`resetSession`/`seedApplyBaseline` 与 `load_project`/`new_project` 接线）**完全没有测试**——新增测试只覆盖「重载后增量 apply」，未覆盖「seed 后下一次 apply」。
3. 名字兜底测试只在单 armature、名字唯一、无残留的隔离场景验证「复用不复制」，未覆盖「两套 armature 同名残留」的碰撞场景，也未验证会话表补表。

即：测试验证了「各自孤立的正确分支」，没验证「seed 与 BL 推送对接」这个真实集成点。

---

## 4. 复现路径（用户实测一致）

1. BB 打开工程 A，BL 场景 S 已同步（`scene_id` 为 S 的稳定 id，≠ 工程名 A，或工程名与 S 不同名）。
2. BB 插件重载（或 BB 内切换工程到 B）。
3. BL 任一编辑触发推送（增量或全量）。
4. apply 判 sceneChanged → clearAll(true) → 全部节点重建、uuid 换新、持久化绑定销毁。
5. 视口偏移/动画绑定断裂；BB 内任一编辑 → BB→BL 反向推送把重建节点当新增 → Blender 叠 Armature/重复对象。

---

## 5. 修复方向（未实现，供未来参考）

真问题：**「重载后 BB 端对 BL 记忆缺失」不能用「BB 工程快照」来冒充**。候选方向（择一或组合）：

1. **seed 基线走 BL 空间：** seed 的 payload 必须携带 BL 侧 `scene_id` 与 BL id（从 localStorage 绑定反查失败即不 seed），否则 seed 退化为空。最小改动：`seedFromProject` 校验 `scene_id`/id 空间，不匹配就不垫。
2. **豁免 seed 基线：** `apply` 对「seed 产生的 lastPayload」标记来源，scene 判定与差集删除跳过该基线（视同 `lastPayload=null`），只把它当复用提示。这保留复用收益、消除删节点与误判。
3. **load_project/new_project 不接同步状态机：** BB 工程切换与 BL 状态解耦（维持 2026-08-18 决策）；重载后的重置只发生在「BL 推送到达、且 BL 自身 scene 变化」时。
4. **名字兜底降级：** 仅当「名字唯一 + 全表无任何绑定冲突」时启用，命中后补会话表；对 cube 父解析同样加名字兜底并补表，消除 R4/R5 叠加链。
5. **保持原父需配孤儿检测：** 父解析 miss 且父在 BB 树中不存在时，仍重挂 root（保留旧注释记载的「bone 删除后 cube 被连带脱离 Outliner 必须恢复」行为）。

## 6. 相关代码位置

| 位置 | 说明 |
|---|---|
| `blender_addon/serializer.py:622,1206,1210` | BL 端 `scene_id` 来源：`_scene_id` 优先 `blockblend_id`、为空自动生成 uuid4 写回、仅只读回退场景名 |
| `blockbench_plugin/snapshot.ts:256,330,519` | BB 端 `scene_id` = `Project?.name` |
| `blockbench_plugin/diff.ts` computeDiff 首行 | 全量 scene 判定 |
| `blockbench_plugin/applier.ts` incrementalDiff / apply / clearAll | 增量 scene 判定、sceneSwitched、`clearAll(true)` 删节点+清 localStorage 分区 |
| `blockbench_plugin/index.ts`（`faac9d0` 约 402 行注释） | 2026-08-18 禁用监听器的原始决策与理由 |
| `blockbench_plugin/applier.test.ts` 尾部两个新增测试 | 未覆盖 seed 对接、scene_id 固定同值 |
