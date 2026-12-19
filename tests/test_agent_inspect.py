import json
import os
import agent_ops


def test_plan_is_advisory():
    plan = agent_ops.plan(10, 5, 2000)
    assert plan["simulation"] and plan["offsets_ms"][5] >= 1000
    assert "Retry-After" in agent_ops.advice("", 429)


def test_read_only_summary(tmp_path):
    assert agent_ops.inspect(tmp_path)["stale"] and not list(tmp_path.iterdir())
    d = tmp_path / "live-control"
    d.mkdir()
    slot = "abcdef1234567890"
    p = d / (slot + ".status.json")
    p.write_text(
        json.dumps(
            dict(
                version=1,
                slot=slot,
                state=dict(phase="succeeded", order_id="123456789"),
            )
        )
    )
    os.utime(p, (1, 1))
    summary = agent_ops.inspect(tmp_path)
    assert summary["stale"] and summary["tasks"][0]["has_order"]
    assert "123456789" not in json.dumps(summary).replace(slot, "")
