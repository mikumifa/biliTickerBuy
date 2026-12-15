"""Local process that drives a remote job and writes the normal task log.

The desktop UI spawns ``main.py remote --job-spec <file>`` exactly like it
spawns a local ``buy`` child, so the existing task panel, log viewer and "stop
task" button keep working unchanged.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Callable

from loguru import logger

from .client import RemoteClientOptions
from .clusters import RemoteTarget
from .fanout import FanoutOptions, RemoteFanout
from .jobspec import read_job_spec, spec_from_config_file, spec_summary, write_job_spec
from .protocol import RemoteConfigurationError, RemoteJobSpec

TASK_COMPLETED_MARKER = "抢票完成后退出程序。。。。。"
TASK_STOPPED_MARKER = "BTB_TASK_STOPPED_BY_USER"
PAYMENT_MARKERS = (
    ("ORDER_ID", "order_id"),
    ("ORDER_DETAIL_URL", "order_detail_url"),
    ("PAYMENT_CODE_URL", "payment_code_url"),
    ("PAYMENT_QR_URL", "payment_qr_url"),
)


def _mask_url(url: str) -> str:
    text = str(url or "").strip()
    if not text:
        return ""
    if "://" not in text:
        return text
    scheme, rest = text.split("://", 1)
    if "@" in rest:
        credentials, host = rest.rsplit("@", 1)
        return f"{scheme}://***@{host}"
    return text


def _split_ids(value: str) -> list[str]:
    raw = str(value or "").replace("，", ",")
    return [
        item.strip()
        for item in raw.replace("\n", ",").replace(";", ",").split(",")
        if item.strip()
    ]


def _target_from_args(args: Any) -> RemoteTarget:
    token = (
        str(getattr(args, "token", "") or "").strip()
        or os.environ.get("BTB_REMOTE_TOKEN", "").strip()
    )
    return RemoteTarget(
        mode=str(getattr(args, "mode", "") or "server"),
        server_url=str(getattr(args, "server", "") or ""),
        token=token,
        signing_secret=str(getattr(args, "signing_secret", "") or ""),
        manifest_url=str(getattr(args, "manifest_url", "") or ""),
        cluster_ids=_split_ids(getattr(args, "clusters", "") or ""),
        cluster_urls_text=str(getattr(args, "cluster_urls", "") or ""),
        fanout=int(getattr(args, "fanout", 0) or 0),
        cancel_on_success=bool(getattr(args, "cancel_on_success", True)),
        follow_server_links=bool(getattr(args, "follow_server_links", True)),
        stagger_ms=int(getattr(args, "stagger_ms", 0) or 0),
        poll_interval=float(getattr(args, "poll_interval", 0.8) or 0.8),
        timeout=float(getattr(args, "timeout", 20.0) or 20.0),
        verify_tls=bool(getattr(args, "verify_tls", True)),
        lease_seconds=float(getattr(args, "lease_seconds", 60.0) or 0.0),
        cdn_auth_type=str(getattr(args, "cdn_auth_type", "none") or "none"),
        cdn_auth_key=str(getattr(args, "cdn_auth_key", "") or ""),
        cdn_auth_ttl=int(getattr(args, "cdn_auth_ttl", 300) or 300),
    )


def build_spec_from_cli(args: Any) -> RemoteJobSpec:
    """Load a job spec file, or build one from a config file + CLI flags."""

    job_spec_path = str(getattr(args, "job_spec", "") or "").strip()
    if job_spec_path:
        return read_job_spec(job_spec_path)

    config_file = str(getattr(args, "config_file", "") or "").strip()
    if not config_file:
        raise RemoteConfigurationError(
            "缺少抢票配置：请通过 --job-spec 或 --config-file 指定"
        )
    target = _target_from_args(args)
    return spec_from_config_file(
        config_file,
        target=target,
        lease_seconds=float(getattr(args, "lease_seconds", 60.0) or 0.0),
    )


def _log_spec_header(
    spec: RemoteJobSpec, target: RemoteTarget, endpoint_count: int
) -> None:
    summary = spec_summary(spec)
    logger.info("远程抢票任务：{0}".format(summary.get("label") or "-"))
    logger.info(
        "项目={project} 场次={screen} 票档={sku} 数量={count} 开抢时间={time_start}".format(
            project=summary.get("project_id"),
            screen=summary.get("screen_id"),
            sku=summary.get("sku_id"),
            count=summary.get("count"),
            time_start=summary.get("time_start") or "立即/未设置",
        )
    )
    logger.info("执行模式：{0}，目标集群数：{1}".format(target.mode, endpoint_count))
    if target.mode == "server":
        logger.info("远程服务器：{0}".format(_mask_url(target.server_url)))
    else:
        if target.manifest_url:
            logger.info("集群清单：{0}".format(_mask_url(target.manifest_url)))
        if target.cluster_urls_text.strip():
            logger.info(
                "集群地址：{0}".format(
                    "、".join(
                        _mask_url(part.split("=", 1)[-1].strip())
                        for part in target.cluster_urls_text.replace("，", ",")
                        .replace("\n", ",")
                        .replace(";", ",")
                        .split(",")
                        if part.strip()
                    )
                )
            )
    if target.cdn_auth_type != "none":
        logger.info("CDN 鉴权：{0}".format(target.cdn_auth_type))
    logger.info(
        "租约：{0:.0f}s，取消策略：{1}".format(
            target.lease_seconds,
            "首个成功后取消其他集群" if target.cancel_on_success else "各集群独立执行",
        )
    )


def execute_spec(
    spec: RemoteJobSpec,
    *,
    cancel_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Resolve endpoints, fan out and return the aggregate summary."""

    target = RemoteTarget.from_mapping(spec.target)
    endpoints = target.resolve_endpoints()
    _log_spec_header(spec, target, len(endpoints))

    client_options = RemoteClientOptions(
        token=target.token,
        signing_secret=target.signing_secret,
        timeout=target.timeout,
        verify_tls=target.verify_tls,
        follow_server_links=target.follow_server_links,
        cdn_auth_type=target.cdn_auth_type,
        cdn_auth_key=target.cdn_auth_key,
        cdn_auth_ttl=target.cdn_auth_ttl,
    )
    fanout = RemoteFanout(
        spec,
        endpoints,
        client_options=client_options,
        options=FanoutOptions(
            cancel_on_success=target.cancel_on_success,
            poll_interval=target.poll_interval,
            lease_seconds=target.lease_seconds,
            submit_stagger_ms=target.stagger_ms,
        ),
        log=log or logger.info,
        cancel_event=cancel_event,
    )
    return fanout.run()


