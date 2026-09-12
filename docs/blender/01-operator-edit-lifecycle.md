> 2026-09-12 勘误：`undo_post` 不在 `ED_undo_push_op()` 新建 undo 步时触发，只通知实际撤销后的恢复。本文旧推导中「确认触发 undo_post」不成立。现役实现由 `Window.modal_operators` 门控和 `_on_gate_poll` 检测确认/取消收尾，另由 undo/redo handlers 同步恢复结果。已在 Blender 5.2 GUI 验证未确认不推、确认更新、取消不变；详见 [验证记录](../specs/2026-09-12-confirm-sync-audit.md)。下文保留历史研究，涉及 undo_post 的旧结论均以上述勘误为准。

# 01 — Blender 编辑操作生命周期与确认事件（同步触发设计指导）

> 依据：Blender **5.2.0 LTS** 源码（GitHub `blender/blender` tag `v5.2.0`）+ 本机安装版自带默认 keyconfig（2026-09-06 核对）。源码路径均省略 `source/blender/editors/` 或 `source/blender/windowmanager/` 前缀，见「源码检索路径」。
> 背景：BlockBlend 想只在「编辑操作被 confirm(左键/回车) 或 cancel(右键/Esc) 收尾后」才同步到 Blockbench，MOUSEMOVE 拖拽过程中不同步。

---

## 1. 指导结论（先看这里）

1. **Blender 的编辑操作 = operator（算子）**，不是「某属性变化」。一次 G/R/S（移动/缩放/旋转，及 gizmo 拖拽、挤出、雕刻/绘制笔刷、UV/曲线/节点拖拽等）= **一个 modal operator 实例**，靠一套**离散状态机**在 confirm/cancel 收尾。
2. **confirm = 左键按下 / 回车 / 小键盘回车 / 空格**；**cancel = 右键 / Esc**。命中后算子以 `OPERATOR_FINISHED` 或 `OPERATOR_CANCELLED` 结束。
3. **confirm 收尾的每个（注册了 undo 的）编辑算子会推一步 undo** → Python 侧 `bpy.app.handlers.undo_post` 在算子结束那一刻同步触发一次。这是「一个确认的编辑操作」最贴近的可观测边界。
4. **cancel 先把数据恢复原值再收尾，不推 undo** → 内容回到操作前，对同步天然无差异。
5. **`depsgraph_update_post` 不是完成信号**：拖拽中每帧鼠标移动都会触发（值在变）。现有「80ms 防抖 ≈ 操作完成」只在拖拽**连续**时近似成立——拖拽中停顿 >80ms 会把中间态推出去。要「只在 confirm/cancel 后同步」，必须**门控中间态**。
6. **Python 无「内置算子完成」的通用事件**，但有可靠等价物：**活动模态算子列表**（`Window.modal_operators`，5.2 实证可用）+ **undo 步进**。推荐做法见 §6。

Blockbench 侧是对称的：BB 每次编辑 = `Undo.finishEdit` → `finished_edit` 事件（`docs/blockbench/09-edit-infra.md` §2.2/§8）。Blender 侧没有同名事件，但「一算子一步 undo」就是等价边界。

---

## 2. G/R/S 的事件链（源码对照）

```
按 G ─keymap 命中─▶ TRANSFORM_OT_translate.invoke
                     ├─ 记录 t->launch_event = GKEY          transform.cc:2026-2027
                     ├─ WM_event_add_modal_handler            transform_ops.cc:invoke
                     └─ 返回 OPERATOR_RUNNING_MODAL ──▶ 事件循环接管

模态期间每个 wmEvent 都进 transformEvent()             transform.cc:1078
```

### transformEvent 分发（transform.cc）

| 事件 | 代码 | 效果 |
|---|---|---|
| `MOUSEMOVE` | transform.cc:1101-1108（`TRANS_STARTING → TRANS_RUNNING`、`applyMouseInput`） | **每帧预览变化**；每帧 DEG 更新 → depsgraph 逐帧触发 |
| `CONFIRM`（见 §3 键位） | transform.cc:1119-1121 `case TFM_MODAL_CONFIRM: t->state = TRANS_CONFIRM` | 走完成路径 |
| `CANCEL` | transform.cc:1114-1116 `case TFM_MODAL_CANCEL: t->state = TRANS_CANCEL` | 走取消路径 |
| 松开启动键（仅鼠标启动且 release-confirm） | transform.cc:1487-1490、1333-1337 | 松开左键即确认（gizmo/点击拖拽的体验） |
| 轴/面约束、吸附、Shift 约束等 | `EVT_MODAL_MAP` 各 case | 只改行为，不结束 |

