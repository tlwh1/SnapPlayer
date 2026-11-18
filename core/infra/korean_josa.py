"""한국어 받침(종성) 판별 및 조사 자동 보정 유틸리티.

TTS 구어체 발음 치환과 영→한 전문용어/직역 교정 후처리에서
치환된 어말 음절(한글 종성 및 숫자 읽기)에 맞춰 한국어 조사를 일관되게 교정합니다.
"""

from __future__ import annotations

import re
from typing import Callable


# 받침 유무에 따라 형태가 바뀌는 한국어 조사 (긴 형태 우선 매칭)
_JOSA_SUFFIX_RE = re.compile(
    r"^(이에요|예요|이라는|라는|이라고|라고|이라도|라도|이라서|라서|이라면|라면|이란|란|이라|라|이면|면|이며|며|이나|나|이랑|랑|으로|로|을|를|은|는|이|가|과|와)(?=$|[\s.,?!~·:;/()\[\]'\"”’])"
)

_JOSA_PAIR_TABLE: dict[str, tuple[str, str]] = {
    # key -> (받침 있을 때, 받침 없을 때)
    "이": ("이", "가"),
    "가": ("이", "가"),
    "을": ("을", "를"),
    "를": ("을", "를"),
    "은": ("은", "는"),
    "는": ("은", "는"),
    "과": ("과", "와"),
    "와": ("과", "와"),
    "이나": ("이나", "나"),
    "나": ("이나", "나"),
    "이랑": ("이랑", "랑"),
    "랑": ("이랑", "랑"),
    "이에요": ("이에요", "예요"),
    "예요": ("이에요", "예요"),
    "이라는": ("이라는", "라는"),
    "라는": ("이라는", "라는"),
    "이라고": ("이라고", "라고"),
    "라고": ("이라고", "라고"),
    "이라도": ("이라도", "라도"),
    "라도": ("이라도", "라도"),
    "이라서": ("이라서", "라서"),
    "라서": ("이라서", "라서"),
    "이라면": ("이라면", "라면"),
    "라면": ("이라면", "라면"),
    "이란": ("이란", "란"),
    "란": ("이란", "란"),
    "이라": ("이라", "라"),
    "라": ("이라", "라"),
    "이면": ("이면", "면"),
    "면": ("이면", "면"),
    "이며": ("이며", "며"),
    "며": ("이며", "며"),
}


def detect_korean_batchim(stem: str) -> tuple[bool, bool]:
    """문자열 마지막 음절의 한글 받침 여부와 ㄹ 받침 여부를 반환합니다: (has_batchim, is_rieul)."""
    clean = str(stem or "").rstrip()
    if not clean:
        return False, False
    last = clean[-1]
    code = ord(last)
    if 0xAC00 <= code <= 0xD7A3:
        jong = (code - 0xAC00) % 28
        return jong != 0, jong == 8
    if last.isdigit():
        if last in {"1", "7", "8"}:
            return True, True  # 일, 칠, 팔 (ㄹ 받침)
        if last in {"3", "6"}:
            return True, False  # 삼, 육
        if last == "0":
            # 단독 0(영) 또는 10(십)/100(백)/1000(천)/10000(만) 등
            return True, False
        return False, False  # 2(이), 4(사), 5(오), 9(구)
    return False, False


def fix_korean_josa(stem: str, josa: str) -> str:
    """치환된 한국어 표현(stem) 끝음절 받침에 맞게 조사(josa)를 자동 보정합니다."""
    has_batchim, is_rieul = detect_korean_batchim(stem)
    if josa in ("으로", "로"):
        return "으로" if (has_batchim and not is_rieul) else "로"
    pair = _JOSA_PAIR_TABLE.get(josa)
    if pair is None:
        return josa
    return pair[0] if has_batchim else pair[1]


def sub_with_korean_josa(
    pattern: re.Pattern[str],
    repl_fn: Callable[[re.Match[str]], str],
    text: str,
) -> str:
    """패턴 치환 시 바로 뒤에 붙은 한국어 조사를 치환 결과의 받침에 맞춰 함께 보정합니다."""
    if not text:
        return ""
    out_parts: list[str] = []
    pos = 0
    for m in pattern.finditer(text):
        start, end = m.span()
        if start < pos:
            continue
        out_parts.append(text[pos:start])
        replaced = repl_fn(m)
        out_parts.append(replaced)
        pos = end
        # 치환된 텍스트가 원본과 다르고 직후에 조사가 붙어 있으면 받침 기준 자동 보정
        if replaced != m.group(0):
            tail = text[pos:]
            jm = _JOSA_SUFFIX_RE.match(tail)
            if jm:
                orig_josa = jm.group(1)
                fixed_josa = fix_korean_josa(replaced, orig_josa)
                out_parts.append(fixed_josa)
                pos += len(orig_josa)
    if pos < len(text):
        out_parts.append(text[pos:])
    return "".join(out_parts)
