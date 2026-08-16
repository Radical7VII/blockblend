# BlockBlend 设计文档：Blender → Blockbench 实时几何同步

- 状态：**第一期已交付并端到端验证通过**（2026-07-31）。6 项手动测试全过：bone 层级跟随、删除、重命名、旋转、暂停、多 cube。坐标映射在实际验证后修正为 `[-x, z, y]`（见 §5 修正）。
- 一期缺口已补齐（2026-08-01）：`blockblend_id` 稳定 id 真实注册 + 面板入口、断连自动指数退避重试、错误详情展示。见 §4.2、§6.3、§8、§13。
- 日期：2026-07-30
- 阶段：第一期（Blender 单向输出到 Blockbench）
- 参考项目：
  - [blockbench-mcp-plugin](https://github.com/jasonjgardner/blockbench-mcp-plugin) — Blockbench 内起 HTTP server 的可行路径与 UI 注册模式
  - [mcblend](https://github.com/Nusiq/mcblend) — Blender↔Bedrock 坐标转换、骨骼映射、Bedrock 格式约束

## 1. 目标与非目标

### 目标
- 在 Blender 中对 mesh/empty 的增删改、变换、重命名，能近实时（≤200ms 体感延迟）反映到 Blockbench 的 Bedrock 模型中。
- 支持大型场景（500+ cube）。
- 仅依赖各软件原生运行时：Blender 用自带 Python（无第三方包），Blockbench desktop 用其内置 Node `net` 模块。
- 协议简单、无状态、易调试。

### 非目标（第一期）
- 贴图、UV、材质、颜色的同步。
- Blockbench → Blender 的反向同步（第二期）。
- ~~动画同步~~（已于 2026-08-01 作为二期交付，见 `docs/specs/2026-08-01-blockblend-animation-sync.md`）。
- 多窗口/多会话并发同步。
- 自动安装配置（用户手动装两个插件）。

## 2. 已确认的决策

| 维度 | 决定 |
|---|---|
| 模型类型 | 方块/箱体，**Bedrock** 格式 |
| 同步时机 | 逐操作实时 + 防抖 80ms |
| 映射范围 | 同步整个场景 |
| cube 识别 | 每个 mesh 对象 = 一个 cube（取 bounding box） |
| 坐标单位 | 1 Blender unit = 1 block |
| 旋转处理 | 物体变换直接映射（允许任意欧拉角） |
| 传输方向 | Blockbench 起 HTTP server，Blender 主动 POST |
| 贴图 | 第一期不同步 |
| 骨骼策略 | **用 Empty（空物体）作为骨骼代理**；无 Empty 父级的 cube 归入默认根骨骼 `bb_root` |

## 3. 总体架构

```
┌─────────────────────┐     HTTP POST (loopback)      ┌──────────────────────────┐
│   Blender (add-on)  │ ───────────────────────────►  │  Blockbench (plugin)     │
│                     │  JSON { bones, cubes, ... }   │                          │
│  depsgraph 监听     │                               │  net server (:32456)     │
│  → 防抖 80ms        │  ◄─────────────────────────  │  → diff by id            │
│  → 序列化快照       │     200 OK / 错误码           │  → 增删改 Group/Cube     │
│  → urllib POST      │                               │  → 单次 Undo 记录        │
└─────────────────────┘                               └──────────────────────────┘
```

- Blender 是唯一的主动推送方。
- 传输是**全量快照**：每次推送当前场景的完整 bones+cubes 列表，Blockbench 端按 id 做 diff 决定增删改。无增量状态机、无漂移。

### 为何选全量快照而非增量事件

- **简单可靠**：Blender 端无影子状态、无失序恢复、无断连重连协议。
- **永不漂移**：每次推送就是当前真实状态，出 bug 时一眼定位。
- **性能足够**：500 cube 的 JSON 约 50KB，本地 loopback 传输 <5ms，Blockbench 按 id diff 重建约几十 ms，防抖 80ms 聚合后用户无感知。
- **可演进**：若后期真有性能瓶颈，Blockbench 端的 diff 逻辑可直接复用，升级为增量推送。

## 4. 传输协议

### 4.1 请求

- 方法：`POST`
- 路径：`/sync`
- 地址：`http://127.0.0.1:<port>/sync`（默认端口 `32456`）
- Content-Type：`application/json; charset=utf-8`
- Body：

```json
{
  "protocol": "blockblend",
  "version": 1,
  "source": "blender",
  "scene_id": "<blend 文件名或 'untitled'>",
  "scale": 1.0,
  "bones": [
    {
      "id": "bb_root",
      "name": "bb_root",
      "parent": null,
      "pivot": [0.0, 0.0, 0.0],
      "rotation": [0.0, 0.0, 0.0]
    },
    {
      "id": "<blender obj uuid>",
      "name": "<对象名>",
      "parent": "bb_root",
      "pivot": [0.0, 8.0, 0.0],
      "rotation": [0.0, 0.0, 0.0]
    }
  ],
  "cubes": [
    {
      "id": "<blender obj uuid>",
      "name": "<对象名>",
      "bone": "<所属 bone id>",
      "origin": [-8.0, 0.0, -8.0],
      "size": [16.0, 8.0, 16.0],
      "pivot": [0.0, 4.0, 0.0],
      "rotation": [0.0, 0.0, 0.0],
      "inflate": 0.0
    }
  ]
}
```

### 4.2 字段语义

- `id`：稳定标识，使用 Blender 对象的 `obj.as_pointer()`（会话内稳定；已注册的 `Object.blockblend_id` property 优先，随 .blend 保存、跨会话稳定，可在 N 面板「选中对象」节查看/编辑/随机生成）。跨重命名保持映射。`bb_root` 为保留的虚拟根骨骼 id。
- `scene_id`：用于 Blockbench 判断是否同一场景切换（切换场景时触发全量重建）。
- `scale`：Blender 米 → Blockbench 像素的换算系数，默认 16（1m=16px=1 格）。序列化时统一乘入 **pivot / size / origin**，接收端无需再乘。
- `bone.parent`：父 bone 的 id，`null` 表示挂到 `bb_root`。
- `cube.bone`：所属骨骼 id（取最近的 Empty 祖先；无则 `bb_root`）。
- `origin`：Bedrock cube 的最小角点（已转 Bedrock 坐标系）。
- `size`：Bedrock cube 的尺寸 `[sx, sy, sz]`。
- `pivot`：旋转中心（Bedrock 坐标系）。
- `rotation`：欧拉角，单位**度**，`[rx, ry, rz]`。
- `inflate`：膨胀量，首期恒为 0.0，预留。

### 4.3 响应

- 成功：`200 OK`，body `{"ok": true, "applied": {"bones": N, "cubes": M}}`
- 协议不匹配：`400`
- server 内部错误：`500`，body `{"ok": false, "error": "..."}`

### 4.4 健康检查

- `GET /health` → `200 {"ok": true}`，供 Blender 探测连接状态。

## 5. 坐标转换规则（Blender → Blockbench/Bedrock）

Blender 与 Blockbench 都是右手系，但「朝上」的轴不同（Blender Z，Blockbench Y）。
纯 swap 两轴会**翻转旋向**（手性改变），导致 Blockbench 预览镜像、旋转方向相反。
因此必须翻一个轴来补偿。实测验证采用 **X 翻号** 的映射：

| 量 | 转换 |
|---|---|
| 任意方向/位置向量 `[x, y, z]` | `[-x, z, y]`（X 翻号，Z→Y，Y→Z） |
| bone/cube pivot（位置） | 局部位置 `R_parent⁻¹ · (t_child − t_parent)`（t 为世界 translation），套用 `[-x, z, y]`，再乘 `scale` |
| bone/cube rotation | **相对最近 Empty 祖先**的局部 euler `matrix_world @ ancestor.matrix_world.inverted()` → `.to_euler('XZY')` 分量 `[bx, by, bz]` → `[-deg(bx), deg(bz), deg(by)]` |
| cube size | 对象 `dimensions`（world space）`[dx, dy, dz]` → `[dx, dz, dy]` **不翻号**（长度非负），再乘 `scale` |
| cube origin | `pivot - size / 2`（pivot 已乘 scale，故 origin 自然带正确单位） |

> **局部变换而非世界变换**：Blockbench/Bedrock 的层级模型中，子节点的 `origin`/`rotation`
> 是相对父 bone 的局部值。序列化必须送「子相对最近 Empty 祖先」的局部变换
> (`obj.matrix_world @ ancestor.matrix_world.inverted()`)，否则父转 θ、子继承 θ 后
> payload 又写 θ，Blockbench 端叠成 2θ。无 Empty 祖先时（挂 `bb_root`）等价于世界变换。

### 为什么 X 翻号而不是 Y 或 Z

- mcblend 用纯 `.xzy` swap + 仅 rotation 翻一位，因为它写文件给引擎解析，引擎有自己的补偿，不在乎 Blockbench 内部预览的镜像。
- 我们要求 Blockbench 预览**视觉一致**，必须在向量层翻一个轴。选 X 是因为验证后 Blender 顶视图朝向与 Blockbench 默认视角一致。
- size 不翻号：size 是沿轴长度，翻号会让 `to < from` 破坏 cube 几何；origin/pivot 翻号已通过 `pivot - size/2` 自然传递到 from/to。

### 嵌套层级

- Empty 可作为另一个 Empty 的子对象，形成 bone 层级。bone 的 pivot/rotation 取其相对世界坐标（Blockbench 的 Group pivot 本就是世界坐标语义）。
- mesh 的 `bone` 字段 = 沿 parent 链向上找到的第一个 Empty 的 id；找不到则 `bb_root`。

### 单位与取整

- `1 Blender unit = 1 block`。Bedrock 的 `size` 字段接受小数，首期**不强制取整**，保留几何精度。
- 若用户希望像素对齐，可在后续版本加「取整」开关。
  > **2026-08-01 判定：不做。** 取整属破坏性精度操作（Blender 1.3m → 42px 与源几何不一致），与「保留几何精度」的默认设计冲突；像素对齐是建模习惯，应由用户在 Blockbench 侧处理。见 `docs/plans/2026-08-01-blockblend-phase1-gaps.md` 更正说明。

## 6. Blender add-on 设计

### 6.1 技术约束
- 纯 Python，Blender 自带解释器。
- 零第三方依赖：仅用 `urllib.request`、`json`、`threading`、`bpy`、`mathutils`。

### 6.2 模块划分

```
blender_addon/
├── __init__.py      # bl_info + register/unregister
├── props.py         # Scene 属性：enabled, port, debounce_ms, paused, last_sync, last_error
├── coord.py         # 坐标转换纯函数（可单测）
├── serializer.py    # 遍历场景 → 构建 bones/cubes
├── watcher.py       # depsgraph handler + 防抖 timer
├── client.py        # HTTP POST（子线程）
└── ui.py            # N 面板
```

### 6.3 关键流程

1. **监听**：注册 `bpy.app.handlers.depsgraph_update_post`，回调中检查变更对象是否为 MESH/EMPTY，是则标记 dirty 并（重新）启动防抖 timer。
2. **防抖**：用 `bpy.app.timers.register`，间隔 `debounce_ms`（默认 80ms）。timer 触发时若仍 dirty，执行序列化；否则取消。
3. **序列化**（主线程，必须）：遍历 `bpy.context.scene.objects`，分类为 Empty（→bone）和 MESH（→cube），计算坐标，输出协议 JSON。
4. **发送**（子线程）：`urllib.request.urlopen` POST，超时 1s。失败不静默：可读错误（HTTP 错误码 + server error body，或连接失败原因）写入 `blockblend_last_error`。
5. **自动重试**：失败后按 `1s→2s→4s→8s→10s` 指数退避（封顶 10s）在主线程调度重试 timer，重试时重新序列化+发送（全量快照幂等）；成功清零。暂停/关闭同步时取消重试。
6. **状态回写**：成功/失败写入 Scene 属性，UI 面板显示（状态、上次同步时间、最近错误）。

### 6.4 注意事项
- 访问 bpy 数据**必须**在主线程；序列化在主线程完成后，把纯 dict 丢给子线程发送。
- depsgraph 回调非常高频（拖动时每帧多次），防抖是硬需求。
- 发送失败不应弹窗（会刷屏），仅更新面板状态指示。
- 只处理 `obj.type in ('MESH', 'EMPTY')`，跳过 curve/camera/light/armature 等。
- 检测 parent 循环，跳过环上的对象。

## 7. Blockbench plugin 设计

### 7.1 技术约束
- TypeScript，用 **esbuild + npm** 构建为单文件 `dist/blockblend.js`（`node build.mjs`）。
- 依赖：`blockbench-types`（dev）、无运行时第三方依赖。
- 复用 blockbench-mcp-plugin 的 `requireNativeModule("net")` 模式起 TCP server。
- 注意：Node 原生 `--experimental-strip-types` 不支持 TS parameter property（`constructor(private x)`），构造函数须用显式字段赋值。

### 7.2 模块划分

```
blockbench_plugin/
├── index.ts         # BBPlugin.register
├── server.ts        # net TCP server + 极简 HTTP 解析
├── diff.ts          # 新旧快照 diff（纯函数，可单测）
├── applier.ts       # 调用 Blockbench API 应用 diff
├── types.ts         # 协议 TypeScript 类型
├── package.json
└── tsconfig.json
```

### 7.3 server
- `requireNativeModule("net")` 创建 TCP server，监听 `127.0.0.1:32456`。
- 手写极简 HTTP：读 Content-Length，截 body，路由 `POST /sync`、`GET /health`。
- 不引入完整 HTTP 框架，保持轻量。

### 7.4 diff 逻辑（纯函数）
输入：上一次应用的快照 `prev`（按 id 索引）、新快照 `next`。输出：
- `bones.added/removed/updated`
- `cubes.added/removed/updated`

判定 updated 的条件：比较 name/bone/origin/size/pivot/rotation 字段，任一变化即更新（可用字段拼接的 hash 快速比较）。

### 7.5 applier（应用变更到 Blockbench）
- **就绪检查**：仅要求 Outliner 就绪（`Array.isArray(Outliner.root)`）。**不要求 Bedrock 格式**（2026-08-16 放宽：apply 用 Blockbench 通用 outliner API，非 Bedrock 工程也能同步；此前 `Format.id !== 'bedrock'` 直接跳过应用，避免污染其他格式项目——已废弃）。
- **顺序**：先处理 bones（added → 建 Group，updated → 改属性，removed → 连同子级删除），再处理 cubes。
- **bone → Group**：`new Group({ name, origin: pivot, rotation })`；parent 通过 `parent` 字段查找已建 Group。
- **cube → Cube**：`new Cube({ name, from, to, rotation, origin })`；`from = origin`，`to = origin + size`；`addTo: boneGroup`。
- **removed**：`cube.remove()` / `group.remove()`。
- **Undo**：整个 diff 包进单次 `Undo.initEdit({...})` / `Undo.finishEdit('BlockBlend sync')`，避免拖动一次产生几百条 undo。
- **scene_id 变化**：若 `scene_id` 与上次不同，先清空再全量应用。

### 7.6 设置
- 端口固定为 32456（首期未在 Blockbench Settings 暴露配置项；如需改端口，改 `index.ts` 常量后重建）。
- 加载时 `Blockbench.showQuickMessage` 提示监听端口。

## 8. 错误处理与边界

| 情况 | 处理 |
|---|---|
| Blockbench 未启动 / server 未开 | Blender POST 失败，面板显示「未连接」+ 错误详情，不弹窗；按指数退避自动重试（1s→…→10s 封顶），成功后清零 |
| Blender 未推送 | Blockbench 正常待命 |
| 非 mesh/empty 对象 | 序列化跳过 |
| cube bbox 非整数 | 保留小数 |
| 嵌套 Empty + mesh 混合 | Empty 链为 bone 层级；mesh 归属最近 Empty 祖先 |
| parent 循环 | 序列化时检测并跳过环 |
| 无工程打开（Outliner 未就绪） | 返回 500，Blender 端面板显示「HTTP 500: <error>」并退避重试 |
| 协议 version 不匹配 | 返回 400，Blender 端面板显示「HTTP 400: <error>」并退避重试 |
| 发送超时 | 1s 超时，丢弃本次并调度退避重试 |

## 9. 项目结构

```
blockblend/
├── blender_addon/
│   ├── __init__.py
│   ├── props.py
│   ├── coord.py
│   ├── serializer.py
│   ├── watcher.py
│   ├── client.py
│   └── ui.py
├── blockbench_plugin/
│   ├── index.ts
│   ├── server.ts
│   ├── diff.ts
│   ├── applier.ts
│   ├── types.ts
│   ├── package.json
│   └── tsconfig.json
├── protocol/
│   └── schema.json          # 协议 JSON Schema（双端参考）
├── tests/
│   ├── test_coord.py        # 坐标转换单测（纯 Python，离 Blender）
│   ├── test_serializer.py   # 序列化快照测试
│   └── test_diff.ts         # Blockbench diff 逻辑单测
├── docs/
│   └── specs/
│       └── 2026-07-30-blockblend-design.md
└── README.md
```

## 10. 测试策略

- **coord.py 单测**（纯 Python，`pytest`）：给定 matrix_world（用 mathutils 构造），断言输出 Bedrock 向量。覆盖：单位立方体、单轴旋转、嵌套 parent、负缩放、非整数尺寸。
- **serializer 快照测试**（`pytest`，mock bpy 对象）：断言序列化 JSON 结构。
- **diff.ts 单测**（`node --test --experimental-strip-types`）：给定 prev/next 快照，断言 added/removed/updated 正确。
- **跨语言联调**（`blockbench_plugin/e2e_harness.mjs`）：Node 起 server，Python 序列化器+client 打它，验证协议 roundtrip。
- **端到端手动验证**：
  1. 装 Blockbench 插件 → 打开 Bedrock 项目。
  2. 装 Blender add-on → 新建场景加几个 Cube + Empty 层级。
  3. 开启同步 → 拖动 cube → 观察 Blockbench 实时更新。
  4. 500 cube 压测 → 测延迟与帧率（目标：<300ms 体感，Blockbench 不卡死）。

## 11. 后续路线（非本期）

> 2026-08-01 更新：动画同步已作为二期交付（见 `2026-08-01-blockblend-animation-sync.md`），从路线图移除。

1. **反向同步**（Blockbench → Blender）：Blockbench 端监听模型变更，POST 回 Blender；Blender 起 HTTP server。
2. **贴图/UV 同步**：导出贴图 PNG，同步 UV。
3. **增量推送**：若全量快照在大场景下有性能问题，升级为增量 + 定期全量校准。
4. **多会话**：支持同时连多个 Blockbench 窗口。

## 12. 决策记录（开放问题已定夺）

以下 3 个问题在呈现设计后未收到明确反对，按推荐默认值定夺，便于直接进入实现。用户可随时要求调整。

1. **Undo 策略：整次 diff 合并为单条 Undo 记录。**
   - 理由：拖动一次 cube 会触发几十次 depsgraph 回调，若每次都进 undo 栈，用户撤销时要点几十次。合并为单条 `BlockBlend sync` 既可撤销最近一次同步，又不污染历史。
2. **手动全量同步按钮：提供。**
   - Blender N 面板加「立即同步」按钮，除自动防抖外可手动触发。断连恢复后一键对齐很实用。
   - > 2026-08-01 更新：按钮已移除，职责并入控制按钮（「开启/停止/暂停」单次按钮，替换原勾选开关）。自动同步只响应场景变更，首次开启时 Blockbench 端会保持空白，故「开启」= enabled 置 True 即立即推送一次全量快照（`props.py:_on_enabled_changed`）；已开启时再点「开启」= 手动对齐重推；「停止」取消排队 timer/重试（`watcher.py:stop`）。
3. **暂停同步开关：提供。**
   - Blender N 面板加「暂停」复选框。勾选时 watcher 不触发序列化，便于临时编辑不影响 Blockbench。

## 13. 实现踩坑记录（供未来维护参考）

以下为实现过程中踩过、且**未来改动时极易重蹈**的陷阱。改相关模块前先看这里：

1. **Blender `bpy.types.Object` 没有 `.uuid` 属性**。用 `obj.as_pointer()`（会话内稳定）或自定义 `blockblend_id` property。见 `serializer.py:_obj_id`。
2. **Blender add-on `__init__.py` 不能顶层 `from . import props, watcher, ui`**——会触发 `import bpy`，导致离线 pytest collection 失败。必须把子模块 import 延迟到 `register()` 内部。
3. **Blockbench Cube 属性更新必须用 `cube.extend({...})` + `Canvas.updateAll()`**。逐个赋值 `cube.from = ...` 只改数据不触发 mesh 重建，视图不刷新。
4. **坐标映射必须是 `[-x, z, y]` 不是纯 `[x, z, y]`**。纯 swap 破坏右手性，Blockbench 预览镜像、旋转反向。mcblend 用纯 swap 是因为它写文件给引擎解析，引擎自带补偿；我们要求预览视觉一致，必须翻一个轴。见 §5。
5. **Node `--experimental-strip-types` 不支持 TS parameter property**（`constructor(private x: T)`）。server.ts 构造函数用显式字段赋值。
6. **`requireNativeModule('net')` 仅 Blockbench desktop 可用**。web 版无此 API，插件加载时检测并提示。
7. **单位换算必须对 pivot 和 size 同时乘 `scale`，不能只乘 size**。早期实现只在 `cube_size_from_dims` 乘了 scale，`pivot_from_translation` 没乘 → cube 变大但位置仍是米单位，导致尺寸/位置比例错乱、cube 飘移。1 Blender 米 = 16 Blockbench 像素（一格），故 `blockblend_scale` 默认 16.0 而非 1.0。`origin = pivot - size/2` 因 pivot 已乘 scale而自动带正确单位。
8. **子节点必须送局部变换，不能送世界变换；且位置与旋转要分开算**。早期实现 `_matrix_parts` 直接取 `matrix_world`，父 Empty 转 45°、子 mesh 继承 45°（世界旋转）后 payload 里父和子的 rotation 都是 45°，Blockbench 端父 bone 转 45° + cube 自带 45° 叠成 90°（用户报告「转 45 变 90」）。
   - **局部旋转** = `(obj.matrix_world @ ancestor.matrix_world.inverted()).to_euler('XZY')` —— 消掉父旋转，得到子自身旋转。这部分用矩阵乘的 euler 分解是对的。
   - **局部位置** = `R_parent⁻¹ · (t_child − t_parent)` —— **不能**用上面那个矩阵的 `to_translation()`！它等于 `R_child·(−t_parent)+t_child`，在父有旋转时会把子的世界旋转卷进位置，导致 pivot 随父旋转漂移（用户报告「pivot point 跟着动」）。Bedrock 语义要求 cube 的 pivot/from/to 数值在 bone 未旋转的局部坐标系里固定，cube 视觉上跟着 bone 转。
   - 见 `_local_matrix_parts` 与 `_apply_rot_inv`。无 Empty 祖先时（挂 `bb_root`）回退世界变换。
9. **`urllib.request.urlopen` 对 4xx/5xx 抛 `HTTPError`，不会返回响应对象**。早期实现只捕获 `URLError`/`OSError`，server 返回 400（协议不匹配）时错误详情被吞成「连接失败」。必须单独 `except urllib.error.HTTPError` 并读 `e.read()` 提取 server 的 error body。见 `client.py:_extract_error`。
10. **Blender `UILayout.label()` 没有 `tooltip` 参数**（签名只有 text/text_ctxt/translate/icon/icon_value）。想给 label 加悬停提示会直接 `TypeError`，且只在真实 UI 渲染时触发、headless 验证发现不了。tooltip 机制属于 operator 的 `description` 与 prop 的 `description`，label 只能换 icon 或截断文本。见 `ui.py` 状态框。
