"""Resolve satō only when an overlapping Japanese caption corroborates its spelling."""
import re
from dataclasses import replace
from os.path import commonprefix

from core.domain.models import AsrSegment

_SATO = re.compile(r"(?:佐[藤藂]|砂[頭头東])(?!さん|氏|君|くん|様|ちゃん|先生)")
_TERMS = re.compile(r"砂糖|佐[藤藂]")
_FOOD = re.compile(r"調味料|醤油|みりん|味醂|胡椒|豆板醤|甜麺醤|小麦粉|大さじ|小さじ|グラニュー糖")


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

