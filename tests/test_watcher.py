"""watcher（BL → BB 推送调度）离线测试：fake bpy 注入 + patch 依赖。

watcher 顶层 `import bpy`，离线需把 fake bpy 塞进 sys.modules；
_test_callbacks 内用到 bpy 的路径（scene/blockblend_enabled）由 fake 提供，
其余依赖（序列化/指纹/发送）全部 patch。
"""
import sys
import time
from unittest import mock

import pytest

PAYLOAD = {"protocol": "blockblend", "version": 3, "source": "blender",
           "scene_id": "m", "scale": 1.0,
           "bones": [], "cubes": [], "animations": []}


@pytest.fixture
def fake_bpy():
    fake = mock.MagicMock()
    fake.context.scene.blockblend_enabled = True
    with mock.patch.dict(sys.modules, {"bpy": fake}):
        yield fake


def test_start_send_passes_full_context_to_thread(fake_bpy):
    """_start_send 必须把发送上下文完整传给线程，且实参能绑定 _send 签名。

    回归（2026-08-13）：`threading.Thread(target=_send, daemon=True)` 漏传
    args，而 `_send` 有 6 个必填参数 → 线程起来立刻 TypeError，`_sending`
    永久卡 True，之后所有推送被 `if _sending: return False` 静默跳过，
    BL→BB 同步彻底死掉。旧测试 patch 掉 `Thread.start` 只断言「被调用」，
    看不见 args，所以漏过。这里断言真实实参并用 inspect 绑定校验签名。
    """
    import inspect
    from blender_addon import watcher
    watcher._sending = False
    watcher._outgoing_fp = None
    started = []

    class FakeThread:
        def __init__(self, target=None, daemon=None, args=()):
            started.append((target, args))

        def start(self):
            pass

    with mock.patch.object(watcher, "payload_fingerprint",
                           return_value="fp-abc"), \
            mock.patch.object(watcher.threading, "Thread", FakeThread):
        watcher._start_send(PAYLOAD, 32456, next_fps={"b:b1": "fp1"})
    assert watcher._sending is True
    assert watcher._outgoing_fp == "fp-abc"
    assert len(started) == 1
    target, args = started[0]
    assert target is watcher._send
    # 实参必须能绑定 _send 签名（漏传/顺序错/少参在这里就炸）
    bound = inspect.signature(watcher._send).bind(*args)
    assert bound.arguments["payload"] is PAYLOAD
    assert bound.arguments["port"] == 32456
    assert bound.arguments["outgoing_fp"] == "fp-abc"
    assert bound.arguments["next_fps"] == {"b:b1": "fp1"}
    assert bound.arguments["scene_id"] == "m"
    assert bound.arguments["send_id"] == watcher._active_send_id


def test_start_send_in_flight_does_not_overwrite_fp(fake_bpy):
    """在途发送时 _start_send 返回 False，且不覆盖 _outgoing_fp（ack 基线一致性）。"""
    from blender_addon import watcher
    watcher._sending = True
    watcher._outgoing_fp = "fp-inflight"
    ok = watcher._start_send(PAYLOAD, 32456)
    assert ok is False
    assert watcher._outgoing_fp == "fp-inflight"


def test_timer_callback_in_flight_keeps_dirty(fake_bpy):
    """竞争窗口（_sending 刚置 True）：序列化结果不发送，_dirty 保留，
    _update_ui 完成后补发——在途 payload 不含本次变更，直接丢弃会丢编辑。"""
    from blender_addon import watcher
    watcher._timer = object()  # 非 None，模拟 timer 已注册
    watcher._dirty = True
    watcher._sending = True  # 模拟在途（走 _timer_callback 顶部短路分支）

    result = watcher._timer_callback()
    assert result is None
    assert watcher._timer is None
    assert watcher._dirty is True  # 保留，_update_ui 检测到后补发


def test_timer_callback_start_send_false_keeps_dirty(fake_bpy):
    """_start_send 返回 False（竞争窗口）：_dirty 必须保留，否则本次变更永久丢失。"""
    from blender_addon import watcher
    watcher._timer = object()
    watcher._dirty = True
    watcher._sending = False
    watcher._last_acked_fp = None
    watcher._outgoing_fp = None

    with mock.patch.object(watcher, "_serialize", return_value=PAYLOAD), \
            mock.patch.object(watcher, "payload_fingerprint",
                              return_value="fp-x"), \
            mock.patch.object(watcher, "_port", return_value=32456), \
            mock.patch.object(watcher, "_start_send", return_value=False):
        result = watcher._timer_callback()
    assert result is None
    assert watcher._timer is None
    assert watcher._dirty is True  # 补发标志保留


def test_timer_callback_echo_skips_push(fake_bpy):
    """方向感知：内容与 ack 基线一致（回声/幂等）→ 不推。"""
    from blender_addon import watcher
    watcher._timer = object()
    watcher._dirty = True
    watcher._sending = False
    watcher._last_acked_fp = "fp-echo"
    watcher._outgoing_fp = None

    sent = []
    with mock.patch.object(watcher, "_serialize", return_value=PAYLOAD), \
            mock.patch.object(watcher, "payload_fingerprint",
                              return_value="fp-echo"), \
            mock.patch.object(watcher, "_start_send",
                              side_effect=lambda p, port, **kw: sent.append((p, port)) or True):
        result = watcher._timer_callback()
    assert result is None
    assert sent == []  # 未发送
    assert watcher._outgoing_fp is None  # 基线未动


def test_timer_callback_sends_and_schedules_next(fake_bpy):
    """正常推送：_start_send 被调用（内部设置 _outgoing_fp），并安排下一次轮询。"""
    from blender_addon import watcher
    watcher._timer = object()
    watcher._dirty = True
    watcher._sending = False
    watcher._last_acked_fp = None
    watcher._outgoing_fp = None

    sent = []
    with mock.patch.object(watcher, "_serialize", return_value=PAYLOAD), \
            mock.patch.object(watcher, "payload_fingerprint",
                              return_value="fp-new"), \
            mock.patch.object(watcher, "_port", return_value=32456), \
            mock.patch.object(watcher, "_debounce_ms", return_value=80), \
            mock.patch.object(watcher, "_start_send",
                              side_effect=lambda p, port, next_fps=None, outgoing_fp=None: sent.append((p, port)) or True):
        result = watcher._timer_callback()
    assert result == pytest.approx(0.08)
    assert len(sent) == 1
    assert sent[0][1] == 32456


