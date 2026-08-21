# 06 — 文件格式与 IO

> 源码：`js/io/**`（project.ts / format.ts / codec.js / io.js / model_loader.ts）、`js/formats/bbmodel.js`、`js/formats/generic.ts`、`js/util/json.ts`、`js/file_system.ts`
> 对应同步关注点：bbmodel JSON schema（字段级）、保存/加载双向流程、Codec/Format/Project 机制、版本迁移。

## 1. 四层架构

```
┌─ UI 层：BARS Actions (open_model/save_project/export_over/…) + 拖拽 handlers
├─ Filesystem (file_system.ts) + io.js (loadModelFile/…)
│    importFile/readFile/exportFile/writeFile/drag
├─ Codec 体系 (js/io/codec.js)  —— Codecs 全局注册表
│    每格式一个 Codec：load/parse/compile/export/write
│    其中 Codecs.project = bbmodel (js/formats/bbmodel.js)
├─ ModelFormat (js/io/format.ts)  Formats 注册表
│    格式能力特征（box_uv/bone_rig/euler_order/…）
└─ 数据模型层：ModelProject + Outliner 元素 + Texture/Animation
     序列化原语：Property.copy/merge，compileJSON/autoParseJSON
```

关键全局对象：`Project`（当前项目）、`Format`（当前格式）、`Formats`、`Codecs`、`Outliner.root`、`OutlinerNode.uuids`、`ProjectData[project.uuid] = {model_3d, nodes_3d}`。

## 2. ModelProject 类（js/io/project.ts）

### 2.1 运行期数据字段（构造 project.ts:105-200）

| 字段 | 类型/默认 | 说明 |
|---|---|---|
| `uuid` | guid() | 项目唯一 id |
| `selected/locked/thumbnail` | | tab 状态 |
| `save_path/export_path` | '' | 保存/导出路径 |
| `format` | Formats.free | 项目格式 |
| `mode` | 'edit' | edit/paint/animate/display/pose |
| `view_mode` | 'textured' | 视图着色 |
| `elements` | OutlinerElement[] | 所有元素（含被 group 嵌套的） |
| `groups` | Group[] | 所有 group |
| `selected_elements/selected_groups` | | 选中 |
| `mesh_selection/spline_selection` | {} | {element_uuid:{vertices[],edges[],faces[]}} |
| `textures/selected_texture` | | 贴图 |
| `texture_groups/collections` | | PBR 组/集合 |
| `outliner` | OutlinerNode[] | outliner 树根数组 |
| `animations/animation_controllers/timeline_animators` | | 动画 |
| `display_settings` | {} | display 槽位 |
| `box_uv` | 格式默认 | 项目 box_uv 开关 |
| `texture_width/height` | 16 | 项目贴图 UV 尺寸 |
| `model_identifier` | (property) | 几何体/模型 id（`geometry_name` 别名） |
| `name/saved` | | 项目名/未保存标记 |
| `unhandled_root_fields` | {} | 未知根字段暂存 |
| `_static` | freeze({properties:{undo}}) | UndoSystem（不进序列化） |

`ModelProject.all` 保存所有 tab；`ProjectData[uuid]` 保存 THREE 场景对象（`model_3d`、`nodes_3d`）——**不进 bbmodel**。

### 2.2 生命周期

- `select()`（project.ts:380）：切 tab——unselect 旧项目 → `loadEditorState` → 派发 `select_project`。
- `loadEditorState()`（project.ts:309）：重建 `OutlinerNode.uuids`、`Outliner.root`、把元素/贴图/动画塞进各面板 Vue、恢复 preview 相机、恢复 mode/tool/mirror。
- `saveEditorState()`（project.ts:301）：存 UV 视口 + 每 preview 相机到 `this.previews`。
- `unselect(closing)`：存缩略图、saveEditorState、清空 uuids/Format/Project。
- `close()`：未保存警告 → `close_project` 事件 → 释放 THREE geometry → `delete ProjectData[uuid]`。

## 3. ModelFormat 与 Codec

### 3.1 ModelFormat（js/io/format.ts）

`FormatFeatures` 接口（format.ts:62）列出全部格式能力开关（见 02 文档 §7 与 format.ts:570-650 的 Property 清单）。`ModelFormat` 构造器注册到 `Formats[id]`。

