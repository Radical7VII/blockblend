# BlockBlend — Agent 工作须知

Blender → Blockbench 实时几何同步。Blender add-on（Python）+ Blockbench plugin（TypeScript），HTTP JSON 协议，端口 32456。

**同步架构（2026-08-18 用户决策）**：**BL→BB 实时**（depsgraph 监听 → 防抖 → POST /sync）+ **BB→BL 手动**（Blender 点「同步到 Blender」→ GET /snapshot 拉取合并）。BB 端**不再自动推回**（finished_edit/load_project/new_project 监听器已移除）——消除双向回声死循环。receiver.py 不再启动（`__init__.py` register 已去掉 `receiver.start`），手动拉取走 `client.get_snapshot`。

## 硬边界（违反就是 bug）

- **Blender 端访问 bpy 数据必须在主线程**。序列化在主线程完成后，纯 dict 交子线程发送。`watcher.py`。
- **`bpy.types.Object` 没有 `.uuid`**。**旧 serializer 体系**（apply_snapshot，拉取不再使用）：id 由插件自动生成 uuid 写回 `blockblend_id`（随 .blend 持久），序列化仅当空才写。`serializer._obj_id`。**mcblend 体系（serialize_mc，2026-08-19 起现役）不写对象属性**：id = 拉取透传的存值 id（`blockblend_bb.id`）或按名字哈希 `_stable_id(name, prefix)`；`Scene.blockblend_id` 仍是场景级稳定 id。
- **导入（拉取/JSON）必须分块、不许一次性占死主进程（2026-08-21）**：`jsonimport.GeometryImport` 是唯一导入入口——`step(n)` 每块处理 ≤ n 个工作项（bone/cube/parent/rotation/edit_bone/keep_transform），modal 算子（`ui._ChunkedImportMixin`）timer 驱动分块；网络拉取/文件解析在后台线程（纯 IO，不碰 bpy）。**ESC 取消走 `runner.cancel()` 清理已建对象**；完成时靠算子 `bl_options={'REGISTER','UNDO'}` 自动推单步撤销（**禁止在 modal 内手动 `ed.undo_push`**——实测损坏撤销栈 "Scene removed"）。导入期间必须 `watcher.suspend()`（分块 flush 持续触发 depsgraph，不挂起会把半成品场景推给 BB；`ack_fingerprint(payload, force=True)` 在 resume 前调用）。
- **`view_layer.update()` 阶段级批量语义（2026-08-21 重构，已 headless 逐对象验证等价）**：keep-transform 下 parenting 不改父矩阵（parentinv 抵消），所以**单次 flush 后批量算 parentinv 与逐对象 flush 读到相同值**——导入全程只需 3 次 flush（建完对象后 / armature 建 edit_bones 前 / 重挂后校正前），937 cube 导入 53.7s → 1.06s。改构建顺序前先跑 headless 新旧对比（`GeometryImport` 分块数与结果无关）。
- **`__init__.py` 子模块 import 必须延迟到 `register()` 内部**。顶层 import 拉 bpy，破坏离线 pytest。
- **Blockbench Cube 更新必须 `cube.extend({...})` + `Canvas.updateAll()`**。逐属性赋值不触发 mesh 重建。
- **AddonPreferences 属性必须类内注解声明**（`port: bpy.props.IntProperty(...)`），运行时赋值读回 `_PropertyDeferred` 不生效。低频设置（端口/缩放/防抖）在 Preferences，面板只留高频控件。
- **坐标映射翻 X**（用户 2026-08-04 决策，保定向预览一致）：位置/向量 `[-x, z, y]`；旋转 `(-rad(rx), rad(rz), rad(ry))`，`rotation_mode='XZY'`；size 不翻号。**写 `rotation_euler` 前必须先设 `rotation_mode='XZY'`**（复用路径漏设 → 分量数值对但视觉错乱）。推导见 reverse-sync spec §5、§10.12。
- **pivot 恒为模型坐标（未旋转绝对，相对模型根）**。Blender 端用**标准 parent**（非 keep-transform）：location = 模型坐标差，子随父移动/旋转（与 BB 一致）。序列化发模型坐标（`_model_position` 递归），**不发世界位置**（父旋转下 BB 沿局部轴移）。见 `serializer._model_position` / reverse-sync spec §10.11。
- **serialize_mc 编辑检测（2026-08-21，mcblend 体系）**：mcblend 场景 BL→BB 从 Blender 当前状态反推 BB 值（不再只读 jsonimport 存值）——`obj.location`（BONE 空间，相对 bone head）→ cube pivot（`(−x·16, z·16, y·16)`，**相对 bone** 的局部坐标，与 jsonimport `_mc_vec` 互逆）；`obj.rotation_euler` → cube rotation（`(−deg X, deg Z, deg Y)`，**依赖 jsonimport 建的 cube `rotation_mode='XZY'`**——非 XZY 回退存值）；8 顶点 × obj.scale → size/origin（范围每轴 −2·inflate 扣除，负号沿用存值）；`bone.head_local` → bone pivot（绝对模型坐标）；**bone rotation = 父矩阵逆左乘自身（`M_parent⁻¹ @ M_self`）的 'XZY' 欧拉**——BB 端 bone rotation 是**相对父的局部**，直接用 `matrix_local`（世界）反推会让父转 θ、子继承 θ 又被写 θ → 父子叠加持续弯曲（2026-08-21 用户实测「left arm z-18，left fore arm 也被设 z-18」）。**bone/cube id 沿拉取 payload 透传**（loader→jsonimport 存 `id`，serialize_mc 优先读存值 id，缺省按名 hash）。**payload 里所有引用字段都用 id：`bone.parent` 和 `cube.bone` 都是父 bone id**（用名字会让 BB 端 `resolveBone` miss → 全挂 outliner 根，bone 层级平、cube 摘挂 root——`bone.parent` 漏修 2026-08-21 用户实测「所有 bone 到最顶层」）。改 jsonimport 构建数学/坐标翻转必须同步反推公式（`tests/test_serialize_mc.py` round-trip 全等兜底）。
- **serialize_mc 反推 cube pivot 必须补偿 jsonimport 校正残留（2026-08-22 修）**：jsonimport 的 keep-transform + 校正会让 cube 的 BONE 空间 location 里残留 −tail（bone-local Y，恒 −`jsonimport.BONE_TAIL_LENGTH`=0.3）。直接 `_pivot_from_bl(o.location)` 会把 pivot/origin 整体带偏 −0.3×16 = −4.8px（BB 内部 Z）——拉取进 Blender 视觉正常（world 被校正回正确位），只有 BL→BB 反推暴露。反推前必须 `loc[1] + BONE_TAIL_LENGTH`。**校正实现（2026-08-23 改，用户「肩膀偏移」实测）**：`_P_CORRECT` 直接改 **BONE 空间 location**（`obj.location = (x, y − BONE_TAIL_LENGTH, z)`）——旧实现世界平移 `T(head−tail) @ matrix_world` 经 BONE parent 的 R⁻¹ 映射回 local 时引入 **R 依赖误差**：带 X/Z 旋转的父 bone 反推 pivot 偏（X30 实测 (0,−2.4,16.64) vs 期望 (0,0,16)；Y 旋转是特例——绕 Y 转不影响 bone 局部 Y 轴，旧测试只覆盖了它）。**改 `nb.tail`/骨骼长度必须同步 jsonimport 常量与 serialize_mc 补偿两处**；`tests/test_serialize_mc.py` 的 `_build_cube` 已模拟该残留（去掉会掩盖真机 bug）。
- **cube 的 origin/pivot/size 同样是模型坐标（2026-08-18 用户实测定论）**：snapshot.ts 发 `c.from/to/c.origin` 无烘焙（BB 内部值，实测含 bone 位置）。02fac80「cube 局部坐标序列化」方案用户实测 BB 错位已两次回退——**性能优化不得改坐标语义**（局部方案省 cube 重算，但 BB 端把局部当模型 → 双重偏移）。importer `pivots[c] = payload pivot` 直接映射（parenting 转父局部），**绝不加 bone 偏移**（加了双重 → BL cube 错位、empty 对）。测试 `test_child_cube_pivot_is_world_absolute`。
- **centered_grid 三处必须同步（F2.6，2026-08-23）**：BB→BL payload 头 `centered_grid=false`（Java block/item，角点原点 0..16）时——loader `_center_offset` 对 cube origin/pivot + bone pivot 的 **X/Z −8** 居中（内部域、flip 前）→ jsonimport 建 armature 写 `blockblend_centered_grid=False` → serialize_mc 反推 `_pivot_from_bl(loc, centered_grid)` 对称 **X/Z +8**（origin 随 pivot 公式自动跟随）。改任何一处必须同步其余两处，否则「拉取 Java 工程 → 编辑 → 推回」每轮整体偏移 8px 持续往返。**Y 轴不参与**（垂直轴与水平居中无关）。bbmodel 离线路径按 `meta.model_format`（仅 `java_block`/`java_item` 非居中）同式；未知格式保守不偏移。
- **镜像 cube 负号丢失（2026-08-18 修）**：Blender dimensions 恒正，负 size（BB 镜像）重建后符号丢失 → 推回 BB 盒子翻转（cat 24 cube 渲染错位 2.8-3.8px）。importer 记 `blockblend_mirror`（每轴 ±1）→ 序列化恢复 size 负号 + `cube_origin_from_bbox` 负轴取 max 角（from 角在最大端，非镜像取 min）+ `_obj_sig` 含 mirror（防 cube 输出缓存复用旧值）。用户自建对象无属性 → 默认全 +1 不翻转，安全。
- **父 Empty scale 必须烘进子几何（BB bone 无 scale 字段）**：`_apply_rot_inv` 只反旋转**不除缩放**（`matrix.decompose()` 取旋转四元数逆）。BL 标准 parent 下子世界位置 = 父世界 + S_parent·R·p_local，缩放 empty 时子**位置**随缩放移动；旧实现用完整逆矩阵左上 3x3（S⁻¹·R⁻¹）把父缩放消掉 → pivot 停在原地、只剩尺寸缩放，BB 里 cube 各自沿自己中心缩放（用户实测 2026-08-16 修）。size 走 `obj.dimensions`（已含父缩放），位置必须同口径。改 `_apply_rot_inv` 回退路径等于把 bug 请回来。
- **cube origin 从 bound_box 反推**（`coord.cube_origin_from_bbox`）。`pivot−size/2` 假设中心 pivot，非中心时双向乒乓永不收敛。`_obj_sig`/`_cube_geom_sig` 含角点签名防缓存 stale。见 reverse-sync spec §5.1。
- **`mcimport._mc_translate` 的 size 半偏移 X 必须取负**（`mc_vec` 翻 X `[-x,z,y]` 后，`+size/2` 不翻号会把 box 整体偏移 `+size_x`，forward 序列化的 origin X 比真实值偏一个宽度——BB 里所有带 uv 的 cube 错位，2026-08-16 修）。改动必须保证 box 从 `to_bl(origin−pivot)` 落到 `to_bl(origin+size−pivot)`（回归测试 `test_mc_translate_box_position_x_flip` 走纯函数 `_mc_translate_delta`）。只影响 `_rebuild_mesh_mc` 路径（带 uv + 正尺寸 + 无面旋转的 cube）；legacy 路径按角点直接 `to_bl_vec` 天然正确。
- **cube 复用重建比几何签名不比 dims**（`_cube_geom_sig` = origin/size/pivot/UV 面矩形/旋转/纹理的 str）。BB 移动 cube 盒子只改 from/to（源码 `moveElementsInSpace`），origin 变而 dims 不变 → 旧实现漏重建（Blender 不动）。UV/纹理变化同样触发重建。ID 属性禁嵌套 tuple，签名存 str。
- **局部变换必须左乘**（`ancestor⁻¹ @ obj`，即 R_parent⁻¹·R_child）。右乘是世界旋转差，父旋转下 BB 显示绕父局部轴。**scale 通道同样左乘**（`_local_matrix_scale`）。euler 链路：Blender `'XZY'` ↔ Three `'ZYX'`（互为倒序）+ 轴映射 `[-bx,bz,by]`。见 reverse-sync spec §10.12。
- **rest 检测用记录值不读属性**（`blockblend_rest_loc/rot`）。挂 action 的对象被求值驱动，读 `obj.location` 把动画姿态当 rest → fcurve 累积漂移。
- **增量同步不删动画**：BB 增量 payload 总带 `animations`，`_apply_animations` 的旧 action 差集删除只在全量执行；增量删动画走 `payload.deleted`。否则一次几何增量清掉全部动画。
- **增量动画 bone 查找回退场景**：增量 payload bones 只含变化对象，但动画全量序列化 → `_apply_animations` bone_objs miss 时回退 `_find_by_id`（全量模式不回退，避免命中删除竞态旧对象），否则纯动画编辑（bones 空）keyframe 全丢。
- **applier 索引节点不得访问 `Outliner.nodes` getter**（2026-08-16）：真实 Blockbench 里 `Outliner.nodes` 是 getter = `Project.groups.concat(Project.elements)`，无保护——非 Bedrock 工程（free/Generic/Image 等）下 `Project.groups`/`Project.elements` 不是数组 → `undefined.concat` 抛 "reading 'concat'" → 整个 apply 变 HTTP 500（放宽格式门禁后暴露，BL 端无限退避重试）。必须走 `applier.outlinerNodes()`（先校验两个属性都是数组，否则返回 null）→ 回退 `Outliner.root` 树遍历（collect 递归 children，覆盖全部层级）。注意 `Group.all`/`multi_selected`/`selected` 都有 `|| []` 保护，`Cube.all`/`OutlinerElement.all` 有可选链——只有 `Outliner.nodes` 裸 concat。
- **BL→BB apply（applier）与 BB→BL 序列化都不再要求 Bedrock**（2026-08-16）：只要求 **Outliner 就绪**（`Array.isArray(Outliner.root)`）。applier（`applier.ensureBedrock`）、序列化（serializeAll）、编辑触发（detectAndPush）三处都去掉了 `Format.id==='bedrock'` 门禁——apply 用 Blockbench 通用 outliner API（`new Group/Cube` + `addTo('root')` + `init`），非 Bedrock 工程（Generic 等）打开模型/开启同步即可连接 BB，无需先切格式。Outliner 未就绪才拒绝（此前 applier 要求 Bedrock，否则 addTo 抛 "reading 'add'" → HTTP 500；现已放宽）。
- **`requireNativeModule('net')` 仅 desktop 版**。web 版检测并提示。
- **动画 keyframe 帧号不做 scene.frame range 裁剪**：默认 frame_start=1 会吞掉帧 0（动画整个丢失）。播放范围只决定 length 与 time 偏移。
- **动画 length 跟随播放范围** `(frame_end−frame_start)/fps`。改范围后指纹须含 frame_start/end，watcher 要识别播放范围变化（scene id 是 type None 会被 MESH/EMPTY 过滤吞）。
- **keyframe 增删/编辑的 depsgraph 事件形态不确定**：旧记录说「只含 Action 数据块」，实测(Blender 4.4，经 handler)**改已有 keyframe 的 co、增删 keyframe(API 路径)只发挂动画对象的 EMPTY 事件、不发 Action**；算子路径可能发 Action。→ `_has_action_change` 必须同时认 **Action 数据块事件** 和 **挂 action 的 EMPTY/MESH 对象事件**（`animation_data.action` 非空），只认 Action 会漏 keyframe 编辑。不挂动画的 MESH/EMPTY 事件是纯几何，动画一定没变。
- **动画指纹懒算（2026-08-16，优化 A）**：几何编辑(移动不挂动画对象)不重算动画——watcher `_anim_dirty` 标记，仅 Action 事件/挂动画对象事件/播放范围变化/场景切换置 True；serializer `serialize_animations(anim_dirty=False)` 且绑定结构(`_anim_binding_from`：action id/name/use_cyclic/frame_range/绑定 bone_id/播放范围/time_mode/scale)没变时**直接复用 `_anim_last_result`，连 `_anim_fingerprint` 都不算**（不遍历 fcurve）。绑定结构变化(增删挂动画对象/换父/改播放范围)无 Action 事件，靠绑定指纹兜底。改判据/信号时必须保持「Action 事件 + 挂动画对象事件 + 绑定指纹」三重一致，否则懒算漏同步。
- **反向动画 keyframe 值是 rest delta**（BB 源码验证：showDefaultPose 复位后 `bone.rotation += kf值`）。Blender fcurve = rest + 映射(delta)，逐轴。见 reverse-sync spec §5.2。
- **mcblend pose bone 动画反推（F3，2026-08-23）**：serialize_mc 采样 frame_set(f) 后——rotation delta = `M_parent⁻¹ @ M_self`（pose 矩阵链，父 pose 同时作用在 parent/self 上相消 → 只含 bone 自身变化）的 'XZY' 欧拉 → 内部度 → `rotation_delta_near`；position delta = **父空间**位移（`M_parent⁻¹ @ pb.matrix` 平移 → pivot，rest 用父空间 `rest_pivot_local` = rel 矩阵平移列）——**绝对 head 差在父旋转时把父造成的世界位移当子自身移动 → 子 cube 飘移（2026-08-23 修）**；scale = `pb.scale` swap。**rest 用静态值（matrix_local/head_local，与几何同源），不 frame_set**；keyframe delta 相对 rest，与 BB 播放语义（showDefaultPose 复位后累加）一致。懒算：`_anim_dirty` + `_anim_binding`（action 头 + bone 通道集 + 播放范围/time_mode/scale/fps）——keyframe 编辑有 Action depsgraph 事件标脏，无 Action 事件的结构变化靠 binding 指纹。fcurve data_path 解析 `pose.bones["<名>"].rotation_euler/location/scale`，只输出已同步 bone（bone_id_by_name 命中）通道。**BB→BL 拉取动画导入（jsonimport 建 fcurve）未做**——拉取的 armature 模型暂不带动画。
- **动画模式操作同步（F3.10 pose 预览，2026-08-23）**：BL Pose Mode 移动/旋转骨骼（**不插帧**）→ `POST /pose` → BB 动画模式**纯预览**（不落 keyframe）。链路：watcher `_is_pose_event`（mode==POSE 且 ARMATURE 事件，不含 Edit Mode）→ 50ms 防抖 → `serialize_pose_preview`（当前帧全部已同步 bone 的 pose delta，不依赖 action）→ `post_pose`（fire-and-forget，同 /mode 控制消息语义）→ BB `applier.applyPose`（`Timeline.time = pose.time` BL 帧驱动 + 存 externalPose）+ `installPosePreviewHook`（挂全局 **`render_frame`** 事件每帧 applyExternalPose 覆盖 mesh = fix + 外部 delta，下一帧 showDefaultPose 复位；**不是** patch displayFrame——JannisX11 源码核对：displayFrame 只作用于有 animator 的 bone、Animator.preview 只播放时调用，两者都不覆盖「未插帧摆动」，render_frame 是唯一每帧必发钩子）。**采样三要点（2026-08-23 真机修复链）**：① pose 矩阵必须从 **evaluated depsgraph** 读（`dg.id_eval_get(arm)`，`dg.objects.get` 不可靠回退未求值 pose → 操作全 0）；② position delta 父空间（同 F3）；③ 操作粒度——只发 delta 非 0 的 bone（子 bone/cube 永不进 payload）。**归零跟踪（2026-08-23 修，ESC/复位）**：`_pose_last_sent` 记上次发送集——delta 全 0 但上次发过 → 发归零值（rotation/position 0、scale 1）让 BB 恢复 rest；连续全 0 不重复发；`stop`/`unregister` 调 `reset_pose_tracking()` 清跟踪。**改 `_is_pose_event` 判据必须同步 `serialize_pose_preview`/BB 端消费；pose 预览与插帧后的 keyframe 同步（F3.1-3.5）互补不冲突**——插帧走 /sync fcurve 采样，不插帧走 /pose。渲染钩子已真机验证。
- **pose 预览零值判定用 float32 噪声阈值（2026-08-23 修）**：evaluated pose 与 rest 同值也有 ~1e-7 矩阵噪声（实测 position 偏差 1.19e-07/1.60e-07/5.96e-08），旧 1e-9 绝对阈值把噪声当「变化」→ 空场景（BL 无内容）每个 ARMATURE 事件都发一次噪声 pose 预览 + 主同步回声日志刷屏。`serialize_mc._pose_delta_zero` 用**相对 rest 的 1e-6**（`_POSE_DELTA_EPS * max(1, |rest|)`，ulp 1.19e-7 的 ~8 倍余量），真实摆动（≥0.01 单位/度）不受影响。配套三层防刷屏：① watcher `_on_depsgraph_update` 纯 pose 事件（无 Action/无 MESH/EMPTY 更新）只 `_mark_pose_dirty` **不进主同步**（主序列化输出不读实时 pose，进了只会回声空转）；② `_on_pose_timer` 内容指纹幂等（`_last_pose_fp`，与主同步 `_last_acked_fp` 回声判定同构）；③ `_timer_callback` 同 fp 回声只记一次日志（`_last_echo_fp`）。改 pose 通道判定/日志时保持这层一致，否则空场景刷屏回归。
- **serialize_mc 的 bone 数据源：Edit Mode 读 edit_bones（2026-08-23 修，用户「编辑模式操作无效」实测）**：Edit Mode 移动/旋转骨骼在 `edit_bones` 层，**未提交到 data bones**——读 data bones 拿旧值 → 序列化输出不变 → 指纹不变 → 「回声跳过」→ BB 无反应。`_bones_of(arm)` 在 `bpy.context.mode == 'EDIT_ARMATURE'` 时返回 edit_bones（`head`/`matrix` 与 data bone 的 `head_local`/`matrix_local` 同构，均 armature 空间；`_head`/`_matrix` 兼容两者）。改 bone 反推读取路径时必须经 `_bones_of`/`_head`/`_matrix`，直接遍历 `arm.data.bones` 会把 Edit Mode 编辑吞掉。
- **Blender 5.x：自定义属性用 item 语法**（`action['blockblend_id']=id`，`getattr` 5.x 读不到）；**Action 无 `.fcurves`**（keyframe 在 slots），读写 fcurve 经 `_fcurves_for`（`action_get_channelbag_for_slot`）。
- **`mesh.from_pydata` 是追加语义**：重建前必须 `mesh.clear_geometry()`。
- **删 action 前必须先 `_unassign_action`**：真实 bpy 对 users>0 的 action `remove()` 抛 `RuntimeError: must have zero users`，而 `_remove_action` 把它静默吞掉 → 动画在 BL 端没删，下次正向推送又序列化回 BB，**删除被回环复活**。增量删除（`_delete_named_actions`）与全量差集删除都要解绑。测试桩必须模拟 users 计数，否则这类 bug 离线不可见。
- **`_apply_material` 材质槽非空要替换不是跳过**：改纹理经 `_cube_geom_sig` 触发重建，但 `clear_geometry()` 不清材质槽 → 只在空槽 append 会留下「UV 是新纹理、材质槽是旧纹理名」的不一致。
- **正向 cube 的 `uv`/`texture`/`texture_size`/`visibility` 都要发**：协议早有这些字段，但一度只有反向实现，正向不产出、applier 也不消费 → 在 Blender 里展 UV、指定材质、按 H 隐藏全部同步不出去。正向 UV 提取（`serializer._cube_uv`）**必须是 importer 写 UV 的严格逆**：面靠**局部法线**定位（`coord.face_from_local_normal`，用户自建 cube 的面序/环序与 importer 建的完全不同，按下标取面必错），角点靠顶点在 BB 空间的极值位定位，矩形与 rotation 由 `coord.solve_face_uv` 反解。角表/拓扑的唯一事实源在 `coord`（`FACE_SIDES_MESH`/`CUBE_MESH_FACES`/`FACE_UV_CORNERS`），importer 只做别名——两份表各自维护必漂。
- **可见性同步靠轮询不靠 depsgraph**：按 H / Outliner 眼睛 / 显示器图标都是 view layer / UI 状态，**不产生 depsgraph 更新**（`_on_depsgraph_update` 只收 MESH/EMPTY/Action 数据块事件）→ 隐藏/显示永不触发推送（2026-08-16 修）。watcher 常驻 `_on_vis_poll`（250ms，register 启动/unregister 停止）对比 `_visibility_sig`（与序列化共用 `_cube_visible` 判据，key 用 blockblend_id，EMPTY 不进——协议不输出 bone visibility），变化 → `_mark_dirty()` 走常规防抖；enabled=False 空转且**不更新基线**（开启后首轮对比旧基线若触发，内容与 sync_now 全量一致，被回声判定吞）。改 `_cube_visible` 判据或指纹键时必须同步 `_visibility_sig`，否则「轮询检测」与「序列化输出」漂移。**不要给可见性做面板开关**：直接用 Blender 原生隐藏（用户 2026-08-16 决策，ui.py 的 hide_viewport 复选框已移除）。
- **UV rotation 有表示二义性**：rotation 180° 与「矩形 u0↔u1、v0↔v1 对调」产生完全相同的 UV（270° 与 90° 同理），4 个候选里通常有 2 个成立。规范化取**未翻转矩形**（BB 自己的 UV 编辑器就产出这种形式），否则每次 round-trip 都把 rot=180 改写成翻转矩形，指纹变化触发多余推送。真正镜像的面没有未翻转解，回退首个候选。
- **纹理位图随 BB→BL 同步传输（2026-08-18 起）**：payload 加 `textures`（PNG base64），BL 端 `_apply_textures` 用 Blender 自带 `images.load` 解码（**Blender 5.x 无 PIL**，写临时 PNG → load → pack() 内嵌）创建 image，`_ensure_material_nodes` 按纹理名赋给 Image Texture 节点。位图缺失（旧端/拿不到源）→ 回退用户手动指定（既有行为）。`texture` 查不到同名纹理时同样保持原纹理不动。BL→BB 方向**仍不发位图**。**jsonimport（拉取/JSON 导入）2026-08-21 起为有纹理的 cube 建材质节点**（`_ensure_material_nodes`：Image Texture 空节点 + Closest + 连 Principled），用户拖图后保持 Closest——**「材质采样 Closest」按钮已删**（用户决策），无需补设。
- **`uv=None` 是「别碰」信号，不是「清空」**：Blender 对象没有 UV 层/拿不到纹理尺寸时正向发 `uv: null`，applier 必须**完全跳过面数据**——否则一次纯几何同步就把用户在 Blockbench 里展好的 UV 抹掉。`texture` 查不到同名纹理时同样保持原纹理不动（位图不过协议）。
- **`_cube_uv` 只对严格盒子提取（2026-08-13 修）**：非 6 面网格（三角化 12 tris / 倒角 / 多岛）按法线归类会互相覆盖（`out[side]` 被最后一个面顶掉）、三角面 3 角解不出矩形——**发 uv=None（接收端不碰面数据）比发错 UV 污染 BB 已展好的面安全**。守卫：`len(polys) != 6` 或任一面法线非轴对齐 → None。未展的面（4 角 UV 全同值 → rect 面积 0）跳过（不放进 out → BB 端保持 disabled），而不是发 0 面积矩形当 autouv。
- **Shift+D 复制对象必须重生成重复 `blockblend_id`（2026-08-13 修）**：复制会连带复制自定义属性，两个对象共享同一持久 id → `object_fingerprints` 以 id 为键互相遮蔽 → 编辑被遮蔽对象不推送。`serialize_scene` 在**指纹缓存之前** `_dedupe_ids`（先出现的保留、后出现的重生成写回，指纹键自然变化缓存失效）。
- **纹理尺寸要记回对象属性**（`blockblend_texture_size`）：BB 只发纹理名不发位图，Blender 侧材质没有图像可读尺寸，不记的话 BB 建的模型经 Blender 转一圈推回去 UV 整个丢失。用户真指定了贴图时优先用图像实际尺寸。`blockblend_inflate` 同理（Bedrock 概念，Blender 无原生载体）。这两项**不进 `_cube_geom_sig`**，所以 `_store_roundtrip_props` 必须在 `geom_same` 判断**之外**无条件调用，否则「只切了可见性」会被整个跳过。
- **改 cube payload 字段必须同步四处签名**，漏一处就是「改了不同步」：BL `serializer._obj_sig`（含 `_uv_sig`；inflate/可见性是**对象级**属性，不能并进 `_uv_sig`——那边无 mesh 会提前返回 `()` 把它们一起吞掉）、BL `object_fingerprints`（增量）、BB `snapshot.objectFingerprints`（增量）、BB `diff.cubeSig`（**全量** diff——只比几何会让「只改 UV / 只切可见性」既不进 added 也不进 updated，applier 从不更新）。
- **apply 基线重置不得吞并发编辑（双向对称，2026-08-13 修）**：`ack_fingerprint`（BL）/`onSync`（BB）在「有挂起的本地编辑」时**不能用完成时整场景/整工程指纹覆盖基线**——防抖窗口内的对端侧未推送编辑会被记为已确认而永久吞掉（LWW 只该丢同对象冲突，不该吞无关对象）。有挂起编辑时只把 apply payload 涉及的对象并入增量基线（BL `_merge_acked` / BB `mergeAckedObjects`，按 payload id upsert + deleted 移除），整场景 ack 基线保持不动（允许一次回声，比吞编辑安全）。**BB 侧 `hadPending` 必须在 apply 前捕获**（apply 内部 `Undo.finishEdit` 会 markDirty，之后读 dirtySince 恒真）。
- **apply 作废在途发送/推送（双向 epoch，2026-08-13 修）**：BL `_apply_epoch`（`ack_fingerprint` 递增）、BB `applyEpoch`（`onSync` 递增）；在途 `_update_ui`/`pushSnapshot` 成功回调发现 epoch 变了就**丢弃基线前移**（否则用发送前快照覆盖 apply 刚推进的基线 → 把对端内容当变化重发，回声往返）。BL 侧与 stop→start 的 `_send_id` 作废区别：apply 作废时**没有新发送在途，必须仍清 `_sending`**（漏清 → 后续发送被永久跳过）。
- **`updateCube` 必须显式重置 `stretch:[1,1,1]`（2026-08-13 修）**：协议 CubePayload 无 stretch 字段，BL 端 origin/size 已是 BB 烘焙 stretch 后的显示盒。不重置的话 BB 原有 stretch≠1 的 cube 每轮 BL→BB 往返 `adjustFromAndToForInflateAndStretch` 再套一遍 → 该轴尺寸持续翻倍发散。addCube 新建路径构造默认 [1,1,1]，只有复用/更新路径踩中。
- **cube 级材质名不得覆盖 BB per-face 贴图（2026-08-13 修）**：`applyCubeFaces` 指派 texture 时**只在面原本无纹理时写**（`!(tex && !face.texture)`）。Blender 一个对象只有一个材质名，无法表达 BB 六面各贴不同纹理；无条件覆盖会在一次纯几何同步（BL 顺带发 texture 名）时把 BB 手工维护的每面贴图全抹成同一张——数据丢失且不可逆。
- **BB 端 snapshot id 优先 applier 反查**，回退节点 uuid；applier apply 同样 uuid 回退（`indexUuidBones/Cubes` 全树索引），否则每次同步复制一份。
- **applier 里所有 bone 引用都走 `resolveBone`**（会话表 → uuid → 持久化 idMap 三级回退），不只对象自身：父挂载（bone/cube）与动画通道同样要回退。BB 插件重载后会话表清空而 BL 不感知（`_sent_fps` 仍在）继续发增量，未变化的父 bone 不在 payload 里 → 只查 `boneNodes` 必 miss → `addTo('root')` 把整个层级摘挂到根，且错误层级被下一次 BB→BL 推送回灌 Blender（双向污染），直到 BL 重推全量才自愈。
- **发送链路**：同刻至多 1 个发送线程（`_sending` 去重，在途保留 `_dirty` 不丢变更）；**`_outgoing_fp`/`_sent_fps` 统一在 `_start_send` 设置**（入口漏设 → ack 基线错位回声）；**`_send` 线程捕获发送上下文不读模块级**（用 `_send_id` 代际丢弃 stop 后旧线程的 `_update_ui`）——**捕获值必须经 `Thread(args=...)` 显式传入**，漏传则线程体 TypeError、`_sending` 永久卡 True，之后所有推送被静默跳过，同步彻底死掉（2026-08-13 回归；测试 mock 掉 `Thread.start` 时看不见，必须有真线程+真 socket 的端到端用例）；序列化失败保留 `_dirty` + 退避重试（不清则编辑静默丢失）；client 超时 3s（BB apply 大 payload >1s）。
- **`_sent_fps` 必须绑 scene_id**：切换场景（id 保留）后旧指纹表当 diff 基线 → 旧对象全进 deleted 被误删。scene_id 变化强制 `_sent_fps=None` 全量首推。
- **BB→BL 方向不依赖 enabled 开关**（2026-08-16）：`receiver._tick` 收到 BB 推送时若 `blockblend_enabled=False`，自动置 True 并应用——BB 打开工程推全量时 BL 自动建立同步链接并导入模型，用户不必先手动开「已开启」。用 **item 语法** `scene["blockblend_enabled"]=True` 写入（绕过 `_on_enabled_changed` 的 sync_now 往返，省一次全量序列化）。开关只控制 BL→BB 方向（watcher）。改回「enabled=False 拒绝 BB 推送」等于把「BB 打开自动导入」请回去。
- **错误报告**：Operator 用 `self.report({'ERROR'},...)`（唯一写 Info Editor 的通道）；timer/线程用 `print('[blockblend]...')` + 写 `scene.blockblend_last_error`（面板状态框）；`errors.py` 装 `sys/threading.excepthook` 兜底（子线程不能碰 bpy）。macOS Finder 启动丢 stdout 是平台限制。
- **scene_id 是稳定 id**（`Scene.blockblend_id`）非场景名：重命名场景不触发 BB 端全清重建。改 scene_id 语义/指纹键时两者同步。

