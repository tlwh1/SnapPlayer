import json

from core.infra.translation.independent_review import ReviewLine, review_lines, verified_repair
from core.infra.translation.terminology_ko import correct_korean_translation_calques


def test_review_rejects_invented_evidence_and_duplicate_ids():
    lines = [ReviewLine(str(i), "The client restarts the server.", "서버가 클라이언트를 재시작해요.", "en")
             for i in (1, 2, 3)]

    def complete(_system, prompt, **kwargs):
        assert [item["id"] for item in json.loads(prompt)] == [1, 2, 3]
        assert kwargs["temperature"] == 0.0
        correct = {"status": "suspect", "kind": "role", "source_quote": "The client", "target_quote": "서버가"}
        return json.dumps({"reviews": [dict(correct, id=1), dict(correct, id=2, source_quote="the user"),
                                       dict(correct, id=3), dict(correct, id=3)]})

    verdict = review_lines(lines, complete)
    assert [(row.status, row.kind) for row in verdict.values()] == [
        ("suspect", "role"), ("uncertain", "none"), ("unverified", "none"),
    ]
    assert lines[0].translation == "서버가 클라이언트를 재시작해요."
    assert review_lines(lines, lambda *_args, **_kwargs: "bad output")["1"].status == "unverified"


def test_explicit_clock_repair_does_not_change_other_words_or_guess_a_time():
    def repair(source, translation, lang="en"):
        return verified_repair(ReviewLine("case", source, translation, lang))

    assert repair("The desk closes at 4:30 p.m.", "창구는 오전 네 시 반에 문을 닫아요.") == (
        "창구는 오후 네 시 반에 문을 닫아요."
    )
    assert repair("It starts at 12 a.m.", "오후 12시에 시작해요.") == "오전 12시에 시작해요."
    assert repair("It starts at 9 a.m.", "저녁 9시에 시작해요.") == "오전 9시에 시작해요."
    assert repair("It starts at 9 a.m.", "내일 아침 9시에 시작해요.") is None
    assert repair("It starts at 9 a.m.", "9시에 시작해요.") is None
    assert repair("It starts at 9 a.m.", "저녁 8시에 시작해요.") is None
    assert repair("It starts at 9:30 a.m.", "저녁 9시에 시작해요.") is None
    assert repair("It starts at 9 a.m. and ends at 5 p.m.", "저녁 9시에 시작해요.") is None
    assert repair("It starts at 9.", "저녁 9시에 시작해요.") is None
    assert repair("It starts at 9 a.m. NZST.", "UTC 오후 9시에 시작해요.") is None
    assert repair("It starts at 9 a.m.", "현지 시간으로 오후 9시에 시작해요.") is None
    assert repair("明日は朝九時です。", "저녁 9시예요.", "ja") is None
    assert correct_korean_translation_calques("It starts at 9 a.m.", "저녁 9시에 시작해요.") == "오전 9시에 시작해요."
