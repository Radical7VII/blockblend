# 02 — 坐标系统与变换算法

> 源码：`js/modeling/transform.js`、`js/modeling/transform/edit_transform.js`、`js/modeling/scale.ts`、`js/outliner/types/cube.js`、`js/util/three_custom.js`、`js/io/format.ts`（坐标相关）
> 对应同步关注点：from/to/origin/rotation 语义、枢轴、镜像、层级变换数学、格式相关坐标行为。

## 1. 坐标系统总览

Blockbench = **Three.js Y-up 右手系**。单位是"方块像素"（`block_size` 默认 16，1 方块 = 16 像素）。

| 轴 | 方向 | Minecraft 面 |
|---|---|---|
| +X | 东 | east |
| -X | 西 | west |
| +Y | 上 | up |
| -Y | 下 | down |
| +Z | 南 | south |
| -Z | 北 | north |

`Format.forward_direction` 默认 `-z`（模型面向 -Z）。**Blender 是 Z-up 右手系**，同步需做 Y↔Z 轴交换（Blockbench (x,y,z) → Blender 常用映射 (x, z, -y) 或等价组合，关键是保持朝向：north/-Z 映射到 Blender -Y）。

### 1.1 三种坐标空间

1. **模型/方块坐标（导出空间）**：`from/to/origin/rotation/position`，整数（通常 0..16 或 -8..8）。`Format.centered_grid=false`（Java block/item）时方块是 `[0,0,0]~[16,16,16]`（角点在原点）；`centered_grid=true`（Bedrock/generic）时围绕原点对称。
2. **场景/世界坐标（Three.js 空间）**：`Canvas.scene` 内 Y-up。`scene.position` 在非居中格式下 = `(-block_size/2, 0, -block_size/2)`（format.ts `select()`），把"角点原点"整体平移到中心；居中格式 = (0,0,0)。**这是 Blockbench 世界坐标与导出坐标之间唯一的常量偏移**。
3. **局部/枢轴坐标**：mesh 几何顶点是 `(from-origin) ~ (to-origin)`，即相对枢轴（origin）的坐标。

## 2. Cube 的几何与变换（js/outliner/types/cube.js）

### 2.1 setShape（js/util/three_custom.js:3）—— 24 顶点布局

`THREE.BufferGeometry.prototype.setShape(from, to)` 直接把 from/to 两角点写进 BoxGeometry 的 24 个顶点（每面 4 顶点，双三角索引共享）。面顺序与顶点槽位：

```
East(槽0) / West(槽12) / Up(槽24) / Down(槽36) / South(槽48) / North(槽60)
```

`Canvas.face_order = ['east','west','up','down','south','north']`（canvas.js:357）与此一致。

8 个逻辑角点标号（由 setShape 写入顺序推导）：
- 0=(to.x,to.y,to.z)、1=(to.x,to.y,from.z)、2=(to.x,from.y,to.z)、3=(to.x,from.y,from.z)
- 4=(from.x,to.y,from.z)、5=(from.x,to.y,to.z)、6=(from.x,from.y,from.z)、7=(from.x,from.y,to.z)

`CubeFace.getVertexIndices()`（cube.js:49）按方向返回 4 个逻辑角点（外环序）：north `[1,4,6,3]`、east `[0,1,3,2]`、south `[5,0,2,7]`、west `[4,5,7,6]`、up `[4,1,0,5]`、down `[7,2,3,6]`。

### 2.2 adjustFromAndToForInflateAndStretch（cube.js:1104）—— inflate/stretch 烘焙

```js
halfSize = size()/2
center = from + halfSize
from[i] = center[i] - (halfSize[i] + inflate) * stretch[i]
to[i]   = center[i] + (halfSize[i] + inflate) * stretch[i]
```

即 **inflate（膨胀）和 stretch（拉伸）都是绕立方体几何中心对称作用**。`stretch` 不写进导出数据（仅 `isStretched()` 时 `getSaveCopy` 才写），但影响实际渲染几何——同步工具需在读取时把 stretch/inflate 折算进有效尺寸（BlockBlend 的 `adjustFromAndToForInflateAndStretch` 同式）。

### 2.3 Cube 的 preview_controller（cube.js:1127 起）

