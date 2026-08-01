# BlockBlend

Blender → Blockbench 的实时几何同步。在 Blender 中建模（mesh/empty 的增删改、变换、重命名），近实时（防抖 80ms）同步到 Blockbench 的 Bedrock 模型。二期已加入 Empty 动画同步（action/fcurve → Blockbench Animation + Keyframe）。

Blender 单向输出到 Blockbench。双向同步与贴图同步在后续路线。

## 架构

```
Blender (add-on)  ──HTTP POST──►  Blockbench (plugin)
  depsgraph 监听                    net server :32456
  防抖 80ms                         按 id diff
  全量快照序列化                    增删改 Group/Cube/Animation
  (几何 + 动画)                     单次 Undo 记录
  urllib POST (子线程)
```

- Blockbench 起 HTTP server，Blender 主动推送。
- 全量快照 + Blockbench 端 id diff：无状态、无漂移、易调试。
- 坐标映射 `[-x, z, y]`（Blender 右手系 Z-up → Blockbench 右手系 Y-up，翻 X 补偿手性）。
- 动画同步（二期）：Blender 的 Empty 动画（`action` + `fcurves`）采样式导出为 Blockbench Animation；keyframe 值相对 rest pose 的 delta，坐标映射与几何一致；插值 LINEAR→linear / CONSTANT→step / BEZIER→catmullrom。

## 安装

### Blockbench 插件

1. 构建（首次或更新后）：
   ```bash
   cd blockbench_plugin
   npm install
   node build.mjs
   ```
   生成 `dist/blockblend.js`。
2. 打开 Blockbench desktop → File → Plugins → Load Plugin from File → 选 `blockbench_plugin/dist/blockblend.js`。
3. 新建 Bedrock 项目（File → New → Bedrock）。状态栏会提示「BlockBlend 监听 :32456」。

### Blender add-on

1. 把 `blender_addon/` 目录放入 Blender 的 addons 目录（macOS：`~/Library/Application Support/Blender/<版本>/scripts/addons/`），或在 VSCode 里用 Blender 扩展开发模式直接链接仓库目录。
2. Blender → Edit → Preferences → Add-ons → 找到 BlockBlend → 勾选启用。
3. N 面板（右侧侧栏）出现「BlockBlend」标签页。

## 使用

1. 两端都打开并加载插件。
*2. Blender N 面板 BlockBlend：点「开启」（端口/缩放/防抖在 偏好设置 > Add-ons > BlockBlend；默认端口 32456 需与 Blockbench 一致）。
3. 在 Blender 中建模：Add > Mesh > Cube（同步为 Blockbench cube），Add > Empty（同步为 bone/Group）。把 Cube parent 到 Empty 可建立 bone 层级。
4. 拖动、旋转、缩放、增删、重命名——Blockbench 实时跟随。
5. **动画同步**：给 Empty 添加关键帧动画（选中 Empty → 按 I 插入 location/rotation/scale keyframe），开启同步后 Blockbench 出现同名 Animation，可在 Blockbench 动画模式播放/编辑。

### 面板控件

- **开启 / 停止 / 暂停**：单次按钮。「开启」= 启动同步并立即推送一次全量快照，之后实时跟随变更；已开启时再点「开启」= 手动对齐（重推一次）。「停止」= 停止同步（取消排队推送与重试，不再响应场景变更）；未开启时「停止/暂停」置灰。「暂停」= 暂停/恢复自动同步（暂停时编辑不影响 Blockbench，按钮变「继续」）。
- **时间模式**：动画 keyframe 时间映射——「帧号」= 相对 Blender 播放范围起点偏移（frame_start 映射到 Blockbench 帧 0，默认）；「时间换算」= 动画首帧归一化到 0。
- **状态框**：「已连接 / 未连接」+ 上次同步时间；失败时显示详细错误（HTTP 错误码 / 连接失败原因）；动画警告（如「N 个 mesh 动画未同步」）也在此显示。
- **选中对象（仅选中时显示）**：BlockBlend ID 编辑 + 「生成随机 ID」。留空 = 会话内指针 id（重开文件会变）；设置/修改 id 后会自动推送，Blockbench 端按新 id 重建该对象。

### 偏好设置（Preferences > Add-ons > BlockBlend）

- **端口**：HTTP 端口，需与 Blockbench 插件一致，默认 32456。
- **缩放**：Blender unit → block 比例，默认 16.0（1 Blender unit = 16px = 1 格）。
- **防抖(ms)**：操作后等待多久再推送，默认 80。

