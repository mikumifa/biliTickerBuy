from __future__ import annotations

import time

import pytest
import requests

from remote.client import RemoteApiError, RemoteClient, RemoteClientOptions
from remote.clusters import RemoteEndpoint
from remote.protocol import (
    build_signature,
    normalize_base_url,
    NonceCache,
    RemoteJobSpec,
    RemoteProtocolError,
    validate_job_payload,
)
from remote.server import RemoteServer, RemoteServerConfig
from tests.remote_helpers import (
    make_payload,
    slow_factory,
    success_factory,
    wait_for_job_status,
)

TOKEN = "pytest-remote-token-0123456789"
SIGNING_SECRET = "pytest-signing-secret"


def _start_server(tmp_path, *, buy_factory=None, **overrides):
    config = RemoteServerConfig(
        host="127.0.0.1",
        port=0,
        token=overrides.pop("token", TOKEN),
        cluster_id=overrides.pop("cluster_id", "c1"),
        cluster_name=overrides.pop("cluster_name", "测试集群"),
        data_dir=str(tmp_path / "data"),
        max_concurrent_jobs=overrides.pop("max_concurrent_jobs", 2),
        **overrides,
    )
    server = RemoteServer(config, buy_factory=buy_factory or success_factory())
    server.start_background()
    return server


def _endpoint(server, *, base_url: str | None = None) -> RemoteEndpoint:
    return RemoteEndpoint(
        cluster_id=server.config.cluster_id,
        base_url=base_url or f"http://127.0.0.1:{server.port}",
    )


def _client(server, **overrides) -> RemoteClient:
    options = RemoteClientOptions(
        token=overrides.pop("token", TOKEN),
        timeout=overrides.pop("timeout", 10),
        retries=overrides.pop("retries", 2),
        backoff_seconds=0.0,
        **overrides,
    )
    return RemoteClient(_endpoint(server), options)


@pytest.fixture
def running_server(tmp_path):
    server = _start_server(tmp_path)
    try:
        yield server
    finally:
        server.stop()


def test_health_and_clusters(running_server):
    server = running_server
    client = _client(server)
    try:
        health = client.health()
        assert health["ok"] is True
        assert health["protocol_version"] == 1
        assert health["cluster"]["id"] == "c1"
        assert health["cluster"]["name"] == "测试集群"
        assert health["server"]["max_concurrent_jobs"] == 2

        clusters = client.clusters()
        assert clusters["ok"] is True
        assert [item["id"] for item in clusters["clusters"]] == ["c1"]

        head = requests.head(
            f"http://127.0.0.1:{server.port}/healthz",
            timeout=5,
        )
        assert head.status_code == 200
        assert head.text == ""
    finally:
        client.close()


def test_authentication_is_required(running_server):
    server = running_server
    client = _client(server, token="wrong-token")
    try:
        with pytest.raises(RemoteApiError) as excinfo:
            client.health()
        assert excinfo.value.status_code == 401
        assert excinfo.value.code == "unauthorized"
    finally:
        client.close()

    anonymous = requests.get(
        f"http://127.0.0.1:{server.port}/api/v1/health",
        timeout=5,
    )
    assert anonymous.status_code == 401
    assert anonymous.json()["code"] == "unauthorized"


def test_job_lifecycle_and_idempotency(running_server):
    server = running_server
    client = _client(server)
    try:
        payload = make_payload(lease_seconds=30)
        created = client.submit_job(payload, idempotency_key="idem-1")
        job = created["job"]
        assert created["created"] is True
        assert job["status"] in {"queued", "running"}
        job_id = job["job_id"]

        duplicate = client.submit_job(payload, idempotency_key="idem-1")
        assert duplicate["created"] is False
        assert duplicate["job"]["job_id"] == job_id

        final = wait_for_job_status(client, job_id, {"succeeded"})
        assert final["payment_qr_url"] == "https://pay.example.com/qr/12345"
        assert str(final["order_id"]) == "12345"
        assert final["order_detail_url"] == "https://pay.example.com/order/12345"
        assert final["label"] == "pytest-remote"

        events = client.job_events(job_id, since=0)
        assert events["finished"] is True
        messages = [event.get("message", "") for event in events["events"]]
        assert any("抢票成功" in message for message in messages)
        assert any("PAYMENT_QR_URL=" in message for message in messages)
        assert events["next_seq"] >= len(events["events"])
    finally:
        client.close()


def test_events_pagination_does_not_skip_messages(running_server):
    client = _client(running_server)
    try:
        job_id = client.submit_job(make_payload())["job"]["job_id"]
        wait_for_job_status(client, job_id, {"succeeded"})
        collected: list[int] = []
        since = 0
        for _ in range(50):
            response = client.job_events(job_id, since=since, limit=1)
            events = response.get("events") or []
            if events:
                assert events[0]["seq"] == since + 1
                collected.append(events[0]["seq"])
                since = response["next_seq"]
                continue
            break
        assert collected == list(range(1, len(collected) + 1))
        assert len(collected) >= 5
    finally:
        client.close()


def test_cancel_running_job(tmp_path):
    server = _start_server(tmp_path, buy_factory=slow_factory(delay=0.1))
    client = _client(server)
    try:
        job_id = client.submit_job(make_payload(lease_seconds=30))["job"]["job_id"]
        wait_for_job_status(client, job_id, {"running"}, timeout=5)
        response = client.cancel_job(job_id)
        assert response["ok"] is True
        assert response["cancelled"] is True
        final = wait_for_job_status(client, job_id, {"cancelled"}, timeout=5)
        assert final["cancel_requested"] is True
    finally:
        client.close()
        server.stop()


