"""CLI definitions for ``btb server`` and ``btb remote``."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from loguru import logger


def _env_str(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw in (None, ""):
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw in (None, ""):
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "y", "on"}


@dataclass(slots=True)
class RemoteServerCliArgs:
    """远程抢票服务器：在本机启动可被客户端调用的 HTTP 接口。"""

    host: str = _env_str("BTB_REMOTE_HOST", "0.0.0.0")
    """监听地址，公网部署时建议先用防火墙限制来源或放在反向代理/CDN 后面。"""

    port: int = _env_int("BTB_REMOTE_PORT", 8787)
    """监听端口。"""

    token: str = _env_str("BTB_REMOTE_TOKEN", "")
    """客户端访问令牌；留空时读取 BTB_REMOTE_TOKEN。"""

    token_file: str = ""
    """从文件读取访问令牌（适合容器 secrets）。"""

    signing_secret: str = _env_str("BTB_REMOTE_SIGNING_SECRET", "")
    """可选的 HMAC 签名密钥；设置后客户端必须提供 X-BTB-Signature。"""

    cluster_id: str = _env_str("BTB_REMOTE_CLUSTER_ID", "cluster-1")
    """集群 id，会写进响应头 X-BTB-Cluster 与集群清单。"""

    cluster_name: str = _env_str("BTB_REMOTE_CLUSTER_NAME", "")
    """集群显示名，例如“北京一区”。"""

    region: str = _env_str("BTB_REMOTE_REGION", "")
    """集群地域/运营商备注。"""

    public_url: str = _env_str("BTB_REMOTE_PUBLIC_URL", "")
    """该集群对客户端可见的地址，例如 https://c1.example.com/c1（用于返回绝对轮询链接）。"""

    path_prefix: str = _env_str("BTB_REMOTE_PATH_PREFIX", "")
    """CDN 路径前缀，多个用逗号分隔，例如 /c1; 也兼容 /c/<cluster-id> 自动识别。"""

    data_dir: str = _env_str("BTB_REMOTE_DATA_DIR", "")
    """任务状态与事件日志目录，默认应用目录下的 btb_remote。"""

    max_concurrent_jobs: int = _env_int("BTB_REMOTE_MAX_CONCURRENT_JOBS", 2)
    """同时执行的抢票任务数。"""

    max_queued_jobs: int = _env_int("BTB_REMOTE_MAX_QUEUED_JOBS", 8)
    """最多允许排队的任务数，超出返回 503。"""

    job_timeout_seconds: float = _env_float(
        "BTB_REMOTE_JOB_TIMEOUT_SECONDS", 24 * 3600.0
    )
    """单个任务最长运行时间。"""

    lease_grace_seconds: float = _env_float("BTB_REMOTE_LEASE_GRACE_SECONDS", 20.0)
    """客户端心跳超时后的额外宽限时间。"""

    retention_days: int = _env_int("BTB_REMOTE_RETENTION_DAYS", 7)
    """任务记录保留天数。"""

    tls_cert: str = _env_str("BTB_REMOTE_TLS_CERT", "")
    """直接对外提供 HTTPS 时的证书路径（PEM）。"""

    tls_key: str = _env_str("BTB_REMOTE_TLS_KEY", "")
    """直接对外提供 HTTPS 时的私钥路径（PEM）。"""

    trust_proxy_headers: bool = _env_bool("BTB_REMOTE_TRUST_PROXY_HEADERS", True)
    """信任 CDN/反向代理传入的 X-Forwarded-For（仅影响日志中的客户端 IP）。"""

    allow_anonymous: bool = _env_bool("BTB_REMOTE_ALLOW_ANONYMOUS", False)
    """关闭令牌校验，仅用于内网调试，切勿在公网使用。"""

    log_level: str = _env_str("BTB_REMOTE_LOG_LEVEL", "INFO")
    """日志级别：DEBUG/INFO/WARNING/ERROR。"""

    log_file: str = ""
    """额外写入日志文件，留空只输出到 stdout/stderr。"""


