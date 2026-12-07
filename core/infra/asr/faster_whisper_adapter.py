"""faster-whisper + Silero VAD 기반 GPU 가속 음성 인식 어댑터.

WhisperJAV 연구에서 입증된 비언어적 발성/배경음 환각 억제 파라미터
(엄격한 Silero VAD, condition_on_previous_text=False, repetition_penalty,
hallucination_silence_threshold)를 프리셋 형태로 지원하며,
RTX 4080 CUDA float16 가속으로 초고속 스트리밍 인식을 제공합니다.
"""

from __future__ import annotations

import math
import re
import threading
import wave
from pathlib import Path
from typing import Callable, Iterator, Optional

import numpy as np

from config import ASR_PRESETS
from core.domain.interfaces import AsrEngineInterface
from core.domain.models import AsrSegment, AsrWord, PipelineOptions
from core.infra.asr.vad_segmenter import (
    compute_chunk_speech_profile,
    default_max_chars_for_lang,
    split_words_to_cues,
    tighten_segment_to_active_speech,
)
from core.infra.subtitle.postprocessor import is_hallucinated_text
from core.infra.translation.language_profiles import infer_segment_source_lang
from core.logger import get_logger
from core.runtime_env import (
    bootstrap_cuda_dlls,
    get_gpu_status,
    release_cuda_memory,
    select_device,
)


logger = get_logger("substream.asr.faster_whisper")

# Whisper(CTranslate2 / faster-whisper) Tokenizer._LANGUAGE_CODES 규격에 맞춘
# 표준 ISO 639-1/2 -> Whisper 토크나이저 코드 매핑 테이블.
# 예: Whisper는 자바어를 ISO 표준 'jv'가 아닌 구 코드 'jw'로만 허용합니다.
_WHISPER_LANG_CODE_ALIASES: dict[str, str] = {
    "jv": "jw",
    "iw": "he",
    "in": "id",
    "fil": "tl",
    "nb": "no",
    "nob": "no",
    "cmn": "zh",
    "wuu": "zh",
    "jp": "ja",
    "jpn": "ja",
    "kor": "ko",
    "eng": "en",
    "zho": "zh",
    "chi": "zh",
}

_FALLBACK_WHISPER_LANGUAGE_CODES: frozenset[str] = frozenset({
    "af", "am", "ar", "as", "az", "ba", "be", "bg", "bn", "bo", "br", "bs",
    "ca", "cs", "cy", "da", "de", "el", "en", "es", "et", "eu", "fa", "fi",
    "fo", "fr", "gl", "gu", "ha", "haw", "he", "hi", "hr", "ht", "hu", "hy",
    "id", "is", "it", "ja", "jw", "ka", "kk", "km", "kn", "ko", "la", "lb",
    "ln", "lo", "lt", "lv", "mg", "mi", "mk", "ml", "mn", "mr", "ms", "mt",
    "my", "ne", "nl", "nn", "no", "oc", "pa", "pl", "ps", "pt", "ro", "ru",
    "sa", "sd", "si", "sk", "sl", "sn", "so", "sq", "sr", "su", "sv", "sw",
    "ta", "te", "tg", "th", "tk", "tl", "tr", "tt", "uk", "ur", "uz", "vi",
    "yi", "yo", "zh", "yue",
})


def _get_whisper_supported_languages() -> frozenset[str]:
    """설치된 faster-whisper Tokenizer의 허용 언어 코드 집합을 반환합니다."""
    try:
        from faster_whisper.tokenizer import _LANGUAGE_CODES

        if _LANGUAGE_CODES:
            return frozenset(_LANGUAGE_CODES)
    except Exception:
        pass
    return _FALLBACK_WHISPER_LANGUAGE_CODES


