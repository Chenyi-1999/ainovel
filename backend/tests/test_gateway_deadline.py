"""Exercise the actual HTTP transport using a disposable loopback server only."""
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from app import gateway


@pytest.fixture
def local_endpoint():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            try:
                if self.path == "/drip":
                    for _ in range(100):
                        self.wfile.write(b"x")
                        self.wfile.flush()
                        time.sleep(0.03)
                elif self.path == "/large":
                    self.wfile.write(b"x" * 2048)
                else:
                    self.wfile.write(b'{"ready":true}')
            except OSError:
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:" + str(server.server_port)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)


def test_http_deadline_and_size_limit(local_endpoint, monkeypatch):
    monkeypatch.setattr(gateway, "MAX_HTTP_RESPONSE", 1000)
    options = dict(trust_env=False, follow_redirects=False, headers={}, json={}, timeout=httpx.Timeout(3))
    assert gateway.bounded_post(local_endpoint + "/ok", **options).json() == {"ready": True}
    with pytest.raises(httpx.DecodingError):
        gateway.bounded_post(local_endpoint + "/large", **options)
    options["timeout"] = httpx.Timeout(.35, connect=.4)
    started = time.monotonic()
    with pytest.raises(httpx.ReadTimeout, match="deadline"):
        gateway.bounded_post(local_endpoint + "/drip", **options)
    assert time.monotonic() - started < 2.5
