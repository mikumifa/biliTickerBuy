from __future__ import annotations

import json

import pytest

from remote.clusters import (
    ClusterEntry,
    RemoteTarget,
    infer_cluster_id,
    parse_cluster_urls,
    select_endpoints,
)
from remote.protocol import RemoteConfigurationError, RemoteProtocolError


def test_parse_cluster_urls_accepts_id_and_bare_urls():
    entries = parse_cluster_urls(
        """
        bj-1=https://cdn.example.com/c1
        https://sh.example.com
        sh-2 = https://cdn.example.com/c2/,
        """
    )
    assert [entry.cluster_id for entry in entries] == ["bj-1", "sh.example.com", "sh-2"]
    assert entries[0].base_url == "https://cdn.example.com/c1"
    assert entries[2].base_url == "https://cdn.example.com/c2"


def test_parse_cluster_urls_deduplicates_ids():
    entries = parse_cluster_urls(
        "https://a.example.com\nhttps://a.example.com\nhttps://b.example.com"
    )
    assert len(entries) == 3
    assert entries[0].cluster_id == "a.example.com"
    assert entries[1].cluster_id == "a.example.com-2"
    assert entries[2].cluster_id == "b.example.com"


def test_infer_cluster_id_from_path_and_host():
    assert infer_cluster_id("https://cdn.example.com/c/bj-1") == "bj-1"
    assert infer_cluster_id("https://sh-1.cdn.example.com") == "sh-1.cdn.example.com"


def test_manifest_validation():
    from remote.clusters import parse_cluster_entries

    entries = parse_cluster_entries(
        {
            "version": 1,
            "clusters": [
                {
                    "id": "bj-1",
                    "name": "北京一区",
                    "region": "ap-beijing",
                    "base_url": "https://cdn.example.com/c1",
                    "weight": 5,
                },
                {
                    "id": "sh-1",
                    "name": "上海一区",
                    "base_url": "https://cdn.example.com/c2",
                    "enabled": False,
                },
            ],
        }
    )
    assert entries[0].weight == 5
    assert entries[1].enabled is False

    with pytest.raises(RemoteProtocolError):
        parse_cluster_entries({"clusters": []})
    with pytest.raises(RemoteProtocolError):
        parse_cluster_entries(
            {
                "clusters": [
                    {"id": "a", "base_url": "https://a.example.com"},
                    {"id": "a", "base_url": "https://b.example.com"},
                ]
            }
        )
    with pytest.raises(RemoteProtocolError):
        ClusterEntry(cluster_id="bad id", base_url="https://a.example.com")


def test_select_endpoints_weight_and_limit():
    entries = [
        ClusterEntry("a", "https://a.example.com", weight=1),
        ClusterEntry("b", "https://b.example.com", weight=10),
        ClusterEntry("c", "https://c.example.com", weight=5),
        ClusterEntry("d", "https://d.example.com", enabled=False, weight=99),
    ]
    endpoints = select_endpoints(entries, limit=2)
    assert [endpoint.cluster_id for endpoint in endpoints] == ["b", "c"]

    selected = select_endpoints(entries, cluster_ids=["c", "a"])
    assert [endpoint.cluster_id for endpoint in selected] == ["c", "a"]

    with pytest.raises(RemoteConfigurationError):
        select_endpoints(entries, cluster_ids=["missing"])


def test_load_manifest_with_stubbed_http(monkeypatch):
    import requests

    from remote.clusters import load_manifest

    manifest = {
        "version": 1,
        "clusters": [
            {
                "id": "bj-1",
                "name": "北京一区",
                "base_url": "https://cdn.example.com/c1",
                "weight": 10,
            }
        ],
    }

    class FakeResponse:
        status_code = 200
        content = json.dumps(manifest).encode("utf-8")
        text = content.decode("utf-8")

        def json(self):
            return manifest

    calls: list[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return FakeResponse()

    monkeypatch.setattr(requests, "get", fake_get)
    entries = load_manifest(
        "https://cdn.example.com/btb/clusters.json",
        token="token",
    )
    assert [entry.cluster_id for entry in entries] == ["bj-1"]
    assert calls == ["https://cdn.example.com/btb/clusters.json"]

    class HtmlResponse(FakeResponse):
        content = b"<html>cdn error</html>"
        text = "<html>cdn error</html>"

        def json(self):
            raise ValueError("not json")

    monkeypatch.setattr(requests, "get", lambda *a, **k: HtmlResponse())
    with pytest.raises(RemoteConfigurationError):
        load_manifest("https://cdn.example.com/btb/clusters.json")


def test_target_redacts_secrets():
    target = RemoteTarget(
        mode="cdn",
        manifest_url="https://cdn.example.com/btb/clusters.json",
        token="super-secret-token",
        signing_secret="super-secret-signing",
        cluster_ids=["bj-1"],
        fanout=2,
        cdn_auth_type="typeD",
        cdn_auth_key="abcdef123456",
    )
    summary = target.redacted_summary()
    assert "token" not in summary
    assert "signing_secret" not in summary
    assert "super-secret" not in repr(summary)
    assert summary["cdn_auth"] == "typeD"


def test_target_type_d_key_validation():
    with pytest.raises(RemoteConfigurationError):
        RemoteTarget(
            mode="cdn",
            manifest_url="https://cdn.example.com/btb/clusters.json",
            token="t",
            cdn_auth_type="typeD",
            cdn_auth_key="short",
        )


def test_target_resolves_server_and_cdn_endpoints(monkeypatch):
    server_target = RemoteTarget(
        mode="server",
        server_url="https://grab.example.com/",
        token="t",
    )
    endpoints = server_target.resolve_endpoints()
    assert endpoints[0].base_url == "https://grab.example.com"
    assert endpoints[0].cluster_id == "grab.example.com"

    cdn_target = RemoteTarget(
        mode="cdn",
        token="t",
        cluster_urls_text="bj-1=https://cdn.example.com/c1\nsh-1=https://cdn.example.com/c2",
        fanout=1,
    )
    endpoints = cdn_target.resolve_endpoints()
    assert len(endpoints) == 1
    assert endpoints[0].cluster_id == "bj-1"

    empty = RemoteTarget(mode="cdn", token="t")
    with pytest.raises(RemoteConfigurationError):
        empty.resolve_endpoints()

    no_token = RemoteTarget(mode="server", server_url="https://grab.example.com")
    with pytest.raises(RemoteConfigurationError):
        no_token.resolve_endpoints()
