"""Fan one logical ticket-grabbing job out to several CDN clusters.

Tencent Cloud CDN cannot mirror a single request to multiple origins, so the
client has to submit one job per cluster.  This module owns that fan-out,
merges the per-cluster event streams into one local log, and (optionally)
cancels the losing clusters as soon as one of them reports success.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .client import RemoteApiError, RemoteClient, RemoteClientOptions
from .clusters import RemoteEndpoint
from .protocol import (
    JOB_STATUS_CANCELLED,
    JOB_STATUS_DUPLICATE_ORDER,
    JOB_STATUS_FAILED,
    JOB_STATUS_SUCCEEDED,
    TERMINAL_JOB_STATUSES,
    RemoteConfigurationError,
    RemoteJobSpec,
    truncate_text,
)

SUCCESS_STATUSES = frozenset({JOB_STATUS_SUCCEEDED, JOB_STATUS_DUPLICATE_ORDER})


@dataclass(slots=True)
class FanoutOptions:
    cancel_on_success: bool = True
    poll_interval: float = 0.8
    max_duration_seconds: float = 8 * 3600.0
    heartbeat_interval: float = 5.0
    lease_seconds: float = 60.0
    submit_stagger_ms: int = 0
    wait_after_success_seconds: float = 90.0


@dataclass(slots=True)
class ClusterJob:
    endpoint: RemoteEndpoint
    job_id: str = ""
    status: str = "pending"
    links: dict[str, Any] = field(default_factory=dict)
    next_seq: int = 0
    active: bool = True
    succeeded: bool = False
    duplicate_order: bool = False
    payment: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    last_message: str = ""
    last_heartbeat: float = 0.0
    last_poll_error: str = ""
    poll_error_count: int = 0

    @property
    def tag(self) -> str:
        return self.endpoint.display_name


class RemoteFanout:
    """Runs a :class:`RemoteJobSpec` against one or more cluster endpoints."""

    def __init__(
        self,
        spec: RemoteJobSpec,
        endpoints: list[RemoteEndpoint],
        *,
        client_options: RemoteClientOptions,
        options: FanoutOptions | None = None,
        log: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self.spec = spec
        self.endpoints = endpoints
        self.client_options = client_options
        self.options = options or FanoutOptions()
        self._log = log or (lambda message: None)
        self.cancel_event = cancel_event or threading.Event()
        self.jobs: list[ClusterJob] = []
        self.winner: ClusterJob | None = None
        self.errors: list[str] = []

    # ------------------------------------------------------------------
    # Logging helpers
    # ------------------------------------------------------------------
    def log(self, message: str) -> None:
        self._log(str(message))

    def log_cluster(self, job: ClusterJob, message: str) -> None:
        if message is None:
            return
        text = str(message)
        if not text:
            return
        self._log("[{0}] {1}".format(job.tag, text))

    # ------------------------------------------------------------------
    # Submission
    # ------------------------------------------------------------------
    def _submit_all(self) -> None:
        payload = self.spec.server_payload()
        total = len(self.endpoints)
        self.log(
            "开始向 {0} 个远程集群提交抢票任务（模式：{1}）".format(
                total,
                self.spec.target.get("mode", "server")
                if self.spec.target
                else "server",
            )
        )
        for index, endpoint in enumerate(self.endpoints):
            job = ClusterJob(endpoint=endpoint)
            self.jobs.append(job)
            if self.cancel_event.is_set():
                job.status = "skipped"
                job.active = False
                continue

            lease_seconds = self.options.lease_seconds
            job_payload = dict(payload)
            options = dict(payload.get("options") or {})
            options["lease_seconds"] = float(lease_seconds)
            options["start_offset_ms"] = int(
                max(0, self.options.submit_stagger_ms) * index
            )
            job_payload["options"] = options

            client = RemoteClient(endpoint, self.client_options)
            try:
                response = client.submit_job(
                    job_payload,
                    idempotency_key=self._idempotency_key(endpoint, index),
                )
            except (RemoteApiError, RemoteConfigurationError) as exc:
                message = str(exc)
                job.status = "submit_failed"
                job.active = False
                job.error = message
                self.errors.append("{0}: {1}".format(job.tag, message))
                self.log_cluster(
                    job, "提交失败: {0}".format(truncate_text(message, 600))
                )
                continue
            finally:
                client.close()

            job_data = response.get("job") or {}
            job.job_id = str(job_data.get("job_id") or "")
            job.status = str(job_data.get("status") or "queued")
            job.links = job_data.get("links") or {}
            if not job.job_id:
                job.active = False
                job.error = "服务器未返回 job_id"
                self.errors.append("{0}: 服务器未返回 job_id".format(job.tag))
                self.log_cluster(job, "提交失败: 服务器未返回 job_id")
                continue
            cluster_info = job_data.get("cluster") or response.get("cluster") or {}
            cluster_name = str(cluster_info.get("name") or "").strip()
            if cluster_name and job.endpoint.name != cluster_name:
                self.log(
                    "[{0}] 已由 CDN/服务器分配到集群: {1}".format(
                        job.tag,
                        cluster_name,
                    )
                )
            job.last_heartbeat = time.time()
            self.log_cluster(
                job,
                "任务已提交，job_id={0}，状态={1}".format(job.job_id, job.status),
            )

        submitted = [job for job in self.jobs if job.job_id]
        if not submitted:
            self.log("所有集群提交均失败，未启动任何远程任务。")
            return
        self.log(
            "已提交 {0}/{1} 个集群：{2}".format(
                len(submitted),
                total,
                ", ".join("{0}={1}".format(job.tag, job.job_id) for job in submitted),
            )
        )

    def _idempotency_key(self, endpoint: RemoteEndpoint, index: int) -> str:
        cluster = endpoint.cluster_id or "cluster-{0}".format(index + 1)
        return "{0}:{1}".format(self.spec.client_job_id, cluster)[:200]

    # ------------------------------------------------------------------
    # Polling
    # ------------------------------------------------------------------
    def _poll_job(self, job: ClusterJob) -> None:
        client = RemoteClient(job.endpoint, self.client_options)
        try:
            response = client.job_events(
                job.job_id,
                since=job.next_seq,
                links=job.links,
            )
            job.poll_error_count = 0
            if isinstance(response.get("links"), dict):
                job.links = response["links"]
            for event in response.get("events") or []:
                self._handle_event(job, event)
            next_seq = response.get("next_seq")
            if isinstance(next_seq, int) and next_seq >= job.next_seq:
                job.next_seq = next_seq
            status = str(response.get("status") or job.status)
            job.status = status
            if status in TERMINAL_JOB_STATUSES:
                await_detail = self._render_terminal(job, status)
                job.active = False
                if await_detail:
                    self._refresh_payment(job)
        except (RemoteApiError, RemoteConfigurationError) as exc:
            message = str(exc)
            status_code = getattr(exc, "status_code", None)
            if status_code in (401, 403, 404):
                job.poll_error_count += 1
            if message != job.last_poll_error:
                job.last_poll_error = message
                job.last_message = message
                self.log_cluster(
                    job,
                    "查询任务状态失败（稍后重试）: {0}".format(
                        truncate_text(message, 500)
                    ),
                )
            if (
                status_code in (401, 403, 404)
                and job.poll_error_count >= 3
                and job.active
            ):
                job.active = False
                job.status = JOB_STATUS_FAILED
                job.error = message
                self.log_cluster(
                    job,
                    "连续 {0} 次无法查询到任务，停止该集群。"
                    "请检查 CDN 路径路由、public_url 或令牌是否一致。".format(
                        job.poll_error_count
                    ),
                )
        finally:
            client.close()

    def _handle_event(self, job: ClusterJob, event: Any) -> None:
        if not isinstance(event, dict):
            return
        message = event.get("message")
        kind = str(event.get("kind") or "")
        if message:
            text = str(message)
            if text != job.last_message:
                job.last_message = text
                self.log_cluster(job, text)
        if kind == "success" or (isinstance(message, str) and "抢票成功" in message):
            job.succeeded = True
            if self.winner is None:
                self.winner = job
                self.log("★ 集群 {0} 已抢票成功，准备停止其他集群任务".format(job.tag))
        event_status = event.get("status")
        if isinstance(event_status, str) and event_status in TERMINAL_JOB_STATUSES:
            job.status = event_status

    def _render_terminal(self, job: ClusterJob, status: str) -> bool:
        """Log the terminal status. Returns True when payment data is useful."""

        if status == JOB_STATUS_SUCCEEDED:
            job.succeeded = True
            if self.winner is None:
                self.winner = job
            self.log_cluster(job, "远程集群任务完成：抢票成功")
        elif status == JOB_STATUS_DUPLICATE_ORDER:
            job.duplicate_order = True
            if self.winner is None:
                self.winner = job
            self.log_cluster(job, "远程集群任务结束：检测到重复订单")
        elif status == JOB_STATUS_FAILED:
            self.log_cluster(
                job, "远程集群任务失败：{0}".format(job.error or "未知错误")
            )
        elif status == JOB_STATUS_CANCELLED:
            self.log_cluster(job, "远程集群任务已取消")
        else:
            self.log_cluster(job, "远程集群任务结束，状态={0}".format(status))
        return status in SUCCESS_STATUSES

    def _refresh_payment(self, job: ClusterJob) -> None:
        client = RemoteClient(job.endpoint, self.client_options)
        try:
            response = client.job_status(job.job_id, links=job.links)
        except (RemoteApiError, RemoteConfigurationError) as exc:
            self.log_cluster(
                job,
                "读取订单结果失败: {0}".format(truncate_text(str(exc), 400)),
            )
            return
        finally:
            client.close()

        data = response.get("job") or {}
        if isinstance(data.get("links"), dict):
            job.links = data["links"]
        payment = {
            "order_id": data.get("order_id"),
            "order_detail_url": data.get("order_detail_url"),
            "payment_qr_url": data.get("payment_qr_url"),
            "payment_code_url": data.get("payment_code_url"),
        }
        job.payment = {key: value for key, value in payment.items() if value}
        error = data.get("error")
        if error:
            job.error = str(error)

    def _heartbeat_jobs(self) -> None:
        for job in self.jobs:
            if not job.active or not job.job_id:
                continue
            client = RemoteClient(job.endpoint, self.client_options)
            try:
                client.heartbeat(
                    job.job_id,
                    lease_seconds=self.options.lease_seconds,
                    links=job.links,
                )
                job.last_heartbeat = time.time()
            except (RemoteApiError, RemoteConfigurationError) as exc:
                self.log_cluster(
                    job,
                    "续约失败（任务可能被服务器回收）: {0}".format(
                        truncate_text(str(exc), 300)
                    ),
                )
            finally:
                client.close()

    def _cancel_job(self, job: ClusterJob, *, reason: str) -> None:
        if not job.job_id or not job.active:
            return
        client = RemoteClient(job.endpoint, self.client_options)
        try:
            client.cancel_job(job.job_id, links=job.links)
            job.active = False
            job.status = JOB_STATUS_CANCELLED
            self.log_cluster(job, "已发送取消请求（{0}）".format(reason))
        except (RemoteApiError, RemoteConfigurationError) as exc:
            self.log_cluster(
                job,
                "取消失败: {0}".format(truncate_text(str(exc), 300)),
            )
        finally:
            client.close()

    def _cancel_others(self, winner: ClusterJob) -> None:
        others = [
            job for job in self.jobs if job.active and job.job_id and job is not winner
        ]
        if not others:
            return
        self.log(
            "正在取消其他 {0} 个集群任务：{1}".format(
                len(others),
                ", ".join(job.tag for job in others),
            )
        )
        for job in others:
            self._cancel_job(job, reason="其他集群已成功")

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------
    def run(self) -> dict[str, Any]:
        started_at = time.time()
        self._submit_all()

        if not any(job.job_id for job in self.jobs):
            return self._summary(started_at, cancelled=False)

        last_heartbeat = time.time()
        success_deadline: float | None = None
        while True:
            now = time.time()
            active = [job for job in self.jobs if job.active and job.job_id]
            if not active:
                break

            if self.cancel_event.is_set():
                self.log("收到停止请求，正在取消所有远程集群任务...")
                for job in active:
                    self._cancel_job(job, reason="用户停止")
                break

            if now - started_at > self.options.max_duration_seconds:
                self.log(
                    "远程任务超过最长运行时间 {0:.0f} 秒，停止所有集群任务".format(
                        self.options.max_duration_seconds
                    )
                )
                for job in active:
                    self._cancel_job(job, reason="超时")
                break

            if success_deadline is not None and now > success_deadline:
                self.log("已成功的集群在限定时间内未返回最终状态，结束远程任务。")
                break

            for job in active:
                self._poll_job(job)

            if self.winner is not None and self.winner.succeeded:
                if self.options.cancel_on_success:
                    self._cancel_others(self.winner)
                    if success_deadline is None:
                        success_deadline = now + max(
                            5.0, self.options.wait_after_success_seconds
                        )
                    # Keep polling the winner until it is terminal; other jobs
                    # were cancelled, but a cancellation still needs one poll.
                    if not (self.winner.job_id and self.winner.active):
                        break

            if self.winner is not None and self.winner.duplicate_order:
                if self.options.cancel_on_success:
                    self._cancel_others(self.winner)
                    if not self.winner.active:
                        break

            if now - last_heartbeat >= self.options.heartbeat_interval:
                self._heartbeat_jobs()
                last_heartbeat = now

            time.sleep(max(0.2, self.options.poll_interval))

        # Cancel anything still running (timeout/winner/cancel paths).
        for job in self.jobs:
            if job.active and job.job_id:
                self._cancel_job(job, reason="任务收尾")
        if self.winner is not None:
            self._refresh_payment(self.winner)

        return self._summary(
            started_at,
            cancelled=self.cancel_event.is_set(),
        )

    def _summary(self, started_at: float, *, cancelled: bool) -> dict[str, Any]:
        winner = self.winner
        payment = winner.payment if winner is not None else {}
        ok = bool(winner is not None and winner.succeeded)
        status = "succeeded" if ok else "failed"
        if winner is not None and winner.duplicate_order and not ok:
            status = "duplicate_order"
        if cancelled and not ok:
            status = "cancelled"
        return {
            "ok": ok,
            "status": status,
            "cancelled": cancelled,
            "cluster": (
                {
                    "id": winner.endpoint.cluster_id,
                    "name": winner.endpoint.name,
                    "region": winner.endpoint.region,
                    "job_id": winner.job_id,
                }
                if winner is not None
                else None
            ),
            "payment": dict(payment),
            "jobs": [
                {
                    "cluster_id": job.endpoint.cluster_id,
                    "job_id": job.job_id,
                    "status": job.status,
                    "error": job.error,
                }
                for job in self.jobs
            ],
            "errors": list(self.errors),
            "elapsed_seconds": round(time.time() - started_at, 3),
        }
