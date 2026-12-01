from core.domain.models import AsrSegment, AsrWord
from core.infra.asr.japanese_reference import (
    resolve_application,
    resolve_sugar,
    select_application_references,
    select_sato_references,
)
from core.infra.translation.prompt_utils import sanitize_translated_subtitle_text


def test_rieul_particle_keeps_other_consonants_and_quotes():
    assert sanitize_translated_subtitle_text("한 달으로 변했어요. 서울으로부터 집으로.") == "한 달로 변했어요. 서울로부터 집으로."
    assert sanitize_translated_subtitle_text("밖으로, 빛으로도, 책으로만.") == "밖으로, 빛으로도, 책으로만."


def test_sugar_requires_time_context_and_unambiguous_reference():
    text = "なんで佐藤より先に買った"
    seg = AsrSegment(1, 1, 3, text, words=[AsrWord("なんで佐", 1, 2), AsrWord("藤より先に買った", 2, 3)])
    ref = AsrSegment(1, .9, 2.8, text.replace("佐藤", "砂糖"))
    assert resolve_sugar(seg, select_sato_references([ref])) is seg
    ingredient = AsrSegment(0, 0, .8, "みりんと醤油")
    corrected = resolve_sugar(seg, select_sato_references([ingredient, ref]))
    assert corrected.text == ref.text == "".join(w.text for w in corrected.words)
    for refs in ((), (ref, seg), (AsrSegment(2, 4, 5, ref.text),), (AsrSegment(2, 1, 3, "砂糖です"),)):
        assert resolve_sugar(seg, refs) is seg
    name = AsrSegment(1, 1, 3, "なんで佐藤さんより先に買った")
    assert resolve_sugar(name, (ref,)) is name


def test_malformed_sugar_needs_matching_context_even_with_particle_error():
    ref = AsrSegment(1, 1, 4, "砂糖が最後の方です")
    for spelling in ("砂头", "砂頭", "砂東"):
        seg = AsrSegment(1, 1, 4, spelling + "だ最後の方です")
        assert resolve_sugar(seg, (ref,)).text.startswith("砂糖")
        assert resolve_sugar(seg, (AsrSegment(1, 1, 4, "砂糖が最後かな"),)) is seg


def test_japanese_application_requires_an_overlapping_reference_with_matching_words():
    prefix = "面白そうだなと思って"
    segment = AsrSegment(1, 37.6, 41.0, prefix + "オープンしました", language="ja", words=[
        AsrWord(prefix, 37.6, 39.2),
        AsrWord("オー", 39.2, 39.6),
        AsrWord("プンしました", 39.6, 41.0),
    ])
    reference = AsrSegment(2, 36.2, 41.709, "あの" + prefix + "はい応募しましたここで", language="ja")
    corrected = resolve_application(segment, select_application_references([reference]))
    assert corrected.text == prefix + "応募しました"
    assert "".join(w.text for w in corrected.words) == corrected.text
    assert (corrected.words[-1].start_sec, corrected.words[-1].end_sec) == (39.2, 41.0)
    unrelated = AsrSegment(3, 37.7, 41.0, "明日応募しました", language="ja")
    late = AsrSegment(4, 50.0, 55.0, reference.text, language="ja")
    for refs in ((), (reference, segment), (unrelated,), (late,)):
        assert resolve_application(segment, refs) is segment

