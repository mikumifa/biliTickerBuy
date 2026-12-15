from __future__ import annotations

import json

from remote.cli import RemoteCliArgs
from remote.runner import TASK_COMPLETED_MARKER, run_remote_cli
from remote.server import RemoteServer, RemoteServerConfig
from tests.remote_helpers import make_ticket_config, slow_factory, success_factory

TOKEN = "pytest-runner-token-0123456789"


def _server(tmp_path, name: str, factory) -> RemoteServer:
    config = RemoteServerConfig(
        host="127.0.0.1",
        port=0,
        token=TOKEN,
        cluster_id=name,
        cluster_name=name,
        data_dir=str(tmp_path / name),
        max_concurrent_jobs=2,
    )
    server = RemoteServer(config, buy_factory=factory)
    server.start_background()
    return server


def test_runner_success_logs_payment_markers(tmp_path, monkeypatch):
    server = _server(tmp_path, "c1", success_factory(delay=0.01))
    config_path = tmp_path / "ticket.json"
    config_path.write_text(
        json.dumps(make_ticket_config(), ensure_ascii=False),
        encoding="utf-8",
    )
    log_path = tmp_path / "runner.log"
    monkeypatch.setattr("remote.runner.webbrowser.open", lambda *a, **k: True)
    args = RemoteCliArgs(
        config_file=str(config_path),
        server=f"http://127.0.0.1:{server.port}",
        token=TOKEN,
        mode="server",
        timeout=10,
        poll_interval=0.1,
        lease_seconds=30,
        log_file=str(log_path),
        quiet=True,
    )
    try:
        exit_code = run_remote_cli(args)
    finally:
        server.stop()

    assert exit_code == 0
    text = log_path.read_text(encoding="utf-8")
    assert "远程抢票成功" in text
    assert "PAYMENT_QR_URL=https://pay.example.com/qr/12345" in text
    assert "ORDER_ID=12345" in text
    assert TASK_COMPLETED_MARKER in text


def test_runner_failure_returns_non_zero(tmp_path):
    server = _server(tmp_path, "c1", slow_factory(delay=0.05))
    config_path = tmp_path / "ticket.json"
    config_path.write_text(json.dumps(make_ticket_config()), encoding="utf-8")
    log_path = tmp_path / "runner.log"
    args = RemoteCliArgs(
        config_file=str(config_path),
        server=f"http://127.0.0.1:{server.port}",
        token="wrong-token",
        mode="server",
        timeout=5,
        poll_interval=0.1,
        log_file=str(log_path),
        quiet=True,
    )
    try:
        exit_code = run_remote_cli(args)
    finally:
        server.stop()
    assert exit_code == 1
    text = log_path.read_text(encoding="utf-8")
    assert "鉴权失败" in text
    assert "远程抢票未成功" in text
    assert TASK_COMPLETED_MARKER in text


def test_runner_rejects_invalid_config_file(tmp_path):
    log_path = tmp_path / "runner.log"
    args = RemoteCliArgs(
        config_file=str(tmp_path / "missing.json"),
        server="http://127.0.0.1:1",
        token=TOKEN,
        mode="server",
        log_file=str(log_path),
        quiet=True,
    )
    assert run_remote_cli(args) == 2
    assert TASK_COMPLETED_MARKER in log_path.read_text(encoding="utf-8")


def test_runner_cdn_fanout_uses_first_success(tmp_path, monkeypatch):
    fast = _server(tmp_path, "fast", success_factory(delay=0.01))
    slow = _server(tmp_path, "slow", slow_factory(delay=0.1))
    config_path = tmp_path / "ticket.json"
    config_path.write_text(json.dumps(make_ticket_config()), encoding="utf-8")
    log_path = tmp_path / "runner-cdn.log"
    monkeypatch.setattr("remote.runner.webbrowser.open", lambda *a, **k: True)
    args = RemoteCliArgs(
        config_file=str(config_path),
        mode="cdn",
        token=TOKEN,
        cluster_urls=(
            f"fast=http://127.0.0.1:{fast.port}\nslow=http://127.0.0.1:{slow.port}"
        ),
        fanout=2,
        stagger_ms=0,
        timeout=10,
        poll_interval=0.1,
        lease_seconds=30,
        log_file=str(log_path),
        quiet=True,
    )
    try:
        exit_code = run_remote_cli(args)
    finally:
        fast.stop()
        slow.stop()
    assert exit_code == 0
    text = log_path.read_text(encoding="utf-8")
    assert "[fast]" in text
    assert "[slow]" in text
    assert "已取消" in text or "取消" in text
    assert "PAYMENT_QR_URL=https://pay.example.com/qr/12345" in text
    assert TASK_COMPLETED_MARKER in text
