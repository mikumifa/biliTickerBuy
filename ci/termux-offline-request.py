"""Empty account state and disabled network requests for the offline UI."""

from termux_ci_guard import disabled


class OfflineAccounts:
    def get_accounts(self):
        return []

    def have_cookies(self):
        return False

    def get_config_value(self, key, default=None):
        return default

    def get_cookies_value(self, key, default=None):
        return default


class BiliRequest:
    def __init__(self, *args, **kwargs):
        self.cookieManager = OfflineAccounts()

    def get_request_name(self):
        return "离线测试"

    get = post = switch_proxy = _request = staticmethod(disabled)
