# BlockBlend — Agent 工作须知

Blender → Blockbench 实时几何同步。Blender add-on（Python）+ Blockbench plugin（TypeScript），HTTP JSON 协议，端口 32456。

## 硬边界（违反就是 bug）

- **Blender 端访问 bpy 数据必须在主线程**。序列化在主线程完成后，把纯 dict 丢给子线程发送。见 `watcher.py`。
- **Blender `bpy.types.Object` 没有 `.uuid`**。对象 id 由插件自动生成 uuid 并写回 `blockblend_id`（随 .blend 跨会话持久，无需人工干预）；序列化时仅当为空才写，值不变不写（避免多余 RNA 更新事件）。见 `serializer.py:_obj_id`。
- **Blender add-on `__init__.py` 子模块 import 必须延迟到 `register()` 内部**。顶层 `from . import props` 会拉入 `bpy`，破坏离线 pytest。
- **Blockbench Cube 更新必须用 `cube.extend({...})` + `Canvas.updateAll()`**。逐属性赋值不触发 mesh 重建。
- **AddonPreferences 属性必须类内注解声明**（`port: bpy.props.IntProperty(...)`）。运行时赋值不生效，读回 `_PropertyDeferred`。低频设置（端口/缩放/防抖）在 Preferences > Add-ons 操作，面板只留高频控件。
- **坐标映射（用户决策 2026-08-04 切回翻 X）**：位置/向量 `[-x, z, y]`（X 翻号 + swap，保定向行列式 +1，Blender/Blockbench 预览方向一致）；旋转 Blender 分量 = `(-rad(rx), rad(rz), rad(ry))`，rotation_mode='XZY'；size 不翻号（长度）。见 `coord.py`。**写 rotation_euler 前必须先设 `rotation_mode='XZY'`**（分量是 XZY 语义）：用户自建对象默认 'XYZ'，upsert 复用路径漏设 mode → 分量数值全对但视觉错乱（2026-08-06 实测）。`_upsert_bone`/`_upsert_cube` 新建与复用路径统一先设 mode。⚠️ 2026-08-01 曾改用 mcblend 语义 `[x,z,y]` 不翻号（其 swap 是镜像变换，Blockbench 里模型左右颠倒），2026-08-04 用户实测确认后切回翻 X，偏离 mcblend 导出算法。
- **pivot 恒为模型坐标（未旋转绝对，相对模型根）**——BB/Bedrock 语义（group.origin/cube.origin；显示 = 父世界 + R_parent·(oc − oc_parent)）。Blender 端存储 = **标准 parent（2026-08-05 从 mcblend keep-transform 改）**：location = 模型坐标差（oc − oc_parent，顶层 = oc），`matrix_parent_inverse` 显式重置 identity（清 keep-transform 残留），world = 父变换 × 局部。**移动/旋转父时子跟随**——与 BB 一致（keep-transform 下子世界不动，用户实测 BL 移动 bone 后 BB 里 cube 被挪）。**序列化 pivot = 模型坐标**（`serializer._model_position` 递归：oc = R⁻¹·(world − 父世界) + oc_父），**不是世界位置**——发世界位置在父旋转下会让 BB 里对象沿 group 局部轴移动（BL 世界移动 Δ → BB 显示移动 R·Δ，用户实测 2026-08-05）。无旋转父时模型坐标 = 世界。见 `importer.py:_parent_bone` / `serializer.py:_model_position`。
- **序列化 cube origin = bound_box 反推（2026-08-07 修乒乓）**：mesh 顶点 = 角点 − pivot（对象空间），`serializer._bbox_sig`/`coord.cube_origin_from_bbox` 把对象空间 8 角全映射回 BB 方向逐轴取 min（不能先取 BL 最小角再映射——to_bb_vec 翻 X），origin = pivot + min·scale。**pivot 非中心时 pivot−size/2 会改写角点 → 双向乒乓永不收敛**（用户实测）；反推无损还原。无 bound_box（离线 fake）回退旧公式。`_obj_sig` 含角点签名：BB 推来的角点变化（不动 matrix/dims）也进几何指纹，缓存不 stale。
- **cube 复用重建必须比几何签名，不比 dims（2026-08-07 修「BB 移动 cube 不生效」）**：`importer._upsert_cube` 复用路径的跳过条件 = name + rotation + `blockblend_geom_sig`（自定义属性，`_cube_geom_sig` = origin/size/pivot + UV 面矩形/旋转 + 纹理名/尺寸的 str）。**BB 源码（transform.js moveElementsInSpace / cube.js moveVector）移动 cube 盒子只改 from/to，origin(pivot) 仅在根节点无旋转父时才跟随**——origin 变化而 size/pivot/rotation 全不变时，mesh 顶点（= 角点 − pivot）必须重建，旧实现只比 dims 直接漏掉（Blender 里 cube 纹丝不动，真实 bpy 实测复现）。UV/纹理变化同样触发重建（BB 改贴图/展开 → BL 重解算 UV）。旧对象无签名 → 重建一次并写入（方向安全）；ID 属性不允许嵌套 tuple，签名存 `str(...)`。
- **局部旋转必须左乘（`serializer._local_matrix_parts`）**：rel = `ancestor⁻¹ @ obj`（R_parent⁻¹·R_child）。右乘（`obj @ ancestor⁻¹`）得到的是**世界旋转差** R_c·R_a⁻¹，父有旋转时 BB 端显示 = 父 × 共轭（绕父局部轴转）——与移动 bug 同构（用户实测「旋转不按世界」，2026-08-05）；绕同轴时右乘≡左乘，测试须用非对易轴。**动画 scale 通道同样左乘（`_local_matrix_scale`，2026-08-07 统一）**：右乘在父有旋转时 to_scale() 的列范数被父旋转置换（局部 X 轴缩放 2× 误报成 Y 轴），与 mcblend get_local_matrix（parent⁻¹@self）同一约定。euler 链路（实证）：Blender `'XZY'` 分解（矩阵 RY·RZ·RX）↔ BB 端 Three `'ZYX'` 合成（`Format.euler_order` 默认 'ZYX'，web bundle 实证；**Blender 与 Three.js 的 euler order 互为倒序**——Blender 'XYZ' ≡ Three 'ZYX'）+ 轴映射 `[-bx,bz,by]`，对任意旋转自洽（数值验证 T⁻¹(display)==R）。Blender euler 分解是**双候选 + 重建误差选择**（mat3_normalized_to_eul2：绕 Z 100° 选 eul2 得 100° 而非 asin 主值 80°；万向锁分支 ry=atan2(-M20,M00)）——离线测试的 FakeMatrix.to_euler 须复现，逐例对照真实 Blender 5.1。
- **rest 检测必须用记录值，不读 obj.location/rotation_euler**：挂 action 的对象被动画求值驱动（属性 = rest + delta，view_layer.update 后覆盖手动赋值）。importer 在 upsert/parenting 写入 rest 时同时存 `blockblend_rest_loc`/`blockblend_rest_rot` 自定义属性；rest 变化检测与 fcurve remap 的 old 值都用记录（动画 `_write_bone_channels` 的 rest 采样也用记录）。读属性会把动画姿态当 rest → 每次同步都误判 rest 变 → fcurve 每帧平移累积漂移。
- **增量同步不删动画**：BB 增量 payload 总是带 `animations` 字段（无动画变化时为空数组）——`_apply_animations` 的旧 action 差集删除只在**全量**模式执行（is_incremental），增量删动画走 payload.deleted → `_delete_named_actions`（用 `_get_action_id` item 语法读自定义属性，`getattr` 在 Blender 5.x 读不到）。否则一次几何增量推送就清掉全部动画。
- **Blockbench 端格式必须是 Bedrock**（`Format.id === 'bedrock'`）。否则跳过应用。**且 Outliner 必须就绪**（`typeof Outliner !== 'undefined' && Array.isArray(Outliner.root)`）：未打开/未新建 Bedrock 工程时 Outliner 未初始化，addTo 会抛 "reading 'add'" 变 HTTP 500——apply 前置检查返回清晰错误（`applier.ensureBedrock`）。
- **`requireNativeModule('net')` 仅 desktop 版可用**。加载时检测，web 版提示。
- **动画 keyframe 帧号不做 scene.frame range 裁剪**：Blender 默认 frame_start=1，按它裁剪会把帧 0 的 keyframe 吞掉（动画整个丢失）。scene 播放范围只决定 length 与 time 偏移，见 `serializer.py`。
- **动画 length 跟随播放范围**：`length = (frame_end−frame_start)/fps`。改 Blender 播放范围后，动画指纹必须含 frame_start/end，且 watcher 要识别播放范围变化（depsgraph 更新里 scene id 是 type None，会被 MESH/EMPTY 过滤吞掉）——两层都漏过，导致「改长度 BB 不动」。
- **动画 keyframe 增删的 depsgraph 事件只含 Action 数据块（type=None）**：会被「只认 MESH/EMPTY」的 `_has_relevant_change` 过滤吞掉 → 增删 keyframe 不触发同步。修复：加 `isinstance(id, bpy.types.Action)` 分支。拖动 `keyframe.co` / 改插值会连带发 EMPTY 事件所以正常；`frame_set`（播放/拖时间轴）完全不触发 depsgraph，播放联动需另做。Blender 5.1 headless 实测（2026-08-01）。
- **反向同步（BB → BL）动画 keyframe 值是相对 rest pose 的 delta**（Blockbench 源码验证：播放 tick 先 `showDefaultPose` 复位到静态姿态、再 `bone.rotation += keyframe 值`）。Blender 端 fcurve 值 = 静态 rest + 映射(delta)（逐轴加减/乘）；直接抄绝对值会在 rest 非零时 double 叠加。见 `docs/specs/2026-08-01-blockblend-reverse-sync.md` §5.2。
- **Blender 5.x 禁止对 RNA 数据块任意属性赋值**：action 身份存自定义属性必须走 item 语法 `action['blockblend_id'] = id`。且 **Blender 5.x Action 无 `.fcurves`**（keyframe 在 action slots），读写 fcurve 必须经 importer 的 `_fcurves_for` 兼容层（`bpy_extras.anim_utils.action_get_channelbag_for_slot`）。
- **mesh.from_pydata 是追加语义**：重建 cube 网格前必须 `mesh.clear_geometry()`，否则顶点叠加。
- **BB 端 snapshot id 优先 applier 反查**（Blender 上次推送的 payload id），回退 Group/Cube/Animation 的 uuid——否则经 Blender 推送过的工程拉回再推送会在 BB 端产生重复节点。**applier 应用 payload 时同样有 uuid 回退**（`indexUuidBones/indexUuidCubes` 全树索引，查找顺序「本会话表 → uuid 索引 → 新建」）：BB 原生工程 / 插件重启后推送，按 uuid 复用既有节点，不会复制一份（否则每次同步都重复）。
- **反向拉取的模型结构**：bb_root 合成根不建对象（Blender 侧顶层 bone/cube 无 parent，直接是场景级对象）；cube 带纹理时重建网格只保留 BB enabled 面，并写 UV 层（角映射查表 `_FACE_UV_CORNERS`，推导自 Blockbench `CubeFace.UVToLocal` 渲染语义，BB v 向下 → Blender v 向上翻转；face.rotation 应用角旋转）+ 材质（名保留，不含位图）。size 有负分量（BB 镜像）时面翻转。见 `importer.py`。
- **同步发送链路（2026-08 优化）**：同刻至多 1 个发送线程（`_sending` in-flight 去重；`_timer_callback` 在途时保留 `_dirty`，由 `_update_ui` 清标志后补发，不丢变更）。**`_outgoing_fp` 统一收进 `_start_send`（2026-08-07）**：所有发送入口（防抖/重试/立即同步）都经它设置，在途时不覆盖——`_update_ui` 成功时用它前移 ack 基线，入口漏设会让基线前移到旧值/None（回声推回或漏推）。**`_send` 线程必须捕获发送上下文（outgoing_fp/next_fps/scene_id），不读模块级（2026-08-07 竞态修复）**：stop() 清 `_sending` 后快速重新开启时，旧线程的 `_update_ui` 仍在 timer 队列，若读模块级会把**新**发送的 `_outgoing_fp`/`_pending_next_fps` 当自己的成功结果前移基线（内容不匹配 → 回声检测错乱）、且误清新发送的 `_sending`（并发发送）。修复：`_start_send` 递增 `_send_id`/`_active_send_id` 代际并捕获进 `_send` 线程，`_update_ui` 先比对 `send_id != _active_send_id` 直接丢弃；stop/unregister 递增代际使在途线程作废。**竞争窗口（_start_send 返回 False）时保留 `_dirty`**：在途 payload 不含本次变更，直接丢弃会永久丢编辑。**BL→BB 增量同步（2026-08-07，与 BB→BL sentFps 对称）**：watcher 维护 `_sent_fps`（per-object 指纹表）基线，`serializer.to_incremental(payload, prev_fps)` 只发变化对象 + deleted（首推/场景切换全量不带 deleted）；成功前移基线、失败重发全部未确认变化。**`_sent_fps` 必须绑定 scene_id（2026-08-07）**：切换 Blender 场景（复制场景时 blockblend_id 保留）后旧场景指纹表继续当 diff 基线会让旧对象全部进 deleted 被 BB 端误删——`_timer_callback` 与 `_retry_callback`（重试可能发生在用户切换场景之后，两处都要检查）检测 scene_id 变化强制 `_sent_fps = None` 全量首推，`ack_fingerprint`/`_update_ui` 同步更新归属 scene_id。**序列化失败保留 `_dirty` + 退避重试（2026-08-07）**：`_timer_callback` 的 `_dirty = False` 在 `_serialize` 之前清除，失败分支恢复 `_dirty = True` 并走 `_schedule_retry()`（`_retry_callback` 序列化失败同样继续退避）——失败后本次编辑的 depsgraph 事件已消费不会再次触发，不清则编辑静默丢失。client 经 `SyncClient.shared(port)` 单例复用连接（http.client + 锁；默认超时 3s（2026-08-07 从 1s 调大）——BB 端 apply 大 payload >1s 时 1s 把「服务器仍在处理」误判为失败 → 面板误报未连接 + 重试风暴；server 端 500 排查时回滚为 `Connection: close`，每次请求关闭——client 的 `will_close` 处理保证下次自动重建，连接失效重试一次）。几何序列化有指纹缓存（`serializer._geom_cache`，键含稳定 scene_id，覆盖矩阵/dims/name/id/父链/对象集合），动画另有 `_anim_cache`，两者解耦。**pivot 非中心时 cube origin 从 bound_box 反推（2026-08-07，`coord.cube_origin_from_bbox`）**：`pivot−size/2` 假设中心 pivot，非中心时 round-trip 不收敛（两端互相覆盖乒乓）；bound_box 不可用时回退旧公式。**BL→BB 增量同步（2026-08-07，与 BB→BL sentFps 对称）**：watcher 维护 `_sent_fps`（per-object 指纹表，`serializer.object_fingerprints`/`to_incremental`，与 BB 端 objectFingerprints 键约定一致 b:/c:/a: 前缀）；`_timer_callback`/`_retry_callback`/`sync_now` 统一经 `_start_send(payload, port, next_fps, outgoing_fp)` 发送——成功 `_update_ui` 前移 `_sent_fps`（`_pending_next_fps` 在途配套），失败重发全部未确认变化；首推/`ack_fingerprint` 重置为全量。**增量 payload 只带变化对象 + deleted（首推不带 deleted = 全量语义）**，BB 端 applier 识别 `payload.deleted !== undefined` → `incrementalDiff`（只 upsert payload 内对象 + 删 deleted，**不做差集**——否则「本次未发送的未变化对象」被 computeDiff 当 removed 误删，BL 编辑一个 cube → BB 全部 cube 被删）。BB 端 `serializeIncremental` 同理只序列化指纹变化对象 + **父链锚点展开**（`expandAncestors`：变化对象的父 bone/祖先即使未变化也进 payload，BL 端 parenting 找得到父，不摘挂到根）。
- **双向同步（2026-08-04 四期 v2，见 `docs/specs/2026-08-04-blockblend-bidirectional-sync.md`，取代分域权威）**：
  - 触发粒度 = 操作完成：BL 侧 `watcher._debounce_ms` 默认 **80ms**（props 属性默认，无偏好时兑底 500；编辑中 depsgraph 持续置脏、timer 重注册，静默才推）；BB 侧 **事件驱动、无轮询**（`Blockbench.on('finished_edit')`——`Undo.finishEdit()` 派发，一次拖动/编辑 = 一次事件；源码 `js/undo.js` + 类型 `custom/misc.d.ts` 双验证 2026-08-04）→ `markDirty` 重置 500ms 静默窗口；打开/新建工程由 `load_project`/`new_project` 事件触发。`decidePush(fp, baseline, dirtySince, lastFp, now)` 仍复用（指纹持续变化重置计时，防误推）。**已知限制：不走 Undo 的修改（控制台/脚本直接改属性、纹理绘制位图）不触发 BB → BL 同步**。**BB cube 序列化 origin/size 烘焙 inflate 与 stretch（2026-08-07，源码 adjustFromAndToForInflateAndStretch 同式）**：显示盒 = center ± (halfSize+inflate)·stretch，恒发 inflate=0；对象指纹含 stretch（否则增量同步漏推 stretch 变化）。
  - **BB → BL 推送**：`receiver.py` 本地 HTTP server **:32457**（固定端口），`POST /sync-reverse` 收快照入缓冲（接收线程），主线程 timer（200ms）消费 → `apply_snapshot`。接收线程**绝不碰 bpy 数据**（同 watcher 约束）。端口被占时 `receiver.start()` 返回 False，错误存入模块级 `receiver.start_error`（2026-08-07 起 N 面板明示——此前静默失败用户无感知）。**乱序/重复防护（2026-08-07）**：BB 推送带单调 `seq`（index.ts `nextSeq()`，**localStorage 持久化**——插件重载后继续递增，否则归零会被 BL 端 `_last_seq` 判 stale 全拒、同步静默失效）；receiver 在 `_pending_lock` 内按 `_last_seq` 拒绝 ≤ 已处理序号的旧包（check-then-set 原子，ThreadingHTTPServer 多 handler 线程）。被拒回 **200 + `stale: true`**：BB 端基线不动、不重试（旧包内容已被更新推送覆盖）。**apply 确认（2026-08-07）**：带 seq 的推送，receiver 主线程 apply 完成后经 threading.Event 通知 handler 线程——**200 = 已应用**（BB 增量基线 `sentFps` 可安全前移）；**500 = 应用失败/同步禁用/超时**（`APPLY_CONFIRM_TIMEOUT=8s`）→ BB 端基线不动。**BB 端失败退避重试（2026-08-07）**：推送失败/被拒 → 1s→2s→4s→8s→10s 指数退避重发**最新增量**（sentFps 未前移 → 重发全部未确认变化），BL 未启动/禁用/apply 失败时恢复后自动补发，不丢编辑；成功 `clearRetry`。**fetch 在途去重**：`pushing` 标志 + `repushPending`——在途期间的编辑完成后立即重推（receiver 后写者赢 + seq 拒绝兜底，本地去重更干净）。
  - **BB → BL 增量同步（2026-08-04 增量 v3）**：协议 version 3，`SyncPayload.deleted` 字段存在（含空数组）= 增量快照（只 upsert payload 内对象 + 删 deleted 列表），缺失 = 全量（keep_ids 差集删除，旧行为）。`objectFingerprints()` 产出 per-object 指纹（bone/cube 含 parent id，动画含 keyframe 细节），**cube 指纹含 UV 面/纹理（2026-08-07）**——BB 改贴图/展开/面 enabled 时增量 payload 必须带上（否则 BL 端 `blockblend_geom_sig` 不匹配也不重建，UV 永远旧）；纹理指纹 = name+width×height（`texSig`，2026-08-07 修）而非只用 uuid——纹理改名/改尺寸时 uuid 不变，旧指纹不触发增量 → BL 端材质名/`texture_size` 不更新；`serializeIncremental(prevFps)` 对比上次成功推送的表（index.ts `sentFps`）只带变化对象；首推/重载（空表）→ 全量；BB apply 成功后 sentFps 重置。手动「同步到 Blender」仍全量。**旧端（v2）收到 v3 会 400 拒绝——增量不会被旧端当全量误删**。BL 端 `_delete_named_objects`（增量删除，子先于父）/`_delete_named_actions`（删动画 action，只碰有 blockblend_id 的）。**增量动画的 bone 查找必须回退场景（2026-08-07 修「纯动画编辑丢失」）**：增量 payload 的 bones 只含变化对象，动画却全量序列化（含全部 bone 通道）——最典型形态是纯动画编辑（几何无变化 → bones 空数组）→ 旧实现 `_apply_animations` 只查 bone_objs（本轮 payload），每个通道都报「bone 不存在」→ 用户 keyframe 编辑完全丢失。修复：`is_incremental` 时 bone_objs miss 回退 `_find_by_id(scene, bone_id)`（未变化 bone 已在场景中）；全量模式不回退（bones 覆盖全部，避免命中删除竞态里的旧对象）。
  - **回环终止（方向感知，2026-08-04）**：BB 端 `onSync` apply 成功后 `pushBaseline = projectFingerprint()`（不推自己 apply 的结果）。**BB 端 pushSnapshot 成功后的基线 = 序列化快照时刻指纹（2026-08-07）**：`fnv1a([...r.nextFps.values()].join('|'))`，不是完成时的 `projectFingerprint()`——fetch 在途期间（几十 ms）用户继续编辑时，完成时指纹把新编辑并入基线 → 静默检测误判「已推送」→ 该编辑永久丢失（回归测试验证：旧逻辑下新用例 FAIL）。与 BL 端 `_outgoing_fp`（payload 快照指纹）语义一致。BL 端 **ack 基线**：`watcher._last_acked_fp` = 最后确认的序列化指纹（`coord.payload_fingerprint` = json sort_keys md5）；`_timer_callback` 序列化后对比——**相同 = 内容与 BB 推来一致（回声/幂等）→ 不推；不同 = BL 真实编辑 → 推**；推送成功（_update_ui ok）才前移基线，失败重试不丢。`receiver.apply` 成功后调 `watcher.ack_fingerprint()`（成本 = 一次全量序列化，apply 频率低可接受）。**BB 操作 → BL 单向，BL 操作 → BB 单向，无定时抑制**。
  - 冲突仲裁 = **后改者赢**（last-write-wins）：接收端直接 apply 对方快照，无冲突检测/提示。
  - **receiver 随 addon register 启动**（`__init__.py`），与「开启」开关无关——BB 推送不需要 BL 开同步。
  - 分域权威已移除：无 `bb_model_authority` 开关、无方向锁（watcher 全量序列化）、无 follow.py、无导入 JSON UI（`BlockBlendImportOperator` 类保留但不注册）。`protectModelDomain`（server.ts）保留兼容旧客户端（新客户端不裁剪不触发）。
