# 09 — 编辑基础设施（Undo / Property / Outliner 树 / 剪贴板）

> 源码：`js/undo.js`、`js/edit_sessions.js`、`js/copy_paste.js`、`js/outliner/outliner.js`、`js/outliner/abstract/outliner_node.ts`、`js/outliner/types/group.js`、`js/util/property.ts`、`js/util/event_system.ts`
> 对应同步关注点：Undo 快照机制、Property 元数据、outliner 树操作、复制粘贴、事件总线（同步桥接入口）。

## 1. 全局架构总览

Blockbench 场景分三层存储（见 01 文档 §1）：
1. **扁平数据列表**：`Project.elements`（元素）+ `Project.groups`（分组），所有节点登记一次。
2. **outliner 树**：`Outliner.root` 嵌套 `children`。
3. **3D 场景图**：`Project.nodes_3d[uuid]` → THREE.Object3D。

保存格式正是三层模型的投影（elements 扁平数组 + groups 扁平数组 + outliner 树 uuid 引用）。

## 2. Undo 系统（js/undo.js）

### 2.1 栈结构

```js
UndoSystem {
  index: 0,          // 游标，指向"当前所在历史位置"
  history: [],       // 历史条目
  current_save,           // 进行中的编辑快照（initEdit 创建）
  current_selection_save, // 进行中的选择快照
}
```

每个项目持有一个 UndoSystem（`window.Undo` getter = `Project.undo`）。

历史条目：
```js
{
  before: UndoSystem.save,   // 编辑前快照
  post:   UndoSystem.save,   // 编辑后快照
  action: 'Delete group',
  type: 'edit' | 'selection',
  time,
  selection_before/post?: UndoSystem.selectionSave,
}
```

### 2.2 initEdit / finishEdit / cancelEdit

- `initEdit(aspects, amended)`：`aspects.cubes` 告警转 `elements`；`startChange`；`current_save = new UndoSystem.save(aspects)`（**编辑开始就抓 before 快照**）；`aspects.selection` 时建选择快照；派发 `'init_edit'`。
- `finishEdit(message, aspects)`：构造 `{before: current_save, post: new save(aspects), action}`；比较 selection 快照（无变化不记录）；**截断 redo 分支**（`history.length = index`）；push + 超限 shift；`Project.saved=false`；派发 `'finished_edit'`；EditSession 活跃时 `sendEdit(entry)`。
- `cancelEdit(revert_changes)`：丢弃 current_save；revert_changes 时 `loadSave(current_save, new save(aspects))` 回滚。

### 2.3 快照机制 UndoSystem.save

`fromState(aspects)` 按 aspects 分派抓取：
- `aspects.elements` → `{uuid: getUndoCopy()}`；
- `aspects.outliner` → `Outliner.toJSON()`（整棵树）；
- `aspects.groups` → `groups.map(g => g.getChildlessCopy(true))`（只存 Group 自身）；
- collections/textures/texture_groups/layers/animations/keyframes/animation_controllers → 各自 getUndoCopy；
- settings/uv_mode/display_slots/... → 标量/快照。

`save.load(reference, mode)` 是 undo/redo 实际执行者，以 reference（另一方向快照）作差分：
- **elements**：遍历 this.elements 的 uuid——存在 → `extend` + `updateAll`；不存在 → `fromSave` 重建；再遍历 reference.elements 不在 this 的 → 删除（**集合差还原增删**）。
- **groups**：同样 extend-or-create + 差分删除。
- **outliner**：`Outliner.loadJSON` 整体重挂。

### 2.4 undo / redo / remoteEdit

- `undo()`：`index--`，`loadSave(before, post)`，selection 恢复，EditSession 广播。
- `redo()`：对称。
- `remoteEdit(entry)`：远端编辑 → `loadSave(entry.post, entry.before, 'session')`，默认也 push 进本地 history。

> **总结**：Blockbench 的 undo 是「**双向状态快照 + 差分重放**」——每条编辑存 before/post 两份全量副本，undo/redo 用 uuid 反查做 extend/重建/删除。`getUndoCopy` 是每个数据类型的职责（多态）。**这给了同步工具一个现成的同步单元**：EditSession 正是复用这套快照做多端协作。

## 3. EditSession（多端协作，js/edit_sessions.js）

用 PeerJS（WebRTC）做多人协作。核心思想：**把 Undo 的 before/post 快照作为同步单元**，远端用 `Undo.remoteEdit` 走和本地 undo 相同的 `save.load` 路径。

- `start(username)`：创建 Peer 做 host；新客户端连入发 `init_model`（`Codecs.project.compile({uuids:true, bitmaps:true, backup:true, history:true})`）。
- `join(username, token)`：按 token 连接。
- `sendEdit(entry)`：`{before: omitKeys(entry.before,['aspects']), post: omitKeys(entry.post,['aspects']), save_history, action, time}`，JSON 序列化后 `sendAll('edit', ...)`。
- `processData`：`'edit'` → `Undo.remoteEdit`；`'init_model'` → `Codecs.project.parse`；`'command'` → undo/redo/quit_session。

> **对同步**：BlockBlend 不需要 PeerJS，但可以借鉴"把 before/post 快照序列化为最小传输单元"的思路——不过 BlockBlend 采用全量快照 + 按 id diff，更简单直接。

