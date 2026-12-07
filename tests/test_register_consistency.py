"""한국어 자막 말투(존댓말/반말) 일관성 추적 및 비파괴적 어조 조화 검증."""

from __future__ import annotations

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

