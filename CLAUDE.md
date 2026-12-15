# BlockBlend — Agent 工作须知

Blender 与 Blockbench 在编辑确认后双向增量同步模型与动画。Blender add-on（Python）+ Blockbench plugin（TypeScript），HTTP JSON 协议，端口 32456。

**同步架构（M5）**：所有联动复用 Blockbench 的 `:32456`。BL→BB 编辑确认后走 `POST /sync`。BB→BL 首次绑定走分块 `GET /snapshot`，之后在 `GET /events` 回放 `model_changed` / `texture_changed`，由 `live_apply.py` 按稳定 ID 原地更新托管 Armature、Mesh、Action 和打包图像。交互走 `/state`、`/events`、`/mode`、`/anim-active`、`/timeline`、`/selection` 和带作用域的 `/pose`。实验性视角联动使用 `/camera` 与 `camera_changed`。原生 Action Editor 与 Properties 提供动画和几何控件，`anim_bake.py` 负责智能局部烘焙。`receiver.py` 仅保留兼容代码。

## 2026-09-12 同步修正

现役语义与验证见 `docs/specs/2026-09-12-confirm-sync-audit.md`。`undo_post` 只在撤销后执行，不是新建 undo 步的确认通知。确认门控使用 `Window.modal_operators` + 收尾轮询，防抖、重试和手动排队均遵守。`bpy.app.timers.register()` 返回 None，必须保存 callback 自身作为注销句柄。

嵌套骨骼 pivot 沿父链还原未旋转模型坐标；cube pivot 结合 rest pivot 和 parent inverse。父骨骼变更时增量必须包含受影响后代。导入骨骼有稳定 `blockblend_id`；重命名保留、复制分配新 ID。整副骨架变换使用合成父组和统一缩放烘焙，非均匀/负缩放明确报错。非 XZY cube 从 matrix_basis 转换，不读旧旋转兜底。动画采样保留子帧、action slot 和姿势；非零 rest 动画导入先消除 rest 旋转；Bezier/四元数/多圈 Euler 按帧采样，不能当作无损 Bezier 曲线互转。

N 面板主流程是离线导入模型、追加 Action、原生建模与挂点、文件直出和按骨架记忆路径重导。连接、冲突修复、双向预览和手动推拉都在默认折叠的 BlockBlendMorePanel；「另导入」保持新增对象语义。版本号和偏好设置沿用 v0.2.0。

**独立直出**：无需 Blockbench 或 watcher。asset_io 与 tools/blockblend_cli.py 共用文件入口，命令 import-geo、import-anim、export-geo、export-anim、export-bbmodel、export-png、roundtrip-check 见 README。导出前独立刷新编辑缓存；复用 serialize_mc 的父链、实际骨尾、精确面 UV 和 anim_bake 智能烘焙，文件边界只转换一次坐标。未编辑的盒式 UV 保留偏移，负尺寸与旋转面沿用 BB 角点约定。动画追加不能按文件差集清库；分组来自 Action 的 export_group，数值模式保留静态轨和三态循环，--keep-molang 保留表达式与 sidecar。

**挂点**：骨骼下 blockblend_type=locator 的 Empty。协议沿用单端口，locators 随所属 bone 参与增量指纹和 model_changed 原地回放；缺字段保留、空数组清除。

**Hitbox / Trail**：`exporter_hitbox.create_marker` 创建 `blockblend_type=hitbox|trail` 的 CUBE Empty，挂骨架或骨骼（局部位置从骨头起点算，补偿实际骨尾，清父逆矩阵）。`blockblend_action_id` 空串通用，否则匹配托管 Action ID；`blockblend_active` 是可插帧的布尔自定义属性，Empty 自己的 Action 不登记入骨架动作库。两类对象都不是 locator，不得进入 BL→BB、geo、bbmodel 或标准动画。

`asset_io.export` 动画按同一次分组选择自动配对 `.hitbox.json`，独立命令 `export-hitbox`。1.0 契约见 README：`fps=30`、`units=blocks`、`scale_applied=1.0`，`animations[动作全名].frames[str(tick)]` 只含激活的 `hitboxes` / `trails`，空组不写。按 `1 + tick * effective_fps / fps` 取求值子帧，恢复 Action、slot、NLA、姿态、REST/POSE 与时间。`arm_world⁻¹ @ marker_world` 转文件 `[x,z,y]`，不翻 X、不再除 16；OBB 半长与右手单位轴成对重排，负缩放不能颠倒刀光局部负端 base / 正端 tip 的定义。非 factory 启动检查用 `blender -b --python-exit-code 1 -P tests/blender_startup.py`。

