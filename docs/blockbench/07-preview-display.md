# 07 — 3D 预览与显示系统

> 源码：`js/preview/**`（preview.js / canvas.js / preview_scenes.js / OrbitControls.js）、`js/display_mode/**`（display_mode.js / display_references.ts）、`js/outliner/outliner.js`（NodePreviewController）、`js/util/three_custom.js`
> 对应同步关注点：渲染管线、场景树、相机、NodePreviewController 变换模板、DisplayMode 槽位。

## 1. 全局场景与场景树

所有视口共享**一个** THREE.Scene：`window.scene = Canvas.scene = new THREE.Scene()`（preview.js `initCanvas()`）。

```
Canvas.scene (THREE.Scene)
├── Sun (AmbientLight)
├── lights (Object3D: top/bottom/north/south/east/west 6 个 DirectionalLight)
├── Canvas.ground_plane (PlaneGeometry 4096×4096)
├── three_grid (网格 + 北标记 + side_grids + 大箱体标记)
├── Canvas.outlines (选中轮廓 ghost 层)
├── Transformer / SplineGizmos (变换 gizmo)
├── Project.model_3d (THREE.Object3D，所有元素 mesh 根)
│   ├── Cube.mesh / Mesh.mesh / Group.bone(scene_object) ...   // 每个元素一个 Object3D
│   └── bone_rig 时层级 = 组骨骼嵌套
├── display_area (仅展示模式)
│   └── display_base (用户可编辑 TRS)
│       └── Project.model_3d
└── PreviewScene/PreviewModel (背景 cubemap、影棚)
```

`Project.nodes_3d[uuid]` = 元素 uuid → THREE mesh；`element.mesh` getter = `Project.nodes_3d[this.uuid]`。

## 2. Preview 类（js/preview/preview.js）

一个 `Preview` = 一个独立视口：DOM canvas + WebGLRenderer + 一对相机（camPers/camOrtho）+ OrbitControls + raycaster + 选择矩形 + OrbitGizmo。**不拥有场景**，所有 Preview 渲染同一 `Canvas.scene`，只是相机/投影不同。

### 2.1 渲染循环（animate）

```js
requestAnimationFrame(animate)
if (!background_rendering && !hasFocus && !#preview:hover) return  // 后台省电
if (now < last + 1000/fps_limit - 1) return                        // fps 限制
TickUpdates.Run()                                                  // 脏更新批量执行
if (Animator.open) { Timeline.loop() 或 AnimationController.updatePreview() }
Preview.all.forEach(prev => prev.render())                         // 每个视口各渲一遍
```

`Preview.render()` = `controls.update(); renderer.render(Canvas.scene, camera)`。

**关键：元素 mesh 更新不是每帧全量重建，而是"脏标记 + 批量"**——`TickUpdates.Run()` 消费 selection/outliner/... 标志，各元素只在属性变更时调对应 `preview_controller.update*`。

### 2.2 相机

- `camPers`（透视）+ `camOrtho`（正交），`get camera()` 按 `isOrtho` 返回。
- `setProjectionMode(ortho, toggle)`：透视/正交切换用 `factor = 0.64 * dpr * camPers.getFocalLength()` 做**焦距等价换算**（切换后视野大小连续）。
- `setLockedAngle`：正交锁轴视图（top/bottom/north/...）禁用旋转，用 `camOrtho.layers` 只显示该轴向网格。
- `DefaultCameraPresets`：initial 透视 + 六正交方向 + isometric 预设。`loadAnglePreset` 按 preset 设 position/target/projection/fov/locked_angle。
- `calculateControlScale(position)`：正交 `0.35/zoom`，透视 `distance*(fov/height)/4`——gizmo/轮廓线深度偏移。

### 2.3 拾取（raycast）

NDC 归一化 → `raycaster.setFromCamera` → 候选 = `Outliner.elements` 各 mesh（跳过隐藏/锁定）+ 选中元素 vertex_points/outline + Locator sprite + 运动轨迹。命中后 `geometry.faces[floor(faceIndex/2)]` 反查面。

## 3. Canvas 与显示模式（js/preview/canvas.js）

### 3.1 材质集合

`wireframeMaterial`、`monochromaticSolidMaterial`（solid 着色，自写 shader）、`emptyMaterials[i]/coloredSolidMaterials[i]`（按 marker color）、`uvHelperMaterial`（棋盘）、`normalHelperMaterial`、`outlineMaterial`、`meshVertexMaterial`。

