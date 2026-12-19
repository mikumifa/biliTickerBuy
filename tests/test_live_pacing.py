import json
from types import SimpleNamespace

import pytest

from task import live_pacing
from task.live_pacing import LivePacing


@pytest.mark.parametrize(
    ("key", "updated_ms"), [("interval_ms", 250), ("rate_limit_delay_ms", 450)]
)
def test_running_wait_adopts_updated_value(tmp_path, monkeypatch, key, updated_ms):
    path = tmp_path / "pacing.json"
    path.write_text(json.dumps({key: 2000}), encoding="utf-8")
    pacing = LivePacing(path, 500, 300)
    now = 0.0

    def sleep(delay):
        nonlocal now
        now += max(delay, 0.000001)
        path.write_text(json.dumps({key: updated_ms}), encoding="utf-8")

    clock = SimpleNamespace(monotonic=lambda: now, sleep=sleep)
    monkeypatch.setattr(live_pacing, "time", clock)
    pacing.wait(key)
    assert now == pytest.approx(updated_ms / 1000, abs=0.00001)


def test_missing_and_invalid_updates_keep_last_valid_values(tmp_path):
    path = tmp_path / "pacing.json"
    pacing = LivePacing(path, 500, 300)
    assert pacing.get("interval_ms") == 500
    path.write_text(
        '{"interval_ms":1000,"rate_limit_delay_ms":0}', encoding="utf-8-sig"
    )
    assert pacing.get("interval_ms") == 1000
    assert pacing.get("rate_limit_delay_ms") == 0
    for content in ("{", '{"interval_ms":true}', '{"interval_ms":0}', "{}"):
        path.write_text(content, encoding="utf-8")
        assert pacing.get("interval_ms") == 1000
        assert pacing.get("rate_limit_delay_ms") == 0


def test_unconfigured_wait_uses_initial_settings(monkeypatch):
    sleeps = []
    monkeypatch.delenv("BTB_PACING_FILE", raising=False)
    monkeypatch.setattr(live_pacing, "time", SimpleNamespace(sleep=sleeps.append))
    pacing = LivePacing.from_env(500, 0)
    pacing.wait("interval_ms")
    pacing.wait("rate_limit_delay_ms")
    assert sleeps == [0.5]
