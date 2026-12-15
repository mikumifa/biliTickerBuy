"""Headless HTTP API that actually performs the ticket grab.

Design notes
------------
* The API is asynchronous on purpose: ``POST /api/v1/jobs`` returns a job id in
  milliseconds and the client polls ``/api/v1/jobs/{id}/events``.  This keeps
  every CDN origin request short, which matters because Tencent Cloud CDN caps
  the origin read timeout (300s at most) and never retries POST requests.
* Jobs are executed by the very same ``task.buy.Buy`` engine the local client
  uses, so behaviour stays identical between local and remote grabbing.
* The server owns a per-job lease.  If the client process dies (or is force
  killed on Windows), the lease expires and the job is cancelled instead of
  grabbing tickets unattended forever.
"""

from __future__ import annotations

import hmac
import json
import os
import shutil
import signal
import ssl
import sys
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, urlsplit

from loguru import logger

from .clusters import normalize_cluster_id
from .protocol import (
    CLUSTER_HEADER,
    DEFAULT_LEASE_SECONDS,
    IDEMPOTENCY_HEADER,
    JOB_STATUS_CANCELLED,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_DUPLICATE_ORDER,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    MAX_BODY_BYTES,
    MAX_EVENTS_PER_READ,
    MAX_LEASE_SECONDS,
    NONCE_HEADER,
    PROTOCOL_HEADER,
    PROTOCOL_VERSION,
    SERVICE_NAME,
    SIGNATURE_HEADER,
    SIGNATURE_MAX_SKEW_SECONDS,
    TERMINAL_JOB_STATUSES,
    TIMESTAMP_HEADER,
    TOKEN_HEADER,
    NonceCache,
    RemoteProtocolError,
    truncate_text,
    verify_signature,
)

JOB_STATUS_CANCELLING = "cancelling"
ACTIVE_JOB_STATUSES = frozenset(
    {JOB_STATUS_QUEUED, JOB_STATUS_RUNNING, JOB_STATUS_CANCELLING}
)

_TERMINAL_EVENT_KINDS = {"success", "error", "terminal"}
_HEALTH_PATH = "/healthz"


class ApiError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        headers: dict[str, str] | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.headers = headers or {}
        self.details = details


@dataclass(slots=True)
class RemoteServerConfig:
    host: str = "0.0.0.0"
    port: int = 8787
    token: str = ""
    signing_secret: str = ""
    cluster_id: str = "cluster-1"
    cluster_name: str = ""
    region: str = ""
    public_url: str = ""
    path_prefixes: tuple[str, ...] = ()
    data_dir: str = ""
    max_concurrent_jobs: int = 2
    max_queued_jobs: int = 8
    max_body_bytes: int = MAX_BODY_BYTES
    job_timeout_seconds: float = 24 * 3600.0
    lease_grace_seconds: float = 20.0
    retention_days: int = 7
    max_events_per_job: int = 2000
    max_history_jobs: int = 500
    tls_cert: str = ""
    tls_key: str = ""
    allow_anonymous: bool = False
    trust_proxy_headers: bool = True
    log_level: str = "INFO"
    log_file: str = ""

    def validate(self) -> None:
        from .protocol import normalize_base_url

        self.cluster_id = normalize_cluster_id(self.cluster_id)
        self.cluster_name = str(self.cluster_name or self.cluster_id).strip()
        self.token = str(self.token or "").strip()
        self.signing_secret = str(self.signing_secret or "").strip()
        if not self.token and not self.allow_anonymous:
            raise ValueError(
                "必须设置访问令牌：--token 或环境变量 BTB_REMOTE_TOKEN；"
                "如确实要无鉴权（不建议），请加 --allow-anonymous"
            )
        if self.allow_anonymous:
            logger.warning(
                "远程服务已关闭访问令牌校验（--allow-anonymous），仅限内网调试！"
            )
        elif len(self.token) < 16:
            logger.warning("远程访问令牌短于 16 位，建议使用更长的随机令牌")
        self.path_prefixes = tuple(
            _normalize_prefix(prefix) for prefix in (self.path_prefixes or ()) if prefix
        )
        if self.public_url:
            self.public_url = normalize_base_url(self.public_url)
        if bool(self.tls_cert) != bool(self.tls_key):
            raise ValueError("--tls-cert 与 --tls-key 必须同时提供")
        self.max_concurrent_jobs = max(1, int(self.max_concurrent_jobs))
        self.max_queued_jobs = max(0, int(self.max_queued_jobs))
        self.max_body_bytes = max(1024, int(self.max_body_bytes))
        self.job_timeout_seconds = max(60.0, float(self.job_timeout_seconds))
        self.lease_grace_seconds = max(5.0, float(self.lease_grace_seconds))
        self.retention_days = max(1, int(self.retention_days))
        self.max_events_per_job = max(100, int(self.max_events_per_job))
        self.max_history_jobs = max(10, int(self.max_history_jobs))
        if not self.data_dir:
            self.data_dir = str(_default_data_dir())
        self.data_dir = os.path.abspath(os.path.expanduser(self.data_dir))

    @property
    def jobs_dir(self) -> Path:
        return Path(self.data_dir) / "jobs"


def _default_data_dir() -> Path:
    env_value = os.environ.get("BTB_REMOTE_DATA_DIR")
    if env_value:
        return Path(env_value).expanduser()
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parents[1]
    return base / "btb_remote"


def _normalize_prefix(prefix: str) -> str:
    text = str(prefix or "").strip()
    if not text:
        return ""
    if not text.startswith("/"):
        text = "/" + text
    if len(text) > 1:
        text = text.rstrip("/")
    return text


