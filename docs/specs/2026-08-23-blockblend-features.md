# BlockBlend 功能设计总览（依据 Blockbench 源码原理文档）

- 日期：2026-08-23
- 依据：`docs/blockbench/01-data-model.md` ~ `09-edit-infra.md`（Blockbench 5.0 / bbmodel 5.0 源码逐行核对，Three.js Y-up、`block_size=16`）
- 用途：本插件（Blender ↔ Blockbench 同步）的**完整功能定义**——每个功能域的源码事实、插件设计决策、协议影响、落地状态。
- 状态标记：
  - `[已实现]` —— 已在真实环境验证（见 README/CLAUDE.md 验证段）
  - `[迁移中]` —— mcblend 体系迁移（2026-08-19 起）未完成的子项
  - `[待做]` —— 文档已给出算法依据、尚未实现的功能
  - `[不做]` —— 明确排除的功能及理由

---

## 1. 设计基线

插件当前架构（2026-08-18 用户决策）与源码事实对齐后的总纲：

| 维度 | 现状 | 源码依据 |
|---|---|---|
| 同步方向 | BL→BB 实时（depsgraph → 80ms 防抖 → POST /sync）+ BB→BL 手动（GET /snapshot → jsonimport 导入） | 09 §8 事件桥接：监听 `finished_edit` 可拦截编辑流，但自动推回已因回声死循环移除 |
| 身份锚点 | BL 端：拉取透传 id（`blockblend_bb.id`）优先、回退名字哈希；BB 端：applier 反查 uuid ↔ id | 01 §3.2 `OutlinerNode.uuids` 反查枢纽；01 §4.2 `fromSave(keep_uuid)` 保留 uuid |
| 坐标系 | BL→BB 旧体系翻 X（`[-x,z,y]`）；拉取/JSON 导入 mcblend `[x,z,y]/16` 不翻 X（两套不可混用） | 02 §8.1 Y↔Z 交换 + 翻号保定向 |
| 冲突仲裁 | 后改者赢（LWW），无提示 | 09 §2 before/post 双快照 → 天然适合 diff 合并 |
| 同步粒度 | BL 端操作完成（防抖）；BB 端整次 diff 合并单条 Undo | 09 §2.2 `finishEdit` 单条历史条目 |

**三个跨域结论（每篇文档的「同步语义要点」收敛）**：

1. **uuid 是唯一稳定锚点**：扁平列表、outliner 树、动画 animators、贴图引用、Undo 差分全部以 uuid 关联（01 §9.1、06 §8.8、09 §9.6）。插件所有跨端引用必须用 id（name 会被去重成 `.001`）。
2. **Blockbench 内部坐标 = 导出坐标**：`origin/rotation/from/to` 都是未烘焙值；渲染补偿（`rescale`、`scene.position` 居中偏移）不写进导出数据（02 §8.3、07 §9.3）。同步只搬导出值，不做渲染补偿。
3. **动画 keyframe 值是 rest delta**：播放 = `showDefaultPose` 复位 + 累加（03 §2.3）。Blender fcurve = rest + 映射(delta)，逐轴。

---

## 2. 功能全景

| # | 功能域（源码文档） | 核心功能 | 状态 |
|---|---|---|---|
| D1 | 数据模型与身份（01） | 稳定 id ↔ uuid、类型覆盖、层级树、reparent 对账、Property 驱动序列化 | [已实现]（reparent round-trip 2026-08-23 测试锁定） |
| D2 | 坐标与变换（02） | 坐标映射、枢轴、inflate/stretch、镜像、reparent 补偿、格式能力感知（centered_grid） | [已实现]（F2.6 2026-08-23） |
| D3 | 动画（03） | keyframe rest delta、插值映射、时间模式、loop、Molang、uniform、pose 操作同步 | 双体系 BL→BB [已实现]（F3.1-3.5 + F3.10 pose 预览 2026-08-23）；BB→BL 动画导入 [已实现]（2026-09-06：受控按钮 + 首导入携带；loop hold/pre-post/Molang 表达式与动画级字段，见 anim-s2s3 spec） |
| D4 | UV（04） | per-face UV、box_uv 重建、v 翻转、rotation 规范化、纹理尺寸 | [已实现]（mcblend 严格 cube 反推 2026-09-20） |
| D5 | 纹理（05） | 位图传输、flipbook、图层、材质组/PBR | 位图 [已实现]；flipbook/图层 [待做] |
| D6 | 文件格式与 IO（06） | 快照投影、格式能力读取、离线 JSON 导入、版本迁移 | 快照/导入/格式能力读取 [已实现]（F6.3 2026-08-23）；版本迁移 F6.4 [待做] |
| D7 | 预览与显示（07） | DisplaySlot、display 槽位预设 | [不做]（见 D7 理由） |
| D8 | 网格建模（08） | Mesh 对象、顶点 key 重映射、seams、权重、shading | [待做]（新一期） |
| D9 | 编辑基础设施（09） | 触发、基线/回声、Undo 整合、冲突提示 | 触发/基线 [已实现]；冲突提示 [待做] |

---

## 3. 功能域设计

### D1 数据模型与身份同步（01-data-model）

**源码事实**：Blockbench 场景是三层存储——扁平 `Project.elements/groups`（全量数据）+ `Outliner.root` 嵌套树（uuid 引用）+ `Project.nodes_3d` THREE 场景图（01 §1）。序列化是三层投影：`model.elements` 扁平 + `model.groups` 扁平 + `model.outliner` 纯树（01 §8）。Group（bone_rig 下即 bone）与 ArmatureBone（armature_rig 蒙皮骨）是两类节点（01 §7.3）。

#### F1.1 跨端稳定身份（id ↔ uuid）[已实现]

- BL 端每个同步对象一个稳定 id：拉取透传的存值 id（`blockblend_bb.id`）优先，回退 `_stable_id(name, prefix)` 名字哈希（mcblend 体系，不写对象属性）；旧 Empty 体系写 `blockblend_id` 自定义属性随 .blend 持久。
- BB 端 applier 维护 uuid ↔ id 双向往返：apply 时按 id 反查已有节点（回退 uuid 索引），snapshot 时 id 优先 applier 反查、回退节点 uuid（CLAUDE.md「applier 索引节点」边界）。
- 设计依据：uuid 是 Blockbench 内部唯一锚点（01 §9.1），而 Blender `bpy.types.Object` 无原生 uuid；名字不可靠（`createUniqueName` 会加数字后缀去重，01 §3.3）。**改名必须保持 id 不变**（跨重命名映射）。