- **错误报告遵循 Blender 惯例（2026-08-04）**：Operator 上下文（手动拉取/导入）用 `self.report({'ERROR'}, ...)` + `{'CANCELLED'}`（进 Info Editor——**唯一能写 Info 的通道**，非 Operator 调不了）；自动同步路径（timer/线程，无 operator 上下文）用 `print(f"[blockblend] ...")` + traceback（Blender 官方 addon 惯例，如 io_scene_gltf2）**并同时写入 `scene.blockblend_last_error`**（N 面板状态框）。全局兜底：`errors.py` 的 `sys.excepthook`（主线程 timer/handler 异常→console+面板）/ `threading.excepthook`（子线程→仅 console，线程不能碰 bpy），随 addon register/unregister 安装/恢复，幂等；**hook 自身绝不抛**（无 bpy/无 scene 时静默降级）。macOS 从 Finder 启动 Blender 时 stdout 被丢弃——print 只在从终端 `blender` 启动或打开 Console 编辑器时可见，这是平台限制不是 bug。新增错误点：面板 + print 两处都写；新增异常分支：让 excepthook 兜底。
- **scene_id 是稳定 id**（`Scene.blockblend_id`，随 .blend 保存，空时自动生成写回）而非场景名：重命名场景不触发 BB 端 sceneChanged 全清重建。改 scene_id 语义或几何指纹键时两者必须同步。

