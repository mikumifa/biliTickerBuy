from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import pytest
from task.order_group import OrderGroup, GroupStopped


def test_siblings_do_not_both_create(tmp_path):
    calls = []

    def run(name):
        group = OrderGroup(
            tmp_path, "test", dict(project_id=1, buyer_info=[dict(id=name)])
        )

        def send(*args):
            calls.append(1)
            return SimpleNamespace(json=lambda: {"code": 0})

        try:
            group.dispatch(send, "https://example.invalid/createV2")
        except GroupStopped:
            return False
        return True

    with ThreadPoolExecutor(2) as ex:
        assert sum(ex.map(run, ["a", "a"])) == 1
    assert len(calls) == 1 and run("b")


def test_no_stop_after_unsuccessful_attempt(tmp_path):
    group = OrderGroup(tmp_path, "test", dict(project_id=1, buyer_info=[dict(id="a")]))
    group.dispatch(
        lambda *_: SimpleNamespace(json=lambda: {"code": 100009}),
        "https://example.invalid/createV2",
    )
    assert not group.stopped()


def test_timeout_leaves_review_marker(tmp_path):
    group = OrderGroup(tmp_path, "test", dict(project_id=1, buyer_info=[dict(id="a")]))

    def timeout(*args):
        raise TimeoutError()

    with pytest.raises(GroupStopped):
        group.dispatch(timeout, "https://example.invalid/createV2")
    assert group.stopped()
