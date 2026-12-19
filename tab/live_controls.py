import hashlib
import importlib.util
import json
import tempfile
import threading
from pathlib import Path
from uuid import uuid4
import weakref
import gradio as gr


def settings(interval, backoff):
    if (
        type(interval) is not int
        or interval < 1
        or type(backoff) is not int
        or backoff < 0
    ):
        raise ValueError("普通间隔需为正整数，429 等待需为非负整数。")
    return {"interval_ms": interval, "rate_limit_delay_ms": backoff}


def pacing_path(log):
    path = Path(log).resolve()
    key = hashlib.sha256(path.name.encode()).hexdigest()[:16]
    return path.parent / "live-control" / (key + ".pacing.json")


def write_config(log, values):
    path = pacing_path(log)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf8", dir=path.parent, delete=False
    ) as f:
        json.dump(values, f)
        tmp = Path(f.name)
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


class QueueValues:
    active = weakref.WeakValueDictionary()
    lock = threading.RLock()

    def __init__(self, files, config):
        self.tasks = {
            uuid4().hex: [p, settings(config.interval, config.rate_limit_delay_ms)]
            for p in files
        }
        with self.lock:
            for token in self.tasks:
                self.active[token] = self

    @classmethod
    def consume(cls, filename, config):
        with cls.lock:
            for token, batch in list(cls.active.items()):
                item = batch.tasks[token]
                if item[0] is filename:
                    del cls.active[token]
                    values = batch.tasks.pop(token)[1]
                    return config.with_overrides(
                        interval=values["interval_ms"],
                        rate_limit_delay_ms=values["rate_limit_delay_ms"],
                    )
        return config


def render_controls():
    from tab.log import visible_task_entries, TASK_STATUS_RUNNING

    live = importlib.util.find_spec("task.live_pacing") is not None

    def active_logs():
        if not live:
            return {}
        return {
            str(e.pid): e
            for e in visible_task_entries()
            if e.pid and e.status == TASK_STATUS_RUNNING
        }

    def refresh():
        with QueueValues.lock:
            choices = [
                ("排队 · " + Path(batch.tasks[key][0]).name + " · " + key[:6], key)
                for key, batch in list(QueueValues.active.items())
            ]
        choices.extend(
            (f"运行 · {entry.title} · {pid}", pid)
            for pid, entry in active_logs().items()
        )
        return gr.update(choices=choices, value=None)

    def show(key):
        with QueueValues.lock:
            batch = QueueValues.active.get(key)
            if batch:
                values = batch.tasks[key][1]
                return values["interval_ms"], values["rate_limit_delay_ms"]
        entry = active_logs().get(key)
        if entry:
            try:
                values = json.loads(
                    pacing_path(entry.log_file).read_text(encoding="utf8")
                )
                return values["interval_ms"], values["rate_limit_delay_ms"]
            except (OSError, ValueError, TypeError, KeyError):
                pass
        return None, None

    def apply(key, interval, backoff):
        try:
            values = settings(interval, backoff)
        except ValueError as exc:
            raise gr.Error(str(exc)) from exc
        with QueueValues.lock:
            batch = QueueValues.active.get(key)
            if batch:
                batch.tasks[key][1] = values
                gr.Info("已调整排队任务。")
                return
        entry = active_logs().get(key)
        if not entry:
            raise gr.Error("任务已结束或状态变化，请刷新后重新选择。")
        write_config(entry.log_file, values)
        gr.Info("已写入设置，下一次等待时由子进程读取。")

    with gr.Accordion("实时调参" if live else "队列调参", open=False):
        with gr.Row():
            choice = gr.Dropdown(choices=[], label="选择任务", interactive=True)
            refresh_button = gr.Button("刷新任务")
        with gr.Row():
            interval = gr.Number(label="普通间隔（毫秒）", minimum=1, precision=0)
            delay = gr.Number(label="HTTP 429 等待（毫秒）", minimum=0, precision=0)
            apply_button = gr.Button("应用间隔")
        refresh_button.click(refresh, outputs=choice)
        choice.change(show, choice, [interval, delay])
        apply_button.click(apply, [choice, interval, delay])