## 硬边界（违反就是 bug）

### 线程与生命周期
- **bpy 只能在主线程访问**。序列化主线程完成后，纯 dict 交子线程发送。`watcher.py`。
- **`__init__.py` 子模块 import 延迟到 `register()` 内部**。顶层 import 拉 bpy，破坏离线 pytest。
- **AddonPreferences 属性必须类内注解声明**（`port: bpy.props.IntProperty(...)`）；运行时赋值读回 `_PropertyDeferred` 不生效。低频设置（端口/缩放/防抖）在 Preferences，面板只留高频。
- **错误报告**：Operator 用 `self.report({'ERROR'},...)`；timer/线程用 `print('[blockblend]...')` + 写 `scene.blockblend_last_error`；`errors.py` 装 excepthook 兜底（子线程不能碰 bpy）。macOS Finder 启动丢 stdout 是平台限制。
- **`requireNativeModule('net')` 仅 desktop 版**。web 版检测并提示。

### 身份与 id
- **`bpy.types.Object` 无 `.uuid`**。mcblend 体系（serialize_mc，现役）cube id = 拉取透传存值（`blockblend_bb.id`），复制时去重；骨骼额外存 `blockblend_id` 保持改名身份，新骨骼分配 UUID。未管理对象兼容路径才使用名字哈希。旧 serializer 体系（apply_snapshot，拉取不再使用）写 `blockblend_id` 属性。
- **payload 所有引用字段（bone/cube/动画）都用 id**，不用名字（Blender 会去重成 `.001`）。
- **scene_id 是稳定 id**（`Scene.blockblend_id`）非场景名：重命名场景不触发全清重建。改 scene_id 语义/指纹键时两者同步。

### 导入（拉取/JSON）
- **必须分块**：`jsonimport.GeometryImport` 是唯一入口，`step(n)` 每块 ≤ n 工作项，modal（`ui._ChunkedImportMixin`）timer 驱动；网络/文件解析在后台线程（纯 IO，不碰 bpy）。**ESC 取消走 `runner.cancel()` 清理已建对象**；完成靠算子 UNDO 自动推单步撤销，**禁止 modal 内手动 `ed.undo_push`**（损坏撤销栈）。导入期间 `watcher.suspend()` 防半成品推送；`ack_fingerprint(payload, force=True)` 在 resume 前调用。
- **`view_layer.update()` 阶段级批量（全程 3 次）**：keep-transform 下 parenting 不改父矩阵，单次 flush 与逐对象等价。改构建顺序前先跑 headless 新旧对比。
- **`mesh.from_pydata` 是追加语义**：重建前必须 `mesh.clear_geometry()`。
- **jsonimport 与 mcblend 一致**：`[x,z,y]/16` **不翻 X**（与同步路径 `[-x,z,y]` 差 X 镜像，不可混用）、旋转 `(rx,rz,-ry)`（Euler 'XZY'）、`_mc_translate=(origin−pivot+size/2)`、`_mc_set_size=±(size/2)/16`。cube pivot 默认 `(0,0,0)`（不是 origin）；bone 的 mirror/inflate 传给其 cubes。
- **JSON 导入默认离线**：jsonimport 对象不写 `blockblend_id`；ui 导入前强制 `watcher.stop()`+`enabled=False`。网络同步请用「同步到 Blender」（同一 jsonimport 路径，拉取后自动保持在线）。
- **server 必须挂 `on('error')`**：EADDRINUSE 是异步 error 事件，无监听器时 `start()` 的 Promise 永不 settle → 端口占用提示永不出现。