#### F1.2 类型覆盖与未知类型跳过 [已实现]

- 协议支持 bone（→ Group）、cube（→ Cube）；未知元素类型（Locator/NullObject/SplineMesh/Billboard/BoundingBox/TextureMesh）在拉取时**跳过而非报错**。
- 依据：`OutlinerElement.fromSave` 按 `types[obj.type]` 查构造器、未知回退 Cube（01 §4.2、06 §8.8）；同步工具应跳过未知类型。
- 设计决策：跳过是安全的——未知类型不参与几何，跳过不会破坏可同步子集；报错会阻塞整次拉取。

#### F1.3 层级树同步与 reparent 对账 [已实现]

- BL→BB：bone 树按 parent id 重建（`addTo(parent)` / `addTo('root')`）；BB→BL：outliner 树按 uuid 引用重挂（对应 06 §5.2 step 10 `Outliner.loadJSON`）。
- **BL→BB reparent**：Blender 标准 parent（非 keep-transform）重挂后世界姿态不变、局部坐标变为新父空间值；BL 发新父空间的 pivot/origin/rotation + 新 parent，BB 端 `updateCube`/`applyBones` **无条件校正挂载**（`g.parent !== target` → `addTo(target)`），局部值已在目标空间故**无需 BB 侧补偿**（2026-08-13/08-23 已测：bone 换父复用路径、cube 换父更新路径）。
- **BB→BL reparent（对账）**：BB 端拖拽重挂（`moveOutlinerSelectionTo(adjust_position)`，09 §6.2）补偿后，payload 局部值已是新父空间；BL 拉取（jsonimport 按新父构建）→ 编辑 → 推回（serialize_mc 从新父空间反推）必须**原样回到新父空间**，BB diff 才判定无变化。2026-08-23 补 cube/bone 换父 round-trip 测试锁定（`test_serialize_mc_cube_reparent_roundtrip` / `test_serialize_mc_bone_reparent_roundtrip`：bone rotation 用**新父**矩阵逆左乘 `M_parent⁻¹ @ M_self`，不被新父旋转污染）。
- **拉取后基线**：`ack_fingerprint(payload, force=True)` 用拉取后 BL 序列化覆盖基线 → 拉取→编辑→推回静默（无 diff 噪声）。
- **LWW 边界（明确不做世界姿态比较）**：BB 重挂后 BL 未拉取就推送 → BL 的旧父+旧局部值覆盖 BB 重挂（后改者赢，文档化行为）。设计阶段曾考虑「diff 按世界姿态不变判定合并」——**已否决**：BL 标准 parent 重挂同样世界姿态不变，payload 无法区分「BB 重挂、BL 陈旧」与「BL 合法重挂」，姿态比较会把 BL 端合法 reparent 一并吞掉。

#### F1.4 Property 驱动序列化边界 [已实现]

- 协议字段清单 = 各类型 properties 表 + 动态容器（from/to/origin/rotation/faces）的投影（01 §5、06 §6）。
- `copy_value:false` 字段（如 unique 相关）不随复制传播（01 §5.3 `resetUniqueValues`）——BL 端 Shift+D 复制对象后必须重生成重复 id（CLAUDE.md 硬边界已实现 `_dedupe_ids`）。
- 省略默认值：`getSaveCopy` 省略默认字段（01 §6.3），BB 端 apply 时用 Property 默认值补全（`merge` 对 undefined 短路，01 §5.2）——**协议里不写默认字段**，减小 payload。

#### F1.5 多文件/scope（multi-file）[不做]

- Blockbench `scope` 多文件作用域与 multi-file ruleset（06 §6）用于 Bedrock 多几何导出，与 Blender 单场景同步模型不匹配，排除。

---

### D2 坐标与变换同步（02-coordinate-transform）

**源码事实**：Y-up 右手系，+X 东 +Y 上 +Z 南 -Z 北（02 §1）；cube `from/to` 未旋转局部角点（像素）、`origin` 旋转枢轴（= mesh.position）、`rotation` 欧拉**度**、顺序 `Format.euler_order` 默认 ZYX（02 §2、§3.2）；世界矩阵 `M = T(origin)·R(rotation)·S(scale)`（T·R·S，02 §3.1）。

#### F2.1 坐标映射双体系 [已实现，不可混用]

| 路径 | 映射 | 依据 |
|---|---|---|
| BL→BB（旧 Empty 体系 apply_snapshot，拉取已不用于此） | 位置 `[-x,z,y]`；旋转 `(-rad(rx), rad(rz), rad(ry))`、`rotation_mode='XZY'`；size 不翻号 | 02 §8.1（Y↔Z + 翻号保定向） |
| BB→BL 拉取/JSON 导入（mcblend 体系） | `[x,z,y]/16` 不翻 X；旋转 `(rx, rz, -ry)` Euler 'XZY'；`_mc_translate = (origin−pivot+size/2)` | 02 §8（mcblend 与 BB 显示一致） |

- 设计依据：Blender Z-up ↔ Blockbench Y-up；纯 swap 会翻转旋向，必须翻一轴补偿（02 §8.1「保持朝向 north/-Z → Blender -Y」）。
- **硬约束**：两套映射差一个 X 镜像，任何代码不得混用（README 已注明）。

#### F2.2 枢轴与旋转语义 [已实现]

- `cube.origin` = 旋转枢轴（模型坐标，未旋转绝对、相对模型根）；几何顶点存 `(from−origin)`（02 §2.3）。Blender 侧 = 物体原点，网格顶点相对原点。
- 序列化发**模型坐标**（`_model_position` 递归），不发世界位置；BB 端标准 parent 语义（02 §3「`use_absolute_position` 元素 position 减父 origin」→ Blender 标准 parent location = 父局部差）。
- 旋转：`rotation_mode='XZY'`（Blender 'XYZ' ≡ Three 'ZYX' 互为倒序，02 §3.2）；写 `rotation_euler` 前必须设 mode（CLAUDE.md 硬边界）。

#### F2.3 inflate/stretch 双向烘焙 [已实现]