**`face_order = ['east','west','up','down','south','north']`**（canvas.js:357）——与 BoxGeometry 顶点组顺序一致，全局约定。

### 3.2 updateView 分发（canvas.js:505）

按 `options.element_aspects` 的 transform/geometry/faces/uv/painting_grid/visibility 标志，对每个元素调对应 `preview_controller.update*`。`updateAll()`=全量；`updateAllPositions()`=transform+geometry；`updateAllFaces()`=faces(+uv)；`updateViewMode()` 切换显示模式统一 `updateAllFaces()+updateShading()+updateSelection()`。

### 3.3 显示模式

`Project.view_mode`：`textured`（默认）/`solid`/`colored_solid`/`wireframe`/`normal`/`uv`/`vertex_weight`/`material`。

## 4. NodePreviewController（outliner.js:242）—— 元素 → 3D 表示

每个元素类型的静态 `preview_controller`（`type.preview_controller = this`），方法在 setup 时被数据覆盖。

### 4.1 基类 updateTransform（核心变换模板）

```js
if (movable)   mesh.position.set(origin[0], origin[1], origin[2])
if (rotatable) mesh.rotation = (degToRad(rotation[0..2]))
if (scalable)  mesh.scale = (scale[0]||1e-7, ...)
// 挂父级：bone_rig 挂 element.parent.mesh；否则 Project.model_3d
mesh.updateMatrixWorld()
```

### 4.2 Cube 的 mesh 生成（cube.js:1127）

- **setup**：`BoxGeometry(1,1,1)` + highlight 顶点属性 + outline 线框。
- **updateGeometry**：`adjustFromAndToForInflateAndStretch` → `from/to -= origin` → `setShape(from,to)`。
- **updateFaces**：按 face_order 遍历，texture!==null 的面加入索引（相邻同 texture 合并 geometry group）；按显示模式选材质。
- **updateUV**：box_uv 先重建十字布局 → 逐面 `uv` 写顶点缓冲（`u/uv_width`、`1-v/uv_height`、stretch、rotation 角点循环）。
- **updatePixelGrid**：paint/edit 模式叠加 GridBox 像素网格线框。

### 4.3 其它元素控制器

- **Group**：`THREE.Object3D`（isGroup），骨骼层级节点。
- **Mesh**：自定义 BufferGeometry（顶点/面/顶点色），updateGeometry 重建顶点与法线，updateFaces 按选择/面模式上色。
- **ArmatureBone**：`THREE.Bone`，处理父子骨骼矩阵与 inverse_bind_matrix。
- Locator/Billboard/BoundingBox/SplineMesh/TextureMesh/NullObject 各自覆盖 update*。

## 5. 坐标系统与 cube 局部→世界数学

### 5.1 三种空间（见 02 文档 §1.1）

### 5.2 cube 世界矩阵链

```
v_world = M_scene · M_model3d · (M_bone 层级) · M_mesh · v_local
M_mesh  = T(origin) · R(rotation, order=Format.euler_order) · S(scale)
```

Three.js 矩阵组合 **T·R·S**。验证函数：`getWorldCenter()`（cube.js:593）、`getGlobalVertexPositions()`（cube.js:610，`- scene.position` 回导出空间）。

### 5.3 旋转顺序与 rescale

`Format.euler_order` 默认 `'ZYX'`；Java `rotate_cubes + rescale` 只渲染补偿（`getRescalingFactor = 1/cos`），**不写进导出数据**。

## 6. OrbitControls（js/preview/OrbitControls.js）

改造版 three.js OrbitControls，核心 `update()`：

```js
offset = camera.position - target
quat = setFromUnitVectors(camera.up, (0,1,0))   // up 对齐到 Y-up
offset.applyQuaternion(quat)
spherical.setFromVector3(offset)                 // (radius, phi, theta)
spherical.theta/phi += delta（夹限）
spherical.radius *= scale（夹限）
target += panOffset
offset.setFromSpherical(spherical) → applyQuaternion(quatInverse)
position = target + offset; lookAt(target)
```

pan：透视按 `targetDistance*tan(fov/2)` 换算像素→世界距离，正交按 `(right-left)/zoom/clientWidth`；dolly：透视改 radius，正交改 zoom。

## 7. DisplayMode 显示模式（js/display_mode/display_mode.js）

### 7.1 DisplaySlot（数据类）

字段：`rotation[3]`（度）、`translation[3]`、`scale[3]`、`rotation_pivot[3]`、`scale_pivot[3]`（方块单位，updateDisplayBase ×16）、`mirror[3]`、`fit_to_frame`。`export()` 差量导出（mirror 折进 scale 取负）；`extend()` 里 scale 绝对值、scale<0 转 mirror。

