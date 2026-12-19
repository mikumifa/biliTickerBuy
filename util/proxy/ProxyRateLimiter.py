"""Share request start times among workers using the same proxy endpoint."""

import hashlib
import math
import sqlite3
import time
from email.utils import parsedate_to_datetime
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from requests.adapters import HTTPAdapter
from requests.utils import select_proxy


def spacing_ns(qps):
    if not math.isfinite(qps) or qps < 0:
        raise ValueError("QPS 必须为非负有限数。")
    if not qps:
        return 0
    raw = 1_000_000_000 / qps
    if not math.isfinite(raw) or raw >= 2**62:
        raise ValueError("QPS 值过小。")
    base = math.ceil(raw)
    # Allow for the difference between local admission and transport dispatch.
    return base + min(10_000_000, base // 20)


class ProxyRequestCancelled(RuntimeError):
    """A queued request was cancelled before using the tunnel."""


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


class ProxyRateLimiter:
    POLL_SECONDS = 0.05
    WAITER_TIMEOUT_NS = 2_000_000_000

    def __init__(self, path: Path):
        self.path = path

    @staticmethod
    def endpoint_key(proxy: str) -> str:
        endpoint = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
        default_port = {"http": 80, "https": 443}.get(endpoint.scheme, 1080)
        address = (endpoint.hostname or "").rstrip(".").lower()
        port = endpoint.port or default_port
        return hashlib.sha256(f"{address}\0{port}".encode()).hexdigest()

    def set_qps(self, value: int | float, *, pooled: bool | None = None) -> None:
        if value is None:
            raise ValueError("请填写共享隧道 QPS。")
        spacing_ns(value)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, qps REAL)"
            )
            if "pooled" not in {
                c[1] for c in db.execute("PRAGMA table_info(settings)")
            }:
                db.execute(
                    "ALTER TABLE settings ADD COLUMN pooled INTEGER NOT NULL DEFAULT 0"
                )
            old_scope = self._pooled(db)
            if pooled is None:
                pooled = old_scope
            db.execute("""CREATE TABLE IF NOT EXISTS holds (
                endpoint TEXT PRIMARY KEY, set_ns INTEGER NOT NULL, until_ns INTEGER NOT NULL
            )""")
            db.execute(
                "CREATE TABLE IF NOT EXISTS starts (endpoint TEXT PRIMARY KEY, last_ns INTEGER)"
            )
            db.execute("""CREATE TABLE IF NOT EXISTS queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                endpoint TEXT NOT NULL,
                seen_ns INTEGER NOT NULL,
                first_create INTEGER NOT NULL DEFAULT 0
            )""")
            self._ensure_queue_priority(db)
            db.execute(
                "CREATE INDEX IF NOT EXISTS queue_endpoint ON queue(endpoint, id)"
            )
            db.execute(
                "REPLACE INTO settings (id,qps,pooled) VALUES (1,?,?)",
                (value, int(pooled)),
            )
            if not value or old_scope != pooled:
                db.execute("DELETE FROM queue")
            if not value:
                db.execute("DELETE FROM starts")

    @staticmethod
    def _pooled(db):
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='settings'"
        ).fetchone():
            return False
        row = db.execute("SELECT * FROM settings WHERE id=1").fetchone()
        return bool(row and len(row) >= 3 and row[2])

    def settings(self):
        if not self.path.is_file():
            return 0.0, False
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("BEGIN")
            qps = self._read_qps(db)
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='settings'"
            ).fetchone():
                return qps, False
            return qps, self._pooled(db)

    @staticmethod
    def _held_until(db, key, now):
        if key == "*":
            return (
                db.execute(
                    "SELECT MAX(until_ns) FROM holds WHERE set_ns<=?", (now,)
                ).fetchone()[0]
                or 0
            )
        return (
            db.execute(
                "SELECT MAX(until_ns) FROM holds WHERE endpoint IN (?, '*') AND set_ns<=?",
                (key, now),
            ).fetchone()[0]
            or 0
        )

    def defer(self, proxy, seconds):
        if not proxy or not seconds or not self.path.is_file():
            return
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not self._read_qps(db):
                return
            key = "*" if self._pooled(db) else self.endpoint_key(proxy)
            db.execute("""CREATE TABLE IF NOT EXISTS holds (
                endpoint TEXT PRIMARY KEY, set_ns INTEGER NOT NULL, until_ns INTEGER NOT NULL
            )""")
            now = time.perf_counter_ns()
            until = max(self._held_until(db, key, now), now + math.ceil(seconds * 1e9))
            db.execute(
                "REPLACE INTO holds VALUES (?,?,?)", (key, now, min(until, 2**63 - 1))
            )

    def get_qps(self) -> float:
        if not self.path.exists():
            return 0.0
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            return self._read_qps(db)

    @staticmethod
    def _read_qps(db: sqlite3.Connection) -> float:
        # The file can exist briefly before the first settings transaction commits.
        table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'settings'"
        ).fetchone()
        if table is None:
            return 0.0
        row = db.execute("SELECT qps FROM settings WHERE id = 1").fetchone()
        return float(row[0]) if row else 0.0

    @staticmethod
    def _ensure_queue_priority(db: sqlite3.Connection) -> None:
        if not any(
            column[1] == "first_create"
            for column in db.execute("PRAGMA table_info(queue)")
        ):
            db.execute(
                "ALTER TABLE queue ADD COLUMN first_create INTEGER NOT NULL DEFAULT 0"
            )

    def wait(
        self,
        proxy: str | None,
        *,
        cancelled: Callable[[], bool] | None = None,
        first_create: bool = False,
    ) -> None:
        self._check_cancelled(cancelled)
        if not proxy or not self.path.exists():
            return
        address = self.endpoint_key(proxy)
        ticket = None
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            try:
                while True:
                    self._check_cancelled(cancelled)
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        self._check_cancelled(cancelled)
                        qps = self._read_qps(db)
                        if ticket is None and qps:
                            self._ensure_queue_priority(db)
                        endpoint = "*" if self._pooled(db) else address
                        has_holds = db.execute(
                            "SELECT 1 FROM sqlite_master WHERE name='holds'"
                        ).fetchone()
                        if not qps:
                            now = time.perf_counter_ns()
                            if (
                                not has_holds
                                or self._held_until(db, endpoint, now) <= now
                            ):
                                return
                            # Turning off the quota does not shorten an active Retry-After.
                            db.commit()
                            time.sleep(self.POLL_SECONDS)
                            continue
                        # Windows Python 3.11 uses a 15.625 ms tick for monotonic().
                        # The performance counter is monotonic and shared by local processes.
                        now = time.perf_counter_ns()
                        db.execute(
                            "DELETE FROM queue WHERE endpoint = ? AND (seen_ns > ? OR seen_ns <= ?)",
                            (endpoint, now, now - self.WAITER_TIMEOUT_NS),
                        )
                        touched = db.execute(
                            "UPDATE queue SET seen_ns = ? WHERE id = ?", (now, ticket)
                        )
                        if not touched.rowcount:
                            ticket = db.execute(
                                "INSERT INTO queue (endpoint, seen_ns, first_create) VALUES (?, ?, ?)",
                                (endpoint, now, first_create),
                            ).lastrowid
                        head = db.execute(
                            "SELECT id FROM queue WHERE endpoint = ? ORDER BY first_create DESC, id LIMIT 1",
                            (endpoint,),
                        ).fetchone()
                        sleep_for = self.POLL_SECONDS
                        if head[0] == ticket:
                            if endpoint == "*":
                                last = db.execute(
                                    "SELECT MAX(last_ns) FROM starts WHERE last_ns<=?",
                                    (now,),
                                ).fetchone()[0]
                            else:
                                last = db.execute(
                                    "SELECT MAX(last_ns) FROM starts WHERE endpoint IN (?, '*') AND last_ns<=?",
                                    (endpoint, now),
                                ).fetchone()[0]
                            deadline = (
                                (last + spacing_ns(qps)) if last is not None else now
                            )
                            if has_holds:
                                deadline = max(
                                    deadline, self._held_until(db, endpoint, now)
                                )
                            sleep_for = min(sleep_for, (deadline - now) / 1e9)
                        if sleep_for <= 0:
                            # Target a common dispatch offset. A slow SQLite commit on one worker
                            # must not compress the following worker's time slot.
                            now = time.perf_counter_ns()
                            dispatch_at = now + min(30_000_000, spacing_ns(qps) // 4)
                            db.execute(
                                "REPLACE INTO starts VALUES (?, ?)", (endpoint, now)
                            )
                            db.execute("DELETE FROM queue WHERE id = ?", (ticket,))
                            ticket = None
                            break
                    time.sleep(sleep_for)
            finally:
                if ticket is not None:
                    with db:
                        db.execute("DELETE FROM queue WHERE id = ?", (ticket,))
        remaining = dispatch_at - time.perf_counter_ns()
        if remaining > 0:
            time.sleep(remaining / 1e9)
        self._check_cancelled(cancelled)

    @staticmethod
    def _check_cancelled(cancelled: Callable[[], bool] | None) -> None:
        if cancelled is not None and cancelled():
            raise ProxyRequestCancelled


class PacedProxyAdapter(HTTPAdapter):
    """Count each request dispatched by requests, including a redirected page check."""

    def __init__(self, limiter: ProxyRateLimiter, cancelled: Callable[[], bool] | None):
        super().__init__()
        self.limiter = limiter
        self.cancelled = cancelled

    def send(self, request, **kwargs):
        proxy = select_proxy(request.url, kwargs.get("proxies"))
        self.limiter.wait(proxy, cancelled=self.cancelled)
        response = super().send(request, **kwargs)
        if response.status_code == 429:
            self.limiter.defer(proxy, max(1, retry_after(response)))
        return response
