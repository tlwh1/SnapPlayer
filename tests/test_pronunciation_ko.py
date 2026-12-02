"""한국어 TTS 구어체 숫자·단위·약어 발음 정규화 및 외부 JSON 규칙 관리 테스트."""

from __future__ import annotations

import json
from pathlib import Path

from core.infra.tts.korean_number_reader import (
    decimal_to_sino_ko,
    int_to_native_ko,
    int_to_sino_ko,
)
from core.infra.tts.pronunciation_ko import (
    get_pronunciation_rules,
    normalize_ko_tts_pronunciation,
)
from core.service.tts_dubbing_service import normalize_tts_text


def test_korean_number_primitives() -> None:
    assert int_to_sino_ko(0) == "영"
    assert int_to_sino_ko(1) == "일"
    assert int_to_sino_ko(10) == "십"
    assert int_to_sino_ko(251) == "이백오십일"
    assert int_to_sino_ko(1000) == "천"
    assert int_to_sino_ko(1600) == "천육백"
    assert int_to_sino_ko(2024) == "이천이십사"
    assert int_to_sino_ko(10000) == "만"
    assert int_to_sino_ko(12500) == "만 이천오백"
    assert int_to_sino_ko(100000000) == "일억"
    assert int_to_sino_ko(-5) == "마이너스 오"

    assert int_to_native_ko(1, determiner=True) == "한"
    assert int_to_native_ko(2, determiner=True) == "두"
    assert int_to_native_ko(3, determiner=True) == "세"
    assert int_to_native_ko(4, determiner=True) == "네"
    assert int_to_native_ko(20, determiner=True) == "스무"
    assert int_to_native_ko(21, determiner=True) == "스물한"
    assert int_to_native_ko(100, determiner=True) == "백"

    assert decimal_to_sino_ko("8", "3") == "팔 점 삼"
    assert decimal_to_sino_ko("0", "05") == "영 점 영오"
    assert decimal_to_sino_ko("1,234", "56") == "천이백삼십사 점 오육"


def test_page_and_counter_spoken_korean_normalization() -> None:
    # 사용자 보고 사례: 251페이지 -> 이백오십일 페이지 (오독 [이오십일페이지] 방지)
    assert normalize_tts_text("251페이지 봐봐.") == "이백오십일 페이지 봐봐."
    assert normalize_tts_text("251페이지를 열어줘.") == "이백오십일 페이지를 열어줘."
    assert normalize_tts_text("251 페이지에서 확인해.") == "이백오십일 페이지에서 확인해."

    # 고유어 수사 vs 한자어 수사 구분 및 '3개월' vs '3개' prefix 충돌 방지
    assert normalize_tts_text("3개월 동안 3개를 20살에 2시간 30분씩 먹었어.") == (
        "삼 개월 동안 세 개를 스무 살에 두 시간 삼십 분씩 먹었어."
    )
    assert normalize_tts_text("1번째는 쉽고 2번째는 100개야.") == "첫 번째는 쉽고 두 번째는 백 개야."

    # 한국어 달력 고유 발음 예외 (6월 -> 유월, 10월 -> 시월)
    assert normalize_tts_text("2024년 6월 10일과 10월 3일에 만나자.") == (
        "이천이십사 년 유월 십 일과 시월 삼 일에 만나자."
    )

    # 화면비 · 시각 · 비율 · 분수 · 금액 · 온도 · 해상도 · 배속
    assert normalize_tts_text("80/20 분포와 16:9 화면비, 3:45에 만나자.") == (
        "팔십 대 이십 분포와 십육 대 구 화면비, 세 시 사십오 분에 만나자."
    )
    assert normalize_tts_text("12,500원짜리 커피를 3/4만 마셨어.") == (
        "만 이천오백 원짜리 커피를 사 분의 삼만 마셨어."
    )
    assert normalize_tts_text("기온은 -5℃이고 1920x1080 해상도에서 2x 속도로 돌려.") == (
        "기온은 마이너스 오 도이고 천구백이십 바이 천팔십 해상도에서 두 배 속도로 돌려."
    )
    assert normalize_tts_text("1.5x 배속으로 251쪽을 보면서 30대 직장인 자동차 2대를 비교했어.") == (
        "일 점 오 배속으로 이백오십일 쪽을 보면서 삼십 대 직장인 자동차 두 대를 비교했어."
    )


