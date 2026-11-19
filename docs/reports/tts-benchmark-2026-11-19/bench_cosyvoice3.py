"""Fun-CosyVoice3-0.5B (GPU fp16 · 비스트리밍 & 스트리밍) 벤치마크 실행 스크립트."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import torch

REPORT_DIR = Path(__file__).resolve().parent
REPO_ROOT = REPORT_DIR.parents[2]
COSY_REPO = REPO_ROOT / "data" / "runtime" / "cosyvoice_repo"
sys.path.insert(0, str(COSY_REPO))
sys.path.insert(0, str(COSY_REPO / "third_party" / "Matcha-TTS"))

from cosyvoice.cli.cosyvoice import AutoModel  # noqa: E402
from pykakasi import kakasi  # noqa: E402

AUDIO_DIR = REPORT_DIR / "audio"
CASES_DATA = json.loads((REPORT_DIR / "cases.json").read_text(encoding="utf-8"))
MODEL_DIR = REPO_ROOT / "data" / "models" / "Fun-CosyVoice3-0.5B"


def to_katakana(text: str) -> str:
    kks = kakasi()
    parts = [item.get("kana") or item.get("orig") or "" for item in kks.convert(text)]
    return "".join(parts).strip() or text


def save_wav(out_path: Path, chunks: list[np.ndarray], sr: int) -> float:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    arr = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
    arr = arr.astype(np.float32).reshape(-1)
    peak = float(np.max(np.abs(arr))) if arr.size else 0.0
    if peak > 0.98:
        arr = arr * (0.98 / peak)
    sf.write(str(out_path), arr, int(sr), format="WAV", subtype="PCM_16")
    return round(float(arr.size) / max(1, int(sr)), 3)


def main() -> None:
    os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)

    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()

    t0 = time.perf_counter()
    cosyvoice = AutoModel(model_dir=str(MODEL_DIR), fp16=True)
    load_sec = round(time.perf_counter() - t0, 3)

    ref_wav = str(REPO_ROOT / CASES_DATA["ref_audio"])
    prompt_text = f"You are a helpful assistant.<|endofprompt|>{CASES_DATA['ref_text']}"
    spk_id = "bench_ref_spk"
    cosyvoice.add_zero_shot_spk(prompt_text, ref_wav, spk_id)

    # 웜업
    t_warm = time.perf_counter()
    for _ in cosyvoice.inference_zero_shot(
        "안녕하세요.",
        prompt_text,
        ref_wav,
        zero_shot_spk_id=spk_id,
        stream=False,
        text_frontend=False,
    ):
        pass
    warmup_sec = round(time.perf_counter() - t_warm, 3)

    def _run_suite(stream_mode: bool) -> list[dict]:
        rows = []
        tag = "stream" if stream_mode else "full"
        for case in CASES_DATA["cases"]:
            txt = case["text"]
            use_text_frontend = True
            if case["lang"] == "ja":
                txt = to_katakana(txt)
                use_text_frontend = False
            elif case["lang"] == "ko":
                use_text_frontend = False

            t_s = time.perf_counter()
            first_chunk_ms = None
            chunks: list[np.ndarray] = []
            # zero_shot_spk_id 캐시 사용 (CosyVoice3 cross_lingual은 prompt_text 없이도 동작)
            gen = cosyvoice.inference_zero_shot(
                txt,
                prompt_text,
                ref_wav,
                zero_shot_spk_id=spk_id,
                stream=stream_mode,
                text_frontend=use_text_frontend,
            )
            for out in gen:
                if first_chunk_ms is None:
                    first_chunk_ms = round((time.perf_counter() - t_s) * 1000.0, 1)
                chunks.append(out["tts_speech"].detach().cpu().numpy().reshape(-1))
            wall_sec = round(time.perf_counter() - t_s, 3)
            if first_chunk_ms is None:
                first_chunk_ms = round(wall_sec * 1000.0, 1)

            fname = f"cosyvoice3_{tag}_{case['id']}.wav"
            audio_sec = save_wav(AUDIO_DIR / fname, chunks, cosyvoice.sample_rate)
            rtf = round(wall_sec / max(0.01, audio_sec), 3)
            rows.append(
                {
                    "case_id": case["id"],
                    "lang": case["lang"],
                    "input_text_used": txt,
                    "wall_sec": wall_sec,
                    "first_chunk_ms": first_chunk_ms,
                    "audio_sec": audio_sec,
                    "rtf": rtf,
                    "wav": f"audio/{fname}",
                }
            )
            print(
                f"[cosyvoice3_{tag}] {case['id']}: first={first_chunk_ms:.1f}ms wall={wall_sec:.3f}s audio={audio_sec:.3f}s rtf={rtf:.3f}",
                flush=True,
            )
        return rows

    full_rows = _run_suite(stream_mode=False)
    stream_rows = _run_suite(stream_mode=True)
    peak_vram_mb = (
        round(torch.cuda.max_memory_allocated() / (1024 * 1024), 1)
        if torch.cuda.is_available()
        else 0.0
    )

    out = {
        "cosyvoice3_full": {
            "engine": "cosyvoice3_full",
            "label": "Fun-CosyVoice3-0.5B (GPU fp16 · 일반)",
            "device": "CUDA (fp16)",
            "load_sec": load_sec,
            "warmup_sec": warmup_sec,
            "peak_vram_mb": peak_vram_mb,
            "cases": full_rows,
        },
        "cosyvoice3_stream": {
            "engine": "cosyvoice3_stream",
            "label": "Fun-CosyVoice3-0.5B (GPU fp16 · 스트리밍)",
            "device": "CUDA (fp16 · stream=True)",
            "load_sec": load_sec,
            "warmup_sec": warmup_sec,
            "peak_vram_mb": peak_vram_mb,
            "cases": stream_rows,
        },
    }
    out_path = REPORT_DIR / "results_cosyvoice3.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] cosyvoice3 results saved -> {out_path} (peak_vram={peak_vram_mb} MB)", flush=True)


if __name__ == "__main__":
    main()
