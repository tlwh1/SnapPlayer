"""한국어 TTS 전용 숫자·날짜·시각·비율·단위 구어체 한글 읽기(TN) 모듈.

Supertonic-3 / Qwen3 등 경량 신경망 TTS 모델이 아라비아 숫자("251페이지", "3개", "8.3K", "6월")를
"[이오십일페이지]", "[삼개]"처럼 부자연스럽게 오독하는 문제를 방지하기 위해,
모든 숫자를 문맥과 단위 명사에 맞는 자연스러운 한국어 구어체 발음으로 변환합니다.
"""

from __future__ import annotations

import re
from typing import Iterable, Sequence

from core.infra.korean_josa import sub_with_korean_josa

_SINO_DIGITS: tuple[str, ...] = ("", "일", "이", "삼", "사", "오", "육", "칠", "팔", "구")
_SINO_SMALL_UNITS: tuple[str, ...] = ("", "십", "백", "천")
_SINO_LARGE_UNITS: tuple[str, ...] = ("", "만", "억", "조", "경")
_DIGIT_READ_SINGLE: dict[str, str] = {
    "0": "공",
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
_DECIMAL_DIGIT_READ: dict[str, str] = {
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

_NATIVE_ONES: tuple[str, ...] = ("", "하나", "둘", "셋", "넷", "다섯", "여섯", "일곱", "여덟", "아홉")
_NATIVE_ONES_DET: tuple[str, ...] = ("", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉")
_NATIVE_TENS: tuple[str, ...] = ("", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔")

# 단위 명사 뒤에서 허용되는 경계 (공백·구두점·문장 끝·한국어 조사/접미사)
_COUNTER_RIGHT_BOUNDARY = (
    r"(?=$|[\s.,?!~·:;/()\[\]\"'”’]"
    r"|(?:에서|에게|한테|으로|이랑|까지|부터|마다|정도|이나|보다|처럼|밖에|짜리|동안|만에|하고|은|는|이|가|을|를|의|에|로|와|과|랑|도|만|씩|쯤|나|째|간)(?=$|[\s.,?!~·:;/()\[\]가-힣]))"
)

# 숫자 바로 뒤에 공백 없이 붙는 한국어 조사 (띄어쓰기 삽입 금지 대상)
_ATTACHED_JOSA_RE = re.compile(
    r"^(?:에서|에게|한테|으로|이랑|까지|부터|마다|정도|이나|보다|처럼|밖에|하고|은|는|이|가|을|를|의|에|로|와|과|랑|도|만|씩|쯤|나|째)(?=$|[\s.,?!~·:;/()\[\]\"'”’])"
)

# 대표 화면비 / 비율 쌍 (시각 HH:MM과 구분)
_KNOWN_ASPECT_RATIOS: frozenset[tuple[int, int]] = frozenset(
    {
        (1, 1), (2, 1), (3, 2), (2, 3), (4, 3), (3, 4), (4, 5), (5, 4),
        (16, 9), (9, 16), (16, 10), (10, 16), (21, 9), (9, 21), (32, 9),
    }
)
_KNOWN_SPLIT_RATIOS: frozenset[tuple[int, int]] = frozenset(
    {
        (90, 10), (80, 20), (70, 30), (60, 40), (50, 50),
        (40, 60), (30, 70), (20, 80), (10, 90), (75, 25), (25, 75),
    }
)

_COLON_NUM_RE = re.compile(r"(?<![A-Za-z0-9:])(\d{1,2}):(\d{1,2})(?![A-Za-z0-9:])")
_SLASH_NUM_RE = re.compile(r"(?<![A-Za-z0-9/])(\d{1,4})\s*/\s*(\d{1,4})(?![A-Za-z0-9/])")
_SPECIAL_MONTH_RE = re.compile(rf"(?<![0-9])(6|10)\s*월{_COUNTER_RIGHT_BOUNDARY}")
_FIRST_ORDINAL_RE = re.compile(rf"(?<![0-9])1\s*번째{_COUNTER_RIGHT_BOUNDARY}")
_DECIMAL_RE = re.compile(
    r"(?<![A-Za-z0-9.,])([+-])?(\d{1,3}(?:,\d{3})+|\d+)\.(\d+)(?![0-9.])"
)
_BARE_INT_RE = re.compile(
    r"(?<![A-Za-z0-9.,])([+-])?(\d{1,3}(?:,\d{3})+|\d+)(?![A-Za-z0-9.])"
)
_HAS_DIGIT_RE = re.compile(r"\d")
_HAS_HANGUL_RE = re.compile(r"[가-힣]")
_HAS_LATIN_RE = re.compile(r"[A-Za-z]")


def _four_digit_to_sino(chunk: int) -> str:
    """0~9999 정수를 한자어 수사('이백오십일', '천육백')로 변환합니다."""
    if chunk <= 0:
        return ""
    parts: list[str] = []
    digits = [
        (chunk // 1000) % 10,
        (chunk // 100) % 10,
        (chunk // 10) % 10,
        chunk % 10,
    ]
    units = ("천", "백", "십", "")
    for d, u in zip(digits, units):
        if d == 0:
            continue
        if d == 1 and u:
            parts.append(u)
        else:
            parts.append(f"{_SINO_DIGITS[d]}{u}")
    return "".join(parts)


def int_to_sino_ko(n: int) -> str:
    """정수를 자연스러운 한국어 한자어 수사로 변환합니다 (예: 251 -> '이백오십일', 12500 -> '만 이천오백')."""
    if n < 0:
        return f"마이너스 {int_to_sino_ko(-n)}"
    if n == 0:
        return "영"
    if n >= 10**20:
        return "".join(_DIGIT_READ_SINGLE.get(ch, ch) for ch in str(n))

    groups: list[str] = []
    unit_idx = 0
    rem = n
    while rem > 0:
        chunk = rem % 10000
        rem //= 10000
        if chunk > 0:
            unit = _SINO_LARGE_UNITS[unit_idx]
            # '일만'은 자연스러운 한국어에서 '만'으로 줄이고, '일억/일조' 및 '이십일만'의 일은 유지
            if chunk == 1 and unit == "만":
                groups.append("만")
            else:
                groups.append(f"{_four_digit_to_sino(chunk)}{unit}")
        unit_idx += 1
    groups.reverse()
    return " ".join(groups)


def int_to_native_ko(n: int, *, determiner: bool = True) -> str:
    """1~99 정수를 고유어 수사(관형형: '한/두/세/네/스무...')로 변환합니다. 범위 밖은 한자어로 폴백합니다."""
    if n <= 0 or n >= 100:
        return int_to_sino_ko(n)
    if determiner and n == 20:
        return "스무"
    tens, ones = divmod(n, 10)
    ones_tbl = _NATIVE_ONES_DET if determiner else _NATIVE_ONES
    return f"{_NATIVE_TENS[tens]}{ones_tbl[ones]}"


def decimal_to_sino_ko(int_str: str, frac_str: str, sign: str = "") -> str:
    """소수 문자열을 자연스러운 구어체 한글로 변환합니다 (예: '8.3' -> '팔 점 삼', '0.05' -> '영 점 영오')."""
    clean_int = int_str.replace(",", "")
    int_val = int(clean_int)
    int_ko = int_to_sino_ko(int_val)
    frac_ko = "".join(_DECIMAL_DIGIT_READ.get(ch, ch) for ch in frac_str)
    prefix = "마이너스 " if sign == "-" else ("플러스 " if sign == "+" else "")
    return f"{prefix}{int_ko} 점 {frac_ko}"


def _build_counter_pattern(counters: Sequence[str]) -> re.Pattern[str]:
    ordered = sorted({c.strip() for c in counters if c and c.strip()}, key=len, reverse=True)
    alt = "|".join(re.escape(c) for c in ordered)
    return re.compile(
        rf"(?<![A-Za-z0-9.,])([+-])?(\d{{1,3}}(?:,\d{{3}})+|\d+)\s*({alt}){_COUNTER_RIGHT_BOUNDARY}"
    )


def _format_sign_prefix(sign: Optional[str]) -> str:
    if sign == "-":
        return "마이너스 "
    if sign == "+":
        return "플러스 "
    return ""


def _parse_int_token(raw_digits: str) -> tuple[bool, int]:
    """선두 0이 붙은 다자리 코드('010', '007') 여부와 정수 값을 반환합니다."""
    clean = raw_digits.replace(",", "")
    if len(clean) >= 2 and clean.startswith("0"):
        return True, 0
    return False, int(clean)


def convert_korean_numbers_for_tts(
    text: str,
    *,
    native_counters: Iterable[str] = (),
    sino_counters: Iterable[str] = (),
) -> str:
    """한국어 문장 내 숫자·날짜·시각·비율·소수·단위 수사를 구어체 한글 발음으로 변환합니다."""
    if not text or not _HAS_DIGIT_RE.search(text):
        return text
    # 한글이 전혀 없는 순수 영문 문장은 원형 유지
    if not _HAS_HANGUL_RE.search(text) and _HAS_LATIN_RE.search(text):
        return text

    out = text

    # 1) 화면비/비율(16:9, 4:3) 및 시각(3:45, 12:30)
    def _replace_colon(m: re.Match[str]) -> str:
        a_raw, b_raw = m.group(1), m.group(2)
        a, b = int(a_raw), int(b_raw)
        if (a, b) in _KNOWN_ASPECT_RATIOS:
            return f"{int_to_sino_ko(a)} 대 {int_to_sino_ko(b)}"
        if len(b_raw) == 2 and 0 <= a <= 24 and 0 <= b <= 59:
            hour_ko = "영 시" if a == 0 else f"{int_to_native_ko(a, determiner=True)} 시"
            if b == 0:
                return hour_ko
            return f"{hour_ko} {int_to_sino_ko(b)} 분"
        return f"{int_to_sino_ko(a)} 대 {int_to_sino_ko(b)}"

    out = sub_with_korean_josa(_COLON_NUM_RE, _replace_colon, out)

    # 2) 대표 비율(80/20) 및 일반 분수(3/4, 1/3)
    def _replace_slash(m: re.Match[str]) -> str:
        a, b = int(m.group(1)), int(m.group(2))
        if (a, b) in _KNOWN_SPLIT_RATIOS:
            return f"{int_to_sino_ko(a)} 대 {int_to_sino_ko(b)}"
        if b > 0:
            return f"{int_to_sino_ko(b)} 분의 {int_to_sino_ko(a)}"
        return m.group(0)

    out = sub_with_korean_josa(_SLASH_NUM_RE, _replace_slash, out)

    # 3) 한국어 달력 고유 발음 예외 (6월 -> 유월, 10월 -> 시월)
    out = _SPECIAL_MONTH_RE.sub(lambda m: "유월" if m.group(1) == "6" else "시월", out)

    # 4) '1번째' -> '첫 번째' 특수 서수
    out = _FIRST_ORDINAL_RE.sub("첫 번째", out)

    # 5) 소수 (8.3케이 -> 팔 점 삼 케이, 버전 2.1에서 -> 버전 이 점 일에서)
    def _replace_decimal_match(m: re.Match[str]) -> str:
        sign = m.group(1) or ""
        spoken = decimal_to_sino_ko(m.group(2), m.group(3), sign=sign)
        tail = out_after_decimal[m.end() :]
        if tail and _HAS_HANGUL_RE.match(tail[0]) and not _ATTACHED_JOSA_RE.match(tail):
            return f"{spoken} "
        return spoken

    out_after_decimal = out
    out = sub_with_korean_josa(_DECIMAL_RE, _replace_decimal_match, out)

    # 6) 한자어/고유어 단위 수사 통합 처리 (긴 단위 우선 매칭으로 '3개월' vs '3개' 충돌 방지)
    sino_set = {c.strip() for c in sino_counters if c and c.strip()}
    native_set = {c.strip() for c in native_counters if c and c.strip()} - sino_set
    all_counters = list(sino_set | native_set)
    if all_counters:
        counter_re = _build_counter_pattern(all_counters)

        def _replace_counter(m: re.Match[str]) -> str:
            sign = m.group(1) or ""
            raw_num = m.group(2)
            unit = m.group(3)
            is_code, val = _parse_int_token(raw_num)
            if is_code:
                num_ko = "".join(_DIGIT_READ_SINGLE.get(ch, ch) for ch in raw_num)
            elif (
                unit in native_set
                and not sign
                and 1 <= val <= 99
                and not (unit == "대" and val >= 10 and val % 10 == 0)
            ):
                # '10대/20대/30대' 등 10단위는 연령대·연대(한자어)로 읽는 편이 구어체에서 자연스럽다.
                num_ko = int_to_native_ko(val, determiner=True)
            else:
                num_ko = f"{_format_sign_prefix(sign)}{int_to_sino_ko(val)}"
            return f"{num_ko} {unit}"

        out = counter_re.sub(_replace_counter, out)

    # 7) 나머지 단독 정수 및 미등록 단위 앞 정수 (예: ISO 1600, 24에서, 300픽셀)
    out_for_bare = out

    def _replace_bare_int(m: re.Match[str]) -> str:
        sign = m.group(1) or ""
        raw_num = m.group(2)
        is_code, val = _parse_int_token(raw_num)
        if is_code:
            spoken = "".join(_DIGIT_READ_SINGLE.get(ch, ch) for ch in raw_num)
        else:
            spoken = f"{_format_sign_prefix(sign)}{int_to_sino_ko(val)}"
        tail = out_for_bare[m.end() :]
        if tail and _HAS_HANGUL_RE.match(tail[0]) and not _ATTACHED_JOSA_RE.match(tail):
            return f"{spoken} "
        return spoken

    out = sub_with_korean_josa(_BARE_INT_RE, _replace_bare_int, out)
    out = re.sub(r"\s{2,}", " ", out)
    return out
