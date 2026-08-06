"""receiver（双向同步 BB → BL 接收端）离线测试：协议校验纯函数。

运行时部分（threading server / 主线程 timer / bpy）只做真实 Blender 冒烟；
validate_payload / _is_stale 是纯逻辑，离线可测。
2026-08-07 追加：确认语义（do_POST 等待 apply 完成回 200/500、_tick 的
holder/event 结果）用 fake bpy + monkeypatch 离线验证。
"""
import io
import json
import threading
import sys
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from blender_addon import receiver
from blender_addon.receiver import validate_payload, _is_stale, _Handler


def _reset_seq():
    receiver._last_seq = 0


def _reset_pending():
    with receiver._pending_lock:
        receiver._pending = None


def _payload(**overrides):
    p = {
        "protocol": "blockblend", "version": 3, "source": "blockbench",
        "scene_id": "m", "scale": 1.0, "bones": [], "cubes": [],
        "animations": [],
    }
    p.update(overrides)
    return p


def _mk_handler(body: bytes, responses: list):
    """构造 _Handler 实例（跳过 BaseHTTPRequestHandler 的 socket 初始化）。

    _respond 被替换为捕获 (status, obj)，不写真实 socket。
    """
    h = _Handler.__new__(_Handler)
    h.server = None
    h.client_address = ('127.0.0.1', 0)
    h.rfile = io.BytesIO(body)
    h.headers = {'Content-Length': str(len(body)),
                 'Content-Type': 'application/json'}
    h.path = '/sync-reverse'
    h.wfile = io.BytesIO()
    h.request_version = 'HTTP/1.0'
    h._respond = lambda status, obj: responses.append((status, obj))
    return h


class _FakeScene:
    blockblend_enabled = True
    blockblend_status = ""
    blockblend_last_sync = ""
    blockblend_last_error = ""
    blockblend_anim_warning = ""


def _fake_bpy(enabled=True):
    fake = mock.MagicMock()
    fake.context.scene = _FakeScene()
    fake.context.scene.blockblend_enabled = enabled
    return fake


def test_validate_payload_accepts_valid():
    assert validate_payload(_payload()) is None
    assert validate_payload(_payload(source="blender")) is None
    assert validate_payload(_payload(domains=["model", "animation"])) is None


def test_validate_payload_rejects_wrong_protocol():
    assert validate_payload(_payload(protocol="other")) == "protocol mismatch"


def test_validate_payload_rejects_wrong_version():
    assert validate_payload(_payload(version=1)) == "protocol mismatch"


def test_validate_payload_rejects_non_dict():
    assert validate_payload(None) == "protocol mismatch"
    assert validate_payload("not json") == "protocol mismatch"
    assert validate_payload([]) == "protocol mismatch"


def test_validate_payload_accepts_valid_seq():
    assert validate_payload(_payload(seq=1)) is None
    assert validate_payload(_payload(seq=0)) is None


def test_validate_payload_rejects_bad_seq():
    assert validate_payload(_payload(seq=-1)) == "invalid seq"
    assert validate_payload(_payload(seq="1")) == "invalid seq"
    assert validate_payload(_payload(seq=1.5)) == "invalid seq"


def test_is_stale_rejects_out_of_order_and_duplicates():
    # 乱序/重复推送：旧序号（后到）必须被拒，防止覆盖新快照
    _reset_seq()
    assert _is_stale(_payload(seq=5)) is False   # 新序号接受
    assert _is_stale(_payload(seq=4)) is True    # 旧序号乱序到达 → 拒
    assert _is_stale(_payload(seq=5)) is True    # 重复推送（重试）→ 拒
    assert _is_stale(_payload(seq=6)) is False   # 更新的序号接受


def test_is_stale_accepts_legacy_without_seq():
    # 无 seq（旧 BB 端）→ 不判断，恒接受（兼容）
    _reset_seq()
    assert _is_stale(_payload()) is False
    assert _is_stale(_payload()) is False


# ── 确认语义（2026-08-07）：do_POST 等待主线程 apply 完成，200=已应用、
# 500=失败/禁用/超时；_tick 消费后写 holder 并 set event。


