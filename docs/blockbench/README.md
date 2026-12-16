# Blockbench 源码原理与算法文档

> 用途：BlockBlend（Blender ↔ Blockbench 同步）开发参考。本文档从**同步视角**拆解 Blockbench 源码（独立 clone 自 [github.com/JannisX11/blockbench](https://github.com/JannisX11/blockbench)，当时基于 version 5.0 / bbmodel format 5.0；本地源码副本 `blockbench-src/` 已移除），记录每个功能模块的原理、数据结构与核心算法，供实现双向同步时对照——**结论均为核对时逐行验证，仍有效；如需复核请重新 clone 源码**。
>
> 所有结论均基于源码逐行核对，标注了关键文件与行号。代码基座：Three.js Y-up 右手系、1 方块 = 16 像素（`block_size`）、面方向 `north/south/east/west/up/down`。

## 模块地图

| 文档 | 覆盖源码 | 同步关注点 |
|---|---|---|
| [01-数据模型与 Outliner](01-data-model.md) | `js/outliner/**`、`js/util/property.ts` | 节点树、uuid 锚点、扁平列表 vs 树、保存副本 |
| [02-坐标与变换](02-coordinate-transform.md) | `js/modeling/transform.js`、`js/modeling/scale.ts`、`cube.js`、`three_custom.js` | from/to/origin/rotation、枢轴、镜像、层级变换数学 |
| [03-动画系统](03-animation.md) | `js/animations/**`、`formats/bedrock/bedrock_animation.js` | Animation/Keyframe/Animator、五种插值、Molang、序列化 |
| [04-UV 系统](04-uv.md) | `js/uv/**`、`cube.js`、`mesh.js`、`face.ts` | face.uv 语义、box_uv 十字布局、UV↔3D 映射、v 翻转 |
| [05-纹理系统](05-texture.md) | `js/texturing/**` | Texture 字段、canvas 像素、flipbook、图层、贴图引用 |
| [06-文件格式与 IO](06-file-format.md) | `js/io/**`、`formats/bbmodel.js`、`util/json.ts` | bbmodel JSON schema、compile/parse、Codec/Format/Project |
| [07-3D 预览与显示](07-preview-display.md) | `js/preview/**`、`display_mode/**` | 渲染管线、场景树、相机、DisplayMode 槽位 |
| [08-网格建模](08-mesh.md) | `js/outliner/types/mesh.js`、`modeling/mesh/**`、`weight_paint.ts` | Mesh/MeshFace、顶点 key、编辑算法、权重 |
| [09-编辑基础设施](09-edit-infra.md) | `js/undo.js`、`edit_sessions.js`、`copy_paste.js`、`outliner.js` | Undo 快照、Property、树重排、剪贴板、事件总线 |
| [10-箱型模板与画布尺寸](10-box-template.md) | 5.2.4 的 `texture_generator.js` 和 `cube.js` | 六面方向、排布、共用、追加、画布尺寸及桌面实测 |

## 快速阅读建议

- **先读 [01](01-data-model.md) + [02](02-coordinate-transform.md)**：理解 Blockbench 场景的"三层存储"（扁平数据列表 / outliner 树 / THREE 场景图）和坐标语义，这是同步建模的基础。
- **做几何同步**重点读 [01](01-data-model.md) / [02](02-coordinate-transform.md) / [06](06-file-format.md) / [08](08-mesh.md)。
- **做动画同步**重点读 [03](03-animation.md)。
- **做 UV/材质同步**重点读 [04](04-uv.md) / [05](05-texture.md)。
- 每篇末尾都有「同步语义要点」小节，直接给出跨应用换算结论。

## 全仓关键全局对象（速查）

| 符号 | 定义 | 作用 |
|---|---|---|
| `Project` | `Blockbench.Project`（`ModelProject` 实例） | 当前项目：`elements/groups/outliner/textures/animations/...` 全部数据 |
| `Format` | `Blockbench.Format`（`ModelFormat`） | 当前格式能力特征（box_uv/bone_rig/euler_order/block_size...） |
| `Formats` | `Record<string, ModelFormat>` | 所有已注册格式 |
| `Codecs` | `Record<string, Codec>` | 所有编解码器，`Codecs.project` = bbmodel |
| `Outliner.root` | `OutlinerNode[]` | outliner 树根数组（嵌套 children） |
| `OutlinerNode.uuids` | `{uuid: OutlinerNode}` | 全局 uuid → 节点注册表（反查枢纽） |
| `Project.nodes_3d` | `{uuid: THREE.Object3D}` | 元素 uuid → THREE mesh（`element.mesh` getter） |
| `Canvas.scene` | `THREE.Scene` | 唯一全局场景，所有 Preview 渲染它 |
| `Undo` | 当前项目 `UndoSystem` | before/post 双快照可逆栈 |

## 关键坐标语义（一句话版）

- Blockbench = **Y-up 右手系**，+X 东、+Y 上、+Z 南、-Z 北（`forward_direction` 默认 `-z`）。
- Cube：`from/to` = 未旋转局部空间两角点（像素单位，通常整数）；`origin` = 旋转枢轴（`mesh.position`）；`rotation` = 欧拉角（**度**，顺序 `Format.euler_order` 默认 `ZYX`）。
- Group（bone_rig 下即 bone）：`origin` = 骨骼位置，`rotation` = 骨骼旋转；旧网格默认 `origin=[8,8,8]`（`!centered_grid`）。
- UV：`face.uv=[u0,v0,u1,v1]`，**原点在纹理左上角、v 向下**，单位是纹素/UV 单位（非像素）；GPU 顶点缓冲里翻转成 v 向上（`1-v/ph`）。
- 层级：bone_rig 时子节点 THREE mesh 挂到父 Group 的 mesh 下；`use_absolute_position` 的元素 position 减父 origin。
