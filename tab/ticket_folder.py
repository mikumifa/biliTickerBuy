"""Discover local ticket files without sending their contents to the browser."""

import hashlib
import os
import re
import stat
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from interface.config import parse_task_ticket
import json


@dataclass(frozen=True)
class TicketFile:
    path: Path
    name: str
    summary: str
    digest: str


@dataclass
class TicketFolder:
    root: Path
    entries: dict[str, TicketFile]
    skipped: int

    def choices(self) -> list[tuple[str, str]]:
        labels = {}
        for key, entry in self.entries.items():
            parent = entry.path.parent
            folder = (
                str(parent.relative_to(self.root))
                if self.root.is_dir() and parent != self.root
                else entry.name
            )
            labels[key] = f"{folder}  ·  {entry.summary}"
        counts = Counter(labels.values())
        return [
            (
                label
                if counts[label] == 1
                else f"{label}  ·  {self.entries[key].path.name}",
                key,
            )
            for key, label in labels.items()
        ]

    def selected(self, path: str, keys: list[str] | None) -> list[TicketFile]:
        if local_source(path) != self.root:
            raise ValueError("路径已改变，请重新扫描场次。")
        if not keys:
            raise ValueError("请勾选要启动的场次。")
        if not set(keys).issubset(self.entries):
            raise ValueError("场次列表已更新，请重新勾选。")
        return [self.entries[key] for key in dict.fromkeys(keys)]


def local_source(path: str) -> Path:
    text = (path or "").strip().strip('"')
    if not text:
        raise ValueError("请选择文件夹或填写本机 JSON 路径。")
    return Path(text).expanduser().resolve()


def choose_directory(initial: str, single=False) -> str:
    try:
        from tkinter import TclError, Tk, filedialog
    except ImportError as exc:
        raise ValueError("本机未安装 Tk，请使用上传功能。") from exc

    try:
        window = Tk()
        try:
            window.withdraw()
            window.attributes("-topmost", True)
            if single:
                return filedialog.askopenfilename(
                    parent=window, filetypes=[("JSON", "*.json")]
                )
            directory = Path((initial or "").strip().strip('"'))
            return filedialog.askdirectory(
                parent=window,
                title="选择购票配置文件夹",
                mustexist=True,
                initialdir=str(directory) if initial and directory.is_dir() else None,
            )
        finally:
            window.destroy()
    except TclError as error:
        raise ValueError(
            "无法打开文件夹选择器，请粘贴路径并点击「扫描场次」。"
        ) from error


def ticket_summary(ticket: dict, source: Path) -> str:
    detail = " ".join(str(ticket.get("detail") or "").split())
    detail = detail.removeprefix(f"{ticket.get('username', '')}-")
    buyers = "-".join(str(item.get("name", "")) for item in ticket["buyer_info"])
    detail = detail.removesuffix(f"-{buyers}").split("【起售时间", 1)[0].rstrip(" -")
    # Generated descriptions put the project before the show date and the status after the price.
    show = re.search(r"(?:^|-)(\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}.*)", detail)
    if show:
        detail = show.group(1)
    price = re.search(r"[￥¥]\s*\d+(?:\.\d+)?", detail)
    if price:
        detail = detail[: price.end()]
    return detail or source.stem


def read_ticket(source: Path, name: str | None = None) -> tuple[TicketFile, dict]:
    text = source.read_text(encoding="utf-8-sig")
    data = parse_task_ticket(text)
    name = name or source.parent.name or source.stem
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return TicketFile(source, name, ticket_summary(data, source), digest), data


def _linked(path: Path) -> bool:
    # On Windows a directory junction can lead outside the selected tree.
    return path.is_symlink() or bool(
        getattr(path.lstat(), "st_file_attributes", 0)
        & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def scan_folder(path: str) -> TicketFolder:
    root = local_source(path)
    if root.is_file() and root.suffix.lower() == ".json":
        return TicketFolder(root, {uuid4().hex: read_ticket(root)[0]}, 0)
    if not root.is_dir():
        raise ValueError("请选择总文件夹。单份 JSON 路径可以直接启动。")
    result = TicketFolder(root, {}, 0)

    def skipped(_error):
        result.skipped += 1

    for directory, folders, files in os.walk(root, onerror=skipped):
        parent = Path(directory)
        children = []
        for folder in sorted(folders, key=str.casefold):
            try:
                if not _linked(parent / folder):
                    children.append(folder)
            except OSError as error:
                skipped(error)
        folders[:] = children
        for filename in sorted(files, key=str.casefold):
            if not filename.lower().endswith(".json"):
                continue
            source = parent / filename
            try:
                if _linked(source) or not source.is_file():
                    continue
                entry, _ = read_ticket(source)
            except (
                OSError,
                ValueError,
                TypeError,
                RecursionError,
                OverflowError,
                AttributeError,
            ):
                result.skipped += 1
                continue
            result.entries[uuid4().hex] = entry
    return result


class SelectedPath(str):
    """Path and display name, plus a snapshot for validating queued launches."""

    def __new__(cls, entry):
        item = super().__new__(cls, str(entry.path))
        item.entry = entry
        item.task_name = entry.name
        return item

    def verified(self):
        if self.entry.path.resolve() != self.entry.path or _linked(self.entry.path):
            raise ValueError("路径已改变，请重新扫描。")
        current, data = read_ticket(self.entry.path)
        if current.digest != self.entry.digest:
            raise ValueError("配置已变化，请重新扫描。")
        return json.dumps(data, ensure_ascii=False)


def selected_paths(folder, keys, uploads):
    if not keys:
        return uploads
    if uploads or not isinstance(folder, TicketFolder):
        raise ValueError("请仅保留一种文件来源，并重新确认选择。")
    items = [SelectedPath(item) for item in folder.selected(str(folder.root), keys)]
    for path in items:
        path.verified()
    return items


def picker(enabled):
    import gradio as gr

    state = gr.State()
    with gr.Row(visible=enabled):
        choose = gr.Button("选择文件夹")
        single = gr.Button("选择单个 JSON")
    choices = gr.CheckboxGroup(
        label="勾选场次",
        choices=[],
        visible=False,
        interactive=True,
        show_select_all=True,
    )

    def scan(single_file):
        if not enabled:
            raise gr.Error("本机扫描未启用")
        try:
            path = choose_directory("", single_file)
            if not path:
                return gr.skip(), gr.skip()
            folder = scan_folder(path)
            gr.Info(
                f"发现 {len(folder.entries)} 份有效配置，跳过 {folder.skipped} 份。"
            )
            return folder, gr.update(choices=folder.choices(), value=[], visible=True)
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            raise gr.Error("无法读取配置，请检查本机文件或使用上传功能。") from exc

    if enabled:
        choose.click(
            lambda: scan(False), outputs=[state, choices], api_visibility="private"
        )
        single.click(
            lambda: scan(True), outputs=[state, choices], api_visibility="private"
        )
    return state, choices