## 坐标系（最容易改错的地方）

Blender 右手系 Z-up → Blockbench 右手系 Y-up。映射（用户决策 2026-08-04 切回翻 X，预览一致）：

| Blender (x, y, z) | Blockbench |
|---|---|
| 位置/方向向量 | `[-x, z, y]`（X 翻号 + swap） |
| rotation（XYZ 欧拉弧度）| `[-deg(bx), deg(bz), deg(by)]` |
| size（dimensions）| `[dx, dz, dy]` 不翻号 |

翻 X 是保定向变换（行列式 +1）：Blender 右/前/上 → BB 右/前/上，预览不镜像。
2026-08-01 曾用 mcblend 语义 `[x,z,y]` 不翻号（swap 行列式 −1，BB 预览左右颠倒），
2026-08-04 用户实测后切回。mcimport/coord 均已同步，round-trip 恒等保持。

## 常用命令

```bash
# Python 测试（166 个，无需 Blender；3 个 importer 用例需 bpy，离线跳过）
.venv/bin/python -m pytest tests/

# TS 测试（59 个，无需 Blockbench）
cd blockbench_plugin && node --test *.test.ts

# 构建 Blockbench 插件 → dist/blockblend.js
cd blockbench_plugin && node build.mjs

# Blender add-on 无需打包：把 blender_addon/ 链接到 Blender addons 目录
#（或 VSCode 扩展开发模式），改完在 Blender 里刷新即可

# 跨语言联调（无需 GUI）
node --experimental-strip-types blockbench_plugin/e2e_harness.mjs
```

