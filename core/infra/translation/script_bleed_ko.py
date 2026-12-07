"""한국어 번역문 내 일본어 가타카나 등 타 언어 문자 혼입(Script Bleed) 정화 유틸리티.

경량 다국어 번역 모델(Index-Translate-9B 등)이 영어 외래어를 한국어로 번역하던 중
'바レル'(barrel), 'カメラ'(camera)처럼 일본어 가타카나 토큰을 중간에 섞어 출력할 때
0ms 비용으로 자연스러운 한글 음차로 정제하고 타 문자 누수 여부를 판별합니다.
"""

from __future__ import annotations

import re

_HANGUL_SYLLABLE_RE = re.compile(r"[\uac00-\ud7af]")
_KATAKANA_RUN_RE = re.compile(r"[\u30a0-\u30ff]+")
_FOREIGN_CJK_BLEED_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff65-\uff9f]")
_MIXED_HANGUL_DEVANAGARI_RE = re.compile(r"[\u0900-\u097f][가-힣]|[가-힣][\u0900-\u097f]")
# '네ptune', '트립odal'처럼 한글 음절 직후 공백 없이 영문 소문자 2자 이상이 붙은 BPE 토큰 혼입 탐지
_MIXED_HANGUL_LOWER_LATIN_RE = re.compile(r"[\uac00-\ud7af][a-z]{2,}")
_PAREN_FOREIGN_GLOSS_RE = re.compile(
    r"\s*[\(\[（【][\s\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff65-\uff9f、，,;·/\-]+[\)\]）】]"
)

# Qwen/Index-Translate 백본에서 한국어 음절 직후 빈발하는 2음절 이상 고정 한자 혼입 치환표 (긴 패턴 우선)
_HANZI_COGNATE_REPAIR_PAIRS: tuple[tuple[str, str], ...] = (
    ("同义词", "동의어"),
    ("同義詞", "동의어"),
    ("동义词", "동의어"),
    ("동義詞", "동의어"),
    ("동义어", "동의어"),
    ("동義어", "동의어"),
    ("义词", "의어"),
    ("義詞", "의어"),
    ("形容词", "형용사"),
    ("动词", "동사"),
    ("名词", "명사"),
    ("副词", "부사"),
    ("代词", "대명사"),
)
_HANZI_COGNATE_RE = re.compile(
    "|".join(re.escape(src) for src, _ in sorted(_HANZI_COGNATE_REPAIR_PAIRS, key=lambda item: len(item[0]), reverse=True))
)
_HANZI_COGNATE_MAP: dict[str, str] = dict(_HANZI_COGNATE_REPAIR_PAIRS)

# 2글자 요음 및 외래어 표기 가타카나 -> 한글 음차 (긴 키 우선 매칭)
_KATAKANA_DIGRAPHS: dict[str, str] = {
    "キャ": "캬", "キュ": "큐", "キョ": "쿄",
    "シャ": "샤", "シュ": "슈", "ショ": "쇼", "シェ": "셰",
    "チャ": "차", "チュ": "추", "チョ": "초", "チェ": "체",
    "ニャ": "냐", "ニュ": "뉴", "ニョ": "뇨",
    "ヒャ": "햐", "ヒュ": "휴", "ヒョ": "효",
    "ミャ": "먀", "ミュ": "뮤", "ミョ": "묘",
    "リャ": "랴", "リュ": "류", "リョ": "료",
    "ギャ": "갸", "ギュ": "규", "ギョ": "교",
    "ジャ": "자", "ジュ": "주", "ジョ": "조", "ジェ": "제",
    "ビャ": "뱌", "ビュ": "뷰", "ビョ": "뵤",
    "ピャ": "퍄", "ピュ": "퓨", "ピョ": "표",
    "ファ": "파", "フィ": "피", "フェ": "페", "フォ": "포", "フュ": "퓨",
    "ティ": "티", "ディ": "디", "トゥ": "투", "ドゥ": "두",
    "テュ": "튜", "デュ": "듀",
    "ウィ": "위", "ウェ": "웨", "ウォ": "워",
    "ヴァ": "바", "ヴィ": "비", "ヴェ": "베", "ヴォ": "보", "ヴュ": "뷰",
    "ツァ": "차", "ツィ": "치", "ツェ": "체", "ツォ": "초",
    "イェ": "예", "キェ": "켸",
}

