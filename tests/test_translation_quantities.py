import pytest

from core.domain.models import AsrSegment
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.clause_projection import project_merged_korean_pair
from core.infra.translation.quality_gate import detect_translation_quality_risks, select_best_translation_candidate
from core.service.translation_helper import translate_chunk_with_cache


@pytest.mark.parametrize(("lang", "source", "translated", "wrong"), [
    ("en", "I'll be here by eight tomorrow.", "내일 아홉 시에 올게.", True),
    ("en", "I'll be here by eight tomorrow.", "내일 여덟 시에 올게.", False),
    ("en", "Come at 8:30 pm.", "오후 8시 반에 와.", False),
    ("en", "Come at 8:30 pm.", "오전 8시 반에 와.", True),
    ("en", "Come at 8:30 pm.", "20시 40분에 와.", True),
    ("en", "Come at 8:30 pm.", "20시 30분에 와.", False),
    ("en", "We'll run it daily,9 a.m.", "매일 아침 9시에 실행해요.", False),
    ("en", "And 7 p.m., twice daily.", "그리고 저녁 일곱 시에, 하루 두 번이요.", False),
    ("en", "And 7 p.m., twice daily.", "그리고 아침 일곱 시에, 하루 두 번이요.", True),
    ("en", "It starts at 12 a.m.", "밤 12시에 시작해요.", False),
    ("en", "Wait thirty minutes.", "반 시간 기다려.", False),
    ("en", "Wait half an hour.", "20분 기다려.", True),
    ("en", "Wait 1.5 hours.", "한 시간 반 기다려.", False),
    ("en", "It took over three grueling years to accomplish.", "3분 넘게 걸렸어.", True),
    ("en", "It took over three grueling years to accomplish.", "꼬박 3년 넘게 걸렸어.", False),
    ("en", "It lasted one year.", "12개월 동안 이어졌어.", False),
    ("en", "My daughter is three years old.", "우리 딸은 세 살이야.", False),
    ("en", "It covers 3 km.", "3,000미터야.", False),
    ("en", "Add 1.5 kilograms.", "150그램 넣어.", True),
    ("en", "Add 1.5 kilograms.", "1.5킬로미터야.", True),
    ("en", "Drop by 3.5 percent.", "3.5퍼센트 줄여.", False),
    ("en", "Drop by 3.5 percent.", "35퍼센트 줄여.", True),
    ("en", "We need twenty-eight people.", "스물여덟 명이 필요해.", False),
    ("en", "We need 2 people.", "세 명이 필요해.", True),
    ("en", "We had one person, less than one percent.", "한 분으로, 1퍼센트도 안 됐어요.", False),
    ("en", "We had one person, less than one percent.", "두 분으로, 1퍼센트도 안 됐어요.", True),
    ("en", "Two people waited five minutes.", "두 분이 오 분 기다렸어요.", False),
    ("en", "It takes seventeen clicks to join the 401(k) plan.", "401(k)에 가입하려면 열일곱 번 클릭해야 해요.", False),
    ("en", "It takes seventeen clicks to join the 401(k) plan.", "도저히 할 엄두도 못 내는 거예요.", True),
    ("en", "Join the 403(b) plan after two clicks.", "두 번 누르면 457(b)에 가입할 수 있어요.", True),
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


def test_dangling_duration_takes_priority_over_generic_clause_pairing(tmp_path):
    cues = [
        AsrSegment(1, 0, 2.6, "I knew from the beginning this would be an ambitious plan.", speaker="S1", language="en"),
        AsrSegment(2, 2.6, 5.3, "What I didn't know is this would take over three", speaker="S1", language="en"),
        AsrSegment(3, 5.32, 7.28, "grueling years to accomplish,", speaker="S1", language="en"),
    ]
    quantity = f"{cues[1].text} {cues[2].text}"
    calls = []

    class Translator:
        def translate_batch(self, texts, **kwargs):
            calls.append(list(texts))
            return ["처음부터 쉽지 않을 줄은 알았어." if text == cues[0].text
                    else "몰랐던 건, 꼬박 3년 넘게 걸린다는 거였어." for text in texts]

    cache = SqliteTranslationCache(tmp_path / "cache.db")
    for _ in range(2):
        output = translate_chunk_with_cache(
            cues, Translator(), cache, source_lang="en", target_lang="ko", model_cache_key="quantity_pair",
            use_cache=True, context_before=[], merge_clause_pairs=True,
        )
        assert "3년" in " ".join(cue.translated_text for cue in output[1:])
    assert calls == [[cues[0].text, quantity]]


@pytest.mark.parametrize("modifier_and_noun", ["고된 노력을", "지긋지긋한 고생을"])
def test_korean_split_keeps_an_adnominal_with_its_noun(modifier_and_noun):
    phrase = f"내가 몰랐던 건, 이걸 해내려면 3년 넘게 {modifier_and_noun} 해야 한다는 거였어."
    left, right = project_merged_korean_pair(phrase, ratio_a=0.65)
    assert f"{left} {right}" == phrase
    assert modifier_and_noun in left or modifier_and_noun in right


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
