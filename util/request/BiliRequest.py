import secrets
import time
from collections.abc import Callable
from typing import cast

import loguru
import requests
from requests import Response
from util.Constant import H2_LIMITS, H2_TIMEOUT
from util.h2client.abstract_h2_client import AbstractH2Client, H2ClientConstructor
from util.request.BrowerState import (
    BrowserFingerprintState,
    build_headers_from_browser_state,
    finalize_device_id,
    generate_browser_fingerprint_state,
)
from util.request.CookieManager import CookieManager
from util.request.exceptions import BiliConnectionError, BiliRateLimitError
from util.proxy.ProxyManager import ProxyManager
import urllib.parse
import random


class BiliRequest:
    def __init__(
        self,
        headers=None,
        cookies=None,
        cookies_config_path=None,
        proxy: str = "none",
        browser_state: BrowserFingerprintState | None = None,
        proxy_failure_threshold: int = 2,
        proxy_cooldown_seconds: float = 180.0,
        h2_client_type: H2ClientConstructor | None = None,
        h2_client_options: dict | None = None,
    ):
        self.browser_state = browser_state or generate_browser_fingerprint_state()
        self.deviceId = finalize_device_id(secrets.token_hex(16))
        self.session = requests.Session()
        self.proxy_manager = ProxyManager(
            proxy,
            failure_threshold=proxy_failure_threshold,
            cooldown_seconds=proxy_cooldown_seconds,
        )
        self.cookieManager = CookieManager(cookies_config_path, cookies)
        self.headers = build_headers_from_browser_state(
            self.browser_state,
            base_headers=headers,
            referer="https://show.bilibili.com/",
            content_type="application/x-www-form-urlencoded",
        )
        self.request_count = 0  # 记录请求次数
        self.proxy_manager.apply_to_session(self.session)
        self._h2_client: AbstractH2Client | None = None
        self._h2_client_type = h2_client_type
        self._h2_client_options = dict(h2_client_options or {})
        self.createTime = int(time.time() * 1000)
        self._handle_100001: Callable[[], None] | None = None

    def _rotate_proxy(self, reason: str) -> bool:
        if not self.proxy_manager.rotate():
            return False
        self.proxy_manager.apply_to_session(self.session)
        self._invalidate_h2_client()
        return True

    def _invalidate_h2_client(self):
        if self._h2_client is None:
            return
        try:
            self._h2_client.close()
        except Exception:
            pass
        self._h2_client = None

    def get_user_agent(self) -> str:
        return self.headers.get("user-agent", "")

    def snapshot_proxy_state(self) -> int:
        return self.proxy_manager.snapshot()

    def restore_proxy_state(self, state: int) -> None:
        self.proxy_manager.restore(state)
        self.proxy_manager.apply_to_session(self.session)
        self._invalidate_h2_client()

    def clear_request_count(self):
        self.request_count = 0

    def set_100001_handler(self, handler: Callable[[], None] | None) -> None:
        self._handle_100001 = handler

    def handle_100001(self, err: int) -> bool:
        if err != 100001 or self._handle_100001 is None:
            return False
        loguru.logger.warning("错误码 100001，执行维护逻辑")
        self._handle_100001()
        return True

    def get(self, url, data=None, isJson=False):
        return self._request("get", url, data=data, isJson=isJson)

    def switch_proxy(self):
        return self._rotate_proxy("手动切换代理")

    def post(self, url, data=None, isJson=False):
        return self._request("post", url, data=data, isJson=isJson)

    def current_proxy_display(self) -> str:
        return self.proxy_manager.current_proxy_display

    def current_proxy_status(self) -> str:
        return self.proxy_manager.current_proxy_status()

    def proxy_pool_status(self) -> str:
        return self.proxy_manager.proxy_pool_status()

    def replace_proxy_pool(self, proxy_string: str) -> None:
        self.proxy_manager.replace_proxy_list(proxy_string)
        if "proxy_pool" in self._h2_client_options:
            self._h2_client_options["proxy_pool"] = list(self.proxy_manager.proxy_list)
        self.proxy_manager.apply_to_session(self.session)
        self._invalidate_h2_client()

    def has_available_proxy(self) -> bool:
        return self.proxy_manager.has_available_proxy()

    def is_current_proxy_available(self) -> bool:
        return self.proxy_manager.is_current_proxy_available()

    def ensure_active_proxy(self) -> bool:
        if not self.proxy_manager.ensure_current_available():
            return False
        self.proxy_manager.apply_to_session(self.session)
        return True

    def mark_current_proxy_failure(self, reason: str) -> bool:
        return self.proxy_manager.mark_current_failure(reason)

    def mark_current_proxy_success(self) -> None:
        self.proxy_manager.mark_current_success()

    def describe_non_json_response(
        self, response: Response, body_limit: int = 300
    ) -> str:
        content_type = response.headers.get("Content-Type", "未知")
        body = response.text or ""
        body = body.replace("\r", "\\r").replace("\n", "\\n")
        if len(body) > body_limit:
            body = body[:body_limit] + "..."
        if not body:
            body = "<empty>"
        return (
            f"status={response.status_code}, "
            f"content_type={content_type}, "
            f"url={response.url}, "
            f"body_preview={body}"
        )

    def _build_h2_client(self) -> AbstractH2Client:
        import httpx

        proxies = self.session.proxies or {}
        proxy = proxies.get("https") or proxies.get("http") or None
        verify = (
            self.session.verify
            if isinstance(self.session.verify, (bool, str))
            else True
        )
        h2_client_type = self._h2_client_type
        if h2_client_type is None:
            h2_client_type = cast(H2ClientConstructor, httpx.Client)
        return h2_client_type(
            http2=True,
            verify=verify,
            proxy=proxy,
            timeout=httpx.Timeout(**H2_TIMEOUT),
            limits=httpx.Limits(**H2_LIMITS),
            headers=self._build_h2_headers(method="get", is_json=False),
            **self._h2_client_options,
        )

    def _build_h2_headers(self, *, method: str, is_json: bool) -> dict[str, str]:
        headers = {
            "accept": "*/*",
            "accept-encoding": "gzip, deflate, br, zstd",
            "connection": "keep-alive",
            **self.headers,
        }
        if method.lower() == "post":
            headers["content-type"] = (
                "application/json" if is_json else "application/x-www-form-urlencoded"
            )
        else:
            headers.pop("content-type", None)
        return headers

    def _refresh_h2_headers(
        self,
        client: AbstractH2Client,
        *,
        method: str,
        is_json: bool,
    ) -> None:
        client.headers.clear()
        client.headers.update(self._build_h2_headers(method=method, is_json=is_json))

    def copy_for_warmup(
        self, *, cancelled: Callable[[], bool] | None = None
    ) -> "BiliRequest":
        """Make a separate client on the active route for read-only warmup."""
        candidate = BiliRequest(
            cookies=self.cookieManager.get_cookies(force=True),
            proxy=self.proxy_manager.current_proxy,
            browser_state=self.browser_state,
            h2_client_type=self._h2_client_type,
            h2_client_options=self._h2_client_options,
        )
        candidate._warmup_cancelled = cancelled
        candidate.headers = self.headers.copy()
        candidate.deviceId = self.deviceId
        candidate.session.verify = self.session.verify
        return candidate

    def reuse_warmed_connection(self, candidate: "BiliRequest") -> bool:
        if (
            candidate._h2_client is None
            or self.session.proxies != candidate.session.proxies
            or self.session.verify != candidate.session.verify
            or self._h2_client_type != candidate._h2_client_type
            or self._h2_client_options != candidate._h2_client_options
        ):
            return False
        self._h2_client, candidate._h2_client = (
            candidate._h2_client,
            self._h2_client,
        )
        return True

    def close(self) -> None:
        self._invalidate_h2_client()
        self.session.close()
        self.cookieManager.db.close()

    def prewarm_h2_connection(self, url: str) -> bool:
        import httpx

        if self._h2_client is None:
            self._h2_client = self._build_h2_client()
        client = self._h2_client
        self._refresh_h2_headers(client, method="head", is_json=False)
        for cookie in self.cookieManager.get_cookies(force=True) or []:
            name = cookie.get("name")
            value = cookie.get("value")
            if name and value is not None:
                client.cookies.set(name, value, domain=".bilibili.com")
        try:
            response = client.head(url)
            return 200 <= response.status_code < 400
        except httpx.HTTPError:
            return False

    @staticmethod
    def _random_quote(path: str) -> str:
        return "".join(random.choice([c, f"%{ord(c):02x}"]) for c in path)

    def _h2_send(self, method: str, url: str, data=None, isJson=False):
        parsed_url = urllib.parse.urlparse(url)

        if "createV2" in parsed_url.path:
            new_path = BiliRequest._random_quote(parsed_url.path)
            url = urllib.parse.urlunparse(parsed_url._replace(path=new_path))

        if self._h2_client is None:
            self._h2_client = self._build_h2_client()
        client = self._h2_client
        self._refresh_h2_headers(client, method=method, is_json=isJson)
        for cookie in self.cookieManager.get_cookies(force=True) or []:
            name = cookie.get("name")
            value = cookie.get("value")
            if name and value is not None:
                client.cookies.set(name, value, domain=".bilibili.com")
        if method.lower() == "post":
            return (
                client.post(url, json=data) if isJson else client.post(url, data=data)
            )
        return client.get(url, params=data)

    def _send_with_h2_recovery(self, method: str, url, data=None, isJson=False):
        import httpx

        for attempt in range(2):
            try:
                return self._h2_send(method, url, data=data, isJson=isJson)
            except httpx.TimeoutException as exc:
                self._invalidate_h2_client()
                if attempt >= 1:
                    raise BiliConnectionError(
                        "网络请求超时：服务器响应过慢，请稍后重试",
                        cause=exc,
                    ) from exc
                loguru.logger.warning("HTTP 请求超时，已重建连接后重试: {}", exc)
            except httpx.LocalProtocolError as exc:
                self._invalidate_h2_client()
                if attempt >= 1:
                    raise BiliConnectionError(
                        "网络连接异常：HTTP/2 连接已断开，重试后仍失败，请稍后再试",
                        cause=exc,
                    ) from exc
                loguru.logger.warning("HTTP/2 连接状态异常，已重建连接后重试: {}", exc)

    def _request(self, method: str, url, data=None, isJson=False):
        response = self._send_with_h2_recovery(
            method,
            url,
            data=data,
            isJson=isJson,
        )

        if response.status_code == 412:
            self.request_count += 1
            return response
        if response.status_code == 429:
            raise BiliRateLimitError(
                "请求被限流(HTTP 429)",
                response=response,
            )

        response.raise_for_status()
        self.clear_request_count()
        self.mark_current_proxy_success()
        if response.json().get("msg", "") == "请先登录":
            raise RuntimeError("当前未登录，请重新登陆")
        return response

    def get_request_name(self):
        try:
            if not self.cookieManager.have_cookies():
                loguru.logger.warning("获取用户名失败，请重新登录")
                return "未登录"
            result = self.get("https://api.bilibili.com/x/web-interface/nav").json()
            return result["data"]["uname"]
        except Exception:
            return "未登录"
