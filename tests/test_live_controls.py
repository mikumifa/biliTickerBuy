import json
from app_cmd.config.BuyConfig import BuyConfig
from tab.live_controls import settings, write_config, pacing_path, QueueValues
import pytest


def test_edits_are_per_task(tmp_path):
    a = tmp_path / "a.log"
    b = tmp_path / "b.log"
    write_config(a, settings(900, 1250))
    assert not pacing_path(b).exists()
    assert json.loads(pacing_path(a).read_text())["interval_ms"] == 900
    with pytest.raises(ValueError):
        settings(True, 0)


def test_queued_task_keeps_its_settings(tmp_path):
    filename = tmp_path / "one"
    config = BuyConfig()
    q = QueueValues([filename], config)
    token = next(iter(q.tasks))
    q.tasks[token][1] = settings(1700, 3500)
    result = QueueValues.consume(filename, config)
    assert result.interval == 1700 and result.rate_limit_delay_ms == 3500
    assert token not in q.active
