"""Phase 3 번역 ↔ TTS 폐루프 간결화(condense-dub) 단위·API 테스트."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi.testclient import TestClient

import server as srv
from core.service.translation_helper import condense_dubbing_candidate


class _StubTranslator:
    def __init__(self, output: str, translator_id: str = "llm_local", is_loaded: bool = True) -> None:
        self.output = output
        self.translator_id = translator_id
        self.is_loaded = is_loaded
        self.calls = 0

    def condense_for_dubbing_batch(self, items: list[dict[str, Any]], **_: Any) -> list[str]:
        self.calls += 1
        return [self.output for _ in items]


def test_condense_dubbing_candidate_skips_when_within_budget() -> None:
    tr = _StubTranslator("짧아진 대사.")
    out = condense_dubbing_candidate(
        source_text="I went to the store yesterday afternoon.",
        current_text="어제 오후에 저는 가게에 다녀왔습니다.",
        slot_budget_sec=2.0,
        raw_duration_sec=2.4,  # 1.2x < 1.35x
        translator=tr,
    )
    assert out["accepted"] is False
    assert out["reason"] == "within_budget"
    assert tr.calls == 0


def test_condense_dubbing_candidate_handles_invalid_budget() -> None:
    tr = _StubTranslator("짧은 문장.")
    out = condense_dubbing_candidate(
        source_text="Hello world",
        current_text="안녕하세요 여러분 반갑습니다.",
        slot_budget_sec=0.0,
        raw_duration_sec=3.0,
        translator=tr,
    )
    assert out["accepted"] is False
    assert out["reason"] == "invalid_input"
    assert tr.calls == 0


def test_condense_dubbing_candidate_rejects_quantity_mismatch() -> None:
    tr = _StubTranslator("매일 2시간마다 3알 드세요.")
    out = condense_dubbing_candidate(
        source_text="Take 2 pills every 6 hours with water.",
        current_text="물과 함께 6시간마다 알약 2알을 복용하세요.",
        slot_budget_sec=1.5,
        raw_duration_sec=2.8,
        translator=tr,
    )
    assert out["accepted"] is False
    assert out["reason"] == "quantity_mismatch"
    assert "quantity_mismatch" in out["risks"]


def test_condense_dubbing_candidate_rejects_missing_negation() -> None:
    tr = _StubTranslator("그건 정말 사실이에요.")
    out = condense_dubbing_candidate(
        source_text="That is definitely not true at all in any way.",
        current_text="그것은 어떤 면에서도 전혀 사실이 아닙니다.",
        slot_budget_sec=1.4,
        raw_duration_sec=2.7,
        translator=tr,
    )
    assert out["accepted"] is False
    assert "missing_negation" in out["risks"]


def test_condense_dubbing_candidate_rejects_register_drift() -> None:
    tr = _StubTranslator("지금 바로 시스템 안내 시작해.")
    out = condense_dubbing_candidate(
        source_text="Let us begin the detailed system walkthrough right now.",
        current_text="지금 바로 상세한 시스템 안내를 모두 함께 시작하도록 하겠습니다.",
        slot_budget_sec=1.5,
        raw_duration_sec=2.9,
        translator=tr,
        expected_register="yo",
    )
    assert out["accepted"] is False
    assert "register_mismatch" in out["risks"]


def test_condense_dubbing_candidate_accepts_verified_shorter_text() -> None:
    tr = _StubTranslator("6시간마다 2알씩 드세요.")
    out = condense_dubbing_candidate(
        source_text="Take 2 pills every 6 hours with water.",
        current_text="물과 함께 6시간마다 알약 2알을 꼭 복용해 주세요.",
        slot_budget_sec=1.6,
        raw_duration_sec=3.2,
        translator=tr,
        expected_register="yo",
    )
    assert out["accepted"] is True
    assert out["dub_text"] == "6시간마다 2알씩 드세요."
    assert out["reason"] == "condensed"
    assert tr.calls == 1


@dataclass
class _StubSession:
    generation_id: int
    detected_language: str = "en"

    class _Opts:
        video_path = "https://example.com/watch?v=1"
        translator_backend = "llm_local"
        translator_model = "dummy"

    options = _Opts()

    def _effective_glossary(self) -> str:
        return ""


def test_condense_dub_endpoint_stale_generation_rejected(monkeypatch) -> None:
    sess = _StubSession(generation_id=5)
    monkeypatch.setattr(srv.player_manager, "get_session", lambda sid: sess if sid == "s1" else None)

    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/tts/condense-dub",
        json={
            "source_text": "Take 2 pills every 6 hours.",
            "current_text": "6시간마다 알약 2개를 복용하세요.",
            "slot_budget_sec": 1.5,
            "raw_duration_sec": 2.8,
            "session_id": "s1",
            "generation_id": 4,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] is False
    assert body["reason"] == "stale_generation"
    assert body["generation_id"] == 5


def test_condense_dub_endpoint_skips_unloaded_local_llm(monkeypatch) -> None:
    unloaded = _StubTranslator("짧음", translator_id="llm_local", is_loaded=False)
    monkeypatch.setattr(srv.player_manager, "get_session", lambda _sid: None)
    monkeypatch.setattr(srv.shared_translator_registry, "get_translator", lambda _opts: unloaded)

    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/tts/condense-dub",
        json={
            "source_text": "Take 2 pills every 6 hours.",
            "current_text": "6시간마다 알약 2개를 복용하세요.",
            "slot_budget_sec": 1.5,
            "raw_duration_sec": 2.8,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] is False
    assert body["reason"] == "translator_unavailable"
    assert unloaded.calls == 0


def test_condense_dub_endpoint_accepts_verified_candidate(monkeypatch) -> None:
    sess = _StubSession(generation_id=7)
    tr = _StubTranslator("6시간마다 2알씩 드세요.", translator_id="llm_local", is_loaded=True)
    monkeypatch.setattr(srv.player_manager, "get_session", lambda sid: sess if sid == "s1" else None)
    monkeypatch.setattr(srv.player_manager._translator_registry, "get_translator", lambda _opts: tr)

    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.post(
        "/api/tts/condense-dub",
        json={
            "source_text": "Take 2 pills every 6 hours with water.",
            "current_text": "물과 함께 6시간마다 알약 2알을 꼭 복용해 주세요.",
            "slot_budget_sec": 1.6,
            "raw_duration_sec": 3.2,
            "session_id": "s1",
            "generation_id": 7,
            "expected_register": "yo",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] is True
    assert body["dub_text"] == "6시간마다 2알씩 드세요."
    assert body["generation_id"] == 7
    assert tr.calls == 1