### 7.2 场景两级节点

```
display_area   ← 参考模型摆放
└── display_base ← 用户模型可编辑 TRS（由 DisplaySlot 驱动）
    └── Project.model_3d
```

`enterDisplaySettings()`：`display_base.add(model_3d)`、`model_3d.position.y=-8`（脚底对齐）、`scene.position=(0,0,0)`。

### 7.3 updateDisplayBase(slot)（把 slot → display_base TRS）

```js
display_base.rotation = deg2rad(slot.rotation)      // lefthand 槽 y/z 取负
display_base.position = slot.translation            // lefthand x 取负
display_base.scale    = slot.scale * (mirror?-1:1)
// rotation_pivot（×16）：绕非原点枢轴旋转 → 平移补偿
rot_piv = slot.rotation_pivot*16; rot_piv.applyEuler(rotation); position -= rot_piv
// scale_pivot（×16）：绕枢轴缩放 → 平移补偿
scale_piv = slot.scale_pivot*16; scale_piv.applyEuler(rotation); position += scale_piv
```

**rotation_pivot 是"先绕该点旋转，再补偿平移"；scale_pivot 是"先在该点缩放，再补偿平移"**；均在 display_base 局部（已旋转）坐标系中应用。

### 7.4 槽位预设

`display_presets` 内置 item/block/handheld/rod/armor_stand 五类，每类含 ground/head/thirdperson_righthand/firstperson_righthand/gui/fixed 等 area 的 rotation/translation/scale。`loadDisp/loadThirdRight/loadGUI` 等槽位加载器设置相机/参考模型。

### 7.5 展示模式变换编辑

`TransformerModule('display')`：`Transformer.attach(display_base)`；translate 模式 `rotation_ref=display_area`，scale/rotate 模式 `rotation_ref=display_base`；`onMove` 直接改 DisplaySlot[channel]，rotate 用 `display_base.getWorldQuaternion().invert()` 转局部。

## 8. preview_scenes（js/preview/preview_scenes.js）

- `PreviewScene`：背景 cubemap/雾/光照/FOV/预览模型。`select()` 拉 web_config JSON（`https://cdn.jsdelivr.net/gh/JannisX11/blockbench-scenes`）设 `scene.background/fog`、`Canvas.global_light_color/side`。
- `PreviewModel`：用 cube 描述构建静态展示模型（studio 影棚、minecraft_player）。`buildModel` 手写 BoxGeometry+UV。`generateModelFromProject()` 把当前项目 Cube.all 转成 `{position:from, size:to-from, rotation, origin, faces}`——**证明 preview_scenes 的 cube 描述与项目 Cube 字段语义完全一致**。

## 9. 同步语义要点

1. **轴约定**：Blockbench = Three.js Y-up 右手系；+X 东、+Y 上、+Z 南、-Z 北。Blender Z-up，同步需 Y↔Z 轴交换（BlockBlend 用 `[-x,z,y]` + 旋转 `(-rad(rx),rad(rz),rad(ry))`）。
2. **枢轴/旋转**：cube `origin` = 旋转枢轴（= mesh.position），几何顶点存 `(from-origin)`；`rotation` 度、欧拉顺序默认 ZYX。
3. **Java `rotate_cubes + rescale` 是渲染补偿**，不写导出数据，同步忽略。
4. **居中偏移**：`centered_grid=false` 时导出 from/to 是"角点原点"（0..16），世界坐标 `scene.position=(-8,0,-8)` 居中；`centered_grid=true` 无偏移。导入 Blender 建议以 from 为角点（或统一 +8 偏移居中）。
5. **display 槽位双枢轴**：`rotation_pivot/scale_pivot` 是展示层枢轴（单位方块），与元素 `origin` 不同层级；导出 DisplaySlot 时 mirror 折进 scale 取负。
6. **UV**：Blockbench uv 绝对像素 + v 向下（原点左上）；WebGL/Blender v 向上归一化。`u=x/W`、`v=1-y/H`（含 face.rotation、动画帧 stretch、mirror_uv）。
7. **面方向**：`face_order` 决定 BoxGeometry 顶点/索引/组槽位；导入导出按该顺序映射六面。
8. **父子层级**：bone_rig 时 mesh 挂父 Group 骨骼，`use_absolute_position` 的元素 position 减父 origin；非 bone_rig 全扁平挂 model_3d。同步 Blender 骨骼/空对象须保留层级与绝对/相对定位语义。
