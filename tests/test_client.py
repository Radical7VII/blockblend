import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from blender_addon.client import SyncClient, next_retry_delay


def _start_server(handler_response, status=200, resp_body=None):
    body_bytes = (resp_body if resp_body is not None else json.dumps({"ok": True})).encode()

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
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"ok":true}')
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
    ok, error = client.post_sync(payload)
    assert ok is True
    assert error == ""
    assert json.loads(captured['body'])["hello"] == "world"
    assert captured['path'] == '/sync'
    srv.shutdown()


def test_connection_failure_returns_error_message():
    client = SyncClient(host='127.0.0.1', port=1, timeout=0.5)
    ok, error = client.post_sync({"x": 1})
    assert ok is False
    assert error, "连接失败应返回可读错误信息"


def test_http_400_error_body_surfaced():
    srv = _start_server({}, status=400, resp_body=json.dumps({"ok": False, "error": "protocol version mismatch"}))
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    ok, error = client.post_sync({"x": 1})
    assert ok is False
    assert "400" in error
    assert "protocol version mismatch" in error
    srv.shutdown()


def test_http_500_without_error_body_still_reports_status():
    srv = _start_server({}, status=500, resp_body=json.dumps({"ok": False}))
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    ok, error = client.post_sync({"x": 1})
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


def test_health_check_true_when_up():
    srv = _start_server({})
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    assert client.health() is True
    srv.shutdown()


def test_health_false_when_down():
    client = SyncClient(host='127.0.0.1', port=1, timeout=0.5)
    assert client.health() is False