def strip_path_prefix(path: str, prefixes: tuple[str, ...]) -> str:
    """Remove one configured CDN path prefix (``/c/bj-1``) before routing."""

    for prefix in prefixes:
        if not prefix:
            continue
        if path == prefix:
            return "/"
        if path.startswith(prefix + "/"):
            return path[len(prefix) :]
    return path


@dataclass(slots=True)
class RemoteJob:
    job_id: str
    client_job_id: str
    label: str
    config: dict[str, Any]
    runtime: dict[str, Any]
    config_summary: dict[str, Any]
    lease_seconds: float
    job_dir: Path
    created_at: float
    status: str = JOB_STATUS_QUEUED
    started_at: float | None = None
    finished_at: float | None = None
    updated_at: float = 0.0
    last_message: str = ""
    error: str = ""
    payment_qr_url: str = ""
    order_id: Any = None
    order_detail_url: str = ""
    payment_code_url: str = ""
    events: deque = field(default_factory=deque)
    seq: int = 0
    last_heartbeat: float = 0.0
    cancel_requested_at: float | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    lock: threading.RLock = field(default_factory=threading.RLock)
    succeeded: bool = False
    duplicate_order: bool = False
    failed: bool = False
    events_path: Path | None = None
    status_path: Path | None = None
    last_persist: float = 0.0

    def __post_init__(self) -> None:
        self.job_dir = Path(self.job_dir)
        self.job_dir.mkdir(parents=True, exist_ok=True)
        self.events_path = self.job_dir / "events.ndjson"
        self.status_path = self.job_dir / "status.json"


def _default_buy_factory(buy_config: Any) -> Any:
    from task.buy import Buy

    return Buy(config=buy_config)