- 源码：`adjustFromAndToForInflateAndStretch` 绕几何中心对称作用 `center ± (halfSize+inflate)*stretch`（02 §2.2）。
- BL→BB：origin/size 发**烘焙后**值（`inflate` 折算进几何，`stretch:[1,1,1]` 显式重置防发散——CLAUDE.md 硬边界）；BB→BL：payload 带 `inflate` 参数还原，拉取后 `blockblend_inflate` 归零（参数化手柄丢失是已接受限制）。
- `stretch` 仅在非 [1,1,1] 时序列化（01 §6.3），BB 端 apply 必须显式重置（协议无 stretch 字段）。

#### F2.4 镜像 cube（负尺寸）[已实现]

- 源码：`flip` 绕 center 镜像 from/to/origin + rotation 另两轴 ×−1 + UV 面交换 + box_uv 时 `mirror_uv=!mirror_uv`（02 §4.5、04 §6.1）。
- Blender `dimensions` 恒正 → 负号丢失：importer 记 `blockblend_mirror`（每轴 ±1），序列化恢复 size 负号 + `cube_origin_from_bbox` 负轴取 max 角（CLAUDE.md 硬边界）。
- **round-trip 保证**：非镜像 cube 全 +1 不翻转；镜像 cube 8 角点匹配。

#### F2.5 reparent 补偿 [已实现]

- 源码三处烘焙：`transferOrigin`（枢轴转移）、`resolve`（打散分组）、`moveOutlinerSelectionTo`（重挂父子），全部用四元数/矩阵换算补偿本地坐标保持世界姿态（01 §9.4、02 §8.7）。
- BL 侧：`_apply_rot_inv` 左乘父逆矩阵（只反旋转不除缩放——父 Empty scale 必须烘进子几何，CLAUDE.md 硬边界）。
- 跨端：随 F1.3（2026-08-23 测试锁定：BL→BB 换父直接应用、BB→BL 换父 round-trip 原样；LWW 边界下不做世界姿态比较）。

#### F2.6 格式能力感知 [已实现]（2026-08-23）

- 源码：`meta.model_format` 决定 `centered_grid`（±8 偏移）、`rotate_cubes`（Cube.rotation 允许）、`euler_order`、`box_uv`、`bone_rig`（02 §7、06 §8.1）。
- 实现（payload 头 + 对称偏移，不碰 BB 内部数据）：
  - BB 端 `serializeProject`/`serializeIncremental` 发 `centered_grid`（=`Format.centered_grid`，缺失/未知按 true）。
  - BL 端 `loader.payload_to_geometry` 在 `centered_grid=false`（Java block/item 角点原点 0..16）时对 cube origin/pivot 与 bone pivot 的 **X/Z −8** 居中（内部坐标域、flip 前），并在 geometry 打私有标记 `_blockblend_centered_grid`；`.bbmodel` 离线路径 `_bbmodel_to_geometry` 按 `meta.model_format`（仅 `java_block`/`java_item` 非居中，未知按 true 保守）同式处理——两条路径对同一模型输出一致。
  - `jsonimport` 建 armature 时若非居中写 `arm["blockblend_centered_grid"]=False`；`serialize_mc` 反推经 `_pivot_from_bl(loc, centered_grid)` 对称 **X/Z +8**（origin 随 pivot 公式自动跟随）。
- **硬约束**：loader 偏移 / jsonimport 标记 / serialize_mc 反推三处必须同步改，否则「拉取 Java 工程 → 编辑 → 推回」每轮整体偏移 8px 持续往返；Y 轴不参与（垂直轴与水平居中无关）。
- 不做：`rotate_cubes`/`euler_order`/`box_uv` 随快照（拉取已统一约定，反推同式；格式切换在 BB 端 convertTo 批量改写，BL 端按全量对账容忍）。

#### F2.7 roll（整块旋转）[已实现（BL 侧通过对象旋转）/ 不做（BB→BL 拆分）]

- 源码 `roll` 同时转 from/to、rotation 分量交换、UV 面旋转（02 §4.4）。Blender 端旋转对象 = BB 端 roll，语义天然一致，无需专门实现；BB 端「旋转 cube 并保持 UV」的 roll 操作在 BL 侧由对象旋转 + UV 层旋转自然表达。

---

### D3 动画同步（03-animation）

**源码事实**：`animators[uuid]` 绑定 Group/Element（03 §1）；keyframe 值 = rest delta（03 §2.3）；插值 linear/step/bezier/catmullrom/smooth/hold（03 §1.1）；时间 `frame = scene.frame_start + time×fps`（03 §10.3）；loop once/loop/hold（03 §3）；Molang 表达式（03 §4）；Bedrock 导出 bezier 烘焙成密集关键帧、坐标翻转 x/y（03 §7.1）。

#### F3.1 动画绑定与身份 [已实现（双体系，2026-08-23）]

- 旧 Empty 体系：action ↔ Animation，id = `action.blockblend_id`（随 .blend 保存），共享 action 的多个 Empty 合并为一个 Animation。
- 依据：BB 端动画经 `animators[uuid]` 绑元素 uuid、失败按名字大小写回退（03 §1）；同步必须用稳定 id 而非名字（03 §10.5）。
- **mcblend 迁移（2026-08-23 完成 BL→BB）**：pose bone ↔ BB bone（Group）动画通道 rotation/position/scale，fcurve data_path `pose.bones["<名>"].rotation_euler/location/scale` 解析；绑定键 = bone id（拉取透传，`bone_id_by_name`）；action id = `blockblend_id`（item 语法写回，与几何 id 同语义）。只输出已同步 bone 的通道（用户自建 bone 跳过）。**BB→BL 拉取动画导入（jsonimport 建 action/fcurve）[搁置]**——2026-08-24 已实现但用户实测未达预期，`ui.py` 拉取暂不传 `animations`（`jsonimport.GeometryImport` 的 `_P_ANIMATIONS` 阶段休眠保留，恢复时启用）；P1 验收的「拉取后改 pose」依赖它，故 P1 仍不完整。

#### F3.2 keyframe 值 = rest + delta [已实现（双体系，2026-08-23）]

