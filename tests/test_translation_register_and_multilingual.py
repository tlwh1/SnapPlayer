"""한국어 말투 일관성 · 다국어 파이프라인 · llama.cpp/로컬 LLM 번역 어댑터 테스트."""

from __future__ import annotations

# ══════════════════════════════════════════════════════════════════════════════
# [test_register_consistency.py]
# ══════════════════════════════════════════════════════════════════════════════

from core.domain.models import AsrSegment
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.prompt_utils import build_json_translation_messages
from core.infra.translation.register_consistency import (
    SpeakerRegisterTracker,
    convert_korean_register,
    detect_korean_register,
    format_bilingual_context_entry,
)
from core.service.translation_helper import translate_chunk_with_cache


def test_auto_style_uses_presentation_evidence_with_fast_speech() -> None:
    from core.infra.translation.register_policy import decide_auto_register_from_media

    rows = [AsrSegment(1, 0, 2, "Our team collected this data over several years."),
            AsrSegment(2, 2, 3, "Thank you very much."),
            AsrSegment(3, 3, 6, "(Applause)")]
    assert decide_auto_register_from_media(rows, source_lang="en").register == "polite"
    assert decide_auto_register_from_media(rows[:1] * 2, media_title="How (and when) to harvest").register == "polite"
    assert decide_auto_register_from_media(rows[:1] * 2, media_title="Our weekend vlog").register == "casual"
    ja = [AsrSegment(i, i, i + 1, "本当にこれはとても便利です。") for i in range(4)]
    assert decide_auto_register_from_media(ja, source_lang="ja").register == "polite"


def test_spoken_register_at_comma_and_reliable_formal_endings() -> None:
    assert convert_korean_register("오른쪽에서 보면요,", "casual") == "오른쪽에서 보면,"
    assert convert_korean_register("이런 식으로요.", "casual") == "이런 식으로."
    assert convert_korean_register("개요,", "casual") == "개요,"
    assert convert_korean_register("그들이 말하길요.", "polite") == "그들이 말하길,"
    tracker = SpeakerRegisterTracker(preferred_register="polite")
    assert tracker.resolve_batch_targets(["", ""], ["And then", "And then?"],
                                         ["그리고 나서요.", "그리고 나서요?"],
                                         source_lang="en") == ["그러고 나서,", "그리고 나서요?"]
    for src, expected in [("확인했습니다.", "확인했어요."), ("이런 뜻입니다.", "이런 뜻이에요."),
                          ("그게 이유입니다.", "그게 이유예요."), ("작게 보입니다.", "작게 보입니다.")]:
        assert convert_korean_register(src, "polite", harmonize_formal=True) == expected


def test_detect_and_convert_korean_register_preserves_nouns_and_fragments() -> None:
    assert detect_korean_register("오늘 아침 멋졌어.") == "casual"
    assert detect_korean_register("여기서 워크숍 첫 아침이에요.") == "polite"
    assert detect_korean_register("진짜 대박이었어.") == "casual"
    assert detect_korean_register("엄청 멋진 하늘이야.") == "casual"
    # 명사 종결/조사·전치사형 연결어/미완성 줄임표/무대 태그는 중립(None)으로 보존해야 함
    assert detect_korean_register("카메라.") is None
    assert detect_korean_register("이유.") is None
    assert detect_korean_register("어떤 구도와") is None
    assert detect_korean_register("그러기 위해") is None
    assert detect_korean_register("만약에...") is None
    assert detect_korean_register("[음악]") is None
    assert format_bilingual_context_entry("[music]", "[음악]", "S1") == ""

    # 확장된 해요체 탐지 및 반말 변환(게요/인데요/려요/져요/고요)
    assert detect_korean_register("보여드릴게요.") == "polite"
    assert detect_korean_register("정말 멋진 아침인데요!") == "polite"
    assert detect_korean_register("반짝거려요.") == "polite"
    assert detect_korean_register("정말 멋져요.") == "polite"
    assert detect_korean_register("그 안개 덕도 봤고요.") == "polite"
    assert convert_korean_register("보여드릴게요.", "casual") == "보여줄게."
    assert convert_korean_register("정말 멋진 아침인데요!", "casual") == "정말 멋진 아침인데!"
    assert convert_korean_register("그 안개 덕도 봤고요.", "casual") == "그 안개 덕도 봤고."

    assert convert_korean_register("오늘 아침 멋졌어.", "polite") == "오늘 아침 멋졌어요."
    assert convert_korean_register("엄청 멋진 하늘이야.", "polite") == "엄청 멋진 하늘이에요."
    assert convert_korean_register("진짜 대박이었어.", "polite") == "진짜 대박이었어요."
    assert convert_korean_register("카메라.", "polite") == "카메라."
    assert convert_korean_register("필요.", "casual") == "필요."

    # 반말 락일 때는 반대로 해요체를 반말로 자연 변환
    assert convert_korean_register("여기서 워크숍 첫 아침이에요.", "casual") == "여기서 워크숍 첫 아침이야."
    assert convert_korean_register("아름다운 블레드 호수에 왔어요.", "casual") == "아름다운 블레드 호수에 왔어."
    assert convert_korean_register("호수 안개가 섬 교회랑 배경을 나눠줘요.", "casual") == "호수 안개가 섬 교회랑 배경을 나눠줘."


def test_speaker_register_tracker_locks_both_polite_and_casual_monologues() -> None:
    # 시나리오 1: 실제 Lake Bled 브이로그처럼 한 화자가 해요체 우세 속에서 반말이 섞인 경우 -> 해요체로 통일
    tracker_polite = SpeakerRegisterTracker()
    batch1 = tracker_polite.resolve_batch_targets(
        ["화자 1"] * 5,
        [
            "So, what a morning.",
            "First morning we've had here on the workshop.",
            "We are here at the beautiful Lake Bled,",
            "and we've probably had the best morning we've ever had here.",
            "Beautiful fog along the lake here to create this beautiful separation.",
        ],
        [
            "오늘 아침 멋졌어.",
            "여기서 워크숍 첫 아침이에요.",
            "아름다운 블레드 호수에 왔어요.",
            "지금까지 최고로 좋은 아침이에요.",
            "호수 안개가 섬 교회랑 배경을 나눠줘요.",
        ],
        source_lang="en",
    )
    assert batch1[0] == "오늘 아침 멋졌어요."
    assert all(detect_korean_register(x) == "polite" for x in batch1)
    assert tracker_polite.locked.get("화자 1") == "polite"

    batch2 = tracker_polite.resolve_batch_targets(
        ["화자 1"] * 3,
        ["And then we've had like the most", "epic sky.", "Like super beautiful deep red colors just blowing up."],
        ["진짜 대박이었어.", "엄청 멋진 하늘이야.", "진짜 예쁜 빨간색이 대박이었어."],
        source_lang="en",
    )
    assert batch2 == [
        "진짜 대박이었어요.",
        "엄청 멋진 하늘이에요.",
        "진짜 예쁜 빨간색이 대박이었어요.",
    ]

    # 시나리오 2: 처음부터 혼잣말 반말이 일관된 경우 -> 반말 락이 걸리고 뒤의 실수 존댓말을 반말로 교정
    tracker_casual = SpeakerRegisterTracker()
    c_batch1 = tracker_casual.resolve_batch_targets(
        ["화자 1"] * 3,
        ["Whoa, look at that.", "I totally missed it.", "This is wild."],
        ["와 저거 봐.", "완전 놓쳤어.", "진짜 대박이야."],
        source_lang="en",
    )
    assert c_batch1 == ["와 저거 봐.", "완전 놓쳤어.", "진짜 대박이야."]
    assert tracker_casual.locked.get("화자 1") == "casual"

    c_batch2 = tracker_casual.resolve_batch_targets(
        ["화자 1"],
        ["It feels amazing here."],
        ["여긴 기분이 정말 좋아요."],
        source_lang="en",
    )
    assert c_batch2 == ["여긴 기분이 정말 좋아."]


def test_japanese_explicit_source_register_is_respected_and_prompts_receive_hints(tmp_path) -> None:
    cache = SqliteTranslationCache(tmp_path / "reg_cache.db")
    tracker = SpeakerRegisterTracker()
    seen_hints: list[list[dict]] = []
    seen_ctx: list[list[str]] = []

    class CaptureTranslator:
        def translate_batch(self, texts, *, context_before=None, line_hints=None, **kwargs):
            seen_ctx.append(list(context_before or []))
            seen_hints.append(list(line_hints or []))
            if len(texts) == 3:
                return ["오늘 아침 최고네.", "정말 좋았어요.", "완전 대박이었어."]
            return ["그건 정말 좋네요."]

    segs1 = [
        AsrSegment(1, 0.0, 2.0, "今朝最高だね。", language="ja", speaker="S1"),
        # 일본어 원문이 명확히 정중체(です)이므로 반말 락에서도 원문 존대 존중
        AsrSegment(2, 2.2, 4.0, "本当によかったです。", language="ja", speaker="S1"),
        AsrSegment(3, 4.2, 6.0, "マジでヤバいじゃん。", language="ja", speaker="S1"),
    ]
    out1 = translate_chunk_with_cache(
        segs1,
        CaptureTranslator(),
        cache,
        source_lang="ja",
        target_lang="ko",
        model_cache_key="reg-test",
        use_cache=False,
        context_before=[],
        register_tracker=tracker,
    )
    assert [s.translated_text for s in out1] == ["오늘 아침 최고네.", "정말 좋았어요.", "완전 대박이었어."]
    assert tracker.get_register_hint("S1") == "casual"

    bilingual_ctx = [format_bilingual_context_entry(s.source_text, s.translated_text, s.speaker) for s in out1]
    segs2 = [AsrSegment(4, 6.5, 8.5, "これすごくいい。", language="ja", speaker="S1")]
    out2 = translate_chunk_with_cache(
        segs2,
        CaptureTranslator(),
        cache,
        source_lang="ja",
        target_lang="ko",
        model_cache_key="reg-test",
        use_cache=False,
        context_before=bilingual_ctx,
        register_tracker=tracker,
    )
    assert seen_hints[-1][0]["register"] == "casual"
    assert out2[0].translated_text == "그건 정말 좋네."

    msgs = build_json_translation_messages(
        [segs2[0].text],
        src_name="Japanese",
        tgt_name="Korean",
        context_before=bilingual_ctx,
        line_hints=seen_hints[-1],
    )
    assert "=> 오늘 아침 최고네." in msgs[1]["content"]
    assert "Register: casual" in msgs[1]["content"]


def test_neutral_tie_defaults_to_casual_banmal_and_reflection_preserves_nuance() -> None:
    from core.infra.translation.prompt_utils import build_json_reflection_messages

    tracker = SpeakerRegisterTracker()
    # 동률(존대 1, 반말 1)이거나 중립 문장일 때 기본 어조는 자연스러운 반말(casual)로 통일
    tie_out = tracker.resolve_batch_targets(
        ["화자 1", "화자 1"],
        ["Every now and then, everything aligns,", "unforgettable moments every photographer dreams of."],
        ["가끔 모든 게 딱 맞아요.", "잊을 수 없는 순간을 꿈꿨어."],
        source_lang="en",
    )
    assert all(detect_korean_register(x) == "casual" for x in tie_out)

    ref_msgs = build_json_reflection_messages(
        ["towards the mountains that getting lit by the morning light, the sunrise."],
        ["산들이 보여요."],
        src_name="English",
        tgt_name="Korean",
    )
    assert "omitted any nuance" in ref_msgs[0]["content"]
    assert "반말" in ref_msgs[0]["content"]


def test_extended_casual_endings_and_preferred_register_override() -> None:
    assert detect_korean_register("보기 싫어.") == "casual"
    assert detect_korean_register("이건 VND야.") == "casual"
    assert detect_korean_register("프로 라인업 중 하나야.") == "casual"
    assert detect_korean_register("전용 케이블이 필요해.") == "casual"
    assert detect_korean_register("안 쓰고 싶지 않아.") == "casual"
    assert detect_korean_register("4P를 받게 됐지.") == "casual"

    assert convert_korean_register("보기 싫어.", "polite") == "보기 싫어요."
    assert convert_korean_register("이건 VND야.", "polite") == "이건 VND예요."
    assert convert_korean_register("프로 라인업 중 하나야.", "polite") == "프로 라인업 중 하나예요."
    assert convert_korean_register("전용 케이블이 필요해.", "polite") == "전용 케이블이 필요해요."
    assert convert_korean_register("안 쓰고 싶지 않아.", "polite") == "안 쓰고 싶지 않아요."
    assert convert_korean_register("4P를 받게 됐지.", "polite") == "4P를 받게 됐죠."
    assert convert_korean_register("정말 편하네.", "polite") == "정말 편하네요."
    assert convert_korean_register("백만 가지야.", "polite") == "백만 가지예요."
    assert convert_korean_register("유용하더라고.", "polite") == "유용하더라고요."
    # 명사 '이해.', '광야.'는 오탐 변환하지 않아야 함
    assert convert_korean_register("이해.", "polite") == "이해."
    assert convert_korean_register("광야.", "polite") == "광야."

    # preferred_register='polite' 지정 시 초반 문장이 반말이어도 해요체로 통일
    tracker = SpeakerRegisterTracker(preferred_register="polite")
    out = tracker.resolve_batch_targets(
        ["화자 1", "화자 1", "화자 1", "화자 1", "화자 1"],
        [
            "I think it's good.",
            "I need a cable.",
            "Order your photos as you wish.",
            "I'll give it a try.",
            "Be deliberate about it.",
        ],
        [
            "좋은 것 같아.",
            "케이블이 필요해.",
            "원하는 대로 순서를 정하면 돼.",
            "한번 해볼까 해.",
            "그것에 대해 신중해야 합니다.",
        ],
        source_lang="en",
    )
    assert out == [
        "좋은 것 같아요.",
        "케이블이 필요해요.",
        "원하는 대로 순서를 정하면 돼요.",
        "한번 해볼까 해요.",
        "그것에 대해 신중해야 해요.",
    ]
    assert tracker.get_register_hint("화자 1") == "polite"


def test_narrative_da_endings_convert_to_conversational_casual_and_polite() -> None:
    # 반말 고정 시 서술체('~았다/~렸다/~힘들다/~안타깝다')를 구어체 반말('~었어/~워')로 일관화
    assert convert_korean_register("코르티솔 수치가 치솟았다.", "casual") == "코르티솔 수치가 치솟았어."
    assert convert_korean_register("문 밖으로 뛰쳐나가 울음을 터뜨렸다.", "casual") == "문 밖으로 뛰쳐나가 울음을 터뜨렸어."
    assert convert_korean_register("예전에 누구였는지와 관련이 있었다.", "casual") == "예전에 누구였는지와 관련이 있었어."
    assert convert_korean_register("상위 계층으로 올라가는 건 정말 힘들다.", "casual") == "상위 계층으로 올라가는 건 정말 힘들어."
    assert convert_korean_register("안타깝다.", "casual") == "안타까워."
    # 명사 '캐나다.' 등은 건드리지 않음
    assert convert_korean_register("캐나다.", "casual") == "캐나다."

    # 해요체 변환 시에도 ㅆ 과거 어간('터뜨렸다')을 빠뜨리지 않고 '~어요'로 변환
    assert convert_korean_register("울음을 터뜨렸다.", "polite") == "울음을 터뜨렸어요."
    assert convert_korean_register("코르티솔 수치가 치솟았다.", "polite") == "코르티솔 수치가 치솟았어요."


def test_multiline_and_multi_clause_casual_register_consistency() -> None:
    # 실제 Index-Translate-9B 자막에서 관찰된 줄바꿈·다문장·단독 2음절·보조사 '-요' 이탈 교정 검증
    assert (
        convert_korean_register(
            "그러니까 완벽하게 채도가 높은 색\n하나만 고르는 건 사실 엄청 어려워요.",
            "casual",
        )
        == "그러니까 완벽하게 채도가 높은 색\n하나만 고르는 건 사실 엄청 어려워."
    )
    assert (
        convert_korean_register(
            "여기선 정의가 꽤 명확하죠.\n차가운 색은 파란색 쪽으로 기울고.",
            "casual",
        )
        == "여기선 정의가 꽤 명확하지.\n차가운 색은 파란색 쪽으로 기울고."
    )
    assert (
        convert_korean_register(
            "따뜻한 색은 주황색 쪽으로 기울죠. 이건\n사진에서 정말 중요하게 알아야 하는 부분이야.",
            "casual",
        )
        == "따뜻한 색은 주황색 쪽으로 기울지. 이건\n사진에서 정말 중요하게 알아야 하는 부분이야."
    )
    assert (
        convert_korean_register(
            "구도에요. 이렇게 생각해보세요. 빛이\n없으면 다양한 형태를 볼 수도 없잖아.",
            "casual",
        )
        == "구도야. 이렇게 생각해봐. 빛이\n없으면 다양한 형태를 볼 수도 없잖아."
    )
    assert convert_korean_register("색은 객관적인 걸까요,\n아니면 주관적인 걸까요?", "casual") == "색은 객관적인 걸까,\n아니면 주관적인 걸까?"
    assert convert_korean_register("사진에서 화이트 밸런스는\n색 편향을 바로잡아 줘요.", "casual") == "사진에서 화이트 밸런스는\n색 편향을 바로잡아 줘."
    assert convert_korean_register("그리고 전체적인 이미지를 더 자연스러워\n보이게 하는 도구이기도 해요.", "casual") == "그리고 전체적인 이미지를 더 자연스러워\n보이게 하는 도구이기도 해."
    assert convert_korean_register("2017년에 이 사진을 찍었을 때요.", "casual") == "2017년에 이 사진을 찍었을 때."
    assert convert_korean_register("80/20 분포 같은 거요.", "casual") == "80/20 분포 같은 거야."
    assert detect_korean_register("여기선 정의가 꽤 명확하죠.\n차가운 색은 파란색 쪽으로 기울고.") == "polite"