### cube 导入/变换（最易错）
- **`obj.parent = x` 在 Blender 5.x 默认 Keep Transform 写非单位 `matrix_parent_inverse` 抵消父旋转**（回写 BB 再叠旋转「炸开」）→ `_parent_bone` 先挂父再写局部 + `_reset_parent_inverse` 挂后/写后各清一遍（`.identity()` 优先，5.2 赋值可能被 depsgraph 覆盖）。
- **隐藏 cube（hide_viewport）不在 depsgraph，`view_layer.update()` 不刷新 matrix_world → 恒 (0,0,0)**，序列化把隐藏 cube pivot/origin 推成 0 回推错位 → `_refresh_matrices` 必须临时显示全部隐藏 → update（Blender 缓存可见期值）→ 恢复隐藏。
- **cube 的 origin/pivot/size 是模型坐标**（BB 内部值，含 bone 位置）。importer `pivots[c]=payload pivot` 直接映射，**绝不加 bone 偏移**；性能优化不得改坐标语义（已两次回退）。
- **写 `rotation_euler` 前必须先设 `rotation_mode='XZY'`**（复用路径漏设 → 分量数值对但视觉错乱）。
- **局部变换必须左乘**（`ancestor⁻¹ @ obj`，R_parent⁻¹·R_child）。右乘是世界旋转差，父旋转下 BB 绕父局部轴。**scale 通道同样左乘**。euler：Blender 'XZY' ↔ Three 'ZYX'（互为倒序）+ 轴映射 `[-bx,bz,by]`。
- **父 Empty scale 必须烘进子几何**（BB bone 无 scale 字段）：`_apply_rot_inv` 只反旋转**不除缩放**。size 走 `obj.dimensions`，位置同口径。
- **cube origin 从 bound_box 反推**（`coord.cube_origin_from_bbox`）；`pivot−size/2` 假设中心 pivot 会乒乓。`_obj_sig`/`_cube_geom_sig` 含角点签名防缓存 stale。
- **`mcimport._mc_translate` size 半偏移 X 必须取负**（翻 X 后 `+size/2` 把 box 偏移一个宽度）。
- **镜像 cube 负号丢失**：dimensions 恒正，负 size 重建后符号丢 → 回推盒子翻转。importer 记 `blockblend_mirror`（每轴 ±1）→ 序列化恢复 size 负号 + `cube_origin_from_bbox` 负轴取 max 角。`_obj_sig` 含 mirror。
- **BONE_TAIL_LENGTH 补偿（同步契约）**：jsonimport 校正让 cube 的 BONE 空间 location 残留 −tail（恒 0.3），serialize_mc 反推 pivot 前必须 `loc[1] + BONE_TAIL_LENGTH`（否则偏 −4.8px）。`_P_CORRECT` 直接改 BONE 空间 location（旧世界平移在带 X/Z 旋转父下有 R 依赖误差）。**改 `nb.tail` 必须同步 jsonimport 常量与 serialize_mc 补偿两处**。
- **centered_grid 三处必须同步（F2.6）**：payload 头 `centered_grid=false`（Java 角点原点 0..16）→ loader `_center_offset` 对 cube origin/pivot + bone pivot 的 **X/Z −8** 居中 → jsonimport 写 `blockblend_centered_grid=False` → serialize_mc 反推对称 +8。改一处漏两处 = 每轮往返偏移 8px。**Y 轴不参与**。bbmodel 离线路径按 `meta.model_format`（仅 `java_block`/`java_item` 非居中）。

### serialize_mc 编辑检测（BL→BB 现役）
- 从 Blender 当前状态反推 BB 值（不再只读 jsonimport 存值）：`obj.location`（BONE 空间，相对 bone head）→ cube pivot（`(−x·16,z·16,y·16)` 相对 bone）；`obj.rotation_euler` → cube rotation（`(−deg X,deg Z,deg Y)`，依赖 cube `rotation_mode='XZY'`，非 XZY 用 matrix_basis 转 XZY）；8 顶点×obj.scale → size/origin（每轴 −2·inflate，负号沿用存值）；`parent.matrix_local⁻¹ @ head_local` + 父未旋转 pivot → bone pivot（模型坐标）；**bone rotation = 父矩阵逆左乘（`M_parent⁻¹ @ M_self`）的 'XZY' 欧拉**——BB 端 bone rotation 是**相对父的局部**，用世界 `matrix_local` 反推会让父转 θ、子继承 θ 又被写 θ → 父子叠加持续弯曲。
- **bone 数据源：Edit Mode 读 edit_bones**（Edit Mode 编辑未提交 data bones → 读旧值 → 指纹不变 → 编辑无效）。经 `_bones_of`/`_head`/`_matrix` 兼容两者。
- **serialize_mc 懒算缓存（2026-08-23 BL 稳定性）**：① `_collect_bone_rest` 单槽内容指纹缓存（`_rest_cache_key_of`：key = bone 集 + matrix/head 值 + 存值 id/pivot/rotation + centered_grid，任何 rest/结构变化自动 miss，Edit Mode 编辑天然失效；命中共享 dict 基准，**bones 列表每次重建**——调用方 append，共享会重复）。② 几何 size/center 缓存（key = data id + name + scale + sign + inflate，**不含 verts 内容访问**——读 verts 会吃掉缓存收益；顶点编辑由 watcher 在 MESH depsgraph 事件 `clear_size_cache` 兜底，与 UV 缓存同契约；center 与 pivot 解耦 `c_model = origin − pivot + size/2`，location 变化只重算 origin 不重读 verts）。热路径 verts 读取 0 次（计数代理验证）；README 实测 937 cube 单次序列化 ≈11ms 中 8 verts 读取 + numpy 是主要分量，命中消除。清空点：MESH 事件 / 场景切换（`_serialize`）/ `stop` / `unregister`。改缓存 key 或失效点必须保持「顶点编辑靠 MESH 事件、obj 级变化进 key」的分工。