## 同步架构（2026-08-18 起：BL→BB 实时 + BB→BL 手动）

**方向一（BL→BB，实时）**：
- **触发 = 操作完成**：GL 防抖 80ms（无偏好兑底 500）→ POST /sync 全量/增量。不走 Undo 的修改（控制台/脚本/纹理绘制）不触发。BB cube 序列化 origin/size 烘焙 inflate+stretch（源码 `adjustFromAndToForInflateAndStretch` 同式），指纹含 stretch。
- **手动全量推送（2026-08-22「推送到 Blockbench」`blockblend.push`）**：`watcher.sync_now(manual=True)`——全量整包（不带 deleted，BB 端按全量差集对账）+ 增量基线重置；**不依赖 `blockblend_enabled`**（关闭也执行）。`_start_send/_send` 带 `manual` 标志：`_update_ui` 的 enabled 门对 manual 放行（否则开关关闭时手动推送结果被丢弃——无状态、失败静默无重试）。导入挂起中（`_suspend_depth`）按钮取消（半成品覆盖 BB 比不推更糟）。
- **模式跟随（2026-08-22）**：BL 进 Pose Mode → BB 动画模式（animate）；回 Object/其它 → BB 编辑模式（edit）。模式变化无 depsgraph 事件 → 常驻轮询（`_MODE_POLL_INTERVAL` 0.25s，与可见性轮询同构）：`_current_bb_mode()` 读 `bpy.context.mode`（POSE→animate，其余→edit），变化 → 后台线程 `SyncClient.post_mode` POST /mode（fire-and-forget，失败只记日志不重试；控制消息可丢）。enabled=False/挂起中空转（停止后不拽 BB 模式）。BB 端 `switchBlockbenchMode`（index.ts 导出纯函数）走 `Modes.options[id].select()`（modes.ts 权威切换路径）；server 路由校验 mode ∈ {edit, animate}，非法 400。协议不变（非 SyncPayload，旧端 404/忽略）。
- **增量同步 v3**：`SyncPayload.deleted` 字段存在 = 增量（只 upsert payload 内对象 + 删 deleted，**不做差集**——否则未发送的未变化对象被误删）；缺失 = 全量。BL 端 `_sent_fps`/`to_incremental` 增量，首推/场景切换全量。BB 端 applier 按 id diff。
- **回声终止**：BB apply 后重置 pushBaseline（不推自己 apply 结果——虽然 BB 不再反向推，保留防「BL 推回」的语义兜底）。BL 端 `_last_acked_fp` 推送成功前移。
- **挂起期间所有推送路径短路（2026-08-23 修）**：「同步到 Blender」/导入挂起（`_suspend_depth`）时 `_retry_callback` 也必须短路——旧实现只挡了防抖/pose/模式/可见性轮询与手动推送，挂起的退避重试会重序列化当前（半成品）场景推给 BB。挂起中重试改排退避，恢复后补发；导入成功的 force ack 已覆盖基线时补发被回声/幂等判定吞掉。

