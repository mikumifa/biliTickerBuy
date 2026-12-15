from __future__ import annotations

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from remote.client import RemoteApiError, RemoteClient, RemoteClientOptions
from remote.clusters import RemoteEndpoint
from remote.protocol import PROTOCOL_VERSION


class _StubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        pass

    def do_GET(self):  # noqa: N802
        state = self.server.state
        with state["lock"]:
            index = state["count"]
            state["count"] += 1
            responses = state["responses"]
        status, content_type, body = responses[min(index, len(responses) - 1)]
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.fixture
def stub_server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    httpd.daemon_threads = True
    httpd.state = {"lock": threading.Lock(), "count": 0, "responses": []}
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()


def _endpoint(httpd) -> RemoteEndpoint:
    return RemoteEndpoint(
        cluster_id="stub",
        base_url=f"http://127.0.0.1:{httpd.server_address[1]}",
    )


def test_retries_transient_errors(stub_server):
    stub_server.state["responses"] = [
        (500, "application/json", json.dumps({"ok": False, "error": "boom"})),
        (502, "application/json", json.dumps({"ok": False, "error": "bad gateway"})),
        (200, "application/json", json.dumps({"ok": True, "cluster": {"id": "x"}})),
    ]
    client = RemoteClient(
        _endpoint(stub_server),
        RemoteClientOptions(token="t", timeout=5, retries=3, backoff_seconds=0),
    )
    try:
        assert client.health()["ok"] is True
    finally:
        client.close()
    assert stub_server.state["count"] == 3


def test_non_json_response_has_cdn_hint(stub_server):
    stub_server.state["responses"] = [
        (200, "text/html; charset=utf-8", "<html><body>CDN error</body></html>"),
    ]
    client = RemoteClient(
        _endpoint(stub_server),
        RemoteClientOptions(token="t", timeout=5, retries=1, backoff_seconds=0),
    )
    try:
        with pytest.raises(RemoteApiError) as excinfo:
            client.health()
        error = excinfo.value
        assert error.code == "non_json_response"
        assert "HTML" in str(error)
    finally:
        client.close()


def test_auth_error_is_not_retried(stub_server):
    stub_server.state["responses"] = [
        (401, "application/json", json.dumps({"ok": False, "code": "unauthorized"})),
        (200, "application/json", json.dumps({"ok": True})),
    ]
    client = RemoteClient(
        _endpoint(stub_server),
        RemoteClientOptions(token="t", timeout=5, retries=3, backoff_seconds=0),
    )
    try:
        with pytest.raises(RemoteApiError) as excinfo:
            client.health()
        assert excinfo.value.status_code == 401
    finally:
        client.close()
    assert stub_server.state["count"] == 1


def test_tencent_type_d_signing(monkeypatch):
    import remote.client as client_module

    monkeypatch.setattr(client_module.time, "time", lambda: 1700000000)
    endpoint = RemoteEndpoint(
        cluster_id="c1",
        base_url="https://cdn.example.com/c1",
    )
    client = RemoteClient(
        endpoint,
        RemoteClientOptions(
            token="t",
            cdn_auth_type="typeD",
            cdn_auth_key="abcdef123456",
            cdn_auth_ttl=300,
        ),
    )
    try:
        signed = client._apply_cdn_auth(
            "https://cdn.example.com/c1/api/v1/jobs/abc/events?since=3&limit=10"
        )
        expected_sign = hashlib.md5(
            b"abcdef123456/c1/api/v1/jobs/abc/events1700000000"
        ).hexdigest()
        assert "sign=" + expected_sign in signed
        assert "t=1700000000" in signed
        assert signed.startswith(
            "https://cdn.example.com/c1/api/v1/jobs/abc/events?since=3&limit=10&"
        )
    finally:
        client.close()


def test_job_url_prefers_server_links_only_when_enabled():
    endpoint = RemoteEndpoint(cluster_id="c1", base_url="https://cdn.example.com/c1")
    links = {"self": "https://c1.example.com/api/v1/jobs/job-1"}
    follow = RemoteClient(
        endpoint,
        RemoteClientOptions(token="t", follow_server_links=True),
    )
    try:
        assert (
            follow._job_url("job-1", "", links)
            == "https://c1.example.com/api/v1/jobs/job-1"
        )
    finally:
        follow.close()

    no_follow = RemoteClient(
        endpoint,
        RemoteClientOptions(token="t", follow_server_links=False),
    )
    try:
        assert (
            no_follow._job_url("job-1", "", links)
            == "https://cdn.example.com/c1/api/v1/jobs/job-1"
        )
    finally:
        no_follow.close()


def test_request_headers_include_protocol_and_signing():
    endpoint = RemoteEndpoint(cluster_id="c1", base_url="http://127.0.0.1:9")
    client = RemoteClient(
        endpoint,
        RemoteClientOptions(
            token="secret-token",
            signing_secret="signing-secret",
            client_name="pytest",
        ),
    )
    try:
        headers = client._build_headers(
            "GET",
            "http://127.0.0.1:9/api/v1/health",
            b"",
        )
        assert headers["X-BTB-Protocol"] == str(PROTOCOL_VERSION)
        assert headers["X-BTB-Client"] == "pytest"
        assert headers["Authorization"] == "Bearer secret-token"
        for header in ("X-BTB-Signature", "X-BTB-Timestamp", "X-BTB-Nonce"):
            assert headers[header]
    finally:
        client.close()
