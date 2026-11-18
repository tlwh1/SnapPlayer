"""자막 원문 단어 사전 조회 서비스.

Jisho API(일본어)와 Free Dictionary API(영어)를 경량 HTTP 클라이언트로 조회하고,
스레드 안전한 LRU 캐시 및 오프라인/외부 사전 링크 폴백을 제공합니다.
"""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
import re
import threading
from typing import Any, Callable, Optional
from urllib.parse import quote

import httpx

from core.logger import get_logger


logger = get_logger("substream.dictionary")

_JA_KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")
_LATIN_RE = re.compile(r"[A-Za-z]")

_POS_KO_MAP: dict[str, str] = {
    "noun": "명사",
    "pronoun": "대명사",
    "ichidan verb": "1단 동사",
    "suru verb": "する 동사",
    "transitive verb": "타동사",
    "intransitive verb": "자동사",
    "verb": "동사",
    "i-adjective": "い형용사",
    "na-adjective": "な형용사",
    "adjective": "형용사",
    "adverb": "부사",
    "particle": "조사",
    "conjunction": "접속사",
    "interjection": "감탄사",
    "expression": "표현/관용구",
    "prefix": "접두사",
    "suffix": "접미사",
    "counter": "조수사",
    "preposition": "전치사",
    "abbreviation": "약어",
    "exclamation": "감탄사",
    "auxiliary verb": "조동사",
    "wikipedia definition": "백과/고유명사",
    "encyclopedia": "백과사전",
}

HttpGetFn = Callable[[str, float], tuple[int, Any]]


def localize_pos_tag(raw_pos: str) -> str:
    """영문 품사 태그를 간결한 한국어 품사명으로 변환합니다."""
    clean = (raw_pos or "").strip()
    if not clean:
        return ""
    lowered = clean.lower()
    if lowered in _POS_KO_MAP:
        return _POS_KO_MAP[lowered]
    if lowered.startswith("godan verb"):
        return "5단 동사"
    if "proper noun" in lowered or "place" in lowered or "person" in lowered:
        return "고유명사"
    return clean


def detect_script_lang(word: str, hint: str = "auto") -> str:
    """단어 문자셋과 언어 힌트를 조합해 사전 조회 대상 언어를 판별합니다."""
    clean_hint = (hint or "auto").strip().lower()
    if _JA_KANA_RE.search(word):
        return "ja"
    if _HANGUL_RE.search(word):
        return "ko"
    if _CJK_RE.search(word):
        return "zh" if clean_hint == "zh" else "ja"
    if _LATIN_RE.search(word):
        if clean_hint in {"ja", "en"}:
            return clean_hint
        return "en"
    if clean_hint in {"ja", "en", "zh", "ko"}:
        return clean_hint
    return "ja"


def build_external_links(word: str, lang: str) -> list[dict[str, str]]:
    """오프라인 또는 상세 검색용 외부 사전 URL 목록을 생성합니다."""
    encoded = quote(word, safe="")
    if lang == "ja":
        return [
            {"label": "네이버 일본어사전", "url": f"https://ja.dict.naver.com/#/search?query={encoded}"},
            {"label": "Jisho.org", "url": f"https://jisho.org/search/{encoded}"},
        ]
    if lang == "en":
        return [
            {"label": "네이버 영어사전", "url": f"https://en.dict.naver.com/#/search?query={encoded}"},
        ]
    if lang == "zh":
        return [
            {"label": "네이버 중국어사전", "url": f"https://zh.dict.naver.com/#/search?query={encoded}"},
        ]
    return [
        {"label": "네이버 사전", "url": f"https://dict.naver.com/search.nhn?query={encoded}"},
    ]


