"""실시간 스트리밍 자막 플레이어 · 기존 자막 고속 경로 · 세션 수명주기 테스트."""

from __future__ import annotations

# ══════════════════════════════════════════════════════════════════════════════
# [test_live_player_service.py]
# ══════════════════════════════════════════════════════════════════════════════

import threading
import time
from pathlib import Path
from typing import Callable, Iterator, Optional

import pytest

from config import AppSettings
from core.domain.interfaces import AsrEngineInterface, AudioExtractorInterface, TranslatorInterface
from core.domain.models import (
    AsrSegment,
    LivePlayerOptions,
    LiveSessionStatus,
    MediaInfo,
    PipelineOptions,
    SubtitleSegment,
)
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.service.live_player_service import (
    AdaptiveBatchScheduler,
    IntervalTracker,
    LivePlayerManager,
    LivePlayerSession,
)


class MockLongAudioExtractor(AudioExtractorInterface):
    def __init__(self, duration_sec: float = 600.0) -> None:
        self.duration_sec = duration_sec
        self.extracted_ranges: list[tuple[float, float]] = []

    def probe(self, media_path: Path) -> MediaInfo:
        return MediaInfo(
            path=media_path,
            duration_sec=self.duration_sec,
            has_audio=True,
            audio_codec="aac",
            video_codec="h264",
        )

    def extract_wav(
        self,
        media_path: Path,
        output_wav_path: Path,
        *,
        sample_rate: int = 16000,
        audio_filter: Optional[str] = None,
        start_sec: Optional[float] = None,
        duration_sec: Optional[float] = None,
    ) -> Path:
        s = float(start_sec or 0.0)
        d = float(duration_sec or 10.0)
        self.extracted_ranges.append((s, s + d))
        output_wav_path.parent.mkdir(parents=True, exist_ok=True)
        # 파일명에 extract 범위 정보를 기록해 Mock ASR이 청크 길이에 맞게 대사를 방출할 수 있게 함
        output_wav_path.write_text(f"{s:.2f},{d:.2f}", encoding="utf-8")
        return output_wav_path


