from __future__ import annotations

import time

from remote.client import RemoteClient, RemoteClientOptions
from remote.clusters import RemoteEndpoint
from remote.fanout import FanoutOptions, RemoteFanout
from remote.protocol import RemoteJobSpec
from remote.server import RemoteServer, RemoteServerConfig
from tests.remote_helpers import (
    completed_factory,
    make_ticket_config,
    slow_factory,
    success_factory,
)

TOKEN = "pytest-fanout-token-0123456789"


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


def _spec(cluster_ids: list[str]) -> RemoteJobSpec:
    return RemoteJobSpec(
        config=make_ticket_config(),
        runtime={"interval": 500},
        target={
            "mode": "cdn",
            "token": TOKEN,
            "cluster_urls": "\n".join(
                "{cid}=http://127.0.0.1:{port}".format(
                    cid=cid,
                    port=port,
                )
                for cid, port in _PORTS.items()
            ),
            "fanout": len(cluster_ids),
            "cancel_on_success": True,
        },
        options={"lease_seconds": 30},
        label="fanout-test",
    )


_PORTS: dict[str, int] = {}


def test_fanout_stops_other_clusters_after_success(tmp_path):
    fast = _server(tmp_path, "fast", success_factory(delay=0.02))
    slow = _server(tmp_path, "slow", slow_factory(delay=0.1))
    _PORTS.clear()
    _PORTS.update({"fast": fast.port, "slow": slow.port})
    try:
        endpoints = [
            RemoteEndpoint("fast", f"http://127.0.0.1:{fast.port}"),
            RemoteEndpoint("slow", f"http://127.0.0.1:{slow.port}"),
        ]
        logs: list[str] = []
        fanout = RemoteFanout(
            _spec(["fast", "slow"]),
            endpoints,
            client_options=RemoteClientOptions(
                token=TOKEN,
                timeout=10,
                retries=2,
                backoff_seconds=0,
            ),
            options=FanoutOptions(
                cancel_on_success=True,
                poll_interval=0.1,
                heartbeat_interval=0.5,
                lease_seconds=30,
                wait_after_success_seconds=10,
            ),
            log=logs.append,
        )
        summary = fanout.run()

        assert summary["ok"] is True
        assert summary["status"] == "succeeded"
        assert summary["cluster"]["id"] == "fast"
        assert summary["payment"]["payment_qr_url"] == (
            "https://pay.example.com/qr/12345"
        )
        assert summary["payment"]["order_id"] == 12345
        assert any("★" in message and "fast" in message for message in logs)
        assert any("取消" in message for message in logs)

        slow_job = next(job for job in summary["jobs"] if job["cluster_id"] == "slow")
        client = RemoteClient(
            endpoints[1],
            RemoteClientOptions(token=TOKEN, timeout=10, retries=1),
        )
        try:
            deadline = time.time() + 6
            status = ""
            while time.time() < deadline:
                status = client.job_status(slow_job["job_id"])["job"]["status"]
                if status in {"cancelled", "failed", "completed"}:
                    break
                time.sleep(0.1)
            assert status == "cancelled"
        finally:
            client.close()
    finally:
        fast.stop()
        slow.stop()


def test_fanout_without_cancel_lets_other_clusters_finish(tmp_path):
    fast = _server(tmp_path, "fast", success_factory(delay=0.01))
    slow = _server(tmp_path, "slow", completed_factory(delay=0.2))
    endpoints = [
        RemoteEndpoint("fast", f"http://127.0.0.1:{fast.port}"),
        RemoteEndpoint("slow", f"http://127.0.0.1:{slow.port}"),
    ]
    try:
        logs: list[str] = []
        fanout = RemoteFanout(
            RemoteJobSpec(
                config=make_ticket_config(),
                runtime={"interval": 500},
                target={"mode": "cdn"},
                options={"lease_seconds": 30},
                label="fanout-no-cancel",
            ),
            endpoints,
            client_options=RemoteClientOptions(
                token=TOKEN,
                timeout=10,
                retries=1,
                backoff_seconds=0,
            ),
            options=FanoutOptions(
                cancel_on_success=False,
                poll_interval=0.1,
                heartbeat_interval=0.5,
                lease_seconds=30,
            ),
            log=logs.append,
        )
        summary = fanout.run()
        assert summary["ok"] is True
        slow_job = next(job for job in summary["jobs"] if job["cluster_id"] == "slow")
        assert slow_job["status"] == "completed"
        assert not any("取消" in message for message in logs)
    finally:
        fast.stop()
        slow.stop()


def test_fanout_reports_submit_failures(tmp_path):
    good = _server(tmp_path, "good", success_factory(delay=0.01))
    endpoints = [
        RemoteEndpoint("broken", "http://127.0.0.1:1"),
        RemoteEndpoint("good", f"http://127.0.0.1:{good.port}"),
    ]
    _PORTS.clear()
    _PORTS.update({"good": good.port})
    try:
        logs: list[str] = []
        fanout = RemoteFanout(
            _spec(["good"]),
            endpoints,
            client_options=RemoteClientOptions(
                token=TOKEN,
                timeout=3,
                retries=1,
                backoff_seconds=0,
            ),
            options=FanoutOptions(
                cancel_on_success=True,
                poll_interval=0.1,
                heartbeat_interval=0.5,
                lease_seconds=30,
                wait_after_success_seconds=10,
            ),
            log=logs.append,
        )
        summary = fanout.run()
        assert summary["ok"] is True
        assert summary["errors"]
        assert any("提交失败" in message for message in logs)
        assert len([job for job in summary["jobs"] if job["job_id"]]) == 1
    finally:
        good.stop()