- 源码：播放 = `showDefaultPose` 复位 `fix_rotation/fix_position` 再累加插值（03 §2.2-2.3）→ keyframe 值是相对静止姿态的 delta。
- 设计：Blender fcurve 值 = rest + 映射(delta)，逐轴（03 §10.1）。反向（BB→BL）：delta + rest 写 fcurve；rest 从对象静态姿态（`fix_rotation` 对应物）采集，**挂 action 的对象必须用记录值（`blockblend_rest_loc/rot`）不读属性**（求值驱动会把动画姿态当 rest → fcurve 累积漂移，CLAUDE.md 硬边界）。
- mcblend（BL→BB，2026-08-23）：pose bone 的 fcurve 值**天然是相对 rest 的 delta**（与 BB keyframe 语义一致），采样 frame_set(f) 后：
  - rotation：局部旋转 = `M_parent⁻¹ @ M_self`（pose 矩阵链，父 pose 同时作用在 parent/self 上相消 → delta 只含 bone 自身变化），'XZY' 欧拉 → BB 内部度 → `rotation_delta_near`（就近消 ±360° 缠绕）；
  - position：**父空间**位移——pose head 经 `M_parent⁻¹` 转父空间 → pivot，rest 用父空间 `rest_pivot_local`（rel 矩阵平移列）比差。**绝对 head 差在父旋转时把父造成的世界位移当子自身移动 → 子 cube 飘移（2026-08-23 用户实测修复）**；
  - scale：`pb.scale` 相对 rest(1)，swap 内部序。
  - rest 直接用静态值（matrix_local/head_local，与几何反推同源），**无需 frame_set 采样**。

#### F3.3 插值映射 [已实现（双体系，2026-08-23）]

| Blender | Blockbench |
|---|---|
| LINEAR | linear |
| CONSTANT | step |
| BEZIER | catmullrom（视觉近似，非精确贝塞尔；BB 导出 bezier 会被烘焙成密集采样点，03 §7.1） |
| —（BB→BL）| 密集关键帧 + linear/catmullrom 原样导入（搁置：2026-08-24 实现休眠，拉取暂不导入） |

- `max_data_points:2` 的 pre/post 双值（bezier/catmullrom 进出值，03 §1.2）在 Blender 侧无需表达（BEZIER 控制柄天然双值）；**反向导入**（BB bezier → BL BEZIER）可选：读 `bezier_left/right_time/value` 映射控制柄，或按烘焙关键帧导入为 linear（现状）。

#### F3.4 时间模式与播放范围 [已实现（双体系，2026-08-23）]

- 帧号模式：`frame = scene.frame_start + time×fps`（03 §10.3）；时间换算模式：首帧归一化到 0。
- animation length 跟随播放范围 `(frame_end−frame_start)/fps`（CLAUDE.md 硬边界）；**不做 keyframe 帧号裁剪**（默认 frame_start=1 会吞帧 0）。
- 播放范围变化 = 绑定结构变化（`_anim_binding` 含 frame_start/end）→ 强制重算。

#### F3.5 loop 三态 [已实现（双体系，2026-08-23；hold 全链路 2026-09-06）]

- `once → loop:false`；`loop → loop:true / action.use_cyclic=True`；`hold → hold_on_last_frame`（03 §10.8）。
- 反向：**hold 三态端到端 [已实现（S2，2026-09-06）]**——协议/类型/schema loop 加 'hold'，BB snapshot `mapLoop` 直通不再压 once、applier `Animation` 原生三态，BL entry/action 镜像原样；Bedrock 层 hold→`hold_on_last_frame` 由 BB 负责。详见 `docs/specs/2026-09-06-blockblend-anim-s2s3-fidelity.md`。

#### F3.6 Molang 表达式 [已实现（纯数值）/ 表达式保留已落地（S3，2026-09-06）]

- 源码：keyframe 值是 Molang 表达式字符串（`query.anim_time` 等），纯数值是最简情形（03 §10.6）；`uniform` scale 三轴同值（03 §10.7）。
- 现状（S3 后）：数值帧照常 fcurve；**任一轴为表达式的关键帧整帧原样透传**——payload `expr` 载体 → BL action `blockblend_kf` sidecar（不建 fcurve、不求值），导出合并回 payload；**动画级 Molang 字段（anim_time_update/blend_weight/start_delay/loop_delay）** 随注册表 entry 原样回推。BL 侧不可见不可编辑（透明载体；删除 = 删整条动画或回 BB 改）。详见 `docs/specs/2026-09-06-blockblend-anim-s2s3-fidelity.md`。

#### F3.7 单关键帧/scale 压缩 [已实现]

- BB 导出压缩：单关键帧直接数组、scale 三轴相等压标量、step 前值 pre（03 §7.2）——BL 端导入需识别这些形态（单帧 = 常量通道、标量 = uniform）。
- 反向（BL→BB）：三轴相等 fcurve → uniform:true。

#### F3.8 四元数插值 [待做]

- 源码：`quaternion_interpolation` 开启时 slerp（03 §2.1）；`rotation_global` 转全局（03 §2.2）。
- 设计：BL 端 rotation_quaternion fcurve 存在时（Bone/Empty quaternion 通道），BB 侧对应 `quaternion_interpolation:true` + 欧拉采样（四元数 → BB 欧拉，注意 ZYX 顺序与 X 翻号）。低优先级。

#### F3.10 动画模式操作同步（BL Pose 预览）[已实现]（2026-08-23）

- 需求（用户决策 2026-08-23）：用 Blender Pose Mode 模拟 BB 动画模式的「摆动」——**旋转骨骼时 BB 也旋转（纯预览，不落 keyframe）**、**插帧时 BB 也插帧**（后者走 F3.1-3.5 的 fcurve → keyframe 同步）。
- 实现（BL→BB 单向，`POST /pose` 控制消息，协议版本不变）：
  - BL：watcher 识别 Pose Mode 的 ARMATURE 事件（`_is_pose_event`，mode==POSE 且 ARMATURE）→ 50ms 防抖 → `serialize_pose_preview`（当前帧全部已同步 bone 的 pose delta，**不依赖 action/keyframe**）→ `post_pose`（fire-and-forget，失败只记日志，同 /mode 语义）。
  - 时间基准：**BL 当前帧驱动**（用户决策）——`time = max(frame − frame_start, 0)/fps`（frame 模式），BB 端 `Timeline.time = time` 播放头跟随。
  - BB：`applier.applyPose`（校验 + 播放头 + 存 `externalPose`，resolveBone 过滤未同步 bone）+ 渲染钩子 `installPosePreviewHook`（挂全局 **`render_frame`** 事件每帧 `applyExternalPose` 覆盖 bone mesh = fix + 外部 delta；被下一帧 `showDefaultPose` 复位，预览瞬时、BL 持续发才持续显示）。**钩子选型（2026-08-23 源码核对修正）**：不是 patch `BoneAnimator.displayFrame`——JannisX11 源码确认 displayFrame 只作用于有 animator 的 bone、`Animator.preview` 只在播放时调用，两者都不覆盖「未插帧摆动」；`render_frame`（preview.js animate() 末尾）是唯一每帧必发的全局钩子。