class MockChunkAsrEngine(AsrEngineInterface):
    engine_id = "mock_chunk_asr"

    def transcribe_stream(
        self,
        audio_path: Path,
        options: PipelineOptions,
        *,
        on_detected_language: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Iterator[AsrSegment]:
        if on_detected_language:
            on_detected_language("ja", 0.99)
        raw = audio_path.read_text(encoding="utf-8")
        base_start, dur = [float(x) for x in raw.split(",")]

        # 2초 간격으로 최대 8~10문장을 방출해 2->4->8 배치 전환 테스트를 가능하게 함
        cursor = 0.2
        idx = 1
        while cursor + 1.2 < dur:
            if cancel_check and cancel_check():
                return
            abs_pos = round(base_start + cursor, 1)
            yield AsrSegment(
                index=idx,
                start_sec=cursor,
                end_sec=cursor + 1.2,
                text=f"テスト文_{abs_pos}s",
                language="ja",
            )
            cursor += 2.2
            idx += 1
            time.sleep(0.002)


class MockAsrRegistry:
    def __init__(self, engine: AsrEngineInterface) -> None:
        self.engine = engine

    def get_engine(self, backend_id: str) -> AsrEngineInterface:
        return self.engine


class BatchRecordingTranslator(TranslatorInterface):
    translator_id = "recording_translator"

    def __init__(self) -> None:
        self.batch_sizes: list[int] = []
        self.lock = threading.Lock()

    def translate_batch(
        self,
        texts: list[str],
        *,
        source_lang: str,
        target_lang: str,
        context_before: Optional[list[str]] = None,
    ) -> list[str]:
        with self.lock:
            self.batch_sizes.append(len(texts))
        return [f"번역({t})" for t in texts]


class MockTranslatorRegistry:
    def __init__(self, translator: TranslatorInterface) -> None:
        self.translator = translator

    def get_translator(self, options: PipelineOptions) -> TranslatorInterface:
        return self.translator


def _wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_adaptive_batch_scheduler_progression_and_reset() -> None:
    sched = AdaptiveBatchScheduler([2, 4, 8])
    assert sched.current_target() == 2
    assert sched.advance() == 4
    assert sched.advance() == 8
    assert sched.advance() == 8
    sched.reset()
    assert sched.current_target() == 2


def test_live_merge_keeps_audio_boundaries_without_duration_heuristics(tmp_path: Path) -> None:
    session = LivePlayerSession(
        "sync", LivePlayerOptions(video_path=tmp_path / "unused.mp4"), AppSettings(),
        None, None, None, None,
    )
    candidates = [
        SubtitleSegment(1, 10.12, 10.38, "Yes.", "네."),
        SubtitleSegment(2, 17.26, 25.96, "A longer source phrase.", "조금 더 긴 대사예요."),
    ]
    with session._cond:
        output = session._merge_and_collect_new_locked(candidates)
    assert [(s.start_sec, s.end_sec) for s in output] == [(10.12, 10.38), (17.26, 25.96)]


def test_interval_tracker_merges_and_finds_gaps() -> None:
    tracker = IntervalTracker()
    tracker.add(0.0, 20.0)
    tracker.add(20.0, 50.0)
    tracker.add(120.0, 150.0)

    assert tracker.as_tuples() == [(0.0, 50.0), (120.0, 150.0)]
    assert tracker.is_covered(15.0) is True
    assert tracker.is_covered(60.0) is False
    assert tracker.buffered_ahead(10.0) == 40.0
    assert tracker.next_uncovered_from(0.0, 200.0) == (50.0, 120.0)
    assert tracker.next_uncovered_from(0.0, 45.0) is None
    assert tracker.next_uncovered_from(125.0, 200.0) == (150.0, 200.0)

    tracker.add(50.125, 60.0)
    assert tracker.next_uncovered_from(50.0, 200.0) == (50.0, 50.125)
    assert tracker.next_uncovered_from(50.0, 200.0, min_gap_sec=0.25) == (60.0, 120.0)
    assert tracker.next_uncovered_from(50.0, 59.0, min_gap_sec=0.25) is None


def test_out_of_order_translation_does_not_cover_missing_cues_or_reorder_context(tmp_path: Path) -> None:
    video = tmp_path / "parallel.mp4"
    video.write_bytes(b"fixture")
    settings = AppSettings(_env_file=None, temp_dir=tmp_path / "temp", cache_db_path=tmp_path / "cache.db",
                           session_state_db_path=tmp_path / "states.db")
    observed_contexts = []
    partial_coverage = []

    class OutOfOrderTranslator(TranslatorInterface):
        translator_id = "out_of_order"

        def translate_batch(self, texts, *, context_before=None, on_group_translated=None, **kwargs):
            observed_contexts.append(list(context_before or []))
            translated = [f"번역({text})" for text in texts]
            if on_group_translated:
                for i in reversed(range(len(texts))):
                    on_group_translated([i], [translated[i]])
                    if len(observed_contexts) == 1:
                        with session._cond:
                            partial_coverage.append(session._intervals.is_covered(0.2))
            return translated

    manager = LivePlayerManager(settings, audio_extractor=MockLongAudioExtractor(20),
                               asr_registry=MockAsrRegistry(MockChunkAsrEngine()),
                               translator_registry=MockTranslatorRegistry(OutOfOrderTranslator()),
                               cache_repo=SqliteTranslationCache(settings.cache_db_path))
    session = manager.create_session(LivePlayerOptions(video_path=video, buffer_mode="full", lookahead_sec=0,
                                      first_chunk_sec=18, chunk_sec=20, batch_schedule=[2, 2],
                                      use_saved_state=False, use_translation_cache=False), auto_start=False)
    session.start()
    try:
        assert _wait_until(lambda: session.status == LiveSessionStatus.COMPLETED)
        assert partial_coverage == [False, False]
        assert len(observed_contexts) >= 2
        assert "0.2s" in observed_contexts[1][0]
        assert "2.4s" in observed_contexts[1][1]
        assert session._intervals.is_covered(0.2)
    finally:
        manager.stop_session(session.session_id)


def test_live_player_adaptive_batches_bounded_lookahead_and_seek_skip(tmp_path: Path) -> None:
    video = tmp_path / "long_mock.mp4"
    video.write_bytes(b"fake")

    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()

    extractor = MockLongAudioExtractor(duration_sec=600.0)
    translator = BatchRecordingTranslator()
    manager = LivePlayerManager(
        settings,
        audio_extractor=extractor,
        asr_registry=MockAsrRegistry(MockChunkAsrEngine()),  # type: ignore[arg-type]
        translator_registry=MockTranslatorRegistry(translator),  # type: ignore[arg-type]
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    options = LivePlayerOptions(
        video_path=video,
        lookahead_sec=60.0,
        first_chunk_sec=18.0,
        chunk_sec=24.0,
        chunk_overlap_sec=0.0,
        batch_schedule=[2, 4, 8],
        use_translation_cache=False,
    )
    session = manager.create_session(options, auto_start=False)
    _, evt_q = session.subscribe_with_snapshot()

    try:
        session.start()
        # 1) 0초부터 lookahead(60초)까지만 선행 작업 후 자동 대기(PAUSED_LOOKAHEAD) 전환 확인
        assert _wait_until(lambda: session.status == LiveSessionStatus.PAUSED_LOOKAHEAD)
        phases: set[str] = set()
        while not evt_q.empty():
            ev = evt_q.get_nowait()
            if ev and ev.get("type") == "work_progress":
                phases.add(ev["phase"])
        session.unsubscribe(evt_q)
        assert {"probe", "extract", "asr", "translate"}.issubset(phases)

        snap, q = session.subscribe_with_snapshot()
        session.unsubscribe(q)
        assert snap["buffered_ahead_sec"] >= 59.0
        assert all(iv["end_sec"] <= 60.5 for iv in snap["covered_intervals"])

        # 2) 초반 배치 스케줄 검증: 첫 배치 2문장 -> 다음 4문장 -> 이후 최대 8문장 배치 확인
        assert translator.batch_sizes[0] == 2
        assert translator.batch_sizes[1] == 4
        assert 8 in translator.batch_sizes

        # 2-b) 하트비트 재생 진행 시 선행 버퍼가 추가 전진하는지 확인 (30초 재생 -> 90초까지 선행)
        session.heartbeat(30.0)
        assert _wait_until(
            lambda: any(iv["end_sec"] >= 89.0 for iv in session._intervals.to_list())
            and session.status == LiveSessionStatus.PAUSED_LOOKAHEAD
        )

        # 3) 스킵(320초 지점 점프) 시 미처리 구간 우선 분석 및 배치 스케줄 2문장 리셋 검증
        prev_batch_count = len(translator.batch_sizes)
        ack = session.seek(320.0)
        assert ack["preempted"] is True
        assert ack["batch_target"] == 2

        assert _wait_until(
            lambda: any(
                iv["start_sec"] <= 320.0 < iv["end_sec"] for iv in session._intervals.to_list()
            )
            and session.status == LiveSessionStatus.PAUSED_LOOKAHEAD
        )
        # 스킵 직후 새 에포크의 첫 배치도 2문장이어야 함
        assert translator.batch_sizes[prev_batch_count] == 2

        # 4) 이미 처리된 구간(예: 10초)으로 되돌아가면 불필요한 preemption 없이 재생 유지
        back_ack = session.seek(10.0)
        assert back_ack["already_covered"] is True
        assert back_ack["preempted"] is False

        # 5) .smi 내보내기 검증
        saved = manager.export_session_subtitles(session.session_id, formats=["smi"])
        assert saved["smi"].exists()
        assert "<SAMI>" in saved["smi"].read_text(encoding="utf-8")
    finally:
        manager.stop_session(session.session_id)


def test_merge_and_collect_clamps_stretched_duration_and_clips_overlaps(tmp_path: Path) -> None:
    video = tmp_path / "dummy.mp4"
    video.write_bytes(b"fake")

    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()

    extractor = MockLongAudioExtractor(duration_sec=120.0)
    translator = BatchRecordingTranslator()
    session = LivePlayerSession(
        session_id="test_clamp",
        options=LivePlayerOptions(video_path=video),
        settings=settings,
        audio_extractor=extractor,
        asr_registry=MockAsrRegistry(MockChunkAsrEngine()),  # type: ignore[arg-type]
        translator_registry=MockTranslatorRegistry(translator),  # type: ignore[arg-type]
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    candidates = [
        # 0.01초짜리 플래시 노이즈 세그먼트는 필터링
        SubtitleSegment(
            index=1,
            start_sec=10.0,
            end_sec=10.01,
            source_text="あ",
            translated_text="아",
        ),
        # 24초->39초(15초)로 비정상 연장된 짧은 대사는 최대 길이 상한 적용
        SubtitleSegment(
            index=2,
            start_sec=24.0,
            end_sec=39.0,
            source_text="お会いしてます?",
            translated_text="만나고 있어요?",
        ),
        # 직전 클램핑된 구간 말미와 겹치는 후속 세그먼트는 겹치지 않게 클리핑
        SubtitleSegment(
            index=3,
            start_sec=27.5,
            end_sec=29.2,
            source_text="はい、そうです",
            translated_text="네, 맞아요",
        ),
    ]

    with session._cond:
        added = session._merge_and_collect_new_locked(candidates)

    assert len(added) == 2
    first, second = added
    assert first.start_sec == 24.0
    assert first.end_sec <= 27.5 - 0.02 + 1e-6
    assert (first.end_sec - first.start_sec) <= 6.5
    assert second.start_sec == 27.5
    assert second.end_sec >= 29.0
    assert first.end_sec < second.start_sec


def test_interval_tracker_covered_span_in_range() -> None:
    tracker = IntervalTracker()
    tracker.add(10.0, 25.0)
    tracker.add(40.0, 70.0)
    assert tracker.covered_span_in_range(0.0, 50.0) == 25.0
    assert tracker.covered_span_in_range(15.0, 45.0) == 15.0
    assert tracker.covered_span_in_range(26.0, 39.0) == 0.0


def test_work_progress_is_monotonic_and_hysteresis_blocks_micro_chunks(tmp_path: Path) -> None:
    video = tmp_path / "long_mock_hyst.mp4"
    video.write_bytes(b"fake")

    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()

    extractor = MockLongAudioExtractor(duration_sec=600.0)
    translator = BatchRecordingTranslator()
    manager = LivePlayerManager(
        settings,
        audio_extractor=extractor,
        asr_registry=MockAsrRegistry(MockChunkAsrEngine()),  # type: ignore[arg-type]
        translator_registry=MockTranslatorRegistry(translator),  # type: ignore[arg-type]
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    options = LivePlayerOptions(
        video_path=video,
        lookahead_sec=60.0,
        first_chunk_sec=18.0,
        chunk_sec=24.0,
        chunk_overlap_sec=0.0,
        batch_schedule=[2, 4, 8],
        use_translation_cache=False,
    )
    session = manager.create_session(options)
    _, evt_q = session.subscribe_with_snapshot()

    try:
        assert _wait_until(lambda: session.status == LiveSessionStatus.PAUSED_LOOKAHEAD)

        percents: list[int] = []
        buffer_percents: list[int] = []
        while not evt_q.empty():
            ev = evt_q.get_nowait()
            if not ev:
                continue
            if ev.get("type") == "work_progress":
                percents.append(int(ev["percent"]))
            elif ev.get("type") == "buffer_progress":
                buffer_percents.append(int(ev["percent"]))
                percents.append(int(ev["percent"]))
        session.unsubscribe(evt_q)

        # 2->4->8 배치 전환 및 청크 경계에서도 전체 진행률(%)이 역행(감소)하지 않아야 함
        assert len(percents) >= 4
        assert percents == sorted(percents)
        assert buffer_percents[-1] == 100

        # PAUSED_LOOKAHEAD 상태에서 2초 재생(임계값 12초 미만) 시 1~2초짜리 마이크로 청크 재가동 금지
        extract_count_before = len(extractor.extracted_ranges)
        hb = session.heartbeat(2.0)
        assert hb["status"] == LiveSessionStatus.PAUSED_LOOKAHEAD.value
        assert hb["buffer_percent"] >= 95
        time.sleep(0.15)
        assert len(extractor.extracted_ranges) == extract_count_before
        assert session.status == LiveSessionStatus.PAUSED_LOOKAHEAD
    finally:
        manager.stop_session(session.session_id)


@pytest.mark.parametrize(("playback_handoff", "first_chunk_sec"), [(False, 20.0), (True, 8.0)])
def test_full_buffer_mode_prioritizes_forward_then_backfills_and_completes(
    tmp_path: Path, playback_handoff: bool, first_chunk_sec: float,
) -> None:
    video = tmp_path / "full_mode_mock.mp4"
    video.write_bytes(b"fake")

    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()

    extractor = MockLongAudioExtractor(duration_sec=120.0)
    translator = BatchRecordingTranslator()
    manager = LivePlayerManager(
        settings,
        audio_extractor=extractor,
        asr_registry=MockAsrRegistry(MockChunkAsrEngine()),  # type: ignore[arg-type]
        translator_registry=MockTranslatorRegistry(translator),  # type: ignore[arg-type]
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    # 중간(60초) 위치에서 Full 모드로 시작 -> 전방(60~120초) 우선 후, 앞부분(0~60초) 자동 백필 및 COMPLETED 전환 검증
    options = LivePlayerOptions(
        video_path=video,
        start_sec=60.0,
        playback_handoff=playback_handoff,
        buffer_mode="full",
        lookahead_sec=0.0,
        first_chunk_sec=first_chunk_sec,
        chunk_sec=30.0,
        chunk_overlap_sec=0.0,
        batch_schedule=[2, 4, 8],
        use_translation_cache=False,
    )
    session = manager.create_session(options)
    snapshot, evt_q = session.subscribe_with_snapshot()

    try:
        assert _wait_until(lambda: session.status == LiveSessionStatus.COMPLETED, timeout=8.0)

        completed_events = []
        if snapshot.get("status") == "completed":
            completed_events.append(snapshot)
        while not evt_q.empty():
            ev = evt_q.get_nowait()
            if ev and ev.get("type") == "status" and ev.get("status") == "completed":
                completed_events.append(ev)
        session.unsubscribe(evt_q)

        assert len(completed_events) >= 1
        assert completed_events[-1]["buffer_percent"] == 100
        assert completed_events[-1]["buffer_mode"] == "full"

        # 첫 추출은 반드시 60초(전방)부터 시작하고, 나중 추출은 0초(백필)를 채워 전체 [0, 120] 완성해야 함
        assert extractor.extracted_ranges[0] == (60.0, 60.0 + first_chunk_sec)
        assert any(s < 1.0 for s, _e in extractor.extracted_ranges)
        assert session._intervals.as_tuples() == [(0.0, 120.0)]
    finally:
        manager.stop_session(session.session_id)


def test_smart_batch_scheduler_policies_and_flush_triggers() -> None:
    scheduler = AdaptiveBatchScheduler()

    # 1) 초기 단계: 초저지연 2문장
    p0 = scheduler.select_policy(effective_ahead_sec=0.0, is_paused=False, is_backfill=False)
    assert p0.target_count == 2
    assert "초저지연" in p0.label

    scheduler.advance()  # stage 1
    scheduler.advance()  # stage 2

    # 2) 버퍼 고갈 직전(< 8초): 자동으로 긴급 추격 2문장 축소
    p_urgent = scheduler.select_policy(effective_ahead_sec=5.0, is_paused=False, is_backfill=False)
    assert p_urgent.target_count == 2
    assert "긴급" in p_urgent.label

    # 3) 일반 여유(20~59초): 표준 8문장 / 일시정지 or 백필 or 60초 이상 여유: 고속 12문장
    p_std = scheduler.select_policy(effective_ahead_sec=30.0, is_paused=False, is_backfill=False)
    assert p_std.target_count == 8
    p_paused = scheduler.select_policy(effective_ahead_sec=5.0, is_paused=True, is_backfill=False)
    assert p_paused.target_count == 12
    assert "고속" in p_paused.label
    p_backfill = scheduler.select_policy(effective_ahead_sec=0.0, is_paused=False, is_backfill=True)
    assert p_backfill.target_count == 12

    # 4) 다중 시그널 플러시: 글자수 상한 / 재생 근접 / 대기 상한
    flush_chars, _, reason_chars = scheduler.should_flush(
        pending_count=2,
        total_chars=360,
        wait_elapsed_sec=0.5,
        first_start_sec=50.0,
        playback_sec=20.0,
        effective_ahead_sec=30.0,
        is_paused=False,
        is_backfill=False,
    )
    assert flush_chars is True
    assert reason_chars == "chars"

    flush_prox, _, reason_prox = scheduler.should_flush(
        pending_count=2,
        total_chars=30,
        wait_elapsed_sec=0.5,
        first_start_sec=22.0,
        playback_sec=20.0,
        effective_ahead_sec=30.0,
        is_paused=False,
        is_backfill=False,
    )
    assert flush_prox is True
    assert reason_prox == "proximity"

    # 일시정지 중에는 재생 근접 플러시 대신 고속 배치로 모아야 함
    flush_paused, _, reason_paused = scheduler.should_flush(
        pending_count=2,
        total_chars=30,
        wait_elapsed_sec=7.0,
        first_start_sec=22.0,
        playback_sec=20.0,
        effective_ahead_sec=30.0,
        is_paused=True,
        is_backfill=False,
    )
    assert flush_paused is False
    assert reason_paused == ""

    flush_deadline, _, reason_deadline = scheduler.should_flush(
        pending_count=1,
        total_chars=20,
        wait_elapsed_sec=6.5,
        first_start_sec=50.0,
        playback_sec=20.0,
        effective_ahead_sec=30.0,
        is_paused=False,
        is_backfill=False,
    )
    assert flush_deadline is True
    assert reason_deadline == "deadline"


def test_full_completion_seek_never_reprocesses_and_auto_save_restores_without_gpu(
    tmp_path: Path,
) -> None:
    import json

    video = tmp_path / "saved_movie.mp4"
    video.write_bytes(b"fake_movie_payload")

    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "states.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()

    extractor1 = MockLongAudioExtractor(duration_sec=120.0)
    translator1 = BatchRecordingTranslator()
    manager1 = LivePlayerManager(
        settings,
        audio_extractor=extractor1,
        asr_registry=MockAsrRegistry(MockChunkAsrEngine()),  # type: ignore[arg-type]
        translator_registry=MockTranslatorRegistry(translator1),  # type: ignore[arg-type]
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    opts = LivePlayerOptions(
        video_path=video,
        buffer_mode="full",
        lookahead_sec=0.0,
        first_chunk_sec=20.0,
        chunk_sec=30.0,
        chunk_overlap_sec=0.0,
        use_translation_cache=False,
    )
    s1 = manager1.create_session(opts)
    try:
        assert _wait_until(lambda: s1.status == LiveSessionStatus.COMPLETED, timeout=8.0)
        orig_segments = s1.get_segments_sorted()
        assert len(orig_segments) > 10
        extract_calls_after_complete = len(extractor1.extracted_ranges)

        # Full 완료 후 영상 중간(45초)·처음(0초)·종료 직전(119.97초) 스킵해도 재작업/preemption 금지
        for seek_pos in (45.0, 0.0, 119.97):
            ack = s1.seek(seek_pos)
            assert ack["already_covered"] is True
            assert ack["preempted"] is False
            assert ack["status"] == LiveSessionStatus.COMPLETED.value
            assert ack["buffer_percent"] == 100
        assert len(extractor1.extracted_ranges) == extract_calls_after_complete

        # zlib 압축 저장 크기 확인 (비압축 JSON 대비 현저히 작아야 함)
        raw_json_bytes = len(
            json.dumps([seg.to_dict() for seg in orig_segments], ensure_ascii=False).encode("utf-8")
        )
        assert 0 < s1.saved_compressed_bytes < raw_json_bytes
    finally:
        manager1.stop_session(s1.session_id)

    # 동일 영상 재오픈: 자동 로드로 즉시 COMPLETED 복원 & GPU/오디오 추출 0회
    extractor2 = MockLongAudioExtractor(duration_sec=120.0)
    translator2 = BatchRecordingTranslator()
    manager2 = LivePlayerManager(
        settings,
        audio_extractor=extractor2,
        asr_registry=MockAsrRegistry(MockChunkAsrEngine()),  # type: ignore[arg-type]
        translator_registry=MockTranslatorRegistry(translator2),  # type: ignore[arg-type]
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )
    s2 = manager2.create_session(opts)
    try:
        assert s2.restored_from_save is True
        assert s2.status == LiveSessionStatus.COMPLETED
        assert len(s2.get_segments_sorted()) == len(orig_segments)
        assert extractor2.extracted_ranges == []
        assert translator2.batch_sizes == []

        snap, q = s2.subscribe_with_snapshot()
        s2.unsubscribe(q)
        assert snap["status"] == LiveSessionStatus.COMPLETED.value
        assert snap["restored_from_save"] is True
        assert snap["buffer_percent"] == 100
        assert len(snap["segments"]) == len(orig_segments)
    finally:
        manager2.stop_session(s2.session_id)

    # ignore_saved_state=True: 기존 저장 상태를 무시하고 처음부터 다시 작업
    extractor3 = MockLongAudioExtractor(duration_sec=120.0)
    translator3 = BatchRecordingTranslator()
    manager3 = LivePlayerManager(
        settings,
        audio_extractor=extractor3,
        asr_registry=MockAsrRegistry(MockChunkAsrEngine()),  # type: ignore[arg-type]
        translator_registry=MockTranslatorRegistry(translator3),  # type: ignore[arg-type]
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )
    rework_opts = LivePlayerOptions(
        video_path=video,
        buffer_mode="full",
        lookahead_sec=0.0,
        first_chunk_sec=20.0,
        chunk_sec=30.0,
        chunk_overlap_sec=0.0,
        use_translation_cache=False,
        ignore_saved_state=True,
    )
    s3 = manager3.create_session(rework_opts)
    try:
        assert s3.restored_from_save is False
        assert _wait_until(lambda: s3.status == LiveSessionStatus.COMPLETED, timeout=8.0)
        assert len(extractor3.extracted_ranges) >= 4
        assert len(translator3.batch_sizes) >= 1
    finally:
        manager3.stop_session(s3.session_id)


def test_full_mode_long_video_ramps_to_bulk_and_completes_middle_to_backfill(tmp_path: Path) -> None:
    video = tmp_path / "long_full_mock.mp4"
    video.write_bytes(b"fake")

    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
        live_full_chunk_sec=180.0,
        live_full_asr_batch_size=4,
    )
    settings.ensure_directories()

    class LongDenseAsrEngine:
        engine_id = "mock_dense"

        def __init__(self) -> None:
            self.observed_batch_sizes: list[int] = []

        def transcribe_stream(
            self,
            audio_path: Path,
            options: PipelineOptions,
            on_detected_language: Optional[Any] = None,
            cancel_check: Optional[Any] = None,
        ) -> Any:
            if on_detected_language is not None:
                on_detected_language("ja", 0.99)
            self.observed_batch_sizes.append(int(getattr(options, "asr_batch_size", 1)))
            # 파일 이름/extract_dur와 무관하게 최대 20개 완결 가짜 문장 생성(일괄 배치 확인용)
            for idx in range(20):
                yield AsrSegment(
                    index=idx + 1,
                    start_sec=0.2 + idx * 1.4,
                    end_sec=1.3 + idx * 1.4,
                    text=f"DENSE_{idx}.",
                    language="ja",
                )

    extractor = MockLongAudioExtractor(duration_sec=600.0)
    asr = LongDenseAsrEngine()
    translator = BatchRecordingTranslator()
    manager = LivePlayerManager(
        settings,
        audio_extractor=extractor,
        asr_registry=MockAsrRegistry(asr),  # type: ignore[arg-type]
        translator_registry=MockTranslatorRegistry(translator),  # type: ignore[arg-type]
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    # 중간(300초) 위치에서 600초 영상 Full 모드 시작 -> 점진 확장(18->30->90->162) + 백필(180+120)
    opts = LivePlayerOptions(
        video_path=video,
        start_sec=300.0,
        buffer_mode="full",
        lookahead_sec=0.0,
        first_chunk_sec=18.0,
        chunk_sec=30.0,
        chunk_overlap_sec=0.0,
        use_translation_cache=False,
        use_saved_state=False,
    )
    session = manager.create_session(opts)
    try:
        assert _wait_until(lambda: session.status == LiveSessionStatus.COMPLETED, timeout=10.0)
        spans = [dur for _s, dur in extractor.extracted_ranges]
        # 점진 확장으로 인해 90초/180초급 대용량 청크가 생성되어야 함
        assert max(spans) >= 150.0
        # 초기 청크(asr_batch_size=1) 후 일괄/백필 청크는 asr_batch_size=4로 전환되어야 함
        assert 1 in asr.observed_batch_sizes
        assert 4 in asr.observed_batch_sizes
        # 전방 [300, 600]이 백필 [0, 300)보다 먼저 완료되어야 함
        fwd_starts = [s for s, _ in extractor.extracted_ranges if s >= 300.0]
        back_starts = [s for s, _ in extractor.extracted_ranges if s < 300.0]
        assert fwd_starts and back_starts
        first_back_idx = extractor.extracted_ranges.index(
            next(item for item in extractor.extracted_ranges if item[0] < 300.0)
        )
        assert all(idx < first_back_idx for idx, item in enumerate(extractor.extracted_ranges) if item[0] >= 300.0)
        # 일괄 구간에서는 16문장 wave 단위 번역이 실행되어야 함
        assert max(translator.batch_sizes) >= 16
    finally:
        manager.stop_session(session.session_id)


def test_full_mode_ultra_long_video_ramps_to_360s(tmp_path: Path) -> None:
    video = tmp_path / "ultra_long_full_mock.mp4"
    video.write_bytes(b"fake")

    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
        live_full_chunk_sec=180.0,
        live_full_long_chunk_sec=360.0,
        live_full_asr_batch_size=8,
    )
    settings.ensure_directories()

    class UltraLongAsrEngine:
        engine_id = "mock_ultra_long"

        def __init__(self) -> None:
            self.observed_batch_sizes: list[int] = []

        def transcribe_stream(
            self,
            audio_path: Path,
            options: PipelineOptions,
            on_detected_language: Optional[Any] = None,
            cancel_check: Optional[Any] = None,
        ) -> Any:
            if on_detected_language is not None:
                on_detected_language("ja", 0.99)
            self.observed_batch_sizes.append(int(getattr(options, "asr_batch_size", 1)))
            yield AsrSegment(
                index=1,
                start_sec=0.2,
                end_sec=0.8,
                text="ULTRA",
                language="ja",
            )

    extractor = MockLongAudioExtractor(duration_sec=3600.0)
    asr = UltraLongAsrEngine()
    translator = BatchRecordingTranslator()
    manager = LivePlayerManager(
        settings,
        audio_extractor=extractor,
        asr_registry=MockAsrRegistry(asr),  # type: ignore[arg-type]
        translator_registry=MockTranslatorRegistry(translator),  # type: ignore[arg-type]
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    opts = LivePlayerOptions(
        video_path=video,
        start_sec=1800.0,
        buffer_mode="full",
        lookahead_sec=0.0,
        first_chunk_sec=18.0,
        chunk_sec=30.0,
        chunk_overlap_sec=0.0,
        use_translation_cache=False,
        use_saved_state=False,
    )
    session = manager.create_session(opts)
    try:
        assert _wait_until(lambda: session.status == LiveSessionStatus.COMPLETED, timeout=15.0)
        spans = [dur for _s, dur in extractor.extracted_ranges]
        # 1시간 이상 장편 영상에서는 대청크 상한(360초 = 6분)까지 확장되어야 함
        assert max(spans) >= 350.0
        assert 8 in asr.observed_batch_sizes
    finally:
        manager.stop_session(session.session_id)


def test_standard_3min_full_mode_stays_streaming_and_buffer_guard_prevents_bulk_starvation(
    tmp_path: Path,
) -> None:
    video = tmp_path / "three_min_sample.mp4"
    video.write_bytes(b"fake")

    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
        live_full_chunk_sec=180.0,
        live_full_asr_batch_size=8,
    )
    settings.ensure_directories()

    class RecordingAsrEngine:
        engine_id = "mock_rec"

        def __init__(self) -> None:
            self.observed_batch_sizes: list[int] = []

        def transcribe_stream(
            self,
            audio_path: Path,
            options: PipelineOptions,
            on_detected_language: Optional[Any] = None,
            cancel_check: Optional[Any] = None,
        ) -> Any:
            if on_detected_language is not None:
                on_detected_language("ja", 0.99)
            self.observed_batch_sizes.append(int(getattr(options, "asr_batch_size", 1)))
            yield AsrSegment(index=1, start_sec=0.2, end_sec=1.0, text="테스트", language="ja")

    extractor = MockLongAudioExtractor(duration_sec=180.0)
    asr = RecordingAsrEngine()
    manager = LivePlayerManager(
        settings,
        audio_extractor=extractor,
        asr_registry=MockAsrRegistry(asr),  # type: ignore[arg-type]
        translator_registry=MockTranslatorRegistry(BatchRecordingTranslator()),  # type: ignore[arg-type]
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    opts = LivePlayerOptions(
        video_path=video,
        start_sec=0.0,
        buffer_mode="full",
        lookahead_sec=0.0,
        first_chunk_sec=18.0,
        chunk_sec=30.0,
        chunk_overlap_sec=0.0,
        use_translation_cache=False,
        use_saved_state=False,
    )
    session = manager.create_session(opts)
    try:
        assert _wait_until(lambda: session.status == LiveSessionStatus.COMPLETED, timeout=8.0)
        # 3분(180초<=210초) 일반 영상에서는 90~180초 대용량 일괄 청크로 빠지지 않고 저지연 스트리밍 유지
        assert all(bs == 1 for bs in asr.observed_batch_sizes)
        assert max((e - s) for s, e in extractor.extracted_ranges) <= 30.0 + 1e-6

        # 600초 장편이라도 재생 위치가 따라붙어 선행 여유<45초이면 대청크 전환 차단
        with session._cond:
            session.duration_sec = 600.0
            session.playback_sec = 330.0
            session.is_paused = False
            session._intervals = IntervalTracker()
            session._intervals.add(300.0, 348.0)  # buffered_ahead = 18.0s < 45.0s
            span_tight, bulk_tight = session._resolve_chunk_plan_params_locked(
                is_backfill=False,
                is_first=False,
                chunk_index=2,
            )
            assert span_tight == 30.0
            assert bulk_tight is False

            session._intervals.add(348.0, 410.0)  # buffered_ahead = 80.0s >= 45.0s
            span_safe, bulk_safe = session._resolve_chunk_plan_params_locked(
                is_backfill=False,
                is_first=False,
                chunk_index=2,
            )
            assert span_safe >= 90.0
            assert bulk_safe is True
    finally:
        manager.stop_session(session.session_id)


def test_merge_and_collect_new_locked_preserves_distinct_overlapping_cues(tmp_path: Path) -> None:
    from core.domain.models import SubtitleSegment

    video = tmp_path / "overlap_cues.mp4"
    video.write_bytes(b"fake")
    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()
    session = LivePlayerSession(
        "overlap-merge-test",
        LivePlayerOptions(video_path=video, use_translation_cache=False, use_saved_state=False),
        settings,
        audio_extractor=MockLongAudioExtractor(duration_sec=20.0),
        asr_registry=MockAsrRegistry(MockChunkAsrEngine()),  # type: ignore[arg-type]
        translator_registry=MockTranslatorRegistry(BatchRecordingTranslator()),  # type: ignore[arg-type]
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    with session._cond:
        added1 = session._merge_and_collect_new_locked(
            [
                SubtitleSegment(
                    index=1,
                    start_sec=0.20,
                    end_sec=2.40,
                    source_text="There are features that's going to blow",
                    translated_text="당신을 놀라게 할 기능들이 있고,",
                )
            ]
        )
        added2 = session._merge_and_collect_new_locked(
            [
                SubtitleSegment(
                    index=2,
                    start_sec=1.40,
                    end_sec=4.60,
                    source_text="your mind, and then there are features",
                    translated_text="지갑을 털어갈 기능들도 있습니다.",
                ),
                # 동일 시작점(<=0.25s)의 동일/중복 문장은 걸러야 함
                SubtitleSegment(
                    index=3,
                    start_sec=0.25,
                    end_sec=2.45,
                    source_text="there are features that's going to blow",
                    translated_text="중복 대사",
                ),
            ]
        )
        assert len(added1) == 1
        assert len(added2) == 1
        assert added2[0].source_text == "your mind, and then there are features"
        assert len(session._segments) == 2


def test_merge_deduplicates_chunk_overlap_near_simultaneous_and_seam_echo(tmp_path: Path) -> None:
    from core.domain.models import SubtitleSegment

    video = tmp_path / "chunk_dup_cues.mp4"
    video.write_bytes(b"fake")
    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()
    session = LivePlayerSession(
        "chunk-dup-test",
        LivePlayerOptions(video_path=video, use_translation_cache=False, use_saved_state=False),
        settings,
        audio_extractor=MockLongAudioExtractor(duration_sec=120.0),
        asr_registry=MockAsrRegistry(MockChunkAsrEngine()),  # type: ignore[arg-type]
        translator_registry=MockTranslatorRegistry(BatchRecordingTranslator()),  # type: ignore[arg-type]
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    with session._cond:
        added_a = session._merge_and_collect_new_locked(
            [
                SubtitleSegment(
                    index=1,
                    start_sec=46.155,
                    end_sec=47.40,
                    source_text="For years, I've honed my survival skills.",
                    translated_text="오랫동안 생존 기술을 갈고 닦았지.",
                    speech_onset_sec=46.155,
                )
            ]
        )
        updated: list[SubtitleSegment] = []
        added_b = session._merge_and_collect_new_locked(
            [
                SubtitleSegment(
                    index=2,
                    start_sec=46.500,
                    end_sec=49.460,
                    source_text="I've honed my survival skills in every corner of the planet.",
                    translated_text="지구 구석구석 생존 기술 다 연마했어.",
                    tier="refined",
                    speech_onset_sec=46.500,
                )
            ],
            updated_out=updated,
        )
        assert len(added_a) == 1
        assert len(added_b) == 0
        assert len(updated) == 1
        assert updated[0].index == added_a[0].index
        assert updated[0].start_sec == 46.155
        assert updated[0].end_sec == 49.46
        assert "every corner of the planet" in updated[0].source_text

        added_c = session._merge_and_collect_new_locked(
            [
                SubtitleSegment(
                    index=3,
                    start_sec=72.315,
                    end_sec=76.840,
                    source_text="No film crew, no food, no water, no tools, and just a bare minimum.",
                    translated_text="촬영팀도 음식도 물도 없이 최소한의 것만 가지고.",
                ),
                SubtitleSegment(
                    index=4,
                    start_sec=76.860,
                    end_sec=78.600,
                    source_text="and just the bare minimum of clothes.",
                    translated_text="옷은 정말 최소한만 챙겼지.",
                ),
            ]
        )
        assert len(added_c) == 1
        assert "No film crew" in added_c[0].source_text

        # 동일 시점(차이 < 0.38s)에 다른 텍스트가 들어와도 0.35초 겹침 스텁을 만들지 않아야 함
        added_d = session._merge_and_collect_new_locked(
            [
                SubtitleSegment(
                    index=5,
                    start_sec=90.00,
                    end_sec=91.80,
                    source_text="First decode line.",
                    translated_text="첫 번째 자막",
                ),
                SubtitleSegment(
                    index=6,
                    start_sec=90.30,
                    end_sec=91.50,
                    source_text="Second decode alternative.",
                    translated_text="두 번째 자막",
                ),
            ]
        )
        assert len(added_d) == 1

        # 3초 이상 뒤로 밀린 후속 세그먼트는 공용 기능어('and', 'about', 'my') 겹침으로 앞 대사를 덮어쓰지 않아야 함
        seq_a = session._merge_and_collect_new_locked(
            [
                SubtitleSegment(
                    index=7,
                    start_sec=113.17,
                    end_sec=117.31,
                    source_text="and very opinionated comments about my videos",
                    translated_text="그리고 제 영상에 대해 아주 단호한 댓글들이 있어요",
                )
            ]
        )
        seq_updated: list[SubtitleSegment] = []
        seq_b = session._merge_and_collect_new_locked(
            [
                SubtitleSegment(
                    index=8,
                    start_sec=116.50,
                    end_sec=120.46,
                    source_text="about my videos and especially my photography in general.",
                    translated_text="제 영상과 특히 제 사진 전반에 대해서요.",
                )
            ],
            updated_out=seq_updated,
        )
        assert len(seq_a) == 1
        assert len(seq_b) == 1
        assert "and very opinionated comments" in seq_a[0].source_text
        assert "especially my photography" in seq_b[0].source_text
        assert seq_a[0].end_sec < seq_b[0].start_sec
        assert len(session._segments) == 5
        for prev_s, next_s in zip(session._segments, session._segments[1:]):
            assert prev_s.end_sec <= next_s.start_sec + 1e-6


def test_retranslate_only_skips_corrupted_spaceless_korean_states(tmp_path: Path) -> None:
    """retranslate_only 시 구버전 무공백 한국어 저장 상태를 건너뛰고 정상 띄어쓰기 상태를 우선 선택한다."""
    from core.infra.repository.session_state_repo import SqliteSessionStateRepository
    from core.domain.models import SavedSessionState

    settings = AppSettings(
        output_dir=tmp_path / "out",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "states.db",
    )
    settings.ensure_directories()
    repo = SqliteSessionStateRepository(settings.session_state_db_path)
    video_url = "https://www.youtube.com/watch?v=demo_ko_space"

    clean_state = SavedSessionState(
        state_key="clean-ko-key",
        video_path=video_url,
        duration_sec=60.0,
        playback_sec=0.0,
        detected_language="ko",
        source_lang="auto",
        target_lang="ko",
        intervals=[(0.0, 60.0)],
        segments=[
            SubtitleSegment(1, 0.0, 2.0, "그래서 같은 속도로 뛰어도 심박수가 낮아져요", "그래서 같은 속도로 뛰어도 심박수가 낮아져요", "ko", "ko"),
            SubtitleSegment(2, 2.0, 4.0, "그러면 구체적으로 어떻게 뛰어야 할까요", "그러면 구체적으로 어떻게 뛰어야 할까요", "ko", "ko"),
            SubtitleSegment(3, 4.0, 6.0, "첫 번째는 아주 천천히 뛰는 슬로우 조깅이에요", "첫 번째는 아주 천천히 뛰는 슬로우 조깅이에요", "ko", "ko"),
        ],
        is_completed=True,
    )
    broken_state = SavedSessionState(
        state_key="broken-ko-key",
        video_path=video_url,
        duration_sec=60.0,
        playback_sec=0.0,
        detected_language="ko",
        source_lang="auto",
        target_lang="ko",
        intervals=[(0.0, 60.0)],
        segments=[
            SubtitleSegment(1, 0.0, 2.0, "그래서같은속도로뛰어도심박수가낮아져요", "그래서같은속도로뛰어도심박수가낮아져요", "ko", "ko"),
            SubtitleSegment(2, 2.0, 4.0, "그러면구체적으로어떻게뛰어야할까요", "그러면구체적으로어떻게뛰어야할까요", "ko", "ko"),
            SubtitleSegment(3, 4.0, 6.0, "첫번째는아주천천히뛰는슬로우조깅이에요", "첫번째는아주천천히뛰는슬로우조깅이에요", "ko", "ko"),
        ],
        is_completed=True,
    )
    repo.save(clean_state)
    repo.save(broken_state)

    mgr = LivePlayerManager(
        settings,
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
        state_repo=repo,
    )
    opts = LivePlayerOptions(
        video_path=tmp_path / "dummy.mp4",
        source_url=video_url,
        source_lang="auto",
        target_lang="en",
        korean_target_lang="en",
        rerun_mode="retranslate_only",
    )
    extracted = mgr._build_retranslate_subtitles(opts)
    assert extracted is not None
    assert " " in extracted.segments[0].text
    assert extracted.segments[0].text == "그래서 같은 속도로 뛰어도 심박수가 낮아져요"

    # 정상 띄어쓰기 상태가 아예 없으면 create_session이 자동으로 full_asr로 승격해야 함
    repo.delete("clean-ko-key")
    opts_fallback = LivePlayerOptions(
        video_path=tmp_path / "dummy.mp4",
        source_url=video_url,
        source_lang="auto",
        target_lang="en",
        korean_target_lang="en",
        rerun_mode="retranslate_only",
    )
    sess = mgr.create_session(opts_fallback, auto_start=False)
    assert sess.options.rerun_mode == "full_asr"
    assert sess.options.ignore_saved_state is True
    mgr.stop_session(sess.session_id)


def test_switch_video_persists_partial_progress_and_resumes_from_uncovered_gap(tmp_path: Path) -> None:
    """처리 도중 다른 영상으로 전환했다가 다시 불러올 때 이전 구간 이어하기 및 개별 리스트 미완료 표시 검증."""
    from core.domain.models import LiveSessionStatus, SavedSessionState
    from core.infra.repository.session_state_repo import SqliteSessionStateRepository, build_live_state_key

    settings = AppSettings(
        output_dir=tmp_path / "out",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "states.db",
    )
    settings.ensure_directories()
    repo = SqliteSessionStateRepository(settings.session_state_db_path)

    vid_a = tmp_path / "video_a.mp4"
    vid_b = tmp_path / "video_b.mp4"
    vid_a.write_bytes(b"video-a")
    vid_b.write_bytes(b"video-b")

    # 이전 다른 옵션으로 완료된 구버전 레코드가 있더라도 최신 작업이 미완료면 '미완료'로 판정되어야 함
    repo.save(
        SavedSessionState(
            state_key="old-completed-version-a",
            video_path=str(vid_a.resolve()),
            duration_sec=1000.0,
            playback_sec=990.0,
            detected_language="en",
            source_lang="en",
            target_lang="ko",
            intervals=[(0.0, 1000.0)],
            segments=[SubtitleSegment(1, 0.0, 3.0, "old", "구버전", "en", "ko")],
            is_completed=True,
            media_title="Video A",
        )
    )

    mgr = LivePlayerManager(
        settings,
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
        state_repo=repo,
    )
    opts_a = LivePlayerOptions(
        video_path=vid_a,
        source_lang="en",
        target_lang="ko",
        buffer_mode="full",
        media_title="Video A",
    )
    sess_a = mgr.create_session(opts_a, auto_start=False)
    sess_a.duration_sec = 1000.0
    sess_a.playback_sec = 130.0  # 시청률 13%
    sess_a.detected_language = "en"
    sess_a.status = LiveSessionStatus.STREAMING
    sess_a._intervals.add(0.0, 500.0)  # 실제 자막 처리율 50% (00:00~08:20)
    sess_a._segments = [
        SubtitleSegment(1, 5.0, 9.0, "Hello world", "안녕 세상아", "en", "ko"),
        SubtitleSegment(2, 492.0, 498.0, "Halfway done", "절반 진행됐어요", "en", "ko"),
    ]

    # 다른 영상 B를 열면 기존 활성 세션 A가 안전 중지·저장됨
    opts_b = LivePlayerOptions(
        video_path=vid_b,
        source_lang="en",
        target_lang="ko",
        buffer_mode="full",
        media_title="Video B",
    )
    sess_b = mgr.create_session(opts_b, auto_start=False)
    sess_b.duration_sec = 100.0
    sess_b.playback_sec = 10.0
    sess_b.status = LiveSessionStatus.STREAMING
    sess_b._intervals.add(0.0, 30.0)
    sess_b._segments = [SubtitleSegment(1, 1.0, 4.0, "Video B", "영상 B", "en", "ko")]
    sess_b._persist_state(is_completed=False)

    saved_items = mgr.list_saved_videos()
    item_a = next(it for it in saved_items if it["video_path"] == str(vid_a.resolve()))
    assert item_a["is_completed"] is False
    assert item_a["has_completed_version"] is True
    assert item_a["state_count"] == 2
    assert item_a["covered_sec"] == 500.0
    assert item_a["covered_pct"] == 50.0
    assert item_a["progress_pct"] == 50.0  # 시청률 13%가 아닌 자막 처리율 50%
    assert item_a["watch_pct"] == 13.0

    item_b = next(it for it in saved_items if it["video_path"] == str(vid_b.resolve()))
    assert item_b["is_active_processing"] is True
    assert item_b["covered_pct"] == 30.0

    # 다시 영상 A를 불러오면 기존 세그먼트·시청위치·구간이 복원되고 500초(미처리 구간)부터 이어서 계획됨
    resumed_a = mgr.create_session(
        LivePlayerOptions(
            video_path=vid_a,
            source_lang="en",
            target_lang="ko",
            buffer_mode="full",
            media_title="Video A",
        ),
        auto_start=False,
    )
    assert resumed_a._state_key == build_live_state_key(opts_a, settings)
    assert resumed_a.restored_from_save is True
    assert resumed_a.playback_sec == 130.0
    assert len(resumed_a._segments) == 2
    assert resumed_a.status != LiveSessionStatus.COMPLETED
    with resumed_a._cond:
        next_plan = resumed_a._plan_next_chunk_locked()
    assert next_plan is not None
    assert next_plan.chunk_start >= 500.0
    mgr.stop_session(resumed_a.session_id)


def test_subtitle_provenance_switch_and_restore_previous_source(tmp_path: Path) -> None:
    """자막 출처 저장/복원, 외부 자막 파일 대체 및 직전 소스로의 즉시 복원을 검증."""
    from core.domain.models import LiveSessionStatus
    from core.infra.repository.session_state_repo import SqliteSessionStateRepository
    from core.infra.subtitle.extractor import (
        parse_subtitle_file_to_extracted,
        probe_available_subtitle_sources,
    )

    settings = AppSettings(
        output_dir=tmp_path / "out",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "states.db",
    )
    settings.ensure_directories()
    repo = SqliteSessionStateRepository(settings.session_state_db_path)

    vid = tmp_path / "ep01.mp4"
    vid.write_bytes(b"fake-video")
    sidecar_smi = tmp_path / "ep01.smi"
    sidecar_smi.write_text(
        "<SAMI><BODY>"
        "<SYNC Start=1000><P Class=KRCC>외부 스마일 자막 첫 줄</P>"
        "<SYNC Start=3500><P Class=KRCC>외부 스마일 자막 둘째 줄</P>"
        "<SYNC Start=5000><P Class=KRCC>&nbsp;</P>"
        "</BODY></SAMI>",
        encoding="utf-8",
    )
    extra_srt = tmp_path / "other_sub.srt"
    extra_srt.write_text("1\n00:00:01,000 --> 00:00:02,500\n안녕하세요\n", encoding="utf-8")

    probed = probe_available_subtitle_sources(vid)
    assert probed["is_local_file"] is True
    assert probed["sidecars"][0]["filename"] == "ep01.smi"
    assert probed["sidecars"][0]["stem_match"] is True
    assert any(s["filename"] == "other_sub.srt" for s in probed["sidecars"])

    parsed = parse_subtitle_file_to_extracted(sidecar_smi, display_name="ep01.smi", target_lang="ko")
    assert parsed is not None
    assert parsed.already_translated is True
    assert len(parsed.pretranslated_segments or []) == 2

    mgr = LivePlayerManager(
        settings,
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
        state_repo=repo,
    )
    # 1) 초기 음성인식(ASR) 세션 상태 생성 및 저장 (출처 메타데이터 포함)
    sess_asr = mgr.create_session(
        LivePlayerOptions(video_path=vid, source_lang="ja", target_lang="ko"),
        auto_start=False,
    )
    sess_asr.duration_sec = 60.0
    sess_asr.detected_language = "ja"
    sess_asr.subtitle_source_kind = "asr"
    sess_asr.subtitle_source_label = "음성인식 (Whisper Large-v3)"
    sess_asr.status = LiveSessionStatus.COMPLETED
    sess_asr._intervals.add(0.0, 60.0)
    sess_asr._segments = [
        SubtitleSegment(1, 1.0, 3.0, "こんにちは", "음성인식 첫 줄", "ja", "ko"),
    ]
    sess_asr._persist_state(is_completed=True)

    # DB 복원 시 출처(subtitle_source_kind/label) 유지 확인
    reopened = mgr.create_session(
        LivePlayerOptions(video_path=vid, source_lang="ja", target_lang="ko"),
        auto_start=False,
    )
    assert reopened.restored_from_save is True
    assert reopened.subtitle_source_kind == "asr"
    assert reopened.subtitle_source_label == "음성인식 (Whisper Large-v3)"

    # 2) 외부 .smi 파일로 교체 실행 시 기존 ASR 작업본이 previous_source에 백업되어야 함
    sess_sub = mgr.create_session(
        LivePlayerOptions(
            video_path=vid,
            source_lang="ja",
            target_lang="ko",
            ignore_saved_state=True,
            prefer_existing_subtitles=True,
            custom_subtitle_path=sidecar_smi,
            custom_subtitle_name="custom_upload.smi",
            source_session_id=reopened.session_id,
        ),
        auto_start=False,
    )
    extracted = sess_sub._try_extract_existing_subtitles(vid)
    assert extracted is not None
    assert sess_sub.subtitle_source_kind == "uploaded_subtitle"
    assert "custom_upload.smi" in sess_sub.subtitle_source_label

    prev_info = mgr.get_previous_source_info(video_path=vid)
    assert prev_info is not None
    assert prev_info["source_kind"] == "asr"
    assert prev_info["segment_count"] == 1

    # 3) 직전 소스로 즉시 복원 시 재인식 없이 기존 ASR 세그먼트·출처가 복원됨
    restored_prev = mgr.create_session(
        LivePlayerOptions(
            video_path=vid,
            source_lang="ja",
            target_lang="ko",
            ignore_saved_state=True,
            restore_previous_source=True,
        ),
        auto_start=False,
    )
    assert restored_prev.status == LiveSessionStatus.COMPLETED
    assert restored_prev.subtitle_source_kind == "asr"
    assert restored_prev.subtitle_source_label == "음성인식 (Whisper Large-v3)"
    assert restored_prev.get_segments_sorted()[0].translated_text == "음성인식 첫 줄"
    mgr.stop_session(restored_prev.session_id)


def test_merge_preserves_sequential_short_contraction_cues_and_applies_refined_upgrade() -> None:
    from core.domain.models import SubtitleSegment
    from core.service.live.overlap_merger import merge_candidate_segments

    segments: list[SubtitleSegment] = []
    added1, next_id = merge_candidate_segments(
        segments,
        1,
        [
            SubtitleSegment(
                index=1,
                start_sec=298.02,
                end_sec=299.06,
                source_text="It's proactive.",
                translated_text="주도적이잖아.",
                tier="final",
            )
        ],
    )
    assert len(added1) == 1

    added2, next_id = merge_candidate_segments(
        segments,
        next_id,
        [
            SubtitleSegment(
                index=0,
                start_sec=299.07,
                end_sec=301.07,
                source_text="It's how we rescue ourselves,",
                translated_text="이게 우리가 스스로를 구하는 방법이야.",
                tier="final",
            )
        ],
    )
    assert len(added2) == 1
    assert [s.source_text for s in segments] == [
        "It's proactive.",
        "It's how we rescue ourselves,",
    ]

    # Quality Gate / timing_fit의 refined 번역 업데이트는 동일 source_text여도 덮어써야 함
    updated: list[SubtitleSegment] = []
    added3, _ = merge_candidate_segments(
        segments,
        next_id,
        [
            SubtitleSegment(
                index=0,
                start_sec=299.07,
                end_sec=301.07,
                source_text="It's how we rescue ourselves,",
                translated_text="스스로를 구하는 방법이지.",
                tier="refined",
            )
        ],
        updated_out=updated,
    )
    assert len(added3) == 0
    assert len(updated) == 1
    assert segments[1].translated_text == "스스로를 구하는 방법이지."
    assert segments[1].tier == "refined"


def test_merge_preserves_long_preceding_cue_when_short_next_cue_arrives_first() -> None:
    from core.domain.models import SubtitleSegment
    from core.service.live.overlap_merger import merge_candidate_segments

    # 실사례(etrC9bplAbA 78.9~86.8s): 짧은 후속 대사(#27)가 선방출된 뒤 0.24초 겹치는 긴 앞 대사(81.8~85.65s)가 늦게 합류해도 통째 삭제되지 않아야 함
    segments: list[SubtitleSegment] = []
    added_next, next_id = merge_candidate_segments(
        segments,
        27,
        [
            SubtitleSegment(
                index=27,
                start_sec=85.41,
                end_sec=86.85,
                source_text="across multiple projects.",
                translated_text="여러 프로젝트에 걸쳐서 말이야.",
                tier="final",
            )
        ],
    )
    assert len(added_next) == 1

    added_prev, next_id = merge_candidate_segments(
        segments,
        next_id,
        [
            SubtitleSegment(
                index=2,
                start_sec=81.81,
                end_sec=85.65,
                source_text="At level two, we're stepping things up where we can run multiple agents across multiple.",
                translated_text="레벨 2에서는 업그레이드해서 여러 에이전트를 여러 프로젝트에 걸쳐 실행할 수 있게 돼.",
                tier="final",
            )
        ],
    )
    assert len(added_prev) == 1
    assert "stepping things up" in added_prev[0].source_text
    assert added_prev[0].end_sec == 85.39
    assert len(segments) == 2


@pytest.mark.parametrize("restore_from_portable", [False, True])
def test_live_merge_and_restore_preserve_manual_cue_and_mixed_languages(tmp_path: Path, restore_from_portable: bool) -> None:
    from core.infra.repository.session_state_repo import SqliteSessionStateRepository

    settings = AppSettings(
        output_dir=tmp_path / "output",
        temp_dir=tmp_path / "temp",
        models_cache_dir=tmp_path / "models",
        cache_db_path=tmp_path / "cache.db",
        session_state_db_path=tmp_path / "states.db",
    )
    settings.ensure_directories()
    repo = SqliteSessionStateRepository(settings.session_state_db_path)
    media = tmp_path / "mixed.mp4"
    media.write_bytes(b"fixture")
    manager = LivePlayerManager(settings, state_repo=repo)
    options = LivePlayerOptions(video_path=media, source_lang="en", target_lang="ko")
    session = manager.create_session(options, auto_start=False)
    session.duration_sec = 20.0
    session._segments = [
        SubtitleSegment(7, 0.5, 2.0, "Bonjour tout le monde", "기존 번역", "fr", "ko"),
        SubtitleSegment(2, 4.0, 5.0, "Somewhere else", "다른 곳", "en", "ko"),
    ]
    session._next_seg_id = 8
    assert session.patch_segments([{"index": 7, "translated_text": "직접 고친 번역"}])["persisted"]
    duplicate = SubtitleSegment(0, 0.6, 2.7, "Bonjour tout le monde et bienvenue", "AI 교체", "fr", "ko")
    overlap = SubtitleSegment(0, 1.9, 3.3, "A separate remark", "별개 발언", "en", "ko")

    def merge(session, candidate):
        updated = []
        with session._cond:
            added = session._merge_and_collect_new_locked([candidate], updated_out=updated)
        assert not updated
        return added

    assert not merge(session, duplicate)
    late, = merge(session, overlap)
    assert late.start_sec == 2.02
    assert session._persist_state(is_completed=False)
    manager.stop_session(session.session_id)
    if restore_from_portable:
        repo.delete(session._state_key)

    restored = manager.create_session(options, auto_start=False)
    assert restored.restored_from_save
    assert restored._user_edited_indices == {7}
    assert [(cue.index, cue.source_lang) for cue in restored._segments] == [(7, "fr"), (8, "en"), (2, "en")]
    assert not merge(restored, duplicate)
    cue = restored._segments[0]
    assert (cue.start_sec, cue.end_sec, cue.translated_text) == (0.5, 2.0, "직접 고친 번역")
    assert restored._next_seg_id == 9


# ══════════════════════════════════════════════════════════════════════════════
# [test_existing_subtitle_fastpath.py]
# ══════════════════════════════════════════════════════════════════════════════

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import load_settings
from core.domain.models import (
    AsrSegment,
    LivePlayerOptions,
    LiveSessionStatus,
    MediaInfo,
    PipelineOptions,
)
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.subtitle.extractor import (
    ExtractedSubtitles,
    extract_embedded_subtitle_segments,
    extract_youtube_subtitle_segments,
    parse_subtitle_text_to_asr_segments,
    parse_youtube_json3_to_asr_segments,
    slice_asr_segments,
)
from core.service.live_player_service import LivePlayerSession
from core.service.pipeline_service import PipelineService


def test_json3_untimed_spans_follow_caption_interval_and_keep_real_gaps() -> None:
    events = [
        dict(tStartMs=1000, dDurationMs=4000, segs=[{"utf8": "On"}, {"utf8": "e two\nthree four."}]),
        dict(tStartMs=7000, dDurationMs=2000, segs=[{"utf8": "Five"}, {"utf8": " six.", "tOffsetMs": 1000}]),
    ]
    cues = parse_youtube_json3_to_asr_segments(json.dumps({"events": events}), language="en")
    words = [word for cue in cues for word in cue.words]
    assert [word.text.strip() for word in words] == ["One", "two", "three", "four.", "Five", "six."]
    assert [word.start_sec for word in words] == [1, 2, 3, 4, 7, 8]
    assert words[3].end_sec == 5
    assert words[4].end_sec < 8

    events[0]["dDurationMs"] = 10000
    cues = parse_youtube_json3_to_asr_segments(json.dumps({"events": events}), language="en")
    words = [word for cue in cues for word in cue.words]
    assert words[3].text.strip() == "four." and words[3].end_sec == words[4].start_sec == 7


def test_parse_webvtt_rolling_captions_and_tags() -> None:
    vtt = """WEBVTT
Kind: captions
Language: en

00:01.000 --> 00:03.200 align:start position:0%
Hello <00:01.400><c>world</c> <i>today</i>.

00:03.200 --> 00:03.240
Hello world today.

00:03.250 --> 00:05.800
Hello world today.
How are you doing?

00:05.900 --> 00:07.500
{\\an8}Fine, &amp; thanks!
"""
    segs = parse_subtitle_text_to_asr_segments(vtt, language="en")
    assert [s.text for s in segs] == [
        "Hello world today.",
        "How are you doing?",
        "Fine, & thanks!",
    ]
    assert segs[0].start_sec == 1.0
    assert segs[0].end_sec == 3.24
    assert segs[1].start_sec == 3.25
    assert segs[2].language == "en"


def test_extract_embedded_subtitle_skips_bitmap_and_target_lang(tmp_path: Path) -> None:
    mkv = tmp_path / "movie.mkv"
    mkv.write_bytes(b"fake-mkv")

    ffprobe_json = {
        "streams": [
            {"index": 2, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "jpn"}},
            {"index": 3, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "kor"}, "disposition": {"default": 1}},
            {"index": 4, "codec_type": "subtitle", "codec_name": "ass", "tags": {"language": "jpn"}, "disposition": {"forced": 1}},
            {"index": 5, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "jpn", "title": "Dialogue"}, "disposition": {"default": 0}},
        ]
    }
    srt_payload = "1\n00:00:01,000 --> 00:00:03,000\nおはよう\n\n2\n00:00:04,000 --> 00:00:06,000\n元気ですか？\n"

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[0] == "ffprobe":
            return SimpleNamespace(returncode=0, stdout=json.dumps(ffprobe_json), stderr="")
        if cmd[0] == "ffmpeg":
            return SimpleNamespace(returncode=0, stdout=srt_payload, stderr="")
        raise AssertionError(f"unexpected cmd: {cmd}")

    with patch("core.infra.subtitle.extractor.subprocess.run", side_effect=fake_run):
        res = extract_embedded_subtitle_segments(mkv, source_lang="ja", target_lang="ko")

    assert res is not None
    assert res.language == "ja"
    assert [s.text for s in res.segments] == ["おはよう", "元気ですか？"]
    # forced=1(#4)와 kor(#3)과 bitmap(#2)을 모두 피해 Dialogue(#5) 선택 확인
    ffmpeg_cmd = next(c for c in calls if c[0] == "ffmpeg")
    assert "0:5" in ffmpeg_cmd

    # 비트맵 자막만 있을 때는 None 반환(ASR 폴백용)
    pgs_only = {"streams": [{"index": 2, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "jpn"}}]}
    with patch(
        "core.infra.subtitle.extractor.subprocess.run",
        return_value=SimpleNamespace(returncode=0, stdout=json.dumps(pgs_only), stderr=""),
    ):
        assert extract_embedded_subtitle_segments(mkv, source_lang="ja", target_lang="ko") is None


def test_extract_youtube_subtitle_segments_prefers_creator_cc_over_auto(tmp_path: Path) -> None:
    info_json = tmp_path / "abc123.info.json"
    info_json.write_text(
        json.dumps(
            {
                "id": "abc123",
                "language": "en",
                "subtitles": {
                    "ko": [{"ext": "vtt", "url": "https://example.com/ko.vtt"}],
                    "en": [{"ext": "vtt", "url": "https://example.com/en-creator.vtt"}],
                },
                "automatic_captions": {
                    "en-orig": [{"ext": "vtt", "url": "https://example.com/en-auto.vtt"}],
                },
            }
        ),
        encoding="utf-8",
    )

    fetched_urls: list[str] = []

    def fake_download(url: str, headers=None, timeout: float = 15.0) -> str:
        fetched_urls.append(url)
        return "WEBVTT\n\n00:00.500 --> 00:02.000\nWelcome everyone\n"

    with patch("core.infra.subtitle.extractor._download_subtitle_text", side_effect=fake_download):
        res = extract_youtube_subtitle_segments(info_json, source_lang="en", target_lang="ko")

    assert res is not None
    assert res.is_auto is False
    assert res.language == "en"
    assert [s.text for s in res.segments] == ["Welcome everyone"]
    assert fetched_urls == ["https://example.com/en-creator.vtt"]


class _FailIfCalledAudio:
    def __init__(self, duration_sec: float = 20.0) -> None:
        self.duration_sec = duration_sec
        self.extract_calls = 0

    def probe(self, media_path) -> MediaInfo:
        return MediaInfo(path=Path(media_path), duration_sec=self.duration_sec, has_audio=True)

    def extract_wav(self, *args, **kwargs):
        self.extract_calls += 1
        raise AssertionError("ASR 스킵 고속 경로에서는 오디오 추출을 호출하면 안 됩니다.")


class _FailIfCalledAsrRegistry:
    def get_engine(self, backend: str):
        raise AssertionError("ASR 스킵 고속 경로에서는 ASR 엔진을 로드하면 안 됩니다.")


class _DummyTranslator:
    @property
    def is_loaded(self) -> bool:
        return True

    def translate_batch(self, texts, *, source_lang: str, target_lang: str, **kwargs):
        return [f"[KO:{source_lang}] {t}" for t in texts]


class _DummyTranslatorRegistry:
    def __init__(self) -> None:
        self.translator = _DummyTranslator()

    def get_translator(self, options):
        return self.translator


def test_pipeline_service_skips_asr_when_existing_subtitles_present(tmp_path: Path) -> None:
    settings = load_settings()
    settings.temp_dir = tmp_path / "tmp"
    settings.cache_db_path = tmp_path / "cache.sqlite3"

    video = tmp_path / "sample.mp4"
    video.write_bytes(b"mp4")
    audio = _FailIfCalledAudio(duration_sec=30.0)
    asr_reg = _FailIfCalledAsrRegistry()
    tr_reg = _DummyTranslatorRegistry()

    cues = ExtractedSubtitles(
        segments=[
            AsrSegment(index=1, start_sec=1.0, end_sec=3.0, text="First line", language="en"),
            AsrSegment(index=2, start_sec=5.0, end_sec=8.0, text="Second line", language="en"),
            AsrSegment(index=3, start_sec=12.0, end_sec=15.0, text="Third line", language="en"),
        ],
        language="en",
        source_label="유튜브 공식 CC (en/vtt)",
        is_auto=False,
    )

    service = PipelineService(
        settings,
        audio_extractor=audio,
        asr_registry=asr_reg,
        translator_registry=tr_reg,
    )
    out_dir = tmp_path / "out"
    res = service.run(
        PipelineOptions(
            video_path=video,
            output_dir=out_dir,
            output_formats=["srt"],
            source_lang="en",
            target_lang="ko",
            use_translation_cache=False,
            prefer_existing_subtitles=True,
            start_sec=0.0,
            duration_sec=10.0,
            subtitle_extractor=lambda: cues,
        )
    )

    assert audio.extract_calls == 0
    assert res.stats["asr_skipped"] is True
    assert res.stats["subtitle_source"] == "유튜브 공식 CC (en/vtt)"
    assert res.detected_language == "en"
    assert [s.translated_text for s in res.segments] == ["[KO:en] First line", "[KO:en] Second line"]
    assert res.output_files["srt"].is_file()


def test_live_player_session_skips_asr_with_existing_subtitles_and_supports_seek(tmp_path: Path) -> None:
    settings = load_settings()
    settings.temp_dir = tmp_path / "tmp"
    settings.cache_db_path = tmp_path / "cache.sqlite3"

    video = tmp_path / "talk.mkv"
    video.write_bytes(b"mkv")

    cues = ExtractedSubtitles(
        segments=[
            AsrSegment(index=1, start_sec=2.0, end_sec=4.0, text="Intro cue", language="en"),
            AsrSegment(index=2, start_sec=6.0, end_sec=9.0, text="Second cue", language="en"),
            AsrSegment(index=3, start_sec=400.0, end_sec=403.0, text="Later jump cue", language="en"),
        ],
        language="en",
        source_label="내장 자막 (en/subrip)",
        is_auto=False,
    )

    audio = _FailIfCalledAudio(duration_sec=500.0)
    session = LivePlayerSession(
        "fastpath-test",
        LivePlayerOptions(
            video_path=video,
            source_lang="en",
            target_lang="ko",
            buffer_mode="lookahead_3m",
            lookahead_sec=60.0,
            batch_schedule=[2, 4, 8],
            use_translation_cache=False,
            use_saved_state=False,
            prefer_existing_subtitles=True,
            media_duration_sec=500.0,
            subtitle_extractor=lambda: cues,
        ),
        settings,
        audio_extractor=audio,
        asr_registry=_FailIfCalledAsrRegistry(),
        translator_registry=_DummyTranslatorRegistry(),
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    session.start()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            snap, _ = session.subscribe_with_snapshot()
            if snap["status"] == LiveSessionStatus.PAUSED_LOOKAHEAD.value and len(snap["segments"]) >= 2:
                break
            time.sleep(0.05)

        snap1, _ = session.subscribe_with_snapshot()
        assert snap1["status"] == LiveSessionStatus.PAUSED_LOOKAHEAD.value
        assert [s["translated_text"] for s in snap1["segments"]] == [
            "[KO:en] Intro cue",
            "[KO:en] Second cue",
        ]

        # 395초로 시크하면 lookahead 구간(400초) 자막을 즉시 번역
        session.seek(395.0)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            snap2, _ = session.subscribe_with_snapshot()
            if len(snap2["segments"]) >= 3:
                break
            time.sleep(0.05)

        snap2, _ = session.subscribe_with_snapshot()
        assert len(snap2["segments"]) == 3
        assert snap2["segments"][-1]["translated_text"] == "[KO:en] Later jump cue"
    finally:
        session.stop()


def test_slice_asr_segments_clips_window() -> None:
    segs = [
        AsrSegment(index=1, start_sec=1.0, end_sec=4.0, text="a", language="ja"),
        AsrSegment(index=2, start_sec=8.0, end_sec=12.0, text="b", language="ja"),
        AsrSegment(index=3, start_sec=15.0, end_sec=18.0, text="c", language="ja"),
    ]
    sliced = slice_asr_segments(segs, start_sec=2.0, duration_sec=8.0)
    assert [(s.start_sec, s.end_sec, s.text) for s in sliced] == [
        (2.0, 4.0, "a"),
        (8.0, 10.0, "b"),
    ]


def test_youtube_extractor_prefers_json3_with_word_timestamps_and_clause_split(tmp_path: Path) -> None:
    from core.infra.subtitle.extractor import parse_youtube_json3_to_asr_segments

    info_json = tmp_path / ".2t8_sample.info.json"
    info_json.write_text(
        json.dumps(
            {
                "id": "2t8_sample",
                "language": "en",
                "automatic_captions": {
                    "en-orig": [
                        {"ext": "vtt", "url": "https://example.com/en-auto.vtt"},
                        {"ext": "srt", "url": "https://example.com/en-auto.srt"},
                        {"ext": "json3", "url": "https://example.com/en-auto.json3"},
                    ],
                },
            }
        ),
        encoding="utf-8",
    )

    sample_json3 = json.dumps(
        {
            "events": [
                {
                    "tStartMs": 200,
                    "dDurationMs": 4200,
                    "segs": [
                        {"utf8": "There", "tOffsetMs": 0},
                        {"utf8": " are", "tOffsetMs": 200},
                        {"utf8": " features", "tOffsetMs": 450},
                        {"utf8": " that", "tOffsetMs": 800},
                        {"utf8": " blow", "tOffsetMs": 1050},
                        {"utf8": " your", "tOffsetMs": 1300},
                        {"utf8": " mind.", "tOffsetMs": 1550},
                        {"utf8": " And", "tOffsetMs": 2000},
                        {"utf8": " then", "tOffsetMs": 2250},
                        {"utf8": " features", "tOffsetMs": 2550},
                        {"utf8": " that", "tOffsetMs": 2950},
                        {"utf8": " blow", "tOffsetMs": 3250},
                        {"utf8": " your", "tOffsetMs": 3500},
                        {"utf8": " wallet.", "tOffsetMs": 3750},
                    ],
                },
                {
                    "tStartMs": 4600,
                    "dDurationMs": 900,
                    "segs": [{"utf8": "[Music]", "tOffsetMs": 0}],
                },
            ]
        }
    )

    direct = parse_youtube_json3_to_asr_segments(sample_json3, language="en")
    assert len(direct) >= 2
    assert any("blow your mind." in s.text for s in direct)
    assert any("blow your wallet." in s.text for s in direct)
    assert all("[Music]" not in s.text or s.text.strip() == "[Music]" for s in direct)
    assert len(direct[0].words) > 0

    fetched_urls: list[str] = []

    def fake_download(url: str, headers=None, timeout: float = 15.0) -> str:
        fetched_urls.append(url)
        return sample_json3

    with patch("core.infra.subtitle.extractor._download_subtitle_text", side_effect=fake_download):
        res = extract_youtube_subtitle_segments(info_json, source_lang="en", target_lang="ko")

    assert res is not None
    assert fetched_urls == ["https://example.com/en-auto.json3"]
    assert "json3" in res.source_label
    assert len(res.segments[0].words) >= 2
    assert len(res.segments) >= 2


def test_parse_youtube_json3_punctuationless_pulls_back_dangling_clause_tail() -> None:
    """구두점 없는 유튜브 자동 CC(json3)에서 `as it` 같은 2단어 불완전 꼬리가 앞 세그먼트 끝에 매달리지 않고 다음 절로 넘어간다."""
    from core.infra.subtitle.extractor import parse_youtube_json3_to_asr_segments

    words = [
        ("and", 0), ("warm", 220), ("colors", 480), ("gravitate", 780),
        ("towards", 1120), ("orange", 1420),
        ("this", 2050), ("is", 2280), ("very", 2480), ("important", 2750),
        ("to", 3120), ("understand", 3320), ("in", 3740), ("photography", 3940),
        ("as", 4400), ("it", 4600), ("affects", 4820), ("the", 5120),
        ("mood", 5300), ("of", 5580), ("your", 5760), ("shot", 6020),
    ]
    payload = json.dumps(
        {
            "events": [
                {
                    "tStartMs": 10000,
                    "dDurationMs": 6800,
                    "segs": [{"utf8": w if i == 0 else f" {w}", "tOffsetMs": off} for i, (w, off) in enumerate(words)],
                }
            ]
        }
    )

    segs = parse_youtube_json3_to_asr_segments(payload, language="en")
    assert len(segs) >= 2
    for seg in segs[:-1]:
        low = seg.text.lower().strip()
        assert not low.endswith(" as it"), f"앞 세그먼트 끝에 불완전 꼬리 잔존: {seg.text!r}"
        assert not low.endswith(" as"), f"앞 세그먼트 끝에 전치사/접속사 잔존: {seg.text!r}"
    joined = " ".join(s.text for s in segs)
    assert "affects the mood of your shot" in joined
    assert all(s.end_sec > s.start_sec for s in segs)
    for prev, cur in zip(segs, segs[1:]):
        assert cur.start_sec >= prev.end_sec - 0.05


def test_preextracted_subtitles_loop_assigns_speaker_gender_when_diarization_enabled(tmp_path: Path) -> None:
    import wave
    import numpy as np

    settings = load_settings()
    settings.temp_dir = tmp_path / "tmp"
    settings.cache_db_path = tmp_path / "cache.sqlite3"

    sr = 16000
    t = np.linspace(0.0, 4.0, int(sr * 4.0), endpoint=False)
    # 저주파 F0=110Hz 남성 성도 공명 합성 파형
    sig = (0.55 * np.sin(2.0 * np.pi * 110.0 * t) + 0.35 * np.sin(2.0 * np.pi * 220.0 * t) + 0.15 * np.sin(2.0 * np.pi * 330.0 * t))
    pcm = (np.clip(sig, -1.0, 1.0) * 32767.0).astype("<i2")
    wav_src = tmp_path / "male.wav"
    with wave.open(str(wav_src), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())

    video = tmp_path / "male_talk.mp4"
    video.write_bytes(b"mp4")
    cues = ExtractedSubtitles(
        segments=[
            AsrSegment(index=1, start_sec=0.2, end_sec=2.0, text="Hey guys look at this.", language="en"),
        ],
        language="en",
        source_label="유튜브 자동 CC (en/json3)",
        is_auto=True,
    )

    session = LivePlayerSession(
        "cc-spk-test",
        LivePlayerOptions(
            video_path=video,
            source_lang="en",
            target_lang="ko",
            buffer_mode="lookahead_3m",
            lookahead_sec=60.0,
            batch_schedule=[2, 4, 8],
            use_translation_cache=False,
            use_saved_state=False,
            prefer_existing_subtitles=True,
            enable_speaker_diarization=True,
            media_duration_sec=10.0,
            subtitle_extractor=lambda: cues,
            chunk_audio_extractor=lambda dst, _f, _s, _d: (dst.write_bytes(wav_src.read_bytes()), dst)[1],
        ),
        settings,
        audio_extractor=_FailIfCalledAudio(duration_sec=10.0),
        asr_registry=_FailIfCalledAsrRegistry(),
        translator_registry=_DummyTranslatorRegistry(),
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    session.start()
    try:
        deadline = time.monotonic() + 10.0
        snap: dict = {}
        while time.monotonic() < deadline:
            snap, _ = session.subscribe_with_snapshot()
            if snap.get("segments"):
                break
            time.sleep(0.05)

        assert snap["segments"], "CC 패스트패스 세그먼트가 생성되어야 합니다"
        seg0 = snap["segments"][0]
        assert seg0["speaker"] != ""
        assert seg0["speaker_gender"] == "male"
        assert seg0["voice_id"].startswith("M")
    finally:
        session.stop()


class _FailIfCalledTranslatorRegistry:
    def get_translator(self, options):
        raise AssertionError("한국어 기존 자막 직출 경로에서는 번역기(LLM)를 로드하면 안 됩니다.")


def test_parse_multilang_smi_and_sidecar_korean_passthrough(tmp_path: Path) -> None:
    from core.infra.subtitle.extractor import extract_sidecar_subtitle_segments, parse_smi_subtitles

    smi_content = """<SAMI>
<HEAD>
<STYLE TYPE="text/css">
<!--
.KRCC { Name:한국어; lang:ko-KR; SAMIType:CC; }
.ENCC { Name:English; lang:en-US; SAMIType:CC; }
-->
</STYLE>
</HEAD>
<BODY>
<SYNC Start=7100>
  <P Class=KRCC>주인님
  <P Class=ENCC>MY LORD
<SYNC Start=8666>
  <P Class=KRCC>덤블도어에게 한 가지 예언이 전해졌습니다
  <P Class=ENCC>A PROPHECY HAS BEEN MADE TO DUMBLEDORE
<SYNC Start=11000>
  <P Class=KRCC>&nbsp;
  <P Class=ENCC>&nbsp;
</BODY>
</SAMI>
"""
    parsed = parse_smi_subtitles(smi_content, source_lang="en", target_lang="ko")
    assert parsed is not None
    assert parsed.already_translated is True
    assert parsed.pretranslated_segments is not None
    assert len(parsed.pretranslated_segments) == 2
    assert parsed.pretranslated_segments[0].source_text == "MY LORD"
    assert parsed.pretranslated_segments[0].translated_text == "주인님"
    assert parsed.pretranslated_segments[1].source_text == "A PROPHECY HAS BEEN MADE TO DUMBLEDORE"
    assert parsed.pretranslated_segments[1].translated_text == "덤블도어에게 한 가지 예언이 전해졌습니다"

    # 업로드 접두어(8자리 hex_)가 붙은 영상도 원본 이름의 .ko.smi + .en.smi 쌍을 자동 감지하고
    # prefer_existing_subtitles=False 상태에서도 번역기 호출 없이 즉시 출력되는지 검증
    video = tmp_path / "67050b0a_harry_potter.mp4"
    video.write_bytes(b"mp4")
    (tmp_path / "harry_potter.smi").write_text(smi_content, encoding="utf-8-sig")

    sidecar = extract_sidecar_subtitle_segments(video, source_lang="en", target_lang="ko")
    assert sidecar is not None
    assert sidecar.already_translated is True

    settings = load_settings()
    settings.temp_dir = tmp_path / "tmp"
    settings.cache_db_path = tmp_path / "cache.sqlite3"

    # 1) 배치 파이프라인: ASR 및 번역기 모두 호출하지 않고 즉시 출력
    service = PipelineService(
        settings,
        audio_extractor=_FailIfCalledAudio(duration_sec=15.0),
        asr_registry=_FailIfCalledAsrRegistry(),
        translator_registry=_FailIfCalledTranslatorRegistry(),
    )
    out_dir = tmp_path / "out"
    res = service.run(
        PipelineOptions(
            video_path=video,
            output_dir=out_dir,
            output_formats=["smi", "srt"],
            source_lang="en",
            target_lang="ko",
            prefer_existing_subtitles=False,
        )
    )
    assert res.stats["asr_skipped"] is True
    assert [s.translated_text for s in res.segments] == [
        "주인님",
        "덤블도어에게 한 가지 예언이 전해졌습니다",
    ]
    assert [s.source_text for s in res.segments] == [
        "MY LORD",
        "A PROPHECY HAS BEEN MADE TO DUMBLEDORE",
    ]

    # 2) 실시간 플레이어 세션: ASR 및 번역기 로드 없이 즉시 COMPLETED 및 한/영 세그먼트 제공
    session = LivePlayerSession(
        "smi-ko-passthrough",
        LivePlayerOptions(
            video_path=video,
            source_lang="en",
            target_lang="ko",
            use_saved_state=False,
            prefer_existing_subtitles=False,
            media_duration_sec=15.0,
        ),
        settings,
        audio_extractor=_FailIfCalledAudio(duration_sec=15.0),
        asr_registry=_FailIfCalledAsrRegistry(),
        translator_registry=_FailIfCalledTranslatorRegistry(),
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )
    session.start()
    try:
        deadline = time.monotonic() + 5.0
        snap: dict = {}
        while time.monotonic() < deadline:
            snap, _ = session.subscribe_with_snapshot()
            if snap.get("status") == LiveSessionStatus.COMPLETED.value:
                break
            time.sleep(0.03)
        assert snap.get("status") == LiveSessionStatus.COMPLETED.value
        assert [s["translated_text"] for s in snap["segments"]] == [
            "주인님",
            "덤블도어에게 한 가지 예언이 전해졌습니다",
        ]
        assert [s["source_text"] for s in snap["segments"]] == [
            "MY LORD",
            "A PROPHECY HAS BEEN MADE TO DUMBLEDORE",
        ]
    finally:
        session.stop()


def test_prefer_hardsub_ocr_and_smi_writer_split_files(tmp_path: Path, monkeypatch) -> None:
    """prefer_hardsub_ocr 활성화 시 하드섭 OCR이 호출되고, SMI 저장 시 .ko.smi/.en.smi/.txt가 자동 분리 생성되는지 검증."""
    from core.domain.models import SubtitleSegment
    from core.infra.subtitle.extractor import extract_local_subtitle_segments
    from core.infra.subtitle.hardsub_ocr import write_source_sidecar_files
    from core.infra.subtitle.writers import get_subtitle_writer
    import core.infra.subtitle.hardsub_ocr as hardsub_mod

    video = tmp_path / "67050b0a_episode01.mp4"
    video.write_bytes(b"mp4")

    ocr_asr_segs = [
        AsrSegment(index=1, start_sec=7.099, end_sec=8.400, text="MY LORD", language="en"),
        AsrSegment(
            index=2,
            start_sec=8.665,
            end_sec=10.800,
            text="A PROPHECY HAS BEEN MADE TO DUMBLEDORE",
            language="en",
        ),
    ]

    def _fake_hardsub(vpath, **kwargs):
        write_source_sidecar_files(Path(vpath), ocr_asr_segs, lang="en")
        return ExtractedSubtitles(
            segments=ocr_asr_segs,
            language="en",
            source_label="영상 하드섭 OCR (RapidOCR 30fps · 2문장)",
            is_auto=False,
            already_translated=False,
            available_languages=("en",),
        )

    monkeypatch.setattr(hardsub_mod, "extract_hardsub_subtitle_segments", _fake_hardsub)

    extracted = extract_local_subtitle_segments(
        video,
        source_lang="en",
        target_lang="ko",
        prefer_existing_subtitles=False,
        prefer_hardsub_ocr=True,
    )
    assert extracted is not None
    assert "하드섭 OCR" in extracted.source_label
    assert len(extracted.segments) == 2
    assert (tmp_path / "67050b0a_episode01.en.smi").is_file()
    assert (tmp_path / "episode01.en.smi").is_file()
    assert not (tmp_path / "episode01.en.txt").is_file()

    # SMI Writer 호출 시 다국어 통합 .smi 1종만 생성되고 .ko.smi/.en.smi/.txt는 불필요하게 중복 생성되지 않는지 확인
    sub_segs = [
        SubtitleSegment(
            index=1,
            start_sec=7.099,
            end_sec=8.400,
            source_text="MY LORD",
            translated_text="주인님",
            source_lang="en",
            target_lang="ko",
        ),
        SubtitleSegment(
            index=2,
            start_sec=8.665,
            end_sec=10.800,
            source_text="A PROPHECY HAS BEEN MADE TO DUMBLEDORE",
            translated_text="덤블도어에게 한 가지 예언이 전해졌습니다",
            source_lang="en",
            target_lang="ko",
        ),
    ]
    smi_out_dir = tmp_path / "smi_only_out"
    smi_out_dir.mkdir(parents=True, exist_ok=True)
    smi_writer = get_subtitle_writer("smi")
    smi_writer.write(sub_segs, smi_out_dir / "67050b0a_episode01.smi", title="episode01")

    for stem in ("67050b0a_episode01", "episode01"):
        assert (smi_out_dir / f"{stem}.smi").is_file()
        assert not (smi_out_dir / f"{stem}.ko.smi").is_file()
        assert not (smi_out_dir / f"{stem}.en.smi").is_file()
        assert not (smi_out_dir / f"{stem}.ko.txt").is_file()
        assert not (smi_out_dir / f"{stem}.en.txt").is_file()


def test_foreign_sidecar_smi_without_ko_auto_detected_and_translated_then_cached_as_ko_smi(
    tmp_path: Path,
) -> None:
    """외국어 사이드카(.en.smi 또는 .ja.smi)만 있고 .ko.smi가 없을 때:
    1) 옵션 체크 없이도 자동 감지하여 ASR을 건너뛰고 한국어 번역을 수행하고
    2) 번역 완료 시 같은 폴더에 .ko.smi / .smi를 자동 저장해 다음 실행부터는 무번역 즉시 출력하는지 검증합니다.
    """
    from core.infra.subtitle.extractor import extract_local_subtitle_segments

    video = tmp_path / "other_video.mp4"
    video.write_bytes(b"fake-video")
    en_smi = tmp_path / "other_video.en.smi"
    en_smi.write_text(
        "<SAMI>\n<HEAD><STYLE TYPE=\"text/css\"><!--\n"
        ".ENUSCC { Name:English; lang:en-US; }\n"
        "--></STYLE></HEAD>\n<BODY>\n"
        "<SYNC Start=1000><P Class=ENUSCC>Hello Hogwarts\n"
        "<SYNC Start=3000><P Class=ENUSCC>&nbsp;\n"
        "<SYNC Start=3500><P Class=ENUSCC>Welcome back\n"
        "<SYNC Start=5500><P Class=ENUSCC>&nbsp;\n"
        "</BODY>\n</SAMI>\n",
        encoding="utf-8",
    )

    # 1단계: .en.smi만 존재할 때 prefer_existing_subtitles=False 상태에서도 자동 인식 (already_translated=False)
    extracted_first = extract_local_subtitle_segments(
        video,
        source_lang="auto",
        target_lang="ko",
        prefer_existing_subtitles=False,
    )
    assert extracted_first is not None
    assert extracted_first.already_translated is False
    assert extracted_first.language == "en"
    assert [s.text for s in extracted_first.segments] == ["Hello Hogwarts", "Welcome back"]

    # LivePlayerSession에서 ASR 없이 번역기가 호출되고 완료 후 .ko.smi가 같은 폴더에 자동 생성되는지 확인
    settings = load_settings()
    settings.temp_dir = tmp_path / "tmp"
    settings.cache_db_path = tmp_path / "cache.sqlite3"
    session = LivePlayerSession(
        "foreign-sidecar-translate-test",
        LivePlayerOptions(
            video_path=video,
            source_lang="auto",
            target_lang="ko",
            buffer_mode="full",
            lookahead_sec=60.0,
            batch_schedule=[4],
            use_translation_cache=False,
            use_saved_state=False,
            prefer_existing_subtitles=False,
            media_duration_sec=10.0,
        ),
        settings,
        audio_extractor=_FailIfCalledAudio(duration_sec=10.0),
        asr_registry=_FailIfCalledAsrRegistry(),
        translator_registry=_DummyTranslatorRegistry(),
        cache_repo=SqliteTranslationCache(settings.cache_db_path),
    )

    session.start()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            snap, _ = session.subscribe_with_snapshot()
            if snap["status"] == LiveSessionStatus.COMPLETED.value:
                break
            time.sleep(0.05)

        snap, _ = session.subscribe_with_snapshot()
        assert snap["status"] == LiveSessionStatus.COMPLETED.value
        assert [s["translated_text"] for s in snap["segments"]] == [
            "[KO:en] Hello Hogwarts",
            "[KO:en] Welcome back",
        ]
    finally:
        session.stop()

    # 번역 완료 후 같은 폴더에 한/영 통합 .smi 가 자동 생성되었는지 확인
    assert (tmp_path / "other_video.smi").is_file()
    assert not (tmp_path / "other_video.ko.smi").is_file()

    # 2단계: 이제 통합 .smi(KRCC+ENCC)가 존재하므로 다시 열면 번역 없이 즉시 출력(already_translated=True)
    extracted_second = extract_local_subtitle_segments(
        video,
        source_lang="auto",
        target_lang="ko",
        prefer_existing_subtitles=False,
    )
    assert extracted_second is not None
    assert extracted_second.already_translated is True
    assert [s.translated_text for s in extracted_second.pretranslated_segments] == [
        "[KO:en] Hello Hogwarts",
        "[KO:en] Welcome back",
    ]
    assert [s.source_text for s in extracted_second.pretranslated_segments] == [
        "Hello Hogwarts",
        "Welcome back",
    ]


def test_youtube_track_selector_rejects_tlang_autotranslated_and_uses_orig_hint(tmp_path: Path) -> None:
    """URL에 tlang= 이 포함된 유튜브 자동번역 트랙(en/ja 등)을 원어로 오인하지 않고, 미기재 언어도 자동자막 힌트로 정합합니다."""
    from core.infra.subtitle.extractor import extract_youtube_subtitle_segments, inspect_youtube_subtitle_tracks

    # 1) 한국어 영상에서 자동번역 tlang=en / tlang=ja 만 있고 원어는 ko-orig 일 때:
    #    inspect_youtube_subtitle_tracks 는 auto_langs=['ko'] 만 반환해야 하며, auto 추출 시 tlang=en 을 고르지 않아야 함
    ko_info = tmp_path / "ko_video.info.json"
    ko_info.write_text(
        json.dumps(
            {
                "id": "ko123",
                "language": "ko",
                "subtitles": {},
                "automatic_captions": {
                    "zh-Hans": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=ko&tlang=zh-Hans"}],
                    "en": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=ko&tlang=en"}],
                    "ja": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=ko&tlang=ja"}],
                    "ko-orig": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?v=ko123&lang=ko&caps=asr"}],
                    "ko": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?v=ko123&lang=ko&caps=asr"}],
                },
            }
        ),
        encoding="utf-8",
    )
    meta = inspect_youtube_subtitle_tracks(ko_info)
    assert meta["auto_langs"] == ["ko"]

    with patch("core.infra.subtitle.extractor._download_subtitle_text") as dl_mock:
        picked_ko_vid = extract_youtube_subtitle_segments(ko_info, source_lang="auto", target_lang="ko")
    assert picked_ko_vid is None
    assert dl_mock.call_count == 0

    # 2) payload["language"] 가 비어 있고 공식 CC가 en/ja 두 개일 때, automatic_captions 의 ja-orig 를 힌트로 ja CC 선택
    multi_cc_info = tmp_path / "multi_cc.info.json"
    multi_cc_info.write_text(
        json.dumps(
            {
                "id": "mc123",
                "language": "",
                "subtitles": {
                    "en": [{"ext": "vtt", "url": "https://example.com/en.vtt"}],
                    "ja": [{"ext": "vtt", "url": "https://example.com/ja.vtt"}],
                },
                "automatic_captions": {
                    "ja-orig": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?lang=ja"}],
                    "en": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?lang=ja&tlang=en"}],
                },
            }
        ),
        encoding="utf-8",
    )
    fetched: list[str] = []

    def _fake_dl(url: str, headers=None, timeout: float = 15.0) -> str:
        fetched.append(url)
        return "WEBVTT\n\n00:00.500 --> 00:02.000\nこんにちは\n"

    with patch("core.infra.subtitle.extractor._download_subtitle_text", side_effect=_fake_dl):
        res_multi = extract_youtube_subtitle_segments(multi_cc_info, source_lang="auto", target_lang="ko")
    assert res_multi is not None
    assert res_multi.language == "ja"
    assert fetched == ["https://example.com/ja.vtt"]


def test_extract_youtube_subtitle_prefers_official_target_then_auto_target_fallback(tmp_path: Path) -> None:
    """유튜브 공식 더빙 시 목표 언어 일반 자막을 최우선으로 고르고, 없으면 생성/자동번역 자막으로 폴백합니다."""
    from core.infra.subtitle.extractor import extract_youtube_subtitle_segments, inspect_youtube_subtitle_tracks

    both_info = tmp_path / "dub_both_subs.info.json"
    both_info.write_text(
        json.dumps(
            {
                "id": "dub1",
                "language": "en",
                "subtitles": {
                    "en": [{"ext": "vtt", "url": "https://example.com/en.vtt"}],
                    "ko": [{"ext": "vtt", "url": "https://example.com/ko_official.vtt"}],
                },
                "automatic_captions": {
                    "en-orig": [{"ext": "vtt", "url": "https://example.com/en_auto.vtt"}],
                    "ko": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?lang=en&tlang=ko"}],
                },
            }
        ),
        encoding="utf-8",
    )

    def _dl_both(url: str, headers=None, timeout: float = 15.0) -> str:
        if "ko_official" in url:
            return "WEBVTT\n\n00:00.500 --> 00:02.000\n유튜버 일반 한국어 자막\n"
        return "WEBVTT\n\n00:00.500 --> 00:02.000\nCreator English caption\n"

    with patch("core.infra.subtitle.extractor._download_subtitle_text", side_effect=_dl_both):
        res_official = extract_youtube_subtitle_segments(
            both_info,
            source_lang="en",
            target_lang="ko",
            allow_auto_captions=True,
            prefer_target_lang=True,
        )
    assert res_official is not None
    assert res_official.already_translated is True
    assert res_official.is_auto is False
    assert "유튜버 일반 한국어 자막" in res_official.pretranslated_segments[0].translated_text

    # 일반 한국어 자막 없이 영어 일반 자막 + 한국어 자동 생성·번역 자막만 있는 경우 -> 한국어 생성 자막 우선 폴백 + 영어 원문 페어링
    auto_only_info = tmp_path / "dub_auto_sub.info.json"
    auto_only_info.write_text(
        json.dumps(
            {
                "id": "dub2",
                "language": "en",
                "subtitles": {
                    "en": [{"ext": "vtt", "url": "https://example.com/en.vtt"}],
                },
                "automatic_captions": {
                    "en-orig": [{"ext": "vtt", "url": "https://example.com/en_auto.vtt"}],
                    "ko": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?lang=en&tlang=ko"}],
                },
            }
        ),
        encoding="utf-8",
    )
    insp = inspect_youtube_subtitle_tracks(auto_only_info)
    assert insp["auto_langs"] == ["en"]
    assert "ko" in insp["auto_target_langs"]

    def _dl_auto(url: str, headers=None, timeout: float = 15.0) -> str:
        if "tlang=ko" in url:
            return "WEBVTT\n\n00:00.500 --> 00:02.000\n자동 생성 한국어 자막\n"
        return "WEBVTT\n\n00:00.500 --> 00:02.000\nOriginal English line\n"

    with patch("core.infra.subtitle.extractor._download_subtitle_text", side_effect=_dl_auto):
        res_auto = extract_youtube_subtitle_segments(
            auto_only_info,
            source_lang="en",
            target_lang="ko",
            allow_auto_captions=True,
            prefer_target_lang=True,
        )
    assert res_auto is not None
    assert res_auto.already_translated is True
    assert res_auto.is_auto is True
    assert res_auto.language == "en"
    assert res_auto.pretranslated_segments[0].source_text == "Original English line"
    assert res_auto.pretranslated_segments[0].translated_text == "자동 생성 한국어 자막"


# ══════════════════════════════════════════════════════════════════════════════
# [test_session_lifecycle.py]
# ══════════════════════════════════════════════════════════════════════════════

from dataclasses import replace
from threading import Event, Thread

import pytest

from config import ASR_PRESETS, AppSettings
from core.domain.models import LivePlayerOptions, LiveSessionStatus, SubtitleSegment
from core.infra.repository.session_state_repo import build_live_state_key
from core.service.live_player_service import LivePlayerManager
from core.service.translation_helper import translation_cache_identity


def make_manager(tmp_path):
    settings = AppSettings(
        retained_player_sessions=2,
        cache_db_path=tmp_path / 'translation.db',
        session_state_db_path=tmp_path / 'states.db',
        temp_dir=tmp_path / 'tmp',
        models_cache_dir=tmp_path / 'models',
    )
    video = tmp_path / 'video.mp4'
    video.write_bytes(b'video')
    return LivePlayerManager(settings), LivePlayerOptions(video_path=video), settings


@pytest.mark.parametrize('changed', [
    {'apply_audio_filter': False}, {'enable_hallucination_filter': False},
    {'max_line_chars': 14}, {'translator_model': 'different/model'},
    {'prefer_existing_subtitles': True}, {'prefer_hardsub_ocr': True},
])
def test_saved_subtitles_do_not_restore_after_quality_settings_change(tmp_path, changed):
    manager, options, _ = make_manager(tmp_path)
    original = manager.create_session(options, auto_start=False)
    original.duration_sec = 10
    original._intervals.add(0, 10)
    original._segments = [SubtitleSegment(1, 0.1, 1.0, 'hello', '안녕')]
    original.status = LiveSessionStatus.COMPLETED
    original._persist_state()
    unchanged = manager.create_session(replace(options, buffer_mode='full', lookahead_sec=0), auto_start=False)
    assert unchanged.restored_from_save
    changed_session = manager.create_session(replace(options, **changed), auto_start=False)
    assert not changed_session.restored_from_save
    assert changed_session.get_segments_sorted() == []


def test_model_defaults_preset_parameters_and_remote_endpoint_affect_identity(tmp_path, monkeypatch):
    _, options, settings = make_manager(tmp_path)
    before = build_live_state_key(options, settings)
    monkeypatch.setitem(ASR_PRESETS[options.asr_preset], 'beam_size', 123)
    assert build_live_state_key(options, settings) != before
    remote = replace(options, translator_backend='openai_compat')
    endpoint_change = replace(remote, llm_base_url='http://localhost:12345/v1')
    assert build_live_state_key(remote, settings) != build_live_state_key(endpoint_change, settings)
    assert translation_cache_identity(remote, settings) != translation_cache_identity(endpoint_change, settings)
    assert build_live_state_key(remote, settings) != build_live_state_key(remote, settings.model_copy(update={'llm_model': 'new-model'}))


def test_repeated_sessions_are_bounded_and_latest_remains_exportable(tmp_path):
    manager, options, _ = make_manager(tmp_path)
    sessions = [manager.create_session(options, auto_start=False) for _ in range(12)]
    assert len(manager._sessions) == 2
    assert manager.get_session(sessions[0].session_id) is None
    assert manager.get_session(sessions[-1].session_id) is sessions[-1]
    assert manager.stop_session(sessions[-1].session_id)
    assert manager.get_session(sessions[-1].session_id) is sessions[-1]


def test_retention_does_not_release_running_workers_or_connected_sessions(tmp_path):
    manager, options, _ = make_manager(tmp_path)
    original = manager.create_session(options, auto_start=False)
    _, subscription = original.subscribe_with_snapshot()
    release = Event()
    original._worker = Thread(target=release.wait, daemon=True)
    original._worker.start()
    try:
        for _ in range(4):
            manager.create_session(options, auto_start=False)
        assert manager.get_session(original.session_id) is original
        original.unsubscribe(subscription)
        manager.create_session(options, auto_start=False)
        assert manager.get_session(original.session_id) is original
    finally:
        release.set()
        original._worker.join(timeout=2)
    manager.create_session(options, auto_start=False)
    assert manager.get_session(original.session_id) is None


def test_console_shutdown_saves_progress_before_workers_exit(tmp_path):
    manager, options, _ = make_manager(tmp_path)
    session = manager.create_session(options, auto_start=False)
    session.duration_sec = 10
    session._intervals.add(0, 5)
    session._segments = [SubtitleSegment(1, 0.1, 1.0, 'hello', '안녕')]
    assert manager.stop_all(timeout=0.2)
    assert session.stop_flag
    restored = manager._state_repo.load(session._state_key)
    assert restored is not None
    assert restored.intervals == [(0.0, 5.0)]
    assert restored.segments[0].translated_text == '안녕'


@pytest.mark.parametrize('changed', ['prefer_existing_subtitles', 'prefer_hardsub_ocr'])
def test_input_switch_ignores_even_edited_backup_and_keeps_previous_edits(tmp_path, changed):
    import json

    manager, options, _ = make_manager(tmp_path)
    original = manager.create_session(options, auto_start=False)
    original.duration_sec = 10
    original._intervals.add(0, 10)
    original._segments = [SubtitleSegment(1, 0, 1, 'old', '직접 교정')]
    original._has_user_edits = True
    original._user_edited_indices = {1}
    original.status = LiveSessionStatus.COMPLETED
    original._persist_state()
    backup = tmp_path / 'video.substream.json'
    previous = backup.read_bytes()

    changed_session = manager.create_session(replace(options, **{changed: True}), auto_start=False)
    assert not changed_session.restored_from_save
    assert not changed_session._preloaded_completed
    changed_session._segments = [SubtitleSegment(1, 0, 1, 'new', '새 입력 번역')]
    changed_session.duration_sec = 10
    changed_session._intervals.add(0, 10)
    changed_session.status = LiveSessionStatus.COMPLETED
    changed_session._persist_state()
    archived = list(tmp_path.glob('video.substream.saved-*.json'))
    assert len(archived) == 1
    assert archived[0].read_bytes() == previous
    assert json.loads(backup.read_text(encoding='utf-8'))['options']['subtitle_input'][changed]
    assert manager._state_repo.load(original._state_key).segments[0].translated_text == '직접 교정'


def test_legacy_edited_backup_restores_for_default_input_but_not_ocr(tmp_path):
    import json

    manager, options, _ = make_manager(tmp_path)
    backup = tmp_path / 'video.substream.json'
    backup.write_text(json.dumps({
        'media': {'source_lang': 'ja', 'target_lang': 'ko', 'duration_sec': 10},
        'has_user_edits': True, 'is_completed': True, 'intervals': [[0, 10]],
        'segments': [{'index': 1, 'start_sec': 0, 'end_sec': 1,
                      'source_text': 'source', 'translated_text': '옛 교정본', 'user_edited': True}],
    }), encoding='utf-8')
    loaded = manager.create_session(options, auto_start=False)
    assert loaded.restored_from_save
    assert loaded.get_segments_sorted()[0].translated_text == '옛 교정본'
    assert not manager.create_session(replace(options, prefer_hardsub_ocr=True), auto_start=False).restored_from_save


def test_explicit_ocr_runs_despite_existing_korean_sidecar(tmp_path, monkeypatch):
    from core.domain.models import AsrSegment
    from core.infra.subtitle.extractor import ExtractedSubtitles, extract_local_subtitle_segments

    video = tmp_path / 'video.mp4'
    video.touch()
    (tmp_path / 'video.ko.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\n이전 한국어\n', encoding='utf-8')
    fresh = ExtractedSubtitles([AsrSegment(1, 0, 1, 'fresh OCR')], 'en', 'OCR')
    calls = []
    def ocr(*args, **kwargs):
        calls.append(kwargs)
        return fresh
    monkeypatch.setattr('core.infra.subtitle.hardsub_ocr.extract_hardsub_subtitle_segments', ocr)
    assert extract_local_subtitle_segments(video, prefer_hardsub_ocr=True) is fresh
    assert len(calls) == 1
    normal = extract_local_subtitle_segments(video)
    assert normal.already_translated


def test_failed_translation_never_becomes_completed_player_state(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from core.domain.models import AsrSegment
    from core.infra.subtitle.extractor import ExtractedSubtitles

    manager, options, _ = make_manager(tmp_path)
    options = replace(options, source_lang='en', media_duration_sec=10, buffer_mode='full')
    session = manager.create_session(options, auto_start=False)
    tr = Mock()
    tr.translate_batch.return_value = ['']
    session._translator_registry = Mock()
    session._translator_registry.get_translator.return_value = tr
    monkeypatch.setattr(session, '_try_extract_existing_subtitles', lambda _: ExtractedSubtitles(
        [AsrSegment(1, 0, 2, 'We leave now.', language='en')], 'en', 'test source',
    ))
    session.start()
    session._worker.join(timeout=5)
    assert not session._worker.is_alive()
    assert session.status == LiveSessionStatus.FAILED
    assert '1번' in session.error
    assert session.get_segments_sorted() == []
    assert session._intervals.to_list() == []
    assert manager._cache.get_stats()['count'] == 0
    restored = manager.create_session(options, auto_start=False)
    assert not restored._preloaded_completed


def test_retranslate_only_rerun_and_ignore_sidecar(tmp_path) -> None:
    from unittest.mock import Mock
    from core.domain.models import SavedSessionState, SubtitleSegment
    from core.infra.subtitle.extractor import extract_local_subtitle_segments

    manager, options, _ = make_manager(tmp_path)
    video = options.video_path
    (tmp_path / 'video.ko.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\n옛 한국어\n', encoding='utf-8')
    assert extract_local_subtitle_segments(video, ignore_sidecar=True, prefer_existing_subtitles=False) is None

    # 완료된 기존 세션을 DB에 저장한 뒤, preferred_register='polite' 로 번역만 재실행
    orig_key = 'orig-state-key'
    manager._state_repo.save(
        SavedSessionState(
            state_key=orig_key,
            video_path=str(video.resolve()),
            duration_sec=10.0,
            playback_sec=5.0,
            detected_language='en',
            source_lang='en',
            target_lang='ko',
            intervals=[(0.0, 10.0)],
            segments=[
                SubtitleSegment(1, 0.5, 2.5, 'I think it is good.', '좋은 것 같아.', 'en', 'ko', speaker='S1'),
                SubtitleSegment(2, 3.0, 5.0, 'You need this cable.', '케이블이 필요해.', 'en', 'ko', speaker='S1'),
            ],
            is_completed=True,
        )
    )

    tr = Mock()
    tr.translate_batch.return_value = ['좋은 것 같아.', '이 케이블이 필요해.']
    manager._translator_registry = Mock()
    manager._translator_registry.get_translator.return_value = tr

    rerun_opts = replace(
        options,
        source_lang='en',
        buffer_mode='full',
        rerun_mode='retranslate_only',
        ignore_saved_state=True,
        preferred_register='polite',
        use_translation_cache=False,
    )
    rerun_session = manager.create_session(rerun_opts, auto_start=True)
    rerun_session._worker.join(timeout=5)
    assert not rerun_session._worker.is_alive()
    assert rerun_session.status == LiveSessionStatus.COMPLETED
    segs = rerun_session.get_segments_sorted()
    assert [s.translated_text for s in segs] == ['좋은 것 같아요.', '이 케이블이 필요해요.']
    assert [s.speaker for s in segs] == ['S1', 'S1']


def test_corrupted_glued_latin_saved_session_is_not_restored(tmp_path):
    """과거 띄어쓰기 유실 버그가 포함된 미편집 저장 세션은 자동 복원하지 않고 새로 생성해야 합니다."""
    manager, options, _ = make_manager(tmp_path)
    session = manager.create_session(options, auto_start=False)
    session.duration_sec = 20.0
    session._intervals.add(0.0, 20.0)
    session._segments = [
        SubtitleSegment(1, 0.5, 4.0, 'Afteralittlebreak,somescouting,andsomedinner,', '잠깐 쉬고 저녁을 먹었어.', 'en', 'ko'),
    ]
    session.status = LiveSessionStatus.COMPLETED
    session._persist_state()

    reopened = manager.create_session(options, auto_start=False)
    assert reopened.restored_from_save is False
    assert reopened.get_segments_sorted() == []
