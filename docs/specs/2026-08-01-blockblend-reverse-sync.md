# BlockBlend 设计文档：反向同步（Blockbench → Blender，三期）

- 状态：**设计已确认（2026-08-01）**，已实现。**2026-08-19 起拉取已迁移到 mcblend 式导入**（`loader.payload_to_geometry` → `jsonimport.import_geometry`：armature 骨骼 + keep-transform + 不翻 X `[x,z,y]/16`，不再建 Empty/标准 parent/翻 X）；本 spec 的 §6（importer.apply_snapshot）描述的是旧体系，**§5 坐标表与 §10 决策记录仍为有效历史依据**。现役拉取语义见 `CLAUDE.md`「同步架构」段与 `README.md`。
- 日期：2026-08-01
- 阶段：三期（Blockbench → Blender 反向同步）
- 关联：一期几何同步见 `2026-07-30-blockblend-design.md`；二期动画同步见 `2026-08-01-blockblend-animation-sync.md`；本 spec 是其方向逆反的协议扩展

## 1. 目标与非目标

### 目标

- Blender 面板新增「同步到 Blender」按钮：点击后 HTTP GET Blockbench 插件 `:port/snapshot`，把 BB 工程**全部内容**（bone/Group → Empty、cube → Mesh、Animation → action）按 id 合并进 Blender 当前场景。
- **BB 为权威源**：拉取语义 = 让 Blender 场景的「BlockBlend 管理对象集合」与 BB 工程对齐（增删改 + 删除缺失）。
- 与正向同步同构：全量快照 + 按 id 合并、幂等、可重复点击。

### 非目标（三期明确不做）

- 贴图 / UV / 材质 / inflate 之外的视觉属性同步。
- 实时反向流（BB 编辑自动推 Blender）：三期是手动按钮拉取，不做 depsgraph 反向监听。
- 动画 keyframe 级精细保真：BEZIER handle、NLA、共享 action 多轨道不展开。
- 增量传输：GET /snapshot 全量返回（与正向全量快照哲学一致）。

## 2. 已确认的决策

| 维度 | 决定 |
|---|---|
| 触发方式 | Blender 面板按钮，手动拉取（非自动） |
| 传输 | Blender 主动 GET Blockbench `:port/snapshot`，返回 SyncPayload（source='blockbench'） |
| 合并语义 | 按 id upsert + 删除「有 blockblend_id 但不在快照中」的对象；无 blockblend_id 的对象一律不动 |
| bone → Empty | `blockblend_id = bone.id`；bb_root 不建对象（合成根） |
| cube → Mesh | 网格顶点 = 角点相对枢轴偏移映射，对象 origin 在枢轴、rotation 映射，父 = bone Empty |
| id 解析（BB 侧） | 优先 applier 反查（Blender 上次推送的 payload id），回退 Group/Cube/Animation 的 uuid |
| 动画语义 | BB keyframe value = 相对 rest pose 的 delta；Blender fcurve 值 = rest + 映射(delta)（逐轴） |
| 动画身份 | action.blockblend_id = 动画 id（新注册的 Action 级 property）；action.name = 动画名 |
| 时间 | frame = scene.frame_start + time×fps（frame 模式，默认）；normalized 模式 frame = time×fps |
| 协议 | 复用 SyncPayload version 2，`source` 从 const 'blender' 放宽为 enum ['blender','blockbench'] |

## 3. 总体架构

```
┌─────────────────────┐   GET /snapshot (loopback)   ┌──────────────────────────┐
│   Blender (add-on)  │ ───────────────────────────► │  Blockbench (plugin)     │
│                     │                              │  net server (:32456)     │
│ 「同步到 Blender」按钮│  ◄───────────────────────── │  snapshot.ts 序列化工程   │
│  → client.get_snapshot                             │  (Outliner.root +        │
│  → importer.apply_snapshot                         │   AnimationItem.all)     │
│    (主线程, 按 id 合并) │   200 OK + SyncPayload    │                          │
└─────────────────────┘                              └──────────────────────────┘
```

