"""Offline, read-only CLI for duty planning and interpreting local structured events."""

import argparse
import json
import math
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

THROTTLE_CODES = {3, 221, 429, 900001, 900002}
CHECK_CODES = {100016, 100017, 100034, 100039, 100041, 100044, 412}
ADVICE = {
    215: "核对登录和购票人资料，空列表不表示没有实名信息。",
    219: "本次未确认成功。按普通间隔等待，先确认没有待付订单。",
    412: "停止请求，按平台提示处理，确认解除后再继续。",
    100044: "暂停并请用户在官方界面完成人机验证。",
    100041: "核对配置日期、场次、开售时间和北京时间，确认后再继续。",
    100034: "暂停并核对票价，未经用户确认不接受价格变化。",
    100003: "停止重复购买，核对已有订单。",
    100048: "检查待支付订单，暂停同组任务，不再重复提交。",
    100079: "核对重复订单，停止重试。",
    100009: "库存不足，未获得订单。遵守用户的等待范围，不缩短间隔。",
    100001: "可能无票或登录状态异常，先核对票务状态和登录。",
    100051: "准备信息已失效，由程序重新准备。反复出现时检查会话。",
    100016: "核对项目可售状态。",
    100017: "核对票种和场次可售状态。",
    100039: "核对活动是否已经结束。",
}


def advice(phase, code=None, has_order=False):
    if phase == "succeeded":
        return (
            "已返回订单，核对同组已停止及付款状态。"
            if has_order
            else "等待订单号并核对订单中心，不重复提交。"
        )
    if phase == "sibling":
        return "同组已有订单，停止本场。"
    if phase == "uncertain":
        return "订单结果不明确，暂停同组并核对订单中心，勿重发。"
    if phase == "review" and code not in ADVICE:
        return "已停止，核对接口和订单状态，勿自动重试。"
    if code in THROTTLE_CODES:
        return "遵守 Retry-After 及共享冷却，连续出现时放缓或暂停，勿重启叠加请求。"
    if code in ADVICE:
        return ADVICE[code]
    if phase in {"changed", "unavailable", "launch_failed", "failed"}:
        return "核对配置和任务状态，确认没有待处理订单后再决定。"
    if code not in (None, 0):
        return "未知返回，核对接口阶段和脱敏提示，不自动重试或推断已下单。"
    return "按当前阶段观察，准备成功不代表已出单。"


