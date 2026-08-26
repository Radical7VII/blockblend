# 01 — 数据模型与 Outliner

> 源码：`js/outliner/**`（abstract + types）、`js/util/property.ts`、`js/io/project.ts`（部分）
> 对应同步关注点：节点树结构、uuid 锚点、扁平列表 vs 树、序列化/反序列化生命周期。

## 1. 三层存储模型（Blockbench 场景的心智模型）

Blockbench 的场景模型分三层存储，彼此独立又通过 uuid 关联：

1. **扁平数据列表**：`Project.elements`（元素，`OutlinerElement` 实例）与 `Project.groups`（分组，`Group` 实例）。无论嵌套多深，所有节点都在这两个扁平数组里登记一次。
2. **outliner 树**：`Outliner.root` 是根级兄弟数组；嵌套关系由节点上的 `children` 数组表达。只有"可做父"的节点（Group/Armature/Mesh/Spline 等）才带 `children`。
3. **3D 场景图**：`Project.nodes_3d[uuid]` 是每个节点对应的 THREE.Object3D（`element.mesh` / `element.scene_object` getter 访问），`Project.model_3d` 是场景根。

`OutlinerNode.uuids` 是全局 `uuid → 节点实例` 注册表，是所有"按 uuid 反查对象"操作的枢纽。

**保存格式正是这套三层模型的投影**（详见 06 文档）：
- `model.elements` = `Project.elements` 逐项 `getSaveCopy()` 的扁平数组；
- `model.groups` = `Group.all` 逐项 `getSaveCopy(false)` 的扁平数组；
- `model.outliner` = `Outliner.toJSON()` 生成的纯树结构（只含 uuid/isOpen/children，不含几何数据）。

> **对同步**：层级（树）与几何（元素）是分离的两份数据，必须同时同步，且以 uuid 为锚点。

## 2. 类层次

```
OutlinerNode (抽象, js/outliner/abstract/outliner_node.ts)
├── OutlinerElement (抽象, js/outliner/abstract/outliner_element.ts)
│   ├── Cube        (js/outliner/types/cube.js)
│   ├── Mesh        (js/outliner/types/mesh.js)
│   ├── Locator     (js/outliner/types/locator.js)
│   ├── NullObject  (js/outliner/types/null_object.js)
│   ├── SplineMesh  (js/outliner/types/spline_mesh.js)
│   ├── Billboard   (js/outliner/types/billboard.js)
│   ├── BoundingBox (js/outliner/types/bounding_box.ts)
│   ├── TextureMesh (js/outliner/types/texture_mesh.js)
│   ├── Armature    (js/outliner/types/armature.ts)
│   └── ArmatureBone(js/outliner/types/armature_bone.ts)
└── Group          (js/outliner/types/group.js)  ← 不是 OutlinerElement!
```

关键区分：
- **Group** 是 `OutlinerNode` 子类，进 `Project.groups`，是轻量层级/枢轴节点。无几何、无 from/to、无面，只有 origin/rotation。在 `bone_rig`（Bedrock）格式下充当 "bone"（默认名 bone、名字唯一、有骨骼预览）；在 Java 格式下就是普通文件夹分组。
- **ArmatureBone** 是 `OutlinerElement` 子类（进 `Project.elements`），是真骨骼：有 `vertex_weights`（顶点蒙皮权重）、`length/width/connected`，对应 `Format.armature_rig`。
- **Armature** 是 `OutlinerElement` 子类，蒙皮骨架容器，children 为 `(ArmatureBone|Mesh|NullObject)[]`。

## 3. OutlinerNode 基类（js/outliner/abstract/outliner_node.ts）

### 3.1 实例字段

| 字段 | 说明 |
|---|---|
| `name` | 节点名 |
| `uuid` | `guid()` 生成的全局唯一 id（**同步锚点**） |
| `export` | 是否导出（默认 true） |
| `locked` | 锁定（不可编辑/选择） |
| `scope` | 多文件作用域 |
| `parent` | `OutlinerNode \| 'root'` |
| `selected` | 是否选中 |
| `_static` | `Object.freeze({properties:{}, temp_data:{}})`——**冻结外层、内部 properties 可变**。这是"每实例动态几何数据"与"原型共享的 Property 默认值"分离的机制。 |
| `children?` | 仅"可做父"节点有 |

### 3.2 静态成员

```js
static properties          // {name: Property, ...}
static behavior            // {movable, rotatable, parent, unique_name, ...}
static behavior_overrides  // [{condition, priority, behavior}]
static all / selected      // 类型级集合（defineProperty 动态生成）
static preview_controller  // NodePreviewController
static uuids               // {uuid: node} 全局注册表
```