def test_external_json_override_rules_extensibility(tmp_path: Path) -> None:
    override_json = tmp_path / "tts_pronunciation_overrides.json"
    override_json.write_text(
        json.dumps(
            {
                "acronyms": {"BRAW": "비로우"},
                "brand_terms": {"substream": "서브스트림"},
                "units": {"nits": "니트"},
                "sino_counters": ["니트", "스레드"],
                "custom_overrides": {"ProRes RAW": "프로레스 로우"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    rules = get_pronunciation_rules(override_path=override_json)
    out = normalize_ko_tts_pronunciation(
        "Substream은 BRAW와 ProRes RAW를 1000nits, 16스레드로 처리해.",
        rules=rules,
    )
    assert out == "서브스트림은 비로우와 프로레스 로우를 천 니트, 십육 스레드로 처리해."


def test_mixed_case_camera_and_ai_model_numbers() -> None:
    assert (
        normalize_tts_text("내 생각에 이 렌즈는 XT2나 XT3 같은 거에 진짜 딱 맞는 것 같아.")
        == "내 생각에 이 렌즈는 엑스티투나 엑스티쓰리 같은 거에 진짜 딱 맞는 것 같아."
    )
    assert (
        normalize_tts_text("X Pro 카메라 같은 거, X Pro2나 새로운 X Pro3 같은 건 별로 아니야.")
        == "엑스 프로 카메라 같은 거, 엑스 프로투나 새로운 엑스 프로쓰리 같은 건 별로 아니야."
    )
    assert (
        normalize_tts_text("후지필름 X-Pro2와 X-Pro3, X-T5, iPhone 16 Pro, Gemma3, Qwen3를 비교해봐.")
        == "후지필름 엑스 프로투와 엑스 프로쓰리, 엑스 티파이브, 아이폰 십육 프로, 젬마쓰리, 큐원쓰리를 비교해봐."
    )
    assert normalize_tts_text("insta360과 X 시리즈와 Z 마운트를 함께 써봐.") == (
        "인스타 삼육공과 엑스 시리즈와 지 마운트를 함께 써봐."
    )
    assert (
        normalize_tts_text("내 소니 A7R 5랑 A7R 6에도 잘 맞거든.")
        == "내 소니 에이세븐 알 파이브랑 에이세븐 알 식스에도 잘 맞거든."
    )
    assert normalize_tts_text("GPT 5와 알파 7이랑 아이폰 6도 지원하고 아이폰 3대를 샀어.") == (
        "지피티파이브와 알파 세븐이랑 아이폰 식스도 지원하고 아이폰 세 대를 샀어."
    )
    assert normalize_tts_text("I love photography") == "I love photography"


def test_ai_dev_camera_terms_and_decimal_versions_without_lexicon() -> None:
    assert normalize_tts_text("Context7 테스트") == "컨텍스트 세븐 테스트"
    assert normalize_tts_text("Context 7 테스트") == "컨텍스트 세븐 테스트"
    assert (
        normalize_tts_text("Gemini와 Gemini4와 Gemini 4 비교")
        == "제미나이와 제미나이 포와 제미나이 포 비교"
    )
    assert normalize_tts_text("제미나이4랑 제미나이 4") == "제미나이 포랑 제미나이 포"
    assert normalize_tts_text("NEON과 Mythos와 Anthropic") == "네온과 미도스와 앤트로픽"
    assert normalize_tts_text("Mac과 NAS 연결") == "맥과 나스 연결"
    assert normalize_tts_text("GPT-6.2") == "지피티 육점이"
    assert normalize_tts_text("GPT 6.2는 Claude 3.5 Sonnet과 비슷해") == (
        "지피티 육점이는 클로드 삼점오 소넷과 비슷해"
    )
    assert normalize_tts_text("DeepSeek R1과 Opus 4와 Cursor와 Docker와 MCP") == (
        "딥시크 알원과 오푸스 포와 커서와 도커와 엠씨피"
    )
    assert normalize_tts_text("Synology NAS와 NVMe와 CUDA와 GGUF") == (
        "시놀로지 나스와 엔브이엠이와 쿠다와 지지유에프"
    )
    assert normalize_tts_text("3D 말을 Three.js로 그리기와 Next.js 테스트") == (
        "쓰리디 말을 쓰리 제이에스로 그리기와 넥스트 제이에스 테스트"
    )
    assert normalize_tts_text("Hydrogen과 Carbon과 Argon과 Opus 4") == (
        "하이드로젠과 카본과 아르곤과 오푸스 포"
    )


def test_celestial_and_sector_alnum_designations_spell_digits_and_letters() -> None:
    # 1) 사용자 보고 사례: 184JF -> 백팔십사줴이제이에프(X) / 일팔사제이에프(O)
    assert (
        normalize_tts_text("우리 탐지기가 방금 184JF 구역에서 이상 현상을 포착했어.")
        == "우리 탐지기가 방금 일팔사제이에프 구역에서 이상 현상을 포착했어."
    )
    assert (
        normalize_tts_text("Sector 184JF와 2024YR4, 184J 구역 좌표를 확인해.")
        == "Sector 일팔사제이에프와 이영이사와이알사, 일팔사제이 구역 좌표를 확인해."
    )
    assert (
        normalize_tts_text("TOI-700d, K2-18b, HD 189733b, NGC 1275 관측")
        == "티오아이 칠영영 디, 케이투 일팔 비, 에이치디 일팔구칠삼삼 비, 엔지씨 일이칠오 관측"
    )

    # 2) 오탐 방지: 물리 단위·해상도·화폐·HD 영상·일반 숫자는 기존 규칙 보존
    assert normalize_tts_text("4K 60fps 100GB 35mm HD 1080p 영상과 12 구역 비교") == (
        "포케이 육십 프레임 백 기가바이트 삼십오 미리 에이치디 천팔십 피 영상과 십이 구역 비교"
    )


