"""실시간 스트리밍 청크 경계 Word-Timeline 봉합(SSOT) 및 Tail Holdback 코디네이터.

`LivePlayerSession`에서 청크 경계의 문장 단위 중복/누락 땜질 대신
단어 타임스탬프 기반 `TimeAwareWordStitcher`와 `split_committed_and_holdback_words`를
단일 상태 머신으로 관리합니다.
"""
from __future__ import annotations

from typing import Optional, Sequence

from core.domain.models import AsrSegment, AsrWord
from core.infra.asr.vad_segmenter import (
    default_max_chars_for_lang,
    is_cjk_language,
    split_words_to_cues,
)
from core.infra.asr.word_stitcher import (
    TimeAwareWordStitcher,
    split_committed_and_holdback_words,
)


def _word_mid(word: AsrWord) -> float:
    return 0.5 * (float(word.start_sec) + float(word.end_sec))


def _trim_tail_window(words: Sequence[AsrWord], window_sec: float = 7.0) -> list[AsrWord]:
    items = list(words or [])
    if not items:
        return []
    cutoff = float(items[-1].end_sec) - max(1.0, float(window_sec))
    start_idx = 0
    for idx in range(len(items) - 1, -1, -1):
        if float(items[idx].end_sec) < cutoff:
            start_idx = idx + 1
            break
    return items[start_idx:]


def _segments_have_words(segments: Sequence[AsrSegment]) -> bool:
    return bool(segments) and all(bool(getattr(s, "words", None)) for s in segments)