def test_tick_confirm_success():
    # apply 成功 → holder ok=True + event set（BB 端收到 200 后基线前移）
    _reset_pending()
    fake = _fake_bpy(enabled=True)
    payload = _payload(seq=7)
    with mock.patch.dict(sys.modules, {'bpy': fake}), \
            mock.patch('blender_addon.importer.apply_snapshot',
                       return_value=({'bones': 1, 'cubes': 0,
                                      'animations': 0, 'deleted': 0}, [])), \
            mock.patch('blender_addon.watcher.ack_fingerprint'):
        from blender_addon import receiver as r
        event = threading.Event()
        holder: dict = {}
        r._pending = (payload, 7, event, holder)
        r._tick()
    assert event.is_set()
    assert holder['ok'] is True
    assert fake.context.scene.blockblend_status == '已连接'


def test_tick_confirm_failure():
    # apply 抛异常 → holder ok=False + error（BB 端收到 500，退避重试补发）
    _reset_pending()
    fake = _fake_bpy(enabled=True)
    payload = _payload(seq=8)
    with mock.patch.dict(sys.modules, {'bpy': fake}), \
            mock.patch('blender_addon.importer.apply_snapshot',
                       side_effect=RuntimeError('boom')):
        from blender_addon import receiver as r
        event = threading.Event()
        holder: dict = {}
        r._pending = (payload, 8, event, holder)
        r._tick()
    assert event.is_set()
    assert holder['ok'] is False
    assert 'boom' in holder['error']
    # 面板错误已写（用户可诊断）
    assert 'boom' in fake.context.scene.blockblend_last_error


def test_tick_confirm_disabled():
    # 同步关闭：不应用，但回失败（BB 端退避重试，重新启用后自动补发）
    _reset_pending()
    fake = _fake_bpy(enabled=False)
    payload = _payload(seq=9)
    with mock.patch.dict(sys.modules, {'bpy': fake}):
        from blender_addon import receiver as r
        event = threading.Event()
        holder: dict = {}
        r._pending = (payload, 9, event, holder)
        r._tick()
    assert event.is_set()
    assert holder['ok'] is False
    assert holder['error'] == 'blockblend disabled'


def test_do_post_waits_for_apply_confirm_timeout():
    # 有 seq 的新客户端：缓冲入列后等待确认；主线程未消费 → 超时 500
    _reset_seq()
    _reset_pending()
    responses = []
    body = json.dumps(_payload(seq=1)).encode()
    h = _mk_handler(body, responses)
    with mock.patch.object(receiver, 'APPLY_CONFIRM_TIMEOUT', 0.02):
        h.do_POST()
    status, obj = responses[0]
    assert status == 500
    assert obj['error'] == 'apply timeout'
    # 缓冲保留（内容未丢；BB 端重试时用新 seq 覆盖）
    with receiver._pending_lock:
        assert receiver._pending is not None


def test_do_post_stale_does_not_block_or_overwrite():
    # 旧/重复序号：立即回 200 + stale（不阻塞等待），且不覆盖已有缓冲
    _reset_seq()
    _reset_pending()
    responses = []
    body = json.dumps(_payload(seq=1)).encode()
    h = _mk_handler(body, responses)
    with mock.patch.object(receiver, 'APPLY_CONFIRM_TIMEOUT', 0.02):
        h.do_POST()  # seq=1 接受，超时 500
    assert responses[0][0] == 500
    # 重复 seq=1（重试场景）：stale，立即返回不等待
    responses.clear()
    h2 = _mk_handler(body, responses)
    h2.do_POST()
    status, obj = responses[0]
    assert status == 200
    assert obj.get('stale') is True


def test_do_post_legacy_without_seq_responds_immediately():
    # 旧客户端（无 seq）：入缓冲即 200，不等待 apply（兼容旧行为）
    _reset_seq()
    _reset_pending()
    responses = []
    body = json.dumps(_payload()).encode()
    h = _mk_handler(body, responses)
    h.do_POST()
    status, obj = responses[0]
    assert status == 200
    assert obj.get('stale') is None
    with receiver._pending_lock:
        assert receiver._pending is not None


# ── 真实 HTTP 往返（2026-08-07）：确认语义端到端——
# 带 seq 的 POST 阻塞到主线程 apply 完成：成功 → 200；禁用/异常 → 500。


