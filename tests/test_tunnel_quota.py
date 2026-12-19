from concurrent.futures import ThreadPoolExecutor
import time
import pytest
from util.proxy.ProxyRateLimiter import ProxyRateLimiter


def test_shared_proxy_account_and_pool(tmp_path):
    db = tmp_path / "quota.sqlite3"
    q = ProxyRateLimiter(db)
    a = "http://a:example@localhost:8080"
    b = "http://b:example@LOCALHOST:8080"
    assert q.endpoint_key(a) == q.endpoint_key(b)
    q.set_qps(10, pooled=True)

    def run(proxy):
        ProxyRateLimiter(db).wait(proxy)
        return time.perf_counter()

    with ThreadPoolExecutor(4) as workers:
        times = sorted(workers.map(run, [a, b, a, "http://localhost:8081"]))
    assert times[-1] - times[0] >= 0.28
    assert q.settings() == (10, True)
    assert b"example" not in db.read_bytes()
    with pytest.raises(ValueError):
        q.set_qps(float("inf"))


def test_retry_after_and_direct(tmp_path):
    q = ProxyRateLimiter(tmp_path / "quota.sqlite3")
    q.set_qps(10)
    q.defer("http://localhost", 0.15)
    q.wait(None)
    start = time.perf_counter()
    q.wait("http://localhost:80")
    assert time.perf_counter() - start >= 0.10