class ChunkWordBoundaryCoordinator:
    """청크 간 연속 단어 타임라인 봉합과 미완결 꼬리 보류(Holdback)를 담당합니다."""

    def __init__(
        self,
        *,
        stitcher: Optional[TimeAwareWordStitcher] = None,
        holdback_sec: float = 1.6,
        max_holdback_sec: float = 4.2,
        silence_flush_margin_sec: float = 0.65,
        tail_keep_sec: float = 7.0,
    ) -> None:
        self._stitcher = stitcher or TimeAwareWordStitcher()
        self.holdback_sec = float(holdback_sec)
        self.max_holdback_sec = float(max_holdback_sec)
        self.silence_flush_margin_sec = float(silence_flush_margin_sec)
        self.tail_keep_sec = float(tail_keep_sec)

        self.holdback_words: list[AsrWord] = []
        self.holdback_lang: str = ""
        self.holdback_meta: tuple[str, str, str] = ("", "", "")
        self.committed_tail_words: list[AsrWord] = []
        self.last_chunk_end_sec: Optional[float] = None

    def reset(self) -> None:
        """Seek·백필 점프·에포크 전환 시 모든 경계 보류·꼬리 상태를 초기화합니다."""
        self.holdback_words.clear()
        self.holdback_lang = ""
        self.holdback_meta = ("", "", "")
        self.committed_tail_words.clear()
        self.last_chunk_end_sec = None

    def has_continuous_anchor(self, chunk_start: float) -> bool:
        """직전 청크와 연속 구간이며 단어 봉합 앵커(보류 또는 확정 꼬리)가 있는지 반환합니다."""
        if self.last_chunk_end_sec is None:
            return False
        if abs(float(chunk_start) - float(self.last_chunk_end_sec)) > 2.5:
            return False
        return bool(self.holdback_words or self.committed_tail_words)

    def _rebuild_segments_from_words(
        self,
        words: Sequence[AsrWord],
        template_segments: Sequence[AsrSegment],
        *,
        language: str,
        default_meta: tuple[str, str, str] = ("", "", ""),
    ) -> list[AsrSegment]:
        word_list = list(words or [])
        if not word_list:
            return []
        eff_lang = (
            language
            or (template_segments[0].language if template_segments else "")
            or self.holdback_lang
            or "en"
        )
        max_chars = default_max_chars_for_lang(eff_lang) if is_cjk_language(eff_lang) else 78

        # 템플릿 세그먼트에 복수 화자가 있으면 화자 전환 경계를 먼저 분리해 큐 병합을 방지
        distinct_speakers = {getattr(s, "speaker", "") for s in (template_segments or []) if getattr(s, "speaker", "")}
        if len(distinct_speakers) > 1:
            word_groups: list[tuple[str, list[AsrWord]]] = []
            for w in word_list:
                ref = self._find_nearest_template(float(w.start_sec), float(w.end_sec), template_segments)
                spk = (getattr(ref, "speaker", "") if ref is not None else "") or default_meta[0]
                if not word_groups or word_groups[-1][0] != spk:
                    word_groups.append((spk, [w]))
                else:
                    word_groups[-1][1].append(w)
        else:
            word_groups = [("", word_list)]

        rebuilt: list[AsrSegment] = []
        next_idx = 1
        for _group_spk, group_words in word_groups:
            cues = split_words_to_cues(
                group_words,
                lang=eff_lang,
                max_dur=5.4,
                pause_gap=0.45,
                max_chars=max_chars,
            )
            if not cues:
                continue
            for c_start, c_end, c_text, _avg_p, c_words in cues:
                cleaned = (c_text or "").strip()
                if not cleaned:
                    continue
                ref = self._find_nearest_template(float(c_start), float(c_end), template_segments)
                spk = getattr(ref, "speaker", "") if ref is not None else default_meta[0]
                gender = getattr(ref, "speaker_gender", "") if ref is not None else default_meta[1]
                voice_id = getattr(ref, "voice_id", "") if ref is not None else default_meta[2]
                avg_lp = getattr(ref, "avg_logprob", None) if ref is not None else None
                no_sp = getattr(ref, "no_speech_prob", None) if ref is not None else None
                rebuilt.append(
                    AsrSegment(
                        index=next_idx,
                        start_sec=round(float(c_start), 3),
                        end_sec=round(max(float(c_start) + 0.05, float(c_end)), 3),
                        text=cleaned,
                        language=eff_lang,
                        avg_logprob=avg_lp,
                        no_speech_prob=no_sp,
                        words=list(c_words),
                        speaker=spk,
                        speaker_gender=gender,
                        voice_id=voice_id,
                        speech_onset_sec=round(float(c_start), 3),
                    )
                )
                next_idx += 1
        return rebuilt

    @staticmethod
    def _find_nearest_template(
        start_sec: float,
        end_sec: float,
        templates: Sequence[AsrSegment],
    ) -> Optional[AsrSegment]:
        if not templates:
            return None
        mid = 0.5 * (start_sec + end_sec)
        best: Optional[AsrSegment] = None
        best_score = -1e9
        for seg in templates:
            ov = min(float(seg.end_sec), end_sec) - max(float(seg.start_sec), start_sec)
            dist = abs(0.5 * (float(seg.start_sec) + float(seg.end_sec)) - mid)
            score = ov * 4.0 - dist
            if score > best_score:
                best_score = score
                best = seg
        return best

    def reconcile_leading_segments(
        self,
        segments: Sequence[AsrSegment],
        *,
        chunk_start: float,
        language: str = "",
    ) -> list[AsrSegment]:
        """새 청크 선두 세그먼트들을 직전 보류 꼬리·확정 꼬리와 단어 단위로 단일 봉합합니다."""
        seg_list = list(segments or [])
        if not seg_list:
            return []
        if not self.has_continuous_anchor(chunk_start):
            return seg_list
        if not _segments_have_words(seg_list):
            return seg_list

        # 대용량 청크(90~360s)에서 이음매 구간(chunk_start + 6.5s)만 국소 재정렬해
        # 후속 세그먼트의 발화 시작점(speech_onset_sec)·화자 프로파일을 원본 그대로 보존
        seam_limit = float(chunk_start) + 6.5
        split_idx = 0
        for idx, s in enumerate(seg_list):
            if float(s.start_sec) > seam_limit and split_idx >= 1:
                break
            split_idx = idx + 1
        head_segs = seg_list[:split_idx]
        rest_segs = seg_list[split_idx:]

        eff_lang = language or head_segs[0].language or self.holdback_lang or "en"
        next_words: list[AsrWord] = []
        for s in head_segs:
            next_words.extend(s.words)

        saved_meta = self.holdback_meta
        # 시간 순서(committed_tail -> holdback -> next)대로 먼저 기발행 오버랩을 제거한 뒤 보류 꼬리와 봉합
        cleaned_next = next_words
        if self.committed_tail_words:
            cleaned_next = self._stitcher.stitch(
                self.committed_tail_words,
                cleaned_next,
                allow_trim_prev=False,
                boundary_sec=chunk_start,
                language=eff_lang,
            ).kept_next

        if self.holdback_words:
            # 직전 청크의 보류 구간보다 앞선 미발행 단어가 새 청크 오버랩에서 뒤늦게 복구된 경우 누락 없이 보존
            hold_start = float(self.holdback_words[0].start_sec)
            pre_holdback_words = [
                w for w in cleaned_next if float(w.end_sec) <= hold_start - 0.15
            ]
            tail_candidates = [
                w for w in cleaned_next if float(w.end_sec) > hold_start - 0.15
            ]
            # 보류 꼬리는 아직 발행되지 않았으므로 Center-Crop(allow_trim_prev=True)으로 최적 봉합
            stitched_tail = self._stitcher.stitch(
                self.holdback_words,
                tail_candidates,
                allow_trim_prev=True,
                boundary_sec=chunk_start,
                language=eff_lang,
            ).merged
            final_words = [*pre_holdback_words, *stitched_tail]
            self.holdback_words.clear()
        else:
            final_words = cleaned_next

        rebuilt_head = self._rebuild_segments_from_words(
            final_words,
            head_segs,
            language=eff_lang,
            default_meta=saved_meta,
        )
        return [*rebuilt_head, *rest_segs]

    def apply_trailing_holdback(
        self,
        segments: Sequence[AsrSegment],
        *,
        chunk_end: float,
        is_final_chunk: bool,
        language: str = "",
    ) -> list[AsrSegment]:
        """청크 끝 미완결 꼬리를 다음 청크로 이월하고 확정 구간만 세그먼트로 반환합니다."""
        seg_list = list(segments or [])
        self.last_chunk_end_sec = float(chunk_end)
        if not seg_list:
            return []
        if not _segments_have_words(seg_list):
            return seg_list

        eff_lang = language or seg_list[-1].language or "en"
        if is_final_chunk:
            self.holdback_words.clear()
            tail_added = [w for s in seg_list for w in s.words]
            if tail_added:
                self.committed_tail_words = _trim_tail_window(
                    [*self.committed_tail_words, *tail_added],
                    window_sec=self.tail_keep_sec,
                )
            return seg_list

        # Holdback 대상(청크 끝 max_holdback_sec + 여유 1.5s 이내) 세그먼트만 국소 분리
        tail_cutoff = float(chunk_end) - max(self.max_holdback_sec + 1.5, 5.5)
        tail_seg_idx = len(seg_list)
        for idx in range(len(seg_list) - 1, -1, -1):
            if float(seg_list[idx].end_sec) < tail_cutoff:
                break
            tail_seg_idx = idx
        front_segs = seg_list[:tail_seg_idx]
        tail_segs = seg_list[tail_seg_idx:]

        tail_words: list[AsrWord] = []
        speaker_breaks_set: set[int] = set()
        prev_spk: Optional[str] = None
        for s in tail_segs:
            cur_spk = (getattr(s, "speaker", "") or "").strip()
            if tail_words and prev_spk and cur_spk and cur_spk != prev_spk:
                speaker_breaks_set.add(len(tail_words))
            tail_words.extend(s.words)
            if cur_spk:
                prev_spk = cur_spk

        committed_words, hold_words = split_committed_and_holdback_words(
            tail_words,
            chunk_end_sec=float(chunk_end),
            is_final_chunk=False,
            holdback_sec=self.holdback_sec,
            max_holdback_sec=self.max_holdback_sec,
            silence_flush_margin_sec=self.silence_flush_margin_sec,
            language=eff_lang,
            speaker_breaks=frozenset(speaker_breaks_set) if speaker_breaks_set else None,
        )

        if hold_words:
            last_seg = tail_segs[-1]
            self.holdback_words = list(hold_words)
            self.holdback_lang = eff_lang
            self.holdback_meta = (
                getattr(last_seg, "speaker", ""),
                getattr(last_seg, "speaker_gender", ""),
                getattr(last_seg, "voice_id", ""),
            )
        else:
            self.holdback_words.clear()

        front_words = [w for s in front_segs for w in s.words]
        if front_words or committed_words:
            self.committed_tail_words = _trim_tail_window(
                [*self.committed_tail_words, *front_words, *committed_words],
                window_sec=self.tail_keep_sec,
            )

        if not hold_words:
            return seg_list
        if not committed_words:
            return front_segs

        rebuilt_tail = self._rebuild_segments_from_words(
            committed_words,
            tail_segs,
            language=eff_lang,
        )
        return [*front_segs, *rebuilt_tail]

    def record_committed_segments(
        self,
        segments: Sequence[AsrSegment],
        *,
        chunk_end: Optional[float] = None,
    ) -> None:
        """중간 스트리밍 배치 발행 시 확정된 단어 꼬리를 갱신합니다."""
        if chunk_end is not None:
            self.last_chunk_end_sec = float(chunk_end)
        added: list[AsrWord] = []
        for s in (segments or []):
            if getattr(s, "words", None):
                added.extend(s.words)
        if added:
            self.committed_tail_words = _trim_tail_window(
                [*self.committed_tail_words, *added],
                window_sec=self.tail_keep_sec,
            )

    def drain_holdback_as_segments(self, *, language: str = "") -> list[AsrSegment]:
        """다음 청크가 무음이거나 세션 종료 시 남아있는 보류 단어를 유실 없이 방출합니다."""
        if not self.holdback_words:
            return []
        words = list(self.holdback_words)
        eff_lang = language or self.holdback_lang or "en"
        meta = self.holdback_meta
        self.holdback_words.clear()
        self.committed_tail_words = _trim_tail_window(
            [*self.committed_tail_words, *words],
            window_sec=self.tail_keep_sec,
        )
        return self._rebuild_segments_from_words(
            words,
            [],
            language=eff_lang,
            default_meta=meta,
        )
