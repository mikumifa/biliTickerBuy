"""Wire protocol shared by the remote client and server.

Everything in this module must stay free of heavy third-party imports so that
both the Gradio client process and a headless server process can import it
cheaply.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

SERVICE_NAME = "bilitickerbuy-remote"
PROTOCOL_VERSION = 1
DEFAULT_PORT = 8787

JOB_STATUS_QUEUED = "queued"
JOB_STATUS_RUNNING = "running"
JOB_STATUS_SUCCEEDED = "succeeded"
JOB_STATUS_COMPLETED = "completed"
JOB_STATUS_DUPLICATE_ORDER = "duplicate_order"
JOB_STATUS_FAILED = "failed"
JOB_STATUS_CANCELLED = "cancelled"

TERMINAL_JOB_STATUSES = frozenset(
    {
        JOB_STATUS_SUCCEEDED,
        JOB_STATUS_COMPLETED,
        JOB_STATUS_DUPLICATE_ORDER,
        JOB_STATUS_FAILED,
        JOB_STATUS_CANCELLED,
    }
)
ACTIVE_JOB_STATUSES = frozenset({JOB_STATUS_QUEUED, JOB_STATUS_RUNNING})

TOKEN_HEADER = "X-BTB-Token"
SIGNATURE_HEADER = "X-BTB-Signature"
TIMESTAMP_HEADER = "X-BTB-Timestamp"
NONCE_HEADER = "X-BTB-Nonce"
CLUSTER_HEADER = "X-BTB-Cluster"
PROTOCOL_HEADER = "X-BTB-Protocol"
CLIENT_HEADER = "X-BTB-Client"
IDEMPOTENCY_HEADER = "Idempotency-Key"

SIGNATURE_MAX_SKEW_SECONDS = 300
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_CONFIG_BYTES = 1 * 1024 * 1024
MAX_RUNTIME_BYTES = 256 * 1024
MAX_MESSAGE_CHARS = 4000
MAX_EVENTS_PER_READ = 500
DEFAULT_LEASE_SECONDS = 60.0
MAX_LEASE_SECONDS = 3600.0
MAX_MANIFEST_BYTES = 2 * 1024 * 1024


class RemoteProtocolError(ValueError):
    """Raised when a remote payload is malformed or cannot be accepted."""


class RemoteConfigurationError(ValueError):
    """Raised when the local client-side remote configuration is unusable."""


def json_dumps(payload: Any) -> str:
    """Deterministic JSON used for request bodies and signatures."""

    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def encode_json_body(payload: Any) -> bytes:
    return json_dumps(payload).encode("utf-8")


def truncate_text(value: Any, limit: int = MAX_MESSAGE_CHARS) -> str:
    text = "" if value is None else str(value)
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 16)] + "...(truncated)"


def normalize_base_url(url: str) -> str:
    """Normalize a server/CDN base URL.

    ``https://cdn.example.com/c/bj-1/`` becomes
    ``https://cdn.example.com/c/bj-1``. Query strings and fragments are
    rejected because the client appends fixed API paths.
    """

    text = str(url or "").strip()
    if not text:
        raise RemoteConfigurationError("服务器地址不能为空")
    parsed = urlsplit(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RemoteConfigurationError(
            f"服务器地址必须是 http(s) 地址，当前为: {text!r}"
        )
    if parsed.query or parsed.fragment:
        raise RemoteConfigurationError("服务器地址不能包含查询参数或锚点")
    path = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def join_url(base_url: str, path: str) -> str:
    base = normalize_base_url(base_url)
    suffix = str(path or "")
    if not suffix.startswith("/"):
        suffix = "/" + suffix
    return base + suffix


def sha256_hex(body: bytes) -> str:
    return hashlib.sha256(body or b"").hexdigest()


def build_signature(
    secret: str,
    method: str,
    path: str,
    body: bytes,
    timestamp: int | str,
    nonce: str,
) -> str:
    """HMAC-SHA256 over timestamp, nonce, method, path and body hash."""

    if not secret:
        raise RemoteProtocolError("signing secret is empty")
    message = "\n".join(
        [
            str(int(timestamp)),
            str(nonce),
            str(method).upper(),
            str(path),
            sha256_hex(body),
        ]
    )
    return hmac.new(
        secret.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify_signature(
    secret: str,
    signature: str,
    method: str,
    path: str,
    body: bytes,
    timestamp: int | str,
    nonce: str,
) -> bool:
    if not secret or not signature:
        return False
    expected = build_signature(secret, method, path, body, timestamp, nonce)
    return hmac.compare_digest(expected, str(signature).strip().lower())


def _require_mapping(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RemoteProtocolError(f"{name} 必须是 JSON 对象")
    return value


def _json_size(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise RemoteProtocolError(f"payload 包含无法序列化的内容: {exc}") from exc


def normalize_job_options(options: Any, *, client_job_id: str = "") -> dict[str, Any]:
    data = _require_mapping(options, "options") if options else {}
    raw_lease = data.get("lease_seconds", DEFAULT_LEASE_SECONDS)
    try:
        lease_seconds = float(raw_lease)
    except (TypeError, ValueError) as exc:
        raise RemoteProtocolError("options.lease_seconds 必须是数字") from exc
    if lease_seconds < 0 or lease_seconds > MAX_LEASE_SECONDS:
        raise RemoteProtocolError(
            f"options.lease_seconds 必须在 0 到 {int(MAX_LEASE_SECONDS)} 之间"
        )
    return {
        "lease_seconds": lease_seconds,
        "client_job_id": str(data.get("client_job_id") or client_job_id or "").strip()[
            :128
        ],
        "label": truncate_text(data.get("label") or "", 200),
        "start_offset_ms": _normalize_non_negative_int(
            data.get("start_offset_ms"), "options.start_offset_ms"
        ),
        "stagger_ms": _normalize_non_negative_int(
            data.get("stagger_ms"), "options.stagger_ms"
        ),
    }


def _normalize_non_negative_int(value: Any, name: str) -> int:
    if value in (None, ""):
        return 0
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise RemoteProtocolError(f"{name} 必须是整数") from exc
    if parsed < 0:
        raise RemoteProtocolError(f"{name} 不能为负数")
    return parsed


def validate_job_payload(payload: Any) -> dict[str, Any]:
    """Structural validation for ``POST /api/v1/jobs`` bodies.

    Semantic ticket validation stays on the server (``validate_config``) so the
    server never trusts a client's claim that a config is runnable.
    """

    data = _require_mapping(payload, "payload")
    version = data.get("protocol_version", PROTOCOL_VERSION)
    try:
        version_int = int(version)
    except (TypeError, ValueError) as exc:
        raise RemoteProtocolError("protocol_version 必须是整数") from exc
    if version_int != PROTOCOL_VERSION:
        raise RemoteProtocolError(
            f"协议版本不兼容：客户端 {version_int}，服务端 {PROTOCOL_VERSION}"
        )

    config = _require_mapping(data.get("config"), "config")
    runtime = data.get("runtime") or {}
    if not isinstance(runtime, dict):
        raise RemoteProtocolError("runtime 必须是 JSON 对象")

    client_job_id = str(data.get("client_job_id") or "").strip()[:128]
    label = truncate_text(data.get("label") or "", 200)
    options = data.get("options") or {}
    if not isinstance(options, dict):
        raise RemoteProtocolError("options 必须是 JSON 对象")
    normalized_options = normalize_job_options(
        options,
        client_job_id=client_job_id,
    )

    if _json_size(config) > MAX_CONFIG_BYTES:
        raise RemoteProtocolError("config 体积超过服务端限制")
    if _json_size(runtime) > MAX_RUNTIME_BYTES:
        raise RemoteProtocolError("runtime 体积超过服务端限制")

    return {
        "config": config,
        "runtime": runtime,
        "options": normalized_options,
        "client_job_id": client_job_id,
        "label": label,
    }


@dataclass(slots=True)
class RemoteJobSpec:
    """A client-side job description (ticket config + runtime + target)."""

    config: dict[str, Any]
    runtime: dict[str, Any] = field(default_factory=dict)
    options: dict[str, Any] = field(default_factory=dict)
    target: dict[str, Any] = field(default_factory=dict)
    client_job_id: str = ""
    label: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.config, dict) or not self.config:
            raise RemoteProtocolError("config 不能为空")
        if not isinstance(self.runtime, dict):
            raise RemoteProtocolError("runtime 必须是 JSON 对象")
        if not isinstance(self.options, dict):
            raise RemoteProtocolError("options 必须是 JSON 对象")
        if not isinstance(self.target, dict):
            raise RemoteProtocolError("target 必须是 JSON 对象")
        if not self.client_job_id:
            self.client_job_id = uuid.uuid4().hex
        self.options = normalize_job_options(
            self.options,
            client_job_id=self.client_job_id,
        )

    @classmethod
    def from_mapping(cls, data: Any) -> "RemoteJobSpec":
        raw = _require_mapping(data, "job spec")
        payload = validate_job_payload(raw)
        target = raw.get("target") or {}
        if not isinstance(target, dict):
            raise RemoteProtocolError("target 必须是 JSON 对象")
        return cls(
            config=payload["config"],
            runtime=payload["runtime"],
            options=payload["options"],
            target=target,
            client_job_id=payload["client_job_id"],
            label=payload["label"],
        )

    def to_mapping(self) -> dict[str, Any]:
        return {
            "protocol_version": PROTOCOL_VERSION,
            "client_job_id": self.client_job_id,
            "label": self.label,
            "config": self.config,
            "runtime": self.runtime,
            "options": self.options,
            "target": self.target,
        }

    def server_payload(self) -> dict[str, Any]:
        return {
            "protocol_version": PROTOCOL_VERSION,
            "client_job_id": self.client_job_id,
            "label": self.label,
            "config": self.config,
            "runtime": self.runtime,
            "options": self.options,
        }


class NonceCache:
    """Small in-memory replay protector for signed requests."""

    def __init__(self, *, max_entries: int = 8192) -> None:
        self._lock = threading.Lock()
        self._seen: dict[str, float] = {}
        self._max_entries = max(64, int(max_entries))

    def remember(self, nonce: str, ttl_seconds: float) -> bool:
        """Return ``False`` when the nonce was already used within ``ttl``."""

        key = str(nonce or "").strip()
        if not key:
            return False
        now = time.time()
        expires_at = now + max(1.0, float(ttl_seconds))
        with self._lock:
            self._prune_locked(now)
            previous = self._seen.get(key)
            if previous is not None and previous > now:
                return False
            self._seen[key] = expires_at
            if len(self._seen) > self._max_entries:
                self._prune_locked(now, force=True)
            return True

    def _prune_locked(self, now: float, *, force: bool = False) -> None:
        if not self._seen:
            return
        expired = [key for key, expiry in self._seen.items() if expiry <= now]
        for key in expired:
            self._seen.pop(key, None)
        if force and len(self._seen) > self._max_entries:
            for key in sorted(self._seen, key=self._seen.get)[
                : len(self._seen) - self._max_entries
            ]:
                self._seen.pop(key, None)