## 4. Property 系统（js/util/property.ts）

（详见 01 文档 §5。）核心：声明式属性表，统一驱动 merge/copy/reset。类型 `string/enum/molang/number/boolean/array/object/instance/vector/vector2/vector4`。

## 5. OutlinerNode 基类（outliner_node.ts）

（详见 01 文档 §3。）

## 6. Outliner 树序列化（outliner.js）

### 6.1 Outliner.toJSON / loadJSON

（详见 01 文档 §8、06 文档 §4.3/§5.2。）`compileGroups/parseGroups` 已废弃为别名。

### 6.2 moveOutlinerSelectionTo（拖拽重排/重父级，outliner.js:412）

1. **防环检测**：item 是 target 祖先则 return。
2. **收集待移动项**：遍历 Outliner.root 收集"已选中且父未选中"的最顶层选中项。
3. **duplicate 分支**：Alt 按下时复制。
4. **place(obj) 核心**：
   - 记录 `matrix2 = scene_object.matrix`、`matrix_world = scene_object.matrixWorld`。
   - `order==0` → `addTo(target)`；否则 `sortInBefore(target, order)`。
   - `updateTransformRecursive(obj)` 递归刷新 transform。
   - 比较父级变更前后 matrixWorld，有差异置 `adjust_position_viable`。
   - `options.adjust_position`：取 `parent.matrixWorld` 逆 × 旧父 matrixWorld 得变换差矩阵，`decompose` 出 position/quaternion/scale，`changeNodeLocalPosition` 改位置、quaternion 反算欧拉写 rotation——**重挂父子后自动补偿坐标保持世界姿态**。
5. `Undo.finishEdit('Move elements in outliner')`。

配套校验 `canAddOutlinerNodesTo` / `canAddOutlinerSelectionTo`：检查 `parent_types`/`child_types`/behavior。

## 7. copy_paste（复制粘贴，js/copy_paste.js）

`Clipbench` 全局剪贴板：`elements/groups/vertices/faces/types/last_copied`。

### 7.1 复制（深拷贝）

- `setElements(arr)`：逐元素 `getSaveCopy()`；isApp 时写 HTML（`JSON.stringify({type:'elements', content})`）。
- `setGroups(groups)`：`g.getSaveCopy(true)`（**整树递归**含 children）。

### 7.2 粘贴 pasteOutliner

```js
Undo.initEdit({outliner:true, elements:[], groups:new_groups, selection:true})
target = Group.first_selected || Outliner.selected[0] || 'root'
// 有 Clipbench.groups：递归 new Group(obj).addTo(parent).init() + 唯一名 + resetUniqueValues
// 有 Clipbench.elements：new Type(save)（新 uuid）→ canAddOutlinerNodesTo → init + addTo + 唯一名
//   记录 new_elements_by_old_id[save.uuid] = copy；最后用映射修复内部 children 引用
```

**uuid 处理**：`fromSave(keep_uuid=true)` 保留 uuid（加载/undo）；粘贴传 0 → 新 uuid。`createUniqueName()` 去重；`Property.resetUniqueValues` 重置 `copy_value:false` 字段。

## 8. EventSystem（js/util/event_system.ts）

`EventSystem.dispatchEvent/on/once/addListener/removeListener` 是 Blockbench 观察者总线（回调数组、`on` 支持空格分隔多事件、返回可 delete 句柄）。

`Blockbench` 本身继承 EventSystem，全局事件：`init_edit` / `finish_edit` / `finished_edit` / `create_undo_save` / `load_undo_save` / `save_project` / `load_project` / `select_format` / `render_frame` 等。

> **对同步**：跨应用同步桥可监听 `'finished_edit'`（`{aspects, message}`）导出 aspects 涉及的 uuid 集合与 `getSaveCopy` 结果，或监听 `'save_project'`/`'load_project'` 拦截项目流。

## 9. 同步语义要点

1. **Undo 快照 = 同步单元**：`Undo.finishEdit` 之后的 entry（before/post）可序列化为最小同步单元（EditSession 已示范）。BlockBlend 用全量快照 + 按 id diff 更简单。
2. **事件桥接**：在 `Blockbench.dispatchEvent('finished_edit', {aspects, message})` 挂监听可拦截编辑流；`aspects.elements/groups` 给出受影响对象集合。
3. **树变化走 Outliner.toJSON/loadJSON**：层级变化（拖拽/重排/重父级）一律用 uuid 引用树，避免自己遍历 children 造成不一致。
4. **reparent 补偿**：`moveOutlinerSelectionTo(adjust_position)` 用矩阵/四元数反解补偿本地坐标保持世界姿态——同步 reparent 必须复刻（BlockBlend 已用标准 parent + 矩阵烘焙对应）。
5. **Property 驱动序列化**：字段清单 = 类型 properties 表；`copy_value:false` 的字段在复制时重置（同步时注意这类字段不应随对象复制传播）。
6. **uuid 是唯一稳定锚点**：所有同步（Undo 差分、outliner 树、动画 animators、贴图引用、Group 层级）都以 uuid 关联。BlockBlend 用 `blockblend_id` 持久化跨会话稳定 id。
