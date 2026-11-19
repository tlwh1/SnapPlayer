"""Edge-TTS (클라우드 신경망 · 로컬 부하 0) 다국어 비교 벤치마크 스크립트."""

from __future__ import annotations

import asyncio
import io
import json
import time
from pathlib import Path

import av
import edge_tts
import numpy as np
import soundfile as sf

REPORT_DIR = Path(__file__).resolve().parent
AUDIO_DIR = REPORT_DIR / "audio"
CASES_DATA = json.loads((REPORT_DIR / "cases.json").read_text(encoding="utf-8"))

VOICE_MAP = {
    "ko": "ko-KR-SunHiNeural",
    "en": "en-US-AvaMultilingualNeural",
    "ja": "ja-JP-NanamiNeural",
    "zh": "zh-CN-XiaoxiaoNeural",
}


def decode_mp3_to_pcm16_wav(mp3_bytes: bytes, out_path: Path, target_sr: int = 24000) -> float:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    resampler = av.AudioResampler(format="flt", layout="mono", rate=target_sr)
    chunks: list[np.ndarray] = []
    with av.open(io.BytesIO(mp3_bytes), format="mp3") as container:
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                arr = resampled.to_ndarray()
                chunks.append(np.asarray(arr, dtype=np.float32).reshape(-1))
        for resampled in resampler.resample(None):
            arr = resampled.to_ndarray()
            chunks.append(np.asarray(arr, dtype=np.float32).reshape(-1))

    pcm = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
    peak = float(np.max(np.abs(pcm))) if pcm.size else 0.0
    if peak > 0.98:
        pcm = pcm * (0.98 / peak)
    sf.write(str(out_path), pcm, target_sr, format="WAV", subtype="PCM_16")
    return round(float(pcm.size) / max(1, target_sr), 3)


async def synth_one(text: str, voice: str) -> tuple[bytes, float, float]:
    t0 = time.perf_counter()
    first_chunk_ms: float | None = None
    buf = bytearray()
    comm = edge_tts.Communicate(text=text, voice=voice)
    async for msg in comm.stream():
        if msg.get("type") == "audio":
            if first_chunk_ms is None:
                first_chunk_ms = (time.perf_counter() - t0) * 1000.0
            buf.extend(msg["data"])
    total_sec = time.perf_counter() - t0
    if first_chunk_ms is None:
        first_chunk_ms = total_sec * 1000.0
    return bytes(buf), round(first_chunk_ms, 1), total_sec


async def run_benchmark() -> dict:
    t_warm = time.perf_counter()
    await synth_one("안녕하세요.", VOICE_MAP["ko"])
    warmup_sec = round(time.perf_counter() - t_warm, 3)

    results = []
    for case in CASES_DATA["cases"]:
        voice = VOICE_MAP.get(case["lang"], VOICE_MAP["ko"])
        t_s = time.perf_counter()
        mp3_bytes, first_chunk_ms, _net_sec = await synth_one(case["text"], voice)
        fname = f"edge_tts_{case['id']}.wav"
        audio_sec = decode_mp3_to_pcm16_wav(mp3_bytes, AUDIO_DIR / fname)
        wall_sec = round(time.perf_counter() - t_s, 3)
        rtf = round(wall_sec / max(0.01, audio_sec), 3)
        results.append(
            {
                "case_id": case["id"],
                "lang": case["lang"],
                "voice": voice,
                "wall_sec": wall_sec,
                "first_chunk_ms": first_chunk_ms,
                "audio_sec": audio_sec,
                "rtf": rtf,
                "wav": f"audio/{fname}",
                "note": f"음성: {voice}",
            }
        )
        print(
            f"[edge_tts] {case['id']} ({voice}): first={first_chunk_ms:.1f}ms wall={wall_sec:.3f}s audio={audio_sec:.3f}s rtf={rtf:.3f}",
            flush=True,
        )

    return {
        "edge_tts": {
            "engine": "edge_tts",
            "label": "Edge-TTS (클라우드 신경망 · SunHi)",
            "device": "Cloud WebSocket (VRAM 0 / CPU ~0%)",
            "load_sec": 0.0,
            "warmup_sec": warmup_sec,
            "peak_vram_mb": 0.0,
            "cases": results,
        }
    }


def main() -> None:
    payload = asyncio.run(run_benchmark())
    out_json = REPORT_DIR / "results_edge_tts.json"
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] Saved Edge-TTS benchmark results -> {out_json}", flush=True)


if __name__ == "__main__":
    main()
