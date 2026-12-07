"""Canonical names and Korean readings for US retirement plan identifiers."""

import re

from core.infra.korean_josa import sub_with_korean_josa


PLAN_KOREAN_READINGS = {
    "401(k)": "포 오 원 케이",
    "403(b)": "포 오 쓰리 비",
    "457(b)": "포 파이브 세븐 비",
}
_PLAN_ID_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:an?\s*)?(401|403|457)"
    r"(?:\s*\(\s*([kb])\s*\)|-?([kb])|\s+(k|b)(?=\s+(?:plan|account|retirement)\b)|\s*(케이|비))"
    r"(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_SPOKEN_401K_ASR_RE = re.compile(r"\bfour\s+(?:(?:oh|zero)\s+)?one\s+(?:cable|kay)\b", re.IGNORECASE)
_SAVING_CONTEXT_RE = re.compile(r"\b(?:sav(?:e|es|ing|ings)|retirement|paycheck|pension|contribution)\b", re.IGNORECASE)


def _plan_name(match: re.Match[str]) -> str:
    suffix = next(value for value in match.groups()[1:] if value).lower()
    letter = {"케이": "k", "비": "b"}.get(suffix, suffix)
    return f"{match[1]}({letter})"


def normalize_retirement_plan_source(text: str, *, compact: bool = False) -> str:
    if _SAVING_CONTEXT_RE.search(text):
        text = _SPOKEN_401K_ASR_RE.sub("401(k)", text)

    def rename(match: re.Match[str]) -> str:
        name = _plan_name(match)
        if name not in PLAN_KOREAN_READINGS:
            return match[0]
        if compact:
            name = name.replace("(", "").replace(")", "")
        prefix = re.match(r"an?\s*", match[0], re.IGNORECASE)
        return f"{prefix[0].strip()} {name}" if prefix else name

    return _PLAN_ID_RE.sub(rename, text)


def retirement_plan_ids(text: str) -> set[str]:
    names = {_plan_name(match) for match in _PLAN_ID_RE.finditer(normalize_retirement_plan_source(text))}
    return names.intersection(PLAN_KOREAN_READINGS)


def read_retirement_plan_ids(text: str) -> str:
    return sub_with_korean_josa(
        _PLAN_ID_RE,
        lambda match: PLAN_KOREAN_READINGS.get(_plan_name(match), match[0]),
        text,
    )