每次事件后 `transformApply → transformEnd`（transform.cc:2274）统一收口：

```
transformEnd (transform.cc:2274)
├─ state==TRANS_CANCEL  → restoreTransObjects() 恢复原值(2284) → OPERATOR_CANCELLED
└─ state==TRANS_CONFIRM → special_aftertrans_update()(自动关键帧等) → postTrans()
                         → OPERATOR_FINISHED
```

`transform_modal`（transform_ops.cc:412）收尾后：FINISHED/CANCELLED → `transformops_exit` 释放（transform_ops.cc:481-488）。

### 四种启动方式

- **热键**（G/R/S）→ 后续按**左键(PRESS)即 CONFIRM**（默认 keymap，见 §3）。
- **gizmo 点击拖拽** → `release_confirm`，松开左键确认（transform_generics.cc:542-557 `T_RELEASE_CONFIRM`）。
- **其它工具挤出/滑移** → 多数以 transform 收尾，同一套 CONFIRM/CANCEL。
- **非模态**（菜单/删除/属性面板输入）→ `invoke→exec→FINISHED` 一次完成，无确认手势，但也「一算子一步 undo」。

---

## 3. 「按左键确定」的确切键位 —— 默认 keyconfig 实证

本机 Blender 5.2 自带 `scripts/presets/keyconfig/keymap_data/blender_default.py`（≈6156 行起 **Transform Modal Map**，所有 `TRANSFORM_OT_*` 共用，Preferences → Keymap 可改）：

```python
("CONFIRM", {"type": 'LEFTMOUSE',   "value": 'PRESS', "any": True}, None),  # ← 按左键确定
("CONFIRM", {"type": 'RET',         "value": 'PRESS', "any": True}, None),  #   回车
("CONFIRM", {"type": 'NUMPAD_ENTER',"value": 'PRESS', "any": True}, None),  #   小键盘回车
("CONFIRM", {"type": 'SPACE',       "value": 'PRESS', "any": True}, None),  #   空格
("CANCEL",  {"type": 'RIGHTMOUSE',  "value": 'PRESS', "any": True}, None),  # ← 右键取消
("CANCEL",  {"type": 'ESC',         "value": 'PRESS', "any": True}, None),  #   Esc
```

命中后 wm 把事件转成 `EVT_MODAL_MAP + TFM_MODAL_CONFIRM/CANCEL`，进入 §2 分支。C 源码里 modal items 与默认值注释见 transform.cc:809-948（代码注释给的是 RET=CONFIRM / ESC=CANCEL / G/R/S 模式切换 / MMB 自动约束，运行时以 keyconfig 数据为准）。

### confirm/cancel 后 wm 层收尾（wm_event_system.cc）

```
modal 返回 FINISHED
└─ wm_operator_finished() (1282)
   └─ ot->flag & OPTYPE_UNDO → ED_undo_push_op() (1306-1313)   ← 推一步 undo（同步触发 undo_post）
modal 返回 CANCELLED
└─ 直接 WM_operator_free (2731-2733)，无 undo push            ← 值已恢复，不留痕
```

变换算子全部带 `OPTYPE_REGISTER | OPTYPE_UNDO | OPTYPE_BLOCKING`（transform_ops.cc:856 起），故**每个确认的 G/R/S/gizmo 操作 = 恰好一步 undo**；取消无新步骤。

---

## 4. 「贯彻始终」：整个 Blender 都是同一构型

- 连续编辑工具（变换、挤出、倒角、刀切、滑移、UV/曲线/节点、雕刻/绘制笔刷）全是「modal 运行 → confirm/cancel 收尾」，undo 步进与算子一一对应。
- 非模态操作（删除、加物体、菜单按钮）`invoke→exec→FINISHED` 一次完成，同样是「一算子一步 undo」。
- 本仓库已经在用这个边界：导入 modal「完成靠算子 UNDO 自动推单步撤销」、BB 端「整次 diff 合并单条 Undo」（CLAUDE.md、spec §9.4）。
- **反向侧**：Blockbench 的 `Undo.finishEdit → finished_edit`（docs/blockbench/09 §2.2）每次编辑一次事件，与 Blender undo 步进同构。

---

## 5. Python 侧可观测信号（哪个体现实「完成」）