## 验证状态

端到端手动测试全过（2026-07-31，一期几何）：

1. Empty 作为 bone，cube parent 到它——Group 创建并跟随移动
2. 删除 cube——Blockbench 对应 cube 消失
3. 重命名——cube 名同步
4. 旋转——方向一致（含 X 翻号补偿）
*5. 暂停——点「暂停」后操作不影响 Blockbench，点「继续」恢复
6. 多 cube——不同位置/尺寸都正确

动画同步已在真实 Blender 5.1 冒烟验证（2026-08-01）：Empty 关键帧动画 → Blockbench Animation 创建/更新/删除、时间模式切换、播放范围变更触发重新同步（length 跟随）。

自动化测试：Python 57 + TypeScript 19，全部通过。

## 已知限制

- 仅同步几何（cube 的 from/to/rotation/pivot/name + bone 层级）与 Empty 动画。贴图、UV、材质不同步。
- **动画仅 Empty（bone）可同步**：Bedrock 格式只有 bone 能动画，mesh 的动画被忽略并在面板提示（Blockbench 官方约束）。
- 动画只读活动 action（NLA 多轨道不展开）；共享 action 的多个 Empty 合并为一个 Blockbench Animation。
- **动画 length 跟随 Blender 播放范围**（`(frame_end−frame_start)/fps`），不是 keyframe 覆盖范围；改 Blender 时间轴起止帧会触发重新同步。keyframe 时间相对播放范围起点偏移（帧 0 < frame_start 时 clamp 到 0）。
- Blender BEZIER 插值降级为 Blockbench catmullrom（视觉近似，非精确贝塞尔）。
- 动画级 diff 整条重建：在 Blockbench 手动编辑的动画会被下次同步覆盖（Blender 是权威，与几何一致）。
- Blockbench 端整次 diff 合并为单条 Undo（设计决策，避免拖动产生几百条 undo）。
- cube 的 `size` 保留小数，不强制取整。
- Blockbench 格式必须是 Bedrock；切到其他格式会提示并跳过应用。
- 单窗口同步（连一个 Blockbench 实例）。
- 断连后自动重试：发送失败按 1s→2s→4s→8s→10s 指数退避（封顶 10s），成功后清零；无需手动干预。

## 开发

### 项目结构

```
blockblend/
├── blender_addon/        # Blender add-on（纯 Python）
│   ├── coord.py          # 坐标转换纯函数（可单测，无 bpy 依赖）
│   ├── serializer.py     # 场景 → 协议 payload
│   ├── client.py         # HTTP POST（子线程）
│   ├── watcher.py        # depsgraph + 防抖 timer
│   ├── props.py / ui.py  # 属性与 N 面板
│   └── __init__.py
├── blockbench_plugin/    # Blockbench 插件（TypeScript + esbuild）
│   ├── types.ts          # 协议类型
│   ├── diff.ts           # 快照 diff（纯函数，可单测）
│   ├── server.ts         # net TCP + 极简 HTTP
│   ├── applier.ts        # 应用 diff 到 Blockbench
│   ├── index.ts          # BBPlugin.register 入口
│   └── build.mjs
├── protocol/schema.json  # 协议 JSON Schema
├── tests/                # Python 单测
└── docs/                 # 设计文档与实现计划
```

### 跑测试

```bash
# Python（需 pytest）
python -m venv .venv && .venv/bin/pip install pytest
.venv/bin/python -m pytest tests/

# TypeScript（在 blockbench_plugin/ 下）
node --test --experimental-strip-types *.test.ts
```

### 跨语言联调（无需 GUI）

```bash
# 终端 1：起 Node server（mock Blockbench 全局）
node --experimental-strip-types blockbench_plugin/e2e_harness.mjs

# 终端 2：用 Python 序列化器 + client 打它
.venv/bin/python -c "..."   # 见 blockbench_plugin/e2e_harness.mjs 顶部注释
```

## 设计文档

- [设计 spec](docs/specs/2026-07-30-blockblend-design.md)
- [动画同步 spec（二期）](docs/specs/2026-08-01-blockblend-animation-sync.md)
- [实现计划](docs/plans/2026-07-30-blockblend.md)
- [二期动画实现计划](docs/plans/2026-08-01-blockblend-animation-sync.md)

## 后续路线

1. 反向同步（Blockbench → Blender）
2. 贴图 / UV 同步
3. 增量推送（若大场景有性能瓶颈）
4. 多会话（同时连多个 Blockbench 窗口）
