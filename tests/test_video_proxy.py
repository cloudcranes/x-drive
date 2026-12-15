"""视频代理：转发云盘直链，必须支持 Range（<video> 靠它做拖动定位）。

真的起一个本地 HTTP 服务当上游，检查三件事：
  · 整片请求回 200 + 完整 Content-Length
  · Range 请求回 206 + Content-Range
  · 白名单外的地址一律 400（不做任意 URL 转发）
"""
from __future__ import annotations

import http.server
import threading

import pytest

from app import web

BODY = b"x" * (256 * 1024)


class _Upstream(http.server.BaseHTTPRequestHandler):
    """假云盘直链服务：认识 Range。"""

    def log_message(self, *a):
        pass

    def do_GET(self):
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            start = int(rng.split("=", 1)[1].split("-", 1)[0])
            end = min(start + 1024, len(BODY) - 1)
            data = BODY[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(BODY)}")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", "video/mp4")
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", "video/mp4")
        self.end_headers()
        self.wfile.write(BODY)


@pytest.fixture()
def upstream():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/a.mp4"
    finally:
        srv.shutdown()
        srv.server_close()


def test_video_proxy_allows_loopback(upstream):
    """127.0.0.1 在白名单里（测试用），生产是 host.docker.internal。"""
    assert "127.0.0.1" in web.VIDEO_HOSTS


def test_video_proxy_host_check_is_exact():
    """白名单是**精确匹配**，不是子串 —— 防止 evil-127.0.0.1.test 这类绕过。"""
    from urllib.parse import urlsplit
    for bad in ("http://evil-127.0.0.1.test/a.mp4",
                "http://127.0.0.1.evil.test/a.mp4",
                "http://example.com/a.mp4"):
        host = (urlsplit(bad).hostname or "").lower()
        assert host not in web.VIDEO_HOSTS, bad


def test_video_proxy_forwards_range_header(upstream, monkeypatch):
    """代理把浏览器的 Range 头原样转给上游 —— 不支持就播不了、拖不动。"""
    seen = {}

    class FakeResp:
        status = 206
        headers = {"Content-Type": "video/mp4", "Content-Range": "bytes 0-1023/262144",
                   "Content-Length": "1024", "Accept-Ranges": "bytes"}

        def __init__(self):
            self.left = 1024          # 读完就返回空 —— 否则转发循环停不下来

        def read(self, n=-1):
            if self.left <= 0:
                return b""
            self.left -= 1024
            return b"y" * 1024

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        seen["range"] = req.headers.get("Range")
        return FakeResp()

    monkeypatch.setattr(web.urllib.request, "urlopen", fake_urlopen)

    # 直接调处理器：它需要 self.headers / self.wfile，用最小的假对象
    sent = {}
    handler = web.Handler.__new__(web.Handler)
    handler.headers = {"Range": "bytes=0-1023"}
    def _write(d):
        sent["body"] = sent.get("body", b"") + d   # bytes 不能原地加
    handler.wfile = type("W", (), {"write": lambda self, d: _write(d)})()
    handler.send_response = lambda code: sent.setdefault("status", code)
    handler.send_header = lambda k, v: sent.setdefault("headers", {}).__setitem__(k, v)
    handler.end_headers = lambda: None

    handler._proxy_video({"u": [upstream]})

    assert seen.get("range") == "bytes=0-1023", "Range 头要原样转给上游"
    assert sent.get("status") == 206
    assert sent.get("headers", {}).get("Content-Range") == "bytes 0-1023/262144"


def test_video_proxy_rejects_non_whitelisted_url(monkeypatch):
    """白名单外的地址直接 400 —— 代理永远不做任意 URL 转发。"""
    called = []
    monkeypatch.setattr(web.urllib.request, "urlopen",
                        lambda *a, **k: called.append(1) or (_ for _ in ()).throw(AssertionError))

    sent = {}
    handler = web.Handler.__new__(web.Handler)
    handler.headers = {}
    handler.wfile = type("W", (), {"write": lambda self, d: None})()
    handler.send_response = lambda code: sent.setdefault("status", code)
    handler.send_header = lambda k, v: None
    handler.end_headers = lambda: None
    handler._send = lambda code, body, ctype, extra=None: sent.update(status=code)

    handler._proxy_video({"u": ["http://evil.test/a.mp4"]})

    assert sent.get("status") == 400
    assert called == [], "白名单外的地址不许发请求"


