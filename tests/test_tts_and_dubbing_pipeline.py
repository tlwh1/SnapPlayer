"""실시간 AI 더빙(TTS) · 폐루프/등시성 길이 제어 · 프로소디 · 발음 정규화 · 쉐도잉 테스트."""

from __future__ import annotations

# ══════════════════════════════════════════════════════════════════════════════
# [test_tts_dubbing.py]
# ══════════════════════════════════════════════════════════════════════════════

import io
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from config import AppSettings
from core.domain.interfaces import TtsEngineInterface
from core.infra.tts.registry import TtsEngineRegistry
from core.service.tts_dubbing_service import (
    TtsDubbingService,
    encode_wav_pcm16,
    normalize_tts_text,
    trim_silence,
)


def test_korean_dubbing_keeps_foreign_brand_phrases_and_corrects_josa():
    assert normalize_tts_text("Crunch Labs가 NASA를 방문했어.", lang="ko") == "크런치 랩스가 나사를 방문했어."
    assert normalize_tts_text("Kurz-Gazak Shop이 Human Era를 팔아.", lang="ko") == "쿠르츠게작트 숍이 휴먼 에라를 팔아."
    assert normalize_tts_text("Crunch Labs를 방문했어.", lang="ko",
                              custom_pronunciations={"Crunch Labs": "크런치 연구소"}) == "크런치 연구소를 방문했어."


def test_retirement_plan_letters_survive_parenthetical_gloss_cleanup():
    assert normalize_tts_text("401(k)을 고르고 403(b)를 비교해요.", lang="ko") == (
        "포 오 원 케이를 고르고 포 오 쓰리 비를 비교해요."
    )
    assert normalize_tts_text("457b도 있어요.", lang="ko") == "포 파이브 세븐 비도 있어요."
    assert normalize_tts_text("401(k)를 비교해요.", lang="ko",
                              custom_pronunciations={"401(k)": "개인 연금"}) == "개인 연금을 비교해요."


class _FakeTtsEngine(TtsEngineInterface):
    engine_id = "fake_tts"

    def __init__(self, sample_rate: int = 24000) -> None:
        self._sr = sample_rate
        self.calls: list[dict[str, Any]] = []
        self._loaded = False

    @property
    def is_loaded(self) -> bool:
        return self._loaded

    @property
    def sample_rate(self) -> int:
        return self._sr

    def list_voices(self) -> list[dict[str, str]]:
        return [{"id": "F1", "label": "여성 F1", "gender": "female"}]

    def warmup(self) -> dict[str, Any]:
        self._loaded = True
        return {"engine": self.engine_id, "loaded": True, "sample_rate": self._sr}

    def synthesize_waveform(
        self,
        text: str,
        *,
        voice_id: str = "F1",
        lang: str = "ko",
        speed: float = 1.05,
        steps: int = 5,
    ) -> tuple[np.ndarray, int]:
        self._loaded = True
        self.calls.append({"text": text, "voice_id": voice_id, "lang": lang, "speed": speed, "steps": steps})
        # 앞 0.5초 무음 + 본문 (3.0 / speed)초 사인파 + 뒤 0.5초 무음
        pad = np.zeros(int(0.5 * self._sr), dtype=np.float32)
        active_dur = max(0.3, 3.0 / max(0.5, float(speed)))
        t = np.linspace(0, active_dur, int(active_dur * self._sr), endpoint=False, dtype=np.float32)
        tone = 0.4 * np.sin(2.0 * np.pi * 440.0 * t)
        return np.concatenate([pad, tone, pad]).astype(np.float32), self._sr


def test_normalize_and_trim_silence_wav_roundtrip() -> None:
    assert normalize_tts_text("첫째 줄\n둘째 줄  [음악] ♪") == "첫째 줄 둘째 줄"
    assert normalize_tts_text("[효과음] ... !!") == ""
    assert (
        normalize_tts_text("인공지능(AI) 성능 50% 향상… 가격 $100 · v2.1 → 최고 (웃음)")
        == "인공지능 성능 오십 퍼센트 향상, 가격 백 달러 버전 이 점 일에서 최고"
    )
    assert (
        normalize_tts_text("퀸지(quinzee)를 하나 짓 봐야겠어.")
        == "퀸지를 하나 짓 봐야겠어."
    )
    assert normalize_tts_text("스노우 케이브(snow cave)에서 쉬자.") == "스노우 케이브에서 쉬자."
    assert normalize_tts_text("quinzee(퀸지)를 하나 만들자.") == "퀸지를 하나 만들자."
    assert normalize_tts_text("도쿄(東京)에 눈이 내렸다.") == "도쿄에 눈이 내렸다."
    assert (
        normalize_tts_text(">> 근데 ㅡㅡ 진짜 멋지네요? (}), { @#*")
        == "근데 진짜 멋지네요?"
    )
    assert normalize_tts_text(")), 그럼, 그런데. (}), {") == "그럼, 그런데."
    assert normalize_tts_text(">> ㅡㅡ -- [] {}") == ""

    sr = 16000
    pad = np.zeros(int(0.6 * sr), dtype=np.float32)
    tone = 0.5 * np.ones(int(1.0 * sr), dtype=np.float32)
    raw = np.concatenate([pad, tone, pad])

    trimmed = trim_silence(raw, sr)
    # 0.6초씩 앞뒤 무음 제거 후 약 1.0초(+head/tail pad 0.055초)만 남아야 함
    assert 0.95 <= trimmed.size / sr <= 1.15

    wav_bytes = encode_wav_pcm16(trimmed, sr)
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == sr
        assert wf.getnframes() == trimmed.size


def test_tts_service_auto_pacing_and_memory_lru(tmp_path: Path, monkeypatch: Any) -> None:
    settings = AppSettings()
    registry = TtsEngineRegistry(settings)
    fake_engine = _FakeTtsEngine(sample_rate=24000)
    monkeypatch.setattr(registry, "get", lambda engine_id="supertonic": fake_engine)

    svc = TtsDubbingService(registry, max_cache_items=2, max_cache_bytes=20 * 1024 * 1024)

    # 1) 비언어 자막은 None 반환
    assert svc.synthesize_clip("[박수] ...") is None
    assert len(fake_engine.calls) == 0

    # 2) max_duration_sec=2.1초 제한 시 1차(1.08x -> ~2.78s) 초과로 배속 재합성 수행
    res1 = svc.synthesize_clip("길이가 조금 긴 대사입니다.", speed=1.08, max_duration_sec=2.1)
    assert res1 is not None
    assert res1.cached is False
    assert res1.applied_speed > 1.08
    assert res1.duration_sec <= 2.35
    assert len(fake_engine.calls) == 2

    # 3) 동일 요청 재호출 시 인메모리 캐시 히트 (엔진 호출 0회 증가)
    res1_hit = svc.synthesize_clip("길이가 조금 긴 대사입니다.", speed=1.08, max_duration_sec=2.1)
    assert res1_hit is not None
    assert res1_hit.cached is True
    assert len(fake_engine.calls) == 2

    # 4) LRU 최대 2개 초과 시 가장 오래된 항목 제거
    assert svc.synthesize_clip("두 번째 대사입니다.", speed=1.08) is not None
    assert svc.synthesize_clip("세 번째 대사입니다.", speed=1.08) is not None
    assert svc.get_cache_stats()["items"] == 2
    assert svc.clear_cache()["cleared_items"] == 2
    assert svc.get_cache_stats()["items"] == 0