- 边界：预览只在动画模式生效（BL POSE → BB animate 由 /mode 保证）；不插帧的 pose 移动不产生 keyframe 数据，从 BB 拉取不会带回垃圾关键帧。**真机验证完成（2026-08-23）**，修复链：① pose 矩阵必须从 evaluated depsgraph 读（`dg.id_eval_get(arm)`，`dg.objects.get` 不可靠 → 回退未求值 pose → 操作全 0）；② position delta 父空间（同 F3.2，转父骨子不飘）；③ 操作粒度——只发 delta 非 0 的 bone；④ **归零跟踪**——ESC/复位（全 0）时发归零值让 BB 恢复 rest（`_pose_last_sent` 记录上次发送集，连续全 0 不重复发，stop/unregister 清跟踪）；⑤ **float32 噪声阈值**——evaluated pose 与 rest 同值也有 ~1e-7 矩阵噪声，1e-9 绝对阈值把噪声当「变化」→ 空场景（BL 无内容）每个 ARMATURE 事件都发噪声 pose 预览 + 主同步回声刷屏；`_pose_delta_zero` 用相对 rest 的 1e-6（`_POSE_DELTA_EPS × max(1,|rest|)`），并配套三层防刷屏：纯 pose 事件不进主同步（无 Action/无 MESH/EMPTY 更新时）、`_on_pose_timer` 内容指纹幂等（`_last_pose_fp`）、同 fp 回声日志去重（`_last_echo_fp`）。
- 依赖：03 §2.2 `displayFrame`（fix 之上累加）、03 §2.3 `showDefaultPose`（每帧复位）——预览覆盖语义与源码对齐。
- **帧变化同步当前帧姿态（2026-08-24，F3.10 扩展）**：拖时间轴/播放（`frame_set`）**不触发 depsgraph**（CLAUDE.md 硬边界）→ 只同步操作骨骼时 BB 停在旧帧姿态。watcher 注册 `frame_change_post` handler（`_on_frame_change`）：帧变化时若动画模式（BL POSE）**节流**（50ms `_FRAME_POSE_MIN_INTERVAL`）发送当前帧姿态（BB 播放头跟随 + pose 预览）。**节流而非防抖**：播放中每帧触发，防抖会等播放结束才发（播放中不跟随）。**帧轮询兜底（`_on_frame_poll`，100ms）**：部分 Blender 版本/时间轴拖动（scrub）不触发 `frame_change_post` → 常驻轮询检测 `frame_current`，帧稳定（200ms）后触发一次（拖动完成/跳帧）。操作骨骼（depsgraph 防抖 `_on_pose_timer`）与帧变化（handler 节流 + 轮询稳定）共用 `_send_pose_preview`（序列化 + 内容指纹幂等 + POST /pose）。register/unregister 对称挂卸。headless Blender 5.1 验证：frame_set 触发 handler + 动画模式链路（serialize → POST）。

#### F3.9 动画控制器（state machine）[不做]

- `AnimationController` + 状态机（03 §8）是 Bedrock 实体行为层（molang 条件转移），与 Blender 动画模型（fcurve/action）不对应，排除。

---

### D4 UV 同步（04-uv）

**源码事实**：`face.uv=[u0,v0,u1,v1]` 纹素单位、左上原点、v 向下、镜像靠 `u0>u1`/`v0>v1`（04 §1）；GPU/Blender v 向上（`1-v/H`，04 §1、§8）；box_uv 十字布局由 `uv_offset+mirror_uv` 推导（04 §6.1）；面 rotation 0/90/180/270（04 §3）；MeshFace per-vertex UV（04 §4）；换算分母 `Project.getUVWidth/Height` 或 `texture.uv_width/height`（04 §8）。

#### F4.1 正向（BL→BB）UV 提取 [已实现]

- 旧体系：面靠**局部法线**定位（`face_from_local_normal`，与面序无关）、角点靠 BB 空间极值位定位、矩形与 rotation 由 `solve_face_uv` 反解；非严格盒子（面数≠6 或非法线）发 `uv:null`（「别碰」语义，防污染 BB 已展 UV，CLAUDE.md 硬边界）。
- **已实现（2026-09-20）**：serialize_mc 对 mcblend/armature 严格 cube 从当前 `mesh.uv_layers.active` + `blockblend_bb.texture_size` 反推六面 `face.uv/rotation`，复用 `mcimport.CubePolygons` 的面循环序。缺尺寸、非盒子或扭曲 UV 时返回 `uv:null`，接收端保留 BB 原面数据；旧导入存值仅作安全回退。
- 依据：04 §8 换算公式 `umin=min(u0,u1)/W; vmax=1−min(v0,v1)/H`（v 翻转归一化）；04 §5 UV↔3D 映射表（面 UV 轴对应）。

面级纹理：SyncPayload 的 `CubeFaceUV.texture` 可选地携带纹理名。Blockbench
端从 `face.texture` 输出；Blender 端仅在对象存在多个材质槽时写入对应 polygon，
单材质对象省略该字段，从而保留 Blockbench 原有的面级贴图。

#### F4.2 反向（BB→BL）UV 还原 [已实现]

- 拉取/JSON 导入：`face.uv` → 每面 UV 层（v 翻转 + `/W,/H` 归一化）；无纹理 cube 也发显式 UV（默认 box UV 兜底，与 .bbmodel 显式存 face.uv 同构，06 §6）。
- 材质节点：有纹理 cube 建 Image Texture + Closest（最近邻，05 §2.2 NearestFilter 对应）。

#### F4.3 box_uv 重建 [待做]

- 源码：box_uv cube 六面 UV 不存储，靠十字布局推导（04 §6.1 公式：east/west/up/down/south/north 布局 + `mirror_uv` 交换 east/west + `uv_offset` 平移）。
- 设计（[待做]）：拉取时按十字布局**重建六面 UV 再写 UV 层**（与「同步到 Blender」和「导入 .bbmodel」一致——BB 对同一模型两条路径输出相同）；BL→BB 方向：Blender 无法表达 box_uv 参数 → 展开成 per-face UV 推回（BB 端 box_uv 属性会退化为 per-face，视觉一致，参数化丢失是已接受限制）。

