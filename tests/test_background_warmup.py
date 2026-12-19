import threading
from task import scheduled_warmup as warm


def test_slow_candidate_does_not_block_start(monkeypatch):
    started, release, closed = [threading.Event() for _ in range(3)]

    class Candidate:
        def close(self):
            closed.set()

    class Request:
        def copy_for_warmup(self, **kwargs):
            return Candidate()

    def fetch(*args):
        started.set()
        release.wait(3)
        return {"hotProject": True}

    monkeypatch.setattr(warm, "fetch_project_payload", fetch)

    def states():
        yield {"countdown_seconds": 45}
        assert started.wait(2)
        yield {"countdown_seconds": 1}

    job = warm.ScheduledWarmup(1, "test")
    try:
        assert len(list(job.countdown(Request(), states()))) == 2
        assert not job.hot_project and not closed.is_set()
    finally:
        release.set()
    assert closed.wait(2)


def test_skip_late_warmup():
    job = warm.ScheduledWarmup(1, "test")
    assert list(job.countdown(None, [{"countdown_seconds": 9}]))
    assert job._thread is None and not job.hot_project
