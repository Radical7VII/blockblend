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
        watcher._last_acked_fp = None
        watcher._sent_fps = None
        watcher._sent_fps_scene_id = None
        watcher._outgoing_fp = None
        watcher._pending_next_fps = None

        fake_client = mock.MagicMock(post_sync=mock.MagicMock(return_value=(True, "", [])))
        # 代际 1 发送（线程 A 逻辑同步执行）
        with mock.patch.object(watcher.SyncClient, "shared", return_value=fake_client):
            watcher._send(PAYLOAD, 32456, send_id=1, outgoing_fp="fp-old",
                          next_fps={"b:old": "x"}, scene_id="sceneA")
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
                          next_fps={"b:new": "y"}, scene_id="sceneA")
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
        watcher._last_acked_fp = None
        watcher._sent_fps = None
        watcher._sent_fps_scene_id = None
        # 模块级变量被其他入口污染（模拟 stop→start 后新发送设置的值）
        watcher._outgoing_fp = "fp-module-new"
        watcher._pending_next_fps = {"b:module": "new"}

        fake_client = mock.MagicMock(post_sync=mock.MagicMock(return_value=(True, "", [])))
        with mock.patch.object(watcher.SyncClient, "shared", return_value=fake_client):
            watcher._send(dict(FULL_PAYLOAD), 32456, send_id=1, outgoing_fp="fp-send-1",
                          next_fps={"b:b1": "fp1"}, scene_id="m")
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