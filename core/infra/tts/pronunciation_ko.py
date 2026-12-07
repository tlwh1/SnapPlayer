"""한국어 더빙(TTS) 전용 발음 정규화(G2P/TN) 및 실시간 비동기 고유명사 발음 사전.

화면 자막 텍스트(예: "니콘 Z9 II 251페이지 8.3K 60fps")는 그대로 유지한 채,
TTS 합성 직전 텍스트만 자연스러운 한국어 구어체 발음
("니콘 지나인 투 이백오십일 페이지 팔 점 삼 케이 육십 프레임")으로
0ms 지연으로 치환합니다.

유지보수·확장 구조:
- 기본 사전: `core/infra/tts/pronunciation_rules_ko.json`
- 사용자 오버라이드 사전(선택): `data/tts_pronunciation_overrides.json`
  (파일 수정 시 mtime 자동 감지로 서버 재시작 없이 즉시 반영)
- 숫자·날짜·시각·비율·단위 구어체 변환: `core/infra/tts/korean_number_reader.py`
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import threading
from typing import Any, Callable, Mapping, Optional

from core.infra.financial_identifiers import normalize_retirement_plan_source, read_retirement_plan_ids
from core.infra.korean_josa import sub_with_korean_josa
from core.infra.term_pattern import build_flexible_term_regex_str
from core.infra.tts.korean_number_reader import convert_korean_numbers_for_tts, int_to_sino_ko
from core.logger import get_logger

logger = get_logger("substream.tts.pronunciation_ko")

_DEFAULT_RULES_PATH = Path(__file__).resolve().with_name("pronunciation_rules_ko.json")
_DEFAULT_USER_OVERRIDE_PATH = Path(__file__).resolve().parents[3] / "data" / "tts_pronunciation_overrides.json"

_ALPHA_KO_MAP: dict[str, str] = {
    "A": "에이",
    "B": "비",
    "C": "씨",
    "D": "디",
    "E": "이",
    "F": "에프",
    "G": "지",
    "H": "에이치",
    "I": "아이",
    "J": "제이",
    "K": "케이",
    "L": "엘",
    "M": "엠",
    "N": "엔",
    "O": "오",
    "P": "피",
    "Q": "큐",
    "R": "알",
    "S": "에스",
    "T": "티",
    "U": "유",
    "V": "브이",
    "W": "더블유",
    "X": "엑스",
    "Y": "와이",
    "Z": "지",
}

_SINGLE_DIGIT_EN_MAP: dict[str, str] = {
    "0": "제로",
    "1": "원",
    "2": "투",
    "3": "쓰리",
    "4": "포",
    "5": "파이브",
    "6": "식스",
    "7": "세븐",
    "8": "에이트",
    "9": "나인",
}

_DIGIT_CODE_KO_MAP: dict[str, str] = {
    "0": "영",
    "1": "일",
    "2": "이",
    "3": "삼",
    "4": "사",
    "5": "오",
    "6": "육",
    "7": "칠",
    "8": "팔",
    "9": "구",
}

_ROMAN_NUMERAL_MAP: dict[str, str] = {
    "I": "원",
    "II": "투",
    "III": "쓰리",
    "IV": "포",
    "V": "파이브",
    "VI": "식스",
    "VII": "세븐",
    "VIII": "에이트",
    "IX": "나인",
    "X": "텐",
}

_FALLBACK_SHORT_UPPER_EXCLUSIONS: frozenset[str] = frozenset(
    {"IS", "IN", "ON", "AT", "TO", "OF", "OR", "BY", "IT", "WE", "HE", "NO", "OK", "AM", "PM", "AN", "AS", "SO", "IF", "UP", "DO", "GO", "MY", "ME"}
)


@dataclass(frozen=True)
class PronunciationRuleSet:
    """외부 JSON 사전에서 로드·병합된 불변 한국어 TTS 발음 규칙 스냅샷."""

    acronyms: dict[str, str]
    brand_terms: dict[str, str]
    units: dict[str, str]
    native_counters: tuple[str, ...]
    sino_counters: tuple[str, ...]
    custom_overrides: dict[str, str]
    unit_regex: re.Pattern[str]
    brand_phrases: tuple[tuple[re.Pattern[str], str], ...] = ()


_RULES_LOCK = threading.Lock()
_CACHED_RULES: Optional[PronunciationRuleSet] = None
_CACHED_MTIMES: tuple[float, float] = (-1.0, -1.0)


def _safe_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime if path.exists() else -1.0
    except OSError:
        return -1.0


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.warning("TTS 발음 규칙 JSON 로드 실패 (%s): %s", path, exc)
        return {}


def _build_unit_regex(units: Mapping[str, str]) -> re.Pattern[str]:
    ordered = sorted((k for k in units.keys() if k), key=len, reverse=True)
    if not ordered:
        ordered = ["mm", "cm", "km", "gb", "tb", "mb", "kb", "hz"]
    alt = "|".join(re.escape(u) for u in ordered)
    return re.compile(
        rf"(\d+(?:\.\d+)?)\s*({alt})(?=$|[\s.,?!~·/()가-힣])",
        re.IGNORECASE,
    )


def _pronunciation_pattern(term: str) -> re.Pattern[str]:
    if re.match(r"[A-Za-z0-9]", term):
        prefix = r"(?<![A-Za-z0-9])"
    elif re.match(r"[가-힣]", term):
        prefix = r"(?<![가-힣])"
    else:
        prefix = ""
    return re.compile(
        rf"{prefix}{build_flexible_term_regex_str(term)}(?=$|[\s.,?!~·:;/()\[\]가-힣])",
        re.IGNORECASE,
    )


def _load_rule_set_unlocked(
    base_path: Path = _DEFAULT_RULES_PATH,
    override_path: Path = _DEFAULT_USER_OVERRIDE_PATH,
) -> PronunciationRuleSet:
    base = _read_json_dict(base_path)
    over = _read_json_dict(override_path)

    acronyms: dict[str, str] = {
        str(k).strip(): str(v).strip()
        for k, v in (base.get("acronyms") or {}).items()
        if str(k).strip() and str(v).strip()
    }
    for k, v in (over.get("acronyms") or {}).items():
        if str(k).strip() and str(v).strip():
            acronyms[str(k).strip()] = str(v).strip()

    brand_terms: dict[str, str] = {
        str(k).strip().lower(): str(v).strip()
        for k, v in (base.get("brand_terms") or {}).items()
        if str(k).strip() and str(v).strip()
    }
    for k, v in (over.get("brand_terms") or {}).items():
        if str(k).strip() and str(v).strip():
            brand_terms[str(k).strip().lower()] = str(v).strip()

    units: dict[str, str] = {
        str(k).strip().lower(): str(v).strip()
        for k, v in (base.get("units") or {}).items()
        if str(k).strip() and str(v).strip()
    }
    for k, v in (over.get("units") or {}).items():
        if str(k).strip() and str(v).strip():
            units[str(k).strip().lower()] = str(v).strip()

    native_list = list(base.get("native_counters") or []) + list(over.get("native_counters") or [])
    sino_list = list(base.get("sino_counters") or []) + list(over.get("sino_counters") or [])
    native_counters = tuple(dict.fromkeys(str(c).strip() for c in native_list if str(c).strip()))
    sino_counters = tuple(dict.fromkeys(str(c).strip() for c in sino_list if str(c).strip()))

    custom_overrides: dict[str, str] = {
        str(k).strip(): str(v).strip()
        for k, v in (over.get("custom_overrides") or {}).items()
        if str(k).strip() and str(v).strip()
    }

    return PronunciationRuleSet(
        acronyms=acronyms,
        brand_terms=brand_terms,
        units=units,
        native_counters=native_counters,
        sino_counters=sino_counters,
        custom_overrides=custom_overrides,
        unit_regex=_build_unit_regex(units),
        brand_phrases=tuple(
            (_pronunciation_pattern(term), brand_terms[term])
            for term in sorted(brand_terms, key=len, reverse=True)
            if any(separator in term for separator in (" ", "-", "_"))
        ),
    )


def get_pronunciation_rules(
    *,
    base_path: Path = _DEFAULT_RULES_PATH,
    override_path: Path = _DEFAULT_USER_OVERRIDE_PATH,
    force_reload: bool = False,
) -> PronunciationRuleSet:
    """기본 JSON + 사용자 오버라이드 JSON을 mtime 캐시로 로드해 반환합니다."""
    global _CACHED_RULES, _CACHED_MTIMES
    is_default = (base_path == _DEFAULT_RULES_PATH and override_path == _DEFAULT_USER_OVERRIDE_PATH)
    if not is_default:
        return _load_rule_set_unlocked(base_path, override_path)

    mtimes = (_safe_mtime(base_path), _safe_mtime(override_path))
    with _RULES_LOCK:
        if force_reload or _CACHED_RULES is None or mtimes != _CACHED_MTIMES:
            _CACHED_RULES = _load_rule_set_unlocked(base_path, override_path)
            _CACHED_MTIMES = mtimes
        return _CACHED_RULES


def reload_pronunciation_rules() -> PronunciationRuleSet:
    """외부 JSON 발음 규칙을 즉시 다시 읽어 캐시를 갱신합니다."""
    return get_pronunciation_rules(force_reload=True)


# 하위 호환성 유지용 모듈 상수 (초기 JSON 스냅샷 기준)
_INIT_RULES = get_pronunciation_rules()
_ACRONYM_KO_MAP: dict[str, str] = _INIT_RULES.acronyms
_BRAND_TERM_KO_MAP: dict[str, str] = _INIT_RULES.brand_terms
_UNIT_KO_MAP: dict[str, str] = _INIT_RULES.units

# 영문/기호 토큰 경계 (앞은 비영문숫자, 뒤는 공백/문장부호/한글조사/끝)
_TOKEN_BOUNDARY_RIGHT = r"(?=$|[\s.,?!~·:;/()\[\]가-힣])"
_TOKEN_BOUNDARY_LEFT = r"(?:(?<=^)|(?<=[\s(\[/·~가-힣]))"

_USB_TYPE_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}USB[\-\s]?([A-C]){_TOKEN_BOUNDARY_RIGHT}", re.IGNORECASE)
_WIFI_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}Wi[\-\s]?Fi(?:\s*(\d+[A-Za-z]?))?{_TOKEN_BOUNDARY_RIGHT}", re.IGNORECASE)
_LOG_PROFILE_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}([NSCV])[\-\s]?Log(\d*){_TOKEN_BOUNDARY_RIGHT}", re.IGNORECASE)
_CODEC_H26X_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}H\.?(264|265){_TOKEN_BOUNDARY_RIGHT}", re.IGNORECASE)
_JS_FRAMEWORK_KO: dict[str, str] = {
    "three": "쓰리",
    "node": "노드",
    "next": "넥스트",
    "nuxt": "넉스트",
    "vue": "뷰",
    "react": "리액트",
    "express": "익스프레스",
    "nest": "네스트",
}
_JS_FRAMEWORK_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}({'|'.join(_JS_FRAMEWORK_KO.keys())})\.?js{_TOKEN_BOUNDARY_RIGHT}",
    re.IGNORECASE,
)
_SHUTTER_FRAC_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}1\s*/\s*(\d+)\s*(?:s|sec|초){_TOKEN_BOUNDARY_RIGHT}", re.IGNORECASE)
_APERTURE_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}[fF]\s*/?\s*(\d+(?:\.\d+)?){_TOKEN_BOUNDARY_RIGHT}")
_RESOLUTION_K_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}(\d+(?:\.\d+)?)\s*[Kk]{_TOKEN_BOUNDARY_RIGHT}")
_RESOLUTION_P_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}(24|25|30|48|50|60|100|120|240|360|480|720|1080|1440|2160)\s*p{_TOKEN_BOUNDARY_RIGHT}")
_FPS_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}(\d+(?:\.\d+)?)\s*fps{_TOKEN_BOUNDARY_RIGHT}", re.IGNORECASE)
_TEMP_C_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*(?:℃|°\s*C)(?=$|[\s.,?!~·/()가-힣])", re.IGNORECASE)
_TEMP_F_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*(?:℉|°\s*F)(?=$|[\s.,?!~·/()가-힣])", re.IGNORECASE)
_RESOLUTION_XY_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}(\d{{3,4}})\s*[xX×]\s*(\d{{3,4}}){_TOKEN_BOUNDARY_RIGHT}")
_MULTIPLIER_X_BEFORE_BAE_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}(\d+(?:\.\d+)?)\s*[xX×](?=\s*배)")
_MULTIPLIER_X_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}(\d+(?:\.\d+)?)\s*[xX×](?=$|[\s.,?!~·/()가-힣])")
_RANGE_UNIT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*[\-~–—]\s*(\d+(?:\.\d+)?)\s*(mm|cm|km|m|kg|g|GB|TB|MB|Hz|fps|%)?(?=$|[\s.,?!가-힣])",
    re.IGNORECASE,
)
_DIM_G_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}([2-5])\s*([DG]){_TOKEN_BOUNDARY_RIGHT}")

# 모델명: 대문자 1~3자 + 숫자 (예: Z9, Z8, A7R, M4, S25, X100, X100VI)
_MODEL_ROMAN_ATTACHED_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}([A-Z]{{1,3}})(\d{{1,3}})(VIII|VII|VI|IV|IX|III|II|X|V)(?=$|[\s.,?!가-힣])"
)
# 모델 코드 + 공백/하이픈 + 세대 숫자 (예: A7R 5, A7R 6, A7R5, A7S 3, Z6 3, R5 2)
_MODEL_ALNUM_WITH_GEN_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}([A-Z]{{1,3}})[\- ]?(\d{{1,3}})(?:([A-Z]{{1,2}})[\- ]?([1-9])|[\- ]+([1-9]))(?=$|[\s.,?!~·/()가-힣])"
)
_MODEL_ALNUM_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}([A-Z]{{1,3}})[\- ]?(\d{{1,4}})([A-Z])?(?=$|[\s.,?!~·/()가-힣])"
)
_HANGUL_PRODUCT_NAMES_GROUP = (
    r"제미나이|지피티|클로드|라마|소넷|오푸스|하이쿠|미스트랄|딥시크|그록|퍼플렉시티|컨텍스트|코파일럿|커서|노션|"
    r"알파|마크|프로|맥스|울트라|미니|에어|아이폰|아이패드|맥북|갤럭시|픽셀|고프로|라이카|젬마|큐원|스위치|플레이스테이션"
)
_HANGUL_PRODUCT_GEN_RE = re.compile(
    rf"({_HANGUL_PRODUCT_NAMES_GROUP})"
    r"[\s\-]*([1-9])(?!(?:\s*(?:개|대|명|번|번째|층|시|분|초|년|월|일|주|달|살|권|장|잔|병|마리|쪽|배|회|차|가지|종류)))(?=$|[\s.,?!~·/()가-힣])"
)
# 브랜드·약어·모델명 + 소수점 버전 (예: GPT-6.2, Claude 3.5, Qwen2.5, 제미나이 2.5)
_BRAND_VERSION_DECIMAL_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}([A-Za-z][A-Za-z0-9]{{1,15}}|{_HANGUL_PRODUCT_NAMES_GROUP})[\s\-_]*[vV]?(\d+(?:\.\d+)+)"
    r"(?!(?:배|배속|케이|K|k|미리|mm|cm|m|fps|Hz|kHz|MHz|GHz|GB|MB|TB|KB|W|V|A|%|퍼센트|달러|유로|엔))"
    r"(?=$|[\s.,?!~·:;/()\[\]가-힣])"
)
_ROMAN_DECIMAL_EXCL_SET = {"II", "III", "IV", "VI", "VII", "VIII", "IX"}
# 대소문자 혼합 브랜드·모델 + 숫자 (예: Pro2, Pro3, Gemma3, Qwen3, Context7, Gemini4, iPhone 16)
_NAMED_MODEL_ALNUM_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}([A-Za-z]{{2,14}})([\- ]?)(\d{{1,4}})([A-Z])?(?=$|[\s.,?!~·/()가-힣])"
)
# 단일 대문자 시리즈 접두어 + 하이픈 모델 (예: X-Pro2, X-Pro3, X-Pro, X-T5, X-H2S)
_SERIES_HYPHEN_NAMED_MODEL_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}([A-HJ-Z])-([A-Za-z]{{1,14}})(?:[\- ]?(\d{{1,4}})([A-Z])?)?(?=$|[\s.,?!~·/()가-힣])"
)
# 단일 대문자 시리즈 접두어 (예: X Pro, X 카메라, Z 마운트) - 1인칭 'I' 및 영어 소문자 문맥 제외
_SINGLE_SERIES_PREFIX_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}([B-HJ-Z])(?=\s+(?:pro|air|mini|max|ultra|plus|lite|mark|[가-힣]))",
    re.IGNORECASE,
)
# 로마 숫자 단독 (II~X: 안전하게 항상 변환)
_ROMAN_MULTI_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}(VIII|VII|VI|IV|IX|III|II)(?=$|[\s.,?!가-힣])"
)
# 문맥 기반 로마 숫자 I, V, X (앞에 모델/시리즈 단어가 있을 때만)
_ROMAN_CONTEXT_RE = re.compile(
    r"((?:마크|파트|페이즈|시즌|챕터|시리즈|세대|모델|지[원투쓰리포파이브식스세븐에이트나인]|에이[원투쓰리포파이브식스세븐에이트나인]|엠[원투쓰리포파이브식스세븐에이트나인]|알[원투쓰리포파이브식스세븐에이트나인]|엑스\s*\d+|알파|니콘|캐논|소니|후지|[A-Za-z가-힣]+\d+|\d+)\s+)(I|V|X)(?=$|[\s.,?!가-힣])"
)

# 천체·구역·카탈로그·식별 코드 읽기용 패턴 (단위/해상도/화폐 등 제외)
_CODE_SUFFIX_UNIT_EXCLUSIONS: frozenset[str] = frozenset(
    {
        "GB", "TB", "MB", "KB", "PB", "HZ", "KHZ", "MHZ", "GHZ", "THZ",
        "FPS", "MM", "CM", "KM", "NM", "UM", "KG", "MG", "ML",
        "KW", "MW", "GW", "MAH", "KWH", "DB", "MP", "EV", "ND",
        "AM", "PM", "AD", "BC", "CE", "KRW", "USD", "EUR", "JPY",
        "RPM", "MPH", "KPH", "KMH", "PSI", "ATM", "LUX", "DPI", "PPI", "NIT", "NITS",
        "HDR", "SDR", "RGB", "RAW", "LED", "LCD", "OLED", "QLED",
        "USB", "HDMI", "NVME", "ISO", "ST", "RD", "TH", "PX", "VW", "VH", "EM", "MS",
    }
)
_DIGITS_LETTERS_CODE_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}(\d{{1,6}})([A-Z]{{2,4}})(\d{{0,3}}[A-Z]?){_TOKEN_BOUNDARY_RIGHT}"
)
_CELESTIAL_CATALOG_READ_MAP: dict[str, str] = {
    "TRAPPIST": "트라피스트",
    "KEPLER": "케플러",
}
_CELESTIAL_CATALOG_PREFIX_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}"
    r"(NGC|IC|UGC|PGC|PSR|SDSS|WISE|OGLE|MOA|HIP|HR|GJ|LHS|LP|WD|TOI|KOI|TIC|KIC|EPIC|GSC|SGR|GRB|SN|GW|WASP|TRAPPIST|KEPLER|Kepler|kepler|K2)"
    r"[\s\-]?([A-Z]?\d[\dA-Za-z+\-]{0,12})"
    rf"{_TOKEN_BOUNDARY_RIGHT}"
)
_ASTEROID_PROVISIONAL_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}((?:19|20)\d{{2}})\s+([A-Z]{{2}})(\d{{1,4}}){_TOKEN_BOUNDARY_RIGHT}"
)
_CELESTIAL_HD_STAR_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}(HD)\s*(\d{{4,6}})([b-h]){_TOKEN_BOUNDARY_RIGHT}"
)
_SECTOR_CTX_WORDS = r"(?:Sector|구역|섹터|행성|왜소행성|외계행성|소행성|혜성|은하|항성|성운|성단|좌표|코드|번호|카탈로그)"
_SECTOR_CODE_BODY = r"(?:[A-Z]{1,3}[\s\-]?\d{1,6}(?:\s*[A-Z]{1,4}\d{0,3})?|\d{1,6}(?:\s*[A-Z]{1,4}\d{0,3}))"
_SECTOR_LEADING_CODE_RE = re.compile(
    rf"({_SECTOR_CTX_WORDS}\s+)({_SECTOR_CODE_BODY}){_TOKEN_BOUNDARY_RIGHT}"
)
_SECTOR_TRAILING_CODE_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}({_SECTOR_CODE_BODY})(?=\s+{_SECTOR_CTX_WORDS})"
)

_ASCII_WORD_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}([A-Za-z][A-Za-z0-9'\-]{{1,28}})(?=$|[\s.,?!~·/()가-힣])")
_LATIN_EXTRACT_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9'\-]{1,28}\b")
_LATIN_PROPER_NAME_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Z][a-z]+(?:[-'’][A-Z]?[a-z]+)*\s+){1,3}[A-Z][a-z]+(?:[-'’][A-Z]?[a-z]+)*(?![A-Za-z0-9])"
)


def _spell_letters_ko(letters: str) -> str:
    return "".join(_ALPHA_KO_MAP.get(ch.upper(), ch) for ch in letters)


def _spell_digits_ko(digits: str) -> str:
    return "".join(_DIGIT_CODE_KO_MAP.get(ch, ch) for ch in digits)


def _spell_alnum_designation_ko(raw_code: str, *, sep: str = "") -> str:
    """천체·섹터·식별 코드('184JF', '2024 YR4', 'B1919+21')를 한글 숫자+자모 일대일 독음('일팔사제이에프')으로 변환합니다."""
    tokens = re.findall(r"\d+|[A-Za-z]+", str(raw_code or ""))
    if not tokens:
        return str(raw_code or "")
    parts: list[str] = []
    for tok in tokens:
        if tok.isdigit():
            parts.append(_spell_digits_ko(tok))
        else:
            parts.append(_spell_letters_ko(tok))
    return sep.join(parts)


def _format_model_code_ko(prefix: str, digits: str, suffix: str = "") -> str:
    pref_ko = _spell_letters_ko(prefix)
    if len(digits) == 1 and digits in _SINGLE_DIGIT_EN_MAP:
        num_ko = _SINGLE_DIGIT_EN_MAP[digits]
        core = f"{pref_ko}{num_ko}"
    else:
        core = f"{pref_ko} {digits}"
    if suffix:
        suf_ko = _ALPHA_KO_MAP.get(suffix.upper(), suffix)
        return f"{core} {suf_ko}"
    return core


def _format_version_digits_ko(version_str: str) -> str:
    """소수점 버전 번호('6.2', '3.5', '10.2')를 자연스러운 한국어 연음('육점이', '삼점오')으로 변환합니다."""
    parts = [p for p in str(version_str or "").split(".") if p]
    if not parts:
        return str(version_str or "")
    read_parts: list[str] = []
    for idx, seg in enumerate(parts):
        if idx > 0 and len(seg) >= 2 and seg.startswith("0"):
            # '3.05' -> '삼점영오'
            read_parts.append("".join("영" if ch == "0" else int_to_sino_ko(int(ch)) for ch in seg))
        elif len(seg) == 1:
            read_parts.append("영" if seg == "0" else int_to_sino_ko(int(seg)))
        else:
            read_parts.append(int_to_sino_ko(int(seg)))
    return "점".join(read_parts)


def _format_named_model_ko(
    name: str,
    sep: str,
    digits: str,
    suffix: str,
    rules: PronunciationRuleSet,
    raw_full: str,
) -> str:
    """대소문자 혼합 브랜드·모델명 + 숫자(예: Pro2, Context7, Gemini4, iPhone 16)를 구어체로 변환합니다."""
    low = name.lower()
    full_compact = f"{low}{digits}".lower()
    if full_compact in rules.brand_terms:
        base = rules.brand_terms[full_compact]
        if suffix:
            return f"{base} {_ALPHA_KO_MAP.get(suffix.upper(), suffix)}"
        return base

    known_brand = rules.brand_terms.get(low) or rules.acronyms.get(name.upper()) or rules.acronyms.get(name)
    attached_titlecase = (not sep or sep == "-") and name[:1].isupper()
    if not known_brand and not attached_titlecase:
        return raw_full

    if known_brand:
        if len(digits) == 1 and digits in _SINGLE_DIGIT_EN_MAP:
            need_space = sep == " " or len(known_brand) >= 3
            core = (
                f"{known_brand} {_SINGLE_DIGIT_EN_MAP[digits]}"
                if need_space
                else f"{known_brand}{_SINGLE_DIGIT_EN_MAP[digits]}"
            )
        else:
            core = f"{known_brand} {digits}"
    else:
        if len(digits) != 1 or digits not in _SINGLE_DIGIT_EN_MAP:
            return raw_full
        core = f"{name} {_SINGLE_DIGIT_EN_MAP[digits]}"

    if suffix:
        suf_ko = _ALPHA_KO_MAP.get(suffix.upper(), suffix)
        return f"{core} {suf_ko}"
    return core


def _apply_custom_pronunciations(text: str, custom_map: Optional[Mapping[str, str]]) -> str:
    if not custom_map:
        return text
    # 긴 키부터 우선 치환 ("Z9 II" -> "지나인 투"가 "Z9"보다 먼저 매칭되도록)
    items = sorted(
        ((str(k).strip(), str(v).strip()) for k, v in custom_map.items() if str(k).strip() and str(v).strip()),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
    out = text
    for src, dst in items:
        if src.lower() == dst.lower():
            continue
        out = sub_with_korean_josa(_pronunciation_pattern(src), lambda _m, d=dst: d, out)
    return out


def _stage_compound_tech(text: str) -> str:
    """Stage 1: USB-C, Wi-Fi, N-Log, H.264/265, 2D/3D/5G 같은 복합 기술 표기를 구어체로 변환합니다."""
    out = sub_with_korean_josa(
        _USB_TYPE_RE,
        lambda m: f"유에스비 {_ALPHA_KO_MAP.get(m.group(1).upper(), m.group(1))}",
        text,
    )
    out = sub_with_korean_josa(
        _WIFI_RE,
        lambda m: f"와이파이 {m.group(1)}".strip() if m.group(1) else "와이파이",
        out,
    )
    out = sub_with_korean_josa(
        _LOG_PROFILE_RE,
        lambda m: f"{_ALPHA_KO_MAP.get(m.group(1).upper(), m.group(1))}로그{(' ' + m.group(2)) if m.group(2) else ''}",
        out,
    )
    out = sub_with_korean_josa(
        _CODEC_H26X_RE,
        lambda m: "에이치 이육사" if m.group(1) == "264" else "에이치 이육오",
        out,
    )
    out = sub_with_korean_josa(
        _DIM_G_RE,
        lambda m: f"{_SINGLE_DIGIT_EN_MAP.get(m.group(1), m.group(1))}{'디' if m.group(2) == 'D' else '지'}",
        out,
    )
    out = sub_with_korean_josa(
        _JS_FRAMEWORK_RE,
        lambda m: f"{_JS_FRAMEWORK_KO.get(m.group(1).lower(), m.group(1))} 제이에스",
        out,
    )
    return out


def _stage_media_and_units(text: str, rules: PronunciationRuleSet) -> str:
    """Stage 2: 셔터 속도·조리개·해상도·fps·온도·범위·물리 단위를 한국어 단위로 변환합니다."""
    out = sub_with_korean_josa(_SHUTTER_FRAC_RE, lambda m: f"{m.group(1)}분의 1초", text)
    out = sub_with_korean_josa(_APERTURE_RE, lambda m: f"에프 {m.group(1)}", out)
    out = sub_with_korean_josa(
        _RESOLUTION_K_RE,
        lambda m: (
            f"{_SINGLE_DIGIT_EN_MAP[m.group(1)]}케이"
            if m.group(1) in _SINGLE_DIGIT_EN_MAP and m.group(1) in {"2", "4"}
            else f"{m.group(1)}케이"
        ),
        out,
    )
    out = sub_with_korean_josa(_RESOLUTION_P_RE, lambda m: f"{m.group(1)}피", out)
    out = sub_with_korean_josa(_FPS_RE, lambda m: f"{m.group(1)}프레임", out)
    out = sub_with_korean_josa(_TEMP_C_RE, lambda m: f"{m.group(1)}도", out)
    out = sub_with_korean_josa(_TEMP_F_RE, lambda m: f"화씨 {m.group(1)}도", out)
    out = sub_with_korean_josa(_RESOLUTION_XY_RE, lambda m: f"{m.group(1)} 바이 {m.group(2)}", out)
    out = _MULTIPLIER_X_BEFORE_BAE_RE.sub(r"\1", out)
    out = sub_with_korean_josa(_MULTIPLIER_X_RE, lambda m: f"{m.group(1)}배", out)
    out = sub_with_korean_josa(
        _RANGE_UNIT_RE,
        lambda m: (
            f"{m.group(1)}에서 {m.group(2)}"
            + (
                "퍼센트"
                if (m.group(3) or "") == "%"
                else (
                    "프레임"
                    if (m.group(3) or "").lower() == "fps"
                    else rules.units.get((m.group(3) or "").lower(), m.group(3) or "")
                )
            )
        ),
        out,
    )
    out = sub_with_korean_josa(
        rules.unit_regex,
        lambda m: f"{m.group(1)}{rules.units.get(m.group(2).lower(), m.group(2))}",
        out,
    )
    return out


def _stage_designations_and_codes(text: str) -> str:
    """Stage 2.5: 행성·항성·구역·카탈로그 영숫자 기호('184JF', 'TOI-700d', 'NGC 1275')를 한 글자씩 정확히 낭독하도록 변환합니다."""
    def _replace_catalog(m: re.Match[str]) -> str:
        prefix = m.group(1)
        body = m.group(2)
        pref_ko = _CELESTIAL_CATALOG_READ_MAP.get(prefix.upper()) or (
            f"{_ALPHA_KO_MAP.get('K', '케이')}{_SINGLE_DIGIT_EN_MAP['2']}"
            if prefix.upper() == "K2"
            else _spell_letters_ko(prefix)
        )
        # 행성 꼬리 소문자/대문자 분리(예: 189733b -> 일팔구칠삼삼 비, 700d -> 칠영영 디)
        body_match = re.fullmatch(r"([A-Za-z]?)(\d+(?:[+\-]\d+)?)([A-Za-z]?)", body.strip())
        if body_match:
            head_l, nums, tail_l = body_match.groups()
            seg_parts: list[str] = [pref_ko]
            if head_l:
                seg_parts.append(_spell_letters_ko(head_l))
            seg_parts.append(_spell_alnum_designation_ko(nums, sep=" "))
            if tail_l:
                seg_parts.append(_spell_letters_ko(tail_l))
            return " ".join(p for p in seg_parts if p)
        return f"{pref_ko} {_spell_alnum_designation_ko(body, sep=' ')}".strip()

    out = sub_with_korean_josa(_CELESTIAL_CATALOG_PREFIX_RE, _replace_catalog, text)
    out = sub_with_korean_josa(
        _CELESTIAL_HD_STAR_RE,
        lambda m: (
            f"{_spell_letters_ko(m.group(1))} {_spell_digits_ko(m.group(2))}"
            + (f" {_spell_letters_ko(m.group(3))}" if m.group(3) else "")
        ),
        out,
    )
    out = sub_with_korean_josa(
        _SECTOR_LEADING_CODE_RE,
        lambda m: f"{m.group(1)}{_spell_alnum_designation_ko(m.group(2))}",
        out,
    )
    out = sub_with_korean_josa(
        _SECTOR_TRAILING_CODE_RE,
        lambda m: _spell_alnum_designation_ko(m.group(1)),
        out,
    )

    out = sub_with_korean_josa(
        _ASTEROID_PROVISIONAL_RE,
        lambda m: (
            f"{_spell_digits_ko(m.group(1))} {_spell_letters_ko(m.group(2))}"
            + (f" {_spell_digits_ko(m.group(3))}" if m.group(3) else "")
        ),
        out,
    )

    def _replace_digits_letters(m: re.Match[str]) -> str:
        digits, letters, tail = m.group(1), m.group(2), m.group(3) or ""
        if letters.upper() in _CODE_SUFFIX_UNIT_EXCLUSIONS and not tail:
            return m.group(0)
        return _spell_alnum_designation_ko(f"{digits}{letters}{tail}")

    out = sub_with_korean_josa(_DIGITS_LETTERS_CODE_RE, _replace_digits_letters, out)
    return out


def _stage_models_and_romans(text: str, rules: Optional[PronunciationRuleSet] = None) -> str:
    """Stage 3: 모델 코드(Z9, X100VI, Pro2, X-Pro3, X-T5)와 세대 로마 숫자(II, IV)를 구어체로 변환합니다."""
    active_rules = rules or get_pronunciation_rules()

    def _replace_series_hyphen(m: re.Match[str]) -> str:
        pref_ko = _ALPHA_KO_MAP.get(m.group(1), m.group(1))
        body = m.group(2)
        digits = m.group(3)
        suffix = m.group(4) or ""
        if digits:
            if body.isupper() and 1 <= len(body) <= 3:
                rest_ko = _format_model_code_ko(body, digits, suffix)
            else:
                rest_ko = _format_named_model_ko(body, "", digits, suffix, active_rules, body + digits + suffix)
        else:
            rest_ko = active_rules.brand_terms.get(body.lower(), body)
        return f"{pref_ko} {rest_ko}"

    def _replace_brand_version(m: re.Match[str]) -> str:
        name = m.group(1)
        ver = m.group(2)
        low = name.lower()
        brand_ko = (
            active_rules.acronyms.get(name)
            or (active_rules.acronyms.get(name.upper()) if name.isascii() and name.isupper() else None)
            or active_rules.brand_terms.get(low)
        )
        is_known_hangul = bool(re.fullmatch(rf"(?:{_HANGUL_PRODUCT_NAMES_GROUP})", name))
        if not brand_ko:
            if (
                name.isascii()
                and name.isupper()
                and 2 <= len(name) <= 4
                and name.isalpha()
                and name not in _FALLBACK_SHORT_UPPER_EXCLUSIONS
                and name not in _ROMAN_DECIMAL_EXCL_SET
            ):
                brand_ko = _spell_letters_ko(name)
            elif not is_known_hangul:
                return m.group(0)
        head = brand_ko or name
        return f"{head} {_format_version_digits_ko(ver)}"

    out = sub_with_korean_josa(_BRAND_VERSION_DECIMAL_RE, _replace_brand_version, text)
    out = sub_with_korean_josa(_SERIES_HYPHEN_NAMED_MODEL_RE, _replace_series_hyphen, out)
    out = sub_with_korean_josa(
        _MODEL_ROMAN_ATTACHED_RE,
        lambda m: f"{_format_model_code_ko(m.group(1), m.group(2))} {_ROMAN_NUMERAL_MAP.get(m.group(3), m.group(3))}",
        out,
    )
    out = sub_with_korean_josa(
        _MODEL_ALNUM_WITH_GEN_RE,
        lambda m: (
            f"{_format_model_code_ko(m.group(1), m.group(2), m.group(3) or '')} "
            f"{_SINGLE_DIGIT_EN_MAP.get(m.group(4) or m.group(5) or '', m.group(4) or m.group(5) or '')}"
        ),
        out,
    )
    out = sub_with_korean_josa(
        _MODEL_ALNUM_RE,
        lambda m: _format_model_code_ko(m.group(1), m.group(2), m.group(3) or ""),
        out,
    )
    out = sub_with_korean_josa(
        _HANGUL_PRODUCT_GEN_RE,
        lambda m: f"{m.group(1)} {_SINGLE_DIGIT_EN_MAP.get(m.group(2), m.group(2))}",
        out,
    )
    out = sub_with_korean_josa(
        _NAMED_MODEL_ALNUM_RE,
        lambda m: _format_named_model_ko(
            m.group(1),
            m.group(2),
            m.group(3),
            m.group(4) or "",
            active_rules,
            m.group(0),
        ),
        out,
    )
    out = sub_with_korean_josa(
        _SINGLE_SERIES_PREFIX_RE,
        lambda m: _ALPHA_KO_MAP.get(m.group(1).upper(), m.group(1)) if m.group(1).isupper() else m.group(1),
        out,
    )
    out = sub_with_korean_josa(
        _ROMAN_MULTI_RE,
        lambda m: _ROMAN_NUMERAL_MAP.get(m.group(1), m.group(1)),
        out,
    )
    out = sub_with_korean_josa(
        _ROMAN_CONTEXT_RE,
        lambda m: f"{m.group(1)}{_ROMAN_NUMERAL_MAP.get(m.group(2), m.group(2))}",
        out,
    )
    return out


def _stage_acronyms_and_brands(text: str, rules: PronunciationRuleSet) -> str:
    """Stage 4: 대문자 약어 및 브랜드·외래어 사전을 적용합니다."""
    def _replace_word(match: re.Match[str]) -> str:
        word = match.group(1)
        if word in rules.acronyms:
            return rules.acronyms[word]
        low = word.lower()
        if low in rules.brand_terms:
            return rules.brand_terms[low]
        up = word.upper()
        if word.isascii() and word.isupper() and up in rules.acronyms:
            return rules.acronyms[up]
        if (
            word.isascii()
            and word.isupper()
            and 2 <= len(word) <= 4
            and word.isalpha()
            and word not in _FALLBACK_SHORT_UPPER_EXCLUSIONS
        ):
            # 모음 없이 자음으로만 구성된 두문자어(SQL/MCP/CLI 등)나 2자 약어만 알파벳 스펠링으로 낭독하고,
            # 발음 가능한 대문자 영단어(예: RUST/MINT 등)는 임의 철자 분해하지 않음
            if len(word) <= 2 or not re.search(r"[AEIOUY]", word):
                return "".join(_ALPHA_KO_MAP.get(ch, ch) for ch in word)
        return word

    return sub_with_korean_josa(_ASCII_WORD_RE, _replace_word, text)


def normalize_ko_tts_pronunciation(
    text: str,
    *,
    custom_pronunciations: Optional[Mapping[str, str]] = None,
    rules: Optional[PronunciationRuleSet] = None,
    convert_numbers: bool = True,
) -> str:
    """한국어 TTS 합성 직전 영문 모델명·약어·단위·숫자를 자연스러운 구어체 한국어 발음으로 변환합니다."""
    if not text:
        return ""

    active_rules = rules or get_pronunciation_rules()

    # Stage 0: 사용자 파일 오버라이드 + 세션별 커스텀 발음 사전 (세션 우선)
    merged_custom: dict[str, str] = dict(active_rules.custom_overrides)
    if custom_pronunciations:
        merged_custom.update(custom_pronunciations)
    if merged_custom:
        merged_custom = {normalize_retirement_plan_source(key, compact=True): value for key, value in merged_custom.items()}
        text = normalize_retirement_plan_source(text, compact=True)
    out = read_retirement_plan_ids(_apply_custom_pronunciations(text, merged_custom))
    if re.search(r"[A-Za-z]", out):
        for pattern, reading in active_rules.brand_phrases:
            out = sub_with_korean_josa(pattern, lambda _m, reading=reading: reading, out)

    # Stage 1~4: 기술 표기 · 단위 · 천체/식별 코드 · 모델명/로마숫자 · 약어/브랜드
    out = _stage_compound_tech(out)
    out = _stage_media_and_units(out, active_rules)
    out = _stage_designations_and_codes(out)
    out = _stage_models_and_romans(out, active_rules)
    out = _stage_acronyms_and_brands(out, active_rules)

    # Stage 5: 한국어 숫자·날짜·시각·비율·소수·고유어/한자어 수사 구어체 변환
    if convert_numbers:
        out = convert_korean_numbers_for_tts(
            out,
            native_counters=active_rules.native_counters,
            sino_counters=active_rules.sino_counters,
        )
    return out


def extract_unhandled_latin_tokens(normalized_text: str) -> list[str]:
    """1계층 정규화 이후에도 남아 있는 3자 이상 영문 고유명사·외래어 토큰을 추출합니다."""
    if not normalized_text:
        return []
    rules = get_pronunciation_rules()
    tokens: list[str] = []
    seen: set[str] = set()
    names = [name for name in _LATIN_PROPER_NAME_RE.finditer(normalized_text) if len(name[0]) <= 40]
    singles = [
        word for word in _LATIN_EXTRACT_RE.finditer(normalized_text)
        if not any(name.start() <= word.start() < name.end() for name in names)
    ]
    for match in sorted((*names, *singles), key=lambda item: item.start()):
        tok = match[0]
        clean = tok.strip("'-")
        if len(clean) < 3:
            continue
        low = clean.lower()
        if low in seen or low in rules.brand_terms or clean in rules.acronyms:
            continue
        seen.add(low)
        tokens.append(clean)
    return tokens


def parse_pronunciation_pairs(raw_output: str) -> dict[str, str]:
    """LLM이 반환한 `Term=한글발음` 라인을 정제된 발음 사전으로 파싱합니다."""
    mapping: dict[str, str] = {}
    for raw_line in (raw_output or "").splitlines():
        line = re.sub(r"^\s*(?:[-*•]+|\d+[.)])\s*", "", raw_line).strip()
        if not line or "=" not in line:
            continue
        src, dst = line.split("=", 1)
        src_c = src.strip().strip("`\"'")
        dst_c = dst.strip().strip("`\"'")
        if not src_c or not dst_c:
            continue
        if not re.search(r"[가-힣]", dst_c):
            continue
        if len(src_c) <= 40 and len(dst_c) <= 60:
            mapping[src_c] = dst_c
    return mapping


def seed_pronunciation_from_glossary(glossary: str) -> dict[str, str]:
    """사용자 용어집에서 TTS 발음 치환에 바로 쓸 수 있는 `영문=한글발음` 및 `원어=표기|발음` 항목을 추출합니다."""
    seeded: dict[str, str] = {}
    for raw_line in (glossary or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        left, right = line.split("=", 1)
        src = left.strip()
        rhs = right.strip()
        if "|" in rhs:
            display_part, tts_part = rhs.split("|", 1)
            if display_part.strip() and tts_part.strip():
                seeded[display_part.strip()] = tts_part.strip()
            if src and tts_part.strip():
                seeded[src] = tts_part.strip()
        elif src and rhs and re.search(r"[A-Za-z]", src) and re.search(r"[가-힣]", rhs):
            # 괄호 주석 제거 ("캔지 (반말)" -> "캔지")
            clean_ko = re.sub(r"\s*\([^)]*\)\s*", "", rhs).strip()
            if clean_ko and clean_ko.lower() != src.lower():
                seeded[src] = clean_ko
    return seeded


class SessionPronunciationResolver:
    """세션별 비동기 영문 고유명사 발음 사전 관리자 (TTS 합성 경로 0ms 무지연)."""

    def __init__(self, translator_getter: Optional[Callable[[Any], Any]] = None) -> None:
        self._lock = threading.Lock()
        self._session_maps: dict[str, dict[str, str]] = {}
        self._inflight_tokens: dict[str, set[str]] = {}
        self._translator_getter = translator_getter

    def seed_session(self, session_id: str, glossary: str = "") -> None:
        sid = str(session_id or "").strip()
        if not sid:
            return
        seeded = seed_pronunciation_from_glossary(glossary)
        if not seeded:
            return
        with self._lock:
            bucket = self._session_maps.setdefault(sid, {})
            for k, v in seeded.items():
                bucket.setdefault(k, v)

    def get_session_map(self, session_id: Optional[str]) -> dict[str, str]:
        sid = str(session_id or "").strip()
        if not sid:
            return {}
        with self._lock:
            return dict(self._session_maps.get(sid) or {})

    def clear_session(self, session_id: Optional[str]) -> None:
        sid = str(session_id or "").strip()
        if not sid:
            return
        with self._lock:
            self._session_maps.pop(sid, None)
            self._inflight_tokens.pop(sid, None)

    def maybe_enqueue_unknown_tokens(
        self,
        session_id: Optional[str],
        normalized_text: str,
        *,
        session: Any = None,
    ) -> None:
        """1계층 정규화 후 남은 미등록 영문 토큰이 있으면 백그라운드 스레드에서 발음을 채웁니다."""
        sid = str(session_id or "").strip()
        if not sid or session is None or self._translator_getter is None:
            return

        unknown = extract_unhandled_latin_tokens(normalized_text)
        if not unknown:
            return

        opts = getattr(session, "options", None)
        if opts is None:
            return
        backend = str(getattr(opts, "translator_backend", "") or "").strip().lower()
        if backend == "passthrough":
            return

        to_fetch: list[str] = []
        with self._lock:
            existing = {k.lower() for k in (self._session_maps.get(sid) or {})}
            inflight = self._inflight_tokens.setdefault(sid, set())
            for tok in unknown:
                low = tok.lower()
                if low in existing or low in inflight:
                    continue
                inflight.add(low)
                to_fetch.append(tok)
                if len(to_fetch) >= 10:
                    break

        if not to_fetch:
            return

        thread = threading.Thread(
            target=self._resolve_tokens_worker,
            args=(sid, opts, to_fetch, inflight),
            daemon=True,
        )
        thread.start()

    def _resolve_tokens_worker(self, sid: str, opts: Any, tokens: list[str], pending: set[str]) -> None:
        try:
            translator = self._translator_getter(opts)
            if translator is None:
                return
            model_name = str(getattr(opts, "translator_model", "") or "")
            low_model = model_name.lower()
            if "translategemma" in low_model.replace("-", "") or "sub-e2b" in low_model:
                tb_kwargs: dict[str, Any] = {"source_lang": "en", "target_lang": "ko"}
                if getattr(translator, "scheduler", None) is not None:
                    from core.infra.translation.scheduling import BACKGROUND

                    tb_kwargs["work_priority"] = BACKGROUND
                translated = translator.translate_batch(tokens, **tb_kwargs)
                parsed = {
                    tok: re.sub(r"[.,?!\"']", "", str(ko or "")).strip()
                    for tok, ko in zip(tokens, translated or [])
                    if re.search(r"[가-힣]", str(ko or ""))
                }
            else:
                sys_prompt = (
                    "Give each complete brand, technical term, or person's name its natural Hangul pronunciation for Korean dubbing. "
                    "Keep a multiword name together and transliterate it without explaining its meaning. "
                    "Copy the complete input on the left of 'Term=한글발음'. Output one line per term."
                )
                user_prompt = "\n".join(tokens)
                raw = translator.complete_chat(sys_prompt, user_prompt, max_tokens=160)
                parsed = parse_pronunciation_pairs(raw)

            if parsed:
                requested = {token.casefold(): token for token in tokens}
                with self._lock:
                    if self._inflight_tokens.get(sid) is pending:
                        bucket = self._session_maps.setdefault(sid, {})
                        for k, v in parsed.items():
                            if term := requested.get(k.casefold()):
                                bucket.setdefault(term, v)
        except Exception as exc:
            logger.debug("백그라운드 TTS 발음 사전 보강 생략: %s", exc)
        finally:
            with self._lock:
                if self._inflight_tokens.get(sid) is pending:
                    for tok in tokens:
                        pending.discard(tok.lower())
