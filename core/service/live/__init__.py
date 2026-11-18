"""실시간 자막 플레이어 서비스 하위 모듈 패키지."""

from core.service.live.manager import LivePlayerManager
from core.service.live.overlap_merger import (
    _analyze_overlap_duplicate,
    _dup_tokens_and_compact,
    _has_corrupted_spaceless_korean,
    merge_candidate_segments,
    shift_segments_by_offset,
)
from core.service.live.scheduler import (
    AdaptiveBatchScheduler,
    IntervalTracker,
    _AudioPrefetcher,
    _BatchPolicy,
    _ChunkPlan,
)
from core.service.live.speaker_manager import LiveSpeakerCoordinator
from core.service.live.state_persistence import LiveStatePersistence

__all__ = [
    "AdaptiveBatchScheduler",
    "IntervalTracker",
    "LivePlayerManager",
    "LiveSpeakerCoordinator",
    "LiveStatePersistence",
    "_AudioPrefetcher",
    "_BatchPolicy",
    "_ChunkPlan",
    "_analyze_overlap_duplicate",
    "_dup_tokens_and_compact",
    "_has_corrupted_spaceless_korean",
    "merge_candidate_segments",
    "shift_segments_by_offset",
]