class JobManager:
    """Owns the job registry, execution pool, leases and retention."""

    def __init__(
        self,
        config: RemoteServerConfig,
        *,
        buy_factory: Callable[[Any], Any] | None = None,
    ) -> None:
        self.config = config
        self._buy_factory = buy_factory or _default_buy_factory
        self._jobs: dict[str, RemoteJob] = {}
        self._idempotency: dict[str, str] = {}
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(
            max_workers=config.max_concurrent_jobs,
            thread_name_prefix="btb-remote-job",
        )
        self._stop_event = threading.Event()
        self._started_at = time.time()
        self._watchdog = threading.Thread(
            target=self._watchdog_loop,
            name="btb-remote-watchdog",
            daemon=True,
        )
        self._recover_previous_runs()
        self._watchdog.start()

    # ------------------------------------------------------------------
    # Public API used by the HTTP layer
    # ------------------------------------------------------------------
    def create_job(
        self,
        payload: dict[str, Any],
        *,
        idempotency_key: str = "",
        client_ip: str = "",
    ) -> tuple[RemoteJob, bool]:
        key = str(idempotency_key or "").strip()[:200]
        if key:
            with self._lock:
                existing_id = self._idempotency.get(key)
                existing = self._jobs.get(existing_id or "")
                if existing is not None:
                    return existing, False

        config = payload.get("config") or {}
        from interface.config import validate_config

        validation = validate_config(config)
        if not validation.ok:
            raise ApiError(
                400,
                "invalid_config",
                "抢票配置校验失败",
                details=validation.errors,
            )

        runtime = _sanitize_runtime(
            payload.get("runtime") or {}, payload.get("options")
        )
        normalized_config = validation.normalized_config or config
        options = payload.get("options") or {}
        lease_seconds = float(options.get("lease_seconds", DEFAULT_LEASE_SECONDS))

        with self._lock:
            self._evict_if_needed_locked()
            active = sum(
                1 for job in self._jobs.values() if job.status in ACTIVE_JOB_STATUSES
            )
            if active >= (
                self.config.max_concurrent_jobs + self.config.max_queued_jobs
            ):
                raise ApiError(
                    503,
                    "server_busy",
                    "远程服务器繁忙，请稍后重试",
                    headers={"Retry-After": "5"},
                )

            job_id = uuid.uuid4().hex
            now = time.time()
            job = RemoteJob(
                job_id=job_id,
                client_job_id=payload.get("client_job_id") or "",
                label=payload.get("label") or "",
                config=normalized_config,
                runtime=runtime,
                config_summary=_build_config_summary(
                    normalized_config, payload.get("label") or ""
                ),
                lease_seconds=lease_seconds,
                job_dir=self.config.jobs_dir / job_id,
                created_at=now,
                updated_at=now,
                last_heartbeat=now,
            )
            self._jobs[job_id] = job
            if key:
                self._idempotency[key] = job_id
            self._persist_status(job, force=True)
            self._emit(
                job,
                kind="system",
                message="任务已提交到远程服务器，等待执行",
            )
            logger.info(
                "remote job created: id={} client_job={} label={} client_ip={}",
                job_id,
                job.client_job_id,
                job.label,
                client_ip,
            )

        self._executor.submit(self._run_job_safe, job)
        return job, True

    def get_job(self, job_id: str) -> RemoteJob:
        with self._lock:
            job = self._jobs.get(str(job_id))
        if job is None:
            raise ApiError(404, "job_not_found", "任务不存在或已被清理")
        return job

    def list_jobs(self, *, limit: int = 20) -> list[RemoteJob]:
        with self._lock:
            jobs = list(self._jobs.values())
        jobs.sort(key=lambda item: item.created_at, reverse=True)
        return jobs[: max(1, int(limit))]

    def cancel_job(self, job: RemoteJob) -> tuple[bool, str]:
        with job.lock:
            if job.status in TERMINAL_JOB_STATUSES:
                return False, "任务已结束"
            if job.cancel_requested_at is not None:
                return True, "取消请求已受理"
            job.cancel_requested_at = time.time()
            job.cancel_event.set()
            if job.status == JOB_STATUS_QUEUED:
                self._finish(job, JOB_STATUS_CANCELLED, "任务在执行前被取消")
                return True, "已取消排队中的任务"
            job.status = JOB_STATUS_CANCELLING
            self._emit(
                job, kind="status", message="收到客户端取消请求，正在停止抢票任务"
            )
            self._persist_status(job, force=True)
            return True, "取消请求已受理"

    def heartbeat(self, job: RemoteJob, lease_seconds: float | None = None) -> None:
        with job.lock:
            if job.status in TERMINAL_JOB_STATUSES:
                return
            if lease_seconds is not None:
                job.lease_seconds = max(
                    0.0,
                    min(MAX_LEASE_SECONDS, float(lease_seconds)),
                )
            job.last_heartbeat = time.time()
            job.updated_at = job.last_heartbeat

    def status_payload(self, job: RemoteJob) -> dict[str, Any]:
        cluster = self._cluster_payload()
        with job.lock:
            return {
                "job_id": job.job_id,
                "client_job_id": job.client_job_id,
                "label": job.label,
                "status": job.status,
                "cluster": cluster,
                "created_at": job.created_at,
                "started_at": job.started_at,
                "finished_at": job.finished_at,
                "updated_at": job.updated_at,
                "last_message": job.last_message,
                "error": job.error,
                "payment_qr_url": job.payment_qr_url,
                "order_id": job.order_id,
                "order_detail_url": job.order_detail_url,
                "payment_code_url": job.payment_code_url,
                "cancel_requested": job.cancel_requested_at is not None,
                "lease_seconds": job.lease_seconds,
                "last_heartbeat": job.last_heartbeat,
                "events_seq": job.seq,
                "config": dict(job.config_summary),
                "links": self._links(job),
            }

    def events_payload(
        self,
        job: RemoteJob,
        *,
        since: int = 0,
        limit: int = 200,
    ) -> dict[str, Any]:
        since_value = max(0, int(since))
        limit_value = min(MAX_EVENTS_PER_READ, max(1, int(limit)))
        with job.lock:
            events = [event for event in job.events if event["seq"] > since_value]
            events = events[:limit_value]
            next_seq = events[-1]["seq"] if events else since_value
        return {
            "job_id": job.job_id,
            "status": job.status,
            "finished": job.status in TERMINAL_JOB_STATUSES,
            "events": events,
            "next_seq": next_seq,
            "links": self._links(job),
        }

    def active_job_count(self) -> int:
        with self._lock:
            return sum(
                1 for job in self._jobs.values() if job.status in ACTIVE_JOB_STATUSES
            )

    def queued_job_count(self) -> int:
        with self._lock:
            return sum(
                1 for job in self._jobs.values() if job.status == JOB_STATUS_QUEUED
            )

    def total_job_count(self) -> int:
        with self._lock:
            return len(self._jobs)

    def cluster_payload(self) -> dict[str, Any]:
        return self._cluster_payload()

    @property
    def started_at(self) -> float:
        return self._started_at

    def shutdown(self, *, timeout: float = 10.0) -> None:
        self._stop_event.set()
        with self._lock:
            jobs = list(self._jobs.values())
        for job in jobs:
            if job.status in ACTIVE_JOB_STATUSES:
                job.cancel_event.set()
                job.cancel_requested_at = job.cancel_requested_at or time.time()
        deadline = time.time() + max(1.0, timeout)
        while time.time() < deadline:
            with self._lock:
                active = any(job.status in ACTIVE_JOB_STATUSES for job in jobs)
            if not active:
                break
            time.sleep(0.2)
        for job in jobs:
            if job.status in ACTIVE_JOB_STATUSES:
                with job.lock:
                    self._finish(job, JOB_STATUS_CANCELLED, "服务端关闭，任务已取消")
        self._executor.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------
    def _run_job_safe(self, job: RemoteJob) -> None:
        try:
            self._run_job(job)
        except BaseException as exc:  # pragma: no cover - defensive
            logger.exception("remote job crashed: {}", job.job_id)
            with job.lock:
                job.error = repr(exc)
                self._emit(
                    job,
                    kind="error",
                    message="远程任务异常退出: {0!r}".format(exc),
                )
                if job.status not in TERMINAL_JOB_STATUSES:
                    self._finish(job, JOB_STATUS_FAILED, "远程任务异常退出")

    def _run_job(self, job: RemoteJob) -> None:
        with job.lock:
            if job.cancel_event.is_set() or job.status in TERMINAL_JOB_STATUSES:
                if job.status not in TERMINAL_JOB_STATUSES:
                    self._finish(job, JOB_STATUS_CANCELLED, "任务在执行前被取消")
                return
            job.status = JOB_STATUS_RUNNING
            job.started_at = time.time()
            job.updated_at = job.started_at
            job.last_heartbeat = job.started_at
            self._emit(job, kind="status", message="远程服务器已开始执行抢票任务")
            self._persist_status(job, force=True)

        from app_cmd.config.BuyConfig import BuyConfig

        try:
            buy_config = BuyConfig.from_runtime_options(
                json.dumps(job.config, ensure_ascii=False),
                job.runtime,
                show_qrcode=False,
            )
            buy = self._buy_factory(buy_config)
            stream = buy.stream()
            try:
                for event in stream:
                    if job.cancel_event.is_set():
                        break
                    self._handle_buy_event(job, event)
            finally:
                close_stream = getattr(stream, "close", None)
                if callable(close_stream):
                    try:
                        close_stream()
                    except Exception:
                        pass
        except Exception as exc:
            logger.exception("remote job failed: {}", job.job_id)
            with job.lock:
                job.failed = True
                job.error = repr(exc)
                self._emit(
                    job,
                    kind="error",
                    message="远程执行异常: {0!r}".format(exc),
                )
                self._finish(job, JOB_STATUS_FAILED, "远程执行异常")
            return

        with job.lock:
            if job.succeeded:
                self._finish(job, JOB_STATUS_SUCCEEDED, "抢票成功")
            elif job.duplicate_order:
                self._finish(job, JOB_STATUS_DUPLICATE_ORDER, "检测到重复订单")
            elif job.cancel_event.is_set():
                self._finish(job, JOB_STATUS_CANCELLED, "任务已被取消")
            elif job.failed:
                self._finish(job, JOB_STATUS_FAILED, "抢票失败")
            else:
                self._finish(job, JOB_STATUS_COMPLETED, "抢票流程结束")

    def _handle_buy_event(self, job: RemoteJob, event: Any) -> None:
        message = getattr(event, "message", None)
        state = getattr(event, "state", None)
        kind = str(getattr(event, "kind", "") or "log")
        with job.lock:
            if state is not None:
                for attr in (
                    "payment_qr_url",
                    "order_id",
                    "order_detail_url",
                    "payment_code_url",
                ):
                    value = getattr(state, attr, None)
                    if value not in (None, ""):
                        setattr(job, attr, value)
                if bool(getattr(state, "status", "") == "succeeded"):
                    job.succeeded = True
                if bool(getattr(state, "status", "") == "failed"):
                    job.failed = True
                job.updated_at = time.time()

            text = "" if message is None else str(message)
            if text:
                if "抢票成功" in text:
                    job.succeeded = True
                if "有重复订单" in text:
                    job.duplicate_order = True
                self._update_payment_fields_from_message(job, text)
                self._emit(job, kind=kind, message=text)

            if kind in _TERMINAL_EVENT_KINDS and not text:
                self._emit(job, kind=kind, message="")
            self._persist_status(job)

    @staticmethod
    def _update_payment_fields_from_message(job: RemoteJob, message: str) -> None:
        markers = {
            "PAYMENT_QR_URL=": "payment_qr_url",
            "ORDER_ID=": "order_id",
            "ORDER_DETAIL_URL=": "order_detail_url",
            "PAYMENT_CODE_URL=": "payment_code_url",
        }
        for prefix, field_name in markers.items():
            if message.startswith(prefix):
                setattr(job, field_name, message.split("=", 1)[1])
                break

    def _finish(self, job: RemoteJob, status: str, message: str) -> None:
        if job.status in TERMINAL_JOB_STATUSES:
            return
        job.status = status
        job.finished_at = time.time()
        job.updated_at = job.finished_at
        if message:
            self._emit(job, kind="terminal", message=message)
        job.last_message = message or job.last_message
        self._persist_status(job, force=True)
        logger.info(
            "remote job finished: id={} status={} message={}",
            job.job_id,
            status,
            message,
        )

    # ------------------------------------------------------------------
    # Events / persistence
    # ------------------------------------------------------------------
    def _emit(self, job: RemoteJob, *, kind: str, message: str) -> None:
        event: dict[str, Any] = {
            "seq": job.seq + 1,
            "ts": time.time(),
            "kind": truncate_text(kind, 40),
        }
        text = truncate_text(message or "")
        if text:
            event["message"] = text
        job.seq += 1
        job.events.append(event)
        while len(job.events) > self.config.max_events_per_job:
            job.events.popleft()
        job.updated_at = event["ts"]
        if text:
            job.last_message = text
        self._append_event_log(job, event)

    def _append_event_log(self, job: RemoteJob, event: dict[str, Any]) -> None:
        if job.events_path is None:
            return
        try:
            with open(job.events_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False))
                handle.write("\n")
        except OSError:
            pass

    def _persist_status(self, job: RemoteJob, *, force: bool = False) -> None:
        now = time.time()
        if not force and now - job.last_persist < 1.0:
            return
        job.last_persist = now
        if job.status_path is None:
            return
        payload = {
            "job_id": job.job_id,
            "client_job_id": job.client_job_id,
            "label": job.label,
            "status": job.status,
            "cluster": self._cluster_payload(),
            "created_at": job.created_at,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
            "updated_at": job.updated_at,
            "last_message": job.last_message,
            "error": job.error,
            "payment_qr_url": job.payment_qr_url,
            "order_id": job.order_id,
            "order_detail_url": job.order_detail_url,
            "payment_code_url": job.payment_code_url,
            "config": job.config_summary,
            "events_seq": job.seq,
        }
        tmp_path = job.status_path.with_suffix(".json.tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            os.replace(tmp_path, job.status_path)
        except OSError:
            pass

    def _links(self, job: RemoteJob) -> dict[str, str]:
        if not self.config.public_url:
            return {}
        base = self.config.public_url.rstrip("/")
        path = "{0}/api/v1/jobs/{1}".format(base, job.job_id)
        return {
            "self": path,
            "events": path + "/events",
            "cancel": path + "/cancel",
            "heartbeat": path + "/heartbeat",
        }

    def _cluster_payload(self) -> dict[str, Any]:
        return {
            "id": self.config.cluster_id,
            "name": self.config.cluster_name,
            "region": self.config.region,
            "public_url": self.config.public_url,
            "max_concurrent_jobs": self.config.max_concurrent_jobs,
            "active_jobs": self.active_job_count(),
            "queued_jobs": self.queued_job_count(),
        }

    # ------------------------------------------------------------------
    # Watchdog / retention
    # ------------------------------------------------------------------
    def _watchdog_loop(self) -> None:
        last_cleanup = 0.0
        while not self._stop_event.wait(2.0):
            now = time.time()
            with self._lock:
                jobs = list(self._jobs.values())
            for job in jobs:
                if job.status not in ACTIVE_JOB_STATUSES:
                    continue
                with job.lock:
                    lease = job.lease_seconds
                    if lease > 0 and job.status != JOB_STATUS_CANCELLING:
                        if (
                            now - job.last_heartbeat
                            > lease + self.config.lease_grace_seconds
                        ):
                            job.cancel_requested_at = job.cancel_requested_at or now
                            job.cancel_event.set()
                            if job.status == JOB_STATUS_QUEUED:
                                self._finish(
                                    job,
                                    JOB_STATUS_CANCELLED,
                                    "客户端租约超时，任务已取消",
                                )
                            else:
                                job.status = JOB_STATUS_CANCELLING
                                self._emit(
                                    job,
                                    kind="status",
                                    message=(
                                        "客户端租约超时（{0:.0f}s 无心跳），"
                                        "任务自动取消"
                                    ).format(lease),
                                )
                                self._persist_status(job, force=True)
                    if (
                        job.started_at is not None
                        and job.status != JOB_STATUS_CANCELLING
                        and now - job.started_at > self.config.job_timeout_seconds
                    ):
                        job.cancel_requested_at = job.cancel_requested_at or now
                        job.cancel_event.set()
                        job.status = JOB_STATUS_CANCELLING
                        self._emit(
                            job,
                            kind="status",
                            message="任务超过最长运行时间，自动取消",
                        )
                        self._persist_status(job, force=True)
            if now - last_cleanup > 3600:
                last_cleanup = now
                self._cleanup_old_jobs()

    def _recover_previous_runs(self) -> None:
        jobs_dir = self.config.jobs_dir
        try:
            jobs_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        for entry in jobs_dir.iterdir():
            if not entry.is_dir():
                continue
            status_path = entry / "status.json"
            if not status_path.exists():
                continue
            try:
                data = json.loads(status_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if data.get("status") in TERMINAL_JOB_STATUSES:
                continue
            data["status"] = JOB_STATUS_FAILED
            data["error"] = "server restarted while job was running"
            data["finished_at"] = time.time()
            try:
                status_path.write_text(
                    json.dumps(data, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except OSError:
                pass

    def _cleanup_old_jobs(self) -> None:
        cutoff = time.time() - self.config.retention_days * 86400
        jobs_dir = self.config.jobs_dir
        try:
            entries = list(jobs_dir.iterdir())
        except OSError:
            return
        for entry in entries:
            if not entry.is_dir():
                continue
            status_path = entry / "status.json"
            finished_at = None
            if status_path.exists():
                try:
                    data = json.loads(status_path.read_text(encoding="utf-8"))
                    finished_at = data.get("finished_at") or data.get("updated_at")
                except (OSError, ValueError):
                    finished_at = None
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            reference = float(finished_at) if finished_at else mtime
            if reference >= cutoff:
                continue
            with self._lock:
                job = self._jobs.get(entry.name)
                active = job is not None and job.status in ACTIVE_JOB_STATUSES
            if active:
                continue
            shutil.rmtree(entry, ignore_errors=True)

    def _evict_if_needed_locked(self) -> None:
        if len(self._jobs) < self.config.max_history_jobs:
            return
        finished = sorted(
            (job for job in self._jobs.values() if job.status in TERMINAL_JOB_STATUSES),
            key=lambda item: item.finished_at or item.created_at,
        )
        overflow = len(self._jobs) - self.config.max_history_jobs + 1
        for job in finished[:overflow]:
            self._jobs.pop(job.job_id, None)
            for key, value in list(self._idempotency.items()):
                if value == job.job_id:
                    self._idempotency.pop(key, None)


def _sanitize_runtime(
    runtime: Mapping[str, Any],
    options: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Force headless-safe settings and apply the per-cluster start offset."""

    data = dict(runtime or {})
    data["show_qrcode"] = False
    data["auto_open_payment_url"] = False
    data["audio_path"] = ""

    offset = 0
    if options:
        try:
            offset = max(0, int(options.get("start_offset_ms") or 0))
        except (TypeError, ValueError):
            offset = 0
    if offset:
        try:
            base_delay = max(0, int(data.get("start_delay_ms") or 0))
        except (TypeError, ValueError):
            base_delay = 0
        data["start_delay_ms"] = base_delay + offset
    return data


def _build_config_summary(config: dict[str, Any], label: str) -> dict[str, Any]:
    return {
        "label": truncate_text(label or config.get("detail") or "", 200),
        "detail": truncate_text(config.get("detail") or "", 200),
        "project_id": config.get("project_id"),
        "screen_id": config.get("screen_id"),
        "sku_id": config.get("sku_id"),
        "count": config.get("count"),
        "username": truncate_text(config.get("username") or "", 100),
    }


# ----------------------------------------------------------------------
# HTTP API
# ----------------------------------------------------------------------
@dataclass(slots=True)
class ApiResponse:
    status: int = 200
    payload: Any = None
    body: bytes | None = None
    content_type: str = "application/json; charset=utf-8"
    headers: dict[str, str] = field(default_factory=dict)


class RemoteApi:
    """Framework-free router so it can be unit-tested without sockets."""

    def __init__(self, config: RemoteServerConfig, manager: JobManager) -> None:
        self.config = config
        self.manager = manager
        self.nonce_cache = NonceCache()

    def dispatch(
        self,
        method: str,
        raw_path: str,
        headers: Mapping[str, str],
        body: bytes,
        *,
        client_ip: str = "",
    ) -> ApiResponse:
        parsed = urlsplit(raw_path)
        request_path = parsed.path or "/"
        query = parse_qs(parsed.query)
        path = self._strip_route_prefix(request_path)

        if path == _HEALTH_PATH:
            if method in ("GET", "HEAD"):
                return ApiResponse(
                    status=200,
                    body=b"ok\n",
                    content_type="text/plain; charset=utf-8",
                )
            raise ApiError(405, "method_not_allowed", "只支持 GET/HEAD")

        # Signatures are computed over the request path exactly as the client
        # sent it (including any CDN path prefix), so verify before stripping.
        self._authenticate(method, request_path, headers, body)

        if path == "/api/v1/health" and method == "GET":
            return ApiResponse(payload=self._health_payload())

        if path == "/api/v1/clusters" and method == "GET":
            return ApiResponse(payload=self._clusters_payload())

        if path == "/api/v1/jobs":
            if method == "POST":
                return self._create_job(headers, body, client_ip=client_ip)
            if method == "GET":
                limit = _query_int(query, "limit", 20)
                jobs = self.manager.list_jobs(limit=limit)
                return ApiResponse(
                    payload={
                        "ok": True,
                        "cluster": self.manager.cluster_payload(),
                        "jobs": [self.manager.status_payload(job) for job in jobs],
                    }
                )
            raise ApiError(405, "method_not_allowed", "只支持 GET/POST")

        job_id, suffix = _parse_job_path(path)
        if job_id is not None:
            job = self.manager.get_job(job_id)
            if suffix == "" and method == "GET":
                return ApiResponse(
                    payload={"ok": True, "job": self.manager.status_payload(job)}
                )
            if suffix == "events" and method == "GET":
                since = _query_int(query, "since", 0)
                limit = _query_int(query, "limit", 200)
                payload = self.manager.events_payload(
                    job,
                    since=since,
                    limit=limit,
                )
                payload["ok"] = True
                payload["cluster"] = self.manager.cluster_payload()
                return ApiResponse(payload=payload)
            if suffix == "cancel" and method == "POST":
                cancelled, message = self.manager.cancel_job(job)
                return ApiResponse(
                    payload={
                        "ok": True,
                        "cancelled": cancelled,
                        "message": message,
                        "job": self.manager.status_payload(job),
                    }
                )
            if suffix == "heartbeat" and method == "POST":
                data = _parse_json_body(body)
                lease = data.get("lease_seconds")
                try:
                    lease_value = None if lease is None else float(lease)
                except (TypeError, ValueError) as exc:
                    raise ApiError(
                        400, "invalid_request", "lease_seconds 必须是数字"
                    ) from exc
                self.manager.heartbeat(job, lease_value)
                return ApiResponse(payload={"ok": True, "job_id": job.job_id})
            raise ApiError(405, "method_not_allowed", "不支持的请求方法")

        raise ApiError(404, "not_found", "接口不存在")

    # ------------------------------------------------------------------
    def _strip_route_prefix(self, path: str) -> str:
        stripped = strip_path_prefix(path, self.config.path_prefixes)
        if stripped != path:
            return stripped
        # Convenience: a CDN path route of the form /c/<cluster-id> works even
        # when the operator forgot to pass --path-prefix.
        auto_prefix = "/c/{0}".format(self.config.cluster_id)
        if path == auto_prefix:
            return "/"
        if path.startswith(auto_prefix + "/"):
            return path[len(auto_prefix) :]
        return path

    def _authenticate(
        self,
        method: str,
        path: str,
        headers: Mapping[str, str],
        body: bytes,
    ) -> None:
        if self.config.allow_anonymous:
            return
        token = _extract_token(headers)
        if not token or not hmac.compare_digest(token, self.config.token):
            raise ApiError(
                401,
                "unauthorized",
                "访问令牌无效或缺失",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if not self.config.signing_secret:
            return

        signature = _header(headers, SIGNATURE_HEADER)
        timestamp = _header(headers, TIMESTAMP_HEADER)
        nonce = _header(headers, NONCE_HEADER)
        if not signature or not timestamp or not nonce:
            raise ApiError(
                401,
                "signature_required",
                "服务端已开启请求签名，但缺少签名头",
            )
        try:
            timestamp_value = int(timestamp)
        except (TypeError, ValueError) as exc:
            raise ApiError(401, "invalid_signature", "时间戳格式错误") from exc
        if abs(time.time() - timestamp_value) > SIGNATURE_MAX_SKEW_SECONDS:
            raise ApiError(401, "signature_expired", "请求签名已过期")
        if not verify_signature(
            self.config.signing_secret,
            signature,
            method,
            path,
            body,
            timestamp_value,
            nonce,
        ):
            raise ApiError(401, "invalid_signature", "请求签名校验失败")
        if not self.nonce_cache.remember(nonce, SIGNATURE_MAX_SKEW_SECONDS * 2):
            raise ApiError(401, "replayed_request", "重复使用的请求随机数")

    def _create_job(
        self,
        headers: Mapping[str, str],
        body: bytes,
        *,
        client_ip: str,
    ) -> ApiResponse:
        from .protocol import validate_job_payload

        data = _parse_json_body(body)
        try:
            payload = validate_job_payload(data)
        except RemoteProtocolError as exc:
            raise ApiError(400, "invalid_payload", str(exc)) from exc

        idempotency_key = _header(headers, IDEMPOTENCY_HEADER)
        try:
            job, created = self.manager.create_job(
                payload,
                idempotency_key=idempotency_key,
                client_ip=client_ip,
            )
        except ApiError:
            raise
        except Exception as exc:
            logger.exception("failed to create remote job")
            raise ApiError(
                500,
                "job_creation_failed",
                "创建远程任务失败: {0!r}".format(exc),
            ) from exc

        return ApiResponse(
            status=201 if created else 200,
            payload={
                "ok": True,
                "created": created,
                "job": self.manager.status_payload(job),
            },
        )

    def _health_payload(self) -> dict[str, Any]:
        version = "unknown"
        try:
            from app_version import get_app_version

            version = get_app_version()
        except Exception:
            pass
        return {
            "ok": True,
            "service": SERVICE_NAME,
            "protocol_version": PROTOCOL_VERSION,
            "server_version": version,
            "cluster": self.manager.cluster_payload(),
            "server": {
                "started_at": self.manager.started_at,
                "uptime_seconds": round(
                    time.time() - self.manager.started_at,
                    1,
                ),
                "active_jobs": self.manager.active_job_count(),
                "queued_jobs": self.manager.queued_job_count(),
                "total_jobs": self.manager.total_job_count(),
                "max_concurrent_jobs": self.config.max_concurrent_jobs,
                "max_queued_jobs": self.config.max_queued_jobs,
                "path_prefixes": list(self.config.path_prefixes),
                "public_url": self.config.public_url,
            },
            "features": {
                "jobs": True,
                "events": True,
                "lease": True,
                "idempotency": True,
                "signing": bool(self.config.signing_secret),
                "token": not self.config.allow_anonymous,
            },
            "time": time.time(),
        }

    def _clusters_payload(self) -> dict[str, Any]:
        cluster = self.manager.cluster_payload()
        cluster.update(
            {
                "base_url": cluster.get("public_url") or "",
                "weight": 1,
                "enabled": True,
                "health": "healthy",
            }
        )
        return {
            "ok": True,
            "manifest_version": 1,
            "generated_at": time.time(),
            "clusters": [cluster],
        }


def _header(headers: Mapping[str, str], name: str) -> str:
    lowered = name.lower()
    for key, value in headers.items():
        if str(key).lower() == lowered:
            return str(value).strip()
    return ""


def _extract_token(headers: Mapping[str, str]) -> str:
    token = _header(headers, TOKEN_HEADER)
    if token:
        return token
    authorization = _header(headers, "Authorization")
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def _parse_job_path(path: str) -> tuple[str | None, str]:
    prefix = "/api/v1/jobs/"
    if not path.startswith(prefix):
        return None, ""
    remainder = path[len(prefix) :].strip("/")
    if not remainder:
        return None, ""
    parts = remainder.split("/")
    job_id = parts[0]
    if not job_id or not all(ch.isalnum() or ch in "-_" for ch in job_id):
        return None, ""
    suffix = parts[1] if len(parts) > 1 else ""
    if len(parts) > 2:
        return None, ""
    return job_id, suffix


def _query_int(query: Mapping[str, list[str]], key: str, default: int) -> int:
    values = query.get(key) or []
    if not values:
        return default
    try:
        return int(values[0])
    except (TypeError, ValueError):
        return default


def _parse_json_body(body: bytes) -> dict[str, Any]:
    if not body:
        raise ApiError(400, "empty_body", "请求体为空")
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ApiError(400, "invalid_json", "请求体不是合法 JSON") from exc
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_json", "请求体必须是 JSON 对象")
    return data


class RemoteRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "btb-remote"
    sys_version = ""

    api: RemoteApi
    config: RemoteServerConfig

    # Quiet the default stderr access log; we emit structured loguru lines.
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        logger.debug("http {} {}", fmt, args)

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle("HEAD")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._respond(
            ApiResponse(
                status=204,
                body=b"",
                headers={
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Headers": (
                        "Authorization,Content-Type,"
                        "X-BTB-Token,X-BTB-Signature,X-BTB-Timestamp,"
                        "X-BTB-Nonce,Idempotency-Key"
                    ),
                    "Access-Control-Allow-Methods": "GET,POST,HEAD,OPTIONS",
                },
            )
        )

    def _handle(self, method: str) -> None:
        started = time.time()
        client_ip = self._client_ip()
        raw_path = self.path or "/"
        body = b""
        try:
            if method in ("POST",):
                body = self._read_body()
            response = self.api.dispatch(
                method,
                raw_path,
                self.headers,
                body,
                client_ip=client_ip,
            )
        except ApiError as exc:
            if exc.status_code == 413:
                # The request body was not fully consumed; do not reuse the
                # connection for another request.
                self.close_connection = True
            logger.warning(
                "remote api error: {} {} -> {} {} client={}",
                method,
                urlsplit(raw_path).path,
                exc.status_code,
                exc.code,
                client_ip,
            )
            response = self._error_response(
                exc.status_code,
                exc.code,
                exc.message,
                headers=exc.headers,
                details=exc.details,
            )
        except RemoteProtocolError as exc:
            response = self._error_response(400, "invalid_payload", str(exc))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            logger.exception("unhandled remote api error")
            response = self._error_response(
                500,
                "internal_error",
                "服务端内部错误",
            )
        self._respond(response, head_only=(method == "HEAD"))
        request_path = urlsplit(raw_path).path
        if method != "GET" or response.status >= 400:
            logger.info(
                "remote api: {} {} -> {} {:.1f}ms client={} cluster={}",
                method,
                request_path,
                response.status,
                (time.time() - started) * 1000,
                client_ip,
                self.config.cluster_id,
            )
        else:
            logger.debug(
                "remote api: {} {} -> {} {:.1f}ms client={}",
                method,
                request_path,
                response.status,
                (time.time() - started) * 1000,
                client_ip,
            )

    def _read_body(self) -> bytes:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return b""
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise ApiError(
                400, "invalid_content_length", "Content-Length 非法"
            ) from exc
        if length < 0:
            raise ApiError(400, "invalid_content_length", "Content-Length 非法")
        if length > self.config.max_body_bytes:
            raise ApiError(
                413,
                "payload_too_large",
                "请求体超过服务端限制",
            )
        return self.rfile.read(length) if length else b""

    def _client_ip(self) -> str:
        if self.config.trust_proxy_headers:
            forwarded = self.headers.get("X-Forwarded-For") or ""
            if forwarded:
                return forwarded.split(",")[0].strip()[:80]
            real_ip = self.headers.get("X-Real-IP") or ""
            if real_ip:
                return real_ip.strip()[:80]
        try:
            return str(self.client_address[0])
        except Exception:
            return ""

    @staticmethod
    def _error_response(
        status: int,
        code: str,
        message: str,
        *,
        headers: dict[str, str] | None = None,
        details: Any = None,
    ) -> ApiResponse:
        payload: dict[str, Any] = {
            "ok": False,
            "code": code,
            "error": message,
        }
        if details:
            payload["details"] = details
        return ApiResponse(status=status, payload=payload, headers=headers or {})

    def _respond(self, response: ApiResponse, *, head_only: bool = False) -> None:
        if response.body is not None and response.payload is None:
            body = response.body
        else:
            body = json.dumps(
                response.payload if response.payload is not None else {"ok": True},
                ensure_ascii=False,
            ).encode("utf-8")
        try:
            self.send_response(response.status)
            self.send_header("Content-Type", response.content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(CLUSTER_HEADER, self.config.cluster_id)
            self.send_header(PROTOCOL_HEADER, str(PROTOCOL_VERSION))
            for key, value in response.headers.items():
                self.send_header(key, value)
            self.end_headers()
            if not head_only and body:
                self.wfile.write(body)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return


class RemoteServer:
    """Thin wrapper around :class:`ThreadingHTTPServer`."""

    def __init__(
        self,
        config: RemoteServerConfig,
        *,
        buy_factory: Callable[[Any], Any] | None = None,
    ) -> None:
        config.validate()
        self.config = config
        self.manager = JobManager(config, buy_factory=buy_factory)
        self.api = RemoteApi(config, self.manager)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        if self._httpd is None:
            return int(self.config.port)
        return int(self._httpd.server_address[1])

    @property
    def httpd(self) -> ThreadingHTTPServer | None:
        return self._httpd

    def start_background(self) -> "RemoteServer":
        self._build_httpd()
        assert self._httpd is not None
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="btb-remote-http",
            daemon=True,
        )
        self._thread.start()
        return self

    def serve_forever(self) -> None:
        self._build_httpd()
        assert self._httpd is not None
        logger.info(
            "remote server listening on {}:{} cluster={} prefix={} data_dir={}",
            self.config.host,
            self.port,
            self.config.cluster_id,
            list(self.config.path_prefixes),
            self.config.data_dir,
        )
        try:
            self._httpd.serve_forever()
        finally:
            self.stop()

    def stop(self) -> None:
        httpd = self._httpd
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        self.manager.shutdown()

    def _build_httpd(self) -> None:
        if self._httpd is not None:
            return
        api = self.api
        config = self.config

        class Handler(RemoteRequestHandler):
            pass

        Handler.api = api
        Handler.config = config

        httpd = _ThreadingHTTPServer(
            (config.host, int(config.port)),
            Handler,
        )
        httpd.daemon_threads = True
        if config.tls_cert and config.tls_key:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(config.tls_cert, config.tls_key)
            httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
        self._httpd = httpd


class _ThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 128


def configure_logging(level: str = "INFO", log_file: str = "") -> None:
    logger.remove()
    logger.add(
        sys.stderr,
        level=str(level or "INFO").upper(),
        colorize=False,
        format="[{time:YYYY-MM-DD HH:mm:ss.SSS}] {level} | {message}",
    )
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        logger.add(
            log_file,
            level=str(level or "INFO").upper(),
            encoding="utf-8",
            rotation="50 MB",
            retention="7 days",
            format="[{time:YYYY-MM-DD HH:mm:ss.SSS}] {level} | {message}",
        )


def run_server(config: RemoteServerConfig) -> int:
    configure_logging(config.log_level, config.log_file)
    server = RemoteServer(config)
    stop_requested = threading.Event()

    def _handle_signal(signum: int, _frame: Any) -> None:
        if stop_requested.is_set():
            return
        stop_requested.set()
        logger.warning("received signal {}, shutting down", signum)
        threading.Thread(target=server.stop, daemon=True).start()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_signal)
            except (ValueError, OSError):
                pass

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.warning("KeyboardInterrupt, shutting down")
        server.stop()
    return 0
