from dataclasses import dataclass
import os
from typing import Any, ClassVar

from app_cmd.config.ConfigBasic import (
    BasicConfig,
    DEFAULT_CREATE_REQUEST_BATCH_SIZE,
    DEFAULT_CREATE_RETRY_LIMIT,
    config_field,
    nested_config_field,
    normalize_log_level,
    str_to_bool,
)
from app_cmd.config.NotifierConfig import NotifierConfig
from util.Constant import DEFAULT_RATE_LIMIT_DELAY_MS, DEFAULT_START_DELAY_MS
from util.h2client.constants import H2CLIENT_CONNECTIONS_PER_SOURCE_IP


@dataclass(slots=True)
class BuyConfig(BasicConfig):
    """Ticket buying runtime configuration."""

    _skip_cli_fields: ClassVar[set[str]] = {"tickets_info", "config_file"}

    tickets_info: str = ""
    """Ticket JSON content passed to the buyer."""

    config_file: str = config_field(
        "",
        cli="--config-file",
    )
    """Path to a ticket configuration JSON file."""

    time_start: str = config_field(
        "",
        env="BTB_TIME_START",
        runtime="time_start",
        cli="--time-start",
    )
    """Scheduled start time, for example 2026-06-18T20:00:00."""

    interval: int | None = config_field(
        1000,
        env="BTB_INTERVAL",
        runtime="interval",
        db="requestInterval",
        cli="--interval",
        cast=int,
    )
    """Default request interval in milliseconds."""

    notifier_config: NotifierConfig = nested_config_field(NotifierConfig)
    """Notification settings."""

    stop_group: str = config_field("", cli="--stop-group")
    """Stop alternate shows after one order for the same project and buyers."""

    https_proxys: str = config_field(
        "none",
        env="BTB_HTTPS_PROXYS",
        runtime="https_proxys",
        db="https_proxy",
        cli="--https-proxys",
    )
    """Proxy string or comma-separated proxy pool."""

    proxy_api_url: str = config_field(
        "",
        env="BTB_PROXY_API_URL",
        runtime="proxy_api_url",
        db="proxyApiUrl",
        cli="--proxy-api-url",
    )
    """Proxy provider API URL used to replenish the proxy pool."""

    proxy_api_protocol: str = config_field(
        "http",
        env="BTB_PROXY_API_PROTOCOL",
        runtime="proxy_api_protocol",
        db="proxyApiProtocol",
        cli="--proxy-api-protocol",
    )
    """Proxy provider protocol parameter: http or socks5."""

    proxy_api_request_count: int = config_field(
        0,
        env="BTB_PROXY_API_REQUEST_COUNT",
        runtime="proxy_api_request_count",
        db="queueConcurrencyLimit",
        cli="--proxy-api-request-count",
        cast=int,
    )
    """Number of proxies requested from the API; 0 follows the current pool size."""

    # ConfigDB 里原字段是 hideRandomMessage，语义和 show_random_message 相反
    show_random_message: bool = config_field(
        True,
        runtime="show_random_message",
        db="hideRandomMessage",
        db_default=True,
        cast=str_to_bool,
        db_transform=lambda hide: not hide,
        cli_false="--no-show-random-message",
    )
    """Show random failure messages after a round fails."""

    show_qrcode: bool = config_field(
        True,
        runtime="show_qrcode",
        db="showQrcode",
        db_default=True,
        cast=str_to_bool,
        cli_false="--no-show-qrcode",
    )
    """Show the payment QR code after a successful order."""

    use_local_token: bool = config_field(
        False,
        env="BTB_USE_LOCAL_TOKEN",
        runtime="use_local_token",
        db="useLocalToken",
        cast=str_to_bool,
        cli_true="--use-local-token",
    )
    """Use locally generated token when the project flow allows it."""

    create_retry_limit: int = config_field(
        DEFAULT_CREATE_RETRY_LIMIT,
        env="BTB_CREATE_RETRY_LIMIT",
        runtime="create_retry_limit",
        db="createRetryLimit",
        cli="--create-retry-limit",
        cast=int,
    )
    """Maximum create-order attempts per round."""

    create_request_batch_size: int = config_field(
        DEFAULT_CREATE_REQUEST_BATCH_SIZE,
        env="BTB_CREATE_REQUEST_BATCH_SIZE",
        runtime="create_request_batch_size",
        db="createRequestBatchSize",
        cli="--create-request-batch-size",
        cast=int,
    )
    """Number of create-order requests sent in one batch."""

    create_request_proxy_strategy: str = config_field(
        "standard",
        env="BTB_CREATE_REQUEST_PROXY_STRATEGY",
        runtime="create_request_proxy_strategy",
        cli="--create-request-proxy-strategy",
        cast=lambda value: str(value or "standard").lower(),
    )
    """Internal create-order request transport strategy."""

    h2_connections_per_source_ip: int = config_field(
        H2CLIENT_CONNECTIONS_PER_SOURCE_IP,
        env="BTB_H2_CONNECTIONS_PER_SOURCE_IP",
        runtime="h2_connections_per_source_ip",
        db="h2ConnectionsPerSourceIp",
        cli="--h2-connections-per-source-ip",
        cast=int,
    )
    """H2 connection count per proxy/source IP for local fanout create requests."""

    rate_limit_delay_ms: int = config_field(
        DEFAULT_RATE_LIMIT_DELAY_MS,
        env="BTB_RATE_LIMIT_DELAY_MS",
        runtime="rate_limit_delay_ms",
        db="rateLimitDelayMs",
        cli="--rate-limit-delay-ms",
        cast=int,
    )
    """Delay after receiving HTTP 429, in milliseconds."""

    wait_for_buy_button: bool = config_field(
        False,
        env="BTB_WAIT_FOR_BUY_BUTTON",
        runtime="wait_for_buy_button",
        db="waitForBuyButton",
        cast=str_to_bool,
        cli_true="--wait-for-buy-button",
    )
    """Wait for the mobile page's immediate-buy button before ordering."""

    buy_page_url: str = config_field(
        "",
        env="BTB_BUY_PAGE_URL",
        runtime="buy_page_url",
        db="buyPageUrl",
        cli="--buy-page-url",
    )
    """Ticket detail URL used by the immediate-buy page gate."""

    buy_page_timeout_seconds: int = config_field(
        60,
        env="BTB_BUY_PAGE_TIMEOUT_SECONDS",
        runtime="buy_page_timeout_seconds",
        db="buyPageTimeoutSeconds",
        cli="--buy-page-timeout-seconds",
        cast=int,
    )
    """Maximum post-start wait time for the immediate-buy button."""

    buy_page_check_before_seconds: int = config_field(
        5,
        env="BTB_BUY_PAGE_CHECK_BEFORE_SECONDS",
        runtime="buy_page_check_before_seconds",
        db="buyPageCheckBeforeSeconds",
        cli="--buy-page-check-before-seconds",
        cast=int,
    )
    """Seconds before ticket start to begin polling the mobile ticket page."""

    refresh_interval_min_count: int = config_field(
        10,
        env="BTB_REFRESH_INTERVAL_MIN_COUNT",
        runtime="refresh_interval_min_count",
        db="refreshIntervalMinCount",
        cli="--refresh-interval-min-count",
        cast=int,
    )
    """循环内主动复检项目详情的最小 create 次数。"""

    refresh_interval_max_count: int = config_field(
        30,
        env="BTB_REFRESH_INTERVAL_MAX_COUNT",
        runtime="refresh_interval_max_count",
        db="refreshIntervalMaxCount",
        cli="--refresh-interval-max-count",
        cast=int,
    )
    """循环内主动复检项目详情的最大 create 次数。"""

    proxy_max_consecutive_failures: int = config_field(
        10,
        env="BTB_PROXY_MAX_CONSECUTIVE_FAILURES",
        runtime="proxy_max_consecutive_failures",
        db="proxyMaxConsecutiveFailures",
        cli="--proxy-max-consecutive-failures",
        cast=int,
    )
    """Failures before one proxy is temporarily cooled down."""

    proxy_cooldown_seconds: int = config_field(
        60,
        env="BTB_PROXY_COOLDOWN_SECONDS",
        runtime="proxy_cooldown_seconds",
        db="proxyCooldownSeconds",
        cli="--proxy-cooldown-seconds",
        cast=int,
    )
    """Cooldown duration for a failed proxy, in seconds."""

    proxy_backoff_max_seconds: int = config_field(
        240,
        env="BTB_PROXY_BACKOFF_MAX_SECONDS",
        runtime="proxy_backoff_max_seconds",
        db="proxyBackoffMaxSeconds",
        cli="--proxy-backoff-max-seconds",
        cast=int,
    )
    """Maximum sleep time when the whole proxy pool is unavailable."""

    # 你原来的 from_config_db 里 ConfigDB 缺省时是 True，这里保留这个行为
    auto_open_payment_url: bool = config_field(
        False,
        runtime="auto_open_payment_url",
        db="autoOpenPaymentUrl",
        db_default=True,
        cast=str_to_bool,
        cli_true="--auto-open-payment-url",
    )
    """Open the payment page automatically after success."""

    log_level: str = config_field(
        "standard",
        env="BTB_LOG_LEVEL",
        runtime="log_level",
        db="logLevel",
        cli="--log-level",
        cast=normalize_log_level,
    )
    """Console logging preset: simple, standard, or debug."""

    log_retention_days: int = config_field(
        7,
        env="BTB_LOG_RETENTION_DAYS",
        runtime="log_retention_days",
        db="logRetentionDays",
        cli="--log-retention-days",
        cast=int,
    )
    """Retention period for generated log files, in days."""

    start_delay_ms: int = config_field(
        DEFAULT_START_DELAY_MS,
        env="BTB_START_DELAY_MS",
        runtime="start_delay_ms",
        cli="--start-delay-ms",
        cast=int,
    )
    """Additional delay before the first order attempt, in milliseconds."""

    use_local_time: bool = config_field(
        False,
        env="BTB_USE_LOCAL_TIME",
        runtime="use_local_time",
        cast=str_to_bool,
        cli_true="--use-local-time",
        cli_false="--no-use-local-time",
    )
    """Use the system clock and skip NTP synchronization."""

    def __post_init__(self) -> None:
        self.start_delay_ms = max(0, self.start_delay_ms)

    @classmethod
    def from_runtime_options(
        cls,
        tickets_info: str,
        runtime_options,
        *,
        show_qrcode: bool | None = None,
    ) -> "BuyConfig":
        data = (
            runtime_options.to_dict()
            if hasattr(runtime_options, "to_dict")
            else dict(runtime_options)
        )

        config = cls.from_mapping(data, source_name="runtime").with_overrides(
            tickets_info=tickets_info,
        )

        if show_qrcode is not None:
            config = config.with_overrides(show_qrcode=show_qrcode)

        return config

    @classmethod
    def from_config_db(
        cls,
        *,
        tickets_info: str = "",
        time_start: str = "",
        interval: int | None = None,
        h2_connections_per_source_ip: int | None = None,
        https_proxys: str | None = None,
        show_qrcode: bool | None = None,
        start_delay_ms: int | None = None,
        use_local_time: bool = False,
    ) -> "BuyConfig":
        from util import ConfigDB

        config = cls.from_config_getter(ConfigDB.get)

        overrides: dict[str, Any] = {
            "tickets_info": tickets_info,
            "time_start": time_start,
            "use_local_time": use_local_time,
        }

        if start_delay_ms is not None:
            overrides["start_delay_ms"] = start_delay_ms

        if interval is not None:
            overrides["interval"] = interval

        if h2_connections_per_source_ip is not None:
            overrides["h2_connections_per_source_ip"] = h2_connections_per_source_ip

        if https_proxys is not None:
            overrides["https_proxys"] = https_proxys

        if show_qrcode is not None:
            overrides["show_qrcode"] = show_qrcode

        return config.with_overrides(**overrides)

    def apply_log_env(self) -> None:
        normalized_log_level = normalize_log_level(self.log_level)

        if normalized_log_level == "simple":
            os.environ["BTB_LOG_LEVEL"] = "INFO"
            os.environ["BTB_CONSOLE_LOG_LEVEL"] = "INFO"
        elif normalized_log_level == "debug":
            os.environ["BTB_LOG_LEVEL"] = "DEBUG"
            os.environ["BTB_CONSOLE_LOG_LEVEL"] = "DEBUG"
        else:
            os.environ["BTB_LOG_LEVEL"] = "DEBUG"
            os.environ["BTB_CONSOLE_LOG_LEVEL"] = "INFO"

        os.environ["BTB_LOG_RETENTION_DAYS"] = str(max(1, int(self.log_retention_days)))