**方向二（BB→BL，手动，2026-08-18 改）**：
- 只有 Blender 点「同步到 Blender」（`BlockBlendPullOperator`）→ `client.get_snapshot()` GET /snapshot → `loader.payload_to_geometry` → `jsonimport.import_geometry`（mcblend 体系，armature + keep-transform）合并进场景。
- BB 端**不自动推回**：`finished_edit`/`load_project`/`new_project` 监听器已移除（onload 里 `editListener/loadListener/newProjectListener = null`），`markDirty/detectAndPush/pushSnapshot/seq/retry/repushPending` 全部不可达（代码保留潜在复用）。这是 2026-08-18 为消除**双向回声死循环**（BB apply 后 markDirty 静默窗口 + BL 回声可周期性互推）做的决策。
- `receiver.py` 不再启动（`__init__.py` register 已去 `receiver.start`）。`ack_fingerprint`/`_apply_epoch` 等 apply 路径代码保留但无触发源。
- **手动拉取幂等（force ack，2026-08-18）**：apply 改场景 → `_mark_dirty` 防抖挂起，普通 ack 走 `_dirty` 分支只 merge 不覆盖基线 → 防抖推全量把 BL 表示覆盖回 BB（用户实测「拉取后 BB 全部偏移」）。PullOperator 调 `watcher.ack_fingerprint(payload, force=True)`：清 dirty/timer + 用 BL serialize（apply 后 = BB 内容）覆盖基线 → 拉取后静默，编辑指纹变化才推。
- **「同步到 Blender」已迁移到 mcblend 体系（2026-08-19，阶段 1/3）**：拉取 = `client.get_snapshot()` → `loader.payload_to_geometry`（SyncPayload → minecraft:geometry，origin/pivot/rotation **全转 bedrock 约定**：`_flip_origin`/`_flip_pivot` 翻 X + `_flip_rotation`，模拟 compileCube 导出）→ `jsonimport.import_geometry`（mcblend 原版：armature 骨骼 + keep-transform，构建数学 `[x,z,y]/16` 不翻 X）。**cube mirror（BB `mirror_uv`）随 payload 透传**（snapshot.ts 发 `mirror`，loader 消费，jsonimport `CubePolygons.build`/`default_uv_for` 用，与 .bbmodel 的 mirror_uv 同源）；**无纹理 cube 也发显式 UV**（snapshot.ts 不再以「有纹理」为发 uv 前提，退化矩形跳过 → jsonimport 默认 box UV 兜底，与 .bbmodel 文件显式存 face.uv 同构）——保证「同步到 Blender」与「导入 JSON 模型」对同一模型效果一致。**拉取后保持在线（2026-08-21 阶段 2 起）**：serialize_mc 编辑检测从 Blender 当前状态反推 BB 值（不再只读存值），拉取后自动开启同步（enabled=True，`_suppress_next_sync` 抑制首推）+ `ack_fingerprint(force=True)`（基线 = 拉取内容，防回声）——Blender 移动/旋转/缩放 cube、移动/旋转 bone 实时同步回 BB（此前拉取后 `enabled=False + watcher.stop()` 强制离线，移动没反应，2026-08-21 修）。**texture 位图随拉取应用（2026-08-21 起）**：PullOperator 先 `_apply_textures(payload.textures)` 创建 Blender images，jsonimport 建材质节点时按纹理名赋图——点击「同步到 Blender」贴图直接带过来（此前只建空节点，用户手动拖图）。动画不导入（几何导入；UV 保留，缺面用默认 box UV 补全）。「纯导入」开关已移除（拉取本来就是纯导入）。
- **mcblend 体系迁移总览（2026-08-19 起，用户决策）**：同步全面改用 mcblend 的对象模型（armature 骨骼 + keep-transform + 不翻 X `[x,z,y]/16`）。当前 BL 场景基准 = jsonimport 输出（不翻 X，与 Blockbench 显示一致）。**已做**：① BB→BL（拉取/JSON 导入）统一 jsonimport（阶段 1）；② BL→BB 序列化 = `serialize_mc` 编辑检测（阶段 2，2026-08-21：从 Blender 当前状态反推 BB 值 + watcher/增量/指纹适配 armature + bone/cube id 沿拉取 payload 透传，见下方硬边界）。**待做**：动画迁移 pose bone/rest delta、材质适配、UV/可见性编辑检测、端到端 round-trip 自动测试。旧 apply_snapshot（Empty + 标准 parent + 翻 X）代码保留但拉取不再使用（serializer 仍是旧语义，勿混用）。