`select()`（format.ts:370）：切换 `Blockbench.Format`，重建网格（`centered_grid` 时 `scene.position=(0,0,0)`，否则偏移 `-block_size/2`），派发 `select_format`。
`convertTo()`（format.ts:430）：格式转换（见 02 文档 §7）。

### 3.2 Codec（js/io/codec.js）

`Codec` 构造器注册 `Codecs[id]`；`Merge.function` 绑定 `load/compile/parse/merge/write/overwrite/export/exportCollection/writeCollection/fileName/afterSave/afterDownload`；`Merge.string` 绑定 `extension`；`Merge.boolean` 绑定 `remember/multiple_per_file/support_partial_export/support_offset`。

关键方法：
- `load(model, file, args)`（codec.js:55）：**通用导入入口**——未指定 import_to_current_project 时先 `setupProject(this.format)`；记住 path/name → `this.parse(model, file.path, args)`。
- `compile(options)`（codec.js:75）：默认派发 compile 事件返回空串；各格式覆写。
- `export(options)`（codec.js:90）：弹导出选项 → `Blockbench.export({content: this.compile(options), custom_writer: this.write})`。
- `write(content, path)`（codec.js:130）：存在 overwrite 回调走 overwrite，否则 `Blockbench.writeFile`。
- `afterSave(path)`（codec.js:140）：id=='project' 时设 `Project.save_path`，否则设 `export_path/export_codec`。
- `Codec.getAllExtensions()`（codec.js:190）：收集所有 codec 扩展名。

### 3.3 格式匹配（io.js:90 loadModelFile）

`loadIfCompatible(codec, type, content)` 检查 `codec.load_filter.type`（'image'|'text'|'json'）与 extensions 与 Condition。匹配顺序：**image → text → json**。bbmodel 的 load_filter：`{type:'json', extensions:['bbmodel']}`。

## 4. bbmodel 保存流程

### 4.1 顶层 compile（bbmodel.js:165 `Codecs.project.compile(options)`）

`compile` 打 `Blockbench.addFlag('compiling_bbmodel')`（**Face.getSaveCopy 据此把 texture 存为索引而非 uuid**），然后：

1. `meta = {format_version:'5.0', backup?, model_format:Format.id, box_uv:Project.box_uv}`。
2. 遍历 `ModelProject.properties`，`copy(Project, model)`（跳过 export:false）。
3. `model.overrides`、`model.resolution = {width, height}`。
4. 可选 `flag`、`editor_state`（save_path/export_path/mode/tool/selected_elements/...）。
5. `model.elements = Outliner.elements.map(el => el.getSaveCopy(meta))`（**扁平数组**）。
6. `model.groups = Group.all.map(g => g.getSaveCopy(false))`（扁平）。
7. `model.outliner = Outliner.toJSON()`（树，uuid 引用）。
8. `model.textures`（`getSaveCopy` + `handleAssetPath` + 可选 `source=dataURL`）。
9. `texture_groups/collections/animations/animation_controllers/display/reference_images/export_options/history`。
10. 派发 `save_project` / `compile` 事件。
11. 序列化：`options.raw` → 对象；`options.compressed` → `'<lz>'+LZUTF8.compress(compileJSON(model,{small:true}))`；否则 `compileJSON(model, {small})`。

### 4.2 元素 getSaveCopy 链路

- **OutlinerElement 基类**：循环 `constructor.properties[key].copy(this, save)` → `save.export = export?undefined:false` → `save.uuid/save.type`。
- **Cube**：properties + `from/to/autouv/color` + 条件省略（visibility/export/shade false 才写、mirror_uv true 才写、inflate 非 0、stretch 非 [1,1,1]、rotation 非 0、uv_offset 非 0、origin 恒写）+ `faces` + type/uuid。
- **Mesh**：properties + `vertices`（object）+ `faces`（每面 vertices/uv/texture）+ `seams` + type/uuid。
- **Group**：`getChildlessCopy(true)` + properties（origin/rotation/scope/color...）+ 手动字段（shade/mirror_uv/reset/locked/visibility/export/autouv/isOpen）。
- **Face**：`{uv, texture}` + 非默认的 rotation/tint/cullface/material_name/enabled；texture 编译态存索引。