`getTypeBehavior(flag)` 会先按 priority 遍历 `behavior_overrides`，`Condition(override.condition)` 命中则用 override 的 behavior，否则用 `constructor.behavior[flag]`。**这是格式条件化行为的关键机制**（如 `bone_rig` 下 Group `unique_name:true`）。

### 3.3 树操作

- `init()`：注册 uuid 到 `OutlinerNode.uuids`；若无父或 root 中不存在则 `addTo('root')`。**创建节点后必须调用 init()**。
- `addTo(target, index=-1)`：自动解析"组参数"——若 target 无 children，则改为插到 target 的父数组里 target 之后（即"移到某元素后面"）；校验 `parent_types`；`removeFromParent()` 后 push/splice。
- `sortInBefore(element, index_modifier)`：插到 element 前/后。
- `removeFromParent()` / `getParentArray()`：parent==='root' → `Outliner.root`，否则 `parent.children`。
- `getAllAncestors()` / `isChildOf(node, max_levels)`：祖先/后代判定（带层数上限，防环）。
- `remove(remove_children)`：移除 preview、注销 uuid、`removeFromParent()`。
- `rename()/saveName()/sanitizeName()/createUniqueName()`：重命名管线（saveName 内嵌 `Undo.initEdit/finishEdit('Rename element')`；`sanitizeName` 按 `name_regex` 过滤非法字符；`createUniqueName` 加数字后缀去重）。

### 3.4 behavior 表（与同步最相关）

| behavior | 含义 |
|---|---|
| `movable` | 可移动（有位置） |
| `rotatable` | 可旋转（有 rotation，`has_pivot` 配合） |
| `resizable` | 可缩放尺寸 |
| `parent` | 可做父节点 |
| `use_absolute_position` | 位置是绝对坐标（需减父 origin） |
| `select_children` | 选择时子节点行为 |
| `unique_name` | 名字必须唯一（bone_rig 的 Group 开启） |
| `child_types` / `parent_types` | 允许的父/子类型白名单 |
| `has_pivot` | 有旋转枢轴 |

## 4. OutlinerElement 生命周期（js/outliner/abstract/outliner_element.ts）

### 4.1 生命周期锚点

- `init()`：`super.init()`（注册 uuid + 挂 root）+ `Project.elements.safePush(this)` + 建 preview mesh。
- `remove()`：unselect + super.remove + 从 `selected_elements/elements` 移除 + 递归删 children + 清 animator。
- `duplicate()`：`new (this.constructor)(this)` 实例拷贝 + 数字后缀 +1 + `sortInBefore` + `resetUniqueValues` + 唯一名 + 递归复制 children。
- `select()/unselect()/markAsSelected()`：选择状态管理（shift/ctrl 多选、子级联动）。

### 4.2 getSaveCopy / getUndoCopy / fromSave

```ts
getUndoCopy(): any   // base: new Constructor(this); copy.uuid; copy.type; delete copy.parent
getSaveCopy(): any   // base: 遍历 constructor.properties 逐个 Property.copy; save.export = export?undefined:false; save.uuid; save.type
static fromSave(obj, keep_uuid=false): OutlinerElement  // Type = OutlinerElement.types[obj.type] || Cube; new Type(obj, keep_uuid?obj.uuid:0).init()
static registerType(constructor, id)  // 登记到 OutlinerElement.types[id], 设 prototype.type, 补 name/export/locked/scope Property, 生成类型级 all/selected getter
```

**关键设计**：`fromSave(keep_uuid=true)` 保留原 uuid（加载项目/undo 重建）；`keep_uuid=false`（粘贴）传 0 → 构造器 `uuid || guid()` 生成全新 uuid。**粘贴 = getSaveCopy（保留 uuid 的数据副本）→ 反序列化重建（新 uuid）→ 用旧 uuid→新对象映射修复内部引用**。

`OutlinerElement.isTypePermitted(type)`：按 Format 能力过滤 locator/mesh/spline（如 `!Format.meshes` 时 mesh 类型不可建）。

## 5. Property 系统（js/util/property.ts）——类型系统的基石

`Property<T>` 把"字段的类型、默认值、序列化、合并、重置、UI 元数据"集中到一个描述符，挂到目标类的静态 `properties` 表。

### 5.1 类型体系

`string / enum / molang / number / boolean / array / object / instance / vector / vector2 / vector4`。

构造时按类型置 `isString/isEnum/isMolang/isNumber/isBoolean/isArray/isVector/...` 布尔标志。

### 5.2 三个核心方法

