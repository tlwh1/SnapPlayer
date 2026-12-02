"""다중 파일·폴더·유튜브 재생목록 일괄 큐 확장 및 순차 실행 오케스트레이션 서비스."""

from __future__ import annotations

import queue as thread_queue
import re
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from core.infra.media.youtube_resolver import (
    YouTubeResolveError,
    YouTubeResolver,
    extract_youtube_video_id,
    is_youtube_playlist_url,
    is_youtube_url,
    normalize_youtube_url,
)
from core.logger import get_logger
from core.runtime_env import wait_for_live_gpu_priority


logger = get_logger("substream.service.batch_queue")

SUPPORTED_BATCH_MEDIA_EXTS = {
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".ts", ".m4v", ".webm", ".flv",
    ".mpeg", ".mpg", ".m2ts", ".m4a", ".mp3", ".wav", ".ogg", ".aac", ".flac", ".opus",
}

_NATURAL_SORT_RE = re.compile(r"(\d+)")
_GLOBAL_QUEUE_EXEC_LOCK = threading.Lock()


def _natural_sort_key(text: str) -> list[tuple[int, Any]]:
    """EP1, EP2, EP10 순서를 사람이 읽는 숫자 기준으로 정렬하기 위한 키를 생성합니다."""
    parts = _NATURAL_SORT_RE.split(text.lower())
    return [(0, int(p)) if p.isdigit() else (1, p) for p in parts if p]


def _split_raw_sources(raw_sources: list[str] | str) -> list[str]:
    if isinstance(raw_sources, str):
        lines = [raw_sources]
    else:
        lines = list(raw_sources)
    cleaned: list[str] = []
    for raw in lines:
        for line in str(raw or "").splitlines():
            item = line.strip().strip('"').strip("'")
            if item:
                cleaned.append(item)
    return cleaned


def expand_batch_sources(
    raw_sources: list[str] | str,
    *,
    youtube_resolver: Optional[YouTubeResolver] = None,
    recursive: bool = False,
    expand_playlists: bool = True,
    skip_muxed_outputs: bool = True,
    max_items: int = 100,
) -> dict[str, Any]:
    """파일·폴더·유튜브 URL/재생목록 입력을 일괄 큐용 개별 항목 리스트로 확장합니다."""
    tokens = _split_raw_sources(raw_sources)
    expanded: list[dict[str, Any]] = []
    errors: list[str] = []
    seen_keys: set[str] = set()

    def _push_item(entry: dict[str, Any]) -> None:
        if len(expanded) >= max_items:
            return
        src = str(entry.get("source") or "").strip()
        if not src:
            return
        dedupe_key = src.lower()
        if dedupe_key in seen_keys:
            return
        seen_keys.add(dedupe_key)
        expanded.append(
            {
                "source": src,
                "title": str(entry.get("title") or Path(src).stem or src),
                "kind": str(entry.get("kind") or ("youtube" if is_youtube_url(src) else "file")),
                "duration_sec": float(entry.get("duration_sec") or 0.0),
                "playlist_title": str(entry.get("playlist_title") or ""),
            }
        )

    for token in tokens:
        if len(expanded) >= max_items:
            break

        if expand_playlists and is_youtube_playlist_url(token):
            if youtube_resolver is not None:
                try:
                    plist_items = youtube_resolver.expand_playlist(token, max_items=max_items - len(expanded))
                    for item in plist_items:
                        _push_item(item)
                    continue
                except YouTubeResolveError as exc:
                    errors.append(f"{token}: {exc}")
                    # 단일 video_id가 함께 포함된 경우 단일 영상으로 폴백 시도
                    vid = extract_youtube_video_id(token)
                    if vid:
                        _push_item(
                            {
                                "source": f"https://www.youtube.com/watch?v={vid}",
                                "title": f"YouTube ({vid})",
                                "kind": "youtube",
                            }
                        )
                    continue

        if is_youtube_url(token):
            norm_url = normalize_youtube_url(token)
            vid = extract_youtube_video_id(norm_url) or norm_url
            _push_item({"source": norm_url, "title": f"YouTube ({vid})", "kind": "youtube"})
            continue

        candidate = Path(token)
        if candidate.is_dir():
            iterator = candidate.rglob("*") if recursive else candidate.iterdir()
            files = [
                p for p in iterator
                if p.is_file()
                and p.suffix.lower() in SUPPORTED_BATCH_MEDIA_EXTS
                and (not skip_muxed_outputs or not p.stem.lower().endswith("_sub"))
            ]
            files.sort(key=lambda p: _natural_sort_key(str(p.relative_to(candidate))))
            if not files:
                errors.append(f"폴더 내 지원되는 영상 파일이 없습니다: {candidate}")
            for file_path in files:
                _push_item({"source": str(file_path.resolve()), "title": file_path.stem, "kind": "file"})
            continue

        if candidate.is_file():
            resolved_path = candidate.resolve()
            _push_item({"source": str(resolved_path), "title": resolved_path.stem, "kind": "file"})
            continue

        errors.append(f"경로 또는 URL을 찾을 수 없습니다: {token}")

    return {"items": expanded, "errors": errors, "total": len(expanded)}


