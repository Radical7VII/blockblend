# BlockBlend — Agent 工作须知

Blender → Blockbench 实时几何同步。Blender add-on（Python）+ Blockbench plugin（TypeScript），HTTP JSON 协议，端口 32456。

## 硬边界（违反就是 bug）

- **Blender 端访问 bpy 数据必须在主线程**。序列化在主线程完成后，把纯 dict 丢给子线程发送。见 `watcher.py`。
- **Blender `bpy.types.Object` 没有 `.uuid`**。对象 id 由插件自动生成 uuid 并写回 `blockblend_id`（随 .blend 跨会话持久，无需人工干预）；序列化时仅当为空才写，值不变不写（避免多余 RNA 更新事件）。见 `serializer.py:_obj_id`。
- **Blender add-on `__init__.py` 子模块 import 必须延迟到 `register()` 内部**。顶层 `from . import props` 会拉入 `bpy`，破坏离线 pytest。
- **Blockbench Cube 更新必须用 `cube.extend({...})` + `Canvas.updateAll()`**。逐属性赋值不触发 mesh 重建。
- **AddonPreferences 属性必须类内注解声明**（`port: bpy.props.IntProperty(...)`）。运行时赋值不生效，读回 `_PropertyDeferred`。低频设置（端口/缩放/防抖）在 Preferences > Add-ons 操作，面板只留高频控件。
- **坐标映射（用户决策 2026-08-04 切回翻 X）**：位置/向量 `[-x, z, y]`（X 翻号 + swap，保定向行列式 +1，Blender/Blockbench 预览方向一致）；旋转 Blender 分量 = `(-rad(rx), rad(rz), rad(ry))`，rotation_mode='XZY'；size 不翻号（长度）。见 `coord.py`。⚠️ 2026-08-01 曾改用 mcblend 语义 `[x,z,y]` 不翻号（其 swap 是镜像变换，Blockbench 里模型左右颠倒），2026-08-04 用户实测确认后切回翻 X，偏离 mcblend 导出算法。
- **pivot 恒为绝对坐标（相对模型根）**——BB/Bedrock 语义（group.origin/cube.origin 直接是绝对值）。Blender 端位置存储也用 mcblend keep-transform：location = 绝对 pivot，parent 时 `matrix_parent_inverse = parent.matrix_world.inverted()` 抵消父变换（子世界 = 绝对 pivot，父旋转变化时子跟随）。见 `importer.py:_parent_bone`。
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
- **同步发送链路（2026-08 优化）**：同刻至多 1 个发送线程（`_sending` in-flight 去重；`_timer_callback` 在途时保留 `_dirty`，由 `_update_ui` 清标志后补发，不丢变更）。client 经 `SyncClient.shared(port)` 单例复用连接（http.client + 锁；server 端 500 排查时回滚为 `Connection: close`，每次请求关闭——client 的 `will_close` 处理保证下次自动重建，连接失效重试一次）。几何序列化有指纹缓存（`serializer._geom_cache`，键含稳定 scene_id，覆盖矩阵/dims/name/id/父链/对象集合），动画另有 `_anim_cache`，两者解耦。
- **分域权威协议（2026-08-04 四期，见 `docs/specs/2026-08-04-blockblend-bb-model-authority.md`）**：`SyncPayload.domains?: ('model'|'animation')[]`，缺省 = 全量（旧客户端向后兼容）。模型权威模式（`Scene.blockblend_bb_model_authority`）：
  - Blender → BB 只推 `domains: ['animation']`（serializer 域裁剪，bones/cubes 发空）；**BB 端 server 在 route 层用 `onSnapshot()`（BB 自身当前工程）填充几何**（`server.ts: protectModelDomain`），几何 diff 恒空 → BB 模型永不被 Blender 空/旧几何覆盖。**不要**把域过滤挪进 applier（applier↔snapshot 循环依赖）。
  - BB → Blender 模型跟随：`follow.py` 子线程 `GET /snapshot?domains=model`（跳过动画序列化）→ 主线程 timer（1s）→ 模型域指纹（bones+cubes md5）变化才 `apply_snapshot(..., domains=('model',))`（**不应用动画域**——BB 快照动画是 Blender 推过去的旧数据，应用会覆盖正在编辑的动画）。
  - **方向锁（watcher）**：模型权威模式 `_has_relevant_change` 只放行 Action 数据块 / 有 `animation_data.action` 引用的 MESH/EMPTY；无动画引用的几何变化忽略（用户拖 Empty 摆 pose 不推回 BB）。
  - **增量对账（importer）**：`_upsert_bone/_upsert_cube` 已有对象且 name/transform/dimensions 与目标一致时跳过写入/重建（rest 未变不写 transform 是动画不跳的前提）；dimensions 读不到（depsgraph 未刷新）时保守重建（方向安全）。
  - **rest 重映射（importer `_remap_rest_fcurves`）**：bone rest 变化且有动画引用时，先平移该对象 action 的 location/rotation_euler fcurve（新 rest − 旧 rest），再改 rest——保持 keyframe delta 不变，BB 动画数据不漂移。`kp.co[1]` 真实 bpy 是可变 Vector；离线 fake 是 tuple，需 try/except 重建。
  - **动画 id 统一（M2，serializer `_action_id`）**：动画 id = `action.blockblend_id`（首次序列化生成 uuid 写回，item 语法），不再用 action.name——改名不删旧建新、反向拉取按 id 复用同一 action、BB 端按 uuid 复用原生 Animation（applier.addAnimation 加 AnimationItem uuid 回退）。`_anim_fingerprint` 必须含 blockblend_id（id 变化失效缓存）。**存量 action 首次升级后 id 从 name 变 uuid → BB 端一次性删旧建新（最终一致，可接受）**。
  - **孤儿 action 清理（M2，serializer `prune_orphan_actions`）**：清理「有 blockblend_id 且无任何对象引用」的 action；用户自建（无 id）与共享 action 不碰。只在 watcher 动画推送路径调用（主线程），follow 模型跟随不调（bone 删除后动画数据保留，避免误删）。
  - **Blender 端无「只读」强制**：模型权威模式只是方向锁忽略几何回推；用户拖模型对象不报错，下下次 BB 快照变化时被覆盖（漂移提示留 M2）。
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
# Python 测试（132 个，无需 Blender；3 个 importer 用例需 bpy，离线跳过）
.venv/bin/python -m pytest tests/

