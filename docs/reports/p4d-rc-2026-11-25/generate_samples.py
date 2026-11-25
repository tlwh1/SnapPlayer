"""V1 동일 구간 Before/After 한국어 더빙(Supertonic-3) WAV 비교 샘플 생성 및 객관 지표 계측."""

from __future__ import annotations

import io
import json
import math
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from config import AppSettings  # noqa: E402
from core.infra.tts.registry import TtsEngineRegistry  # noqa: E402
from core.service.tts_dubbing_service import TtsDubbingService  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent
SAMPLES_DIR = OUT_DIR / "samples"


def inspect_wav(wav_bytes: bytes) -> dict[str, Any]:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        nframes = wf.getnframes()
        raw = np.frombuffer(wf.readframes(nframes), dtype=np.int16).astype(np.float32) / 32768.0
    if raw.size == 0:
        return {"durationSec": 0.0, "sampleRate": sr, "rmsDbfs": -99.0, "peakDbfs": -99.0, "clippedSamples": 0}
    rms = float(np.sqrt(np.mean(raw ** 2)))
    peak = float(np.max(np.abs(raw)))
    clipped = int(np.sum(np.abs(raw) >= 0.999))
    rms_db = round(20.0 * math.log10(max(1e-7, rms)), 2)
    peak_db = round(20.0 * math.log10(max(1e-7, peak)), 2)
    # 말미 100ms 에너지 비율 (종결어미 급격 절단 여부 객관 보조지표)
    tail_n = min(len(raw), int(0.1 * sr))
    tail_rms = float(np.sqrt(np.mean(raw[-tail_n:] ** 2))) if tail_n > 0 else 0.0
    return {
        "durationSec": round(nframes / float(sr), 3),
        "sampleRate": sr,
        "channels": nch,
        "rmsDbfs": rms_db,
        "peakDbfs": peak_db,
        "clippedSamples": clipped,
        "tail100msRmsDbfs": round(20.0 * math.log10(max(1e-7, tail_rms)), 2),
    }


def main() -> None:
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    reg = TtsEngineRegistry(AppSettings())
    svc = TtsDubbingService(reg)
    svc.warmup("supertonic")

    pairs = [
        {
            "id": "xe_116s_wsola_cap_cross",
            "note": "XeSu9fBJ2sI 116.68s: 1.42x WSOLA 상한 초과(5.40s/3.52s) -> 폐루프 축약 후 슬롯 내 정렬",
            "slotSec": 3.52,
            "beforeText": "잠자는 미녀가 동전이 앞면이 나올 확률이 절반이라고 말해야 하는 간단한 이유는,",
            "afterText": "잠자는 미녀가 동전 앞면 확률이 절반이라고 말해야 하는 간단한 이유는,",
        },
        {
            "id": "xe_109s_target_cross",
            "note": "XeSu9fBJ2sI 109.09s: 1.35x 목표 상한 초과(3.57s/2.575s) -> 간결화 후 자연 배속 구간 진입",
            "slotSec": 2.575,
            "beforeText": "그녀의 입장에서 보면 답은 3분의 1이라고 할 수 있겠네요.",
            "afterText": "그녀의 입장에서 보면 답은 3분의 1이에요.",
        },
        {
            "id": "xe_95s_specific_preserved",
            "note": "XeSu9fBJ2sI 95.91s: 'specific question' 의미 보존('정확히 뭘') 대조",
            "slotSec": 3.0,
            "beforeText": "제 생각에 이건 그녀에게 어떤 구체적인 질문을 하느냐에 따라 크게 달라지는 것 같아요.",
            "afterText": "그녀에게 정확히 뭘 묻느냐에 따라 달라지는 것 같아요.",
        },
        {
            "id": "ja_3q_65s_natural_ko",
            "note": "3qJXDMMXUpI 65.18s P4-B/D 경계 통합 후 한국어 더빙 자연성 샘플",
            "slotSec": 5.2,
            "beforeText": "훈련 전까지는 모든 소개 같은 거 전부 혼자서 다 준비했거든.",
            "afterText": "훈련 전엔 소개를 혼자서 전부 준비했어요.",
        },
    ]

    report_rows: list[dict[str, Any]] = []
    for item in pairs:
        sid = item["id"]
        slot = float(item["slotSec"])
        row: dict[str, Any] = {"id": sid, "note": item["note"], "slotSec": slot, "variants": {}}
        for label, txt in (("before_no_iso", item["beforeText"]), ("after_no_iso", item["afterText"])):
            c = svc.synthesize_clip(
                text=txt,
                engine_id="supertonic",
                voice_id="M1",
                lang="ko",
                speed=1.08,
                max_duration_sec=slot,
                target_duration_sec=None,
                isochronous_mode=False,
            )
            assert c is not None
            fname = f"{sid}_{label}.wav"
            (SAMPLES_DIR / fname).write_bytes(c.wav_bytes)
            row["variants"][label] = {
                "file": fname,
                "text": txt,
                "rawDurationSec": c.raw_duration_sec,
                "outputDurationSec": c.duration_sec,
                "appliedSpeed": c.applied_speed,
                "isochronous": c.isochronous_applied,
                "effectiveSpeedCap": c.effective_speed_cap,
                "acoustic": inspect_wav(c.wav_bytes),
            }
        for label, txt in (("before_wsola", item["beforeText"]), ("after_wsola", item["afterText"])):
            c = svc.synthesize_clip(
                text=txt,
                engine_id="supertonic",
                voice_id="M1",
                lang="ko",
                speed=1.08,
                max_duration_sec=slot,
                target_duration_sec=slot,
                isochronous_mode=True,
            )
            assert c is not None
            fname = f"{sid}_{label}.wav"
            (SAMPLES_DIR / fname).write_bytes(c.wav_bytes)
            row["variants"][label] = {
                "file": fname,
                "text": txt,
                "rawDurationSec": c.raw_duration_sec,
                "outputDurationSec": c.duration_sec,
                "appliedSpeed": c.applied_speed,
                "isochronous": c.isochronous_applied,
                "effectiveSpeedCap": c.effective_speed_cap,
                "acoustic": inspect_wav(c.wav_bytes),
            }
        report_rows.append(row)

    out_json = OUT_DIR / "samples_metadata.json"
    out_json.write_text(json.dumps({"rows": report_rows, "note": "AI 에이전트는 물리 청취 불가; WAV 파일 생성 및 객관 음향 지표(길이/RMS/Peak/Clipping)만 실측"}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Generated {len(report_rows) * 4} WAV samples -> {SAMPLES_DIR}")


if __name__ == "__main__":
    main()
