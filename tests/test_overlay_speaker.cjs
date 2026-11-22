const test = require("node:test");
const assert = require("node:assert/strict");

const overlaySpk = require("../ui/overlay-speaker.js");

test("shouldShowOverlaySpeakerPrefix는 AI 더빙 남·여 자동 매칭(auto) + 남·여 혼재 시에만 표시한다", () => {
  const mixedSegs = [
    { index: 1, speaker: "S1", speaker_gender: "male" },
    { index: 2, speaker: "S2", speaker_gender: "female" },
  ];
  const singleGenderSegs = [
    { index: 1, speaker: "S1", speaker_gender: "male" },
    { index: 2, speaker: "S3", speaker_gender: "male" },
  ];

  // 동일 성별만 있는 영상은 자동 더빙이어도 오버레이 접두 생략
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: singleGenderSegs,
      ttsEnabled: true,
      ttsVoiceId: "auto",
    }),
    false
  );

  // 남·여 혼재 + AI 더빙 자동 매칭 -> 표시
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: mixedSegs,
      ttsEnabled: true,
      ttsVoiceId: "auto",
    }),
    true
  );

  // 남자 성우(M4) / 여자 성우(F1) 고정 선택 -> 숨김
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: mixedSegs,
      ttsEnabled: true,
      ttsVoiceId: "M4",
    }),
    false
  );
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: mixedSegs,
      ttsEnabled: true,
      ttsVoiceId: "F1",
    }),
    false
  );

  // AI 더빙 꺼짐 -> 숨김
  assert.equal(
    overlaySpk.shouldShowOverlaySpeakerPrefix({
      segments: mixedSegs,
      ttsEnabled: false,
      ttsVoiceId: "auto",
    }),
    false
  );
});

test("formatOverlaySpeakerPrefix는 남/여 2분류만 반환하고 화자 번호·기호를 붙이지 않는다", () => {
  const segs = [
    { speaker: "S1", speaker_gender: "male" },
    { speaker: "S2", speaker_gender: "female" },
    { speaker: "S3", speaker_gender: "male" },
    { speaker: "S4", speaker_gender: "" },
  ];
  assert.equal(overlaySpk.formatOverlaySpeakerPrefix(segs[0], segs), "남");
  assert.equal(overlaySpk.formatOverlaySpeakerPrefix(segs[1], segs), "여");
  assert.equal(overlaySpk.formatOverlaySpeakerPrefix(segs[2], segs), "남");
  assert.equal(overlaySpk.formatOverlaySpeakerPrefix(segs[3], segs), "");
});

test("speakerColorClass는 화자 번호(S1/S2)가 아닌 성별 기준으로 남자=파랑(gender-male), 여자=분홍(gender-female) 클래스를 반환한다", () => {
  assert.equal(overlaySpk.speakerColorClass("S2", "male"), "gender-male");
  assert.equal(overlaySpk.speakerColorClass("S1", "female"), "gender-female");
  assert.equal(overlaySpk.speakerColorClass("S1", ""), "gender-unset");
});

test("shouldShowTranscriptSpeakerBadge는 TTS 남·여 자동 매칭(auto)이 켜졌을 때만 자막 목록 성별 배지를 표시한다", () => {
  assert.equal(
    overlaySpk.shouldShowTranscriptSpeakerBadge({
      ttsEnabled: false,
      ttsEngine: "supertonic",
      ttsVoiceId: "auto",
    }),
    false
  );
  assert.equal(
    overlaySpk.shouldShowTranscriptSpeakerBadge({
      ttsEnabled: true,
      ttsEngine: "supertonic",
      ttsVoiceId: "M3",
    }),
    false
  );
  assert.equal(
    overlaySpk.shouldShowTranscriptSpeakerBadge({
      ttsEnabled: true,
      ttsEngine: "qwen3_clone",
      ttsVoiceId: "clone",
    }),
    false
  );
  assert.equal(
    overlaySpk.shouldShowTranscriptSpeakerBadge({
      ttsEnabled: true,
      ttsEngine: "supertonic",
      ttsVoiceId: "auto",
    }),
    true
  );
});