def test_casual_pronouns_honorific_si_and_future_spelling_normalization() -> None:
    from core.infra.translation.prompt_utils import sanitize_translated_subtitle_text

    # 사용자 보고 사례: 반말 속 '저랑' / '보실 수 있을꺼야' 자연 교정
    assert (
        convert_korean_register("저랑 같이 멋진 색감을 보실 수 있을꺼야.", "casual")
        == "나랑 같이 멋진 색감을 볼 수 있을 거야."
    )
    assert (
        convert_korean_register("제가 찍은 사진으로 직접 확인하실 수 있을꺼야!", "casual")
        == "내가 찍은 사진으로 직접 확인할 수 있을 거야!"
    )
    assert (
        convert_korean_register("제 생각에는 저도 같이 찾으실 수 있을꺼야.", "casual")
        == "내 생각에는 나도 같이 찾을 수 있을 거야."
    )
    assert (
        convert_korean_register("지금 보고 계신 화면에서 클릭하시면 잘 보셨어.", "casual")
        == "지금 보고 있는 화면에서 클릭하면 잘 봤어."
    )
    assert convert_korean_register("저희가 만든 툴을 쓰실 때 편해.", "casual") == "우리가 만든 툴을 쓸 때 편해."

    # 정상 명사·부사('저녁', '시간', '시작', '제대로', '제일', '내 꺼야') 오탐 방지
    assert (
        convert_korean_register("저녁 시간 시작할 때 제일 먼저 제대로 봐. 내 꺼야.", "casual")
        == "저녁 시간 시작할 때 제일 먼저 제대로 봐. 내 꺼야."
    )

    # 존댓말 모드에서는 1인칭 겸양/높임 '-시-'를 유지하되 '-ㄹ꺼예요' 오탈자만 교정
    assert (
        convert_korean_register("저랑 같이 보실 수 있을꺼예요.", "polite")
        == "저랑 같이 보실 수 있을 거예요."
    )
    assert sanitize_translated_subtitle_text("곧 다시 만날 수 있을꺼야.") == "곧 다시 만날 수 있을 거야."
    assert sanitize_translated_subtitle_text("곧 다시 만날 수 있을꺼에요.") == "곧 다시 만날 수 있을 거예요."

    # 사용자 보고 사례(2인칭 '당신' -> '네가/네/너/너희', '마음에 드신다면' 등 잔여 '-시-', '것들요/은요')
    assert (
        convert_korean_register(
            "어쩌면 당신이 정말 찍고 싶어서 영감을 받은 곳을 방문하고 있을 수도 있고.",
            "casual",
        )
        == "어쩌면 네가 정말 찍고 싶어서 영감을 받은 곳을 방문하고 있을 수도 있고."
    )
    assert (
        convert_korean_register(
            "당신의 대담한 아이디어를 믿고 당신에게 맞는 스타일을 찾아봐.",
            "casual",
        )
        == "네 대담한 아이디어를 믿고 너한테 맞는 스타일을 찾아봐."
    )
    assert (
        convert_korean_register(
            "당신들이 함께 찍는다면 당신 것보다 훨씬 나을 거야.",
            "casual",
        )
        == "너희가 함께 찍는다면 네 것보다 훨씬 나을 거야."
    )
    assert (
        convert_korean_register(
            "내 사진 스타일이나 접근 방식이 마음에 드신다면, 워크숍에 함께해 보는 건 어때?",
            "casual",
        )
        == "내 사진 스타일이나 접근 방식이 마음에 든다면, 워크숍에 함께해 보는 건 어때?"
    )
    assert (
        convert_korean_register(
            "여기 색상 선택기에서 보시는 것처럼 즐거우셨다면 정말 좋겠어.",
            "casual",
        )
        == "여기 색상 선택기에서 보는 것처럼 즐거웠다면 정말 좋겠어."
    )
    assert (
        convert_korean_register("특히 제가 주목받고 싶지 않은 것들요.", "casual")
        == "특히 내가 주목받고 싶지 않은 것들."
    )
    assert (
        convert_korean_register("제가 몇 년 동안 배운 큰 사실은요, 제게도 도움이 됐어.", "casual")
        == "내가 몇 년 동안 배운 큰 사실은, 내게도 도움이 됐어."
    )
    # 최근 자막 검수 보고 사례: '제 새로운/제 전체/보여드릴게/안내해 드릴게/기뻐요/저 진짜/사진작가분들께/얻어가셨으면'
    assert (
        convert_korean_register(
            "여러분, 제 새로운 전체 워크플로우 과정인 '아이슬란드 고원'을 발표하게 돼서 기뻐요.",
            "casual",
        )
        == "여러분, 내 새로운 전체 워크플로우 과정인 '아이슬란드 고원'을 발표하게 돼서 기뻐."
    )
    assert (
        convert_korean_register(
            "다양한 기법을 활용해서 제 전체 과정을 안내해 드릴게.",
            "casual",
        )
        == "다양한 기법을 활용해서 내 전체 과정을 안내해 줄게."
    )
    assert (
        convert_korean_register(
            "마스크들을 미리 만드는 방법을 보여드릴게.",
            "casual",
        )
        == "마스크들을 미리 만드는 방법을 보여줄게."
    )
    assert (
        convert_korean_register(
            "내 사진 편집 과정을 보여드리는 것 외에도, 말했듯이 저 진짜 신나는데.",
            "casual",
        )
        == "내 사진 편집 과정을 보여주는 것 외에도, 말했듯이 나 진짜 신나는데."
    )
    assert (
        convert_korean_register(
            "모든 수준의 사진작가분들께. 이 강의에서 많은 걸 얻어가셨으면 좋겠어.",
            "casual",
        )
        == "모든 수준의 사진작가들한테. 이 강의에서 많은 걸 얻어갔으면 좋겠어."
    )
    assert (
        convert_korean_register(
            "제 이름은 마스 피터 아이버슨이야. 제 친구랑 제 마이크도 소개할게.",
            "casual",
        )
        == "내 이름은 마스 피터 아이버슨이야. 내 친구랑 내 마이크도 소개할게."
    )
    # 지시관형사 '저 + 명사'는 '나'로 오탐 치환되지 않아야 함
    assert convert_korean_register("저 사진이랑 저 산 정말 멋지다.", "casual") == "저 사진이랑 저 산 정말 멋지다."
    assert convert_korean_register("저 사진이랑 저 산 정말 예뻐요.", "casual") == "저 사진이랑 저 산 정말 예뻐."
    # 존댓말 모드에서는 '당신', '드신다면', '보시는', '보여드릴게요' 등 정중 표현을 그대로 유지
    assert (
        convert_korean_register(
            "당신의 아이디어가 마음에 드신다면 함께 보시는 걸 추천해요. 바로 보여드릴게요.",
            "polite",
        )
        == "당신의 아이디어가 마음에 드신다면 함께 보시는 걸 추천해요. 바로 보여드릴게요."
    )

    # 프롬프트에 반말 1인칭·2인칭('네가/네')·높임 생략·맞춤법 가이드 포함 검증
    msgs = build_json_translation_messages(
        ["You'll be able to see it with me."],
        src_name="English",
        tgt_name="Korean",
        line_hints=[{"register": "casual"}],
    )
    assert "나/내가/나랑" in msgs[0]["content"]
    assert "네가/네/너" in msgs[0]["content"]
    assert "볼 수 있을 거야" in msgs[0]["content"]
    assert "저/제가/~시-" in msgs[1]["content"]
    assert "당신" in msgs[1]["content"]


def test_register_policy_calm_tutorial_chooses_polite_and_locks_session() -> None:
    from core.infra.translation.register_policy import decide_auto_register_from_media

    # 차분하고 느린 발화(~95 WPM, 여백 ~42%) + 튜토리얼/안내 화행 -> 해요체 + 세션 전체 100% 고정
    ref_segs = [
        AsrSegment(1, 0.0, 4.0, "Welcome back to this tutorial.", language="en"),
        AsrSegment(2, 6.8, 11.2, "Today I will explain step one clearly.", language="en"),
        AsrSegment(3, 14.5, 19.0, "As you can see, the shadow stays soft.", language="en"),
        AsrSegment(4, 22.0, 26.5, "Keep in mind that light angle matters.", language="en"),
        AsrSegment(5, 30.0, 34.0, "Thank you for watching this guide.", language="en"),
    ]
    decision = decide_auto_register_from_media(
        ref_segs,
        source_lang="en",
        media_title="Cinematic Lighting Tutorial for Beginners",
        sample_source="reference_subtitles",
    )
    assert decision.register == "polite"
    assert decision.lock_session is True
    assert decision.polite_score > decision.casual_score
    assert "해요체" in decision.reason

    tracker = SpeakerRegisterTracker(preferred_register="auto")
    tracker.apply_auto_decision(decision)
    assert tracker.snapshot_hints().get("_default") == "polite"

    # 번역기가 중간에 반말을 섞어도 세션 전체 100% 해요체 일관 유지 (혼용 0건)
    out = tracker.resolve_batch_targets(
        ["", "", ""],
        ["Welcome back.", "Look at this.", "It is very soft."],
        ["다시 돌아왔어.", "이걸 봐.", "정말 부드러워요."],
        source_lang="en",
    )
    assert all(detect_korean_register(x) == "polite" for x in out)


def test_ted_ed_channel_sets_polite_education_register() -> None:
    from core.infra.translation.register_policy import decide_auto_register_from_media

    decision = decide_auto_register_from_media(
        [], source_lang="en", media_title="The benefits of a bilingual brain",
        media_context="TED-Ed | The benefits of a bilingual brain",
    )
    assert decision.register == "polite"


def test_casual_second_person_replacement_preserves_particles() -> None:
    assert convert_korean_register("당신은 여기에 오세요.", "casual") == "너는 여기에 와."
    assert convert_korean_register("우리는 당신을 기다렸어요.", "casual") == "우리는 너를 기다렸어."
    assert convert_korean_register("당신들은 알고 있었어요.", "casual") == "너희는 알고 있었어."
    assert convert_korean_register("당신들을 기다리고 있었어요.", "casual") == "너희를 기다리고 있었어."


def test_casual_dasipi_removes_honorifics_and_corrects_spelling() -> None:
    text = "보시다시피, 아시다싶이, 방분하셨다싶이, 보셨다시피, 확인하시다 싶이, 다시 해봤다싶이 그래."
    assert convert_korean_register(text, "casual") == (
        "보다시피, 알다시피, 방문했듯이, 봤듯이, 확인하다시피, 다시 해봤듯이 그래."
    )
    assert convert_korean_register("마시다시피 했어.", "casual") == "마시다시피 했어."
    assert convert_korean_register("보시다시피 오늘 날씨가 좋네요.", "polite") == "보시다시피 오늘 날씨가 좋네요."


def test_casual_address_tracks_singular_and_explicit_groups() -> None:
    tracker = SpeakerRegisterTracker(preferred_register="casual")
    result = tracker.resolve_batch_targets(
        ["S1"] * 5,
        ["You can use it in your toolkit.", "Hi guys, welcome!", "Some of you do that.", "You can all try.", "The tool is ready."],
        ["여러분이 여러분의 툴킷에 넣으면 돼.", "안녕, 여러분! 채널에 오신 걸 환영해.",
         "여러분 중에는 그렇게 하는 사람도 있어.", "여러분이 해 봐.", "여러분이라는 말도 써."],
    )
    assert result == [
        "네가 네 툴킷에 넣으면 돼.", "다들 안녕! 채널에 온 걸 환영해.",
        "너희 중에는 그렇게 하는 사람도 있어.", "너희가 해 봐.", "여러분이라는 말도 써.",
    ]
    assert convert_korean_register(
        "여러분을 기다렸어.", "casual", source_text="君を待ってた。", source_lang="ja",
    ) == "너를 기다렸어."


def test_casual_saved_subtitles_are_cleaned_on_restore_without_overwriting_edits() -> None:
    from dataclasses import replace
    from types import SimpleNamespace

    from core.domain.models import SavedSessionState, SubtitleSegment
    from core.service.live.state_persistence import LiveStatePersistence

    segment = SubtitleSegment(3, 1, 4, "As you can see, your photo is darker.",
                              "보시다시피, 여러분의 사진이 더 어두워.", source_lang="auto")
    saved = SavedSessionState("", "", 4, 0, "en", "auto", "ko", [(0, 4)], [segment], True)
    persistence = LiveStatePersistence(SimpleNamespace(options=SimpleNamespace(preferred_register="casual")))
    assert persistence.segments_for_restore(saved) == [
        replace(segment, translated_text="보다시피, 네 사진이 더 어두워.")
    ]
    assert persistence.segments_for_restore(replace(saved, has_user_edits=True)) == [segment]

    formal = replace(segment, index=4, translated_text="사진의 예시입니다.")
    partly_edited = replace(saved, segments=[segment, formal], has_user_edits=True, user_edited_indices=frozenset({3}))
    assert persistence.segments_for_restore(partly_edited) == [segment, replace(formal, translated_text="사진의 예시야.")]
    polite = LiveStatePersistence(SimpleNamespace(options=SimpleNamespace(preferred_register="polite")))
    assert polite.segments_for_restore(partly_edited) == [segment, replace(formal, translated_text="사진의 예시예요.")]
    official = LiveStatePersistence(SimpleNamespace(options=SimpleNamespace(
        preferred_register="casual", prefer_target_subtitle=True,
    )))
    assert official.segments_for_restore(partly_edited) == [segment, formal]
    korean_origin = replace(formal, source_lang="ko")
    assert persistence.segments_for_restore(replace(saved, segments=[korean_origin])) == [korean_origin]


def test_casual_cached_translation_is_corrected_before_emission() -> None:
    class OldTranslationCache:
        def get(self, *args):
            return "보시다시피, 여러분의 사진이 더 어두워."

        def put(self, *args):
            pass

    emitted = []
    result = translate_chunk_with_cache(
        [AsrSegment(1, 0, 3, "As you can see, your photo is darker.", language="en")],
        object(), OldTranslationCache(), source_lang="en", target_lang="ko",
        model_cache_key="cached-casual", use_cache=True, context_before=[],
        register_tracker=SpeakerRegisterTracker(preferred_register="casual"),
        on_partial_translated=emitted.extend,
    )
    assert [row.translated_text for row in result] == ["보다시피, 네 사진이 더 어두워."]
    assert [row.translated_text for row in emitted] == ["보다시피, 네 사진이 더 어두워."]


def test_register_policy_fast_dense_chatter_chooses_casual_and_locks_session() -> None:
    from core.infra.translation.register_policy import decide_auto_register_from_media

    # 빠르고 쉼 없는 고밀도 발화(180+ WPM, 여백 ~5%) + 친근 수다/브이로그 -> 반말 + 세션 전체 100% 고정
    ref_segs = [
        AsrSegment(1, 0.0, 3.0, "Hey guys what's up honestly I'm literally gonna try this crazy stuff right now.", language="en"),
        AsrSegment(2, 3.1, 6.1, "Dude no way this is super cool I gotta show you guys how wild this looks.", language="en"),
        AsrSegment(3, 6.2, 9.2, "Bro wait oh my god I kinda wanna hang out here all day it's insane.", language="en"),
        AsrSegment(4, 9.3, 12.3, "Seriously man I'm gonna grab another one cause this vibe is freaking awesome.", language="en"),
    ]
    decision = decide_auto_register_from_media(
        ref_segs,
        source_lang="en",
        media_title="Tokyo Street Food Vlog Day in My Life",
        sample_source="reference_subtitles",
    )
    assert decision.register == "casual"
    assert decision.lock_session is True
    assert decision.evidence.speech_rate >= 148.0
    assert decision.casual_score > decision.polite_score

    tracker = SpeakerRegisterTracker(preferred_register="auto")
    tracker.apply_auto_decision(decision)
    assert tracker.snapshot_hints().get("_default") == "casual"

    # 번역기가 중간에 해요체를 섞어도 세션 전체 100% 반말 일관 유지 (혼용 0건)
    out = tracker.resolve_batch_targets(
        ["", "", ""],
        ["Hey guys.", "This is wild.", "Let's go."],
        ["얘들아 안녕하세요.", "이거 진짜 대박이에요.", "가자."],
        source_lang="en",
    )
    assert out[0] == "얘들아 안녕."
    assert out[1] == "이거 진짜 대박이야."


def test_register_policy_japanese_grammar_and_mixed_multi_speaker_dialogue() -> None:
    from core.infra.translation.register_policy import (
        decide_auto_register_from_media,
        detect_explicit_source_register,
    )

    # 잘린 연결절 '言ってる'는 구두점 없으면 반말 오탐 방지, 경어 'ございます/いたします'는 polite 인정
    assert detect_explicit_source_register("今話してる", "ja") is None
    assert detect_explicit_source_register("今話してる。", "ja") == "casual"
    assert detect_explicit_source_register("ご紹介いたします。", "ja") == "polite"

    # 일본어 다화자 극 대화(상사/부하 존대·반말 혼재) -> lock_session=False 로 화자별 말투 분리 허용
    drama_segs = [
        AsrSegment(1, 0.0, 2.5, "本日はよろしくお願いいたします。", language="ja", speaker="S1"),
        AsrSegment(2, 2.8, 4.8, "おお、よく来たな、最高じゃん。", language="ja", speaker="S2"),
        AsrSegment(3, 5.2, 7.6, "はい、頑張ります。", language="ja", speaker="S1"),
        AsrSegment(4, 8.0, 10.0, "マジでヤバいだろ。", language="ja", speaker="S2"),
    ]
    dec = decide_auto_register_from_media(drama_segs, source_lang="ja", media_title="Anime Drama Clip")
    assert dec.lock_session is False
    assert dec.evidence.multi_speaker_detected is True


