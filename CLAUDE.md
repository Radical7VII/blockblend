# BlockBlend — Agent 工作须知

Blender → Blockbench 实时几何同步。Blender add-on（Python）+ Blockbench plugin（TypeScript），HTTP JSON 协议，端口 32456。

## 硬边界（违反就是 bug）

- **Blender 端访问 bpy 数据必须在主线程**。序列化在主线程完成后，纯 dict 交子线程发送。`watcher.py`。
- **`bpy.types.Object` 没有 `.uuid`**。id 由插件自动生成 uuid 写回 `blockblend_id`（随 .blend 持久），序列化仅当空才写。`serializer._obj_id`。
- **`__init__.py` 子模块 import 必须延迟到 `register()` 内部**。顶层 import 拉 bpy，破坏离线 pytest。
- **Blockbench Cube 更新必须 `cube.extend({...})` + `Canvas.updateAll()`**。逐属性赋值不触发 mesh 重建。
- **AddonPreferences 属性必须类内注解声明**（`port: bpy.props.IntProperty(...)`），运行时赋值读回 `_PropertyDeferred` 不生效。低频设置（端口/缩放/防抖）在 Preferences，面板只留高频控件。
- **坐标映射翻 X**（用户 2026-08-04 决策，保定向预览一致）：位置/向量 `[-x, z, y]`；旋转 `(-rad(rx), rad(rz), rad(ry))`，`rotation_mode='XZY'`；size 不翻号。**写 `rotation_euler` 前必须先设 `rotation_mode='XZY'`**（复用路径漏设 → 分量数值对但视觉错乱）。推导见 reverse-sync spec §5、§10.12。
- **pivot 恒为模型坐标（未旋转绝对，相对模型根）**。Blender 端用**标准 parent**（非 keep-transform）：location = 模型坐标差，子随父移动/旋转（与 BB 一致）。序列化发模型坐标（`_model_position` 递归），**不发世界位置**（父旋转下 BB 沿局部轴移）。见 `serializer._model_position` / reverse-sync spec §10.11。
- **cube origin 从 bound_box 反推**（`coord.cube_origin_from_bbox`）。`pivot−size/2` 假设中心 pivot，非中心时双向乒乓永不收敛。`_obj_sig`/`_cube_geom_sig` 含角点签名防缓存 stale。见 reverse-sync spec §5.1。
- **cube 复用重建比几何签名不比 dims**（`_cube_geom_sig` = origin/size/pivot/UV 面矩形/旋转/纹理的 str）。BB 移动 cube 盒子只改 from/to（源码 `moveElementsInSpace`），origin 变而 dims 不变 → 旧实现漏重建（Blender 不动）。UV/纹理变化同样触发重建。ID 属性禁嵌套 tuple，签名存 str。
- **局部变换必须左乘**（`ancestor⁻¹ @ obj`，即 R_parent⁻¹·R_child）。右乘是世界旋转差，父旋转下 BB 显示绕父局部轴。**scale 通道同样左乘**（`_local_matrix_scale`）。euler 链路：Blender `'XZY'` ↔ Three `'ZYX'`（互为倒序）+ 轴映射 `[-bx,bz,by]`。见 reverse-sync spec §10.12。
- **rest 检测用记录值不读属性**（`blockblend_rest_loc/rot`）。挂 action 的对象被求值驱动，读 `obj.location` 把动画姿态当 rest → fcurve 累积漂移。
- **增量同步不删动画**：BB 增量 payload 总带 `animations`，`_apply_animations` 的旧 action 差集删除只在全量执行；增量删动画走 `payload.deleted`。否则一次几何增量清掉全部动画。
- **增量动画 bone 查找回退场景**：增量 payload bones 只含变化对象，但动画全量序列化 → `_apply_animations` bone_objs miss 时回退 `_find_by_id`（全量模式不回退，避免命中删除竞态旧对象），否则纯动画编辑（bones 空）keyframe 全丢。
- **Blockbench 端必须是 Bedrock 格式 + Outliner 就绪**（`applier.ensureBedrock`：`Format.id==='bedrock'` 且 `Array.isArray(Outliner.root)`）。否则 addTo 抛 "reading 'add'" → HTTP 500。
- **`requireNativeModule('net')` 仅 desktop 版**。web 版检测并提示。
- **动画 keyframe 帧号不做 scene.frame range 裁剪**：默认 frame_start=1 会吞掉帧 0（动画整个丢失）。播放范围只决定 length 与 time 偏移。
- **动画 length 跟随播放范围** `(frame_end−frame_start)/fps`。改范围后指纹须含 frame_start/end，watcher 要识别播放范围变化（scene id 是 type None 会被 MESH/EMPTY 过滤吞）。
- **keyframe 增删的 depsgraph 事件只含 Action 数据块**（type=None），会被「只认 MESH/EMPTY」过滤吞掉 → 加 `isinstance(id, bpy.types.Action)` 分支。
- **反向动画 keyframe 值是 rest delta**（BB 源码验证：showDefaultPose 复位后 `bone.rotation += kf值`）。Blender fcurve = rest + 映射(delta)，逐轴。见 reverse-sync spec §5.2。
- **Blender 5.x：自定义属性用 item 语法**（`action['blockblend_id']=id`，`getattr` 5.x 读不到）；**Action 无 `.fcurves`**（keyframe 在 slots），读写 fcurve 经 `_fcurves_for`（`action_get_channelbag_for_slot`）。
- **`mesh.from_pydata` 是追加语义**：重建前必须 `mesh.clear_geometry()`。
- **删 action 前必须先 `_unassign_action`**：真实 bpy 对 users>0 的 action `remove()` 抛 `RuntimeError: must have zero users`，而 `_remove_action` 把它静默吞掉 → 动画在 BL 端没删，下次正向推送又序列化回 BB，**删除被回环复活**。增量删除（`_delete_named_actions`）与全量差集删除都要解绑。测试桩必须模拟 users 计数，否则这类 bug 离线不可见。
- **`_apply_material` 材质槽非空要替换不是跳过**：改纹理经 `_cube_geom_sig` 触发重建，但 `clear_geometry()` 不清材质槽 → 只在空槽 append 会留下「UV 是新纹理、材质槽是旧纹理名」的不一致。
- **BB 端 snapshot id 优先 applier 反查**，回退节点 uuid；applier apply 同样 uuid 回退（`indexUuidBones/Cubes` 全树索引），否则每次同步复制一份。
- **applier 里所有 bone 引用都走 `resolveBone`**（会话表 → uuid → 持久化 idMap 三级回退），不只对象自身：父挂载（bone/cube）与动画通道同样要回退。BB 插件重载后会话表清空而 BL 不感知（`_sent_fps` 仍在）继续发增量，未变化的父 bone 不在 payload 里 → 只查 `boneNodes` 必 miss → `addTo('root')` 把整个层级摘挂到根，且错误层级被下一次 BB→BL 推送回灌 Blender（双向污染），直到 BL 重推全量才自愈。
- **发送链路**：同刻至多 1 个发送线程（`_sending` 去重，在途保留 `_dirty` 不丢变更）；**`_outgoing_fp`/`_sent_fps` 统一在 `_start_send` 设置**（入口漏设 → ack 基线错位回声）；**`_send` 线程捕获发送上下文不读模块级**（用 `_send_id` 代际丢弃 stop 后旧线程的 `_update_ui`）——**捕获值必须经 `Thread(args=...)` 显式传入**，漏传则线程体 TypeError、`_sending` 永久卡 True，之后所有推送被静默跳过，同步彻底死掉（2026-08-13 回归；测试 mock 掉 `Thread.start` 时看不见，必须有真线程+真 socket 的端到端用例）；序列化失败保留 `_dirty` + 退避重试（不清则编辑静默丢失）；client 超时 3s（BB apply 大 payload >1s）。
- **`_sent_fps` 必须绑 scene_id**：切换场景（id 保留）后旧指纹表当 diff 基线 → 旧对象全进 deleted 被误删。scene_id 变化强制 `_sent_fps=None` 全量首推。
- **错误报告**：Operator 用 `self.report({'ERROR'},...)`（唯一写 Info Editor 的通道）；timer/线程用 `print('[blockblend]...')` + 写 `scene.blockblend_last_error`（面板状态框）；`errors.py` 装 `sys/threading.excepthook` 兜底（子线程不能碰 bpy）。macOS Finder 启动丢 stdout 是平台限制。
- **scene_id 是稳定 id**（`Scene.blockblend_id`）非场景名：重命名场景不触发 BB 端全清重建。改 scene_id 语义/指纹键时两者同步。

