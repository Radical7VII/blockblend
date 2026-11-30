"""receiver（双向同步 BB → BL 接收端）离线测试：协议校验纯函数。

运行时部分（threading server / 主线程 timer / bpy）只做真实 Blender 冒烟；
validate_payload / _is_stale 是纯逻辑，离线可测。
2026-08-07 追加：确认语义（do_POST 等待 apply 完成回 200/500、_tick 的
holder/event 结果）用 fake bpy + monkeypatch 离线验证。
"""
import contextlib
import io
import json
import threading
import sys
import time
import types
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

    def __setitem__(self, key, value):
        # receiver 自动开启用 item 语法写 blockblend_enabled（绕过 update 回调）
        setattr(self, key, value)


def _fake_bpy(enabled=True):
    fake = mock.MagicMock()
    fake.context.scene = _FakeScene()
    fake.context.scene.blockblend_enabled = enabled
    return fake


def test_validate_payload_accepts_valid():
    assert validate_payload(_payload()) is None
    assert validate_payload(_payload(domains=["model", "animation"])) is None


def test_validate_payload_rejects_wrong_source_direction():
    """BB→BL 接收端不能把误发的 Blender→BB 包当作拉取快照应用。"""
    assert validate_payload(_payload(source="blender")) == "protocol mismatch"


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


def test_tick_auto_enable_on_push():
    # 同步未开启时收到 BB 推送 → 自动开启同步链接并应用（2026-08-16）。
    # 用户不用先开「已开启」开关，BB 打开工程推全量也会导入模型。
    _reset_pending()
    fake = _fake_bpy(enabled=False)
    payload = _payload(seq=9)
    with mock.patch.dict(sys.modules, {'bpy': fake}), \
            mock.patch('blender_addon.importer.apply_snapshot',
                       return_value=({'bones': 1, 'cubes': 0,
                                      'animations': 0, 'deleted': 0}, [])), \
            mock.patch('blender_addon.watcher.ack_fingerprint'):
        from blender_addon import receiver as r
        event = threading.Event()
        holder: dict = {}
        r._pending = (payload, 9, event, holder)
        r._tick()
    assert fake.context.scene.blockblend_enabled is True
    assert event.is_set()
    assert holder['ok'] is True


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


def test_http_apply_confirm_auto_enable_roundtrip():
    """同步未开启时 POST → _tick 自动开启并应用 → 200（2026-08-16）。"""
    _reset_seq()
    _reset_pending()
    fake = _fake_bpy(enabled=False)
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
            assert r._pending is not None
            r._tick()
            pt.join(5)
            assert not pt.is_alive()
            status, obj = result['res']
            assert status == 200
            assert obj.get('ok') is True
            assert fake.context.scene.blockblend_enabled is True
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


# ── 回归（2026-08-13）：supersede 语义、坏包 400、手动拉取 ack 基线。


_APPLY_OK = ({'bones': 1, 'cubes': 0, 'animations': 0, 'deleted': 0}, [])