## 协议

- `POST /sync` — 全量快照（bones + cubes + animations），Blender 推送，Blockbench 按 id diff；payload 可带 `domains` 声明数据域（旧客户端兼容，新客户端恒全量）
- `POST /sync-reverse` — 增量/全量快照，Blockbench 推送，Blender 本地接收端（receiver.py :32457）按 id 合并；payload 可带 `seq`（单调序号，防乱序/重复）——带 seq 的推送回 200 表示**已应用**（确认语义），500 = 失败/禁用/超时（发送端退避重试）
- `GET /snapshot` — BB 全量快照（手动「同步到 Blender」）；`GET /snapshot?domains=model` 兼容旧客户端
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
| 双向同步 spec（四期 v2：操作完成粒度、后改者赢） | `docs/specs/2026-08-04-blockblend-bidirectional-sync.md` |
| 实现踩过的坑（改前必看） | spec §13（一期）/ 动画 spec §5-§6（二期） |
| 安装与使用 | `README.md` |
| 任务拆分历史 | `docs/plans/2026-07-30-blockblend.md`（已执行，顶部有差异说明） |
| 一期缺口优化（2026-08：稳定 id / 自动重试 / 错误诊断） | `docs/plans/2026-08-01-blockblend-phase1-gaps.md` |

## 已完成范围

