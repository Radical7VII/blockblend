# BlockBlend — Agent 工作须知

Blender → Blockbench 实时几何同步。Blender add-on（Python）+ Blockbench plugin（TypeScript），HTTP JSON 协议，端口 32456。

## 硬边界（违反就是 bug）

- **Blender 端访问 bpy 数据必须在主线程**。序列化在主线程完成后，把纯 dict 丢给子线程发送。见 `watcher.py`。
- **Blender `bpy.types.Object` 没有 `.uuid`**。用 `obj.as_pointer()`（会话内稳定）。见 `serializer.py:_obj_id`。
- **Blender add-on `__init__.py` 子模块 import 必须延迟到 `register()` 内部**。顶层 `from . import props` 会拉入 `bpy`，破坏离线 pytest。
- **Blockbench Cube 更新必须用 `cube.extend({...})` + `Canvas.updateAll()`**。逐属性赋值不触发 mesh 重建。
- **AddonPreferences 属性必须类内注解声明**（`port: bpy.props.IntProperty(...)`）。运行时赋值不生效，读回 `_PropertyDeferred`。低频设置（端口/缩放/防抖）在 Preferences > Add-ons 操作，面板只留高频控件。
- **坐标映射 `[-x, z, y]`**（位置/方向向量）。纯 swap 会镜像。size 不翻号（长度）。见 `coord.py`。
- **Blockbench 端格式必须是 Bedrock**（`Format.id === 'bedrock'`）。否则跳过应用。
- **`requireNativeModule('net')` 仅 desktop 版可用**。加载时检测，web 版提示。

## 坐标系（最容易改错的地方）

Blender 右手系 Z-up → Blockbench 右手系 Y-up。为保持视觉一致翻 X：

| Blender (x, y, z) | Blockbench |
|---|---|
| 位置/方向向量 | `[-x, z, y]` |
| rotation（XYZ 欧拉弧度）| `[-deg(bx), deg(bz), deg(by)]` |
| size（dimensions）| `[dx, dz, dy]` 不翻号 |

mcblend 用纯 swap 是因为它写文件给引擎、不在乎预览镜像。我们要求预览一致，必须翻一个轴。详见 spec §5。

## 常用命令

```bash
# Python 测试（19 个，无需 Blender）
.venv/bin/python -m pytest tests/

# TS 测试（7 个，无需 Blockbench）
cd blockbench_plugin && node --test --experimental-strip-types *.test.ts

# 构建 Blockbench 插件 → dist/blockblend.js
cd blockbench_plugin && node build.mjs

# Blender add-on 无需打包：把 blender_addon/ 链接到 Blender addons 目录
#（或 VSCode 扩展开发模式），改完在 Blender 里刷新即可

# 跨语言联调（无需 GUI）
node --experimental-strip-types blockbench_plugin/e2e_harness.mjs
```

## 协议

- `POST /sync` — 全量快照（bones + cubes），Blender 推送，Blockbench 按 id diff
- `GET /health` — 健康检查
- 默认端口 32456（loopback）
- 协议 schema：`protocol/schema.json`

## 深入文档

| 想知道 | 去哪看 |
|---|---|
| 设计全貌、坐标推导、协议字段 | `docs/specs/2026-07-30-blockblend-design.md` |
| 实现踩过的坑（改前必看） | spec §13 |
| 安装与使用 | `README.md` |
| 任务拆分历史 | `docs/plans/2026-07-30-blockblend.md`（已执行，顶部有差异说明） |
| 一期缺口优化（2026-08：稳定 id / 自动重试 / 错误诊断） | `docs/plans/2026-08-01-blockblend-phase1-gaps.md` |

## 第一期范围

已完成：Blender → Blockbench 单向实时几何同步（cube/bone 增删改、变换、重命名）。
未做：贴图/UV、反向同步（Blockbench → Blender）、动画、多会话。改这些属于新一期。