### cube 同步（BL→BB / applier）
- **复用重建比几何签名不比 dims**（`_cube_geom_sig` = origin/size/pivot/UV 面矩形/旋转/纹理的 str）。BB 移动盒子只改 from/to，dims 不变 → 漏重建。UV/纹理变化同样触发。ID 属性禁嵌套 tuple，签名存 str。
- **`updateCube` 必须显式重置 `stretch:[1,1,1]`**（协议无 stretch 字段；不重置每轮往返 `adjustFromAndToForInflateAndStretch` 翻倍发散）。
- **cube 级材质名不得覆盖 BB per-face 贴图**：`applyCubeFaces` 只在面原本无纹理时写（`!(tex && !face.texture)`）。
- **改 cube payload 字段必须同步四处签名**：BL `serializer._obj_sig`、BL `object_fingerprints`、BB `snapshot.objectFingerprints`、BB `diff.cubeSig`。漏一处 = 改了不同步。
- **对象指纹用相对父的世界轴偏移**（父 bone 平移不把整棵子树当变化全量 POST）；applier 对未进 payload 子孙按 bone 平移 delta 跟随。
- **可见性同步靠轮询不靠 depsgraph**：按 H / Outliner 眼睛 / 显示器图标是 view layer / UI 状态，**不产生 depsgraph 更新** → 隐藏/显示永不触发推送。watcher 常驻 `_on_vis_poll`（250ms）对比 `_visibility_sig`（与序列化共用 `_cube_visible` 判据，EMPTY 不进），变化 → `_mark_dirty()`。改判据/指纹键必须同步两处。**不要给可见性做面板开关**：直接用 Blender 原生隐藏（ui.py 的 hide_viewport 复选框已移除）。**2026-09-03 用户澄清：按 H 隐藏/显示自动同步是核心行为，不受实验性开关影响**；变化走增量链路（只 upsert 该对象，不推全量）。
- **Blockbench Cube 更新必须 `cube.extend({...})` + `Canvas.updateAll()`**。逐属性赋值不触发 mesh 重建。

