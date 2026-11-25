"""P4-A: 일본어 ASR 단계별 원인 진단 및 3편 일본어 오류 빈도 조사 스크립트."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

REPORT_DIR = Path(__file__).resolve().parent
WORK_DIR = ROOT / "output" / "v0-p4a-e2e-20261125" / "p4a_diag"


def extract_wav(src_audio: Path, dst_wav: Path, start_sec: float = 0.0, duration_sec: float | None = None) -> None:
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-v", "error", "-y"]
    if start_sec > 0:
        cmd.extend(["-ss", str(start_sec)])
    cmd.extend(["-i", str(src_audio)])
    if duration_sec is not None:
        cmd.extend(["-t", str(duration_sec)])
    cmd.extend(["-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dst_wav)])
    subprocess.run(cmd, check=True)


def wav_rms_profile(wav_path: Path, start_sec: float, end_sec: float, step_sec: float = 0.25) -> list[dict[str, float]]:
    import numpy as np

    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        raw = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    out: list[dict[str, float]] = []
    t = start_sec
    while t < end_sec:
        s0 = max(0, int(t * sr))
        s1 = min(len(raw), int((t + step_sec) * sr))
        if s1 > s0:
            rms = float(np.sqrt(np.mean(raw[s0:s1] ** 2)))
            out.append({"t": round(t, 2), "rms": round(rms, 4)})
        t += step_sec
    return out


def fetch_ja_youtube_subs(video_id: str, dst_dir: Path) -> list[dict[str, Any]]:
    yt_exe = ROOT / "data" / "runtime" / "bin" / "yt-dlp.exe"
    url = f"https://www.youtube.com/watch?v={video_id}"
    sub_path = dst_dir / f"{video_id}.ja.json3"
    if not sub_path.exists():
        try:
            subprocess.run(
                [
                    str(yt_exe),
                    "--ignore-config",
                    "--no-playlist",
                    "--no-warnings",
                    "--js-runtimes",
                    "node",
                    "--skip-download",
                    "--write-subs",
                    "--write-auto-subs",
                    "--sub-langs",
                    "ja",
                    "--sub-format",
                    "json3",
                    "-o",
                    str(dst_dir / f"{video_id}.%(ext)s"),
                    url,
                ],
                check=True,
                timeout=120,
            )
        except Exception:
            return []
    if not sub_path.exists():
        return []
    raw = json.loads(sub_path.read_text(encoding="utf-8"))
    events = []
    for ev in raw.get("events", []):
        segs = ev.get("segs") or []
        txt = "".join(s.get("utf8", "") for s in segs).replace("\n", " ").strip()
        if txt:
            st = float(ev.get("tStartMs", 0)) / 1000.0
            dur = float(ev.get("dDurationMs", 0)) / 1000.0
            events.append({"start_sec": round(st, 2), "end_sec": round(st + dur, 2), "text": txt})
    return events


def dump_raw_whisper_window(adapter: Any, wav_path: Path, offset_sec: float, language: str = "ja") -> dict[str, Any]:
    """_split_segment_by_words 이전의 Whisper 원본 세그먼트와 단어 타임스탬프를 직접 추출합니다."""
    from config import ASR_PRESETS

    preset = ASR_PRESETS["accurate_v3"]
    model = adapter._get_or_load_model(preset["model"], "cuda", "float16")
    vad_params = dict(preset.get("vad_parameters", {}))
    kwargs = {
        "language": language,
        "task": "transcribe",
        "beam_size": int(preset.get("beam_size", 5)),
        "vad_filter": bool(preset.get("vad_filter", True)),
        "vad_parameters": vad_params if vad_params else None,
        "condition_on_previous_text": bool(preset.get("condition_on_previous_text", False)),
        "repetition_penalty": float(preset.get("repetition_penalty", 1.15)),
        "no_repeat_ngram_size": int(preset.get("no_repeat_ngram_size", 3)),
        "no_speech_threshold": float(preset.get("no_speech_threshold", 0.65)),
        "compression_ratio_threshold": float(preset.get("compression_ratio_threshold", 2.1)),
        "log_prob_threshold": float(preset.get("log_prob_threshold", -1.0)),
        "hallucination_silence_threshold": preset.get("hallucination_silence_threshold"),
        "word_timestamps": True,
        "without_timestamps": False,
    }
    audio_input = adapter._load_audio_input(wav_path)
    segs_iter, info = model.transcribe(audio_input, **kwargs)
    raw_segs = []
    split_segs = []
    for seg in segs_iter:
        words = [
            {
                "word": getattr(w, "word", ""),
                "start": round(float(getattr(w, "start", 0.0)) + offset_sec, 3),
                "end": round(float(getattr(w, "end", 0.0)) + offset_sec, 3),
                "prob": round(float(getattr(w, "probability", 0.0) or 0.0), 4),
            }
            for w in (getattr(seg, "words", None) or [])
        ]
        raw_segs.append(
            {
                "start": round(float(seg.start) + offset_sec, 3),
                "end": round(float(seg.end) + offset_sec, 3),
                "text": (seg.text or "").strip(),
                "avg_logprob": round(float(getattr(seg, "avg_logprob", 0.0) or 0.0), 4),
                "no_speech_prob": round(float(getattr(seg, "no_speech_prob", 0.0) or 0.0), 4),
                "compression_ratio": round(float(getattr(seg, "compression_ratio", 0.0) or 0.0), 4),
                "words": words,
            }
        )
        from core.infra.asr.vad_segmenter import default_max_chars_for_lang

        sub = adapter._split_segment_by_words(seg, max_chars=default_max_chars_for_lang(language), lang=language)
        if sub:
            for s_st, s_ed, s_txt, s_lp, s_words in sub:
                split_segs.append(
                    {
                        "start": round(float(s_st) + offset_sec, 3),
                        "end": round(float(s_ed) + offset_sec, 3),
                        "text": s_txt,
                        "avg_logprob": round(float(s_lp or 0.0), 4) if s_lp is not None else None,
                        "word_count": len(s_words),
                    }
                )
        else:
            split_segs.append(
                {
                    "start": round(float(seg.start) + offset_sec, 3),
                    "end": round(float(seg.end) + offset_sec, 3),
                    "text": (seg.text or "").strip(),
                    "avg_logprob": round(float(getattr(seg, "avg_logprob", 0.0) or 0.0), 4),
                    "word_count": len(words),
                }
            )
    return {"language": getattr(info, "language", language), "rawSegments": raw_segs, "afterSplitByWords": split_segs}


def trace_live_pipeline_on_audio(wav_path: Path, title: str, lang: str = "ja") -> dict[str, Any]:
    """실제 LivePlayerSession과 동일한 파이프라인으로 0~108초 청크를 실행하고 단계별 스냅샷을 기록합니다."""
    from dataclasses import replace
    import server as srv
    from core.domain.models import PipelineOptions
    from core.infra.asr.coverage_guard import find_uncovered_speech_gaps
    from core.infra.asr.speech_profile import detect_speech_windows, load_wav_mono_16k
    from core.infra.translation.clause_projection import build_clause_merge_plan
    from core.service.live.chunk_word_boundary import ChunkWordBoundaryCoordinator

    adapter = srv.shared_asr_registry.get_engine("faster_whisper")
    p_opts = PipelineOptions(
        video_path=wav_path,
        asr_backend="faster_whisper",
        asr_preset="accurate_v3",
        source_lang=lang,
        target_lang="ko",
        translator_backend="llm_local",
        translator_model="IndexTeam/Index-Translate-9B-GGUF",
        enable_hallucination_filter=True,
    )

    # 1) FireRedVAD / SpeechProfile VAD 구간 확인
    vad_regions = []
    try:
        full_audio = load_wav_mono_16k(wav_path)
        vad_wins = detect_speech_windows(full_audio, sample_rate=16000)
        vad_regions = [
            {"start": round(w.start_sec, 3), "end": round(w.end_sec, 3)}
            for w in vad_wins
            if w.start_sec <= 115.0
        ]
    except Exception as exc:
        vad_regions = [{"error": str(exc)}]

    # 2) 실제 라이브 청크 분할 (first_chunk=18, chunk=30, overlap=2.5) 기준 청크별 추적
    chunks = [(0.0, 18.0), (15.5, 48.0), (45.5, 78.0), (75.5, 108.0)]
    coord = ChunkWordBoundaryCoordinator()
    chunk_traces = []
    all_committed: list[Any] = []

    for c_idx, (c_start, c_end) in enumerate(chunks):
        c_wav = WORK_DIR / f"{title}_chunk_{int(c_start)}_{int(c_end)}.wav"
        extract_wav(wav_path, c_wav, start_sec=c_start, duration_sec=c_end - c_start)
        raw_dump = dump_raw_whisper_window(adapter, c_wav, offset_sec=c_start, language=lang)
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

        # coverage_guard: 청크 상대 좌표 기준 VAD 활성 구간 대비 누락 공백 검사
        c_audio = load_wav_mono_16k(c_wav)
        c_sr = 16000
        c_vad_wins = detect_speech_windows(c_audio, sample_rate=c_sr)
        rel_words = [w for s in stream_segs for w in (s.words or [])]
        uncovered = find_uncovered_speech_gaps(c_audio, c_sr, c_vad_wins, rel_words)

        # word_stitcher + ChunkWordBoundaryCoordinator 적용
        reconciled = coord.reconcile_leading_segments(
            shifted_segs,
            chunk_start=c_start,
            language=lang,
        )
        committed = coord.apply_trailing_holdback(
            reconciled,
            chunk_end=c_end,
            is_final_chunk=(c_idx == len(chunks) - 1),
            language=lang,
        )
        all_committed.extend(committed)
        clause_plan = build_clause_merge_plan(
            committed,
            list(range(len(committed))),
            [{} for _ in committed],
            source_lang=lang,
            target_lang="ko",
        )
        chunk_traces.append(
            {
                "chunk": [c_start, c_end],
                "chunkVadWindows": [{"start": round(w.start_sec + c_start, 3), "end": round(w.end_sec + c_start, 3)} for w in c_vad_wins],
                "whisperRaw": raw_dump["rawSegments"],
                "afterSplitByWords": raw_dump["afterSplitByWords"],
                "coverageGuardGaps": [{"start": round(g.start_sec + c_start, 3), "end": round(g.end_sec + c_start, 3), "dur": round(g.duration_sec, 3)} for g in uncovered],
                "afterReconcileLeading": [{"start": s.start_sec, "end": s.end_sec, "text": s.text} for s in reconciled],
                "committedSegments": [{"start": s.start_sec, "end": s.end_sec, "text": s.text} for s in committed],
                "holdbackWords": [{"t": w.text, "s": w.start_sec, "e": w.end_sec} for w in coord.holdback_words],
                "clausePlan": [{"indices": list(p.indices), "source_text": p.source_text} for p in clause_plan],
            }
        )

    flushed = coord.drain_holdback_as_segments(language=lang)
    all_committed.extend(flushed)
    return {
        "title": title,
        "vadRegionsFirst115s": vad_regions,
        "chunkTraces": chunk_traces,
        "finalAsrSegments": [
            {"start": s.start_sec, "end": s.end_sec, "text": s.text, "avg_logprob": s.avg_logprob, "no_speech_prob": s.no_speech_prob}
            for s in all_committed
        ],
    }


def classify_ja_asr_errors(segments: list[dict[str, Any]], ref_subs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """일본어 ASR 세그먼트 열에서 8가지 오류 유형 후보 및 빈도를 계측합니다."""
    counts = {
        "word_internal_split": 0,      # 한자·단어·숫자 내부 절단
        "chunk_boundary_missing": 0,   # 자동자막 대비 큰 누락 의심 구간
        "duplicate_recognition": 0,    # 인접 세그먼트 중복 텍스트
        "homophone_or_low_conf": 0,    # 동음/유사음 의심 (낮은 avg_logprob + 외래어/가타카나 변형)
        "proper_noun_issue": 0,        # 고유명사/가타카나 변형 후보
        "number_unit_issue": 0,        # 숫자/수사 절단 및 표기 이상
        "silence_hallucination": 0,    # no_speech_prob >= 0.6 또는 반복 환각 패턴
        "timestamp_anomaly": 0,        # 역전, 0초 이하, 12초 초과 비정상 길이
    }
    examples: dict[str, list[Any]] = {k: [] for k in counts}

    # 한자 1자 끝 + 한자 시작, 또는 っ/ゃ/ゅ/ょ/ー 시작, 또는 숫자/수사+명사 분리 등
    kanji_re = re.compile(r"[\u4e00-\u9fff]$")
    kanji_head_re = re.compile(r"^[\u4e00-\u9fff]")
    small_kana_head_re = re.compile(r"^[っゃゅょぁぃぅぇぉーん]")
    num_tail_re = re.compile(r"[0-9一二三四五六七八九十百千万]$")
    unit_head_re = re.compile(r"^(?:人|分|時|日|月|年|回|個|本|枚|円|歳|才|番|割|倍)")

    for i, seg in enumerate(segments):
        txt = (seg.get("text") or "").strip()
        st = float(seg.get("start", seg.get("start_sec", 0.0)))
        ed = float(seg.get("end", seg.get("end_sec", 0.0)))
        if ed <= st or (ed - st) > 12.0 or (i > 0 and st < float(segments[i - 1].get("start", segments[i - 1].get("start_sec", 0.0))) - 0.05):
            counts["timestamp_anomaly"] += 1
            examples["timestamp_anomaly"].append({"start": st, "end": ed, "text": txt})
        if (seg.get("no_speech_prob") or 0.0) >= 0.60 or len(re.findall(r"(.{2,6})\1{2,}", txt)) > 0:
            counts["silence_hallucination"] += 1
            examples["silence_hallucination"].append({"start": st, "end": ed, "text": txt, "no_speech_prob": seg.get("no_speech_prob")})
        if (seg.get("avg_logprob") is not None and seg["avg_logprob"] < -0.55) and re.search(r"[ァ-ヶー]{3,}", txt):
            counts["homophone_or_low_conf"] += 1
            examples["homophone_or_low_conf"].append({"start": st, "end": ed, "text": txt, "avg_logprob": seg.get("avg_logprob")})

        if i > 0:
            prev = segments[i - 1]
            ptxt = (prev.get("text") or "").strip()
            ped = float(prev.get("end", prev.get("end_sec", 0.0)))
            gap = st - ped
            # 중복
            if len(txt) >= 5 and (txt == ptxt or (len(ptxt) >= 6 and txt in ptxt) or (len(txt) >= 6 and ptxt in txt)):
                counts["duplicate_recognition"] += 1
                examples["duplicate_recognition"].append({"prev": ptxt, "cur": txt, "gap": round(gap, 3)})
            # 단어 내부 분절 / 숫자+단위 분절
            if gap <= 0.35 and ptxt and txt and not re.search(r"[。！？、.,!?]$", ptxt):
                if (kanji_re.search(ptxt) and kanji_head_re.search(txt)) or small_kana_head_re.search(txt):
                    counts["word_internal_split"] += 1
                    examples["word_internal_split"].append({"prev": ptxt, "cur": txt, "gap": round(gap, 3), "at": st})
                if num_tail_re.search(ptxt) and unit_head_re.search(txt):
                    counts["number_unit_issue"] += 1
                    examples["number_unit_issue"].append({"prev": ptxt, "cur": txt, "gap": round(gap, 3), "at": st})

    # 참고 자막 기반 큰 공백(>3.5초인데 자동자막에는 발화가 있는 경우) 탐지
    if ref_subs:
        asr_intervals = [(float(s.get("start", s.get("start_sec", 0.0))), float(s.get("end", s.get("end_sec", 0.0)))) for s in segments]
        max_asr_end = max((e for _, e in asr_intervals), default=0.0)
        for rs in ref_subs:
            rst, red = float(rs["start_sec"]), float(rs["end_sec"])
            if red > max_asr_end or red - rst < 0.8:
                continue
            covered = any(max(rst, a_s) < min(red, a_e) for a_s, a_e in asr_intervals)
            if not covered and len(rs["text"]) >= 6:
                counts["chunk_boundary_missing"] += 1
                examples["chunk_boundary_missing"].append(rs)

    return {"segmentCount": len(segments), "counts": counts, "examples": examples}


def main() -> None:
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    import server as srv
    from core.domain.models import PipelineOptions

    adapter = srv.shared_asr_registry.get_engine("faster_whisper")

    # 1. 3qJXDMMXUpI 전체 오디오 확보
    yt_url = "https://www.youtube.com/watch?v=3qJXDMMXUpI"
    local_m4a = srv.youtube_resolver.ensure_local_audio(yt_url)
    wav_full = WORK_DIR / "3qJXDMMXUpI_full16k.wav"
    extract_wav(local_m4a, wav_full, start_sec=0.0, duration_sec=190.0)
    ref_ja_subs = fetch_ja_youtube_subs("3qJXDMMXUpI", WORK_DIR)

    # 2. Live pipeline 단계별 스냅샷 (청크 경계 포함)
    live_trace = trace_live_pipeline_on_audio(wav_full, "3qJXDMMXUpI", lang="ja")

    # 3. 25s~80s 청크 경계 없는 연속 단일 디코딩 대조
    wav_25_80 = WORK_DIR / "3qJXDMMXUpI_25_80.wav"
    extract_wav(local_m4a, wav_25_80, start_sec=25.0, duration_sec=55.0)
    continuous_25_80 = dump_raw_whisper_window(adapter, wav_25_80, offset_sec=25.0, language="ja")

    # 4. 34s~44s 음향 정밀 검증 (beam=5, beam=10, temperature=0.0, VAD off 비교 + RMS 에너지)
    wav_34_44 = WORK_DIR / "3qJXDMMXUpI_34_44.wav"
    extract_wav(local_m4a, wav_34_44, start_sec=34.0, duration_sec=10.0)
    preset_model = adapter._get_or_load_model("Systran/faster-whisper-large-v3", "cuda", "float16")
    acoustic_probes = []
    audio_34_44 = adapter._load_audio_input(wav_34_44)
    for label, beam, vad_f, cond_prev in [
        ("default_beam5_vad", 5, True, False),
        ("beam10_no_vad", 10, False, False),
        ("beam5_cond_prev", 5, False, True),
    ]:
        it, _ = preset_model.transcribe(
            audio_34_44,
            language="ja",
            beam_size=beam,
            temperature=0.0,
            vad_filter=vad_f,
            condition_on_previous_text=cond_prev,
            word_timestamps=True,
        )
        segs_out = [
            {
                "start": round(float(s.start) + 34.0, 3),
                "end": round(float(s.end) + 34.0, 3),
                "text": (s.text or "").strip(),
                "avg_logprob": round(float(getattr(s, "avg_logprob", 0.0) or 0.0), 4),
                "words": [
                    {"w": w.word, "s": round(w.start + 34.0, 3), "e": round(w.end + 34.0, 3), "p": round(w.probability, 4)}
                    for w in (s.words or [])
                ],
            }
            for s in it
        ]
        acoustic_probes.append({"probe": label, "segments": segs_out})

    # Qwen3-ASR 어댑터 비교 시도 (로컬 캐시 존재/실행 가능할 때만; 신규 다운로드 금지)
    qwen_probe: dict[str, Any] = {"status": "not_run"}
    try:
        qwen_adapter = srv.shared_asr_registry.get_engine("qwen3_asr")
        qwen_segs = list(
            qwen_adapter.transcribe_stream(
                wav_34_44,
                PipelineOptions(video_path=wav_34_44, asr_backend="qwen3_asr", source_lang="ja", target_lang="ko"),
            )
        )
        qwen_probe = {
            "status": "ok",
            "segments": [{"start": round(s.start_sec + 34.0, 3), "end": round(s.end_sec + 34.0, 3), "text": s.text} for s in qwen_segs],
        }
    except Exception as exc:
        qwen_probe = {"status": "unavailable_or_skipped", "reason": str(exc)}

    # 5. 기존 e2e_result.json (3qJXDMMXUpI) 번역 결과 대조 + 3편 일본어 영상 오류 빈도 집계
    prev_e2e_path = ROOT / "output" / "youtube-live-e2e-20261125" / "3qJXDMMXUpI_baseline" / "e2e_result.json"
    prev_e2e_segs = []
    if prev_e2e_path.exists():
        prev_e2e_segs = json.loads(prev_e2e_path.read_text(encoding="utf-8")).get("segments", [])

    # 기존 일본어 벤치마크(GZRCpEGmhS0, YNEe6ld_vnk) 180초 ASR 분석 (0~108s 청크 동일 프로파일)
    corpus_stats = []
    corpus_stats.append(
        {
            "videoId": "3qJXDMMXUpI",
            "source": "live_pipeline_0_108s",
            **classify_ja_asr_errors(live_trace["finalAsrSegments"], ref_ja_subs),
        }
    )
    for vid in ("GZRCpEGmhS0", "YNEe6ld_vnk"):
        wav_bench = ROOT / "output" / "youtube-register-benchmark-20261125" / f"{vid}.wav"
        ref_bench_path = ROOT / "output" / "youtube-register-benchmark-20261125" / f"{vid}.ja.json3"
        if not wav_bench.exists():
            continue
        wav_16k = WORK_DIR / f"{vid}_180s_16k.wav"
        extract_wav(wav_bench, wav_16k, start_sec=0.0, duration_sec=180.0)
        b_trace = trace_live_pipeline_on_audio(wav_16k, vid, lang="ja")
        b_refs = []
        if ref_bench_path.exists():
            raw_j3 = json.loads(ref_bench_path.read_text(encoding="utf-8"))
            for ev in raw_j3.get("events", []):
                txt = "".join(sg.get("utf8", "") for sg in (ev.get("segs") or [])).replace("\n", " ").strip()
                if txt:
                    st = float(ev.get("tStartMs", 0)) / 1000.0 - 60.0
                    du = float(ev.get("dDurationMs", 0)) / 1000.0
                    if 0.0 <= st <= 180.0:
                        b_refs.append({"start_sec": round(st, 2), "end_sec": round(st + du, 2), "text": txt})
        corpus_stats.append(
            {
                "videoId": vid,
                "source": "benchmark_wav_0_180s",
                **classify_ja_asr_errors(b_trace["finalAsrSegments"], b_refs),
            }
        )

    out = {
        "targetVideo": "3qJXDMMXUpI",
        "youtubeAutoSubsWindow": [e for e in ref_ja_subs if 32.0 <= e["start_sec"] <= 76.0],
        "previousE2eTranslationWindow": [
            s for s in prev_e2e_segs if 32.0 <= float(s.get("start_sec", 0)) <= 76.0
        ],
        "rmsProfile_34_44": wav_rms_profile(wav_full, 34.0, 44.0),
        "livePipelineTrace": live_trace,
        "continuous25to80NoChunkBoundary": continuous_25_80,
        "acousticProbes_34_44": acoustic_probes,
        "qwen3AsrProbe_34_44": qwen_probe,
        "multiVideoErrorFrequency": corpus_stats,
    }
    out_path = REPORT_DIR / "p4a_diagnosis.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"P4-A diagnosis saved -> {out_path}")
    for cs in corpus_stats:
        print(f"  {cs['videoId']} ({cs['segmentCount']} segs): {cs['counts']}")


if __name__ == "__main__":
    main()