- 反向拉取与正向推送互不冲突：拉取创建的对象带 blockblend_id，若正向同步已开启，随后推送同 id 到 BB，diff 无变更（幂等）。
- 已知限制：**全新 BB 工程（从未经过 Blender 推送）拉入 Blender 后再开启正向同步**，BB 端 applier 不认识 uuid 型 id，会创建同名重复节点。经 Blender 推送过的工程无此问题（id 双向一致）。后续可做「applier 按 uuid 复用既有 Group」消除。

## 4. 传输协议扩展

### 4.1 版本与 source

- 保持 `version: 2`（双端旧插件兼容，互不破坏）。
- `source`：`"blender"`（正向，Blender 推送）| `"blockbench"`（反向，BB 快照）。
- 新增路由：`GET /snapshot` → 200 + SyncPayload（source='blockbench'）或 500 + `{ok:false, error}`。
- BB 快照的 `scale` 恒为 `1.0`（值为原始像素；Blender 端用本地偏好 `blockblend_scale` 换算）。
- 动画 `fps` 字段仅供参考（恒发 24）；Blender 端时间换算用**自己场景的** `scene.render.fps`（保证双向 round-trip 帧号一致）。

### 4.2 快照内容

- `bones`：首项为合成根 `{id:'bb_root', name:'bb_root', parent:null, pivot:[0,0,0], rotation:[0,0,0]}`；其余为工程内 Group（含层级），顶层 parent='bb_root'。pivot/rotation 为 BB 原始像素值（相对父 bone）。
- `cubes`：`origin` = 最小角（from），`size` = (to−from)+2×inflate（inflate 在 BB 侧烘焙进几何），`pivot` = BB cube.origin（旋转枢轴），`rotation` = 度。`bone` = 最近 Group 祖先 id（顶层 'bb_root'）。`inflate` 字段恒 0。
  - `texture`：主纹理（材质）名（`cube.texture` 经 `Project.textures` 解析），无纹理为 `null`；`texture_size` = 主纹理像素尺寸 `[宽, 高]`（Blender 端 UV 归一化用）。
  - `uv`：六面 UV 矩形（仅 enabled 面），每面 `{uv: [x1,y1,x2,y2]（像素，BB 纹理坐标左上原点、v 向下）, rotation: face.rotation}`；无纹理为 `null`。
- `animations`：结构同二期（id/name/length/loop/fps/bones 三通道）。keyframe value 语义 = **相对 rest pose 的 delta**（见 §5.2）。

## 5. 坐标与变换规则（反向）

> **2026-08-04 坐标语义更正（用户决策切回翻 X）**：本文档 2026-08-01 定稿时采用
> mcblend 语义（`[x,z,y]` 不翻号 + 旋转翻 Y），实测在 Blockbench 里模型左右颠倒。
> 2026-08-04 用户要求切回一期（07-30 spec §5）的翻 X 语义：位置 `[-x,z,y]`、
> 旋转 `(-rad(rx), rad(rz), rad(ry))`（rotation_mode='XZY'）、尺寸不翻号。
> 下表已按新语义更新；实现见 `coord.py`/`mcimport.py`（两者已同步）。

### 5.1 几何

scale S = Blender 偏好 `blockblend_scale`（默认 16，1m=16px）。BB (x,y,z) 右手系 Y-up → Blender Z-up：

| 量 | 转换 |
|---|---|
| 位置/向量 | `[-x, z, y] / S`（X 翻号 + swap，保定向；forward 的对合） |
| 旋转（度→弧度） | `(-rad(rx), rad(rz), rad(ry))`，对象 `rotation_mode='XZY'`（X 分量翻号） |
| 尺寸 | `(x, z, y) / S`，不翻号 |
| cube 网格顶点 | 本地坐标（相对对象原点=枢轴）= `[-dx, dz, dy]/S`，`d = 角点(origin..origin+size) − pivot`；对象 location = 枢轴映射，父 = bone Empty（bb_root → 无父） |