_KATAKANA_SINGLE: dict[str, str] = {
    "ア": "아", "イ": "이", "ウ": "우", "エ": "에", "オ": "오",
    "ァ": "아", "ィ": "이", "ゥ": "우", "ェ": "에", "ォ": "오",
    "カ": "카", "キ": "키", "ク": "쿠", "ケ": "케", "コ": "코",
    "サ": "사", "シ": "시", "ス": "스", "セ": "세", "ソ": "소",
    "タ": "타", "チ": "치", "ツ": "츠", "テ": "테", "ト": "토",
    "ナ": "나", "ニ": "니", "ヌ": "누", "ネ": "네", "ノ": "노",
    "ハ": "하", "ヒ": "히", "フ": "후", "ヘ": "헤", "ホ": "호",
    "マ": "마", "ミ": "미", "ム": "무", "メ": "메", "モ": "모",
    "ヤ": "야", "ユ": "유", "ヨ": "요",
    "ャ": "야", "ュ": "유", "ョ": "요",
    "ラ": "라", "リ": "리", "ル": "르", "レ": "레", "ロ": "로",
    "ワ": "와", "ヲ": "오", "ヴ": "브",
    "ガ": "가", "ギ": "기", "グ": "구", "ゲ": "게", "ゴ": "고",
    "ザ": "자", "ジ": "지", "ズ": "즈", "ゼ": "제", "ゾ": "조",
    "ダ": "다", "ヂ": "지", "ヅ": "즈", "デ": "데", "ド": "도",
    "バ": "바", "ビ": "비", "ブ": "부", "ベ": "베", "ボ": "보",
    "パ": "파", "ピ": "피", "プ": "푸", "ペ": "페", "ポ": "포",
    "ヵ": "카", "ヶ": "케", "ヮ": "와",
}


def _append_jongseong_if_open(syllables: list[str], jong_idx: int, fallback: str) -> None:
    """직전 한글 음절에 받침이 없으면 종성을 합치고, 불가하면 대체 음절을 추가합니다."""
    if syllables:
        prev = syllables[-1]
        if len(prev) == 1:
            code = ord(prev)
            if 0xAC00 <= code <= 0xD7A3 and (code - 0xAC00) % 28 == 0:
                syllables[-1] = chr(code + jong_idx)
                return
    syllables.append(fallback)


def katakana_to_hangul(text: str) -> str:
    """일본어 가타카나 문자열을 표준 한국어 음차(한글)로 변환합니다."""
    if not text:
        return ""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if i + 1 < n and text[i : i + 2] in _KATAKANA_DIGRAPHS:
            out.append(_KATAKANA_DIGRAPHS[text[i : i + 2]])
            i += 2
            continue
        ch = text[i]
        if ch == "ン":
            # 종성 ㄴ(idx=4) 결합
            _append_jongseong_if_open(out, 4, "응")
        elif ch == "ッ":
            # 촉음: 직전 음절 받침 ㅅ(idx=19) 결합
            _append_jongseong_if_open(out, 19, "")
        elif ch == "ー":
            # 일본어 장음 기호는 한국어 표기에서 생략
            pass
        elif ch == "・":
            out.append("·")
        elif ch in _KATAKANA_SINGLE:
            out.append(_KATAKANA_SINGLE[ch])
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def sanitize_korean_mixed_script_bleed(text: str, *, target_lang: str = "ko") -> str:
    """한국어 번역문 내부에 혼입된 일본어 가타카나·고정 한자 동계어 조각을 한글로 정화합니다."""
    clean = str(text or "")
    if not clean:
        return clean
    tgt_base = (target_lang or "ko").split("-")[0].strip().lower()
    if tgt_base != "ko":
        return clean
    # 한국어 음절이 없는 순수 원문 폴백은 건드리지 않음
    if not _HANGUL_SYLLABLE_RE.search(clean):
        return clean
    if _PAREN_FOREIGN_GLOSS_RE.search(clean):
        clean = _PAREN_FOREIGN_GLOSS_RE.sub("", clean).strip()
    if _HANZI_COGNATE_RE.search(clean):
        clean = _HANZI_COGNATE_RE.sub(lambda m: _HANZI_COGNATE_MAP.get(m.group(0), m.group(0)), clean)
    if _KATAKANA_RUN_RE.search(clean):
        clean = _KATAKANA_RUN_RE.sub(lambda m: katakana_to_hangul(m.group(0)), clean)
    return clean


def has_foreign_script_bleed(text: str, *, target_lang: str = "ko") -> bool:
    """한국어 출력에 남은 가나·한자 또는 한글 어미에 붙은 데바나가리 조각을 판별합니다."""
    tgt_base = (target_lang or "ko").split("-")[0].strip().lower()
    if tgt_base != "ko":
        return False
    clean = str(text or "").strip()
    if not clean:
        return False
    return bool(_FOREIGN_CJK_BLEED_RE.search(clean) or _MIXED_HANGUL_DEVANAGARI_RE.search(clean))


def has_mixed_hangul_latin_bleed(text: str, *, target_lang: str = "ko") -> bool:
    """한글 음절 직후 공백 없이 영문 소문자가 붙은 BPE 혼입('네ptune', '트립odal') 여부를 반환합니다."""
    tgt_base = (target_lang or "ko").split("-")[0].strip().lower()
    if tgt_base != "ko":
        return False
    clean = str(text or "").strip()
    if not clean:
        return False
    return bool(_MIXED_HANGUL_LOWER_LATIN_RE.search(clean))
