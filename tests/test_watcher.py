"""watcher（BL → BB 推送调度）离线测试：fake bpy 注入 + patch 依赖。

watcher 顶层 `import bpy`，离线需把 fake bpy 塞进 sys.modules；
_test_callbacks 内用到 bpy 的路径（scene/blockblend_enabled）由 fake 提供，
其余依赖（序列化/指纹/发送）全部 patch。
"""
import sys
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


def test_start_send_sets_outgoing_fp_and_launches_thread(fake_bpy):
    """_outgoing_fp 在所有发送入口统一设置（防抖/重试/立即同步共用 _start_send）。"""
    from blender_addon import watcher
    watcher._sending = False
    watcher._outgoing_fp = None
    started = []

    def fake_start(target, args, daemon):
        started.append((target, args))

    with mock.patch.object(watcher, "payload_fingerprint",
                           return_value="fp-abc"), \
            mock.patch.object(watcher.threading.Thread, "start",
                              side_effect=lambda: started.append("started")):
        watcher._start_send(PAYLOAD, 32456)
    assert watcher._sending is True
    assert watcher._outgoing_fp == "fp-abc"
    assert started == ["started"]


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
                              side_effect=lambda p, port: sent.append(port) or True):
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
                              side_effect=lambda p, port: sent.append((p, port)) or True):
        result = watcher._timer_callback()
    assert result == pytest.approx(0.08)
    assert len(sent) == 1
    assert sent[0][1] == 32456
