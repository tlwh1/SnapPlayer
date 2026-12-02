"""초단문·고빈도 단독 감탄사/맞장구 O(1) 결정적 바이패스 사전.

0.3~0.6초 길이의 문맥 비의존 단문("Yes.", "Okay.", "Cool.", "Perfect." 등)이
9B LLM 슬롯과 Quality Gate 왕복을 소모하지 않고 0ms에 한국어 구어·어조에 맞게
즉시 출력되도록 분리한 경량 조회 모듈입니다.
"""

from __future__ import annotations

import re
from typing import Optional

_TRAILING_PUNCT_RE = re.compile(r"([.!?~？！～〜]+)$")
_SPACE_COLLAPSE_RE = re.compile(r"\s+")

# (key_lower) -> {"polite": (평서/감탄, 의문), "casual": (평서/감탄, 의문)}
_EN_TO_KO_SHORT: dict[str, dict[str, tuple[str, str]]] = {
    "hi": {"polite": ("안녕하세요.", "네?"), "casual": ("안녕.", "응?")},
    "hello": {"polite": ("안녕하세요.", "여보세요?"), "casual": ("안녕.", "여보세요?")},
    "hey": {"polite": ("저기요.", "네?"), "casual": ("야.", "왜?")},
    "ok": {"polite": ("알겠어요.", "괜찮아요?"), "casual": ("알았어.", "괜찮아?")},
    "okay": {"polite": ("알겠어요.", "괜찮아요?"), "casual": ("알았어.", "괜찮아?")},
    "yes": {"polite": ("네.", "네?"), "casual": ("응.", "응?")},
    "yeah": {"polite": ("네.", "그래요?"), "casual": ("응.", "그래?")},
    "yep": {"polite": ("네.", "네?"), "casual": ("응.", "응?")},
    "yup": {"polite": ("네.", "네?"), "casual": ("응.", "응?")},
    "no": {"polite": ("아니요.", "아니요?"), "casual": ("아니.", "아니?")},
    "nope": {"polite": ("아니요.", "아니요?"), "casual": ("아니.", "아니?")},
    "cool": {"polite": ("좋아요.", "괜찮아요?"), "casual": ("좋아.", "괜찮아?")},
    "nice": {"polite": ("좋네요.", "좋죠?"), "casual": ("좋다.", "좋지?")},
    "great": {"polite": ("좋아요.", "좋죠?"), "casual": ("좋아.", "좋지?")},
    "awesome": {"polite": ("멋져요!", "최고죠?"), "casual": ("멋져!", "최고지?")},
    "perfect": {"polite": ("완벽해요.", "완벽하죠?"), "casual": ("완벽해.", "완벽하지?")},
    "thanks": {"polite": ("고마워요.", "고마워요."), "casual": ("고마워.", "고마워.")},
    "thank you": {"polite": ("감사합니다.", "감사합니다."), "casual": ("고마워.", "고마워.")},
    "sorry": {"polite": ("죄송해요.", "뭐라고요?"), "casual": ("미안해.", "뭐?")},
    "excuse me": {"polite": ("실례합니다.", "실례지만요?"), "casual": ("실례.", "잠깐만?")},
    "really": {"polite": ("정말이에요.", "정말요?"), "casual": ("진짜야.", "진짜?")},
    "wait": {"polite": ("잠깐만요.", "잠깐만요?"), "casual": ("잠깐.", "잠깐?")},
    "bye": {"polite": ("안녕히 가세요.", "안녕히 가세요."), "casual": ("잘 가.", "잘 가.")},
    "goodbye": {"polite": ("안녕히 계세요.", "안녕히 계세요."), "casual": ("잘 가.", "잘 가.")},
    # 단독 추임새/허밍은 두 글자 '음음' 대신 한 글자를 길게 여운 있게 잇는 '음...'으로 자연스럽게 처리
    "mm-hmm": {"polite": ("음...", "음?"), "casual": ("음...", "음?")},
    "mmhmm": {"polite": ("음...", "음?"), "casual": ("음...", "음?")},
    "mhm": {"polite": ("음...", "음?"), "casual": ("음...", "음?")},
    "hmm": {"polite": ("음...", "음?"), "casual": ("음...", "음?")},
    "hmmm": {"polite": ("음...", "음?"), "casual": ("음...", "음?")},
    "mmm": {"polite": ("음...", "음?"), "casual": ("음...", "음?")},
}

_JA_TO_KO_SHORT: dict[str, dict[str, tuple[str, str]]] = {
    "はい": {"polite": ("네.", "네?"), "casual": ("응.", "응?")},
    "うん": {"polite": ("네.", "네?"), "casual": ("응.", "응?")},
    "いいえ": {"polite": ("아니요.", "아니요?"), "casual": ("아니.", "아니?")},
    "ありがとう": {"polite": ("고마워요.", "고마워요."), "casual": ("고마워.", "고마워.")},
    "ありがとうございます": {"polite": ("감사합니다.", "감사합니다."), "casual": ("고마워.", "고마워.")},
    "すみません": {"polite": ("죄송해요.", "저기요?"), "casual": ("미안.", "저기?")},
    "ごめん": {"polite": ("미안해요.", "미안해요."), "casual": ("미안.", "미안.")},
    "なるほど": {"polite": ("그렇군요.", "그렇군요?"), "casual": ("그렇구나.", "그렇구나?")},
}


def _glossary_mentions_token(glossary: Optional[str], normalized_core: str) -> bool:
    if not glossary or not normalized_core:
        return False
    low = normalized_core.casefold()
    for line in str(glossary).splitlines():
        left, sep, _ = line.partition("=")
        if sep and left.strip().casefold() == low:
            return True
    return False


def lookup_short_utterance_translation(
    source_text: Optional[str],
    *,
    source_lang: Optional[str],
    target_lang: Optional[str],
    register: Optional[str] = None,
    glossary: Optional[str] = None,
) -> Optional[str]:
    """문맥 비의존 초단문 감탄사·맞장구에 대해 LLM 호출 없는 O(1) 번역을 반환합니다."""
    raw = str(source_text or "").strip()
    if not raw or len(raw) > 22:
        return None
    tgt_base = (target_lang or "ko").strip().lower().split("-")[0].split("_")[0]
    if tgt_base != "ko":
        return None
    src_base = (source_lang or "").strip().lower().split("-")[0].split("_")[0]

    collapsed = _SPACE_COLLAPSE_RE.sub(" ", raw)
    is_question = collapsed.endswith(("?", "？"))
    core = _TRAILING_PUNCT_RE.sub("", collapsed).strip().rstrip("。、，,")
    if not core:
        return None

    core_low = core.lower()
    if src_base in ("", "en"):
        entry = _EN_TO_KO_SHORT.get(core_low)
    elif src_base == "ja":
        entry = _JA_TO_KO_SHORT.get(core)
    else:
        return None

    if entry is None:
        return None
    if _glossary_mentions_token(glossary, core):
        return None

    reg_key = "casual" if str(register or "").strip().lower() == "casual" else "polite"
    stmt_val, q_val = entry[reg_key]
    return q_val if is_question else stmt_val
