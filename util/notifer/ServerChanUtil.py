import json
import re
import requests

from util.notifer.Notifier import NotifierBase, DEFAULT_HTTP_TIMEOUT

_SCX_KEY_PATTERN = re.compile(r"^scx-([1-9][0-9]{0,19})-(.+)$")
_SCTP_KEY_PATTERN = re.compile(r"^sctp([0-9]+)t")


def resolve_serverchan_url(sendkey: str) -> str:
    """根据 Server酱 SendKey 前缀解析推送接口地址（严格区分大小写）。

    - ``scx-<uid>-<secret>``: Server酱 Max -> ``https://<uid>.max.ft07.com/<sendkey>.send``
    - ``sctp<uid>t...``: Server酱³ -> ``https://<uid>.push.ft07.com/send/<sendkey>.send``
    - 其他（如 ``SCT...``）: Server酱 Turbo -> ``https://sctapi.ftqq.com/<sendkey>.send``
    """
    if not isinstance(sendkey, str):
        raise ValueError("ServerChan SendKey 不能为空")

    key = sendkey.strip()
    if not key:
        raise ValueError("ServerChan SendKey 不能为空")

    if key.startswith("scx-"):
        match = _SCX_KEY_PATTERN.fullmatch(key)
        if not match:
            raise ValueError("Invalid ServerChan Max sendkey format")
        uid = match.group(1)
        return f"https://{uid}.max.ft07.com/{key}.send"

    if key.startswith("sctp"):
        match = _SCTP_KEY_PATTERN.match(key)
        if not match:
            raise ValueError("Invalid ServerChan3 sendkey format")
        uid = match.group(1)
        return f"https://{uid}.push.ft07.com/send/{key}.send"

    return f"https://sctapi.ftqq.com/{key}.send"


class ServerChanTurboNotifier(NotifierBase):
    def __init__(
        self,
        token,
        title,
        content,
        interval_seconds=10,
        duration_minutes=10,
        timeout=DEFAULT_HTTP_TIMEOUT,
    ):
        super().__init__(title, content, interval_seconds, duration_minutes, timeout)
        self.token = token

    def send_message(self, title, message):
        url = resolve_serverchan_url(self.token)
        headers = {"Content-Type": "application/json"}

        data = {"desp": message, "title": title}
        response = requests.post(
            url, headers=headers, data=json.dumps(data), timeout=self.timeout
        )
        response.raise_for_status()


class ServerChan3Notifier(NotifierBase):
    def __init__(
        self,
        api_url,
        title,
        content,
        interval_seconds=10,
        duration_minutes=10,
        timeout=DEFAULT_HTTP_TIMEOUT,
    ):
        super().__init__(title, content, interval_seconds, duration_minutes, timeout)
        self.api_url = api_url

    def send_message(self, title, message):
        headers = {"Content-Type": "application/json"}
        data = {"title": title, "desp": message}
        response = requests.post(
            self.api_url,
            headers=headers,
            data=json.dumps(data),
            timeout=self.timeout,
        )
        response.raise_for_status()
