from task.batch_clock import capture_offset, worker_clock


def test_shared_clock_preserves_offset(monkeypatch):
    from util import time_service
    import copy

    monkeypatch.setattr(time_service, "__dict__", copy.deepcopy(time_service.__dict__))
    assert float(capture_offset(True)) == 0
    assert worker_clock("-0.013", False).get_timeoffset() == -0.013