一期：Blender → Blockbench 单向实时几何同步（cube/bone 增删改、变换、重命名、稳定 id、断连自动重试）。
二期：Empty 动画同步（action → Animation + Keyframe，采样式导出 + rest delta + 插值映射 + 时间模式 + 播放范围跟随）。
三期：反向同步（Blockbench → Blender）：面板「同步到 Blender」拉取 BB 工程全量快照（bones/cubes/animations）按 id 合并进当前场景，BB 为权威源；动画 keyframe delta → fcurve（rest + delta），id 经 applier 反查双向一致；bone 组 → Empty（顶层无 parent）、cube 带纹理时还原每面 UV 层与材质名、跳过 enabled=false 面、负尺寸翻转面。见 `docs/specs/2026-08-01-blockblend-reverse-sync.md`。
四期：双向同步 v2（BB ↔ Blender 双向、操作完成粒度、后改者赢）：BL 防抖推 BB（watcher 全量序列化）；BB 事件驱动（finished_edit）增量 POST /sync-reverse 到 BL receiver.py（:32457）；回环靠方向感知终止（BB 端 pushBaseline 重置 + BL 端 ack 基线指纹对比，无定时抑制）。动画双向（id = action.blockblend_id 稳定，M2）。见 `docs/specs/2026-08-04-blockblend-bidirectional-sync.md`。
未做：纹理位图随快照传输（材质名 + UV 已还原，贴图需用户手动指定）、冲突提示、NLA 多轨道、多会话。改这些属于新一期。