### 动画
- **keyframe 值是 rest delta**（BB 播放 = showDefaultPose 复位 + 累加）。Blender fcurve = rest + 映射(delta)，逐轴。见 reverse-sync spec §5.2。
- **rest 检测用记录值不读属性**（`blockblend_rest_loc/rot`）。挂 action 对象被求值驱动，读属性把动画姿态当 rest → fcurve 累积漂移。
- **keyframe 时间对齐 mcblend `frame_to_t`**：`time=(frame−1)/effective_fps`（`fps/fps_base`），**帧 1 = 0 秒**。Minecraft JSON 存秒，Blender 不必改成 24fps（30fps 下帧 31 = 1.0s）。`length=(frame_end−1)/fps`。`frame_start` 不进换算。keyframe 帧号不做 scene.frame range 裁剪（默认 frame_start=1 吞帧 0）。指纹含 frame_start/end；watcher 识别播放范围变化。
- **`_has_action_change` 同时认 Action 事件和挂 action 的对象事件**（EMPTY/MESH/ARMATURE 带 `animation_data.action`）。实测 keyframe 编辑（API 路径）只发对象事件不发 Action，只认 Action 漏同步。不挂动画的事件是纯几何，动画一定没变。
- **动画指纹懒算**：`_anim_dirty` 标记 + `_anim_binding`（action 头 + bone 通道集 + 播放范围/scale/fps），绑定结构没变直接复用 `_anim_last_result`（不遍历 fcurve）。保持「Action 事件 + 挂动画对象事件 + 绑定指纹」三重一致。无时间模式开关：keyframe 时间永远是秒。
- **mcblend pose bone 动画反推（F3）**：rotation delta = `M_parent⁻¹ @ M_self`（pose 矩阵链）'XZY' → `rotation_delta_near`；position = 父空间位移；scale = `pb.scale` swap。**采样必须读 evaluated pose**（`id_eval_get` / `evaluated_get`，frame_set 后 `view_layer.update`）——未求值 `arm.pose` 是 rest，导出全帧 [0,0,0]。**fcurve 含 `rotation_quaternion` / `rotation_axis_angle`**（骨骼默认四元数，只认 `rotation_euler` 会丢掉旋转通道）。rest 用静态 matrix_local/head_local。
- **Scoped Live Pose（M4）**：Blender 在当前帧的动画姿态基线上检测骨骼偏移，只发送脏骨骼。浮点比较使用 `1e-6` 相对阈值，并保留 fcurve 指纹检查区分摆骨与插帧。Blockbench 只在暂停的动画模式叠加这些骨骼。播放、编辑模式、同步提交和显式 clear 都清除预览。
- **pose 发送走常驻 worker + 最新值合并（2026-08-23 BL 稳定性）**：原每发一线程（`threading.Thread`），高频拖骨 + BB 响应慢（POST 超时 3s）时线程无界堆积。现 `watcher._ensure_pose_worker/_queue_pose/_pose_worker_once`：单一 daemon 线程消费 `_pose_pending`（在途时**覆盖为最新**，pose 是状态流不是事件流，丢中间帧语义正确）；指纹去重仍在 timer 回调（`_last_pose_fp`），相同内容不入队。`stop()`/`unregister()` → `_stop_pose_worker()` 停线程 + 清 pending。
- **BB 端动画快照读 `animator.rotation` 单数**（不是 `rotations`，否则 extractChannel(undefined) → rotation 通道恒空 → 拉取动画只剩 position/scale）。测试 mock 属性名必须对齐真实 Blockbench。
- **增量同步不删动画**：旧 action 差集删除只在全量执行；增量删动画走 `payload.deleted`。否则一次几何增量清掉全部动画。
- **增量动画 bone 查找回退场景**：增量 bones 只含变化对象，动画全量序列化 → `_apply_animations` bone_objs miss 时回退 `_find_by_id`（全量不回退，避免命中删除竞态旧对象）。
- **删 action 前必须先 `_unassign_action`**（users>0 的 action `remove()` 抛 RuntimeError；吞掉 → 删除被回环复活）。增量删除与全量差集删除都要解绑。测试桩必须模拟 users 计数。
- **BB→BL 动画导入（2026-09-06：受控按钮 + 首导入携带 animations；S2/S3 补全）**：payload 动画 → 注册表 entry（loop 三态/帧长/动画级 Molang 字段）+ action fcurve（pose bone basis 相对 rest 增量，**不加 rest**）。**动画 rotation 逆映射槽位**：Euler('XZY') 槽 = (ax,az,ay)（绕 X/绕 Z/绕 Y）→ `rotation_euler=(-rad(d0),rad(d2),rad(d1))`（2026-09-06 headless 实测旧公式 (-r0,r1,r2) round-trip [0,10,0] 落成 [0,0,10]，已修并锁定回归）；`location=(-d0/16,d2/16,d1/16)`、`scale=(d0,d2,d1)`；**不可用 _mc_vec/_mc_rotation**（翻 X 几何）；删除差集先 `_unassign_action` 再 remove；frame_end 只扩不缩。
- **loop 三态 once/loop/hold 全链路（S2）**：BB snapshot `mapLoop` 直通（不再压 once，snapshot.ts 曾 `'loop'?'loop':'once'`）、applier `Animation` 原生三态；BL serialize 已发 hold、导入/entry 原样存。Bedrock 层 hold→`hold_on_last_frame` 由 BB 自己处理。
- **BB 关键帧里 BL 表达不了的内容走 action sidecar `blockblend_kf`（S2/S3，animlib.kf_sidecar*）**：2dp pre≠post 的 post 侧（带 pre，导出仅当采样值 ≈ pre 才附 post——用户改 pre 自动解除）；Molang 表达式帧（整帧原样，含 time/interpolation，BL 不建 fcurve）。导入先清后灌（payload 权威）；导出合并进 payload——**表达式-only 动画算非空照发**（origin=bb 空轨保护不再吞掉，防整库推回把 BB 表达式关键帧清掉）；时间键 = 秒 round4。**动画级 Molang 字段**（anim_time_update/blend_weight/start_delay/loop_delay）存注册表 entry（animlib.ANIM_FIELDS：normalize 白名单、upsert 保留既有、add_entry extra、ui 复制随带；导入显式对齐 payload）。**uniform 不做**（BB Keyframe 构造器自愈；只影响 UI 手感/标量压缩，见 spec §3.3）。payload 值轴含字符串的旧/外来载荷 → jsonimport 数值轴防御 skip+warn 不抛。
- **Blender 5.x：自定义属性用 item 语法**（`action['blockblend_id']=id`，`getattr` 5.x 读不到）；**Action 无 `.fcurves`**（keyframe 在 slots），读写 fcurve 经 `_fcurves_for`（`action_get_channelbag_for_slot`）。

