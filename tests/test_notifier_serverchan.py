import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import Mock

import pytest
import requests
from loguru import logger

from app_cmd.config.NotifierConfig import NotifierConfig
from interface.config import build_runtime_options
from util.notifer import ServerChanUtil as sc
from util.notifer.Notifier import NotificationRejected, NotifierManager


MAX_KEY = "scx-123-" + "Az09" * 6
MAX_URL = "https://123.max.ft07.com/v1/send"
SC3_KEY = "sctp456tExample"
SC3_URL = f"https://456.push.ft07.com/send/{SC3_KEY}.send"
ACCEPTED = {"pushid": "401", "message_id": "401"}


def response(status=200, data=None):
    result = requests.Response()
    result.status_code = status
    result._content = json.dumps(data).encode() if data is not None else b""
    return result


@pytest.fixture
def post(monkeypatch):
    monkeypatch.setattr(sc, "_cooldowns", {})
    mock = Mock(return_value=response(data=ACCEPTED))
    monkeypatch.setattr(sc.requests, "post", mock)
    return mock


def manager(**kwargs):
    return NotifierManager.create_from_config(
        NotifierConfig(**kwargs), title="标题", content="内容", include_audio=False
    )


def test_max_native_request_over_loopback(monkeypatch):
    received = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received["path"] = self.path
            received["auth"] = self.headers.get("Authorization")
            received["type"] = self.headers.get_content_type()
            received["body"] = json.loads(
                self.rfile.read(int(self.headers["Content-Length"]))
            )
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(ACCEPTED).encode())

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server, requests.Session() as session:
        session.trust_env = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def local_post(url, **kwargs):
            assert url == MAX_URL
            assert kwargs["timeout"] == (2, 4)
            assert kwargs["allow_redirects"] is False
            return session.post(
                url.replace(
                    "https://123.max.ft07.com", f"http://127.0.0.1:{server.server_port}"
                ),
                **kwargs,
            )

        monkeypatch.setattr(sc.requests, "post", local_post)
        try:
            sc.ServerChanTurboNotifier(
                f" {MAX_KEY}\n", "t", "c", timeout=(2, 4)
            ).send_message("标题", "内容")
        finally:
            server.shutdown()
            thread.join()
    assert received == {
        "path": "/v1/send",
        "auth": f"Bearer {MAX_KEY}",
        "type": "application/json",
        "body": {"title": "标题", "desp": "内容"},
    }


@pytest.mark.parametrize(
    "key",
    [
        "",
        " ",
        "scx-0-bad",
        "scx-x-bad",
        "scx-1-short",
        MAX_KEY.upper(),
        MAX_KEY + "/",
        "sctp",
        "sctp12t",
        "sctp1tbad?x",
        SC3_URL,
    ],
)
def test_invalid_key_is_not_sent_or_echoed(key, post):
    with pytest.raises(NotificationRejected) as exc:
        sc.ServerChanNotifier(key, "t", "c").send_message("t", "c")
    if key.strip():
        assert key not in str(exc.value)
    post.assert_not_called()


def test_three_channels_independent_and_runtime_roundtrip(post):
    opts = build_runtime_options(
        serverchanKey=" SCTexample ",
        serverchanExtraKey=MAX_KEY,
        serverchan3ApiUrl=SC3_URL,
    )
    cfg = NotifierConfig.from_runtime_options(opts)
    assert cfg == NotifierConfig.from_config_getter(opts.to_dict().get)
    for secret in (MAX_KEY, "SCTexample", SC3_KEY):
        assert secret not in repr(opts) and secret not in repr(cfg)
    post.side_effect = [
        response(data={"code": 0}),
        response(data=ACCEPTED),
        response(data={"errno": 0}),
    ]
    mgr = NotifierManager.create_from_config(cfg, "t", "c")
    assert mgr.send_all_sync("t", "c", retries=1) == {
        "ServerChanTurbo": True,
        "ServerChanMaxExtra": True,
        "ServerChan3": True,
    }
    assert [call.args[0] for call in post.call_args_list] == [
        "https://sctapi.ftqq.com/SCTexample.send",
        MAX_URL,
        SC3_URL,
    ]
    assert [call.kwargs["headers"] for call in post.call_args_list] == [
        {},
        {"Authorization": f"Bearer {MAX_KEY}"},
        {},
    ]


def test_matching_keys_are_deduplicated_but_legacy_url_is_independent(post):
    post.return_value = response(data={"code": 0})
    mgr = manager(
        serverchan_key=SC3_KEY,
        serverchan_extra_key=f" {SC3_KEY} ",
        serverchan3_api_url=SC3_URL,
    )
    assert mgr.send_all_sync("t", "c") == {"ServerChan3Key": True, "ServerChan3": True}
    assert [call.args[0] for call in post.call_args_list] == [SC3_URL, SC3_URL]


def test_extra_key_alone_and_legacy_custom_plain_text(post):
    post.side_effect = [response(data=ACCEPTED), response(204)]
    mgr = manager(
        serverchan_extra_key=MAX_KEY, serverchan3_api_url="https://example.org/hook"
    )
    assert mgr.send_all_sync("t", "c") == {
        "ServerChanMaxExtra": True,
        "ServerChan3": True,
    }


