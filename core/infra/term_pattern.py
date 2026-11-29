"""사전·용어·발음 매칭에서 띄어쓰기·하이픈·문자-숫자 경계 변형을 유연하게 통합하는 정규식 빌더."""

from __future__ import annotations

import re

_CLEAN_SPACES_RE = re.compile(r"\s+")


def _char_class(ch: str) -> str:
    if not ch:
        return "other"
    if ch.isdigit():
        return "digit"
    if "a" <= ch.lower() <= "z":
        return "ascii"
    if "\uac00" <= ch <= "\ud7a3":
        return "hangul"
    return "other"


def build_flexible_term_regex_str(term: str) -> str:
    """용어 내 공백·하이픈·문자/숫자 경계 변형('Gemini 4'↔'Gemini4', 'GPT-6.2'↔'GPT 6.2')을 허용하는 정규식 본문을 생성합니다."""
    clean = _CLEAN_SPACES_RE.sub(" ", str(term or "").strip())
    if not clean:
        return ""

    out: list[str] = []
    idx = 0
    n = len(clean)
    while idx < n:
        ch = clean[idx]
        if ch in (" ", "-", "_"):
            j = idx
            while j < n and clean[j] in (" ", "-", "_"):
                j += 1
            prev_cls = _char_class(clean[idx - 1]) if idx > 0 else "other"
            next_cls = _char_class(clean[j]) if j < n else "other"
            if (
                prev_cls == "digit"
                or next_cls == "digit"
                or (prev_cls == "hangul" and next_cls == "hangul")
                or "-" in clean[idx:j]
                or "_" in clean[idx:j]
            ):
                # 문자-숫자('Gemini 4'↔'Gemini4'), 한글 합성어('광각 렌즈'↔'광각렌즈'), 하이픈('wide-angle')은 공백 유무 모두 허용
                out.append(r"[\s\-_]*")
            elif prev_cls == "ascii" and next_cls == "ascii":
                out.append(r"[\s\-_]+")
            else:
                out.append(r"[\s\-_]*")
            idx = j
            continue

        out.append(re.escape(ch))
        if idx + 1 < n and clean[idx + 1] not in (" ", "-", "_"):
            c_cls = _char_class(ch)
            nxt_cls = _char_class(clean[idx + 1])
            # 붙어 적힌 'Gemini4', 'Context7', '제미나이4'도 'Gemini 4', 'Context 7', '제미나이 4'를 자동 매칭
            if (c_cls in ("ascii", "hangul") and nxt_cls == "digit") or (
                c_cls == "digit" and nxt_cls in ("ascii", "hangul")
            ):
                out.append(r"[\s\-_]*")
        idx += 1

    return "".join(out)