# TS 测试（42 个，无需 Blockbench）
cd blockbench_plugin && node --test *.test.ts

# 构建 Blockbench 插件 → dist/blockblend.js
cd blockbench_plugin && node build.mjs

# Blender add-on 无需打包：把 blender_addon/ 链接到 Blender addons 目录
#（或 VSCode 扩展开发模式），改完在 Blender 里刷新即可

# 跨语言联调（无需 GUI）
node --experimental-strip-types blockbench_plugin/e2e_harness.mjs
```

## 协议

- `POST /sync` — 全量快照（bones + cubes + animations），Blender 推送，Blockbench 按 id diff；payload 可带 `domains` 声明数据域（缺省全量）
- `GET /snapshot` — BB 全量快照；`GET /snapshot?domains=model` — 只拉几何（模型跟随用）
- `GET /health` — 健康检查
- 默认端口 32456（loopback）
- 协议 schema：`protocol/schema.json`

## 深入文档

| 想知道 | 去哪看 |
|---|---|
| 设计全貌、坐标推导、协议字段 | `docs/specs/2026-07-30-blockblend-design.md` |
| 动画同步 spec（采样/rest delta/插值/时间模式/播放范围） | `docs/specs/2026-08-01-blockblend-animation-sync.md` |
| 反向同步 spec（BB → BL 拉取、rest delta 双向、id 反查、合并语义） | `docs/specs/2026-08-01-blockblend-reverse-sync.md` |
| 分域权威 spec（四期：BB 模型权威 + Blender 动画权威 + BB 导出） | `docs/specs/2026-08-04-blockblend-bb-model-authority.md` |
| 实现踩过的坑（改前必看） | spec §13（一期）/ 动画 spec §5-§6（二期） |
| 安装与使用 | `README.md` |
| 任务拆分历史 | `docs/plans/2026-07-30-blockblend.md`（已执行，顶部有差异说明） |
| 一期缺口优化（2026-08：稳定 id / 自动重试 / 错误诊断） | `docs/plans/2026-08-01-blockblend-phase1-gaps.md` |

## 已完成范围

一期：Blender → Blockbench 单向实时几何同步（cube/bone 增删改、变换、重命名、稳定 id、断连自动重试）。
二期：Empty 动画同步（action → Animation + Keyframe，采样式导出 + rest delta + 插值映射 + 时间模式 + 播放范围跟随）。
三期：反向同步（Blockbench → Blender）：面板「同步到 Blender」拉取 BB 工程全量快照（bones/cubes/animations）按 id 合并进当前场景，BB 为权威源；动画 keyframe delta → fcurve（rest + delta），id 经 applier 反查双向一致；bone 组 → Empty（顶层无 parent）、cube 带纹理时还原每面 UV 层与材质名、跳过 enabled=false 面、负尺寸翻转面。见 `docs/specs/2026-08-01-blockblend-reverse-sync.md`。
四期：分域权威（BB 做模型、Blender 做动画、BB 导出）：`blockblend_bb_model_authority` 开关开启后模型域 BB 权威自动跟随（follow.py 轮询 + apply_snapshot 增量对账 + rest 重映射），Blender 几何回推关闭（方向锁），动画域照常 Blender → BB 实时；协议 `domains` 裁剪 + BB 端几何保护（protectModelDomain）。M2：动画 id 统一为 action.blockblend_id（改名稳定 + applier 动画 uuid 复用）+ 孤儿 action 清理（prune_orphan_actions）。见 `docs/specs/2026-08-04-blockblend-bb-model-authority.md`。
未做：纹理位图随快照传输（材质名 + UV 已还原，贴图需用户手动指定）、BB 编辑动画域反向（动画始终以 Blender 为源）、NLA 多轨道、多会话。改这些属于新一期。
