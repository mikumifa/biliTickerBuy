"""Cluster endpoints, CDN manifests and remote target resolution."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from .protocol import (
    MAX_MANIFEST_BYTES,
    RemoteConfigurationError,
    RemoteProtocolError,
    normalize_base_url,
    truncate_text,
)

REMOTE_MODES = ("server", "cdn")
_MODE_ALIASES = {
    "server": "server",
    "remote": "server",
    "single": "server",
    "direct": "server",
    "cdn": "cdn",
    "cluster": "cdn",
    "clusters": "cdn",
    "multi": "cdn",
    "fanout": "cdn",
}
_CLUSTER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")


@dataclass(slots=True)
class ClusterEntry:
    """One ticket-grabbing cluster advertised by a CDN manifest."""

    cluster_id: str
    base_url: str
    name: str = ""
    region: str = ""
    weight: int = 1
    enabled: bool = True

    def __post_init__(self) -> None:
        self.cluster_id = normalize_cluster_id(self.cluster_id)
        self.base_url = normalize_base_url(self.base_url)
        self.name = truncate_text(self.name or self.cluster_id, 80)
        self.region = truncate_text(self.region or "", 80)
        try:
            self.weight = max(1, int(self.weight))
        except (TypeError, ValueError):
            self.weight = 1
        self.enabled = bool(self.enabled)

    @classmethod
    def from_mapping(cls, data: Any) -> "ClusterEntry":
        if not isinstance(data, dict):
            raise RemoteProtocolError("集群条目必须是 JSON 对象")
        base_url = (
            data.get("base_url")
            or data.get("url")
            or data.get("endpoint")
            or data.get("origin")
        )
        cluster_id = data.get("id") or data.get("cluster_id") or data.get("name") or ""
        return cls(
            cluster_id=str(cluster_id),
            base_url=str(base_url or ""),
            name=str(data.get("name") or ""),
            region=str(data.get("region") or data.get("area") or ""),
            weight=data.get("weight", 1),
            enabled=data.get("enabled", True),
        )

    def to_mapping(self) -> dict[str, Any]:
        return {
            "id": self.cluster_id,
            "name": self.name,
            "region": self.region,
            "base_url": self.base_url,
            "weight": self.weight,
            "enabled": self.enabled,
        }


@dataclass(slots=True)
class RemoteEndpoint:
    """A concrete HTTP endpoint the client can talk to."""

    cluster_id: str
    base_url: str
    name: str = ""
    region: str = ""

    def __post_init__(self) -> None:
        self.cluster_id = normalize_cluster_id(self.cluster_id)
        self.base_url = normalize_base_url(self.base_url)
        self.name = truncate_text(self.name or self.cluster_id, 80)
        self.region = truncate_text(self.region or "", 80)

    @property
    def display_name(self) -> str:
        label = self.name or self.cluster_id
        if self.region:
            return f"{label}({self.region})"
        return label


def normalize_cluster_id(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise RemoteProtocolError("集群 id 不能为空")
    if not _CLUSTER_ID_RE.match(text):
        raise RemoteProtocolError(
            f"集群 id 只能包含字母、数字、下划线、点、冒号、短横线，当前为: {text!r}"
        )
    return text


def infer_cluster_id(url: str, *, fallback: str = "cluster") -> str:
    """Derive a readable cluster id from a URL.

    ``https://cdn.example.com/c/bj-1`` -> ``bj-1``
    ``https://bj1.example.com``       -> ``bj1.example.com``
    """

    parsed = urlsplit(str(url or "").strip())
    segments = [item for item in parsed.path.split("/") if item]
    for marker in ("c", "cluster", "clusters", "node", "nodes"):
        if marker in segments:
            index = segments.index(marker)
            if index + 1 < len(segments):
                candidate = segments[index + 1]
                if _CLUSTER_ID_RE.match(candidate):
                    return candidate
    host = parsed.hostname or fallback
    candidate = host.replace("-", "-") if host else fallback
    if _CLUSTER_ID_RE.match(candidate):
        return candidate
    return fallback


def parse_cluster_urls(
    text: str, *, default_id_prefix: str = "cluster"
) -> list[ClusterEntry]:
    """Parse ``id=url`` lines or bare URLs into cluster entries.

    Accepted syntax (one entry per line, comma separated also works)::

        bj-1=https://cdn.example.com/c/bj-1
        https://sh-1.cdn.example.com
        sh-1 = https://sh-1.cdn.example.com
    """

    raw = str(text or "").replace("，", ",")
    parts = [item.strip() for item in re.split(r"[\n,;]+", raw) if item.strip()]
    entries: list[ClusterEntry] = []
    used_ids: set[str] = set()
    for index, part in enumerate(parts, start=1):
        cluster_id = ""
        url = part
        if "=" in part:
            left, right = part.split("=", 1)
            left, right = left.strip(), right.strip()
            if left and right:
                cluster_id, url = left, right
        if not cluster_id:
            cluster_id = infer_cluster_id(
                url,
                fallback=f"{default_id_prefix}-{index}",
            )
        candidate = cluster_id
        suffix = 2
        while candidate in used_ids:
            candidate = f"{cluster_id}-{suffix}"
            suffix += 1
        used_ids.add(candidate)
        entries.append(
            ClusterEntry(
                cluster_id=candidate,
                base_url=url,
                name="",
                region="",
                weight=1,
                enabled=True,
            )
        )
    return entries


def parse_cluster_entries(data: Any) -> list[ClusterEntry]:
    """Parse a manifest (dict or list) into validated cluster entries."""

    if isinstance(data, dict):
        clusters = data.get("clusters")
        if clusters is None and "base_url" in data:
            clusters = [data]
        if clusters is None:
            raise RemoteProtocolError("集群清单缺少 clusters 字段")
    elif isinstance(data, list):
        clusters = data
    else:
        raise RemoteProtocolError("集群清单必须是 JSON 对象或数组")

    if not isinstance(clusters, list) or not clusters:
        raise RemoteProtocolError("集群清单为空")

    entries: list[ClusterEntry] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    for item in clusters:
        entry = ClusterEntry.from_mapping(item)
        if entry.cluster_id in seen_ids:
            raise RemoteProtocolError(f"集群 id 重复: {entry.cluster_id}")
        if entry.base_url in seen_urls:
            raise RemoteProtocolError(f"集群地址重复: {entry.base_url}")
        seen_ids.add(entry.cluster_id)
        seen_urls.add(entry.base_url)
        entries.append(entry)
    return entries


def load_manifest(
    manifest_url: str,
    *,
    timeout: float = 10.0,
    token: str = "",
    verify_tls: bool = True,
) -> list[ClusterEntry]:
    """Fetch and validate a CDN-hosted ``clusters.json`` manifest."""

    import requests

    url = str(manifest_url or "").strip()
    if not url:
        raise RemoteConfigurationError("集群清单地址不能为空")
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RemoteConfigurationError("集群清单地址必须是 http(s) 地址")

    headers = {"Accept": "application/json", "User-Agent": "btb-remote-client/1"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        response = requests.get(
            url,
            headers=headers,
            timeout=(min(5.0, timeout), timeout),
            verify=verify_tls,
        )
    except requests.RequestException as exc:
        raise RemoteConfigurationError(
            f"获取集群清单失败: {exc.__class__.__name__}: {exc}"
        ) from exc

    if response.status_code != 200:
        raise RemoteConfigurationError(
            f"获取集群清单失败: HTTP {response.status_code} "
            f"{truncate_text(response.text, 300)}"
        )
    content = response.content or b""
    if len(content) > MAX_MANIFEST_BYTES:
        raise RemoteConfigurationError("集群清单体积过大")
    try:
        data = response.json()
    except ValueError as exc:
        raise RemoteConfigurationError(
            "集群清单不是合法 JSON（请检查 CDN 是否缓存了错误页面）: "
            + truncate_text(response.text, 300)
        ) from exc

    version = 1
    if isinstance(data, dict) and "version" in data:
        try:
            version = int(data["version"])
        except (TypeError, ValueError) as exc:
            raise RemoteConfigurationError("集群清单 version 必须是整数") from exc
        if version != 1:
            raise RemoteConfigurationError(f"不支持的集群清单版本: {version}")
    return parse_cluster_entries(data)


def select_endpoints(
    entries: list[ClusterEntry],
    *,
    cluster_ids: list[str] | None = None,
    limit: int = 0,
) -> list[RemoteEndpoint]:
    """Filter manifest entries and apply the fan-out limit.

    Priority is ``weight`` descending, then manifest order. Explicitly
    requested cluster ids keep the same ordering rules.
    """

    enabled = [entry for entry in entries if entry.enabled]
    if cluster_ids:
        wanted = [str(item).strip() for item in cluster_ids if str(item).strip()]
        if not wanted:
            wanted = []
        known = {entry.cluster_id for entry in enabled}
        missing = [item for item in wanted if item not in known]
        if missing:
            raise RemoteConfigurationError(
                "集群清单中不存在以下集群: " + ", ".join(missing)
            )
        enabled = [entry for entry in enabled if entry.cluster_id in wanted]

    indexed = list(enumerate(enabled))
    indexed.sort(key=lambda item: (-item[1].weight, item[0]))

    selected = indexed
    if limit and limit > 0:
        selected = indexed[:limit]

    endpoints = [
        RemoteEndpoint(
            cluster_id=entry.cluster_id,
            base_url=entry.base_url,
            name=entry.name,
            region=entry.region,
        )
        for _, entry in selected
    ]
    if cluster_ids:
        # Keep the user-specified order for explicitly chosen clusters.
        order = {item: index for index, item in enumerate(cluster_ids)}
        endpoints.sort(key=lambda endpoint: order.get(endpoint.cluster_id, 1_000_000))
    return endpoints


@dataclass(slots=True)
class RemoteTarget:
    """Client-side execution target stored in a job spec."""

    mode: str = "server"
    server_url: str = ""
    token: str = ""
    signing_secret: str = ""
    manifest_url: str = ""
    cluster_ids: list[str] = field(default_factory=list)
    cluster_urls_text: str = ""
    fanout: int = 0
    cancel_on_success: bool = True
    follow_server_links: bool = True
    stagger_ms: int = 0
    poll_interval: float = 0.8
    timeout: float = 20.0
    verify_tls: bool = True
    lease_seconds: float = 60.0
    cluster_id: str = ""
    cdn_auth_type: str = "none"
    cdn_auth_key: str = ""
    cdn_auth_ttl: int = 300

    def __post_init__(self) -> None:
        mode = str(self.mode or "server").strip().lower()
        self.mode = _MODE_ALIASES.get(mode, "server")
        if self.mode not in REMOTE_MODES:
            self.mode = "server"
        if self.mode == "server":
            self.server_url = self.server_url.strip()
            if self.server_url:
                self.server_url = normalize_base_url(self.server_url)
        else:
            self.server_url = self.server_url.strip()
        try:
            self.fanout = max(0, int(self.fanout or 0))
        except (TypeError, ValueError):
            self.fanout = 0
        try:
            self.stagger_ms = max(0, int(self.stagger_ms or 0))
        except (TypeError, ValueError):
            self.stagger_ms = 0
        try:
            self.poll_interval = min(10.0, max(0.2, float(self.poll_interval)))
        except (TypeError, ValueError):
            self.poll_interval = 0.8
        try:
            self.timeout = min(120.0, max(3.0, float(self.timeout)))
        except (TypeError, ValueError):
            self.timeout = 20.0
        try:
            self.lease_seconds = min(3600.0, max(0.0, float(self.lease_seconds)))
        except (TypeError, ValueError):
            self.lease_seconds = 60.0
        self.cluster_ids = [
            str(item).strip() for item in (self.cluster_ids or []) if str(item).strip()
        ]
        self.cluster_id = str(self.cluster_id or "").strip()
        auth_type = str(self.cdn_auth_type or "none").strip().lower()
        if auth_type in {"typed", "type-d", "d", "tencent_type_d"}:
            auth_type = "typeD"
        if auth_type not in {"none", "typeD"}:
            auth_type = "none"
        self.cdn_auth_type = auth_type
        self.cdn_auth_key = str(self.cdn_auth_key or "").strip()
        try:
            self.cdn_auth_ttl = min(86400, max(30, int(self.cdn_auth_ttl or 300)))
        except (TypeError, ValueError):
            self.cdn_auth_ttl = 300
        if self.cdn_auth_type == "typeD" and not (
            6 <= len(self.cdn_auth_key) <= 40 and self.cdn_auth_key.isalnum()
        ):
            raise RemoteConfigurationError(
                "腾讯云 CDN TypeD 鉴权密钥需为 6-40 位字母或数字"
            )

    @classmethod
    def from_mapping(cls, data: Any) -> "RemoteTarget":
        if not isinstance(data, dict):
            raise RemoteConfigurationError("target 必须是 JSON 对象")
        raw_ids = data.get("cluster_ids") or data.get("clusters") or []
        if isinstance(raw_ids, str):
            raw_ids = [
                item.strip() for item in re.split(r"[\s,;]+", raw_ids) if item.strip()
            ]
        if not isinstance(raw_ids, list):
            raise RemoteConfigurationError("cluster_ids 必须是数组")
        return cls(
            mode=str(data.get("mode") or "server"),
            server_url=str(data.get("server_url") or data.get("server") or ""),
            token=str(data.get("token") or ""),
            signing_secret=str(data.get("signing_secret") or ""),
            manifest_url=str(data.get("manifest_url") or ""),
            cluster_ids=[str(item) for item in raw_ids],
            cluster_urls_text=str(
                data.get("cluster_urls") or data.get("cluster_urls_text") or ""
            ),
            fanout=int(data.get("fanout") or 0),
            cancel_on_success=bool(data.get("cancel_on_success", True)),
            follow_server_links=bool(data.get("follow_server_links", True)),
            stagger_ms=int(data.get("stagger_ms") or 0),
            poll_interval=float(data.get("poll_interval") or 0.8),
            timeout=float(data.get("timeout") or 20.0),
            verify_tls=bool(data.get("verify_tls", True)),
            lease_seconds=float(data.get("lease_seconds") or 60.0),
            cluster_id=str(data.get("cluster_id") or ""),
            cdn_auth_type=str(data.get("cdn_auth_type") or "none"),
            cdn_auth_key=str(data.get("cdn_auth_key") or ""),
            cdn_auth_ttl=int(data.get("cdn_auth_ttl") or 300),
        )

    def to_mapping(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "server_url": self.server_url,
            "token": self.token,
            "signing_secret": self.signing_secret,
            "manifest_url": self.manifest_url,
            "cluster_ids": list(self.cluster_ids),
            "cluster_urls": self.cluster_urls_text,
            "fanout": self.fanout,
            "cancel_on_success": self.cancel_on_success,
            "follow_server_links": self.follow_server_links,
            "stagger_ms": self.stagger_ms,
            "poll_interval": self.poll_interval,
            "timeout": self.timeout,
            "verify_tls": self.verify_tls,
            "lease_seconds": self.lease_seconds,
            "cluster_id": self.cluster_id,
            "cdn_auth_type": self.cdn_auth_type,
            "cdn_auth_key": self.cdn_auth_key,
            "cdn_auth_ttl": self.cdn_auth_ttl,
        }

    def redacted_summary(self) -> dict[str, Any]:
        """Safe-to-log view (never includes the token or signing secret)."""

        summary: dict[str, Any] = {
            "mode": self.mode,
            "fanout": self.fanout,
            "cancel_on_success": self.cancel_on_success,
            "stagger_ms": self.stagger_ms,
            "clusters": list(self.cluster_ids),
        }
        if self.cdn_auth_type != "none":
            summary["cdn_auth"] = self.cdn_auth_type
        if self.mode == "server":
            summary["server"] = self.server_url
        else:
            if self.manifest_url:
                summary["manifest_url"] = self.manifest_url
            if self.cluster_urls_text.strip():
                summary["cluster_urls"] = truncate_text(
                    self.cluster_urls_text.strip(), 300
                )
        return summary

    def resolve_endpoints(self) -> list[RemoteEndpoint]:
        """Return the ordered endpoints this job should be submitted to."""

        if not self.token:
            raise RemoteConfigurationError(
                "远程访问令牌为空，请先在“高级设置 → 远程”里填写令牌"
            )
        if self.cdn_auth_type == "typeD" and not self.cdn_auth_key:
            raise RemoteConfigurationError("已选择 CDN TypeD 鉴权，但鉴权密钥为空")

        if self.mode == "server":
            if not self.server_url:
                raise RemoteConfigurationError("远程服务器地址为空")
            return [
                RemoteEndpoint(
                    cluster_id=self.cluster_id or infer_cluster_id(self.server_url),
                    base_url=self.server_url,
                    name="",
                    region="",
                )
            ]

        if self.manifest_url:
            entries = load_manifest(
                self.manifest_url,
                timeout=self.timeout,
                token=self.token,
                verify_tls=self.verify_tls,
            )
        elif self.cluster_urls_text.strip():
            entries = parse_cluster_urls(self.cluster_urls_text)
        else:
            raise RemoteConfigurationError(
                "CDN 多集群模式需要填写“集群清单地址”或“集群地址列表”"
            )

        endpoints = select_endpoints(
            entries,
            cluster_ids=self.cluster_ids,
            limit=self.fanout,
        )
        if not endpoints:
            raise RemoteConfigurationError("没有可用的集群端点")
        return endpoints