### UV/纹理
- **`_cube_uv` 只对严格盒子提取**（6 面 + 轴对齐法线）；否则发 `uv=None`（接收端不碰面数据）比发错 UV 污染 BB 已展 UV 安全。未展面（rect 面积 0）跳过。
- **`uv=None` 是「别碰」信号，不是「清空」**：applier 完全跳过面数据。`texture` 查不到同名纹理时保持原纹理不动（位图不过协议）。
- **UV rotation 表示二义性**（180° ≡ u0↔u1/v0↔v1 对调）：规范化取**未翻转矩形**（BB UV 编辑器产出形态），否则每次 round-trip 改写触发多余推送。真镜像面（无未翻转解）回退首候选。
- **纹理尺寸记回对象属性**（`blockblend_texture_size`）：BB 只发纹理名不发位图，Blender 无图像可读尺寸时 UV 丢失。`blockblend_inflate` 同理。两项**不进 `_cube_geom_sig`**，`_store_roundtrip_props` 在 `geom_same` 判断**之外**无条件调用（否则「只切可见性」被跳过）。
- **`_apply_material` 材质槽非空要替换不是跳过**：改纹理经 `_cube_geom_sig` 触发重建，但 `clear_geometry()` 不清材质槽 → 只在空槽 append 会留下「UV 是新纹理、材质槽是旧纹理名」的不一致。
- **纹理位图随 BB→BL 传输**（payload `textures` PNG base64）：`_apply_textures` 用 `images.load`（**Blender 5.x 无 PIL**，写临时 PNG）→ pack() 内嵌；`_ensure_material_nodes` 按纹理名赋给 Image Texture 节点，采样设 Closest。位图缺失回退用户手动指定。BL→BB 方向**不发位图**。jsonimport 为有纹理 cube 建材质节点——无「材质采样 Closest」按钮（用户决策）。
- **Shift+D 复制对象必须重生成重复 `blockblend_id`**（复制连带自定义属性 → 指纹键互相遮蔽 → 编辑被遮蔽对象不推送）。`serialize_scene` 在指纹缓存之前 `_dedupe_ids`。

### applier / 同步链路
- **applier 索引节点不得访问 `Outliner.nodes` getter**（非 Bedrock 工程下 `undefined.concat` → HTTP 500 无限重试）。走 `applier.outlinerNodes()`（先校验两属性是数组）→ 回退 `Outliner.root` 树遍历。
- **BL→BB apply 与 BB→BL 序列化不要求 Bedrock**，只要求 **Outliner 就绪**（`Array.isArray(Outliner.root)`）。Outliner 未就绪才拒绝。
- **applier 所有 bone 引用走 `resolveBone`**（会话表 → uuid → 持久化 idMap 三级回退），不只对象自身：父挂载/动画通道同样要回退。BB 插件重载后会话表清空而 BL 不感知 → 只查 `boneNodes` miss → 摘挂到根 + 错误层级回灌 Blender（双向污染）。
- **BB 端 snapshot id 优先 applier 反查**，回退节点 uuid；applier apply 同样 uuid 回退（`indexUuidBones/Cubes` 全树索引），否则每次同步复制一份。
- **apply 基线重置不得吞并发编辑**：有挂起本地编辑时不能用完成时整场景/整工程指纹覆盖基线，只把 apply payload 涉及对象并入增量基线（BL `_merge_acked` / BB `mergeAckedObjects`）。BB 侧 `hadPending` 必须在 apply 前捕获（finishEdit 会 markDirty）。
- **不得用 BB 工程快照垫 apply 基线（seed）**：BB `serializeProject` 的 `scene_id` 是工程名（`snapshot.ts`），BL 推送的 `scene_id` 是 Blender 侧稳定 id（`blockblend_id`/自动 uuid，`serializer._scene_id`）——垫入后下一次 apply 必判 sceneChanged → clearAll 全清重建 + 反向推叠对象（2026-08-27 已回退 dcadc6e，分析见 `docs/specs/2026-08-27-blockblend-baseline-seed-analysis.md`）。
- **apply 作废在途发送/推送（双向 epoch）**：BL `_apply_epoch` / BB `applyEpoch` 递增；在途回调发现 epoch 变 → 丢弃基线前移。apply 作废时无新发送在途，必须仍清 `_sending`（漏清 → 后续发送被永久跳过）。
- **发送链路**：同刻至多 1 个发送线程（`_sending` 去重）；`_outgoing_fp`/`_sent_fps` 统一在 `_start_send` 设置（入口漏设 → ack 基线错位回声）；`_send` 线程捕获上下文**必须经 `Thread(args=...)` 显式传入**（漏传 → 线程 TypeError、`_sending` 永久卡 True、同步静默死）；序列化失败保留 `_dirty` + 退避重试。client 超时 3s（BB apply 大 payload >1s）。
- **`_sent_fps` 必须绑 scene_id**（场景切换后旧指纹表当 diff 基线 → 旧对象全进 deleted 误删）。scene_id 变化强制 `_sent_fps=None` 全量首推。
- **BB→BL 事件**：仅在线且绑定的场景订阅当前工程。模型与纹理事件按序处理，交互状态可合并。完整导入用 snapshot 的事件游标接续；事件流缺口通过冲突提示要求重新拉取。
- **回声终止**：两端在抑制外发的作用域应用远端编辑，合并应用前后变化对象的指纹，保留未发送的本地编辑。BL 同时刷新 visibility、对象集合、关键帧、动作范围与姿态基线；相机两端有 300ms 冷却。
- **增量 v3**：`deleted` 字段存在 = 增量（只 upsert + 删 deleted，不做差集）；缺失 = 全量。BL 端首推/场景切换全量，否则增量。
- **手动全量推送**（`blockblend.push`）：`watcher.sync_now(manual=True)` 全量整包 + 增量基线重置，**不依赖 enabled**。导入挂起中按钮取消（半成品覆盖 BB 比不推更糟）。
- **模式跟随**：BL Pose Mode → BB 动画模式、回 Object → 编辑。常驻轮询（0.25s）`POST /mode`（fire-and-forget，失败只记日志不重试）。协议不变（非 SyncPayload，旧端 404/忽略）。
- **挂起期间所有推送路径短路**（含 `_retry_callback`；旧实现只挡防抖/pose/模式/可见性轮询与手动推送）。挂起中重试排退避，恢复后补发。