@dataclass(slots=True)
class RemoteCliArgs:
    """远程抢票客户端：连接远程服务器或 CDN 多集群执行抢票。"""

    job_spec: str = ""
    """界面自动生成的任务文件路径（包含配置、运行参数与远程目标）。"""

    config_file: str = ""
    """手动模式下的抢票配置文件路径。"""

    server: str = ""
    """远程服务器地址，例如 https://grab.example.com 或 http://1.2.3.4:8787。"""

    token: str = _env_str("BTB_REMOTE_TOKEN", "")
    """远程访问令牌；留空时读取 BTB_REMOTE_TOKEN。"""

    signing_secret: str = _env_str("BTB_REMOTE_SIGNING_SECRET", "")
    """与服务端一致的 HMAC 签名密钥（可留空）。"""

    mode: str = "server"
    """执行模式：server（单服务器）或 cdn（CDN 多集群）。"""

    manifest_url: str = ""
    """CDN 托管的多集群清单地址（clusters.json）。"""

    clusters: str = ""
    """只使用清单中的这些集群 id，逗号分隔；留空表示按权重/顺序全部使用。"""

    cluster_urls: str = ""
    """没有清单时的集群地址列表，格式 id=url，一行一个。"""

    fanout: int = 0
    """最多同时提交到几个集群，0 表示不限制。"""

    cancel_on_success: bool = True
    """某个集群抢到票后自动取消其他集群任务。"""

    stagger_ms: int = 150
    """每个集群额外增加的开抢延迟（毫秒），用于降低重复下单概率。"""

    poll_interval: float = 0.8
    """轮询任务状态的间隔秒数。"""

    timeout: float = 20.0
    """单次远程请求超时时间（秒）。"""

    lease_seconds: float = 60.0
    """客户端心跳租约；进程异常退出后服务端会在租约到期时取消任务。"""

    follow_server_links: bool = True
    """使用服务端返回的绝对链接轮询（多源站轮询部署需要）。"""

    cdn_auth_type: str = "none"
    """CDN 鉴权类型：none 或 typeD（腾讯云 CDN 时间戳防盗链 TypeD）。"""

    cdn_auth_key: str = ""
    """CDN TypeD 鉴权密钥（6-40 位字母或数字）。"""

    cdn_auth_ttl: int = 300
    """CDN 鉴权有效期（秒）。"""

    verify_tls: bool = True
    """校验 HTTPS 证书；自签证书调试时可关闭。"""

    log_file: str = ""
    """日志文件路径，留空使用应用日志目录。"""

    quiet: bool = False
    """不输出控制台日志（只写文件）。"""


def _read_token_file(path: str) -> str:
    target = Path(path).expanduser()
    try:
        return target.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ValueError(f"读取令牌文件失败: {exc}") from exc


def server_cmd(args: RemoteServerCliArgs) -> int:
    from remote.server import RemoteServerConfig, configure_logging, run_server

    configure_logging(args.log_level, args.log_file)
    token = str(args.token or "").strip()
    if not token and args.token_file:
        try:
            token = _read_token_file(args.token_file)
        except ValueError as exc:
            logger.error(str(exc))
            return 2
    prefixes = tuple(
        part.strip()
        for part in str(args.path_prefix or "").replace(";", ",").split(",")
        if part.strip()
    )
    config = RemoteServerConfig(
        host=args.host,
        port=int(args.port),
        token=token,
        signing_secret=args.signing_secret,
        cluster_id=args.cluster_id,
        cluster_name=args.cluster_name,
        region=args.region,
        public_url=args.public_url,
        path_prefixes=prefixes,
        data_dir=args.data_dir,
        max_concurrent_jobs=args.max_concurrent_jobs,
        max_queued_jobs=args.max_queued_jobs,
        job_timeout_seconds=args.job_timeout_seconds,
        lease_grace_seconds=args.lease_grace_seconds,
        retention_days=args.retention_days,
        tls_cert=args.tls_cert,
        tls_key=args.tls_key,
        trust_proxy_headers=bool(args.trust_proxy_headers),
        allow_anonymous=args.allow_anonymous,
        log_level=args.log_level,
        log_file=args.log_file,
    )
    try:
        return run_server(config)
    except ValueError as exc:
        logger.error(f"远程服务器启动失败: {exc}")
        return 2


def remote_cmd(args: RemoteCliArgs) -> int:
    from remote.runner import run_remote_cli

    return run_remote_cli(args)