| 信号 | 拖拽过程中 | confirm 完成时 | cancel 时 | 是完成信号？ |
|---|---|---|---|---|
| `depsgraph_update_post` | **每帧触发**（值在变） | 也触发一次（终态） | 也触发（恢复原值） | ❌ 只是内容流 |
| `Window.modal_operators`（含 `TRANSFORM_OT_*`） | 有活动算子 | 列表变空 | 列表变空 | ✅ 起止可检测 |
| `undo_post` / `redo_post` | 不触发 | **每次确认恰好一次**（wm 源码 §3） | 不触发 | ✅ 贴近「确认完成」 |
| 内容指纹对比 | 中间值 | 终态 | = 操作前 | ✅ cancel 被回声吞掉 |

注意：**不走 undo 的修改**（控制台/脚本直接写属性、纹理绘制）不触发 `undo_post`，需 depsgraph/轮询兜底（现 CLAUDE.md 已列此限制）。

---

## 6. 对 blockblend 同步触发设计的指导

### 现状与问题

现链路（watcher.py：`depsgraph_update_post` 注册 ~1117 → `_on_depsgraph_update` → `_mark_dirty`(~247) → 80ms 防抖 → 发送）：depsgraph 在拖拽**中途**也触发，防抖只在事件流连续时近似「操作完成」——**拖拽中停顿 >80ms 会推中间态**。§1.5。

> 已实现（watcher.py，2026-09-06）：depsgraph 路径经 `_request_sync()` 门控 +
> 20ms `_on_gate_poll` 收尾补发；另挂 **`undo_post`/`redo_post` handler
> （`_on_undo_post`）** 作为权威提交信号——确认的编辑算子（含变换 confirm）在 wm 层
> `ED_undo_push_op` 时触发，不依赖算子探测，拖拽中无 undo 步故不会在 MOUSEMOVE 触发；
> `_timer_callback` 也带门控（拖拽前遗留防抖续跑，不推中间态）。**生效前提：Blender 里
> 必须重载 addon（重启 Blender 或 Add-ons 里勾掉再勾上），否则跑的是旧代码。**

要点：
- 检测用 `Window.modal_operators`（`bpy.context.window_manager.windows[i].modal_operators`，Blender 5.2 headless 实证为 `bpy_prop_collection`）。
- 判断必须在 `try/except` 内、失败回退「不过滤」——避免检测异常反而漏同步。
- 离线测试桩（MagicMock bpy）迭代 `modal_operators` 会异常 → 门控自动失效，不影响既有 watcher 测试。
- **分通道，不要一刀切**：
  - 几何/动画 → confirm/cancel 边界（本门控）。
  - 可见性 → 常驻 250ms 轮询（hide 不产生 depsgraph，CLAUDE 硬边界），与门控正交。
  - Pose 拖拽实时位移 → 已停用（`_send_pose_preview`/`_on_pose_timer` 为空壳，2026-08-23 弃：实时位移会带动 bone 下 cube 错位）；动画只同步 keyframe 数据（插帧 → Action/对象事件 → 主同步）。门控不改变此现状。
  - 纹理绘制/脚本修改 → 无 undo、无模态算子，只能靠 depsgraph 兜底（照旧）。

### 待真机验证项

1. `Window.modal_operators` 在目标 Blender 的行为：confirm/cancel 后是否立即清空、是否列出 gizmo 与 `TRANSFORM_OT_*` 之外的所有拖拽工具。
2. confirm 收尾后是否**必然**再无 ungated depsgraph 事件（决定是否必须靠门控轮询补 flush，还是 undo_post 更省）。
3. 纯视角导航（VIEW3D walk/fly/orbit 等）是否以 modal op 出现——若是，需加入门控忽略前缀，避免把脚本变更拖到导航结束。

---

## 7. 源码检索路径

- Blender 源码（tag `v5.2.0`）：
  - `source/blender/editors/transform/transform.cc`（`transformEvent` ~1078；`transformEnd` 2274；`launch_event` 2026）
  - `source/blender/editors/transform/transform_ops.cc`（`transform_modal` 412；算子 flag `OPTYPE_UNDO` 856+）
  - `source/blender/editors/transform/transform_generics.cc`（`T_RELEASE_CONFIRM` 542-557）
  - `source/blender/windowmanager/intern/wm_event_system.cc`（modal 收尾 2719-2733；`wm_operator_finished` 1282/1306）
- 默认 keyconfig：Blender 应用内 `scripts/presets/keyconfig/keymap_data/blender_default.py`（Transform Modal Map ≈6156）
- 参考实现：docs/blockbench/09（BB 侧 finished_edit / undo 快照）
- 社区实证：Blender StackExchange Q283247（depsgraph 在 G 拖拽期间逐帧触发、无内置完成事件）