def _post(port: int, payload: dict):
    req = urllib.request.Request(
        f'http://127.0.0.1:{port}/sync-reverse',
        data=json.dumps(payload).encode(),
        headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def _start_server():
    srv = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, srv.server_address[1]


def test_http_apply_confirm_success_roundtrip():
    """POST 阻塞到 apply：主线程 _tick 消费成功 → 200（BB 端基线前移的依据）。"""
    _reset_seq()
    _reset_pending()
    fake = _fake_bpy(enabled=True)
    srv, port = _start_server()
    try:
        with mock.patch.dict(sys.modules, {'bpy': fake}), \
                mock.patch('blender_addon.importer.apply_snapshot',
                           return_value=({'bones': 1, 'cubes': 0,
                                          'animations': 0, 'deleted': 0}, [])), \
                mock.patch('blender_addon.watcher.ack_fingerprint'):
            from blender_addon import receiver as r
            result = {}
            pt = threading.Thread(
                target=lambda: result.update(res=_post(port, _payload(seq=1))),
                daemon=True)
            pt.start()
            deadline = time.time() + 2
            while r._pending is None and time.time() < deadline:
                time.sleep(0.01)
            assert r._pending is not None, 'handler 应已入列并等待确认'
            r._tick()  # 主线程消费并 apply → set event → handler 回 200
            pt.join(5)
            assert not pt.is_alive()
            assert result['res'][0] == 200
            assert result['res'][1] == {'ok': True}
            assert r._last_seq == 1
    finally:
        srv.shutdown()
        srv.server_close()


def test_http_apply_confirm_disabled_roundtrip():
    """同步关闭：_tick 不 apply → 500（BB 端退避重试，启用后补发）。"""
    _reset_seq()
    _reset_pending()
    fake = _fake_bpy(enabled=False)
    srv, port = _start_server()
    try:
        with mock.patch.dict(sys.modules, {'bpy': fake}):
            from blender_addon import receiver as r
            result = {}
            pt = threading.Thread(
                target=lambda: result.update(res=_post(port, _payload(seq=1))),
                daemon=True)
            pt.start()
            deadline = time.time() + 2
            while r._pending is None and time.time() < deadline:
                time.sleep(0.01)
            assert r._pending is not None
            r._tick()
            pt.join(5)
            assert not pt.is_alive()
            status, obj = result['res']
            assert status == 500
            assert 'disabled' in obj['error']
    finally:
        srv.shutdown()
        srv.server_close()


def test_http_apply_confirm_failure_roundtrip():
    """apply 抛异常 → 500 + 错误信息（BB 端基线不动）。"""
    _reset_seq()
    _reset_pending()
    fake = _fake_bpy(enabled=True)
    srv, port = _start_server()
    try:
        with mock.patch.dict(sys.modules, {'bpy': fake}), \
                mock.patch('blender_addon.importer.apply_snapshot',
                           side_effect=RuntimeError('boom')):
            from blender_addon import receiver as r
            result = {}
            pt = threading.Thread(
                target=lambda: result.update(res=_post(port, _payload(seq=1))),
                daemon=True)
            pt.start()
            deadline = time.time() + 2
            while r._pending is None and time.time() < deadline:
                time.sleep(0.01)
            assert r._pending is not None
            r._tick()
            pt.join(5)
            assert not pt.is_alive()
            status, obj = result['res']
            assert status == 500
            assert 'boom' in obj['error']
    finally:
        srv.shutdown()
        srv.server_close()


def test_http_stale_rejected_without_wait():
    """重复/旧序号：立即 200 + stale（不阻塞等待 apply），缓冲不被覆盖。"""
    _reset_seq()
    _reset_pending()
    fake = _fake_bpy(enabled=True)
    srv, port = _start_server()
    try:
        with mock.patch.dict(sys.modules, {'bpy': fake}), \
                mock.patch('blender_addon.importer.apply_snapshot',
                           return_value=({'bones': 1, 'cubes': 0,
                                          'animations': 0, 'deleted': 0}, [])), \
                mock.patch('blender_addon.watcher.ack_fingerprint'):
            from blender_addon import receiver as r
            # 第一轮成功
            r._last_seq = 5
            status, obj = _post(port, _payload(seq=5))
            assert status == 200
            assert obj.get('stale') is True
            # 缓冲未被覆盖（无消费者也立即返回）
            with r._pending_lock:
                assert r._pending is None
    finally:
        srv.shutdown()
        srv.server_close()