def resolve_whisper_language_code(lang: Optional[str]) -> Optional[str]:
    """외부/LID 언어 코드를 faster-whisper Tokenizer가 허용하는 코드로 변환합니다.

    - `'auto'`, `'mixed'`, 빈 문자열 등 미지정·혼용 값은 `None`(자체 자동 감지)을 반환합니다.
    - `'jv'` → `'jw'` 등 Whisper 전용 별칭을 변환합니다.
    - Whisper가 지원하지 않는 언어 코드(예: VoxLingua107 전용 `'ab'`, `'ceb'` 등)는
      Tokenizer ValueError 크래시를 막기 위해 경고 후 `None`(자동 감지)으로 폴백합니다.
    """
    raw = str(lang or "").strip().lower().replace("_", "-")
    if not raw or raw in ("auto", "mixed", "und", "unknown", "none", "null", "zxx", "mul"):
        return None
    supported = _get_whisper_supported_languages()
    if raw in supported:
        return raw
    base = raw.split("-", 1)[0].strip()
    mapped = _WHISPER_LANG_CODE_ALIASES.get(base, base)
    if mapped in supported:
        return mapped
    logger.warning(
        "faster-whisper 미지원 언어 코드 '%s' → Whisper 자동 감지(auto) 폴백",
        lang,
    )
    return None


def is_cuda_runtime_error(exc: BaseException) -> bool:
    """CUDA OOM·컨텍스트 손상(cudaErrorInvalidDevice 등) 예외 여부를 판별합니다."""
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "cuda",
            "out of memory",
            "cublas",
            "cudnn",
            "invalid device",
            "parallel_for",
        )
    )