| 方法 | 方向 | 行为 |
|---|---|---|
| `merge(instance, data)` | 数据对象 → 实例 | 先 `Condition` + `data[name]==undefined` 短路；按类型分派 `Merge.string/number/molang/boolean`；数组/向量用 `instance[name].replace(data[name])`（**原地替换，保持数组引用稳定**——对 Vue/three 引用很重要）；object 用 `structuredClone`；instance 引用赋值 |
| `copy(instance, target)` | 实例 → 数据对象（序列化） | 数组/向量 `slice()`（数组内对象逐项 JSON 深拷贝）；object `structuredClone`；标量浅拷贝 |
| `reset(instance, force)` | 实例 → 默认值 | 数组/向量 `replace(dft)`；其余直接赋值 |

`getDefault()`：default 若是函数则调用（可依赖 instance/Format 上下文）；array 返回 `slice()`、object 返回 `structuredClone()`（**防止共享默认值被污染**）。

### 5.3 metadata

`condition`（ConditionResolvable，按 Format/feature 决定属性是否启用）、`exposed`（是否暴露为 API）、`export`（是否随导出）、`copy_value`（复制时是否拷贝；`false` 的字段在复制时被 `resetUniqueValues` 重置）、`label/description/placeholder`（UI）、`options/values`、`merge/reset/merge_validation`（自定义）、`inputs`（表单控件）。

> **意义**：新增元素类型只需 `new Property(MyClass, 'vector', 'origin', {...})` 即自动获得"构造初始化、extend 合并、save 序列化、undo 拷贝、重置、属性面板"全套行为。同步工具读 bbmodel 时，字段清单 = 该类型的 `properties` 表。

## 6. Cube 类（js/outliner/types/cube.js）——坐标语义重点

### 6.1 字段分两层

- **Property 层**（走序列化）：`name`（默认 'cube'）、`box_uv`、`render_order`、`rescale`（java）、`locked`、`shade`（java）、`light_emission`（java）、`export`、`scope`。
- **`_static.properties` 动态容器**（getter 暴露，**不进 Property 序列化**，由 getSaveCopy/getUndoCopy/extend 手动处理）：

```js
faces: { north: CubeFace, east: CubeFace, south: CubeFace, west: CubeFace, up: CubeFace, down: CubeFace },
from: [x0,y0,z0],   // 最小角（未旋转局部空间，像素单位）
to:   [x1,y1,z1],   // 最大角
rotation: [rx,ry,rz], // 欧拉角（度）
origin: [ox,oy,oz],   // 旋转枢轴
```

### 6.2 手动合并的字段

`shade/mirror_uv/inflate/autouv/color/export/visibility`；`from/to` 逐轴 `Merge.number`；`size` → `to = from + size`（兼容旧格式）；`uv_offset`、`stretch`、`rotation`（或旧 `rotated`）、`origin` 逐轴；`rotation_axis`；`faces` 逐面 `face.extend`。

### 6.3 getSaveCopy（省略默认值以最小化文件）

```js
el.from = this.from; el.to = this.to; el.autouv; el.color;
if (!this.visibility) el.visibility = false;   // 默认 true → 省略
if (!this.export)     el.export = false;
if (!this.shade)      el.shade = false;
if (this.mirror_uv)   el.mirror_uv = true;
if (this.inflate)     el.inflate = this.inflate;
if (this.isStretched()) el.stretch = this.stretch;   // 非 [1,1,1] 才写
if (!this.rotation.allEqual(0)) el.rotation = this.rotation;
el.origin = this.origin;                             // 始终写
if (!this.uv_offset.allEqual(0)) el.uv_offset = this.uv_offset;
el.faces = {...}; el.type = 'cube'; el.uuid = this.uuid;
```

### 6.4 CubeFace（js/outliner/types/cube.js:4）

- `uv = [u0, v0, u1, v1]`（轴对齐矩形两对角点，**u0>u1 表示 U 镜像、v0>v1 表示 V 镜像**）。
- `uv_size = [u1-u0, v1-v0]`（带符号）；`set uv_size` 保持左上角不动。
- `rotation`（0/90/180/270，纹理旋转）、`tint`（默认 -1）、`cullface`、`material_name`、`enabled`（默认 true）。
- `getVertexIndices()`：方向 → 4 个逻辑角点索引（见 04 文档 §6.2）。
- `UVToLocal(point)`：UV 矩形 → 3D 面局部坐标（见 04 文档 §5）。

## 7. Group 类（js/outliner/types/group.js）

### 7.1 字段

Property 层：`origin`（默认 `centered_grid ? [0,0,0] : [8,8,8]`）、`rotation`（默认 [0,0,0]）、`scope`、`bedrock_binding`（bedrock 骨骼绑定表达式）、`cem_*`（optifine）、`texture`（per_group_texture）、`color`。

