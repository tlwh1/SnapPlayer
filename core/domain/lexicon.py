"""언어쌍별 통합 자막 표기(Subtitle) · 음성 발음(TTS) 사전(Lexicon) 도메인 모델 및 저장소 인터페이스."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional, Protocol, Sequence


def normalize_lexicon_lang(lang: Optional[str], *, default: str = "auto") -> str:
    """언어 코드를 표준 2~3글자 소문자 코드(`en`, `ko`, `ja`, `zh`, `auto`)로 정규화합니다."""
    raw = str(lang or "").strip().lower()
    if not raw:
        return default
    aliases = {
        "english": "en",
        "eng": "en",
        "korean": "ko",
        "kor": "ko",
        "한국어": "ko",
        "japanese": "ja",
        "jpn": "ja",
        "일본어": "ja",
        "chinese": "zh",
        "zho": "zh",
        "중국어": "zh",
        "spanish": "es",
        "french": "fr",
        "german": "de",
        "all": "auto",
        "*": "auto",
        "자동": "auto",
    }
    if raw in aliases:
        return aliases[raw]
    base = raw.split("-")[0].split("_")[0].strip()
    return aliases.get(base, base or default)


def parse_avoid_variants(raw: Any) -> tuple[str, ...]:
    """쉼표·줄바꿈·리스트로 전달된 오역 금지어 변형 목록을 중복 없이 정규화합니다."""
    if raw is None:
        return ()
    if isinstance(raw, str):
        parts = [p.strip() for chunk in raw.replace("\r\n", "\n").splitlines() for p in chunk.split(",")]
    elif isinstance(raw, Sequence):
        parts = [str(p or "").strip() for p in raw]
    else:
        return ()
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in parts:
        if not item:
            continue
        low = item.lower()
        if low not in seen:
            seen.add(low)
            cleaned.append(item)
    return tuple(cleaned)


@dataclass(frozen=True)
class LexiconEntry:
    """단일 언어쌍 자막·TTS 통합 사전 엔트리(원문 → 자막 표기 / TTS 발음 / 오역 금지어)."""

    id: int
    source_lang: str
    target_lang: str
    source_term: str
    subtitle_target: str
    tts_target: str = ""
    avoid_variants: tuple[str, ...] = field(default_factory=tuple)
    scope: str = "global"
    domain_tag: str = ""
    media_identity: str = ""
    priority: int = 100
    enabled: bool = True
    note: str = ""
    hit_count: int = 0
    created_from: str = "manual"
    created_at: str = ""
    updated_at: str = ""

    @property
    def effective_tts_target(self) -> str:
        """TTS 발음 지정값이 있으면 우선 반환하고, 비어 있으면 자막 표기를 반환합니다."""
        return (self.tts_target or self.subtitle_target or self.source_term).strip()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": int(self.id),
            "source_lang": self.source_lang,
            "target_lang": self.target_lang,
            "source_term": self.source_term,
            "subtitle_target": self.subtitle_target,
            "tts_target": self.tts_target,
            "effective_tts_target": self.effective_tts_target,
            "avoid_variants": list(self.avoid_variants),
            "scope": self.scope,
            "domain_tag": self.domain_tag,
            "media_identity": self.media_identity,
            "priority": int(self.priority),
            "enabled": bool(self.enabled),
            "note": self.note,
            "hit_count": int(self.hit_count),
            "created_from": self.created_from,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class LexiconFeedbackEvent:
    """사용자 인라인 교정·사전 등록에서 수집된 번역/발음 개선 피드백 레코드."""

    id: int
    source_lang: str
    target_lang: str
    source_term: str
    source_sentence: str
    before_subtitle: str
    after_subtitle: str
    before_tts: str
    after_tts: str
    translator_model: str = ""
    tts_engine: str = ""
    created_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": int(self.id),
            "source_lang": self.source_lang,
            "target_lang": self.target_lang,
            "source_term": self.source_term,
            "source_sentence": self.source_sentence,
            "before_subtitle": self.before_subtitle,
            "after_subtitle": self.after_subtitle,
            "before_tts": self.before_tts,
            "after_tts": self.after_tts,
            "translator_model": self.translator_model,
            "tts_engine": self.tts_engine,
            "created_at": self.created_at,
        }


class LexiconRepositoryInterface(Protocol):
    """사전 영구 저장소 추상 인터페이스 (SQLite 외 DB 교체 가능 구조)."""

    @property
    def version(self) -> int: ...

    def list_entries(
        self,
        *,
        source_lang: Optional[str] = None,
        target_lang: Optional[str] = None,
        q: str = "",
        scope: Optional[str] = None,
        media_identity: Optional[str] = None,
        enabled_only: bool = False,
        limit: int = 500,
    ) -> list[LexiconEntry]: ...

    def get_entry(self, entry_id: int) -> Optional[LexiconEntry]: ...

    def upsert_entry(
        self,
        *,
        source_lang: str,
        target_lang: str,
        source_term: str,
        subtitle_target: str,
        tts_target: str = "",
        avoid_variants: Sequence[str] = (),
        scope: str = "global",
        domain_tag: str = "",
        media_identity: str = "",
        priority: int = 100,
        enabled: bool = True,
        note: str = "",
        created_from: str = "manual",
    ) -> LexiconEntry: ...

    def update_entry(
        self,
        entry_id: int,
        *,
        source_lang: Optional[str] = None,
        target_lang: Optional[str] = None,
        source_term: Optional[str] = None,
        subtitle_target: Optional[str] = None,
        tts_target: Optional[str] = None,
        avoid_variants: Optional[Sequence[str]] = None,
        scope: Optional[str] = None,
        domain_tag: Optional[str] = None,
        media_identity: Optional[str] = None,
        priority: Optional[int] = None,
        enabled: Optional[bool] = None,
        note: Optional[str] = None,
    ) -> Optional[LexiconEntry]: ...

    def delete_entry(self, entry_id: int) -> bool: ...

    def increment_hits(self, entry_ids: Sequence[int]) -> None: ...

    def record_feedback(
        self,
        *,
        source_lang: str,
        target_lang: str,
        source_term: str,
        source_sentence: str = "",
        before_subtitle: str = "",
        after_subtitle: str = "",
        before_tts: str = "",
        after_tts: str = "",
        translator_model: str = "",
        tts_engine: str = "",
    ) -> LexiconFeedbackEvent: ...

    def list_feedback(self, *, limit: int = 100) -> list[LexiconFeedbackEvent]: ...

    def count_entries(self, *, enabled_only: bool = False) -> int: ...

    def get_analytics_summary(self) -> dict[str, Any]: ...
