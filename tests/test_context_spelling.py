from core.domain.models import AsrSegment, AsrWord
from core.infra.asr.japanese_reference import resolve_sugar, select_sato_references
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

