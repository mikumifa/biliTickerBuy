"""HTTP client for one remote ticket-grabbing cluster.

Works both against a directly exposed server and against a Tencent Cloud CDN
(or EdgeOne) accelerated domain.  When ``cdn_auth_type == "typeD"`` every API
request is signed with the Tencent Cloud CDN TypeD timestamp scheme, which is
the only official CDN auth type that keeps ``sign``/``t`` query parameters on
the origin request (so the cluster can re-verify them if needed).
"""

from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import requests

from .clusters import RemoteEndpoint
from .protocol import (
    IDEMPOTENCY_HEADER,
    MAX_EVENTS_PER_READ,
    PROTOCOL_VERSION,
    PROTOCOL_HEADER,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    TOKEN_HEADER,
    NONCE_HEADER,
    RemoteConfigurationError,
    build_signature,
    encode_json_body,
    join_url,
    truncate_text,
)


class RemoteApiError(RuntimeError):
    """A remote call failed (transport, auth, HTTP status or payload)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str = "",
        retryable: bool = False,
        response_text: str = "",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.retryable = retryable
        self.response_text = response_text


@dataclass(slots=True)
class RemoteClientOptions:
    token: str = ""
    signing_secret: str = ""
    timeout: float = 20.0
    retries: int = 3
    backoff_seconds: float = 0.8
    verify_tls: bool = True
    follow_server_links: bool = True
    cdn_auth_type: str = "none"
    cdn_auth_key: str = ""
    cdn_auth_ttl: int = 300
    client_name: str = "biliTickerBuy"
    user_agent: str = "btb-remote-client/1"

    def __post_init__(self) -> None:
        self.token = str(self.token or "").strip()
        self.signing_secret = str(self.signing_secret or "").strip()
        self.cdn_auth_type = str(self.cdn_auth_type or "none").strip()
        self.cdn_auth_key = str(self.cdn_auth_key or "").strip()
        try:
            self.timeout = min(120.0, max(3.0, float(self.timeout)))
        except (TypeError, ValueError):
            self.timeout = 20.0
        try:
            self.retries = max(1, int(self.retries))
        except (TypeError, ValueError):
            self.retries = 3
        try:
            self.backoff_seconds = max(0.0, float(self.backoff_seconds))
        except (TypeError, ValueError):
            self.backoff_seconds = 0.8
        try:
            self.cdn_auth_ttl = min(86400, max(30, int(self.cdn_auth_ttl)))
        except (TypeError, ValueError):
            self.cdn_auth_ttl = 300


class RemoteClient:
    """Small synchronous client (requests based) for one endpoint."""

    def __init__(
        self,
        endpoint: RemoteEndpoint,
        options: RemoteClientOptions,
    ) -> None:
        self.endpoint = endpoint
        self.options = options
        self.session = requests.Session()

    @property
    def display_name(self) -> str:
        return self.endpoint.display_name

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # URL / header helpers
    # ------------------------------------------------------------------
    def _apply_cdn_auth(self, url: str) -> str:
        """Sign a URL with Tencent Cloud CDN TypeD timestamp auth."""

        if self.options.cdn_auth_type != "typeD":
            return url
        key = self.options.cdn_auth_key
        if not key:
            raise RemoteConfigurationError("CDN TypeD 鉴权密钥为空")
        parsed = urlsplit(url)
        path = parsed.path or "/"
        timestamp = int(time.time())
        signature = hashlib.md5(
            (key + path + str(timestamp)).encode("utf-8")
        ).hexdigest()
        auth_query = f"sign={signature}&t={timestamp}"
        query = f"{parsed.query}&{auth_query}" if parsed.query else auth_query
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, ""))

    def _build_headers(
        self,
        method: str,
        url: str,
        body: bytes,
        *,
        idempotency_key: str = "",
    ) -> dict[str, str]:
        headers: dict[str, str] = {
            "Accept": "application/json",
            "User-Agent": self.options.user_agent,
            PROTOCOL_HEADER: str(PROTOCOL_VERSION),
            "X-BTB-Client": self.options.client_name,
        }
        if body:
            headers["Content-Type"] = "application/json; charset=utf-8"
        token = self.options.token
        if token:
            headers["Authorization"] = f"Bearer {token}"
            headers[TOKEN_HEADER] = token
        if self.options.signing_secret:
            timestamp = str(int(time.time()))
            nonce = uuid.uuid4().hex
            path = urlsplit(url).path
            headers[TIMESTAMP_HEADER] = timestamp
            headers[NONCE_HEADER] = nonce
            headers[SIGNATURE_HEADER] = build_signature(
                self.options.signing_secret,
                method,
                path,
                body,
                timestamp,
                nonce,
            )
        if idempotency_key:
            headers[IDEMPOTENCY_HEADER] = idempotency_key
        return headers

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------
    def _request(
        self,
        method: str,
        url_or_path: str,
        *,
        payload: Any = None,
        params: dict[str, Any] | None = None,
        idempotency_key: str = "",
    ) -> dict[str, Any]:
        url = url_or_path
        if "://" not in url:
            url = join_url(self.endpoint.base_url, url)
        body = b"" if payload is None else encode_json_body(payload)
        attempt_limit = max(1, int(self.options.retries))
        last_error: RemoteApiError | None = None

        for attempt in range(attempt_limit):
            request_url = self._apply_cdn_auth(url)
            headers = self._build_headers(
                method,
                request_url,
                body,
                idempotency_key=idempotency_key,
            )
            try:
                response = self.session.request(
                    method,
                    request_url,
                    params=params,
                    data=body if body else None,
                    headers=headers,
                    timeout=(min(10.0, self.options.timeout), self.options.timeout),
                    verify=self.options.verify_tls,
                )
            except requests.RequestException as exc:
                last_error = RemoteApiError(
                    "{0} 请求失败（{1}）: {2}".format(
                        self.display_name,
                        exc.__class__.__name__,
                        exc,
                    ),
                    retryable=True,
                )
            else:
                status = response.status_code
                if status in (401, 403):
                    raise self._auth_error(response)
                if status == 429 or status >= 500:
                    last_error = RemoteApiError(
                        "{0} 暂时不可用: HTTP {1} {2}".format(
                            self.display_name,
                            status,
                            self._response_summary(response),
                        ),
                        status_code=status,
                        retryable=True,
                        response_text=truncate_text(response.text, 800),
                    )
                elif status >= 400:
                    raise self._api_error(response)
                else:
                    data = self._parse_json(response)
                    return data

            if attempt + 1 < attempt_limit:
                delay = self._retry_delay(attempt)
                time.sleep(delay)

        assert last_error is not None
        raise last_error

    def _retry_delay(self, attempt: int) -> float:
        base = self.options.backoff_seconds * (2**attempt)
        return min(10.0, max(0.0, base)) + 0.1 * attempt

    @staticmethod
    def _response_summary(response: requests.Response) -> str:
        content_type = response.headers.get("Content-Type", "")
        return "{0}; {1}".format(
            content_type or "unknown-content-type",
            truncate_text(response.text, 200),
        )

    def _parse_json(self, response: requests.Response) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError as exc:
            hint = ""
            content_type = response.headers.get("Content-Type", "")
            if "html" in content_type.lower():
                hint = (
                    "（返回的是 HTML，常见原因：CDN 鉴权失败/命中错误页、"
                    "路径没有回源、或反向代理配置错误）"
                )
            raise RemoteApiError(
                "{0} 返回了非 JSON 响应: HTTP {1} {2}{3}".format(
                    self.display_name,
                    response.status_code,
                    self._response_summary(response),
                    hint,
                ),
                status_code=response.status_code,
                code="non_json_response",
                response_text=truncate_text(response.text, 800),
            ) from exc
        if not isinstance(data, dict):
            raise RemoteApiError(
                "{0} 返回了非对象 JSON".format(self.display_name),
                status_code=response.status_code,
                code="non_object_response",
            )
        return data

    def _auth_error(self, response: requests.Response) -> RemoteApiError:
        code, message = self._error_details(response)
        return RemoteApiError(
            "{0} 鉴权失败: HTTP {1} {2}".format(
                self.display_name,
                response.status_code,
                message or self._response_summary(response),
            ),
            status_code=response.status_code,
            code=code or "unauthorized",
            response_text=truncate_text(response.text, 800),
        )

    def _api_error(self, response: requests.Response) -> RemoteApiError:
        code, message = self._error_details(response)
        return RemoteApiError(
            "{0} 请求被拒绝: HTTP {1} {2}".format(
                self.display_name,
                response.status_code,
                message or self._response_summary(response),
            ),
            status_code=response.status_code,
            code=code or "remote_error",
            response_text=truncate_text(response.text, 800),
        )

    @staticmethod
    def _error_details(response: requests.Response) -> tuple[str, str]:
        try:
            data = response.json()
        except ValueError:
            return "", truncate_text(response.text, 300)
        if not isinstance(data, dict):
            return "", ""
        return (
            str(data.get("code") or ""),
            str(data.get("error") or data.get("message") or ""),
        )

    # ------------------------------------------------------------------
    # API
    # ------------------------------------------------------------------
    def health(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/health")

    def clusters(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/clusters")

    def submit_job(
        self,
        payload: dict[str, Any],
        *,
        idempotency_key: str = "",
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/jobs",
            payload=payload,
            idempotency_key=idempotency_key,
        )

    def _job_url(
        self,
        job_id: str,
        suffix: str,
        links: dict[str, Any] | None,
    ) -> str:
        key = "self" if suffix == "" else suffix
        if links and self.options.follow_server_links:
            candidate = links.get(key)
            if isinstance(candidate, str) and urlsplit(candidate).scheme in {
                "http",
                "https",
            }:
                return candidate
        path = "/api/v1/jobs/{0}{1}".format(
            job_id,
            "" if suffix == "" else "/" + suffix,
        )
        return join_url(self.endpoint.base_url, path)

    def job_status(
        self,
        job_id: str,
        *,
        links: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._request("GET", self._job_url(job_id, "", links))

    def job_events(
        self,
        job_id: str,
        *,
        since: int = 0,
        limit: int = 200,
        links: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            self._job_url(job_id, "events", links),
            params={
                "since": max(0, int(since)),
                "limit": min(MAX_EVENTS_PER_READ, max(1, int(limit))),
            },
        )

    def cancel_job(
        self,
        job_id: str,
        *,
        links: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._request("POST", self._job_url(job_id, "cancel", links))

    def heartbeat(
        self,
        job_id: str,
        *,
        lease_seconds: float,
        links: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            self._job_url(job_id, "heartbeat", links),
            payload={"lease_seconds": float(lease_seconds)},
        )

    def list_jobs(self, *, limit: int = 20) -> dict[str, Any]:
        return self._request(
            "GET",
            "/api/v1/jobs",
            params={"limit": min(100, max(1, int(limit)))},
        )

    def __enter__(self) -> "RemoteClient":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()
