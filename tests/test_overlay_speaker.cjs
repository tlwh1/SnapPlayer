const test = require("node:test");
const assert = require("node:assert/strict");

const overlaySpk = require("../ui/overlay-speaker.js");

test("shouldShowOverlaySpeakerPrefix는 자동 모드일 때만 허용하고 남/여 성우 직접 선택 시 숨긴다", () => {
  const multiSegs = [
    { index: 1, speaker: "S1", speaker_gender: "male" },
    { index: 2, speaker: "S2", speaker_gender: "female" },
  ];
  const singleSegs = [
    { index: 1, speaker: "S1", speaker_gender: "male" },
  ];

  // 단일 화자 영상은 자동이라도 접두 불필요
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: singleSegs,
      ttsEnabled: true,
      ttsVoiceId: "auto",
      diarizationEnabled: true,
    }),
    false
  );

  // 다중 화자 + AI 더빙 자동 매칭 -> 표시
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: multiSegs,
      ttsEnabled: true,
      ttsVoiceId: "auto",
      diarizationEnabled: false,
    }),
    true
  );

  // 다중 화자 + 남자 성우(M4) 고정 선택 -> 숨김
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: multiSegs,
      ttsEnabled: true,
      ttsVoiceId: "M4",
      diarizationEnabled: true,
    }),
    false
  );

  // 다중 화자 + 여자 성우(F1) 고정 선택 -> 숨김
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: multiSegs,
      ttsEnabled: true,
      ttsVoiceId: "F1",
      diarizationEnabled: true,
    }),
    false
  );

  // AI 더빙 꺼짐 + 화자 구분 켜짐 -> 표시, 화자 구분 꺼짐 -> 숨김
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: multiSegs,
      ttsEnabled: false,
      ttsVoiceId: "auto",
      diarizationEnabled: true,
    }),
    true
  );
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: multiSegs,
      ttsEnabled: false,
      ttsVoiceId: "auto",
      diarizationEnabled: false,
    }),
    false
  );
});

test("formatOverlaySpeakerPrefix는 1남1여 시 남/여 1글자, 동성 다수 시 번호 포함 짧은 접두를 만든다", () => {
  const twoGenderSegs = [
    { speaker: "S1", speaker_gender: "male" },
    { speaker: "S2", speaker_gender: "female" },
  ];
  assert.equal(overlaySpk.formatOverlaySpeakerPrefix(twoGenderSegs[0], twoGenderSegs), "남");
  assert.equal(overlaySpk.formatOverlaySpeakerPrefix(twoGenderSegs[1], twoGenderSegs), "여");

  const multiMaleSegs = [
    { speaker: "S1", speaker_gender: "male" },
    { speaker: "S2", speaker_gender: "female" },
    { speaker: "S3", speaker_gender: "male" },
  ];
  assert.equal(overlaySpk.formatOverlaySpeakerPrefix(multiMaleSegs[0], multiMaleSegs), "남1");
  assert.equal(overlaySpk.formatOverlaySpeakerPrefix(multiMaleSegs[1], multiMaleSegs), "여");
  assert.equal(overlaySpk.formatOverlaySpeakerPrefix(multiMaleSegs[2], multiMaleSegs), "남2");

  const unknownSegs = [
    { speaker: "S1", speaker_gender: "" },
    { speaker: "S2", speaker_gender: "" },
  ];
  assert.equal(overlaySpk.formatOverlaySpeakerPrefix(unknownSegs[0], unknownSegs), "화1");
  assert.equal(overlaySpk.formatOverlaySpeakerPrefix(unknownSegs[1], unknownSegs), "화2");
});

test("shouldShowTranscriptSpeakerBadge는 화자 분리 체크 또는 자동/클론 TTS일 때만 자막 목록 화자 표시를 허용한다", () => {
  // 화자 분리 OFF + 더빙 OFF -> 숨김
  assert.equal(
    overlaySpk.shouldShowTranscriptSpeakerBadge({
      diarizationEnabled: false,
      ttsEnabled: false,
      ttsEngine: "supertonic",
      ttsVoiceId: "auto",
    }),
    false
  );

  // 화자 분리 OFF + 더빙 ON(고정 성우 M3) -> 숨김
  assert.equal(
    overlaySpk.shouldShowTranscriptSpeakerBadge({
      diarizationEnabled: false,
      ttsEnabled: true,
      ttsEngine: "supertonic",
      ttsVoiceId: "M3",
    }),
    false
  );

  // 화자 분리 OFF + 더빙 ON(자동 성우 매칭) -> 표시
  assert.equal(
    overlaySpk.shouldShowTranscriptSpeakerBadge({
      diarizationEnabled: false,
      ttsEnabled: true,
      ttsEngine: "supertonic",
      ttsVoiceId: "auto",
    }),
    true
  );

  // 화자 분리 OFF + 더빙 ON(qwen3_clone) -> 표시
  assert.equal(
    overlaySpk.shouldShowTranscriptSpeakerBadge({
      diarizationEnabled: false,
      ttsEnabled: true,
      ttsEngine: "qwen3_clone",
      ttsVoiceId: "clone",
    }),
    true
  );

  // 화자 분리 ON + 더빙 OFF 또는 고정 성우 -> 표시
  assert.equal(
    overlaySpk.shouldShowTranscriptSpeakerBadge({
      diarizationEnabled: true,
      ttsEnabled: false,
      ttsEngine: "supertonic",
      ttsVoiceId: "auto",
    }),
    true
  );
  assert.equal(
    overlaySpk.shouldShowTranscriptSpeakerBadge({
      diarizationEnabled: true,
      ttsEnabled: true,
      ttsEngine: "supertonic",
      ttsVoiceId: "M3",
    }),
    true
  );
});