- **离线 JSON 导入（2026-08-19，最终架构）**：面板「导入 JSON 模型」（`blockblend.import_json`，文件选择器）→ `loader.load_geometry_dict` 读 .bbmodel / Bedrock geometry json → `jsonimport.import_geometry`（mcblend 原版构建，**不翻 X**）→ 建对象 + keep-transform parenting + armature 骨骼。**与同步路径完全解耦**：不走 apply_snapshot（那是翻 X 系统），对象不写 blockblend_id，导入前若 enabled=True 先 `watcher.stop()`。历史：2026-08-05 bf34925 删过导入链路，2026-08-19 分两次恢复——先改接 apply_snapshot（翻 X，用户实测 X 镜像偏差大），后改为独立 jsonimport 模块（mcblend 原版，headless 对照真实 mcblend 逐字段一致）。
- **jsonimport 与 mcblend 一致（2026-08-19 终版）**：坐标系统 `[x, z, y] / 16` **不翻 X**（同步路径 to_bl_vec 是 `[-x,z,y]` 翻 X——两者差一个 X 镜像，不可混用）、旋转 `(rx, rz, -ry)`（Euler 'XZY'）、`_mc_translate = (origin − pivot + size/2)`、`_mc_set_size = ±(size/2)/16`。流程 = mcblend `build_with_empties` + `build_with_armature`：bone → SPHERE Empty（location = 绝对 pivot）→ cube（primitive → UV 变换前 → set_size → pivot → translate）→ keep-transform parenting → 旋转 → armature（edit_bones `matrix = Empty.matrix_world`，head/tail 局部 Y 长 0.3，cube 换挂 BONE parent，`correction = Translation(head−tail)` 修正锚点，删 Empty）。**对照本地 mcblend 源码逐项核对**（2026-08-19）：① cube pivot 默认 `(0,0,0)`（不是 origin！mcblend `_load_cube` 默认）；② bone 的 mirror/inflate 传给其 cubes（mcblend `_load_bone` 默认 mirror=False/inflate=0.0，cube 省略字段时继承）；③ **parenting 每个 parent 前必须 `view_layer.update()`**（父 matrix_world 刚创建/赋 location 后可能缓存 identity，不更新则 inverse 不抵消 → 子世界多叠一个父位置，headless 对照 mcblend 实测差异）；④ 旋转前也 update。headless 对照真实 mcblend（`addon_utils.enable("mcblend")` 后，含无 pivot / bone 继承 / 嵌套旋转 bone 模型）逐字段 `MISMATCHES: NONE`。UV 复用 mcimport 的 CubePolygons/_set_uv/default_uv_for（与坐标系统无关）。**已知非几何差异**：cube 对象名用模型名（mcblend 用 Blender 默认 "Cube" 系列）；mcblend 的 cube 带 mcblend 自定义属性（mirror/inflate 供导出），我们没有——都不影响显示/结构。
- **JSON 导入默认离线（2026-08-19）**：jsonimport 对象不写 `blockblend_id`（旧系统 id；serialize_mc 按名 hash 或存值 id 生成）。ui 导入前强制 `watcher.stop()` + `enabled=False`（纯离线对照/查看）。对象有 `blockblend_bb` 存值，阶段 2 serialize_mc 可序列化——手动开启同步后也能实时推回 BB。网络同步请用「同步到 Blender」（同一 jsonimport 路径，拉取后自动保持在线）。
- **server 必须挂 `on('error')`**：`EADDRINUSE` 是异步 error 事件，无监听器时 EventEmitter 抛未捕获异常且 `start()` 的 Promise 永不 settle → 「端口被占用」提示永不出现，用户开第二个 Blockbench 实例时插件静默失效。