def _log_payment(payment: dict[str, Any]) -> bool:
    logged = False
    for marker, key in PAYMENT_MARKERS:
        value = payment.get(key)
        if value in (None, ""):
            continue
        logger.info(f"{marker}={value}")
        logged = True
    return logged


def _maybe_open_payment(spec: RemoteJobSpec, summary: dict[str, Any]) -> None:
    if not summary.get("ok"):
        return
    auto_open = spec.runtime.get("auto_open_payment_url")
    if str(auto_open).strip().lower() not in {"1", "true", "yes", "y", "on"}:
        return
    url = (summary.get("payment") or {}).get("order_detail_url")
    if not url:
        return
    try:
        webbrowser.open(str(url))
        logger.info("已自动打开订单详情页")
    except Exception as exc:  # pragma: no cover - browser dependent
        logger.warning(f"自动打开订单详情页失败: {exc}")


def _process_is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        process_query_limited_information = 0x1000
        synchronize = 0x00100000
        still_active = 259
        handle = ctypes.windll.kernel32.OpenProcess(
            process_query_limited_information | synchronize,
            False,
            pid,
        )
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(
                handle,
                ctypes.byref(exit_code),
            ):
                return False
            return exit_code.value == still_active
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except (OSError, SystemError):
        return False
    return True


