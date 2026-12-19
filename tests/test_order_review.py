import httpx
import pytest
from task.order_review import requires_review
from util.request.BiliRequest import BiliRequest
from util.request.exceptions import BiliConnectionError


@pytest.mark.parametrize("failure", [httpx.ReadTimeout, httpx.LocalProtocolError])
def test_create_never_replayed(failure, monkeypatch):
    client = BiliRequest(cookies=[])
    attempts = []

    def fail(*args, **kwargs):
        attempts.append(1)
        raise failure("offline")

    monkeypatch.setattr(client, "_h2_send", fail)
    with pytest.raises(BiliConnectionError):
        client.post("https://example.invalid/order/createV2")
    assert len(attempts) == 1


def test_price_verification_or_uncertain_outcome():
    for item in [
        None,
        {},
        dict(errno=0),
        dict(errno=100034),
        dict(code=100044),
        dict(code=-999),
    ]:
        assert requires_review(item, creating=True)
    assert not requires_review(dict(code=0, data=dict(orderId=123)), creating=True)
    assert not requires_review(dict(code=100048), creating=True)