**pivot 绝对 + 标准 parent（2026-08-05 从 keep-transform 改，mcblend 构建方式）**：BB 的 `group.origin`/`cube.origin` 是绝对坐标（bedrock.js `parseBone` 直接赋值、addTo 不换算）。Blender 端存储：location = 父局部 `R_parent⁻¹·(绝对 pivot − 父 pivot)`（顶层 = 绝对），`matrix_parent_inverse` 显式重置 identity，world = 父变换 × 局部 = 绝对 pivot。**移动/旋转父时子世界跟随**——与 BB 端（移动 group 子 origin 同步 +diff）一致，双向同步两端行为对齐。keep-transform（inverse 抵消）下子世界不动 → 与 BB 冲突（用户实测 BL 移动 bone 后 BB 里 cube 被挪）。rest 变化检测/remap 用 `blockblend_rest_loc/rot` 记录（动画求值驱动属性，读属性必误判）。

- round-trip 验证点：forward 由 `origin = pivot − size/2` 假设 cube 以枢轴居中；反向如实还原 BB 的 from/to/枢轴偏移（含非居中 cube），故 Blender 网格局部顶点 = 精确逆。**forward 的 pivot 发模型坐标**（未旋转绝对、相对模型根；无旋转父时 = 世界位置），两端一致，diff 才稳定。
- `rotation_mode='XZY'` 与 fcurve 值解释一致：Blender 按对象 rotation mode 组合欧拉，forward 读 `matrix_world.to_euler('XZY')` 与其一致。

### 5.2 动画（rest pose delta，已对 BB 源码验证）

**结论：BB/Bedrock 动画 keyframe 值是相对静止姿态的 delta，不是绝对值。** 证据（Blockbench 源码 `js/animations/timeline_animators.js`）：播放每个 tick 先 `Animator.showDefaultPose(true)` 把所有 bone 复位到静态姿态，然后 `displayRotation` 执行 `bone.rotation.x += keyframe值`。即播放显示 = 静态姿态 + keyframe 值。

因此反向映射（Blender fcurve 值 = rest + 映射(delta)，逐轴）：

| 通道 | Blender fcurve 值（data_path 为 location/rotation_euler/scale） |
|---|---|
| rotation | `Empty.rotation_euler(静态) + (-rad(v0), rad(v2), rad(v1))` |
| position | `Empty.location(静态) + [-v0, v2, v1]/S` |
| scale | `Empty.scale(静态, 通常1) × (v0, v2, v1)`（比值逐轴乘，不翻号） |

- round-trip：forward 发 delta = pose − rest；reverse 恢复 rest + delta = pose ✓（逐轴欧拉加减，与 forward 的逐轴减法一致）。
- 时间：`frame = scene.frame_start + time×fps`（frame 模式，默认，与 forward 的 `time = max(frame−frame_start,0)/fps` 互逆）；normalized 模式 `frame = time×fps`（BB 无首帧信息，normalized 不可精确 round-trip，属已知损耗）。
- 插值：`linear→LINEAR, step→CONSTANT, catmullrom/bezier→BEZIER`（forward 的逆）。
- `loop:'loop'` → `action.use_cyclic=True`。
- 动画分配：每个动画 → 一个 action（`action.blockblend_id` = 动画 id 作身份，`action.name` = 动画名）；被动画的 Empty 无 action 或现有 action 是 blockblend 管理（有 blockblend_id）→ 赋值；用户自建 action → 跳过记 warning；一个 Empty 被多个动画引用时后写者胜。
- 拉取后 `scene.frame_end = max(当前, frame_start + ceil(最长动画 length×fps))`（只扩不缩），保证动画可播放。

## 6. Blender add-on 变更

### 6.1 coord.py

新增纯函数（无 bpy，可单测）：`to_bl_vec(v, scale)`、`rotation_to_blender_euler(deg_xyz)`、`dims_from_bb_size(size_bb, scale)`。与 forward 函数互为对合。

### 6.2 client.py

