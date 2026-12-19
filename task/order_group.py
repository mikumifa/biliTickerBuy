from pathlib import Path
import hashlib
import json
from urllib.parse import urlsplit
from filelock import FileLock
from util.request.exceptions import BiliRateLimitError


class GroupStopped(RuntimeError):
    pass


class OrderGroup:
    def __init__(self, directory, name, ticket):
        buyers = sorted(
            str(x.get("personal_id") or x.get("id") or "") for x in ticket["buyer_info"]
        )
        if not buyers or not all(buyers) or not name.strip():
            raise ValueError("停止组缺少组名或购票人信息")
        key = json.dumps(
            [name.strip(), int(ticket["project_id"]), buyers], ensure_ascii=False
        )
        root = Path(directory) / "stop-groups"
        root.mkdir(parents=True, exist_ok=True)
        self.marker = root / (hashlib.sha256(key.encode()).hexdigest() + ".state")
        self.lock = FileLock(str(self.marker) + ".lock")

    def stopped(self):
        with self.lock:
            return self.marker.exists()

    def dispatch(self, send, url, **options):
        if not urlsplit(url).path.endswith("/createV2"):
            if self.stopped():
                raise GroupStopped
            response = send(url, **options)
            if urlsplit(url).path.endswith("/prepare"):
                try:
                    payload = response.json()
                    code = int(payload.get("errno", payload.get("code")))
                except (ValueError, TypeError, AttributeError):
                    return response
                if code in {100003, 100048, 100079}:
                    with self.lock:
                        self.marker.touch()
                    raise GroupStopped
            return response
        with self.lock:
            if self.stopped():
                raise GroupStopped
            # Persist uncertainty before dispatch so a killed worker cannot allow a duplicate.
            self.marker.write_text("review", encoding="utf8")
            try:
                response = send(url, **options)
                payload = response.json()
                code = int(payload.get("errno", payload.get("code")))
            except BiliRateLimitError:
                self.marker.unlink()
                raise
            except Exception as exc:
                raise GroupStopped from exc
            if code == 0 or code in {100003, 100048, 100079}:
                return response
            if code in {3, 219, 221, 100001, 100009, 100051, 900001, 900002}:
                self.marker.unlink()
                return response
            raise GroupStopped