@dataclass
class BatchQueueItem:
    """일괄 대기 큐에 등록된 개별 미디어 항목."""

    item_id: str
    source: str
    title: str
    kind: str = "file"  # file | youtube
    duration_sec: float = 0.0
    status: str = "queued"  # queued | running | completed | failed | cancelled
    job_id: Optional[str] = None
    percent: float = 0.0
    stage: str = "queued"
    message: str = "대기 중"
    error: Optional[str] = None
    output_files: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """직렬화용 딕셔너리를 반환합니다."""
        return {
            "item_id": self.item_id,
            "source": self.source,
            "title": self.title,
            "kind": self.kind,
            "duration_sec": self.duration_sec,
            "status": self.status,
            "job_id": self.job_id,
            "percent": round(self.percent, 2),
            "stage": self.stage,
            "message": self.message,
            "error": self.error,
            "output_files": dict(self.output_files),
        }


@dataclass
class BatchQueueState:
    """순차 일괄 큐 상태 및 SSE 구독자 허브."""

    queue_id: str
    payload_template: dict[str, Any]
    items: list[BatchQueueItem] = field(default_factory=list)
    status: str = "queued"  # queued | running | completed | partial_failed | cancelled
    cancel_requested: bool = False
    active_item_id: Optional[str] = None
    worker: Optional[threading.Thread] = None
    worker_gen: int = 0
    subscribers: list[thread_queue.Queue[Optional[dict[str, Any]]]] = field(default_factory=list)
    lock: threading.RLock = field(default_factory=threading.RLock)

    def snapshot(self) -> dict[str, Any]:
        """현재 큐 전체 스냅샷 딕셔너리를 생성합니다."""
        with self.lock:
            total = len(self.items)
            completed = sum(1 for it in self.items if it.status == "completed")
            failed = sum(1 for it in self.items if it.status == "failed")
            cancelled = sum(1 for it in self.items if it.status == "cancelled")
            queued = sum(1 for it in self.items if it.status == "queued")
            running = sum(1 for it in self.items if it.status == "running")
            overall_pct = 0.0
            if total > 0:
                acc = sum(
                    100.0 if it.status in {"completed", "failed", "cancelled"} else max(0.0, min(100.0, it.percent))
                    for it in self.items
                )
                overall_pct = round(acc / total, 2)
            return {
                "queue_id": self.queue_id,
                "status": self.status,
                "cancel_requested": self.cancel_requested,
                "active_item_id": self.active_item_id,
                "total": total,
                "completed": completed,
                "failed": failed,
                "cancelled": cancelled,
                "queued": queued,
                "running": running,
                "overall_percent": overall_pct,
                "items": [it.to_dict() for it in self.items],
            }

    def publish(self) -> None:
        with self.lock:
            snap = self.snapshot()
            for sub in list(self.subscribers):
                sub.put(snap)

    def close_subscribers(self) -> None:
        with self.lock:
            for sub in list(self.subscribers):
                sub.put(None)

    def add_subscriber(self) -> thread_queue.Queue[Optional[dict[str, Any]]]:
        q: thread_queue.Queue[Optional[dict[str, Any]]] = thread_queue.Queue()
        with self.lock:
            snap = self.snapshot()
            q.put(snap)
            if self.status in {"completed", "partial_failed", "cancelled"}:
                q.put(None)
            self.subscribers.append(q)
        return q


