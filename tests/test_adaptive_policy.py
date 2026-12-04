"""Phase 2: 예측형 적응 제어(AdaptiveDegradationController, 필수 품질 게이트 보존, 세션 연동) 테스트."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from config import AppSettings
from core.domain.adaptive_policy import (
    LIFECYCLE_PAUSED,
    LIFECYCLE_PLAYING,
    LIFECYCLE_SEEKING,
    LIFECYCLE_STARTUP,
    STATE_CAUTION,
    STATE_CRITICAL,
    STATE_EMERGENCY,
    STATE_NORMAL,
    AdaptiveDegradationController,
    AdaptiveThresholds,
)
from core.domain.models import AsrSegment, LivePlayerOptions
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.service.live_player_service import LivePlayerSession
from core.service.translation_helper import translate_chunk_with_cache


def test_adaptive_controller_hysteresis_emergency_and_stepwise_recovery() -> None:
    th = AdaptiveThresholds(
        caution_buffer_sec=16.0,
        caution_t_empty_sec=60.0,
        critical_buffer_sec=8.0,
        critical_t_empty_sec=30.0,
        emergency_buffer_sec=3.0,
        emergency_t_empty_sec=10.0,
        recovery_buffer_margin_sec=4.0,
        recovery_t_empty_margin_sec=15.0,
        degrade_consecutive_hits=3,
        min_hold_sec=5.0,
        recovery_stable_sec=10.0,
    )
    ctrl = AdaptiveDegradationController(th)

    # 1) 초기 샘플: NORMAL
    d0 = ctrl.evaluate(25.0, 120.0, 100.0, generation_id=1)
    assert d0.state == STATE_NORMAL
    assert d0.defer_low_risk_reflection is False

    # 2) T_empty 기반 위험 1·2회차에는 아직 NORMAL 유지 (3회 연속 + min_hold 필요)
    assert ctrl.evaluate(12.0, 40.0, 102.0, generation_id=1).state == STATE_NORMAL
    assert ctrl.evaluate(12.0, 40.0, 104.0, generation_id=1).state == STATE_NORMAL
    # 3회 연속 + min_hold(5초) 경과 시 CAUTION 강등
    d_caut = ctrl.evaluate(12.0, 40.0, 106.0, generation_id=1)
    assert d_caut.state == STATE_CAUTION
    assert d_caut.defer_low_risk_reflection is True
    assert d_caut.defer_background_enrichment is True
    assert d_caut.emergency_essential_only is False

    # 3) EMERGENCY는 min_hold/3회 대기 없이 즉시 강등
    d_emg = ctrl.evaluate(2.5, 8.0, 107.0, generation_id=1)
    assert d_emg.state == STATE_EMERGENCY
    assert d_emg.emergency_essential_only is True

    # 4) 일시정지/만충 idle은 상태를 흔들지 않음
    assert ctrl.evaluate(2.0, 5.0, 108.0, generation_id=1, paused=True).state == STATE_EMERGENCY
    assert ctrl.evaluate(30.0, None, 109.0, generation_id=1, buffer_full=True).state == STATE_EMERGENCY

    # 5) 복구 마진(+4s / +15s) 미달(B=5.0)로는 복구 시작 안 됨
    assert ctrl.evaluate(5.0, 20.0, 115.0, generation_id=1).state == STATE_EMERGENCY
    # B >= 7.0, T_empty >= 25.0 충족해도 10초 안정화 전에는 EMERGENCY 유지
    assert ctrl.evaluate(25.0, 120.0, 116.0, generation_id=1).state == STATE_EMERGENCY
    assert ctrl.evaluate(25.0, 120.0, 125.0, generation_id=1).state == STATE_EMERGENCY
    # 10초 연속 안정 충족 시 한 단계씩(EMERGENCY -> CRITICAL) 복구
    assert ctrl.evaluate(25.0, 120.0, 126.5, generation_id=1).state == STATE_CRITICAL
    # 다시 10초 안정 후 CAUTION으로 한 단계 복구
    assert ctrl.evaluate(25.0, 120.0, 127.0, generation_id=1).state == STATE_CRITICAL
    assert ctrl.evaluate(25.0, 120.0, 137.5, generation_id=1).state == STATE_CAUTION
    # 다시 10초 안정 후 NORMAL 복귀
    assert ctrl.evaluate(25.0, 120.0, 138.0, generation_id=1).state == STATE_CAUTION
    assert ctrl.evaluate(25.0, 120.0, 148.5, generation_id=1).state == STATE_NORMAL

    # 6) generation_id 변경(Seek) 시 즉시 NORMAL 초기화
    ctrl.evaluate(2.0, 5.0, 150.0, generation_id=1)
    assert ctrl.state == STATE_EMERGENCY
    assert ctrl.evaluate(25.0, 100.0, 151.0, generation_id=2).state == STATE_NORMAL


def test_defer_low_risk_reflection_keeps_mandatory_checks(tmp_path: Path) -> None:
    calls: list[str] = []

    class Translator:
        def translate_batch(self, texts: list[str], **_kwargs: Any) -> list[str]:
            out = []
            for t in texts:
                if "minutes" in t:
                    out.append("20분 기다려 줘.")  # quantity_mismatch (필수)
                elif "not" in t:
                    out.append("그것은 사실이야.")  # missing_negation (필수)
                else:
                    out.append("당신이 그것을 보게 될 것입니다.")  # stiff_calque (저위험)
            return out

        def refine_batch(self, texts: list[str], drafts: list[str], **_kwargs: Any) -> list[str]:
            calls.extend(texts)
            return [
                "30분 기다려 줘." if "minutes" in t else "그것은 사실이 아니야."
                for t in texts
            ]

    segs = [
        AsrSegment(1, 0.0, 2.0, "Wait thirty minutes.", language="en"),
        AsrSegment(2, 2.0, 4.0, "I am sure this is not going to work.", language="en"),
        AsrSegment(3, 4.0, 6.0, "You will see it soon.", language="en"),
    ]
    res = translate_chunk_with_cache(
        segs,
        Translator(),  # type: ignore[arg-type]
        SqliteTranslationCache(tmp_path / "adaptive.db"),
        source_lang="en",
        target_lang="ko",
        model_cache_key="adaptive-test",
        use_cache=False,
        reflection_pass=False,
        selective_reflection=True,
        defer_low_risk_reflection=True,
        context_before=[],
    )
    assert set(calls) == {"Wait thirty minutes.", "I am sure this is not going to work."}
    assert "You will see it soon." not in calls
    assert "30분" in res[0].translated_text
    assert "아니야" in res[1].translated_text


def test_live_session_adaptive_feature_flag_and_heartbeat_transitions(tmp_path: Path) -> None:
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"00")

    class _NoopExtractor:
        def get_media_duration(self, _p: Path) -> float:
            return 120.0

        def extract_pcm16_wav(self, *_args: Any, **_kwargs: Any) -> Path:
            raise AssertionError("not called")

    class _NoopCache:
        def get(self, *_a: Any, **_kw: Any) -> None:
            return None

        def put(self, *_a: Any, **_kw: Any) -> None:
            return None

    # 1) 기본값(True)에서는 상시 활성화, 명시적 False 지정 시에만 비활성
    assert AppSettings(_env_file=None).enable_adaptive_degradation is True
    sess_off = LivePlayerSession(
        session_id="adaptive_off",
        options=LivePlayerOptions(
            video_path=video,
            media_duration_sec=120.0,
            enable_adaptive_degradation=False,
        ),
        settings=AppSettings(_env_file=None),
        audio_extractor=_NoopExtractor(),
        asr_registry=None,  # type: ignore[arg-type]
        translator_registry=None,  # type: ignore[arg-type]
        cache_repo=_NoopCache(),
    )
    hb_off = sess_off.heartbeat(10.0, paused=False, tts_active=True, tts_buffer_sec=1.5, tts_production_rate=0.2)
    assert hb_off["telemetry"]["adaptive_enabled"] is False
    assert hb_off["telemetry"]["adaptive_state"] == STATE_NORMAL

    # 2) 세션 기본 활성 시 TTS 버퍼 위급(B=1.5s)에 즉시 EMERGENCY 진입 후 Seek 시 복귀
    sess_on = LivePlayerSession(
        session_id="adaptive_on",
        options=LivePlayerOptions(
            video_path=video,
            media_duration_sec=120.0,
        ),
        settings=AppSettings(_env_file=None),
        audio_extractor=_NoopExtractor(),
        asr_registry=None,  # type: ignore[arg-type]
        translator_registry=None,  # type: ignore[arg-type]
        cache_repo=_NoopCache(),
    )
    with sess_on._cond:
        sess_on._intervals.add(0.0, 25.0)
    hb_on = sess_on.heartbeat(10.0, paused=False, tts_active=True, tts_buffer_sec=1.5, tts_production_rate=0.2)
    assert hb_on["telemetry"]["adaptive_enabled"] is True
    assert hb_on["telemetry"]["adaptive_state"] == STATE_EMERGENCY
    seek_res = sess_on.seek(60.0)
    assert seek_res["telemetry"]["adaptive_state"] == STATE_NORMAL


def test_p31b_startup_seeking_paused_lifecycle_separation(tmp_path: Path) -> None:
    ctrl = AdaptiveDegradationController()
    # 1) STARTUP에서는 B=0.0s여도 EMERGENCY로 강등하지 않고 startup_fast_path 반환
    d_startup = ctrl.evaluate(0.0, 0.0, 10.0, generation_id=1, lifecycle=LIFECYCLE_STARTUP)
    assert d_startup.state == STATE_NORMAL
    assert d_startup.lifecycle == LIFECYCLE_STARTUP
    assert d_startup.startup_fast_path is True
    assert d_startup.reason == "startup_fast_path"
    assert d_startup.prioritize_near_playback is True
    assert d_startup.defer_low_risk_reflection is True
    assert d_startup.emergency_essential_only is False

    # 2) SEEKING에서도 B=0.0s만으로 EMERGENCY 진입하지 않음
    d_seek = ctrl.evaluate(0.0, 0.0, 12.0, generation_id=2, lifecycle=LIFECYCLE_SEEKING)
    assert d_seek.state == STATE_NORMAL
    assert d_seek.lifecycle == LIFECYCLE_SEEKING
    assert d_seek.reason == "seeking_fast_path"
    assert d_seek.emergency_essential_only is False

    # 3) 실제 PLAYING 중 B=0.0s 버퍼 고갈만 EMERGENCY 진입 허용
    d_play_emg = ctrl.evaluate(0.0, 0.0, 14.0, generation_id=2, lifecycle=LIFECYCLE_PLAYING)
    assert d_play_emg.state == STATE_EMERGENCY
    assert d_play_emg.lifecycle == LIFECYCLE_PLAYING
    assert d_play_emg.emergency_essential_only is True

    # 4) PAUSED 상태 전환 시 상태 고착/오작동 방지
    d_paused = ctrl.evaluate(0.0, 0.0, 15.0, generation_id=2, paused=True, lifecycle=LIFECYCLE_PLAYING)
    assert d_paused.lifecycle == LIFECYCLE_PAUSED
    assert d_paused.reason == "paused"

    # 5) LivePlayerSession 단위 검증: 첫 자막 도착 전 position=0.0 heartbeat는 STARTUP 유지
    video = tmp_path / "sample2.mp4"
    video.write_bytes(b"00")

    class _NoopExtractor:
        def get_media_duration(self, _p: Path) -> float:
            return 120.0

    class _NoopCache:
        def get(self, *_a: Any, **_kw: Any) -> None:
            return None

        def put(self, *_a: Any, **_kw: Any) -> None:
            return None

    sess = LivePlayerSession(
        session_id="startup_sep",
        options=LivePlayerOptions(video_path=video, media_duration_sec=120.0, enable_adaptive_degradation=True),
        settings=AppSettings(_env_file=None),
        audio_extractor=_NoopExtractor(),
        asr_registry=None,  # type: ignore[arg-type]
        translator_registry=None,  # type: ignore[arg-type]
        cache_repo=_NoopCache(),
    )
    hb_start = sess.heartbeat(0.0, paused=False, tts_active=True, tts_buffer_sec=0.0, tts_production_rate=None)
    assert hb_start["telemetry"]["lifecycle"] == LIFECYCLE_STARTUP
    assert hb_start["telemetry"]["adaptive_state"] == STATE_NORMAL
    assert hb_start["telemetry"]["startup_fast_path"] is True
    assert hb_start["telemetry"]["deferred_low_risk_reflection_count"] == 0

    # 6) 재생 진행(position > 0.5) 또는 STARTUP 장기 대기(25s 초과) 시 startup_fast_path 고착 방지
    hb_prog = sess.heartbeat(1.2, paused=False, tts_active=True, tts_buffer_sec=0.0, tts_production_rate=None)
    assert hb_prog["telemetry"]["lifecycle"] == LIFECYCLE_PLAYING
    assert hb_prog["telemetry"]["startup_fast_path"] is False

    sess.options.playback_handoff = True
    hb_handoff = sess.heartbeat(60.0, paused=False, tts_active=True, tts_buffer_sec=0.0, tts_production_rate=None)
    assert hb_handoff["telemetry"]["lifecycle"] == LIFECYCLE_STARTUP
    assert hb_handoff["telemetry"]["startup_fast_path"] is True

    sess_stall = LivePlayerSession(
        session_id="startup_timeout",
        options=LivePlayerOptions(video_path=video, media_duration_sec=120.0, enable_adaptive_degradation=True),
        settings=AppSettings(_env_file=None),
        audio_extractor=_NoopExtractor(),
        asr_registry=None,  # type: ignore[arg-type]
        translator_registry=None,  # type: ignore[arg-type]
        cache_repo=_NoopCache(),
    )
    sess_stall.heartbeat(0.0, paused=False, tts_active=True, tts_buffer_sec=0.0, tts_production_rate=None)
    sess_stall._startup_entered_mono = 1.0  # type: ignore[attr-defined]
    hb_after_25s = sess_stall.heartbeat(0.0, paused=False, tts_active=True, tts_buffer_sec=0.0, tts_production_rate=None)
    assert hb_after_25s["telemetry"]["lifecycle"] == LIFECYCLE_PLAYING
    assert hb_after_25s["telemetry"]["startup_fast_path"] is False

