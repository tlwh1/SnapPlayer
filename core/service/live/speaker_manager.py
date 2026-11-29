"""실시간 세션 화자 분리·음성 클론 레퍼런스 추출·성문 클러스터링 및 소급 백필 모듈."""

from __future__ import annotations

import re
import tempfile
import threading
import wave
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

from core.domain.models import SavedSessionState, SubtitleSegment
from core.infra.asr.segment_prosody import (
    SpeakerProsodyBaseline,
    extract_raw_segment_prosody,
)
from core.infra.asr.speaker_diarizer import OnlineSpeakerClusterer
from core.infra.asr.vad_segmenter import (
    compute_chunk_speech_profile,
    detect_speech_onset_in_profile,
    load_wav_mono_16k,
)
from core.infra.subtitle.portable_backup import load_substream_backup
from core.logger import get_logger


if TYPE_CHECKING:
    from core.service.live_player_service import LivePlayerSession


logger = get_logger("substream.service.live_player")


def score_tts_ref_candidate(dur_sec: float, text: str) -> float:
    clipped = min(6.5, max(0.0, float(dur_sec)))
    score = clipped - abs(clipped - 4.2) * 0.65
    if len((text or "").strip()) >= 14:
        score += 0.35
    return score


def is_dialogue_ref_text(source_text: str, translated_text: str = "") -> bool:
    """음성 참조용 대사 문장인지 검사합니다(효과음·화면 자막 *...* 등 제외)."""
    src = (source_text or "").strip()
    trn = (translated_text or "").strip()
    if len(src) < 6:
        return False
    if src.startswith(("[", "♪", "♫", "*")) or src.endswith("*"):
        return False
    if trn.startswith(("[", "♪", "♫", "*")) or trn.endswith("*"):
        return False
    return True


def analyze_wav_dialogue_quality(pcm: Any, sr: int) -> tuple[bool, float, float]:
    """오디오 슬라이스가 BGM 단독이 아닌 실제 발화 대역/변조를 갖는지 평가합니다."""
    import numpy as _np

    arr = _np.asarray(pcm, dtype=_np.float32).reshape(-1)
    if arr.size < max(1, int(0.30 * max(8000, int(sr)))):
        return False, 0.0, 0.0
    rms = float(_np.sqrt(_np.mean(arr ** 2)))
    if rms < 0.008:
        return False, rms, 0.0
    frame = max(64, int(0.025 * sr))
    hop = max(32, int(0.010 * sr))
    if arr.size < frame + hop:
        return True, rms, 1.0
    frames = _np.lib.stride_tricks.sliding_window_view(arr, frame)[::hop]
    rms_fr = _np.sqrt(_np.mean(frames ** 2, axis=1) + 1e-12)
    rms_cv = float(_np.std(rms_fr) / (_np.mean(rms_fr) + 1e-8))
    win = _np.hanning(frame).astype(_np.float32)
    pow_spec = (_np.abs(_np.fft.rfft(frames * win, axis=1)) + 1e-10) ** 2
    freqs = _np.fft.rfftfreq(frame, 1.0 / float(sr))
    sub_e = float(_np.mean(pow_spec[:, freqs < 160.0]))
    voice_e = float(_np.mean(pow_spec[:, (freqs >= 300.0) & (freqs <= 3400.0)]))
    voice_sub = voice_e / (sub_e + 1e-10)
    # 저주파 서브베이스(<160Hz) 단독 + 평탄 진폭 포락선(rms_cv < 0.50)만 비음성으로 거부해 중저음 남성의 잔잔한 발화 보존
    is_speech = not (voice_sub < 0.025 and rms_cv < 0.50)
    return is_speech, rms, voice_sub


def read_wav_pcm_float32(wav_path: Path) -> tuple[Any, int]:
    import numpy as _np

    with wave.open(str(wav_path), "rb") as rf:
        sr = rf.getframerate() or 16000
        nch = rf.getnchannels() or 1
        sw = rf.getsampwidth()
        total = rf.getnframes()
        if total <= 0:
            return _np.empty(0, dtype=_np.float32), sr
        raw = rf.readframes(total)
    if sw == 2:
        arr = _np.frombuffer(raw, dtype=_np.int16).astype(_np.float32) / 32768.0
    elif sw == 4:
        arr = _np.frombuffer(raw, dtype=_np.int32).astype(_np.float32) / 2147483648.0
    else:
        arr = _np.frombuffer(raw, dtype=_np.int16).astype(_np.float32) / 32768.0
    if nch > 1:
        arr = arr.reshape(-1, nch).mean(axis=1)
    return arr.astype(_np.float32, copy=False), int(sr)


def is_non_dialogue_sound_cue(source_text: str, translated_text: str = "") -> bool:
    src = (source_text or "").strip()
    trn = (translated_text or "").strip()
    if not src and not trn:
        return True
    if src.startswith(("[", "♪", "♫", "*")) or src.endswith("*"):
        return True
    if trn.startswith(("[", "♪", "♫", "*")) or trn.endswith("*"):
        return True
    return False