def test_live_session_auto_register_uses_reference_subtitles_in_asr_mode(tmp_path) -> None:
    from types import SimpleNamespace
    from config import AppSettings
    from core.domain.models import LivePlayerOptions
    from core.service.live_player_service import LivePlayerSession

    dummy_video = tmp_path / "lecture.mp4"
    dummy_video.write_bytes(b"fake")

    ref_called = {"n": 0}

    def _ref_extractor():
        ref_called["n"] += 1
        return SimpleNamespace(
            segments=[
                AsrSegment(1, 0.0, 4.2, "Welcome to this lecture on architecture.", language="en"),
                AsrSegment(2, 7.0, 11.5, "Today we will explain step one in detail.", language="en"),
                AsrSegment(3, 14.5, 19.0, "As you can see, the layers stay separated.", language="en"),
                AsrSegment(4, 22.0, 26.5, "Thank you for watching this guide.", language="en"),
            ]
        )

    opts = LivePlayerOptions(
        video_path=dummy_video,
        source_lang="en",
        target_lang="ko",
        preferred_register="auto",
        prefer_existing_subtitles=False,
        media_title="Clean Architecture Tutorial",
        reference_subtitle_extractor=_ref_extractor,
    )
    sess = LivePlayerSession(
        session_id="reg-probe-1",
        options=opts,
        settings=AppSettings(
            output_dir=tmp_path / "out",
            cache_db_path=tmp_path / "cache.db",
            jobs_dir=tmp_path / "jobs",
            temp_dir=tmp_path / "tmp",
            models_cache_dir=tmp_path / "models",
            enable_speaker_embedding_onnx=False,
        ),
        asr_registry=SimpleNamespace(),
        translator_registry=SimpleNamespace(),
        audio_extractor=SimpleNamespace(),
        cache_repo=SimpleNamespace(),
        state_repo=None,
    )
    sess._ensure_auto_register_resolved(source_lang="en", sample_source="first_asr_chunk")
    assert ref_called["n"] == 1
    assert sess._register_tracker.auto_decision is not None
    assert sess._register_tracker.session_locked_register == "polite"
    assert sess._register_tracker.snapshot_hints()["_default"] == "polite"
    # 2차 호출 시 중복 프로브 없이 즉시 스킵
    sess._ensure_auto_register_resolved(source_lang="en", sample_source="first_asr_chunk")
    assert ref_called["n"] == 1


def test_interjection_wa_not_mangled_into_wayo_in_polite_mode() -> None:
    # 단독 감탄사 '와!' / '와.' / '와, ...' 는 중립(None)으로 보존되어 '와요!' 로 변하지 않아야 함
    assert detect_korean_register("와!") is None
    assert detect_korean_register("와.") is None
    assert detect_korean_register("와우!") is None
    assert convert_korean_register("와!", "polite") == "와!"
    assert convert_korean_register("와.", "polite") == "와."
    assert convert_korean_register("와우!", "polite") == "와우!"
    assert convert_korean_register("와, 정말 대박이야.", "polite") == "와, 정말 대박이에요."
    assert convert_korean_register("와, 진짜 멋졌어.", "polite") == "와, 진짜 멋졌어요."

    # LLM이 과잉 요체('와요!'/'와요.')로 출력한 감탄사 오역도 '와!'/'와.' 로 교정 (의문문 '와요?'는 유지)
    assert convert_korean_register("와요!", "polite") == "와!"
    assert convert_korean_register("와요.", "polite") == "와."
    assert convert_korean_register("와요?", "polite") == "와요?"

    # 실제 동사(앞 어절 동반 '이리 와', '빨리 와', '집에 와')는 여전히 정상 요체 변환
    assert detect_korean_register("이리 와.") == "casual"
    assert detect_korean_register("빨리 와!") == "casual"
    assert convert_korean_register("이리 와.", "polite") == "이리 와요."
    assert convert_korean_register("빨리 와!", "polite") == "빨리 와요!"


def test_creator_opening_routes_to_polite_and_casual_never_produces_mixed_gibberish() -> None:
    from core.infra.translation.register_policy import decide_auto_register_from_media

    # 1) 유튜버 스폰서 감사/시청자 오프닝 영상은 자동 말투에서 해요체(polite)로 판정되어야 함
    creator_segs = [
        AsrSegment(1, 1.0, 5.0, "A big thanks goes out to Squarespace for sponsoring this week's video.", language="en"),
        AsrSegment(2, 27.0, 29.0, "Well, hello, hello everybody.", language="en"),
        AsrSegment(3, 29.0, 32.0, "Thank you so much for tuning in to this week's video.", language="en"),
        AsrSegment(4, 32.0, 33.0, "Always appreciated.", language="en"),
        AsrSegment(5, 33.0, 36.0, "As you can see, I'm in my office this week.", language="en"),
    ]
    decision = decide_auto_register_from_media(
        creator_segs,
        source_lang="en",
        media_title="Camera Tech Weekly Update",
        sample_source="first_asr_chunk",
    )
    assert decision.register == "polite"

    # 2) 사용자가 직접 반말(casual)을 강제하더라도 혼합 존칭·직역('안녕해'/'와주셔서 감사해'/'제 사무실'/'감사드립니다') 0건
    assert convert_korean_register("자, 안녕하세요, 여러분!", "casual") == "자, 안녕, 여러분!" or "안녕해" not in convert_korean_register("자, 안녕하세요, 여러분!", "casual")
    assert convert_korean_register("자, 안녕해, 여러분!", "casual") == "자, 안녕, 여러분!"
    assert convert_korean_register("이번 주 영상 보러 와주셔서 정말 감사해요.", "casual") == "이번 주 영상 보러 와줘서 정말 감사해."
    assert convert_korean_register("보는 것처럼, 이번 주엔 제 사무실에 있네.", "casual") == "보는 것처럼, 이번 주엔 내 사무실에 있네."
    assert convert_korean_register("이번 주 영상 후원해 주신 Squarespace에 정말 감사드립니다!", "casual") == "이번 주 영상 후원해 준 Squarespace에 정말 고마워!"
    # 서수/관용 표현('제 1회', '제대로')은 '내'로 오변환하지 않음
    assert convert_korean_register("제 1회 사진 공모전이야.", "casual") == "제 1회 사진 공모전이야."


def test_casual_mode_eliminates_yo_ellipsis_affirmative_ne_and_honorific_leaks() -> None:
    from dataclasses import replace
    from types import SimpleNamespace

    from core.domain.models import SavedSessionState, SubtitleSegment
    from core.service.live.state_persistence import LiveStatePersistence

    # 1) 말줄임표·쉼표·숫자·영문·따옴표 결합 요체 및 -답니다 정규화
    assert detect_korean_register("내가 생각하기 시작한 건요…") == "polite"
    assert detect_korean_register("바로 ‘글로우’예요.") == "polite"
    assert detect_korean_register("91.7%예요.") == "polite"
    assert convert_korean_register("내가 생각하기 시작한 건요…", "casual") == "내가 생각하기 시작한 건…"
    assert convert_korean_register("그래서 내가 한 건요…", "casual") == "그래서 내가 한 건…"
    assert convert_korean_register("이 쿨러에서 내가 진짜 마음에 드는 건요,", "casual") == "이 쿨러에서 내가 진짜 마음에 드는 건,"
    assert convert_korean_register("근데 이 쿨러는 진짜 좋은 게요.", "casual") == "근데 이 쿨러는 진짜 좋은 게."
    assert convert_korean_register("여기 있는 이걸요.", "casual") == "여기 있는 이걸."
    assert convert_korean_register("고를 수 있도록요.", "casual") == "고를 수 있도록."
    assert convert_korean_register("내가 실제로 이 버튼들을 어떻게 프로그래밍했는지요.", "casual") == "내가 실제로 이 버튼들을 어떻게 프로그래밍했는지."
    assert convert_korean_register("심지어 32GB짜리 Dell XPS도요.", "casual") == "심지어 32GB짜리 Dell XPS도."
    assert convert_korean_register("하지만 2028년쯤에는요.", "casual") == "하지만 2028년쯤에는."
    assert convert_korean_register("지금 내가 쓰고 있는 드론이 바로 미니 5예요.", "casual") == "지금 내가 쓰고 있는 드론이 바로 미니 5야."
    assert convert_korean_register("4달러 99센트예요.", "casual") == "4달러 99센트야."
    assert convert_korean_register("제미니 4 카본은 92.6%, 4 아르곤은 91.7%예요.", "casual") == "제미니 4 카본은 92.6%, 4 아르곤은 91.7%야."
    assert convert_korean_register("다시 말하지만, 이건 JPEG예요.", "casual") == "다시 말하지만, 이건 JPEG야."
    assert convert_korean_register("그리고 라이트룸의 새로운 기능은 바로 ‘글로우’예요.", "casual") == "그리고 라이트룸의 새로운 기능은 바로 ‘글로우’야."
    assert convert_korean_register("라이트룸이나 포토샵에도 통합해서 쓸 수 있답니다.", "casual") == "라이트룸이나 포토샵에도 통합해서 쓸 수 있어."
    assert convert_korean_register("폴 톰슨 씨랑 저요.", "casual") == "폴 톰슨 씨랑 나."

    # 2) 반말 내 대답 '네/예/아니요' 교정 및 소유격 '네(<명사>)'·수사 '네 시'·인용문 보존
    assert (
        convert_korean_register(
            "배경에 있는 그 나무 때문일까? 네, 사실 이 구역으로 끌린 건 그 빛 때문이었어.",
            "casual",
            source_text="Is it the tree in the background where yes it was it was kinda the light that attracted me to this area",
            source_lang="en",
        )
        == "배경에 있는 그 나무 때문일까? 응, 사실 이 구역으로 끌린 건 그 빛 때문이었어."
    )
    assert convert_korean_register("네, 레날토, 다 끝났어?", "casual", source_text="Yeah, are you done Renalto?", source_lang="en") == "응, 레날토, 다 끝났어?"
    assert convert_korean_register("네.", "casual", source_text="Yeah.", source_lang="en") == "응."
    assert convert_korean_register("네.", "casual", source_text="Four", source_lang="en") == "넷."
    assert convert_korean_register("예, 맞아요.", "casual") == "응, 맞아."
    assert convert_korean_register("아니요, 그건 달라.", "casual") == "아니, 그건 달라."
    assert convert_korean_register("겨우 네 시인데도 네 사진이 더 나아.", "casual") == "겨우 네 시인데도 네 사진이 더 나아."
    assert convert_korean_register('그가 "네."라고 말했어.', "casual") == '그가 "네."라고 말했어.'

    # 3) 작별/사과/겸양/주체높임/호칭 정제 + 부모님 등 3인칭 존대 보존
    assert convert_korean_register("안녕히 가!", "casual") == "잘 가!"
    assert convert_korean_register("죄송한데, 패티는 추가 못 해 드려.", "casual") == "미안한데, 패티는 추가 못 해 줘."
    assert convert_korean_register("모자나 스티커를 사주시면 정말 도움이 돼.", "casual") == "모자나 스티커를 사주면 정말 도움이 돼."
    assert convert_korean_register("응원하고 싶으시면, 음…", "casual") == "응원하고 싶으면, 음…"
    assert convert_korean_register("영상도 다 보셨을 거야.", "casual") == "영상도 다 봤을 거야."
    assert convert_korean_register("이거 요청하셨나?", "casual") == "이거 요청했나?"
    assert convert_korean_register("오직 당신한테서만 명령을 받아.", "casual") == "오직 너한테서만 명령을 받아."
    assert convert_korean_register("당신만큼이나 독특해.", "casual") == "너만큼이나 독특해."
    assert convert_korean_register("모든 분들께 추천해 온 거야.", "casual") == "모든 사람들한테 추천해 온 거야."
    assert convert_korean_register("게스트분들 대부분이 소니를 썼는데,", "casual") == "게스트들 대부분이 소니를 썼는데,"
    assert convert_korean_register("이 영상이 마음에 드셨고, 기대한다면", "casual") == "이 영상이 마음에 들었고, 기대한다면"
    assert (
        convert_korean_register("어렸을 때 아빠가 알파벳을 쓰셨고, 난 그걸 따라 써.", "casual")
        == "어렸을 때 아빠가 알파벳을 쓰셨고, 난 그걸 따라 써."
    )

    # 4) 저장 세션 복원 시에도 반말체 누수('건요…', '네, 사실')가 자동 정리됨
    seg = SubtitleSegment(
        106,
        418.0,
        419.0,
        "What I started to think about was",
        "내가 생각하기 시작한 건요…",
        source_lang="en",
    )
    saved = SavedSessionState("", "", 420, 0, "en", "en", "ko", [(0, 420)], [seg], True)
    persistence = LiveStatePersistence(SimpleNamespace(options=SimpleNamespace(preferred_register="casual")))
    assert persistence.segments_for_restore(saved) == [
        replace(seg, translated_text="내가 생각하기 시작한 건…")
    ]
    assert persistence.segments_for_restore(replace(saved, has_user_edits=True)) == [seg]


def test_detect_korean_register_and_dubbing_condense_prevent_polite_drift() -> None:
    from core.infra.translation.quality_gate import detect_translation_quality_risks
    from core.service.translation_helper import _assess_dubbing_candidate

    assert detect_korean_register("안녕, 경제학도들, 잘 지내?") == "casual"
    assert "register_mismatch" in detect_translation_quality_risks(
        "hey how you doing econ students",
        "안녕, 경제학도들, 잘 지내?",
        source_lang="en",
        target_lang="ko",
        expected_register="polite",
    )

    out_casual = _assess_dubbing_candidate(
        "hey how you doing econ students",
        "안녕, 경제학도 여러분, 어떻게 지내세요?",
        "안녕, 경제학도들, 잘 지내?",
        source_lang="en",
        target_lang="ko",
        expected_register="polite",
        glossary="",
        reason="condensed",
    )
    assert out_casual["accepted"] is False

    out_formal = _assess_dubbing_candidate(
        "It shows various combinations of producing two goods.",
        "이건 두 가지 재화를 생산하는 아주 다양한 조합을 보여줘요.",
        "두 재화를 만드는 조합을 보여줍니다.",
        source_lang="en",
        target_lang="ko",
        expected_register="polite",
        glossary="",
        reason="condensed",
    )
    assert out_formal["accepted"] is False
    assert "register_mismatch" in out_formal["risks"]


def test_register_policy_keeps_one_speaker_tutorials_and_reviews_polite_even_early() -> None:
    from core.infra.translation.register_policy import decide_auto_register_from_media

    # 1) 초반 1문장만 있어도 'Hi everyone... you're watching...' + 사진/렌즈 주제는 반말이 아닌 해요체 확정
    first_only = [
        AsrSegment(1, 0.8, 5.12, "Hi everyone, I'm Alistair Ben and you're watching Expressive Photography.", language="en"),
    ]
    d_photo = decide_auto_register_from_media(
        first_only,
        source_lang="en",
        media_title="What lenses to buy for landscape photography?",
    )
    assert d_photo.register == "polite"

    # 2) 리뷰 중 단발성 구어 단어('vibe' 등 1건) + 빠른 편집 발화여도 AI 슬라이드 리뷰 전체가 반말로 기울지 않음
    slide_segs = [
        AsrSegment(1, 0.0, 2.5, "You can spot an AI created slide deck from a mile away.", language="en"),
        AsrSegment(2, 2.52, 5.0, "They tend to share the same layout, typography, colours, themes.", language="en"),
        AsrSegment(3, 5.02, 6.8, "There's just a vibe to them.", language="en"),
        AsrSegment(4, 6.85, 9.6, "In this video we'll see if Gamma 5 can do better.", language="en"),
    ]
    d_slides = decide_auto_register_from_media(
        slide_segs,
        source_lang="en",
        media_title="Gamma 5 Makes AI Slides That Don't Look Like AI",
    )
    assert d_slides.register == "polite"


# ══════════════════════════════════════════════════════════════════════════════
# [test_multilingual_pipeline_fixes.py]
# ══════════════════════════════════════════════════════════════════════════════

from pathlib import Path

from config import get_supported_language_matrix
from core.domain.models import AsrSegment, AsrWord
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.clause_projection import (
    build_clause_merge_plan,
    can_merge_clause_pair,
    project_merged_text_pair,
)
from core.infra.translation.language_profiles import (
    get_target_language_profile,
    has_target_script_bleed,
)
from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator
from core.infra.translation.prompt_utils import (
    _language_pair_style_rule,
    detect_context_echo_or_shift,
    has_cross_line_translation_overlap,
    parse_numbered_output,
)
from core.infra.translation.quality_gate import (
    detect_translation_quality_risks,
    select_best_translation_candidate,
)
from core.infra.translation.quantity_check import has_quantity_mismatch
from core.infra.translation.register_consistency import SpeakerRegisterTracker
from core.infra.translation.register_ja import (
    SpeakerJapaneseStyleTracker,
    check_japanese_style_risks,
)
from core.service.translation_helper import translate_chunk_with_cache


def test_language_profiles_separate_universal_and_script_policies() -> None:
    ko = get_target_language_profile("ko")
    ja = get_target_language_profile("ja")
    zh = get_target_language_profile("zh")
    en = get_target_language_profile("en")

    assert ko.register_strategy == "korean_speech_level"
    assert ja.register_strategy == "japanese_honorific_pronoun"
    assert zh.is_spaceless is True and en.is_spaceless is False

    assert has_target_script_bleed("Hello 한국어 world", target_lang="en") is True
    assert has_target_script_bleed("Hello world", target_lang="en") is False
    assert has_target_script_bleed("こんにちは 안녕", target_lang="ja") is True
    assert has_target_script_bleed("こんにちは、私はケンジです。", target_lang="ja") is False
    assert has_target_script_bleed("每周上传一次です", target_lang="zh") is True
    assert has_target_script_bleed("每周上传一次", target_lang="zh") is False


