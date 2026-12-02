"""일본어 목표 번역의 경어체(です/ます vs 보통체) 및 1인칭 대명사(私/僕/俺) 일관성 추적·검증 모듈.

한국어→일본어 등 일본어 출력 자막에서 동일 화자가 한 영상 안에서
`僕`과 `私`를 오가거나 `です/ます`와 반말을 임의로 혼용하는 현상을 탐지하고
선별 검수(Quality Gate) 및 배치 간 일관성 추적으로 제어합니다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Optional, Sequence

from core.infra.translation.register_policy import JA_CASUAL_END_RE, JA_POLITE_END_RE

_JA_POLITE_BODY_RE = re.compile(
    r"(?:です|ます|ません|でした|ましょう|でしょうか|ございます|ください|いただき|おりま(?:す|せん))"
)
_JA_CASUAL_BODY_RE = re.compile(
    r"(?:だ(?:よ|ね|ろ|ろう|わ)?|じゃん|(?:し|っ)?て(?:る|た)[よね]?|かな|する[よね]?|しない[よね]?|ない[よね]?|った[よね]?)[。．.?!！？」』\s]*$"
)

# 일본어 1인칭 대명사 정규화 패턴 (문맥 내 독립 1인칭 지시만 추출)
_JA_PRONOUN_WATASHI_RE = re.compile(r"(?<![一-龥ぁ-んァ-ヶ])(?:私|わたし|わたくし)(?:は|が|も|の|を|に|と|へ|って|たち)?")
_JA_PRONOUN_BOKU_RE = re.compile(r"(?<![一-龥ぁ-んァ-ヶ])(?:僕|ぼく)(?:は|が|も|の|を|に|と|へ|って|たち)?")
_JA_PRONOUN_ORE_RE = re.compile(r"(?<![一-龥ぁ-んァ-ヶ])(?:俺|おれ)(?:は|が|も|の|を|に|と|へ|って|たち)?")

_CANONICAL_PRONOUN_TEXT: dict[str, str] = {
    "watashi": "私",
    "boku": "僕",
    "ore": "俺",
}
_JA_STANDALONE_PRONOUN_RE = re.compile(
    r"(?<![一-龥ぁ-んァ-ヶ])(私|わたし|わたくし|僕|ぼく|俺|おれ)(?=(?:は|が|も|の|を|に|と|へ|って|たち|達|[、。,.?!\s]|$))"
)


def harmonize_japanese_first_person(text: str, target_pronoun: Optional[str]) -> str:
    """확정된 화자 1인칭 대명사('watashi'/'boku'/'ore')에 맞춰 단독 1인칭 표기를 일관화합니다."""
    clean = str(text or "")
    target_surface = _CANONICAL_PRONOUN_TEXT.get(str(target_pronoun or "").strip().lower())
    if not clean or not target_surface:
        return clean
    return _JA_STANDALONE_PRONOUN_RE.sub(target_surface, clean)


def detect_japanese_register(text: str) -> Optional[str]:
    """일본어 자막 문장의 말투('polite' | 'casual' | None)를 판별합니다."""
    clean = str(text or "").strip()
    if not clean:
        return None
    if JA_POLITE_END_RE.search(clean) or _JA_POLITE_BODY_RE.search(clean):
        return "polite"
    if JA_CASUAL_END_RE.search(clean) or _JA_CASUAL_BODY_RE.search(clean):
        return "casual"
    return None


def detect_japanese_first_person(text: str) -> Optional[str]:
    """일본어 문장에 쓰인 1인칭 대명사('watashi' | 'boku' | 'ore' | None)를 판별합니다."""
    clean = str(text or "").strip()
    if not clean:
        return None
    found: set[str] = set()
    if _JA_PRONOUN_WATASHI_RE.search(clean):
        found.add("watashi")
    if _JA_PRONOUN_BOKU_RE.search(clean):
        found.add("boku")
    if _JA_PRONOUN_ORE_RE.search(clean):
        found.add("ore")
    if len(found) == 1:
        return next(iter(found))
    return None


def check_japanese_style_risks(
    text: str,
    *,
    expected_register: Optional[str] = None,
    expected_pronoun: Optional[str] = None,
) -> list[str]:
    """일본어 번역문이 기대 말투 또는 화자 1인칭 대명사와 충돌하는지 검사합니다."""
    risks: list[str] = []
    clean = str(text or "").strip()
    if not clean:
        return risks

    exp_reg = (expected_register or "").strip().lower()
    if exp_reg in {"polite", "casual"}:
        actual_reg = detect_japanese_register(clean)
        if actual_reg is not None and actual_reg != exp_reg:
            risks.append("register_mismatch")

    exp_pron = (expected_pronoun or "").strip().lower()
    if exp_pron in _CANONICAL_PRONOUN_TEXT:
        actual_pron = detect_japanese_first_person(clean)
        # 한 문장 안에 복수 1인칭이 섞였거나, 확정된 화자 1인칭과 다른 1인칭이 등장한 경우
        has_watashi = bool(_JA_PRONOUN_WATASHI_RE.search(clean))
        has_boku = bool(_JA_PRONOUN_BOKU_RE.search(clean))
        has_ore = bool(_JA_PRONOUN_ORE_RE.search(clean))
        if (has_watashi + has_boku + has_ore) > 1 or (actual_pron is not None and actual_pron != exp_pron):
            risks.append("pronoun_drift")
    return risks


def format_japanese_pronoun_label(pronoun_key: Optional[str]) -> str:
    """내부 1인칭 키('watashi'/'boku'/'ore')를 프롬프트 표기용 한자로 변환합니다."""
    return _CANONICAL_PRONOUN_TEXT.get(str(pronoun_key or "").strip().lower(), "")


@dataclass
class SpeakerJapaneseStyleTracker:
    """화자별 일본어 말투(です/ます vs 보통체) 및 1인칭 대명사 일관성 추적기."""

    reg_counts: dict[str, dict[str, int]] = field(default_factory=dict)
    pronoun_counts: dict[str, dict[str, int]] = field(default_factory=dict)
    locked_reg: dict[str, str] = field(default_factory=dict)
    locked_pronoun: dict[str, str] = field(default_factory=dict)
    preferred_register: str = "auto"

    @staticmethod
    def _norm_speaker(speaker: str) -> str:
        clean = (speaker or "").strip()
        return clean if clean else "_default"

    def observe_batch(
        self,
        speakers: Sequence[str],
        japanese_texts: Sequence[str],
    ) -> None:
        """확정된 일본어 번역 배치에서 화자별 경어체와 1인칭 대명사 우세 패턴을 학습·잠금합니다."""
        for idx, txt in enumerate(japanese_texts):
            key = self._norm_speaker(speakers[idx] if idx < len(speakers) else "")
            reg = detect_japanese_register(txt)
            if reg in ("polite", "casual"):
                bucket = self.reg_counts.setdefault(key, {"polite": 0, "casual": 0})
                bucket[reg] += 1
                if key not in self.locked_reg and max(bucket.values()) >= 2 and abs(bucket["polite"] - bucket["casual"]) >= 2:
                    self.locked_reg[key] = "polite" if bucket["polite"] > bucket["casual"] else "casual"

            pron = detect_japanese_first_person(txt)
            if pron in _CANONICAL_PRONOUN_TEXT:
                p_bucket = self.pronoun_counts.setdefault(key, {"watashi": 0, "boku": 0, "ore": 0})
                p_bucket[pron] += 1
                if key not in self.locked_pronoun:
                    # 1인칭은 영상 내 화자 정체성이므로 첫 명확 출현 또는 우세 표본 기준으로 빠르게 고정
                    top_key = max(p_bucket, key=lambda k: p_bucket[k])
                    if p_bucket[top_key] >= 1:
                        self.locked_pronoun[key] = top_key

    def get_register_hint(self, speaker: str = "") -> Optional[str]:
        pref = (self.preferred_register or "auto").strip().lower()
        if pref in ("polite", "casual"):
            return pref
        key = self._norm_speaker(speaker)
        if key in self.locked_reg:
            return self.locked_reg[key]
        bucket = self.reg_counts.get(key)
        if bucket:
            if bucket.get("polite", 0) > bucket.get("casual", 0):
                return "polite"
            if bucket.get("casual", 0) > bucket.get("polite", 0):
                return "casual"
        return None

    def get_pronoun_hint(self, speaker: str = "") -> Optional[str]:
        key = self._norm_speaker(speaker)
        if key in self.locked_pronoun:
            return self.locked_pronoun[key]
        bucket = self.pronoun_counts.get(key)
        if bucket:
            top_key = max(bucket, key=lambda k: bucket[k])
            if bucket[top_key] > 0:
                return top_key
        return None

    def harmonize_batch(
        self,
        speakers: Sequence[str],
        japanese_texts: Sequence[str],
    ) -> list[str]:
        """배치 내 일본어 대사의 1인칭 대명사를 화자별 잠금 값으로 일관화합니다."""
        out: list[str] = []
        for idx, txt in enumerate(japanese_texts):
            spk = speakers[idx] if idx < len(speakers) else ""
            hint = self.get_pronoun_hint(spk)
            out.append(harmonize_japanese_first_person(txt, hint) if hint else txt)
        return out