**冲突 = 后改者赢**（last-write-wins），无检测/提示。分域权威已移除（无 `bb_model_authority`/方向锁/follow.py/导入 JSON UI；`protectModelDomain` 保留兼容旧客户端）。

## 坐标系（最容易改错的地方）

Blender 右手系 Z-up → Blockbench 右手系 Y-up。翻 X（用户 2026-08-04 决策，保定向预览一致）。推导见 reverse-sync spec §5、§10.12。

| Blender (x, y, z) | Blockbench |
|---|---|
| 位置/方向向量 | `[-x, z, y]`（X 翻号 + swap） |
| rotation（XYZ 欧拉弧度）| `[-deg(bx), deg(bz), deg(by)]` |
| size（dimensions）| `[dx, dz, dy]` 不翻号 |

翻 X 是保定向变换（行列式 +1），预览不镜像。mcimport/coord 已同步，round-trip 恒等保持。

## 常用命令

```bash
# Python 测试（当前 335 通过 / 3 跳过——importer 用例需 bpy，离线跳过；
# 检查模型移除后计数下降属正常）。
# 需要 Python ≥ 3.10（代码用 `X | None` 语法；仓库自带 .venv 若是 3.9 会 TypeError）。
# 本机 macOS 无独立新版 Python 时，用 Blender 自带解释器实测可用：
#   /Applications/Blender.app/Contents/Resources/5.2/python/bin/python3.13 -m pytest tests/
.venv/bin/python -m pytest tests/

# TS 测试（95 个，无需 Blockbench；index.test 已改为验证「禁用自动推送」）
cd blockbench_plugin && node --test --experimental-strip-types *.test.ts

# 构建 Blockbench 插件 → dist/blockblend.js
cd blockbench_plugin && node build.mjs

# Blender add-on 无需打包：把 blender_addon/ 链接到 Blender addons 目录
#（或 VSCode 扩展开发模式），改完在 Blender 里刷新即可

# 跨语言联调（无需 GUI）
node --experimental-strip-types blockbench_plugin/e2e_harness.mjs
```

