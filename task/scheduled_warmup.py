"""Best-effort read-only warmup on a separate connection before a timed sale."""

from __future__ import annotations

from threading import Event, Lock, Thread

from loguru import logger

from interface.project import fetch_project_payload
from util.request.BiliRequest import BiliRequest


class ScheduledWarmup:
    """Hand a warmed connection back only once all background I/O finishes."""

    LEAD_SECONDS = 45
    MINIMUM_LEAD_SECONDS = 15

    def __init__(self, project_id: int, url: str):
        self.project_id = project_id
        self.url = url
        self._cancelled = Event()
        self._lock = Lock()
        self._attempted = False
        self._thread: Thread | None = None
        self._ready: tuple[BiliRequest, bool] | None = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        ready = self._take_result()
        if ready is not None:
            self._close_later(ready[0])

    def maybe_start(self, request: BiliRequest, remaining: int | None) -> None:
        if self._attempted or remaining is None:
            return
        if not self.MINIMUM_LEAD_SECONDS <= remaining <= self.LEAD_SECONDS:
            return
        self._attempted = True
        try:
            candidate = request.copy_for_warmup(cancelled=self._cancelled.is_set)
        except Exception as exc:
            logger.warning("跳过二次预热（{}）", type(exc).__name__)
            return
        self._thread = Thread(
            target=self._run,
            args=(candidate,),
            name="scheduled-warmup",
            daemon=True,
        )
        logger.info("剩约 {} 秒，后台开始第二次预热。", remaining)
        self._thread.start()

    def _run(self, candidate: BiliRequest) -> None:
        try:
            if self._cancelled.is_set():
                return
            detail = fetch_project_payload(candidate, self.project_id)
            if self._cancelled.is_set():
                return
            if not candidate.prewarm_h2_connection(self.url):
                return
            with self._lock:
                if not self._cancelled.is_set():
                    self._ready = (candidate, bool(detail.get("hotProject")))
                    candidate = None
            if candidate is None:
                logger.info("第二次预热完成，连接可供复用。")
        except Exception as exc:
            logger.warning("第二次预热失败（{}）", type(exc).__name__)
        finally:
            if candidate is not None:
                candidate.close()

    def _take_result(self) -> tuple[BiliRequest, bool] | None:
        with self._lock:
            self._cancelled.set()
            result, self._ready = self._ready, None
            return result

    @staticmethod
    def _close_later(request: BiliRequest) -> None:
        Thread(
            target=request.close, name="warmup-connection-cleanup", daemon=True
        ).start()

    def finish(self, request: BiliRequest) -> bool:
        ready = self._take_result()
        if ready is None:
            if self._thread is not None and self._thread.is_alive():
                logger.info("到点时二次预热尚未完成，按原连接继续。")
            return False
        candidate, hot_project = ready
        try:
            if request.reuse_warmed_connection(candidate):
                logger.info("已复用第二次预热的连接。")
        finally:
            self._close_later(candidate)
        return hot_project

    def countdown(self, request, states):
        with self:
            for state in states:
                self.maybe_start(request, state.get("countdown_seconds"))
                yield state
            self.hot_project = self.finish(request)
