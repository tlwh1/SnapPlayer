"""NVIDIA Parakeet-TDT-0.6B-v3 (INT8 ONNX · CPU) + Silero VAD 기반 초고속 ASR 어댑터.

RTX GPU VRAM을 점유하지 않고(CPU ONNX Runtime INT8) 영어 및 유럽 25개국어를
RTF ~0.03 수준으로 정확하게 인식하며, SentencePiece 토큰 타임스탬프와
Silero VAD·음성 발화 시작점(onset) 보정을 결합해 자연스러운 자막 큐를 생성합니다.
"""

from __future__ import annotations

import gc
import inspect
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Sequence

import numpy as np

from config import ASR_PRESETS
from core.domain.interfaces import AsrEngineInterface
from core.domain.models import AsrSegment, AsrWord, PipelineOptions
from core.infra.asr.coverage_guard import (
    has_active_speech_energy,
    heal_uncovered_speech_gaps,
)
from core.infra.asr.faster_whisper_adapter import FasterWhisperAsrAdapter
from core.infra.asr.vad_segmenter import (
    compute_chunk_speech_profile,
    detect_speech_onset_in_profile,
    detect_speech_windows,
    split_words_to_cues,
)
from core.infra.asr.word_stitcher import (
    TimeAwareWordStitcher,
    split_committed_and_holdback_words,
)
from core.infra.asr.segment_coalescer import trim_adjacent_phrase_overlap_pair
from core.infra.subtitle.postprocessor import is_hallucinated_text
from core.logger import get_logger


logger = get_logger("substream.asr.parakeet_onnx")

_SAMPLE_RATE = 16000
_DEFAULT_MAX_CHUNK_SEC = 26.0
_DEFAULT_MODEL_NAME = "istupakov/parakeet-tdt-0.6b-v3-onnx"
_ONNX_ASR_MODEL_TYPE = "nemo-parakeet-tdt-0.6b-v3"
_MAX_SUBWORD_SPAN_SEC = 0.45
_SUBWORD_SKIP_GAP_SEC = 0.36
_NUM_SPLIT_TWO_LETTER_WORDS = frozenset(
    {"of", "by", "at", "in", "on", "to", "or", "as", "is", "up", "my", "an"}
)
_PROTECTED_ALNUM_PREFIXES = frozenset(
    {
        "mp", "co", "log", "win", "sha", "utf", "base", "sqlite", "python",
        "llama", "qwen", "gpt", "gemma", "cuda", "int", "fp", "bf", "vram",
        "ssd", "hdd", "usb", "hdmi", "hdr", "sdr", "rgb", "wav", "aac", "ogg",
        "m4a", "av",
    }
)
_TRAILING_ALPHA_RE = re.compile(r"([A-Za-z]+)$")
PARAKEET_INT8_ALLOW_PATTERNS: tuple[str, ...] = (
    "config.json",
    "vocab.txt",
    "nemo128.onnx",
    "*.int8.onnx",
)

# NVIDIA Parakeet-TDT-0.6B-v3 공식 지원 25개 유럽 언어 코드
PARAKEET_SUPPORTED_LANGUAGES: frozenset[str] = frozenset(
    {
        "bg",
        "hr",
        "cs",
        "da",
        "nl",
        "en",
        "et",
        "fi",
        "fr",
        "de",
        "el",
        "hu",
        "it",
        "lv",
        "lt",
        "mt",
        "pl",
        "pt",
        "ro",
        "sk",
        "sl",
        "es",
        "sv",
        "ru",
        "uk",
    }
)


def is_parakeet_model_id(model_id: str) -> bool:
    """모델 식별자가 Parakeet ONNX 계열인지 판별합니다."""
    return "parakeet" in (model_id or "").lower()


def download_parakeet_int8_snapshot(model_id: str, cache_dir: Optional[Path] = None) -> Path:
    """Parakeet ONNX 저장소에서 INT8 실행에 필요한 최소 파일(~640MB)만 내려받습니다."""
    candidate = Path(model_id)
    if candidate.is_dir():
        return candidate

    from huggingface_hub import snapshot_download

    snapshot_path = snapshot_download(
        repo_id=model_id,
        cache_dir=str(cache_dir) if cache_dir else None,
        allow_patterns=list(PARAKEET_INT8_ALLOW_PATTERNS),
    )
    return Path(snapshot_path)