def test_timer_callback_serialize_failure_keeps_dirty_and_retries(fake_bpy):
    """序列化失败（异常）：_dirty 必须保留 + 走退避重试，不永久丢编辑。

    回归（2026-08-07）：_dirty = False 在 _serialize 之前清除，失败后
    depsgraph 事件已消费不会再次触发 → 本次编辑静默丢失。
    """
    from blender_addon import watcher
    watcher._timer = object()
    watcher._dirty = True
    watcher._sending = False
    watcher._last_acked_fp = None
    watcher._outgoing_fp = None

    with mock.patch.object(watcher, "_serialize", return_value=None), \
            mock.patch.object(watcher, "_schedule_retry") as retry:
        result = watcher._timer_callback()
    assert result is None
    assert watcher._timer is None
    assert watcher._dirty is True  # 保留，恢复后补发
    retry.assert_called_once()  # 走退避重试（不依赖新的 depsgraph 事件）


def test_retry_callback_serialize_failure_keeps_retrying(fake_bpy):
    """重试路径序列化失败：继续排下一次重试，不静默放弃。"""
    from blender_addon import watcher
    watcher._retry_timer = None
    watcher._retry_attempt = 0

    with mock.patch.object(watcher, "_serialize", return_value=None), \
            mock.patch.object(watcher, "_schedule_retry") as retry:
        result = watcher._retry_callback()
    assert result is None
    retry.assert_called_once()


# ── BL→BB 增量同步（2026-08-07）──────────────────────────────────────

