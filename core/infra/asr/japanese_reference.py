"""Resolve Japanese ASR spellings corroborated by overlapping captions."""
import re
from dataclasses import replace
from os.path import commonprefix

from core.domain.models import AsrSegment

_SATO = re.compile(r"(?:佐[藤藂]|砂[頭头東])(?!さん|氏|君|くん|様|ちゃん|先生)")
_TERMS = re.compile(r"砂糖|佐[藤藂]")
_FOOD = re.compile(r"調味料|醤油|みりん|味醂|胡椒|豆板醤|甜麺醤|小麦粉|大さじ|小さじ|グラニュー糖")


_APPLICATION = re.compile(r"(?:[、。\s]|はい|ええ|あの)*応募しました")
_OPENING = "オープンしました"


def resolve_sugar(segment: AsrSegment, references: tuple[AsrSegment, ...]) -> AsrSegment:
    if not references or not _SATO.search(segment.text):
        return segment
    nearby = [r for r in references if r.start_sec < segment.end_sec and r.end_sec > segment.start_sec]
    if not nearby or any("佐藤" in r.text or "佐藂" in r.text for r in nearby):
        return segment
    text = segment.text
    for match in _SATO.finditer(segment.text):
        left, right = text[:match.start()][::-1], text[match.end():]
        for cue in nearby:
            # Whisper can also confuse the particle immediately after a malformed
            # ingredient. In that case require six exact characters after it.
            if any(
                len(commonprefix([left, cue.text[:hit.start()][::-1]])) +
                len(commonprefix([right, cue.text[hit.end():]])) >= 6
                or (match[0].startswith("砂") and right.startswith("だ") and cue.text[hit.end():].startswith("が")
                    and len(commonprefix([right[1:], cue.text[hit.end()+1:]])) >= 6)
                for hit in re.finditer("砂糖", cue.text)
            ):
                text = text[:match.start()] + "砂糖" + text[match.end():]
                break
    if text == segment.text:
        return segment
    # Word-aligned retranslation may split between the two kanji. Project the
    # same-length spelling change onto the original word boundaries.
    words = []
    cursor = 0
    for word in segment.words:
        token = word.text.strip()
        pos = segment.text.find(token, cursor)
        if pos < 0:
            return segment
        cursor = pos + len(token)
        words.append(replace(word, text=word.text.replace(token, text[pos:cursor], 1)) if token else word)
    return replace(segment, text=text, words=words)


def select_sato_references(segments) -> tuple[AsrSegment, ...]:
    rows = [s for s in segments if isinstance(s, AsrSegment) and (s.language or "").startswith("ja")]
    selected = []
    for i, cue in enumerate(rows):
        if not _TERMS.search(cue.text):
            continue
        # Keep competing names as vetoes. Require an independent ingredient or
        # measurement near the reference before accepting its sugar spelling.
        if "佐藤" in cue.text or "佐藂" in cue.text or any(
            abs(r.start_sec - cue.start_sec) <= 15 and _FOOD.search(r.text)
            for r in rows[max(0, i-4):i+5]
        ):
            selected.append(cue)
    return tuple(selected)


def select_application_references(segments) -> tuple[AsrSegment, ...]:
    return tuple(
        cue for cue in segments
        if isinstance(cue, AsrSegment) and (cue.language or "").startswith("ja")
        and ("応募しました" in cue.text or _OPENING in cue.text)
    )


def resolve_application(segment: AsrSegment, references: tuple[AsrSegment, ...]) -> AsrSegment:
    start = segment.text.find(_OPENING)
    if start < 8 or not references:
        return segment
    nearby = [cue for cue in references if cue.start_sec < segment.end_sec and cue.end_sec > segment.start_sec]
    if any(_OPENING in cue.text for cue in nearby):
        return segment
    left = segment.text[:start].rstrip("、。 \u3000")
    if not any(
        len(commonprefix([left[::-1], cue.text[:match.start()][::-1]])) >= 8
        for cue in nearby
        for match in _APPLICATION.finditer(cue.text)
    ):
        return segment

    end = start + len("オープン")
    text = segment.text[:start] + "応募" + segment.text[end:]
    if not segment.words:
        return replace(segment, text=text)

    words = list(segment.words)
    cursor = 0
    hits = []
    for index, word in enumerate(words):
        token = word.text.strip()
        pos = segment.text.find(token, cursor)
        if pos < 0:
            return segment
        cursor = pos + len(token)
        if pos < end and cursor > start:
            hits.append((index, pos, cursor))
    if not hits or hits[0][1] > start or hits[-1][2] < end:
        return segment
    first, start_pos, _ = hits[0]
    last, _, end_pos = hits[-1]
    corrected_word = replace(
        words[first],
        text=segment.text[start_pos:start] + "応募" + segment.text[end:end_pos],
        end_sec=words[last].end_sec,
    )
    return replace(segment, text=text, words=[*words[:first], corrected_word, *words[last + 1:]])