## 协议

- `POST /sync` — 快照（bones + cubes + animations），Blender 推送，Blockbench 按 id diff。**增量/全量语义 = `deleted` 字段**：存在 = 增量（只 upsert + 删 deleted，不做差集）；缺失 = 全量。BL→BB 自动同步走增量（`to_incremental`，首推/场景切换全量）；payload 可带 `domains` 声明数据域（旧客户端兼容，新客户端恒全量）
- `POST /sync-reverse` — 增量/全量快照，Blockbench 推送，Blender 本地接收端（receiver.py :32457）按 id 合并；payload 可带 `seq`（单调序号，防乱序/重复）——带 seq 的推送回 200 表示**已应用**（确认语义），500 = 失败/禁用/超时（发送端退避重试）。**2026-08-18 起 BB 不再自动推回，receiver.py 不再启动（代码保留潜在复用）**——该路由/接收端当前不可达
- `GET /snapshot` — BB 全量快照（手动「同步到 Blender」）；`GET /snapshot?domains=model` 兼容旧客户端
- `POST /mode` — 模式切换控制消息（2026-08-22，非 SyncPayload、协议版本不变）：body `{"mode": "edit"|"animate"}`，Blender 模式轮询发送；BB 端校验非法 mode 400，旧插件 404（BL 端只记日志不重试）
- `POST /pose` — 动画模式操作同步（2026-08-23，F3.10，非 SyncPayload）：body `{"frame": N, "time": 秒, "bones": {id: {rotation, position, scale}}}`，BL Pose Mode 移动/旋转骨骼（不插帧）→ BB 动画模式纯预览（不落 keyframe）；播放头跟随 BL 当前帧（`Timeline.time = time`）。校验缺 time/bones 400，旧插件 404（BL 端只记日志不重试）
- `GET /health` — 健康检查
- 端口：BB server 32456（可配）；BL receiver 32457（固定）
- 协议 schema：`protocol/schema.json`

