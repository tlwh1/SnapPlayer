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