- **setup**：`new THREE.Mesh(new THREE.BoxGeometry(1,1,1), ...)`，挂 highlight 顶点属性（Uint8Array(24)）、outline 线框。
- **updateTransform**（先走基类）：`mesh.position = origin`、`mesh.rotation = Euler(degToRad(rotation), order)`、`mesh.scale = 1`（Java `rotate_cubes && rescale` 时 scale 为另两轴 rescale 因子之积）。
- **updateGeometry**：`from/to` 先 `adjustFromAndToForInflateAndStretch`，再 `from[i] -= origin[i]; to[i] -= origin[i]`（**几何顶点改为相对枢轴**），退化面 `to[i] += 0.001`，`setShape(from, to)`。
- **getRescalingFactor(angle)**（cube.js:1121）：`1/cos(angle)`，Java 旋转 cube 的视觉补偿（不写进导出数据，同步应忽略 rescale）。

## 3. NodePreviewController.updateTransform（outliner.js:294）—— 变换模板

```js
if (movable)   mesh.position.set(origin[0], origin[1], origin[2])
if (rotatable) mesh.rotation = (degToRad(rotation[0..2]))  // Euler, order = Format.euler_order
if (scalable)  mesh.scale = (scale[0]||1e-7, ...)

// 挂父级：
if (Format.bone_rig && parent instanceof OutlinerNode && parent.getTypeBehavior('parent')) {
    parent.mesh.add(mesh)
    if (parent.getTypeBehavior('use_absolute_position')) {
        mesh.position -= parent.origin   // 绝对坐标定位
    }
} else if (mesh.parent !== Project.model_3d) {
    Project.model_3d.add(mesh)
}
mesh.updateMatrixWorld()
```

**关键**：blockbench 内部对 `use_absolute_position` 的元素（Cube 有该 behavior），mesh.position = 自身 origin − 父 origin（绝对定位）；非 absolute 元素则 position = 自身 origin（本地定位）。同步时 Blender 用"标准 parent"（location = 父局部差）能对应这套语义（BlockBlend 实测结论）。

### 3.1 cube 世界矩阵链

```
v_world = M_scene · M_model3d · (M_bone 层级) · M_mesh · v_local
M_mesh  = T(origin) · R(rotation, order=Format.euler_order) · S(scale)
```

- Three.js 矩阵组合顺序是 **T·R·S**（先缩放、再旋转、最后平移）。几何先绕枢轴（origin）旋转，再平移到 origin 世界位置。
- 验证函数 `Cube.getWorldCenter()`（cube.js:593）：`pos = from + size/2`（绝对中心）→ `(pos-origin) * scale` → `applyQuaternion(mesh.getWorldQuaternion())` → `+ fastWorldPosition(mesh)`。
- `Cube.getGlobalVertexPositions()`（cube.js:610）：8 顶点 = `(coords-origin)` → `applyMatrix4(mesh.matrixWorld)` → `- scene.position`（**回到导出空间**）。说明"世界 − scene.position = 导出坐标"。

### 3.2 旋转顺序

`Format.euler_order` 默认 `'ZYX'`（format.ts:704），`mesh.rotation.order = Format.euler_order`。**ZYX 意味着先绕 Z、再绕 Y、最后绕 X**（intrinsic）。Blender 的欧拉顺序与 Three.js 互为倒序（Blender 'XYZ' ≡ Three 'ZYX'）——BlockBlend 已实证并用了 `rotation_mode='XZY'` 对应。

## 4. 变换算法（js/modeling/transform.js）

### 4.1 变换空间（edit_transform.js `getEditTransformSpace`）

- `0` = 全局（World）：沿世界轴。
- `1` = 本地（Local）：沿选中元素自身轴。
- `2` = 法向/旋转限制（Local rotation，bone_rig 默认）。
- `3` = 法向（Normal，Mesh/Spline 面法向）。
- `OutlinerNode` 实例 = 相对于指定节点空间。

### 4.2 moveElementsInSpace（transform.js:315）—— 核心移动算法

对每个选中元素，按空间分派：

1. **全局（space==0）**：
   - 若有 groups：`group_m[axis]=difference`，用 `groups[0].mesh.parent.getWorldQuaternion().invert()` 把位移转到父空间，`group.forEachChild(g => g.origin += group_m)`。
   - 否则：先沿 parent 链找"有旋转的祖先"，若无旋转祖先 → `move_origin=true`；否则用 `el.mesh.getWorldQuaternion().invert()` 把位移转到本地。
   - 应用：`el.from/to += m`（Cube）、`el.position += m`（Mesh/Bone）、`move_origin` 时 `el.origin += m`。
