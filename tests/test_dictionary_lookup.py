"""자막 원문 단어 사전 조회 서비스 및 FastAPI 엔드포인트 테스트."""

from __future__ import annotations

from pathlib import Path
from fastapi.testclient import TestClient
import pytest

from core.infra.dictionary.lookup_service import DictionaryLookupService, detect_script_lang, localize_pos_tag
import server


def test_detect_script_lang() -> None:
    assert detect_script_lang("食べる") == "ja"
    assert detect_script_lang("アニメーション") == "ja"
    assert detect_script_lang("学校", hint="ja") == "ja"
    assert detect_script_lang("学校", hint="zh") == "zh"
    assert detect_script_lang("serendipity") == "en"
    assert detect_script_lang("자막") == "ko"


def test_jisho_lookup_parses_and_caches() -> None:
    calls = 0

    def fake_get(url: str, timeout: float):
        nonlocal calls
        calls += 1
        assert "jisho.org" in url
        return 200, {
            "data": [
                {
                    "is_common": True,
                    "jlpt": ["jlpt-n5"],
                    "japanese": [{"word": "食べる", "reading": "たべる"}],
                    "senses": [
                        {
                            "parts_of_speech": ["Ichidan verb", "Transitive verb"],
                            "english_definitions": ["to eat"],
                        }
                    ],
                }
            ]
        }

    svc = DictionaryLookupService(http_get=fake_get)
    first = svc.lookup("食べる", lang="auto")
    second = svc.lookup("食べる", lang="ja")

    assert calls == 1
    assert first["cached"] is False
    assert second["cached"] is True
    assert first["source"] == "jisho"
    assert first["entries"][0]["word"] == "食べる"
    assert first["entries"][0]["reading"] == "たべる"
    assert first["entries"][0]["is_common"] is True
    assert first["entries"][0]["jlpt"] == ["jlpt-n5"]
    assert first["entries"][0]["senses"][0]["definitions"] == ["to eat"]
    assert any("ja.dict.naver.com" in lnk["url"] for lnk in first["external_links"])


def test_english_lookup_parses_phonetics_and_meanings() -> None:
    def fake_get(url: str, timeout: float):
        assert "dictionaryapi.dev" in url
        return 200, [
            {
                "word": "ephemeral",
                "phonetic": "/ɪˈfɛmərəl/",
                "meanings": [
                    {
                        "partOfSpeech": "adjective",
                        "definitions": [{"definition": "lasting for a very short time."}],
                    }
                ],
            }
        ]

    svc = DictionaryLookupService(http_get=fake_get)
    res = svc.lookup("ephemeral", lang="en")
    assert res["source"] == "freedict"
    assert res["entries"][0]["reading"] == "/ɪˈfɛmərəl/"
    assert res["entries"][0]["senses"][0]["parts_of_speech"] == ["형용사"]
    assert res["entries"][0]["senses"][0]["definitions"] == ["lasting for a very short time."]


def test_offline_fallback_not_cached_and_input_validation() -> None:
    calls = 0

    def flaky_get(url: str, timeout: float):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionError("offline")
        return 200, {"data": [{"japanese": [{"word": "猫", "reading": "ねこ"}], "senses": [{"parts_of_speech": ["Noun"], "english_definitions": ["cat"]}]}]}

    svc = DictionaryLookupService(http_get=flaky_get)
    offline_res = svc.lookup("猫", lang="ja")
    assert offline_res["offline"] is True
    assert offline_res["entries"] == []
    assert offline_res["external_links"]

    recovered = svc.lookup("猫", lang="ja")
    assert recovered["offline"] is False
    assert recovered["entries"][0]["word"] == "猫"
    assert calls == 2

    with pytest.raises(ValueError):
        svc.lookup("   ")
    with pytest.raises(ValueError):
        svc.lookup("a" * 121)


def test_dictionary_api_endpoint_and_ui_popover(monkeypatch) -> None:
    fake_svc = DictionaryLookupService(
        http_get=lambda url, timeout: (
            200,
            {
                "data": [
                    {
                        "japanese": [{"word": "約束", "reading": "やくそく"}],
                        "senses": [{"parts_of_speech": ["Noun"], "english_definitions": ["promise"]}],
                    }
                ]
            },
        )
    )
    monkeypatch.setattr(server, "dictionary_service", fake_svc)

    with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        res = client.get("/api/dictionary/lookup", params={"q": "約束", "lang": "ja"})
        assert res.status_code == 200
        body = res.json()
        assert body["entries"][0]["word"] == "約束"
        assert body["entries"][0]["reading"] == "やくそく"

        bad = client.get("/api/dictionary/lookup", params={"q": "   "})
        assert bad.status_code == 400

        index_res = client.get("/")
        assert index_res.status_code == 200
        assert 'id="dictPopover"' in index_res.text
        assert 'id="dictPopGlossaryKo"' in index_res.text