新增 `get_snapshot()`：GET `/snapshot`，错误处理与 `post_sync` 同风格；校验 protocol/version，不匹配返回「协议不匹配」。

### 6.3 importer.py（新）

`apply_snapshot(scene, payload, scale, data=None)`（data 懒加载 bpy.data，模块顶层不 import bpy，离线可测）。流程：

1. bb_root 合成根不建对象：顶层 bone/cube 直接是场景级 Empty/Mesh（无 parent）；bone 层级（group → Empty）与正向序列化对称。
2. bones：父先于子拓扑序（forward 序列化不保证顺序，必须排序）→ 按 id upsert Empty（location/rotation/rotation_mode='XZY'/name/parent）；parent 经 bone_objs 解析；类型不符（Mesh）→ 删除重建。
3. cubes：按 id upsert Mesh（重建网格几何 + location/rotation/name/parent）；类型不符 → 删除重建。带纹理时：
   - 面过滤：只保留 `uv` 中的面（BB enabled 面）；
   - UV 层：每面 4 loop 按查表 `_FACE_UV_CORNERS`（推导自 Blockbench `CubeFace.UVToLocal` 渲染语义，与 mcblend `MC_MAPPING_UV_ORDERS` 交叉验证）取 UV 矩形角，`face.rotation` 做角旋转（`(a,b) → (1−b, a)` 每 90°），归一化 `u/w, 1−v/h`（BB v 向下 → Blender v 向上）；幂等重放不重复建层；
   - 材质：主纹理名 → mesh 材质槽（名保留，位图不传输）；
   - size 任一分量 < 0（BB 镜像 cube）→ 面翻转（法线反向），UV 角同步反序。
4. 删除：场景中 blockblend_id 非空且不在 payload（bones∪cubes，bb_root 恒保留）的对象，子先于父删除；无 blockblend_id 对象不动。
5. animations：见 §5.2；不再被引用的旧 action（blockblend_id 不在新 payload）删除。
6. 返回 `{bones, cubes, animations, deleted}` 计数 + warnings。

### 6.4 props.py / ui.py

- `bpy.types.Action.blockblend_id` StringProperty（动画身份，跨会话稳定）。
- Scene 属性 `blockblend_import_status`。
- 新 Operator `blockblend.pull`（「同步到 Blender」）：子线程 GET → `bpy.app.timers` 主线程 apply + 更新状态（复用 watcher 的线程/timer 模式：网络在子线程、bpy 在主线程）。

## 7. Blockbench plugin 变更

### 7.1 snapshot.ts（新）

`serializeProject()`：仅要求 Outliner 就绪（root 可遍历），**不要求 Bedrock 格式**（2026-08-16 放宽——序列化只遍历通用 group/cube 属性，非 Bedrock 工程也能 BB→BL 导入）；遍历 `Outliner.root` 递归（判别 `node.type === 'group'` / `'cube'`，其余类型跳过；cube 有 children 也同 boneId 递归），id 解析优先 applier 反查（`applier.getBoneId/getCubeId/getAnimId`）回退 uuid；动画遍历 `AnimationItem.all` 的 BoneAnimator（有 getGroup），三通道输出，keyframe 值 `kf.get('x'/'y'/'z')` 兜底 0，插值 bezier→catmullrom。

### 7.2 applier.ts

新增公开反查映射 `boneIds/cubeIds/animIds`（Map），在 apply/remove/clearAll 路径维护；getter 供 snapshot 使用。不改 diff 语义。

### 7.3 server.ts / index.ts

`ServerCallbacks` 增加 `onSnapshot`；`GET /snapshot` 路由；index.ts 接线。

## 8. 错误处理与边界

| 情况 | 处理 |
|---|---|
| Blockbench 未运行 / 端口不对 | GET 失败 → 面板状态「未连接」+ 错误详情 |
| Outliner 未就绪（无工程打开） | BB 侧返回 500 错误 → Blender 面板显示 |
| 快照引用不存在的 bone | cube 父级回退场景根 / 动画跳过该 bone，记 warning |
| 动画冲突（Empty 已有用户 action） | 跳过赋值，记 warning，不覆盖 |
| 删除冲突（父先删级联） | 子先于父删除 + RuntimeError 守卫 |
| 全新 BB 工程拉取后开正向同步 | BB 端产生同名重复节点（已知限制，见 §3） |

