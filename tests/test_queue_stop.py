import pytest
from tab.task_queue import PendingQueue


def test_cancel_does_not_lose_new_jobs(tmp_path):
    p = tmp_path / "demo.json"
    p.write_text("{}")
    q = PendingQueue()
    generation, items = q.reserve([p])
    with pytest.raises(ValueError):
        q.reserve([p])
    q.cancel()
    new, others = q.reserve([p])
    q.finish(generation, items[0])
    assert q.launch(generation, items[0], lambda _: 1) is None
    assert q.launch(new, others[0], lambda _: 1) == 1
    with pytest.raises(ValueError):
        q.reserve([p])
    p.write_text("changed")
    with pytest.raises(ValueError):
        q.launch(new, others[0], lambda _: 1)
