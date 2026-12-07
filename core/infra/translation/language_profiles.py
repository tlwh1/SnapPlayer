"""다국어 자막 번역의 공통 파이프라인과 언어별 특화 정책을 분리·관리하는 중앙 프로파일(SSOT).

공통 품질 검수·중복 탐지·줄바꿈·문장 경계 처리가 `if target_lang != "ko": return` 같은
임시 분기에 흩어지지 않도록, 목표 언어별 문자계·조밀도·부정 표현·어조 전략을
단일 프로파일 객체로 정의합니다.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Optional

from core.infra.translation.script_bleed_ko import has_foreign_script_bleed


_HANGUL_RE = re.compile(r"[\uac00-\ud7af]")
_KANA_RE = re.compile(r"[\u3040-\u30ff\uff65-\uff9f]")
_HANZI_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_NON_KO_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff65-\uff9f]")
_ANY_CJK_IN_LATIN_RE = re.compile(r"[\uac00-\ud7af\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff65-\uff9f]")
_HANGUL_OR_KANA_RE = re.compile(r"[\uac00-\ud7af\u3040-\u30ff\uff65-\uff9f]")

_KO_NEGATION_CUE_RE = re.compile(
    r"(?:(?:^|\s)(?:안\s*|못\s*|아니))|않|없|말아|말고|마[.\s!?]|절대|별로|전혀|그만|피하|불가|금지|"
    r"글쎄|모르|몰라|실패|부족|제외|빼고|대신|덜\s*|멈추|어렵|어려|힘들|아니라|아닌|아냐|아니야|아닙니다|아니에요|아닐|말지"
)
_EN_NEGATION_CUE_RE = re.compile(
    r"\b(?:no|not|never|none|nothing|nobody|nowhere|neither|nor|without|lack(?:ing)?|"
    r"hardly|barely|scarcely|rarely|seldom|fail(?:ed|s|ing)?|unable|impossible|stop|"
    r"avoid|refuse|don['’]t|doesn['’]t|didn['’]t|can['’]t|cannot|couldn['’]t|"
    r"won['’]t|wouldn['’]t|isn['’]t|aren['’]t|wasn['’]t|weren['’]t|haven['’]t|hasn['’]t|hadn['’]t|shouldn['’]t)\b",
    re.IGNORECASE,
)
_JA_NEGATION_CUE_RE = re.compile(
    r"(?:ない|ません|なかった|ませんでした|ぬ|ず|じゃな|ではな|なく|無理|不可能|禁止|やめ|違[うい]|いいえ|いや)"
)
_ZH_NEGATION_CUE_RE = re.compile(
    r"(?:不[是会能要敢像知用够用]|没[有办法]|別|别|无[法论]|未|非|否|绝不|决不|不要|不能|不会|不是|没有|很难|难以)"
)
_ES_NEGATION_CUE_RE = re.compile(
    r"\b(?:no|nunca|jamás|nada|nadie|ningún|ninguna|ninguno|tampoco|sin|imposible|difícil)\b",
    re.IGNORECASE,
)
_FR_NEGATION_CUE_RE = re.compile(
    r"\b(?:ne|n['’]|pas|jamais|rien|personne|aucun|aucune|sans|non|impossible|difficile)\b",
    re.IGNORECASE,
)
_DE_NEGATION_CUE_RE = re.compile(
    r"\b(?:nicht|nie|niemals|nichts|niemand|kein|keine|keinen|ohne|nein|unmöglich)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TargetLanguageProfile:
    """목표 언어별 문자계·검증 임계값·어조 전략 프로파일."""

    code: str
    llm_name: str
    is_cjk: bool
    is_spaceless: bool
    register_strategy: str  # "korean_speech_level" | "japanese_honorific_pronoun" | "none"
    forbidden_script_re: Optional[re.Pattern[str]]
    min_exact_dup_chars: int
    min_fuzzy_dup_chars: int
    negation_cue_re: Optional[re.Pattern[str]]
    latin_ratio_bounds: tuple[float, float]
    cjk_ratio_bounds: tuple[float, float]
    default_line_width: int


_PROFILES: dict[str, TargetLanguageProfile] = {
    "ko": TargetLanguageProfile(
        code="ko",
        llm_name="Korean",
        is_cjk=True,
        is_spaceless=False,
        register_strategy="korean_speech_level",
        forbidden_script_re=_NON_KO_CJK_RE,
        min_exact_dup_chars=5,
        min_fuzzy_dup_chars=8,
        negation_cue_re=_KO_NEGATION_CUE_RE,
        latin_ratio_bounds=(0.30, 1.25),
        cjk_ratio_bounds=(0.55, 1.65),
        default_line_width=22,
    ),
    "ja": TargetLanguageProfile(
        code="ja",
        llm_name="Japanese",
        is_cjk=True,
        is_spaceless=True,
        register_strategy="japanese_honorific_pronoun",
        forbidden_script_re=_HANGUL_RE,
        min_exact_dup_chars=4,
        min_fuzzy_dup_chars=6,
        negation_cue_re=_JA_NEGATION_CUE_RE,
        latin_ratio_bounds=(0.30, 1.35),
        cjk_ratio_bounds=(0.55, 1.75),
        default_line_width=22,
    ),
    "zh": TargetLanguageProfile(
        code="zh",
        llm_name="Chinese",
        is_cjk=True,
        is_spaceless=True,
        register_strategy="none",
        forbidden_script_re=_HANGUL_OR_KANA_RE,
        min_exact_dup_chars=4,
        min_fuzzy_dup_chars=6,
        negation_cue_re=_ZH_NEGATION_CUE_RE,
        latin_ratio_bounds=(0.25, 1.15),
        cjk_ratio_bounds=(0.45, 1.45),
        default_line_width=22,
    ),
    "en": TargetLanguageProfile(
        code="en",
        llm_name="English",
        is_cjk=False,
        is_spaceless=False,
        register_strategy="none",
        forbidden_script_re=_ANY_CJK_IN_LATIN_RE,
        min_exact_dup_chars=6,
        min_fuzzy_dup_chars=10,
        negation_cue_re=_EN_NEGATION_CUE_RE,
        latin_ratio_bounds=(0.50, 1.75),
        cjk_ratio_bounds=(0.95, 4.20),
        default_line_width=44,
    ),
    "es": TargetLanguageProfile(
        code="es",
        llm_name="Spanish",
        is_cjk=False,
        is_spaceless=False,
        register_strategy="none",
        forbidden_script_re=_ANY_CJK_IN_LATIN_RE,
        min_exact_dup_chars=6,
        min_fuzzy_dup_chars=10,
        negation_cue_re=_ES_NEGATION_CUE_RE,
        latin_ratio_bounds=(0.50, 1.85),
        cjk_ratio_bounds=(1.00, 4.40),
        default_line_width=44,
    ),
    "fr": TargetLanguageProfile(
        code="fr",
        llm_name="French",
        is_cjk=False,
        is_spaceless=False,
        register_strategy="none",
        forbidden_script_re=_ANY_CJK_IN_LATIN_RE,
        min_exact_dup_chars=6,
        min_fuzzy_dup_chars=10,
        negation_cue_re=_FR_NEGATION_CUE_RE,
        latin_ratio_bounds=(0.50, 1.85),
        cjk_ratio_bounds=(1.00, 4.40),
        default_line_width=44,
    ),
    "de": TargetLanguageProfile(
        code="de",
        llm_name="German",
        is_cjk=False,
        is_spaceless=False,
        register_strategy="none",
        forbidden_script_re=_ANY_CJK_IN_LATIN_RE,
        min_exact_dup_chars=6,
        min_fuzzy_dup_chars=10,
        negation_cue_re=_DE_NEGATION_CUE_RE,
        latin_ratio_bounds=(0.50, 1.90),
        cjk_ratio_bounds=(1.00, 4.50),
        default_line_width=44,
    ),
}

_NAME_TO_CODE: dict[str, str] = {
    "ko": "ko",
    "kor": "ko",
    "korean": "ko",
    "한국어": "ko",
    "ja": "ja",
    "jp": "ja",
    "jpn": "ja",
    "japanese": "ja",
    "일본어": "ja",
    "zh": "zh",
    "zho": "zh",
    "yue": "zh",
    "chinese": "zh",
    "중국어": "zh",
    "en": "en",
    "eng": "en",
    "english": "en",
    "영어": "en",
    "es": "es",
    "spa": "es",
    "spanish": "es",
    "스페인어": "es",
    "fr": "fr",
    "fra": "fr",
    "fre": "fr",
    "french": "fr",
    "프랑스어": "fr",
    "de": "de",
    "deu": "de",
    "ger": "de",
    "german": "de",
    "독일어": "de",
}


def normalize_lang_code(lang: Optional[str], *, default: str = "ko") -> str:
    """언어 코드·표기명('zh-Hant', 'Japanese', '한국어')을 2자리 표준 코드로 정규화합니다."""
    raw = str(lang or "").strip().lower()
    if not raw:
        return default
    if raw in _NAME_TO_CODE:
        return _NAME_TO_CODE[raw]
    base = raw.split("-")[0].split("_")[0].strip()
    if base in _NAME_TO_CODE:
        return _NAME_TO_CODE[base]
    return base or default


def get_target_language_profile(target_lang: Optional[str]) -> TargetLanguageProfile:
    """목표 언어에 해당하는 중앙 프로파일을 반환합니다(미등록 라틴/기타 코드는 안전 기본값 사용)."""
    code = normalize_lang_code(target_lang, default="ko")
    if code in _PROFILES:
        return _PROFILES[code]
    return TargetLanguageProfile(
        code=code,
        llm_name=code,
        is_cjk=False,
        is_spaceless=False,
        register_strategy="none",
        forbidden_script_re=_ANY_CJK_IN_LATIN_RE,
        min_exact_dup_chars=6,
        min_fuzzy_dup_chars=10,
        negation_cue_re=None,
        latin_ratio_bounds=(0.45, 1.85),
        cjk_ratio_bounds=(0.90, 4.40),
        default_line_width=44,
    )


def has_target_script_bleed(text: str, *, target_lang: str = "ko") -> bool:
    """목표 언어 출력에서 허용되지 않는 타 문자계(예: 영문 출력의 한글, 한국어 출력의 가나/한자) 혼입을 판별합니다."""
    clean = str(text or "").strip()
    if not clean:
        return False
    profile = get_target_language_profile(target_lang)
    if profile.code == "ko":
        return has_foreign_script_bleed(clean)
    if profile.forbidden_script_re is None:
        return False
    return bool(profile.forbidden_script_re.search(clean))


_UNFIXED_SOURCE_LANGS: frozenset[str] = frozenset(
    {"", "auto", "mixed", "und", "unknown", "none", "null", "mul", "zxx"}
)
_CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")
_LATIN_ALPHA_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]")
_STAGE_CUE_ONLY_RE = re.compile(r"^\[[^\]]{1,24}\]$")
_LATIN_LANG_CODES: frozenset[str] = frozenset(
    {"en", "es", "fr", "de", "it", "pt", "nl", "pl", "sv", "fi", "da", "cs", "ro", "hu", "tr", "vi", "id"}
)
_ES_DIACRITICS_RE = re.compile(r"[ñÑ¿¡]")
_FR_DIACRITICS_RE = re.compile(r"[çÇœŒæÆàÀèÈêÊîÎôÔûÛùÙ]")
_DE_DIACRITICS_RE = re.compile(r"[ßäÄöÖüÜ]")
_ES_MARKER_WORDS: frozenset[str] = frozenset(
    {
        "hola", "gracias", "buenos", "buenas", "mañana", "ahora", "aquí", "porque", "dónde", "donde",
        "cuando", "cuándo", "qué", "cómo", "también", "pero", "muy", "tengo", "quiero", "necesito",
        "está", "están", "minutos", "segundos", "puedo", "puede", "puedes", "podemos", "salir",
        "casa", "hacer", "hago", "tiene", "tienen", "para", "como", "esta", "este", "esto",
        "ese", "eso", "sin", "con", "todo", "todos", "nada", "algo", "solo", "siempre", "nunca",
        "voy", "vas", "va", "vamos", "van", "al", "del", "cine", "estoy", "estás", "estamos",
        "soy", "eres", "somos", "mas", "más", "habla", "lento", "buen", "bien", "favor", "claro",
    }
)
_FR_MARKER_WORDS: frozenset[str] = frozenset(
    {
        "bonjour", "merci", "oui", "pourquoi", "comment", "avec", "dans", "pour", "très", "maintenant",
        "toujours", "aujourd'hui", "vous", "nous", "mais", "parce", "est", "sont", "je", "tu", "il",
        "elle", "t'aime", "aime", "c'est", "pas", "suis", "fait", "salut", "bien",
    }
)
_DE_MARKER_WORDS: frozenset[str] = frozenset(
    {
        "danke", "bitte", "guten", "nicht", "warum", "aber", "und", "sehr", "jetzt", "heute", "morgen",
        "mit", "für", "wir", "sind", "ich", "minuten", "sekunden", "es", "geht", "gut", "das", "ist",
        "wie", "ein", "eine", "hallo",
    }
)
_EN_FUNCTION_WORDS: frozenset[str] = frozenset(
    {"what", "where", "when", "why", "who", "how", "is", "are", "was", "were", "the", "a", "an", "this", "that", "these", "those", "it", "you", "they", "we", "have", "has", "do", "does", "did", "can", "will", "would"}
)
_EN_BORROWED_DIACRITIC_RE = re.compile(
    r"\b(?:d[eé]j[aà]\s*vu|caf[eé]|r[eé]sum[eé]|na[iï]ve|fianc[eé]e?|clich[eé]|fa[cç]ade|souffl[eé]|entree|entr[eé]e|raison\s+d'[eê]tre)\b",
    re.IGNORECASE,
)
_LATIN_TOKEN_RE = re.compile(r"[a-zà-öø-ÿ']+")


def _infer_non_english_latin_lang(text: str) -> str:
    """라틴 문자권 문장에서 스페인어·프랑스어·독일어의 고유 철자·불용어 단서를 판별합니다."""
    norm_text = text.lower().replace("’", "'").replace("‘", "'")
    tokens = _LATIN_TOKEN_RE.findall(norm_text)
    token_set = set(tokens)
    es_hits = len(token_set & _ES_MARKER_WORDS)
    fr_hits = len(token_set & _FR_MARKER_WORDS)
    de_hits = len(token_set & _DE_MARKER_WORDS)
    en_hits = len(token_set & _EN_FUNCTION_WORDS)
    if _ES_DIACRITICS_RE.search(text) and not (en_hits >= 2 and es_hits == 0):
        return "es"
    if _DE_DIACRITICS_RE.search(text) and not (en_hits >= 2 and de_hits == 0):
        return "de"
    if _FR_DIACRITICS_RE.search(text):
        # 'What is déjà vu?'처럼 영어 문장 구조 속 프랑스어 외래 차용어는 영어로 유지
        stripped_borrowed = _EN_BORROWED_DIACRITIC_RE.sub(" ", text)
        if _FR_DIACRITICS_RE.search(stripped_borrowed) or en_hits == 0:
            return "fr"
    if not tokens:
        return ""
    if en_hits >= 2 and max(es_hits, fr_hits, de_hits) < en_hits:
        return ""
    # 쉼표/공백 문장 내 고빈도 고유 단어 최소 2개 이상(또는 단독 짧은 인사말 1개 + 전어휘 일치) 시 안전 판별
    best_lang, best_hits = max(
        (("es", es_hits), ("fr", fr_hits), ("de", de_hits)),
        key=lambda item: item[1],
    )
    if best_hits >= 2 or (best_hits == 1 and len(tokens) <= 3):
        return best_lang
    return ""


def infer_segment_source_lang(
    text: Optional[str],
    *,
    segment_lang: Optional[str] = None,
    chunk_source_lang: Optional[str] = None,
    default: str = "en",
) -> str:
    """세그먼트의 메타 언어 태그와 실제 문자계를 결합해 유효 원어 코드를 추론합니다.

    다국어 혼용(`mixed`) 또는 자동 감지(`auto`) 청크에서 ASR `info.language`가
    단일 언어로 일괄 찍히더라도, 한글·가나·한자·라틴 문자계 단서로 세그먼트별 실제 원어를 복원합니다.
    """
    seg_norm = normalize_lang_code(segment_lang, default="")
    chunk_norm = normalize_lang_code(chunk_source_lang, default="")
    seg_fixed = seg_norm if seg_norm not in _UNFIXED_SOURCE_LANGS else ""
    chunk_fixed = chunk_norm if chunk_norm not in _UNFIXED_SOURCE_LANGS else ""

    clean = str(text or "").strip()
    if not clean or _STAGE_CUE_ONLY_RE.match(clean):
        return seg_fixed or chunk_fixed or default

    has_kana = bool(_KANA_RE.search(clean))
    has_hangul = bool(_HANGUL_RE.search(clean))
    has_hanzi = bool(_HANZI_RE.search(clean))
    has_cyrillic = bool(_CYRILLIC_RE.search(clean))
    has_latin = bool(_LATIN_ALPHA_RE.search(clean))

    # 가나(일본어) 또는 한글(한국어)은 타 문자계와 혼동되지 않으므로 단일/혼용 모드 모두에서 우선 판별
    if has_kana:
        return "ja"
    if has_hangul:
        return "ko"

    # 명시적 단일 언어 모드(영어 기본 태그 제외)에서는 비한글/비가나(한자·라틴 계열 등)에 대해 메타 태그를 우선 신뢰
    if chunk_fixed and chunk_fixed != "en" and (not seg_fixed or seg_fixed == chunk_fixed):
        if seg_fixed:
            return seg_fixed

    if has_hanzi:
        if seg_fixed == "ja" or chunk_fixed == "ja":
            return "ja"
        return "zh"
    if has_cyrillic:
        return seg_fixed if seg_fixed in ("ru", "uk", "bg") else "ru"
    if has_latin:
        latin_cue = _infer_non_english_latin_lang(clean) if chunk_fixed in ("", "en") else ""
        if latin_cue:
            return latin_cue
        if seg_fixed in _LATIN_LANG_CODES:
            return seg_fixed
        if chunk_fixed in _LATIN_LANG_CODES:
            return chunk_fixed
        return "en"

    return seg_fixed or chunk_fixed or default

