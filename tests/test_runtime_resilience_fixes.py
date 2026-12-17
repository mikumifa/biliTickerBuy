"""针对通知重试状态、CLI 路径解析、非 JSON 响应容错与前端轮询清理的回归测试。"""

import inspect
import os
import sys
import time

import httpx
import loguru

import app_cmd.ticker as ticker_mod
import util as util_mod
from util.notifer.Notifier import NotifierBase
from util.request.BiliRequest import BiliRequest


class _RecordingNotifier(NotifierBase):
    def __init__(self, *, fail_times: int = 0, interval_seconds: float = 0.01):
        super().__init__(
            title="t",
            content="c",
            interval_seconds=interval_seconds,
            duration_minutes=1,
        )
        self.fail_times = fail_times
        self.messages: list[str] = []

    def send_message(self, title, message):
        self.messages.append(message)
        if len(self.messages) <= self.fail_times:
            raise RuntimeError("simulated error")


def test_notifier_run_increments_count_and_logs_success():
    logs: list[str] = []
    sink_id = loguru.logger.add(logs.append)
    try:
        notifier = _RecordingNotifier(fail_times=1, interval_seconds=0.01)
        notifier.run()
    finally:
        loguru.logger.remove(sink_id)

    assert len(notifier.messages) == 2
    assert "[#1," in notifier.messages[0]
    assert "[#2," in notifier.messages[1]
    assert any("通知发送成功" in line for line in logs)


def test_notifier_stop_wakes_retry_sleep_and_does_not_log_success():
    logs: list[str] = []
    sink_id = loguru.logger.add(logs.append)
    try:
        notifier = _RecordingNotifier(fail_times=999, interval_seconds=30)
        notifier.start()
        deadline = time.perf_counter() + 2.0
        while not notifier.messages and time.perf_counter() < deadline:
            time.sleep(0.01)
        assert notifier.messages

        t0 = time.perf_counter()
        notifier.stop()
        elapsed = time.perf_counter() - t0
    finally:
        loguru.logger.remove(sink_id)

    assert elapsed < 1.0
    assert not any("通知发送成功" in line for line in logs)
    assert any("通知未送达" in line for line in logs)


def test_get_exec_path_modes(monkeypatch, tmp_path):
    # 1) PyInstaller frozen 模式返回可执行文件所在目录
    fake_exe = tmp_path / "dist" / "biliTickerBuy"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    assert util_mod.get_exec_path() == os.path.dirname(os.path.realpath(str(fake_exe)))

    # 2) 非 frozen 源码目录（即使 argv[0] 不是 .py，如 pytest / btb）返回仓库根目录
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(sys, "argv", ["/usr/local/bin/btb"])
    expected_root = os.path.dirname(os.path.dirname(os.path.abspath(util_mod.__file__)))
    assert util_mod.get_exec_path() == expected_root

    # 3) 非 frozen 的 site-packages 安装（无 pyproject.toml 且 argv[0] 为 btb）回退到 cwd
    fake_site_pkg_init = tmp_path / "site-packages" / "util" / "__init__.py"
    fake_site_pkg_init.parent.mkdir(parents=True)
    fake_site_pkg_init.write_text("", encoding="utf-8")
    monkeypatch.setattr(util_mod, "__file__", str(fake_site_pkg_init))
    monkeypatch.chdir(tmp_path)
    assert util_mod.get_exec_path() == str(tmp_path)


def test_bili_request_handles_non_json_and_non_dict_200_responses(monkeypatch):
    request = BiliRequest(cookies=[])
    url = "https://show.bilibili.com/api/ticket/order/prepare"

    html_resp = httpx.Response(
        200,
        text="<html><body>WAF</body></html>",
        headers={"content-type": "text/html"},
        request=httpx.Request("POST", url),
    )
    monkeypatch.setattr(request, "_h2_send", lambda *args, **kwargs: html_resp)
    assert request.post(url, data={}) is html_resp

    list_resp = httpx.Response(
        200,
        json=[1, 2, 3],
        request=httpx.Request("GET", url),
    )
    monkeypatch.setattr(request, "_h2_send", lambda *args, **kwargs: list_resp)
    assert request.get(url) is list_resp

    unauth_resp = httpx.Response(
        200,
        json={"errno": 3, "msg": "请先登录"},
        request=httpx.Request("GET", url),
    )
    monkeypatch.setattr(request, "_h2_send", lambda *args, **kwargs: unauth_resp)
    try:
        request.get(url)
    except RuntimeError as exc:
        assert "当前未登录" in str(exc)
    else:
        raise AssertionError("expected RuntimeError for unauthenticated response")


def test_ticker_ui_has_no_unbounded_polling_or_dead_exit_helper():
    assert not hasattr(ticker_mod, "exit_app_ui")
    source = inspect.getsource(ticker_mod.ticker_cmd)
    assert "setTimeout(enhance,300)" not in source
