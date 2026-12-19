"""Resolve a task's display name and save its named payment QR image."""

import re
import os
import tempfile
from pathlib import Path, PureWindowsPath

import qrcode


def task_name_from_path(config_path: str | Path | None) -> str:
    if not config_path:
        return "购票任务"
    path = Path(config_path).expanduser().absolute()
    return path.parent.name or path.stem or "购票任务"


def save_payment_qr(url: str, task_name: str, directory: str | Path) -> Path:
    filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", task_name)[:80].strip(" .")
    filename = filename or "付款二维码"
    reserved = (
        os.path.isreserved(filename)
        if hasattr(os.path, "isreserved")
        else PureWindowsPath(filename).is_reserved()
    )
    if reserved:
        filename = f"_{filename}"
    folder = Path(tempfile.mkdtemp(prefix="payment-", dir=directory))
    path = folder / f"{filename}.png"
    qrcode.make(url).save(path)
    return path
