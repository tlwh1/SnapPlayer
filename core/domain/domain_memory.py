"""유사 영상 간 도메인 어휘·다의어 지식을 재사용하기 위한 도메인 엔티티 및 저장소 인터페이스."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class DomainKnowledgeRecord:
    """개별 영상 세션에서 검증·정제되어 누적되는 도메인 지식 스냅샷."""

    signature_key: str
    source_lang: str
    target_lang: str
    domain_id: str = ""
    channel_key: str = ""
    title_sample: str = ""
    topic_premise: str = ""
    topic_tokens: tuple[str, ...] = ()
    word_senses: tuple[str, ...] = ()
    glossary_entries: tuple[str, ...] = ()
    hotwords: tuple[str, ...] = ()
    hit_count: int = 1
    updated_at: float = 0.0


@dataclass(frozen=True)
class DomainMemoryMatch:
    """새 영상 시작 시 유사 과거 세션에서 조회된 즉각 예열 컨텍스트."""

    matched_count: int
    similarity: float
    domain_id: str = ""
    topic_premise: str = ""
    word_senses: tuple[str, ...] = ()
    glossary_entries: tuple[str, ...] = ()
    hotwords: tuple[str, ...] = ()
    matched_titles: tuple[str, ...] = ()


class DomainMemoryRepositoryInterface(ABC):
    """도메인 지식 메모리 영속화 추상 인터페이스."""

    @abstractmethod
    def load_candidates(
        self,
        *,
        source_lang: str,
        target_lang: str,
        limit: int = 120,
    ) -> list[DomainKnowledgeRecord]:
        """언어쌍에 해당하는 최근 도메인 지식 후보들을 조회합니다."""

    @abstractmethod
    def upsert(self, record: DomainKnowledgeRecord) -> None:
        """도메인 지식 레코드를 저장하거나 기존 시그니처와 병합 갱신합니다."""

    @abstractmethod
    def clear(self) -> None:
        """저장된 모든 도메인 지식 레코드를 초기화합니다."""
