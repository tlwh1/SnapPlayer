"""실시간 AI 더빙(TTS) 어댑터·서비스·API 및 Supertonic-3 E2E 테스트."""

from __future__ import annotations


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




