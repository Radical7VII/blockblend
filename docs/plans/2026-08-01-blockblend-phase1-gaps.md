# BlockBlend 一期缺口优化实现计划

**Goal:** 补齐一期缺口 #1 #4 #5 #6（`blockblend_id` 稳定 id、自动重连、错误诊断、像素取整），全部为 Blender add-on 端改动。

> **实施更正（2026-08-01）**：#6 像素取整在实现后被判定为不合适并已移除——它是 spec §5 的预留增强项而非真实缺口，且取整属破坏性精度操作，与「保留几何精度」的默认设计冲突。仅交付 #1 #4 #5。本计划中 Task 2/3/5 的取整部分作废。

**Architecture:** 四块改动互不耦合，均遵循现有「纯函数可离线单测 / bpy 相关仅 register」分层：
- client.py 的 `post_sync` 改为返回 `(ok, error)`，新增纯函数 `next_retry_delay`（指数退避）。
- serializer.py 的 `serialize_scene` 增加 `round_pixels` 参数。
- props.py 注册 `Object.blockblend_id`、`Scene.blockblend_round_pixels`、`Scene.blockblend_last_error`。
- watcher.py 在发送失败后调度退避重试 timer，把错误详情写回 `last_error`。
- ui.py 增加选中对象 id 编辑/生成、取整开关、错误展示。

**Tech Stack:** 纯 Python（Blender 自带解释器），零第三方依赖；测试用 pytest 离线跑。

---

## Task 1: client.py — 错误信息 + 退避函数

**Files:**
- Modify: `blender_addon/client.py`
- Test: `tests/test_client.py`

- [ ] Step 1: 改测试——`post_sync` 返回 `(ok, error)` 元组；服务器支持自定义状态码/body；新增 `next_retry_delay` 曲线断言
- [ ] Step 2: 跑测试确认失败（元组解包/新函数不存在）
- [ ] Step 3: 实现 `next_retry_delay(attempt, base=1.0, cap=10.0)`；`post_sync` 捕获 `HTTPError` 读响应体 `error` 字段，`URLError`/`OSError` 返回可读错误串
- [ ] Step 4: 跑测试确认通过
- [ ] Step 5: commit

## Task 2: serializer.py — 像素取整开关

**Files:**
- Modify: `blender_addon/serializer.py`
- Test: `tests/test_serializer.py`

- [ ] Step 1: 加测试——`round_pixels=True` 时 pivot/size 为整数、默认保留小数；`blockblend_id` 空串回退 `as_pointer()`
- [ ] Step 2: 跑测试确认失败
- [ ] Step 3: `serialize_scene(scene, scale=16.0, round_pixels=False)`；开启时对 bone/cube 的 pivot、cube size 做 `round()`；rotation 不取整
- [ ] Step 4: 跑测试确认通过
- [ ] Step 5: commit

## Task 3: props.py — 新增属性注册

**Files:**
- Modify: `blender_addon/props.py`

- [ ] Step 1: 注册 `bpy.types.Object.blockblend_id`（StringProperty，空值=回退 as_pointer，随 .blend 保存）
- [ ] Step 2: 注册 `Scene.blockblend_round_pixels`（BoolProperty 默认 False）、`Scene.blockblend_last_error`（StringProperty）
- [ ] Step 3: unregister 清理三个新属性
- [ ] Step 4: commit

## Task 4: watcher.py — 退避重试 + 错误写回

**Files:**
- Modify: `blender_addon/watcher.py`

- [ ] Step 1: `_send` 改为消费 `(ok, error)`；失败时写 `last_error` 并调度重试 timer（间隔 `next_retry_delay(_retry_attempt)`，attempt+1，封顶 10s）；成功清零
- [ ] Step 2: 重试 timer 回调重新 serialize + send（全量快照幂等）；enabled/paused 关闭时取消
- [ ] Step 3: 两处 `serialize_scene` 调用传 `round_pixels=scene.blockblend_round_pixels`
- [ ] Step 4: unregister 清理重试 timer
- [ ] Step 5: commit

## Task 5: ui.py — 面板新控件

**Files:**
- Modify: `blender_addon/ui.py`

- [ ] Step 1: 面板加「像素取整」prop
- [ ] Step 2: 状态框加 `last_error` 红色展示（截断 120 字符）
- [ ] Step 3: 新增「选中对象」节：active_object 的 `blockblend_id` prop + 「生成随机 ID」Operator（`uuid4().hex[:16]` 赋给所有选中对象）
- [ ] Step 4: commit

## Task 6: 验证

- [ ] 全量 `.venv/bin/python -m pytest tests/` 绿
- [ ] 手动（真实 Blender）:断连 → 观察自动重试恢复；改 id → 推送；勾选取整 → 整数坐标

## Task 7: 文档

- [ ] README「面板控件」「已知限制」更新（含 scale 默认值修正 1.0→16.0）
- [ ] spec 状态段 + §13 新增 pitfall（urllib 对 4xx/5xx 抛 HTTPError，需单独捕获才能读 error body）
