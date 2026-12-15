"""Optional file-backed pacing for an existing buy task."""

import json
import os
import time
from pathlib import Path

from loguru import logger


class LivePacing:
    def __init__(self, path: Path | None, interval_ms: int, rate_limit_delay_ms: int):
        self.path = path
        self.values = {
            "interval_ms": interval_ms,
            "rate_limit_delay_ms": rate_limit_delay_ms,
        }

    @classmethod
    def from_env(cls, interval_ms: int, rate_limit_delay_ms: int):
        path = os.environ.get("BTB_PACING_FILE")
        return cls(Path(path) if path else None, interval_ms, rate_limit_delay_ms)

    def get(self, key: str) -> int:
        if self.path is not None:
            try:
                value = json.loads(self.path.read_text(encoding="utf-8-sig"))[key]
            except (OSError, ValueError, KeyError, TypeError):
                return self.values[key]
            minimum = 1 if key == "interval_ms" else 0
            if type(value) is int and value >= minimum and value != self.values[key]:
                self.values[key] = value
                logger.info("实时重试设置已应用: {}={}ms", key, value)
        return self.values[key]

    def wait(self, key: str) -> None:
        if self.path is None:
            if self.values[key] > 0:
                time.sleep(self.values[key] / 1000)
            return
        began = time.monotonic()
        while True:
            remaining = self.get(key) / 1000 - (time.monotonic() - began)
            if remaining <= 0:
                return
            time.sleep(min(0.1, remaining))
