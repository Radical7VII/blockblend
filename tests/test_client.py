import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from blender_addon.client import SyncClient


def _start_server(handler_response):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(n).decode('utf-8')
            handler_response['body'] = body
            handler_response['path'] = self.path
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True}).encode())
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
    ok = client.post_sync(payload)
    assert ok is True
    assert json.loads(captured['body'])["hello"] == "world"
    assert captured['path'] == '/sync'
    srv.shutdown()


def test_connection_failure_returns_false():
    client = SyncClient(host='127.0.0.1', port=1, timeout=0.5)
    assert client.post_sync({"x": 1}) is False


def test_health_check_true_when_up():
    srv = _start_server({})
    port = srv.server_address[1]
    client = SyncClient(host='127.0.0.1', port=port, timeout=2.0)
    assert client.health() is True
    srv.shutdown()


def test_health_false_when_down():
    client = SyncClient(host='127.0.0.1', port=1, timeout=0.5)
    assert client.health() is False
