from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import Any

import pytest


def make_ticket_config(**overrides: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "detail": "远程测试-项目-票档-张三",
        "count": 1,
        "screen_id": 101,
        "project_id": 1001,
        "sku_id": 2001,
        "pay_money": 10000,
        "buyer_info": [
            {
                "name": "张三",
                "personal_id": "110101199001011234",
                "id_type": 0,
                "phone": "13800000000",
            }
        ],
        "buyer": "张三",
        "tel": "13800000000",
        "deliver_info": {
            "name": "张三",
            "tel": "13800000000",
            "addr_id": 1,
            "addr": "北京市东城区测试路 1 号",
        },
        "cookies": [{"name": "SESSDATA", "value": "test-cookie"}],
    }
    config.update(overrides)
    return config


def make_payload(
    *,
    client_job_id: str = "client-job-1",
    lease_seconds: float = 30.0,
    runtime: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "protocol_version": 1,
        "client_job_id": client_job_id,
        "label": "pytest-remote",
        "config": config or make_ticket_config(),
        "runtime": runtime or {},
        "options": {"lease_seconds": lease_seconds},
    }


def make_event(
    kind: str,
    message: str | None,
    *,
    status: str = "running",
    **state_fields: Any,
) -> SimpleNamespace:
    state = SimpleNamespace(
        stage="创建订单",
        countdown="-",
        countdown_seconds=None,
        current_proxy="直连",
        proxy_pool="",
        cooldown_remaining=None,
        attempt_current=1,
        attempt_total=3,
        payment_qr_url=None,
        order_id=None,
        order_detail_url=None,
        payment_code_url=None,
        status=status,
        last_message=message or "",
    )
    for key, value in state_fields.items():
        setattr(state, key, value)
    return SimpleNamespace(kind=kind, message=message, state=state, data={})


class FakeBuyStream:
    def __init__(self, events: list[SimpleNamespace], *, delay: float = 0.0):
        self._events = events
        self._delay = delay
        self.closed = False

    def __iter__(self):
        for event in self._events:
            if self._delay:
                time.sleep(self._delay)
            yield event

    def close(self) -> None:
        self.closed = True


class FakeBuyJob:
    def __init__(self, events: list[SimpleNamespace], *, delay: float = 0.0):
        self._events = events
        self._delay = delay
        self.stream_obj = FakeBuyStream(events, delay=delay)

    def stream(self):
        return self.stream_obj


class SlowBuyStream:
    """Yields forever until the consumer closes the generator."""

    def __init__(self, *, delay: float = 0.1):
        self.delay = delay
        self.closed = False

    def __iter__(self):
        while True:
            time.sleep(self.delay)
            yield make_event("status", "尝试创建订单")

    def close(self) -> None:
        self.closed = True


class SlowBuyJob:
    def __init__(self, *, delay: float = 0.1):
        self.stream_obj = SlowBuyStream(delay=delay)

    def stream(self):
        return self.stream_obj


def success_factory(delay: float = 0.0):
    def factory(_buy_config):
        events = [
            make_event("status", "开始准备订单", stage="订单准备"),
            make_event(
                "success",
                "创建订单成功",
                status="running",
                order_id=12345,
            ),
            make_event(
                "payment_qr",
                "PAYMENT_QR_URL=https://pay.example.com/qr/12345",
                status="succeeded",
                payment_qr_url="https://pay.example.com/qr/12345",
                order_id=12345,
                order_detail_url="https://pay.example.com/order/12345",
            ),
            make_event(
                "stage",
                "抢票成功，弹出付款二维码",
                status="succeeded",
                payment_qr_url="https://pay.example.com/qr/12345",
                order_id=12345,
                order_detail_url="https://pay.example.com/order/12345",
            ),
        ]
        return FakeBuyJob(events, delay=delay)

    return factory


def slow_factory(delay: float = 0.1):
    def factory(_buy_config):
        return SlowBuyJob(delay=delay)

    return factory


def completed_factory(delay: float = 0.05):
    """A job that ends normally without ever creating an order."""

    def factory(_buy_config):
        events = [
            make_event("status", "开始准备订单", stage="订单准备"),
            make_event("stage", "开始创建订单", stage="创建订单"),
            make_event("status", "本轮创建订单未成功，流程结束"),
        ]
        return FakeBuyJob(events, delay=delay)

    return factory


def wait_for_job_status(
    client,
    job_id: str,
    expected: set[str],
    *,
    timeout: float = 8.0,
    links: dict[str, Any] | None = None,
) -> dict[str, Any]:
    deadline = time.time() + timeout
    last: dict[str, Any] = {}
    while time.time() < deadline:
        response = client.job_status(job_id, links=links)
        last = response.get("job") or {}
        if last.get("status") in expected:
            return last
        time.sleep(0.05)
    raise AssertionError(
        "job {0} did not reach {1}; last={2}".format(
            job_id,
            expected,
            json.dumps(last, ensure_ascii=False, default=str),
        )
    )


@pytest.fixture
def ticket_config() -> dict[str, Any]:
    return make_ticket_config()