#### F4.4 UV rotation 表示规范化 [已实现]

- 源码：rotation 180° 与「u0↔u1、v0↔v1 对调」产生相同 UV（04 §9.3 mirrorX/Y swap + §10.8 二义性）。
- 设计（已实现）：反向提取时规范化取**未翻转矩形**（BB 自身 UV 编辑器输出形态），否则每次 round-trip 改写 → 指纹抖动触发多余推送；真正镜像面（无未翻转解）回退首候选（CLAUDE.md 硬边界）。

#### F4.5 per-face 贴图差异 [已实现]

- BB 六面可各贴不同纹理（04 §2 `face.texture` 每面独立）；Blender 一个对象只有一个材质名。
- 现状：BL→BB `applyCubeFaces` 支持面级 `texture` 字段；缺字段时**只在面原本无纹理时指派**（不抹掉 BB 手工维护的每面贴图）。BB→BL 导入按面建立多个 Blender 材质槽；单材质 cube 仍按兼容策略保留 BB 面纹理。

#### F4.6 纹理尺寸记录 [已实现]

- `blockblend_texture_size` 对象属性：BB 只发纹理名不发位图时记录 UV 尺寸分母（05 §9.2、04 §8），避免 round-trip 丢 UV；用户指定贴图时优先读图像实际尺寸。
- `blockblend_inflate` 同理（Bedrock 概念无原生载体）。

---

### D5 纹理同步（05-texture）

**源码事实**：像素存 canvas（RGBA8），`face.texture = Texture.uuid` 字符串（bbmodel 编译时数组索引，05 §3、06 §6）；flipbook = 多帧纵向堆叠，`frameCount = ceil((uvW/uvH)/ratio − 0.05)`、`display_height = height/frameCount`（05 §2.3）；图层合成后位图（05 §4）；TextureGroup PBR 四通道 → `texture_set.json`（05 §5）；加载优先级 relative_path → path → source(data:)（05 §7）。

#### F5.1 位图传输（BB→BL）[已实现]

- payload `textures`（PNG base64，05 §2.2 `getDataURL`）→ BL 端 `images.load` + pack() 内嵌 → 按纹理名赋 Image Texture 节点（Blender 5.x 无 PIL，写临时 PNG）。
- 位图缺失回退用户手动指定；`texture` 查不到同名纹理保持原纹理不动（`uv:null` 别碰语义同构，05 §9.5）。
- BL→BB 方向**不发位图**（Blender 图像 → PNG 传输是 [待做]，低优先级）。

#### F5.2 纹理身份映射 [已实现]

- 两端用纹理**名**做槽名（05 §9.1）；BB 内部 uuid ↔ 名称映射在 snapshot 层完成；bbmodel 编译态索引（06 §6）仅在文件 IO 路径出现，同步协议统一用名称。
- 合并导入时做 uuid 重映射与 UV 尺寸换算（06 §8.7）。

#### F5.3 flipbook 动画纹理 [待做]

- 源码：帧纵向堆叠、`frame_order_type`（loop/backwards/back_and_forth/custom）、fps/frame_time/frame_interpolate、mcmeta 生成（05 §2.3、§6）。
- 设计（[待做]）：BB→BL 拆帧（display_height 切片 → Blender 图像序列/帧偏移 UV）或整张 PNG + `blockblend_flipbook` 元数据（frameCount/fps/order）；BL→BB 暂按整张位图。mcmeta 生成（`animation:{frametime, interpolate}`）属 .bbmodel 导出路径，同步协议不做。

#### F5.4 图层与材质组 [待做]

- 图层：`layers_enabled` 纹理的位图已是合成结果（05 §9.6），同步无需传图层参数——只需保证 snapshot 用 `getDataURL` 取合成位图。
- TextureGroup PBR（color/normal/mer/specular → texture_set.json）：Blender 侧 Principled BSDF 可承载，但协议/UI 扩展成本高，[待做] 远期。

#### F5.5 纹理编辑检测（BL→BB）[迁移中]

- 旧体系已实现（材质/图像节点变化 → `_cube_geom_sig` 含纹理 → 重建）；serialize_mc 读存值 texture，Blender 里换材质暂不同步——需从材质槽/节点反向提取纹理名（与 F4.1 迁移同步做）。

---

### D6 文件格式与 IO（06-file-format）

**源码事实**：bbmodel 5.0 schema（meta/elements/groups/outliner/textures/animations/...，06 §6）；解析顺序 textures → elements → groups → outliner（06 §5.2）；`face.texture` 编译态数组索引（06 §6）；版本迁移 `processCompatibility`（06 §7）；LZUTF8 压缩 `<lz>`（06 §4.4）。

#### F6.1 快照 = bbmodel 子集投影 [已实现]

- GET /snapshot 返回 bones/cubes/animations/textures = `Project.elements/groups/animations/textures` 的 getSaveCopy 投影（01 §8 三层投影），按 id 反查 uuid。
- 设计依据：快照与「导入 .bbmodel 文件」共享 jsonimport 构建（README：同一模型两条路径输出一致）——**快照语义 = 内存态 bbmodel**。

#### F6.2 离线 JSON 导入 [已实现]

- `.bbmodel` / Bedrock geometry json → 与拉取同一 `jsonimport.import_geometry`（modal 分块 + 撤销）；不连 BB、不写 id 属性（纯离线对照）。
- 依据：bbmodel schema 字段级读取（06 §6）+ `processCompatibility` 旧版迁移逻辑（06 §7）在 loader 层实现（旧版字段 `cubes`→`elements`、`geometry_name`→`model_identifier` 等别名）。

#### F6.3 格式能力随快照传输 [已实现]（2026-08-23）

- 见 F2.6：payload 头带 `centered_grid`（最小集，`model_format` 不传——BL 只消费坐标语义），BL 端按格式统一坐标约定。格式切换（BB 端 convertTo，02 §7）会批量改写坐标——快照 diff 需容忍整批「更新」（一次全量对账而非增量误判）。

#### F6.4 版本兼容 [待做]

- bbmodel 4.x 迁移（rotation z 翻转、animation invertMolang，06 §7）在 BL 端 loader 实现（离线导入已覆盖主要别名）；同步协议版本协商（当前 v3）保持不变，新增字段一律可选（旧端忽略）。

---

### D7 预览与显示（07-preview-display）

