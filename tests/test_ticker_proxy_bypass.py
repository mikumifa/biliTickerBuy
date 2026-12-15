from __future__ import annotations

import os
import urllib.request

from app_cmd.ticker import ensure_local_bypass_proxy


PROXY_ENV_NAMES = (
    "NO_PROXY",
    "no_proxy",
    "HTTP_PROXY",
    "http_proxy",
    "HTTPS_PROXY",
    "https_proxy",
    "FTP_PROXY",
    "ftp_proxy",
    "ALL_PROXY",
    "all_proxy",
)


def _clear_proxy_env(monkeypatch):
    for name in PROXY_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def test_localhost_is_excluded_from_system_proxy(monkeypatch):
    _clear_proxy_env(monkeypatch)
    monkeypatch.setattr(
        urllib.request,
        "getproxies_registry",
        lambda: {
            "http": "http://127.0.0.1:7890",
            "https": "http://127.0.0.1:7890",
            "no": "corp.example",
        },
    )

    ensure_local_bypass_proxy()

    no_proxy = os.environ["NO_PROXY"]
    entries = no_proxy.split(",")
    assert "127.0.0.1" in entries
    assert "localhost" in entries
    assert "::1" in entries
    assert "corp.example" in entries
    assert "0.0.0.0" in entries
    assert os.environ["no_proxy"] == no_proxy
    assert os.environ["HTTP_PROXY"] == "http://127.0.0.1:7890"
    assert os.environ["HTTPS_PROXY"] == "http://127.0.0.1:7890"


def test_existing_no_proxy_and_env_proxy_are_preserved(monkeypatch):
    _clear_proxy_env(monkeypatch)
    monkeypatch.setenv("NO_PROXY", "internal.example")
    monkeypatch.setenv("HTTP_PROXY", "http://explicit-proxy:8080")
    monkeypatch.setattr(
        urllib.request,
        "getproxies_registry",
        lambda: {
            "http": "http://127.0.0.1:7890",
            "https": "http://127.0.0.1:7890",
        },
    )

    ensure_local_bypass_proxy()

    entries = os.environ["NO_PROXY"].split(",")
    assert entries[0] == "internal.example"
    assert "127.0.0.1" in entries
    assert os.environ["HTTP_PROXY"] == "http://explicit-proxy:8080"
    assert os.environ["HTTPS_PROXY"] == "http://127.0.0.1:7890"


def test_no_system_proxy_adds_localhost_only(monkeypatch):
    _clear_proxy_env(monkeypatch)
    monkeypatch.setattr(urllib.request, "getproxies_registry", lambda: {})

    ensure_local_bypass_proxy()

    assert "127.0.0.1" in os.environ["NO_PROXY"].split(",")
    assert "HTTP_PROXY" not in os.environ
    assert "HTTPS_PROXY" not in os.environ