def _should_split_attached_number_token(cur_text: str, clean_piece: str) -> bool:
    """SentencePiece가 영단어 뒤 숫자·통화 기호('$27', '1600', '90%') 앞 공백을 생략한 경우 분리합니다."""
    if not cur_text or not clean_piece:
        return False
    first_ch = clean_piece[0]
    if first_ch in "$€£¥":
        return bool(re.search(r"[a-z]{2,}$", cur_text))
    if not first_ch.isdigit():
        return False
    m = _TRAILING_ALPHA_RE.search(cur_text)
    if not m:
        return False
    tail = m.group(1)
    if len(tail) < 2 or tail.isupper():
        return False
    low = tail.lower()
    if low in _PROTECTED_ALNUM_PREFIXES:
        return False
    if len(tail) == 2:
        return low in _NUM_SPLIT_TWO_LETTER_WORDS
    return bool(re.search(r"[a-z]{2,}$", tail))


def _has_subword_skip_gap(tokens: Sequence[Any], timestamps: Sequence[Any]) -> bool:
    """TDT INT8 디코더가 단어 중간 프레임을 건너뛰어 >=0.36초 간격으로 서브워드를 붙인 붕괴를 감지합니다."""
    n = min(len(tokens), len(timestamps))
    prev_ts: Optional[float] = None
    prev_piece = ""
    for i in range(n):
        raw_tok = str(tokens[i] or "")
        clean_piece = raw_tok.lstrip(" \u2581")
        if not clean_piece:
            continue
        t = float(timestamps[i])
        if (
            prev_ts is not None
            and not raw_tok.startswith((" ", "\u2581"))
            and (t - prev_ts) >= _SUBWORD_SKIP_GAP_SEC
            and prev_piece[-1:].isalnum()
            and clean_piece[:1].isalnum()
        ):
            return True
        prev_ts = t
        prev_piece = clean_piece
    return False


def tokens_to_words(
    tokens: Sequence[Any],
    timestamps: Sequence[Any],
    offset_sec: float,
    *,
    min_start_sec: Optional[float] = None,
    max_end_sec: Optional[float] = None,
) -> list[AsrWord]:
    """SentencePiece 토큰과 초 단위 타임스탬프를 단어 단위 AsrWord 목록으로 결합합니다."""
    words: list[AsrWord] = []
    cur_text = ""
    cur_start: Optional[float] = None
    cur_end: Optional[float] = None
    prev_tok_ts: Optional[float] = None
    n = min(len(tokens), len(timestamps))
    if n == 0:
        return words

    lower_bound = float(offset_sec) if min_start_sec is None else max(float(offset_sec), float(min_start_sec))

    def _clamp_ts(val: float) -> float:
        out = max(lower_bound, float(val))
        if max_end_sec is not None:
            out = min(float(max_end_sec), out)
        return out

    def _flush() -> None:
        if not cur_text or cur_start is None:
            return
        st = _clamp_ts(cur_start)
        raw_end = cur_end if cur_end is not None else st + 0.04
        ed = max(st + 0.04, _clamp_ts(raw_end))
        if max_end_sec is not None and ed > float(max_end_sec):
            ed = float(max_end_sec)
            st = min(st, max(lower_bound, ed - 0.02))
        words.append(
            AsrWord(
                text=cur_text,
                start_sec=round(st, 3),
                end_sec=round(ed, 3),
                probability=1.0,
            )
        )

    for i in range(n):
        raw_tok = str(tokens[i] or "")
        t = offset_sec + float(timestamps[i])
        raw_next_t = offset_sec + (
            float(timestamps[i + 1]) if i + 1 < n else float(timestamps[i]) + 0.08
        )
        # 다음 토큰이 2~5초 뒤여도 현재 단어 끝을 비정상적으로 늘려 CoverageGuard가 공백을 놓치지 않도록 상한 제한
        t_next = min(raw_next_t, t + _MAX_SUBWORD_SPAN_SEC)
        clean_piece = raw_tok.lstrip(" \u2581")
        if not clean_piece:
            continue
        starts_new = raw_tok.startswith((" ", "\u2581")) or not cur_text
        if not starts_new and cur_text:
            if (
                prev_tok_ts is not None
                and (t - prev_tok_ts) >= _SUBWORD_SKIP_GAP_SEC
                and cur_text[-1].isalnum()
                and clean_piece[0].isalnum()
            ):
                starts_new = True
            elif _should_split_attached_number_token(cur_text, clean_piece):
                starts_new = True
        if starts_new and cur_text:
            _flush()
            cur_text = clean_piece
            cur_start = t
            cur_end = t_next
        else:
            if cur_start is None:
                cur_start = t
            cur_text += clean_piece
            cur_end = t_next
        prev_tok_ts = t

    _flush()
    return words


