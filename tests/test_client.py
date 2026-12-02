import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from blender_addon.client import SyncClient, next_retry_delay


def _start_server(handler_response, status=200, resp_body=None, get_resp_body=None):
    body_bytes = (resp_body if resp_body is not None else json.dumps({"ok": True})).encode()
    get_bytes = (get_resp_body if get_resp_body is not None
                 else b'{"ok":true}')

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(n).decode('utf-8')
            handler_response['body'] = body
            handler_response['path'] = self.path
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(body_bytes)
        def do_GET(self):
            handler_response['path'] = self.path
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(get_bytes)
        def log_message(self, *a): pass
    srv = HTTPServer(('127.0.0.1', 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


def test_post_payload_reaches_server():
    captured = {}
    srv = _start_server(captured)
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    payload = {"protocol": "blockblend", "hello": "world"}
    ok, error, warnings = client.post_sync(payload)
    assert ok is True
    assert error == ""
    assert warnings == []
    assert json.loads(captured['body'])["hello"] == "world"
    assert captured['path'] == '/sync'
    srv.shutdown()


def test_post_sync_surfaces_bb_warnings():
    # BB 端 apply 返回的非致命警告（动画引用不存在的 bone）应透传给面板
    srv = _start_server({}, resp_body=json.dumps({
        "ok": True, "applied": {"bones": 1, "cubes": 0},
        "warnings": ["动画 Walk: bone uE 不存在,跳过通道"],
    }))
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    ok, error, warnings = client.post_sync({"x": 1})
    assert ok is True
    assert error == ""
    assert warnings == ["动画 Walk: bone uE 不存在,跳过通道"]
    srv.shutdown()


def test_keepalive_reuses_connection():
    """HTTP/1.1 server + 同一 SyncClient → 连续请求复用同一 TCP 连接。"""
    conn_count = {'n': 0}

    class KeepAliveHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def __init__(self, *a, **kw):
            conn_count['n'] += 1  # Handler 实例 = TCP 连接
            super().__init__(*a, **kw)

        def do_POST(self):
            n = int(self.headers.get('Content-Length', 0))
            self.rfile.read(n)
            body = json.dumps({"ok": True}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(('127.0.0.1', 0), KeepAliveHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    ok1, _, _ = client.post_sync({"a": 1})
    ok2, _, _ = client.post_sync({"b": 2})
    assert ok1 is True and ok2 is True
    assert conn_count['n'] == 1, 'keep-alive 应复用同一连接（只建立一次）'
    # 关闭客户端连接，让 keep-alive 循环读到 EOF 退出
    client._close()
    srv.shutdown()


def test_connection_failure_returns_error_message():
    client = SyncClient(host='127.0.0.1', port=1, timeout=0.5)
    ok, error, _ = client.post_sync({"x": 1})
    assert ok is False
    assert error, "连接失败应返回可读错误信息"


def test_http_400_error_body_surfaced():
    srv = _start_server({}, status=400, resp_body=json.dumps({"ok": False, "error": "protocol version mismatch"}))
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    ok, error, _ = client.post_sync({"x": 1})
    assert ok is False
    assert "400" in error
    assert "protocol version mismatch" in error
    srv.shutdown()


def test_http_500_without_error_body_still_reports_status():
    srv = _start_server({}, status=500, resp_body=json.dumps({"ok": False}))
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    ok, error, _ = client.post_sync({"x": 1})
    assert ok is False
    assert "500" in error
    srv.shutdown()


def test_next_retry_delay_exponential_backoff_capped():
    assert next_retry_delay(0) == 1.0
    assert next_retry_delay(1) == 2.0
    assert next_retry_delay(2) == 4.0
    assert next_retry_delay(3) == 8.0
    assert next_retry_delay(4) == 10.0  # cap
    assert next_retry_delay(5) == 10.0  # stays capped
    assert next_retry_delay(0, base=0.5, cap=3.0) == 0.5
    assert next_retry_delay(3, base=0.5, cap=3.0) == 3.0


def test_next_retry_delay_huge_attempt_does_not_overflow():
    # 回归：持续失败时 attempt 无限增长，旧实现 2**attempt 转 float 会 OverflowError
    assert next_retry_delay(10**6) == 10.0
    assert next_retry_delay(2**63) == 10.0
    assert next_retry_delay(10**9, base=0.5, cap=3.0) == 3.0


def test_health_check_true_when_up():
    srv = _start_server({})
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    assert client.health() is True
    srv.shutdown()


def test_health_false_when_down():
    client = SyncClient(host='127.0.0.1', port=1, timeout=0.5)
    assert client.health() is False


def _snapshot_payload():
    return {
        "protocol": "blockblend", "version": 3, "source": "blockbench",
        "scene_id": "model", "scale": 1.0,
        "bones": [{"id": "bb_root", "name": "bb_root", "parent": None,
                    "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0]}],
        "cubes": [], "animations": [],
    }


def test_get_snapshot_404_hints_old_plugin():
    # 老插件没有 /snapshot 路由 → 404 提示需重载插件（而不是裸的 not found）
    srv = _start_server({}, status=404, get_resp_body=b'{"ok":false,"error":"not found"}')
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    got, error = client.get_snapshot()
    assert got is None
    assert "404" in error
    assert "重新加载插件" in error
    srv.shutdown()


def test_get_snapshot_returns_payload():
    captured = {}
    payload = _snapshot_payload()
    srv = _start_server(captured, get_resp_body=json.dumps(payload).encode())
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    got, error = client.get_snapshot()
    assert got == payload
    assert error == ""
    assert captured['path'] == '/snapshot'
    srv.shutdown()


def test_get_snapshot_rejects_wrong_protocol():
    body = json.dumps({"protocol": "nope", "version": 2}).encode()
    srv = _start_server({}, get_resp_body=body)
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    got, error = client.get_snapshot()
    assert got is None
    assert "协议不匹配" in error
    srv.shutdown()


def test_get_snapshot_rejects_wrong_version():
    body = json.dumps({"protocol": "blockblend", "version": 1}).encode()
    srv = _start_server({}, get_resp_body=body)
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    got, error = client.get_snapshot()
    assert got is None
    assert "协议不匹配" in error
    srv.shutdown()


def test_get_snapshot_rejects_malformed_json():
    srv = _start_server({}, get_resp_body=b"not json at all")
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    got, error = client.get_snapshot()
    assert got is None
    assert error
    srv.shutdown()


def test_get_snapshot_connection_failure():
    client = SyncClient(host='127.0.0.1', port=1, timeout=0.5)
    got, error = client.get_snapshot()
    assert got is None
    assert error, "连接失败应返回可读错误信息"


def test_get_snapshot_http_500_reports_status():
    srv = _start_server({}, status=500, resp_body=json.dumps({"ok": False}))
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    got, error = client.get_snapshot()
    assert got is None
    assert "500" in error
    srv.shutdown()


def test_post_mode_reaches_server():
    """POST /mode（2026-08-22）：模式控制消息到达 /mode 路由。"""
    captured = {}
    srv = _start_server(captured)
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    ok, error = client.post_mode('animate', active_anim_id='walk', time=0.0)
    assert ok is True
    assert error == ""
    assert json.loads(captured['body']) == {"mode": "animate", "active_anim_id": "walk", "time": 0.0}
    assert captured['path'] == '/mode'
    srv.shutdown()


def test_post_mode_error_surfaces_http_status():
    """模式切换失败：HTTP 错误透传为错误描述（BL 端只记日志不重试）。"""
    srv = _start_server({}, status=400, resp_body=json.dumps({
        "ok": False, "error": "invalid mode"}))
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    ok, error = client.post_mode('sculpt')
    assert ok is False
    assert "invalid mode" in error
    srv.shutdown()


def test_post_mode_connection_failure():
    """BB 未运行：模式切换返回连接失败（控制消息可丢，不崩）。"""
    client = SyncClient(host='127.0.0.1', port=1, timeout=1.0)
    ok, error = client.post_mode('edit')
    assert ok is False
    assert "连接失败" in error


def test_post_sync_detailed_parses_ack_and_duplicate():
    srv = _start_server({}, resp_body=json.dumps({
        "ok": True,
        "project_id": "proj-1",
        "project_name": "Hero",
        "session_id": "sess-9",
        "revision": 7,
        "duplicate": True,
        "applied": {"bones": 1, "cubes": 2},
        "warnings": ["w1"],
    }))
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    ack = client.post_sync_detailed({"protocol": "blockblend", "request_id": "req-1"})
    assert ack["ok"] is True
    assert ack["status"] == 200
    assert ack["project_id"] == "proj-1"
    assert ack["project_name"] == "Hero"
    assert ack["session_id"] == "sess-9"
    assert ack["revision"] == 7
    assert ack["duplicate"] is True
    assert ack["warnings"] == ["w1"]
    srv.shutdown()


def test_post_sync_detailed_parses_409_conflict():
    srv = _start_server({}, status=409, resp_body=json.dumps({
        "ok": False,
        "code": "project_mismatch",
        "error": "wrong project",
        "project_id": "proj-other",
        "project_name": "Other",
        "revision": 3,
    }))
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    ack = client.post_sync_detailed({"protocol": "blockblend"})
    assert ack["ok"] is False
    assert ack["status"] == 409
    assert ack["code"] == "project_mismatch"
    assert ack["project_id"] == "proj-other"
    assert ack["project_name"] == "Other"
    assert ack["revision"] == 3
    assert "409" in ack["error"]
    srv.shutdown()


def test_post_sync_does_not_double_post_on_timeout():
    """POST /sync 超时绝不能在 _request 内部立刻重发第二次（防双倍超时与重复应用）。"""
    import time as _time
    hits = {"n": 0}

    class SlowHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            hits["n"] += 1
            n = int(self.headers.get("Content-Length", 0))
            self.rfile.read(n)
            _time.sleep(0.35)
            try:
                self.send_response(200)
                self.end_headers()
            except OSError:
                pass
        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(('127.0.0.1', 0), SlowHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=0.1)
    ack = client.post_sync_detailed({"protocol": "blockblend", "request_id": "req-timeout"})
    assert ack["ok"] is False
    assert ack["code"] == "timeout"
    assert hits["n"] == 1, "POST 超时只能发送 1 次，不能静默二次 POST"
    srv.shutdown()


def test_post_mode_and_anim_active_include_target_project_id():
    captured = {}
    srv = _start_server(captured)
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    ok, _ = client.post_mode("animate", target_project_id="proj-42")
    assert ok is True
    assert json.loads(captured["body"]) == {"mode": "animate", "target_project_id": "proj-42"}
    ok2, _ = client.post_anim_active("anim-1", target_project_id="proj-42")
    assert ok2 is True
    assert json.loads(captured["body"]) == {"id": "anim-1", "target_project_id": "proj-42"}
    srv.shutdown()


def test_health_info_parses_metadata():
    body = json.dumps({
        "ok": True, "protocol": "blockblend", "project_id": "p1",
        "project_name": "Model", "session_id": "s1", "revision": 4,
    }).encode()
    srv = _start_server({}, get_resp_body=body)
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    ok, info = client.health_info()
    assert ok is True
    assert info["project_id"] == "p1"
    assert info["revision"] == 4
    srv.shutdown()


def test_live_state_timeline_and_selection_use_control_connection():
    state = {"project_id": "model", "event_seq": 12}
    received = {}
    server = _start_server(received, get_resp_body=json.dumps(state).encode())
    client = SyncClient(port=server.server_port, timeout=2)
    try:
        assert client.get_state() == (state, "")
        assert received["path"] == "/state"
        assert client.post_timeline(0.125, True, "model") == (True, "")
        assert received["path"] == "/timeline"
        assert json.loads(received["body"]) == {
            "time": 0.125, "playing": True, "target_project_id": "model",
        }
        assert client.post_selection(("b",), ["c"], ["m"], "model") == (True, "")
        assert received["path"] == "/selection"
        assert json.loads(received["body"]) == {
            "bones": ["b"], "cubes": ["c"], "meshes": ["m"], "target_project_id": "model",
        }
        assert client._conn is None
    finally:
        client._close()
        server.shutdown()
        server.server_close()