def test_cjk_short_line_shift_and_duplicate_detection_catches_ko_to_zh_regression() -> None:
    src_lines = [
        "저희 채널을 만든 이유는",
        "일주일에 한 번 업로드하고 있어요.",
        "다양한 시리즈를 만들고 있고요.",
        "첫 번째 시리즈는 한국어 문법입니다.",
    ]
    shifted_zh = [
        "每周上传一次",
        "各种各样的系列",
        "第一个系列",
        "第一个系列",
    ]
    assert detect_context_echo_or_shift(src_lines, shifted_zh) is True
    assert has_cross_line_translation_overlap(
        src_lines[2], shifted_zh[2], src_lines[3], shifted_zh[3]
    ) is True

    clean_zh = [
        "我们创建这个频道的原因是",
        "我们每周上传一次视频。",
        "我们正在制作各种各样的系列。",
        "第一个系列是韩语语法。",
    ]
    assert detect_context_echo_or_shift(src_lines, clean_zh) is False


def test_parse_numbered_output_and_shift_direct_single_line_recovery(monkeypatch) -> None:
    parsed = parse_numbered_output("**1.** First line\n2．Second line\n[3] Third line", 3)
    assert parsed == ["First line", "Second line", "Third line"]

    tr = LlamaCppTranslator(
        model_name="IndexTeam/Index-Translate-9B-GGUF",
        group_size=4,
        parallel_groups=4,
        prefer_plain_numbered=True,
    )
    calls: list[int] = []

    def fake_chat(messages, **kwargs):
        prompt = messages[-1]["content"]
        if "[Lines to translate (4)]" in prompt:
            calls.append(4)
            return "1. 每周上传一次\n2. 各种各样的系列\n3. 第一个系列\n4. 第一个系列"
        if "[Lines to translate (2)]" in prompt:
            calls.append(2)
            raise AssertionError("4줄 밀림 시 2줄 중간 재시도 없이 1줄 단위로 직행해야 합니다.")
        calls.append(1)
        body = prompt.split("[Lines to translate (1)]\n1. ", 1)[1].split("\n", 1)[0]
        return f"1. 翻译:{body}"

    monkeypatch.setattr(tr, "_ensure_started", lambda: (None, "http://127.0.0.1:1"))
    monkeypatch.setattr(tr, "_chat_complete", fake_chat)
    # 4줄 -> 밀림 감지 시 2줄 중간 분할 없이 1줄 직행 복구 (예: en->zh / 일반 다국어)
    out = tr.translate_batch(
        [
            "Reason why we made it",
            "Uploading once every week.",
            "Making various series here.",
            "First series is grammar.",
        ],
        source_lang="en",
        target_lang="zh",
    )
    assert calls == [4, 1, 1, 1, 1]
    assert len(out) == 4
    assert all(line.startswith("翻译:") for line in out)


    # 4줄 Index-Translate ko->zh 는 1줄 병렬 정렬로 직행해 밀림을 원천 차단
    tr_ko_zh = LlamaCppTranslator(
        model_name="IndexTeam/Index-Translate-9B-GGUF",
        group_size=4,
        parallel_groups=4,
        prefer_plain_numbered=True,
    )
    ko_zh_sizes: list[int] = []

    def fake_ko_zh(messages, **kwargs):
        prompt = messages[-1]["content"]
        header = prompt.split("[Lines to translate (", 1)[1].split(")]", 1)[0]
        ko_zh_sizes.append(int(header))
        body = prompt.split(")]\n1. ", 1)[1].split("\n", 1)[0]
        return f"1. 译:{body}"

    monkeypatch.setattr(tr_ko_zh, "_ensure_started", lambda: (None, "http://127.0.0.1:1"))
    monkeypatch.setattr(tr_ko_zh, "_chat_complete", fake_ko_zh)
    out_ko_zh = tr_ko_zh.translate_batch(
        [
            "저희 채널을 만든 이유는",
            "일주일에 한 번 업로드하고 있어요.",
            "다양한 시리즈를 만들고 있고요.",
            "첫 번째 시리즈는 한국어 문법입니다.",
        ],
        source_lang="ko",
        target_lang="zh",
    )
    assert ko_zh_sizes == [1, 1, 1, 1]
    assert len(out_ko_zh) == 4


def test_universal_quality_gate_and_quantity_check_work_for_non_korean_targets() -> None:
    assert "broken_fragment" in detect_translation_quality_risks(
        "한국어 공부를 주로 포스팅하고 있어요.",
        ".post",
        source_lang="ko",
        target_lang="en",
    )
    assert "broken_fragment" in detect_translation_quality_risks(
        "이번 시리즈는 아주 유용한 내용이에요.",
        "is.",
        source_lang="ko",
        target_lang="en",
    )
    assert "foreign_script_bleed" in detect_translation_quality_risks(
        "일주일에 한 번 업로드해요.",
        "We upload 한 번 a week.",
        source_lang="ko",
        target_lang="en",
    )
    assert "missing_negation" in detect_translation_quality_risks(
        "오늘은 영상을 올리지 않을 거예요.",
        "We will upload a video today.",
        source_lang="ko",
        target_lang="en",
    )
    assert has_quantity_mismatch(
        "오늘 30분 동안 공부해 봅시다.",
        "Let's study for 20 minutes today.",
        "ko",
        "en",
    ) is True
    assert has_quantity_mismatch(
        "Hace 15 minutos empezamos.",
        "15분 전에 시작했어요.",
        "es",
        "ko",
    ) is False
    # 유럽권 소수점 쉼표(1,5 kilogramme)와 번역문 내 수량 누락(20 minutos -> 생략) 검출 확인
    assert has_quantity_mismatch(
        "Ajoutez 1,5 kilogramme de farine.",
        "Add 15 kg of flour.",
        "fr",
        "en",
    ) is True
    assert has_quantity_mismatch(
        "Ajoutez 1,5 kilogramme de farine.",
        "Add 1.5 kg of flour.",
        "fr",
        "en",
    ) is False
    assert has_quantity_mismatch(
        "La reunión dura 20 minutos.",
        "The meeting begins shortly.",
        "es",
        "en",
    ) is True


def test_japanese_style_tracker_and_selective_gate_prevent_watashi_boku_drift(tmp_path: Path) -> None:
    tracker = SpeakerJapaneseStyleTracker()
    tracker.observe_batch(["S1"], ["私は韓国語を教えています。"])
    assert tracker.get_register_hint("S1") == "polite"
    assert tracker.get_pronoun_hint("S1") == "watashi"

    risks = check_japanese_style_risks(
        "僕は毎日動画を投稿してるよ。",
        expected_register="polite",
        expected_pronoun="watashi",
    )
    assert "register_mismatch" in risks
    assert "pronoun_drift" in risks

    best = select_best_translation_candidate(
        "저는 매일 영상을 올려요.",
        ["僕は毎日動画を投稿します。", "私は毎日動画を投稿します。"],
        source_lang="ko",
        target_lang="ja",
        expected_register="polite",
        expected_pronoun="watashi",
    )
    assert best == "私は毎日動画を投稿します。"

    class JaFixTranslator:
        def translate_batch(self, texts, **kwargs):
            return ["私は韓国語を教えています。", "僕は毎日動画を投稿します。"]

        def refine_batch(self, sources, drafts, **kwargs):
            return ["私は毎日動画を投稿します。" for _ in drafts]

    out = translate_chunk_with_cache(
        [
            AsrSegment(1, 0.0, 2.5, "저는 한국어를 가르쳐요.", language="ko", speaker="S1"),
            AsrSegment(2, 2.6, 5.0, "저는 매일 영상을 올려요.", language="ko", speaker="S1"),
        ],
        JaFixTranslator(),
        SqliteTranslationCache(tmp_path / "ja_cache.db"),
        source_lang="ko",
        target_lang="ja",
        model_cache_key="ja-test",
        use_cache=False,
        context_before=[],
        selective_reflection=True,
        register_tracker=SpeakerRegisterTracker(),
    )
    assert out[0].translated_text == "私は韓国語を教えています。"
    assert out[1].translated_text == "私は毎日動画を投稿します。"


def test_french_to_korean_rule_avoids_casual_default_and_es_to_en_projects_clauses() -> None:
    fr_rule = _language_pair_style_rule("French", "Korean", register_mode="auto")
    assert "defaulting to natural casual speech" not in fr_rule
    assert "vous/usted" in fr_rule

    segs = [
        AsrSegment(1, 0.0, 1.5, "Cada vez", language="es"),
        AsrSegment(2, 1.55, 4.2, "es más difícil conectarse con otras personas.", language="es"),
    ]
    assert can_merge_clause_pair(segs[0], segs[1]) is True
    plan = build_clause_merge_plan(
        segs,
        [0, 1],
        [{"sec": 1.5}, {"sec": 2.65}],
        source_lang="es",
        target_lang="en",
    )
    assert len(plan) == 1
    assert plan[0].indices == (0, 1)
    part_a, part_b = project_merged_text_pair(
        "It is getting harder and harder, to connect with other people.",
        ratio_a=plan[0].split_ratio,
        target_lang="en",
    )
    assert part_a and part_b
    assert "Every time" not in part_a


def test_ko_to_en_avoids_mid_clause_word_split_and_downgrades_unrepaired_tier(tmp_path: Path) -> None:
    # 무휴지·무구두점 연속 한국어 어절을 영문 3줄 초과 이유로 반토막 재번역하지 않아야 함
    continuous_words = [
        AsrWord("한국어", 0.0, 0.4),
        AsrWord(" 공부를", 0.4, 0.8),
        AsrWord(" 위한", 0.8, 1.2),
        AsrWord(" 다양한", 1.2, 1.6),
        AsrWord(" 영상을", 1.6, 2.0),
        AsrWord(" 주로", 2.0, 2.4),
        AsrWord(" 올리고", 2.4, 2.8),
        AsrWord(" 있어요", 2.8, 3.2),
    ]
    seg = AsrSegment(
        1, 0.0, 3.2,
        "한국어 공부를 위한 다양한 영상을 주로 올리고 있어요",
        language="ko",
        words=continuous_words,
    )
    calls: list[list[str]] = []

    class LongEnTranslator:
        def translate_batch(self, texts, **kwargs):
            calls.append(list(texts))
            return [
                "We mainly post a wide variety of helpful study videos for people learning Korean every single week on this channel."
            ]

    out = translate_chunk_with_cache(
        [seg],
        LongEnTranslator(),
        SqliteTranslationCache(tmp_path / "en_split.db"),
        source_lang="ko",
        target_lang="en",
        model_cache_key="en-test",
        use_cache=False,
        context_before=[],
    )
    assert len(calls) == 1
    assert len(out) == 1

    # 선별 검수 후에도 중대 결함(깨진 단편 '.post')이 남으면 final로 승격하지 않고 draft로 표시
    class BrokenEnTranslator:
        def translate_batch(self, texts, **kwargs):
            return [".post"]

        def refine_batch(self, sources, drafts, **kwargs):
            return [".post"]

    degraded = translate_chunk_with_cache(
        [AsrSegment(1, 0.0, 2.0, "주로 한국어 공부를 포스팅하고 있어요.", language="ko")],
        BrokenEnTranslator(),
        SqliteTranslationCache(tmp_path / "degraded.db"),
        source_lang="ko",
        target_lang="en",
        model_cache_key="en-broken",
        use_cache=False,
        context_before=[],
        selective_reflection=True,
    )
    assert degraded[0].tier == "draft"


def test_korean_target_harmonizes_minority_register_outlier_without_tracker(tmp_path: Path) -> None:
    class MixedFrKoTranslator:
        def translate_batch(self, texts, **kwargs):
            return [
                "그 단어 뜻을 물어봤어요.",
                "정확히 그렇게 말한 건 아니었어요.",
                "친구와 같이 설명을 들었어요.",
                "다시 두세 번 반복해달라고 부탁했어.",
            ]

    segs = [
        AsrSegment(1, 0.0, 2.0, "J'ai demandé le sens du mot.", language="fr"),
        AsrSegment(2, 2.1, 4.0, "Je n'ai pas dit exactement cela.", language="fr"),
        AsrSegment(3, 4.1, 6.0, "Ils m'ont expliqué avec mon ami.", language="fr"),
        AsrSegment(4, 6.1, 8.0, "J'ai demandé de répéter deux fois.", language="fr"),
    ]
    out = translate_chunk_with_cache(
        segs,
        MixedFrKoTranslator(),
        SqliteTranslationCache(tmp_path / "fr_ko.db"),
        source_lang="fr",
        target_lang="ko",
        model_cache_key="fr-ko-test",
        use_cache=False,
        context_before=[],
    )
    assert out[3].translated_text.endswith("부탁했어요.")


def test_supported_language_matrix_matches_ui_options() -> None:
    matrix = get_supported_language_matrix()
    src_codes = {item["code"] for item in matrix["sources"]}
    tgt_codes = {item["code"] for item in matrix["targets"]}
    assert {"auto", "ko", "en", "ja", "zh", "es", "fr"}.issubset(src_codes)
    assert tgt_codes == {"ko", "en", "ja", "zh"}

    root = Path(__file__).resolve().parent.parent
    html = (root / "ui" / "index.html").read_text(encoding="utf-8")
    assert 'value="es" data-i18n="lang.es"' in html
    assert 'value="fr" data-i18n="lang.fr"' in html
    assert 'value="mixed" data-i18n="lang.mixed"' in html
    assert 'value="auto" selected data-i18n="lang.systemAuto"' in html
    assert 'data-i18n="settings.subtitles.supportScope"' in html


def test_system_output_lang_auto_resolution_and_multilingual_glossary_and_ja_hints(
    monkeypatch, tmp_path: Path
) -> None:
    import ctypes
    import pytest
    from config import AppSettings, resolve_system_output_lang
    from core.infra.translation.glossary_extractor import (
        build_glossary_extraction_prompts,
        select_glossary_for_source,
    )
    from core.infra.translation.prompt_utils import format_cue_hints_block
    from core.infra.translation.register_policy import RegisterDecision, RegisterEvidence
    from core.service.translation_helper import resolve_effective_target_lang

    # 1) Windows LCID / 환경변수 기반 자동 출력 언어 해석
    monkeypatch.delenv("SNAPPLAYER_DEFAULT_TARGET_LANG", raising=False)
    monkeypatch.setattr(ctypes.windll.kernel32, "GetUserDefaultUILanguage", lambda: 0x0411)  # ja-JP
    assert resolve_system_output_lang() == "ja"
    assert resolve_effective_target_lang("ko", "auto") == "ja"

    monkeypatch.setattr(ctypes.windll.kernel32, "GetUserDefaultUILanguage", lambda: 0x0804)  # zh-CN
    assert resolve_system_output_lang() == "zh"
    assert resolve_effective_target_lang("en", "auto") == "zh"

    monkeypatch.setattr(ctypes.windll.kernel32, "GetUserDefaultUILanguage", lambda: 0x0409)  # en-US
    assert resolve_system_output_lang() == "en"
    assert resolve_effective_target_lang("ko", "auto") == "en"

    monkeypatch.setattr(ctypes.windll.kernel32, "GetUserDefaultUILanguage", lambda: 0x0412)  # ko-KR
    assert resolve_system_output_lang() == "ko"
    assert resolve_effective_target_lang("en", "auto") == "ko"
    assert resolve_effective_target_lang("ko", "auto", korean_target_lang="en") == "en"
    assert AppSettings().default_target_lang == "auto"

    # 2) 다국어 용어집 추출 프롬프트 및 한글 고유명사 매칭
    sys_prompt, _ = build_glossary_extraction_prompts(
        "경은 선생님과 이야기 시리즈를 시작합니다.",
        source_lang="ko",
        target_lang="ja",
    )
    assert "OriginalTerm=TranslatedJapanese" in sys_prompt
    matched = select_glossary_for_source(
        ["경은 선생님=キョンウン先生", "무관한 용어=無関係"],
        ["저하고 경은 선생님이 대화를 나눠요."],
    )
    assert matched == ["경은 선생님=キョンウン先生"]

    # 3) 일본어 출력 경어 힌트 및 RegisterTracker 사전 결정 상속
    ja_hint_block = format_cue_hints_block([{"register": "polite", "max_chars": 18}], 1, target_lang="ja")
    assert "です/ます調を維持" in ja_hint_block

    tracker = SpeakerRegisterTracker()
    tracker.apply_auto_decision(
        RegisterDecision(
            register="polite",
            confidence=0.9,
            lock_session=True,
            polite_score=3.0,
            casual_score=0.0,
            reason="lecture",
            evidence=RegisterEvidence("ko", 10, "ref", 4.0, "CPS", 0.2, 2, 0, 1, 0, 1, 0, False),
        )
    )

    class JaHintCaptureTranslator:
        def __init__(self):
            self.seen_hints = []

        def translate_batch(self, texts, *, line_hints=None, **kwargs):
            self.seen_hints.extend(line_hints or [])
            return ["私は毎日動画を投稿します。" for _ in texts]

    cap = JaHintCaptureTranslator()
    translate_chunk_with_cache(
        [AsrSegment(1, 0.0, 2.0, "저는 매일 영상을 올려요.", language="ko")],
        cap,
        SqliteTranslationCache(tmp_path / "ja_pre.db"),
        source_lang="ko",
        target_lang="ja",
        model_cache_key="ja-pre",
        use_cache=False,
        context_before=[],
        register_tracker=tracker,
    )
    assert cap.seen_hints[0]["register"] == "polite"

    # 4) pytest 환경에서 모킹 없는 llama-server 실기동 차단 가드
    tr_unguarded = LlamaCppTranslator(runtime_dir=tmp_path)
    with pytest.raises(RuntimeError, match="llama-server"):
        tr_unguarded._start_server(tmp_path / "llama-server.exe", tmp_path / "m.gguf", "cuda")


