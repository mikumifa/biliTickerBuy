import requests

from util.notifer.Notifier import NotifierBase


class MeowPushNotifier(NotifierBase):
    """通过喵Push发送时效性通知。"""

    def __init__(self, key: str, **kwargs):
        super().__init__(**kwargs)
        self.key = key.strip()

    def send_message(self, title: str, message: str) -> None:
        payload = {
            "key": self.key,
            "body": (message or title or "biliTickerBuy")[:4000],
            "level": "time-sensitive",
        }
        if title:
            payload["title"] = title[:256]
        if title == "抢票成功":
            payload["url"] = (
                "https://mall.bilibili.com/neul/index.html?page=box_me&noTitleBar=1"
            )
        try:
            response = requests.post(
                "https://send.meowpush.com/",
                json=payload,
                timeout=self.timeout,
                allow_redirects=False,
            )
            if not 200 <= response.status_code < 300:
                raise RuntimeError(f"喵Push 请求失败 (HTTP {response.status_code})")
            data = response.json()
        except (requests.RequestException, ValueError):
            raise RuntimeError("喵Push 请求异常或响应无效") from None

        # results 中可能包含密钥，错误信息仅显示计数。
        if not isinstance(data, dict):
            raise RuntimeError("喵Push 响应无效")
        accepted, failed = data.get("accepted"), data.get("failed")
        if type(accepted) is not int or type(failed) is not int:
            raise RuntimeError("喵Push 响应缺少有效的投递计数")
        if accepted <= 0 or failed != 0:
            raise RuntimeError(f"喵Push 受理 {accepted}，失败 {failed}")

    def send_once_sync(self, title, message, retries=3, backoff=0.5):
        # 超时或部分成功时重发会导致重复推送。
        return super().send_once_sync(title, message, retries=1)

    def run(self):
        self.send_once_sync(self.title, self.content)