class ParakeetOnnxAsrAdapter(AsrEngineInterface):
    """onnx-asr 기반 NVIDIA Parakeet-TDT-0.6B-v3 (INT8 CPU) 어댑터."""

    engine_id = "parakeet_onnx"

    def __init__(self, models_cache_dir: Optional[Path] = None) -> None:
        self._models_cache_dir = models_cache_dir
        self._model = None
        self._loaded_model_name: Optional[str] = None
        self._lock = threading.RLock()

    @staticmethod
    def _load_audio_array(audio_path: Path) -> np.ndarray:
        """오디오 파일을 16kHz 모노 float32 ndarray로 디코딩합니다."""
        loaded = FasterWhisperAsrAdapter._load_audio_input(audio_path)
        if isinstance(loaded, np.ndarray):
            return loaded.astype(np.float32, copy=False)

        ffmpeg_bin = shutil.which("ffmpeg") or "ffmpeg"
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(loaded),
                "-vn",
                "-sn",
                "-dn",
                "-f",
                "f32le",
                "-acodec",
                "pcm_f32le",
                "-ac",
                "1",
                "-ar",
                str(_SAMPLE_RATE),
                "pipe:1",
            ],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"FFmpeg 오디오 디코딩 실패 ({audio_path.name}): {err or proc.returncode}")
        if not proc.stdout:
            return np.zeros(0, dtype=np.float32)
        return np.frombuffer(proc.stdout, dtype=np.float32).copy()

    @staticmethod
    def _resolve_effective_lang(options: PipelineOptions) -> str:
        raw = (options.source_lang or "").strip().lower()
        if not raw or raw == "auto":
            return "en"
        base = raw.split("-")[0].split("_")[0]
        if base in PARAKEET_SUPPORTED_LANGUAGES:
            return base
        logger.warning(
            "Parakeet v3는 '%s' 언어를 공식 지원하지 않아 영어/유럽어 기본 모드('en')로 처리합니다.",
            options.source_lang,
        )
        return "en"

    def _get_or_load_model(self, model_name: str):
        with self._lock:
            if self._model is not None and self._loaded_model_name == model_name:
                return self._model

            self.unload()
            import onnx_asr

            snapshot_dir = download_parakeet_int8_snapshot(
                model_name,
                cache_dir=self._models_cache_dir,
            )
            logger.info(
                "Parakeet ONNX(INT8 CPU) 모델 로드 중: model=%s, path=%s",
                model_name,
                snapshot_dir,
            )
            load_kwargs: dict[str, Any] = {
                "path": str(snapshot_dir),
                "quantization": "int8",
                "providers": ["CPUExecutionProvider"],
            }
            try:
                sig = inspect.signature(onnx_asr.load_model)
                if "sess_options" in sig.parameters:
                    import onnxruntime as ort

                    so = ort.SessionOptions()
                    cpu_cnt = os.cpu_count() or 8
                    # 하이퍼스레딩 과구독을 피해 물리 코어 수 수준(최대 8)으로 정렬
                    so.intra_op_num_threads = min(8, max(4, cpu_cnt // 2))
                    so.inter_op_num_threads = 1
                    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                    load_kwargs["sess_options"] = so
            except Exception:
                pass
            loaded = onnx_asr.load_model(
                _ONNX_ASR_MODEL_TYPE,
                **load_kwargs,
            )
            self._model = loaded.with_timestamps()
            self._loaded_model_name = model_name
            return self._model

    def transcribe_stream(
        self,
        audio_path: Path,
        options: PipelineOptions,
        *,
        on_detected_language: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        on_model_ready: Optional[Callable[[], None]] = None,
    ) -> Iterator[AsrSegment]:
        """오디오를 Silero VAD로 분할한 뒤 Parakeet INT8 ONNX로 인식해 스트리밍 방출합니다."""
        preset = ASR_PRESETS.get(options.asr_preset or "english_fast") or ASR_PRESETS["english_fast"]
        model_name = (options.asr_model or preset.get("model") or _DEFAULT_MODEL_NAME).strip()
        effective_lang = self._resolve_effective_lang(options)

        audio_arr = self._load_audio_array(audio_path)
        vad_params = dict(preset.get("vad_parameters") or {})
        max_chunk_sec = float(vad_params.get("max_speech_duration_s") or _DEFAULT_MAX_CHUNK_SEC)

        windows = detect_speech_windows(
            audio_arr,
            sample_rate=_SAMPLE_RATE,
            vad_params=vad_params,
            max_chunk_sec=max_chunk_sec,
            min_chunk_sec=0.08,
            pad_sec=0.08,
            split_overlap_sec=0.80,
        )

        model = self._get_or_load_model(model_name)
        if on_model_ready is not None and windows:
            on_model_ready()
        stitcher = TimeAwareWordStitcher()
        notified_lang = False
        idx = 0
        prev_emitted_seg: Optional[AsrSegment] = None
        committed_tail_words: list[AsrWord] = []
        carried_words: list[AsrWord] = []
        carried_boundary_sec: Optional[float] = None

        def _emit_word_slice(word_slice: list[AsrWord]) -> Iterator[AsrSegment]:
            nonlocal idx, prev_emitted_seg, committed_tail_words
            if not word_slice:
                return
            cutoff = float(word_slice[-1].end_sec) - 7.0
            merged_tail = [*committed_tail_words, *word_slice]
            tail_keep_from = 0
            for t_i in range(len(merged_tail) - 1, -1, -1):
                if float(merged_tail[t_i].end_sec) < cutoff:
                    tail_keep_from = t_i + 1
                    break
            committed_tail_words = merged_tail[tail_keep_from:]

            split = split_words_to_cues(
                word_slice,
                lang=effective_lang,
                max_dur=5.2,
                pause_gap=0.45,
                max_chars=76,
            )
            if not split:
                return
            sl_start = max(0.0, float(split[0][0]) - 0.15)
            sl_end = min(len(audio_arr) / float(_SAMPLE_RATE), float(split[-1][1]) + 0.15)
            s_i = max(0, int(round(sl_start * _SAMPLE_RATE)))
            e_i = min(len(audio_arr), int(round(sl_end * _SAMPLE_RATE)))
            prof = compute_chunk_speech_profile(audio_arr[s_i:e_i], _SAMPLE_RATE) if e_i > s_i else None

            for cue_start, cue_end, cue_text, _avg_p, cue_words in split:
                if cancel_check and cancel_check():
                    return
                cleaned = (cue_text or "").strip()
                if not cleaned:
                    continue
                if options.enable_hallucination_filter and is_hallucinated_text(cleaned):
                    continue
                onset_abs = (
                    detect_speech_onset_in_profile(
                        float(cue_start),
                        float(cue_end),
                        text=cleaned,
                        profile=prof,
                        profile_start_sec=sl_start,
                    )
                    if prof is not None
                    else float(cue_start)
                )
                eff_end = max(round(onset_abs + 0.05, 3), round(float(cue_end), 3))
                cand_seg = AsrSegment(
                    index=idx,
                    start_sec=onset_abs,
                    end_sec=eff_end,
                    text=cleaned,
                    language=effective_lang,
                    words=cue_words,
                    speech_onset_sec=onset_abs,
                )
                prev_emitted_seg = cand_seg
                yield cand_seg
                idx += 1

        def _recover_gap_slice(gap_start: float, gap_end: float, gap_audio: np.ndarray) -> list[AsrWord]:
            _g_txt, g_words = self._recognize_with_pad_retry(
                model,
                gap_audio,
                start_sec=gap_start,
                min_start_sec=gap_start,
                max_end_sec=gap_end,
                pad_secs=(0.12, 0.24),
            )
            return g_words

        total_wins = len(windows)
        for w_idx, window in enumerate(windows):
            if cancel_check and cancel_check():
                return
            if len(window.audio) < int(0.05 * _SAMPLE_RATE):
                continue

            raw_text, words = self._recognize_window_with_recovery(model, window)
            if not notified_lang:
                notified_lang = True
                if on_detected_language is not None:
                    on_detected_language(effective_lang, 1.0)

            # Coverage Invariant Gate: 단일 윈도우 내부에 >= 1.8초 미커버 활성 발화 공백이 있으면 자동 복구
            if words:
                words, _healed = heal_uncovered_speech_gaps(
                    audio_arr,
                    _SAMPLE_RATE,
                    [window],
                    words,
                    recover_fn=_recover_gap_slice,
                    stitcher=stitcher,
                    language=effective_lang,
                    min_gap_sec=1.25,
                    max_heals=3,
                )

            if words:
                # 1) 이미 확정 발행된 직전 윈도우 단어 꼬리와의 오버랩 선두 제거
                if committed_tail_words:
                    words = stitcher.stitch(
                        committed_tail_words,
                        words,
                        allow_trim_prev=False,
                        boundary_sec=float(window.start_sec),
                        language=effective_lang,
                    ).kept_next

                # 2) 직전 윈도우의 미완결 보류 꼬리가 있으면 Center-Crop 봉합
                if carried_words:
                    stitched = stitcher.stitch(
                        carried_words,
                        words,
                        allow_trim_prev=True,
                        boundary_sec=carried_boundary_sec,
                        language=effective_lang,
                    ).merged
                else:
                    stitched = list(words)

                next_win = windows[w_idx + 1] if (w_idx + 1) < total_wins else None
                overlaps_next = (
                    next_win is not None
                    and float(next_win.start_sec) < float(window.end_sec) + 0.40
                )
                if overlaps_next and next_win is not None:
                    overlap_span = max(0.0, float(window.end_sec) - float(next_win.start_sec))
                    committed, carried_words = split_committed_and_holdback_words(
                        stitched,
                        chunk_end_sec=float(window.end_sec),
                        is_final_chunk=False,
                        holdback_sec=max(1.2, overlap_span + 0.45),
                        max_holdback_sec=4.0,
                        silence_flush_margin_sec=0.45,
                    )
                    carried_boundary_sec = 0.5 * (float(window.end_sec) + float(next_win.start_sec))
                else:
                    committed = stitched
                    carried_words = []
                    carried_boundary_sec = None

                yield from _emit_word_slice(committed)
                continue

            # 단어 타임스탬프가 없는 특수/폴백 출력 처리
            if carried_words:
                yield from _emit_word_slice(carried_words)
                carried_words = []
                carried_boundary_sec = None
            if not raw_text:
                continue
            if options.enable_hallucination_filter and is_hallucinated_text(raw_text):
                continue
            chunk_profile = compute_chunk_speech_profile(window.audio, _SAMPLE_RATE)
            onset_abs = detect_speech_onset_in_profile(
                float(window.start_sec),
                float(window.end_sec),
                text=raw_text,
                profile=chunk_profile,
                profile_start_sec=window.start_sec,
            )
            eff_end = max(round(onset_abs + 0.05, 3), round(float(window.end_sec), 3))
            cand_seg = AsrSegment(
                index=idx,
                start_sec=onset_abs,
                end_sec=eff_end,
                text=raw_text,
                language=effective_lang,
                words=[],
                speech_onset_sec=onset_abs,
            )
            if prev_emitted_seg is not None:
                _upd_prev, cand_seg = trim_adjacent_phrase_overlap_pair(
                    prev_emitted_seg.text,
                    float(prev_emitted_seg.end_sec),
                    cand_seg,
                    max_gap_sec=0.55,
                )
                if not cand_seg.text.strip():
                    continue
            prev_emitted_seg = cand_seg
            yield cand_seg
            idx += 1

        if carried_words and not (cancel_check and cancel_check()):
            yield from _emit_word_slice(carried_words)

    @staticmethod
    def _has_active_speech_energy(audio_slice: np.ndarray, *, min_active_sec: float = 0.25) -> bool:
        """오디오 조각에 20ms 프레임 기준 유효 발화 에너지가 충분히 존재하는지 판별합니다."""
        return has_active_speech_energy(
            audio_slice,
            sample_rate=_SAMPLE_RATE,
            min_active_sec=min_active_sec,
        )

    @staticmethod
    def _strip_tdt_silence_burst_tail(
        words: list[AsrWord],
        window: Any,
    ) -> list[AsrWord]:
        """Parakeet TDT가 발화 직후 무음 패딩 프레임에서 단 0.04~0.16s 안에 3+단어를 쏟아내는 꼬리 환각을 절단합니다."""
        if len(words) < 4:
            return words
        audio = getattr(window, "audio", None)
        win_start = float(getattr(window, "start_sec", 0.0) or 0.0)
        if audio is None or len(audio) == 0:
            return words
        win_peak = float(np.max(np.abs(audio)))
        silence_rms_ceil = max(0.0028, win_peak * 0.03)

        for i in range(1, len(words) - 2):
            # 연속 3단어(이상)가 물리적으로 불가능한 <= 0.16s(또는 꼬리 전체 <= 0.22s / <= 0.045s per word) 안에 뭉친 지점 탐색
            head_span = float(words[i + 2].end_sec) - float(words[i].start_sec)
            tail_cnt = len(words) - i
            tail_span = float(words[-1].end_sec) - float(words[i].start_sec)
            is_burst = head_span <= 0.16 or (tail_cnt >= 4 and tail_span / float(tail_cnt) <= 0.045)
            if not is_burst:
                continue

            s_rel = max(0, int(round((float(words[i].start_sec) - win_start - 0.02) * _SAMPLE_RATE)))
            e_rel = min(len(audio), int(round((float(words[-1].end_sec) - win_start + 0.04) * _SAMPLE_RATE)))
            if e_rel <= s_rel:
                continue
            tail_slice = audio[s_rel:e_rel]
            tail_rms = float(np.sqrt(np.mean(np.square(tail_slice)))) if len(tail_slice) else 0.0
            if tail_rms <= silence_rms_ceil:
                logger.debug(
                    "Parakeet TDT 무음 꼬리 폭주 환각 제거(win=%.2f~%.2f, rms=%.4f<=%.4f): %r",
                    win_start,
                    float(getattr(window, "end_sec", win_start) or win_start),
                    tail_rms,
                    silence_rms_ceil,
                    " ".join(w.text for w in words[i:]),
                )
                return words[:i]
        return words

    @staticmethod
    def _run_recognize_tokens_with_diag(
        model: Any,
        audio: np.ndarray,
        *,
        offset_sec: float,
        min_start_sec: Optional[float] = None,
        max_end_sec: Optional[float] = None,
    ) -> tuple[str, list[AsrWord], bool]:
        """단일 파형 구간에 Parakeet TDT를 실행하고 텍스트·단어 타임스탬프·서브워드 스킵 갭 여부를 반환합니다."""
        res = model.recognize(audio, sample_rate=_SAMPLE_RATE)
        txt = str(getattr(res, "text", "") or "").strip()
        toks = getattr(res, "tokens", None) or []
        ts = getattr(res, "timestamps", None) or []
        words = tokens_to_words(
            toks,
            ts,
            offset_sec,
            min_start_sec=min_start_sec,
            max_end_sec=max_end_sec,
        )
        return txt, words, _has_subword_skip_gap(toks, ts)

    @staticmethod
    def _run_recognize_tokens(
        model: Any,
        audio: np.ndarray,
        *,
        offset_sec: float,
        min_start_sec: Optional[float] = None,
        max_end_sec: Optional[float] = None,
    ) -> tuple[str, list[AsrWord]]:
        """단일 파형 구간에 Parakeet TDT를 실행하고 텍스트와 단어 타임스탬프를 반환합니다."""
        txt, words, _has_skip = ParakeetOnnxAsrAdapter._run_recognize_tokens_with_diag(
            model,
            audio,
            offset_sec=offset_sec,
            min_start_sec=min_start_sec,
            max_end_sec=max_end_sec,
        )
        return txt, words

    @staticmethod
    def _merge_words_with_overlap(
        base_words: list[AsrWord],
        extra_words: list[AsrWord],
        *,
        overlap_margin_sec: float = 0.04,
    ) -> list[AsrWord]:
        """중첩 구간에서 이어 붙인 단어 목록의 직전 1~3단어 중복을 제거한 새 단어만 반환합니다."""
        if not extra_words:
            return []
        if not base_words:
            return list(extra_words)
        last_end = float(base_words[-1].end_sec)
        fresh = [w for w in extra_words if float(w.start_sec) >= last_end - overlap_margin_sec]
        if not fresh:
            return []
        prev_tail_low = [w.text.strip(".,!?;:\"' ").lower() for w in base_words[-3:]]
        drop = 0
        for k in range(min(3, len(fresh)), 0, -1):
            head_low = [w.text.strip(".,!?;:\"' ").lower() for w in fresh[:k]]
            if prev_tail_low[-k:] == head_low:
                drop = k
                break
        return fresh[drop:]

    def _recognize_with_pad_retry(
        self,
        model: Any,
        audio: np.ndarray,
        *,
        start_sec: float,
        min_start_sec: float,
        max_end_sec: float,
        pad_secs: tuple[float, ...] = (0.10, 0.20),
    ) -> tuple[str, list[AsrWord]]:
        """양측 무음 패딩으로 TDT INT8 프레임 정렬 붕괴(전구간 blank 출력)를 우회해 재인식합니다."""
        for pad_sec in pad_secs:
            pad_n = int(round(pad_sec * _SAMPLE_RATE))
            if pad_n <= 0:
                continue
            padded = np.pad(audio, (pad_n, pad_n), mode="constant")
            txt, words = self._run_recognize_tokens(
                model,
                padded,
                offset_sec=start_sec - pad_sec,
                min_start_sec=min_start_sec,
                max_end_sec=max_end_sec,
            )
            if words or txt:
                return txt, words
        return "", []

    def _recover_empty_window(
        self,
        model: Any,
        window: Any,
    ) -> tuple[str, list[AsrWord]]:
        """활성 음성이 존재하는 VAD 윈도우에서 Parakeet TDT가 빈 출력을 낼 때 단계적으로 복구합니다."""
        win_samples = len(window.audio)
        win_dur = win_samples / float(_SAMPLE_RATE)
        if win_dur < 0.45 or not self._has_active_speech_energy(window.audio, min_active_sec=0.22):
            return "", []

        win_start = float(window.start_sec)
        win_end = float(window.end_sec)

        # 1단계: 청크 시작/분할 경계에서 TDT INT8 인코더가 전 프레임 <blank>로 붕괴하는 경우 양측 무음 패딩 재시도
        pad_txt, pad_words = self._recognize_with_pad_retry(
            model,
            window.audio,
            start_sec=win_start,
            min_start_sec=win_start,
            max_end_sec=win_end,
            pad_secs=(0.10, 0.20),
        )
        if pad_words or pad_txt:
            logger.debug(
                "Parakeet TDT 빈 출력 무음 패딩 복구(win=%.2f~%.2f, words=%d)",
                win_start,
                win_end,
                len(pad_words),
            )
            return pad_txt, pad_words

        # 2단계: 선두 무음/호흡 구간(>=0.18s) 제거 후 재인식
        hop = int(0.02 * _SAMPLE_RATE)
        peak = float(np.max(np.abs(window.audio))) if win_samples else 0.0
        if peak >= 0.02:
            first_active_sample = 0
            for pos in range(0, max(1, win_samples - hop), hop):
                if float(np.sqrt(np.mean(np.square(window.audio[pos : pos + hop])))) >= max(0.008, peak * 0.08):
                    first_active_sample = max(0, pos - int(0.06 * _SAMPLE_RATE))
                    break
            if first_active_sample >= int(0.18 * _SAMPLE_RATE) and self._has_active_speech_energy(
                window.audio[first_active_sample:]
            ):
                sub_offset = win_start + (first_active_sample / float(_SAMPLE_RATE))
                sub_txt, sub_words = self._run_recognize_tokens(
                    model,
                    window.audio[first_active_sample:],
                    offset_sec=sub_offset,
                    min_start_sec=win_start,
                    max_end_sec=win_end,
                )
                if not sub_words and not sub_txt:
                    sub_txt, sub_words = self._recognize_with_pad_retry(
                        model,
                        window.audio[first_active_sample:],
                        start_sec=sub_offset,
                        min_start_sec=win_start,
                        max_end_sec=win_end,
                        pad_secs=(0.10,),
                    )
                if sub_words or sub_txt:
                    return sub_txt, sub_words

        # 3단계: 장시간 윈도우(>=2.4s) 최후 폴백 — 0.30s 중첩 절반 분할 후 각각 패딩 디코딩
        if win_dur >= 2.4:
            mid = win_samples // 2
            ov = int(0.30 * _SAMPLE_RATE)
            left_audio = window.audio[: min(win_samples, mid + ov)]
            right_start = max(0, mid - ov)
            right_audio = window.audio[right_start:]
            right_offset = win_start + (right_start / float(_SAMPLE_RATE))

            merged_words: list[AsrWord] = []
            text_parts: list[str] = []
            if self._has_active_speech_energy(left_audio, min_active_sec=0.20):
                l_txt, l_words = self._recognize_with_pad_retry(
                    model,
                    left_audio,
                    start_sec=win_start,
                    min_start_sec=win_start,
                    max_end_sec=win_end,
                    pad_secs=(0.10, 0.20),
                )
                if l_words:
                    merged_words.extend(l_words)
                if l_txt:
                    text_parts.append(l_txt)
            if self._has_active_speech_energy(right_audio, min_active_sec=0.20):
                r_txt, r_words = self._recognize_with_pad_retry(
                    model,
                    right_audio,
                    start_sec=right_offset,
                    min_start_sec=win_start,
                    max_end_sec=win_end,
                    pad_secs=(0.10, 0.20),
                )
                if r_words:
                    added = self._merge_words_with_overlap(merged_words, r_words, overlap_margin_sec=0.15)
                    merged_words.extend(added)
                if r_txt and (not merged_words or not text_parts):
                    text_parts.append(r_txt)
            if merged_words:
                joined = " ".join(w.text.strip() for w in merged_words if w.text.strip()).strip()
                return joined or " ".join(text_parts).strip(), merged_words
            if text_parts:
                return " ".join(text_parts).strip(), []

        return "", []

    def _recognize_window_with_recovery(
        self,
        model: Any,
        window: Any,
    ) -> tuple[str, list[AsrWord]]:
        """Parakeet TDT가 VAD 윈도우 끝 발화를 조기 종료하거나 빈 출력·서브워드 붕괴를 낼 때 잔여 구간을 복구합니다."""
        raw_text, words, has_skip_gap = self._run_recognize_tokens_with_diag(
            model,
            window.audio,
            offset_sec=window.start_sec,
            max_end_sec=window.end_sec,
        )

        # Case A-2: 단어 중간 프레임 스킵('blocporter' 등) 감지 시 대칭 무음 패딩 재인식으로 온전한 단어 복구
        if words and has_skip_gap:
            for pad_sec in (0.15, 0.25):
                pad_n = int(round(pad_sec * _SAMPLE_RATE))
                if pad_n <= 0:
                    continue
                padded = np.pad(window.audio, (pad_n, pad_n), mode="constant")
                p_txt, p_words, p_skip = self._run_recognize_tokens_with_diag(
                    model,
                    padded,
                    offset_sec=float(window.start_sec) - pad_sec,
                    min_start_sec=float(window.start_sec),
                    max_end_sec=float(window.end_sec),
                )
                if p_words and (not p_skip) and len(p_words) >= len(words):
                    raw_text, words = p_txt, p_words
                    break

        win_samples = len(window.audio)

        # Case A: 활성 음성 구간에서 전체 윈도우가 통째 빈 문자열('')로 떨어진 경우 단계별 복구
        if not words and not raw_text:
            raw_text, words = self._recover_empty_window(model, window)

        # Case B: 앞부분만 디코딩하고 1.15초 이상 발화 꼬리를 남긴 조기 종료(예: 20.88s 이후 4.7s 누락) 복구
        for _ in range(2):
            if not words:
                break
            last_end = float(words[-1].end_sec)
            remaining = float(window.end_sec) - last_end
            if remaining < 1.15:
                break
            tail_rel_sec = max(0.0, (last_end - float(window.start_sec)) - 0.08)
            tail_start_sample = int(tail_rel_sec * _SAMPLE_RATE)
            if tail_start_sample <= 0 or tail_start_sample >= win_samples:
                break
            tail_audio = window.audio[tail_start_sample:]
            if not self._has_active_speech_energy(tail_audio, min_active_sec=0.30):
                break
            tail_offset = float(window.start_sec) + (tail_start_sample / float(_SAMPLE_RATE))
            tail_txt, tail_words = self._run_recognize_tokens(
                model,
                tail_audio,
                offset_sec=tail_offset,
                max_end_sec=window.end_sec,
            )
            if not tail_words and not tail_txt:
                tail_txt, tail_words = self._recognize_with_pad_retry(
                    model,
                    tail_audio,
                    start_sec=tail_offset,
                    min_start_sec=tail_offset,
                    max_end_sec=float(window.end_sec),
                    pad_secs=(0.10,),
                )
            if not tail_words:
                break
            added = self._merge_words_with_overlap(words, tail_words, overlap_margin_sec=0.04)
            if not added:
                break
            words.extend(added)
            if tail_txt:
                raw_text = f"{raw_text} {tail_txt}".strip() if raw_text else tail_txt

        if words:
            trimmed_words = self._strip_tdt_silence_burst_tail(words, window)
            if len(trimmed_words) < len(words):
                words = trimmed_words
                raw_text = " ".join(w.text.strip() for w in words if w.text.strip()).strip()

        return raw_text, words

    def unload(self) -> None:
        with self._lock:
            if self._model is not None:
                self._model = None
                self._loaded_model_name = None
                gc.collect()
