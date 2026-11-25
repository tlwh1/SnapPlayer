"""P4-B 실음성 경계 전·후 비교 및 P4-C 일본어 선택적 음향 재인식 오프라인 실험 스크립트."""

from __future__ import annotations

import json
import os
import re
import statistics
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import psutil
import torch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

OUT_DIR = Path(__file__).resolve().parent
TMP_DIR = ROOT / "output" / "p4c_eval_tmp"
P4A_DIAG_DIR = ROOT / "output" / "v0-p4a-e2e-20261125" / "p4a_diag"
P4A_JSON = ROOT / "docs" / "reports" / "v0-p4a-2026-11-25" / "p4a_diagnosis.json"

KATAKANA_RUN_RE = re.compile(r"[ァ-ヶー]{3,}")
SMALL_KANA_START_RE = re.compile(r"^[ぁぃぅぇぉゃゅょっァィゥェォャュョッー]")
KANJI_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
ALNUM_RUN_RE = re.compile(r"[A-Za-z0-9]+$")


def measure_resources() -> dict[str, Any]:
    proc = psutil.Process(os.getpid())
    mem = proc.memory_info()
    res: dict[str, Any] = {
        "rssMb": round(mem.rss / (1024 * 1024), 1),
        "cpuPercent": psutil.cpu_percent(interval=None),
        "ramUsedPct": psutil.virtual_memory().percent,
    }
    if torch.cuda.is_available():
        res["cudaAllocatedMb"] = round(torch.cuda.memory_allocated() / (1024 * 1024), 1)
        res["cudaReservedMb"] = round(torch.cuda.memory_reserved() / (1024 * 1024), 1)
        res["cudaMaxAllocatedMb"] = round(torch.cuda.max_memory_allocated() / (1024 * 1024), 1)
    return res