**源码事实**：单全局场景多 Preview 视口（07 §2）；DisplaySlot（rotation/translation/scale/rotation_pivot/scale_pivot/mirror/fit_to_frame，方块单位 ×16）驱动 `display_base` TRS（07 §7.1-7.3）；display_presets 五类槽位（item/block/handheld/rod/armor_stand，07 §7.4）；view_mode 八种（07 §3.3）。

#### F7.1 DisplaySlot 同步 [不做]

- 理由：DisplaySlot 是**展示层**（物品栏/手持/地面槽位，07 §7.4），与 Blender 建模场景（物体在场景中的变换）语义不同层；Blender 有自己完整的渲染/展示体系，槽位无对应物。同步 DisplaySlot 会引入「展示变换」与「建模变换」的层级冲突（display_base 包在 model_3d 外，07 §7.2）。
- 若未来需要（导出 Bedrock 物品模型时），应在 .bbmodel/JSON 导出路径做，不在双向同步协议做。

#### F7.2 相机/视口/视图模式 [不做]

- 各软件自有视口体系（07 §2 每 Preview 独立相机）；同步无意义。

#### F7.3 参考渲染语义的利用 [已实现]

- `generateModelFromProject`（07 §8）证明 preview_scenes 的 cube 描述与项目 Cube 字段语义一致——snapshot 直接搬字段即可，无需额外换算。这一点已隐含在现有实现（快照 = getSaveCopy 投影）。

---

### D8 网格建模同步（08-mesh）

**源码事实**：Mesh 顶点 `vertices[vkey]=[x,y,z]`（**本地坐标、相对 origin**）、面 `faces[fkey]={vertices, uv:{vkey:[u,v]}, texture}`、seams `{edge:'join'|'divide'}`（08 §2.1）；vkey=bbuid(4)/fkey=bbuid(8) 随机串（08 §2.1）；索引网格 + 单一 UV（拆 UV 必须拆顶点，08 §2.2）；`getSortedVertices` 凸序保存（08 §3）；shading flat/smooth（08 §8）；权重存 `ArmatureBone.vertex_weights`，key = `mesh.uuid[:6]+':'+vkey`（08 §6.1），导出取前 4 骨骼归一化（08 §6.4）。

#### F8.1 Mesh 对象同步 [待做]（新一期核心）

- 协议扩展 mesh 类型：`{id, name, origin, rotation, shading, vertices:[{key, pos}], faces:[{vertices:[key], uv:{key:[u,v]}, texture}], seams}`（08 §2.1 序列化结构直接投影，06 §6 mesh schema）。
- 构建：BB→BL 建 Mesh 对象（每面 UV 层、shading → 平滑/平面着色、seams → UV 岛）；BL→BB 从网格拓扑提取（顶点/面/UV 层 → Mesh 结构）。
- **顶点 key 重映射**（设计要点）：随机 key 无语义（08 §9.4），跨端必须按坐标/拓扑指纹映射（Blender 顶点索引 ↔ BB vkey 会话映射表，或拉取时透传、编辑时按位置匹配）。
- 单一 UV 约束（08 §2.2）：Blender 有 UV seam 时导出必须**拆顶点**（同位置多 UV 顶点 → 多个 vkey）；BB 天然无 seam。

#### F8.2 面顶点数与法线 [待做]

- 渲染只处理 3/4 边面（08 §9.9）；Blender n-gon 导入先三角化/四边化；面法线 = 顶点序叉积（08 §8），BB 侧 `getSortedVertices` 凸序保证方向稳定——**导入/导出都按凸序规范化**，法线方向由端点序决定。

#### F8.3 顶点权重同步 [待做]

- BB `ArmatureBone.vertex_weights`（`mesh.uuid[:6]+':'+vkey` → 0~1）↔ Blender vertex groups（骨骼名 = 组名）；导出前 4 骨骼归一化（08 §6.4）——Blender 侧即 vertex group 权重（4 组上限是引擎约束，Blender 不限，同步按前 4 归一化契约写回）。
- 需要 armature_rig 格式支持（01 §7.3 ArmatureBone 是 OutlinerElement）；当前同步基于 bone_rig Group——**mesh + 权重同步需 armature 对象支持**（拉取建 armature 已有，Blender 端权重编辑 → BB 端 ArmatureBone 权重）。

#### F8.4 Mesh 岛分解 [待做（工具功能）]

- 已知限制：一个 Blender mesh 对象 = 一个 cube（现状取包围盒）。设计：检测多 UV 岛/分离部件时提示按 P 拆分（08 §2.1 seams/`getUVIsland` 语义），或提供「按岛拆分成对象」算子（拉取后自动按岛拆分可选）。

#### F8.5 convert_to_mesh 路径 [已实现（拉取导入按 mesh 构建）/ 待做（cube→mesh 反推）]

- BB cube → BL 网格按 8 角点 + 每面 4 UV 展开（08 §7 同式）；BL mesh 盒子 → BB cube 已有（包围盒 + 法线定位面）；BL mesh 非盒子 → 待做（F8.1）。

---

### D9 编辑基础设施与一致性（09-edit-infra）

**源码事实**：Undo before/post 双快照 + `save.load` 差分重放（09 §2.3）；EditSession 把快照当同步单元（09 §3）；`finished_edit` 事件带 aspects（09 §8）；`moveOutlinerSelectionTo` 重挂补偿（09 §6.2）；剪贴板新 uuid + old→new 映射（09 §7）。

#### F9.1 编辑触发 [已实现]

- BL 侧：depsgraph_update_post + 防抖（操作完成粒度）；可见性/模式无 depsgraph 事件 → 常驻轮询（250ms，CLAUDE.md 硬边界）。BB 侧：不再自动推回（2026-08-18 决策），手动拉取为唯一反向通道。

#### F9.2 基线/回声/并发 [已实现]

- BL `_sent_fps`/`_outgoing_fp`/ack 基线 + `_apply_epoch`；BB `sentFps`/`applyEpoch`/`mergeAckedObjects`/`pushBaseline`；增量 `deleted` 字段存在 = 增量语义（不做差集）；epoch 作废在途发送（09 §2 快照机制 + CLAUDE.md 硬边界）。
- 设计依据：Blockbench 的 undo/EditSession 证明「快照 + 差分」是可行的同步单元（09 §3）；插件用全量快照 + 按 id diff 更简单直接（09 §9.1）。

#### F9.3 冲突提示 [待做]

