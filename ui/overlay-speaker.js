(function (root) {
  "use strict";

  function normalizeSpeakerGender(gender) {
    const g = String(gender || "").trim().toLowerCase();
    return g === "male" || g === "female" ? g : "";
  }

  function hasMultipleSpeakers(segments) {
    const seenGenders = new Set();
    for (const s of segments || []) {
      const g = normalizeSpeakerGender(s?.speaker_gender);
      if (g) {
        seenGenders.add(g);
        if (seenGenders.size >= 2) return true;
      }
    }
    return false;
  }

  function speakerColorClass(speaker, speakerGender = "") {
    const g = normalizeSpeakerGender(speakerGender);
    if (g === "male") return "gender-male";
    if (g === "female") return "gender-female";
    return "gender-unset";
  }

  function isTtsAutoGenderMatching(opts) {
    const { ttsEnabled = false, ttsVoiceId = "auto" } = opts || {};
    return Boolean(ttsEnabled) && String(ttsVoiceId || "auto").trim().toLowerCase() === "auto";
  }

  /**
   * 영상 오버레이 자막 앞에 짧은 성별 접두(`남`/`여`)를 붙일지 판정합니다.
   * - AI 더빙이 켜져 있고 성우가 "auto(자동 남·여 매칭)"이며 남·여 화자가 함께 등장할 때만 표시합니다.
   */
  function shouldShowOverlaySpeakerPrefix(opts) {
    const { segments = [] } = opts || {};
    if (!isTtsAutoGenderMatching(opts)) {
      return false;
    }
    return hasMultipleSpeakers(segments);
  }

  /**
   * 영상 오버레이 첫 줄 앞에 인라인으로 붙는 성별 접두(`남` / `여`)를 반환합니다.
   */
  function formatOverlaySpeakerPrefix(seg) {
    if (!seg) return "";
    const g = normalizeSpeakerGender(seg.speaker_gender);
    if (g === "female") return "여";
    if (g === "male") return "남";
    return "";
  }

  /**
   * 자막 목록(실시간 자막 피드)에서 성별(`남자` / `여자`) 배지를 표시할지 판정합니다.
   * AI 더빙이 켜져 있고 '자동 (남·여 매칭)'일 때만 표시하며, 더빙 OFF·고정 성우 선택 시 숨깁니다.
   */
  function shouldShowTranscriptSpeakerBadge(opts) {
    return isTtsAutoGenderMatching(opts);
  }

  const api = {
    normalizeSpeakerGender,
    hasMultipleSpeakers,
    speakerColorClass,
    isTtsAutoGenderMatching,
    shouldShowOverlaySpeakerPrefix,
    shouldShowTranscriptSpeakerBadge,
    formatOverlaySpeakerPrefix,
  };
  root.SubstreamOverlaySpeaker = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(globalThis);