### 4.3 Outliner.toJSON（树序列化）

```js
iterate(array, save_array):
  if (element.children instanceof Array)   // 是 group
      save_array.push({uuid, isOpen, children:[递归]})
  else
      save_array.push(element.uuid)        // 元素 → 只存 uuid 字符串
```

→ **混合结构**：group 用对象（含嵌套 children），元素用裸 uuid 字符串引用。

### 4.4 compileJSON（js/util/json.ts:37）

手写序列化器：number 保留 5 位小数（`Math.round(o*100000)/100000`，NaN→null）；`undefined`/空值跳过；数组超 140 字符或多层对象自动换行；`small:true` 单行压缩。

## 5. bbmodel 加载/还原流程

### 5.1 autoParseJSON（json.ts:147）

`<lz>` 前缀 → `LZUTF8.decompress`；去 BOM；`JSON.parse`；失败则 `stripJsonComments` 再 parse；再失败弹 merge-conflict/语法错误提示。

### 5.2 parse（bbmodel.js:360）还原顺序（**顺序很重要**）

1. `processHeader`：缺 meta 报错；format_version 缺失回退 `meta.format`；版本 > 5.0 弹警告。
2. `processCompatibility`（旧版迁移，见 §7）。
3. 派发 `load_project`/`parse`；`meta.model_format` 格式 `select()`。
4. `meta.box_uv` → Project.box_uv；遍历 ModelProject.properties `merge(Project, model)`。
5. `model.resolution` → Project.texture_width/height。
6. **textures**（先于 elements，保证索引可解）：`new Texture(tex, tex.uuid).add(false)`；按 relative_path → path → source(data:) 优先级加载。
7. `skin_model` → rebuild。
8. **elements**：`OutlinerElement.fromSave(template, true)`（按 type 查构造器）；随后**修复面贴图**：`template.faces[face].texture`（整数索引）→ `Texture.all[index].uuid`。
9. **groups**：`new Group(template, template.uuid).init()`。
10. **outliner**：`Outliner.loadJSON(model.outliner)`（uuid 反查 + 重挂层级）。
11. collections、animations（`extend(ani).add()`）、animation_controllers、variable_placeholders、display、reference_images、export_options、history。
12. `Canvas.updateAllBones/Positions/Faces`、`Validator.validate()`、派发 `parsed`。
13. `editor_state` → 恢复 → `Project.loadEditorState()`。

## 6. bbmodel JSON Schema（format_version 5.0，字段级）

```jsonc
{
  // 可选 LZUTF8 压缩整体：'<lz>' + 压缩串
  meta: {
    format_version: '5.0',            // 必
    model_format: 'java_block'|'free'|'bedrock'|...,   // 必（缺失由 bone_rig 推断）
    box_uv: boolean,
    backup?: true
  },
  // —— ModelProject.properties.copy 注入（受 condition 约束）——
  name?, parent?, model_identifier?, modded_entity_entity_class?, modded_entity_version?,
  java_block_version?, credit?, modded_entity_flip_y?, ambientocclusion?, front_gui_light?,
  visible_box?, variable_placeholders?, variable_placeholder_buttons?, multi_file_ruleset?,
  shadow_size?, skin_model?, skin_pose?, bedrock_animation_mode?, timeline_setups?,
  unhandled_root_fields?, overrides?,
  resolution: {width: number, height: number},     // UV 像素尺寸
  flag?, editor_state?,
  elements: [Element...],                            // 扁平数组
  groups: [Group...],                                // 扁平数组
  outliner: [(uuid | OutlinerTreeNode)...],          // 树
  textures: [Texture...],
  texture_groups?, collections?, animations?, animation_controllers?,
  animation_variable_placeholders?, display?, reference_images?,
  export_options?, history?, history_index?,
  detached_uuid?, detached_window_id?
}
```