## 坐标系（最易错）

Blender Z-up → Blockbench Y-up。翻 X（用户 2026-08-04 决策，保定向预览一致，行列式 +1）。推导见 reverse-sync spec §5、§10.12。

| Blender (x, y, z) | Blockbench |
|---|---|
| 位置/方向向量 | `[-x, z, y]`（X 翻号 + swap） |
| rotation（XYZ 欧拉弧度）| `[-deg(bx), deg(bz), deg(by)]` |
| size（dimensions）| `[dx, dz, dy]` 不翻号 |

mcimport/coord 已同步，round-trip 恒等保持。

## 常用命令

```bash
# Python 测试（3 个需要 bpy 的 importer 用例在离线解释器中跳过）。
# 需要 Python ≥ 3.10（代码用 `X | None` 语法；本机系统 python3.9 跑不了）。
# 本机用 Blender 自带解释器（实测可用）：
#   /Applications/Blender.app/Contents/Resources/5.3/python/bin/python3.13 -m pytest tests/

# TS 测试（无需启动 Blockbench）
cd blockbench_plugin && node --test --experimental-strip-types *.test.ts && npx tsc --noEmit

# 构建 Blockbench 插件 → dist/blockblend.js
cd blockbench_plugin && node build.mjs

# Blender add-on 无需打包：把 blender_addon/ 链接到 Blender addons 目录
#（或 VSCode 扩展开发模式），改完在 Blender 里刷新即可

# 跨语言联调（无需 GUI）
node --experimental-strip-types blockbench_plugin/e2e_harness.mjs
```

需要 Python ≥ 3.10（`X | None` 语法）。macOS 无独立新版 Python 时用 Blender 自带解释器：
`/Applications/Blender.app/Contents/Resources/5.3/python/bin/python3.13 -m pytest tests/`

## 协议

- `POST /sync` — BL→BB 快照（bones+cubes+animations）。**增量/全量 = `deleted` 字段**：存在 = 增量（只 upsert + 删 deleted，不做差集）；缺失 = 全量
- `GET /snapshot` — BB 全量快照（手动拉取）；`?domains=model` 兼容旧客户端
- `POST /mode` — 模式切换控制消息：body `{"mode": "edit"|"animate"}`
- `GET /state` — 工程绑定与实时交互状态，含 `event_seq`
- `GET /events?since=<seq>&timeout=<ms>` — 同端口长轮询，等待上限 20 秒
- `POST /anim-active`、`POST /timeline`、`POST /selection` — 活动动画、时间轴、选区
- `POST /camera` — 主 3D 视口观察点、目标、投影与缩放参数
- `POST /pose` — 当前帧脏骨骼预览，`clear: true` 清除预览
- `GET /health` — 健康检查
- 所有现役路由复用 BB server 32456（可配）
- schema：`protocol/schema.json`