def test_tts_api_endpoints_and_supertonic_real_synthesis(monkeypatch: Any) -> None:
    import server

    model_dir = Path("data/models/supertonic3")

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    voices_resp = client.get("/api/tts/voices")
    assert voices_resp.status_code == 200
    vdata = voices_resp.json()
    assert any(e["id"] == "supertonic" for e in vdata["engines"])
    assert any(v["id"] == "F1" for v in vdata["voices"])

    # 비언어 기호는 204 No Content
    empty_resp = client.post("/api/tts/synthesize", json={"text": "[음악] ♪"})
    assert empty_resp.status_code == 204

    from core.infra.tts.supertonic_adapter import SupertonicTtsAdapter, has_supertonic_weights

    if not has_supertonic_weights(model_dir):
        pytest.skip("Supertonic-3 로컬 모델 미다운로드 환경")
    adapter = SupertonicTtsAdapter(model_dir=model_dir.resolve(), auto_download=False)
    registry = server.tts_dubbing_service._registry
    get_engine = registry.get
    monkeypatch.setattr(registry, "get", lambda engine_id="supertonic":
                        adapter if engine_id == "supertonic" else get_engine(engine_id))

    # 실제 Supertonic-3 ONNX 한국어 합성 E2E
    warm_resp = client.post("/api/tts/warmup")
    assert warm_resp.status_code == 200
    assert warm_resp.json()["loaded"] is True

    synth_resp = client.post(
        "/api/tts/synthesize",
        json={"text": "안녕하세요, 실시간 한국어 더빙 테스트입니다.", "voice_id": "F1", "lang": "ko", "speed": 1.08},
    )
    assert synth_resp.status_code == 200
    assert synth_resp.headers["content-type"].startswith("audio/wav")
    assert float(synth_resp.headers["x-substream-tts-duration"]) > 0.5
    with wave.open(io.BytesIO(synth_resp.content), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getframerate() == 44100
        assert wf.getnframes() > 10000


def test_wsola_time_stretch_scales_duration_cleanly() -> None:
    from core.infra.tts.time_stretch import wsola_time_stretch

    sr = 24000
    t = np.linspace(0, 2.0, 2 * sr, endpoint=False, dtype=np.float32)
    wave_in = 0.45 * np.sin(2.0 * np.pi * 220.0 * t).astype(np.float32)

    faster = wsola_time_stretch(wave_in, sr, 1.25)
    assert faster.dtype == np.float32
    assert not np.isnan(faster).any()
    assert 1.45 * sr <= faster.size <= 1.75 * sr
    assert float(np.max(np.abs(faster))) <= 0.99

    slower = wsola_time_stretch(wave_in, sr, 0.8)
    assert slower.dtype == np.float32
    assert 2.30 * sr <= slower.size <= 2.65 * sr


def test_qwen3_registry_and_mock_worker_ipc(tmp_path: Path) -> None:
    import sys

    worker_py = tmp_path / "mock_qwen3_worker.py"
    worker_py.write_text(
        """import base64, io, json, sys, wave
import numpy as np

def make_wav_b64(dur=2.4, sr=24000):
    t = np.linspace(0, dur, int(dur * sr), endpoint=False, dtype=np.float32)
    arr = (0.4 * np.sin(2.0 * np.pi * 330.0 * t)).astype(np.float32)
    pcm = (arr * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return base64.b64encode(buf.getvalue()).decode("ascii")

calls = []
for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    req = json.loads(line)
    cmd = req.get("cmd")
    calls.append(cmd)
    if cmd == "warmup":
        print(json.dumps({"id": req["id"], "ok": True, "mode": req.get("mode", "custom"), "sample_rate": 24000}), flush=True)
    elif cmd in ("synth_custom", "synth_clone"):
        dur = 2.6 if len(calls) <= 2 else 1.8
        print(json.dumps({"id": req["id"], "ok": True, "sample_rate": 24000, "wav_b64": make_wav_b64(dur=dur)}), flush=True)
    elif cmd in ("unload", "shutdown"):
        print(json.dumps({"id": req["id"], "ok": True}), flush=True)
        if cmd == "shutdown":
            break
""",
        encoding="utf-8",
    )

    ref_wav = tmp_path / "spk_s1.wav"
    with wave.open(str(ref_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x10\x20" * 32000)

    settings = AppSettings()
    registry = TtsEngineRegistry(settings, qwen_worker_command=[sys.executable, "-u", str(worker_py)])
    engines = {e["id"]: e for e in registry.list_engines()}
    assert {"supertonic", "qwen3", "qwen3_clone"}.issubset(engines.keys())
    assert engines["qwen3"]["available"] is True
    assert engines["qwen3_clone"]["voice_cloning"] is True

    svc = TtsDubbingService(registry, max_cache_items=16, max_cache_bytes=10 * 1024 * 1024)
    custom_voices = {v["id"] for v in svc.list_voices("qwen3")}
    assert {"sohee", "ryan", "serena", "aiden"}.issubset(custom_voices)

    # CustomVoice 합성 + CPU WSOLA auto-pacing 검증 (GPU 재호출 없이 max_duration_sec 맞춤)
    clip_custom = svc.synthesize_clip(
        "안녕하세요, 성우 음성 테스트입니다.",
        engine_id="qwen3",
        voice_id="sohee",
        speed=1.08,
        max_duration_sec=1.6,
    )
    assert clip_custom is not None
    assert clip_custom.sample_rate == 24000
    assert clip_custom.applied_speed > 1.08
    assert clip_custom.duration_sec <= 1.75

    # Clone 합성
    clip_clone = svc.synthesize_clip(
        "이 목소리는 원음 클론 테스트입니다.",
        engine_id="qwen3_clone",
        voice_id="clone",
        ref_audio_path=str(ref_wav),
        ref_text="Hello there everyone.",
        ref_cache_key="sess1:S1",
        speed=1.0,
    )
    assert clip_clone is not None
    assert clip_clone.sample_rate == 24000
    assert clip_clone.duration_sec > 0.5

    registry.unload_all()


def test_tts_clone_api_resolves_session_speaker_ref(tmp_path: Path, monkeypatch: Any) -> None:
    import server

    ref_wav = tmp_path / "session_ref_s1.wav"
    with wave.open(str(ref_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        t = np.linspace(0, 3.0, 48000, endpoint=False)
        pcm = (0.3 * np.sin(2.0 * np.pi * 240.0 * t) * 32767.0).astype(np.int16)
        wf.writeframes(pcm.tobytes())

    class _FakeSession:
        def get_tts_speaker_reference(self, speaker: str = "") -> dict[str, Any]:
            assert speaker == "S1"
            return {
                "path": str(ref_wav),
                "text": "Today we are checking out something cool.",
                "duration": 3.0,
                "cache_key": "sess_demo:S1",
            }

    captured: dict[str, Any] = {}

    def _fake_synth_clip(text: str, **kwargs: Any) -> Any:
        from core.service.tts_dubbing_service import TtsClipResult

        captured["text"] = text
        captured.update(kwargs)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(24000)
            wf.writeframes(b"\x00\x00" * 12000)
        return TtsClipResult(
            wav_bytes=buf.getvalue(),
            duration_sec=0.5,
            applied_speed=1.0,
            sample_rate=24000,
            cached=False,
        )

    monkeypatch.setattr(server.player_manager, "get_session", lambda sid: _FakeSession() if sid == "sess_demo" else None)
    monkeypatch.setattr(server.tts_dubbing_service, "synthesize_clip", _fake_synth_clip)

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/tts/synthesize",
        json={
            "text": "오늘 진짜 멋진 걸 확인해볼 거야.",
            "engine": "qwen3_clone",
            "voice_id": "clone",
            "session_id": "sess_demo",
            "speaker": "S1",
            "speaker_gender": "male",
        },
    )
    assert resp.status_code == 200
    assert captured["engine_id"] == "qwen3_clone"
    assert captured["ref_audio_path"] == str(ref_wav)
    assert captured["ref_text"] == "Today we are checking out something cool."
    assert captured["ref_cache_key"] == "sess_demo:S1"
    assert captured["speaker_gender"] == "male"


def test_ensure_gpu_headroom_unloads_idle_models_and_guards_busy_oom(monkeypatch: Any) -> None:
    from types import SimpleNamespace
    from fastapi import HTTPException
    import server

    state = {"free": 1800, "busy": False, "unloaded": 0, "gpu_tts_unloaded": 0, "gpu_tts_loaded": False}

    monkeypatch.setattr(
        server,
        "get_gpu_status",
        lambda refresh=True: SimpleNamespace(cuda_available=True, free_vram_mb=state["free"]),
    )
    monkeypatch.setattr(server, "_is_processing_busy", lambda: state["busy"])

    def _fake_unload_non_tts() -> None:
        state["unloaded"] += 1
        state["free"] = 9500

    monkeypatch.setattr(server, "_unload_non_tts_gpu_models", _fake_unload_non_tts)
    monkeypatch.setattr(server.tts_registry, "has_gpu_loaded", lambda: state["gpu_tts_loaded"])
    monkeypatch.setattr(
        server.tts_registry,
        "unload_gpu",
        lambda: (
            state.__setitem__("gpu_tts_unloaded", state["gpu_tts_unloaded"] + 1),
            state.__setitem__("gpu_tts_loaded", False),
        ),
    )

    class _FakeUnloadedAdapter:
        is_loaded = False

    monkeypatch.setattr(server.tts_registry, "get", lambda eid: _FakeUnloadedAdapter())

    # 1) 유휴 ASR/LLM 점유 시 자동 정리 후 통과
    server._ensure_gpu_headroom_for_tts("qwen3")
    assert state["unloaded"] == 1

    # 2) 번역/전사 진행 중 + 여유 VRAM(<2700MB) 시 503 즉시 안내 (무한 대기/공유메모리 스필 차단)
    state["free"] = 200
    state["busy"] = True
    state["gpu_tts_loaded"] = False
    with pytest.raises(HTTPException) as exc_info:
        server._ensure_gpu_headroom_for_tts("qwen3_clone")
    assert exc_info.value.status_code == 503
    assert "VRAM" in str(exc_info.value.detail)

    # 3) supertonic 복귀 시 Qwen3 GPU 워커 언로드
    state["gpu_tts_unloaded"] = 0
    state["gpu_tts_loaded"] = True
    server._ensure_gpu_headroom_for_tts("supertonic")
    assert state["gpu_tts_unloaded"] == 1


def test_qwen3_worker_drain_stderr_captures_multiline_traceback(caplog: Any) -> None:
    import io
    import logging
    from types import SimpleNamespace
    from core.infra.tts.qwen3_adapter import Qwen3WorkerClient

    client = Qwen3WorkerClient(python_exe=Path("python"))
    fake_stderr = io.StringIO(
        "[qwen3_worker] error (cmd=synth_custom): Traceback (most recent call last):\n"
        '  File "worker.py", line 245, in main\n'
        "TypeError: bad input\n"
    )
    fake_proc = SimpleNamespace(stderr=fake_stderr)
    with caplog.at_level(logging.WARNING, logger="substream.infra.tts.qwen3"):
        client._drain_stderr(fake_proc)  # type: ignore[arg-type]

    joined = "\n".join(rec.message for rec in caplog.records)
    assert "worker.py" in joined
    assert "TypeError: bad input" in joined


def test_gpu_tts_activity_yield_and_live_hybrid_vram_reconfigure(monkeypatch: Any) -> None:
    from types import SimpleNamespace
    import server
    from core import runtime_env

    runtime_env.reset_gpu_tts_activity_for_tests()
    try:
        assert runtime_env.is_gpu_tts_busy() is False
        with runtime_env.gpu_tts_activity():
            assert runtime_env.is_gpu_tts_busy() is True
            assert runtime_env.is_gpu_tts_preferred() is True
            assert runtime_env.wait_while_gpu_tts_busy(timeout_sec=0.02) is False
        assert runtime_env.is_gpu_tts_busy() is False
        assert runtime_env.wait_while_gpu_tts_busy(timeout_sec=0.05) is True

        # Qwen3와 공존할 때 llama.cpp가 여유 VRAM에 맞춰 레이어를 배치한다.
        monkeypatch.setattr(
            server,
            "get_gpu_status",
            lambda refresh=True: SimpleNamespace(
                cuda_available=True,
                total_vram_mb=16376,
                free_vram_mb=4200,
                used_vram_mb=12176,
            ),
        )
        monkeypatch.setattr(server, "get_system_ram_mb", lambda: (32480, 14000))
        monkeypatch.setattr(server.tts_registry, "has_gpu_loaded", lambda: False)
        monkeypatch.setattr(server.player_manager, "has_loaded_asr", lambda: True)

        prof = server._build_live_translator_profile()
        assert prof is not None
        assert prof["parallel_groups"] == 2
        assert prof["ctx_per_slot"] == 1536
        assert prof["gpu_layers"] is None
        assert prof["hybrid_mode"] is True

        # 바쁜 상태에서도 translator 재구성으로 VRAM 확보 시 503 없이 통과
        vram_state = {"free": 1900, "reconfigured": 0}
        monkeypatch.setattr(
            server,
            "get_gpu_status",
            lambda refresh=True: SimpleNamespace(
                cuda_available=True,
                total_vram_mb=16376,
                free_vram_mb=vram_state["free"],
                used_vram_mb=16376 - vram_state["free"],
            ),
        )
        monkeypatch.setattr(server, "_is_processing_busy", lambda: True)
        monkeypatch.setattr(
            server.tts_registry,
            "get",
            lambda eid: SimpleNamespace(is_loaded=False),
        )

        def _fake_reconfig() -> bool:
            vram_state["reconfigured"] += 1
            vram_state["free"] = 4800
            return True

        monkeypatch.setattr(server.player_manager, "reconfigure_translators_for_vram", _fake_reconfig)
        server._ensure_gpu_headroom_for_tts("qwen3")
        assert vram_state["reconfigured"] == 1
    finally:
        runtime_env.reset_gpu_tts_activity_for_tests()


def test_cpu_tts_profile_maximizes_gpu_parallel_slots_without_hybrid_throttle(monkeypatch: Any) -> None:
    from types import SimpleNamespace
    import server
    from core import runtime_env

    runtime_env.reset_gpu_tts_activity_for_tests()
    monkeypatch.setattr(server, "get_system_ram_mb", lambda: (32480, 16000))
    monkeypatch.setattr(server.tts_registry, "has_gpu_loaded", lambda: False)
    monkeypatch.setattr(server.player_manager, "has_loaded_asr", lambda: False)

    # 1) CPU TTS + 여유 VRAM 충분(11GB) 시 6슬롯 풀 GPU + 2048 ctx + 최소 유보(1920MB)
    monkeypatch.setattr(
        server,
        "get_gpu_status",
        lambda refresh=True: SimpleNamespace(cuda_available=True, total_vram_mb=16376, free_vram_mb=11000, used_vram_mb=5376),
    )
    prof_high = server._build_live_translator_profile()
    assert prof_high is not None
    assert prof_high["parallel_groups"] == 6
    assert prof_high["ctx_per_slot"] == 2048
    assert prof_high["hybrid_mode"] is False
    assert prof_high["gpu_layers"] is None
    assert prof_high["fit_target_mb"] <= 2048

    # 2) ASR 로드 상태(free=6800MB)에서도 불필요하게 하이브리드로 떨어지지 않고 4슬롯 풀 GPU 유지
    monkeypatch.setattr(server.player_manager, "has_loaded_asr", lambda: True)
    monkeypatch.setattr(
        server,
        "get_gpu_status",
        lambda refresh=True: SimpleNamespace(cuda_available=True, total_vram_mb=16376, free_vram_mb=6800, used_vram_mb=9576),
    )
    prof_mid = server._build_live_translator_profile()
    assert prof_mid is not None
    assert prof_mid["parallel_groups"] == 4
    assert prof_mid["ctx_per_slot"] == 2048
    assert prof_mid["hybrid_mode"] is False
    assert prof_mid["fit_target_mb"] == 1280

    monkeypatch.setattr(
        server,
        "get_gpu_status",
        lambda refresh=True: SimpleNamespace(cuda_available=True, total_vram_mb=6144, free_vram_mb=5000),
    )
    prof_low = server._build_live_translator_profile()
    assert prof_low is not None
    assert prof_low["parallel_groups"] == 2
    assert prof_low["ctx_per_slot"] == 2048
    assert prof_low["fit_target_mb"] == 1280
    assert prof_low["gpu_layers"] is None
    assert prof_low["hybrid_mode"] is True

    monkeypatch.setattr(server.player_manager, "has_loaded_asr", lambda: False)
    assert server._build_live_translator_profile()["fit_target_mb"] == 1920


def test_tts_clone_speaker_ref_filters_bgm_and_clusters_same_voice(tmp_path: Path, monkeypatch: Any) -> None:
    import math
    import wave
    import numpy as np
    from fastapi.testclient import TestClient
    import server
    from config import AppSettings
    from core.domain.models import LivePlayerOptions, SubtitleSegment
    from core.infra.ffmpeg_audio import FfmpegAudioExtractor
    from core.service.live_player_service import LivePlayerSession

    assert LivePlayerSession._is_dialogue_ref_text("Fidelius Charm", "*피델리우스 마법*") is False
    assert LivePlayerSession._is_dialogue_ref_text("A prophecy has been made", "예언이 전해졌습니다") is True

    sr = 16000
    t_arr = np.linspace(0.0, 3.0, 3 * sr, endpoint=False, dtype=np.float32)
    # 75Hz 평탄 서브베이스(BGM 모사)는 거부되고, 440Hz+880Hz 음절 변조 음성 대역은 통과해야 함
    bgm_pcm = (0.35 * np.sin(2.0 * math.pi * 75.0 * t_arr)).astype(np.float32)
    env = (0.2 + 0.8 * np.abs(np.sin(2.0 * math.pi * 4.0 * t_arr))).astype(np.float32)
    speech_pcm = env * (0.25 * np.sin(2.0 * math.pi * 440.0 * t_arr) + 0.12 * np.sin(2.0 * math.pi * 880.0 * t_arr))
    ok_bgm, _, ratio_bgm = LivePlayerSession._analyze_wav_dialogue_quality(bgm_pcm, sr)
    ok_sp, _, ratio_sp = LivePlayerSession._analyze_wav_dialogue_quality(speech_pcm, sr)
    assert ok_bgm is False and ratio_bgm < 0.05
    assert ok_sp is True and ratio_sp > 1.0

    class _FakeEmbedder:
        def extract_embedding(self, pcm: Any, sample_rate: int = 16000) -> Any:
            arr = np.asarray(pcm, dtype=np.float32)
            # 440Hz 근방이면 [1, 0], 1100Hz 근방이면 [0, 1] 직교 성문 반환
            freqs = np.fft.rfftfreq(len(arr), 1.0 / sample_rate)
            mag = np.abs(np.fft.rfft(arr))
            low_band = float(np.sum(mag[(freqs >= 300) & (freqs <= 650)]))
            high_band = float(np.sum(mag[(freqs >= 900) & (freqs <= 1400)]))
            vec = np.array([low_band, high_band] + [0.0] * 190, dtype=np.float32)
            vec /= float(np.linalg.norm(vec) + 1e-8)
            return vec

    monkeypatch.setattr(
        "core.service.live_player_service.get_shared_speaker_embedder",
        lambda: _FakeEmbedder(),
    )

    dummy_video = tmp_path / "demo.mp4"
    dummy_video.write_bytes(b"fake")

    def _chunk_ext(out_path: Path, audio_filter: Any, start_sec: float, duration_sec: float) -> Path:
        del audio_filter
        freq = 1100.0 if 16.5 <= start_sec <= 18.5 else (75.0 if 60.0 <= start_sec <= 75.0 else 440.0)
        n = max(1600, int(round(duration_sec * sr)))
        tt = np.linspace(0.0, duration_sec, n, endpoint=False, dtype=np.float32)
        mod = (0.25 + 0.75 * np.abs(np.sin(2.0 * math.pi * 4.0 * tt))).astype(np.float32) if freq > 100 else 1.0
        sig = (0.3 * mod * np.sin(2.0 * math.pi * freq * tt) * 32767.0).astype(np.int16)
        with wave.open(str(out_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(sig.tobytes())
        return out_path

    settings = AppSettings(temp_dir=tmp_path / "tmp")
    opts = LivePlayerOptions(
        video_path=dummy_video,
        use_saved_state=False,
        chunk_audio_extractor=_chunk_ext,
    )
    sess = LivePlayerSession(
        session_id="sess_cluster_1",
        options=opts,
        settings=settings,
        audio_extractor=FfmpegAudioExtractor("ffmpeg", "ffprobe"),
        asr_registry=None,
        translator_registry=None,
        cache_repo=None,
    )
    sess._segments = [
        SubtitleSegment(index=1, start_sec=7.1, end_sec=8.6, source_text="My lord", translated_text="주인님", speaker="S1", speaker_gender="male"),
        SubtitleSegment(index=2, start_sec=8.65, end_sec=11.1, source_text="A prophecy has been made", translated_text="예언이 전해졌습니다", speaker="S1", speaker_gender="male"),
        SubtitleSegment(index=3, start_sec=11.15, end_sec=12.8, source_text="Born at the end of July", translated_text="7월 말에 태어나는 아이", speaker="S1", speaker_gender="male"),
        SubtitleSegment(index=4, start_sec=16.9, end_sec=17.9, source_text="What child", translated_text="어떤 아이더냐", speaker="S1", speaker_gender="male"),
        SubtitleSegment(index=5, start_sec=67.3, end_sec=70.7, source_text="Fidelius Charm", translated_text="*피델리우스 마법*", speaker="S1", speaker_gender="male"),
    ]

    ref1 = sess.get_tts_speaker_reference("S1", segment_start_sec=7.1, segment_end_sec=8.6)
    ref2 = sess.get_tts_speaker_reference("S1", segment_start_sec=8.65, segment_end_sec=11.1)
    ref3 = sess.get_tts_speaker_reference("S1", segment_start_sec=11.15, segment_end_sec=12.8)
    ref4 = sess.get_tts_speaker_reference("S1", segment_start_sec=16.9, segment_end_sec=17.9)
    ref_global = sess.get_tts_speaker_reference("S1")

    assert ref1 is not None and ref2 is not None and ref3 is not None and ref4 is not None
    # 동일 성문 화자(#1~#3)는 같은 클러스터 참조음을 고정 공유하고, 다른 성문(#4)은 분리되어야 함
    assert ref1["cache_key"] == ref2["cache_key"] == ref3["cache_key"]
    assert ref4["cache_key"] != ref1["cache_key"]
    # 전역 폴백 역시 비음성 BGM(#5)을 건너뛰어야 함
    assert ref_global is not None and "Fidelius" not in ref_global["text"]

    # /api/tts/synthesize 가 segment_start_sec / segment_end_sec 를 세션 참조 추출에 전달하는지 검증
    captured: dict[str, Any] = {}

    def _fake_synth_clip(text: str, **kwargs: Any) -> Any:
        from core.service.tts_dubbing_service import TtsClipResult

        captured.update(kwargs)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(24000)
            wf.writeframes(b"\x00\x00" * 12000)
        return TtsClipResult(wav_bytes=buf.getvalue(), duration_sec=0.5, applied_speed=1.0, sample_rate=24000, cached=False)

    monkeypatch.setattr(server.player_manager, "get_session", lambda sid: sess if sid == "sess_cluster_1" else None)
    monkeypatch.setattr(server.tts_dubbing_service, "synthesize_clip", _fake_synth_clip)
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/tts/synthesize",
        json={
            "text": "어떤 아이더냐",
            "engine": "qwen3_clone",
            "voice_id": "clone",
            "session_id": "sess_cluster_1",
            "speaker": "S1",
            "speaker_gender": "male",
            "segment_start_sec": 16.9,
            "segment_end_sec": 17.9,
        },
    )
    assert resp.status_code == 200
    assert captured["ref_cache_key"] == ref4["cache_key"]


def test_speaker_cluster_local_scene_continuity_over_soft_bgm_and_adjacent_merge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import math
    import numpy as np
    from config import AppSettings
    from core.domain.models import LivePlayerOptions, SubtitleSegment
    from core.infra.ffmpeg_audio import FfmpegAudioExtractor
    from core.service.live_player_service import LivePlayerSession

    sr = 16000

    class _MockEmbedder:
        def extract_embedding(self, pcm: Any, sample_rate: int = 16000) -> Any:
            arr = np.asarray(pcm, dtype=np.float32)
            freqs = np.fft.rfftfreq(len(arr), 1.0 / sample_rate)
            mag = np.abs(np.fft.rfft(arr))
            # 220Hz = 초반 씬 화자, 520Hz = 후반 씬 화자, 900Hz = BGM 변조로 성문이 약화된 동일 후반 화자
            e220 = float(np.sum(mag[(freqs >= 170) & (freqs <= 270)]))
            e520 = float(np.sum(mag[(freqs >= 460) & (freqs <= 580)]))
            e900 = float(np.sum(mag[(freqs >= 820) & (freqs <= 980)]))
            # e520과 e900 간에 약한 양성 유사도(~0.14)만 남기고 e220과는 직교
            vec = np.array([e220, e520 + 0.14 * e900, e900] + [0.0] * 189, dtype=np.float32)
            vec /= float(np.linalg.norm(vec) + 1e-8)
            return vec

    monkeypatch.setattr(
        "core.service.live_player_service.get_shared_speaker_embedder",
        lambda: _MockEmbedder(),
    )

    dummy_video = tmp_path / "bgm_scene.mp4"
    dummy_video.write_bytes(b"fake")

    def _chunk_ext(out_path: Path, audio_filter: Any, start_sec: float, duration_sec: float) -> Path:
        del audio_filter
        n = max(1600, int(round(duration_sec * sr)))
        tt = np.linspace(0.0, duration_sec, n, endpoint=False, dtype=np.float32)
        if start_sec < 100.0:
            sig = 0.25 * np.sin(2.0 * math.pi * 220.0 * tt)
        elif 304.0 <= start_sec <= 311.0 or 315.0 <= start_sec <= 319.0:
            # 304.33 + 308.17 인접 주 발화(520Hz)
            mod = 0.3 + 0.7 * np.abs(np.sin(2.0 * math.pi * 4.0 * tt))
            sig = 0.28 * mod * np.sin(2.0 * math.pi * 520.0 * tt)
        else:
            # 303.07 단문('HARRY') 및 312.5 감성 대사: 120Hz 첼로 BGM 동반(voice_sub < 0.60) + 900Hz 혼합
            mod = 0.35 + 0.65 * np.abs(np.sin(2.0 * math.pi * 3.0 * tt))
            sig = 0.35 * np.sin(2.0 * math.pi * 120.0 * tt) + 0.10 * mod * np.sin(2.0 * math.pi * 900.0 * tt)
        pcm16 = (np.clip(sig, -1.0, 1.0) * 32767.0).astype(np.int16)
        with wave.open(str(out_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm16.tobytes())
        return out_path

    settings = AppSettings(temp_dir=tmp_path / "tmp")
    sess = LivePlayerSession(
        session_id="sess_bgm_scene",
        options=LivePlayerOptions(
            video_path=dummy_video,
            use_saved_state=False,
            chunk_audio_extractor=_chunk_ext,
        ),
        settings=settings,
        audio_extractor=FfmpegAudioExtractor("ffmpeg", "ffprobe"),
        asr_registry=None,
        translator_registry=None,
        cache_repo=None,
    )
    sess._segments = [
        SubtitleSegment(index=1, start_sec=10.0, end_sec=12.5, source_text="A prophecy has been made", translated_text="예언이 있었지", speaker="S1", speaker_gender="male"),
        SubtitleSegment(index=2, start_sec=67.3, end_sec=70.7, source_text="Fidelius Charm", translated_text="*피델리우스 마법*", speaker="S1", speaker_gender="male"),
        SubtitleSegment(index=3, start_sec=303.07, end_sec=303.93, source_text="HARRY", translated_text="해리에게,", speaker="S1", speaker_gender="male"),
        SubtitleSegment(index=4, start_sec=304.33, end_sec=306.57, source_text="Every brave knight needs proper armor", translated_text="용감한 기사에게는 갑옷이 필요하지", speaker="S1", speaker_gender="male"),
        SubtitleSegment(index=5, start_sec=308.17, end_sec=310.23, source_text="I thought these robes might do", translated_text="이 예복이면 잘 어울릴 거야", speaker="S1", speaker_gender="male"),
        SubtitleSegment(index=6, start_sec=312.50, end_sec=314.20, source_text="They loved you more than anything", translated_text="두 분은 너를 사랑하셨단다", speaker="S1", speaker_gender="male"),
    ]

    r_open = sess.get_tts_speaker_reference("S1", segment_start_sec=10.0, segment_end_sec=12.5)
    r_bgm = sess.get_tts_speaker_reference("S1", segment_start_sec=67.3, segment_end_sec=70.7)
    # *피델리우스 마법*은 새 클러스터를 만들지 않아야 함
    assert len(sess._speaker_cluster_refs["S1"]) == 1
    assert r_bgm["cache_key"] == r_open["cache_key"]

    # 303.07 단문에서 시작해도 인접한 1.6s 공백 대사(#4+#5)를 5.9s 단일 클러스터로 병합·잠금
    r_s1 = sess.get_tts_speaker_reference("S1", segment_start_sec=303.07, segment_end_sec=303.93)
    r_s2 = sess.get_tts_speaker_reference("S1", segment_start_sec=304.33, segment_end_sec=306.57)
    r_s3 = sess.get_tts_speaker_reference("S1", segment_start_sec=308.17, segment_end_sec=310.23)
    r_s4 = sess.get_tts_speaker_reference("S1", segment_start_sec=312.50, segment_end_sec=314.20)

    assert r_s1 is not None and r_s2 is not None and r_s3 is not None and r_s4 is not None
    assert r_s1["cache_key"] != r_open["cache_key"]
    assert r_s1["duration"] >= 5.5
    assert r_s1["cache_key"] == r_s2["cache_key"] == r_s3["cache_key"] == r_s4["cache_key"]
    assert len(sess._speaker_cluster_refs["S1"]) == 2


def test_ko_tts_pronunciation_normalization_and_session_cache() -> None:
    import time
    from types import SimpleNamespace
    from core.infra.tts.pronunciation_ko import (
        SessionPronunciationResolver,
        extract_unhandled_latin_tokens,
    )

    assert (
        normalize_tts_text("새로운 소문이 나올 때마다 니콘 Z9 II의 인기는 더욱 커지고 있어요.")
        == "새로운 소문이 나올 때마다 니콘 지나인 투의 인기는 더욱 커지고 있어요."
    )
    assert (
        normalize_tts_text("Nikon Z9 II는 8.3K 60fps와 35mm f/1.4 렌즈, USB-C, CFexpress를 지원합니다.")
        == "니콘 지나인 투는 팔 점 삼 케이 육십 프레임과 삼십오 미리 에프 일 점 사 렌즈, 유에스비 씨, 씨에프익스프레스를 지원합니다."
    )
    # 발음 치환 후 받침 유무에 따른 한국어 조사 자동 보정 검증 (예: Z9가 -> 지나인이, Z9로 -> 지나인으로, HDR로 -> 에이치디알로)
    assert (
        normalize_tts_text("원래 Nikon Z9가 도착한 지 벌써 4년 정도 됐어요.")
        == "원래 니콘 지나인이 도착한 지 벌써 사 년 정도 됐어요."
    )
    assert (
        normalize_tts_text("Z9는 Z9로 업그레이드되고, Z9 II가 등장하며 HDR으로 기록하고 $100이 필요합니다.")
        == "지나인은 지나인으로 업그레이드되고, 지나인 투가 등장하며 에이치디알로 기록하고 백 달러가 필요합니다."
    )
    assert (
        normalize_tts_text("Sony Alpha VII과 Canon Mark IV, X100VI, 24-70mm, 1/1000s, ISO 1600, 4K OLED HDR")
        == "소니 알파 세븐과 캐논 마크 포, 엑스 백 식스, 이십사에서 칠십 미리, 천 분의 일 초, 아이에스오 천육백, 포케이 올레드 에이치디알"
    )
    # 1인칭 영어 대명사 I는 문맥상 모델명 뒤가 아니면 원형 유지
    assert normalize_tts_text("I love photography") == "I love photography"

    # 사용자 용어집 시드 + 비동기 고유명사 발음 보강 테스트
    calls: list[list[str]] = []

    class _StubPronTranslator:
        def complete_chat(self, sys_prompt: str, user_prompt: str, *, max_tokens: int = 160) -> str:
            lines = [ln.strip() for ln in user_prompt.splitlines() if ln.strip()]
            calls.append(lines)
            readings = {"Shainblum": "샤인블룸", "Riley Brown": "라일리 브라운"}
            return "\n".join([*(f"{tok}={readings[tok]}" for tok in lines), "Unrequested=엉뚱한 응답"])

    resolver = SessionPronunciationResolver(translator_getter=lambda opts: _StubPronTranslator())
    resolver.seed_session("s-pron", "Z9 II=지나인 투\nVoigtlander=보익트랜더|보익트랜더\nKenji=켄지 (반말)")
    seeded = resolver.get_session_map("s-pron")
    assert seeded["Z9 II"] == "지나인 투"
    assert seeded["Kenji"] == "켄지"

    norm = normalize_tts_text("Shainblum 작가가 찍은 풍경입니다.", custom_pronunciations=seeded)
    unknown = extract_unhandled_latin_tokens(norm)
    assert "Shainblum" in unknown

    fake_sess = SimpleNamespace(
        options=SimpleNamespace(translator_backend="llm_local", translator_model="unsloth/gemma-3-12b-it-GGUF")
    )
    resolver.maybe_enqueue_unknown_tokens("s-pron", norm, session=fake_sess)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and "Shainblum" not in resolver.get_session_map("s-pron"):
        time.sleep(0.02)

    updated = resolver.get_session_map("s-pron")
    assert updated.get("Shainblum") == "샤인블룸"
    assert (
        normalize_tts_text("Shainblum 작가가 찍은 풍경입니다.", custom_pronunciations=updated)
        == "샤인블룸 작가가 찍은 풍경입니다."
    )
    name_text = normalize_tts_text("Riley Brown이 검토했어요.")
    assert extract_unhandled_latin_tokens(name_text) == ["Riley Brown"]
    resolver.maybe_enqueue_unknown_tokens("s-pron", name_text, session=fake_sess)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and "Riley Brown" not in resolver.get_session_map("s-pron"):
        time.sleep(0.02)
    updated = resolver.get_session_map("s-pron")
    assert updated["Riley Brown"] == "라일리 브라운"
    assert "Unrequested" not in updated
    assert normalize_tts_text(name_text, custom_pronunciations=updated) == "라일리 브라운이 검토했어요."
    resolver.clear_session("s-pron")
    assert resolver.get_session_map("s-pron") == {}


def test_edge_tts_adapter_registry_order_and_supertonic_fallback(monkeypatch: Any) -> None:
    import server
    from core.infra.tts.edge_adapter import EdgeTtsAdapter

    settings = AppSettings()
    registry = TtsEngineRegistry(settings)
    listed = registry.list_engines()
    assert [item["id"] for item in listed] == ["edge_tts", "supertonic", "qwen3", "qwen3_clone", "indextts2"]
    assert listed[0]["available"] is True

    # Edge-TTS 어댑터: 정상 응답 디코딩 + 배속 rate + 다국어 화자 매핑 검증
    fallback_calls: list[tuple[str, str, str, float, int]] = []

    class _FakeFallbackEngine:
        engine_id = "supertonic"
        is_loaded = True
        sample_rate = 44100

        def list_voices(self) -> list[dict[str, str]]:
            return [{"id": "F1", "label": "F1", "gender": "female"}]

        def synthesize_waveform(
            self,
            text: str,
            *,
            voice_id: str = "F1",
            lang: str = "ko",
            speed: float = 1.05,
            steps: int = 5,
        ) -> tuple[np.ndarray, int]:
            fallback_calls.append((text, voice_id, lang, speed, steps))
            t = np.linspace(0, 0.4, int(0.4 * 44100), endpoint=False, dtype=np.float32)
            return (0.2 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32), 44100

    adapter = EdgeTtsAdapter(
        timeout_sec=3.0,
        fallback_engine_factory=lambda: _FakeFallbackEngine(),
        fallback_engine_name="supertonic",
    )
    info = adapter.warmup()
    assert info["loaded"] is True
    assert info["engine"] == "edge_tts"

    edge_calls: list[tuple[str, str, str]] = []

    def _ok_edge(text: str, voice: str, rate_str: str) -> np.ndarray:
        edge_calls.append((text, voice, rate_str))
        return np.full(2400, 0.25, dtype=np.float32)

    monkeypatch.setattr(adapter, "_synthesize_via_edge", _ok_edge)
    wav, sr = adapter.synthesize_waveform(
        "안녕하세요 테스트입니다.",
        voice_id="auto",
        lang="ko",
        speed=1.1,
        speaker_gender="male",
    )
    assert sr == 24000
    assert wav.size == 2400
    assert edge_calls[-1] == ("안녕하세요 테스트입니다.", "ko-KR-InJoonNeural", "+10%")

    # 비한국어(zh) + ko-KR-SunHiNeural 조합 시 중국어 네이티브 여성 음성으로 자동 매핑
    adapter.synthesize_waveform("你好", voice_id="ko-KR-SunHiNeural", lang="zh", speed=1.0)
    assert edge_calls[-1] == ("你好", "zh-CN-XiaoxiaoNeural", "+0%")

    # 네트워크 오류/타임아웃 시 Supertonic-3 자동 폴백 (성별·zh->na 매핑 포함)
    def _fail_edge(_text: str, _voice: str, _rate: str) -> np.ndarray:
        raise TimeoutError("edge websocket timeout")

    monkeypatch.setattr(adapter, "_synthesize_via_edge", _fail_edge)
    fb_wav, fb_sr = adapter.synthesize_waveform(
        "오프라인 폴백 테스트",
        voice_id="ko-KR-InJoonNeural",
        lang="zh",
        speed=1.05,
        steps=6,
    )
    assert fb_sr == 44100
    assert fb_wav.size > 0
    assert fallback_calls[-1] == ("오프라인 폴백 테스트", "M3", "na", 1.05, 6)

    # edge_tts 전환 시 Qwen3 GPU 워커 자동 언로드 검증
    unload_count = {"n": 0}
    monkeypatch.setattr(server.tts_registry, "has_gpu_loaded", lambda: True)
    monkeypatch.setattr(
        server.tts_registry,
        "unload_gpu",
        lambda: unload_count.__setitem__("n", unload_count["n"] + 1),
    )
    server._ensure_gpu_headroom_for_tts("edge_tts")
    assert unload_count["n"] == 1


def test_supertonic_preserves_trailing_syllables_at_high_speed_and_soft_tail_trim() -> None:
    """Supertonic ONNX 배속 절단 방지(1.0x 원음+WSOLA) 및 약한 끝음절 무음 트리밍 보존 검증."""
    from core.infra.tts.supertonic_adapter import SupertonicTtsAdapter

    sr = 44100
    # 앞 무음(0.3s) + 본 발화(0.8s) + 약한 끝음절('네'/'어', amp=0.0038, 0.14s) + 뒤 무음(0.4s)
    lead = np.zeros(int(0.3 * sr), dtype=np.float32)
    body = (0.3 * np.sin(2.0 * np.pi * 240.0 * np.linspace(0, 0.8, int(0.8 * sr), endpoint=False))).astype(np.float32)
    soft_tail = (0.0038 * np.sin(2.0 * np.pi * 200.0 * np.linspace(0, 0.14, int(0.14 * sr), endpoint=False))).astype(np.float32)
    trail = np.zeros(int(0.4 * sr), dtype=np.float32)
    raw = np.concatenate([lead, body, soft_tail, trail])

    trimmed = trim_silence(raw, sr)
    # 0.8s 본문 + 0.14s 약한 끝음절 + 앞뒤 여유(0.09s) -> 약 1.03s 이상 남아야 함 (0.006 임계치였으면 0.85s로 잘림)
    assert trimmed.size / sr >= 0.99

    seen_speeds: list[float] = []

    class _StubSupertonic:
        sample_rate = sr
        voice_style_names = ["F1"]

        def get_voice_style(self, voice_id: str) -> str:
            return voice_id

        def synthesize(self, text: str, *, voice_style: Any, total_steps: int, speed: float, silence_duration: float, lang: str):
            seen_speeds.append(float(speed))
            t = np.linspace(0, 1.5, int(1.5 * sr), endpoint=False, dtype=np.float32)
            return 0.3 * np.sin(2.0 * np.pi * 220.0 * t), np.array([1.5], dtype=np.float32)

    adapter = SupertonicTtsAdapter(auto_download=False)
    adapter._tts = _StubSupertonic()
    assert adapter.supports_native_speed is False

    fast_wave, out_sr = adapter.synthesize_waveform("일본식이라 좋네.", voice_id="F1", lang="ko", speed=1.35, steps=5)
    assert out_sr == sr
    assert seen_speeds == [1.0]  # ONNX 내부에는 1.0x로 전달해 끝음절 소실 방지
    assert 0.95 <= fast_wave.size / sr <= 1.25  # WSOLA 1.35x 가속 반영 (1.5 / 1.35 ~= 1.11s)


def test_supertonic_short_comma_utterance_uses_slow_onnx_pass_to_keep_trailing_word() -> None:
    """'닥쳐, 포터.' 같은 초단문은 ONNX 내부 속도를 0.86x·6스텝+로 완화해 뒷단어('포터') 소실을 방지합니다."""
    from core.infra.tts.supertonic_adapter import SupertonicTtsAdapter

    sr = 44100
    calls: list[tuple[float, int]] = []

    class _StubShortSupertonic:
        sample_rate = sr
        voice_style_names = ["F1"]

        def get_voice_style(self, voice_id: str) -> str:
            return voice_id

        def synthesize(self, text: str, *, voice_style: Any, total_steps: int, speed: float, silence_duration: float, lang: str):
            calls.append((float(speed), int(total_steps)))
            t = np.linspace(0, 1.0, sr, endpoint=False, dtype=np.float32)
            return 0.3 * np.sin(2.0 * np.pi * 220.0 * t), np.array([1.0], dtype=np.float32)

    adapter = SupertonicTtsAdapter(auto_download=False)
    adapter._tts = _StubShortSupertonic()
    wav, out_sr = adapter.synthesize_waveform("닥쳐, 포터.", voice_id="F1", lang="ko", speed=1.08, steps=5)
    assert out_sr == sr
    assert calls == [(0.86, 6)]
    assert wav.size > 0


def test_compact_internal_pauses_and_single_pass_wsola_avoid_double_stretch(monkeypatch: Any) -> None:
    """내부 묵음 우선 압축 + defer_time_stretch로 이중 WSOLA 없이 피치·음질을 보존합니다."""
    from core.infra.tts.supertonic_adapter import SupertonicTtsAdapter
    from core.infra.tts.time_stretch import compact_internal_pauses
    from core.service import tts_dubbing_service

    sr = 24000
    t_seg = np.linspace(0, 0.7, int(0.7 * sr), endpoint=False, dtype=np.float32)
    voiced = 0.35 * np.sin(2.0 * np.pi * 220.0 * t_seg)
    pause = np.zeros(int(0.35 * sr), dtype=np.float32)
    with_pauses = np.concatenate([voiced, pause, voiced, pause, voiced]).astype(np.float32)  # 2.8s

    compacted = compact_internal_pauses(with_pauses, sr, max_reduction_sec=0.55)
    assert 2.20 <= compacted.size / sr <= 2.35

    # 순수 사인파(연속 발화)에는 손대지 않아야 함
    continuous = np.concatenate([voiced, voiced]).astype(np.float32)
    assert compact_internal_pauses(continuous, sr, max_reduction_sec=0.5).size == continuous.size

    # SupertonicTtsAdapter + TtsDubbingService 연동 시 WSOLA가 1회만 호출되는지 검증
    sup_sr = 44100
    sup_voiced = 0.35 * np.sin(2.0 * np.pi * 220.0 * np.linspace(0, 0.9, int(0.9 * sup_sr), endpoint=False, dtype=np.float32))
    sup_pause = np.zeros(int(0.30 * sup_sr), dtype=np.float32)
    sup_wave = np.concatenate([sup_voiced, sup_pause, sup_voiced, sup_pause, sup_voiced]).astype(np.float32)

    class _StubSupertonic:
        sample_rate = sup_sr
        voice_style_names = ["F1"]

        def get_voice_style(self, voice_id: str) -> str:
            return voice_id

        def synthesize(self, text: str, *, voice_style: Any, total_steps: int, speed: float, silence_duration: float, lang: str):
            return sup_wave.copy(), np.array([1.0], dtype=np.float32)

    adapter = SupertonicTtsAdapter(auto_download=False)
    adapter._tts = _StubSupertonic()

    wsola_calls: list[float] = []
    real_svc_wsola = tts_dubbing_service.wsola_time_stretch
    from core.infra.tts import supertonic_adapter as sup_mod

    real_adp_wsola = sup_mod.wsola_time_stretch

    def spy_svc_wsola(samples, sample_rate, speed, **kw):
        wsola_calls.append(("service", float(speed)))
        return real_svc_wsola(samples, sample_rate, speed, **kw)

    def spy_adp_wsola(samples, sample_rate, speed, **kw):
        wsola_calls.append(("adapter", float(speed)))
        return real_adp_wsola(samples, sample_rate, speed, **kw)

    monkeypatch.setattr(tts_dubbing_service, "wsola_time_stretch", spy_svc_wsola)
    monkeypatch.setattr(sup_mod, "wsola_time_stretch", spy_adp_wsola)

    reg = TtsEngineRegistry(AppSettings())
    monkeypatch.setattr(reg, "get", lambda _e="supertonic": adapter)
    svc = TtsDubbingService(reg)

    clip = svc.synthesize_clip(
        "우리 주변에 있는 모든 건 평범한 물질로 만들어져 있어.",
        engine_id="supertonic",
        voice_id="F1",
        speed=1.08,
        max_duration_sec=2.1,
    )
    assert clip is not None
    assert clip.duration_sec <= 2.15
    assert len(wsola_calls) == 1
    assert wsola_calls[0][0] == "service"


def test_supertonic_duration_prediction_two_regime_calibration(monkeypatch) -> None:
    """Supertonic-3 길이 예측기가 6자 이하 바닥(floor) 보정과 중·장문 무음 트림 전이를 정확히 반영해야 한다."""
    import sys
    import types
    from core.infra.tts.supertonic_adapter import SupertonicTtsAdapter

    class _FakeDpOrt:
        def __init__(self, values_map: dict[str, float]) -> None:
            self._map = values_map

        def run(self, _out, feeds):
            chunk = feeds["text_ids"][0]
            return ([np.array([self._map[chunk]], dtype=np.float32)],)

    class _FakeModel:
        def __init__(self, values_map: dict[str, float]) -> None:
            self.dp_ort = _FakeDpOrt(values_map)

        @staticmethod
        def text_processor(chunks, _lang):
            return chunks, [1] * len(chunks)

    dp_values = {
        "네.": 1.34,
        "고마워요.": 1.39,
        "괜찮으세요?": 1.48,
        "자리 하나 괜찮을까요?": 2.11,
        "오늘 영상에서는 병렬 파이프라인을 비교해 볼게요.": 4.31,
    }
    adapter = SupertonicTtsAdapter(auto_download=False)
    adapter._tts = types.SimpleNamespace(
        voice_style_names=["F1"],
        get_voice_style=lambda vid: types.SimpleNamespace(dp=vid),
        model=_FakeModel(dp_values),
    )

    fake_cfg = types.ModuleType("supertonic.config")
    fake_cfg.DEFAULT_MAX_CHUNK_LENGTH_KO = 120
    fake_utils = types.ModuleType("supertonic.utils")
    fake_utils.chunk_text = lambda text, _limit: [text]
    monkeypatch.setitem(sys.modules, "supertonic.config", fake_cfg)
    monkeypatch.setitem(sys.modules, "supertonic.utils", fake_utils)

    d_2 = adapter.predict_korean_duration("네.", voice_id="F1", speed=1.0)
    d_5 = adapter.predict_korean_duration("고마워요.", voice_id="F1", speed=1.0)
    d_6 = adapter.predict_korean_duration("괜찮으세요?", voice_id="F1", speed=1.0)
    d_10 = adapter.predict_korean_duration("자리 하나 괜찮을까요?", voice_id="F1", speed=1.0)
    d_22 = adapter.predict_korean_duration("오늘 영상에서는 병렬 파이프라인을 비교해 볼게요.", voice_id="F1", speed=1.0)

    assert d_2 is not None and d_5 is not None and d_6 is not None and d_10 is not None and d_22 is not None
    # dp_ort 1.34~1.39 바닥 구간에서도 2자('네.') < 5자('고마워요.') < 6자('괜찮으세요?') 단조 구분
    assert 0.35 <= d_2 < d_5 < d_6 < d_10 < d_22
    assert abs(d_5 - 0.60) < 0.05
    assert abs(d_10 - 1.29) < 0.05
    assert abs(d_22 - 3.17) < 0.05


# ══════════════════════════════════════════════════════════════════════════════
# [test_closed_loop_dubbing.py]
# ══════════════════════════════════════════════════════════════════════════════

from dataclasses import dataclass
from typing import Any

from fastapi.testclient import TestClient

import server as srv
from core.service.translation_helper import condense_dubbing_candidate


class _StubTranslator:
    def __init__(self, output: str, translator_id: str = "llm_local", is_loaded: bool = True) -> None:
        self.output = output
        self.translator_id = translator_id
        self.is_loaded = is_loaded
        self.calls = 0
        self.last_items = []

    def condense_for_dubbing_batch(self, items: list[dict[str, Any]], **_: Any) -> list[str]:
        self.calls += 1
        self.last_items = items
        return [self.output for _ in items]


def test_condense_dubbing_candidate_skips_when_within_budget() -> None:
    tr = _StubTranslator("짧아진 대사.")
    out = condense_dubbing_candidate(
        source_text="I went to the store yesterday afternoon.",
        current_text="어제 오후에 저는 가게에 다녀왔습니다.",
        slot_budget_sec=2.0,
        raw_duration_sec=2.4,  # 1.2x < 1.35x
        translator=tr,
    )
    assert out["accepted"] is False
    assert out["reason"] == "within_budget"
    assert tr.calls == 0


def test_spoken_phrase_shortening_requires_measured_gain_and_respects_glossary() -> None:
    original = "같은 방법을 사용해서 검사하면 안 돼요."
    rewritten = "같은 방법으로 검사하면 안 돼요."
    params = dict(
        source_text="You must not check using the same method.",
        current_text=original, slot_budget_sec=1.6, raw_duration_sec=2.8,
        translator=None, expected_register="polite",
    )
    result = condense_dubbing_candidate(**params, duration_predictor=lambda _text: 2.05)
    assert result["accepted"] is True
    assert result["reason"] == "condensed_spoken_phrases"
    assert result["dub_text"] == rewritten
    near_limit = {**params, "raw_duration_sec": 2.2}
    assert condense_dubbing_candidate(**near_limit, duration_predictor=lambda _text: 1.78)["accepted"]
    assert condense_dubbing_candidate(**near_limit, duration_predictor=lambda _text: 2.15)["reason"] == "within_budget"
    assert not condense_dubbing_candidate(**params, duration_predictor=lambda _text: 2.72)["accepted"]
    assert not condense_dubbing_candidate(
        **params, glossary="using the same method=같은 방법을 사용해서", duration_predictor=lambda _text: 2.05,
    )["accepted"]

    from core.service.translation_helper import _shorten_korean_spoken_phrases

    assert _shorten_korean_spoken_phrases("확인을 하고 다음으로 넘어가세요.", "") == "확인하고 다음으로 넘어가세요."
    assert _shorten_korean_spoken_phrases("검사를 하루 미루세요.", "") == "검사를 하루 미루세요."


def test_condense_dubbing_candidate_handles_invalid_budget() -> None:
    tr = _StubTranslator("짧은 문장.")
    out = condense_dubbing_candidate(
        source_text="Hello world",
        current_text="안녕하세요 여러분 반갑습니다.",
        slot_budget_sec=0.0,
        raw_duration_sec=3.0,
        translator=tr,
    )
    assert out["accepted"] is False
    assert out["reason"] == "invalid_input"
    assert tr.calls == 0


def test_condense_dubbing_candidate_rejects_quantity_mismatch() -> None:
    tr = _StubTranslator("매일 2시간마다 3알 드세요.")
    out = condense_dubbing_candidate(
        source_text="Take 2 pills every 6 hours with water.",
        current_text="물과 함께 6시간마다 알약 2알을 복용하세요.",
        slot_budget_sec=1.5,
        raw_duration_sec=2.8,
        translator=tr,
    )
    assert out["accepted"] is False
    assert out["reason"] == "quantity_mismatch"
    assert "quantity_mismatch" in out["risks"]


def test_condense_dubbing_candidate_rejects_missing_negation() -> None:
    tr = _StubTranslator("그건 정말 사실이에요.")
    out = condense_dubbing_candidate(
        source_text="That is definitely not true at all in any way.",
        current_text="그것은 어떤 면에서도 전혀 사실이 아닙니다.",
        slot_budget_sec=1.4,
        raw_duration_sec=2.7,
        translator=tr,
    )
    assert out["accepted"] is False
    assert "missing_negation" in out["risks"]


def test_condense_dubbing_candidate_rejects_register_drift() -> None:
    tr = _StubTranslator("지금 바로 시스템 안내 시작해.")
    out = condense_dubbing_candidate(
        source_text="Let us begin the detailed system walkthrough right now.",
        current_text="지금 바로 상세한 시스템 안내를 모두 함께 시작하도록 하겠습니다.",
        slot_budget_sec=1.5,
        raw_duration_sec=2.9,
        translator=tr,
        expected_register="yo",
    )
    assert out["accepted"] is False
    assert "register_mismatch" in out["risks"]


def test_condense_dubbing_candidate_accepts_verified_shorter_text() -> None:
    tr = _StubTranslator("6시간마다 2알씩 드세요.")
    out = condense_dubbing_candidate(
        source_text="Take 2 pills every 6 hours with water.",
        current_text="물과 함께 6시간마다 알약 2알을 꼭 복용해 주세요.",
        slot_budget_sec=1.6,
        raw_duration_sec=3.2,
        translator=tr,
        expected_register="yo",
    )
    assert out["accepted"] is True
    assert out["dub_text"] == "6시간마다 2알씩 드세요."
    assert out["reason"] == "condensed"
    assert tr.calls == 1
    assert tr.last_items[0]["sec"] == 1.6
    assert 4 <= tr.last_items[0]["budget"] < tr.last_items[0]["spoken_len"]
    assert tr.last_items[0]["register"] == "polite"


def test_casual_condensation_does_not_restore_audience_honorifics() -> None:
    outcome = condense_dubbing_candidate(
        source_text="As you can see, your photo is darker.",
        current_text="보다시피, 지금 화면에서 확인할 수 있듯이 네 사진은 훨씬 더 어두워.",
        slot_budget_sec=2.0,
        raw_duration_sec=4.0,
        translator=_StubTranslator("보시다시피, 여러분의 사진이 어두워."),
        expected_register="casual",
    )
    assert outcome["accepted"] is True
    assert outcome["dub_text"] == "보다시피, 네 사진이 어두워."


@dataclass
class _StubSession:
    generation_id: int
    detected_language: str = "en"

    class _Opts:
        video_path = "https://example.com/watch?v=1"
        translator_backend = "llm_local"
        translator_model = "dummy"

    options = _Opts()

    def _effective_glossary(self) -> str:
        return ""


def test_condense_dub_endpoint_stale_generation_rejected(monkeypatch) -> None:
    sess = _StubSession(generation_id=5)
    monkeypatch.setattr(srv.player_manager, "get_session", lambda sid: sess if sid == "s1" else None)

    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/tts/condense-dub",
        json={
            "source_text": "Take 2 pills every 6 hours.",
            "current_text": "6시간마다 알약 2개를 복용하세요.",
            "slot_budget_sec": 1.5,
            "raw_duration_sec": 2.8,
            "session_id": "s1",
            "generation_id": 4,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] is False
    assert body["reason"] == "stale_generation"
    assert body["generation_id"] == 5


def test_condense_dub_endpoint_skips_unloaded_local_llm(monkeypatch) -> None:
    unloaded = _StubTranslator("짧음", translator_id="llm_local", is_loaded=False)
    monkeypatch.setattr(srv.player_manager, "get_session", lambda _sid: None)
    monkeypatch.setattr(srv.shared_translator_registry, "get_translator", lambda _opts: unloaded)

    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/tts/condense-dub",
        json={
            "source_text": "Take 2 pills every 6 hours.",
            "current_text": "6시간마다 알약 2개를 복용하세요.",
            "slot_budget_sec": 1.5,
            "raw_duration_sec": 2.8,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] is False
    assert body["reason"] == "translator_unavailable"
    assert unloaded.calls == 0


def test_condense_dub_endpoint_accepts_verified_candidate(monkeypatch) -> None:
    sess = _StubSession(generation_id=7)
    tr = _StubTranslator("6시간마다 2알씩 드세요.", translator_id="llm_local", is_loaded=True)
    monkeypatch.setattr(srv.player_manager, "get_session", lambda sid: sess if sid == "s1" else None)
    monkeypatch.setattr(srv.player_manager._translator_registry, "get_translator", lambda _opts: tr)

    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/tts/condense-dub",
        json={
            "source_text": "Take 2 pills every 6 hours with water.",
            "current_text": "물과 함께 6시간마다 알약 2알을 꼭 복용해 주세요.",
            "slot_budget_sec": 1.6,
            "raw_duration_sec": 3.2,
            "session_id": "s1",
            "generation_id": 7,
            "expected_register": "yo",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] is True
    assert body["dub_text"] == "6시간마다 2알씩 드세요."
    assert body["generation_id"] == 7
    assert tr.calls == 1


def test_condense_dub_endpoint_prefers_explicit_cue_language(monkeypatch) -> None:
    import asyncio

    from api.routers.tts import condense_dubbing_text_endpoint
    from api.schemas import TtsCondenseDubRequest
    from core.service import translation_helper

    session = _StubSession(generation_id=7)
    translator = _StubTranslator("20분 남았어요.", translator_id="llm_local", is_loaded=True)
    monkeypatch.setattr(srv.player_manager, "get_session", lambda _sid: session)
    monkeypatch.setattr(srv.player_manager._translator_registry, "get_translator", lambda _opts: translator)
    observed = []

    def collect(**kwargs):
        observed.append(kwargs["source_lang"])
        return {"accepted": True}

    monkeypatch.setattr(translation_helper, "condense_dubbing_candidate", collect)
    payload = {
        "source_text": "Il reste 20 minutes.",
        "current_text": "20분이 남았습니다.",
        "slot_budget_sec": 1.5,
        "raw_duration_sec": 3.0,
        "session_id": "mixed-session",
    }
    for data in ({**payload, "source_lang": "fr"}, payload, {**payload, "source_lang": "mixed"}):
        assert asyncio.run(condense_dubbing_text_endpoint(TtsCondenseDubRequest(**data)))["accepted"]
    assert observed == ["fr", "en", "en"]


def test_predicted_dub_checks_gain_and_avoids_translation_for_fitting_cues(monkeypatch) -> None:
    import asyncio

    from api.routers.tts import condense_dubbing_text_endpoint
    from api.schemas import TtsCondenseDubRequest

    original = "물과 함께 여섯 시간마다 약 두 알을 복용하세요."
    shortened = "물과 함께 6시간마다 2알씩 드세요."
    tr = _StubTranslator(shortened, translator_id="llm_local", is_loaded=True)
    sess = _StubSession(generation_id=7)
    monkeypatch.setattr(srv.player_manager, "get_session", lambda _sid: sess)
    monkeypatch.setattr(srv.player_manager._translator_registry, "get_translator", lambda _opts: tr)
    request = TtsCondenseDubRequest(
        source_text="Take two pills with water every six hours.",
        current_text=original,
        slot_budget_sec=1.8,
        session_id="s1",
        generation_id=7,
        expected_register="yo",
        prediction_voice_id="M1",
    )
    durations = {original: 2.1, shortened: 1.64}
    monkeypatch.setattr(
        srv.tts_dubbing_service, "predict_supertonic_duration", lambda text, **_opts: durations[text],
    )
    assert asyncio.run(condense_dubbing_text_endpoint(request))["reason"] == "within_budget"
    assert tr.calls == 0

    durations[original] = 3.2
    result = asyncio.run(condense_dubbing_text_endpoint(request))
    assert result["accepted"] is True
    assert result["dub_text"] == shortened
    assert tr.calls == 1

    durations[shortened] = 3.0
    result = asyncio.run(condense_dubbing_text_endpoint(request))
    assert result["reason"] == "insufficient_predicted_gain"
    assert result["dub_text"] == original


def test_condense_dubbing_rejects_omitted_specific_and_accepts_preserved_qualifier() -> None:
    src = "I guess it really depends on the specific question you are asking her."
    cur = "그녀에게 어떤 구체적인 질문을 하느냐에 따라 정말 달라지는 것 같네요."

    # P3.1-A: 구체 한정어(specific) 누락 후보는 거부되어야 함
    bad_tr = _StubTranslator("그녀에게 무엇을 물어보느냐에 따라 달라요.")
    bad_out = condense_dubbing_candidate(
        source_text=src,
        current_text=cur,
        slot_budget_sec=2.0,
        raw_duration_sec=3.1,
        translator=bad_tr,
        expected_register="yo",
    )
    assert bad_out["accepted"] is False
    assert "missing_qualifier_specific" in bad_out["risks"]

    # 구체 한정어(정확히)와 의문 의미가 보존된 간결 대사는 채택 가능해야 함
    good_tr = _StubTranslator("그녀에게 정확히 뭘 묻느냐에 따라 달라지는 것 같아요.")
    good_out = condense_dubbing_candidate(
        source_text=src,
        current_text=cur,
        slot_budget_sec=2.0,
        raw_duration_sec=3.1,
        translator=good_tr,
        expected_register="yo",
    )
    assert good_out["accepted"] is True
    assert good_out["dub_text"] == "그녀에게 정확히 뭘 묻느냐에 따라 달라지는 것 같아요."


def test_condense_dubbing_preserves_only_at_least_unless_temporal_and_question() -> None:
    # 1) only 누락 거부
    out_only = condense_dubbing_candidate(
        source_text="Only administrators can change the backup policy.",
        current_text="오직 관리자만 백업 정책을 변경할 수 있습니다.",
        slot_budget_sec=1.6,
        raw_duration_sec=2.8,
        translator=_StubTranslator("관리자가 백업 정책을 바꿉니다."),
    )
    assert out_only["accepted"] is False
    assert "missing_qualifier_only" in out_only["risks"]

    # 2) at least 누락 거부
    out_least = condense_dubbing_candidate(
        source_text="You need at least 3 backups before deploying.",
        current_text="배포 전에 최소 3개의 백업이 필요합니다.",
        slot_budget_sec=1.5,
        raw_duration_sec=2.7,
        translator=_StubTranslator("배포 전에 3개 백업이 필요해요."),
    )
    assert out_least["accepted"] is False
    assert "missing_qualifier_at_least" in out_least["risks"]

    # 3) unless 누락 거부
    out_unless = condense_dubbing_candidate(
        source_text="Do not restart the node unless the queue is empty.",
        current_text="대기열이 비어 있지 않으면 노드를 재시작하지 마세요.",
        slot_budget_sec=1.6,
        raw_duration_sec=2.9,
        translator=_StubTranslator("대기열 확인 후 노드를 재시작하지 마세요."),
    )
    assert out_unless["accepted"] is False
    assert "missing_qualifier_unless_except" in out_unless["risks"]

    # 4) 의문형 -> 평서형 변질 거부
    out_q = condense_dubbing_candidate(
        source_text="Did you really test that module?",
        current_text="그 모듈을 정말 테스트해 보셨나요?",
        slot_budget_sec=1.3,
        raw_duration_sec=2.3,
        translator=_StubTranslator("그 모듈을 테스트했어요."),
    )
    assert out_q["accepted"] is False
    assert "sentence_type_mismatch" in out_q["risks"]

    # 5) 시간 관계(before -> 후) 변질 거부
    out_time = condense_dubbing_candidate(
        source_text="Save the snapshot before you close the session.",
        current_text="세션을 닫기 전에 스냅샷을 저장하세요.",
        slot_budget_sec=1.4,
        raw_duration_sec=2.6,
        translator=_StubTranslator("닫은 후에 저장하세요."),
    )
    assert out_time["accepted"] is False
    assert "temporal_order_mismatch" in out_time["risks"]


def test_engine_speed_profile_caps_and_gpu_exclusion() -> None:
    from core.service.tts_dubbing_service import get_engine_speed_profile

    sup_native = get_engine_speed_profile("supertonic", base_speed=1.08, isochronous_mode=False)
    assert sup_native["closed_loop_eligible"] is True
    assert sup_native["supports_native_speed"] is True
    assert sup_native["native_speed_cap"] == 1.58
    assert sup_native["wsola_stretch_cap"] == 1.42
    assert sup_native["effective_speed_cap"] == 1.58

    qwen = get_engine_speed_profile("qwen3", base_speed=1.08, isochronous_mode=True)
    assert qwen["closed_loop_eligible"] is False
    assert qwen["supports_native_speed"] is False

    clone = get_engine_speed_profile("qwen3_clone", base_speed=1.08, isochronous_mode=False)
    assert clone["closed_loop_eligible"] is False

    edge = get_engine_speed_profile("edge_tts", base_speed=1.08, isochronous_mode=True)
    assert edge["closed_loop_eligible"] is False


def test_condense_dubbing_allows_valid_korean_paraphrases_without_false_rejection() -> None:
    # 1) "at least 3" -> "3개 이상" 정상 의역은 기각하지 않아야 함
    out_ge = condense_dubbing_candidate(
        source_text="You need at least 3 backups before deploying.",
        current_text="배포 전 최소 3개의 백업이 꼭 필요합니다.",
        slot_budget_sec=1.5,
        raw_duration_sec=2.7,
        translator=_StubTranslator("배포 전 백업 3개 이상 필요해요."),
    )
    assert out_ge["accepted"] is True

    # 2) "not only A but also B" 누적 표현 축약 시 배타 한정어(only)로 오인해 기각하지 않아야 함
    out_not_only = condense_dubbing_candidate(
        source_text="This design is not only faster, but also much safer for users.",
        current_text="이 설계는 더 빠를 뿐만 아니라 사용자에게도 훨씬 안전합니다.",
        slot_budget_sec=1.5,
        raw_duration_sec=2.8,
        translator=_StubTranslator("더 빠르고 훨씬 안전한 설계입니다."),
    )
    assert out_not_only["accepted"] is True

    # 3) 띄어쓰기 없는 부정어('안돼요', '못해요') 보존 정상 통과 확인
    out_neg = condense_dubbing_candidate(
        source_text="You cannot skip the backup check here.",
        current_text="여기서는 백업 점검을 절대 건너뛸 수 없습니다.",
        slot_budget_sec=1.3,
        raw_duration_sec=2.5,
        translator=_StubTranslator("백업 점검 생략은 안돼요."),
    )
    assert out_neg["accepted"] is True


def test_tts_predictor_does_not_force_concise_subtitle_distortion_and_preserves_glossary(tmp_path) -> None:
    from core.domain.models import AsrSegment
    from core.infra.repository.sqlite_cache import SqliteTranslationCache
    from core.service.translation_helper import translate_chunk_with_cache

    seen_concise_flags: list[bool] = []

    class _HintInspectingTranslator:
        def translate_batch(self, texts, *, line_hints=None, on_group_translated=None, **kwargs):
            seen_concise_flags.extend(bool((h or {}).get("concise")) for h in (line_hints or []))
            out = ["작년에 후지 GFX 시스템으로 바꿨어요." for _ in texts]
            if on_group_translated:
                on_group_translated(list(range(len(out))), out)
            return out

    res = translate_chunk_with_cache(
        [AsrSegment(1, 0.0, 2.0, "I swapped to the Fuji GFX system last year.", language="en")],
        _HintInspectingTranslator(),
        SqliteTranslationCache(tmp_path / "dub_screen_sub.db"),
        source_lang="en",
        target_lang="ko",
        model_cache_key="screen-sub-no-concise",
        use_cache=False,
        context_before=[],
        concise_dubbing=False,
        dub_duration_predictor=lambda _txt: 1.5,
    )
    assert res[0].translated_text == "작년에 후지 GFX 시스템으로 바꿨어요."
    assert seen_concise_flags == [False]

    # 더빙 압축 후보가 용어집 목표어('후지')를 누락하면 즉시 거부되어야 함
    dropped_gl = condense_dubbing_candidate(
        source_text="I swapped from Nikon to Fuji last year.",
        current_text="작년에 니콘에서 후지로 바꿨어요.",
        slot_budget_sec=1.2,
        raw_duration_sec=2.4,
        translator=_StubTranslator("작년에 바꿨어요."),
        glossary="Fuji=후지\nNikon=니콘",
    )
    assert dropped_gl["accepted"] is False
    assert dropped_gl["reason"] == "glossary_term_dropped"


# ══════════════════════════════════════════════════════════════════════════════
# [test_isochronous_dubbing.py]
# ══════════════════════════════════════════════════════════════════════════════

import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from config import AppSettings
from core.domain.interfaces import TtsEngineInterface
from core.infra.tts.indextts_adapter import (
    IndexTts2Adapter,
    compute_duration_token_budget,
    decode_wav_bytes_to_mono_float32,
)
from core.infra.tts.registry import TtsEngineRegistry
from core.service.tts_dubbing_service import TtsDubbingService, encode_wav_pcm16


def _sine_wave(duration_sec: float, sr: int = 24000, freq: float = 220.0) -> np.ndarray:
    t = np.arange(int(duration_sec * sr), dtype=np.float32) / float(sr)
    return (0.35 * np.sin(2.0 * math.pi * freq * t)).astype(np.float32)


class _DummyEngine(TtsEngineInterface):
    engine_id = "supertonic"
    supports_native_speed = False
    supports_duration_control = False

    def __init__(self, duration_sec: float = 3.0, sr: int = 24000) -> None:
        self._dur = duration_sec
        self._sr = sr
        self.calls: list[dict[str, Any]] = []

    def list_voices(self) -> list[dict[str, str]]:
        return [{"id": "F1", "label": "F1", "gender": "female"}]

    def synthesize_waveform(self, text: str, **kwargs: Any) -> tuple[np.ndarray, int]:
        self.calls.append({"text": text, **kwargs})
        return _sine_wave(self._dur, sr=self._sr), self._sr


def test_supertonic_fits_moderately_short_speech_without_padding_reactions(monkeypatch):
    class DeferredEngine(_DummyEngine):
        def synthesize_waveform(self, text: str, *, defer_time_stretch=False, **kwargs):
            assert defer_time_stretch
            return super().synthesize_waveform(text, **kwargs)

    engine = DeferredEngine(duration_sec=1.5)
    registry = TtsEngineRegistry(AppSettings())
    monkeypatch.setattr(registry, "get", lambda _: engine)
    service = TtsDubbingService(registry)
    baseline = service.synthesize_clip("보통 길이의 문장이야.", target_duration_sec=1.75, max_duration_sec=2.2)
    aligned = service.synthesize_clip("보통 길이의 문장이야.", target_duration_sec=1.75,
                                      max_duration_sec=2.2, isochronous_mode=True)
    assert baseline and aligned
    assert baseline.duration_sec + 0.12 < aligned.duration_sec <= 1.75
    assert aligned.applied_speed >= 0.95

    engine._dur = 0.5
    reaction = service.synthesize_clip("응!", target_duration_sec=1.75,
                                       max_duration_sec=2.2, isochronous_mode=True)
    assert reaction and reaction.duration_sec < 0.55


def test_indextts2_duration_tokens_payload_and_http_mock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert compute_duration_token_budget(None) is None
    assert compute_duration_token_budget(2.4) == 120
    assert compute_duration_token_budget(0.2) == 20  # min_tokens 클램프

    ref_wav = tmp_path / "ref.wav"
    ref_wav.write_bytes(encode_wav_pcm16(_sine_wave(0.5), 24000))

    adapter = IndexTts2Adapter(api_url="http://127.0.0.1:7865")
    payload = adapter.build_request_payload(
        "안녕하세요, 스냅플레이어입니다.",
        voice_id="clone",
        lang="ko",
        target_duration_sec=2.4,
        ref_audio_path=str(ref_wav),
        emotion_prompt="cheerful and confident",
        emotion_alpha=0.75,
    )
    assert payload["duration_control"] is True
    assert payload["target_duration_sec"] == 2.4
    assert payload["duration_tokens"] == 120
    assert payload["emotion_prompt"] == "cheerful and confident"
    assert payload["emotion_alpha"] == 0.75
    assert "speaker_ref_base64" in payload

    # HTTP 모킹으로 WAV 디코딩 검증
    expected_wav = encode_wav_pcm16(_sine_wave(2.35, sr=24000), 24000)
    monkeypatch.setattr(adapter, "_request_wav_bytes", lambda _p: expected_wav)

    samples, sr = adapter.synthesize_waveform(
        "테스트 문장입니다.",
        target_duration_sec=2.4,
        emotion_prompt="calm",
    )
    assert sr == 24000
    assert abs((samples.size / sr) - 2.35) < 0.05
    assert adapter.is_loaded is True


def test_indextts2_graceful_fallback_when_unconfigured() -> None:
    fallback = _DummyEngine(duration_sec=1.5)
    adapter = IndexTts2Adapter(
        api_url="",
        fallback_engine_factory=lambda: fallback,
        fallback_engine_name="supertonic",
    )
    assert adapter.is_available() is False
    samples, sr = adapter.synthesize_waveform("폴백 테스트", speaker_gender="male")
    assert sr == 24000
    assert len(fallback.calls) == 1
    assert fallback.calls[0]["voice_id"] == "M1"
    assert samples.size > 0


def test_universal_isochronous_duration_fitting_compress_and_stretch(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1) 생성 오디오(3.0s) > 목표 슬롯(2.2s) -> 자연 범위 내 WSOLA 압축으로 등시성 맞춤
    dummy_long = _DummyEngine(duration_sec=3.0)

    class _FakeReg:
        def get(self, _engine_id: str) -> TtsEngineInterface:
            return dummy_long

        def list_engines(self) -> list[dict[str, Any]]:
            return []

    svc = TtsDubbingService(_FakeReg())  # type: ignore[arg-type]
    clip_fast = svc.synthesize_clip(
        "긴 문장을 목표 슬롯에 맞춰 등시성 압축합니다.",
        engine_id="supertonic",
        target_duration_sec=2.2,
        isochronous_mode=True,
    )
    assert clip_fast is not None
    assert clip_fast.isochronous_applied is True
    assert clip_fast.duration_sec < 2.5

    from core.service import tts_dubbing_service

    real_stretch = tts_dubbing_service.wsola_time_stretch
    passes = []

    def record_stretch(samples, sample_rate, factor):
        passes.append(factor)
        return real_stretch(samples, sample_rate, factor)

    monkeypatch.setattr(tts_dubbing_service, "wsola_time_stretch", record_stretch)
    combined = svc.synthesize_clip(
        "다음 발화에 맞추기 위해 슬롯 제한도 적용합니다.",
        target_duration_sec=2.7,
        max_duration_sec=2.1,
        isochronous_mode=True,
    )
    assert combined is not None
    assert combined.duration_sec <= 2.1
    assert len(passes) == 1

    # 2) 생성 오디오(1.2s) < 목표 슬롯(2.4s) -> 자연 하한(0.86x) 내에서 부드럽게 늘림
    dummy_short = _DummyEngine(duration_sec=1.2)
    svc_short = TtsDubbingService(
        type("_R", (), {"get": lambda self, _e: dummy_short, "list_engines": lambda self: []})()  # type: ignore[arg-type]
    )
    clip_slow = svc_short.synthesize_clip(
        "짧은 문장을 부드럽게 확장합니다.",
        engine_id="supertonic",
        target_duration_sec=2.4,
        isochronous_mode=True,
    )
    assert clip_slow is not None
    assert clip_slow.isochronous_applied is True
    assert clip_slow.duration_sec > 1.25


def test_tts_registry_lists_indextts2_and_api_schema_accepts_isochronous_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = AppSettings(_env_file=None, indextts_api_url="http://127.0.0.1:7865")
    reg = TtsEngineRegistry(settings)
    engines = reg.list_engines()
    idx_entry = next((e for e in engines if e["id"] == "indextts2"), None)
    assert idx_entry is not None
    assert idx_entry["duration_control"] is True
    assert idx_entry["voice_cloning"] is True
    assert idx_entry["available"] is True
    assert reg.get("indextts25").engine_id == "indextts2"

    # API 통합 확인 (/api/tts/voices 및 /api/tts/synthesize 등시성 헤더)
    import server as srv

    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    voices_resp = client.get("/api/tts/voices", params={"engine": "indextts2"})
    assert voices_resp.status_code == 200
    assert any(e["id"] == "indextts2" for e in voices_resp.json()["engines"])

    # 실제 합성은 더미 엔진 모킹으로 고속 검증
    dummy = _DummyEngine(duration_sec=2.8)
    monkeypatch.setattr(srv.tts_registry, "get", lambda _e="supertonic": dummy)
    synth_resp = client.post(
        "/api/tts/synthesize",
        json={
            "text": "등시성 더빙 API 통합 테스트입니다.",
            "engine": "supertonic",
            "target_duration_sec": 2.1,
            "isochronous_mode": True,
            "emotion_prompt": "calm",
            "emotion_alpha": 0.5,
        },
    )
    assert synth_resp.status_code == 200
    assert synth_resp.headers.get("X-Substream-TTS-Isochronous") == "1"
    samples, sr = decode_wav_bytes_to_mono_float32(synth_resp.content)
    assert sr == 24000 and samples.size > 0


# ══════════════════════════════════════════════════════════════════════════════
# [test_prosody_and_dubbing_pipeline.py]
# ══════════════════════════════════════════════════════════════════════════════

import numpy as np

from core.domain.interfaces import TranslationCacheRepositoryInterface
from core.domain.models import AsrSegment, SubtitleSegment
from core.infra.asr.segment_prosody import (
    SpeakerProsodyBaseline,
    extract_raw_segment_prosody,
)
from core.infra.translation.domain_context import classify_media_domain, format_topic_context_block
from core.infra.translation.prompt_utils import repair_asr_subword_splits
from core.infra.tts.time_stretch import (
    apply_prosody_contour,
    apply_rms_gain_db,
    pitch_shift_preserving_duration,
)
from core.service.translation_helper import enrich_segments_with_dub_text, translate_chunk_with_cache


class _MemCache(TranslationCacheRepositoryInterface):
    def __init__(self) -> None:
        self._m: dict[tuple[str, str, str, str], str] = {}

    def get(self, source_text: str, source_lang: str, target_lang: str, context_hash: str) -> str | None:
        return self._m.get((source_text, source_lang, target_lang, context_hash))

    def put(self, source_text: str, translated_text: str, source_lang: str, target_lang: str, context_hash: str) -> None:
        self._m[(source_text, source_lang, target_lang, context_hash)] = translated_text


class _StubDubTranslator:
    translator_id = "llm_local"
    is_loaded = True

    def __init__(self) -> None:
        self.translated_inputs: list[str] = []
        self.condense_calls: int = 0

    def translate_batch(self, texts: list[str], **_kwargs: object) -> list[str]:
        self.translated_inputs.extend(texts)
        return ["살짝 경련하다가 반응이 사라집니다." for _ in texts]

    def condense_for_dubbing_batch(self, items: list[dict[str, object]], **_kwargs: object) -> list[str]:
        self.condense_calls += 1
        return ["증거와 전문가 조언이 중요합니다." for _ in items]


def _make_tone(freq_hz: float, amp: float, dur_sec: float = 0.8, sr: int = 16000) -> np.ndarray:
    t = np.arange(int(round(dur_sec * sr)), dtype=np.float32) / float(sr)
    return (amp * np.sin(2.0 * np.pi * freq_hz * t)).astype(np.float32)


def _peak_freq_hz(samples: np.ndarray, sr: int = 16000) -> float:
    win = np.hanning(samples.size).astype(np.float32)
    mag = np.abs(np.fft.rfft(samples * win))
    freqs = np.fft.rfftfreq(samples.size, 1.0 / float(sr))
    return float(freqs[int(np.argmax(mag))])


def test_pitch_shift_preserving_duration_tracks_direction_and_sample_count() -> None:
    sr = 16000
    tone = _make_tone(180.0, 0.35, dur_sec=0.8, sr=sr)

    up = pitch_shift_preserving_duration(tone, sr, +2.0)
    down = pitch_shift_preserving_duration(tone, sr, -2.0)

    assert up.size == tone.size
    assert down.size == tone.size
    assert _peak_freq_hz(up, sr) > 195.0
    assert _peak_freq_hz(down, sr) < 168.0
    assert float(np.max(np.abs(up))) <= 0.985


def test_apply_rms_gain_db_and_prosody_contour_clamps_without_clipping() -> None:
    sr = 16000
    loud = _make_tone(200.0, 0.85, dur_sec=0.4, sr=sr)
    boosted = apply_rms_gain_db(loud, +6.0, max_peak=0.96)
    assert boosted.size == loud.size
    assert float(np.max(np.abs(boosted))) <= 0.961

    quiet = _make_tone(150.0, 0.15, dur_sec=0.5, sr=sr)
    contoured = apply_prosody_contour(quiet, sr, pitch_shift_st=+1.5, gain_db=+2.0)
    assert contoured.size == quiet.size
    assert float(np.sqrt(np.mean(contoured ** 2))) > float(np.sqrt(np.mean(quiet ** 2)))


def test_segment_prosody_and_speaker_baseline_detect_relative_tone() -> None:
    sr = 16000
    base = SpeakerProsodyBaseline()
    calm_pcm = _make_tone(100.0, 0.12, dur_sec=1.0, sr=sr)
    mid_pcm = _make_tone(115.0, 0.18, dur_sec=1.0, sr=sr)
    high_pcm = _make_tone(148.0, 0.28, dur_sec=1.0, sr=sr)

    base.observe_and_resolve("S1", extract_raw_segment_prosody(calm_pcm, sr))
    base.observe_and_resolve("S1", extract_raw_segment_prosody(mid_pcm, sr))
    high_res = base.observe_and_resolve("S1", extract_raw_segment_prosody(high_pcm, sr))

    assert high_res.f0_med_hz > 140.0
    # 포먼트 이동으로 같은 화자 음색이 굵어지거나 얇아지지 않도록 피치 시프트는 항상 0.0 고정
    assert high_res.pitch_shift_st == 0.0
    assert high_res.gain_db > 0.4
    assert high_res.tone_tag == "energetic_high"
    assert high_res.qwen_instruct


def test_medical_bio_domain_detects_organ_and_dna_translation_context() -> None:
    lines = [
        "Your blood stops moving while heart and lungs begin to shut down.",
        "Lactic acid builds up as enzymes break cell membranes apart.",
        "Many cells are still translating your DNA into proteins.",
    ]
    prof = classify_media_domain(title="Dying Is Complicated", sample_lines=lines)
    assert prof is not None
    assert prof.domain_id == "medical_bio"

    block = format_topic_context_block(
        video_title="Dying Is Complicated",
        source_lines=["Many cells are still translating your DNA into proteins."],
        target_lang="Korean",
    )
    assert "단백질 합성/유전자 발현" in block


def test_repair_asr_subword_splits_fixes_fragments_without_false_joins() -> None:
    assert repair_asr_subword_splits("Jer ks a bit.") == "Jerks a bit."
    assert repair_asr_subword_splits("Our newest Mer ch drop") == "Our newest Merch drop"
    assert repair_asr_subword_splits("activate stress respons es") == "activate stress responses"
    # 정상 영어 표현은 절대 합치지 않아야 함
    assert repair_asr_subword_splits("In less than 20 minutes, way less efficient") == "In less than 20 minutes, way less efficient"
    assert repair_asr_subword_splits("walk in to check") == "walk in to check"


def test_enrich_segments_with_dub_text_keeps_screen_subtitle_and_sets_concise_dub_text() -> None:
    segs = [
        SubtitleSegment(
            index=1,
            start_sec=0.0,
            end_sec=2.0,
            source_text="Like us, they make sure work relies on evidence and consultation with experts.",
            translated_text="우리처럼 그들도 증거에 기반하고 전문가들과 상의하는지 정말 중요하게 신경 씁니다.",
            source_lang="en",
            target_lang="ko",
        ),
    ]
    tr = _StubDubTranslator()
    # raw_1x = 3.2s vs slot 2.0 (+0.75 tail = 2.75 -> wait 1 seg has tail +0.75 => add seg 2 immediately after)
    segs.append(
        SubtitleSegment(
            index=2,
            start_sec=2.0,
            end_sec=4.0,
            source_text="And it is free.",
            translated_text="그리고 무료입니다.",
            source_lang="en",
            target_lang="ko",
        )
    )
    updated, changed = enrich_segments_with_dub_text(
        segs,
        translator=tr,
        duration_predictor=lambda txt: 3.1 if "중요하게" in txt else (1.8 if "조언" in txt else 0.9),
        source_lang="en",
        target_lang="ko",
    )
    assert changed == [0]
    assert updated[0].translated_text == segs[0].translated_text
    assert updated[0].dub_text == "증거와 전문가 조언이 중요합니다."
    assert updated[0].to_dict()["dub_text"] == "증거와 전문가 조언이 중요합니다."
    assert "dub_text" not in updated[1].to_dict()


def test_translate_chunk_repairs_asr_split_before_sending_to_translator() -> None:
    from core.infra.translation.register_consistency import SpeakerRegisterTracker

    tr = _StubDubTranslator()
    tracker = SpeakerRegisterTracker(preferred_register="casual")
    subs = translate_chunk_with_cache(
        [
            AsrSegment(index=1, start_sec=0.0, end_sec=1.4, text="Jer ks a bit.", language="en", speaker="S1"),
            AsrSegment(index=2, start_sec=1.4, end_sec=3.0, text="Another short bit.", language="en", speaker="S1"),
        ],
        tr,
        _MemCache(),
        source_lang="en",
        target_lang="ko",
        model_cache_key="test-repair",
        use_cache=False,
        context_before=[],
        register_tracker=tracker,
        dub_duration_predictor=lambda txt: 2.5 if len(txt) > 14 else 1.2,
    )
    assert subs[0].source_text == "Jer ks a bit."
    assert tr.translated_inputs[0] == "Jerks a bit."


def test_repair_asr_spoken_tech_and_ai_vs_science_context_disambiguation() -> None:
    from core.infra.translation.terminology_ko import correct_korean_translation_calques

    # 1) ASR 구어체 분절·기술 표기·말더듬 복구
    assert repair_asr_subword_splits("draw three D horse with three JS.") == "draw 3D horse with Three.js."
    assert repair_asr_subword_splits("But but you might be wondering") == "But you might be wondering"
    assert repair_asr_subword_splits("use it in their anti-gravity IDE") == "use it in their Antigravity IDE"
    assert repair_asr_subword_splits("only includes Opus five point five") == "only includes Opus 5.5"
    assert repair_asr_subword_splits("can Ne on generate a 3JS scene?") == "can Neon generate a Three.js scene?"
    assert repair_asr_subword_splits("at a$1.5 trillion and fifteen $15") == "at a $1.5 trillion and $15"

    # 2) 도메인 앵커: AI 영상에서는 Hydrogen/Carbon/Neon/Argon을 모델 고유명사 음차로 안내
    ai_block = format_topic_context_block(
        video_title="Google Neon vs Carbon & Hydrogen",
        media_context="Google dropped Gemini 4 Neon mid-tier model.",
        source_lines=["how it fits next to hydrogen and carbon", "use Antigravity IDE"],
        target_lang="Korean",
    )
    assert "하이드로젠 / 카본 / 네온 / 아르곤" in ai_block
    assert "안티그래비티" in ai_block

    # 3) AI 문맥에서는 원소명 직역('수소', '탄소')과 제품명 직역('무중력 IDE', '인공 분석', 'D자 모양 말 세 마리') 교정
    ai_ctx = "Google released Gemini 4 Neon, Hydrogen, Carbon, Argon, Antigravity IDE, and Artificial Analysis benchmarks."
    assert (
        correct_korean_translation_calques(
            "how it fits next to hydrogen and carbon,",
            "수소랑 탄소 옆에 어떻게 들어맞는지 알아볼 거야.",
            source_lang="en",
            target_lang="ko",
            batch_source_context=ai_ctx,
        )
        == "하이드로젠이랑 카본 옆에 어떻게 들어맞는지 알아볼 거야."
    )
    assert (
        correct_korean_translation_calques(
            "use it in their Antigravity IDE,",
            "걔네의 무중력 IDE에서 쓰는 걸 추천해.",
            source_lang="en",
            target_lang="ko",
            batch_source_context=ai_ctx,
        )
        == "걔네의 안티그래비티 IDE에서 쓰는 걸 추천해."
    )
    assert (
        correct_korean_translation_calques(
            "On the artificial analysis intelligence index,",
            "인공 분석 지능 지수에서는,",
            source_lang="en",
            target_lang="ko",
            batch_source_context=ai_ctx,
        )
        == "아티피셜 어낼리시스 지능 지수에서는,"
    )
    assert (
        correct_korean_translation_calques(
            "draw 3D horse with Three.js.",
            "D자 모양 말 세 마리를 JS 세 개로 그리는 거 말이야.",
            source_lang="en",
            target_lang="ko",
            batch_source_context=ai_ctx,
        )
        == "3D 말을 Three.js로 그리는 거 말이야."
    )

    # 4) 반대로 실제 과학/화학/탄소배출/네온사인/우주 무중력 문맥에서는 원어 직역을 건드리지 않아야 함
    assert (
        correct_korean_translation_calques(
            "Water is made of hydrogen and oxygen atoms in chemistry.",
            "물은 화학에서 수소와 산소 원자로 이루어져 있어.",
            source_lang="en",
            target_lang="ko",
            batch_source_context="chemistry hydrogen atom molecule",
        )
        == "물은 화학에서 수소와 산소 원자로 이루어져 있어."
    )
    assert (
        correct_korean_translation_calques(
            "Reducing carbon emissions helps stop climate change.",
            "탄소 배출을 줄이면 기후 변화를 막는 데 도움이 돼.",
            source_lang="en",
            target_lang="ko",
            batch_source_context="carbon emissions climate change",
        )
        == "탄소 배출을 줄이면 기후 변화를 막는 데 도움이 돼."
    )
    assert (
        correct_korean_translation_calques(
            "In zero gravity, astronauts float in the space station.",
            "무중력 상태에서 우주비행사들이 우주정거장에 떠다녀.",
            source_lang="en",
            target_lang="ko",
            batch_source_context="space astronauts zero gravity",
        )
        == "무중력 상태에서 우주비행사들이 우주정거장에 떠다녀."
    )


# ══════════════════════════════════════════════════════════════════════════════
# [test_pronunciation_ko.py]
# ══════════════════════════════════════════════════════════════════════════════

import json
from pathlib import Path

from core.infra.tts.korean_number_reader import (
    decimal_to_sino_ko,
    int_to_native_ko,
    int_to_sino_ko,
)
from core.infra.tts.pronunciation_ko import (
    get_pronunciation_rules,
    normalize_ko_tts_pronunciation,
)
from core.service.tts_dubbing_service import normalize_tts_text


def test_korean_number_primitives() -> None:
    assert int_to_sino_ko(0) == "영"
    assert int_to_sino_ko(1) == "일"
    assert int_to_sino_ko(10) == "십"
    assert int_to_sino_ko(251) == "이백오십일"
    assert int_to_sino_ko(1000) == "천"
    assert int_to_sino_ko(1600) == "천육백"
    assert int_to_sino_ko(2024) == "이천이십사"
    assert int_to_sino_ko(10000) == "만"
    assert int_to_sino_ko(12500) == "만 이천오백"
    assert int_to_sino_ko(100000000) == "일억"
    assert int_to_sino_ko(-5) == "마이너스 오"

    assert int_to_native_ko(1, determiner=True) == "한"
    assert int_to_native_ko(2, determiner=True) == "두"
    assert int_to_native_ko(3, determiner=True) == "세"
    assert int_to_native_ko(4, determiner=True) == "네"
    assert int_to_native_ko(20, determiner=True) == "스무"
    assert int_to_native_ko(21, determiner=True) == "스물한"
    assert int_to_native_ko(100, determiner=True) == "백"

    assert decimal_to_sino_ko("8", "3") == "팔 점 삼"
    assert decimal_to_sino_ko("0", "05") == "영 점 영오"
    assert decimal_to_sino_ko("1,234", "56") == "천이백삼십사 점 오육"


def test_page_and_counter_spoken_korean_normalization() -> None:
    # 사용자 보고 사례: 251페이지 -> 이백오십일 페이지 (오독 [이오십일페이지] 방지)
    assert normalize_tts_text("251페이지 봐봐.") == "이백오십일 페이지 봐봐."
    assert normalize_tts_text("251페이지를 열어줘.") == "이백오십일 페이지를 열어줘."
    assert normalize_tts_text("251 페이지에서 확인해.") == "이백오십일 페이지에서 확인해."

    # 고유어 수사 vs 한자어 수사 구분 및 '3개월' vs '3개' prefix 충돌 방지
    assert normalize_tts_text("3개월 동안 3개를 20살에 2시간 30분씩 먹었어.") == (
        "삼 개월 동안 세 개를 스무 살에 두 시간 삼십 분씩 먹었어."
    )
    assert normalize_tts_text("1번째는 쉽고 2번째는 100개야.") == "첫 번째는 쉽고 두 번째는 백 개야."

    # 한국어 달력 고유 발음 예외 (6월 -> 유월, 10월 -> 시월)
    assert normalize_tts_text("2024년 6월 10일과 10월 3일에 만나자.") == (
        "이천이십사 년 유월 십 일과 시월 삼 일에 만나자."
    )

    # 화면비 · 시각 · 비율 · 분수 · 금액 · 온도 · 해상도 · 배속
    assert normalize_tts_text("80/20 분포와 16:9 화면비, 3:45에 만나자.") == (
        "팔십 대 이십 분포와 십육 대 구 화면비, 세 시 사십오 분에 만나자."
    )
    assert normalize_tts_text("12,500원짜리 커피를 3/4만 마셨어.") == (
        "만 이천오백 원짜리 커피를 사 분의 삼만 마셨어."
    )
    assert normalize_tts_text("기온은 -5℃이고 1920x1080 해상도에서 2x 속도로 돌려.") == (
        "기온은 마이너스 오 도이고 천구백이십 바이 천팔십 해상도에서 두 배 속도로 돌려."
    )
    assert normalize_tts_text("1.5x 배속으로 251쪽을 보면서 30대 직장인 자동차 2대를 비교했어.") == (
        "일 점 오 배속으로 이백오십일 쪽을 보면서 삼십 대 직장인 자동차 두 대를 비교했어."
    )


def test_external_json_override_rules_extensibility(tmp_path: Path) -> None:
    override_json = tmp_path / "tts_pronunciation_overrides.json"
    override_json.write_text(
        json.dumps(
            {
                "acronyms": {"BRAW": "비로우"},
                "brand_terms": {"substream": "서브스트림"},
                "units": {"nits": "니트"},
                "sino_counters": ["니트", "스레드"],
                "custom_overrides": {"ProRes RAW": "프로레스 로우"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    rules = get_pronunciation_rules(override_path=override_json)
    out = normalize_ko_tts_pronunciation(
        "Substream은 BRAW와 ProRes RAW를 1000nits, 16스레드로 처리해.",
        rules=rules,
    )
    assert out == "서브스트림은 비로우와 프로레스 로우를 천 니트, 십육 스레드로 처리해."


def test_mixed_case_camera_and_ai_model_numbers() -> None:
    assert (
        normalize_tts_text("내 생각에 이 렌즈는 XT2나 XT3 같은 거에 진짜 딱 맞는 것 같아.")
        == "내 생각에 이 렌즈는 엑스티투나 엑스티쓰리 같은 거에 진짜 딱 맞는 것 같아."
    )
    assert (
        normalize_tts_text("X Pro 카메라 같은 거, X Pro2나 새로운 X Pro3 같은 건 별로 아니야.")
        == "엑스 프로 카메라 같은 거, 엑스 프로투나 새로운 엑스 프로쓰리 같은 건 별로 아니야."
    )
    assert (
        normalize_tts_text("후지필름 X-Pro2와 X-Pro3, X-T5, iPhone 16 Pro, Gemma3, Qwen3를 비교해봐.")
        == "후지필름 엑스 프로투와 엑스 프로쓰리, 엑스 티파이브, 아이폰 십육 프로, 젬마쓰리, 큐원쓰리를 비교해봐."
    )
    assert normalize_tts_text("insta360과 X 시리즈와 Z 마운트를 함께 써봐.") == (
        "인스타 삼육공과 엑스 시리즈와 지 마운트를 함께 써봐."
    )
    assert (
        normalize_tts_text("내 소니 A7R 5랑 A7R 6에도 잘 맞거든.")
        == "내 소니 에이세븐 알 파이브랑 에이세븐 알 식스에도 잘 맞거든."
    )
    assert normalize_tts_text("GPT 5와 알파 7이랑 아이폰 6도 지원하고 아이폰 3대를 샀어.") == (
        "지피티파이브와 알파 세븐이랑 아이폰 식스도 지원하고 아이폰 세 대를 샀어."
    )
    assert normalize_tts_text("I love photography") == "I love photography"


def test_ai_dev_camera_terms_and_decimal_versions_without_lexicon() -> None:
    assert normalize_tts_text("Context7 테스트") == "컨텍스트 세븐 테스트"
    assert normalize_tts_text("Context 7 테스트") == "컨텍스트 세븐 테스트"
    assert (
        normalize_tts_text("Gemini와 Gemini4와 Gemini 4 비교")
        == "제미나이와 제미나이 포와 제미나이 포 비교"
    )
    assert normalize_tts_text("제미나이4랑 제미나이 4") == "제미나이 포랑 제미나이 포"
    assert normalize_tts_text("NEON과 Mythos와 Anthropic") == "네온과 미도스와 앤트로픽"
    assert normalize_tts_text("Mac과 NAS 연결") == "맥과 나스 연결"
    assert normalize_tts_text("GPT-6.2") == "지피티 육점이"
    assert normalize_tts_text("GPT 6.2는 Claude 3.5 Sonnet과 비슷해") == (
        "지피티 육점이는 클로드 삼점오 소넷과 비슷해"
    )
    assert normalize_tts_text("DeepSeek R1과 Opus 4와 Cursor와 Docker와 MCP") == (
        "딥시크 알원과 오푸스 포와 커서와 도커와 엠씨피"
    )
    assert normalize_tts_text("Synology NAS와 NVMe와 CUDA와 GGUF") == (
        "시놀로지 나스와 엔브이엠이와 쿠다와 지지유에프"
    )
    assert normalize_tts_text("3D 말을 Three.js로 그리기와 Next.js 테스트") == (
        "쓰리디 말을 쓰리 제이에스로 그리기와 넥스트 제이에스 테스트"
    )
    assert normalize_tts_text("Hydrogen과 Carbon과 Argon과 Opus 4") == (
        "하이드로젠과 카본과 아르곤과 오푸스 포"
    )


def test_celestial_and_sector_alnum_designations_spell_digits_and_letters() -> None:
    # 1) 사용자 보고 사례: 184JF -> 백팔십사줴이제이에프(X) / 일팔사제이에프(O)
    assert (
        normalize_tts_text("우리 탐지기가 방금 184JF 구역에서 이상 현상을 포착했어.")
        == "우리 탐지기가 방금 일팔사제이에프 구역에서 이상 현상을 포착했어."
    )
    assert (
        normalize_tts_text("Sector 184JF와 2024YR4, 184J 구역 좌표를 확인해.")
        == "Sector 일팔사제이에프와 이영이사와이알사, 일팔사제이 구역 좌표를 확인해."
    )
    assert (
        normalize_tts_text("TOI-700d, K2-18b, HD 189733b, NGC 1275 관측")
        == "티오아이 칠영영 디, 케이투 일팔 비, 에이치디 일팔구칠삼삼 비, 엔지씨 일이칠오 관측"
    )

    # 2) 오탐 방지: 물리 단위·해상도·화폐·HD 영상·일반 숫자는 기존 규칙 보존
    assert normalize_tts_text("4K 60fps 100GB 35mm HD 1080p 영상과 12 구역 비교") == (
        "포케이 육십 프레임 백 기가바이트 삼십오 미리 에이치디 천팔십 피 영상과 십이 구역 비교"
    )


# ══════════════════════════════════════════════════════════════════════════════
# [test_vocabulary_and_shadowing.py]
# ══════════════════════════════════════════════════════════════════════════════

from pathlib import Path
import re
from fastapi.testclient import TestClient
import pytest

from core.infra.dictionary.vocabulary_repo import SqliteVocabularyRepository
import server


APP_ROOT = Path(__file__).resolve().parent.parent


def test_vocabulary_repo_crud_dedupe_filter_and_export(tmp_path: Path) -> None:
    repo = SqliteVocabularyRepository(tmp_path / "vocab.db")
    assert repo.count_items() == 0

    with pytest.raises(ValueError):
        repo.save_item(word="   ")

    created = repo.save_item(
        word="約束",
        reading="やくそく",
        meaning_ko="약속",
        part_of_speech="명사",
        source_lang="ja",
        example_source="これは大切な約束だ。",
        example_translated="이것은 소중한 약속이다.",
        media_path="/tmp/ep01.mp4",
        media_title="EP01",
        timestamp_sec=42.5,
        entry_kind="word",
    )
    assert created["id"] > 0
    assert created["word"] == "約束"
    assert created["review_count"] == 0
    assert repo.count_items() == 1

    # 동일 (word, source_lang, entry_kind) 저장 시 중복 행 대신 기존 항목을 보강한다.
    updated_dup = repo.save_item(
        word="約束",
        reading="やくそく",
        meaning_ko="약속, 맹세",
        source_lang="ja",
        note="중요 어휘",
        entry_kind="word",
    )
    assert updated_dup["id"] == created["id"]
    assert updated_dup["meaning_ko"] == "약속, 맹세"
    assert updated_dup["note"] == "중요 어휘"
    assert repo.count_items() == 1

    sentence = repo.save_item(
        word="Hold your horses.",
        meaning_ko="잠깐 진정해.",
        source_lang="en",
        example_source="Hold your horses.",
        example_translated="잠깐 진정해.",
        media_title="Interview",
        timestamp_sec=120.0,
        entry_kind="sentence",
    )
    assert sentence["entry_kind"] == "sentence"
    assert repo.count_items() == 2

    # 검색/필터 검증
    assert len(repo.list_items(source_lang="ja")) == 1
    assert len(repo.list_items(entry_kind="sentence")) == 1
    assert len(repo.list_items(query="진정")) == 1

    # 수정 및 복습 카운트 증가
    edited = repo.update_item(
        created["id"],
        meaning_ko="약속 (수정)",
        note="메모",
        increment_review=True,
    )
    assert edited is not None
    assert edited["meaning_ko"] == "약속 (수정)"
    assert edited["review_count"] == 1

    assert repo.update_item(999999, note="none") is None

    # 내보내기 검증 (Anki / CSV / TSV)
    anki_bytes, anki_name, anki_mime = repo.export_text("anki")
    anki_text = anki_bytes.decode("utf-8")
    assert anki_name.endswith(".txt")
    assert "text/plain" in anki_mime
    assert "#separator:tab" in anki_text
    assert "#html:true" in anki_text
    assert "#tags column:3" in anki_text
    assert "約束" in anki_text

    csv_bytes, csv_name, csv_mime = repo.export_text("csv")
    assert csv_name.endswith(".csv")
    assert "text/csv" in csv_mime
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    assert "Hold your horses." in csv_bytes.decode("utf-8-sig")

    tsv_bytes, tsv_name, tsv_mime = repo.export_text("tsv")
    assert tsv_name.endswith(".tsv")
    assert "tab-separated-values" in tsv_mime
    assert "\t" in tsv_bytes.decode("utf-8-sig")

    _, fallback_name, fallback_mime = repo.export_text("xml")
    assert fallback_name.endswith(".csv")
    assert "text/csv" in fallback_mime

    # 삭제 검증
    assert repo.delete_item(created["id"]) is True
    assert repo.delete_item(created["id"]) is False
    assert repo.count_items() == 1


def test_vocabulary_api_endpoints(tmp_path: Path, monkeypatch) -> None:
    repo = SqliteVocabularyRepository(tmp_path / "api_vocab.db")
    monkeypatch.setattr(server, "vocabulary_repo", repo)

    with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        empty_res = client.get("/api/vocabulary")
        assert empty_res.status_code == 200
        assert empty_res.json()["total"] == 0
        assert empty_res.json()["items"] == []

        bad_res = client.post("/api/vocabulary", json={"word": "   "})
        assert bad_res.status_code == 400

        save_res = client.post(
            "/api/vocabulary",
            json={
                "word": "木漏れ日",
                "reading": "こもれび",
                "meaning_ko": "나뭇잎 사이로 비치는 햇살",
                "source_lang": "ja",
                "example_source": "木漏れ日が心地いい。",
                "example_translated": "나뭇잎 사이 햇살이 기분 좋다.",
                "entry_kind": "word",
            },
        )
        assert save_res.status_code == 200
        saved_item = save_res.json()["item"]
        item_id = saved_item["id"]
        assert save_res.json()["total"] == 1

        patch_res = client.patch(
            f"/api/vocabulary/{item_id}",
            json={"note": "자주 나오는 표현", "increment_review": True},
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["item"]["note"] == "자주 나오는 표현"
        assert patch_res.json()["item"]["review_count"] == 1

        export_res = client.get("/api/vocabulary/export", params={"fmt": "anki"})
        assert export_res.status_code == 200
        assert "attachment" in export_res.headers.get("content-disposition", "")
        assert "木漏れ日" in export_res.text

        del_res = client.delete(f"/api/vocabulary/{item_id}")
        assert del_res.status_code == 200
        assert del_res.json()["total"] == 0

        missing_del = client.delete(f"/api/vocabulary/{item_id}")
        assert missing_del.status_code == 404


def test_fullscreen_shadowing_and_vocab_ui_wiring() -> None:
    html = (APP_ROOT / "ui" / "index.html").read_text(encoding="utf-8")
    css = (APP_ROOT / "ui" / "style.css").read_text(encoding="utf-8")
    js = "\n".join(
        p.read_text(encoding="utf-8")
        for p in [APP_ROOT / "ui" / "app.js", *sorted((APP_ROOT / "ui" / "modules").glob("*.js"))]
    )

    # 전체화면 버그 수정 및 스테이지 인라인 사운드 컨트롤 회귀 방지
    assert 'controlsList="nofullscreen"' not in html
    assert 'id="liveStageMuteBtn"' in html
    assert 'id="liveStageVolume"' in html
    assert "_markFsTransitionGuard" in js
    assert "_restorePlaybackAfterFs" in js
    assert "lastStablePlaying" in js
    assert "__substreamFsGuardUntil" in js
    assert "() => toggleFullscreen()" in js

    # 쉐도잉 컨트롤 UI & JS 바인딩
    for dom_id in (
        "livePrevSegBtn",
        "liveReplaySegBtn",
        "liveNextSegBtn",
        "liveSegRepeatSelect",
        "liveSegAutoPauseChk",
        "liveShadowBadge",
        "vocabModalBtn",
        "vocabularyModal",
        "dictPopSaveVocabBtn",
    ):
        assert f'id="{dom_id}"' in html
        assert dom_id in js

    assert "function tickShadowing(" in js
    assert "function initShadowingControls(" in js

    # CSS 오버레이 합성 부하 제거 및 인앱 미니 다이얼로그 통일 확인
    assert ".vocab-card" in css
    assert ".shadowing-ctrl-group" in css
    assert ".modal-dialog-compact" in css
    assert 'id="appDialogModal"' in html
    assert "function showAppDialog(" in js
    assert "function showAppConfirm(" in js
    assert "function showAppAlert(" in js
    assert re.search(r"\b(?:window\.)?(?:confirm|alert|prompt)\s*\(", js) is None

    # 좌상단 브랜드 초기화 및 2단 슬림 통합 데크(시크/버퍼 레일 + 1행 컨트롤 + 2행 메타·AI 챕터·쉐도잉·단일 사이드 토글 슬롯) 구조 검증
    assert 'id="brandResetBtn"' in html
    assert "async function resetWorkspaceToInitial()" in js
    assert "preview-row-single" in html
    assert html.index("liveStageViewport") < html.index("liveHudCaptionPopover") < html.index("liveHudTtsPopover") < html.index("livePlayerHud")
    assert html.index("livePlayerHud") < html.index("liveHudSeekBar") < html.index("bufferTimeline") < html.index("liveStageActions")
    assert html.index("liveStageActions") < html.index("liveWorkProgressWrap") < html.index("liveStatusMessage") < html.index("liveBgmStatusChip")
    assert html.index("liveBgmStatusChip") < html.index("playerBottomToolbar") < html.index("preview-row-view-start") < html.index("liveMediaMetaBar")
    assert html.index("liveMediaMetaBar") < html.index("preview-row-chapter") < html.index("liveChapterWrap") < html.index("preview-row-view-end") < html.index("study-ctrl-bar")
    assert html.index("study-ctrl-bar") < html.index("shadowing-ctrl-group") < html.index("ab-loop-group") < html.index("cp-deck-panel-slot")
    assert "margin-left: auto;\n  justify-content: flex-end;" in css
    assert ".preview-toolbar-live.cp-deck-subrow" in css
    chapter_css_block = css.split(".preview-row-chapter #liveChapterLabel {", 1)[1].split("}", 1)[0]
    assert "white-space: nowrap;" in chapter_css_block
    hud_css_block = css.split(".cp-hud {", 1)[1].split("}", 1)[0]
    assert "width: 100%;" in hud_css_block

    # AI 더빙 서브컨트롤 비활성화(dim) 유지 계약: 언체크 시 숨김이 아닌 is-disabled 스타일 적용
    assert 'id="liveTtsSubControls"' in html
    assert "tts-sub-controls is-disabled" in html
    assert "function syncLiveTtsControlsEnabled(" in js
    assert ".tts-sub-controls.is-disabled" in css