**Element（cube, type:'cube'）**：
```jsonc
{
  name, box_uv, render_order, rescale?, locked, shade?, light_emission?, export?, scope,
  from: [x,y,z], to: [x,y,z], autouv, color,
  visibility?: false, mirror_uv?: true, inflate?: n, stretch?: [s,s,s],
  rotation?: [rx,ry,rz],       // 度，仅非零
  origin: [ox,oy,oz],          // 枢轴，恒写
  uv_offset?: [u,v],
  faces: {
    north|east|south|west|up|down: {
      uv: [u1,v1,u2,v2], texture: number|null,   // texture 为 textures 数组索引
      rotation?, tint?, cullface?, material_name?, enabled?
    }
  },
  type: 'cube', uuid
}
```

**Element（mesh, type:'mesh'）**：
```jsonc
{
  name, color, origin, rotation, shading: 'flat'|'smooth', export?, visibility?,
  locked, render_order, scope,
  vertices: {key: [x,y,z], ...},
  faces: {key: {vertices: [key...], uv: {vertexKey:[u,v]}, texture: index|null}, ...},
  seams?: {...}, type: 'mesh', uuid
}
```

**Group**：`{name, uuid, origin, rotation, color, scope, reset, shade, mirror_uv, locked, visibility, export, autouv, isOpen, bedrock_binding?, texture?, skin_original_origin?, cem_*?}` + 实现噪声（`_static/children/selected/primary_selected`）。

**Texture**：见 05 文档 §8。

**Animation**：见 03 文档 §9。

> **注意**：save 路径 face.texture 是**整数索引**；非 bbmodel 编译上下文（undo 拷贝、其它格式）写 **uuid 字符串**。

## 7. 版本处理与旧版迁移

- `FORMATV = '5.0'` 当前支持版本。
- `processHeader`：format_version 缺省回退 `meta.format`；更高版本弹"需要更新 Blockbench"。
- `processCompatibility` 集中所有旧版迁移：
  - 无 `model_format` → 按 `bone_rig` 推断 bedrock_old/java_block；
  - `cubes` → `elements`；`geometry_name` → `model_identifier`；
  - 版本 <4.5 且 box_uv：`shade===false` → `mirror_uv=true`；
  - 版本 <3.2：outliner 所有 `rotation[2] *= -1`（**Z 轴翻转修正**）；
  - 版本 <4.10：texture.relative_path 用 '/' 重 join；
  - 版本 <5.0：动画 position/rotation 的 data_point.x/y 做 `invertMolang`，bezier 控制值 x/y 取反。
- `export_legacy_project` Action 强制 `format_version='4.10'`，把扁平 groups 折叠回嵌套 outliner，对动画 x/y 反向 invertMolang。

## 8. 同步语义要点

1. **坐标系**：Blockbench Y-up；`forward_direction` 默认 -z；`centered_grid` 决定 origin 默认 [0,0,0] vs [8,8,8]，且场景有 ±block_size/2 偏移。
2. **Cube 几何**：`from/to` 为未旋转局部空间两角点（整数像素格）；`origin` 是旋转枢轴；`rotation` 为欧拉角（度），顺序 `Format.euler_order`（默认 ZYX）。渲染尺寸受 `inflate`（绕中心膨胀）与 `stretch`（绕中心缩放）影响。
3. **6 面方向**：`north/east/south/west/up/down`；`getVertexIndices` 给面→8 顶点索引；`UVToLocal` 给 UV→局部 3D 映射。
4. **UV**：面 `uv=[u1,v1,u2,v2]` 左上原点、单位纹理像素；`uv_offset` 整体偏移；UV 旋转 90° 步；UV 尺寸用 `per_texture_uv_size` 或项目 resolution。
5. **Mesh**：顶点用字符串 key（`vertices[key]=[x,y,z]`），面引用 key，每顶点 UV（`faces[key].uv={vertexKey:[u,v]}`）。Blender 导入需为每 key 建唯一顶点或按 (位置+UV) 拆分。
6. **骨骼/层级**：Group 即骨骼（bone_rig）；`origin/rotation` 是骨骼变换；动画 animators 以 **uuid 为 key** 绑定 group/element，channel 为 rotation/position/scale，值为 **Molang 表达式字符串**。
7. **贴图引用**：bbmodel 内 face.texture 是 textures 数组索引；外部格式按材质名/贴图名。合并导入时做 uuid 重映射与 UV 尺寸换算。
8. **元素类型分发**：`OutlinerElement.types[id]`（cube/mesh/locator/...）决定反序列化构造器；未知类型应跳过。
