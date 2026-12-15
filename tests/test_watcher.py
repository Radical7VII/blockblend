"""watcher（BL → BB 推送调度）离线测试：fake bpy 注入 + patch 依赖。

watcher 顶层 `import bpy`，离线需把 fake bpy 塞进 sys.modules；
_test_callbacks 内用到 bpy 的路径（scene/blockblend_enabled）由 fake 提供，
其余依赖（序列化/指纹/发送）全部 patch。
"""
import sys
import time
from unittest import mock

import pytest

# 确保 blender_addon.serialize_mc 包属性存在（mock.patch 目标）。
# 全量跑时 test_serialize_mc 先 import 会顺带设置，单独跑本文件则缺失
# → AttributeError（测试顺序依赖，2026-08-21 顺手修复）。
from blender_addon import serialize_mc  # noqa: F401  (ensure pkg attr)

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
    # b1 平移；cube 绝对坐标跟随（局部相对父不变）
    moved = dict(FULL_PAYLOAD)
    moved["bones"] = [
        {"id": "bb_root", "name": "bb_root", "parent": None,
         "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
        {"id": "b1", "name": "B", "parent": "bb_root",
         "pivot": [9, 9, 9], "rotation": [0, 0, 0]}]
    moved["cubes"] = [{"id": "c1", "name": "C", "bone": "b1",
                       "origin": [8, 7, 6], "size": [1, 1, 1],
                       "pivot": [9, 9, 9], "rotation": [0, 0, 0],
                       "inflate": 0.0, "uv": None, "texture": None}]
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
    assert [c["id"] for c in payload["cubes"]] == ["c1"], "父移动时携带子几何绝对坐标"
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



def test_sync_now_manual_sends_animation_data_not_full_geom(fake_bpy):
    """「推送到 Blockbench」相对基线增量：几何未变不发 bones/cubes，动画整包。"""
    from blender_addon import watcher
    from blender_addon.serializer import object_fingerprints
    watcher._sending = False
    payload = dict(FULL_PAYLOAD, animations=[{
        "id": "a1", "name": "Walk", "length": 1.0, "loop": "once", "fps": 24,
        "bones": {"b1": {
            "rotation": [{"time": 0.0, "value": [0, 10, 0],
                          "interpolation": "linear"}],
            "position": [], "scale": []}}}])
    watcher._sent_fps = object_fingerprints(payload)
    watcher._sent_fps_scene_id = payload["scene_id"]
    sent = []
    with mock.patch.object(watcher, "_serialize", return_value=payload), \
            mock.patch.object(watcher, "_port", return_value=32456), \
            mock.patch.object(watcher, "_start_send",
                              side_effect=lambda p, port, **kw: sent.append((p, kw)) or True):
        watcher.sync_now(manual=True)
    assert len(sent) == 1
    p, kw = sent[0]
    assert "deleted" in p, "有基线 = 增量"
    assert p["bones"] == [] and p["cubes"] == []
    assert p["animations"][0]["id"] == "a1"
    assert kw.get("manual") is True


def test_sync_now_manual_first_push_is_full(fake_bpy):
    """无基线时手动推送仍全量（BB 还没有模型）。"""
    from blender_addon import watcher
    watcher._sending = False
    watcher._sent_fps = None
    watcher._sent_fps_scene_id = None
    sent = []
    with mock.patch.object(watcher, "_serialize", return_value=FULL_PAYLOAD), \
            mock.patch.object(watcher, "_port", return_value=32456), \
            mock.patch.object(watcher, "_start_send",
                              side_effect=lambda p, port, **kw: sent.append((p, kw)) or True):
        watcher.sync_now(manual=True)
    p, kw = sent[0]
    assert "deleted" not in p
    assert len(p["bones"]) == 2
    assert kw.get("manual") is True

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


def test_update_ui_manual_push_bypasses_disabled_gate(fake_bpy):
    """手动推送（manual=True，2026-08-22）在同步开关关闭时也回写成功结果。

    「推送到 Blockbench」按钮不依赖实时同步开关：enabled=False 时发送完成
    回调必须照常前移 ack/增量基线并更新状态——否则手动全量推送失败会静默
    吞掉（无状态、无重试），用户以为推了实际没推。
    """
    from blender_addon import watcher
    registered = []
    with mock.patch.object(
            watcher.bpy.app.timers, "register",
            side_effect=lambda cb, **kw: registered.append(cb) or object()):
        watcher._sending = False
        watcher._active_send_id = 1
        watcher._apply_epoch = 0
        watcher._last_acked_fp = None
        watcher._sent_fps = None
        watcher._sent_fps_scene_id = None
        prev_enabled = watcher.bpy.context.scene.blockblend_enabled
        watcher.bpy.context.scene.blockblend_enabled = False

        fake_client = mock.MagicMock(post_sync=mock.MagicMock(return_value=(True, "", [])))
        with mock.patch.object(watcher.SyncClient, "shared", return_value=fake_client):
            watcher._send(dict(FULL_PAYLOAD), 32456, send_id=1, outgoing_fp="fp-manual",
                          next_fps={"b:b1": "fp1"}, scene_id="m", apply_epoch=0,
                          manual=True)
        cb = registered[0]
        cb()
        assert watcher._last_acked_fp == "fp-manual", "手动推送结果不得被 enabled 门丢弃"
        assert watcher._sent_fps == {"b:b1": "fp1"}
        assert watcher.bpy.context.scene.blockblend_last_sync != ""
        # watcher.bpy 是共享模块级绑定（本文件首个测试的 fake），改回原值防污染
        watcher.bpy.context.scene.blockblend_enabled = prev_enabled


def test_update_ui_disabled_gate_still_drops_regular_push(fake_bpy):
    """非手动（实时/开启触发）在 enabled=False 时仍丢弃结果（「已停止」语义不变）。"""
    from blender_addon import watcher
    registered = []
    with mock.patch.object(
            watcher.bpy.app.timers, "register",
            side_effect=lambda cb, **kw: registered.append(cb) or object()):
        watcher._sending = False
        watcher._active_send_id = 1
        watcher._apply_epoch = 0
        watcher._last_acked_fp = None
        watcher._sent_fps = None
        prev_enabled = watcher.bpy.context.scene.blockblend_enabled
        watcher.bpy.context.scene.blockblend_enabled = False

        fake_client = mock.MagicMock(post_sync=mock.MagicMock(return_value=(True, "", [])))
        with mock.patch.object(watcher.SyncClient, "shared", return_value=fake_client):
            watcher._send(dict(FULL_PAYLOAD), 32456, send_id=1, outgoing_fp="fp-auto",
                          next_fps={"b:b1": "fp1"}, scene_id="m", apply_epoch=0)
        registered[0]()
        assert watcher._last_acked_fp is None, "已停止：普通推送结果必须丢弃"
        assert watcher._sent_fps is None
        watcher.bpy.context.scene.blockblend_enabled = prev_enabled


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

            # The send result is queued by the worker and consumed on this thread.
            assert registered
            for _ in range(500):
                if registered[-1]() is None:
                    break
                time.sleep(0.01)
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
    """旧 Empty 不是当前骨架的骨骼，不进可见性轮询。"""
    from blender_addon import watcher
    e = _FakeVisObj("E", "e1", hidden=True)
    e.type = 'EMPTY'
    m = _FakeVisObj("M", "m1", hidden=False)
    sig = watcher._visibility_sig(_vis_scene(e, m))
    assert sig == (("mesh", "m1", True),), "EMPTY 不应进快照"


def test_vis_poll_triggers_dirty_on_hide_change(fake_bpy):
    """可见性变化 → 置 _dirty 并调度防抖 timer（隐藏同步的核心触发）。

    2026-09-03 用户澄清：按 H 隐藏/显示是**核心行为**，默认自动同步，
    且只同步该可见性变化（增量链路只 upsert 指纹变化的对象）——不受
    实验性实时同步开关（只管模式跟随）影响，本测试不 patch 该开关。
    """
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


def test_depsgraph_update_still_marks_dirty(fake_bpy):
    """depsgraph 变更仍走置脏调度（_mark_dirty 重构不回归）。"""
    from blender_addon import watcher
    scene = _vis_scene(_FakeVisObj("C", "c1"))
    scene.blockblend_enabled = True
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


def test_restricted_startup_restores_offline_state_after_file_load(fake_bpy):
    """常规启动注册时 _RestrictContext 尚无 scene；读档后仍应暂停联网。"""
    from blender_addon import watcher
    fake_bpy.app.handlers.load_post = []
    with mock.patch.object(watcher, "bpy", fake_bpy):
        try:
            with mock.patch.object(fake_bpy, "context", object()):
                watcher.register()
            fake_bpy.app.handlers.load_post[0](None)
            assert fake_bpy.context.scene.blockblend_enabled is False
            assert fake_bpy.context.scene.blockblend_last_error == ""
        finally:
            watcher.unregister()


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
        # mcblend 场景（2026-08-23，F3）：Pose Mode 移动/插帧骨骼发 ARMATURE
        # 事件——挂 action 的 ARMATURE 必须算动画可能变（否则懒算复用旧动画，
        # BB 动画模式不更新）；不挂 action 的 ARMATURE = 纯几何骨骼编辑
        dg.updates = [mock.MagicMock(id=FakeObj('ARMATURE', True))]
        assert watcher._has_action_change(dg) is True, \
            "挂 action 的 ARMATURE 事件必须识别（pose bone 动画）"
        dg.updates = [mock.MagicMock(id=FakeObj('ARMATURE', False))]
        assert watcher._has_action_change(dg) is False, \
            "不挂 action 的 ARMATURE 不算动画变更（纯骨骼编辑可懒算）"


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


def test_is_pose_event_detects_pose_movement(fake_bpy):
    """_is_pose_event：Pose Mode 的 ARMATURE 事件 → True（pose 预览触发）。

    2026-08-23（BL Pose 操作同步）：不插帧的骨骼移动发 ARMATURE 事件；
    Edit Mode 改骨骼结构也是 ARMATURE 事件，但 mode 非 POSE → 不算 pose。
    """
    from blender_addon import watcher
    dg = mock.MagicMock()
    with mock.patch.object(watcher.bpy.context, "mode", 'POSE'):
        dg.updates = [mock.MagicMock(id=mock.MagicMock(type='ARMATURE'))]
        assert watcher._is_pose_event(dg) is True, "Pose Mode 骨骼移动必须识别"
        # pose 数据块（bpy.types.Pose，type 无值，bone_groups 特征）
        pose_id = mock.MagicMock(type=None, bones=[], bone_groups=[])
        dg.updates = [mock.MagicMock(id=pose_id)]
        assert watcher._is_pose_event(dg) is True, "pose 数据块事件必须识别"
        dg.updates = [mock.MagicMock(id=mock.MagicMock(type='MESH'))]
        assert watcher._is_pose_event(dg) is False, "MESH 事件不算 pose"
    with mock.patch.object(watcher.bpy.context, "mode", 'OBJECT'):
        dg.updates = [mock.MagicMock(id=mock.MagicMock(type='ARMATURE'))]
        assert watcher._is_pose_event(dg) is False, "非 Pose Mode 的 ARMATURE 不算"


def test_depsgraph_pose_only_event_skips_main_sync(fake_bpy):
    """纯 pose（fcurve 未变）不进主同步。"""
    from blender_addon import watcher
    scene = mock.MagicMock()
    scene.blockblend_enabled = True
    watcher._anim_dirty = False
    watcher._last_kf_sig = (("same",),)
    with mock.patch.object(watcher, "_frame_range_changed", return_value=False), \
            mock.patch.object(watcher, "_is_pose_event", return_value=True), \
            mock.patch.object(watcher, "_keyframe_sig",
                              return_value=(("same",),)), \
            mock.patch.object(watcher, "_mark_dirty") as md:
        watcher._on_depsgraph_update(scene, mock.MagicMock())
    md.assert_not_called()


def test_depsgraph_pose_keyframe_insert_main_syncs(fake_bpy):
    """Pose Mode 按 I：fcurve 指纹变 → 主同步（不依赖 Action 数据块）。"""
    from blender_addon import watcher
    scene = mock.MagicMock()
    scene.blockblend_enabled = True
    watcher._anim_dirty = False
    watcher._last_kf_sig = ()
    with mock.patch.object(watcher, "_frame_range_changed", return_value=False), \
            mock.patch.object(watcher, "_is_pose_event", return_value=True), \
            mock.patch.object(watcher, "_keyframe_sig",
                              return_value=(("pose.bones[\"A\"]", 0, ((1.0, 0.0, "LINEAR"),)),)), \
            mock.patch.object(watcher, "_mark_dirty") as md:
        watcher._on_depsgraph_update(scene, mock.MagicMock())
    md.assert_called_once()
    assert watcher._anim_dirty is True


def test_depsgraph_pose_event_with_mesh_skips_main_sync(fake_bpy):
    """pose 时子 cube MESH 更新不进主同步。"""
    from blender_addon import watcher
    scene = mock.MagicMock()
    scene.blockblend_enabled = True
    watcher._anim_dirty = False
    watcher._last_kf_sig = (("same",),)
    with mock.patch.object(watcher, "_frame_range_changed", return_value=False), \
            mock.patch.object(watcher, "_is_pose_event", return_value=True), \
            mock.patch.object(watcher, "_keyframe_sig",
                              return_value=(("same",),)), \
            mock.patch.object(watcher, "_mark_dirty") as md:
        watcher._on_depsgraph_update(scene, mock.MagicMock())
    md.assert_not_called()


def test_depsgraph_pose_first_event_does_not_drop_first_keyframe(fake_bpy):
    """首次事件也可能是插入首个关键帧，不能直接吞掉。"""
    from blender_addon import watcher
    scene = mock.MagicMock()
    scene.blockblend_enabled = True
    watcher._anim_dirty = False
    watcher._last_kf_sig = None
    with mock.patch.object(watcher, "_frame_range_changed", return_value=False), \
            mock.patch.object(watcher, "_is_pose_event", return_value=True), \
            mock.patch.object(watcher, "_keyframe_sig",
                              return_value=(("x",),)), \
            mock.patch.object(watcher, "_mark_dirty") as md:
        watcher._on_depsgraph_update(scene, mock.MagicMock())
    md.assert_called_once()
    assert watcher._last_kf_sig == (("x",),)


def test_has_action_datablock_update_only_action_id(fake_bpy):
    """Action 数据块 → True；挂 action 的 ARMATURE → False。"""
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
        assert watcher._has_action_datablock_update(dg) is True
        dg.updates = [mock.MagicMock(id=FakeObj('ARMATURE', True))]
        assert watcher._has_action_datablock_update(dg) is False, \
            "挂 action 的 ARMATURE 不是 Action 数据块（摆骨不进主同步）"
        dg.updates = [mock.MagicMock(id=FakeObj('EMPTY', True))]
        assert watcher._has_action_datablock_update(dg) is False


def test_timer_callback_echo_log_deduped(fake_bpy):
    """同 fp 的回声只记一次日志（空场景 ARMATURE 事件循环不再刷屏）。"""
    from blender_addon import watcher
    watcher._last_echo_fp = None
    scene = mock.MagicMock()
    scene.blockblend_enabled = True
    watcher.bpy.context.scene = scene
    logs = []
    for _ in range(2):
        watcher._timer = object()
        watcher._dirty = True
        watcher._sending = False
        watcher._last_acked_fp = "fp-echo"
        watcher._outgoing_fp = None
        with mock.patch.object(watcher, "_serialize", return_value=PAYLOAD), \
                mock.patch.object(watcher, "payload_fingerprint",
                                  return_value="fp-echo"), \
                mock.patch.object(watcher.debuglog, "log",
                                  side_effect=logs.append):
            watcher._timer_callback()
    assert sum(1 for l in logs if "回声" in l) == 1, \
        f"同 fp 回声必须只记一次（去重）: {logs}"


def test_pose_timer_does_not_send(fake_bpy):
    """摆骨防抖到期也不 POST /pose（不同步实时位移）。"""
    from blender_addon import watcher
    queued = []
    scene = mock.MagicMock()
    scene.blockblend_enabled = True
    watcher.bpy.context.scene = scene
    with mock.patch.object(watcher.bpy.context, "mode", 'POSE'), \
            mock.patch.object(watcher, "_queue_pose",
                              side_effect=lambda p: queued.append(p)):
        watcher._pose_dirty = True
        watcher._on_pose_timer()
    assert queued == []
    assert watcher._pose_dirty is False


# ── 帧变化同步（2026-08-24）────────────────────────────────────────
# frame_set（拖时间轴/播放）不触发 depsgraph → F3.10 只同步「操作骨骼」，
# 帧变化靠 frame_change_post handler 节流补盲区。


def test_frame_change_does_not_send_pose(fake_bpy):
    """播放/拖时间轴不 POST /pose（会在 BB 每帧写 keyframe）。"""
    from blender_addon import watcher
    scene = mock.MagicMock()
    scene.blockblend_enabled = True
    watcher.bpy.context.scene = scene
    with mock.patch.object(watcher.bpy.context, "mode", 'POSE'), \
            mock.patch.object(watcher, "_send_pose_preview") as send:
        watcher._on_frame_change(scene)
    send.assert_not_called()
    watcher._last_pose_fp = None
    watcher._last_frame_pose_time = 0.0


def test_frame_change_non_animate_skips(fake_bpy):
    """非动画模式（OBJECT）帧变化 → 不发送（BB 不在动画模式）。"""
    from blender_addon import watcher
    watcher._last_frame_pose_time = 0.0
    scene = mock.MagicMock()
    scene.blockblend_enabled = True
    watcher.bpy.context.scene = scene
    with mock.patch.object(watcher.bpy.context, "mode", 'OBJECT'), \
            mock.patch.object(watcher, "_send_pose_preview") as send:
        watcher._on_frame_change(scene)
    send.assert_not_called()
    watcher._last_frame_pose_time = 0.0


def test_frame_change_disabled_or_suspended_skips(fake_bpy):
    """enabled=False 或挂起 → 帧变化不发送。"""
    from blender_addon import watcher
    watcher._last_frame_pose_time = 0.0
    scene = mock.MagicMock()
    scene.blockblend_enabled = False
    watcher.bpy.context.scene = scene
    with mock.patch.object(watcher.bpy.context, "mode", 'POSE'), \
            mock.patch.object(watcher, "_send_pose_preview") as send:
        watcher._on_frame_change(scene)
    send.assert_not_called()
    # 挂起
    scene.blockblend_enabled = True
    with mock.patch.object(watcher.bpy.context, "mode", 'POSE'), \
            mock.patch.object(watcher, "_send_pose_preview") as send2, \
            mock.patch.object(watcher, "_suspend_depth", 1):
        watcher._on_frame_change(scene)
    send2.assert_not_called()
    watcher._last_frame_pose_time = 0.0


def test_register_unregister_manage_frame_change_handler(fake_bpy):
    """register 挂 frame_change_post handler、unregister 移除（生命周期对称）。"""
    from blender_addon import watcher
    watcher.bpy.app.handlers.depsgraph_update_post = []
    watcher.bpy.app.handlers.frame_change_post = []
    watcher._vis_timer = None
    with mock.patch.object(
            watcher.bpy.app.timers, "register",
            side_effect=lambda cb, **kw: object()):
        watcher.register()
    assert any(getattr(h, "__name__", "") == "_on_frame_change"
               for h in watcher.bpy.app.handlers.frame_change_post), \
        "register 必须挂 frame_change handler"
    with mock.patch.object(watcher.bpy.app.timers, "unregister"):
        watcher.unregister()
    assert not any(getattr(h, "__name__", "") == "_on_frame_change"
                   for h in watcher.bpy.app.handlers.frame_change_post), \
        "unregister 必须移除 frame_change handler"


# ── 帧轮询兜底（2026-08-24）────────────────────────────────────────
# frame_change_post 在部分 Blender 版本/时间轴拖动（scrub）可能不触发 →
# 常驻轮询检测 frame_current，帧稳定后触发一次（拖动完成/跳帧）。


def test_frame_poll_does_not_send_pose(fake_bpy):
    """帧轮询不再发送 pose。"""
    from blender_addon import watcher
    scene = mock.MagicMock()
    scene.blockblend_enabled = True
    scene.frame_current = 5
    watcher.bpy.context.scene = scene
    with mock.patch.object(watcher.bpy.context, "mode", 'POSE'), \
            mock.patch.object(watcher, "_send_pose_preview") as send:
        watcher._on_frame_poll()
        watcher._on_frame_poll()
    send.assert_not_called()


def test_frame_poll_no_trigger_while_changing(fake_bpy):
    """帧连续变化（播放/快拖）→ 不触发（等稳定后一次性同步）。"""
    from blender_addon import watcher
    watcher._last_frame_seen = None
    watcher._last_frame_change_time = 0.0
    scene = mock.MagicMock()
    scene.blockblend_enabled = True
    watcher.bpy.context.scene = scene
    with mock.patch.object(watcher.bpy.context, "mode", 'POSE'), \
            mock.patch.object(watcher, "_suspend_depth", 0), \
            mock.patch.object(watcher, "time") as fake_time, \
            mock.patch.object(watcher, "_send_pose_preview") as send:
        fake_time.time.side_effect = [1.0, 1.1, 1.2]
        scene.frame_current = 5
        watcher._on_frame_poll()
        scene.frame_current = 6
        watcher._on_frame_poll()
        scene.frame_current = 7
        watcher._on_frame_poll()
    send.assert_not_called()
    watcher._last_frame_seen = None
    watcher._last_frame_change_time = 0.0


def test_frame_poll_disabled_or_non_animate_skips(fake_bpy):
    """enabled=False 或非动画模式 → 帧轮询不触发。"""
    from blender_addon import watcher
    watcher._last_frame_seen = None
    watcher._last_frame_change_time = 0.0
    scene = mock.MagicMock()
    scene.blockblend_enabled = False
    watcher.bpy.context.scene = scene
    with mock.patch.object(watcher.bpy.context, "mode", 'POSE'), \
            mock.patch.object(watcher, "_send_pose_preview") as send:
        watcher._on_frame_poll()
    send.assert_not_called()
    scene.blockblend_enabled = True
    with mock.patch.object(watcher.bpy.context, "mode", 'OBJECT'), \
            mock.patch.object(watcher, "_send_pose_preview") as send2:
        watcher._on_frame_poll()
    send2.assert_not_called()
    watcher._last_frame_seen = None
    watcher._last_frame_change_time = 0.0


def test_register_unregister_manage_frame_poll(fake_bpy):
    """register 启动帧轮询、unregister 停止（生命周期对称）。"""
    from blender_addon import watcher
    watcher.bpy.app.handlers.depsgraph_update_post = []
    watcher.bpy.app.handlers.frame_change_post = []
    watcher._vis_timer = None
    watcher._frame_poll_timer = None
    registered = []
    with mock.patch.object(
            watcher.bpy.app.timers, "register",
            side_effect=lambda cb, **kw: registered.append(cb) or object()):
        watcher.register()
    assert watcher._on_frame_poll in registered, "register 必须启动帧轮询"
    fp_timer = watcher._frame_poll_timer
    assert fp_timer is not None
    with mock.patch.object(watcher.bpy.app.timers, "unregister") as unreg:
        watcher.unregister()
    unreg.assert_any_call(fp_timer), "unregister 必须停止帧轮询"
    assert watcher._frame_poll_timer is None

def test_pose_worker_sends_and_coalesces_latest(fake_bpy):
    """pose worker：串行发送 + 最新值合并（在途覆盖 pending，状态流丢帧）。

    2026-08-23 BL 稳定性：原每发一线程在高频操作下堆积，BB 响应慢时
    （POST 超时 3s）线程数无界增长。worker 单一 daemon 线程，pending 只
    保留最新 pose——中间帧丢弃语义正确（pose 是状态流不是事件流）。
    """
    from blender_addon import watcher
    from blender_addon.client import SyncClient
    watcher._pose_pending = None
    watcher._pose_stop = False
    sent = []
    fake_client = mock.MagicMock()
    fake_client.post_pose = lambda pose: sent.append(pose) or (True, "")
    pose_a = {"frame": 1.0, "armature": "a", "bones": {"b1": {}}}
    pose_b = {"frame": 2.0, "armature": "a", "bones": {"b1": {}}}
    pose_c = {"frame": 3.0, "armature": "a", "bones": {"b1": {}}}
    with mock.patch.object(SyncClient, "shared", return_value=fake_client):
        # 入队 A → worker 消费并发送
        watcher._queue_pose(pose_a)
        assert watcher._pose_worker_once(1234) is True
        assert sent == [pose_a]
        # worker 忙时连入 B、C → pending 覆盖为最新（丢中间帧 B）
        watcher._queue_pose(pose_b)
        watcher._queue_pose(pose_c)
        assert watcher._pose_pending is pose_c, "在途期间必须只保留最新"
        assert watcher._pose_worker_once(1234) is True
        assert sent == [pose_a, pose_c], f"中间帧必须丢弃: {sent}"
    watcher._pose_pending = None
    watcher._pose_stop = False


def test_serialize_passes_anim_dirty_and_clears(fake_bpy):
    """_serialize 走 mcblend 序列化器（serialize_mc_scene），成功后清脏。"""
    from blender_addon import watcher
    watcher._anim_dirty = True
    watcher._serialized_scene_id = None
    scene = mock.MagicMock()
    scene.blockblend_id = "s1"
    scene.blockblend_anim_warning = ""
    with mock.patch("blender_addon.serialize_mc.serialize_mc_scene",
                    return_value=(PAYLOAD, 0)) as ser:
        payload = watcher._serialize(scene)
    assert payload is PAYLOAD
    # 2026-08-23（F3）：serialize_mc_scene 带 anim_dirty/return_ignored
    ser.assert_called_once_with(scene, scale=watcher._scale(),
                                anim_dirty=True,
                                return_ignored=True)
    assert watcher._anim_dirty is False, "序列化成功后清脏，下轮几何编辑懒算"


def test_serialize_scene_switch_forces_anim_dirty(fake_bpy):
    """场景切换(blockblend_id 变)强制重算（mcblend 无动画，语义保留）。"""
    from blender_addon import watcher
    watcher._anim_dirty = False
    watcher._serialized_scene_id = "s1"
    scene = mock.MagicMock()
    scene.blockblend_id = "s2"
    scene.blockblend_time_mode = "frame"
    scene.blockblend_anim_warning = ""
    with mock.patch("blender_addon.serialize_mc.serialize_mc_scene",
                    return_value=(PAYLOAD, 0)):
        watcher._serialize(scene)
    assert watcher._serialized_scene_id == "s2"
    assert watcher._anim_dirty is False, "成功后清脏"


def test_serialize_failure_keeps_anim_dirty(fake_bpy):
    """序列化失败：_anim_dirty 保留，重试时重算（不丢变更）。"""
    from blender_addon import watcher
    watcher._anim_dirty = True
    watcher._serialized_scene_id = "s1"
    scene = mock.MagicMock()
    scene.blockblend_id = "s1"
    scene.blockblend_time_mode = "frame"
    scene.blockblend_last_error = ""
    with mock.patch("blender_addon.serialize_mc.serialize_mc_scene",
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

def test_suspend_blocks_depsgraph_handler(fake_bpy):
    """suspend() 期间 depsgraph 事件短路（导入分块 flush 会持续触发，
    不挂起会把半成品场景推给 Blockbench）；resume() 恢复。"""
    from blender_addon import watcher
    watcher._suspend_depth = 0
    try:
        with mock.patch.object(watcher, "_mark_dirty") as mark:
            scene = mock.MagicMock()
            scene.blockblend_enabled = True
            depsgraph = mock.MagicMock()
            depsgraph.updates = [mock.MagicMock(
                id=mock.MagicMock(type='MESH'))]
            watcher.suspend()
            watcher._on_depsgraph_update(scene, depsgraph)
            assert not mark.called, "挂起期间不得触发推送"
            watcher.resume()
            watcher._on_depsgraph_update(scene, depsgraph)
            assert mark.called, "恢复后正常触发"
    finally:
        watcher._suspend_depth = 0


def test_timer_callback_suspended_skips_send(fake_bpy):
    """挂起期间防抖到期不序列化不发送（_timer 作废；导入完成后的
    ack_fingerprint(force=True) 以 BB 内容覆盖基线，无需补发）。"""
    from blender_addon import watcher
    watcher._suspend_depth = 0
    try:
        watcher._dirty = True
        watcher._timer = object()
        with mock.patch.object(watcher, "_serialize") as ser, \
                mock.patch.object(watcher, "_start_send") as send:
            watcher.suspend()
            watcher._timer_callback()
            assert not ser.called and not send.called
        assert watcher._timer is None, "挂起时防抖 timer 作废"
    finally:
        watcher._suspend_depth = 0
        watcher._dirty = False
        watcher._timer = None


# ── 模式轮询（2026-08-22）───────────────────────────────────────────
# BL 进入 Pose Mode → BB 动画模式；切回 Object/其它 → BB 编辑模式。
# 模式变化不产生 depsgraph 更新（无数据变更），只能靠常驻轮询补盲区。


def _mode_scene(enabled=True):
    scene = mock.MagicMock()
    scene.blockblend_enabled = enabled
    return scene


def test_current_bb_mode_maps_pose_to_animate(fake_bpy):
    """POSE → animate；OBJECT/EDIT 等 → edit。"""
    from blender_addon import watcher
    watcher.bpy.context.mode = 'POSE'
    assert watcher._current_bb_mode() == 'animate'
    watcher.bpy.context.mode = 'OBJECT'
    assert watcher._current_bb_mode() == 'edit'
    watcher.bpy.context.mode = 'EDIT_MESH'
    assert watcher._current_bb_mode() == 'edit'
    watcher.bpy.context.mode = 'EDIT_ARMATURE'
    assert watcher._current_bb_mode() == 'edit'
    # 取不到 context/mode：回退 edit，不崩（scoped patch，不污染共享 fake）
    with mock.patch.object(watcher.bpy, "context", None):
        assert watcher._current_bb_mode() == 'edit'


def test_mode_poll_sends_on_change_only(fake_bpy):
    """模式变化 → 发送一次；无变化不重发（基线推进）。

    模式跟随常开（2026-09-06 起不再有实验性开关）。
    """
    from blender_addon import watcher
    scene = _mode_scene(enabled=True)
    watcher.bpy.context.scene = scene
    watcher.bpy.context.mode = 'OBJECT'
    watcher._last_mode = 'edit'  # 基线 = 当前
    sent = []
    with mock.patch.object(watcher, "_send_mode", side_effect=sent.append):
        assert watcher._on_mode_poll() == watcher._MODE_POLL_INTERVAL
        assert sent == [], "基线一致不发送"
        watcher.bpy.context.mode = 'POSE'
        assert watcher._on_mode_poll() == watcher._MODE_POLL_INTERVAL
        assert sent == ['animate'], "进 Pose 必须发 animate"
        assert watcher._last_mode == 'animate', "基线推进"
        assert watcher._on_mode_poll() == watcher._MODE_POLL_INTERVAL
        assert sent == ['animate'], "同模式不重发"
        watcher.bpy.context.mode = 'OBJECT'
        assert watcher._on_mode_poll() == watcher._MODE_POLL_INTERVAL
        assert sent == ['animate', 'edit'], "回 Object 发 edit"


def test_mode_poll_sends_even_without_experimental_pref(fake_bpy):
    """模式跟随不再挂实验性开关（2026-09-06 常开）：无偏好也发送。"""
    from blender_addon import watcher
    scene = _mode_scene(enabled=True)
    watcher.bpy.context.scene = scene
    watcher.bpy.context.mode = 'POSE'
    watcher._last_mode = 'edit'
    sent = []
    with mock.patch.object(watcher, "_send_mode", side_effect=sent.append):
        assert watcher._on_mode_poll() == watcher._MODE_POLL_INTERVAL
        assert sent == ['animate'], "常开：进 Pose 必须发 animate"
        assert watcher._last_mode == 'animate'


def test_retry_callback_suspended_reschedules_not_sends(fake_bpy):
    """挂起期间（「同步到 Blender」/导入分块）退避重试不得推送 BB：重序列化
    会抓半成品场景推给 Blockbench（2026-08-23 修，与防抖/pose/轮询同门）。
    改排下一次退避重试，恢复后补发——force ack 已覆盖则回声吞掉。"""
    from blender_addon import watcher
    watcher._suspend_depth = 0
    watcher._retry_timer = None
    try:
        with mock.patch.object(watcher, "_serialize") as ser, \
                mock.patch.object(watcher, "_start_send") as send, \
                mock.patch.object(watcher, "_schedule_retry") as retry:
            watcher.suspend()
            result = watcher._retry_callback()
        assert result is None
        assert not ser.called and not send.called, "挂起期间重试不得序列化/推送"
        retry.assert_called_once(), "重试改排退避，恢复后补发不丢"
    finally:
        watcher._suspend_depth = 0
        watcher._retry_timer = None


def test_mode_poll_idles_when_disabled_or_suspended(fake_bpy):
    """停止/导入挂起时轮询空转：不发送、不更新基线。"""
    from blender_addon import watcher
    scene = _mode_scene(enabled=False)
    watcher.bpy.context.scene = scene
    watcher.bpy.context.mode = 'POSE'
    watcher._last_mode = 'edit'
    sent = []
    with mock.patch.object(watcher, "_send_mode", side_effect=sent.append):
        assert watcher._on_mode_poll() == watcher._MODE_POLL_INTERVAL
        assert sent == [] and watcher._last_mode == 'edit',             "停止时空转，不把 BB 的模式拽来拽去"
        scene.blockblend_enabled = True
        watcher._suspend_depth = 1
        assert watcher._on_mode_poll() == watcher._MODE_POLL_INTERVAL
        assert sent == [] and watcher._last_mode == 'edit', "挂起中不发送"
    watcher._suspend_depth = 0


def test_send_mode_posts_via_client_thread(fake_bpy):
    """_send_mode：后台线程 fire-and-forget，POST /mode。"""
    from blender_addon import watcher
    started = []

    class FakeThread:
        def __init__(self, target=None, daemon=None, args=()):
            started.append((target, args))

        def start(self):
            pass

    with mock.patch.object(watcher.threading, "Thread", FakeThread):
        watcher._send_mode("animate", active_anim_id="walk", time=0.0)
    assert len(started) == 1
    target = started[0][0]
    calls = []
    fake_client = mock.MagicMock()
    fake_client.post_mode = lambda m, **kwargs: calls.append((m, kwargs)) or (True, "")
    from blender_addon.client import SyncClient
    with mock.patch.object(SyncClient, "shared", return_value=fake_client), \
            mock.patch.object(watcher, "_port", return_value=1234):
        target(*started[0][1])  # 手动执行线程体
    assert calls == [("animate", {"active_anim_id": "walk", "time": 0.0})]


# ── 模态编辑门控（2026-09-06，见 docs/blender/01-operator-edit-lifecycle.md）──
# 只在 confirm/cancel 收尾后同步：模态编辑(拖拽)运行中 _request_sync 只置
# _pending_edit，由 _on_gate_poll 在算子结束(modal handler 移除)时补发一次。

def _modal_win(*bl_idnames):
    """构造含指定活动模态算子的 window_manager（供 _active_modal_edit）。"""
    import types
    ops = [types.SimpleNamespace(bl_idname=b) for b in bl_idnames]
    win = types.SimpleNamespace(modal_operators=ops)
    return types.SimpleNamespace(windows=[win])


def test_active_modal_edit_detects_transform_op(fake_bpy):
    """拖拽变换（G/R/S/gizmo）是模态算子 → 门控应判定「编辑进行中」。"""
    from blender_addon import watcher
    watcher.bpy.context.window_manager = _modal_win("TRANSFORM_OT_translate")
    assert watcher._active_modal_edit() is True


def test_active_modal_edit_ignores_view_navigation(fake_bpy):
    """纯视角导航模态不该被门控挂起（不产生相关 depsgraph 变更）。"""
    from blender_addon import watcher
    watcher.bpy.context.window_manager = _modal_win("VIEW3D_OT_walk")
    assert watcher._active_modal_edit() is False


def test_active_modal_edit_false_when_none_running(fake_bpy):
    from blender_addon import watcher
    watcher.bpy.context.window_manager = _modal_win()
    assert watcher._active_modal_edit() is False


def test_active_modal_edit_false_on_mock_context(fake_bpy):
    """MagicMock context（未配置 windows 迭代）→ 异常 → 退化为不过滤，不崩。"""
    from blender_addon import watcher
    watcher.bpy.context = mock.MagicMock()
    assert watcher._active_modal_edit() is False


def test_request_sync_gated_suppresses_dirty(fake_bpy):
    """模态编辑运行中：只置 _pending_edit，不 _mark_dirty（MOUSEMOVE 中间态不推）。"""
    from blender_addon import watcher
    watcher._pending_edit = False
    watcher._gate_timer = None
    marked = []
    with mock.patch.object(watcher, "_active_modal_edit", return_value=True), \
            mock.patch.object(watcher, "_mark_dirty",
                              side_effect=lambda: marked.append(True)):
        watcher._request_sync()
    assert watcher._pending_edit is True
    assert marked == []
    assert watcher._gate_timer is not None  # 门控轮询已启动


def test_request_sync_ungated_marks_dirty(fake_bpy):
    """无模态编辑：照旧 _mark_dirty，并清待发标记、停门控轮询。"""
    from blender_addon import watcher
    watcher._pending_edit = True
    watcher._gate_timer = "t"
    marked = []
    with mock.patch.object(watcher, "_active_modal_edit", return_value=False), \
            mock.patch.object(watcher, "_mark_dirty",
                              side_effect=lambda: marked.append(True)), \
            mock.patch.object(watcher, "_stop_gate_timer") as stop:
        watcher._request_sync()
    assert marked == [True]
    assert watcher._pending_edit is False
    stop.assert_called_once()


def test_gate_poll_still_active_reschedules(fake_bpy):
    """算子仍在运行：轮询继续，待发标记保留。"""
    from blender_addon import watcher
    watcher._pending_edit = True
    with mock.patch.object(watcher, "_active_modal_edit", return_value=True):
        r = watcher._on_gate_poll()
    assert r == watcher._GATE_POLL_INTERVAL
    assert watcher._pending_edit is True


def test_gate_poll_flushes_on_op_end(fake_bpy):
    """算子结束(confirm/cancel 移除 handler)：补发一次终态并停轮询。"""
    from blender_addon import watcher
    watcher._pending_edit = True
    watcher._gate_timer = "t"
    flushed = []
    with mock.patch.object(watcher, "_active_modal_edit", return_value=False), \
            mock.patch.object(watcher, "_mark_dirty",
                              side_effect=lambda: flushed.append(True)):
        r = watcher._on_gate_poll()
    assert r is None
    assert flushed == [True]
    assert watcher._pending_edit is False
    assert watcher._gate_timer is None


def test_timer_callback_defers_serialize_during_modal(fake_bpy):
    """模态拖拽中遗留防抖到期：不序列化不发送，续跑到算子结束（不推中间态）。"""
    from blender_addon import watcher
    watcher._timer = object()
    watcher._dirty = True
    watcher._sending = False
    serialized = []
    with mock.patch.object(watcher, "_active_modal_edit", return_value=True), \
            mock.patch.object(watcher, "_serialize",
                              side_effect=lambda s: serialized.append(s)):
        r = watcher._timer_callback()
    assert r == watcher._GATE_POLL_INTERVAL
    assert serialized == []
    assert watcher._dirty is True


def test_gate_poll_idle_no_flush(fake_bpy):
    """无待发也无活动算子：轮询只停，不触发多余同步。"""
    from blender_addon import watcher
    watcher._pending_edit = False
    marked = []
    with mock.patch.object(watcher, "_active_modal_edit", return_value=False), \
            mock.patch.object(watcher, "_mark_dirty",
                              side_effect=lambda: marked.append(True)):
        r = watcher._on_gate_poll()
    assert r is None
    assert marked == []


def test_undo_post_flushes_pending_edit(fake_bpy):
    """确认的编辑算子推了 undo 步 → _on_undo_post 补发被门控的终态。"""
    from blender_addon import watcher
    watcher._pending_edit = True
    watcher._dirty = True
    watcher._gate_timer = None
    marked = []
    with mock.patch.object(watcher, "_active_modal_edit", return_value=False), \
            mock.patch.object(watcher, "_mark_dirty",
                              side_effect=lambda: marked.append(True)):
        watcher._on_undo_post(None)
    assert marked == [True]
    assert watcher._pending_edit is False


def test_undo_post_invalidates_restored_data(fake_bpy):
    """即使此前没有待发变更，撤销恢复的数据也要同步。"""
    from blender_addon import watcher
    watcher._pending_edit = False
    watcher._dirty = False
    marked = []
    with mock.patch.object(watcher, "_mark_dirty",
                           side_effect=lambda: marked.append(True)):
        watcher._on_undo_post(None)
    assert marked == [True]


def test_live_pose_throttles_and_clears_without_pushing_keyframes(fake_bpy):
    from blender_addon import watcher

    baseline = {"arm": {"position": [0, 0, 0]}, "hat": {"scale": [0, 0, 0]}}
    moved = {**baseline, "arm": {"position": [1, 0, 0]}}
    scene = watcher.bpy.context.scene
    scene.blockblend_enabled = True
    scene.blockblend_target_project_id = "p"
    scene.frame_current_final = 8.0
    key = ("scope",)
    poses = [{"bones": bones, "frame": 8, "time": 0.25} for bones in (baseline, moved, moved, baseline)]
    queued = mock.Mock()
    main_sync = mock.Mock()

    with mock.patch.multiple(
            watcher, _pose_timer=None, _pose_dirty=False, _pose_baseline=None,
            _last_pose_fp=None, _suspend_depth=0, _last_kf_sig=(), _last_pose_modal=None), \
            mock.patch.object(watcher, "_pose_sample", side_effect=[(key, pose) for pose in poses]), \
            mock.patch.object(watcher, "_ensure_pose_worker"), \
            mock.patch.object(watcher, "_queue_pose", queued), \
            mock.patch.object(watcher, "_request_sync", main_sync), \
            mock.patch.object(watcher, "_frame_range_changed", return_value=False), \
            mock.patch.object(watcher, "_active_modal_edit", return_value=False), \
            mock.patch.object(watcher, "_scene_obj_set_sig", return_value=()), \
            mock.patch.object(watcher, "_is_pose_event", return_value=True), \
            mock.patch.object(watcher, "_keyframe_sig", return_value=()), \
            mock.patch.object(watcher, "_live_preference", return_value=True), \
            mock.patch.object(watcher.bpy.app.timers, "register") as register:
        watcher._send_pose_preview(scene)
        for _ in range(10):
            watcher._on_depsgraph_update(scene, mock.Mock(updates=[]))
        register.assert_called_once_with(watcher._on_pose_timer, first_interval=1 / 30)
        watcher._on_pose_timer()
        watcher._send_pose_preview(scene)
        watcher._send_pose_preview(scene)

    main_sync.assert_not_called()
    assert [call.args[0]["bones"] for call in queued.call_args_list] == [
        {"arm": moved["arm"]}, {},
    ]
    assert queued.call_args.kwargs == {}
    assert queued.call_args.args[0]["clear"] is True


def test_live_timeline_and_selection_send_only_after_echo_guard(fake_bpy):
    from blender_addon import watcher

    scene = watcher.bpy.context.scene
    scene.blockblend_enabled = True
    scene.blockblend_target_project_id = "project"
    scene.frame_current_final = 4.0
    scene.render.fps = 24
    scene.render.fps_base = 1
    scope = watcher.live_scene_key(scene)
    arm = object()
    local = (scope, (("bone",), ("cube",), ("mesh",)))
    with mock.patch.multiple(
            watcher, _suspend_depth=0, _last_timeline_sent=(scope, 0, False),
            _last_timeline_at=0.0, _timeline_echo_until=5.25,
            _last_selection_sent=local), \
            mock.patch.object(watcher, "_current_bb_mode", return_value="animate"), \
            mock.patch.object(watcher, "_active_managed_arm", return_value=arm), \
            mock.patch.object(watcher, "_live_preference", return_value=True), \
            mock.patch.object(watcher, "_active_modal_edit", return_value=False), \
            mock.patch.object(watcher, "_live_selection", return_value=local) as selection, \
            mock.patch.object(watcher.time, "monotonic", return_value=5.0) as clock, \
            mock.patch.object(watcher, "_queue_live_control") as out:
        watcher._follow_timeline(scene)
        watcher._follow_selection(scene)
        out.assert_not_called()
        clock.return_value = 5.3
        watcher._follow_timeline(scene)
        watcher._follow_timeline(scene)
        selection.return_value = (scope, ((), ("cube",), ()))
        watcher._follow_selection(scene)
        watcher._follow_selection(scene)
        assert out.call_args_list == [
            mock.call("post_timeline", 0.125, False, "project"),
            mock.call("post_selection", (), ("cube",), (), "project"),
        ]


def test_keyframe_insert_preserves_live_pose_until_sync_handoff(fake_bpy):
    """插帧瞬间不得提前 POST /pose clear=True，应保持预览直到 /sync 接管。"""
    from blender_addon import watcher

    scene = watcher.bpy.context.scene
    scene.blockblend_enabled = True
    scene.blockblend_target_project_id = "p"
    scene.frame_current_final = 8.0
    moved_key = ("scope", 1, "a1", 8.0)
    moved_pose = {"bones": {"arm": {"position": [1, 0, 0]}}, "frame": 8, "time": 0.25}
    queued = mock.Mock()
    req_sync = mock.Mock()

    with mock.patch.multiple(
            watcher,
            _pose_pending={"bones": {"arm": {"position": [1, 0, 0]}}},
            _pose_dirty=True,
            _pose_baseline=(moved_key, {"bones": {"arm": {"position": [0, 0, 0]}}}),
            _last_pose_fp={"arm": {"position": [1, 0, 0]}},
            _last_pose_modal={"arm": {}},
            _pose_handoff_pending=False,
            _suspend_depth=0,
            _last_kf_sig=(("old",),),
            _sending=False), \
            mock.patch.object(watcher, "_frame_range_changed", return_value=False), \
            mock.patch.object(watcher, "_active_modal_edit", return_value=False), \
            mock.patch.object(watcher, "_scene_obj_set_sig", return_value=()), \
            mock.patch.object(watcher, "_is_pose_event", return_value=True), \
            mock.patch.object(watcher, "_keyframe_sig", return_value=(("new",),)), \
            mock.patch.object(watcher, "_live_preference", return_value=True), \
            mock.patch.object(watcher, "_pose_sample", return_value=(moved_key, moved_pose)), \
            mock.patch.object(watcher, "_ensure_pose_worker"), \
            mock.patch.object(watcher, "_queue_pose", queued), \
            mock.patch.object(watcher, "_request_sync", req_sync):
        watcher._on_depsgraph_update(scene, mock.Mock(updates=[]))
        queued.assert_not_called()
        req_sync.assert_called_once()
        assert watcher._pose_pending is None
        assert watcher._pose_dirty is False
        assert watcher._last_pose_fp is None
        assert watcher._pose_baseline == (moved_key, moved_pose)
        assert watcher._pose_handoff_pending is True

        with mock.patch.object(watcher, "threading") as thr, \
                mock.patch.object(watcher, "payload_fingerprint", return_value="fp-sync"):
            assert watcher._start_send(PAYLOAD, 32456) is True
        assert watcher._pose_handoff_pending is False


def test_handoff_echo_noop_clears_external_pose(fake_bpy):
    """插帧被判定回声跳过 /sync 时，必须补发 clear=True 避免卡在预览态。"""
    from blender_addon import watcher

    scene = watcher.bpy.context.scene
    scene.blockblend_enabled = True
    scene.blockblend_target_project_id = "p"
    scene.frame_current_final = 8.0
    queued = mock.Mock()
    key = ("scope", 1, "a1", 8.0)
    pose = {"bones": {"arm": {"position": [1, 0, 0]}}, "frame": 8, "time": 0.25}

    with mock.patch.multiple(
            watcher,
            _timer=object(),
            _dirty=True,
            _sending=False,
            _suspend_depth=0,
            _last_acked_fp="fp-same",
            _outgoing_fp=None,
            _pose_handoff_pending=True,
            _pose_baseline=None,
            _last_pose_fp=None), \
            mock.patch.object(watcher, "_serialize", return_value=PAYLOAD), \
            mock.patch.object(watcher, "payload_fingerprint", return_value="fp-same"), \
            mock.patch.object(watcher, "_live_preference", return_value=True), \
            mock.patch.object(watcher, "_pose_sample", return_value=(key, pose)), \
            mock.patch.object(watcher, "_ensure_pose_worker"), \
            mock.patch.object(watcher, "_queue_pose", queued):
        watcher._timer_callback()
        assert watcher._pose_handoff_pending is False

    queued.assert_called_once()
    assert queued.call_args.args[0]["clear"] is True


def test_handoff_frame_change_before_sync_clears_external_pose(fake_bpy):
    """插帧后在 /sync 前切帧，必须发送 clear=True 并撤销 pending handoff。"""
    from blender_addon import watcher

    scene = watcher.bpy.context.scene
    scene.blockblend_enabled = True
    scene.blockblend_target_project_id = "p"
    scene.frame_current_final = 12.0
    queued = mock.Mock()

    with mock.patch.multiple(
            watcher,
            _suspend_depth=0,
            _pose_handoff_pending=True,
            _pose_baseline=None,
            _last_pose_fp=None,
            _pose_timer=object()), \
            mock.patch.object(watcher, "_current_bb_mode", return_value="animate"), \
            mock.patch.object(watcher, "_live_preference", return_value=False), \
            mock.patch.object(watcher, "_follow_timeline"), \
            mock.patch.object(watcher, "_ensure_pose_worker"), \
            mock.patch.object(watcher, "_queue_pose", queued):
        watcher._on_frame_change(scene)
        assert watcher._pose_handoff_pending is False

    queued.assert_called_once()
    assert queued.call_args.args[0]["clear"] is True


def test_mode_poll_first_action_creation_preserves_handoff(fake_bpy):
    """按 I 自动创建首个 Action 时，_on_mode_poll 不得提前发 clear=True。"""
    from blender_addon import watcher

    scene = watcher.bpy.context.scene
    scene.blockblend_enabled = True
    scene.blockblend_target_project_id = "p"
    scene.frame_current_final = 8.0
    arm = mock.MagicMock()
    arm.type = "ARMATURE"
    arm.get.return_value = {}
    arm.data.pose_position = "POSE"
    action = object()
    queued = mock.Mock()
    key = ("scope", 1, "a1", 8.0)
    pose = {"bones": {"arm": {"position": [1, 0, 0]}}, "frame": 8, "time": 0.25}

    with mock.patch.multiple(
            watcher,
            _suspend_depth=0,
            _mode_timer=object(),
            _last_mode="animate",
            _last_preview_binding=(arm, None, "animate"),
            _pose_handoff_pending=True,
            _pose_baseline=None,
            _last_pose_fp=None), \
            mock.patch.object(watcher.bpy.context, "active_object", arm), \
            mock.patch.object(watcher, "_current_bb_mode", return_value="animate"), \
            mock.patch.object(watcher, "update_live_subscription"), \
            mock.patch.object(watcher, "_live_preference", return_value=True), \
            mock.patch.object(watcher, "_pose_sample", return_value=(key, pose)), \
            mock.patch.object(watcher, "_ensure_pose_worker"), \
            mock.patch.object(watcher, "_queue_pose", queued), \
            mock.patch("blender_addon.animlib.current_action", return_value=action), \
            mock.patch("blender_addon.props.auto_pose_position", return_value=False), \
            mock.patch("blender_addon.molang_preview.sync_for_arm"):
        watcher._on_mode_poll()
        assert watcher._pose_handoff_pending is True
        assert watcher._pose_baseline == (key, pose)

    queued.assert_not_called()