## 同步开关

| 作用域 | 属性与默认值 |
| --- | --- |
| Preferences | `blockblend_live_pose=True` 实时摆骨预览，`blockblend_sync_selection=True` 双向选区联动，`blockblend_auto_pose_position=True` 自动切换 REST/POSE |
| Preferences 默认值，Scene 可覆盖 | `blockblend_bb_auto_sync=True` BB→BL 原地热同步，`blockblend_sync_camera=False` 视角同步（实验） |
| Preferences | `blockblend_port=32456`，`blockblend_debounce_ms=80`，`blockblend_scale=16.0`，`blockblend_debug=True`，`blockblend_max_cubes=0`（不限） |
| Scene | `blockblend_enabled=False` 联网同步总开关，首拉成功后自动开启，`blockblend_replace_on_pull=False` 保留先前导入的模型 |
| Scene | `blockblend_active_armature` 可显式选定托管模型，留空时使用当前活动对象或首个托管模型 |

N 面板提供热同步、视角、摆骨与选区开关。Paint Mode 完成编辑会发送变化的 PNG；Blender 原地重载同名打包图像并重绘视口。相机坐标以现役模型的 BB 内部坐标为准，包含非居中 X/Z 偏移；以约 25Hz 采样主视口，Blender 场景相机视图保持独立。

## 深入文档

| 想知道 | 去哪看 |
|---|---|
| 设计全貌、坐标推导、协议字段 | `docs/specs/2026-07-30-blockblend-design.md` |
| 动画同步 spec（采样/rest delta/插值/时间模式/播放范围） | `docs/specs/2026-08-01-blockblend-animation-sync.md` |
| 反向同步 spec（BB → BL 拉取、rest delta 双向、id 反查、合并语义） | `docs/specs/2026-08-01-blockblend-reverse-sync.md` |
| 分域权威 spec（四期，已废弃） | `docs/specs/2026-08-04-blockblend-bb-model-authority.md` |
| 双向同步 spec（四期 v2；2026-08-18 起架构已改，见本文件同步架构段） | `docs/specs/2026-08-04-blockblend-bidirectional-sync.md` |
| 实现踩过的坑（改前必看） | spec §13（一期）/ 动画 spec §5-§6（二期） |
| **功能设计总览（依据源码原理文档，含待迁移/待做/协议扩展）** | `docs/specs/2026-08-23-blockblend-features.md` |
| seed 基线方案问题分析与回退说明（重载/全量同步后 BB 偏移的修复坑，改 apply 基线前必看） | `docs/specs/2026-08-27-blockblend-baseline-seed-analysis.md` |
| S2/S3 动画反向补全 spec（loop hold 三态、keyframe pre/post、Molang 表达式与动画级字段保留） | `docs/specs/2026-09-06-blockblend-anim-s2s3-fidelity.md` |
| 安装与使用 | `README.md` |
| 任务拆分历史 | `docs/plans/2026-07-30-blockblend.md`（已执行，顶部有差异说明） |
| **Blender 编辑操作/事件生命周期（同步触发设计参考，5.2 源码实证）** | `docs/blender/README.md` → 01 Operator 生命周期 / confirm/cancel 事件 / undo 步进边界 / 门控设计 |

## 已完成范围

一期：BL→BB 实时几何同步。二期：Empty 动画同步。三期：反向同步（拉取合并）。四期：单端口实时交互与原生动画工作流。M5：BB→BL 模型与 PNG 原地热更新、实验性视角联动。
原生功能迁移（UV/inflate/可见性）与导入分块的验证记录见 README「验证状态」对应日期段。
未做：mesh 岛分解、冲突提示、NLA 多轨道、多会话。


### Blender 原生 Action 工作流

`animlib.reconcile_native_actions` 跟随原生新建、复制、改名、循环和显式动作范围。先解析注册表中的 ID 所有者，再给当前副本分配新 ID。托管 Action 使用 Fake User 保存，原生解除关联保留动画，彻底删除数据块才清理已绑定的注册表条目。Action Editor 的 Action 侧栏提供动画设置和 Molang，Graph Editor 的 BlockBlend 侧栏提供关键帧 Molang。3D 视口保留同步状态、当前动画摘要和建块工具。方块外扩、UV 镜像及骨骼组可见性从原生 Properties 编辑。
