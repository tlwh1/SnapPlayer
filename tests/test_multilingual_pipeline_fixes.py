"""다국어 자막 번역 실측 리포트(2026-12-02) 기반 공통/언어별 파이프라인 개선 회귀 테스트."""

from __future__ import annotations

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





