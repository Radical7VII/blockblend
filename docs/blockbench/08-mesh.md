# 08 — 网格建模系统

> 源码：`js/outliner/types/mesh.js`、`js/modeling/mesh_editing.js`、`js/modeling/mesh/**`（add_mesh / merge_split / knife_tool / loop_cut / auto_fix）、`js/modeling/weight_paint.ts`、`js/outliner/types/armature_bone.ts`（权重）
> 对应同步关注点：Mesh/MeshFace 数据结构、顶点 key、编辑算法、骨骼权重存储与映射。

## 1. 模块职责总览

| 文件 | 职责 |
|---|---|
| `mesh.js` | `MeshFace`（网格面）与 `Mesh`（网格元素）核心类：几何/UV/法线/序列化/渲染几何生成 |
| `abstract/face.ts` | `Face` 抽象基类：texture/element/uv/direction 与贴图解析 |
| `mesh_editing.js` | 网格编辑动作：delete/选择/convert_to_mesh/extrude/solidify/inset/dissolve/invert_face/apply_mesh_rotation/uncorruptMesh |
| `mesh/add_mesh.ts` | 添加基本体：cuboid/beveled_cuboid/pyramid/plane/circle/cylinder/tube/cone/sphere/torus |
| `mesh/merge_split.ts` | 合并顶点/网格、分离网格、清理重叠面 |
| `mesh/knife_tool.js` | 切割工具（切点吸附→删面→按边重填面） |
| `mesh/loop_cut.ts` | 循环切（沿相邻面插入一圈中点） |
| `mesh/auto_fix.ts` | 编辑后自动修复：重叠顶点合并、凹四边面分割 |
| `weight_paint.ts` | 权重笔刷（屏幕空间刷骨骼顶点权重） |
| `mesh/set_vertex_weights.ts` | 显式设置选中顶点权重对话框 |
| `mesh/attach_armature.ts` | 自动顶点权重分配 |
| `mesh/util.ts` | `sameMeshEdge` 边相等判断 |
| `math_util.js` | `bbuid` 顶点/面随机 key 生成器 |

## 2. Mesh 类（mesh.js:423）

### 2.1 字段两层存储

**(a) Property 层**（走序列化）：`name`（默认 'mesh'）、`color`、`origin`（`position` getter = origin）、`rotation`（度）、`shading`（'flat'|'smooth'）、`export`、`visibility`、`locked`、`render_order`。

**(b) `_static.properties` 动态容器**（`Object.assign(this._static.properties, {vertices:{}, faces:{}, seams:{}})`，不进 Property 序列化）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `vertices` | `Record<string, [x,y,z]>` | 顶点字典，key = `bbuid(4)` 随机串 |
| `faces` | `Record<string, MeshFace>` | 面字典，key = `bbuid(8)` |
| `seams` | `Record<string,'join'\|'divide'>` | UV 接缝（键 = `edge.slice(0,2).sort().join('_')`） |

### 2.2 顶点数据结构

- **坐标语义**：`vertices[vkey]=[x,y,z]` 是**元素本地坐标**（相对 `origin`）。世界坐标需经 `element.mesh`（three.js Object3D，含 origin+rotation）的 `localToWorld`。
- **vertex key**：`addVertices` 用 `bbuid(4)`（4 位随机 `[a-zA-Z0-9]`）。**key 无语义，仅作字典键**。
- **索引网格 + 单一 UV**：`faces[].vertices` 引用 vkey，多面共享同一顶点；同一 vkey 在所有面 UV 相同（`face.uv[vkey]`）——**不支持同一几何顶点的多 UV（无 per-face UV seam）**，拆 UV 必须拆顶点。
- `vertice_list` getter = `Object.keys(vertices).map(key => vertices[key])`。

### 2.3 默认构造

无 data 时构造默认立方体（8 顶点 + 6 面 + 每面 4 角 UV `[0,0]/[0,16]/[16,0]/[16,16]`）——与 add_mesh 的 cuboid、convert_to_mesh 顶点排布一致。

## 3. MeshFace 结构（mesh.js:4）

| 字段 | 类型 | 说明 |
|---|---|---|
| `vertices` | string[] | 顶点 key 列表。2=边/线、3=三角、4=四边；>4 仅编辑中间态（渲染只处理 3/4） |
| `uv` | `{[vkey]: [u,v]}` | 每顶点 UV，键与 vertices 对应 |
| `texture` | UUID\|false\|null | 贴图引用 |
| `mesh` | Mesh | 所属网格 |