def load_ja_json3(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    events = []
    for ev in raw.get("events", []):
        segs = ev.get("segs") or []
        txt = "".join(s.get("utf8", "") for s in segs).replace("\n", " ").strip()
        if txt:
            st = float(ev.get("tStartMs", 0)) / 1000.0
            dur = float(ev.get("dDurationMs", 0)) / 1000.0
            events.append({"start_sec": round(st, 2), "end_sec": round(st + dur, 2), "text": txt})
    return events


def check_boundary_issues(segments: list[dict[str, Any]]) -> dict[str, Any]:
    """인접 일본어 세그먼트 경계의 단어 내부 분절 후보(한자-한자, 가타카나-가타카나, 작은가나 등)를 집계합니다."""
    katakana_splits = []
    kanji_splits = []
    small_kana_splits = []
    mixed_splits = []
    for i in range(1, len(segments)):
        prev_txt = str(segments[i - 1]["text"] or "").strip()
        cur_txt = str(segments[i]["text"] or "").strip()
        if not prev_txt or not cur_txt:
            continue
        p_last = prev_txt[-1]
        c_first = cur_txt[0]
        gap = round(float(segments[i]["start"]) - float(segments[i - 1]["end"]), 3)
        item = {
            "atSec": round(float(segments[i]["start"]), 3),
            "gapSec": gap,
            "prev": prev_txt[-20:],
            "cur": cur_txt[:20],
        }
        if re.match(r"[ァ-ヶー]", p_last) and re.match(r"[ァ-ヶー]", c_first):
            katakana_splits.append(item)
        if KANJI_CHAR_RE.match(p_last) and KANJI_CHAR_RE.match(c_first) and gap < 0.25:
            kanji_splits.append(item)
        if SMALL_KANA_START_RE.match(c_first):
            small_kana_splits.append(item)
        if prev_txt.endswith(("一", "意味か", "データベ")) and not prev_txt.endswith(("です", "ます", "た", "。")) and gap < 0.25:
            mixed_splits.append(item)
    return {
        "segmentCount": len(segments),
        "katakanaInternalSplits": katakana_splits,
        "kanjiAdjacentLowGapSplits": kanji_splits,
        "smallKanaLeadingSplits": small_kana_splits,
        "targetedPatternSplits": mixed_splits,
        "totalBoundaryAnomalies": len(katakana_splits) + len(kanji_splits) + len(small_kana_splits),
    }


def extract_subwindow_wav(src_wav: Path, dst_wav: Path, start_sec: float, duration_sec: float) -> None:
    import wave
    import numpy as np

    with wave.open(str(src_wav), "rb") as wf:
        sr = wf.getframerate()
        nframes = wf.getnframes()
        raw = np.frombuffer(wf.readframes(nframes), dtype=np.int16)
    s0 = max(0, int(start_sec * sr))
    s1 = min(len(raw), int((start_sec + duration_sec) * sr))
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(dst_wav), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(sr)
        out.writeframes(raw[s0:s1].tobytes())


def run_live_chunked_trace_with_probs(wav_path: Path, video_id: str, max_end_sec: float = 180.0) -> dict[str, Any]:
    """실제 라이브 청크 파이프라인(18s 첫 청크 + 30s 후속, overlap 2.5s)과 P4-B split 후 최종 세그먼트·단어 확률을 추출합니다."""
    import wave
    import server as srv
    from core.domain.models import PipelineOptions
    from core.service.live.chunk_word_boundary import ChunkWordBoundaryCoordinator

    with wave.open(str(wav_path), "rb") as wf:
        total_dur = wf.getnframes() / float(wf.getframerate())
    limit_sec = min(total_dur, max_end_sec)

    adapter = srv.shared_asr_registry.get_engine("faster_whisper")
    p_opts = PipelineOptions(
        video_path=wav_path,
        asr_backend="faster_whisper",
        asr_preset="accurate_v3",
        source_lang="ja",
        target_lang="ko",
        translator_backend="llm_local",
        translator_model="IndexTeam/Index-Translate-9B-GGUF",
        enable_hallucination_filter=True,
    )

    chunks: list[tuple[float, float]] = [(0.0, min(limit_sec, 18.0))]
    cur = 15.5
    while cur < limit_sec - 1.0:
        end_t = min(limit_sec, cur + 32.5)
        chunks.append((cur, end_t))
        if end_t >= limit_sec:
            break
        cur = end_t - 2.5

    coord = ChunkWordBoundaryCoordinator()
    all_committed: list[Any] = []
    chunk_dir = TMP_DIR / "_tmp_chunks" / video_id

    for c_idx, (c_start, c_end) in enumerate(chunks):
        c_wav = chunk_dir / f"chunk_{int(c_start)}_{int(c_end)}.wav"
        extract_subwindow_wav(wav_path, c_wav, c_start, c_end - c_start)
        stream_segs = list(adapter.transcribe_stream(c_wav, p_opts))
        shifted_segs = []
        for s in stream_segs:
            shifted_words = [
                replace(w, start_sec=round(w.start_sec + c_start, 3), end_sec=round(w.end_sec + c_start, 3))
                for w in s.words
            ]
            shifted_segs.append(
                replace(
                    s,
                    start_sec=round(s.start_sec + c_start, 3),
                    end_sec=round(s.end_sec + c_start, 3),
                    speech_onset_sec=round((s.speech_onset_sec or s.start_sec) + c_start, 3),
                    words=shifted_words,
                )
            )
        reconciled = coord.reconcile_leading_segments(shifted_segs, chunk_start=c_start, language="ja")
        committed = coord.apply_trailing_holdback(
            reconciled,
            chunk_end=c_end,
            is_final_chunk=(c_idx == len(chunks) - 1),
            language="ja",
        )
        all_committed.extend(committed)
    all_committed.extend(coord.drain_holdback_as_segments(language="ja"))

    final_segs = []
    for s in all_committed:
        words_meta = [
            {
                "word": w.text,
                "start": round(float(w.start_sec), 3),
                "end": round(float(w.end_sec), 3),
                "prob": round(float(getattr(w, "probability", 0.0) or 0.0), 4),
            }
            for w in (s.words or [])
        ]
        probs = [w["prob"] for w in words_meta if w["prob"] > 0]
        final_segs.append(
            {
                "start": round(float(s.start_sec), 3),
                "end": round(float(s.end_sec), 3),
                "text": (s.text or "").strip(),
                "avg_logprob": round(float(getattr(s, "avg_logprob", 0.0) or 0.0), 4),
                "no_speech_prob": round(float(getattr(s, "no_speech_prob", 0.0) or 0.0), 4),
                "min_word_prob": round(min(probs), 4) if probs else None,
                "words": words_meta,
            }
        )
    return {"videoId": video_id, "durationAnalyzedSec": round(limit_sec, 2), "segments": final_segs}


def rerank_crop_single_shot(
    adapter: Any,
    full_wav: Path,
    total_dur: float,
    seg_start: float,
    seg_end: float,
    tag: str,
) -> dict[str, Any]:
    """상주 Faster-Whisper Large-v3로 대상 구간 전후 ~10초 크롭 1회 재인식."""
    from config import ASR_PRESETS

    preset = ASR_PRESETS["accurate_v3"]
    model = adapter._get_or_load_model(preset["model"], "cuda", "float16")
    pad = max(3.5, (10.0 - max(0.5, seg_end - seg_start)) / 2.0)
    win_start = max(0.0, seg_start - pad)
    win_end = min(total_dur, seg_end + pad)
    if win_end - win_start > 12.0:
        center = (seg_start + seg_end) / 2.0
        win_start = max(0.0, center - 6.0)
        win_end = min(total_dur, win_start + 12.0)

    crop_wav = TMP_DIR / "_tmp_crops" / f"{tag}.wav"
    extract_subwindow_wav(full_wav, crop_wav, win_start, win_end - win_start)

    kwargs = {
        "language": "ja",
        "task": "transcribe",
        "beam_size": int(preset.get("beam_size", 5)),
        "vad_filter": bool(preset.get("vad_filter", True)),
        "vad_parameters": dict(preset.get("vad_parameters", {})) or None,
        "condition_on_previous_text": False,
        "repetition_penalty": float(preset.get("repetition_penalty", 1.15)),
        "no_repeat_ngram_size": int(preset.get("no_repeat_ngram_size", 3)),
        "no_speech_threshold": float(preset.get("no_speech_threshold", 0.65)),
        "compression_ratio_threshold": float(preset.get("compression_ratio_threshold", 2.1)),
        "log_prob_threshold": float(preset.get("log_prob_threshold", -1.0)),
        "word_timestamps": True,
        "without_timestamps": False,
    }
    t0 = time.perf_counter()
    audio_input = adapter._load_audio_input(crop_wav)
    segs_iter, _ = model.transcribe(audio_input, **kwargs)
    matched_words = []
    raw_texts = []
    for rs in segs_iter:
        raw_texts.append((rs.text or "").strip())
        for w in (rs.words or []):
            w_abs_s = float(w.start) + win_start
            w_abs_e = float(w.end) + win_start
            mid = (w_abs_s + w_abs_e) / 2.0
            if (seg_start - 0.18) <= mid <= (seg_end + 0.18):
                matched_words.append(
                    {
                        "word": w.word,
                        "start": round(w_abs_s, 3),
                        "end": round(w_abs_e, 3),
                        "prob": round(float(getattr(w, "probability", 0.0) or 0.0), 4),
                    }
                )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    re_text = "".join(w["word"] for w in matched_words).strip()
    return {
        "cropWindow": [round(win_start, 2), round(win_end, 2)],
        "elapsedMs": elapsed_ms,
        "reText": re_text,
        "fullCropText": " ".join(raw_texts),
        "words": matched_words,
    }


def evaluate_ref_overlap(text: str, ref_events: list[dict[str, Any]], st: float, ed: float) -> str:
    hits = [
        ev["text"]
        for ev in ref_events
        if min(float(ev["end_sec"]), ed + 1.5) > max(float(ev["start_sec"]), st - 1.5)
    ]
    return " / ".join(hits)


def main() -> None:
    import wave
    import server as srv

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    p4a_prev = json.loads(P4A_JSON.read_text(encoding="utf-8")) if P4A_JSON.exists() else {}

    datasets = [
        {
            "videoId": "3qJXDMMXUpI",
            "wav": P4A_DIAG_DIR / "3qJXDMMXUpI_full16k.wav",
            "refJson3": P4A_DIAG_DIR / "3qJXDMMXUpI.ja.json3",
            "maxEndSec": 108.0,
        },
        {
            "videoId": "GZRCpEGmhS0",
            "wav": P4A_DIAG_DIR / "GZRCpEGmhS0_180s_16k.wav",
            "refJson3": ROOT / "output" / "youtube-register-benchmark-20261125" / "GZRCpEGmhS0.ja.json3",
            "maxEndSec": 180.0,
        },
        {
            "videoId": "YNEe6ld_vnk",
            "wav": P4A_DIAG_DIR / "YNEe6ld_vnk_180s_16k.wav",
            "refJson3": ROOT / "output" / "youtube-register-benchmark-20261125" / "YNEe6ld_vnk.ja.json3",
            "maxEndSec": 180.0,
        },
    ]

    # 사전에 확인된 실제 오인식 사례(사람/진단 검증) 목록
    verified_errors = [
        {"videoId": "3qJXDMMXUpI", "start": 37.3, "end": 41.2, "wrongSub": "オープン", "truthSub": "応募", "note": "인간 확인 P4-A 핵심 사례(37.50-41.02s)"},
        {"videoId": "3qJXDMMXUpI", "start": 88.0, "end": 92.0, "wrongSub": "アイティア", "truthSub": "アイデア", "note": "가타카나 외래어 철자 왜곡"},
        {"videoId": "GZRCpEGmhS0", "start": 102.0, "end": 108.0, "wrongSub": "断りに", "truthSub": "理に", "note": "동음이의어 오인식"},
        {"videoId": "GZRCpEGmhS0", "start": 46.0, "end": 53.0, "wrongSub": "費用", "truthSub": "火を", "note": "동음이의어 오인식"},
    ]

    psutil.cpu_percent(interval=None)
    res_before_load = measure_resources()
    adapter = srv.shared_asr_registry.get_engine("faster_whisper")

    p4b_comparison: list[dict[str, Any]] = []
    p4c_videos: list[dict[str, Any]] = []
    primary_latencies: list[float] = []
    ablation_latencies: list[float] = []

    for ds in datasets:
        vid = ds["videoId"]
        wav = ds["wav"]
        if not wav.exists():
            print(f"[SKIP] missing wav: {wav}")
            continue
        with wave.open(str(wav), "rb") as wf:
            total_dur = wf.getnframes() / float(wf.getframerate())

        refs = load_ja_json3(ds["refJson3"])
        live_res = run_live_chunked_trace_with_probs(wav, vid, max_end_sec=ds["maxEndSec"])
        segs = live_res["segments"]
        res_after_pass1 = measure_resources()

        # P4-B 전/후 경계 비교
        post_boundary = check_boundary_issues(segs)
        prev_entry = next((e for e in p4a_prev.get("multiVideoErrorFrequency", []) if e.get("videoId") == vid), None)
        p4b_comparison.append(
            {
                "videoId": vid,
                "preP4BCounts": prev_entry.get("counts") if prev_entry else None,
                "preP4BExamples": (prev_entry.get("examples") or {}).get("word_internal_split") if prev_entry else None,
                "postP4BBoundary": post_boundary,
                "spotChecks": [
                    {"start": s["start"], "end": s["end"], "text": s["text"]}
                    for s in segs
                    if any(k in s["text"] for k in ("一人", "データベ", "データベース", "血液", "意味か", "ことなん"))
                ],
            }
        )

        # P4-C 후보 판별 & 1회 크롭 재인식 (no_speech_prob 미사용!)
        video_cases = []
        ablation_cases = []
        katakana_segments = 0
        for s_idx, seg in enumerate(segs):
            txt = seg["text"]
            has_katakana_3 = bool(KATAKANA_RUN_RE.search(txt))
            if has_katakana_3:
                katakana_segments += 1
            min_p = seg["min_word_prob"]
            avg_lp = seg["avg_logprob"]
            trig_katakana = has_katakana_3 and (min_p is not None and min_p < 0.72)
            trig_low_lp = (avg_lp < -0.45) and len(txt) >= 4
            primary_triggered = trig_katakana or trig_low_lp
            ablation_katakana_092 = (not primary_triggered) and has_katakana_3 and (min_p is not None and min_p < 0.92)

            ref_near = evaluate_ref_overlap(txt, refs, seg["start"], seg["end"])
            if primary_triggered:
                rr = rerank_crop_single_shot(
                    adapter,
                    wav,
                    total_dur,
                    seg["start"],
                    seg["end"],
                    f"{vid}_pri_{s_idx}",
                )
                primary_latencies.append(rr["elapsedMs"])
                video_cases.append(
                    {
                        "segIdx": s_idx,
                        "start": seg["start"],
                        "end": seg["end"],
                        "origText": txt,
                        "reText": rr["reText"],
                        "changed": rr["reText"] != txt and bool(rr["reText"]),
                        "avgLogprob": avg_lp,
                        "minWordProb": min_p,
                        "observedNoSpeechProbUnused": seg["no_speech_prob"],
                        "triggerReasons": [
                            r
                            for r, ok in (("katakana>=3_&_prob<0.72", trig_katakana), ("avg_logprob<-0.45", trig_low_lp))
                            if ok
                        ],
                        "elapsedMs": rr["elapsedMs"],
                        "cropWindow": rr["cropWindow"],
                        "youtubeAutoSubNear": ref_near,
                    }
                )
            elif ablation_katakana_092:
                rr = rerank_crop_single_shot(
                    adapter,
                    wav,
                    total_dur,
                    seg["start"],
                    seg["end"],
                    f"{vid}_abl_{s_idx}",
                )
                ablation_latencies.append(rr["elapsedMs"])
                ablation_cases.append(
                    {
                        "segIdx": s_idx,
                        "start": seg["start"],
                        "end": seg["end"],
                        "origText": txt,
                        "reText": rr["reText"],
                        "changed": rr["reText"] != txt and bool(rr["reText"]),
                        "avgLogprob": avg_lp,
                        "minWordProb": min_p,
                        "elapsedMs": rr["elapsedMs"],
                        "youtubeAutoSubNear": ref_near,
                    }
                )

        # 핵심 검증 오류 구간이 주 규칙/보조 규칙에 포착되었는지 확인
        verified_eval = []
        for ve in [v for v in verified_errors if v["videoId"] == vid]:
            matched_seg = next(
                (s for s in segs if min(s["end"], ve["end"]) > max(s["start"], ve["start"]) and ve["wrongSub"] in s["text"]),
                None,
            )
            matched_pri = next(
                (c for c in video_cases if min(c["end"], ve["end"]) > max(c["start"], ve["start"])),
                None,
            )
            matched_abl = next(
                (c for c in ablation_cases if min(c["end"], ve["end"]) > max(c["start"], ve["start"])),
                None,
            )
            verified_eval.append(
                {
                    **ve,
                    "presentInPass1": matched_seg is not None,
                    "pass1Text": matched_seg["text"] if matched_seg else None,
                    "pass1MinWordProb": matched_seg["min_word_prob"] if matched_seg else None,
                    "pass1AvgLogprob": matched_seg["avg_logprob"] if matched_seg else None,
                    "detectedByPrimaryRule": matched_pri is not None,
                    "fixedByPrimaryRule": bool(matched_pri and ve["truthSub"] in matched_pri["reText"]),
                    "detectedByAblation092": matched_abl is not None or matched_pri is not None,
                    "ablationReText": matched_abl["reText"] if matched_abl else (matched_pri["reText"] if matched_pri else None),
                    "fixedByAblation092": bool(matched_abl and ve["truthSub"] in matched_abl["reText"]) or bool(matched_pri and ve["truthSub"] in matched_pri["reText"]),
                }
            )

        res_after_p4c = measure_resources()
        p4c_videos.append(
            {
                "videoId": vid,
                "durationAnalyzedSec": live_res["durationAnalyzedSec"],
                "totalSegments": len(segs),
                "katakanaSegments": katakana_segments,
                "primaryTriggeredCount": len(video_cases),
                "primaryTriggerRate": round(len(video_cases) / max(1, len(segs)), 4),
                "primaryChangedCount": sum(1 for c in video_cases if c["changed"]),
                "primaryCases": video_cases,
                "ablation092TriggeredCount": len(ablation_cases),
                "ablation092Cases": ablation_cases,
                "verifiedErrorEvaluation": verified_eval,
                "resources": {
                    "afterPass1": res_after_pass1,
                    "afterP4C": res_after_p4c,
                },
            }
        )

    def lat_summary(vals: list[float]) -> dict[str, Any]:
        if not vals:
            return {"count": 0, "meanMs": 0.0, "p95Ms": 0.0, "maxMs": 0.0, "totalMs": 0.0}
        s = sorted(vals)
        p95_idx = min(len(s) - 1, max(0, int(round(0.95 * len(s))) - 1))
        return {
            "count": len(s),
            "meanMs": round(statistics.mean(s), 1),
            "p95Ms": round(s[p95_idx], 1),
            "maxMs": round(s[-1], 1),
            "totalMs": round(sum(s), 1),
        }

    summary = {
        "modelUsed": "Systran/faster-whisper-large-v3 (resident offline only)",
        "qwen3AsrPathDiagnosis": {
            "rootCause": "core/infra/asr/qwen3_asr_adapter.py:244-245 resolves preset via ASR_PRESETS.get(options.asr_preset) (default 'accurate_v3') and model_name = options.asr_model or preset['model'] -> 'Systran/faster-whisper-large-v3' when PipelineOptions omits explicit qwen3 preset/model; additionally, zero Qwen/Qwen3-ASR-* weights exist in local HuggingFace cache.",
            "newModelsDownloaded": False,
        },
        "resourcesBaseline": res_before_load,
        "resourcesFinal": measure_resources(),
        "p4bBeforeAfter": p4b_comparison,
        "p4cPrimaryLatency": lat_summary(primary_latencies),
        "p4cAblation092Latency": lat_summary(ablation_latencies),
        "p4cPerVideo": p4c_videos,
    }
    out_path = OUT_DIR / "p4c_offline_results.json"
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {out_path}")
    for comp in p4b_comparison:
        print(f"[P4-B] {comp['videoId']}: post_anomalies={comp['postP4BBoundary']['totalBoundaryAnomalies']} spot={[x['text'] for x in comp['spotChecks'][:6]]}")
    for pv in p4c_videos:
        print(f"[P4-C] {pv['videoId']}: segs={pv['totalSegments']} pri_trig={pv['primaryTriggeredCount']} pri_chg={pv['primaryChangedCount']} abl092={pv['ablation092TriggeredCount']}")


if __name__ == "__main__":
    main()
