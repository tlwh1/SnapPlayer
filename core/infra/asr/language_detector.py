"""초반 언어 자동 인지(유튜브 원어 트랙 + 무VRAM CPU ONNX LID) 및 ASR 모델 자동 라우팅 모듈.

무거운 GPU ASR 모델(Whisper Large-v3 등)을 먼저 올렸다가 내리는 모델 스왑 없이,
1) 유튜브 `.info.json`의 원어 자동생성자막(`*-orig`)·메타데이터(0ms)를 우선 판별하고,
2) 메타데이터가 없는 로컬 영상/무자막 영상은 Silero VAD 발화 구간(최대 12초)만 추출해
   CPU 전용 `VoxLingua107 ECAPA-TDNN ONNX` (~83MB, VRAM 0MB)로 언어를 판별한 뒤,
3) 확정 언어에 맞는 최적 단일 ASR 모델(영어·유럽어→Parakeet v3, 일본어/다국어→최적 Whisper)을
   처음부터 1회만 적재하도록 라우팅 결정을 반환합니다.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
import math
from pathlib import Path
import threading
from typing import Any, Callable, Optional

import numpy as np

from config import ASR_PRESETS, AppSettings, resolve_asr_backend
from core.infra.asr.parakeet_adapter import PARAKEET_SUPPORTED_LANGUAGES
from core.infra.asr.speech_profile import detect_speech_windows, load_wav_mono_16k
from core.logger import get_logger


logger = get_logger("substream.asr.language_detector")

DEFAULT_VOXLINGUA_ONNX_REPO = "christopherthompson81/voxlingua107-lid-onnx"
_VOXLINGUA_ONNX_FILE = "voxlingua107.onnx"
_VOXLINGUA_LANG_MAP_FILE = "lang_map.json"

ALLOWED_AUTO_SMART_JA_PRESETS: tuple[str, ...] = (
    "accurate_v3",
    "anime_whisper",
)

_LANG_CODE_ALIASES: dict[str, str] = {
    "iw": "he",
    "jw": "jv",
    "in": "id",
    "jp": "ja",
    "jpn": "ja",
    "eng": "en",
    "kor": "ko",
    "zho": "zh",
    "chi": "zh",
    "cmn": "zh",
    "yue": "zh",
    "fra": "fr",
    "fre": "fr",
    "deu": "de",
    "ger": "de",
    "spa": "es",
    "ita": "it",
    "por": "pt",
    "rus": "ru",
    "ukr": "uk",
    "nld": "nl",
    "dut": "nl",
    "pol": "pl",
    "swe": "sv",
    "fin": "fi",
    "dan": "da",
    "ces": "cs",
    "cze": "cs",
    "ell": "el",
    "gre": "el",
    "ron": "ro",
    "rum": "ro",
    "hun": "hu",
    "bul": "bg",
    "hrv": "hr",
    "slk": "sk",
    "slo": "sk",
    "slv": "sl",
    "lit": "lt",
    "lav": "lv",
    "est": "et",
    "mlt": "mt",
}

_INVALID_LANG_TOKENS = frozenset({"", "auto", "mixed", "und", "unknown", "none", "null", "zxx", "mul", "live_chat"})

# 무음·BGM·비명 등에서 Whisper/LID가 흔히 환각으로 내놓는 희귀/소수 언어 코드 집합 (SSOT)
RARE_HALLUCINATED_LANGS: frozenset[str] = frozenset({
    "ab", "cy", "nn", "la", "mi", "haw", "yi", "sn", "jw", "jv", "su", "mg",
    "sa", "bo", "fo", "lb", "oc", "br", "hy", "war", "mt", "gd",
    "ceb", "eo", "gn", "gv", "ia", "sco",
})

MIN_LANG_LOCK_CONFIDENCE: float = 0.65
MIN_AUDIO_OVERRIDE_CONFIDENCE: float = 0.82
MIN_RARE_LANG_LOCK_CONFIDENCE: float = 0.85
MIN_RARE_LANG_SPEECH_CHARS: int = 12
MIN_SPEECH_CHARS_FOR_VOTE: int = 2

_LOCALE_SUBTAGS: frozenset[str] = frozenset({
    "us", "gb", "uk", "au", "ca", "nz", "ie", "za", "ph", "sg", "in",
    "br", "mx", "ar", "cl", "co", "pe", "es", "419",
    "cn", "tw", "hk", "mo", "hans", "hant", "latn", "cyrl", "arab",
})


def is_youtube_auto_translated_track(lang_key: str, fmt_list: Any = None) -> bool:
    """유튜브 자막 트랙이 원어 트랙이 아닌 자동번역(`tlang=` 또는 `<orig>-<target>`) 트랙인지 판정합니다."""
    key_low = str(lang_key or "").strip().lower().replace("_", "-")
    if not key_low:
        return False
    if "orig" in key_low:
        return False
    if isinstance(fmt_list, list):
        for item in fmt_list:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip().lower()
            if url and ("tlang=" in url):
                return True
    if "-" in key_low:
        parts = [p for p in key_low.split("-") if p]
        if len(parts) >= 2:
            head, tail = parts[0], parts[1]
            if tail != head and tail not in _LOCALE_SUBTAGS:
                return True
    return False


def normalize_detected_lang_code(raw: Optional[str]) -> str:
    """다양한 언어 태그(`en-orig`, `zh-Hans`, `jpn` 등)를 ISO 639-1 기본 코드로 정규화합니다."""
    text = str(raw or "").strip().lower().replace("_", "-")
    if not text or text in _INVALID_LANG_TOKENS:
        return ""
    if text.endswith("-orig"):
        text = text[:-5]
    base = text.split("-", 1)[0].strip()
    if not base or base in _INVALID_LANG_TOKENS:
        return ""
    base = _LANG_CODE_ALIASES.get(base, base)
    if len(base) < 2 or len(base) > 3 or not base.isalpha():
        return ""
    return base


@dataclass(frozen=True)
class LanguageProbeResult:
    """ASR 로드 전 초반 언어 판별 결과."""

    language: str
    confidence: float
    source: str  # youtube_auto_caption | youtube_metadata | youtube_subtitle_track | audio_lid_onnx
    detail: str = ""


@dataclass(frozen=True)
class AsrRouteDecision:
    """확정 언어와 로컬 모델 설치 현황을 반영한 최종 ASR 라우팅 결정."""

    asr_backend: str
    asr_preset: str
    detected_language: str
    confidence: float
    source: str
    detail: str
    routed: bool
    preset_label: str = ""
    selected_audio_confidence: float = 0.0


def _preset_short_label(preset_id: str) -> str:
    preset = ASR_PRESETS.get(preset_id) or {}
    short = str(preset.get("short_label") or "").strip()
    if short:
        return short
    label = str(preset.get("label") or preset_id).strip()
    return label.split("(")[0].strip() or preset_id


def probe_language_from_youtube_info(
    info_json_path: Optional[Path],
    *,
    video_language_hint: str = "",
) -> Optional[LanguageProbeResult]:
    """유튜브 `.info.json`의 자동생성 원어 트랙(`*-orig` / non-`tlang=`) 및 메타데이터로 0ms 언어 판별을 수행합니다."""
    payload: dict[str, Any] = {}
    if info_json_path is not None and Path(info_json_path).is_file():
        try:
            loaded = json.loads(Path(info_json_path).read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, dict):
                payload = loaded
        except Exception as exc:
            logger.debug("유튜브 info.json 언어 메타 조회 생략 (%s): %s", info_json_path, exc)

    auto_caps = payload.get("automatic_captions")
    subtitles = payload.get("subtitles")

    # 1순위: 유튜브 ASR 자동생성 원어 트랙 (`*-orig`) — 단일 원어일 때 최우선 신뢰
    if isinstance(auto_caps, dict) and auto_caps:
        orig_langs: list[tuple[str, str]] = []
        seen_orig: set[str] = set()
        for raw_key, fmts in auto_caps.items():
            if not isinstance(fmts, list) or not fmts:
                continue
            key_str = str(raw_key or "").strip()
            if not key_str.lower().endswith("-orig"):
                continue
            base = normalize_detected_lang_code(key_str)
            if base and base not in seen_orig:
                seen_orig.add(base)
                orig_langs.append((base, key_str))
        if len(orig_langs) == 1:
            base, raw_key = orig_langs[0]
            return LanguageProbeResult(
                language=base,
                confidence=0.95,
                source="youtube_auto_caption",
                detail=f"유튜브 원어 자동자막({raw_key})",
            )

    # 2순위: yt-dlp 영상 언어 메타데이터 (`payload["language"]` 또는 resolved hint)
    raw_meta_lang = str(payload.get("language") or video_language_hint or "").strip()
    meta_base = normalize_detected_lang_code(raw_meta_lang)
    if meta_base:
        corroborated = False
        for track_map in (auto_caps, subtitles):
            if not isinstance(track_map, dict):
                continue
            for k, fmts in track_map.items():
                if not isinstance(fmts, list) or not fmts:
                    continue
                if is_youtube_auto_translated_track(str(k), fmts):
                    continue
                if normalize_detected_lang_code(str(k)) == meta_base:
                    corroborated = True
                    break
            if corroborated:
                break
        return LanguageProbeResult(
            language=meta_base,
            confidence=0.88 if corroborated else 0.78,
            source="youtube_metadata",
            detail=f"유튜브 언어 메타({raw_meta_lang})",
        )

    # 2.5순위: `-orig` 접미사나 `language` 메타는 없지만 `automatic_captions`에 자동번역(`tlang=`)이 아닌 단일 원본 트랙만 존재하는 경우
    if isinstance(auto_caps, dict) and auto_caps:
        raw_auto_orig: list[tuple[str, str]] = []
        seen_auto: set[str] = set()
        for raw_key, fmts in auto_caps.items():
            if not isinstance(fmts, list) or not fmts:
                continue
            key_str = str(raw_key or "").strip()
            if key_str.lower() == "live_chat" or is_youtube_auto_translated_track(key_str, fmts):
                continue
            base = normalize_detected_lang_code(key_str)
            if base and base not in seen_auto:
                seen_auto.add(base)
                raw_auto_orig.append((base, key_str))
        if len(raw_auto_orig) == 1:
            base, raw_key = raw_auto_orig[0]
            return LanguageProbeResult(
                language=base,
                confidence=0.90,
                source="youtube_auto_caption",
                detail=f"유튜브 원어 자동자막({raw_key})",
            )

    # 3순위: 수동 공식 자막 트랙이 자동번역을 제외하고 단일 원어만 존재하는 경우
    if isinstance(subtitles, dict) and subtitles:
        sub_langs: list[tuple[str, str]] = []
        seen_sub: set[str] = set()
        for raw_key, fmts in subtitles.items():
            if not isinstance(fmts, list) or not fmts:
                continue
            key_str = str(raw_key or "").strip()
            if key_str.lower() == "live_chat" or is_youtube_auto_translated_track(key_str, fmts):
                continue
            base = normalize_detected_lang_code(key_str)
            if base and base not in seen_sub:
                seen_sub.add(base)
                sub_langs.append((base, key_str))
        if len(sub_langs) == 1:
            base, raw_key = sub_langs[0]
            return LanguageProbeResult(
                language=base,
                confidence=0.76,
                source="youtube_subtitle_track",
                detail=f"유튜브 공식 자막 트랙({raw_key})",
            )

    return None


def _softmax(logits: np.ndarray) -> np.ndarray:
    arr = np.asarray(logits, dtype=np.float64).reshape(-1)
    if arr.size == 0:
        return arr
    shifted = arr - float(np.max(arr))
    exps = np.exp(shifted)
    total = float(np.sum(exps))
    if total <= 0.0 or not math.isfinite(total):
        return np.zeros_like(arr)
    return exps / total


class VoxLinguaOnnxLanguageDetector:
    """CPU ONNX Runtime 기반 무VRAM 초경량 음성 언어 판별기 (VoxLingua107 ECAPA-TDNN)."""

    def __init__(
        self,
        *,
        models_cache_dir: Optional[Path] = None,
        repo_id: str = DEFAULT_VOXLINGUA_ONNX_REPO,
        auto_download: bool = True,
        intra_op_threads: int = 4,
    ) -> None:
        self._models_cache_dir = models_cache_dir
        self._repo_id = (repo_id or DEFAULT_VOXLINGUA_ONNX_REPO).strip()
        self._auto_download = bool(auto_download)
        self._intra_op_threads = max(1, int(intra_op_threads))
        self._lock = threading.RLock()
        self._session: Any = None
        self._input_name: str = ""
        self._lang_map: dict[int, str] = {}
        self._load_failed: bool = False

    def _resolve_model_files(self) -> tuple[Path, Path]:
        from huggingface_hub import hf_hub_download
        from huggingface_hub.errors import LocalEntryNotFoundError

        cache_arg = str(self._models_cache_dir) if self._models_cache_dir else None

        def resolve_file(filename: str) -> Path:
            try:
                return Path(hf_hub_download(
                    repo_id=self._repo_id, filename=filename, cache_dir=cache_arg, local_files_only=True,
                ))
            except LocalEntryNotFoundError:
                if not self._auto_download:
                    raise
                return Path(hf_hub_download(repo_id=self._repo_id, filename=filename, cache_dir=cache_arg))

        return resolve_file(_VOXLINGUA_ONNX_FILE), resolve_file(_VOXLINGUA_LANG_MAP_FILE)

    def _ensure_loaded(self) -> bool:
        with self._lock:
            if self._session is not None:
                return True
            if self._load_failed:
                return False
            try:
                import onnxruntime as ort

                onnx_path, map_path = self._resolve_model_files()
                raw_map = json.loads(map_path.read_text(encoding="utf-8"))
                parsed_map: dict[int, str] = {}
                if isinstance(raw_map, dict):
                    for k, val in raw_map.items():
                        try:
                            idx = int(k)
                        except (TypeError, ValueError):
                            continue
                        if isinstance(val, dict):
                            iso = normalize_detected_lang_code(val.get("iso") or val.get("code"))
                        else:
                            iso = normalize_detected_lang_code(str(val))
                        if iso:
                            parsed_map[idx] = iso
                if not parsed_map:
                    logger.warning("VoxLingua107 lang_map.json 파싱 결과가 비어 있습니다.")
                    self._load_failed = True
                    return False

                sess_opts = ort.SessionOptions()
                sess_opts.intra_op_num_threads = self._intra_op_threads
                sess_opts.inter_op_num_threads = 1
                sess = ort.InferenceSession(
                    str(onnx_path),
                    sess_options=sess_opts,
                    providers=["CPUExecutionProvider"],
                )
                self._session = sess
                self._input_name = sess.get_inputs()[0].name
                self._lang_map = parsed_map
                logger.info(
                    "무VRAM 초경량 음성 언어 판별기 로드 완료 (VoxLingua107 ONNX CPU · %d개 언어)",
                    len(parsed_map),
                )
                return True
            except Exception as exc:
                logger.warning("초경량 음성 LID(VoxLingua107 ONNX) 로드 실패 → 기본 ASR 감지 폴백: %s", exc)
                self._load_failed = True
                return False

    def unload(self) -> None:
        with self._lock:
            self._session = None
            self._input_name = ""

    @staticmethod
    def _extract_speech_clip(
        audio_16k: np.ndarray,
        *,
        sample_rate: int = 16000,
        max_scan_sec: float = 60.0,
        target_speech_sec: float = 12.0,
        min_speech_sec: float = 1.5,
    ) -> Optional[np.ndarray]:
        if audio_16k.size < int(sample_rate * 0.8):
            return None
        probe = audio_16k[: int(sample_rate * max_scan_sec)].astype(np.float32, copy=False)
        target_samples = int(sample_rate * target_speech_sec)
        min_samples = int(sample_rate * min_speech_sec)

        vad_ran = False
        try:
            windows = detect_speech_windows(
                probe,
                sample_rate=sample_rate,
                vad_params={
                    "threshold": 0.35,
                    "min_speech_duration_ms": 180,
                    "min_silence_duration_ms": 240,
                    "speech_pad_ms": 100,
                },
                max_chunk_sec=target_speech_sec,
                min_chunk_sec=0.2,
                pad_sec=0.0,
            )
            vad_ran = True
            if windows:
                parts: list[np.ndarray] = []
                acc = 0
                for win in windows:
                    if win.audio.size <= 0:
                        continue
                    need = target_samples - acc
                    if need <= 0:
                        break
                    chunk = win.audio[:need]
                    parts.append(chunk)
                    acc += int(chunk.size)
                if acc >= min_samples and parts:
                    return np.concatenate(parts).astype(np.float32, copy=False)
        except Exception as exc:
            logger.debug("LID용 Silero VAD 추출 폴백(원본 구간 사용): %s", exc)

        # Silero VAD가 정상 동작해 발화 없음(무음·BGM 인트로)으로 판단한 경우 음악을 언어로 오인하지 않도록 건너뜀
        if vad_ran:
            return None

        fallback_clip = probe[:target_samples]
        rms = float(np.sqrt(np.mean(np.square(fallback_clip)))) if fallback_clip.size else 0.0
        if fallback_clip.size >= min_samples and rms >= 0.006:
            return fallback_clip
        return None

    def predict_pcm(self, audio_16k: np.ndarray, *, sample_rate: int = 16000) -> Optional[LanguageProbeResult]:
        """16kHz 모노 float32 PCM 배열에서 발화 언어를 CPU ONNX로 판별합니다."""
        clip = self._extract_speech_clip(audio_16k, sample_rate=sample_rate)
        if clip is None:
            return None
        if not self._ensure_loaded():
            return None
        with self._lock:
            if self._session is None:
                return None
            try:
                batch = np.expand_dims(clip.astype(np.float32, copy=False), axis=0)
                outputs = self._session.run(None, {self._input_name: batch})
                if not outputs:
                    return None
                probs = _softmax(outputs[0])
                if probs.size == 0:
                    return None
                best_idx = int(np.argmax(probs))
                best_prob = float(probs[best_idx])
                iso = self._lang_map.get(best_idx, "")
                if not iso:
                    return None
                return LanguageProbeResult(
                    language=iso,
                    confidence=round(best_prob, 4),
                    source="audio_lid_onnx",
                    detail=f"초경량 음성 LID({iso} · {best_prob * 100:.0f}%)",
                )
            except Exception as exc:
                logger.debug("초경량 음성 LID 추론 실패 → 기본 ASR 감지 폴백: %s", exc)
                return None

    def probe_from_wav(
        self,
        wav_path: Path,
        *,
        max_total_scan_sec: float = 240.0,
        window_sec: float = 60.0,
    ) -> Optional[LanguageProbeResult]:
        """WAV 파일의 필요한 구간만 부분 디코딩하며 초반 발화 창을 찾아 언어를 판별합니다."""
        if wav_path is None or not Path(wav_path).is_file():
            return None
        win = max(10.0, float(window_sec))
        max_total = max(win, float(max_total_scan_sec))
        offset = 0.0
        target = Path(wav_path)
        while offset < max_total:
            try:
                audio_16k = load_wav_mono_16k(
                    target,
                    target_rate=16000,
                    start_sec=offset,
                    max_sec=win,
                )
            except TypeError:
                # 하위 호환 목(mock)이 start_sec/max_sec 인자를 받지 않는 경우
                audio_16k = load_wav_mono_16k(target, target_rate=16000) if offset == 0.0 else None
            except Exception as exc:
                logger.debug("LID용 WAV 로드 실패 (%s @%.0fs): %s", wav_path, offset, exc)
                return None
            if audio_16k is None or audio_16k.size == 0:
                break
            res = self.predict_pcm(audio_16k, sample_rate=16000)
            if res is not None:
                if (
                    res.language in RARE_HALLUCINATED_LANGS
                    and res.confidence < MIN_RARE_LANG_LOCK_CONFIDENCE
                ):
                    res = None
                else:
                    return res
            if audio_16k.size < int(16000 * win * 0.85):
                break
            offset += win
        return None


_SHARED_LID_LOCK = threading.Lock()
_SHARED_LID_INSTANCES: dict[tuple[str, str], VoxLinguaOnnxLanguageDetector] = {}


def get_shared_language_detector(settings: Optional[AppSettings] = None) -> Optional[VoxLinguaOnnxLanguageDetector]:
    """앱 전역에서 CPU ONNX 언어 판별기 인스턴스를 재사용합니다."""
    cfg = settings or AppSettings()
    if not bool(getattr(cfg, "enable_pre_asr_lid_onnx", True)):
        return None
    cache_dir = cfg.resolve_path(cfg.models_cache_dir)
    repo_id = str(getattr(cfg, "pre_asr_lid_model_repo", DEFAULT_VOXLINGUA_ONNX_REPO) or DEFAULT_VOXLINGUA_ONNX_REPO).strip()
    key = (str(cache_dir), repo_id)
    with _SHARED_LID_LOCK:
        inst = _SHARED_LID_INSTANCES.get(key)
        if inst is None:
            inst = VoxLinguaOnnxLanguageDetector(
                models_cache_dir=cache_dir,
                repo_id=repo_id,
                auto_download=True,
            )
            _SHARED_LID_INSTANCES[key] = inst
        return inst


def is_auto_asr_routing_eligible(options: Any) -> bool:
    """자동 스마트(source_lang=auto + accurate_v3 + 명시 모델 미지정) 라우팅 대상인지 판정합니다.

    다국어 혼용(`mixed`) 모드는 단일 언어 엔진(Parakeet 등) 잠금을 막기 위해 항상 False를 반환합니다.
    """
    src = str(getattr(options, "source_lang", "auto") or "auto").strip().lower()
    preset = str(getattr(options, "asr_preset", "accurate_v3") or "accurate_v3").strip().lower()
    explicit_model = str(getattr(options, "asr_model", "") or "").strip()
    backend = str(getattr(options, "asr_backend", "faster_whisper") or "faster_whisper").strip().lower()
    return (
        src in ("", "auto")
        and preset == "accurate_v3"
        and not explicit_model
        and backend != "whisperjav_cli"
    )


def _has_hf_snapshot_files(models_dir: Path, model_id: str) -> bool:
    parts = [p for p in str(model_id or "").strip().split("/") if p]
    if len(parts) != 2:
        return False
    cache_dir = models_dir / f"models--{parts[0]}--{parts[1]}"
    snap_dir = cache_dir / "snapshots"
    if not snap_dir.is_dir():
        return False
    for f in snap_dir.rglob("*"):
        try:
            if f.is_file() and f.stat().st_size > 0:
                return True
        except OSError:
            continue
    return False


def is_preset_ready_locally(preset_id: str, settings: Optional[AppSettings] = None) -> bool:
    """대상 ASR 프리셋의 모델 파일과 런타임이 로컬에 즉시 사용 가능 상태로 설치돼 있는지 확인합니다."""
    preset = ASR_PRESETS.get(preset_id)
    if not preset:
        return False
    cfg = settings or AppSettings()
    models_dir = cfg.resolve_path(cfg.models_cache_dir)
    model_id = str(preset.get("model") or "").strip()
    if not model_id or not _has_hf_snapshot_files(models_dir, model_id):
        return False
    backend = resolve_asr_backend(None, preset_id)
    if backend == "parakeet_onnx":
        try:
            import onnx_asr  # noqa: F401
        except Exception:
            return False
    return True


def resolve_auto_asr_route(
    detected_lang: str,
    *,
    confidence: float,
    source: str,
    detail: str = "",
    settings: Optional[AppSettings] = None,
    ja_preferred_preset: Optional[str] = None,
    installed_checker: Optional[Callable[[str], bool]] = None,
    min_confidence: float = 0.65,
) -> AsrRouteDecision:
    """감지된 초반 언어와 로컬 모델 설치 여부를 바탕으로 최적 단일 ASR 프리셋·백엔드를 결정합니다."""
    cfg = settings or AppSettings()
    checker = installed_checker or (lambda pid: is_preset_ready_locally(pid, cfg))
    lang_code = normalize_detected_lang_code(detected_lang)

    if not lang_code or float(confidence or 0.0) < float(min_confidence):
        return AsrRouteDecision(
            asr_backend="faster_whisper",
            asr_preset="accurate_v3",
            detected_language=lang_code,
            confidence=round(float(confidence or 0.0), 4),
            source=source or "fallback",
            detail=detail,
            routed=False,
            preset_label=_preset_short_label("accurate_v3"),
        )

    # 1) 영어 + Parakeet v3 공식 지원 유럽 25개국어 -> Parakeet v3 (CPU INT8 · 무VRAM)
    if lang_code in PARAKEET_SUPPORTED_LANGUAGES:
        if checker("english_fast"):
            return AsrRouteDecision(
                asr_backend=resolve_asr_backend(None, "english_fast"),
                asr_preset="english_fast",
                detected_language=lang_code,
                confidence=round(float(confidence), 4),
                source=source,
                detail=detail,
                routed=True,
                preset_label=_preset_short_label("english_fast"),
            )
        logger.info("자동 라우팅: '%s' 감지됐으나 Parakeet v3 미설치 → Large-v3(accurate_v3) 유지", lang_code)

    # 2) 일본어 -> 사용자 선호 일본어 프리셋(기본 accurate_v3 / 선택 Kotoba v2 · Anime-Whisper)
    if lang_code == "ja":
        ja_pref = str(
            ja_preferred_preset
            or getattr(cfg, "auto_smart_ja_preset", "accurate_v3")
            or "accurate_v3"
        ).strip().lower()
        if ja_pref not in ALLOWED_AUTO_SMART_JA_PRESETS:
            ja_pref = "accurate_v3"
        if ja_pref != "accurate_v3" and checker(ja_pref):
            return AsrRouteDecision(
                asr_backend=resolve_asr_backend(None, ja_pref),
                asr_preset=ja_pref,
                detected_language="ja",
                confidence=round(float(confidence), 4),
                source=source,
                detail=detail,
                routed=True,
                preset_label=_preset_short_label(ja_pref),
            )
        return AsrRouteDecision(
            asr_backend="faster_whisper",
            asr_preset="accurate_v3",
            detected_language="ja",
            confidence=round(float(confidence), 4),
            source=source,
            detail=detail,
            routed=True,
            preset_label=_preset_short_label("accurate_v3"),
        )

    # 3) 중국어·한국어·기타 다국어 -> Large-v3 통합 초정밀
    return AsrRouteDecision(
        asr_backend="faster_whisper",
        asr_preset="accurate_v3",
        detected_language=lang_code,
        confidence=round(float(confidence), 4),
        source=source,
        detail=detail,
        routed=True,
        preset_label=_preset_short_label("accurate_v3"),
    )


def build_auto_routing_summary(settings: Optional[AppSettings] = None) -> dict[str, Any]:
    """UI에 표시할 현재 자동 라우팅 규칙 및 모델 준비 상태를 요약 반환합니다."""
    cfg = settings or AppSettings()
    ja_pref = str(getattr(cfg, "auto_smart_ja_preset", "accurate_v3") or "accurate_v3").strip().lower()
    if ja_pref not in ALLOWED_AUTO_SMART_JA_PRESETS:
        ja_pref = "accurate_v3"
    parakeet_ready = is_preset_ready_locally("english_fast", cfg)
    ja_effective = ja_pref if (ja_pref == "accurate_v3" or is_preset_ready_locally(ja_pref, cfg)) else "accurate_v3"
    return {
        "enabled_for_auto": True,
        "lid_enabled": bool(getattr(cfg, "enable_pre_asr_lid_onnx", True)),
        "lid_model_repo": str(getattr(cfg, "pre_asr_lid_model_repo", DEFAULT_VOXLINGUA_ONNX_REPO)),
        "en_eu_preset": "english_fast" if parakeet_ready else "accurate_v3",
        "en_eu_label": _preset_short_label("english_fast" if parakeet_ready else "accurate_v3"),
        "parakeet_ready": parakeet_ready,
        "ja_preset": ja_pref,
        "ja_effective_preset": ja_effective,
        "ja_label": _preset_short_label(ja_effective),
        "other_preset": "accurate_v3",
        "other_label": _preset_short_label("accurate_v3"),
    }


@dataclass(frozen=True)
class LanguageLockOutcome:
    """실시간·일괄 세션의 언어 감지 투표 및 잠금 판정 결과."""

    accepted: bool
    locked: bool
    newly_locked: bool
    language: str
    probability: float


class ChunkLanguageLockTracker:
    """무음·BGM 환각 방어와 다중 청크 합의를 일관 관리하는 중앙 언어 잠금 상태기."""

    def __init__(self, *, locked_language: Optional[str] = None) -> None:
        self._lock = threading.Lock()
        self._locked_language: Optional[str] = self._clean_locked(locked_language)
        self._vote_history: list[str] = []

    @staticmethod
    def _clean_locked(lang: Optional[str]) -> Optional[str]:
        norm = normalize_detected_lang_code(lang)
        return norm or None

    @property
    def locked_language(self) -> Optional[str]:
        with self._lock:
            return self._locked_language

    @property
    def is_locked(self) -> bool:
        with self._lock:
            return self._locked_language is not None

    @property
    def vote_history(self) -> list[str]:
        with self._lock:
            return list(self._vote_history)

    def reset(self, *, locked_language: Optional[str] = None) -> None:
        with self._lock:
            self._locked_language = self._clean_locked(locked_language)
            self._vote_history.clear()

    def force_lock(self, language: Optional[str]) -> Optional[str]:
        clean = self._clean_locked(language)
        if not clean:
            return None
        with self._lock:
            self._locked_language = clean
            return clean

    @staticmethod
    def evaluate_detection(
        lang: Optional[str],
        prob: float,
        *,
        emitted_segments: int,
        speech_chars: int,
    ) -> tuple[str, float, bool]:
        """감지된 언어가 유효 발화 기반 신뢰 가능 후보인지 검증합니다."""
        clean_lang = normalize_detected_lang_code(lang)
        clean_prob = float(prob or 0.0)
        if not clean_lang:
            return "", 0.0, False
        if int(emitted_segments) <= 0 or int(speech_chars) < MIN_SPEECH_CHARS_FOR_VOTE:
            return clean_lang, clean_prob, False
        if clean_lang in RARE_HALLUCINATED_LANGS and (
            clean_prob < MIN_RARE_LANG_LOCK_CONFIDENCE
            or int(speech_chars) < MIN_RARE_LANG_SPEECH_CHARS
        ):
            return clean_lang, clean_prob, False
        return clean_lang, clean_prob, True

    def record_chunk_result(
        self,
        lang: Optional[str],
        prob: float,
        *,
        emitted_segments: int,
        speech_chars: int,
    ) -> LanguageLockOutcome:
        """청크 전사 결과를 반영해 언어 투표·잠금 여부를 판정합니다."""
        clean_lang, clean_prob, ok = self.evaluate_detection(
            lang,
            prob,
            emitted_segments=emitted_segments,
            speech_chars=speech_chars,
        )
        if not ok:
            with self._lock:
                cur_locked = self._locked_language
            return LanguageLockOutcome(
                accepted=False,
                locked=cur_locked is not None,
                newly_locked=False,
                language=cur_locked or "",
                probability=0.0,
            )

        with self._lock:
            if self._locked_language is not None:
                return LanguageLockOutcome(
                    accepted=True,
                    locked=True,
                    newly_locked=False,
                    language=clean_lang,
                    probability=clean_prob,
                )
            self._vote_history.append(clean_lang)
            consecutive_agree = (
                len(self._vote_history) >= 2
                and self._vote_history[-1] == self._vote_history[-2]
            )
            newly_locked = False
            if clean_prob >= MIN_LANG_LOCK_CONFIDENCE or consecutive_agree:
                self._locked_language = clean_lang
                newly_locked = True
            return LanguageLockOutcome(
                accepted=True,
                locked=self._locked_language is not None,
                newly_locked=newly_locked,
                language=clean_lang,
                probability=clean_prob,
            )


def probe_initial_asr_route(
    options: Any,
    *,
    wav_path: Optional[Path] = None,
    settings: Optional[AppSettings] = None,
    use_youtube_info: bool = True,
    use_audio_lid: bool = True,
    min_confidence: float = MIN_LANG_LOCK_CONFIDENCE,
    lid_detector_getter: Optional[Callable[[Optional[AppSettings]], Any]] = None,
) -> Optional[AsrRouteDecision]:
    """선택된 원음에서 확인한 언어를 우선하고, 증거가 부족할 때 유튜브 메타를 사용합니다."""
    if not is_auto_asr_routing_eligible(options):
        return None
    cfg = settings or AppSettings()
    probe: Optional[LanguageProbeResult] = None
    audio_probe: Optional[LanguageProbeResult] = None
    if use_youtube_info:
        probe = probe_language_from_youtube_info(
            getattr(options, "info_json_path", None),
            video_language_hint=str(getattr(options, "media_language_hint", "") or ""),
        )
    if use_audio_lid and wav_path is not None:
        getter = lid_detector_getter or get_shared_language_detector
        lid = getter(cfg)
        if lid is not None:
            audio_probe = lid.probe_from_wav(wav_path)
            lid_res = audio_probe
            if lid_res is not None:
                threshold = float(min_confidence)
                if probe is not None and probe.confidence >= threshold:
                    if probe.language != lid_res.language:
                        threshold = max(threshold, MIN_AUDIO_OVERRIDE_CONFIDENCE)
                    else:
                        lid_res = None  # Keep the metadata attribution when the selected audio agrees.
                if lid_res is not None and lid_res.confidence >= threshold:
                    probe = lid_res
    if probe is None or probe.confidence < float(min_confidence):
        return None
    decision = resolve_auto_asr_route(
        probe.language,
        confidence=probe.confidence,
        source=probe.source,
        detail=probe.detail,
        settings=cfg,
        min_confidence=float(min_confidence),
    )
    if not decision.routed or not decision.detected_language:
        return None
    if audio_probe is not None and normalize_detected_lang_code(audio_probe.language) == decision.detected_language:
        return replace(decision, selected_audio_confidence=audio_probe.confidence)
    return decision