2. **本地（space==2）**：`m[axis]=difference` → `applyQuaternion(el.mesh.quaternion)`（本地旋转后位移）。
3. **其它（OutlinerNode 空间）**：用该节点 quaternion 逆变换位移。

**子节点反向补偿**（transform.js 中 "Counter child positions"）：父移动后，对每个未选中的 child，`position_delta` 用父 quaternion 逆变换后从 child.position 减去——**保持子节点世界位置不动**（父移动只影响层级原点）。这是 Blockbench 移动 bone 时子元素不跟着"物理移动"的机制。

### 4.3 rotateOnAxis（transform.js:598）—— 核心旋转算法

- `getRotationObjects()`：bone_rig 时返回 `Group.multi_selected`；否则返回选中的 rotatable 元素（Cube 需 `Format.rotate_cubes`）。
- 绕点：`origin = things[0].origin`（首个未旋转的元素的 origin；bone_rig 用 `Group.first_selected.origin`）。
- 按空间分派：
  - **space==2（本地旋转，旋转限制）**：`obj.rotation[axis] = modify(旧值)`，`Math.trimDeg`；Cube 有 `rotation_limit` 时强制单轴（另两轴清 0）、角度夹到 ±45°，超限走 `obj.roll()`。
  - **space==0（全局）**：构造世界旋转矩阵 `rotWorldMatrix.makeRotationAxis(normal, degToRad(modify(0))).multiply(mesh.matrixWorld)`，用 `parent.matrixWorld` 的逆转回本地，`mesh.setRotationFromMatrix`，`obj.rotation = radToDeg(mesh.rotation)`。
  - **space 为 OutlinerNode**：类似但乘 `mesh.matrix`（本地）。

### 4.4 roll（cube.js:411）—— 旋转 Cube 并保持几何

`roll(axis, steps, origin)` 同时旋转 from/to（绕 origin 的旋转坐标变换 `rotateCoord`）、rotation 分量交换（`rotation[temp_i] = -rotation[i]; rotation[i] = temp_rot`）、UV 面旋转（`rotateUVFace`，每步 +90°）、box_uv 的 stretch 分量交换、per-face UV 的面间交换。**这是 Cube 旋转的完整实现**——同步时若只同步 rotation 而不动 from/to，几何会错位；BlockBlend 用 roll 同式处理。

### 4.5 flip（镜像，cube.js:565 / transform.js mirrorSelected）

- **旋转**：`rotation[(axis+1)%3] *= -1; rotation[(axis+2)%3] *= -1`。
- **几何**：`from[axis] = center - (to[axis]-center); to[axis] = center - (from[axis]-center)`（绕 center=8 或 0 镜像）。
- **origin**：`origin[axis] = center - (origin[axis]-center)`。
- **UV**：镜像交换西/东（axis 0）、上/下（axis 1）、南/北（axis 2）面；`mirrorUVX/Y` 处理 UV 矩形翻转（90/270° 旋转的面走对侧镜像）。
- **box_uv**：axis 0 时 `mirror_uv = !mirror_uv`。
- **名字**：`flipNameOnAxis`（right/left, top/bottom, back/front 互换）。

### 4.6 mirrorSelected（transform.js:203）

- 编辑模式：翻转选中元素（`obj.flip(axis, center, false)`；Mesh 用 `obj.flipSelection`）。bone_rig 时先翻 group（origin[axis]*=-1、rotation 另两轴 *=-1、flipNameOnAxis），再 `forEachChild` 递归。
- 动画模式：翻转选中关键帧（`kf.flip(axis)`）。

### 4.7 centerElements（transform.js:280）

把选中元素沿轴居中：`difference = (centered_grid?0:8) - getSelectionCenter()[axis]`，所有元素 origin/from/to 加 difference，group 的 origin 也加。

### 4.8 getSelectionCenter（transform.js:6）

选中元素世界中心的包围盒中心；`!Format.centered_grid` 时 +8 偏移（0..16 网格中心是 8）。

## 5. 缩放（js/modeling/scale.ts ModelScaler）

`scaleElements(elements, groups, size, origin, axis)`：把选中元素绕指定 origin 缩放。实现（scale.ts:41+）：
- 对每个元素：`el.from/to/origin` 绕 origin 做缩放（`(coord-origin)*factor+origin`）；
- 轴过滤（axis 只缩指定轴）；
- 结果取整到整数（`Math.round`）；
- bone_rig 时 group 及其子递归。

