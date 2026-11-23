"""영상 챕터·요약 타임라인용 '명사구(단어 조합) 말머리' 생성 및 정규화 유틸리티.

유튜브 공식 챕터 번역이나 AI 생성 챕터 소제목이 자막식 구어체 문장
(예: '~하는 경우', '~지 마세요', '~부족하네', '~있잖아')으로 흐르지 않고,
한눈에 구간 주제를 파악할 수 있는 간결한 명사구/단어 조합 말머리로 통일합니다.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional, Sequence

from core.infra.translation.prompt_utils import resolve_llm_language_name

_LEADING_NUM_RE = re.compile(r"^\s*(?:\d+[.)]\s+|[-*•]\s+)")
_TRAILING_PUNCT_RE = re.compile(r"[\s.?!~…·,:;\"'“”‘’]+$")
_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)

# 한국어 서술·구어체 챕터 제목을 간결한 명사구 말머리로 다듬는 규칙 (순서 중요)
_KO_HEADING_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # '~을/를 사용하는 경우', '~하는 법/방법'
    (re.compile(r"^(.+?)(?<![을를])\s*(?:[을를]\s*)?사용하는\s*(?:경우|때)$"), r"\1 사용"),
    (re.compile(r"^(.+?)(?<![을를])\s*(?:[을를]\s*)?선택하는\s*(?:경우|때)$"), r"\1 선택"),
    (re.compile(r"^(.+?)(?<![을를])\s*(?:[을를]\s*)?활용하는\s*(?:경우|때)$"), r"\1 활용"),
    (re.compile(r"^(.+?)(?<![을를])\s*(?:[을를]\s*)?촬영하는\s*(?:경우|때)$"), r"\1 촬영"),
    (re.compile(r"^(.+?)(?<![을를])\s*(?:[을를]\s*)?편집하는\s*(?:경우|때)$"), r"\1 편집"),
    # '강력한 피사체가 없는 경우' -> '강력한 피사체 부재' / '~가 부족한 경우' -> '~ 부족'
    (re.compile(r"^(.+?)(?<![이가])\s*(?:[이가]\s*)?없는\s*(?:경우|때)$"), r"\1 부재"),
    (re.compile(r"^(.+?)(?<![이가])\s*(?:[이가]\s*)?부족한\s*(?:경우|때)$"), r"\1 부족"),
    (re.compile(r"^(.+?)(?<![이가])\s*(?:[이가]\s*)?너무\s*많은\s*(?:경우|때)$"), r"\1 과다"),
    (re.compile(r"^(.+?)\s*(?:하는|되는|있는|없는)\s*(?:경우|상황)$"), r"\1"),
    # '~에 대해 설명합니다 / 알아봅니다 / 소개합니다'
    (re.compile(r"^(.+?)(?:에\s*대해|을|를)\s*(?:설명|소개|정리|비교|분석)(?:합니다|해요|해|한다|해볼게요|알아봅시다)$"), r"\1"),
    (re.compile(r"^(.+?)\s*(?:살펴보기|알아보기|정리하기)$"), r"\1"),
    # 금지·주의 구문: '하늘 때문에 주의를 빼앗기지 마세요' -> '하늘 시선 분산 주의' / '~하지 마세요' -> '~ 주의'
    (re.compile(r"^(.+?)\s*(?:때문에\s*)?(?:주의를\s*빼앗기|산만해지|방해받)지\s*마(?:세요|라|요)?$"), r"\1 시선 분산 주의"),
    (re.compile(r"^(.+?)\s*(?:하지\s*않|지)\s*마(?:세요|라|요)?$"), r"\1 주의"),
    # '넣으면 안 될 요소까지 들어가 있잖아' / '~가 포함되어 있잖아' -> '~ 포함'
    (re.compile(r"^넣으면\s*안\s*될\s*요소(?:까지)?\s*들어가\s*있(?:잖아|네|어|어요|다)$"), "불필요한 요소 포함"),
    (re.compile(r"^(.+?)(?:까지)?\s*들어가\s*있(?:잖아|네|어|어요|다)$"), r"\1 포함"),
    (re.compile(r"^(.+?)(?<![이가])\s*(?:[이가]\s*)?포함되어\s*있(?:잖아|네|어|어요|다)$"), r"\1 포함"),
    # 형용사/명사 서술 구어 종결: '깊이가 부족하네' -> '깊이감 부족', '선명도가 떨어지네요' -> '선명도 저하'
    (re.compile(r"^깊이(?:가)?\s*부족하(?:네|네요|다|어|어요|잖아|잖아요)$"), "깊이감 부족"),
    (re.compile(r"^(.+?)(?<![이가])\s*(?:[이가]\s*)?부족하(?:네|네요|다|어|어요|잖아|잖아요)$"), r"\1 부족"),
    (re.compile(r"^(.+?)(?<![이가])\s*(?:[이가]\s*)?필요하(?:네|네요|다|어|어요|잖아|잖아요)$"), r"\1 필요"),
    (re.compile(r"^(.+?)(?<![이가])\s*(?:[이가]\s*)?중요하(?:네|네요|다|어|어요|잖아|잖아요)$"), r"\1 중요"),
    (re.compile(r"^(.+?)(?<![이가])\s*(?:[이가]\s*)?떨어지(?:네|네요|다|어|어요|잖아|잖아요)$"), r"\1 저하"),
    (re.compile(r"^(.+?)(?<![을를])\s*(?:[을를]\s*)?사용(?:합니다|해요|해|한다|하네|하네요)$"), r"\1 사용"),
    (re.compile(r"^(.+?)(?<![을를])\s*(?:[을를]\s*)?활용(?:합니다|해요|해|한다|하네|하네요)$"), r"\1 활용"),
    (re.compile(r"^(.+?)(?<![을를])\s*(?:[을를]\s*)?비교(?:합니다|해요|해|한다|하네|하네요)$"), r"\1 비교"),
    (re.compile(r"^(.+?)(?<![을를])\s*(?:[을를]\s*)?설명(?:합니다|해요|해|한다|하네|하네요)$"), r"\1 설명"),
    # 단순 서술/구어 어미 정리 ('~입니다/~예요/~이에요/~해요/~죠/~네요/~잖아')
    (re.compile(r"^(.{3,})(?:입니다|이에요|예요)$"), r"\1"),
    (re.compile(r"^(.{3,})(?:잖아요|잖아|거든요|거든|네요|군요)$"), r"\1"),
)


def normalize_chapter_heading(text: str, target_lang: str = "ko") -> str:
    """챕터·타임라인 소제목에서 문장/구어체 어미를 제거하고 간결한 명사구 말머리로 정제합니다."""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean:
        return ""
    clean = _LEADING_NUM_RE.sub("", clean).strip()
    clean = clean.strip("\"'`")
    if (clean.startswith("(") and clean.endswith(")")) or (clean.startswith("[") and clean.endswith("]")):
        clean = clean[1:-1].strip()
    clean = _TRAILING_PUNCT_RE.sub("", clean).strip()
    if not clean:
        return ""

    lang = re.split(r"[-_]", str(target_lang or "ko").strip().lower())[0]
    if lang == "ko":
        prev = ""
        for _ in range(2):
            if prev == clean:
                break
            prev = clean
            for pat, repl in _KO_HEADING_RULES:
                if pat.search(clean):
                    candidate = pat.sub(repl, clean, count=1).strip()
                    candidate = _TRAILING_PUNCT_RE.sub("", candidate).strip()
                    if candidate and len(candidate) >= 2:
                        clean = candidate
                        break
        # 접속 조사 '나 ' -> '·' 로 압축해 목차 시인성 강화 (예: '잘못된 렌즈나 초점 거리' -> '잘못된 렌즈·초점 거리')
        if len(clean) >= 10:
            clean = re.sub(r"([가-힣A-Za-z0-9])(?:나|이나|또는|혹은)\s+", r"\1·", clean)
    elif lang == "en":
        clean = re.sub(r"\.$", "", clean).strip()
    return clean


def _parse_heading_list_response(raw_text: str, expected_count: int) -> Optional[list[str]]:
    """LLM 응답(JSON 객체/배열 또는 번호 목록)에서 정확한 개수의 챕터 말머리 목록을 추출합니다."""
    raw = str(raw_text or "").strip()
    if not raw or expected_count <= 0:
        return None
    fenced = _JSON_FENCE_RE.sub("", raw).strip()

    for cand in (fenced, raw):
        try:
            parsed = json.loads(cand)
        except Exception:
            parsed = None
        if isinstance(parsed, dict):
            arr = parsed.get("headings") or parsed.get("titles") or parsed.get("chapters")
            if isinstance(arr, list) and len(arr) == expected_count:
                items = [str(x or "").strip() for x in arr]
                if all(items):
                    return items
        elif isinstance(parsed, list) and len(parsed) == expected_count:
            items = [str(x or "").strip() for x in parsed]
            if all(items):
                return items

    lines = [
        _LEADING_NUM_RE.sub("", ln).strip().strip('"').strip("'")
        for ln in fenced.splitlines()
        if ln.strip()
    ]
    if len(lines) == expected_count and all(lines):
        return lines
    return None


def translate_chapter_headings_with_llm(
    translator: Any,
    titles: Sequence[str],
    *,
    source_lang: str = "en",
    target_lang: str = "ko",
    media_title: str = "",
) -> Optional[list[str]]:
    """지시형 LLM(`complete_chat`)으로 챕터 제목 목록을 문장형이 아닌 명사구 말머리(단어 조합)로 번역합니다."""
    clean_titles = [re.sub(r"\s+", " ", str(t or "")).strip() for t in (titles or ())]
    if not clean_titles or translator is None:
        return None
    complete_fn = getattr(translator, "complete_chat", None)
    if not callable(complete_fn):
        return None

    tgt_base = re.split(r"[-_]", str(target_lang or "ko").strip().lower())[0] or "ko"
    tgt_name = resolve_llm_language_name(tgt_base, default="Korean")

    if tgt_base == "ko":
        sys_prompt = (
            "당신은 영상 목차(챕터) 편집자입니다. 입력된 각 챕터 제목을 해당 구간의 핵심 주제가 한눈에 드러나는 "
            "**짧은 한국어 명사구(단어 조합) 말머리**로 번역하십시오.\n"
            "절대 규칙:\n"
            "1. '~요', '~세요', '~다', '~네', '~잖아', '~어', '~야', '~하는 경우' 같은 **서술 문장이나 구어체 어미를 절대 사용하지 마십시오**.\n"
            "2. 핵심 명사와 수식어 위주(2~5단어, 4~20자 내외)로 간결하게 조합하십시오. 필요한 나열은 가운뎃점(·)을 사용하십시오.\n"
            "3. 예시:\n"
            '   - "Introduction" -> "서론"\n'
            '   - "Using the wrong lens or focal length" -> "잘못된 렌즈·초점 거리 사용"\n'
            '   - "Don\'t let the sky distract you" -> "하늘 시선 분산 주의"\n'
            '   - "Lack of a strong subject" -> "핵심 피사체 부족"\n'
            '   - "Lacking depth" -> "깊이감 부족"\n'
            '   - "Including elements that shouldn\'t be there" -> "불필요한 요소 포함"\n'
            '4. 반드시 JSON 객체 `{"headings": ["...", ...]}` 형식으로만 응답하고 입력 순서와 개수('
            f"{len(clean_titles)}개)를 정확히 맞추십시오."
        )
    else:
        sys_prompt = (
            f"You are a video table-of-contents editor. Translate each chapter title into a crisp, concise **{tgt_name} noun-phrase topic heading** (2-5 keywords/words combined).\n"
            "Rules:\n"
            "1. NEVER write full conversational sentences, polite/casual endings, or trailing periods; convert clauses into concise noun headings summarizing what that section is about.\n"
            f'2. Return ONLY a JSON object `{{"headings": [...]}}` with exact length {len(clean_titles)}.'
        )

    numbered = "\n".join(f"{idx}. {t}" for idx, t in enumerate(clean_titles, start=1))
    title_ctx = f"Video Title: {media_title.strip()[:80]}\n\n" if str(media_title or "").strip() else ""
    user_prompt = f"{title_ctx}Source Language: {source_lang}\nChapter Titles ({len(clean_titles)}):\n{numbered}"
    max_toks = min(900, max(192, len(clean_titles) * 32 + 96))

    response_format = {
        "type": "json_schema",
        "json_schema": {
            "name": "chapter_headings",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "headings": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": len(clean_titles),
                        "maxItems": len(clean_titles),
                    }
                },
                "required": ["headings"],
                "additionalProperties": False,
            },
        },
    }

    raw_out = ""
    try:
        raw_out = complete_fn(sys_prompt, user_prompt, max_tokens=max_toks, response_format=response_format)
    except TypeError:
        try:
            raw_out = complete_fn(sys_prompt, user_prompt, max_tokens=max_toks)
        except Exception:
            return None
    except Exception:
        return None

    parsed = _parse_heading_list_response(raw_out, len(clean_titles))
    if not parsed:
        return None
    return [normalize_chapter_heading(item, tgt_base) or orig for item, orig in zip(parsed, clean_titles)]


def translate_media_title_with_llm(
    translator: Any,
    title: str,
    *,
    source_lang: str = "auto",
    target_lang: str = "ko",
) -> Optional[str]:
    """지시형 LLM(`complete_chat`)으로 영상 원제를 출력 언어의 자연스러운 제목으로 1줄 번역합니다."""
    clean_title = re.sub(r"\s+", " ", str(title or "")).strip()
    if not clean_title or translator is None:
        return None
    complete_fn = getattr(translator, "complete_chat", None)
    if not callable(complete_fn):
        return None

    tgt_base = re.split(r"[-_]", str(target_lang or "ko").strip().lower())[0] or "ko"
    tgt_name = resolve_llm_language_name(tgt_base, default="Korean")
    if tgt_base == "ko":
        sys_prompt = (
            "당신은 유튜브·영상 전문 번역 편집자입니다. 입력된 영상 원제를 자연스러운 한국어 영상 제목 1줄로 번역하십시오.\n"
            "규칙:\n"
            "1. 브랜드·카메라/소프트웨어 모델명·고유명사는 그대로 두고, 구어체 감탄 어미(~네요, ~잖아)나 불필요한 설명·따옴표·마침표를 붙이지 마십시오.\n"
            "2. 원문 제목의 핵심 의미와 뉘앙스를 간결하고 읽기 쉬운 제목체로 전달하십시오.\n"
            '3. 반드시 JSON 객체 `{"title": "번역된 제목"}` 형식으로만 응답하십시오.'
        )
    else:
        sys_prompt = (
            f"You are a video title editor. Translate the video title into one natural, concise title in {tgt_name}.\n"
            "Keep proper nouns and model names accurate, avoid trailing periods or extra commentary, "
            'and respond strictly as JSON `{"title": "..."}`.'
        )
    user_prompt = f"Source ({source_lang or 'auto'}): {clean_title}"
    response_format = {
        "type": "json_schema",
        "json_schema": {
            "name": "media_title_translation",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {"title": {"type": "string"}},
                "required": ["title"],
                "additionalProperties": False,
            },
        },
    }
    raw_out = ""
    try:
        raw_out = complete_fn(sys_prompt, user_prompt, max_tokens=160, response_format=response_format)
    except TypeError:
        try:
            raw_out = complete_fn(sys_prompt, user_prompt, max_tokens=160)
        except Exception:
            return None
    except Exception:
        return None

    raw = str(raw_out or "").strip()
    if not raw:
        return None
    fenced = _JSON_FENCE_RE.sub("", raw).strip()
    translated = ""
    for cand in (fenced, raw):
        try:
            parsed = json.loads(cand)
        except Exception:
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("title"), str):
            translated = parsed["title"]
            break
    if not translated and "\n" not in fenced and not fenced.startswith("{"):
        translated = fenced
    translated = re.sub(r"\s+", " ", str(translated or "")).strip().strip("\"'`")
    translated = re.sub(r"[.。]+$", "", translated).strip()
    return translated or None
