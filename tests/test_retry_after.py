from types import SimpleNamespace
from util.request.order_backoff import OrderBackoff


def test_limit_backoff_and_reset():
    b = OrderBackoff()
    assert [b.observe(429, None) for _ in range(8)] == [1, 2, 4, 8, 16, 32, 60, 60]
    assert b.observe(0, None) == 0
    assert b.observe(3, None) == 1
    assert b.observe(221, SimpleNamespace(headers={"Retry-After": "120"})) == 120