def test_mixed_language_routing_guards_and_script_inference() -> None:
    """mixed 모드는 단일 ASR 라우팅/언어 잠금을 비활성화하고 세그먼트 문자계로 원어를 복원해야 한다."""
    from pathlib import Path
    from config import LANGUAGE_MAP
    from core.domain.models import PipelineOptions
    from core.infra.asr.faster_whisper_adapter import resolve_whisper_language_code
    from core.infra.asr.language_detector import (
        ChunkLanguageLockTracker,
        is_auto_asr_routing_eligible,
        normalize_detected_lang_code,
    )
    from core.infra.translation.language_profiles import infer_segment_source_lang

    assert "mixed" in LANGUAGE_MAP
    assert LANGUAGE_MAP["mixed"]["source_supported"] is True
    assert resolve_whisper_language_code("mixed") is None
    assert normalize_detected_lang_code("mixed") == ""

    mixed_opts = PipelineOptions(video_path=Path("demo.mp4"), source_lang="mixed", asr_preset="accurate_v3")
    assert is_auto_asr_routing_eligible(mixed_opts) is False

    # ChunkLanguageLockTracker가 mixed를 단일 언어로 수용·잠금하지 않아야 함
    tracker = ChunkLanguageLockTracker(locked_language="mixed")
    assert tracker.is_locked is False

    # Whisper가 info.language="en"으로 일괄 표기한 혼용 청크에서도 한글/가나/한자/라틴 세그먼트 언어 분리
    assert infer_segment_source_lang("오늘 다국어 영상 시작합니다.", segment_lang="en", chunk_source_lang="mixed") == "ko"
    assert infer_segment_source_lang("今日はよろしくお願いします。", segment_lang="en", chunk_source_lang="mixed") == "ja"
    assert infer_segment_source_lang("大家好欢迎收看。", segment_lang="en", chunk_source_lang="mixed") == "zh"
    assert infer_segment_source_lang("Welcome back everyone.", segment_lang="en", chunk_source_lang="mixed") == "en"
    assert infer_segment_source_lang("Hola amigos.", segment_lang="es", chunk_source_lang="mixed") == "es"
    # Whisper가 mixed 청크 대표 언어로 "en"을 넘기더라도 라틴 계열 고유 철자/어휘 단서로 스페인어·프랑스어·독일어 분리
    assert infer_segment_source_lang("Hola, ¿cómo estás hoy?", segment_lang="en", chunk_source_lang="mixed") == "es"
    assert infer_segment_source_lang("La reunión dura 20 minutos, muchas gracias pero ahora vamos.", segment_lang="en", chunk_source_lang="mixed") == "es"
    assert infer_segment_source_lang("Bonjour, c'est très bien aujourd'hui.", segment_lang="en", chunk_source_lang="mixed") == "fr"
    assert infer_segment_source_lang("Guten Tag, vielen Dank für alles.", segment_lang="en", chunk_source_lang="mixed") == "de"


def test_mixed_chunk_selective_passthrough_and_clause_boundary(tmp_path) -> None:
    """다국어 혼용 청크에서 목표 언어 세그먼트만 번역을 건너뛰고(tier=final), 이언어 절 병합을 차단해야 한다."""
    from core.domain.models import AsrSegment
    from core.service.translation_helper import is_same_language_passthrough, translate_chunk_with_cache

    ko_only_segs = [
        AsrSegment(1, 0.0, 1.8, "안녕하세요 여러분.", language="en"),
        AsrSegment(2, 2.0, 3.8, "오늘 공지사항을 말씀드릴게요.", language="mixed"),
    ]
    assert is_same_language_passthrough("mixed", "ko", ko_only_segs) is True

    mixed_segs = [
        AsrSegment(1, 0.0, 1.8, "안녕하세요 오늘 발표를 시작할게요.", language="en"),
        AsrSegment(2, 2.0, 3.8, "First let us review the agenda.", language="en"),
        AsrSegment(3, 4.0, 5.8, "それでは始めましょう。", language="mixed"),
    ]
    assert is_same_language_passthrough("mixed", "ko", mixed_segs) is False

    class MixedRecordingTranslator:
        def __init__(self) -> None:
            self.calls: list[tuple[str, list[str]]] = []

        def translate_batch(self, texts, *, source_lang="en", target_lang="ko", **kwargs):
            self.calls.append((source_lang, list(texts)))
            out = []
            for t in texts:
                if "agenda" in t:
                    out.append("먼저 오늘 안건을 살펴보겠습니다.")
                else:
                    out.append("그럼 시작해 봅시다.")
            return out

    rec = MixedRecordingTranslator()
    cache = SqliteTranslationCache(tmp_path / "mixed_sel.db")
    partial_subs = []

    result = translate_chunk_with_cache(
        mixed_segs,
        rec,
        cache,
        source_lang="mixed",
        target_lang="ko",
        model_cache_key="mixed-test",
        use_cache=False,
        context_before=[],
        merge_clause_pairs=True,
        default_tier="draft",
        on_partial_translated=lambda subs: partial_subs.extend(subs),
    )

    assert len(result) == 3
    # 1) 한국어 세그먼트는 번역기 미호출 + 즉시 final 패스스루 + source_lang='ko'
    assert result[0].translated_text == "안녕하세요 오늘 발표를 시작할게요."
    assert result[0].source_lang == "ko"
    assert result[0].tier == "final"

    # 2) 영어·일본어만 번역기에 전달되었고, 서로 다른 언어가 절 병합으로 뭉치지 않았어야 함
    assert len(rec.calls) == 1
    assert rec.calls[0][1] == [
        "First let us review the agenda.",
        "それでは始めましょう。",
    ]
    assert result[1].source_lang == "en"
    assert result[1].translated_text == "먼저 오늘 안건을 살펴보겠습니다."
    assert result[2].source_lang == "ja"
    assert result[2].translated_text == "그럼 시작해 봅시다."

    # 3) 나머지 미번역 대상이 단일 언어('en')만 남았을 때는 프롬프트 source_lang을 'en'으로 좁혀 전달해야 함
    ko_en_segs = [
        AsrSegment(1, 0.0, 1.5, "네, 반갑습니다.", language="mixed"),
        AsrSegment(2, 1.6, 3.2, "Thank you for joining.", language="mixed"),
    ]
    rec2 = MixedRecordingTranslator()
    res2 = translate_chunk_with_cache(
        ko_en_segs,
        rec2,
        cache,
        source_lang="mixed",
        target_lang="ko",
        model_cache_key="mixed-test",
        use_cache=False,
        context_before=[],
    )
    assert rec2.calls == [("en", ["Thank you for joining."])]
    assert res2[0].source_lang == "ko"
    assert res2[0].tier == "final"
    assert res2[1].source_lang == "en"


def test_en_korean_benchmark_driven_dubbing_coalescer_register_and_terminology_fixes(tmp_path) -> None:
    """영어 5개 장르 실측 기반 개선 사항(여유 슬롯 WSOLA 억제·꼬리 파편 결합·말투·구어 압축·분절 복구) 회귀 테스트."""
    import numpy as np
    from core.infra.asr.segment_coalescer import coalesce_asr_segments
    from core.infra.translation.prompt_utils import repair_asr_subword_splits
    from core.infra.translation.register_policy import decide_auto_register_from_media
    from core.infra.translation.terminology_ko import correct_korean_translation_calques
    from core.service.translation_helper import _shorten_korean_spoken_phrases
    from core.service.tts_dubbing_service import TtsDubbingService

    # 1) 여유 묵음(max_duration_sec > target_duration_sec) 존재 시 불필요한 1.5x+ 급가속 방지
    class _FixedWaveEngine:
        engine_id = "supertonic"
        supports_native_speed = False
        supports_duration_control = False

        def synthesize_waveform(self, text, *, voice_id="F1", lang="ko", speed=1.08, steps=5, defer_time_stretch=False):
            sr = 24000
            dur = 1.65 / (1.0 if defer_time_stretch else float(speed))
            n = int(sr * dur)
            t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float32)
            return (0.2 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32), sr

    tts_svc = TtsDubbingService(
        type("_Reg", (), {"get": lambda self, _e: _FixedWaveEngine(), "list_engines": lambda self: []})()  # type: ignore[arg-type]
    )
    clip_with_gap = tts_svc.synthesize_clip(
        "자연 속도로 재생 가능한 문장입니다.",
        engine_id="supertonic",
        speed=1.08,
        target_duration_sec=1.05,
        max_duration_sec=1.82,
        isochronous_mode=True,
    )
    assert clip_with_gap is not None
    assert clip_with_gap.applied_speed <= 1.15
    assert clip_with_gap.duration_sec <= 1.82 * 1.02

    # 2) 미완결 영어 절 + 소문자 꼬리 파편('any energy.')은 6초대 병합 허용
    merged = coalesce_asr_segments(
        [
            AsrSegment(1, 50.1, 55.5, "Unlike earlier elements, the fusion process that creates iron doesn't generate", language="en"),
            AsrSegment(2, 55.5, 56.2, "any energy.", language="en"),
        ]
    )
    assert len(merged) == 1
    assert merged[0].text.endswith("doesn't generate any energy.")

    # 3) 고속 테크 튜토리얼('in 100 Seconds') vs 극 영화('Open Movie') 말투 판별
    tut_dec = decide_auto_register_from_media(
        [
            AsrSegment(1, 0.2, 5.3, "Python is a high-level programming language famous for readable code.", language="en"),
            AsrSegment(2, 5.3, 11.4, "It is arguably the most popular language in the world for web apps and data science.", language="en"),
        ],
        source_lang="en",
        media_title="Python in 100 Seconds",
        sample_source="first_asr_chunk",
    )
    assert tut_dec.register == "polite"

    film_dec = decide_auto_register_from_media(
        [
            AsrSegment(1, 3.4, 4.6, "You're a jerk, Tom.", language="en"),
            AsrSegment(2, 4.6, 10.6, "Look, Celia, we have to follow our passions and I just want to be awesome in space.", language="en"),
        ],
        source_lang="en",
        media_title="Tears of Steel - Blender VFX Open Movie",
        sample_source="first_asr_chunk",
    )
    assert film_dec.register == "casual"

    # 4) ASR 분절·단위·확장자·고유명사 복구 및 Three.js 보존
    assert repair_asr_subword_splits("Gu ido wrote semicol ons for MontyPython.") == "Guido wrote semicolons for Monty Python."
    assert repair_asr_subword_splits("a48 megapixel camera and file ends in.py") == "a 48 megapixel camera and file ends in .py"
    assert repair_asr_subword_splits("draw three D horse with three JS.") == "draw 3D horse with Three.js."

    # 5) 한국어 구어 압축 및 용어·번역투 교정
    assert _shorten_korean_spoken_phrases("Honesty Wireless에 오신 걸 환영해요.", "") == "Honesty Wireless에 어서 오세요."
    assert _shorten_korean_spoken_phrases("저는 작업을 시작하는 거예요.", "") == "전 작업을 시작해요."
    assert correct_korean_translation_calques(
        "I need a 48 megapixel camera", "48메가픽셀 카메라가 필요해요.", source_lang="en", target_lang="ko"
    ) == "4,800만 화소 카메라가 필요해요."
    assert correct_korean_translation_calques(
        "Who are you?", "당신은 누구죠?", source_lang="en", target_lang="ko"
    ) == "누구세요?"


def test_short_utterance_bypass_and_concise_dubbing_gap_budget(tmp_path) -> None:
    """초단문 O(1) 바이패스가 어조·용어집을 준수해 LLM 호출을 건너뛰고, 1-Pass 더빙 힌트가 묵음 여유를 반영해야 한다."""
    from core.infra.translation.prompt_utils import build_asr_line_hints
    from core.infra.translation.short_utterance_bypass import lookup_short_utterance_translation
    from core.service.translation_helper import translate_chunk_with_cache

    assert lookup_short_utterance_translation("Hi.", source_lang="en", target_lang="ko", register="polite") == "안녕하세요."
    assert lookup_short_utterance_translation("Yes.", source_lang="en", target_lang="ko", register="casual") == "응."
    for ambiguous in ("Bye.", "Goodbye.", "Okay?", "Cool.", "Hey?", "Yes?!"):
        assert lookup_short_utterance_translation(ambiguous, source_lang="en", target_lang="ko") is None
    assert lookup_short_utterance_translation("Right.", source_lang="en", target_lang="ko", register="polite") is None
    assert lookup_short_utterance_translation("Okay.", source_lang="en", target_lang="ko", register="polite") is None
    # 일본어 전각 문장부호(？/！/。) 포함 단문 바이패스 및 어조 분기
    assert lookup_short_utterance_translation("はい？", source_lang="ja", target_lang="ko", register="polite") == "네?"
    assert lookup_short_utterance_translation("はい？", source_lang="ja", target_lang="ko", register="casual") == "응?"
    assert lookup_short_utterance_translation("ありがとう！", source_lang="ja", target_lang="ko", register="polite") == "고마워요."
    assert lookup_short_utterance_translation("なるほど！", source_lang="ja", target_lang="ko", register="casual") == "그렇구나."
    assert lookup_short_utterance_translation("すみません？", source_lang="ja", target_lang="ko", register="polite") is None
    # 사용자 용어집과 충돌 시 바이패스 양보
    assert lookup_short_utterance_translation("Hi.", source_lang="en", target_lang="ko", glossary="Hi=하이") is None

    segs = [
        AsrSegment(1, 0.0, 0.45, "Hi.", language="en"),
        AsrSegment(2, 1.5, 2.0, "Okay.", language="en"),
        AsrSegment(3, 2.2, 5.2, "Let us inspect how dubbing hints adapt to trailing silence.", language="en"),
        AsrSegment(4, 6.2, 7.2, "End line.", language="en"),
    ]
    hints = build_asr_line_hints(segs, target_lang="ko", concise_dubbing=True)
    # 3번 줄 뒤 1.0초 여유가 있어 3.0s 단독 예산(int(3.0*5.4)=16)보다 확장된 예산 부여
    assert hints[2]["concise"] is True
    assert hints[2]["spoken_budget"] > int(round(3.0 * 5.4))

    calls: list[list[str]] = []

    class _CountingTranslator:
        def translate_batch(self, texts, *, line_hints=None, **kwargs):
            calls.append(list(texts))
            return [f"번역:{t}" for t in texts]

    res = translate_chunk_with_cache(
        segs,
        _CountingTranslator(),
        SqliteTranslationCache(tmp_path / "short_bypass.db"),
        source_lang="en",
        target_lang="ko",
        model_cache_key="bypass-test",
        use_cache=False,
        context_before=[],
        allow_unresolved_fallback=True,
        dub_duration_predictor=lambda _t: 1.0,
    )
    assert len(res) == 4
    assert res[0].translated_text == "안녕하세요."
    assert res[1].translated_text
    assert calls == [[
        "Okay.",
        "Let us inspect how dubbing hints adapt to trailing silence.",
        "End line.",
    ]]


def test_sparse_vocal_separation_packs_only_speech_islands(tmp_path) -> None:
    """발화 구간 한정 희소 보컬 분리가 전체 길이 중 발화 섬만 어댑터에 전달하고 원본 길이로 크로스페이드 복원해야 한다."""
    import wave
    import numpy as np
    from core.domain.models import VocalSeparationResult
    from core.infra.media.vocal_separator import VocalSeparatorRegistry
    from core.service.vocal_separation_service import VocalSeparationService

    sr = 44100
    total_sec = 20.0
    n_frames = int(sr * total_sec)
    t = np.linspace(0.0, total_sec, n_frames, endpoint=False, dtype=np.float32)
    # 비발화 구간(0.2 사인 BGM) + 전체 20초 중 2~6초(4초=20%)만 발화 구간으로 지정
    bgm = 0.25 * np.sin(2.0 * np.pi * 220.0 * t)
    stereo = np.stack([bgm, bgm], axis=1)
    src_wav = tmp_path / "sparse_test_20s.wav"
    VocalSeparationService._write_stereo_wav_s16(src_wav, stereo, sr)

    adapter_input_durations: list[float] = []

    class _FakeDemucs:
        backend_id = "htdemucs"

        def is_available(self) -> bool:
            return True

        def separate(self, inp: Path, out_dir: Path, *, stem_id: str, cancel_check=None) -> VocalSeparationResult:
            out_dir.mkdir(parents=True, exist_ok=True)
            with wave.open(str(inp), "rb") as wf:
                dur = float(wf.getnframes()) / float(max(1, wf.getframerate()))
                arr = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
                st_arr = arr.reshape(-1, wf.getnchannels())
            adapter_input_durations.append(dur)
            out_wav = out_dir / "instrumental.wav"
            # 분리 결과 검증용 감쇠 적용
            VocalSeparationService._write_stereo_wav_s16(out_wav, st_arr * 0.5, sr)
            return VocalSeparationResult(
                stem_id=stem_id,
                instrumental_path=out_wav,
                vocals_path=None,
                backend_id="htdemucs",
                model_name="htdemucs_test",
                duration_sec=dur,
                cached=False,
            )

    reg = VocalSeparatorRegistry(model_dir=tmp_path / "models")
    reg.get = lambda _b="auto": _FakeDemucs()  # type: ignore[method-assign]
    svc = VocalSeparationService(reg, cache_dir=tmp_path / "stems", progressive_min_duration_sec=999.0)
    res = svc.start_separation(
        src_wav,
        media_identity="sparse_20s",
        backend="htdemucs",
        run_async=False,
        speech_intervals=[(2.0, 6.0)],
        sparse_speech_only=True,
    )
    assert res["status"] == "completed"
    # 전체 20초가 아니라 발화 섬(~4.7초 + 0.25s 쿠션 ≈ 5초)만 어댑터에 전달되어야 함
    assert len(adapter_input_durations) == 1
    assert 4.0 <= adapter_input_durations[0] <= 6.5

    inst_path = svc.get_stem_path(res["stem_id"], "instrumental")
    assert inst_path is not None and inst_path.is_file()
    out_stereo, out_sr = svc._decode_audio_stereo_f32(inst_path, target_sr=sr)
    assert out_sr == sr
    assert abs((len(out_stereo) / float(sr)) - total_sec) < 0.05
    # 비발화 구간(12~15초)은 원본 반주 에너지가 손실 없이 보존, 발화 중앙(3.5~4.5초)은 분리 스템(0.5배) 반영
    rms_nonspeech = float(np.sqrt(np.mean(out_stereo[int(12 * sr) : int(15 * sr)] ** 2)))
    rms_speech = float(np.sqrt(np.mean(out_stereo[int(3.5 * sr) : int(4.5 * sr)] ** 2)))
    assert rms_speech < rms_nonspeech * 0.65