核心方法：
- `getNormal(normalize, alt_tri)`：前三点叉积（四边面 alt_tri 用 [0,2,3]），**法线方向由顶点顺序（右手定则）决定**。
- `getSortedVertices()`：四边面按平面侧测试重排成凸外环。
- `invert()`：交换 vertices[0]/[1] 翻转朝向。
- `getBoundingRect()` / `getOccupationMatrix()`：UV 包围矩形 / 占据矩阵。
- `getEdges()` / `getAdjacentFace()`：边枚举 / 找共享边且绕向相反的相邻面。
- `UVToLocal(uv)`（mesh.js:364）：重心坐标反投影（见 04 文档 §4）。
- `localToUV(vector)`：`THREE.Triangle.getUV` 正向投影。
- `getUVIsland()`：BFS 按相邻边 UV 连续性（epsilon 0.2）找 UV 岛。
- `isConcave()`：凹四边面检测。
- `getFaceKey()`：反查自身 key。
- `isSelected(fkey)`：查 `Project.mesh_selection[mesh.uuid].faces`。

## 4. 序列化

```jsonc
{
  "seams": {"<vkeyA>_<vkeyB>": "join"|"divide"},   // 仅非空
  "vertices": {"<vkey>": [x,y,z], ...},
  "faces": {
    "<fkey>": {
      "vertices": ["<vkey>", ...],    // getSortedVertices() 重排为凸序
      "uv": {"<vkey>": [u,v], ...},
      "texture": "<uuid>"|null
    }
  },
  "type": "mesh", "uuid": "..."
}
```

**关键**：`MeshFace.getSaveCopy` 会 `copy.vertices = getSortedVertices()`——**保存时面顶点顺序被规范化为凸序**，但 `uv` 仍是 per-vkey 字典（通过 vkey 关联，与排序独立）。读取/导出时应以 vkey 关联而非数组下标。

## 5. 编辑算法核心步骤

### 5.1 add_mesh（添加基本体）

统一流程：`new Mesh({name, vertices:{}, color})` → 按形状 `addVertices` → `addFaces(new MeshFace(mesh, {vertices:[...]}))` → single_texture 时默认贴图 → bone_rig 时继承父 origin → `init()` → `UVEditor.setAutoSize`。形状：cuboid/beveled_cuboid/pyramid/plane/circle/cone/cylinder/tube/torus/sphere（三角函数生成）。

### 5.2 mergeVertices（合并顶点，merge_split.ts:15）

1. 取选中顶点，`first_vertex = selected[0]`；in_center 时先算几何中心赋给 first，且对含 ≥2 匹配顶点的面求 UV 中心。
2. 对每个其余 vkey：面同时含 first+vkey → 删 vkey（面 <2 顶点删面）；否则 `splice(index,1,first)` 替换 + 迁移 UV。
3. `delete mesh.vertices[vkey]`。
4. 距离模式：欧氏距离 < 阈值归组，组内合并。
5. `cleanupOverlappingMeshFaces`（删 <2 顶点面、删顶点集合完全重合的重复面）。

### 5.3 merge_meshes（合并网格）

把多 Mesh 合并进第一个：顶点 `localToWorld → worldToLocal` 换算，面复制 + uv 按旧 key 索引重映射，最后 `mesh.remove()`。

### 5.4 split_mesh（分离网格）

`new Mesh(mesh)` 复制，选中面留原、其余删（`face.isSelected`），清理无引用顶点，副本 `name += '_selection'`，迁移 mesh_selection。

### 5.5 knife_tool（切割）

1. 点击建点 + 吸附（顶点/边投影/UV 格点/面中心）。
2. apply：删面 → 新切点 `addVertices` + `localToUV` 算 UV → 计划边 → 外围边序列 → 从外向 `tryMakeQuad/tryMakeTri` 重填面（校验凹角、对角线占用、角 <1°/>178°）→ 补内部边缺面 → 新面法线 `getAngleTo(旧)>90` 时 `invert()`。

### 5.6 loop_cut（循环切）

确定起始面/边 → `getCenterVertex`（中点，`edge_key = vertices.sort().join('.')` 缓存防重复建点）→ `splitFace`（四边面切两中点成两个四边面、三边面边到边/边到顶点、两边面成两线）→ 沿相邻面递归传播形成一圈。

### 5.7 其它动作（mesh_editing.js）

- `delete`：按选择模式删面/边/顶点。
- `convert_to_mesh`（Cube→Mesh）：见 §7。
- `apply_mesh_rotation`：把 rotation 烘进顶点后清零。
- `extrude/solidify/inset`：复制顶点/面沿方向偏移 + 侧面补面。
- `dissolve_edges`：删边合并相邻面。
- `uncorruptMesh`：删 NaN/非法顶点、删引用缺失顶点的面。

### 5.8 auto_fix（编辑后自动修复）