手动字段：`name`（bone_rig 时默认 'bone'）、`children`、`shade/mirror_uv/reset/locked/visibility/export/autouv/isOpen/parent='root'`。

### 7.2 关键算法

- `resolve(undo)`（打散分组）：把 group 的每个 child 提升到父级；对每个 child 先按世界四元数换算回欧拉 rotation，再计算父 group 四元数作用下的位置差 diff 并加到 from/to/origin（Group 递归到其下所有 Mesh/Cube）。**即把父变换烘焙进子节点的本地坐标，保持世界姿态不变。**
- `transferOrigin(origin)`（转移枢轴）：把 group 原点从当前移到新 origin，用四元数换算 shift 反向平移所有后代，保持世界几何不动。
- `getSaveCopy(nested)`：`getChildlessCopy(true)`（保留 uuid）+ nested 时递归 `child.getSaveCopy(nested)` 压进 `children`。
- `getChildlessCopy(keep_uuid)`：`new Group({name}, keep_uuid?uuid:null)` + 遍历 Group.properties 逐个 copy + 手动拷 origin/rotation/shade/mirror_uv/reset/locked/visibility/export/autouv/isOpen；keep_uuid 时记录 `primary_selected`。
- `compile(undo)`：旧导出格式（`{name, ...properties, shade?, ...}`，rotation 全 0 删字段）。

### 7.3 Group vs ArmatureBone vs Armature

| 维度 | Group | ArmatureBone | Armature |
|---|---|---|---|
| 基类 | OutlinerNode | OutlinerElement | OutlinerElement |
| 归属 | `Project.groups` | `Project.elements` | `Project.elements` |
| 几何 | 无 | 无（只有 length/width 视觉） | 无 |
| 骨骼权重 | 无 | `vertex_weights`（`mesh.uuid前6位:顶点key` → 0~1） | 容器 |
| 序列化 | origin/rotation + 手动字段 | `{isOpen, uuid, type, name, children:[uuid]}` + properties | children 为 uuid 数组 |
| 用途 | bone_rig 的骨 / 普通分组 | armature_rig 的骨（蒙皮） | 蒙皮骨架容器 |

## 8. 序列化链路（getSaveCopy 生命周期总结）

```
fromSave(obj, keep_uuid)  →  new Type(obj, uuid).init()   // 构建
     ↓ 运行时可变（V3_add / Merge / extend）
getUndoCopy()  →  new Constructor(this)（Cube/Mesh 覆写为纯对象 {from,to,...faces}）
getSaveCopy()  →  纯数据对象（Cube 省略默认值；Mesh 手动 vertices/faces/seams）
     ↓ undo 时
extend() / fromSave() 重建
```

> **对同步**：同步工具读取 bbmodel 时按 `element.type` 找构造器、按 `properties` 表遍历字段；写回时构造对象、extend 数据、init()。uuid 是跨应用稳定锚点。

## 9. 同步语义要点

1. **双列表 + 引用树**：`Project.elements`/`Project.groups`（扁平、全量数据、uuid 唯一）+ `Outliner.root` 嵌套树（uuid 引用）。同步侧应维护"对象全量表 + 层级引用"，以 uuid 为锚点。
2. **字段语义映射**：Blockbench `origin` ≈ Blender 对象/骨骼位置（location/pivot）；`rotation`（度）≈ Blender Euler rotation；Group（bone_rig）≈ Blender 骨骼/空对象；ArmatureBone ≈ Blender 蒙皮骨骼；Cube 的 `from/to` ≈ AABB（Blender 需网格化或尺寸+位置表示）。
3. **层级变换**：`NodePreviewController.updateTransform`（outliner.js ~L294）把 `origin` 写进 `mesh.position`、`rotation`（度→rad）写进 `mesh.rotation`（order=`Format.euler_order`）、`scale` 写进 `mesh.scale`。bone_rig 下子节点挂父 Group 的 mesh；`use_absolute_position` 时子 position 减父 origin。**Blockbench 内部把"相对父的本地坐标"与"绝对位置"做了混合换算**——这是同步最容易错的地方（BlockBlend 用标准 parent 对应）。
4. **reparent 补偿**：`transferOrigin`/`resolve`/`moveOutlinerSelectionTo(adjust_position)` 三处都在做"改变父子关系/枢轴时用矩阵/四元数换算补偿本地坐标，保持世界姿态不变"。同步工具做 reparent 必须复刻这套烘焙逻辑。
5. **类型注册**：新元素类型通过 `OutlinerElement.registerType` 注册；`OutlinerElement.types[obj.type]` 决定反序列化构造器。同步工具应支持未知类型跳过而非报错。