def spacing_ns(qps):
    if not math.isfinite(qps) or qps < 0:
        raise ValueError("QPS 必须为非负有限数。")
    if not qps:
        return 0
    raw = 1_000_000_000 / qps
    if not math.isfinite(raw) or raw >= 2**62:
        raise ValueError("QPS 值过小。")
    base = math.ceil(raw)
    # Allow for the difference between local admission and transport dispatch.
    return base + min(10_000_000, base // 20)


def plan(tasks, qps, interval_ms):
    if tasks < 1 or interval_ms < 1:
        raise ValueError("任务数和间隔应为正数。")
    step = spacing_ns(qps) / 1e6
    return {
        "simulation": True,
        "tasks": tasks,
        "qps": qps,
        "interval_ms": interval_ms,
        "minimum_gap_ms": step or None,
        "one_pass_ms": round(tasks * step, 3) if step else None,
        "offsets_ms": [round(i * step, 3) for i in range(min(tasks, 20))]
        if step
        else [],
        "nominal_requests_per_second": round(tasks * 1000 / interval_ms, 4),
        "note": "仅估算每任务一次请求。准备、创建、预热及重试分别计数，实际顺序随响应变化。"
        if step
        else "共享限额未启用。单任务间隔不能防止同时发出请求。",
    }


def inspect(logs):
    database = logs / "proxy-qps" / "quota.sqlite3"
    result = {
        "read_only": True,
        "quota_db_exists": database.is_file(),
        "qps": 0,
        "scope": "endpoint",
        "sample_age_s": None,
        "stale": True,
        "tasks": [],
    }
    if database.is_file():
        with closing(
            sqlite3.connect(
                database.resolve().as_uri() + "?mode=ro", uri=True, timeout=2
            )
        ) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM settings WHERE id=1").fetchone()
            if row:
                result["qps"] = row["qps"]
                if "pooled" in row.keys() and row["pooled"]:
                    result["scope"] = "all"
            now = time.perf_counter_ns()
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='holds'").fetchone():
                wait = db.execute(
                    "SELECT MAX(until_ns) FROM holds WHERE set_ns<=?", (now,)
                ).fetchone()[0]
                result["max_cooldown_ms"] = max(0, math.ceil(((wait or 0) - now) / 1e6))
            result["waiting_requests"] = db.execute(
                "SELECT count(*) FROM queue WHERE seen_ns BETWEEN ? AND ?",
                (now - 2_000_000_000, now),
            ).fetchone()[0]
    path = logs / "live-control" / "agent-status.json"
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") != 1:
            raise ValueError("未知任务状态版本。")
        age = time.time() - data["sampled"]
        result.update(sample_age_s=round(age, 1), stale=not 0 <= age <= 12)
        for task in data["tasks"]:
            import re

            item = {
                k: task[k]
                for k in (
                    "id",
                    "phase",
                    "code",
                    "has_order",
                    "active",
                    "interval_ms",
                    "backoff_ms",
                )
            }
            if not re.fullmatch(r"[a-f0-9-]{6,36}", item["id"]) or not re.fullmatch(
                "[a-z_]{1,24}", item["phase"]
            ):
                continue
            if any(
                v is not None and type(v) not in (bool, int)
                for k, v in item.items()
                if k not in ("id", "phase")
            ):
                continue
            item["advice"] = advice(item["phase"], item["code"], item["has_order"])
            result["tasks"].append(item)
    else:
        import re

        ages = []
        for path in sorted((logs / "live-control").glob("*.status.json")):
            slot = path.name.split(".")[0]
            if not re.fullmatch("[a-f0-9]{16}", slot):
                continue
            record = json.loads(path.read_text(encoding="utf8"))
            if record.get("version") != 1 or record.get("slot") != slot:
                continue
            state = record["state"]
            phase, code = state["phase"], state.get("code")
            if not re.fullmatch("[a-z_]{1,24}", phase) or (
                code is not None and type(code) is not int
            ):
                continue
            age = time.time() - path.stat().st_mtime
            ages.append(age)
            order = bool(state.get("order_id"))
            result["tasks"].append(
                {
                    "id": slot,
                    "phase": phase,
                    "code": code,
                    "has_order": order,
                    "sample_age_s": round(age, 1),
                    "stale": not 0 <= age <= 12,
                    "advice": advice(phase, code, order),
                }
            )
        if ages:
            result.update(
                sample_age_s=round(max(ages), 1),
                stale=any(not 0 <= age <= 12 for age in ages),
            )
    return result


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="btb agent")
    commands = parser.add_subparsers(dest="command", required=True)
    preview = commands.add_parser("plan")
    preview.add_argument("--tasks", type=int, required=True)
    preview.add_argument("--qps", type=float, required=True)
    preview.add_argument("--interval-ms", type=int, required=True)
    lookup = commands.add_parser("explain")
    lookup.add_argument("code", type=int)
    status = commands.add_parser("status")
    root = (
        Path(sys.executable if getattr(sys, "frozen", False) else __file__)
        .resolve()
        .parent
    )
    status.add_argument(
        "--logs",
        type=Path,
        default=Path(os.environ.get("BTB_LOG_DIR", root / "btb_logs")),
    )
    args = parser.parse_args(sys.argv[2:])
    try:
        if args.command == "plan":
            out = plan(args.tasks, args.qps, args.interval_ms)
        elif args.command == "explain":
            out = {"code": args.code, "advice": advice("", args.code)}
        else:
            out = inspect(args.logs)
    except (
        OSError,
        ValueError,
        sqlite3.Error,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
    ) as exc:
        print(
            json.dumps({"read_only": True, "error": type(exc).__name__, "stale": True})
        )
        return 2
    print(json.dumps(out, ensure_ascii=False))
    return 0