def test_local_tsv_dictionary_pos_localization_and_user_entry(tmp_path: Path, monkeypatch) -> None:
    assert localize_pos_tag("Ichidan verb") == "1단 동사"
    assert localize_pos_tag("Godan verb with 'u' ending") == "5단 동사"
    assert localize_pos_tag("Noun") == "명사"

    dict_dir = tmp_path / "dictionary"
    svc = DictionaryLookupService(
        local_dict_dir=dict_dir,
        http_get=lambda url, timeout: (_ for _ in ()).throw(ConnectionError("offline")),
    )
    monkeypatch.setattr(server, "dictionary_service", svc)

    with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        save_res = client.post(
            "/api/dictionary/user-entry",
            json={"word": "約束", "meaning_ko": "약속", "reading": "やくそく"},
        )
        assert save_res.status_code == 200
        assert save_res.json()["ok"] is True

        lookup_res = client.get("/api/dictionary/lookup", params={"q": "約束", "lang": "ja"})
        assert lookup_res.status_code == 200
        body = lookup_res.json()
        assert body["offline"] is False
        assert body["entries"][0]["word"] == "約束"
        assert body["entries"][0]["reading"] == "やくそく"
        assert body["entries"][0]["senses"][0]["definitions"] == ["약속"]


def test_korean_dict_wikipedia_fallback_and_tab_ui(tmp_path: Path, monkeypatch) -> None:
    def _fake_primary(url: str, timeout: float):
        # Free Dictionary에서 고유명사 404 반환 시뮬레이션
        return 404, None

    def _fake_aux(url: str, timeout: float):
        if "translate.googleapis.com" in url:
            return 200, [
                [["마터호른", "Matterhorn", None, None]],
                [["noun", ["마터호른"]]],
            ]
        if "ko.wikipedia.org" in url:
            return 200, {
                "type": "standard",
                "title": "마터호른",
                "description": "알프스산맥의 봉우리",
                "extract": "마터호른은 스위스 발레주와 이탈리아 발레다오스타주 국경에 위치한 알프스산맥의 대표적인 산이다.",
            }
        if "en.wikipedia.org" in url:
            return 200, {
                "type": "standard",
                "title": "Matterhorn",
                "description": "Mountain of the Alps",
                "extract": "The Matterhorn is a mountain of the Alps, straddling the main watershed and border between Switzerland and Italy.",
            }
        return 404, None

    svc = DictionaryLookupService(
        local_dict_dir=tmp_path / "empty_dict",
        http_get=_fake_primary,
        aux_http_get=_fake_aux,
    )
    res = svc.lookup("Matterhorn", lang="en")
    assert res["offline"] is False
    assert res["primary_ko"] == "마터호른"
    assert len(res["korean_entries"]) >= 2
    assert any("알프스산맥" in d for ke in res["korean_entries"] for s in ke["senses"] for d in s["definitions"])
    assert len(res["entries"]) == 1
    assert res["entries"][0]["word"] == "Matterhorn"

    monkeypatch.setattr(server, "dictionary_service", svc)
    with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        index_res = client.get("/")
        assert index_res.status_code == 200
        assert 'id="dictLangTabs"' in index_res.text
        assert 'data-dict-tab="ko"' in index_res.text
        assert 'data-dict-tab="native"' in index_res.text
        assert 'id="dictPopEditKoBtn"' in index_res.text

        ui_dir = Path(__file__).resolve().parents[1] / "ui"
        js = "\n".join(
            p.read_text(encoding="utf-8")
            for p in [ui_dir / "app.js", *sorted((ui_dir / "modules").glob("*.js"))]
        )
        assert "renderDictActiveTab" in js
        assert "glossaryInput.value = koreanHint;" in js
        assert "DICT_TAB_STORAGE_KEY" in js


def test_naver_dict_autocomplete_parsing_and_tab_preference(tmp_path: Path) -> None:
    def _naver_aux(url: str, timeout: float):
        if "ac-dict.naver.com/enko" in url:
            return 200, {
                "query": ["making"],
                "items": [
                    [
                        [["making"], [""], ["만들기, 제작, 생산"]],
                        [["Making"], [""], ["M"]],
                        [["makings"], [""], ["재료, 원료"]],
                    ]
                ],
            }
        return 404, None

    svc = DictionaryLookupService(
        local_dict_dir=tmp_path / "empty_dict2",
        http_get=lambda url, timeout: (404, None),
        aux_http_get=_naver_aux,
    )
    res = svc.lookup("making", lang="en")
    assert res["primary_ko"] == "만들기, 제작, 생산"
    assert len(res["korean_entries"]) == 2
    assert res["korean_entries"][0]["word"] == "making"
    assert res["korean_entries"][1]["word"] == "makings"
    # 약어 단일 영문자("M") 잡음은 제외되어야 함
    assert all(ke["senses"][0]["definitions"] != ["M"] for ke in res["korean_entries"])