1. 重叠顶点检测/合并（`Math.epsilon(0.004)`，弹窗 merge/revert）。
2. 凹四边面检测/分割（`face.isConcave()` → 找可切对角线 → 拆两个三角，`getAngleTo>90` 时 invert）。

## 6. 骨骼权重（weight_paint）

### 6.1 存储（armature_bone.ts:86）

权重**不存 Mesh 上，而是存 `ArmatureBone.vertex_weights`**（`Record<string, number>`，0~1）。键 = `mesh.uuid.substring(0,6) + ':' + vkey`（区分不同 mesh 的同名 vkey）。`getVertexWeight` 兼容旧裸 vkey 回退。

### 6.2 weight_brush 笔刷（weight_paint.ts）

- 需已选骨骼 `ArmatureBone.selected[0]`，目标元素必须是 Armature 下 Mesh。
- 屏幕空间顶点位置（x-ray 关闭时 Raycaster 深度剔除遮挡）。
- `falloff = (1-distance/radius)*(1+base_radius)`，`influence = hermiteBlend(clamp(falloff))`（平滑衰减）。
- Shift 减半；Ctrl（subtract）`value *= (1-influence)`；否则 `value += (limit-value)*influence`。
- `blend_mode=='set'` 且非 subtract 时同步降低其它骨骼权重。
- `value < 0.04` → 删权重。

### 6.3 权重可视化（mesh.js updateGeometry）

单骨骼热力图分段映射（<0.25 蓝、<0.5 蓝→青、<0.75 青→绿→黄、≥0.75 黄→红）；`weighted_bone_colors` 模式按 `bone_weight/weight_sum` 加权混合。

### 6.4 导出消费

`gltf.js:355` 取前 4 个权重最大的骨骼并归一化（skinIndex/skinWeight）；`fbx.ts:639` 类似。

## 7. Cube → Mesh 转换（convert_to_mesh，mesh_editing.js:539）

1. `adjustFromAndToForInflateAndStretch` 把 inflate/stretch 折算进 from/to。
2. 8 顶点 = from/to 的 8 角，坐标 `- cube.origin`（转本地）。
3. 每面：cube_face.uv 矩形 4 角展开为 4 个 [u,v] 点，按 rotation 旋转 uv_points，映射到该面 4 个 vkey。
4. `cube_face.texture === null` 的面跳过；删无引用顶点。
5. 保留 name/color/origin，rotation 转度写入 mesh.rotation。

## 8. 法线计算

1. **面法线**：`MeshFace.getNormal` 用排序后顶点前 3 点叉积（右手定则）。
2. **着色模式**：`flat` → 每面一个法线；`smooth` → `calculateNormals()` 逐顶点平均共享面法线。
3. **三角剖分**：三角面直接；四边面 `(0,1,2)+(0,2,3)`。几何非索引、按面展开写入 BufferGeometry。
4. **朝向修正**：extrude/inset/knife/loop cut/auto_fix/dissolve 都通过 `getAngleTo(旧)>90 → invert()` 保持同向。

## 9. 同步语义要点

1. **坐标系**：Blockbench Y-up，本地坐标（相对 origin），像素单位；Blender 需 Y↔Z 交换 + 缩放。
2. **索引网格 + 单一 UV**：一个几何顶点在所有相邻面 UV 相同。Blender 有 UV seam 时导出必须**拆顶点**；反向从 BB 导出天然无 seam。
3. **UV 轴翻转**：BB UV 原点左上 v 向下；three.js/Blender 原点左下 v 向上。`updateUV` 写 `1-v`，OBJ 导入也 `(1-vt[1])`。同步需翻转 V 并注意纹理高度分母。
4. **顶点/面 key 是随机串**：vkey=bbuid(4)、fkey=bbuid(8)。同步不能依赖 key 数值含义，必须按坐标/拓扑重映射（BlockBlend 用稳定 id + 几何指纹）。
5. **保存时面顶点重排**：`getSaveCopy` 调 `getSortedVertices()`，bbmodel 里 faces[].vertices 是凸序；读取以 vkey 关联而非下标。
6. **权重键带 mesh.uuid 前缀**：`mesh.uuid[:6] + ':' + vkey`；导出取前 4 骨骼归一化。
7. **seams**（'join'|'divide'）只影响 UV 展开/缝合，不改几何拓扑。
8. **旋转语义**：`Mesh.rotation` 角度制欧拉；`apply_mesh_rotation` 可烘进顶点。同步注意度/弧度与欧拉顺序。
9. **面顶点数**：支持 2/3/4（及 >4 中间态），渲染只处理 3/4。Blender n-gon 导入需先三角化/四边化。
