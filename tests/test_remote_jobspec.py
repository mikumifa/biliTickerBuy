from __future__ import annotations

import json

import pytest

from app_cmd.config.BuyConfig import BuyConfig
from remote.clusters import RemoteTarget
from remote.jobspec import (
    build_job_spec,
    read_job_spec,
    spec_from_config_file,
    spec_summary,
    write_job_spec,
)
from remote.protocol import RemoteConfigurationError
from tests.remote_helpers import make_ticket_config


def test_build_job_spec_carries_runtime_and_notifier_settings():
    buy_config = BuyConfig.from_config_db(tickets_info="").with_overrides(
        interval=1234,
        time_start="2026-12-01T20:00:00",
        start_delay_ms=120,
    )
    buy_config.notifier_config = buy_config.notifier_config.with_overrides(
        serverchan_key="SCKEY",
        bark_token="BARK",
    )
    target = RemoteTarget(
        mode="server",
        server_url="https://grab.example.com",
        token="secret-token",
    )
    tickets_info = json.dumps(make_ticket_config(), ensure_ascii=False)
    spec = build_job_spec(
        buy_config=buy_config,
        tickets_info=tickets_info,
        target=target,
        label="demo",
    )
    assert spec.config["project_id"] == 1001
    assert spec.config["cookies"][0]["name"] == "SESSDATA"
    assert spec.runtime["interval"] == 1234
    assert spec.runtime["time_start"] == "2026-12-01T20:00:00"
    assert spec.runtime["start_delay_ms"] == 120
    assert spec.runtime["serverchanKey"] == "SCKEY"
    assert spec.runtime["barkToken"] == "BARK"
    assert spec.options["lease_seconds"] == 60.0
    assert spec.label == "demo"
    assert spec.target["token"] == "secret-token"

    summary = spec_summary(spec)
    assert summary["project_id"] == 1001
    assert summary["count"] == 1
    assert "SESSDATA" not in json.dumps(summary, ensure_ascii=False)
    assert "110101199001011234" not in json.dumps(summary, ensure_ascii=False)


def test_job_spec_file_roundtrip(tmp_path):
    buy_config = BuyConfig.from_config_db(tickets_info="")
    spec = build_job_spec(
        buy_config=buy_config,
        tickets_info=json.dumps(make_ticket_config()),
        target=RemoteTarget(
            mode="cdn",
            token="t",
            cluster_urls_text="c1=https://cdn.example.com/c1",
            fanout=2,
        ),
    )
    path = write_job_spec(tmp_path / "job.json", spec)
    assert path.exists()
    loaded = read_job_spec(path)
    assert loaded.client_job_id == spec.client_job_id
    assert loaded.target["mode"] == "cdn"
    assert loaded.target["fanout"] == 2


def test_invalid_tickets_info_raises():
    buy_config = BuyConfig.from_config_db(tickets_info="")
    with pytest.raises(RemoteConfigurationError):
        build_job_spec(
            buy_config=buy_config,
            tickets_info="not-json",
            target=RemoteTarget(
                mode="server",
                server_url="https://grab.example.com",
                token="t",
            ),
        )


def test_spec_from_config_file(tmp_path):
    config_path = tmp_path / "ticket.json"
    config_path.write_text(
        json.dumps(make_ticket_config(), ensure_ascii=False),
        encoding="utf-8",
    )
    spec = spec_from_config_file(
        config_path,
        target=RemoteTarget(
            mode="server",
            server_url="https://grab.example.com",
            token="t",
        ),
    )
    assert spec.label == "ticket.json"
    assert spec.config["sku_id"] == 2001

    with pytest.raises(RemoteConfigurationError):
        spec_from_config_file(
            tmp_path / "missing.json",
            target=RemoteTarget(
                mode="server",
                server_url="https://grab.example.com",
                token="t",
            ),
        )