FULL_PAYLOAD = {"protocol": "blockblend", "version": 3, "source": "blender",
                "scene_id": "m", "scale": 1.0,
                "bones": [{"id": "bb_root", "name": "bb_root", "parent": None,
                           "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
                          {"id": "b1", "name": "B", "parent": "bb_root",
                           "pivot": [1, 2, 3], "rotation": [0, 0, 0]}],
                "cubes": [{"id": "c1", "name": "C", "bone": "b1",
                           "origin": [0, 0, 0], "size": [1, 1, 1],
                           "pivot": [1, 2, 3], "rotation": [0, 0, 0],
                           "inflate": 0.0, "uv": None, "texture": None}],
                "animations": []}


def test_timer_callback_first_push_is_full(fake_bpy):
    """首推（_sent_fps 为空）→ 全量发送（不带 deleted），基线更新为全量指纹表。"""
    from blender_addon import watcher
    watcher._timer = object()
    watcher._dirty = True
    watcher._sending = False
    watcher._last_acked_fp = None
    watcher._sent_fps = None
    watcher._outgoing_fp = None
    sent = []
    with mock.patch.object(watcher, "_serialize", return_value=FULL_PAYLOAD), \
            mock.patch.object(watcher, "_port", return_value=32456), \
            mock.patch.object(watcher, "_debounce_ms", return_value=80), \
            mock.patch.object(watcher, "_start_send",
                              side_effect=lambda p, port, **kw: sent.append((p, port, kw)) or True):
        result = watcher._timer_callback()
    assert result == pytest.approx(0.08)
    assert len(sent) == 1
    payload, port, kw = sent[0]
    assert "deleted" not in payload, "首推全量不带 deleted"
    assert kw["outgoing_fp"] is not None, "outgoing_fp = 全量指纹（ack 基线语义）"
    assert kw["next_fps"] is not None, "next_fps = 全量指纹表（增量基线）"
    assert "b:b1" in kw["next_fps"] and "c:c1" in kw["next_fps"]


def test_timer_callback_incremental_after_first(fake_bpy):
    """已推送过（_sent_fps 非空）→ 只发变化对象 + deleted。"""
    from blender_addon.serializer import to_incremental
    from blender_addon import watcher
    _, prev_fps = to_incremental(FULL_PAYLOAD, None)
    watcher._timer = object()
    watcher._dirty = True
    watcher._sending = False
    watcher._last_acked_fp = None
    watcher._sent_fps = prev_fps
    watcher._sent_fps_scene_id = "m"  # 与 FULL_PAYLOAD 同场景：不触发切换重置
    watcher._outgoing_fp = None
    # b1 移动（pivot 变化），c1 不变
    moved = dict(FULL_PAYLOAD)
    moved["bones"] = [
        {"id": "bb_root", "name": "bb_root", "parent": None,
         "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
        {"id": "b1", "name": "B", "parent": "bb_root",
         "pivot": [9, 9, 9], "rotation": [0, 0, 0]}]
    sent = []
    with mock.patch.object(watcher, "_serialize", return_value=moved), \
            mock.patch.object(watcher, "_port", return_value=32456), \
            mock.patch.object(watcher, "_debounce_ms", return_value=80), \
            mock.patch.object(watcher, "_start_send",
                              side_effect=lambda p, port, **kw: sent.append((p, port, kw)) or True):
        result = watcher._timer_callback()
    assert len(sent) == 1
    payload, _, kw = sent[0]
    assert "deleted" in payload, "增量 payload 带 deleted 字段"
    assert [b["id"] for b in payload["bones"]] == ["b1"], "只发变化的 bone"
    assert payload["cubes"] == [], "未变化 cube 不带"
    assert kw["outgoing_fp"] is not None, "ack 基线 = 全量指纹（非增量指纹）"


def test_start_send_failure_keeps_sent_fps(fake_bpy):
    """发送失败：_sent_fps 不动（重发全部未确认变化），成功才前移。"""
    from blender_addon import watcher
    watcher._sending = False
    watcher._sent_fps = {"b:b1": "old"}
    watcher._outgoing_fp = None
    with mock.patch.object(watcher, "threading") as thr:
        ok = watcher._start_send(FULL_PAYLOAD, 32456, next_fps={"b:b1": "new"})
    assert ok is True
    # 失败路径（_update_ui 不更新 _sent_fps）：模拟未成功
    assert watcher._sent_fps == {"b:b1": "old"}  # 直到成功才前移


def test_sync_now_resets_incremental_baseline(fake_bpy):
    """手动对齐（sync_now）：全量发送 + 增量基线重置为当前全量指纹表。"""
    from blender_addon import watcher
    watcher._sending = False
    watcher._sent_fps = {"b:stale": "x"}  # 旧基线
    sent = []
    with mock.patch.object(watcher, "_serialize", return_value=FULL_PAYLOAD), \
            mock.patch.object(watcher, "_port", return_value=32456), \
            mock.patch.object(watcher, "_start_send",
                              side_effect=lambda p, port, **kw: sent.append((p, kw)) or True):
        watcher.sync_now()
    assert len(sent) == 1
    payload, kw = sent[0]
    assert "deleted" not in payload, "手动对齐 = 全量"
    assert "b:b1" in kw["next_fps"] and "b:stale" not in kw["next_fps"], "基线重置为当前全量"


def test_timer_callback_scene_switch_resets_baseline(fake_bpy):
    """场景切换（scene_id 变）→ 旧场景指纹表作废，强制全量首推。

    回归（2026-08-07）：_sent_fps 未绑定 scene_id，切场景后旧场景对象
    全部进 deleted 被 BB 端误删（复制场景时 blockblend_id 保留 → 共享 id
    对象被删）。切换后必须重置基线为 None（全量语义）。
    """
    from blender_addon import watcher
    watcher._timer = object()
    watcher._dirty = True
    watcher._sending = False
    watcher._last_acked_fp = None
    watcher._outgoing_fp = None
    watcher._sent_fps = {"b:oldbone": "x", "c:oldcube": "y"}  # 场景 A 的基线
    watcher._sent_fps_scene_id = "sceneA"
    other_scene = dict(FULL_PAYLOAD, scene_id="sceneB")
    sent = []
    with mock.patch.object(watcher, "_serialize", return_value=other_scene), \
            mock.patch.object(watcher, "_port", return_value=32456), \
            mock.patch.object(watcher, "_debounce_ms", return_value=80), \
            mock.patch.object(watcher, "_start_send",
                              side_effect=lambda p, port, **kw: sent.append((p, kw)) or True):
        result = watcher._timer_callback()
    assert result == pytest.approx(0.08)
    assert len(sent) == 1
    payload, kw = sent[0]
    assert "deleted" not in payload, \
        "场景切换必须全量（旧场景对象不能进 deleted 被误删）"
    assert payload.get("scene_id") == "sceneB"
    assert "b:b1" in kw["next_fps"], "新场景全量指纹表"
    assert watcher._sent_fps_scene_id == "sceneB", "归属 scene_id 已更新"
    # 模拟第一次推送成功（_update_ui 前移基线）后同场景再次推送 → 走增量
    from blender_addon.serializer import to_incremental
    _, next_fps = to_incremental(other_scene, None)
    watcher._sent_fps = next_fps
    watcher._dirty = True
    watcher._timer = object()
    watcher._last_acked_fp = None
    sent.clear()
    with mock.patch.object(watcher, "_serialize", return_value=other_scene), \
            mock.patch.object(watcher, "_port", return_value=32456), \
            mock.patch.object(watcher, "_debounce_ms", return_value=80), \
            mock.patch.object(watcher, "_start_send",
                              side_effect=lambda p, port, **kw: sent.append((p, kw)) or True):
        result = watcher._timer_callback()
    assert "deleted" in sent[0][0], "同场景恢复增量语义"


def test_ack_fingerprint_force_clears_dirty_and_advances(fake_bpy):
    """Pull 场景 force=True：apply 触发的防抖 dirty 必须被清、基线必须覆盖。

    回归（2026-08-18）：Pull 后 apply_snapshot 改场景 → _mark_dirty 防抖挂起，
    普通 ack 走 _dirty 分支只 merge 不覆盖基线 → execute 返回后防抖序列化
    （指纹 ≠ 旧基线）推全量，把 BL 表示覆盖回 BB → 用户实测「拉取后 BB 全部
    偏移」。force 清 dirty/timer，并用 BL serialize（apply 后 = BB 内容）覆盖
    基线 → 拉取后静默，用户编辑才推。
    """
    from blender_addon import watcher
    watcher._dirty = True
    watcher._timer = object()
    watcher._last_acked_fp = "old-fp"
    watcher._sent_fps = {"b:old": "old"}
    watcher._sent_fps_scene_id = "old-scene"
    serialized = {"protocol": "blockblend", "version": 3, "source": "blender",
                  "scene_id": "s-new", "scale": 1.0,
                  "bones": [], "cubes": [{"id": "c1"}], "animations": []}
    with mock.patch.object(watcher, "_serialize", return_value=serialized):
        watcher.ack_fingerprint({"source": "blockbench", "cubes": []}, force=True)
    assert watcher._dirty is False, "apply 触发的防抖必须清掉，否则 execute 后推全量"
    assert watcher._timer is None
    assert watcher._last_acked_fp != "old-fp", "force 必须覆盖整场景基线"
    assert watcher._sent_fps is not None
    assert watcher._sent_fps_scene_id == "s-new"



    """防抖窗口内有挂起编辑时，ack_fingerprint 不得用整场景覆盖基线。

    回归（2026-08-13）：用户在 Blender 编辑（_dirty=True 防抖挂起）后 500ms
    内 BB 推送到达 apply → 旧实现 ack_fingerprint 重序列化「apply 后整场景」
    （含未推送的本地编辑）写进 _last_acked_fp/_sent_fps → 防抖触发序列化
    判「与基线相同」→ 不推 → 编辑被永久吞掉（LWW 只该丢同对象冲突）。
    修复：有挂起编辑时只把 apply 对象并入 _sent_fps，整场景 ack 基线不动。
    """
    from blender_addon import watcher
    watcher._dirty = True
    watcher._timer = object()
    watcher._last_acked_fp = "old-fp"
    watcher._sent_fps = {"b:other": "old-other"}
    watcher._sent_fps_scene_id = "s1"

    apply_payload = {
        "protocol": "blockblend", "version": 3, "source": "blockbench",
        "scene_id": "s1", "scale": 1.0,
        "bones": [], "cubes": [{"id": "cube1", "name": "C", "bone": "bb_root",
                                "origin": [0, 0, 0], "size": [1, 1, 1],
                                "pivot": [0, 0, 0], "rotation": [0, 0, 0],
                                "inflate": 0.0}],
        "animations": [],
    }
    watcher.ack_fingerprint(apply_payload)

    assert watcher._last_acked_fp == "old-fp", "整场景 ack 基线必须保持不动"
    assert watcher._sent_fps is not None
    assert "c:cube1" in watcher._sent_fps, "apply 对象并入增量基线"
    assert watcher._sent_fps["b:other"] == "old-other", "其他对象旧基线保留"


def test_ack_fingerprint_no_pending_advances_full_baseline(fake_bpy):
    """无挂起编辑时 ack_fingerprint 正常推进整场景基线（防回声，现状语义）。"""
    from blender_addon import watcher
    watcher._dirty = False
    watcher._timer = None
    watcher._last_acked_fp = None
    watcher._sent_fps = None
    payload = {"protocol": "blockblend", "version": 3, "source": "blockbench",
               "scene_id": "s1", "scale": 1.0,
               "bones": [], "cubes": [], "animations": []}
    watcher.ack_fingerprint(payload)
    assert watcher._last_acked_fp is not None, "无挂起编辑时推进 ack 基线"
    assert watcher._sent_fps is not None


def test_ack_fingerprint_bumps_apply_epoch_discards_inflight(fake_bpy):
    """在途发送期间 apply 后：ack_fingerprint 递增 apply 代际，在途 _update_ui
    丢弃基线前移但仍清 _sending（否则后续发送被永久跳过）。

    回归（2026-08-13）：在途 BL→BB 发送期间 BB 推来内容被 apply（基线已推进），
    在途成功回调用发送前快照覆盖基线 → 回滚 → 回声往返。与 stop→start 的代际
    作废区别：这里无新发送在途，_sending 必须被清。
    """
    from blender_addon import watcher
    registered = []
    with mock.patch.object(
            watcher.bpy.app.timers, "register",
            side_effect=lambda cb, **kw: registered.append(cb) or object()):
        watcher._sending = False
        watcher._active_send_id = 1
        watcher._send_id = 1
        watcher._apply_epoch = 0
        watcher._last_acked_fp = None
        watcher._sent_fps = None
        watcher._sent_fps_scene_id = None
        watcher._outgoing_fp = "fp-inflight"
        watcher._pending_next_fps = {"c:c1": "fp-old"}
        watcher._dirty = True  # 有挂起编辑（吞编辑修复分支）

        fake_client = mock.MagicMock(post_sync=mock.MagicMock(return_value=(True, "", [])))
        with mock.patch.object(watcher.SyncClient, "shared", return_value=fake_client):
            watcher._send(PAYLOAD, 32456, send_id=1, outgoing_fp="fp-inflight",
                          next_fps={"c:c1": "fp-old"}, scene_id="s1",
                          apply_epoch=0)
        cb_inflight = registered[0]

        # apply 发生：推进 apply 代际 + 更新基线
        watcher.ack_fingerprint({
            "protocol": "blockblend", "version": 3, "source": "blockbench",
            "scene_id": "s1", "scale": 1.0,
            "bones": [], "cubes": [{"id": "c1", "name": "C", "bone": "bb_root",
                                    "origin": [0, 0, 0], "size": [1, 1, 1],
                                    "pivot": [0, 0, 0], "rotation": [0, 0, 0],
                                    "inflate": 0.0}],
            "animations": []})
        assert watcher._apply_epoch == 1, "apply 代际已推进"

        # 在途发送迟到成功：必须丢弃基线前移，但清 _sending
        watcher._sending = True
        cb_inflight()
        assert watcher._sending is False, "在途回调仍须清 _sending（无新发送在途）"
        assert watcher._last_acked_fp is None, "不得用发送前快照污染 ack 基线"
        assert "c:c1" in (watcher._sent_fps or {}), "增量基线来自 ack 的 merge，而非在途快照"


def test_update_ui_stale_generation_discarded(fake_bpy):
    """代际作废：stop→start 后旧发送线程的 _update_ui 不碰新发送状态。

    回归（2026-08-07）：_update_ui 读模块级 _outgoing_fp/_pending_next_fps，
    stop() 清 _sending 后快速重新开启（sync_now 新发送）时，旧线程的
    _update_ui 会把新发送的指纹/增量基线当作自己的成功结果前移（内容不匹配
    → 回声检测错乱），且误清新发送的 _sending 标志（并发发送）。修复：
    _start_send 递增代际并捕获进线程，_update_ui 先比对代际，不匹配即丢弃。
    这里直接同步调用 _send（patch post_sync），捕获其注册的 _update_ui。
    """
    from blender_addon import watcher
    registered = []
    # 必须 patch watcher.bpy（模块加载时绑定的 fake），而非 fixture 的
    # fake_bpy：watcher.bpy 引用固定到首个 import 时的实例，后续 fixture
    # 是不同 fake，side_effect 设到它上会被 _send 忽略（2026-08-07 测试修正）。
    with mock.patch.object(
            watcher.bpy.app.timers, "register",
            side_effect=lambda cb, **kw: registered.append(cb) or object()):
        watcher._sending = False
        watcher._active_send_id = 0
        # 本用例测 stop→start 代际，与 apply 作废无关：_apply_epoch 必须是 0
        #（前面用例可能递增过，残留非 0 会让 cb_old 走 apply 分支误清 _sending）。
        watcher._apply_epoch = 0
        watcher._last_acked_fp = None
        watcher._sent_fps = None
        watcher._sent_fps_scene_id = None
        watcher._outgoing_fp = None
        watcher._pending_next_fps = None

        fake_client = mock.MagicMock(post_sync=mock.MagicMock(return_value=(True, "", [])))
        # 代际 1 发送（线程 A 逻辑同步执行）
        with mock.patch.object(watcher.SyncClient, "shared", return_value=fake_client):
            watcher._send(PAYLOAD, 32456, send_id=1, outgoing_fp="fp-old",
                          next_fps={"b:old": "x"}, scene_id="sceneA",
                          apply_epoch=0)
        cb_old = registered[0]
        # stop→start：代际推进到 2，新发送在途
        watcher._active_send_id = 2
        watcher._sending = True
        watcher._outgoing_fp = "fp-new"
        watcher._pending_next_fps = {"b:new": "y"}
        # 线程 A 成功回写（迟到）：必须被丢弃
        cb_old()
        assert watcher._sending is True, "旧线程不得误清新发送的 _sending"
        assert watcher._last_acked_fp is None, "旧线程不得污染 ack 基线"
        assert watcher._sent_fps is None, "旧线程不得污染增量基线"

        # 代际 2 发送成功：正常前移基线
        with mock.patch.object(watcher.SyncClient, "shared", return_value=fake_client):
            watcher._send(PAYLOAD, 32456, send_id=2, outgoing_fp="fp-new",
                          next_fps={"b:new": "y"}, scene_id="sceneA",
                          apply_epoch=0)
        cb_new = registered[1]
        cb_new()
        assert watcher._last_acked_fp == "fp-new", "新发送成功前移 ack 基线"
        assert watcher._sent_fps == {"b:new": "y"}, "新发送成功前移增量基线"
        assert watcher._sent_fps_scene_id == "sceneA"


def test_update_ui_uses_captured_context_not_module_globals(fake_bpy):
    """_update_ui 用闭包捕获的发送上下文（fp/next_fps/scene_id），不读模块级。

    模块级 _outgoing_fp/_pending_next_fps 只由 _start_send 设置（供调试/测试
    观察）；成功回写必须用本次发送捕获的值——否则 stop→start 后新发送的
    模块级值被旧发送结果引用（内容不匹配，2026-08-07 修）。
    """
    from blender_addon import watcher
    registered = []
    with mock.patch.object(
            watcher.bpy.app.timers, "register",
            side_effect=lambda cb, **kw: registered.append(cb) or object()):
        watcher._sending = False
        watcher._active_send_id = 1
        # _apply_epoch 是模块级：前面用例可能递增过，这里重置为 0 才能与
        # 下面 _send(apply_epoch=0) 匹配（否则走「apply 作废」分支丢弃基线）。
        watcher._apply_epoch = 0
        watcher._last_acked_fp = None
        watcher._sent_fps = None
        watcher._sent_fps_scene_id = None
        # 模块级变量被其他入口污染（模拟 stop→start 后新发送设置的值）
        watcher._outgoing_fp = "fp-module-new"
        watcher._pending_next_fps = {"b:module": "new"}

        fake_client = mock.MagicMock(post_sync=mock.MagicMock(return_value=(True, "", [])))
        with mock.patch.object(watcher.SyncClient, "shared", return_value=fake_client):
            watcher._send(dict(FULL_PAYLOAD), 32456, send_id=1, outgoing_fp="fp-send-1",
                          next_fps={"b:b1": "fp1"}, scene_id="m", apply_epoch=0)
        cb = registered[0]
        cb()
        assert watcher._last_acked_fp == "fp-send-1", "用本次发送捕获的 fp，而非模块级"
        assert watcher._sent_fps == {"b:b1": "fp1"}, "用本次发送捕获的 next_fps，而非模块级"
        assert watcher._sent_fps_scene_id == "m"


def test_retry_callback_scene_switch_resets_baseline(fake_bpy):
    """重试路径场景切换：_retry_callback 也必须重置增量基线（与 _timer_callback 对齐）。

    回归（2026-08-07）：重试可能发生在用户切换场景之后；若旧场景指纹表继续
    当 diff 基线，新场景对象全算新增本无碍，但旧场景对象会全部进 deleted
    被 BB 端误删（复制场景时 blockblend_id 保留 → 共享 id 对象被删）。
    """
    from blender_addon import watcher
    watcher._retry_timer = None
    watcher._retry_attempt = 0
    watcher._sent_fps = {"b:oldbone": "x", "c:oldcube": "y"}  # 场景 A 基线
    watcher._sent_fps_scene_id = "sceneA"
    other_scene = dict(FULL_PAYLOAD, scene_id="sceneB")
    sent = []
    with mock.patch.object(watcher, "_serialize", return_value=other_scene), \
            mock.patch.object(watcher, "_port", return_value=32456), \
            mock.patch.object(watcher, "_start_send",
                              side_effect=lambda p, port, **kw: sent.append((p, kw)) or True):
        result = watcher._retry_callback()
    assert result is None
    assert len(sent) == 1
    payload, kw = sent[0]
    assert "deleted" not in payload, "重试路径场景切换必须全量（旧对象不能进 deleted）"
    assert watcher._sent_fps_scene_id == "sceneB", "归属 scene_id 已更新"
    assert "b:b1" in kw["next_fps"]
    assert "b:oldbone" not in kw["next_fps"]



def test_start_send_real_thread_delivers_payload_and_clears_sending(fake_bpy):
    """端到端：真线程 + 真 socket 打真 HTTP server，不 mock 发送链路任何一环。

    这是唯一能抓住「线程起不来」类 bug 的测试（Thread args 漏传、_send 签名
    漂移、client 契约变更）——其余用例把 threading/client 全 patch 掉，
    线程体从没真正执行过。断言三件事：payload 真的到达对端、成功回调
    前移 ack/增量基线、_sending 被清（否则后续推送永久静默）。
    """
    import json
    import threading as _threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from blender_addon import watcher
    from blender_addon.client import SyncClient

    received = []
    got = _threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            received.append((self.path, json.loads(self.rfile.read(n))))
            body = json.dumps({"ok": True}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            got.set()

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = _threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    # 复用缓存里同端口的旧实例会连到已关闭 server；本用例独占端口，清干净
    SyncClient._shared.pop(("127.0.0.1", port), None)
    registered = []
    try:
        with mock.patch.object(
                watcher.bpy.app.timers, "register",
                side_effect=lambda cb, **kw: registered.append(cb) or object()):
            watcher._sending = False
            watcher._dirty = False
            watcher._timer = None
            watcher._last_acked_fp = None
            watcher._sent_fps = None
            watcher._sent_fps_scene_id = None
            watcher._active_send_id = 0
            watcher._send_id = 0
            watcher.bpy.context.scene.blockblend_enabled = True

            ok = watcher._start_send(dict(FULL_PAYLOAD), port,
                                     next_fps={"b:b1": "fp1"},
                                     outgoing_fp="fp-full")
            assert ok is True
            assert got.wait(10), "发送线程未把 payload 送达（线程体炸了或没起来）"
            assert len(received) == 1
            path, body = received[0]
            assert path == "/sync"
            assert body["scene_id"] == "m"
            assert "b1" in [b["id"] for b in body["bones"]]

            # _send 在主线程 timer 上注册 _update_ui；等它排上来再执行
            for _ in range(500):
                if registered:
                    break
                time.sleep(0.01)
            assert registered, "_send 未注册 _update_ui 回调"
            registered[-1]()
    finally:
        srv.shutdown()
        srv.server_close()
        SyncClient._shared.pop(("127.0.0.1", port), None)

    assert watcher._sending is False, "_sending 未清 → 后续推送会被永久跳过"
    assert watcher._last_acked_fp == "fp-full", "成功后 ack 基线前移"
    assert watcher._sent_fps == {"b:b1": "fp1"}, "成功后增量基线前移"


# ── 可见性轮询（2026-08-16）───────────────────────────────────────────
# 按 H / Outliner 眼睛 / 显示器图标隐藏都是 view layer / UI 状态，**不产生
# depsgraph 更新**，_on_depsgraph_update 收不到 → 隐藏/显示永不触发同步。
# watcher 只能靠常驻轮询补这个盲区；下面用例验证轮询判据与触发行为。


class _FakeVisObj:
    """最小 mesh 桩：轮询只需 type/blockblend_id/name 与可见性判据。"""

    def __init__(self, name, bid, hidden=False):
        self.name = name
        self.type = 'MESH'
        self.blockblend_id = bid
        self.hide_viewport = hidden
        self.hide_get = lambda: False


def _vis_scene(*objs):
    scene = mock.MagicMock()
    scene.objects = list(objs)
    # MagicMock 属性访问返回 truthy；必须显式关掉懒同步，否则 _mark_dirty
    # 误判懒同步分支不调度防抖（2026-08-18）。
    scene.blockblend_lazy_sync = False
    return scene


def test_visibility_sig_tracks_native_hide(fake_bpy):
    """可见性快照随 Blender 原生隐藏变化（按 H 的 hide_get / 显示器图标）。"""
    from blender_addon import watcher
    c = _FakeVisObj("C", "c1", hidden=False)
    scene = _vis_scene(c, _FakeVisObj("D", "c2", hidden=True))
    sig1 = watcher._visibility_sig(scene)
    # 按 H 隐藏（hide_get）→ 快照必须变
    c.hide_get = lambda: True
    sig2 = watcher._visibility_sig(scene)
    assert sig1 != sig2, "hide_get 变化必须反映到快照"
    # 显示器图标（hide_viewport）→ 同样
    c.hide_get = lambda: False
    c.hide_viewport = True
    assert watcher._visibility_sig(scene) != sig1, "hide_viewport 变化必须反映到快照"
    # 恢复可见 → 快照回到基线
    c.hide_viewport = False
    assert watcher._visibility_sig(scene) == sig1


def test_visibility_sig_only_meshes(fake_bpy):
    """bone(EMPTY) 不进可见性快照：协议不输出 bone visibility，漏掉也不丢同步。"""
    from blender_addon import watcher
    e = _FakeVisObj("E", "e1", hidden=True)
    e.type = 'EMPTY'
    m = _FakeVisObj("M", "m1", hidden=False)
    sig = watcher._visibility_sig(_vis_scene(e, m))
    assert sig == (("m1", True),), "EMPTY 不应进快照"


def test_vis_poll_triggers_dirty_on_hide_change(fake_bpy):
    """可见性变化 → 置 _dirty 并调度防抖 timer（隐藏同步的核心触发）。"""
    from blender_addon import watcher
    scene = _vis_scene(_FakeVisObj("C", "c1", hidden=False))
    scene.blockblend_enabled = True
    watcher.bpy.context.scene = scene
    watcher._last_vis_sig = watcher._visibility_sig(scene)  # 基线
    watcher._dirty = False
    watcher._timer = None
    registered = []
    with mock.patch.object(watcher, "_debounce_ms", return_value=500), \
            mock.patch.object(
                watcher.bpy.app.timers, "register",
                side_effect=lambda cb, **kw: registered.append(cb) or object()):
        assert watcher._on_vis_poll() == watcher._VIS_POLL_INTERVAL, "轮询常驻"
    assert watcher._dirty is False, "无变化不触发"
    assert registered == [], "无变化不调度防抖"

    scene.objects[0].hide_viewport = True  # Blender 原生隐藏
    with mock.patch.object(watcher, "_debounce_ms", return_value=500), \
            mock.patch.object(
                watcher.bpy.app.timers, "register",
                side_effect=lambda cb, **kw: registered.append(cb) or object()):
        assert watcher._on_vis_poll() == watcher._VIS_POLL_INTERVAL
    assert watcher._dirty is True, "可见性变化必须置脏"
    assert watcher._timer_callback in registered, "必须调度防抖发送"

    # 再次轮询（无新变化）→ 不再重复置脏（防抖 timer 已排，无需重复注册）
    watcher._dirty = False
    registered.clear()
    with mock.patch.object(watcher, "_debounce_ms", return_value=500), \
            mock.patch.object(
                watcher.bpy.app.timers, "register",
                side_effect=lambda cb, **kw: registered.append(cb) or object()):
        watcher._on_vis_poll()
    assert watcher._dirty is False, "无新变化不重复触发"


def test_vis_poll_idles_when_disabled(fake_bpy):
    """停止时轮询空转：不置脏、不更新基线（开启后首轮内容与 sync_now 全量
    一致，被回声判定吞掉，不会多推）。"""
    from blender_addon import watcher
    scene = _vis_scene(_FakeVisObj("C", "c1", hidden=False))
    scene.blockblend_enabled = False
    watcher.bpy.context.scene = scene
    watcher._last_vis_sig = ()
    watcher._dirty = False
    assert watcher._on_vis_poll() == watcher._VIS_POLL_INTERVAL
    assert watcher._dirty is False, "停止时不得触发同步"
    assert watcher._last_vis_sig == (), "空转不得更新基线"


def test_mark_dirty_lazy_skips_schedule_false_debounces(fake_bpy):
    """懒同步勾选：_mark_dirty 只标 dirty + 记编辑时刻，不调度防抖 timer。

    2026-08-18 定稿：懒同步 = 编辑不自动推（等变换确认/静止兜底），否则
    「没区别」——上一版 _mark_dirty 仍调度导致勾选后松手 500ms 照样推。
    取消勾选：恢复防抖调度。
    """
    from blender_addon import watcher
    scene = _vis_scene(_FakeVisObj("C", "c1"))
    scene.blockblend_lazy_sync = True
    scene.blockblend_enabled = True
    watcher.bpy.context.scene = scene
    watcher._dirty = False
    watcher._timer = None
    registered = []
    with mock.patch.object(watcher, "_debounce_ms", return_value=500), \
            mock.patch.object(
                watcher.bpy.app.timers, "register",
                side_effect=lambda cb, **kw: registered.append(cb) or object()):
        watcher._mark_dirty()
    assert watcher._dirty is True, "编辑标脏"
    assert registered == [], "懒同步不调度防抖 timer"
    assert watcher._last_edit_time > 0, "记录编辑时刻（静止兜底用）"

    # 取消勾选 → 恢复防抖
    scene.blockblend_lazy_sync = False
    watcher._dirty = False
    watcher._timer = None
    registered.clear()
    with mock.patch.object(watcher, "_debounce_ms", return_value=500), \
            mock.patch.object(
                watcher.bpy.app.timers, "register",
                side_effect=lambda cb, **kw: registered.append(cb) or object()):
        watcher._mark_dirty()
    assert watcher._timer_callback in registered, "取消勾选恢复防抖调度"


def test_transform_confirm_flushes_on_left_click(fake_bpy):
    """变换确认同步（默认勾选）：active_operator 非空→空（左键确认）且有
    dirty → flush（立即推，不等防抖）。复选框关闭时不做确认即时 flush。
    """
    from blender_addon import watcher
    scene = _vis_scene(_FakeVisObj("C", "c1"))
    scene.blockblend_lazy_sync = True
    scene.blockblend_enabled = True
    watcher.bpy.context.scene = scene
    watcher._dirty = True
    watcher._last_active_op = None
    flushed = []

    # 变换进行中：active_operator 非空 → 不推
    op = mock.MagicMock()
    op.bl_idname = "TRANSFORM_OT_translate"
    watcher.bpy.context.active_operator = op
    with mock.patch.object(watcher, "flush_pending",
                           side_effect=lambda: flushed.append(1)):
        watcher._check_transform_confirm()
    assert flushed == [], "变换进行中不推送"
    assert watcher._last_active_op == "TRANSFORM_OT_translate"

    # 变换结束（左键确认）：active_operator 变空 + dirty → 推送
    watcher.bpy.context.active_operator = None
    with mock.patch.object(watcher, "flush_pending",
                           side_effect=lambda: flushed.append(1)):
        watcher._check_transform_confirm()
    assert flushed == [1], "变换确认后推送挂起编辑"
    assert watcher._last_active_op is None

    # 无 dirty（确认但没编辑）→ 不推
    watcher._dirty = False
    watcher._last_active_op = "TRANSFORM_OT_translate"
    watcher.bpy.context.active_operator = None
    with mock.patch.object(watcher, "flush_pending",
                           side_effect=lambda: flushed.append(1)):
        watcher._check_transform_confirm()
    assert flushed == [1], "无编辑不推"

    # 复选框关闭：变换确认不 flush（保持防抖）
    scene.blockblend_lazy_sync = False
    watcher._dirty = True
    watcher._last_active_op = "TRANSFORM_OT_translate"
    watcher.bpy.context.active_operator = None
    with mock.patch.object(watcher, "flush_pending",
                           side_effect=lambda: flushed.append(1)):
        watcher._check_transform_confirm()
    assert flushed == [1], "复选框关闭不做确认即时 flush"


def test_lazy_stall_fallback_flushes(fake_bpy):
    """懒同步静止兜底：编辑停止 _LAZY_STALL_MS 后自动 flush。

    active_operator 检测不可靠（Blender API 返回最后执行的 operator），
    静止兜底保证懒同步下编辑不会永不推（2026-08-18）。拖拽中持续重置
    编辑时刻 → 不触发。
    """
    from blender_addon import watcher
    scene = _vis_scene(_FakeVisObj("C", "c1"))
    scene.blockblend_lazy_sync = True
    scene.blockblend_enabled = True
    watcher.bpy.context.scene = scene
    watcher._dirty = True
    watcher._last_edit_time = time.time() - 4.0  # 静止超过 3s
    watcher._last_active_op = None
    flushed = []
    with mock.patch.object(watcher, "flush_pending",
                           side_effect=lambda: flushed.append(1)):
        watcher._on_vis_poll()
    assert flushed == [1], "编辑静止超时自动推"

    # 拖拽中（编辑时刻新）→ 不推
    watcher._dirty = True
    watcher._last_edit_time = time.time()
    flushed.clear()
    with mock.patch.object(watcher, "flush_pending",
                           side_effect=lambda: flushed.append(1)):
        watcher._on_vis_poll()
    assert flushed == [], "拖拽中不推"


def test_flush_pending_immediate_push(fake_bpy):
    """flush_pending 立即序列化+发送（不依赖防抖 timer），发送后清脏。"""
    from blender_addon import watcher
    watcher._dirty = True
    watcher._timer = None
    watcher._sending = False
    watcher._last_acked_fp = "other-fp"
    watcher._sent_fps = None
    watcher._sent_fps_scene_id = None
    with mock.patch.object(watcher, "_serialize", return_value=PAYLOAD), \
            mock.patch.object(watcher, "_debounce_ms", return_value=500), \
            mock.patch.object(watcher, "payload_fingerprint",
                              return_value="fp-new"), \
            mock.patch.object(watcher, "_start_send",
                              return_value=True) as send:
        watcher.flush_pending()
    send.assert_called_once()
    assert watcher._dirty is False, "发送成功清脏"


def test_depsgraph_update_still_marks_dirty(fake_bpy):
    """depsgraph 变更仍走置脏调度（_mark_dirty 重构不回归）。"""
    from blender_addon import watcher
    scene = _vis_scene(_FakeVisObj("C", "c1"))
    scene.blockblend_enabled = True
    watcher.bpy.context.scene = scene  # _mark_dirty 读 context.scene（非参数）
    watcher._dirty = False
    watcher._timer = None
    registered = []
    with mock.patch.object(watcher, "_frame_range_changed", return_value=False), \
            mock.patch.object(watcher, "_has_relevant_change", return_value=True), \
            mock.patch.object(watcher, "_debounce_ms", return_value=500), \
            mock.patch.object(
                watcher.bpy.app.timers, "register",
                side_effect=lambda cb, **kw: registered.append(cb) or object()):
        watcher._on_depsgraph_update(scene, mock.MagicMock())
    assert watcher._dirty is True
    assert watcher._timer_callback in registered, "depsgraph 变更仍要调度防抖"


def test_register_unregister_manage_vis_poll(fake_bpy):
    """register 启动可见性轮询、unregister 停止（生命周期对称，防泄漏）。"""
    from blender_addon import watcher
    watcher.bpy.app.handlers.depsgraph_update_post = []
    watcher._vis_timer = None
    registered = []
    with mock.patch.object(
            watcher.bpy.app.timers, "register",
            side_effect=lambda cb, **kw: registered.append(cb) or object()):
        watcher.register()
    assert watcher._on_vis_poll in registered, "register 必须启动轮询"
    assert watcher._vis_timer is not None
    vis_timer = watcher._vis_timer  # unregister 会把它置 None，断言前先取引用

    with mock.patch.object(watcher.bpy.app.timers, "unregister") as unreg:
        watcher.unregister()
    unreg.assert_any_call(vis_timer), "unregister 必须停止轮询"
    assert watcher._vis_timer is None, "轮询 timer 已清"
    assert watcher._last_vis_sig == (), "基线已重置"


# ── 动画指纹懒算触发（2026-08-16）────────────────────────────────────
# watcher 用 depsgraph 是否含 Action 事件 + 播放范围/场景切换 标记 _anim_dirty，
# 传给 serializer 决定动画指纹是否可懒算复用。


def test_has_action_change_detects_action(fake_bpy):
    """_has_action_change：Action 事件 或 挂动画对象的更新 → True；纯几何 False。

    回归(2026-08-16)：改已有 keyframe 的 co 只发对象事件(EMPTY)不发 Action
    ——只认 Action 会漏 keyframe 编辑（懒算复用旧动画）。挂 action 的对象
    事件必须也算动画可能变。
    """
    from blender_addon import watcher

    class FakeActionType:
        pass

    class FakeObj:
        def __init__(self, otype, has_action):
            self.type = otype
            self.animation_data = (type("AD", (), {"action": object()})()
                                   if has_action else None)

    with mock.patch.object(watcher.bpy.types, "Action", FakeActionType):
        dg = mock.MagicMock()
        dg.updates = [mock.MagicMock(id=FakeActionType())]
        assert watcher._has_action_change(dg) is True, "Action 事件必须识别"
        # 改 keyframe co / 移动挂动画对象 → 只发 EMPTY 事件，也必须识别
        dg.updates = [mock.MagicMock(id=FakeObj('EMPTY', True))]
        assert watcher._has_action_change(dg) is True, "挂动画的 Empty 事件必须识别"
        # 纯几何：不挂动画的 MESH → 动画一定没变，可懒算
        dg.updates = [mock.MagicMock(id=FakeObj('MESH', False))]
        assert watcher._has_action_change(dg) is False, "纯几何不算动画变更"
        # 混合：几何 + 挂动画对象 → True
        dg.updates = [mock.MagicMock(id=FakeObj('MESH', False)),
                      mock.MagicMock(id=FakeObj('EMPTY', True))]
        assert watcher._has_action_change(dg) is True


def test_depsgraph_action_event_marks_anim_dirty(fake_bpy):
    """depsgraph 含 Action 事件 → _anim_dirty 置 True（动画必须重算）。"""
    from blender_addon import watcher
    scene = mock.MagicMock()
    scene.blockblend_enabled = True
    watcher._anim_dirty = False
    with mock.patch.object(watcher, "_frame_range_changed", return_value=False), \
            mock.patch.object(watcher, "_has_relevant_change", return_value=True), \
            mock.patch.object(watcher, "_has_action_change", return_value=True), \
            mock.patch.object(watcher, "_mark_dirty") as md:
        watcher._on_depsgraph_update(scene, mock.MagicMock())
    assert watcher._anim_dirty is True, "Action 事件必须置动画脏"
    md.assert_called_once()


def test_depsgraph_geometry_event_keeps_anim_dirty(fake_bpy):
    """纯几何编辑(无 Action 事件)→ 不动 _anim_dirty，动画指纹可懒算复用。"""
    from blender_addon import watcher
    scene = mock.MagicMock()
    scene.blockblend_enabled = True
    watcher._anim_dirty = False
    with mock.patch.object(watcher, "_frame_range_changed", return_value=False), \
            mock.patch.object(watcher, "_has_relevant_change", return_value=True), \
            mock.patch.object(watcher, "_has_action_change", return_value=False), \
            mock.patch.object(watcher, "_mark_dirty") as md:
        watcher._on_depsgraph_update(scene, mock.MagicMock())
    assert watcher._anim_dirty is False, "纯几何事件不置动画脏"
    md.assert_called_once()


def test_frame_range_change_marks_anim_dirty(fake_bpy):
    """播放范围变化 → 置动画脏（length 与 keyframe time 偏移会变）。"""
    from blender_addon import watcher
    scene = mock.MagicMock()
    scene.blockblend_enabled = True
    watcher._anim_dirty = False
    with mock.patch.object(watcher, "_frame_range_changed", return_value=True), \
            mock.patch.object(watcher, "_mark_dirty") as md:
        watcher._on_depsgraph_update(scene, mock.MagicMock())
    assert watcher._anim_dirty is True, "播放范围变化必须重算动画"
    md.assert_called_once()


def test_serialize_passes_anim_dirty_and_clears(fake_bpy):
    """_serialize 把 _anim_dirty 传给 serialize_scene，成功后清脏。"""
    from blender_addon import watcher
    watcher._anim_dirty = True
    watcher._serialized_scene_id = None
    scene = mock.MagicMock()
    scene.blockblend_id = "s1"
    scene.blockblend_time_mode = "frame"
    scene.blockblend_anim_warning = ""
    kw = {}
    with mock.patch.object(watcher, "serialize_scene",
                           side_effect=lambda *a, **k: kw.update(k) or (PAYLOAD, 0)):
        payload = watcher._serialize(scene)
    assert payload is PAYLOAD
    assert kw["anim_dirty"] is True, "必须把动画脏标记传给序列化"
    assert watcher._anim_dirty is False, "序列化成功后清脏，下轮几何编辑懒算"


def test_serialize_scene_switch_forces_anim_dirty(fake_bpy):
    """场景切换(blockblend_id 变)必须强制重算动画，懒算复用会拿错动画。"""
    from blender_addon import watcher
    watcher._anim_dirty = False
    watcher._serialized_scene_id = "s1"
    scene = mock.MagicMock()
    scene.blockblend_id = "s2"
    scene.blockblend_time_mode = "frame"
    scene.blockblend_anim_warning = ""
    kw = {}
    with mock.patch.object(watcher, "serialize_scene",
                           side_effect=lambda *a, **k: kw.update(k) or (PAYLOAD, 0)):
        watcher._serialize(scene)
    assert kw["anim_dirty"] is True, "场景切换必须强制重算动画"
    assert watcher._serialized_scene_id == "s2"
    assert watcher._anim_dirty is False, "成功后清脏"


def test_serialize_failure_keeps_anim_dirty(fake_bpy):
    """序列化失败：_anim_dirty 保留，重试时重算（不丢动画变更）。"""
    from blender_addon import watcher
    watcher._anim_dirty = True
    watcher._serialized_scene_id = "s1"
    scene = mock.MagicMock()
    scene.blockblend_id = "s1"
    scene.blockblend_time_mode = "frame"
    scene.blockblend_last_error = ""
    with mock.patch.object(watcher, "serialize_scene",
                           side_effect=RuntimeError("boom")):
        result = watcher._serialize(scene)
    assert result is None
    assert watcher._anim_dirty is True, "失败必须保留动画脏，重试时重算"


def test_stop_resets_anim_dirty(fake_bpy):
    """stop 重置 _anim_dirty：重开后强制全算（stop 期间动画可能变）。"""
    from blender_addon import watcher
    watcher._anim_dirty = False
    scene = mock.MagicMock()
    scene.blockblend_status = ""
    watcher.bpy.context.scene = scene
    watcher._timer = None
    watcher._retry_timer = None
    watcher.stop()
    assert watcher._anim_dirty is True, "stop 后重开必须全算动画"