def test_sparse_gating_wav_passthrough_and_dense_skip_decode(tmp_path: Path) -> None:
    import wave
    from unittest.mock import patch
    import numpy as np
    from core.domain.models import VocalSeparationResult
    from core.infra.media.vocal_separator import HtDemucsAdapter, VocalSeparatorRegistry
    from core.service.vocal_separation_service import VocalSeparationService

    # 1) HtDemucsAdapter._write_instrumental(..., output_format="WAV") writes PCM16 WAV cleanly
    ht = HtDemucsAdapter(model_dir=tmp_path / "m")
    wav_out = ht._write_instrumental(np.zeros((2, 4410), dtype=np.float32), tmp_path / "wav_out", output_format="WAV")
    assert wav_out.suffix == ".wav" and wav_out.is_file()
    read_arr = ht._read_stereo_float32(wav_out)
    assert read_arr.shape == (2, 4410)

    # 2) Dense explicit intervals skip full stereo decode before adapter fallback + sparse forwards output_format="WAV"
    sr = 44100
    total_sec = 12.0
    src_wav = tmp_path / "dense_12s.wav"
    VocalSeparationService._write_stereo_wav_s16(
        src_wav,
        np.zeros((int(sr * total_sec), 2), dtype=np.float32),
        sr,
    )
    seen_formats: list[object] = []

    class _FmtAdapter:
        backend_id = "htdemucs"

        def is_available(self) -> bool:
            return True

        def separate(self, inp: Path, out_dir: Path, *, stem_id: str, cancel_check=None, output_format=None) -> VocalSeparationResult:
            seen_formats.append(output_format)
            out_dir.mkdir(parents=True, exist_ok=True)
            out_wav = out_dir / "instrumental.wav"
            VocalSeparationService._write_stereo_wav_s16(
                out_wav,
                np.zeros((int(sr * 2), 2), dtype=np.float32),
                sr,
            )
            return VocalSeparationResult(
                stem_id=stem_id,
                instrumental_path=out_wav,
                vocals_path=None,
                backend_id="htdemucs",
                model_name="htdemucs_test",
                duration_sec=total_sec,
                cached=False,
            )

    reg = VocalSeparatorRegistry(model_dir=tmp_path / "models2")
    reg.get = lambda _b="auto": _FmtAdapter()  # type: ignore[method-assign]
    svc = VocalSeparationService(reg, cache_dir=tmp_path / "stems2", progressive_min_duration_sec=999.0)

    with patch.object(svc, "_decode_audio_stereo_f32", side_effect=AssertionError("dense should skip decode")):
        res_dense = svc.start_separation(
            src_wav,
            media_identity="dense_skip_test",
            backend="htdemucs",
            run_async=False,
            speech_intervals=[(0.5, 11.5)],
            sparse_speech_only=True,
        )
    assert res_dense["status"] == "completed"
    assert seen_formats[-1] is None

    res_sparse = svc.start_separation(
        src_wav,
        media_identity="sparse_wav_fmt_test",
        backend="htdemucs",
        run_async=False,
        speech_intervals=[(2.0, 4.0)],
        sparse_speech_only=True,
    )
    assert res_sparse["status"] == "completed"
    assert seen_formats[-1] == "WAV"


def test_sparse_gating_skips_adapter_for_no_speech_chunk(tmp_path: Path) -> None:
    """알려진 발화가 현재 청크와 전혀 겹치지 않으면 보컬 분리 어댑터를 호출하지 않고 원음을 통과시킨다."""
    import numpy as np
    from core.infra.media.vocal_separator import VocalSeparatorRegistry
    from core.service.vocal_separation_service import VocalSeparationService

    adapter_calls = 0

    class _NoCallAdapter:
        backend_id = "htdemucs"

        def is_available(self) -> bool:
            return True

        def separate(self, inp: Path, out_dir: Path, *, stem_id: str, cancel_check=None, output_format=None):
            nonlocal adapter_calls
            adapter_calls += 1
            raise AssertionError("무발화 청크에서 어댑터가 호출되면 안 됩니다")

    sr2 = 44100
    silence_wav = tmp_path / "bgm_only_12s.wav"
    VocalSeparationService._write_stereo_wav_s16(
        silence_wav,
        np.full((int(sr2 * 12.0), 2), 0.05, dtype=np.float32),
        sr2,
    )
    reg2 = VocalSeparatorRegistry(model_dir=tmp_path / "models_nospeech")
    reg2.get = lambda _b="auto": _NoCallAdapter()  # type: ignore[method-assign]
    svc2 = VocalSeparationService(reg2, cache_dir=tmp_path / "stems_nospeech", progressive_min_duration_sec=999.0)
    res_nospeech = svc2.start_separation(
        silence_wav,
        media_identity="nospeech_chunk_test",
        backend="htdemucs",
        run_async=False,
        speech_intervals=[(30.0, 35.0)],
        sparse_speech_only=True,
    )
    assert res_nospeech["status"] == "completed"
    assert adapter_calls == 0
    inst_ns = svc2.get_stem_path(res_nospeech["stem_id"], "instrumental")
    assert inst_ns is not None and inst_ns.is_file()


# ══════════════════════════════════════════════════════════════════════════════
# [test_llama_cpp_adapter.py]
# ══════════════════════════════════════════════════════════════════════════════

import threading
from pathlib import Path
from typing import Any

import pytest

from config import AppSettings
from core.domain.models import PipelineOptions
from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator, _TranslationCapacityError, infer_gguf_filename
from core.infra.translation.local_llm_adapter import LocalLlmTranslator
from core.infra.translation.registry import TranslatorRegistry


@pytest.mark.parametrize(
    "model_name,reasoning_disabled",
    [
        ("unsloth/gemma-3-12b-it-GGUF", False),
        ("17slever17/translate-gemma-4-sub-e2b-GGUF", True),
    ],
)
def test_llama_cpp_fits_gpu_memory_and_reuses_server(
    tmp_path: Path, monkeypatch: Any, model_name: str, reasoning_disabled: bool,
) -> None:
    from types import SimpleNamespace

    tr = LlamaCppTranslator(model_name=model_name, runtime_dir=tmp_path)
    commands = []

    class Process:
        returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = 0

        def wait(self, **kwargs):
            return self.returncode

    class Client:
        def __init__(self, **kwargs):
            pass

        def get(self, url):
            return SimpleNamespace(status_code=200)

        def close(self):
            pass

    def spawn(cmd, **kwargs):
        commands.append(cmd)
        return Process()

    module = "core.infra.translation.llama_cpp_adapter"
    monkeypatch.setattr(f"{module}.select_device", lambda device: "cuda")
    monkeypatch.setattr(f"{module}.assign_to_process_job", lambda proc: None)
    monkeypatch.setattr(f"{module}.subprocess.Popen", spawn)
    monkeypatch.setattr(f"{module}.httpx.Client", Client)
    monkeypatch.setattr(f"{module}.release_cuda_memory", lambda: None)
    monkeypatch.setattr(tr, "_ensure_runtime_binary", lambda: tmp_path / "llama-server.exe")
    monkeypatch.setattr(tr, "_resolve_gguf_path", lambda: tmp_path / "model.gguf")
    try:
        first = tr._ensure_started()
        assert tr._ensure_started() == first
        assert len(commands) == 1
        cmd = commands[0]
        assert cmd[cmd.index("-ngl") + 1] == "auto"
        assert cmd[cmd.index("--fit-target") + 1] == "2048"
        assert ("--reasoning" in cmd) is reasoning_disabled
        if reasoning_disabled:
            assert cmd[cmd.index("--reasoning") + 1] == "off"
            assert cmd[cmd.index("--reasoning-budget") + 1] == "0"
    finally:
        tr.unload()


@pytest.mark.parametrize("message,devices,allow_cpu_fallback", [
    ("cudaMalloc failed: out of memory", ["cuda", "cpu"], True),
    ("unable to allocate CUDA0 buffer", ["cuda", "cpu"], True),
    ("invalid GGUF file", ["cuda"], True),
    ("cudaMalloc failed: out of memory", ["cuda"], False),
])
def test_llama_cpp_startup_only_retries_memory_errors_on_cpu(
    tmp_path: Path, monkeypatch: Any, message: str, devices: list[str], allow_cpu_fallback: bool,
) -> None:
    tr = LlamaCppTranslator(runtime_dir=tmp_path)
    seen = []
    monkeypatch.setattr("core.infra.translation.llama_cpp_adapter.select_device", lambda device: "cuda")
    monkeypatch.setattr(tr, "_ensure_runtime_binary", lambda: tmp_path / "llama-server.exe")
    monkeypatch.setattr(tr, "_resolve_gguf_path", lambda: tmp_path / "model.gguf")

    def start(exe, model, device):
        seen.append(device)
        if device == "cuda":
            raise RuntimeError(message)
        return "cpu-client", "cpu-url"

    monkeypatch.setattr(tr, "_start_server", start)
    if len(devices) == 2:
        assert tr._ensure_started(allow_cpu_fallback=allow_cpu_fallback) == ("cpu-client", "cpu-url")
    else:
        with pytest.raises(RuntimeError, match=message):
            tr._ensure_started(allow_cpu_fallback=allow_cpu_fallback)
    assert seen == devices


def test_registry_routes_gguf_to_llama_cpp_and_bnb_to_transformers(tmp_path: Path) -> None:
    settings = AppSettings(models_cache_dir=tmp_path / "models", llama_cpp_dir=tmp_path / "rt")
    registry = TranslatorRegistry(settings)

    gguf_tr = registry.get_translator(
        PipelineOptions(
            video_path=tmp_path / "v.mp4",
            translator_backend="llm_local",
            translator_model="unsloth/gemma-3-12b-it-GGUF",
        )
    )
    bnb_tr = registry.get_translator(
        PipelineOptions(
            video_path=tmp_path / "v.mp4",
            translator_backend="llm_local",
            translator_model="unsloth/gemma-3-12b-it-bnb-4bit",
        )
    )

    assert isinstance(gguf_tr.delegate, LlamaCppTranslator)
    assert gguf_tr._group_size == settings.live_gguf_group_size
    assert gguf_tr.is_loaded is False
    assert isinstance(bnb_tr.delegate, LocalLlmTranslator)
    assert gguf_tr.scheduler is bnb_tr.scheduler
    assert infer_gguf_filename("unsloth/gemma-3-12b-it-GGUF") == "gemma-3-12b-it-Q4_K_M.gguf"


def test_default_parallel_translation_keeps_each_cue_in_its_own_request(monkeypatch: Any) -> None:
    import json

    tr = LlamaCppTranslator()
    prompts = []
    lock = threading.Lock()

    def chat(messages, *, max_tokens, response_format=None, cache_prompt=False):
        assert cache_prompt is True
        assert response_format and response_format["type"] == "json_schema"
        prompt = messages[-1]["content"]
        with lock:
            prompts.append(prompt)
        assert "[Lines to translate (1)]" in prompt
        current = prompt.split("[Lines to translate (1)]\n1. ", 1)[1].split("\n", 1)[0]
        return json.dumps({"translations": [f"KO({current})"]}, ensure_ascii=False)

    monkeypatch.setattr(tr, "_ensure_started", lambda: (None, "http://test"))
    monkeypatch.setattr(tr, "_chat_complete", chat)
    cues = [f"CUE_{i}" for i in range(12)]
    assert tr.translate_batch(cues, source_lang="en", target_lang="ko") == [f"KO({cue})" for cue in cues]
    assert len(prompts) == len(cues)