def segment_is_non_dialogue_cue(
    segs: list[SubtitleSegment],
    req_start: float,
    req_end: float,
) -> bool:
    best_seg = None
    best_overlap = 0.0
    for seg in segs:
        s0 = float(seg.start_sec)
        s1 = float(seg.end_sec)
        ov = min(req_end, s1) - max(req_start, s0)
        if ov > best_overlap:
            best_overlap = ov
            best_seg = seg
    if best_seg is None:
        for seg in segs:
            if abs(float(seg.start_sec) - req_start) <= 0.45:
                best_seg = seg
                break
    if best_seg is None:
        return False
    src = (getattr(best_seg, "source_text", "") or "").strip()
    trn = (getattr(best_seg, "translated_text", "") or "").strip()
    return is_non_dialogue_sound_cue(src, trn)


class LiveSpeakerCoordinator:
    """실시간 세션의 화자 분리·TTS 원음 참조 추출·성문 클러스터 매칭·백필 워커를 조율합니다."""

    def __init__(
        self,
        session: "LivePlayerSession",
        *,
        embedder_getter: Callable[[], Any],
    ) -> None:
        self._s = session
        self._get_embedder = embedder_getter
        self._prosody_baseline = SpeakerProsodyBaseline()
        self._prosody_lock = threading.Lock()
        self._prosody_cache: OrderedDict[tuple[str, int, int], dict[str, Any]] = OrderedDict()

    def tts_ref_dir(self) -> Path:
        base = self._s._settings.resolve_path(self._s._settings.temp_dir) / "tts_refs" / self._s.session_id
        base.mkdir(parents=True, exist_ok=True)
        return base

    def extract_tts_ref_clip(
        self,
        out_wav: Path,
        *,
        start_sec: float,
        duration_sec: float,
    ) -> Optional[Path]:
        """저주파 영화 BGM을 감쇠(`highpass=f=110,lowpass=f=7600`)하여 참조 클립을 추출합니다."""
        for audio_filter in ("highpass=f=110,lowpass=f=7600", None):
            try:
                extracted = self._s._extract_wav_with_refresh(
                    out_wav,
                    audio_filter=audio_filter,
                    start_sec=max(0.0, float(start_sec)),
                    duration_sec=max(0.35, float(duration_sec)),
                )
                if extracted is not None and Path(extracted).is_file():
                    return Path(extracted)
            except Exception as exc:
                if audio_filter is None:
                    logger.debug(
                        "TTS 참조 오디오 추출 실패 (%.2f~%.2fs): %s",
                        start_sec,
                        start_sec + duration_sec,
                        exc,
                    )
        return None

    def extract_ref_audio_profile(self, start_sec: float, end_sec: float) -> tuple[Any, bool, float]:
        """구간 오디오의 CAM++ 화자 성문 벡터, 발화 여부, 음성/저역 비를 반환합니다."""
        dur = max(0.35, min(6.5, float(end_sec) - float(start_sec)))
        try:
            with tempfile.NamedTemporaryFile(
                prefix=f"substream_qemb_{self._s.session_id}_",
                suffix=".wav",
                dir=str(self.tts_ref_dir()),
                delete=False,
            ) as tf:
                tmp_path = Path(tf.name)
            try:
                extracted = self.extract_tts_ref_clip(tmp_path, start_sec=start_sec, duration_sec=dur)
                if extracted is None or not extracted.is_file():
                    return None, False, 0.0
                pcm, sr = read_wav_pcm_float32(extracted)
                is_speech, _, voice_sub = analyze_wav_dialogue_quality(pcm, sr)
                embedder = self._get_embedder()
                emb = embedder.extract_embedding(pcm, sr) if (embedder is not None and pcm.size > 0) else None
                return emb, is_speech, float(voice_sub)
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        except Exception as exc:
            logger.debug("TTS 화자 성문 임베딩 추출 스킵 (%.2f~%.2fs): %s", start_sec, end_sec, exc)
            return None, False, 0.0

    def extract_ref_embedding(self, start_sec: float, end_sec: float) -> tuple[Any, bool]:
        """구간 오디오의 CAM++ 화자 성문 벡터와 실제 대사 음질 여부를 반환합니다."""
        emb, is_speech, _ = self.extract_ref_audio_profile(start_sec, end_sec)
        return emb, is_speech

    def maybe_capture_tts_ref_from_wav(
        self,
        *,
        speaker: str,
        wav_path: Path,
        local_start_sec: float,
        local_end_sec: float,
        source_text: str,
    ) -> None:
        """실시간 추출 WAV 청크에서 화자별 대표 원음(2.2~6.5초)을 비차단 방식으로 캡처합니다."""
        clean_text = (source_text or "").strip()
        dur = float(local_end_sec) - float(local_start_sec)
        if dur < 2.2 or dur > 10.0 or not is_dialogue_ref_text(clean_text):
            return
        if not wav_path.is_file():
            return

        speaker_key = (speaker or "S1").strip().upper() or "S1"
        safe_name = re.sub(r"[^A-Za-z0-9_\-]", "_", speaker_key)
        slice_dur = min(6.5, dur)
        score = score_tts_ref_candidate(slice_dur, clean_text)

        with self._s._speaker_ref_lock:
            prev = self._s._speaker_refs.get(speaker_key)
            if prev is not None and Path(prev.get("path", "")).is_file():
                # 3.2점(~3.5~5.5초) 이상의 참조음이 이미 있으면 프롬프트 캐시 히트를 위해 교체하지 않음
                if float(prev.get("score", 0.0)) >= 3.2 or score <= float(prev.get("score", 0.0)) + 0.4:
                    return
            try:
                with wave.open(str(wav_path), "rb") as rf:
                    sr = rf.getframerate()
                    nch = rf.getnchannels()
                    sw = rf.getsampwidth()
                    total = rf.getnframes()
                    if sr <= 0 or total <= 0 or sw != 2:
                        return
                    start_f = max(0, int(round(max(0.0, float(local_start_sec)) * sr)))
                    end_f = min(total, int(round((max(0.0, float(local_start_sec)) + slice_dur) * sr)))
                    if end_f - start_f < int(2.0 * sr):
                        return
                    rf.setpos(start_f)
                    raw_frames = rf.readframes(end_f - start_f)

                import numpy as _np

                pcm = _np.frombuffer(raw_frames, dtype=_np.int16)
                if nch > 1:
                    pcm = pcm.reshape(-1, nch).mean(axis=1).astype(_np.int16)
                is_speech, rms, _ = analyze_wav_dialogue_quality(
                    pcm.astype(_np.float32) / 32768.0,
                    sr,
                )
                if not is_speech or rms < 0.008:
                    return

                out_wav = self.tts_ref_dir() / f"{safe_name}.wav"
                tmp_wav = out_wav.with_suffix(".tmp.wav")
                with wave.open(str(tmp_wav), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(sr)
                    wf.writeframes(pcm.tobytes())
                tmp_wav.replace(out_wav)

                self._s._speaker_refs[speaker_key] = {
                    "path": str(out_wav),
                    "text": clean_text,
                    "duration": round((end_f - start_f) / float(sr), 3),
                    "score": score,
                    "cache_key": f"{self._s.session_id}:{speaker_key}",
                }
            except Exception as exc:
                logger.debug("TTS 화자 참조 클립 캡처 스킵 (%s): %s", speaker_key, exc)

    def build_local_cluster_span(
        self,
        *,
        segs: list[SubtitleSegment],
        speaker_key: str,
        raw_spk: str,
        req_start: float,
        req_end: float,
        query_emb: Any,
        req_voice_sub: float = 1.0,
    ) -> Optional[tuple[float, float, str, float, Any]]:
        """요청 구간과 동일 성문을 공유하는 근접 대사(또는 최대 2.2s 간격 연속 발화 병합)를 선택합니다."""
        import numpy as _np

        req_dur = max(0.0, req_end - req_start)
        nearby: list[tuple[int, SubtitleSegment]] = []
        for i, seg in enumerate(segs):
            src = (getattr(seg, "source_text", "") or "").strip()
            trn = (getattr(seg, "translated_text", "") or "").strip()
            if not is_dialogue_ref_text(src, trn):
                continue
            seg_spk = (getattr(seg, "speaker", "") or "S1").strip().upper() or "S1"
            if raw_spk and seg_spk != speaker_key:
                continue
            if abs(float(seg.start_sec) - req_start) <= 45.0:
                nearby.append((i, seg))
        # 인접 8초 이내의 충분히 긴 발화(>=1.5s)를 먼저 평가해 0.8s 단문 클립 고립 방지
        nearby.sort(
            key=lambda pair: (
                0
                if (
                    float(pair[1].end_sec) - float(pair[1].start_sec) >= 1.5
                    and abs(float(pair[1].start_sec) - req_start) <= 8.0
                )
                else 1,
                abs(float(pair[1].start_sec) - req_start),
            )
        )

        best_span: Optional[tuple[float, float, str, float, Any]] = None
        best_score = -1e9
        checked = 0
        strict_clear_query = req_voice_sub >= 0.60
        for _, (seg_idx, cand) in enumerate(nearby):
            if checked >= 8:
                break
            c_start = max(0.0, float(cand.start_sec))
            c_end = max(c_start + 0.35, float(cand.end_sec))
            c_dur = c_end - c_start
            if c_dur < 0.7 or c_dur > 14.0:
                continue
            checked += 1
            cand_emb, is_speech = self.extract_ref_embedding(c_start, c_end)
            if not is_speech:
                continue
            sim = 1.0
            if query_emb is not None and cand_emb is not None:
                sim = float(_np.dot(query_emb, cand_emb))
                if abs(c_start - req_start) > 0.25:
                    if strict_clear_query or abs(c_start - req_start) > 5.0:
                        if sim < 0.35:
                            continue
                    elif sim < 0.14:
                        continue

            span_start = c_start
            span_end = min(c_start + 6.0, c_end)
            span_txt = (getattr(cand, "source_text", "") or "").strip()
            for nxt in segs[seg_idx + 1 : seg_idx + 4]:
                if (span_end - span_start) >= 3.8:
                    break
                nxt_src = (getattr(nxt, "source_text", "") or "").strip()
                nxt_trn = (getattr(nxt, "translated_text", "") or "").strip()
                if not is_dialogue_ref_text(nxt_src, nxt_trn):
                    break
                nxt_spk = (getattr(nxt, "speaker", "") or "S1").strip().upper() or "S1"
                if raw_spk and nxt_spk != speaker_key:
                    break
                gap = float(nxt.start_sec) - span_end
                if gap > 2.2:
                    break
                if float(nxt.end_sec) - span_start > 6.4:
                    break
                nxt_emb, nxt_speech = self.extract_ref_embedding(float(nxt.start_sec), float(nxt.end_sec))
                if not nxt_speech:
                    break
                anchor_cmp = cand_emb if cand_emb is not None else query_emb
                min_merge_sim = 0.25 if (gap <= 2.2 and raw_spk) else 0.38
                if anchor_cmp is not None and nxt_emb is not None and float(_np.dot(anchor_cmp, nxt_emb)) < min_merge_sim:
                    break
                span_end = float(nxt.end_sec)
                span_txt = f"{span_txt} {nxt_src}".strip()

            span_dur = span_end - span_start
            sc = score_tts_ref_candidate(span_dur, span_txt)
            if span_dur >= 2.2:
                sc += 2.2
            if span_dur >= 4.0:
                sc += 1.2
            sc += max(0.0, sim) * 1.5 - min(2.0, abs(span_start - req_start) / 25.0)
            if sc > best_score:
                best_score = sc
                best_span = (span_start, span_end, span_txt, sc, cand_emb if cand_emb is not None else query_emb)
            if span_dur >= 3.8 and (sim >= 0.40 or (abs(span_start - req_start) <= 5.0 and sim >= 0.20)):
                break

        if best_span is None and req_dur >= 0.55:
            q_speech = query_emb is not None
            if q_speech:
                best_span = (req_start, min(req_start + 6.0, req_end), "", 1.0, query_emb)
        return best_span

    @staticmethod
    def touch_cluster_scene(entry: dict[str, Any], req_start: float, req_end: float) -> None:
        windows = entry.setdefault("scene_windows", [])
        for win in windows:
            if (win[0] - 10.0) <= req_start <= (win[1] + 16.0):
                win[0] = min(win[0], req_start)
                win[1] = max(win[1], req_end)
                return
        windows.append([req_start, req_end])

    def get_tts_speaker_reference(
        self,
        speaker: str = "",
        *,
        segment_start_sec: Optional[float] = None,
        segment_end_sec: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        """Qwen3-TTS 원음 클론용 화자(성문 클러스터) 대표 WAV와 원문 전사를 반환합니다."""
        import numpy as _np

        raw_spk = (speaker or "").strip().upper()
        key = raw_spk or "S1"
        safe_name = re.sub(r"[^A-Za-z0-9_\-]", "_", key)

        with self._s._speaker_ref_lock:
            with self._s._cond:
                segs = list(self._s._segments)

            if segment_start_sec is not None:
                req_start = max(0.0, float(segment_start_sec))
                req_end = max(req_start + 0.45, float(segment_end_sec or (req_start + 1.8)))
                is_non_dialogue = segment_is_non_dialogue_cue(segs, req_start, req_end)
                clusters = self._s._speaker_cluster_refs.setdefault(key, [])

                if is_non_dialogue:
                    if clusters:
                        closest = min(
                            clusters,
                            key=lambda e: abs(float(e.get("anchor_start", 0.0)) - req_start),
                        )
                        if Path(closest.get("path", "")).is_file():
                            return dict(closest["info"])
                    return None

                query_emb, query_is_speech, query_voice_sub = self.extract_ref_audio_profile(req_start, req_end)

                if clusters:
                    local_best = None
                    local_sim = -1.0
                    local_gap = 1e9
                    best_cluster = None
                    best_sim = -1.0
                    for entry in clusters:
                        c_path = Path(entry.get("path", ""))
                        if not c_path.is_file():
                            continue
                        c_emb = entry.get("emb")
                        if query_emb is not None and c_emb is not None:
                            sim = float(_np.dot(query_emb, c_emb))
                            if sim > best_sim:
                                best_sim = sim
                                best_cluster = entry
                            for w0, w1 in entry.get("scene_windows") or []:
                                if (w0 - 10.0) <= req_start <= (w1 + 16.0):
                                    gap = max(0.0, req_start - w1)
                                    if sim > local_sim or (abs(sim - local_sim) < 1e-6 and gap < local_gap):
                                        local_sim = sim
                                        local_best = entry
                                        local_gap = gap
                                    break
                        elif abs(float(entry.get("anchor_start", -999.0)) - req_start) <= 30.0:
                            local_best = entry
                            local_sim = 1.0
                            local_gap = 0.0
                            break

                    if local_best is not None and (
                        local_sim >= 0.24
                        or (query_voice_sub < 0.60 and local_gap <= 10.0 and local_sim >= 0.04)
                    ):
                        self.touch_cluster_scene(local_best, req_start, req_end)
                        return dict(local_best["info"])

                    if best_cluster is not None and query_is_speech and best_sim >= 0.35:
                        self.touch_cluster_scene(best_cluster, req_start, req_end)
                        return dict(best_cluster["info"])

                span = self.build_local_cluster_span(
                    segs=segs,
                    speaker_key=key,
                    raw_spk=raw_spk,
                    req_start=req_start,
                    req_end=req_end,
                    query_emb=query_emb,
                    req_voice_sub=query_voice_sub,
                )
                if span is not None:
                    sp_start, sp_end, sp_txt, sp_score, sp_emb = span
                    sp_dur = min(6.5, max(0.55, sp_end - sp_start))
                    self._s._speaker_cluster_seq += 1
                    cid = f"c{self._s._speaker_cluster_seq}"
                    out_wav = self.tts_ref_dir() / f"{safe_name}_{cid}.wav"
                    extracted = self.extract_tts_ref_clip(out_wav, start_sec=sp_start, duration_sec=sp_dur)
                    if extracted is not None and extracted.is_file():
                        final_emb = sp_emb
                        try:
                            ext_pcm, ext_sr = read_wav_pcm_float32(extracted)
                            ext_embedder = self._get_embedder()
                            if ext_embedder is not None and ext_pcm.size > 0:
                                calc_emb = ext_embedder.extract_embedding(ext_pcm, ext_sr)
                                if calc_emb is not None:
                                    final_emb = calc_emb
                        except Exception:
                            pass
                        info = {
                            "path": str(extracted),
                            "text": sp_txt,
                            "duration": round(sp_dur, 3),
                            "score": sp_score,
                            "cache_key": f"{self._s.session_id}:{key}:{cid}",
                        }
                        clusters.append(
                            {
                                "emb": final_emb,
                                "anchor_start": sp_start,
                                "scene_windows": [[min(sp_start, req_start), max(sp_start + sp_dur, req_end)]],
                                "path": str(extracted),
                                "info": info,
                            }
                        )
                        while len(clusters) > 12:
                            clusters.pop(0)
                        self._s._speaker_refs.setdefault(key, info)
                        return dict(info)

            cached = self._s._speaker_refs.get(key)
            if cached is not None and Path(cached.get("path", "")).is_file():
                return dict(cached)
            if not raw_spk and self._s._speaker_refs:
                for item in self._s._speaker_refs.values():
                    if Path(item.get("path", "")).is_file():
                        return dict(item)

            scored_cands: list[tuple[float, SubtitleSegment]] = []
            for pass_strict in (True, False):
                for seg in segs:
                    txt = (getattr(seg, "source_text", "") or "").strip()
                    trn = (getattr(seg, "translated_text", "") or "").strip()
                    if not is_dialogue_ref_text(txt, trn):
                        continue
                    dur = float(seg.end_sec) - float(seg.start_sec)
                    if dur < 1.3 or dur > 14.0:
                        continue
                    seg_spk = (getattr(seg, "speaker", "") or "S1").strip().upper() or "S1"
                    if pass_strict and raw_spk and seg_spk != key:
                        continue
                    sc = score_tts_ref_candidate(dur, txt)
                    if dur >= 2.2:
                        sc += 2.0
                    scored_cands.append((sc, seg))
                if scored_cands:
                    break

            if not scored_cands:
                return None

            scored_cands.sort(key=lambda item: item[0], reverse=True)
            best_seg: Optional[SubtitleSegment] = None
            best_score = scored_cands[0][0]
            out_wav = self.tts_ref_dir() / f"{safe_name}.wav"
            for sc, cand_seg in scored_cands[:6]:
                extract_start = max(0.0, float(cand_seg.start_sec))
                raw_dur = float(cand_seg.end_sec) - extract_start
                extract_dur = min(6.5, max(2.2, raw_dur))
                extracted = self.extract_tts_ref_clip(out_wav, start_sec=extract_start, duration_sec=extract_dur)
                if extracted is None or not extracted.is_file():
                    continue
                try:
                    pcm, sr = read_wav_pcm_float32(extracted)
                    is_speech, _, _ = analyze_wav_dialogue_quality(pcm, sr)
                except Exception:
                    is_speech = True
                if is_speech or best_seg is None:
                    best_seg = cand_seg
                    best_score = sc
                    if is_speech:
                        break

            if best_seg is None or not out_wav.is_file():
                return None

            extract_start = max(0.0, float(best_seg.start_sec))
            extract_dur = min(6.5, max(2.2, float(best_seg.end_sec) - extract_start))
            info = {
                "path": str(out_wav),
                "text": (best_seg.source_text or "").strip(),
                "duration": round(extract_dur, 3),
                "score": best_score,
                "cache_key": f"{self._s.session_id}:{key}",
            }
            self._s._speaker_refs[key] = info
            return dict(info)

    def get_tts_segment_prosody(
        self,
        speaker: str = "",
        *,
        segment_start_sec: float,
        segment_end_sec: float,
    ) -> Optional[dict[str, Any]]:
        """원음 발화 구간의 실길이·상대 피치·음량 강약 및 감정 톤을 추출해 반환합니다."""
        s0 = max(0.0, float(segment_start_sec))
        s1 = max(s0 + 0.15, float(segment_end_sec))
        dur = min(14.0, s1 - s0)
        if dur < 0.25:
            return None

        spk_key = (speaker or "S1").strip().upper() or "S1"
        cache_key = (spk_key, int(round(s0 * 100.0)), int(round(s1 * 100.0)))
        with self._prosody_lock:
            hit = self._prosody_cache.get(cache_key)
            if hit is not None:
                self._prosody_cache.move_to_end(cache_key)
                return dict(hit)

        try:
            with tempfile.NamedTemporaryFile(
                prefix=f"substream_prosody_{self._s.session_id}_",
                suffix=".wav",
                dir=str(self.tts_ref_dir()),
                delete=False,
            ) as tf:
                tmp_path = Path(tf.name)
            try:
                extracted = self._s._extract_wav_with_refresh(
                    tmp_path,
                    audio_filter=None,
                    start_sec=s0,
                    duration_sec=dur,
                )
                if extracted is None or not Path(extracted).is_file():
                    return None
                pcm, sr = read_wav_pcm_float32(Path(extracted))
                if pcm.size <= 0:
                    return None
                raw = extract_raw_segment_prosody(pcm, sr)
                resolved = self._prosody_baseline.observe_and_resolve(spk_key, raw).to_dict()
                with self._prosody_lock:
                    self._prosody_cache[cache_key] = resolved
                    while len(self._prosody_cache) > 256:
                        self._prosody_cache.popitem(last=False)
                return dict(resolved)
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        except Exception as exc:
            logger.debug("원음 프로소디 추출 스킵 (%.2f~%.2fs): %s", s0, s1, exc)
            return None

    def build_speaker_clusterer(self) -> OnlineSpeakerClusterer:
        cache_dir = None
        if self._s._settings is not None and hasattr(self._s._settings, "resolve_path"):
            try:
                cache_dir = self._s._settings.resolve_path(self._s._settings.models_cache_dir)
            except Exception:
                cache_dir = None
        mode = str(getattr(self._s.options, "speaker_diarization_mode", "gender_fixed") or "gender_fixed")
        return OnlineSpeakerClusterer(
            models_cache_dir=cache_dir,
            enable_neural_embedding=getattr(self._s._settings, "enable_speaker_embedding_onnx", True),
            enable_gender=True,
            speaker_mode=mode,
        )

    def enrich_segments_with_speaker_donor(
        self,
        segments: list[SubtitleSegment],
        *,
        extra_donor: Optional[SavedSessionState] = None,
    ) -> int:
        """화자 정보가 비어 있는 세그먼트에 동일 영상의 다른 저장 상태/백업에서 분석된 화자·성별을 보충합니다."""
        if not segments:
            return 0
        if all(
            getattr(s, "speaker", "") or getattr(s, "speaker_gender", "")
            for s in segments
        ):
            return 0

        donor = extra_donor
        if donor is None or not any(
            getattr(d, "speaker", "") or getattr(d, "speaker_gender", "")
            for d in (donor.segments or [])
        ):
            load_donor = (
                getattr(self._s._state_repo, "load_latest_speaker_donor", None)
                if self._s._state_repo is not None
                else None
            )
            if callable(load_donor):
                try:
                    donor = load_donor(str(self._s.options.video_path), exclude_key=self._s._state_key)
                except Exception as exc:
                    logger.debug("화자 보충 donor 조회 생략 (%s): %s", self._s.session_id, exc)
                    donor = None
            if (
                (donor is None or not donor.segments)
                and not self._s.options.source_url
                and self._s.options.subtitle_extractor is None
                and self._s.options.video_path.is_file()
            ):
                loaded_bk = load_substream_backup(
                    self._s.options.video_path,
                    media_title=self._s.options.media_title,
                    state_key=self._s._state_key or "",
                )
                if loaded_bk is not None:
                    donor = loaded_bk[0]
        if donor is None or not donor.segments:
            return 0
        donor_with_spk = [
            d
            for d in donor.segments
            if getattr(d, "speaker", "") or getattr(d, "speaker_gender", "")
        ]
        if not donor_with_spk:
            return 0

        enriched = 0
        for seg in segments:
            if getattr(seg, "speaker", "") or getattr(seg, "speaker_gender", ""):
                continue
            best_donor: Optional[SubtitleSegment] = None
            best_score = -1e9
            for cand in donor_with_spk:
                overlap = min(seg.end_sec, cand.end_sec) - max(seg.start_sec, cand.start_sec)
                start_diff = abs(seg.start_sec - cand.start_sec)
                if overlap <= 0.15 and start_diff > 0.85:
                    continue
                score = overlap - start_diff * 0.65
                if score > best_score:
                    best_score = score
                    best_donor = cand
            if best_donor is None:
                continue
            if best_donor.speaker:
                seg.speaker = best_donor.speaker
            if not seg.speaker_gender and best_donor.speaker_gender:
                seg.speaker_gender = best_donor.speaker_gender
            if not seg.voice_id and best_donor.voice_id:
                seg.voice_id = best_donor.voice_id
            if (
                getattr(seg, "speech_onset_sec", None) is None
                and getattr(best_donor, "speech_onset_sec", None) is not None
            ):
                seg.speech_onset_sec = best_donor.speech_onset_sec
            enriched += 1
        return enriched

    def reconcile_segments_with_clusterer_locked(self) -> bool:
        """모드 전환 시 기존 세그먼트의 화자/성별/성우 매핑을 현재 클러스터 상태로 정리합니다."""
        if self._s._speaker_clusterer is None:
            return False
        profiles = self._s._speaker_clusterer.get_speaker_profiles()
        by_gender: dict[str, dict[str, Any]] = {}
        for prof in profiles.values():
            g = str(prof.get("gender") or "")
            if g and g not in by_gender:
                by_gender[g] = prof
        updated = False
        for idx, seg in enumerate(self._s._segments):
            if seg.index in self._s._user_edited_indices:
                continue
            if seg.speaker and seg.speaker in profiles:
                continue
            target = by_gender.get(seg.speaker_gender) if seg.speaker_gender else None
            if target is not None:
                self._s._segments[idx] = replace(
                    seg,
                    speaker=str(target.get("speaker") or seg.speaker),
                    voice_id=str(target.get("voice_id") or seg.voice_id),
                )
                updated = True
        return updated

    def enable_speaker_analysis(self, speaker_mode: Optional[str] = None) -> dict[str, Any]:
        """재생 도중 AI 더빙 자동 성별 매칭을 켠 경우 이후 청크는 물론 기존 자막에도 소급 적용합니다."""
        with self._s._cond:
            self._s.options.enable_speaker_diarization = True
            if speaker_mode:
                self._s.options.speaker_diarization_mode = str(speaker_mode).strip() or "gender_fixed"
            if self._s._speaker_clusterer is None:
                self._s._speaker_clusterer = self.build_speaker_clusterer()
            elif speaker_mode:
                self._s._speaker_clusterer.set_speaker_mode(self._s.options.speaker_diarization_mode)
                self.reconcile_segments_with_clusterer_locked()
            pending_count = sum(
                1
                for seg in self._s._segments
                if not (seg.speaker_gender or seg.voice_id) or getattr(seg, "speech_onset_sec", None) is None
            )
            scheduled = False
            if (
                pending_count > 0
                and not self._s.stop_flag
                and (
                    self._s._speaker_backfill_thread is None
                    or not self._s._speaker_backfill_thread.is_alive()
                )
            ):
                t = threading.Thread(
                    target=self.run_speaker_backfill,
                    name=f"live-spk-backfill-{self._s.session_id}",
                    daemon=True,
                )
                self._s._speaker_backfill_thread = t
                t.start()
                scheduled = True
            profiles = self._s._speaker_clusterer.get_speaker_profiles()
            return {
                "enabled": True,
                "mode": getattr(self._s._speaker_clusterer, "speaker_mode", "gender_fixed"),
                "speakers": profiles,
                "backfill_scheduled": scheduled,
                "pending_segments": pending_count,
            }

    def run_speaker_backfill(self) -> None:
        """이미 생성된 자막 구간 중 화자·성별 또는 실제 발화 시작점(onset) 정보가 비어 있는 구간을 백그라운드에서 소급 분석합니다."""
        with self._s._cond:
            if self._s.stop_flag or self._s._speaker_clusterer is None:
                return
            clusterer = self._s._speaker_clusterer
            pb = float(self._s.playback_sec)
            pending = [
                (
                    int(seg.index),
                    float(seg.start_sec),
                    float(seg.end_sec),
                    str(seg.source_text or ""),
                )
                for seg in self._s._segments
                if seg.index not in self._s._user_edited_indices
                and (
                    not (seg.speaker_gender or seg.voice_id)
                    or getattr(seg, "speech_onset_sec", None) is None
                )
            ]

        if not pending:
            return

        ahead_items = sorted((item for item in pending if item[2] >= pb - 3.0), key=lambda x: x[1])
        behind_items = sorted((item for item in pending if item[2] < pb - 3.0), key=lambda x: x[1])

        def _group_windows(
            items: list[tuple[int, float, float, str]]
        ) -> list[list[tuple[int, float, float, str]]]:
            windows: list[list[tuple[int, float, float, str]]] = []
            cur: list[tuple[int, float, float, str]] = []
            for item in items:
                if not cur:
                    cur = [item]
                    continue
                span = item[2] - cur[0][1]
                gap = item[1] - cur[-1][2]
                if span > 60.0 or gap > 14.0:
                    windows.append(cur)
                    cur = [item]
                else:
                    cur.append(item)
            if cur:
                windows.append(cur)
            return windows

        windows = _group_windows(ahead_items) + _group_windows(behind_items)
        any_updated = False
        try:
            with tempfile.TemporaryDirectory(prefix=f"substream_spk_{self._s.session_id}_") as tmp_dir:
                tmp_root = Path(tmp_dir)
                for w_idx, win_items in enumerate(windows):
                    with self._s._cond:
                        if self._s.stop_flag:
                            break
                    win_start = max(0.0, win_items[0][1] - 0.15)
                    win_end = max(win_start + 0.5, win_items[-1][2] + 0.15)
                    wav_path = tmp_root / f"backfill_{w_idx}.wav"
                    try:
                        extracted = self._s._extract_wav_with_refresh(
                            wav_path,
                            audio_filter=None,
                            start_sec=win_start,
                            duration_sec=win_end - win_start,
                        )
                    except Exception as exc:
                        logger.debug(
                            "화자 소급 분석 오디오 추출 생략 (%s %.1f~%.1fs): %s",
                            self._s.session_id,
                            win_start,
                            win_end,
                            exc,
                        )
                        continue

                    win_audio = load_wav_mono_16k(extracted)
                    speech_profile = (
                        compute_chunk_speech_profile(win_audio, 16000)
                        if win_audio is not None and win_audio.size > 0
                        else None
                    )

                    pending_events: list[dict[str, Any]] = []
                    for seg_idx, s_start, s_end, s_text in win_items:
                        with self._s._cond:
                            if self._s.stop_flag:
                                break
                            cur_seg = next((s for s in self._s._segments if s.index == seg_idx), None)
                            if cur_seg is None:
                                continue
                            need_speaker = not (cur_seg.speaker_gender or cur_seg.voice_id)
                            need_onset = getattr(cur_seg, "speech_onset_sec", None) is None

                        if not (need_speaker or need_onset):
                            continue

                        onset_sec = s_start
                        if need_onset and speech_profile is not None:
                            onset_sec = detect_speech_onset_in_profile(
                                s_start,
                                s_end,
                                text=s_text,
                                profile=speech_profile,
                                profile_start_sec=win_start,
                            )

                        eff_start = onset_sec if (need_onset and speech_profile is not None) else s_start
                        prof = None
                        if need_speaker:
                            local_start = max(0.0, eff_start - win_start)
                            local_end = max(local_start + 0.15, s_end - win_start)
                            prof = clusterer.assign_profile_from_wav_slice(
                                extracted,
                                local_start_sec=local_start,
                                local_end_sec=local_end,
                            )
                            self.maybe_capture_tts_ref_from_wav(
                                speaker=prof.speaker or "S1",
                                wav_path=extracted,
                                local_start_sec=local_start,
                                local_end_sec=local_end,
                                source_text=s_text,
                            )

                        with self._s._cond:
                            if self._s.stop_flag:
                                break
                            target = next((s for s in self._s._segments if s.index == seg_idx), None)
                            if target is None or target.index in self._s._user_edited_indices:
                                continue
                            seg_changed = False
                            if getattr(target, "speech_onset_sec", None) is None and speech_profile is not None:
                                target.speech_onset_sec = round(onset_sec, 3)
                                if onset_sec - target.start_sec >= 0.14 and onset_sec <= target.end_sec - 0.30:
                                    target.start_sec = round(onset_sec, 3)
                                seg_changed = True
                            if (
                                not (target.speaker_gender or target.voice_id)
                                and prof is not None
                                and (prof.speaker or prof.gender or prof.voice_id)
                            ):
                                target.speaker = prof.speaker
                                target.speaker_gender = prof.gender
                                target.voice_id = prof.voice_id
                                seg_changed = True
                            if not seg_changed:
                                continue
                            any_updated = True
                            pending_events.append(
                                {
                                    "type": "subtitle_update",
                                    "session_id": self._s.session_id,
                                    "segment": target.to_dict(),
                                }
                            )
                            if len(pending_events) >= 8:
                                for evt in pending_events:
                                    self._s._publish_locked(evt)
                                pending_events.clear()

                    if pending_events:
                        with self._s._cond:
                            if not self._s.stop_flag:
                                for evt in pending_events:
                                    self._s._publish_locked(evt)

                    for candidate in {wav_path, extracted}:
                        if isinstance(candidate, Path) and candidate.exists():
                            try:
                                candidate.unlink(missing_ok=True)
                            except OSError:
                                pass
        except Exception as exc:
            logger.debug("화자 소급 분석 백그라운드 워커 종료 (%s): %s", self._s.session_id, exc)
        finally:
            if any_updated and self._s._persistence_enabled:
                self._s._persist_state()

    def invalidate_speaker_cluster_ranges(self, ranges: list[tuple[str, float, float]]) -> None:
        if not ranges:
            return
        with self._s._speaker_ref_lock:
            for spk_key, r_start, r_end in ranges:
                clean_key = (spk_key or "S1").strip().upper() or "S1"
                self._s._speaker_refs.pop(clean_key, None)
                entries = self._s._speaker_cluster_refs.get(clean_key)
                if not entries:
                    continue
                kept: list[dict[str, Any]] = []
                for entry in entries:
                    wins = entry.get("scene_windows") or []
                    rem_wins = [
                        w for w in wins if (float(w[1]) < r_start - 0.5) or (float(w[0]) > r_end + 0.5)
                    ]
                    anchor = float(entry.get("anchor_start", -999.0))
                    anchor_hit = (r_start - 1.0) <= anchor <= (r_end + 1.0)
                    if rem_wins and not anchor_hit:
                        entry["scene_windows"] = rem_wins
                        kept.append(entry)
                if kept:
                    self._s._speaker_cluster_refs[clean_key] = kept
                else:
                    self._s._speaker_cluster_refs.pop(clean_key, None)

    def get_speaker_profiles(self) -> dict[str, dict[str, Any]]:
        """현재까지 감지된 화자·성별·추천 성우 매핑 테이블을 반환합니다."""
        with self._s._cond:
            if self._s._speaker_clusterer is None:
                return {}
            return self._s._speaker_clusterer.get_speaker_profiles()

    def get_speaker_analysis_state(self) -> dict[str, Any]:
        """소급 화자·성별 분석 진행 상태와 세그먼트별 최신 화자/성우 매핑을 반환합니다."""
        with self._s._cond:
            backfill_running = bool(
                self._s._speaker_backfill_thread is not None and self._s._speaker_backfill_thread.is_alive()
            )
            pending_count = sum(
                1
                for seg in self._s._segments
                if not (seg.speaker_gender or seg.voice_id) or getattr(seg, "speech_onset_sec", None) is None
            )
            profiles = (
                self._s._speaker_clusterer.get_speaker_profiles()
                if self._s._speaker_clusterer is not None
                else {}
            )
            segments = [
                {
                    "index": seg.index,
                    "start_sec": round(float(seg.start_sec), 3),
                    "end_sec": round(float(seg.end_sec), 3),
                    "speaker": seg.speaker,
                    "speaker_gender": seg.speaker_gender,
                    "voice_id": seg.voice_id,
                    **(
                        {"speech_onset_sec": round(float(seg.speech_onset_sec), 3)}
                        if getattr(seg, "speech_onset_sec", None) is not None
                        else {}
                    ),
                }
                for seg in self._s._segments
                if seg.speaker or seg.speaker_gender or seg.voice_id or getattr(seg, "speech_onset_sec", None) is not None
            ]
            return {
                "enabled": bool(self._s.options.enable_speaker_diarization),
                "mode": str(getattr(self._s.options, "speaker_diarization_mode", "gender_fixed") or "gender_fixed"),
                "backfill_running": backfill_running,
                "pending_segments": pending_count,
                "speakers": profiles,
                "segments": segments,
            }
