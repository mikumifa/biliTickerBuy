"""ServerChan (Turbo / ServerChan3 / ServerChan Max) 路由与发送单元测试。"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from app_cmd.config.NotifierConfig import NotifierConfig
from util.notifer.Notifier import DEFAULT_HTTP_TIMEOUT, NotifierManager
from util.notifer.ServerChanUtil import (
    ServerChanTurboNotifier,
    resolve_serverchan_url,
)


class _FakeResp:
    def __init__(self, status_code: int = 200):
        self.status_code = status_code
        self.text = '{"code": 0, "message": "", "data": {}}'

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"status={self.status_code}")

    def json(self):
        return {"code": 0, "message": "", "data": {}}


# --- URL 路由规则测试 ---


@pytest.mark.parametrize(
    ("sendkey", "expected_url"),
    [
        (
            "scx-12345-AbCdEfGhIjKlMnOpQrStUvWx",
            "https://12345.max.ft07.com/scx-12345-AbCdEfGhIjKlMnOpQrStUvWx.send",
        ),
        (
            "  scx-12345-AbCdEfGhIjKlMnOpQrStUvWx \n",
            "https://12345.max.ft07.com/scx-12345-AbCdEfGhIjKlMnOpQrStUvWx.send",
        ),
        (
            "scx-1-a",
            "https://1.max.ft07.com/scx-1-a.send",
        ),
        (
            "scx-12345678901234567890-XyZ",
            "https://12345678901234567890.max.ft07.com/scx-12345678901234567890-XyZ.send",
        ),
        (
            "sctp12345tAbCdEf",
            "https://12345.push.ft07.com/send/sctp12345tAbCdEf.send",
        ),
        (
            "  sctp12345tAbCdEf  ",
            "https://12345.push.ft07.com/send/sctp12345tAbCdEf.send",
        ),
        (
            "SCT12345TAbCdEf",
            "https://sctapi.ftqq.com/SCT12345TAbCdEf.send",
        ),
        (
            "  SCT12345TAbCdEf  ",
            "https://sctapi.ftqq.com/SCT12345TAbCdEf.send",
        ),
    ],
)
def test_resolve_serverchan_url_valid(sendkey: str, expected_url: str):
    assert resolve_serverchan_url(sendkey) == expected_url


@pytest.mark.parametrize(
    "invalid_key",
    [
        "scx-0-abc",
        "scx-abc-def",
        "scx-1-",
        "scx-1",
        "scx-",
        "scx-123456789012345678901-abc",
        "scx-12345-abc\ndef",
        "sctp",
        "sctpabc",
        "sctpt123",
        "sctp123",
        "sctp-123t",
    ],
)
def test_resolve_serverchan_url_invalid_raises_without_leaking_key(invalid_key: str):
    with pytest.raises(ValueError) as exc_info:
        resolve_serverchan_url(invalid_key)

    err_msg = str(exc_info.value)
    assert invalid_key not in err_msg
    assert invalid_key.strip() not in err_msg
    assert "sctapi.ftqq.com" not in err_msg
    assert "max.ft07.com" not in err_msg
    assert "push.ft07.com" not in err_msg


@pytest.mark.parametrize("empty_key", ["", "   ", "\t\n"])
def test_resolve_serverchan_url_empty_raises(empty_key: str):
    with pytest.raises(ValueError):
        resolve_serverchan_url(empty_key)


# --- Notifier.send_message 集成行为测试（mock requests.post）---


@pytest.mark.parametrize(
    ("sendkey", "expected_url"),
    [
        (
            "scx-12345-AbCdEfGhIjKlMnOpQrStUvWx",
            "https://12345.max.ft07.com/scx-12345-AbCdEfGhIjKlMnOpQrStUvWx.send",
        ),
        (
            "sctp12345tAbCdEf",
            "https://12345.push.ft07.com/send/sctp12345tAbCdEf.send",
        ),
        (
            "SCT12345TAbCdEf",
            "https://sctapi.ftqq.com/SCT12345TAbCdEf.send",
        ),
    ],
)
def test_serverchan_notifier_routes_and_posts_payload(
    monkeypatch, sendkey: str, expected_url: str
):
    import util.notifer.ServerChanUtil as mod

    captured: dict = {}

    def fake_post(url, *args, **kwargs):
        captured["url"] = url
        captured["headers"] = kwargs.get("headers")
        captured["data"] = kwargs.get("data")
        captured["timeout"] = kwargs.get("timeout")
        return _FakeResp()

    monkeypatch.setattr(mod.requests, "post", fake_post)

    notifier = ServerChanTurboNotifier(
        token=sendkey, title="默认标题", content="默认内容"
    )
    notifier.send_message("抢票成功", "订单已生成，请尽快支付")

    assert captured["url"] == expected_url
    assert captured["headers"] == {"Content-Type": "application/json"}
    assert json.loads(captured["data"]) == {
        "title": "抢票成功",
        "desp": "订单已生成，请尽快支付",
    }
    assert captured["timeout"] == DEFAULT_HTTP_TIMEOUT


@pytest.mark.parametrize(
    "invalid_key",
    [
        "scx-0-abc",
        "scx-abc-def",
        "scx-1-",
        "scx-1",
        "sctpabc",
    ],
)
def test_serverchan_notifier_invalid_key_does_not_fallback_or_call_post(
    monkeypatch, invalid_key: str
):
    import util.notifer.ServerChanUtil as mod

    called = False

    def fail_if_called(*args, **kwargs):
        nonlocal called
        called = True
        return _FakeResp()

    monkeypatch.setattr(mod.requests, "post", fail_if_called)

    notifier = ServerChanTurboNotifier(token=invalid_key, title="t", content="c")
    with pytest.raises(ValueError) as exc_info:
        notifier.send_message("标题", "内容")

    assert called is False
    assert invalid_key not in str(exc_info.value)


def test_notifier_manager_create_from_config_with_serverchan_max(monkeypatch):
    import util.notifer.ServerChanUtil as mod

    captured: dict = {}

    def fake_post(url, *args, **kwargs):
        captured["url"] = url
        captured["headers"] = kwargs.get("headers")
        captured["data"] = kwargs.get("data")
        return _FakeResp()

    monkeypatch.setattr(mod.requests, "post", fake_post)

    config = NotifierConfig(serverchan_key="scx-12345-AbCdEfGhIjKlMnOpQrStUvWx")
    manager = NotifierManager.create_from_config(
        config=config, title="t", content="c", include_audio=False
    )

    assert "ServerChanTurbo" in manager.notifier_dict
    results = manager.send_all_sync("抢票成功", "请付款", retries=1, backoff=0)
    assert results == {"ServerChanTurbo": True}
    assert (
        captured["url"]
        == "https://12345.max.ft07.com/scx-12345-AbCdEfGhIjKlMnOpQrStUvWx.send"
    )
    assert json.loads(captured["data"]) == {"title": "抢票成功", "desp": "请付款"}


def test_serverchan_notifier_real_http_post_via_local_mock_server(monkeypatch):
    """通过本地真实 HTTP Server 验证实际发出的 POST 路径、请求头与 JSON 请求体。"""
    import util.notifer.ServerChanUtil as mod

    received: dict = {}

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            received["path"] = self.path
            received["content_type"] = self.headers.get("Content-Type")
            received["body"] = json.loads(self.rfile.read(length).decode("utf-8"))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"code": 0, "message": "", "data": {}}')

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    original_post = requests.post
    resolved_urls: list[str] = []

    def redirected_post(url, *args, **kwargs):
        resolved_urls.append(url)
        assert url == (
            "https://12345.max.ft07.com/scx-12345-AbCdEfGhIjKlMnOpQrStUvWx.send"
        )
        local_url = url.replace(
            "https://12345.max.ft07.com", f"http://127.0.0.1:{port}"
        )
        return original_post(local_url, *args, **kwargs)

    try:
        monkeypatch.setattr(mod.requests, "post", redirected_post)
        notifier = ServerChanTurboNotifier(
            token="scx-12345-AbCdEfGhIjKlMnOpQrStUvWx",
            title="t",
            content="c",
            timeout=(3, 5),
        )
        notifier.send_message("Max测试标题", "Max测试正文")
    finally:
        server.shutdown()
        server.server_close()

    assert resolved_urls == [
        "https://12345.max.ft07.com/scx-12345-AbCdEfGhIjKlMnOpQrStUvWx.send"
    ]
    assert received["path"] == "/scx-12345-AbCdEfGhIjKlMnOpQrStUvWx.send"
    assert received["content_type"] == "application/json"
    assert received["body"] == {"title": "Max测试标题", "desp": "Max测试正文"}