class FasterWhisperAsrAdapter(AsrEngineInterface):
    """CTranslate2 기반 faster-whisper 스트리밍 ASR 어댑터."""

    engine_id = "faster_whisper"

    def __init__(self, models_cache_dir: Optional[Path] = None) -> None:
        self._models_cache_dir = models_cache_dir
        self._model = None
        self._batched_pipeline = None
        self._loaded_key: Optional[tuple[str, str, str]] = None
        self._lock = threading.RLock()

    def _get_or_load_model(self, model_name: str, device: str, compute_type: str):
        bootstrap_cuda_dlls()
        resolved_device = select_device(device)
        resolved_compute = compute_type if resolved_device == "cuda" else "int8"
        key = (model_name, resolved_device, resolved_compute)

        if self._model is not None and self._loaded_key == key:
            return self._model

        self.unload()
        from faster_whisper import WhisperModel

        download_root = str(self._models_cache_dir) if self._models_cache_dir else None
        logger.info(
            "faster-whisper 모델 로드 중: model=%s, device=%s, compute_type=%s",
            model_name,
            resolved_device,
            resolved_compute,
        )
        self._model = WhisperModel(
            model_name,
            device=resolved_device,
            compute_type=resolved_compute,
            download_root=download_root,
        )
        self._batched_pipeline = None
        self._loaded_key = key
        return self._model

    def _get_batched_pipeline(self, model: object):
        if self._batched_pipeline is not None:
            return self._batched_pipeline
        from faster_whisper import BatchedInferencePipeline

        self._batched_pipeline = BatchedInferencePipeline(model=model)
        return self._batched_pipeline

    def transcribe_stream(
        self,
        audio_path: Path,
        options: PipelineOptions,
        *,
        on_detected_language: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        on_model_ready: Optional[Callable[[], None]] = None,
    ) -> Iterator[AsrSegment]:
        preset = ASR_PRESETS.get(options.asr_preset, ASR_PRESETS["accurate_v3"])
        model_name = options.asr_model or preset["model"]

        with self._lock:
            from core.infra.asr.language_detector import (
                MIN_LANG_LOCK_CONFIDENCE,
                MIN_RARE_LANG_LOCK_CONFIDENCE,
                RARE_HALLUCINATED_LANGS,
                normalize_detected_lang_code,
            )

            model = self._get_or_load_model(model_name, options.device, options.compute_type)
            if on_model_ready is not None:
                on_model_ready()

            is_mixed_source = str(getattr(options, "source_lang", "") or "").strip().lower() == "mixed"
            requested_lang_norm = normalize_detected_lang_code(options.source_lang)
            lang_arg = resolve_whisper_language_code(options.source_lang)
            vad_params = dict(preset.get("vad_parameters", {}))

            # Distil-Large-v3 includes valid alignment heads (verified with the
            # installed CUDA runtime). Keep only Kotoba's native-aligner guard.
            use_word_ts = "kotoba" not in model_name.lower() and bool(preset.get("word_timestamps", False))
            halluc_thresh = None if not use_word_ts else preset.get("hallucination_silence_threshold")
            initial_prompt = self._build_asr_initial_prompt(options)
            hotwords = self._build_asr_hotwords(options)

            transcribe_kwargs: dict[str, Any] = {
                "language": lang_arg,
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
                "hallucination_silence_threshold": halluc_thresh,
                "word_timestamps": use_word_ts,
                "without_timestamps": False,
            }
            if initial_prompt:
                transcribe_kwargs["initial_prompt"] = initial_prompt
            if hotwords:
                transcribe_kwargs["hotwords"] = hotwords

            audio_input = self._load_audio_input(audio_path)
            req_batch = max(1, int(getattr(options, "asr_batch_size", 1) or 1))
            if self._loaded_key is not None and self._loaded_key[1] == "cuda" and req_batch > 1:
                gpu = get_gpu_status(refresh=False)
                if gpu.total_vram_mb > 0:
                    if gpu.free_vram_mb < 1600:
                        req_batch = 1
                    elif gpu.free_vram_mb < 3200:
                        req_batch = min(req_batch, 2)

            can_batched = (
                req_batch > 1
                and hasattr(model, "feature_extractor")
                and (self._loaded_key is None or self._loaded_key[1] == "cuda")
            )

            probed_lang: Optional[str] = None
            probed_prob: float = 0.0

            speech_profile = (
                compute_chunk_speech_profile(audio_input, 16000)
                if isinstance(audio_input, np.ndarray) and audio_input.size > 0
                else None
            )

            def _tighten_seg(
                seg_start: float,
                seg_end: float,
                seg_text: str,
                seg_words: list[AsrWord],
            ) -> tuple[float, float, list[AsrWord]]:
                if speech_profile is None:
                    return seg_start, seg_end, seg_words
                return tighten_segment_to_active_speech(
                    seg_start,
                    seg_end,
                    text=seg_text,
                    rms_env=speech_profile.rms_env,
                    hop_sec=speech_profile.hop_sec,
                    noise_floor=speech_profile.noise_floor,
                    vad_probs=speech_profile.vad_probs,
                    vad_hop_sec=speech_profile.vad_hop_sec,
                    words=seg_words,
                )

            def run_pass(curr_model: object, *, use_batched: bool) -> Iterator[AsrSegment]:
                nonlocal probed_lang, probed_prob
                effective_kwargs = dict(transcribe_kwargs)
                # BatchedInferencePipeline은 이미 VAD 청크(<=15s)로 분리한 뒤 DTW 단어 정렬을 수행하므로
                # 네이티브 기본값(without_timestamps=True)을 유지해야 청크 중간 조기 타임스탬프 종결로 인한
                # 후속 대사 통째 누락을 방지할 수 있습니다.
                effective_kwargs["without_timestamps"] = bool(use_batched)
                if effective_kwargs.get("language") is None:
                    if is_mixed_source:
                        # 다국어 혼용 모드에서는 단일 언어 VAD 잠금으로 타 언어 발화가 뭉개지지 않도록 None 유지
                        effective_kwargs["language"] = None
                    elif probed_lang:
                        effective_kwargs["language"] = resolve_whisper_language_code(probed_lang)
                    elif "distil" in model_name.lower():
                        effective_kwargs["language"] = "en"
                        probed_lang = "en"
                        probed_prob = 1.0
                    else:
                        v_lang, v_prob = self._detect_language_with_vad(curr_model, audio_input, vad_params)
                        v_norm = normalize_detected_lang_code(v_lang)
                        min_req = (
                            MIN_RARE_LANG_LOCK_CONFIDENCE
                            if v_norm in RARE_HALLUCINATED_LANGS
                            else MIN_LANG_LOCK_CONFIDENCE
                        )
                        if v_norm and v_prob >= min_req:
                            whisper_lang = resolve_whisper_language_code(v_norm)
                            if whisper_lang:
                                effective_kwargs["language"] = whisper_lang
                                probed_lang = v_norm
                                probed_prob = v_prob

                effective_kwargs["language"] = resolve_whisper_language_code(effective_kwargs.get("language"))

                if use_batched:
                    batched = self._get_batched_pipeline(curr_model)
                    segments_iter, info = batched.transcribe(
                        audio_input,
                        batch_size=min(8, req_batch),
                        # 30s 배치 병합 시 DTW가 무음 배경음 앞쪽에 단어를 끌어다 붙이는 현상을 줄이기 위해 15s 사용
                        chunk_length=15,
                        **effective_kwargs,
                    )
                else:
                    segments_iter, info = curr_model.transcribe(audio_input, **effective_kwargs)

                raw_info_lang = getattr(info, "language", None)
                norm_info_lang = normalize_detected_lang_code(raw_info_lang) if raw_info_lang else ""
                detected_lang = (
                    "mixed"
                    if is_mixed_source
                    else (probed_lang or norm_info_lang or requested_lang_norm or "ja")
                )
                lang_prob = (
                    1.0
                    if is_mixed_source
                    else (probed_prob if probed_lang else float(getattr(info, "language_probability", 0.0) or 0.0))
                )
                if on_detected_language is not None:
                    on_detected_language(detected_lang, lang_prob)

                idx = 1
                last_emitted_end = 0.0
                total_input_sec = (audio_input.size / 16000.0) if isinstance(audio_input, np.ndarray) else 0.0

                def _yield_batched_gap_rescue(gap_start: float, gap_end: float) -> Iterator[AsrSegment]:
                    """BatchedInferencePipeline이 건너뛴 유성 구간(>=1.5s)만 단일 스트림으로 초경량 복구합니다."""
                    if (
                        not isinstance(audio_input, np.ndarray)
                        or audio_input.size == 0
                        or speech_profile is None
                        or speech_profile.vad_probs.size == 0
                        or (cancel_check is not None and cancel_check())
                    ):
                        return
                    total_sec = audio_input.size / 16000.0
                    g0 = max(0.0, float(gap_start))
                    g1 = min(total_sec, float(gap_end))
                    if g1 - g0 < 1.15:
                        return
                    vhop = float(getattr(speech_profile, "vad_hop_sec", 0.032) or 0.032)
                    ehop = float(getattr(speech_profile, "hop_sec", 0.01) or 0.01)
                    i0 = max(0, int(round(g0 / vhop)))
                    i1 = min(speech_profile.vad_probs.size, int(round(g1 / vhop)))
                    if i1 <= i0:
                        return
                    voiced_mask = speech_profile.vad_probs[i0:i1] >= 0.42
                    if float(np.count_nonzero(voiced_mask)) * vhop < 0.85:
                        return
                    e0 = max(0, int(round(g0 / ehop)))
                    e1 = min(speech_profile.rms_env.size, int(round(g1 / ehop)))
                    mean_rms = float(np.mean(speech_profile.rms_env[e0:e1])) if e1 > e0 else 0.0
                    if mean_rms < max(0.010, float(speech_profile.noise_floor) * 2.5):
                        return
                    nz = np.flatnonzero(voiced_mask)
                    sub_s = max(g0, (i0 + int(nz[0])) * vhop - 0.18)
                    sub_e = min(g1, (i0 + int(nz[-1]) + 1) * vhop + 0.18)
                    if sub_e - sub_s < 1.05:
                        return
                    slice_arr = audio_input[int(round(sub_s * 16000)) : int(round(sub_e * 16000))]
                    if slice_arr.size < int(1.0 * 16000):
                        return
                    gap_kwargs: dict[str, Any] = {
                        "language": effective_kwargs.get("language"),
                        "beam_size": min(3, int(effective_kwargs.get("beam_size", 5) or 3)),
                        "vad_filter": False,
                        "word_timestamps": use_word_ts,
                        "without_timestamps": False,
                        "condition_on_previous_text": False,
                        "no_speech_threshold": 0.75,
                        "compression_ratio_threshold": float(effective_kwargs.get("compression_ratio_threshold", 2.0) or 2.0),
                        "log_prob_threshold": float(effective_kwargs.get("log_prob_threshold", -1.0) or -1.0),
                    }
                    if initial_prompt:
                        gap_kwargs["initial_prompt"] = initial_prompt
                    try:
                        rescued_iter, _ = curr_model.transcribe(slice_arr, **gap_kwargs)
                    except Exception as exc:
                        logger.debug("배치 유성 공백 복구 생략(%.2f~%.2fs): %s", sub_s, sub_e, exc)
                        return
                    nonlocal idx
                    for rseg in rescued_iter:
                        if cancel_check is not None and cancel_check():
                            break
                        rtxt = (rseg.text or "").replace("\ufffd", "").strip()
                        if not rtxt or (options.enable_hallucination_filter and is_hallucinated_text(rtxt)):
                            continue
                        rs = sub_s + float(rseg.start)
                        re_t = sub_s + float(rseg.end)
                        if re_t <= g0 - 0.10 or rs >= g1 + 0.10:
                            continue
                        rwords = [
                            AsrWord(
                                text=w.text,
                                start_sec=sub_s + float(w.start_sec),
                                end_sec=sub_s + float(w.end_sec),
                                probability=w.probability,
                            )
                            for w in self._aligned_words(getattr(rseg, "words", None) or [])
                        ]
                        t_s, t_e, t_w = _tighten_seg(max(sub_s, rs), min(sub_e, re_t), rtxt, rwords)
                        r_lang = (
                            infer_segment_source_lang(
                                rtxt, segment_lang=norm_info_lang, chunk_source_lang="mixed", default=detected_lang
                            )
                            if is_mixed_source
                            else detected_lang
                        )
                        yield AsrSegment(
                            index=idx,
                            start_sec=t_s,
                            end_sec=t_e,
                            text=rtxt,
                            language=r_lang,
                            avg_logprob=getattr(rseg, "avg_logprob", None),
                            no_speech_prob=getattr(rseg, "no_speech_prob", None),
                            words=t_w,
                            speech_onset_sec=t_s,
                        )
                        idx += 1
                for seg in segments_iter:
                    if cancel_check is not None and cancel_check():
                        logger.info("사용자 요청으로 ASR 스트림이 중단되었습니다.")
                        break
                    text = (seg.text or "").replace("\ufffd", "").strip()
                    if not text:
                        continue
                    if options.enable_hallucination_filter and is_hallucinated_text(text):
                        continue

                    seg_start_est = float(seg.start)
                    if use_batched and seg_start_est - last_emitted_end >= 1.35:
                        for rec_seg in _yield_batched_gap_rescue(last_emitted_end + 0.14, seg_start_est - 0.12):
                            last_emitted_end = max(last_emitted_end, float(rec_seg.end_sec))
                            yield rec_seg

                    seg_lang = (
                        infer_segment_source_lang(
                            text,
                            segment_lang=norm_info_lang,
                            chunk_source_lang="mixed",
                            default=norm_info_lang or "mixed",
                        )
                        if is_mixed_source
                        else detected_lang
                    )
                    base_max_chars = default_max_chars_for_lang(seg_lang)
                    is_dense_cjk = str(seg_lang or "").split("-")[0].lower() in ("ja", "zh", "yue")
                    seg_max_chars = max(base_max_chars, 52 if is_dense_cjk else 124)

                    sub_chunks = (
                        self._split_segment_by_words(
                            seg,
                            max_dur=6.2,
                            pause_gap=0.38,
                            max_chars=seg_max_chars,
                            lang=seg_lang,
                        )
                        if use_word_ts
                        else None
                    )
                    if not sub_chunks:
                        aligned = self._aligned_words(getattr(seg, "words", None) or [])
                        t_start, t_end, t_words = _tighten_seg(
                            aligned[0].start_sec if aligned else float(seg.start),
                            aligned[-1].end_sec if aligned else float(seg.end),
                            text,
                            aligned,
                        )
                        yield AsrSegment(
                            index=idx,
                            start_sec=t_start,
                            end_sec=t_end,
                            text=text,
                            language=seg_lang,
                            avg_logprob=getattr(seg, "avg_logprob", None),
                            no_speech_prob=getattr(seg, "no_speech_prob", None),
                            words=t_words,
                            speech_onset_sec=t_start,
                        )
                        last_emitted_end = max(last_emitted_end, float(t_end))
                        idx += 1
                        continue

                    for sub_start, sub_end, sub_text, sub_lp, sub_words in sub_chunks:
                        t_start, t_end, t_words = _tighten_seg(
                            sub_start,
                            sub_end,
                            sub_text,
                            sub_words,
                        )
                        sub_seg_lang = (
                            infer_segment_source_lang(
                                sub_text,
                                segment_lang=norm_info_lang,
                                chunk_source_lang="mixed",
                                default=seg_lang,
                            )
                            if is_mixed_source
                            else detected_lang
                        )
                        yield AsrSegment(
                            index=idx,
                            start_sec=t_start,
                            end_sec=t_end,
                            text=sub_text,
                            language=sub_seg_lang,
                            avg_logprob=sub_lp,
                            no_speech_prob=getattr(seg, "no_speech_prob", None),
                            words=t_words,
                            speech_onset_sec=t_start,
                        )
                        last_emitted_end = max(last_emitted_end, float(t_end))
                        idx += 1

                if use_batched and total_input_sec - last_emitted_end >= 1.35:
                    for rec_seg in _yield_batched_gap_rescue(last_emitted_end + 0.14, total_input_sec - 0.08):
                        last_emitted_end = max(last_emitted_end, float(rec_seg.end_sec))
                        yield rec_seg

            yielded_any = False
            try:
                for out_seg in run_pass(model, use_batched=can_batched):
                    yielded_any = True
                    yield out_seg
            except Exception as exc:
                is_cuda_err = is_cuda_runtime_error(exc)
                if is_cuda_err:
                    # CUDA OOM/컨텍스트 오류 발생 시 손상된 모델 캐시를 즉시 폐기해 이후 cudaErrorInvalidDevice 연쇄 실패 차단
                    self.unload()
                if can_batched and not yielded_any:
                    logger.warning("BatchedInferencePipeline 실패 -> 모델 재초기화 후 단일 스트림 폴백 (%s)", exc)
                    release_cuda_memory()
                    fresh_model = self._get_or_load_model(model_name, options.device, options.compute_type)
                    try:
                        for out_seg in run_pass(fresh_model, use_batched=False):
                            yield out_seg
                    except Exception as retry_exc:
                        if is_cuda_runtime_error(retry_exc):
                            self.unload()
                        raise
                else:
                    raise

    @staticmethod
    def _detect_language_with_vad(
        model: object,
        audio_input: object,
        vad_params: dict[str, Any],
        *,
        sample_rate: int = 16000,
        max_scan_sec: float = 240.0,
        max_speech_sec: float = 30.0,
    ) -> tuple[Optional[str], float]:
        """무음·BGM 인트로를 Silero VAD로 점진 탐색해 건너뛴 뒤 순수 음성 구간만으로 언어를 판별합니다."""
        detect_fn = getattr(model, "detect_language", None)
        if not callable(detect_fn):
            return None, 0.0

        try:
            import numpy as np
        except Exception:
            return None, 0.0

        if not isinstance(audio_input, np.ndarray) or audio_input.size < int(sample_rate * 0.5):
            return None, 0.0

        window_samples = int(sample_rate * 60.0)
        max_scan_samples = min(int(audio_input.size), int(sample_rate * max_scan_sec))
        target_samples = int(sample_rate * max_speech_sec)
        min_speech_samples = int(sample_rate * 1.2)
        speech_clip: Optional[np.ndarray] = None
        vad_ran = False
        try:
            from faster_whisper.vad import VadOptions, collect_chunks, get_speech_timestamps

            vad_opts = VadOptions(
                threshold=float(vad_params.get("threshold", 0.35)),
                min_speech_duration_ms=int(vad_params.get("min_speech_duration_ms", 150)),
                min_silence_duration_ms=int(vad_params.get("min_silence_duration_ms", 250)),
            )
            offset = 0
            while offset < max_scan_samples:
                end_offset = min(max_scan_samples, offset + window_samples)
                probe_audio = audio_input[offset:end_offset]
                if probe_audio.size < min_speech_samples:
                    break
                timestamps = get_speech_timestamps(probe_audio, vad_opts, sampling_rate=sample_rate)
                vad_ran = True
                if timestamps:
                    # 첫 발화 시작점부터 최대 60초를 다시 잘라 발화 경계 잘림 방지
                    first_start = max(0, int(timestamps[0].get("start", 0)) - int(sample_rate * 0.2))
                    base_idx = offset + first_start
                    span_audio = audio_input[base_idx : min(int(audio_input.size), base_idx + window_samples)]
                    span_ts = (
                        get_speech_timestamps(span_audio, vad_opts, sampling_rate=sample_rate)
                        if first_start > 0 and span_audio.size > probe_audio.size - first_start
                        else timestamps
                    )
                    src_for_collect = span_audio if span_ts is not timestamps else probe_audio
                    picked: list[dict[str, int]] = []
                    acc_samples = 0
                    for ts in span_ts:
                        picked.append(ts)
                        acc_samples += max(0, int(ts.get("end", 0)) - int(ts.get("start", 0)))
                        if acc_samples >= target_samples:
                            break
                    if acc_samples >= min_speech_samples and picked:
                        collected = collect_chunks(src_for_collect, picked, sampling_rate=sample_rate)
                        chunks = collected[0] if isinstance(collected, tuple) else collected
                        if isinstance(chunks, list):
                            valid_chunks = [c for c in chunks if isinstance(c, np.ndarray) and c.size > 0]
                            gathered = np.concatenate(valid_chunks) if valid_chunks else np.empty(0, dtype=np.float32)
                        else:
                            gathered = chunks
                        if isinstance(gathered, np.ndarray) and gathered.size >= sample_rate:
                            speech_clip = gathered
                            break
                offset = end_offset

            if vad_ran and speech_clip is None:
                return None, 0.0
        except Exception as exc:
            logger.debug("VAD 언어 프로브 추출 폴백(원본 구간 사용): %s", exc)
            speech_clip = audio_input[:min_scan_or_end] if (min_scan_or_end := min(int(audio_input.size), target_samples)) > 0 else None

        if speech_clip is None:
            fallback = audio_input[: min(int(audio_input.size), target_samples)]
            if fallback.size < sample_rate:
                return None, 0.0
            speech_clip = fallback

        try:
            res = detect_fn(speech_clip[:target_samples])
        except Exception as exc:
            logger.debug("model.detect_language 실행 실패 -> 내부 감지 폴백: %s", exc)
            return None, 0.0

        if isinstance(res, tuple) and len(res) >= 2 and res[0]:
            return str(res[0]), float(res[1] or 0.0)
        return None, 0.0

    @staticmethod
    def _build_asr_initial_prompt(options: PipelineOptions) -> Optional[str]:
        """명시적 프롬프트·용어집에서만 동음이의어·고유명사 오인식을 줄이는 짧은 Whisper 힌트를 생성합니다.

        주의: 임의의 영상 제목(특히 구두점·인용부호가 포함된 유튜브 제목)을 initial_prompt로 주입하면
        Whisper 디코더의 문맥·타임스탬프 예측이 오염되어 VAD 청크 경계 발화가 통째로 누락되거나
        앞단 어절이 잘릴 수 있으므로 제목 자동 주입은 수행하지 않습니다.
        """
        explicit = str(getattr(options, "asr_initial_prompt", "") or "").strip()
        if explicit:
            return explicit[:180]
        raw_glossary = str(getattr(options, "glossary", "") or "").strip()
        if not raw_glossary:
            return None
        terms: list[str] = []
        for row in raw_glossary.splitlines():
            clean = row.strip()
            if not clean or clean.startswith("#"):
                continue
            left = clean.split("=", 1)[0].strip() if "=" in clean else clean
            left = re.sub(r"\s*\([^)]*\)\s*$", "", left).strip()
            if left and left not in terms:
                terms.append(left)
            if len(terms) >= 8:
                break
        if not terms:
            return None
        return ", ".join(terms)[:160]

    @staticmethod
    def _build_asr_hotwords(options: PipelineOptions) -> Optional[str]:
        """타임스탬프·발화를 오염시키지 않는 디코더 빔 바이어싱용 순수 핫워드를 조합합니다."""
        candidates: list[str] = []
        seen_low: set[str] = set()

        def _add_term(raw: str) -> None:
            clean = re.sub(r"[\"'`“”‘’()\[\]{}<>!?.,:;~|\\/]+", " ", str(raw or ""))
            clean = re.sub(r"\s+", " ", clean).strip()
            if len(clean) < 2 or clean.isdigit():
                return
            low = clean.lower()
            if low in seen_low:
                return
            seen_low.add(low)
            candidates.append(clean[:36])

        raw_glossary = str(getattr(options, "glossary", "") or "").strip()
        for row in raw_glossary.splitlines():
            line = row.strip()
            if not line or line.startswith("#"):
                continue
            left = line.split("=", 1)[0].strip() if "=" in line else line
            left = re.sub(r"\s*\([^)]*\)\s*$", "", left).strip()
            _add_term(left)

        raw_hw = str(getattr(options, "asr_hotwords", "") or "").strip()
        if raw_hw:
            for item in raw_hw.split(","):
                _add_term(item)

        if not candidates:
            return None
        joined = ""
        picked: list[str] = []
        for term in candidates[:12]:
            cand = ", ".join([*picked, term]) if picked else term
            if len(cand) > 160:
                break
            picked.append(term)
            joined = cand
        return joined or None

    @staticmethod
    def _aligned_words(words: list[object], *, offset_sec: float = 0.0) -> list[AsrWord]:
        return [AsrWord(
            text=re.sub(r"^\s+\ufffd+", "", str(getattr(word, "word", "") or "")).replace("\ufffd", ""),
            start_sec=round(float(getattr(word, "start", 0.0)) + offset_sec, 3),
            end_sec=round(float(getattr(word, "end", 0.0)) + offset_sec, 3),
            probability=getattr(word, "probability", None),
        ) for word in words]

    @staticmethod
    def _split_segment_by_words(
        seg: object,
        *,
        max_dur: float = 5.5,
        pause_gap: float = 0.42,
        max_chars: int = 36,
        lang: Optional[str] = None,
    ) -> Optional[list[tuple[float, float, str, Optional[float], list[AsrWord]]]]:
        """단어 타임스탬프 기반으로 10초 이상 뭉친 다중 문장을 자연스러운 구절 단위로 분할합니다."""
        words = getattr(seg, "words", None) or []
        if len(words) < 2:
            return None

        raw_txt = str(getattr(seg, "text", "") or "")
        # 한글은 띄어쓰기 언어이므로 일본어/중국어(spaceless CJK)와 구분하여 힌트를 전달한다.
        if re.search(r"[\uac00-\ud7af]", raw_txt):
            lang_hint = "ko"
        elif re.search(r"[\u3040-\u30ff\u3400-\u9fff]", raw_txt):
            lang_hint = "ja"
        else:
            lang_hint = (lang or "en").strip().lower() or "en"
        cues = split_words_to_cues(
            words,
            lang=lang_hint,
            max_dur=max_dur,
            pause_gap=pause_gap,
            max_chars=max_chars,
        )
        if not cues:
            return None

        seg_lp = getattr(seg, "avg_logprob", None)
        out: list[tuple[float, float, str, Optional[float], list[AsrWord]]] = []
        for st, ed, chunk_text, avg_prob, w_list in cues:
            grp_lp = math.log(max(1e-6, avg_prob)) if (avg_prob is not None and any(w.probability > 0 for w in w_list)) else seg_lp
            out.append((st, ed, chunk_text, grp_lp, w_list))
        return out or None

    @staticmethod
    def _load_audio_input(audio_path: Path) -> np.ndarray | str:
        """16kHz 모노 16-bit PCM WAV를 float32 ndarray로 직접 디코딩해 PyAV 버전 충돌을 우회합니다."""
        if audio_path.suffix.lower() == ".wav":
            try:
                with wave.open(str(audio_path), "rb") as wf:
                    if (
                        wf.getnchannels() == 1
                        and wf.getsampwidth() == 2
                        and wf.getframerate() == 16000
                    ):
                        raw = wf.readframes(wf.getnframes())
                        return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            except Exception as exc:
                logger.warning("WAV 직접 로드 실패, 경로 폴백 사용: %s", exc)
        return str(audio_path)

    def unload(self) -> None:
        with self._lock:
            if self._model is not None or self._batched_pipeline is not None:
                self._batched_pipeline = None
                self._model = None
                self._loaded_key = None
                release_cuda_memory()