class DictionaryLookupService:
    """경량 단어 사전 조회기 (LRU 캐시 + 네트워크 오류 안전 폴백)."""

    def __init__(
        self,
        *,
        timeout_sec: float = 4.5,
        max_cache_entries: int = 512,
        http_get: Optional[HttpGetFn] = None,
        aux_http_get: Optional[HttpGetFn] = None,
        local_dict_dir: Optional[Path] = None,
    ) -> None:
        self._timeout_sec = max(1.0, float(timeout_sec))
        self._max_cache_entries = max(16, int(max_cache_entries))
        self._http_get = http_get or self._default_http_get
        # 테스트용 mock http_get가 주입된 경우 보조 한국어/위키 API는 명시적 aux_http_get이 있을 때만 호출
        self._aux_http_get: Optional[HttpGetFn] = (
            aux_http_get if aux_http_get is not None else (self._default_http_get if http_get is None else None)
        )
        self._local_dict_dir = local_dict_dir
        self._lock = threading.Lock()
        self._cache: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()

    def _lookup_local_entries(self, query: str) -> list[dict[str, Any]]:
        """로컬 TSV 사전(`data/dictionary/*.tsv`)에서 일치 항목을 즉시 조회합니다."""
        if not self._local_dict_dir or not self._local_dict_dir.is_dir():
            return []
        matches: list[dict[str, Any]] = []
        q_norm = query.strip()
        for tsv_file in sorted(self._local_dict_dir.glob("*.tsv")):
            try:
                lines = tsv_file.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for raw_line in lines:
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if not parts:
                    continue
                word = parts[0].strip()
                if word != q_norm and word.lower() != q_norm.lower():
                    continue
                reading = parts[1].strip() if len(parts) > 1 else ""
                pos = parts[2].strip() if len(parts) > 2 else "로컬 사전"
                meaning = parts[3].strip() if len(parts) > 3 else (parts[1].strip() if len(parts) == 2 else "")
                if not meaning:
                    continue
                matches.append(
                    {
                        "word": word,
                        "reading": reading if reading != meaning else "",
                        "is_common": True,
                        "jlpt": ["로컬"],
                        "senses": [
                            {
                                "parts_of_speech": [pos or "로컬 사전"],
                                "definitions": [meaning],
                            }
                        ],
                    }
                )
        return matches[:4]

    def save_user_entry(
        self,
        word: str,
        meaning_ko: str,
        *,
        reading: str = "",
        pos: str = "내 단어장",
    ) -> bool:
        """사용자가 등록한 한국어 뜻/표기를 로컬 TSV 사전에 영속화합니다."""
        clean_word = (word or "").strip().replace("\t", " ")
        clean_ko = (meaning_ko or "").strip().replace("\t", " ")
        if not clean_word or not clean_ko or not self._local_dict_dir:
            return False

        self._local_dict_dir.mkdir(parents=True, exist_ok=True)
        user_tsv = self._local_dict_dir / "user_dict.tsv"
        clean_reading = (reading or "").strip().replace("\t", " ")
        clean_pos = (pos or "내 단어장").strip().replace("\t", " ")

        with self._lock:
            existing_lines: list[str] = []
            if user_tsv.is_file():
                existing_lines = user_tsv.read_text(encoding="utf-8").splitlines()
            updated: list[str] = []
            replaced = False
            new_row = f"{clean_word}\t{clean_reading}\t{clean_pos}\t{clean_ko}"
            for line in existing_lines:
                if line.strip() and not line.lstrip().startswith("#") and line.split("\t")[0].strip() == clean_word:
                    if not replaced:
                        updated.append(new_row)
                        replaced = True
                else:
                    updated.append(line)
            if not replaced:
                updated.append(new_row)
            user_tsv.write_text("\n".join(updated) + "\n", encoding="utf-8")
            self._cache.clear()
        return True

    @staticmethod
    def _default_http_get(url: str, timeout_sec: float) -> tuple[int, Any]:
        headers = {"User-Agent": "SubStreamStudio/1.0 (https://github.com/substream-studio; desktop-app)"}
        with httpx.Client(timeout=timeout_sec, follow_redirects=True, headers=headers) as client:
            resp = client.get(url)
            if resp.status_code >= 400:
                return resp.status_code, None
            return resp.status_code, resp.json()

    def _get_cached(self, key: tuple[str, str]) -> Optional[dict[str, Any]]:
        with self._lock:
            hit = self._cache.get(key)
            if hit is None:
                return None
            self._cache.move_to_end(key)
            return dict(hit)

    def _set_cached(self, key: tuple[str, str], value: dict[str, Any]) -> None:
        with self._lock:
            self._cache[key] = dict(value)
            self._cache.move_to_end(key)
            while len(self._cache) > self._max_cache_entries:
                self._cache.popitem(last=False)

    def _lookup_jisho(self, query: str) -> tuple[str, list[dict[str, Any]]]:
        url = f"https://jisho.org/api/v1/search/words?keyword={quote(query, safe='')}"
        status, payload = self._http_get(url, self._timeout_sec)
        if status >= 400 or not isinstance(payload, dict):
            return "jisho", []

        entries: list[dict[str, Any]] = []
        for item in (payload.get("data") or [])[:4]:
            japanese = item.get("japanese") or []
            primary = japanese[0] if japanese else {}
            word = str(primary.get("word") or primary.get("reading") or query)
            reading = str(primary.get("reading") or "")
            if reading == word:
                reading = ""

            senses_out: list[dict[str, Any]] = []
            for sense in (item.get("senses") or [])[:4]:
                defs = [str(d) for d in (sense.get("english_definitions") or []) if d]
                if not defs:
                    continue
                senses_out.append(
                    {
                        "parts_of_speech": [localize_pos_tag(str(p)) for p in (sense.get("parts_of_speech") or []) if p],
                        "definitions": defs[:5],
                    }
                )
            if not senses_out:
                continue
            entries.append(
                {
                    "word": word,
                    "reading": reading,
                    "is_common": bool(item.get("is_common")),
                    "jlpt": [str(tag) for tag in (item.get("jlpt") or [])],
                    "senses": senses_out,
                }
            )
        return "jisho", entries

    def _lookup_english(self, query: str) -> tuple[str, list[dict[str, Any]]]:
        url = f"https://api.dictionaryapi.dev/api/v2/entries/en/{quote(query.lower(), safe='')}"
        status, payload = self._http_get(url, self._timeout_sec)
        if status >= 400 or not isinstance(payload, list) or not payload:
            return "freedict", []

        entries: list[dict[str, Any]] = []
        for item in payload[:2]:
            word = str(item.get("word") or query)
            reading = str(item.get("phonetic") or "")
            if not reading:
                for phon in item.get("phonetics") or []:
                    if isinstance(phon, dict) and phon.get("text"):
                        reading = str(phon["text"])
                        break

            senses_out: list[dict[str, Any]] = []
            for meaning in (item.get("meanings") or [])[:4]:
                pos = str(meaning.get("partOfSpeech") or "").strip()
                defs = [
                    str(d.get("definition"))
                    for d in (meaning.get("definitions") or [])[:3]
                    if isinstance(d, dict) and d.get("definition")
                ]
                if defs:
                    loc_pos = localize_pos_tag(pos)
                    senses_out.append(
                        {
                            "parts_of_speech": [loc_pos] if loc_pos else [],
                            "definitions": defs,
                        }
                    )
            if senses_out:
                entries.append(
                    {
                        "word": word,
                        "reading": reading,
                        "is_common": False,
                        "jlpt": [],
                        "senses": senses_out,
                    }
                )
        return "freedict", entries

    def _lookup_wikipedia_summary(self, query: str, wiki_lang: str) -> Optional[dict[str, str]]:
        """Wikipedia REST Summary API로 고유명사·전문용어 요약을 조회합니다."""
        if self._aux_http_get is None:
            return None
        clean = re.sub(r"\s+", " ", (query or "").strip())
        if not clean or len(clean) > 80:
            return None
        slug = quote(clean.replace(" ", "_"), safe="")
        url = f"https://{wiki_lang}.wikipedia.org/api/rest_v1/page/summary/{slug}"
        try:
            status, payload = self._aux_http_get(url, min(2.8, self._timeout_sec))
        except Exception:
            return None
        if status >= 400 or not isinstance(payload, dict):
            return None
        if str(payload.get("type") or "").lower() == "disambiguation":
            return None
        extract = re.sub(r"\s+", " ", str(payload.get("extract") or "")).strip()
        if not extract:
            return None
        # 팝오버 가독성을 위해 최대 2문장 / 220자 이내로 압축
        if len(extract) > 220:
            cut = extract[:220].rsplit(".", 1)[0].strip()
            extract = f"{cut}." if len(cut) >= 40 else (extract[:217].rstrip() + "…")
        return {
            "title": str(payload.get("title") or clean).strip(),
            "description": str(payload.get("description") or "").strip(),
            "extract": extract,
        }

    def _lookup_naver_ko_dict(self, query: str, src_lang: str) -> tuple[str, str, list[dict[str, Any]]]:
        """네이버 사전 자동완성 JSON API(`ac-dict.naver.com`)로 영한·일한·중한 뜻을 조회합니다."""
        if self._aux_http_get is None or src_lang not in {"en", "ja", "zh"}:
            return "", "", []
        cate = {"en": "enko", "ja": "jako", "zh": "zhko"}[src_lang]
        url = (
            f"https://ac-dict.naver.com/{cate}/ac"
            f"?q={quote(query, safe='')}&q_enc=utf-8&st=11001&r_format=json&r_enc=utf-8&r_lt=10001&r_unicode=0&r_escape=1"
        )
        try:
            status, payload = self._aux_http_get(url, min(3.0, self._timeout_sec))
        except Exception:
            return "", "", []
        if status >= 400 or not isinstance(payload, dict):
            return "", "", []

        items_outer = payload.get("items") or []
        raw_rows = items_outer[0] if isinstance(items_outer, list) and items_outer else []
        if not isinstance(raw_rows, list) or not raw_rows:
            return "", "", []

        parsed_rows: list[tuple[str, str, str]] = []
        seen_pairs: set[tuple[str, str]] = set()
        for row in raw_rows:
            if not isinstance(row, list) or len(row) < 3:
                continue
            word = ""
            reading = ""
            meaning = ""
            if src_lang == "en":
                word = str(row[0][0] if isinstance(row[0], list) and row[0] else "").strip()
                reading = str(row[1][0] if isinstance(row[1], list) and row[1] else "").strip()
                meaning = str(row[2][0] if isinstance(row[2], list) and row[2] else "").strip()
            elif src_lang == "ja" and len(row) >= 4:
                dict_code = str(row[5][0] if len(row) >= 6 and isinstance(row[5], list) and row[5] else "").lower()
                if dict_code == "koja":
                    continue
                kana = str(row[0][0] if isinstance(row[0], list) and row[0] else "").strip()
                kanji = str(row[1][0] if isinstance(row[1], list) and row[1] else "").strip()
                word = kanji or kana
                reading = kana if (kanji and kana != kanji) else ""
                meaning = str(row[3][0] if isinstance(row[3], list) and row[3] else "").strip()
            elif src_lang == "zh" and len(row) >= 4:
                dict_code = str(row[5][0] if len(row) >= 6 and isinstance(row[5], list) and row[5] else "").lower()
                if dict_code == "kozh":
                    continue
                word = str(row[0][0] if isinstance(row[0], list) and row[0] else "").strip()
                reading = str(row[2][0] if isinstance(row[2], list) and row[2] else "").strip()
                meaning = str(row[3][0] if isinstance(row[3], list) and row[3] else "").strip()

            if not word or not meaning:
                continue
            # 영한 약어 잡음(예: "Making" -> "M") 제거
            if not _HANGUL_RE.search(meaning) and len(meaning) <= 3:
                continue
            dedupe_key = (word.lower(), meaning)
            if dedupe_key in seen_pairs:
                continue
            seen_pairs.add(dedupe_key)
            parsed_rows.append((word, reading, meaning))

        if not parsed_rows:
            return "", "", []

        # 완전 일치(소문자 기준) 항목을 맨 앞으로 정렬
        q_lower = query.strip().lower()
        parsed_rows.sort(key=lambda item: (0 if item[0].lower() == q_lower else 1))

        primary_meaning = parsed_rows[0][2]
        primary_reading = parsed_rows[0][1]
        entries_out: list[dict[str, Any]] = []
        for idx, (w, r, m) in enumerate(parsed_rows[:4]):
            entries_out.append(
                {
                    "word": w,
                    "reading": r,
                    "is_common": idx == 0,
                    "jlpt": ["네이버 사전"] if idx == 0 else ["관련어"],
                    "senses": [
                        {
                            "parts_of_speech": ["핵심 뜻" if idx == 0 else "연관 표현"],
                            "definitions": [m],
                        }
                    ],
                }
            )
        return primary_meaning, primary_reading, entries_out

    def _lookup_mymemory_ko(self, query: str, src_lang: str) -> str:
        """보조 무료 번역 API(MyMemory)로 한국어 뜻을 조회합니다."""
        if self._aux_http_get is None or src_lang == "ko":
            return ""
        sl = src_lang if src_lang in {"en", "ja", "zh"} else "en"
        url = f"https://api.mymemory.translated.net/get?q={quote(query, safe='')}&langpair={sl}|ko"
        try:
            status, payload = self._aux_http_get(url, min(2.8, self._timeout_sec))
        except Exception:
            return ""
        if status >= 400 or not isinstance(payload, dict):
            return ""
        trans = str((payload.get("responseData") or {}).get("translatedText") or "").strip()
        if trans and _HANGUL_RE.search(trans) and trans.lower() != query.lower():
            return trans
        return ""

    def _lookup_korean_dict(self, query: str, src_lang: str) -> tuple[str, str, list[dict[str, Any]]]:
        """네이버 사전을 1순위로 조회하고, 미검출 시 Google/MyMemory 한국어 뜻으로 폴백합니다."""
        if self._aux_http_get is None or src_lang == "ko":
            return "", "", []

        naver_trans, naver_read, naver_entries = self._lookup_naver_ko_dict(query, src_lang)
        if naver_entries:
            return naver_trans, naver_read, naver_entries

        sl = src_lang if src_lang in {"en", "ja", "zh"} else "auto"
        url = (
            "https://translate.googleapis.com/translate_a/single"
            f"?client=gtx&sl={sl}&tl=ko&dt=t&dt=bd&dt=rm&q={quote(query, safe='')}"
        )
        try:
            status, payload = self._aux_http_get(url, min(3.2, self._timeout_sec))
        except Exception:
            status, payload = 500, None

        primary_trans = ""
        romanized = ""
        senses: list[dict[str, Any]] = []
        if status < 400 and isinstance(payload, list) and payload:
            if isinstance(payload[0], list):
                parts: list[str] = []
                for seg in payload[0]:
                    if isinstance(seg, list) and seg:
                        if seg[0]:
                            parts.append(str(seg[0]))
                        elif len(seg) >= 4 and seg[3] and not romanized:
                            romanized = str(seg[3]).strip()
                primary_trans = "".join(parts).strip()

            if len(payload) > 1 and isinstance(payload[1], list):
                for group in payload[1][:4]:
                    if not isinstance(group, list) or len(group) < 2:
                        continue
                    pos_raw = str(group[0] or "").strip()
                    terms_raw = group[1] if isinstance(group[1], list) else []
                    terms = [str(t).strip() for t in terms_raw if t and str(t).strip()][:6]
                    if not terms:
                        continue
                    pos_ko = localize_pos_tag(pos_raw) if pos_raw else "뜻"
                    senses.append({"parts_of_speech": [pos_ko], "definitions": terms})

        if not primary_trans:
            primary_trans = self._lookup_mymemory_ko(query, src_lang)

        if not senses and primary_trans and primary_trans.lower() != query.lower():
            senses.append({"parts_of_speech": ["한국어"], "definitions": [primary_trans]})

        entries_out: list[dict[str, Any]] = []
        if senses:
            entries_out.append(
                {
                    "word": query,
                    "reading": romanized,
                    "is_common": True,
                    "jlpt": ["한국어"],
                    "senses": senses,
                }
            )
        return primary_trans, romanized, entries_out

    def lookup(self, query: str, lang: str = "auto") -> dict[str, Any]:
        """단어/숙어 사전 결과를 조회합니다."""
        clean_query = (query or "").strip()
        if not clean_query:
            raise ValueError("조회할 단어를 입력해 주세요.")
        if len(clean_query) > 120:
            raise ValueError("사전 조회 검색어는 120자를 넘을 수 없습니다.")

        resolved_lang = detect_script_lang(clean_query, hint=lang)
        links = build_external_links(clean_query, resolved_lang)
        cache_key = (resolved_lang, clean_query)

        cached = self._get_cached(cache_key)
        if cached is not None:
            cached["cached"] = True
            return cached

        offline = False
        source = "external"
        message = ""
        local_entries = self._lookup_local_entries(clean_query)
        entries: list[dict[str, Any]] = list(local_entries)

        try:
            if resolved_lang == "ja":
                source, remote_entries = self._lookup_jisho(clean_query)
                entries.extend(remote_entries)
            elif resolved_lang == "en":
                source, remote_entries = self._lookup_english(clean_query)
                entries.extend(remote_entries)
            elif not local_entries:
                message = "해당 언어는 한국어 탭 또는 외부 사전 링크로 조회할 수 있습니다."
        except Exception as exc:
            logger.warning("사전 API 조회 실패 (%s / %s): %s", resolved_lang, clean_query, exc)
            if not local_entries:
                offline = True
                message = "사전 서버에 연결할 수 없습니다. 아래 외부 사전 링크를 이용해 주세요."

        # 원어 사전에 없는 고유명사/지명 등은 원어 위키백과 요약으로 보강
        wiki_native: Optional[dict[str, str]] = None
        if not offline and not entries and resolved_lang in {"en", "ja"}:
            wiki_native = self._lookup_wikipedia_summary(clean_query, resolved_lang)
            if wiki_native is not None:
                desc = wiki_native["description"]
                ext = wiki_native["extract"]
                entries.append(
                    {
                        "word": wiki_native["title"],
                        "reading": "",
                        "is_common": False,
                        "jlpt": ["백과"],
                        "senses": [
                            {
                                "parts_of_speech": ["고유명사/백과"],
                                "definitions": [f"{desc} — {ext}" if desc else ext],
                            }
                        ],
                    }
                )

        # 한국어 사전 보기(korean_entries) 병행 구축: 로컬 한국어 뜻 + 한국어 사전 + 한국어 위키백과
        korean_entries: list[dict[str, Any]] = []
        for le in local_entries:
            defs = [d for s in (le.get("senses") or []) for d in (s.get("definitions") or []) if _HANGUL_RE.search(str(d))]
            if defs:
                korean_entries.append(le)

        ko_trans, ko_roman, ko_dict_entries = ("", "", [])
        if not offline and resolved_lang != "ko":
            ko_trans, ko_roman, ko_dict_entries = self._lookup_korean_dict(clean_query, resolved_lang)
            korean_entries.extend(ko_dict_entries)

        wiki_ko: Optional[dict[str, str]] = None
        should_try_ko_wiki = (
            not offline
            and resolved_lang != "ko"
            and (not entries or wiki_native is not None)
        )
        if should_try_ko_wiki:
            wiki_ko = self._lookup_wikipedia_summary(clean_query, "ko")
            if wiki_ko is None and ko_trans:
                first_ko_head = ko_trans.split(",")[0].strip()
                if first_ko_head and _HANGUL_RE.search(first_ko_head) and first_ko_head != clean_query:
                    wiki_ko = self._lookup_wikipedia_summary(first_ko_head, "ko")
            if wiki_ko is not None:
                desc = wiki_ko["description"]
                ext = wiki_ko["extract"]
                korean_entries.append(
                    {
                        "word": wiki_ko["title"],
                        "reading": ko_roman,
                        "is_common": False,
                        "jlpt": ["백과"],
                        "senses": [
                            {
                                "parts_of_speech": ["한국어 백과"],
                                "definitions": [f"{desc} — {ext}" if desc else ext],
                            }
                        ],
                        "summary": ext,
                    }
                )

        primary_ko = ""
        for ke in korean_entries:
            for s in ke.get("senses") or []:
                for d in s.get("definitions") or []:
                    if _HANGUL_RE.search(str(d)):
                        cand = str(d).strip()
                        if len(cand) <= 32:
                            primary_ko = cand
                            break
                if primary_ko:
                    break
            if primary_ko:
                break
        if not primary_ko and ko_trans and _HANGUL_RE.search(ko_trans):
            primary_ko = ko_trans[:32].strip()

        if local_entries and source == "external":
            source = "local"
        if not entries and not korean_entries and not message:
            message = "일치하는 사전 항목을 찾지 못했습니다. 드래그 선택으로 범위를 좁히거나 외부 사전을 확인해 주세요."
        elif not offline and (entries or korean_entries):
            message = ""

        result: dict[str, Any] = {
            "ok": True,
            "query": clean_query,
            "lang": resolved_lang,
            "source": source,
            "entries": entries,
            "korean_entries": korean_entries,
            "primary_ko": primary_ko,
            "offline": offline,
            "cached": False,
            "message": message,
            "external_links": links,
        }
        if not offline:
            self._set_cached(cache_key, result)
        return result
