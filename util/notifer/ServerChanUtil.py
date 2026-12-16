import hashlib
import math
import re
import threading
import time
from urllib.parse import urlsplit

import requests

from util.notifer.Notifier import (
    DEFAULT_HTTP_TIMEOUT,
    NotificationRejected,
    NotifierBase,
)


def _sendkey_endpoint(key: str) -> tuple[str, dict[str, str]]:
    """只从密钥中提取数字 UID。Max 使用原生鉴权，不将密钥放入路径。"""
    if key.lower().startswith("scx"):
        match = re.fullmatch(r"scx-([1-9][0-9]{0,19})-[A-Za-z0-9]{24}", key)
        if not match:
            raise NotificationRejected("Server酱 Max SendKey 格式错误")
        return f"https://{match[1]}.max.ft07.com/v1/send", {
            "Authorization": f"Bearer {key}"
        }
    if key.lower().startswith("sctp"):
        match = re.fullmatch(r"sctp([0-9]+)t[A-Za-z0-9_-]+", key)
        if not match:
            raise NotificationRejected("Server酱³ SendKey 格式错误")
        return f"https://{match[1]}.push.ft07.com/send/{key}.send", {}
    if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
        raise NotificationRejected("Server酱 SendKey 格式错误，请勿填写网址")
    return f"https://sctapi.ftqq.com/{key}.send", {}


# 预检和正式推送使用不同的管理器。仅在进程内共享冷却截止时间，不保存明文密钥。
_cooldowns: dict[bytes, float] = {}
_cooldown_lock = threading.Lock()


class _RateLimited(NotificationRejected):
    """等待 Retry-After 到期后，同一任务仍可补发。"""


def _check_cooldown(identity: bytes, retry_after: str | None = None):
    now = time.monotonic()
    with _cooldown_lock:
        if retry_after is not None:
            seconds = (
                int(retry_after) if re.fullmatch(r"[0-9]{1,10}", retry_after) else 60
            )
            for key in list(_cooldowns):
                if _cooldowns[key] <= now:
                    del _cooldowns[key]
            _cooldowns[identity] = max(
                _cooldowns.get(identity, 0), now + max(1, seconds)
            )
        remaining = _cooldowns.get(identity, 0) - now
    if remaining > 0:
        raise _RateLimited(f"Server酱已限流，请在 {math.ceil(remaining)} 秒后重试")


def _check_response(response, *, native: bool, custom: bool):
    try:
        result = response.json()
    except ValueError:
        result = None
    if not isinstance(result, dict):
        if custom:
            return  # 旧版自定义转发服务可能只返回纯文本。
        raise NotificationRejected("Server酱响应格式异常，无法确认是否受理")
    for field in ("code", "errno"):
        code = result.get(field, 0)
        if code not in (0, "0") and not (
            custom and field == "code" and code in (200, "200")
        ):
            # 服务端的错误正文可能回显完整 URL，只报告数字错误码。
            detail = str(code) if str(code).isdigit() else "未知"
            raise NotificationRejected(f"Server酱推送失败，错误码 {detail}")
    if native:
        push_id = result.get("pushid")
        if (
            response.status_code != 200
            or not isinstance(push_id, str)
            or not push_id.isdecimal()
            or result.get("message_id") != push_id
        ):
            raise NotificationRejected("Server酱 Max 未返回有效的推送 ID")
    elif not custom and "code" not in result and "errno" not in result:
        raise NotificationRejected("Server酱未返回业务状态码")


class ServerChanNotifier(NotifierBase):
    def __init__(
        self,
        token,
        title,
        content,
        interval_seconds=10,
        duration_minutes=10,
        timeout=DEFAULT_HTTP_TIMEOUT,
        *,
        retries=3,
        backoff=0.5,
    ):
        super().__init__(title, content, interval_seconds, duration_minutes, timeout)
        self.token = (token or "").strip()
        self.api_url = None
        self.retries = retries
        self.backoff = backoff
        self._send_lock = threading.Lock()
        self._accepted = False
        self._rejection = None

    def run(self):
        # 与退出前的同步补发使用相同的消息和有限重试策略。
        self.send_once_sync(self.title, self.content, self.retries, self.backoff)

    def send_message(self, title, message):
        # 仅合并同一任务的后台发送与同步补发。网络错误仍允许补发。
        if (title, message) != (self.title, self.content):
            return self._post(title, message)
        with self._send_lock:
            if self._accepted:
                return
            if self._rejection:
                raise NotificationRejected(self._rejection)
            try:
                self._post(title, message)
            except _RateLimited:
                raise
            except NotificationRejected as exc:
                self._rejection = str(exc)
                raise
            self._accepted = True

    def _post(self, title, message):
        if self.stop_event.is_set():
            raise NotificationRejected("Server酱推送已停止")
        custom = False
        if self.api_url is None:
            url, headers = _sendkey_endpoint(self.token)
        else:
            url, headers = self.api_url, {}
            try:
                host = urlsplit(url).hostname or ""
            except ValueError:
                raise NotificationRejected("Server酱³ API URL 格式错误") from None
            custom = not host.endswith((".push.ft07.com", ".max.ft07.com"))

        identity = hashlib.sha256((self.api_url or self.token).encode()).digest()
        _check_cooldown(identity)
        try:
            response = requests.post(
                url,
                headers=headers,
                json={"title": title, "desp": message},
                timeout=self.timeout,
                allow_redirects=custom,
            )
        except (requests.Timeout, requests.ConnectionError):
            raise ConnectionError("Server酱连接失败或超时") from None
        except requests.RequestException:
            raise NotificationRejected("Server酱请求失败，请检查推送配置") from None

        status = response.status_code
        if status == 429:
            _check_cooldown(identity, response.headers.get("Retry-After", "60"))
        if status >= 500:
            raise ConnectionError(f"Server酱服务异常，HTTP {status}")
        if not 200 <= status < 300:
            raise NotificationRejected(
                f"Server酱请求失败，HTTP {status}，请检查推送配置"
            )
        _check_response(response, native="Authorization" in headers, custom=custom)


# 保留旧导入路径和构造参数。
ServerChanTurboNotifier = ServerChanNotifier


class ServerChan3Notifier(ServerChanNotifier):
    def __init__(
        self,
        api_url,
        title,
        content,
        interval_seconds=10,
        duration_minutes=10,
        timeout=DEFAULT_HTTP_TIMEOUT,
        **kwargs,
    ):
        super().__init__(
            "", title, content, interval_seconds, duration_minutes, timeout, **kwargs
        )
        self.api_url = api_url.strip()