## 深入文档

| 想知道 | 去哪看 |
|---|---|
| 设计全貌、坐标推导、协议字段 | `docs/specs/2026-07-30-blockblend-design.md` |
| 动画同步 spec（采样/rest delta/插值/时间模式/播放范围） | `docs/specs/2026-08-01-blockblend-animation-sync.md` |
| 反向同步 spec（BB → BL 拉取、rest delta 双向、id 反查、合并语义） | `docs/specs/2026-08-01-blockblend-reverse-sync.md` |
| 分域权威 spec（四期，已废弃，被双向同步取代） | `docs/specs/2026-08-04-blockblend-bb-model-authority.md` |
| 双向同步 spec（四期 v2；2026-08-18 起架构已改 BL→BB 实时 + BB→BL 手动拉取，见 README/本文件同步架构段） | `docs/specs/2026-08-04-blockblend-bidirectional-sync.md` |
| 实现踩过的坑（改前必看） | spec §13（一期）/ 动画 spec §5-§6（二期） |
| **功能设计总览（依据源码原理文档，含待迁移/待做/协议扩展）** | `docs/specs/2026-08-23-blockblend-features.md` |
| 安装与使用 | `README.md` |
| 任务拆分历史 | `docs/plans/2026-07-30-blockblend.md`（已执行，顶部有差异说明） |
| 一期缺口优化（2026-08：稳定 id / 自动重试 / 错误诊断） | `docs/plans/2026-08-01-blockblend-phase1-gaps.md` |
| **Blockbench 源码原理与算法文档（改同步前必看）** | `docs/blockbench/README.md`（索引）→ 01 数据模型 / 02 坐标变换 / 03 动画 / 04 UV / 05 纹理 / 06 文件格式 / 07 预览 / 08 网格 / 09 编辑基础设施 |

