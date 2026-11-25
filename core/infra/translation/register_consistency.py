"""자막 번역 어조(존댓말/반말) 일관성 추적 및 비파괴적 어미 정규화 모듈.

동일 화자(또는 단독 나레이션)가 배치 경계·컨텍스트 단절로 인해
'해요체(~해요/~예요)'와 '반말(~어/~야)' 사이를 불규칙하게 오가는 현상을 방지하기 위해,
1) 이중언어 직전 문맥(`원문 => 한국어 번역문`) 포맷팅,
2) 화자별 말투 락(`SpeakerRegisterTracker`) 추론·유지,
3) 명백한 한국어 종결어미 이탈만 교정하는 안전 정규화기를 제공합니다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from core.infra.translation.prompt_utils import normalize_korean_future_spelling
from core.infra.translation.register_policy import (
    JA_CASUAL_END_RE as _JA_CASUAL_END_RE,
    JA_POLITE_END_RE as _JA_POLITE_END_RE,
    RegisterDecision,
    detect_explicit_source_register,
)

_STAGE_TAG_ONLY_RE = re.compile(r"^[\[(].*[\])]$")
_TRAILING_PUNCT_RE = re.compile(r"(?P<body>.*?)(?P<punct>[,.?!~\s\"”’\)\]]*)$", re.DOTALL)

# 한국어 요체 종결 중 명사 어근('-요') 오탐 방지 목록
_NOMINAL_YO_STEMS = (
    "필요", "주요", "개요", "재료", "수요", "음료", "연료", "원료",
    "치료", "완료", "종료", "진료", "강요", "중요", "요요", "교요",
    "월요", "화요", "수요", "목요", "금요", "토요", "일요",
)

# 명사+조사('-해', '-와') 오탐 방지: 연결/후치사로 끝나는 어절은 반말 종결이 아님
_NON_CASUAL_CONNECTIVE_TOKENS: frozenset[str] = frozenset(
    {
        "위해", "대해", "통해", "관해", "향해", "인해", "비해",
        "위하여", "대하여", "통하여", "관하여", "향하여", "인하여", "비하여",
    }
)

# 1) 명백한 해요체/하십시오체 탐지 패턴 (마지막 공백 구분 어절 기준)
_POLITE_END_RE = re.compile(
    r"(?:"
    r"[가-힣]+(?:습니다|ㅂ니다|습니까|ㅂ니까|십시오|시죠|세요|셔요|드려요|주세요|마세요)"
    r"|[가-힣]*(?:아니|이)?에요|[가-힣]*(?:거|아니|[가-힣])예요"
    r"|[가-힣]*(?:해요|돼요|봐요|줘요|와요|가요|써요|커요|타요|사요|자요|파요|차요|네요|죠|거요|때요)"
    r"|[가-힣]+(?:어요|아요|여요|워요|라요|나요|까요|군요|래요|대요|잖아요|거든요|던데요|는데요|은데요|ㄴ데요|인데요|데요|게요|려요|져요|쳐요|켜요|펴요|혀요|고요|서요|도요)"
    r"|[가-힣]+(?:까지|에도|처럼|보다|지만|니까|면서|으면|면|이고|라서|에서|부터|한테|께|랑|하고|말고|으로|때|들|은|는)요"
    r"|[가-힣]{2,}이요|[가-힣]+거요"
    r")$"
)

# 2) 명백한 반말(해체/해라체) 종결 탐지 패턴 (단순 명사 어말과 구별)
_COMMON_HAE_PREDICATE_STEMS = (
    "필요|유용|가능|불가능|중요|충분|궁금|미안|사랑|고민|생각|기대|사용|추천|촬영|편집|"
    "설명|준비|시작|확인|연결|선택|유지|포함|제공|비교|부족|만족|편리|불편|완벽|간단|"
    "복잡|분명|확실|유명|특별|이상|비슷|다양|어색|익숙|신선|조용|깨끗|따뜻|시원|안전|"
    "위험|행복|지루|심심|피곤|건강|대단|솔직|좋아|싫어|해야"
)
_CASUAL_YA_NOUNS = (
    "아니|거|이거|그거|저거|뭐|진짜|가짜|최고|누구|여기|거기|저기|어디|"
    "하나|번째|마찬가지|친구|문제|차이"
)
_NON_CASUAL_YA_NOUNS: frozenset[str] = frozenset(
    {"야", "광야", "황야", "심야", "금야", "백야", "가야", "마야", "인야", "밤야", "우야"}
)


def _is_vowel_ending_casual_ya(token: str) -> bool:
    """받침 없는 한글 명사+서술격 '-야'(예: 가지야, 하나야, 카메라야)인지 판별합니다."""
    if not token.endswith("야") or len(token) < 2 or token.endswith("이야"):
        return False
    if token in _NON_CASUAL_YA_NOUNS:
        return False
    prev_ch = token[-2]
    code = ord(prev_ch) - 0xAC00
    return 0 <= code <= 11171 and (code % 28) == 0

_CASUAL_END_RE = re.compile(
    r"(?:"
    r"[가-힣]*(?:했|였|었|았|겠|졌|됐|왔|갔|났|봤|줬|섰|셨|잤|컸|썼|껐|떴|찼|팠|탔|샀|렸|겼|녔|쳤|켰|폈|혔|있|없)(?:어|지|다|네|구나)"
    r"|(?:좋|많|적|작|낮|높|넓|좁|짧|맞|같|괜찮|그렇|않)아"
    r"|(?:싫|크|길|멀|적|덜|있|없)어"
    r"|[가-힣]*(?:최고|대박|좋|싫|맞|같|괜찮|그렇|예쁘|바쁘|슬프|기쁘|귀엽|멋지|재밌|맛있|편하|유용하|필요하|가능하|중요하)네"
    r"|(?:아파|예뻐|바빠|슬퍼|기뻐|무서워|추워|더워|쉬워|어려워|달라|몰라|알아|괜찮아|그래|싫어)"
    r"|[가-힣]*(?:잖아|거든|던데|는데|더라고|할게|줄게|갈게|볼게|올게|먹을게|할래|갈래|볼래|줄래|먹을래)"
    rf"|[가-힣]*(?:{_COMMON_HAE_PREDICATE_STEMS})해"
    r"|[가-힣]+(?:어야|아야|여야|해야|돼|해|줘|봐|냐|니)"
    r"|(?:돼|줘|봐)"
    r"|(?:이리|다녀|가져|들어|갔다)와"
    rf"|(?:{_CASUAL_YA_NOUNS})야"
    r"|[A-Za-z0-9]+야"
    r"|[가-힣]+이야"
    r"|[가-힣]*(?:있다|없다|같다|싶다|좋다|싫다|된다|한다|온다|간다)"
    r")$"
)


def _has_jongseong(ch: str) -> bool:
    code = ord(ch) - 0xAC00
    if 0 <= code <= 11171:
        return (code % 28) != 0
    return False


def format_bilingual_context_entry(
    source_text: str,
    translated_text: str = "",
    speaker: str = "",
) -> str:
    """`[Previous Context]` 에 원문과 확정된 한국어 번역문(어조 기준점)을 1줄로 병기합니다."""
    src = re.sub(r"\s+", " ", (source_text or "").strip())
    tgt = re.sub(r"\s+", " ", (translated_text or "").strip())
    spk = (speaker or "").strip()
    if not src or _STAGE_TAG_ONLY_RE.fullmatch(src):
        return ""
    if tgt and _STAGE_TAG_ONLY_RE.fullmatch(tgt):
        return ""
    prefix = f"[{spk}] " if spk else ""
    if tgt and tgt != src:
        return f"{prefix}{src} => {tgt}"
    return f"{prefix}{src}"


def _is_past_or_exist_stem(ch: str) -> bool:
    code = ord(ch) - 0xAC00
    if 0 <= code <= 11171:
        return (code % 28) == 20 or ch in ("있", "없")
    return False


# 3음절 이상 토큰에서 종성 없는 모음(ㅏ/ㅐ/ㅓ/ㅔ/ㅕ/ㅘ/ㅝ) + '요'로 끝나는 일반 해체 존댓말 판별
_OPEN_AEO_JUNGSEONG: frozenset[int] = frozenset({0, 1, 4, 5, 6, 9, 14})


def _is_open_aeo_polite_token(token: str) -> bool:
    if len(token) < 3 or not token.endswith("요"):
        return False
    prev_ch = token[-2]
    code = ord(prev_ch) - 0xAC00
    if not (0 <= code <= 11171):
        return False
    jong = code % 28
    jung = (code // 28) % 21
    return jong == 0 and jung in _OPEN_AEO_JUNGSEONG


def _is_bnida_polite_token(token: str) -> bool:
    """받침 'ㅂ'(종성 17) + '니다/니까' 형태(예: 감사합니다, 감사드립니다, 됩니다, 갑니다)를 정확히 판별합니다."""
    if len(token) < 3 or not token.endswith(("니다", "니까")):
        return False
    stem_ch = token[-3]
    code = ord(stem_ch) - 0xAC00
    return 0 <= code <= 11171 and (code % 28) == 17


def _detect_clause_register(clause: str) -> Optional[str]:
    clean = (clause or "").strip()
    if not clean or "..." in clean[-4:] or "…" in clean[-2:]:
        return None
    if _STAGE_TAG_ONLY_RE.fullmatch(clean):
        return None

    m = _TRAILING_PUNCT_RE.match(clean)
    body = (m.group("body") if m else clean).strip()
    if not body:
        return None
    last_tok = re.split(r"\s+", body)[-1]
    if not re.search(r"[가-힣]", last_tok):
        return None

    # 명사 '-요' 및 전치사성 연결어('위해/대해/통해' 등) 오탐 제외
    if any(last_tok.endswith(stem) for stem in _NOMINAL_YO_STEMS):
        return None
    if last_tok in _NON_CASUAL_CONNECTIVE_TOKENS:
        return None

    if _POLITE_END_RE.fullmatch(last_tok) or _is_open_aeo_polite_token(last_tok) or _is_bnida_polite_token(last_tok):
        return "polite"

    # '-이야'는 직전 음절에 받침이 있을 때만, '-야'는 받침 없는 명사일 때 서술격 조사 반말로 인정
    if last_tok.endswith("이야") and len(last_tok) >= 3 and _has_jongseong(last_tok[-3]):
        return "casual"
    if _is_vowel_ending_casual_ya(last_tok):
        return "casual"

    # 쌍시옷(ㅆ) 과거/추측 어간('꿈꿨어', '멋졌지', '배웠네' 등) 및 '있/없'+어/지/다/네/구나
    if len(last_tok) >= 2 and last_tok[-1] in ("어", "지", "다", "네") and _is_past_or_exist_stem(last_tok[-2]):
        return "casual"
    if len(last_tok) >= 3 and last_tok.endswith("구나") and _is_past_or_exist_stem(last_tok[-3]):
        return "casual"

    if _CASUAL_END_RE.fullmatch(last_tok):
        return "casual"
    if last_tok == "해" and re.search(r"[가-힣]+(?:면|아|어|야|까|게|고|도|만|잘|못|안)\s+해$", body):
        return "casual"
    if last_tok == "와" and re.search(
        r"(?:이리|저리|여기|거기|저기|어서|빨리|같이|함께|다시|돌아|내려|올라|나|들어|[가-힣]+(?:에|로|까지|부터|랑|하고))\s+와$",
        body,
    ):
        return "casual"

    return None


def detect_korean_register(text: str) -> Optional[str]:
    """한국어 자막 문자열의 최종 문장 종결 어조(`polite` | `casual` | `None`)를 판별합니다."""
    raw = (text or "").strip()
    if not raw:
        return None
    flat = re.sub(r"\s+", " ", raw)
    direct = _detect_clause_register(flat)
    if direct is not None:
        return direct
    # 마지막 절이 연결어미('-고.') 등으로 끝난 경우 앞선 종결 절에서 어조를 추론
    parts = [p.strip() for p in re.split(r"[.?!]+\s+", flat) if p.strip()]
    if len(parts) > 1:
        for clause in reversed(parts[:-1]):
            reg = _detect_clause_register(clause)
            if reg is not None:
                return reg
    return None


def source_marked_register(source_text: str, source_lang: str = "en") -> Optional[str]:
    """원문 자체에 명시적인 존대/반말 문법 표지가 있는 경우(일본어·중국어·유럽어) 반환합니다."""
    return detect_explicit_source_register(source_text, source_lang)


# 순서 중요: 구체적 어미부터 일반 어미 순으로 변환
_CASUAL_TO_POLITE_TABLE: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"아니야$"), "아니에요"),
    (re.compile(r"(거|건가|건)야$"), "거예요"),
    (re.compile(rf"({_CASUAL_YA_NOUNS})야$"), r"\1예요"),
    (re.compile(r"([A-Za-z0-9]+)야$"), r"\1예요"),
    (re.compile(r"([가-힣])이야$"), r"\1이에요"),
    (
        re.compile(r"([가-힣]*(?:했|였|었|았|겠|졌|됐|왔|갔|났|봤|줬|섰|셨|잤|컸|썼|껐|떴|찼|팠|탔|샀|렸|겼|녔|쳤|켰|폈|혔|있|없))어$"),
        r"\1어요",
    ),
    (re.compile(r"([가-힣]*(?:했|였|었|았|겠|됐|졌|났|봤|줬|섰|셨|왔|갔))지$"), r"\1죠"),
    (re.compile(r"([가-힣]*(?:했|였|었|았|겠|됐|졌|났|봤|줬|섰|셨|왔|갔|최고|대박|좋|싫|맞|같|괜찮|그렇|예쁘|바쁘|슬프|기쁘|귀엽|멋지|재밌|맛있|편하|유용하|필요하|가능하|중요하))네$"), r"\1네요"),
    (re.compile(r"([가-힣]*(?:했|였|었|았|겠|있|없))다$"), r"\1어요"),
    (re.compile(r"(좋|많|적|작|낮|높|넓|좁|짧|맞|같|괜찮|않)아$"), r"\1아요"),
    (re.compile(r"(싫|크|길|멀|덜)어$"), r"\1어요"),
    (re.compile(r"(좋|싫|같|많|적)다$"), r"\1아요"),
    (re.compile(r"(크)다$"), "커요"),
    (re.compile(r"(쉽)다$"), "쉬워요"),
    (re.compile(r"(된다)$"), "돼요"),
    (re.compile(r"(한다)$"), "해요"),
    (re.compile(r"(온다)$"), "와요"),
    (re.compile(r"(간다)$"), "가요"),
    (re.compile(r"(싶)다$"), "싶어요"),
    (re.compile(r"(아파|예뻐|바빠|슬퍼|기뻐|무서워|추워|더워|쉬워|어려워|달라|몰라|알아|괜찮아|그래|싫어)$"), r"\1요"),
    (re.compile(r"([가-힣]*(?:잖아|거든|던데|는데|더라고))$"), r"\1요"),
    (re.compile(rf"([가-힣]*(?:{_COMMON_HAE_PREDICATE_STEMS})해)$"), r"\1요"),
    (re.compile(r"([가-힣]+(?:할게|줄게|갈게|볼게|올게|할래|갈래|볼래|줄래|나눠줘|보여줘|알려줘|도와줘|해봐|가봐|와봐|해야해|해야돼))$"), r"\1요"),
    (re.compile(r"^(줘|봐|해|돼)$"), r"\1요"),
)

_POLITE_TO_CASUAL_TABLE: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^아니요$"), "아니야"),
    (re.compile(r"아니에요$"), "아니야"),
    (re.compile(r"거예요$"), "거야"),
    (re.compile(r"거에요$"), "거야"),
    (re.compile(r"([가-힣]*)거요$"), r"\1거야"),
    (re.compile(r"(뭐|진짜|최고|가짜|누구|여기|거기|저기|어디)예요$"), r"\1야"),
    (re.compile(r"([가-힣])이에요$"), r"\1이야"),
    (re.compile(r"([가-힣])예요$"), r"\1야"),
    (re.compile(r"([가-힣]*)주세요$"), r"\1줘"),
    (re.compile(r"([가-힣]*)보세요$"), r"\1봐"),
    (re.compile(r"(?<![가-힣])안녕하세요$"), "안녕"),
    (re.compile(r"([가-힣]*)하세요$"), r"\1해"),
    (re.compile(r"([가-힣]*)되세요$"), r"\1돼"),
    (re.compile(r"([가-힣]*)오세요$"), r"\1와"),
    (re.compile(r"([가-힣]*)가세요$"), r"\1가"),
    (re.compile(r"([가-힣]*)마세요$"), r"\1마"),
    (re.compile(r"([가-힣]+)으세요$"), r"\1어"),
    (re.compile(r"([가-힣]*(?:했|였|었|았|겠|졌|됐|왔|갔|났|봤|줬|섰|셨|있|없))어요$"), r"\1어"),
    (re.compile(r"([가-힣]*(?:했|였|었|았|겠))죠$"), r"\1지"),
    (re.compile(r"([가-힣]+)까요$"), r"\1까"),
    (re.compile(r"([가-힣]+)워요$"), r"\1워"),
    (re.compile(r"([가-힣]*(?:몰|달|빨|올|골|잘|불))라요$"), r"\1라"),
    (re.compile(r"([가-힣]*(?:잖아|거든|던데|는데|인데|은데|ㄴ데|군|네|래|대))요$"), r"\1"),
    (re.compile(r"([가-힣]*(?:까지|에도|처럼|보다|지만|니까|면서|으면|면|이고|라서|에서|부터|한테|께|랑|하고|말고|으로|도|고|서))요$"), r"\1"),
    (re.compile(r"([가-힣]+(?:들|은|는))요$"), r"\1"),
    (re.compile(r"([가-힣]*)때요$"), r"\1때"),
    (re.compile(r"([가-힣]+)게요$"), r"\1게"),
    (re.compile(r"(아파|예뻐|바빠|슬퍼|기뻐|무서워|추워|더워|쉬워|어려워|달라|몰라|알아|괜찮아|그래|좋아|싫어|맞아|같아)요$"), r"\1"),
    (re.compile(r"([가-힣]*)(해|돼|봐|줘|와|가|써|커|타|사|자|파|차)요$"), r"\1\2"),
    (re.compile(r"([가-힣]+(?:어|아|여|나|셔|려|져|쳐|켜|펴|혀))요$"), r"\1"),
    (re.compile(r"([가-힣]*(?:었|았|였|겠|했))습니다$"), r"\1어"),
    (re.compile(r"감사드립니다$"), "고마워"),
    (re.compile(r"감사합니다$"), "고마워"),
    (re.compile(r"고맙습니다$"), "고마워"),
    (re.compile(r"반갑습니다$"), "반가워"),
    (re.compile(r"(?:미안|죄송)합니다$"), "미안해"),
    (re.compile(r"부탁드립니다$"), "부탁해"),
    (re.compile(r"말씀드립니다$"), "말해"),
    (re.compile(r"([가-힣]*해\s*)드립니다$"), r"\1줘"),
    (re.compile(r"([가-힣]*)드립니다$"), r"\1줘"),
    (re.compile(r"좋습니다$"), "좋아"),
    (re.compile(r"맞습니다$"), "맞아"),
    (re.compile(r"괜찮습니다$"), "괜찮아"),
    (re.compile(r"입니다$"), "이야"),
    (re.compile(r"합니다$"), "해"),
    (re.compile(r"됩니다$"), "돼"),
    (re.compile(r"있습니다$"), "있어"),
    (re.compile(r"없습니다$"), "없어"),
    (re.compile(r"([가-힣]+)죠$"), r"\1지"),
)

_NARRATIVE_DA_TO_CASUAL_TABLE: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(좋|많|적|작|낮|높|넓|좁|짧|맞|같|괜찮)다$"), r"\1아"),
    (re.compile(r"([가-힣]*(?:힘들|거칠|서툴|어설프)|싫|길|멀|덜|싶)다$"), r"\1어"),
    (re.compile(r"([가-힣]*)된다$"), r"\1돼"),
    (re.compile(r"([가-힣]*)한다$"), r"\1해"),
    (re.compile(r"([가-힣]*)온다$"), r"\1와"),
    (re.compile(r"([가-힣]*)간다$"), r"\1가"),
)

_B_IRREG_DA_ADJECTIVES: dict[str, str] = {
    "안타깝다": "안타까워",
    "아깝다": "아까워",
    "반갑다": "반가워",
    "고맙다": "고마워",
    "가깝다": "가까워",
    "아름답다": "아름다워",
    "부럽다": "부러워",
    "무섭다": "무서워",
    "어렵다": "어려워",
    "쉽다": "쉬워",
    "귀엽다": "귀여워",
    "뜨겁다": "뜨거워",
    "차갑다": "차가워",
    "무겁다": "무거워",
    "가볍다": "가벼워",
    "즐겁다": "즐거워",
    "괴롭다": "괴로워",
    "외롭다": "외로워",
    "새롭다": "새로워",
    "그립다": "그리워",
    "두렵다": "두려워",
    "놀랍다": "놀라워",
    "부끄럽다": "부끄러워",
}


def _convert_narrative_da_to_casual(last_tok: str) -> Optional[str]:
    """문어체/서술체 종결('~았다/~렸다/~한다/~안타깝다')을 구어체 반말('~았어/~렸어/~해/~안타까워')로 자연 변환합니다."""
    if not last_tok.endswith("다") or len(last_tok) < 2:
        return None
    if _is_past_or_exist_stem(last_tok[-2]):
        return f"{last_tok[:-1]}어"
    if last_tok in _B_IRREG_DA_ADJECTIVES:
        return _B_IRREG_DA_ADJECTIVES[last_tok]
    if last_tok == "크다":
        return "커"
    for pat, repl in _NARRATIVE_DA_TO_CASUAL_TABLE:
        if pat.search(last_tok):
            converted = pat.sub(repl, last_tok, count=1)
            if converted != last_tok:
                return converted
    return None


def _convert_last_token(last_tok: str, target_register: str) -> Optional[str]:
    if target_register == "polite":
        if len(last_tok) >= 2 and last_tok.endswith("어") and _is_past_or_exist_stem(last_tok[-2]):
            return f"{last_tok}요"
        if len(last_tok) >= 2 and last_tok.endswith("다") and _is_past_or_exist_stem(last_tok[-2]):
            return f"{last_tok[:-1]}어요"
        if last_tok == "와":
            return "와요"
        for pat, repl in _CASUAL_TO_POLITE_TABLE:
            if pat.search(last_tok):
                # `-이야` -> `-이에요` 는 직전 음절 받침 여부 검증
                if pat.pattern == r"([가-힣])이야$":
                    if len(last_tok) < 3 or not _has_jongseong(last_tok[-3]):
                        continue
                converted = pat.sub(repl, last_tok, count=1)
                if converted != last_tok:
                    return converted
        if _is_vowel_ending_casual_ya(last_tok):
            return f"{last_tok[:-1]}예요"
        return None

    if target_register == "casual":
        if len(last_tok) >= 3 and last_tok.endswith("어요") and _is_past_or_exist_stem(last_tok[-3]):
            return last_tok[:-1]
        if len(last_tok) >= 4 and last_tok.endswith("이요") and _has_jongseong(last_tok[-3]):
            return f"{last_tok[:-2]}이야"
        if (
            len(last_tok) >= 3
            and last_tok.endswith("에요")
            and not last_tok.endswith(("이에요", "아니에요", "세요", "게요", "네요", "데요", "레요"))
            and not _has_jongseong(last_tok[-3])
        ):
            return f"{last_tok[:-2]}야"
        for pat, repl in _POLITE_TO_CASUAL_TABLE:
            if pat.search(last_tok):
                if pat.pattern == r"([가-힣])이에요$":
                    if len(last_tok) < 4 or not _has_jongseong(last_tok[-4]):
                        continue
                if any(last_tok.endswith(stem) for stem in _NOMINAL_YO_STEMS):
                    continue
                converted = pat.sub(repl, last_tok, count=1)
                if converted != last_tok:
                    return converted
        if _is_open_aeo_polite_token(last_tok) and not any(last_tok.endswith(stem) for stem in _NOMINAL_YO_STEMS):
            return last_tok[:-1]
        return None

    return None


_FORMAL_TO_HAEYO_TABLE: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"나뉩니다$"), "나뉘어요"),
    (re.compile(r"^합니다$"), "해요"),
    (re.compile(r"^됩니다$"), "돼요"),
    (re.compile(r"^있습니다$"), "있어요"),
    (re.compile(r"^없습니다$"), "없어요"),
    (re.compile(r"([가-힣]+)합니다$"), r"\1해요"),
    (re.compile(r"([가-힣]+)됩니다$"), r"\1돼요"),
    (re.compile(r"([가-힣]+)있습니다$"), r"\1있어요"),
    (re.compile(r"([가-힣]+)없습니다$"), r"\1없어요"),
)


_SENTENCE_SPLIT_RE = re.compile(r"([.?!,]+(?:\s+|\n+))")

# 반말(casual) 어조에서 부자연스럽게 섞여 나온 겸양 1인칭 대명사 안전 치환 테이블
_CASUAL_HUMBLE_PRONOUN_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<![가-힣])저희(가|는|도|를|랑|와|한테|에게|보다|처럼|만|끼리)?(?![가-힣])"), r"우리\1"),
    (re.compile(r"(?<![가-힣])제가(?![가-힣])"), "내가"),
    (re.compile(r"(?<![가-힣])제게(는|도|만|까지|조차|라도)?(?![가-힣])"), r"내게\1"),
    (re.compile(r"(?<![가-힣])저(랑|와|도|는|를|한테|에게|보다|처럼|만큼|만|부터|까지|라도|조차)(?![가-힣])"), r"나\1"),
    (re.compile(r"(?<![가-힣])저(한테|에게)(는|도|만|서|까지|조차|라도)(?![가-힣])"), r"나\1\2"),
    (
        re.compile(
            r"(?<![가-힣])저(?=\s+(?:진짜|정말|너무|완전|엄청|되게|꽤|사실|솔직히|개인적으로|원래|평소에|보통|오늘|내일|어제|지금|방금|아까|요즘|최근에|이제|곧|이미|벌써|아직|먼저|일단|바로|혼자|직접|다시|계속|항상|늘|자주|가끔|다행히|확실히|마침|갑자기|어쩌면|혹시|아마))"
        ),
        "나",
    ),
    (
        re.compile(
            r"(?<![가-힣])제(?=\s+(?:"
            r"새로운|새|최신|최근|전체|모든|온전한|첫|마지막|이전|기존|다음|원래|본래|진짜|실제|유일한|개인적(?:인)?|가장|더|다른|큰|작은|핵심|주요|기본|고급|완전한|창의적(?:인)?|멋진|아름다운|좋은|좋아하는|예전|옛날|"
            r"생각|경험|입장|기준|말|얘기|이야기|느낌|눈|손|머리|머릿속|얼굴|목소리|몸|삶|인생|하루|목표|계획|실수|문제|잘못|모습|경우|의견|일|글|책|그림|작품|마음|스타일|취향|방식|방법|기법|기술|루틴|프로세스|워크플로우|과정|코스|강의|강좌|튜토리얼|워크숍|가이드|비전|철학|작업|채널|영상|사진|카메라|렌즈|장비|파일|원본|설정|세팅|편집|보정|현상|결과물|포트폴리오|투어|웹사이트|사이트|블로그|기분|상태|예상|기대|집|방|여행|개인|분야|전공|직업|역할|장점|강점|시각|관점|스스로|탓|몫|"
            r"이름|성함|닉네임|별명|소개|인사|나이|고향|가족|친구|동료|팀|회사|학교|부모님|아내|남편|아들|딸|강아지|고양이|컴퓨터|노트북|스마트폰|핸드폰|폰|자동차|차량|차가|차는|차를|마이크|조명|삼각대|가방|실력|취미|특기|성격|목적|이유|주제|추천|선택|결론|의도|기억|노력|시간|거야|거지|거든|거라|것|꺼|"
            r"사무실|스튜디오|작업실|책상|방안|집안|화면|자리|차례|자신|모국어|고향|말투|표현))"
        ),
        "내",
    ),
    # 일반 한글 명사 앞의 단독 '제 <명사>'(숫자/서수 '제 1/2', 관용 '제 한/제 때/제 것' 등 제외) 포괄 치환
    (
        re.compile(
            r"(?<![가-힣])제(?=\s+(?!(?:일|이|삼|사|오|육|칠|팔|구|십|한|두|세|네|대로|때|값|멋|발|목|손|풀|자식)(?:$|\s|[.,?!]))[가-힣]{2,})"
        ),
        "내",
    ),
)

# 반말(casual) 어조에서 직역투로 남은 2인칭 '당신' -> 자연스러운 '네가/네/너/너희' 치환 테이블
# 주의: '당신'(받침 ㄴ)과 '너'(받침 없음)의 조사 이형태(이라면->라면, 과->랑/와) 차이를 정확히 반영
_CASUAL_SECOND_PERSON_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<![가-힣])당신들이(?![가-힣])"), "너희가"),
    (re.compile(r"(?<![가-힣])당신들의(?![가-힣])"), "너희"),
    (re.compile(r"(?<![가-힣])당신들(?:에게|한테)(는|도|만|서|까지|조차|라도)?(?![가-힣])"), r"너희한테\1"),
    (re.compile(r"(?<![가-힣])당신들(?:과|이랑)(?![가-힣])"), "너희랑"),
    (re.compile(r"(?<![가-힣])당신들(은|을|도|만|까지|조차|보다|처럼|만큼|끼리|라도|이나)?(?![가-힣])"), r"너희\1"),
    (re.compile(r"(?<![가-힣])당신이(?![가-힣])"), "네가"),
    (re.compile(r"(?<![가-힣])당신의(?![가-힣])"), "네"),
    (re.compile(r"(?<![가-힣])당신(?=\s+(?:거|것|자신)(?:[가-힣]|$|\s|[.,?!]))"), "네"),
    (re.compile(r"(?<![가-힣])당신(?:에게|한테|께)(는|도|만|서|까지|조차|라도)?(?![가-힣])"), r"너한테\1"),
    (re.compile(r"(?<![가-힣])당신(?:과|이랑|하고)(?![가-힣])"), "너랑"),
    (re.compile(r"(?<![가-힣])당신이(라면|라도|라서|라|야|나)(?![가-힣])"), r"너\1"),
    (re.compile(r"(?<![가-힣])당신(은|을|도|만|만의|까지|조차|보다|처럼|만큼|부터)(?![가-힣])"), r"너\1"),
    (re.compile(r"(?<![가-힣])당신(?=$|[\s.,?!~·:;/()\"”’])"), "너"),
)

# 반말 내 불필요한 청자/주체 높임 선어말어미 '-시-' 안전 제거 패턴
_CASUAL_OPEN_VERB_STEMS = (
    r"하|보|쓰|주|가|오|되|느끼|만나|즐기|바꾸|나누|키우|줄이|높이|낮추|살피|챙기|배우|"
    r"원하|좋아하|사용하|촬영하|편집하|생각하|기대하|클릭하|선택하|확인하|시도하|구독하|방문하|준비하|시작하|유지하|비교하"
)
_CASUAL_CONS_VERB_STEMS = r"찾|얻|받|찍|잡|넣|읽|입|적|먹|남|막|뽑|닫|믿|앉|웃|씻|깎|섞|꺾|엮|닦|덮|접|굽"

_CASUAL_OPEN_STEM_SIL_RE = re.compile(
    rf"([가-힣]*(?:{_CASUAL_OPEN_VERB_STEMS}))실"
    r"(?=\s+(?:수(?:가|는|도|만|밖)?(?:\s+(?:있|없)|[,.\s]|$)|거(?:야|지|든|니|네|라고|면서)?\b|때(?:가|는|도|마다|문)?\b|줄\b|뿐))"
)
_CASUAL_OPEN_STEM_SINDAMYEON_RE = re.compile(
    rf"([가-힣]*(?:{_CASUAL_OPEN_VERB_STEMS}))신다면(?=\s|$|[.,?!])"
)
_CASUAL_CONS_STEM_EUSIL_RE = re.compile(
    rf"([가-힣]*(?:{_CASUAL_CONS_VERB_STEMS}))으실"
    r"(?=\s+(?:수(?:가|는|도|만|밖)?(?:\s+(?:있|없)|[,.\s]|$)|거(?:야|지|든|니|네)?\b|때\b))"
)
_CASUAL_IRREG_SIL_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"([가-힣]*)들으실(?=\s+(?:수\b|거\b|때\b))"), r"\1들을"),
    (re.compile(r"([가-힣]*)만드실(?=\s+(?:수\b|거\b|때\b))"), r"\1만들"),
    (re.compile(r"([가-힣]*)고르실(?=\s+(?:수\b|거\b|때\b))"), r"\1고를"),
    (re.compile(r"([가-힣]*)누르실(?=\s+(?:수\b|거\b|때\b))"), r"\1누를"),
    (re.compile(r"(?<![가-힣])여실(?=\s+(?:수\b|거\b|때\b))"), "열"),
)
_CASUAL_HUMBLE_AUX_STEMS = (
    r"보여|알려|들려|올려|내려|전해|보내|꺼내|만들어|남겨|적어|찍어|읽어|사|도와|찾아|골라|맞춰|바꿔|"
    r"줄여|늘려|채워|비워|씻어|깎아|덮어|열어|닫아|챙겨|넘겨|던져|가르쳐"
)
_CASUAL_HUMBLE_AUX_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # 반말 내 겸양 보조동사 '보여드릴게/안내해 드릴게/보여드리는/설명해 드려야' -> '보여줄게/안내해 줄게/보여주는/설명해 줘야'
    (
        re.compile(
            rf"(?<![가-힣])((?:{_CASUAL_HUMBLE_AUX_STEMS}|[가-힣]+해)\s*)드릴(게|게요|께|까요|까|수|거|때)?(?=$|[\s.,?!])"
        ),
        r"\1줄\2",
    ),
    (
        re.compile(rf"(?<![가-힣])((?:{_CASUAL_HUMBLE_AUX_STEMS}|[가-힣]+해)\s*)드려야(?=$|[\s.,?!])"),
        r"\1줘야",
    ),
    (
        re.compile(rf"(?<![가-힣])((?:{_CASUAL_HUMBLE_AUX_STEMS}|[가-힣]+해)\s*)드려요(?=$|[\s.,?!])"),
        r"\1줘",
    ),
    (
        re.compile(rf"(?<![가-힣])((?:{_CASUAL_HUMBLE_AUX_STEMS}|[가-힣]+해)\s*)드려(?=$|[\s.,?!])"),
        r"\1줘",
    ),
    (
        re.compile(
            rf"(?<![가-힣])((?:{_CASUAL_HUMBLE_AUX_STEMS}|[가-힣]+해)\s*)드렸(어|어요|지|죠|다|네|는데|거든|잖아|으면|다면)"
        ),
        r"\1줬\2",
    ),
    (
        re.compile(rf"(?<![가-힣])((?:{_CASUAL_HUMBLE_AUX_STEMS}|[가-힣]+해)\s*)드리는(?=$|[\s.,?!])"),
        r"\1주는",
    ),
    (
        re.compile(rf"(?<![가-힣])((?:{_CASUAL_HUMBLE_AUX_STEMS}|[가-힣]+해)\s*)드린(?=$|[\s.,?!])"),
        r"\1준",
    ),
    (
        re.compile(
            rf"(?<![가-힣])((?:{_CASUAL_HUMBLE_AUX_STEMS}|[가-힣]+해)\s*)드리(면|고|지|려고|며|니|는|다가)(?=$|[\s.,?!])"
        ),
        r"\1주\2",
    ),
    (re.compile(r"(?<=[가-힣]{2})분들께(?=$|[\s.,?!])"), "들한테"),
)
_CASUAL_HONORIFIC_INFLECT_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # ㄹ불규칙·자음·모음 어간 조건문 '~신다면 / ~시다면' ('마음에 드신다면' -> '마음에 든다면')
    (re.compile(r"(?<![가-힣])드신다면(?=\s|$|[.,?!])"), "든다면"),
    (re.compile(r"([가-힣]*)만드신다면(?=\s|$|[.,?!])"), r"\1만든다면"),
    (re.compile(r"([가-힣]*)고르신다면(?=\s|$|[.,?!])"), r"\1고른다면"),
    (re.compile(r"([가-힣]*)누르신다면(?=\s|$|[.,?!])"), r"\1누른다면"),
    (re.compile(r"([가-힣]*)들으신다면(?=\s|$|[.,?!])"), r"\1듣는다면"),
    (re.compile(r"(?<![가-힣])여신다면(?=\s|$|[.,?!])"), "연다면"),
    (re.compile(rf"([가-힣]*(?:{_CASUAL_CONS_VERB_STEMS}))으신다면(?=\s|$|[.,?!])"), r"\1는다면"),
    (
        re.compile(
            r"([가-힣]*(?:필요|가능|불가능|궁금|편|불편|유용|중요|충분|비슷|안전|위험|행복)하)시다면(?=\s|$|[.,?!])"
        ),
        r"\1다면",
    ),
    (re.compile(r"(?<![가-힣])(괜찮|좋|많|작|높|낮|넓|좁|짧|같|맞)으시다면(?=\s|$|[.,?!])"), r"\1다면"),
    (re.compile(r"(?<![가-힣])즐거우시다면(?=\s|$|[.,?!])"), "즐겁다면"),
    (re.compile(r"(?<![가-힣])어려우시다면(?=\s|$|[.,?!])"), "어렵다면"),
    (re.compile(r"(?<![가-힣])쉬우시다면(?=\s|$|[.,?!])"), "쉽다면"),
    (re.compile(r"(?<![가-힣])(재미있|재밌|맛있)으시다면(?=\s|$|[.,?!])"), r"\1다면"),
    # 관형·연결 '~시면 / ~시는 / ~시거든 / ~시는데 / ~시잖아'
    (re.compile(r"(?<![가-힣])(하|보|쓰|주|가|오|되)시면(?=\s|$|[.,?!])"), r"\1면"),
    (re.compile(r"([가-힣]+하)시면(?=\s|$|[.,?!])"), r"\1면"),
    (re.compile(rf"([가-힣]*(?:{_CASUAL_CONS_VERB_STEMS}))으시면(?=\s|$|[.,?!])"), r"\1으면"),
    (re.compile(r"([가-힣]*)만드시면(?=\s|$|[.,?!])"), r"\1만들면"),
    (re.compile(r"([가-힣]*)고르시면(?=\s|$|[.,?!])"), r"\1고르면"),
    (re.compile(r"([가-힣]*)누르시면(?=\s|$|[.,?!])"), r"\1누르면"),
    (re.compile(r"([가-힣]*)들으시면(?=\s|$|[.,?!])"), r"\1들으면"),
    (re.compile(rf"([가-힣]*(?:{_CASUAL_OPEN_VERB_STEMS}))시는(?=\s|$|[.,?!])"), r"\1는"),
    (re.compile(rf"([가-힣]*(?:{_CASUAL_CONS_VERB_STEMS}))으시는(?=\s|$|[.,?!])"), r"\1는"),
    (re.compile(r"([가-힣]*)만드시는(?=\s|$|[.,?!])"), r"\1만드는"),
    (re.compile(r"([가-힣]*)고르시는(?=\s|$|[.,?!])"), r"\1고르는"),
    (re.compile(r"(?<![가-힣])드시는(?=\s|$|[.,?!])"), "드는"),
    (re.compile(rf"([가-힣]*(?:{_CASUAL_OPEN_VERB_STEMS}))시(거든|는데|잖아|니)(?=\s|$|[.,?!])"), r"\1\2"),
    # 과거 '-셨-/-으셨-' (복합동사 포함, 평서 및 '~다면/~으면' 조건 포함)
    (re.compile(r"([가-힣]*)보셨(어|지|다|네|구나|다면|으면)"), r"\1봤\2"),
    (re.compile(r"([가-힣]*)주셨(어|지|다|네|구나|다면|으면)"), r"\1줬\2"),
    (re.compile(r"([가-힣]*)쓰셨(어|지|다|네|구나|다면|으면)"), r"\1썼\2"),
    (re.compile(r"([가-힣]*)가셨(어|지|다|네|구나|다면|으면)"), r"\1갔\2"),
    (re.compile(r"([가-힣]*)오셨(어|지|다|네|구나|다면|으면)"), r"\1왔\2"),
    (re.compile(r"([가-힣]*)느끼셨(어|지|다|네|구나|다면|으면)"), r"\1느꼈\2"),
    (re.compile(r"([가-힣]*)즐기셨(어|지|다|네|구나|다면|으면)"), r"\1즐겼\2"),
    (re.compile(r"([가-힣]*)하셨(어|지|다|네|구나|다면|으면)"), r"\1했\2"),
    (re.compile(r"([가-힣]*)되셨(어|지|다|네|구나|다면|으면)"), r"\1됐\2"),
    (re.compile(r"([가-힣]*)(찍|찾|얻|받|잡|넣|읽|먹|남|닫)으셨(어|지|다|네|구나|다면|으면)"), r"\1\2었\3"),
    (re.compile(r"([가-힣]*)만드셨(어|지|다|네|구나|다면|으면)"), r"\1만들었\2"),
    (re.compile(r"(?<![가-힣])즐거우셨(어|지|다|네|구나|다면|으면)"), r"즐거웠\1"),
    (re.compile(r"(?<![가-힣])어려우셨(어|지|다|네|구나|다면|으면)"), r"어려웠\1"),
    (re.compile(r"(?<![가-힣])(재미있|재밌|좋)으셨(어|지|다|네|구나|다면|으면)"), r"\1었\2"),
    # '고 계시-' 진행형 높임
    (re.compile(r"(?<=고\s)계신다면(?=\s|$|[.,?!])"), "있다면"),
    (re.compile(r"(?<=고\s)계신(?=\s|$|[.,?!])"), "있는"),
    (re.compile(r"(?<=고\s)계셔(?=\s|$|[.,?!])"), "있어"),
    (re.compile(r"(?<=고\s)계시면(?=\s|$|[.,?!])"), "있으면"),
    (re.compile(r"(?<=고\s)계실(?=\s|$|[.,?!])"), "있을"),
    (re.compile(r"(?<=고\s)계시(거든|는데|잖아|지|니)(?=\s|$|[.,?!])"), r"있\1"),
    (re.compile(r"(?<=고\s)계셨(어|지|다|네|다면)"), r"있었\1"),
    # '-주셔서 / -주신 / -셔서' 높임 선어말어미가 반말 문장 앞절에 잔존하는 비문('와주셔서 감사해') 방지
    (re.compile(r"([가-힣]*)와주셔서(?=\s|$|[.,?!])"), r"\1와줘서"),
    (re.compile(r"([가-힣]*)와주신(?=\s|$|[.,?!])"), r"\1와준"),
    (re.compile(r"([가-힣]*)봐주셔서(?=\s|$|[.,?!])"), r"\1봐줘서"),
    (re.compile(r"([가-힣]*)들어주셔서(?=\s|$|[.,?!])"), r"\1들어줘서"),
    (re.compile(r"([가-힣]*)찾아주셔서(?=\s|$|[.,?!])"), r"\1찾아와 줘서"),
    (re.compile(r"((?:[가-힣]+해\s*)|(?:[가-힣]*[아어]서\s*))주셔서(?=\s|$|[.,?!])"), r"\1줘서"),
    (re.compile(r"((?:[가-힣]+해\s*))주신(?=\s|$|[.,?!])"), r"\1준"),
    (re.compile(r"(?<![가-힣])주셔서(?=\s|$|[.,?!])"), "줘서"),
    (re.compile(r"([가-힣]*)오셔서(?=\s|$|[.,?!])"), r"\1와서"),
    (re.compile(r"([가-힣]*)보셔서(?=\s|$|[.,?!])"), r"\1봐서"),
    (re.compile(r"([가-힣]*)하셔서(?=\s|$|[.,?!])"), r"\1해서"),
    # 반말 인사말 '안녕해!' 직역 오탐 정리
    (re.compile(r"(?<![가-힣])안녕해(?=$|[\s.,?!~])"), "안녕"),
)


def _replace_open_stem_with_jongseong(stem: str, jongseong_idx: int, suffix: str = "") -> str:
    """받침 없는 마지막 음절에 지정 종성(ㄹ=8, ㄴ=4)을 결합합니다."""
    if not stem:
        return f"{stem}{suffix}"
    last_ch = stem[-1]
    code = ord(last_ch) - 0xAC00
    if 0 <= code <= 11171 and (code % 28) == 0:
        return f"{stem[:-1]}{chr(ord(last_ch) + jongseong_idx)}{suffix}"
    return f"{stem}{suffix}"


def _replace_open_stem_sil(match: re.Match[str]) -> str:
    stem = match.group(1)
    converted = _replace_open_stem_with_jongseong(stem, 8)
    return converted if converted != stem else match.group(0)


def _replace_open_stem_sindamyeon(match: re.Match[str]) -> str:
    stem = match.group(1)
    converted = _replace_open_stem_with_jongseong(stem, 4, "다면")
    return converted if converted != f"{stem}다면" else match.group(0)


def _normalize_casual_expressions(text: str) -> str:
    """반말 문장 내부의 1인칭 겸양('저랑/제가')·2인칭 번역체('당신이') 및 과잉 높임('-시-')을 자연스러운 반말 표현으로 정제합니다."""
    out = text
    for pat, repl in _CASUAL_HUMBLE_PRONOUN_RULES:
        out = pat.sub(repl, out)
    for pat, repl in _CASUAL_SECOND_PERSON_RULES:
        out = pat.sub(repl, out)
    for pat, repl in _CASUAL_HUMBLE_AUX_RULES:
        out = pat.sub(repl, out)
    out = _CASUAL_OPEN_STEM_SIL_RE.sub(_replace_open_stem_sil, out)
    out = _CASUAL_OPEN_STEM_SINDAMYEON_RE.sub(_replace_open_stem_sindamyeon, out)
    out = _CASUAL_CONS_STEM_EUSIL_RE.sub(r"\1을", out)
    for pat, repl in _CASUAL_IRREG_SIL_RULES:
        out = pat.sub(repl, out)
    for pat, repl in _CASUAL_HONORIFIC_INFLECT_RULES:
        out = pat.sub(repl, out)
    return out


def _convert_single_clause(
    clause_text: str,
    target_register: str,
    *,
    harmonize_formal: bool = False,
) -> str:
    raw = (clause_text or "").strip()
    if not raw:
        return clause_text

    m = _TRAILING_PUNCT_RE.match(raw)
    if m is None:
        return clause_text
    body = m.group("body")
    punct = m.group("punct") or ""
    if not body:
        return clause_text

    # 줄바꿈 등 공백 구분을 그대로 보존하며 마지막 토큰만 안전 치환
    last_space = max(body.rfind(" "), body.rfind("\n"), body.rfind("\t"))
    prefix = body[: last_space + 1] if last_space >= 0 else ""
    last_tok = body[last_space + 1 :] if last_space >= 0 else body

    # 단독 감탄사 '와!'가 과잉 요체('와요!'/'와요.')로 번역된 경우(의문문 '와요?' 제외) 자연스러운 감탄사로 교정
    if target_register == "polite" and last_space < 0 and body == "와요" and "?" not in punct:
        return f"와{punct}"

    if target_register == "polite" and last_tok == "말하길요" and punct in ("", ".", ","):
        return f"{prefix}말하길,"

    if harmonize_formal and target_register == "polite" and last_tok.endswith("니다"):
        # '보입니다/줄입니다' 같은 동사를 명사+서술격 조사로 오인하지 않는다.
        if last_tok.endswith(("것입니다", "셈입니다", "뜻입니다", "예시입니다", "이유입니다", "문제입니다")):
            ending = "이에요" if _has_jongseong(last_tok[-4]) else "예요"
            return f"{prefix}{last_tok[:-3]}{ending}{punct}"
        if len(last_tok) > 3 and last_tok.endswith("습니다") and _is_past_or_exist_stem(last_tok[-4]):
            return f"{prefix}{last_tok[:-3]}어요{punct}"
        for pat, repl in _FORMAL_TO_HAEYO_TABLE:
            if pat.search(last_tok):
                converted = pat.sub(repl, last_tok, count=1)
                if converted != last_tok:
                    return f"{prefix}{converted}{punct}"

    if target_register == "casual" and last_tok.endswith("다"):
        da_casual = _convert_narrative_da_to_casual(last_tok)
        if da_casual:
            return f"{prefix}{da_casual}{punct}"

    current = _detect_clause_register(re.sub(r"\s+", " ", raw))
    if current is None or current == target_register:
        return clause_text

    converted_tok = _convert_last_token(last_tok, target_register)
    if not converted_tok:
        return clause_text
    return f"{prefix}{converted_tok}{punct}"


def convert_korean_register(
    text: str,
    target_register: str,
    *,
    harmonize_formal: bool = False,
) -> str:
    """문장 끝 및 다중 문장 내 각 절의 어조가 `target_register`(`polite`|`casual`)와 반대일 때 자연스럽게 어미를 교정합니다."""
    if target_register not in ("polite", "casual"):
        return normalize_korean_future_spelling(text)
    raw = (text or "").strip()
    if not raw:
        return text

    work = normalize_korean_future_spelling(text)
    if target_register == "casual":
        work = _normalize_casual_expressions(work)

    parts = _SENTENCE_SPLIT_RE.split(work.strip())
    if len(parts) <= 1:
        return _convert_single_clause(work, target_register, harmonize_formal=harmonize_formal)

    rebuilt: list[str] = []
    for idx, chunk in enumerate(parts):
        if idx % 2 == 1:
            rebuilt.append(chunk)
            continue
        if not chunk.strip():
            rebuilt.append(chunk)
            continue
        # 쉼표로 분리된 중간 절은 명백히 어조를 띤 종결 어절일 때만 정규화
        next_sep = parts[idx + 1] if idx + 1 < len(parts) else ""
        if "," in next_sep and _detect_clause_register(re.sub(r"\s+", " ", chunk.strip())) is None:
            rebuilt.append(chunk)
            continue
        rebuilt.append(_convert_single_clause(chunk, target_register, harmonize_formal=harmonize_formal))
    return "".join(rebuilt)


@dataclass
class SpeakerRegisterTracker:
    """화자별 한국어 말투(존댓말/반말) 일관성 잠금 및 사전 정책 결정(`RegisterDecision`) 유지 관리자."""

    counts: dict[str, dict[str, int]] = field(default_factory=dict)
    locked: dict[str, str] = field(default_factory=dict)
    preferred_register: str = "auto"
    auto_decision: Optional[RegisterDecision] = None
    session_locked_register: Optional[str] = None

    def _normalized_pref(self) -> Optional[str]:
        pref = (self.preferred_register or "auto").strip().lower()
        return pref if pref in ("polite", "casual") else None

    @staticmethod
    def _norm_speaker(speaker: str) -> str:
        clean = (speaker or "").strip()
        return clean if clean else "_default"

    def apply_auto_decision(self, decision: RegisterDecision) -> None:
        """참고 자막·발화 밀도·메타데이터 기반 사전 결정(`RegisterDecision`)을 트래커에 반영합니다."""
        if self._normalized_pref() is not None:
            return
        if decision.register not in ("polite", "casual"):
            return
        self.auto_decision = decision
        if decision.lock_session:
            self.session_locked_register = decision.register
            self.locked["_default"] = decision.register

    def get_decision_reason(self) -> str:
        pref = self._normalized_pref()
        if pref == "polite":
            return "사용자 수동 고정: 해요체"
        if pref == "casual":
            return "사용자 수동 고정: 반말"
        if self.auto_decision is not None:
            return self.auto_decision.reason
        return ""

    def get_register_hint(self, speaker: str = "") -> Optional[str]:
        """화자에게 확정된 말투가 있으면 반환하고, 없으면 사전 결정 또는 누적 우세 어조를 반환합니다."""
        pref = self._normalized_pref()
        if pref is not None:
            return pref
        if self.session_locked_register in ("polite", "casual"):
            return self.session_locked_register
        key = self._norm_speaker(speaker)
        if key in self.locked:
            return self.locked[key]
        bucket = self.counts.get(key)
        if bucket:
            p_cnt = bucket.get("polite", 0)
            c_cnt = bucket.get("casual", 0)
            if p_cnt > c_cnt:
                return "polite"
            if c_cnt > p_cnt:
                return "casual"
        if self.auto_decision is not None and self.auto_decision.register in ("polite", "casual"):
            return self.auto_decision.register
        return None

    def resolve_batch_targets(
        self,
        speakers: Sequence[str],
        source_texts: Sequence[str],
        translated_texts: Sequence[str],
        *,
        source_lang: str = "en",
        target_lang: str = "ko",
        context_before: Optional[Sequence[str]] = None,
    ) -> list[str]:
        """배치 내 동일 화자의 번역문을 세션 확정 또는 우세 어조로 일관화하고 누적 잠금을 갱신합니다."""
        if not translated_texts or not (target_lang or "ko").strip().lower().startswith("ko"):
            return list(translated_texts)

        # 배치 내 화자별 표본 집계
        batch_counts: dict[str, dict[str, int]] = {}
        first_seen: dict[str, str] = {}
        for idx, ko_txt in enumerate(translated_texts):
            key = self._norm_speaker(speakers[idx] if idx < len(speakers) else "")
            reg = detect_korean_register(ko_txt)
            if reg in ("polite", "casual"):
                bucket = batch_counts.setdefault(key, {"polite": 0, "casual": 0})
                bucket[reg] += 1
                first_seen.setdefault(key, reg)

        ctx_reg: Optional[str] = None
        for c in reversed(list(context_before or [])):
            part = c.split("=>", 1)[-1].strip() if "=>" in c else c
            det = detect_korean_register(part)
            if det in ("polite", "casual"):
                ctx_reg = det
                break

        pref = self._normalized_pref()
        session_lock = self.session_locked_register if pref is None else None
        prior_reg = self.auto_decision.register if (pref is None and self.auto_decision is not None) else None
        speaker_target: dict[str, str] = {}
        all_keys = {
            self._norm_speaker(speakers[i] if i < len(speakers) else "")
            for i in range(len(translated_texts))
        }
        for key in all_keys:
            if pref is not None:
                speaker_target[key] = pref
                self.locked[key] = pref
                continue
            if session_lock in ("polite", "casual"):
                speaker_target[key] = session_lock
                self.locked[key] = session_lock
                continue
            if key in self.locked:
                speaker_target[key] = self.locked[key]
                continue
            hist = self.counts.get(key, {"polite": 0, "casual": 0})
            cur = batch_counts.get(key, {"polite": 0, "casual": 0})
            tot_p = hist.get("polite", 0) + cur.get("polite", 0)
            tot_c = hist.get("casual", 0) + cur.get("casual", 0)
            if tot_p > tot_c:
                chosen = "polite"
            elif tot_c > tot_p:
                chosen = "casual"
            elif prior_reg in ("polite", "casual"):
                chosen = prior_reg
            elif ctx_reg in ("polite", "casual"):
                chosen = ctx_reg
            else:
                chosen = "casual"
            speaker_target[key] = chosen

        out: list[str] = []
        for idx, ko_txt in enumerate(translated_texts):
            src_txt = source_texts[idx] if idx < len(source_texts) else ""
            key = self._norm_speaker(speakers[idx] if idx < len(speakers) else "")
            target_reg = speaker_target.get(key)
            # 사용자 고정 또는 세션 단일 잠금(단일 호스트·시청자 대면)일 때는 혼용 방지를 최우선으로 적용
            allow_src_override = pref is None and session_lock is None
            src_mark = source_marked_register(src_txt, source_lang) if allow_src_override else None

            eff_target = src_mark if src_mark is not None else target_reg
            harmonize_formal = eff_target == "polite" and (pref == "polite" or session_lock == "polite")
            harmonized = (
                convert_korean_register(ko_txt, eff_target, harmonize_formal=harmonize_formal)
                if eff_target
                else ko_txt
            )
            # A standalone source connective introduces the next subtitle. Keep an
            # actual question ("And then?") or a complete Korean answer intact.
            if (eff_target == "polite" and source_lang == "en"
                    and src_txt.strip().rstrip(".,").lower() in {"and then", "after that", "and after that"}
                    and harmonized.strip().rstrip(".,") in {"그리고 나서요", "그러고 나서요"}):
                harmonized = "그러고 나서,"
            out.append(harmonized)

            final_reg = detect_korean_register(harmonized) or target_reg
            if final_reg in ("polite", "casual"):
                hist_b = self.counts.setdefault(key, {"polite": 0, "casual": 0})
                hist_b[final_reg] += 1

        # 표본 >= 3 및 우위 차이 >= 2 확보 시 해당 화자 어조 잠금
        for key in all_keys:
            if key in self.locked:
                continue
            hist_b = self.counts.get(key)
            if not hist_b:
                continue
            p_n = hist_b.get("polite", 0)
            c_n = hist_b.get("casual", 0)
            if max(p_n, c_n) >= 3 and abs(p_n - c_n) >= 2:
                self.locked[key] = "polite" if p_n > c_n else "casual"

        return out

    def snapshot_hints(self) -> dict[str, str]:
        """현재 화자별 고정/사전결정/우세 어조 사전을 스레드 안전 스냅샷으로 반환합니다."""
        out: dict[str, str] = {}
        pref = self._normalized_pref()
        if pref is not None:
            out["_default"] = pref
        elif self.session_locked_register in ("polite", "casual"):
            out["_default"] = self.session_locked_register
        elif self.auto_decision is not None and self.auto_decision.register in ("polite", "casual"):
            out["_default"] = self.auto_decision.register
        for key in set(self.counts.keys()) | set(self.locked.keys()):
            reg = self.get_register_hint(key if key != "_default" else "")
            if reg:
                out[key] = reg
        return out
