# Blender 源码原理与编辑事件文档

Blender 侧操作/事件模型研究索引。改 watcher / 同步触发逻辑、研究 Blender 端「一次编辑如何完成」时先看这里。

- **`01-operator-edit-lifecycle.md`** — Blender 编辑操作 = Operator + modal 生命周期：移动/缩放/旋转(G/R/S)的事件链、confirm/cancel 对应事件(默认 keyconfig 实证)、「一次编辑 = 一步 undo」边界、Python 可观测信号、对 blockblend 同步触发设计的指导。

依据版本：Blender **5.2.0 LTS**（官方仓库 `v5.2.0` tag 源码 + 本机 `/Applications/Blender.app/Contents/Resources/5.2` 自带默认 keyconfig，2026-09-06 核对）。
