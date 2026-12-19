from types import SimpleNamespace
from task.task_status import StatusPublisher, Snapshot
from interface.execution import _event_outcome


def test_status_files_are_scoped_and_tolerate_damage(tmp_path, monkeypatch):
    path = tmp_path / "s.json"
    monkeypatch.setenv("BTB_TASK_STATUS", str(path))
    monkeypatch.setenv("BTB_TASK_SLOT", "a")
    output = StatusPublisher()
    output.publish("creating", code=429, order_id="invalid", attempt=2)
    assert Snapshot.read(path, "b") is None
    assert Snapshot.read(path, "a").code == 429
    assert "invalid" not in path.read_text()
    output.publish("succeeded", order_id=123)
    output.finish("failed")
    assert Snapshot.read(path, "a").order_id == "123"
    path.write_text("{")
    assert Snapshot.read(path, "a") is None


def test_outcome_is_independent_of_display_text():
    event = SimpleNamespace(message="抢票成功", data={"phase": "failed"})
    assert _event_outcome(event) == "failed"
    event.message = None
    event.data = {"phase": "succeeded"}
    assert _event_outcome(event) == "succeeded"
