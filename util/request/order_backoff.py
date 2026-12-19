from email.utils import parsedate_to_datetime
import math
import time

LIMIT_CODES = {3, 221, 429, 900001, 900002}


def retry_after(response):
    raw = (getattr(response, "headers", None) or {}).get("Retry-After", "")
    if not raw:
        return 0
    try:
        if str(raw).strip().isdigit():
            return max(0, int(raw))
        return max(0, math.ceil(parsedate_to_datetime(raw).timestamp() - time.time()))
    except (ValueError, TypeError, OverflowError, OSError):
        return 0


class OrderBackoff:
    def __init__(self):
        self.count = 0
        self.until = 0.0

    def observe(self, code, response):
        if code not in LIMIT_CODES:
            self.count = 0
            return 0
        self.count += 1
        delay = max(retry_after(response), min(60, 2 ** min(6, self.count - 1)))
        self.until = max(self.until, time.monotonic() + delay)
        return delay

    def wait(self):
        while (remaining := self.until - time.monotonic()) > 0:
            time.sleep(min(remaining, 60))