## 双向同步（四期 v2，详见 `docs/specs/2026-08-04-blockblend-bidirectional-sync.md`）

- **触发 = 操作完成**：GL 防抖 80ms（无偏好兑底 500）；BB 事件驱动 `finished_edit`（`Undo.finishEdit()` 派发）→ 500ms 静默。不走 Undo 的修改（控制台/脚本/纹理绘制）不触发 BB→GL（已知限制）。BB cube 序列化 origin/size 烘焙 inflate+stretch（源码 `adjustFromAndToForInflateAndStretch` 同式），指纹含 stretch。
- **回环终止 = 方向感知**：BB apply 后重置 pushBaseline（不推自己 apply 结果）；GL `ack_fingerprint` 基线对比（序列化指纹 == BB 推来内容 → 回声/幂等不推）。**BB 端基线 = 序列化快照时刻指纹**（非完成时指纹，否则吞在途编辑）。GL 端基线前移只在推送成功时。
- **BB→GL 确认协议**：BB 推送带单调 `seq`（localStorage 持久化），receiver 拒旧包回 `200+stale`（基线不动不重试）；apply 完成回 **200=已应用** / **500=失败/禁用/超时**（`APPLY_CONFIRM_TIMEOUT=8s`）；BB 失败退避重试（1→2→4→8→10s）+ fetch 在途去重（`repushPending`）。**「被更新推送覆盖」= stale 不是失败**：排队中的旧包被新包 supersede 时回 `200+stale`（holder 置 `stale` 标志），回 500 会让 BB 端退避重试、重试又去 supersede 新包，白白多轮往返。协议级坏包（非法 JSON / `deleted` 等字段非 list）回 **400**，不是 500——500 会让发送端对永久性坏包无限重试。
- **增量同步 v3**：`SyncPayload.deleted` 字段存在 = 增量（只 upsert payload 内对象 + 删 deleted，**不做差集**——否则未发送的未变化对象被误删）；缺失 = 全量。旧端 v2 收 v3 → 400 拒绝。**两端对称增量**：GL `_sent_fps`/`to_incremental` ↔ BB `sentFps`/`serializeIncremental`（变化对象 + deleted，首推/场景切换全量）。BB 端增量加父链锚点展开（`expandAncestors`：挂 bone 的 cube 不摘挂根）。cube 指纹含 UV 面/纹理（`texSig`=name+w×h 非 uuid，纹理改名/改尺寸也触发）。
- **冲突 = 后改者赢**（last-write-wins），无检测/提示。receiver 随 addon register 启动（`__init__.py`，与「开启」开关无关，BB 推送不需 GL 开同步）。分域权威已移除（无 `bb_model_authority`/方向锁/follow.py/导入 JSON UI；`protectModelDomain` 保留兼容旧客户端）。
- **BB 端生命周期必须清干净**：`onunload` 要清 `retryTimer`（`clearRetry()`）+ 重置 `pushing`/`repushPending`/`dirtySince`，并置 `unloaded` 让 `pushSnapshot` 入口短路。漏清则退避期禁用/重载后定时器到期仍 POST，且在途 fetch 的 `finally` 会再补一次推送；`pushing` 不重置则重载后每次编辑都被判在途、永不推送。
- **工程切换用 `projectEpoch` 作废在途基线**：`onProjectChange` 清 `sentFps` 的同时自增 epoch，`pushSnapshot` 成功回调发现 epoch 变了就**不前移** `sentFps`/`pushBaseline`。否则在途推送的成功回调会把**旧工程**指纹表写回刚清空的表，`repushPending` 触发的推送变成「带 deleted 的增量」，破坏「切工程首推必须全量」不变量。
- **server 必须挂 `on('error')`**：`EADDRINUSE` 是异步 error 事件，无监听器时 EventEmitter 抛未捕获异常且 `start()` 的 Promise 永不 settle → 「端口被占用」提示永不出现，用户开第二个 Blockbench 实例时插件静默失效。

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
# Python 测试（201 个，无需 Blender；3 个 importer 用例需 bpy，离线跳过）
.venv/bin/python -m pytest tests/

# TS 测试（81 个，无需 Blockbench）
cd blockbench_plugin && node --test --experimental-strip-types *.test.ts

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
