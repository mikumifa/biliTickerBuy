"""Build, persist and load remote job specs.

A job spec is what the desktop UI hands to the local runner process.  It
contains the full ticket configuration (including cookies), the runtime
settings and the remote target.  Because it carries credentials, it is written
with ``0600`` permissions where the platform allows it and must never be
committed or shared.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any, Callable

from .clusters import RemoteTarget
from .protocol import (
    PROTOCOL_VERSION,
    RemoteConfigurationError,
    RemoteJobSpec,
    RemoteProtocolError,
)

DEFAULT_LEASE_SECONDS = 60.0


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _as_float(value: Any, default: float) -> float:
    if value in (None, ""):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int) -> int:
    if value in (None, ""):
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _split_ids(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        items = [str(item).strip() for item in value]
    else:
        raw = str(value or "").replace("，", ",")
        items = [
            item.strip() for item in raw.replace("\n", ",").replace(";", ",").split(",")
        ]
    return [item for item in items if item]


def build_target_from_getter(getter: Callable[[str], Any]) -> RemoteTarget:
    """Build a :class:`RemoteTarget` from ``ConfigDB.get`` style settings."""

    return RemoteTarget(
        mode=str(getter("remoteMode") or "server"),
        server_url=str(getter("remoteServerUrl") or ""),
        token=str(getter("remoteToken") or ""),
        signing_secret=str(getter("remoteSigningSecret") or ""),
        manifest_url=str(getter("remoteManifestUrl") or ""),
        cluster_ids=_split_ids(getter("remoteClusters")),
        cluster_urls_text=str(getter("remoteClusterUrls") or ""),
        fanout=_as_int(getter("remoteFanout"), 0),
        cancel_on_success=_as_bool(getter("remoteCancelOnSuccess"), True),
        follow_server_links=_as_bool(getter("remoteFollowLinks"), True),
        stagger_ms=_as_int(getter("remoteStaggerMs"), 150),
        poll_interval=_as_float(getter("remotePollInterval"), 0.8),
        timeout=_as_float(getter("remoteTimeout"), 20.0),
        verify_tls=_as_bool(getter("remoteVerifyTls"), True),
        cdn_auth_type=str(getter("remoteCdnAuthType") or "none"),
        cdn_auth_key=str(getter("remoteCdnAuthKey") or ""),
        cdn_auth_ttl=_as_int(getter("remoteCdnAuthTtl"), 300),
    )


def build_runtime_mapping(buy_config: Any) -> dict[str, Any]:
    """Export a :class:`BuyConfig` into a runtime-keyed mapping."""

    if hasattr(buy_config, "to_mapping"):
        return dict(buy_config.to_mapping("runtime"))
    raise RemoteConfigurationError("buy_config 不支持 to_mapping")


def build_job_spec(
    *,
    buy_config: Any,
    tickets_info: str,
    target: RemoteTarget,
    label: str = "",
    lease_seconds: float = DEFAULT_LEASE_SECONDS,
    extra_options: dict[str, Any] | None = None,
) -> RemoteJobSpec:
    """Create a job spec from the same inputs the local buy flow uses."""

    from interface.config import generate_ticket_config

    try:
        config_data = json.loads(tickets_info)
    except ValueError as exc:
        raise RemoteConfigurationError(f"抢票配置不是合法 JSON: {exc}") from exc
    if not isinstance(config_data, dict):
        raise RemoteConfigurationError("抢票配置必须是 JSON 对象")

    normalized = generate_ticket_config(config_data)
    options: dict[str, Any] = {
        "lease_seconds": float(lease_seconds),
        "client_job_id": uuid.uuid4().hex,
    }
    if extra_options:
        options.update(extra_options)

    return RemoteJobSpec(
        config=normalized,
        runtime=build_runtime_mapping(buy_config),
        options=options,
        target=target.to_mapping(),
        label=label or str(normalized.get("detail") or ""),
    )


def spec_from_config_file(
    config_path: str | Path,
    *,
    target: RemoteTarget,
    lease_seconds: float = DEFAULT_LEASE_SECONDS,
    label: str = "",
) -> RemoteJobSpec:
    """CLI helper: build a spec from a ticket config file + local settings."""

    from app_cmd.config.BuyConfig import BuyConfig

    path = Path(config_path).expanduser()
    if not path.is_file():
        raise RemoteConfigurationError(f"抢票配置文件不存在: {path}")
    tickets_info = path.read_text(encoding="utf-8")
    buy_config = BuyConfig.from_config_db(tickets_info=tickets_info)
    return build_job_spec(
        buy_config=buy_config,
        tickets_info=tickets_info,
        target=target,
        label=label or path.name,
        lease_seconds=lease_seconds,
    )


def write_job_spec(path: str | Path, spec: RemoteJobSpec) -> Path:
    """Atomically write a job spec with restrictive permissions."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(target.suffix + ".tmp")
    payload = json.dumps(spec.to_mapping(), ensure_ascii=False, indent=2)
    with open(tmp_path, "w", encoding="utf-8") as handle:
        handle.write(payload)
        handle.write("\n")
    try:
        os.chmod(tmp_path, 0o600)
    except OSError:
        pass
    os.replace(tmp_path, target)
    return target


def read_job_spec(path: str | Path) -> RemoteJobSpec:
    target = Path(path)
    try:
        with open(target, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError as exc:
        raise RemoteConfigurationError(f"读取任务文件失败: {exc}") from exc
    except ValueError as exc:
        raise RemoteConfigurationError(f"任务文件不是合法 JSON: {exc}") from exc
    try:
        return RemoteJobSpec.from_mapping(data)
    except RemoteProtocolError as exc:
        raise RemoteConfigurationError(str(exc)) from exc


def spec_summary(spec: RemoteJobSpec) -> dict[str, Any]:
    """A log-safe summary that never includes cookies/IDs."""

    config = spec.config or {}
    buyers = config.get("buyer_info")
    if isinstance(buyers, list):
        buyer_names = [
            str(item.get("name", "")).strip()
            for item in buyers
            if isinstance(item, dict)
        ]
        buyer_text = "、".join(name for name in buyer_names if name)
    else:
        buyer_text = ""
    return {
        "protocol_version": PROTOCOL_VERSION,
        "client_job_id": spec.client_job_id,
        "label": spec.label,
        "project_id": config.get("project_id"),
        "screen_id": config.get("screen_id"),
        "sku_id": config.get("sku_id"),
        "count": config.get("count"),
        "buyers": buyer_text,
        "time_start": (spec.runtime or {}).get("time_start", ""),
    }