- 现状 LWW 无提示（README 已知限制）。
- 设计（[待做]）：BL 端 ack 时比对「对端基线 vs 本地未推送编辑」的重叠对象集合（`mergeAcked` 已有按 payload upsert 的粒度），重叠 = 冲突候选 → 面板提示「对象 X 与对端冲突，以 Y 为准」（不改仲裁语义，只加可见性）。

#### F9.4 Undo 整合 [已实现]

- BB 端整次 diff 合并单条 Undo（09 §2.2 `finishEdit`）；BL 端导入 modal 单步撤销（`bl_options={'REGISTER','UNDO'}`，禁止 modal 内手动 `ed.undo_push`——CLAUDE.md 硬边界）。

#### F9.5 双向实时恢复（可选远期）[不做（当前）/ 备选]

- 若未来恢复 BB→BL 自动推送：复用 EditSession 思想（09 §3 把 before/post 快照序列化为最小传输单元）+ 方向感知终止（BB apply 后重置 pushBaseline 防回声）。当前手动拉取已消除回声死循环，恢复实时需先解决冲突仲裁（LWW 在双向实时下会周期性互覆）。

---

## 4. 协议扩展设计

现状 v3（`protocol/schema.json`）：`bones/cubes/animations/textures/deleted` + `POST /sync`（BL→BB）、`GET /snapshot`（BB→BL）、`POST /mode`（控制消息）。

**扩展原则**：新增字段一律可选；旧端忽略未知字段（server 对未知字段不报错）；`version` 仅在结构性破坏时递增。

| 版本 | 新增 | 对应功能 | 状态 |
|---|---|---|---|
| v3 | textures（PNG base64） | F5.1 | [已实现] |
| v4 | payload 头 `centered_grid` | F2.6/F6.3 | [已实现]（2026-08-23） |
| v4 | mesh 对象类型（vertices/faces/uv/seams/shading） | F8.1 | [待做] |
| v4 | cube per-face texture（六面各材质名） | F4.5 | [已实现] |
| v3 可选字段（2026-09-06 已落） | keyframe `post`/`expr`、animation `loop:'hold'` + 4 Molang 字段 | F3.5/3.6/S2-S3 | [已实现] |
| v4 | animation 扩展：`uniform`/`quaternion_interpolation`/`rotation_global`（uniform 已定不传输——BB 自愈等价近似） | F3.8 | [待做] |
| v5 | 权重（mesh 级 vertex_weights 或 armature 级） | F8.3 | [待做] |
| v5 | flipbook 元数据（frameCount/fps/order） | F5.3 | [待做] |

**兼容约束**：BL 端按协议版本协商（`version` 只升不降）；BB 端对未知类型对象（如 mesh）在旧 BL 端收到时跳过（F1.2 同构）。

---

## 5. 分期路线与验收

### P0（已交付，2026-07-31 ~ 08-22）
BL→BB 实时几何 + 动画（旧体系）+ BB→BL 手动拉取 + mcblend 导入 + 位图 + 模式跟随 + 分块导入。
验收：README「验证状态」各段（自动化 Python 310/TS 89 + headless 真机 round-trip 0 差异）。

### P1（当前：mcblend 迁移收尾）[迁移中]
- D3 动画 BL→BB 已交付（2026-08-23：serialize_mc 输出 pose bone keyframe delta、懒算、插值/时间/loop 双体系一致）；**BB→BL 拉取动画导入（jsonimport 建 action/fcurve）[搁置]（2026-08-24 实现休眠，拉取暂不导入）**。
- D4/D5：UV/材质/可见性编辑检测（F4.1/F5.5）——serialize_mc 从 Blender 当前状态反推 UV/纹理/隐藏。
- 端到端 round-trip 自动测试（拉取 → 编辑 → 推回 → 快照对比）。
验收：拉取导入的 armature 模型在 Blender 中改 pose/UV/材质/隐藏 → 推回 BB 数值与手工编辑一致；round-trip 测试覆盖 5 种旋转 + 嵌套 + 镜像 + inflate。

### P2：Mesh 同步（D8）
- 协议 v4 mesh 类型 + 构建/提取 + 顶点 key 映射 + seams + shading。
- 验收：BB mesh 对象 ↔ Blender 网格双向；UV seam 拆顶点 round-trip 视觉一致；n-gon 安全导入。

### P3：纹理增强（D5）
- flipbook 拆帧/元数据、per-face 材质传输、box_uv 重建（F4.3）。~~格式能力随快照~~（已交付：F2.6/F6.3，2026-08-23——Java 0..16 与 Bedrock −8..8 工程拉取坐标已统一居中）。
- 验收：flipbook 纹理在 Blender 中按帧序播放；六面贴图 round-trip 不丢。

### P4：一致性与工具
- 冲突提示（F9.3）、按岛拆分算子（F8.4）、权重同步（F8.3，需 armature_rig 支持评估）。
- 验收：冲突场景面板提示准确；拆分算子与 BB `getUVIsland` 语义一致。

### 明确不做（防御范围蔓延）
- DisplaySlot/相机/视图模式同步（D7）。
- 动画控制器状态机（F3.9）、multi-file scope（F1.5）、NLA 多轨道展开（README 已知限制）。
- Molang 全语法求值（F3.6 只保证纯数值 + 表达式原样保留）。

---

## 6. 风险与依赖

| 风险 | 说明 | 缓解 |
|---|---|---|
| mesh 顶点 key 漂移 | BB 随机 vkey（08 §2.1）无法跨端持久，编辑后按位置匹配会歧义 | 拉取时透传 key + BL 端维护 key↔顶点映射表；拓扑变化时按几何指纹重映射 |
| 双向实时回声 | LWW 仲裁下自动推回会周期性互覆（F9.5） | 维持手动拉取；恢复实时前先做冲突检测 |
| 格式能力差异 | centered_grid/rotate_cubes 影响坐标语义（F2.6） | 格式能力随快照传输，BL 端统一约定，禁止链路二次偏移 |
| armature_rig 权重 | 权重存 ArmatureBone（01 §7.3），当前 bone_rig Group 体系无权重 | P4 前评估 armature 对象在同步中的完整支持（拉取已建 armature，双向权重需协议 v5） |
| 动画迁移破坏旧体系 | 旧 Empty 体系动画已交付，mcblend 迁移不能回退 | 双体系并存期以格式/场景识别（armature 场景走 serialize_mc）；迁移完成后旧体系代码标注弃用 |
