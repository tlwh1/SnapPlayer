"""One local translation owner, with foreground work ahead of queued background work."""
from __future__ import annotations

import inspect
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Optional

from core.domain.interfaces import TranslatorInterface

LIVE = 0
BATCH = 10
BACKGROUND = 20


class WorkCancelled(RuntimeError):
    pass


class TranslationScheduler:
    """Non-preemptive priority admission. A running inference always finishes safely."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._active = False
        self._waiting: list[tuple[int, int]] = []
        self._sequence = 0
        self._completed = 0
        self._wait_ms = 0.0

    @contextmanager
    def acquire(self, priority: int = BATCH, cancel_check: Optional[Callable[[], bool]] = None):
        started = time.monotonic()
        with self._cond:
            ticket = (int(priority), self._sequence)
            self._sequence += 1
            self._waiting.append(ticket)
        try:
            while True:
                # Session cancellation may acquire its own lock. Never call it while
                # holding the scheduler lock (session snapshots also inspect us).
                if cancel_check is not None and cancel_check():
                    raise WorkCancelled("Superseded translation work")
                with self._cond:
                    if not self._active and min(self._waiting) == ticket:
                        self._waiting.remove(ticket)
                        self._active = True
                        self._wait_ms += (time.monotonic() - started) * 1000
                        break
                    self._cond.wait(timeout=0.1)
        except BaseException:
            with self._cond:
                if ticket in self._waiting:
                    self._waiting.remove(ticket)
                self._cond.notify_all()
            raise
        try:
            yield
        finally:
            with self._cond:
                self._active = False
                self._completed += 1
                self._cond.notify_all()

    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            return {"active": self._active, "waiting": len(self._waiting),
                    "foreground_waiting": sum(p == LIVE for p, _ in self._waiting),
                    "completed": self._completed, "queue_wait_ms": round(self._wait_ms, 1)}


class ScheduledTranslator(TranslatorInterface):
    def __init__(self, delegate: TranslatorInterface, scheduler: TranslationScheduler,
                 before_work: Callable[[], None]) -> None:
        self.delegate = delegate
        self.scheduler = scheduler
        self._before_work = before_work
        self.translator_id = delegate.translator_id

    def __getattr__(self, name: str):
        return getattr(self.delegate, name)

    @property
    def is_loaded(self) -> bool:
        return self.delegate.is_loaded

    def _run(self, method: str, *args, work_priority: int = BATCH,
             cancel_check: Optional[Callable[[], bool]] = None, **kwargs):
        with self.scheduler.acquire(work_priority, cancel_check):
            self._before_work()
            fn = getattr(self.delegate, method)
            params = inspect.signature(fn).parameters
            if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                kwargs = {k: v for k, v in kwargs.items() if k in params}
            return fn(*args, **kwargs)

    def translate_batch(self, texts, **kwargs):
        return self._run("translate_batch", texts, **kwargs)

    def refine_batch(self, texts, drafts, **kwargs):
        kwargs.setdefault("work_priority", BACKGROUND)
        return self._run("refine_batch", texts, drafts, **kwargs)

    def complete_chat(self, system_prompt, user_prompt, *, max_tokens=384):
        return self._run("complete_chat", system_prompt, user_prompt,
                         max_tokens=max_tokens, work_priority=BACKGROUND)

    def warmup(self):
        return self._run("warmup", work_priority=LIVE)

    def reconfigure_for_vram_headroom(self):
        if not callable(getattr(self.delegate, "reconfigure_for_vram_headroom", None)):
            return False
        return self._run("reconfigure_for_vram_headroom", work_priority=LIVE)

    def unload(self):
        with self.scheduler.acquire(LIVE):
            self.delegate.unload()