> 同步关注：ModelScaler 是「绕枢轴缩放 + 取整」；BlockBlend 从 Blender scale 推回时需用 `obj.dimensions`（含父缩放）同口径，避免父 empty 缩放重复套用。

## 6. 网格与像素网格吸附

### 6.1 canvasGridSize（misc.js:46）

```js
无修饰: 16 / clamp(settings.edit_size, 1, 512)
Ctrl+Shift: 16 / clamp(settings.ctrl_shift_size, 1, 4096)
Ctrl:      16 / clamp(settings.ctrl_size, 1, 4096)
Shift:     16 / clamp(settings.shift_size, 1, 4096)
```

**1 个画布网格单元 = 16/编辑精度 个 UV 单位（纹素）**。默认 edit_size=1 → 每格 16 texel（一个 Minecraft 方块 16px）；edit_size=16 → 每格 1 texel。

### 6.2 网格视觉（canvas.js buildGrid）

`GridHelper` 尺寸/细分基于 `block_size` 与 canvasGridSize；非居中网格整体平移 `block_size/2`。网格只影响视觉，不影响坐标。

### 6.3 像素网格（cube.js updatePixelGrid）

`Modes.paint`（painting_grid）或 `Modes.edit`（pixel_grid）且设置开启时，给 cube 各面叠加 `GridBox` 线框，细分 = 面的像素尺寸。是"1 纹理像素 = 1 格"的绘制参考，与 UV 像素坐标一一对应。

## 7. 格式相关的坐标行为（format.ts convertTo）

`ModelFormat.convertTo()` 在格式切换时做坐标迁移：
- `bone_rig` 切换：非 bone_rig → bone_rig 时把散落元素包进 root group；bone_rig 时 `group.createUniqueName()`。
- `centered_grid` 切换：`offset = new_centered ? -8 : 8`，所有 Cube 的 from/to/origin 的 [0,2] 轴 +offset，Group.origin[0/2] +offset。
- `rotate_cubes` 关闭：Cube.rotation 清零。
- `per_texture_uv_size` 切换：迁移 `texture.uv_width/height`。
- `rotation_limit` 开启：把超限 cube 旋转夹到 ±45°、单轴。

> **对同步**：同步工具读 bbmodel 时必须读 `meta.model_format` 对应的格式能力（centered_grid/rotate_cubes/box_uv/...），否则坐标语义（如是否要 ±8 偏移）会错。

## 8. 同步语义要点

1. **轴约定**：Blockbench Y-up，Blender Z-up。同步做 Y↔Z 交换 + 翻号（BlockBlend 实测用 `[-x, z, y]` 位置、`(-rad(rx), rad(rz), rad(ry))` 旋转、rotation_mode='XZY'）。
2. **枢轴/旋转**：Blockbench cube 的 `origin` 是旋转枢轴（= mesh.position），几何顶点存 `(from-origin)`。等价于 Blender"物体原点 = origin，网格顶点相对原点"。`rotation` 是**度**、欧拉顺序 `Format.euler_order`（默认 ZYX）。同步需显式用 ZYX（或转四元数避免顺序歧义）。
3. **Java `rotate_cubes + rescale` 只是渲染补偿**，不写进导出数据；同步用 rotation 本身，忽略 rescale。
4. **居中偏移**：`centered_grid=false`（Java）时导出 from/to 是"角点原点"坐标系（0..16），世界坐标里 `scene.position=(-block_size/2,0,-block_size/2)` 居中。导入 Blender 时建议直接以 from 为角点（或统一加 -8 偏移居中），全链路一致即可。`centered_grid=true` 无额外偏移。
5. **inflate/stretch 绕中心作用**：读取时用 `center ± (halfSize+inflate)*stretch` 得有效几何；写回时需反向。
6. **镜像**：`flip` 用 `center - (coord-center)` 绕轴镜像，同时翻 rotation 另两轴、交换 UV 面。负尺寸（size<0）在 Blockbench 表示镜像 cube，Blender 侧可用负 scale 或镜像修改器表达。
7. **reparent/枢轴转移**：`transferOrigin`/`resolve` 用四元数换算补偿本地坐标保持世界姿态——同步 reparent 必须复刻。
