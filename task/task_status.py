"""Small structured snapshots exchanged by the local UI and each purchase process."""

import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from loguru import logger


PHASES = {
    "queued": "排队中",
    "starting": "启动中",
    "waiting": "倒计时",
    "preparing": "准备订单",
    "creating": "创建订单",
    "retry": "等待重试",
    "cooldown": "代理冷却",
    "sibling": "同组已出单",
    "succeeded": "已出单",
    "completed": "已完成",
    "stopped": "已主动结束",
    "failed": "运行失败",
    "changed": "配置已变化，请重新扫描",
    "exited": "已退出",
    "launch_failed": "启动失败",
    "unavailable": "配置已不可读",
    "uncertain": "订单状态待核对",
    "review": "已停止，需核对",
}
FINISHED = {
    "stopped",
    "failed",
    "changed",
    "exited",
    "sibling",
    "succeeded",
    "completed",
    "launch_failed",
    "unavailable",
    "uncertain",
    "review",
}


def atomic_json(path: Path, data: dict) -> None:
    content = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        staged = Path(handle.name)
        handle.write(content)
    try:
        for attempt in range(10):
            try:
                staged.replace(path)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.005)
    finally:
        staged.unlink(missing_ok=True)


@dataclass(frozen=True)
class Snapshot:
    phase: str = "starting"
    code: int | None = None
    order_id: str = ""
    attempt: int | None = None
    seconds: int | None = None

    @property
    def label(self) -> str:
        label = PHASES[self.phase]
        if self.phase == "completed" and self.order_id:
            label = "已有订单"
        if self.seconds is not None and self.phase in {"waiting", "cooldown"}:
            label += f" · {max(self.seconds, 0)} 秒"
        if self.code is not None and self.code != 0:
            label += f" · {self.code}"
        return label

    @classmethod
    def read(cls, path: Path, slot: str) -> "Snapshot | None":
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if record["version"] != 1 or record["slot"] != slot:
                return None
            item = cls(**record["state"])
            if item.phase not in PHASES or not isinstance(item.order_id, str):
                return None
            if item.order_id and not (
                item.order_id.isascii() and item.order_id.isdecimal()
            ):
                return None
            if any(
                v is not None and type(v) is not int
                for v in (item.code, item.attempt, item.seconds)
            ):
                return None
            return item
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            return None


class StatusPublisher:
    """Only numeric metadata and phase identifiers go on disk, never raw responses."""

    def __init__(self):
        self.slot = os.environ.get("BTB_TASK_SLOT")
        path = os.environ.get("BTB_TASK_STATUS")
        self.path = Path(path) if self.slot and path else None
        self.last = None
        self.warned = False

    def publish(self, phase, *, code=None, order_id=None, attempt=None, seconds=None):
        if not self.path:
            return
        order = str(order_id or "")
        if not order.isascii() or not order.isdecimal():
            order = ""
        try:
            code = int(code) if code is not None else None
        except (TypeError, ValueError, OverflowError):
            code = None
        item = Snapshot(phase, code, order, attempt, seconds)
        if item == self.last:
            return
        try:
            atomic_json(
                self.path, {"version": 1, "slot": self.slot, "state": asdict(item)}
            )
            self.last = item
        except OSError:
            if not self.warned:
                logger.warning("无法更新任务状态文件，请检查目录写入权限。")
                self.warned = True

    def finish(self, phase):
        if self.path:
            current = Snapshot.read(self.path, self.slot)
            if current is None or current.phase not in FINISHED:
                self.publish(phase)


def status_label(entry):
    import hashlib
    from pathlib import Path

    path = Path(entry.log_file)
    slot = hashlib.sha256(path.name.encode()).hexdigest()[:16]
    state = Snapshot.read(path.parent / "live-control" / (slot + ".status.json"), slot)
    if not state:
        return entry.status
    return f"{entry.status} · {state.label}"