def _wait_pending(timeout=2.0):
    """等待 handler 线程把包放进 _pending（入列后才会阻塞等确认）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with receiver._pending_lock:
            if receiver._pending is not None:
                return True
        time.sleep(0.005)
    return False


def test_do_post_superseded_responds_stale_not_failure():
    """排队中的旧包被更新推送覆盖 → 200 + stale，不是 500。

    回归（2026-08-13）：supersede 分支曾置 error='superseded' 落到 500 分支。
    「被更新推送覆盖」与 _is_stale 同语义（内容已过时，发送端基线不动且
    **不需要动作**），而 BB 端对非 2xx 一律 scheduleRetry() 退避重试——重试包
    又去 supersede 当前排队包，冗余往返可级联。
    """
    _reset_seq()
    _reset_pending()
    first, second = [], []
    h1 = _mk_handler(json.dumps(_payload(seq=1)).encode(), first)
    t1 = threading.Thread(target=h1.do_POST, daemon=True)
    t1.start()
    assert _wait_pending(), 'seq=1 应已入列并等待确认'
    h2 = _mk_handler(json.dumps(_payload(seq=2)).encode(), second)
    t2 = threading.Thread(target=h2.do_POST, daemon=True)
    t2.start()
    t1.join(5)
    assert not t1.is_alive(), '被覆盖的包必须立即唤醒（不干等 8s 超时）'
    assert first[0] == (200, {"ok": True, "stale": True})
    # 覆盖它的新包不受影响：仍走确认语义，apply 成功 → 200
    fake = _fake_bpy(enabled=True)
    with mock.patch.dict(sys.modules, {'bpy': fake}), \
            mock.patch('blender_addon.importer.apply_snapshot',
                       return_value=_APPLY_OK), \
            mock.patch('blender_addon.watcher.ack_fingerprint'):
        receiver._tick()
    t2.join(5)
    assert not t2.is_alive()
    assert second[0] == (200, {"ok": True})


def test_do_post_invalid_json_responds_400():
    """非法 JSON body → 400（协议级坏包），不是 500。

    回归（2026-08-13）：JSONDecodeError 曾被兜底 except 接住回 500，发送端按
    「apply 失败」语义对永久坏包无限退避重试。
    """
    _reset_seq()
    _reset_pending()
    responses = []
    h = _mk_handler(b'{"protocol": "blockblend", ', responses)
    h.do_POST()
    status, obj = responses[0]
    assert status == 400
    assert obj['ok'] is False
    assert 'invalid json' in obj['error']
    # 坏包不入缓冲
    with receiver._pending_lock:
        assert receiver._pending is None


def test_validate_payload_rejects_non_list_deleted():
    # 畸形 deleted（字符串）会被 importer 的 set(deleted or []) 拆成单字符 id
    # → 删错对象；必须在协议层拒掉
    assert validate_payload(_payload(deleted="abc")) == 'invalid deleted'
    assert validate_payload(_payload(deleted={"a": 1})) == 'invalid deleted'


def test_validate_payload_rejects_non_list_collections():
    assert validate_payload(_payload(bones="x")) == 'invalid bones'
    assert validate_payload(_payload(cubes=0)) == 'invalid cubes'
    assert validate_payload(_payload(animations={})) == 'invalid animations'


def test_validate_payload_list_fields_stay_optional():
    # 向后兼容：deleted 缺失 = 全量；bones/cubes/animations 可缺失（无该数据域）
    assert validate_payload({"protocol": "blockblend", "version": 3, "source": "blockbench"}) is None
    assert validate_payload(_payload(deleted=[])) is None
    assert validate_payload(_payload(deleted=["b1"])) is None
    assert validate_payload(_payload(deleted=None)) is None


def _fake_bpy_module():
    """可继承的最小 bpy 桩：ui.py 顶层 `import bpy` 且类继承 bpy.types.*，
    MagicMock 属性不是 type，无法被继承。

    `app` 必须给全（timers/handlers）：ui 会连带 import watcher，watcher 顶层
    `import bpy` 把**本桩**永久绑到 watcher.bpy 上，桩缺 app 时后续 watcher
    用例全部 AttributeError。绑定泄漏另由 _isolated_addon_import 兜底。"""
    mod = types.ModuleType('bpy')
    mod.types = types.SimpleNamespace(Operator=object, Panel=object, UIList=object)
    mod.context = mock.MagicMock()
    mod.utils = mock.MagicMock()
    mod.props = mock.MagicMock()
    mod.app = mock.MagicMock()
    mod.data = mock.MagicMock()
    return mod


# 模块隔离统一走 conftest.isolated_addon_import：它同时清 sys.modules 与
# 父包属性（只清前者不够——`from blender_addon import ui` 会取包属性上残留
# 的旧模块，绑着本文件的 bpy 桩泄漏给 test_validate，2026-08-13）。
from conftest import isolated_addon_import as _isolated_addon_import


def _modal_ctx(scene):
    """modal 驱动用的最小 context：window_manager（timer/progress 桩）+ area。"""
    wm = types.SimpleNamespace(
        event_timer_add=lambda *a, **k: object(),
        modal_handler_add=lambda *a, **k: None,
        event_timer_remove=lambda *a, **k: None,
        progress_begin=lambda *a, **k: None,
        progress_update=lambda *a, **k: None,
        progress_end=lambda *a, **k: None)
    return types.SimpleNamespace(
        scene=scene, window_manager=wm, window=object(),
        area=types.SimpleNamespace(header_text_set=lambda *a, **k: None))


def _fake_job(bones=0, cubes=0):
    """一次 step 即完成的 GeometryImport 替身（分块执行器的契约）。"""
    job = mock.MagicMock()
    job.done = False
    job.units_done = 0
    job.total_units = 1
    job.stats = {"bones": bones, "cubes": cubes}
    job.armature = None

    def _step(n):
        job.units_done = 1
        job.done = True
    job.step.side_effect = _step
    return job


def _run_pull_modal(op, ctx):
    """驱动 pull 的 invoke → 后台拉取线程 → modal 直到收尾。返回最终结果。"""
    assert op.invoke(ctx, None) == {'RUNNING_MODAL'}
    op._fetch_thread.join(timeout=5)
    assert not op._fetch_thread.is_alive(), "拉取线程应在超时内完成"
    result = {'RUNNING_MODAL'}
    while result == {'RUNNING_MODAL'}:
        result = op.modal(ctx, types.SimpleNamespace(
            type='TIMER', value='PRESS'))
    return result


def test_pull_operator_mcblend_import_keeps_online():
    """「同步到 Blender」拉取成功 → mcblend 式分块导入 + **保持在线**（拉取后
    Blender 编辑实时同步回 BB）+ force ack（拉取内容记为已确认，防回声推回）。

    2026-08-21 起导入为 modal 分块（UI 不卡死）：网络拉取在后台线程，
    GeometryImport 在主线程分块 step()，watcher 挂起防半成品推送；位图
    纹理随几何一起分块创建（不再单独 _apply_textures 一次性跑）。
    """
    with _isolated_addon_import(_fake_bpy_module(), "blender_addon.ui") as mods:
        ui = mods["ui"]
        client = mock.MagicMock()
        payload = _payload(textures=[{"name": "skin", "source": "data:..."}])
        client.get_snapshot.return_value = (payload, None)
        job = _fake_job()
        with mock.patch('blender_addon.client.SyncClient.shared',
                        return_value=client), \
                mock.patch('blender_addon.loader.payload_to_geometry',
                           return_value={"minecraft:geometry": [
                               {"description": {}, "bones": []}]}), \
                mock.patch('blender_addon.jsonimport.GeometryImport',
                           return_value=job) as GI, \
                mock.patch('blender_addon.watcher.suspend') as suspend, \
                mock.patch('blender_addon.watcher.resume') as resume, \
                mock.patch('blender_addon.watcher.ack_fingerprint') as ack:
            op = ui.BlockBlendPullOperator()
            op.report = lambda *a, **k: None
            scene = _FakeScene()
            scene.blockblend_enabled = False
            assert _run_pull_modal(op, _modal_ctx(scene)) == {'FINISHED'}
            assert scene.blockblend_enabled is True, \
                "拉取后保持在线（编辑实时同步回 BB）"
            ack.assert_called_once_with(payload, force=True)
            suspend.assert_called_once()
            resume.assert_called_once()
            # 分块执行器：纹理位图随几何一起传给 GeometryImport
            GI.assert_called_once()
            assert GI.call_args[1]["textures"] == payload.get("textures")
            assert job.step.called, "导入经分块 step() 驱动"


def test_pull_operator_does_not_ack_on_fetch_failure():
    """拉取失败（未连接）不 apply，也不能刷 ack 基线——否则本地未推送的编辑
    被当成已确认内容吞掉。"""
    with _isolated_addon_import(_fake_bpy_module(), "blender_addon.ui") as mods:
        ui = mods["ui"]
        client = mock.MagicMock()
        client.get_snapshot.return_value = (None, 'connection refused')
        with mock.patch('blender_addon.client.SyncClient.shared',
                        return_value=client), \
                mock.patch('blender_addon.watcher.ack_fingerprint') as ack:
            op = ui.BlockBlendPullOperator()
            op.report = lambda *a, **k: None
            scene = _FakeScene()
            assert _run_pull_modal(op, _modal_ctx(scene)) == {'CANCELLED'}
            ack.assert_not_called()
            assert scene.blockblend_status == "未连接"