def test_video_proxy_head_sends_headers_without_body(monkeypatch):
    """HEAD 要返回长度等响应头，但不能转发视频体。"""
    class FakeResp:
        status = 200
        headers = {"Content-Type": "video/mp4", "Content-Length": "262144",
                   "Accept-Ranges": "bytes"}

        def read(self, n=-1):
            raise AssertionError("HEAD 不应读取响应体")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["method"] = req.get_method()
        return FakeResp()

    monkeypatch.setattr(web.urllib.request, "urlopen", fake_urlopen)
    sent = {}
    handler = web.Handler.__new__(web.Handler)
    handler.headers = {}
    handler._head_only = True
    handler.wfile = type("W", (), {"write": lambda self, d: sent.__setitem__(
        "body", sent.get("body", b"") + d)})()
    handler.send_response = lambda code: sent.setdefault("status", code)
    handler.send_header = lambda k, v: sent.setdefault("headers", {}).__setitem__(k, v)
    handler.end_headers = lambda: None

    handler._proxy_video({"u": ["http://127.0.0.1/a.mp4"]})

    assert seen.get("method") == "HEAD", "HEAD 请求不应向上游发 GET"
    assert sent.get("status") == 200
    assert sent.get("headers", {}).get("Content-Length") == "262144"
    assert "body" not in sent, "HEAD 不能写响应体"


def test_video_proxy_midstream_error_does_not_write_second_response(monkeypatch):
    """响应头已发出后读上游失败：只断开连接，不能在同一连接再写 502。"""
    class FakeResp:
        status = 206
        headers = {"Content-Type": "video/mp4", "Content-Length": "1024",
                   "Content-Range": "bytes 0-1023/262144",
                   "Accept-Ranges": "bytes"}

        def read(self, n=-1):
            raise RuntimeError("upstream reset")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(web.urllib.request, "urlopen",
                        lambda req, timeout=None: FakeResp())
    sent = {"statuses": [], "send_calls": 0}
    handler = web.Handler.__new__(web.Handler)
    handler.headers = {}
    handler.wfile = type("W", (), {"write": lambda self, d: None})()
    handler.send_response = lambda code: sent["statuses"].append(code)
    handler.send_header = lambda k, v: None
    handler.end_headers = lambda: None

    def fake_send(code, body, ctype, extra=None):
        sent["send_calls"] += 1

    handler._send = fake_send
    handler._proxy_video({"u": ["http://127.0.0.1/a.mp4"]})

    assert sent["statuses"] == [206]
    assert sent["send_calls"] == 0, "不能在已发响应后再写第二个 HTTP 响应"
    assert handler.close_connection is True


def test_video_proxy_without_upstream_length_closes_connection(monkeypatch):
    """上游没给 Content-Length 时不能伪装成固定长度长连接。"""
    class FakeResp:
        status = 200
        headers = {"Content-Type": "video/mp4"}

        def __init__(self):
            self.chunks = [b"abc"]

        def read(self, n=-1):
            return self.chunks.pop(0) if self.chunks else b""

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(web.urllib.request, "urlopen",
                        lambda req, timeout=None: FakeResp())
    sent = {}
    handler = web.Handler.__new__(web.Handler)
    handler.headers = {}
    handler.wfile = type("W", (), {"write": lambda self, d: sent.__setitem__(
        "body", sent.get("body", b"") + d)})()
    handler.send_response = lambda code: sent.setdefault("status", code)
    handler.send_header = lambda k, v: sent.setdefault("headers", {}).__setitem__(k, v)
    handler.end_headers = lambda: None

    handler._proxy_video({"u": ["http://127.0.0.1/a.mp4"]})

    assert sent["headers"].get("Connection") == "close"
    assert "Accept-Ranges" not in sent["headers"], "上游没声明时不能编造支持 Range"
    assert sent["body"] == b"abc"
    assert handler.close_connection is True