class BatchQueueManager:
    """FIFO 순차 실행 기반 다중 파일·재생목록 일괄 큐 관리자."""

    def __init__(self, *, max_retained_queues: int = 8) -> None:
        self._max_retained = max(2, int(max_retained_queues))
        self._queues: dict[str, BatchQueueState] = {}
        self._lock = threading.Lock()

    def _prune_locked(self) -> None:
        newest_id = next(reversed(self._queues), None)
        for qid, qstate in list(self._queues.items()):
            if len(self._queues) <= self._max_retained:
                break
            if qid == newest_id:
                continue
            with qstate.lock:
                done = qstate.status in {"completed", "partial_failed", "cancelled"} and not qstate.subscribers
            if done:
                del self._queues[qid]

    def get_queue(self, queue_id: str) -> Optional[BatchQueueState]:
        with self._lock:
            return self._queues.get(queue_id)

    def close_all_subscribers(self) -> None:
        """서버 종료 시 대기 중인 모든 일괄 큐 SSE 구독자를 즉시 깨웁니다."""
        with self._lock:
            queues = list(self._queues.values())
        for qstate in queues:
            qstate.close_subscribers()

    def list_queues(self) -> list[dict[str, Any]]:
        with self._lock:
            queues = list(self._queues.values())
        return [q.snapshot() for q in reversed(queues)]

    def create_queue(
        self,
        raw_items: list[dict[str, Any]],
        *,
        payload_template: dict[str, Any],
        runner_fn: Callable[[BatchQueueState, BatchQueueItem, dict[str, Any]], None],
    ) -> BatchQueueState:
        if not raw_items:
            raise ValueError("큐에 추가할 유효한 영상 항목이 없습니다.")

        queue_id = uuid.uuid4().hex[:12]
        items = [
            BatchQueueItem(
                item_id=uuid.uuid4().hex[:8],
                source=str(raw["source"]),
                title=str(raw.get("title") or Path(str(raw["source"])).stem or raw["source"]),
                kind=str(raw.get("kind") or ("youtube" if is_youtube_url(str(raw["source"])) else "file")),
                duration_sec=float(raw.get("duration_sec") or 0.0),
            )
            for raw in raw_items
            if str(raw.get("source") or "").strip()
        ]
        if not items:
            raise ValueError("큐에 추가할 유효한 영상 항목이 없습니다.")

        qstate = BatchQueueState(
            queue_id=queue_id,
            payload_template=dict(payload_template),
            items=items,
            status="queued",
        )
        with self._lock:
            self._queues[queue_id] = qstate
            self._prune_locked()

        self._ensure_worker_running(qstate, runner_fn)
        return qstate

    def append_items(
        self,
        queue_id: str,
        raw_items: list[dict[str, Any]],
        *,
        runner_fn: Callable[[BatchQueueState, BatchQueueItem, dict[str, Any]], None],
    ) -> BatchQueueState:
        qstate = self.get_queue(queue_id)
        if qstate is None:
            raise KeyError(f"큐를 찾을 수 없습니다: {queue_id}")

        added = 0
        with qstate.lock:
            qstate.cancel_requested = False
            for raw in raw_items:
                src = str(raw.get("source") or "").strip()
                if not src:
                    continue
                qstate.items.append(
                    BatchQueueItem(
                        item_id=uuid.uuid4().hex[:8],
                        source=src,
                        title=str(raw.get("title") or Path(src).stem or src),
                        kind=str(raw.get("kind") or ("youtube" if is_youtube_url(src) else "file")),
                        duration_sec=float(raw.get("duration_sec") or 0.0),
                    )
                )
                added += 1
            if added > 0 and qstate.status in {"completed", "partial_failed", "cancelled"}:
                qstate.status = "queued"
        if added > 0:
            qstate.publish()
            self._ensure_worker_running(qstate, runner_fn)
        return qstate

    def retry_failed(
        self,
        queue_id: str,
        *,
        runner_fn: Callable[[BatchQueueState, BatchQueueItem, dict[str, Any]], None],
    ) -> BatchQueueState:
        qstate = self.get_queue(queue_id)
        if qstate is None:
            raise KeyError(f"큐를 찾을 수 없습니다: {queue_id}")

        retried = 0
        with qstate.lock:
            qstate.cancel_requested = False
            for it in qstate.items:
                if it.status in {"failed", "cancelled"}:
                    it.status = "queued"
                    it.percent = 0.0
                    it.stage = "queued"
                    it.message = "재시도 대기 중"
                    it.error = None
                    retried += 1
            if retried > 0 and qstate.status in {"completed", "partial_failed", "cancelled"}:
                qstate.status = "queued"
        if retried > 0:
            qstate.publish()
            self._ensure_worker_running(qstate, runner_fn)
        return qstate

    def cancel_queue(
        self,
        queue_id: str,
        *,
        active_job_canceller: Optional[Callable[[str], None]] = None,
    ) -> BatchQueueState:
        qstate = self.get_queue(queue_id)
        if qstate is None:
            raise KeyError(f"큐를 찾을 수 없습니다: {queue_id}")

        active_job_id: Optional[str] = None
        with qstate.lock:
            qstate.cancel_requested = True
            for it in qstate.items:
                if it.status == "queued":
                    it.status = "cancelled"
                    it.stage = "cancelled"
                    it.message = "사용자 취소"
                elif it.status == "running" and it.job_id:
                    active_job_id = it.job_id
        if active_job_id and active_job_canceller is not None:
            active_job_canceller(active_job_id)
        qstate.publish()
        return qstate

    def cancel_all(self, *, active_job_canceller: Optional[Callable[[str], None]] = None) -> None:
        with self._lock:
            qids = list(self._queues.keys())
        for qid in qids:
            try:
                self.cancel_queue(qid, active_job_canceller=active_job_canceller)
            except Exception:
                pass

    def _ensure_worker_running(
        self,
        qstate: BatchQueueState,
        runner_fn: Callable[[BatchQueueState, BatchQueueItem, dict[str, Any]], None],
    ) -> None:
        with qstate.lock:
            if qstate.worker is not None and qstate.worker.is_alive():
                return
            qstate.worker_gen += 1
            worker_gen = qstate.worker_gen
            t = threading.Thread(
                target=self._run_queue_loop,
                args=(qstate, runner_fn, worker_gen),
                daemon=True,
                name=f"batch-queue-{qstate.queue_id}",
            )
            qstate.worker = t
            t.start()

    def _run_queue_loop(
        self,
        qstate: BatchQueueState,
        runner_fn: Callable[[BatchQueueState, BatchQueueItem, dict[str, Any]], None],
        worker_gen: int = 0,
    ) -> None:
        cur_thread = threading.current_thread()
        try:
            with _GLOBAL_QUEUE_EXEC_LOCK:
                with qstate.lock:
                    qstate.status = "running"
                qstate.publish()

                while True:
                    next_item: Optional[BatchQueueItem] = None
                    should_finish = False
                    with qstate.lock:
                        if qstate.cancel_requested:
                            for it in qstate.items:
                                if it.status == "queued":
                                    it.status = "cancelled"
                                    it.stage = "cancelled"
                                    it.message = "사용자 취소"
                            should_finish = True
                        else:
                            for it in qstate.items:
                                if it.status == "queued":
                                    next_item = it
                                    it.status = "running"
                                    it.stage = "starting"
                                    it.percent = 0.0
                                    it.message = "작업 준비 중..."
                                    it.error = None
                                    qstate.active_item_id = it.item_id
                                    break
                            if next_item is None:
                                should_finish = True

                        if should_finish:
                            has_cancel = any(it.status == "cancelled" for it in qstate.items)
                            has_fail = any(it.status == "failed" for it in qstate.items)
                            has_done = any(it.status == "completed" for it in qstate.items)
                            if qstate.cancel_requested and not has_done and not has_fail:
                                qstate.status = "cancelled"
                            elif has_fail or (has_cancel and has_done):
                                qstate.status = "partial_failed"
                            elif has_cancel:
                                qstate.status = "cancelled"
                            else:
                                qstate.status = "completed"
                            if qstate.worker is cur_thread:
                                qstate.worker = None
                            break

                    qstate.publish()
                    wait_for_live_gpu_priority(
                        max_wait_sec=1.5,
                        cancel_check=lambda: qstate.cancel_requested,
                    )
                    try:
                        runner_fn(qstate, next_item, dict(qstate.payload_template))
                    except Exception as exc:
                        logger.exception("일괄 큐 항목 실행 실패: queue=%s, source=%s", qstate.queue_id, next_item.source)
                        with qstate.lock:
                            if next_item.status == "running":
                                next_item.status = "failed"
                                next_item.stage = "failed"
                                next_item.error = str(exc)
                                next_item.message = f"오류: {exc}"
                    finally:
                        with qstate.lock:
                            if qstate.active_item_id == next_item.item_id:
                                qstate.active_item_id = None
                        qstate.publish()

                with qstate.lock:
                    has_pending = any(it.status in {"queued", "running"} for it in qstate.items)
                    if (
                        qstate.worker is None
                        and qstate.worker_gen == worker_gen
                        and not has_pending
                        and qstate.status in {"completed", "partial_failed", "cancelled"}
                    ):
                        # 스냅샷 발행과 기존 구독자 종료를 동일 락 안에서 원자 처리해
                        # 종료 직후 append_items()/add_subscriber()가 연 새 SSE를 닫지 않도록 함
                        qstate.publish()
                        qstate.close_subscribers()
        finally:
            with qstate.lock:
                if qstate.worker is cur_thread:
                    qstate.worker = None