def test_lease_expiry_cancels_orphan_job(tmp_path):
    server = _start_server(tmp_path, buy_factory=slow_factory(delay=0.1))
    server.manager.config.lease_grace_seconds = 0.2
    client = _client(server)
    try:
        job_id = client.submit_job(make_payload(lease_seconds=0.3))["job"]["job_id"]
        wait_for_job_status(client, job_id, {"running"}, timeout=5)
        final = wait_for_job_status(client, job_id, {"cancelled"}, timeout=8)
        assert final["cancel_requested"] is True
        events = client.job_events(job_id, since=0)
        messages = " ".join(event.get("message", "") for event in events["events"])
        assert "租约" in messages
    finally:
        client.close()
        server.stop()


def test_signing_and_replay_protection(tmp_path):
    server = _start_server(tmp_path, signing_secret=SIGNING_SECRET)
    client = _client(server, signing_secret=SIGNING_SECRET)
    try:
        assert client.health()["ok"] is True
    finally:
        client.close()

    bad = _client(server, signing_secret="wrong-secret")
    try:
        with pytest.raises(RemoteApiError) as excinfo:
            bad.health()
        assert excinfo.value.code == "invalid_signature"
    finally:
        bad.close()

    path = "/api/v1/health"
    timestamp = str(int(time.time()))
    nonce = "nonce-abcdef"
    signature = build_signature(
        SIGNING_SECRET,
        "GET",
        path,
        b"",
        timestamp,
        nonce,
    )
    headers = {
        "X-BTB-Token": TOKEN,
        "X-BTB-Signature": signature,
        "X-BTB-Timestamp": timestamp,
        "X-BTB-Nonce": nonce,
    }
    url = f"http://127.0.0.1:{server.port}{path}"
    assert requests.get(url, headers=headers, timeout=5).status_code == 200
    replayed = requests.get(url, headers=headers, timeout=5)
    assert replayed.status_code == 401
    assert replayed.json()["code"] == "replayed_request"
    server.stop()


def test_path_prefix_routing(tmp_path):
    server = _start_server(tmp_path, path_prefixes=("/c1",))
    base_url = f"http://127.0.0.1:{server.port}/c1"
    client = RemoteClient(
        _endpoint(server, base_url=base_url),
        RemoteClientOptions(token=TOKEN, timeout=10, retries=1),
    )
    try:
        assert client.health()["cluster"]["id"] == "c1"
        job_id = client.submit_job(make_payload())["job"]["job_id"]
        final = wait_for_job_status(client, job_id, {"succeeded"})
        assert final["status"] == "succeeded"
        events = client.job_events(job_id, since=0)
        assert events["events"], "expected at least one event"
    finally:
        client.close()
        server.stop()


def test_auto_cluster_path_prefix(tmp_path):
    server = _start_server(tmp_path)
    base_url = f"http://127.0.0.1:{server.port}/c/c1"
    client = RemoteClient(
        _endpoint(server, base_url=base_url),
        RemoteClientOptions(token=TOKEN, timeout=10, retries=1),
    )
    try:
        assert client.health()["cluster"]["id"] == "c1"
    finally:
        client.close()
        server.stop()


def test_strip_path_prefix_helper():
    from remote.server import strip_path_prefix

    assert strip_path_prefix("/c1/api/v1/health", ("/c1",)) == "/api/v1/health"
    assert strip_path_prefix("/c1", ("/c1",)) == "/"
    assert strip_path_prefix("/c10/x", ("/c1",)) == "/c10/x"
    assert strip_path_prefix("/c2/x", ("/c1", "/c2")) == "/x"


def test_type_d_signed_requests_are_accepted(running_server):
    client = RemoteClient(
        _endpoint(running_server),
        RemoteClientOptions(
            token=TOKEN,
            timeout=10,
            retries=1,
            cdn_auth_type="typeD",
            cdn_auth_key="abcdef123456",
        ),
    )
    try:
        assert client.health()["cluster"]["id"] == "c1"
        job_id = client.submit_job(make_payload())["job"]["job_id"]
        assert wait_for_job_status(client, job_id, {"succeeded"})["status"] == (
            "succeeded"
        )
    finally:
        client.close()


def test_invalid_config_is_rejected(running_server):
    client = _client(running_server)
    try:
        payload = make_payload()
        payload["config"]["cookies"] = []
        with pytest.raises(RemoteApiError) as excinfo:
            client.submit_job(payload)
        assert excinfo.value.status_code == 400
        assert excinfo.value.code == "invalid_config"
    finally:
        client.close()


def test_protocol_validation_helpers():
    payload = validate_job_payload(make_payload(lease_seconds=30))
    assert payload["options"]["lease_seconds"] == 30.0
    assert payload["client_job_id"] == "client-job-1"

    with pytest.raises(RemoteProtocolError):
        validate_job_payload({"runtime": {}})
    with pytest.raises(RemoteProtocolError):
        validate_job_payload({**make_payload(), "protocol_version": 99})
    with pytest.raises(RemoteProtocolError):
        validate_job_payload({**make_payload(), "options": {"lease_seconds": -1}})

    spec = RemoteJobSpec.from_mapping(
        {
            "config": make_payload()["config"],
            "runtime": {"interval": 1000},
            "target": {"mode": "server"},
            "label": "spec",
        }
    )
    assert spec.client_job_id
    assert spec.server_payload()["protocol_version"] == 1

    assert normalize_base_url("https://cdn.example.com/c1/") == (
        "https://cdn.example.com/c1"
    )
    with pytest.raises(ValueError):
        normalize_base_url("https://cdn.example.com/c1?x=1")

    cache = NonceCache()
    assert cache.remember("n1", 60) is True
    assert cache.remember("n1", 60) is False