@pytest.mark.parametrize("status", [400, 401, 403])
def test_rejection_does_not_retry_even_on_exit(status, post):
    post.return_value = response(status)
    mgr = manager(serverchan_key=MAX_KEY)
    mgr.start_all()
    mgr.join_all()
    assert mgr.send_all_sync("标题", "内容") == {"ServerChanMax": False}
    assert post.call_count == 1


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {},
        {"pushid": "42"},
        {"message_id": "42"},
        {"code": 0},
        {"pushid": "42", "message_id": "67"},
        {"pushid": "x", "message_id": "x"},
    ],
)
def test_invalid_max_response_never_reports_success(payload, post):
    post.return_value = response(data=payload)
    assert not sc.ServerChanNotifier(MAX_KEY, "t", "c").send_once_sync("t", "c")
    assert post.call_count == 1


def test_business_failure_and_network_error_are_redacted_in_ui_and_logs(
    monkeypatch, post
):
    cfg = NotifierConfig(serverchan_key=SC3_KEY, serverchan3_api_url=SC3_URL)
    monkeypatch.setattr(NotifierConfig, "from_config_db", lambda: cfg)
    post.side_effect = [
        response(data={"code": 10001, "error": SC3_URL}),
        requests.ConnectionError(SC3_URL),
        requests.ConnectionError(SC3_URL),
    ]
    result = NotifierManager.test_all_notifiers(include_audio=False)
    assert "10001" in result and result.count("❌") == 2
    assert SC3_KEY not in result
    logs = []
    sink = logger.add(logs.append)
    try:
        assert not sc.ServerChan3Notifier(SC3_URL, "t", "c").send_once_sync(
            "t", "c", retries=1
        )
    finally:
        logger.remove(sink)
    assert logs and SC3_KEY not in "".join(logs)


def test_rate_limit_shared_across_managers_without_blocking_other_keys(
    monkeypatch, post
):
    now = Mock(return_value=10.0)
    monkeypatch.setattr(sc.time, "monotonic", now)
    limited = response(429)
    limited.headers["Retry-After"] = "20"
    post.side_effect = [limited, response(data={"code": 0}), response(data=ACCEPTED)]
    mgr = manager(serverchan_key=MAX_KEY)
    assert not mgr.send_all_sync("标题", "内容")["ServerChanMax"]
    now.return_value = 29.0
    assert manager(serverchan_key=MAX_KEY, serverchan_extra_key=SC3_KEY).send_all_sync(
        "t", "c"
    ) == {"ServerChanMax": False, "ServerChan3KeyExtra": True}
    now.return_value = 30.0
    assert mgr.send_all_sync("标题", "内容")["ServerChanMax"]
    assert post.call_count == 3


@pytest.mark.parametrize("retry_after", ["invalid", "", None])
def test_rate_limit_without_valid_header_uses_safe_default(retry_after, post):
    limited = response(429)
    if retry_after is not None:
        limited.headers["Retry-After"] = retry_after
    post.return_value = limited
    with pytest.raises(NotificationRejected, match="60 秒"):
        sc.ServerChanNotifier(MAX_KEY, "t", "c").send_message("t", "c")
    assert post.call_count == 1


def test_sc3_explicit_business_error_with_http_200_does_not_retry(post):
    post.return_value = response(data={"code": 0, "errno": 10002})
    mgr = manager(serverchan3_api_url=SC3_URL)
    assert mgr.send_all_sync("标题", "内容", backoff=0) == {"ServerChan3": False}
    assert post.call_count == 1


def test_background_success_does_not_suppress_the_next_task(post):
    for _ in range(2):
        mgr = manager(serverchan_key=MAX_KEY)
        mgr.start_all()
        mgr.join_all()
        assert mgr.send_all_sync("标题", "内容") == {"ServerChanMax": True}
    assert post.call_count == 2


def test_only_transient_failures_are_retried_and_can_be_recovered_on_exit(post):
    post.side_effect = [requests.Timeout(), response(503), response(data=ACCEPTED)]
    mgr = manager(serverchan_key=MAX_KEY, notify_retries=2, notify_backoff=0)
    mgr.start_all()
    mgr.join_all()
    assert post.call_count == 2
    assert mgr.send_all_sync("标题", "内容", retries=1) == {"ServerChanMax": True}
    assert post.call_count == 3


def test_exit_during_inflight_send_waits_and_does_not_send_twice(post):
    started, release = threading.Event(), threading.Event()

    def delayed(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return response(data=ACCEPTED)

    post.side_effect = delayed
    mgr = manager(serverchan_key=MAX_KEY)
    mgr.start_all()
    assert started.wait(5)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(mgr.send_all_sync, "标题", "内容")
        release.set()
        assert result.result(timeout=5) == {"ServerChanMax": True}
    mgr.join_all()
    assert post.call_count == 1
    assert mgr.send_all_sync("另一个标题", "内容") == {"ServerChanMax": True}
    assert post.call_count == 2
