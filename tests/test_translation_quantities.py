import pytest

from core.domain.models import AsrSegment
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.quality_gate import detect_translation_quality_risks, select_best_translation_candidate
from core.service.translation_helper import translate_chunk_with_cache


@pytest.mark.parametrize(("lang", "source", "translated", "wrong"), [
    ("en", "I'll be here by eight tomorrow.", "내일 아홉 시에 올게.", True),
    ("en", "I'll be here by eight tomorrow.", "내일 여덟 시에 올게.", False),
    ("en", "Come at 8:30 pm.", "오후 8시 반에 와.", False),
    ("en", "Come at 8:30 pm.", "오전 8시 반에 와.", True),
    ("en", "Come at 8:30 pm.", "20시 40분에 와.", True),
    ("en", "Come at 8:30 pm.", "20시 30분에 와.", False),
    ("en", "Wait thirty minutes.", "반 시간 기다려.", False),
    ("en", "Wait half an hour.", "20분 기다려.", True),
    ("en", "Wait 1.5 hours.", "한 시간 반 기다려.", False),
    ("en", "It covers 3 km.", "3,000미터야.", False),
    ("en", "Add 1.5 kilograms.", "150그램 넣어.", True),
    ("en", "Add 1.5 kilograms.", "1.5킬로미터야.", True),
    ("en", "Drop by 3.5 percent.", "3.5퍼센트 줄여.", False),
    ("en", "Drop by 3.5 percent.", "35퍼센트 줄여.", True),
    ("en", "We need twenty-eight people.", "스물여덟 명이 필요해.", False),
    ("en", "We need 2 people.", "세 명이 필요해.", True),
    ("en", "Add 5 grams and 10 grams.", "10그램과 5그램을 넣어.", False),
    ("en", "Give me a second.", "잠깐만.", False),
    ("en", "We walked one hundred twenty meters.", "120미터를 걸었어.", False),
    ("ja", "八時半に出発。", "여덟 시 반에 출발해.", False),
    ("ja", "八時半に出発。", "여덟 시에 출발해.", True),
    ("zh", "再等十分钟。", "20분 더 기다려.", True),
    ("zh", "重八点五公斤。", "8.5킬로그램이야.", False),
    ("zh", "有两个人。", "두 개가 있어.", False),  # ambiguous classifier
])
def test_quantity_risk(lang, source, translated, wrong):
    assert ("quantity_mismatch" in detect_translation_quality_risks(source, translated, source_lang=lang)) == wrong


def test_number_contradiction_enters_selective_review(tmp_path):
    source = "Please wait thirty minutes."
    correct = "삼십 분 기다려 줘."
    wrong = "이십 분 기다려 줘."
    assert select_best_translation_candidate(source, [wrong, correct]) == correct
    calls = []
    class Translator:
        def translate_batch(self, texts, **kwargs):
            return [wrong for _ in texts]
        def refine_batch(self, texts, drafts, **kwargs):
            calls.extend(texts)
            return [correct for _ in texts]
    result = translate_chunk_with_cache(
        [AsrSegment(1, 0.0, 3.0, source, language="en")], Translator(),
        SqliteTranslationCache(tmp_path / "translations.db"), source_lang="en", target_lang="ko",
        model_cache_key="quantities-test", use_cache=False, reflection_pass=False, selective_reflection=True,
        context_before=[],
    )
    assert calls == [source]
    assert result[0].translated_text == correct


def test_cached_numerical_error_rechecked_only_when_review_enabled(tmp_path):
    source = "Meet me by eight tomorrow."
    cache = SqliteTranslationCache(tmp_path / "cached.db")
    rows = [AsrSegment(1, 0, 2, source, language="en")]
    options = dict(source_lang="en", target_lang="ko", model_cache_key="old", use_cache=True, context_before=[])
    class Translator:
        calls = 0
        def translate_batch(self, texts, **kwargs):
            self.calls += 1
            return ["내일 아홉 시에 만나." if self.calls == 1 else "내일 여덟 시에 만나."]
    translator = Translator()
    translate_chunk_with_cache(rows, translator, cache, **options)
    translate_chunk_with_cache(rows, translator, cache, **options)
    assert translator.calls == 1
    result = translate_chunk_with_cache(rows, translator, cache, selective_reflection=True, **options)
    assert translator.calls == 2
    assert "여덟" in result[0].translated_text


def test_shortening_a_dub_must_not_change_its_number(tmp_path):
    source = "Please meet me by eight tomorrow."
    original = "내일 아침에는 늦지 말고 꼭 여덟 시까지 이쪽으로 와 줘."
    class Translator:
        calls = 0
        def translate_batch(self, texts, **kwargs):
            return [original]
        def condense_for_dubbing_batch(self, items, **kwargs):
            self.calls += 1
            return ["내일 아홉 시까지 와 줘."]
    translator = Translator()
    result = translate_chunk_with_cache(
        [AsrSegment(1, 0, 1, source, language="en")], translator, SqliteTranslationCache(tmp_path / "fit.db"),
        source_lang="en", target_lang="ko", model_cache_key="fit", use_cache=False, context_before=[],
        concise_dubbing=True,
    )
    assert translator.calls > 0
    assert result[0].translated_text == original
