import hashlib
import threading
from pathlib import Path


class PendingQueue:
    def __init__(self):
        self.lock = threading.RLock()
        self.generation = 0
        self.reserved = set()

    def reserve(self, paths):
        entries = [(p, hashlib.sha256(Path(p).read_bytes()).digest()) for p in paths]
        keys = {digest for _, digest in entries}
        with self.lock:
            if len(entries) != len(keys) or self.reserved.intersection(keys):
                raise ValueError("配置重复、正在运行或已在队列中。")
            self.reserved.update(keys)
            return self.generation, entries

    def launch(self, generation, entry, start):
        path, digest = entry
        with self.lock:
            if generation != self.generation:
                return None
            if hashlib.sha256(Path(path).read_bytes()).digest() != digest:
                raise ValueError("排队期间配置发生变化，请重新确认。")
            return start(path)

    def finish(self, generation, entry):
        with self.lock:
            if generation == self.generation:
                self.reserved.discard(entry[1])

    def cancel(self):
        with self.lock:
            self.generation += 1
            self.reserved.clear()


queue = PendingQueue()