@pytest.mark.parametrize("failure", ["input_limit", "server_limit", "output_limit", "bad_request"])
def test_request_capacity_errors_do_not_restart_parallel_server(monkeypatch: Any, failure: str) -> None:
    import httpx

    tr = LlamaCppTranslator(ctx_per_slot=1024)
    chats = []
    unloads = []

    def handler(request):
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "chat template"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * (1160 if failure == "input_limit" else 100)})
        chats.append(request)
        if failure == "server_limit":
            return httpx.Response(400, json={"error": {"message": "request exceeds the available context size"}})
        if failure == "bad_request":
            return httpx.Response(400, json={"error": {"message": "invalid sampler"}})
        return httpx.Response(200, json={"choices": [{
            "message": {"content": "1. truncated"}, "finish_reason": "length",
        }]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(tr, "_ensure_started", lambda: (client, "http://test"))
        monkeypatch.setattr(tr, "unload", lambda: unloads.append(True))
        expected = httpx.HTTPStatusError if failure == "bad_request" else _TranslationCapacityError
        with pytest.raises(expected):
            tr._chat_complete([{"role": "user", "content": "long request"}], max_tokens=192)
    assert not unloads
    assert len(chats) == (0 if failure == "input_limit" else 1)


def test_transport_disconnect_restarts_once(monkeypatch: Any) -> None:
    import httpx

    tr = LlamaCppTranslator()
    starts = []
    unloads = []
    failed = False

    def handler(request):
        nonlocal failed
        if not failed:
            failed = True
            raise httpx.ConnectError("disconnected", request=request)
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "1. 안녕"}, "finish_reason": "stop"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        def ensure():
            starts.append(True)
            tr._client = client
            return client, "http://test"

        monkeypatch.setattr(tr, "_ensure_started", ensure)
        monkeypatch.setattr(tr, "unload", lambda: unloads.append(True))
        try:
            assert tr._chat_complete([{"role": "user", "content": "hello"}], max_tokens=192) == "1. 안녕"
        finally:
            tr._client = None
    assert len(starts) == 2
    assert len(unloads) == 1


def test_long_groups_and_single_paragraphs_keep_order_and_row_count(monkeypatch: Any) -> None:
    import json
    import re

    tr = LlamaCppTranslator(group_size=10)
    accepted = []

    def chat(messages, *, max_tokens, response_format=None, cache_prompt=False):
        prompt = messages[-1]["content"]
        lines_section = prompt.split("[Lines to translate", 1)[1]
        rows = re.findall(r"^\d+\. (.*)$", lines_section, flags=re.M)
        # Simulate the model's actual capacity, including a very long prior row.
        context = prompt.split("[Previous Context - do NOT translate]\n", 1)[1].split("[Lines to translate", 1)[0]
        if sum(len(row) for row in rows) + len(context) > 75:
            raise _TranslationCapacityError("request exceeds available context size")
        accepted.extend(rows)
        return json.dumps({"translations": [f"KO({row})" for row in rows]}, ensure_ascii=False)

    monkeypatch.setattr(tr, "_chat_complete", chat)
    monkeypatch.setattr(tr, "_ensure_started", lambda: (None, "http://test"))
    rows = [f"WORD_{i} " * 14 for i in range(10)]
    out = tr.translate_batch(["", *rows, " "], source_lang="en", target_lang="ko", context_before=["prior " * 100])
    assert len(out) == 12
    assert out[0] == out[-1] == ""
    for index, translated in enumerate(out[1:-1]):
        assert translated.count(f"WORD_{index}") == 14
        assert not any(f"WORD_{other}" in translated for other in range(10) if other != index)
    assert len(accepted) > len(rows)  # Individual long rows were also split.


def test_llama_cpp_first_wave_uses_negotiated_slot_count(monkeypatch: Any) -> None:
    from core.infra.translation import llama_cpp_adapter

    translator = LlamaCppTranslator(parallel_groups=6)
    executor_type = llama_cpp_adapter.concurrent.futures.ThreadPoolExecutor
    worker_counts = []

    def start():
        translator._active_parallel_groups = 2

    def create_pool(*, max_workers: int):
        worker_counts.append(max_workers)
        return executor_type(max_workers=max_workers)

    monkeypatch.setattr(translator, "_ensure_started", start)
    monkeypatch.setattr(llama_cpp_adapter.concurrent.futures, "ThreadPoolExecutor", create_pool)
    assert translator._run_wave_parallel([0, 1, 2, 3], lambda item: [str(item)]) == ["0", "1", "2", "3"]
    assert worker_counts == [2]


def test_llama_cpp_translator_parallel_wave_context_empty_slots_and_split_retry(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    import json

    tr = LlamaCppTranslator(
        model_name="unsloth/gemma-3-12b-it-GGUF",
        cache_dir=tmp_path / "models",
        runtime_dir=tmp_path / "rt",
        group_size=10,
        parallel_groups=4,
    )

    seen_prompts: list[str] = []
    lock = threading.Lock()
    monkeypatch.setattr(tr, "_ensure_started", lambda: (object(), "http://127.0.0.1:1"))

    def fake_chat(
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
        response_format: Any = None,
        cache_prompt: bool = False,
    ) -> str:
        assert cache_prompt is True
        assert response_format and response_format["type"] == "json_schema"
        prompt = messages[-1]["content"]
        with lock:
            seen_prompts.append(prompt)
        lines = [ln for ln in prompt.splitlines() if ". LINE_" in ln]
        # 두 번째 10문장 그룹("[Lines to translate (10)]" + LINE_11 포함)은 일부러 개수 불일치 유도 -> 5+5 분할 재시도 검증
        if "[Lines to translate (10)]" in prompt and "1. LINE_11" in prompt:
            return json.dumps({"translations": ["불일치"]}, ensure_ascii=False)
        out_rows = [f"K_{row.split('.', 1)[1].strip()}" for row in lines]
        return json.dumps({"translations": out_rows}, ensure_ascii=False)

    monkeypatch.setattr(tr, "_chat_complete", fake_chat)

    inputs = ["   "] + [f"LINE_{i}" for i in range(1, 26)] + [""]
    out = tr.translate_batch(
        inputs,
        source_lang="ja",
        target_lang="ko",
        context_before=["PREV_A"],
    )

    assert len(out) == len(inputs)
    assert out[0] == ""
    assert out[-1] == ""
    assert out[1] == "K_LINE_1"
    assert out[11] == "K_LINE_11"
    assert out[25] == "K_LINE_25"

    # LINE_11 그룹에는 직전 그룹 마지막 문맥(LINE_10)이 포함되어 있어야 함
    group2_prompts = [p for p in seen_prompts if "1. LINE_11" in p]
    assert group2_prompts
    assert any("LINE_10" in p for p in group2_prompts)
    # 불일치로 인한 분할 재시도(5줄씩 2회)가 발생해야 함
    assert any("[Lines to translate (5)]" in p and "1. LINE_16" in p for p in seen_prompts)


def test_infer_gguf_filename_and_translategemma_prompt_routing(monkeypatch: Any) -> None:
    import json

    assert infer_gguf_filename("unsloth/gemma-3-12b-it-GGUF") == "gemma-3-12b-it-Q4_K_M.gguf"
    assert infer_gguf_filename("bullerwins/translategemma-12b-it-GGUF") == "translategemma-12b-it-Q4_K_M.gguf"
    assert infer_gguf_filename("17slever17/translate-gemma-4-sub-e2b-GGUF") == "translate_gemma4_sub-E2B-Q4_K_XL.gguf"
    assert infer_gguf_filename("mradermacher/translategemma-4b-it-GGUF") == "translategemma-4b-it.Q4_K_M.gguf"

    tr_single = LlamaCppTranslator(model_name="bullerwins/translategemma-12b-it-GGUF", group_size=1)
    calls: list[tuple[list[dict[str, str]], Any, bool]] = []
    monkeypatch.setattr(tr_single, "_ensure_started", lambda: (None, "http://127.0.0.1:1"))
    monkeypatch.setattr(
        tr_single,
        "_chat_complete",
        lambda messages, *, max_tokens, response_format=None, cache_prompt=False: (
            calls.append((messages, response_format, cache_prompt)) or "안녕하세요"
        ),
    )
    assert tr_single.translate_batch(["こんにちは"], source_lang="ja", target_lang="ko", glossary="東京=도쿄") == ["안녕하세요"]
    assert calls[0][1] is None
    assert calls[0][2] is True
    assert "Japanese (ja) to Korean (ko) translator" in calls[0][0][0]["content"]
    assert "東京=도쿄" in calls[0][0][0]["content"]

    tr_multi = LlamaCppTranslator(model_name="mradermacher/translategemma-4b-it-GGUF", group_size=2)
    multi_calls: list[Any] = []
    monkeypatch.setattr(tr_multi, "_ensure_started", lambda: (None, "http://127.0.0.1:1"))
    monkeypatch.setattr(
        tr_multi,
        "_chat_complete",
        lambda messages, *, max_tokens, response_format=None, cache_prompt=False: (
            multi_calls.append(response_format) or json.dumps({"translations": ["가", "나"]}, ensure_ascii=False)
        ),
    )
    assert tr_multi.translate_batch(["A", "B"], source_lang="en", target_lang="ko") == ["가", "나"]
    assert multi_calls[0]["json_schema"]["schema"]["properties"]["translations"]["minItems"] == 2


def test_json_schema_unsupported_falls_back_to_numbered_mode_over_http(monkeypatch: Any) -> None:
    import json
    import httpx

    tr = LlamaCppTranslator(group_size=2)
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 24})
        body = json.loads(request.content.decode("utf-8"))
        payloads.append(body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": {"message": "unsupported parameter: response_format json_schema"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "1. 첫째\n2. 둘째"}, "finish_reason": "stop"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(tr, "_ensure_started", lambda: (client, "http://test"))
        out = tr.translate_batch(["one", "two"], source_lang="en", target_lang="ko")
        refined = tr.refine_batch(["one", "two"], out, source_lang="en", target_lang="ko")

    assert out == ["첫째", "둘째"]
    assert refined == ["첫째", "둘째"]
    assert tr._json_schema_supported is False
    assert payloads[0]["cache_prompt"] is True
    assert "response_format" in payloads[0]
    assert "response_format" not in payloads[1]
    assert "response_format" not in payloads[2]


def test_parse_json_translation_output_and_schema_builder() -> None:
    from core.infra.translation.prompt_utils import build_subtitle_json_schema, parse_json_translation_output

    schema = build_subtitle_json_schema(3)
    arr_spec = schema["json_schema"]["schema"]["properties"]["translations"]
    assert arr_spec["minItems"] == 3
    assert arr_spec["maxItems"] == 3
    assert arr_spec["items"]["type"] == "object"
    assert arr_spec["items"]["required"] == ["id", "text"]

    # ID-매핑 응답: 순서가 뒤바뀌어도 id 기준 1:1 정렬 복원 + 대안 주석('(or ...)')/중복 구두점('?.') 제거
    keyed_ok = '{"translations": [{"id": 2, "text": "<잘 가>"}, {"id": 1, "text": "뭐 했어? (or 뭐 했니?)"}, {"id": 3, "text": "고마워?."}]}'
    assert parse_json_translation_output(keyed_ok, 3) == ["뭐 했어?", "잘 가", "고마워?"]
    # 중복/누락/범위초과/bool id/빈 텍스트 거부
    assert parse_json_translation_output('{"translations": [{"id": 1, "text": "a"}, {"id": 1, "text": "b"}]}', 2) is None
    assert parse_json_translation_output('{"translations": [{"id": 1, "text": "a"}, {"id": 3, "text": "b"}]}', 2) is None
    assert parse_json_translation_output('{"translations": [{"id": true, "text": "a"}]}', 1) is None
    assert parse_json_translation_output('{"translations": [{"id": 1, "text": "   "}]}', 1) is None

    # 레거시 문자열 배열 호환성 유지
    assert parse_json_translation_output('{"translations": ["<안녕>", "잘 가", "고마워"]}', 3) == ["안녕", "잘 가", "고마워"]
    assert parse_json_translation_output('{"translations": ["둘뿐"]}', 2) is None
    assert parse_json_translation_output('{"translations": ["안녕", "   "]}', 2) is None
    assert parse_json_translation_output("not json", 1) is None


def test_llama_cpp_runtime_profile_and_vram_reconfigure(tmp_path: Path, monkeypatch: Any) -> None:
    import sys
    import httpx
    from core.infra.translation import llama_cpp_adapter

    rt_dir = tmp_path / "rt"
    rt_dir.mkdir(parents=True, exist_ok=True)
    exe_name = "llama-server.exe" if sys.platform.startswith("win") else "llama-server"
    (rt_dir / exe_name).write_bytes(b"")
    gguf_file = tmp_path / "dummy.gguf"
    gguf_file.write_bytes(b"GGUF")

    profile_state = {
        "hybrid": False,
        "cmds": [],
    }

    class _DummyProc:
        def __init__(self) -> None:
            self.returncode = None

        def poll(self):
            return self.returncode

        def terminate(self) -> None:
            self.returncode = 0

        def wait(self, timeout: Any = None) -> int:
            self.returncode = 0
            return 0

    def fake_popen(cmd: list[str], **kwargs: Any) -> _DummyProc:
        profile_state["cmds"].append(list(cmd))
        return _DummyProc()

    class _DummyClient:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def get(self, url: str) -> Any:
            return httpx.Response(200, json={"status": "ok"})

        def close(self) -> None:
            pass

    monkeypatch.setattr(llama_cpp_adapter.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(llama_cpp_adapter.httpx, "Client", _DummyClient)
    monkeypatch.setattr(llama_cpp_adapter, "assign_to_process_job", lambda proc: True)

    def _dynamic_profile() -> dict[str, Any]:
        if profile_state["hybrid"]:
            return {
                "parallel_groups": 2,
                "ctx_per_slot": 1536,
                "fit_target_mb": 4600,
                "gpu_layers": None,
                "hybrid_mode": True,
            }
        return {
            "parallel_groups": 3,
            "ctx_per_slot": 1536,
            "fit_target_mb": 4500,
            "gpu_layers": None,
            "hybrid_mode": False,
        }

    tr = LlamaCppTranslator(
        model_name=str(gguf_file),
        device="cuda",
        runtime_dir=rt_dir,
        parallel_groups=4,
        ctx_per_slot=2048,
        runtime_profile_fn=_dynamic_profile,
    )
    try:
        tr._start_server(rt_dir / exe_name, gguf_file, "cuda")
        cmd1 = profile_state["cmds"][-1]
        assert cmd1[cmd1.index("-ngl") + 1] == "auto"
        assert cmd1[cmd1.index("--fit-target") + 1] == "4500"
        assert cmd1[cmd1.index("-np") + 1] == "3"
        assert tr.is_hybrid_offload_active is False

        # Qwen3 공존 전환 요청 시 기존 서버를 해제하고 다음 기동 시 RAM 하이브리드 프로파일 적용
        profile_state["hybrid"] = True
        assert tr.reconfigure_for_vram_headroom() is True
        assert tr.is_loaded is False

        tr._start_server(rt_dir / exe_name, gguf_file, "cuda")
        cmd2 = profile_state["cmds"][-1]
        assert cmd2[cmd2.index("-ngl") + 1] == "auto"
        assert cmd2[cmd2.index("--fit-target") + 1] == "4600"
        assert cmd2[cmd2.index("-np") + 1] == "2"
        assert cmd2[cmd2.index("-c") + 1] == "3072"
        assert tr.is_hybrid_offload_active is True
    finally:
        tr.unload()


def test_translategemma_hyphen_match_and_shift_split_guard(monkeypatch: Any) -> None:
    import json
    from core.infra.translation.prompt_utils import detect_context_echo_or_shift, is_translategemma_model

    assert is_translategemma_model("17slever17/translate-gemma-4-sub-e2b-GGUF") is True
    assert detect_context_echo_or_shift(
        ["is really handy.", "So I wanted a 35mm lens."],
        ["그래서 저는 35mm F2까지 찍을 수 있는 렌즈를 오랫동안 찾고 있었어요.", "이런 렌즈가 필요했어요."],
        None,
    ) is True

    tr = LlamaCppTranslator(model_name="17slever17/translate-gemma-4-sub-e2b-GGUF", group_size=2)
    monkeypatch.setattr(tr, "_ensure_started", lambda: (None, "http://127.0.0.1:1"))

    def fake_chat(messages, *, max_tokens, response_format=None, cache_prompt=False):
        content = messages[-1]["content"]
        if response_format is not None:
            # 2줄 일괄 응답에서 1번 슬롯이 2번 내용으로 밀린 비정상 출력 모사
            return json.dumps(
                {"translations": ["그래서 저는 35mm F2까지 찍을 수 있는 렌즈를 오랫동안 찾고 있었어요.", "이런 렌즈가 필요했어요."]},
                ensure_ascii=False,
            )
        if "is really handy." in content:
            return "정말 유용해요."
        return "그래서 35mm 렌즈를 오래 찾았어요."

    monkeypatch.setattr(tr, "_chat_complete", fake_chat)
    res = tr.translate_batch(
        ["is really handy.", "So I wanted a 35mm lens."],
        source_lang="en",
        target_lang="ko",
    )
    assert res == ["정말 유용해요.", "그래서 35mm 렌즈를 오래 찾았어요."]

    # 경량 E2B 모델의 Reflection 검수는 다중 줄 슬롯 밀림 방지를 위해 1줄씩 수행
    ref_calls: list[int] = []

    def fake_refine_chat(messages, *, max_tokens, response_format=None, cache_prompt=False):
        ref_calls.append(response_format["json_schema"]["schema"]["properties"]["translations"]["minItems"])
        user_txt = messages[-1]["content"]
        pairs_part = user_txt.split("[Pairs to review", 1)[-1]
        if "is really handy." in pairs_part:
            return json.dumps({"translations": ["정말 편리해요."]}, ensure_ascii=False)
        return json.dumps({"translations": ["그래서 35mm 렌즈를 오래 찾고 있었어요."]}, ensure_ascii=False)

    monkeypatch.setattr(tr, "_chat_complete", fake_refine_chat)
    refined = tr.refine_batch(
        ["is really handy.", "So I wanted a 35mm lens."],
        res,
        source_lang="en",
        target_lang="ko",
    )
    assert ref_calls == [1, 1]
    assert refined == ["정말 편리해요.", "그래서 35mm 렌즈를 오래 찾고 있었어요."]


def test_registry_caps_e2b_group_size_to_one_and_concise_dubbing_prompt(tmp_path: Path) -> None:
    from core.domain.models import AsrSegment
    from core.infra.translation.prompt_utils import build_asr_line_hints, build_json_translation_messages

    settings = AppSettings(models_cache_dir=tmp_path / "models", llama_cpp_dir=tmp_path / "rt")
    registry = TranslatorRegistry(settings)
    e2b_tr = registry.get_translator(
        PipelineOptions(
            video_path=tmp_path / "v.mp4",
            translator_backend="llm_local",
            translator_model="17slever17/translate-gemma-4-sub-e2b-GGUF",
        )
    )
    assert e2b_tr.delegate._group_size == 1

    hints = build_asr_line_hints(
        [AsrSegment(1, 0.0, 2.0, "So what I thought I'd do is talk a bit about it.", language="en")],
        target_lang="ko",
        concise_dubbing=True,
    )
    msgs = build_json_translation_messages(
        ["So what I thought I'd do is talk a bit about it."],
        src_name="English",
        tgt_name="Korean",
        line_hints=hints,
    )
    assert "[Dubbing Conciseness ON]" in msgs[0]["content"]
    assert "spoken" in msgs[1]["content"]


def test_llama_cpp_condense_for_dubbing_batch_json_and_fallback(monkeypatch: Any) -> None:
    import json

    tr = LlamaCppTranslator(group_size=4)
    seen_prompts: list[str] = []

    def fake_chat(messages, *, max_tokens, response_format=None, cache_prompt=False):
        seen_prompts.append(messages[-1]["content"])
        return json.dumps(
            {"translations": [{"id": 1, "text": "여기 풍경 끝내주네!"}]},
            ensure_ascii=False,
        )

    monkeypatch.setattr(tr, "_chat_complete", fake_chat)
    out = tr.condense_for_dubbing_batch(
        [
            {
                "index": 0,
                "src": "It really looks awesome out here.",
                "draft": "바깥 풍경이 정말로 말도 안 되게 멋져 보이네요.",
                "sec": 2.0,
                "spoken_len": 19,
                "budget": 11,
                "register": "casual",
            }
        ],
        source_lang="en",
        target_lang="ko",
    )
    assert out == ["여기 풍경 끝내주네!"]
    assert "Target <= 11 spoken syllables" in seen_prompts[0]


def test_scheduled_e2b_concise_dubbing_does_not_deadlock_on_group_callback(tmp_path: Path, monkeypatch: Any) -> None:
    import json
    from core.domain.models import AsrSegment
    from core.infra.repository.sqlite_cache import SqliteTranslationCache
    from core.infra.translation.scheduling import ScheduledTranslator, TranslationScheduler
    from core.service.translation_helper import translate_chunk_with_cache

    delegate = LlamaCppTranslator(group_size=1, parallel_groups=3)
    scheduler = TranslationScheduler()
    scheduled = ScheduledTranslator(delegate, scheduler, lambda: None)
    cache = SqliteTranslationCache(tmp_path / "e2b_deadlock_guard.db")

    monkeypatch.setattr(delegate, "_ensure_started", lambda: (None, "http://test"))

    def fake_chat(messages, *, max_tokens, response_format=None, cache_prompt=False):
        sys_txt = messages[0]["content"]
        if "voice-dubbing script adapter" in sys_txt:
            return json.dumps({"translations": [{"id": 1, "text": "여기 진짜 끝내줘!"}]}, ensure_ascii=False)
        return json.dumps(
            {"translations": [{"id": 1, "text": "여기는 바깥 풍경이 정말 말도 안 되게 멋지네요."}]},
            ensure_ascii=False,
        )

    monkeypatch.setattr(delegate, "_chat_complete", fake_chat)

    segs = [
        AsrSegment(1, 0.0, 2.0, "Hello everyone welcome to TED.", language="en"),
        AsrSegment(2, 2.2, 4.2, "Let us talk about AI today.", language="en"),
    ]
    emitted: list[str] = []
    out = translate_chunk_with_cache(
        segs,
        scheduled,
        cache,
        source_lang="en",
        target_lang="ko",
        model_cache_key="e2b-reentrant",
        use_cache=True,
        context_before=[],
        concise_dubbing=True,
        on_partial_translated=lambda subs: emitted.extend(s.translated_text for s in subs),
    )
    assert [s.translated_text for s in out] == ["여기 진짜 끝내줘!", "여기 진짜 끝내줘!"]
    assert emitted == ["여기 진짜 끝내줘!", "여기 진짜 끝내줘!"]
    assert scheduler.snapshot()["active"] is False


def test_translategemma_prompt_includes_readonly_context_and_register_rule() -> None:
    from core.infra.translation.prompt_utils import build_translategemma_translation_messages

    msgs = build_translategemma_translation_messages(
        ["and other pieces of plastic inside of it."],
        src_name="English",
        src_code="en",
        tgt_name="Korean",
        tgt_code="ko",
        context_before=["I lost all awareness of a purse with a wallet => 지갑이 들어있는 가방을 의식조차 못 했어."],
        line_hints=[{"sec": 1.9, "max_chars": 12, "speaker": "", "register": "casual", "concise": True}],
    )
    prompt_txt = msgs[0]["content"]
    assert "[Previous Korean Context - READ-ONLY" in prompt_txt
    assert "지갑이 들어있는 가방을 의식조차 못 했어." in prompt_txt
    assert "NEVER use stiff written narrative ~다" in prompt_txt


def test_index_translate_9b_filename_and_thinking_disabled_launch(tmp_path: Path, monkeypatch: Any) -> None:
    import core.infra.translation.llama_cpp_adapter as lc_mod

    assert infer_gguf_filename("IndexTeam/Index-Translate-9B-GGUF") == "Index-Translate-9B.Q4_K_M.gguf"

    captured_cmds: list[list[str]] = []

    class FakeProc:
        returncode = None

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    class FakeResp:
        status_code = 200

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def get(self, url):
            return FakeResp()

        def close(self):
            pass

    def fake_popen(cmd, **kwargs):
        captured_cmds.append(list(cmd))
        return FakeProc()

    monkeypatch.setattr(lc_mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(lc_mod.httpx, "Client", FakeClient)
    monkeypatch.setattr(lc_mod, "assign_to_process_job", lambda proc: None)
    monkeypatch.setattr(lc_mod, "release_cuda_memory", lambda: None)

    exe_path = tmp_path / "llama-server.exe"
    gguf_path = tmp_path / "Index-Translate-9B.Q4_K_M.gguf"
    exe_path.write_bytes(b"")
    gguf_path.write_bytes(b"")

    tr = LlamaCppTranslator(model_name="IndexTeam/Index-Translate-9B-GGUF", device="cuda")
    try:
        tr._start_server(exe_path, gguf_path, "cuda")
    finally:
        tr.unload()

    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert "--reasoning" in cmd and cmd[cmd.index("--reasoning") + 1] == "off"
    assert "--reasoning-budget" in cmd and cmd[cmd.index("--reasoning-budget") + 1] == "0"
    assert "--chat-template-kwargs" in cmd and cmd[cmd.index("--chat-template-kwargs") + 1] == '{"enable_thinking":false}'
    assert "-b" in cmd and cmd[cmd.index("-b") + 1] == "2048"
    assert "-ub" in cmd and cmd[cmd.index("-ub") + 1] == "1024"


def test_detect_context_echo_catches_partial_clause_leak_without_false_positive() -> None:
    from core.infra.translation.prompt_utils import detect_context_echo_or_shift

    ctx = ["If you place a massive object like the sun => 태양처럼 거대한 물체를 놓으면"]
    # 앞 문맥의 절('태양처럼 거대한 물체를 놓으면')이 관련 없는 다음 문장 앞머리에 섞여 팽창된 경우 감지
    assert (
        detect_context_echo_or_shift(
            ["Its mass warps the space around it,"],
            ["태양처럼 거대한 물체를 놓으면, 그 질량이 주변 공간을 휘게 만들지."],
            ctx,
        )
        is True
    )
    # 반대로 원문 자체가 앞 문장과 단어를 겹치며 유사하게 반복된 경우는 오탐하지 않음
    assert (
        detect_context_echo_or_shift(
            ["If you place a massive object like the sun nearby,"],
            ["태양처럼 거대한 물체를 가까이 놓으면."],
            ctx,
        )
        is False
    )


def test_registry_before_work_evicts_idle_summary_sidecar_under_tight_vram(tmp_path: Path, monkeypatch: Any) -> None:
    from types import SimpleNamespace
    from config import AppSettings
    from core.domain.models import PipelineOptions
    from core.infra.translation.registry import TranslatorRegistry

    settings = AppSettings(models_cache_dir=str(tmp_path))
    reg = TranslatorRegistry(settings)
    monkeypatch.setattr("core.runtime_env.get_gpu_status", lambda refresh=True: SimpleNamespace(cuda_available=True, free_vram_mb=6100))

    sidecar = reg.get_summary_sidecar("unsloth/Qwen3-4B-Instruct-2507-GGUF")
    evict_calls: list[str] = []
    monkeypatch.setattr(type(sidecar.delegate), "is_loaded", property(lambda self: True))
    monkeypatch.setattr(sidecar.delegate, "unload", lambda: evict_calls.append("sidecar"))

    main_tr = reg.get_translator(
        PipelineOptions(
            video_path=tmp_path / "v.mp4",
            translator_backend="llm_local",
            translator_model="IndexTeam/Index-Translate-9B-GGUF",
        )
    )
    monkeypatch.setattr(main_tr.delegate, "translate_batch", lambda texts, **kw: ["번역됨" for _ in texts])

    res = main_tr.translate_batch(["Hello."], source_lang="en", target_lang="ko")
    assert res == ["번역됨"]
    assert evict_calls == ["sidecar"]


def test_korean_subtitle_schema_attaches_cjk_exclusion_pattern_and_falls_back_cleanly(monkeypatch: Any) -> None:
    import json
    import httpx
    from core.infra.translation.prompt_utils import build_subtitle_json_schema

    ko_schema = build_subtitle_json_schema(1, target_lang="ko")
    ja_schema = build_subtitle_json_schema(1, target_lang="ja")
    assert "pattern" in ko_schema["json_schema"]["schema"]["properties"]["translations"]["items"]["properties"]["text"]
    assert "pattern" not in ja_schema["json_schema"]["schema"]["properties"]["translations"]["items"]["properties"]["text"]

    tr = LlamaCppTranslator(group_size=1)
    seen_patterns: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 24})
        body = json.loads(request.content.decode("utf-8"))
        text_prop = body["response_format"]["json_schema"]["schema"]["properties"]["translations"]["items"]["properties"]["text"]
        has_pat = "pattern" in text_prop
        seen_patterns.append(has_pat)
        if has_pat:
            return httpx.Response(400, json={"error": {"message": "schema pattern keyword unsupported"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"translations":[{"id":1,"text":"동의어야."}]}'}, "finish_reason": "stop"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(tr, "_ensure_started", lambda: (client, "http://test"))
        out = tr.translate_batch(["They are synonyms."], source_lang="en", target_lang="ko")

    assert out == ["동의어야."]
    assert seen_patterns == [True, False]
    assert tr._schema_pattern_supported is False
    assert tr._json_schema_supported is True


def test_http_500_peg_native_error_retries_plain_without_disabling_schema(monkeypatch: Any) -> None:
    import json
    import httpx
    from core.infra.translation.prompt_utils import TranslationResponseError

    tr = LlamaCppTranslator(model_name="IndexTeam/Index-Translate-9B-GGUF", group_size=2)
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 24})
        body = json.loads(request.content.decode("utf-8"))
        payloads.append(body)
        if "response_format" in body:
            return httpx.Response(
                500,
                json={"error": {"code": 500, "message": "The model produced output that does not match the expected peg-native format"}},
            )
        return httpx.Response(200, json={"choices": [{"message": {"content": "1. 첫째 줄\n2. 둘째 줄"}, "finish_reason": "stop"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(tr, "_ensure_started", lambda: (client, "http://test"))
        out = tr.translate_batch(["one", "two"], source_lang="en", target_lang="ko")

    assert out == ["첫째 줄", "둘째 줄"]
    assert payloads[0].get("stop") == ["</think>", "</thought>"]
    assert "response_format" in payloads[0]
    assert "response_format" not in payloads[1]
    assert tr._json_schema_supported is True

    # 일반 모드에서도 500이 반복되면 원시 HTTPStatusError 대신 TranslationResponseError로 안전 래핑
    def always_500(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 24})
        return httpx.Response(500, text="internal server failure")

    with httpx.Client(transport=httpx.MockTransport(always_500)) as client:
        monkeypatch.setattr(tr, "_ensure_started", lambda: (client, "http://test"))
        with pytest.raises(TranslationResponseError):
            tr._chat_complete([{"role": "user", "content": "hi"}], max_tokens=64)


def test_http_500_peg_native_auto_disables_schema_after_repeated_failures(monkeypatch: Any) -> None:
    import json
    import httpx

    tr = LlamaCppTranslator(model_name="IndexTeam/Index-Translate-9B-GGUF", group_size=2)
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "template"})
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 24})
        body = json.loads(request.content.decode("utf-8"))
        payloads.append(body)
        if "response_format" in body:
            return httpx.Response(
                500,
                json={"error": {"code": 500, "message": "The model produced output that does not match the expected peg-native format"}},
            )
        return httpx.Response(200, json={"choices": [{"message": {"content": "1. 첫째 줄\n2. 둘째 줄"}, "finish_reason": "stop"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(tr, "_ensure_started", lambda: (client, "http://test"))
        for _ in range(2):
            out = tr.translate_batch(["one", "two"], source_lang="en", target_lang="ko")
            assert out == ["첫째 줄", "둘째 줄"]
        assert tr._json_schema_supported is False
        before_third = len(payloads)
        out3 = tr.translate_batch(["three", "four"], source_lang="en", target_lang="ko")
        assert out3 == ["첫째 줄", "둘째 줄"]
        # 3번째 호출부터는 500 실패 없이 단 1회 요청으로 즉시 성공해야 함
        assert len(payloads) - before_third == 1
        assert "response_format" not in payloads[-1]


def test_multigroup_output_limit_splits_immediately_and_preflight_fastpath(monkeypatch: Any) -> None:
    import json
    import httpx
    from core.infra.translation.llama_cpp_adapter import _TranslationOutputLimitError

    # 1) 다중 줄(_translate_group)에서 OutputLimit 발생 시 max_tokens*2 재시도 없이 즉시 2분할
    tr = LlamaCppTranslator(model_name="IndexTeam/Index-Translate-9B-GGUF", group_size=2)
    calls: list[list[str]] = []

    def fake_chat(messages: list[dict[str, str]], **kwargs: Any) -> str:
        prompt = messages[-1]["content"]
        if "[Lines to translate (2)]" in prompt:
            calls.append(["group2"])
            raise _TranslationOutputLimitError("length")
        calls.append(["single"])
        target_part = prompt.split("[Lines to translate", 1)[-1]
        idx = "첫째" if "alpha" in target_part else "둘째"
        return json.dumps({"translations": [{"id": 1, "text": idx}]}, ensure_ascii=False)

    monkeypatch.setattr(tr, "_chat_complete", fake_chat)
    out = tr.translate_batch(["alpha", "beta"], source_lang="en", target_lang="ko")
    assert out == ["첫째", "둘째"]
    assert calls == [["group2"], ["single"], ["single"]]

    # 2) 실전 프로세스(_proc is not None)에서는 짧은 요청의 /apply-template·/tokenize HTTP 선행 호출을 생략
    tr2 = LlamaCppTranslator(model_name="IndexTeam/Index-Translate-9B-GGUF", group_size=2)
    seen_paths: list[str] = []

    def fast_handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        return httpx.Response(200, json={"choices": [{"message": {"content": "1. 안녕"}, "finish_reason": "stop"}]})

    tr2._proc = object()  # type: ignore[assignment]
    try:
        with httpx.Client(transport=httpx.MockTransport(fast_handler)) as client:
            monkeypatch.setattr(tr2, "_ensure_started", lambda: (client, "http://test"))
            res = tr2._chat_complete([{"role": "user", "content": "hello world"}], max_tokens=192)
            assert res == "1. 안녕"
            assert seen_paths == ["/v1/chat/completions"]
    finally:
        tr2._proc = None


def test_registry_prefers_installed_9b_over_uninstalled_default(tmp_path: Path) -> None:
    models_dir = tmp_path / "models"
    snap = models_dir / "models--IndexTeam--Index-Translate-9B-GGUF" / "snapshots" / "rev1"
    snap.mkdir(parents=True, exist_ok=True)
    gguf_file = snap / "Index-Translate-9B.Q4_K_M.gguf"
    gguf_file.write_bytes(b"0" * (2 * 1024 * 1024))

    settings = AppSettings(
        models_cache_dir=models_dir,
        llama_cpp_dir=tmp_path / "rt",
        default_local_llm_model="unsloth/gemma-3-12b-it-GGUF",
    )
    registry = TranslatorRegistry(settings)
    tr = registry.get_translator(
        PipelineOptions(
            video_path=tmp_path / "v.mp4",
            translator_backend="llm_local",
            translator_model=None,
        )
    )
    assert tr.delegate._model_name == "IndexTeam/Index-Translate-9B-GGUF"


# ══════════════════════════════════════════════════════════════════════════════
# [test_local_llm_adapter.py]
# ══════════════════════════════════════════════════════════════════════════════

from typing import Any

from core.infra.translation.local_llm_adapter import LocalLlmTranslator


def test_parse_numbered_output_handles_exact_and_mismatch() -> None:
    parsed = LocalLlmTranslator._parse_numbered_output("1. 안녕하세요\n2. 반갑습니다", 2)
    assert parsed == ["안녕하세요", "반갑습니다"]

    assert LocalLlmTranslator._parse_numbered_output("1. 하나만 있음", 2) is None


def test_translate_batch_passes_context_and_preserves_empty_slots(monkeypatch: Any) -> None:
    translator = LocalLlmTranslator()
    captured_messages: list[list[dict[str, str]]] = []

    def fake_generate(messages: list[dict[str, str]], max_new_tokens: int) -> str:
        captured_messages.append(messages)
        return "1. 미나토구 말고는 잘 몰라요\n2. 연상이 아니면 안 돼요"

    monkeypatch.setattr(translator, "_generate_raw", fake_generate)

    result = translator.translate_batch(
        ["港区以外知らないかな", "   ", "年上じゃないと無理"],
        source_lang="ja",
        target_lang="ko",
        context_before=["直前の質問", "何歳が好き？"],
    )

    assert result == ["미나토구 말고는 잘 몰라요", "", "연상이 아니면 안 돼요"]
    assert len(captured_messages) == 1
    prompt_body = captured_messages[0][0]["content"]
    assert "直前の質問" in prompt_body
    assert "何歳が好き？" in prompt_body
    assert "1. 港区以外知らないかな" in prompt_body
    assert "2. 年上じゃないと無理" in prompt_body


def test_translate_batch_splits_and_retries_on_count_mismatch(monkeypatch: Any) -> None:
    translator = LocalLlmTranslator()
    calls: list[str] = []

    def fake_generate(messages: list[dict[str, str]], max_new_tokens: int) -> str:
        content = messages[0]["content"]
        calls.append(content)
        # 최초 2줄 요청은 의도적으로 1줄만 반환해 분할 재시도를 유도
        if "[Lines to translate (2)]" in content:
            return "1. 누락된 응답"
        if "1. LINE_A" in content:
            return "1. 첫째 줄"
        if "1. LINE_B" in content:
            return "1. 둘째 줄"
        return ""

    monkeypatch.setattr(translator, "_generate_raw", fake_generate)

    out = translator.translate_batch(
        ["LINE_A", "LINE_B"],
        source_lang="ja",
        target_lang="ko",
    )

    assert out == ["첫째 줄", "둘째 줄"]
    assert len(calls) == 3
    # 오른쪽 절반 재시도 시 왼쪽 문장("LINE_A")이 context_before로 전달되는지 확인
    assert "LINE_A" in calls[2]


def test_translate_many_parallel_batches_subgroups_preserves_context_and_retries_mismatch(
    monkeypatch: Any,
) -> None:
    translator = LocalLlmTranslator(group_size=12, parallel_groups=4)
    batch_waves: list[list[str]] = []
    seq_calls: list[str] = []

    def fake_batch(messages_list: list[list[dict[str, str]]], max_new_tokens: int = 400) -> list[str]:
        prompts = [msgs[0]["content"] for msgs in messages_list]
        batch_waves.append(prompts)
        out: list[str] = []
        for idx, p in enumerate(prompts):
            if idx == 1:
                # 두 번째 서브그룹만 의도적으로 줄 수 불일치 -> _translate_group 재시도 폴백 검증
                out.append("1. 불일치응답")
            else:
                lines = [ln for ln in p.splitlines() if ". J_" in ln]
                out.append("\n".join(f"{i}. 번역_{i}" for i in range(1, len(lines) + 1)))
        return out

    def fake_seq(messages: list[dict[str, str]], max_new_tokens: int = 400) -> str:
        prompt = messages[0]["content"]
        seq_calls.append(prompt)
        m_items = [ln for ln in prompt.splitlines() if ". J_" in ln]
        return "\n".join(f"{i}. 단건_{i}" for i in range(1, len(m_items) + 1))

    monkeypatch.setattr(translator, "_generate_raw_batch", fake_batch)
    monkeypatch.setattr(translator, "_generate_raw", fake_seq)

    sources = [f"J_{i}" for i in range(1, 26)]  # 12 + 12 + 1 = 25문장 -> 1개 웨이브(3그룹)
    out = translator.translate_batch(
        sources,
        source_lang="ja",
        target_lang="ko",
        context_before=["PREV_0"],
        context_after=["AFTER_BATCH"],
    )

    assert len(out) == 25
    assert len(batch_waves) == 1
    assert len(batch_waves[0]) == 3
    # 첫 번째 서브그룹 마지막 줄(J_12)이 두 번째 서브그룹 문맥으로 전달되어야 함
    assert "J_12" in batch_waves[0][1]
    assert "J_13" in batch_waves[0][0]
    assert "AFTER_BATCH" not in batch_waves[0][0]
    assert "AFTER_BATCH" in batch_waves[0][-1]
    assert out[0] == "번역_1"
    assert out[12] == "단건_1"
    assert out[24] == "번역_1"
    assert len(seq_calls) == 1


def test_translate_many_parallel_batch_exception_falls_back_sequential(monkeypatch: Any) -> None:
    translator = LocalLlmTranslator(group_size=12, parallel_groups=4)
    seq_calls: list[int] = []

    def fail_batch(messages_list: list[list[dict[str, str]]], max_new_tokens: int = 400) -> list[str]:
        raise RuntimeError("CUDA OOM simulated")

    def fake_seq(messages: list[dict[str, str]], max_new_tokens: int = 400) -> str:
        prompt = messages[0]["content"]
        m_items = [ln for ln in prompt.splitlines() if ". SRC_" in ln]
        seq_calls.append(len(m_items))
        return "\n".join(f"{i}. OK_{i}" for i in range(1, len(m_items) + 1))

    monkeypatch.setattr(translator, "_generate_raw_batch", fail_batch)
    monkeypatch.setattr(translator, "_generate_raw", fake_seq)

    out = translator.translate_batch(
        [f"SRC_{i}" for i in range(25)],
        source_lang="ja",
        target_lang="ko",
    )
    assert len(out) == 25
    assert all(item.startswith("OK_") for item in out)
    assert seq_calls == [12, 12, 1]