def start_parent_watchdog(parent_pid: int, cancel_event: threading.Event) -> None:
    """Cancel remote jobs when the UI process disappears."""

    if parent_pid <= 0 or parent_pid == os.getpid():
        return

    def _watch() -> None:
        while True:
            time.sleep(1.0)
            if _process_is_running(parent_pid):
                continue
            try:
                logger.warning("检测到客户端主进程已退出，正在取消远程任务。")
            except Exception:
                pass
            cancel_event.set()
            time.sleep(8.0)
            os._exit(0)

    threading.Thread(
        target=_watch,
        name="btb-remote-parent-watchdog",
        daemon=True,
    ).start()


def run_job(
    spec: RemoteJobSpec,
    *,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run one remote spec with full logging and payment markers."""

    event = cancel_event or threading.Event()
    summary: dict[str, Any] = {}
    try:
        summary = execute_spec(spec, cancel_event=event)
    except RemoteConfigurationError as exc:
        logger.error(f"远程配置错误: {exc}")
        summary = {"ok": False, "status": "failed", "error": str(exc), "payment": {}}
    except Exception as exc:
        logger.exception("远程任务异常")
        summary = {"ok": False, "status": "failed", "error": repr(exc), "payment": {}}

    payment = summary.get("payment") or {}
    _log_payment(payment)
    _maybe_open_payment(spec, summary)

    status = summary.get("status")
    if summary.get("ok"):
        cluster = summary.get("cluster") or {}
        logger.info(
            "远程抢票成功，集群：{0}".format(
                cluster.get("name") or cluster.get("id") or "-"
            )
        )
        order_id = payment.get("order_id")
        if order_id not in (None, ""):
            logger.info(f"订单号：{order_id}")
        if payment.get("order_detail_url"):
            logger.info(f"订单详情：{payment['order_detail_url']}")
    elif status == "duplicate_order":
        logger.warning("远程集群提示存在重复订单，请到 B 站订单中心确认。")
    elif status == "cancelled":
        logger.warning("远程任务已取消。")
    else:
        error = summary.get("error") or ""
        if not error:
            errors = summary.get("errors") or [
                "{0}: {1}".format(item.get("cluster_id"), item.get("status"))
                for item in summary.get("jobs") or []
                if item.get("status") not in {"succeeded", "cancelled"}
            ]
            error = "；".join(str(item) for item in errors if item)
        logger.error(f"远程抢票未成功：{error or '未知原因'}")
    return summary


def _configure_logging(args: Any) -> str:
    from util import LOG_DIR
    from util.log.LogConfig import loguru_config

    configured_name = str(os.environ.get("BTB_APP_LOG_NAME", "")).strip()
    log_file = str(getattr(args, "log_file", "") or "").strip()
    if log_file:
        log_dir = os.path.dirname(os.path.abspath(log_file)) or LOG_DIR
        log_name = os.path.basename(log_file)
    else:
        log_dir = LOG_DIR
        log_name = configured_name or "remote-{0}.log".format(
            time.strftime("%Y%m%d-%H%M%S")
        )
    echo = not bool(getattr(args, "quiet", False))
    os.makedirs(log_dir, exist_ok=True)
    path = loguru_config(
        log_dir,
        log_name,
        enable_console=echo,
        console_level=os.environ.get("BTB_CONSOLE_LOG_LEVEL", "INFO"),
    )
    return path


def _install_signal_handlers(cancel_event: threading.Event) -> None:
    import signal

    def _handler(signum: int, _frame: Any) -> None:
        logger.warning(f"收到信号 {signum}，正在停止远程任务...")
        cancel_event.set()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _handler)
        except (ValueError, OSError):
            pass


def run_remote_cli(args: Any) -> int:
    """Entry point for ``main.py remote``."""

    log_path = _configure_logging(args)
    logger.info(f"远程抢票日志：{log_path}")

    cancel_event = threading.Event()
    _install_signal_handlers(cancel_event)

    parent_pid_raw = os.environ.get("BTB_PARENT_PID", "").strip()
    if parent_pid_raw:
        try:
            start_parent_watchdog(int(parent_pid_raw), cancel_event)
        except ValueError:
            pass

    try:
        spec = build_spec_from_cli(args)
    except RemoteConfigurationError as exc:
        logger.error(f"远程任务配置无效: {exc}")
        logger.info(TASK_COMPLETED_MARKER)
        return 2

    summary = run_job(spec, cancel_event=cancel_event)
    if cancel_event.is_set():
        logger.warning(TASK_STOPPED_MARKER)
    logger.info(TASK_COMPLETED_MARKER)
    return 0 if summary.get("ok") else 1


def write_spec_for_ui(
    *,
    buy_config: Any,
    tickets_info: str,
    target: RemoteTarget,
    label: str = "",
    lease_seconds: float = 60.0,
) -> Path:
    """Create a spec file for the UI-spawned runner and return its path."""

    from util import TEMP_PATH

    from .jobspec import build_job_spec

    spec = build_job_spec(
        buy_config=buy_config,
        tickets_info=tickets_info,
        target=target,
        label=label,
        lease_seconds=lease_seconds,
    )
    spec_dir = Path(TEMP_PATH) / "remote_jobs"
    spec_dir.mkdir(parents=True, exist_ok=True)
    _cleanup_spec_dir(spec_dir)
    return write_job_spec(spec_dir / f"remote-{spec.client_job_id}.json", spec)


def _cleanup_spec_dir(spec_dir: Path, *, max_age_seconds: float = 86400.0) -> None:
    cutoff = time.time() - max_age_seconds
    try:
        entries = list(spec_dir.iterdir())
    except OSError:
        return
    for entry in entries:
        try:
            if entry.is_file() and entry.stat().st_mtime < cutoff:
                entry.unlink(missing_ok=True)
        except OSError:
            continue


def spawn_remote_runner(
    *,
    spec_path: Path,
    log_file_path: str,
    log_level: str = "standard",
    log_retention_days: int = 7,
) -> subprocess.Popen:
    """Spawn the detached local runner process for the UI."""

    if getattr(sys, "frozen", False):
        command = [
            sys.executable,
            "remote",
            "--job-spec",
            str(spec_path),
            "--log-file",
            str(log_file_path),
            "--quiet",
        ]
        workdir = Path(sys.executable).resolve().parent
    else:
        root = Path(__file__).resolve().parents[1]
        main_py = root / "main.py"
        if main_py.is_file():
            command = [
                sys.executable,
                str(main_py),
                "remote",
                "--job-spec",
                str(spec_path),
                "--log-file",
                str(log_file_path),
                "--quiet",
            ]
            workdir = root
        else:
            import shutil

            btb_path = shutil.which("btb")
            if not btb_path:
                raise RuntimeError("找不到 main.py 或 btb 命令，无法启动远程客户端")
            command = [
                btb_path,
                "remote",
                "--job-spec",
                str(spec_path),
                "--log-file",
                str(log_file_path),
                "--quiet",
            ]
            workdir = Path.cwd()

    env = os.environ.copy()
    env["BTB_APP_LOG_NAME"] = os.path.basename(log_file_path)
    env["BTB_PARENT_PID"] = str(os.getpid())
    env["BTB_LOG_RETENTION_DAYS"] = str(max(1, int(log_retention_days)))
    env["BTB_REMOTE_RUNNER"] = "1"
    normalized = str(log_level or "").lower()
    if normalized == "simple":
        env["BTB_LOG_LEVEL"] = "INFO"
        env["BTB_CONSOLE_LOG_LEVEL"] = "ERROR"
    elif normalized == "debug":
        env["BTB_LOG_LEVEL"] = "DEBUG"
        env["BTB_CONSOLE_LOG_LEVEL"] = "DEBUG"
    else:
        env["BTB_LOG_LEVEL"] = "DEBUG"
        env["BTB_CONSOLE_LOG_LEVEL"] = "ERROR"

    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
        startupinfo.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
        kwargs["startupinfo"] = startupinfo
    else:
        kwargs["start_new_session"] = True

    return subprocess.Popen(
        command,
        cwd=str(workdir),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **kwargs,
    )