## 9. 测试策略

- **coord.py 单测**：逆映射 round-trip（to_bb_vec∘to_bl_vec = id、旋转、尺寸）。
- **importer 快照测试**（fake scene/data/objects）：创建/更新/删除（仅 id 对象）/bb_root 跳过/类型不符重建/动画 fcurve 值 = rest+delta/插值映射/时间换算/action 分配冲突/帧范围扩展。
- **client 测试**：本地 HTTP server 验证 GET /snapshot 路径与错误处理。
- **snapshot.test.ts**（mock Outliner/Group/Cube/AnimationItem/BoneAnimator/Keyframe）：层级、inflate 烘焙、id 反查优先、uuid 回退、动画三通道、非 Bedrock 报错、非 group/cube 类型跳过。
- **e2e_harness.mjs**：onSnapshot 固定示例 payload，供 Blender 端联调。
- **headless Blender 冒烟**：真实 Blender `--background --python` 验证 register/属性注册/apply_snapshot 真实 bpy 路径。

## 10. 决策记录

1. **手动按钮拉取而非自动反向**：反向实时监听（BB 无 depsgraph 等价物，需要轮询）复杂度高、收益低；按钮拉取与「全量快照 + 幂等合并」哲学一致。
2. **rest + delta 而非直接绝对值**：对 BB 源码验证播放语义（showDefaultPose 复位 + `+=` keyframe 值），保证 Blender→BB→Blender round-trip 精确。
3. **id 反查优先、uuid 回退**：让经 Blender 推送过的工程双向 id 一致（round-trip 无重复）；全新工程（无历史推送）的 payload id 会等于节点 uuid，applier 按 uuid 全树索引复用既有节点（`indexUuidBones/indexUuidCubes`，查找顺序「本会话表 → uuid 索引 → 新建」）——修复「每次同步 BB 复制一份」：BB 原生工程拉取后推送、以及插件重启后再推送，都复用原节点而非新建。
4. **action.blockblend_id 作动画身份**：action 名会被 Blender 自动去重（.001），不能当身份；新注册 Action 级 property 与 Object 级对称。
5. **拉取只动「有 blockblend_id 的对象」**：不误删用户自建对象；id 命名空间 = BlockBlend 管理范围（与正向同步一致）。
6. **inflate 烘焙进几何**：payload 语义保持「origin/size 是实际盒子、inflate 恒 0」，与正向 payload 一致，接收端无需分支。
7. **bb_root 不建对象、bone 组用 Empty 表示**（用户明确选择，不用 armature）：Blender 侧顶层 bone/cube 直接是场景级 Empty/Mesh，bone 层级（group → Empty）与正向序列化完全对称——正向推送与反向拉取共用同一套对象模型，双向 round-trip 无结构转换。
8. **UV 按 BB 渲染语义还原**（参考 mcblend `CubePolygons`/`set_uv` 思路，映射推导自 Blockbench `CubeFace.UVToLocal`）：每面 4 loop 的 UV 角查表 `_FACE_UV_CORNERS`（north/south/down/up/west/east ↔ 网格面索引一一对应，经坐标映射 `[-x,z,y]` 后与 mcblend 的 FACE_PATTERNS 交叉验证一致）；BB v 向下 → Blender v 向上翻转；face.rotation 按 `(a,b)→(1−b,a)` 每 90° 应用（等价 UVToLocal 的 lerp 交换）。纹理位图不随快照传输（体积/URL 不可靠），材质名保留 + UV 精确还原，用户自行指定图像。
9. **enabled=false 面跳过 / 负尺寸面翻转**：与 BB 预览一致（BB 渲染不显示禁用面；负 size 是镜像，面法线反向，UV 角同步反序）。无纹理 cube 不建 UV 层（用户自行 unwrap）。
10. **per-face 纹理差异暂不支持**（已知限制）：材质/纹理尺寸按 cube 主纹理（`cube.texture`）统一；BB 高级用法（每面不同材质）的 UV 归一化会基于主纹理尺寸，贴图对位可能有偏差。
11. **pivot 模型坐标、位置在两端各转一次**：BB 的 group.origin/cube.origin 是**未旋转绝对坐标（相对模型根）**（bedrock.js `parseBone` 证实；显示 = 父世界 + R_parent·(oc − oc_parent)）。Blender 端序列化发**模型坐标**（递归 oc = 父旋转逆·(世界 − 父世界) + 父模型坐标，`serializer._model_position`）、拉取时 location = 模型坐标差（oc − oc_parent，标准 parent，`importer._parent_bone`）——两端对称，round-trip 闭合。发世界位置（旧实现）在父旋转下会让 BB 里对象沿 group 局部轴移动（BL 世界移动 Δ → BB 显示移动 R·Δ，用户实测 2026-08-05）。旧实现把绝对当局部 → 嵌套逐层累加偏移（用户实测 kipfel 模型深层偏移大）。
12. **导入/同步算法与 mcblend 完全同步（用户 2026-08-01 决策，2026-08-04 部分回退）**：
    - 2026-08-01：坐标映射改为 mcblend 的 `[x,z,y]` swap + 旋转翻 Y（废弃旧 `[-x,z,y]` 翻 X 预览一致方案，接受引擎镜像语义）；位置存储改用 mcblend keep-transform（location = 绝对 pivot + `matrix_parent_inverse` 抵消父变换——两者视觉等价）。
    - 2026-08-04：**用户实测 Blockbench 里模型左右颠倒后，坐标映射切回翻 X**（位置 `[-x,z,y]`、旋转 `(-rad(rx),rad(rz),rad(ry))`、尺寸不翻号），keep-transform 位置存储保留（与坐标无关）。`coord.py`/`mcimport.py` 已同步，round-trip 恒等保持。
    - 2026-08-05：**位置存储从 keep-transform 改标准 parent**（`importer.py:_parent_bone`）：用户实测 BL 移动 bone 后 BB 里 cube 被挪（世界移动变局部移动）——keep-transform 下移动/旋转父时子世界不动，BB 端移动 group 时子绝对位置跟随，两端行为冲突。标准 parent 下子跟随父，两端一致；`matrix_parent_inverse` 重置 identity（旧场景迁移）；location rest 检测/remap 与动画 rest 采样改用 `blockblend_rest_loc/rot` 记录（动画求值驱动属性导致读属性必误判 → fcurve 累积漂移）。增量同步不再差集删动画（is_incremental 跳过 `_apply_animations` 的旧 action 删除，删除走 payload.deleted）。
    - 2026-08-05：**旋转局部改左乘**（`serializer.py:_local_matrix_parts`）：旧实现 rel = `obj @ ancestor⁻¹`（右乘 = 世界旋转差 R_c·R_a⁻¹）——父有旋转时 BB 端显示 = 父 × 共轭（绕父局部轴转），与移动 bug 同构（用户实测「旋转不按世界」）；绕同轴时右乘≡左乘，既有测试未暴露。改 rel = `ancestor⁻¹ @ obj`（R_parent⁻¹·R_child）后 BB 显示 = R_a·(R_a⁻¹·R_c) = R_c ✓。euler 链路实证（2026-08-05）：Blender 'XZY' 分解（矩阵 RY·RZ·RX）↔ BB 端 Three 'ZYX' 合成（`Format.euler_order` 默认 'ZYX'，web bundle `new vt(Bi,'enum','euler_order',{default:'ZYX'})` 实证；**Blender 与 Three.js 的 euler order 互为倒序**，Blender 'XYZ' ≡ Three 'ZYX'，headless 逐例对照）——轴映射 [-bx,bz,by] 组合下对任意旋转自洽（Three 数值验证 T⁻¹(display)==R）。Blender euler 分解为双候选 + 重建误差选择（mat3_normalized_to_eul2：绕 Z 100° 选 eul2 得 100° 而非 asin 主值 80°；万向锁 ry=atan2(-M20,M00)）——FakeMatrix.to_euler 已按此复现（离线测试与真实 Blender 对齐）。
    - 2026-08-06：**rotation_mode 必须在 rotation_euler 赋值前设置**（`_upsert_bone`/`_upsert_cube` 新建与复用路径统一先设 `'XZY'`，删函数末尾冗余）：分量是 XZY 语义（`(-rad(rx),rad(rz),rad(ry))`），用户自建对象默认 `'XYZ'`，复用路径漏设 mode 时被按 XYZ 合成 → 分量数值全对但视觉错乱（用户实测 BB (66.505,11.127,171.467) → BL 分量 (-66.505,171.467,11.127) 与映射完全一致、mode 却是 XYZ；BL→BB 方向不暴露，因序列化从矩阵分解与 mode 无关）。
    - 2026-08-07：**cube origin 从 bound_box 反推修乒乓**（`coord.cube_origin_from_bbox`）：forward 旧用 `pivot−size/2` 假设中心 pivot，非中心 pivot 时改写角点 → 双向 round-trip 永不收敛（两端互相覆盖）。改为 mesh `bound_box` 8 角映射回 BB 方向（to_bb_vec 翻 X）逐轴取 min 反推，origin = pivot + min·scale；几何指纹 `_bbox_sig`/`_obj_sig` 含角点签名，BB 推来的角点变化（不动 matrix/dims）也进指纹防缓存 stale。无 bound_box（离线 fake）回退旧公式。
    - 2026-08-07：**cube 复用重建比几何签名不比 dims**（`_cube_geom_sig` 存 str 进 `blockblend_geom_sig` ID 属性）：BB 源码 `moveElementsInSpace`/`cube.js moveVector` 移动 cube 盒子只改 from/to，origin(pivot) 仅在根节点无旋转父时跟随——origin 变而 size/pivot/rotation 全不变时，旧实现复用路径只比 dims 直接跳过重建（Blender 里 cube 纹丝不动，真实 bpy 复现）。签名 = origin/size/pivot + UV 面矩形/旋转 + 纹理名/尺寸；UV/纹理变化同样触发重建（BB 改贴图/展开 → GL 重解算 UV）。旧对象无签名 → 重建一次并写入（方向安全）；ID 属性禁嵌套 tuple，签名存 `str(...)`。
    - 2026-08-07：**动画 scale 通道统一左乘**（`serializer._local_matrix_scale`）：旋转/位置路径 2026-08-05 已改左乘，scale 仍右乘 `obj·anc⁻¹`——父有旋转时 `to_scale()` 列范数被父旋转置换（局部 X 轴缩放 2× 误报成 Y 轴）。统一 `anc⁻¹·obj`，与 mcblend `get_local_matrix`（parent⁻¹@self）同一约定。
    - 不用 armature 根（用户否决），bone 组用 Empty 层级 + SPHERE 显示（一直未变）。

## 11. 文件变更

```
protocol/schema.json        # source const → enum
blender_addon/
├── coord.py                # + to_bl_vec / rotation_to_blender_euler / dims_from_bb_size
├── client.py               # + get_snapshot
├── importer.py             # 新：apply_snapshot
├── props.py                # + Action.blockblend_id / Scene.blockblend_import_status
└── ui.py                   # + 同步到 Blender 按钮
blockbench_plugin/
├── types.ts                # source 放宽
├── applier.ts              # + boneIds/cubeIds/animIds 反查
├── snapshot.ts             # 新：serializeProject
├── server.ts               # + GET /snapshot
└── index.ts                # 接线
tests/
├── test_coord.py           # + 逆映射 round-trip
├── test_client.py          # + get_snapshot
└── test_importer.py        # 新
blockbench_plugin/
└── snapshot.test.ts        # 新
```
