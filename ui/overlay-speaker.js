(function (root) {
  "use strict";

  function hasMultipleSpeakers(segments) {
    const seen = new Set();
    for (const s of segments || []) {
      const spk = String(s?.speaker || "").trim();
      if (spk) {
        seen.add(spk);
        if (seen.size >= 2) return true;
      }
    }
    return false;
  }

  function speakerColorClass(speaker) {
    const clean = String(speaker || "").trim().toUpperCase();
    if (clean.startsWith("S") && /^\d+$/.test(clean.slice(1))) {
      const idx = ((Number(clean.slice(1)) - 1) % 6) + 1;
      return `spk-${idx}`;
    }
    return "spk-1";
  }

  /**
   * 영상 오버레이 자막 앞에 짧은 화자 접두를 붙일지 판정합니다.
   * - AI 더빙이 켜져 있을 때는 성우가 "auto"인 경우에만 표시 (특정 남/여 성우 고정 시 숨김)
   * - AI 더빙이 꺼져 있을 때는 화자 구분 옵션이 켜져 있고 다중 화자인 경우에만 표시
   */
  function shouldShowOverlaySpeakerPrefix(opts) {
    const {
      segments = [],
      ttsEnabled = false,
      ttsVoiceId = "auto",
      diarizationEnabled = true,
    } = opts || {};

    if (!hasMultipleSpeakers(segments)) {
      return false;
    }
    if (ttsEnabled) {
      return String(ttsVoiceId || "auto").trim().toLowerCase() === "auto";
    }
    return Boolean(diarizationEnabled);
  }

  /**
   * 영상 오버레이 첫 줄 앞에 인라인으로 붙는 초단축 화자 접두를 생성합니다.
   * 동일 성별 화자가 1명뿐이면 "남"/"여", 2명 이상이면 "남1"/"남2" 등으로 표기합니다.
   */
  function formatOverlaySpeakerPrefix(seg, segments = []) {
    if (!seg) return "";
    const spkClean = String(seg.speaker || "").trim().toUpperCase();
    const g = String(seg.speaker_gender || "").trim().toLowerCase();
    if (!spkClean && !g) return "";

    if (g === "male" || g === "female") {
      const gPrefix = g === "female" ? "여" : "남";
      const sameGenderOrder = [];
      for (const item of segments || []) {
        const itemG = String(item?.speaker_gender || "").trim().toLowerCase();
        const itemSpk = String(item?.speaker || "").trim().toUpperCase();
        if (itemG === g && itemSpk && !sameGenderOrder.includes(itemSpk)) {
          sameGenderOrder.push(itemSpk);
        }
      }
      if (sameGenderOrder.length <= 1 || !spkClean) {
        return gPrefix;
      }
      const ord = sameGenderOrder.indexOf(spkClean);
      return ord >= 0 ? `${gPrefix}${ord + 1}` : gPrefix;
    }

    if (spkClean.startsWith("S") && /^\d+$/.test(spkClean.slice(1))) {
      return `화${Number(spkClean.slice(1))}`;
    }
    return spkClean.slice(0, 3);
  }

  /**
   * 자막 목록(실시간 자막 피드)에서 화자 배지·인라인 토글 버튼을 표시할지 판정합니다.
   * - 실시간 경량 화자 분리(`diarizationEnabled`)가 체크되어 있거나
   * - AI 더빙이 화자 기반 자동 매칭/복제 모드(`auto` / `clone` / `qwen3_clone`)로 켜져 있을 때만 표시합니다.
   * 그 외(화자 분리 미체크 + 더빙 미사용 또는 단일 성우 고정)에는 목록에 불필요한 화자 표시를 숨깁니다.
   */
  function shouldShowTranscriptSpeakerBadge(opts) {
    const {
      diarizationEnabled = false,
      ttsEnabled = false,
      ttsEngine = "supertonic",
      ttsVoiceId = "auto",
    } = opts || {};

    if (diarizationEnabled) {
      return true;
    }
    if (!ttsEnabled) {
      return false;
    }
    const eng = String(ttsEngine || "supertonic").trim().toLowerCase();
    const voice = String(ttsVoiceId || "auto").trim().toLowerCase();
    return eng === "qwen3_clone" || voice === "auto" || voice === "clone";
  }

  const api = {
    hasMultipleSpeakers,
    speakerColorClass,
    shouldShowOverlaySpeakerPrefix,
    shouldShowTranscriptSpeakerBadge,
    formatOverlaySpeakerPrefix,
  };
  root.SubstreamOverlaySpeaker = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(globalThis);