## 已完成范围

一期：Blender → Blockbench 单向实时几何同步（cube/bone 增删改、变换、重命名、稳定 id、断连自动重试）。
二期：Empty 动画同步（action → Animation + Keyframe，采样式导出 + rest delta + 插值映射 + 时间模式 + 播放范围跟随）。
三期：反向同步（Blockbench → Blender）：面板「同步到 Blender」拉取 BB 工程全量快照（bones/cubes/animations）按 id 合并进当前场景，BB 为权威源；动画 keyframe delta → fcurve（rest + delta），id 经 applier 反查双向一致；bone 组 → Empty（顶层无 parent）、cube 带纹理时还原每面 UV 层与材质名、跳过 enabled=false 面、负尺寸翻转面。见 `docs/specs/2026-08-01-blockblend-reverse-sync.md`。
四期：双向同步 v2（BB ↔ Blender 双向、操作完成粒度、后改者赢）：BL 防抖推 BB（watcher 序列化 + 增量）；BB 事件驱动（finished_edit）增量 POST /sync-reverse 到 BL receiver.py（:32457）；回环靠方向感知终止（BB 端 pushBaseline 重置 + BL 端 ack 基线指纹对比，无定时抑制）。动画双向（id = action.blockblend_id 稳定，M2）。见 `docs/specs/2026-08-04-blockblend-bidirectional-sync.md`。
原生功能正向迁移（2026-08-13）：BL→BB 补上长期缺失的 `uv`/`texture`/`texture_size` 传输（协议早有字段但两端都没实现）——在 Blender 里展 UV、指定材质真正到达 Blockbench。新增 `inflate`（对象属性 + N 面板算子）与 `visibility`（Blender 按 H 隐藏 → BB 不可见）双向映射；N 面板「吸附像素网格」算子（「检查模型」功能 2026-08-22 移除：像素不对齐是正常现象，其余提示价值低）。详见 `docs/specs/2026-08-04-blockblend-bidirectional-sync.md` §7 与 CLAUDE.md 硬边界。
导入不卡主进程（2026-08-21）：拉取/JSON 导入改 modal 分块（`GeometryImport.step()` + `_ChunkedImportMixin` timer 驱动）——导入期间事件循环持续运转（GUI 探针实测）、视口/面板照常响应、ESC 取消清理、单步撤销；`view_layer.update()` 降为阶段级 3 次（937 cube/240 bone 导入 53.7s → 1.06s，50×）；导入期间 `watcher.suspend()` 防半成品推送。headless 真机三路对比（旧/新同步包装/新分块）逐对象完全一致。详见 README「验证状态」2026-08-21 段。
未做：mesh 岛分解（一个 mesh 对象 = 一个 cube，多岛需按 P 拆分）、冲突提示、NLA 多轨道、多会话。改这些属于新一期。
