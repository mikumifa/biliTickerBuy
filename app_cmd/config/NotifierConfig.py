from dataclasses import dataclass

from app_cmd.config.ConfigBasic import BasicConfig, config_field, str_to_bool


def _clamp_bark_volume(value) -> int:
    """Bark critical volume, range 0-10. Default 10 when invalid/missing.

    Bark server defaults to 5 when the field is omitted; we default to 10
    so success notifications stay loud unless the user lowers it.
    """
    try:
        parsed = int(float(value))
    except (TypeError, ValueError):
        return 10
    return max(0, min(10, parsed))


@dataclass(slots=True, repr=False)
class NotifierConfig(BasicConfig):
    """Notification channels used after success or proxy exhaustion."""

    serverchan_key: str = config_field(
        "",
        env="BTB_SERVERCHANKEY",
        runtime="serverchanKey",
        db="serverchanKey",
        cli="--notifier-config.serverchan-key",
    )
    """ServerChan SendKey (Turbo, ServerChan3 or Max)."""

    serverchan3_api_url: str = config_field(
        "",
        env="BTB_SERVERCHAN3APIURL",
        runtime="serverchan3ApiUrl",
        db="serverchan3ApiUrl",
        cli="--notifier-config.serverchan3-api-url",
    )
    """Legacy ServerChan3 API URL. Keep after enabling takeover in Max."""

    pushplus_token: str = config_field(
        "",
        env="BTB_PUSHPLUSTOKEN",
        runtime="pushplusToken",
        db="pushplusToken",
        cli="--notifier-config.pushplus-token",
    )
    """PushPlus token."""

    bark_token: str = config_field(
        "",
        env="BTB_BARKTOKEN",
        runtime="barkToken",
        db="barkToken",
        cli="--notifier-config.bark-token",
    )
    """Bark token or self-hosted Bark push path."""

    bark_volume: int = config_field(
        10,
        env="BTB_BARK_VOLUME",
        runtime="barkVolume",
        db="barkVolume",
        cli="--notifier-config.bark-volume",
        cast=_clamp_bark_volume,
    )
    """Bark critical-alert volume, range 0-10. Bark server defaults to 5 if omitted."""

    ntfy_url: str = config_field(
        "",
        env="BTB_NTFY_URL",
        runtime="ntfy_url",
        db="ntfyUrl",
        cli="--notifier-config.ntfy-url",
    )
    """ntfy topic URL."""

    ntfy_username: str = config_field(
        "",
        env="BTB_NTFY_USERNAME",
        runtime="ntfy_username",
        db="ntfyUsername",
        cli="--notifier-config.ntfy-username",
    )
    """Username for ntfy authentication."""

    ntfy_password: str = config_field(
        "",
        env="BTB_NTFY_PASSWORD",
        runtime="ntfy_password",
        db="ntfyPassword",
        cli="--notifier-config.ntfy-password",
    )
    """Password for ntfy authentication."""

    meow_nickname: str = config_field(
        "",
        env="BTB_MEOWNICKNAME",
        runtime="meowNickname",
        db="meowNickname",
        cli="--notifier-config.meow-nickname",
    )
    """MeoW nickname."""

    telegram_bot_token: str = config_field(
        "",
        env="BTB_TELEGRAM_BOT_TOKEN",
        runtime="telegram_bot_token",
        db="telegramBotToken",
        cli="--notifier-config.telegram-bot-token",
    )
    """Telegram Bot token from @BotFather."""

    telegram_chat_id: str = config_field(
        "",
        env="BTB_TELEGRAM_CHAT_ID",
        runtime="telegram_chat_id",
        db="telegramChatId",
        cli="--notifier-config.telegram-chat-id",
    )
    """Telegram chat ID (user, group, or channel)."""

    telegram_http_proxy: str = config_field(
        "",
        env="BTB_TELEGRAM_HTTP_PROXY",
        runtime="telegram_http_proxy",
        db="telegramHttpProxy",
        cli="--notifier-config.telegram-http-proxy",
    )
    """HTTP proxy for Telegram API requests (e.g. http://127.0.0.1:8080)."""

    audio_path: str = config_field(
        "",
        env="BTB_AUDIO_PATH",
        runtime="audio_path",
        db="audioPath",
        cli="--notifier-config.audio-path",
    )
    """Local audio file played after success."""

    notify_proxy_exhausted: bool = config_field(
        False,
        env="BTB_NOTIFY_PROXY_EXHAUSTED",
        runtime="notify_proxy_exhausted",
        db="notifyProxyExhausted",
        cast=str_to_bool,
        cli_true="--notifier-config.notify-proxy-exhausted",
    )
    """Send a notification when all proxies enter cooldown."""

    notify_connect_timeout: float = config_field(
        5.0,
        env="BTB_NOTIFY_CONNECT_TIMEOUT",
        runtime="notify_connect_timeout",
        db="notifyConnectTimeout",
        cli="--notifier-config.notify-connect-timeout",
        cast=float,
    )
    """HTTP connect timeout for each push channel, in seconds."""

    notify_read_timeout: float = config_field(
        10.0,
        env="BTB_NOTIFY_READ_TIMEOUT",
        runtime="notify_read_timeout",
        db="notifyReadTimeout",
        cli="--notifier-config.notify-read-timeout",
        cast=float,
    )
    """HTTP read timeout for each push channel, in seconds."""

    notify_retries: int = config_field(
        3,
        env="BTB_NOTIFY_RETRIES",
        runtime="notify_retries",
        db="notifyRetries",
        cli="--notifier-config.notify-retries",
        cast=int,
    )
    """Maximum attempts per channel for synchronous send-on-exit."""

    notify_backoff: float = config_field(
        0.5,
        env="BTB_NOTIFY_BACKOFF",
        runtime="notify_backoff",
        db="notifyBackoff",
        cli="--notifier-config.notify-backoff",
        cast=float,
    )
    """Initial exponential backoff between retries, in seconds."""

    serverchan_extra_key: str = config_field(
        "",
        env="BTB_SERVERCHAN_EXTRA_KEY",
        runtime="serverchanExtraKey",
        db="serverchanExtraKey",
        cli="--notifier-config.serverchan-extra-key",
    )
    """Optional second ServerChan SendKey, independent of the legacy URL."""

    @classmethod
    def from_runtime_options(cls, runtime_options) -> "NotifierConfig":
        data = (
            runtime_options.to_dict()
            if hasattr(runtime_options, "to_dict")
            else dict(runtime_options)
        )
        return cls.from_mapping(data, source_name="runtime")

    @classmethod
    def from_config_db(cls) -> "NotifierConfig":
        from util import ConfigDB

        return cls.from_config_getter(ConfigDB.get)
