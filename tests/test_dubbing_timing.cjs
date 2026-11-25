const test = require("node:test");
const assert = require("node:assert/strict");
const { planDubbingTimeline, computeSlotMaxDuration, computeTtsContiguousReadyUntil, getSegmentSyncStart, resolveSegmentTtsText, createTtsDubber } = require("../ui/tts-dubber.js");

function cue(index, start, end, speaker, text) {
  return {index, start_sec: start, end_sec: end, speaker, translated_text: text};
}

test("dubbing skips recurring Japanese turn labels and preserves unconfirmed text", () => {
  const make = (source_text, translated_text) => ({source_lang: "ja", source_text, translated_text});
  const rows = [
    make("カ今日はトそうね。", "카: 오늘은 어때? 토: 그러게."),
    make("トそうね", "토: 그러게."),
    make("カ今日は", "카: 오늘은."),
    make("トあと", "토: 그리고."),
    make("課題", "답: 사과."),
  ];
  assert.equal(resolveSegmentTtsText(rows, 0), "오늘은 어때? 그러게.");
  assert.equal(resolveSegmentTtsText(rows, 4), "답: 사과.");
  assert.equal(resolveSegmentTtsText(rows.slice(0, 1), 0), rows[0].translated_text);
  assert.equal(rows[0].translated_text, "카: 오늘은 어때? 토: 그러게.");
});

test("a short same-speaker sequence uses downstream slack without moving the next speaker", () => {
  const rows = [
    cue(1, 0, 1.1, "S1", "우리가 지금 확인해야 할 부분이에요."),
    cue(2, 1.1, 2.2, "S1", "아직 있어요."),
    cue(3, 2.2, 3.6, "S1", "네."),
    cue(4, 3.6, 4.7, "S2", "그래요."),
  ];
  const planned = planDubbingTimeline(rows);
  assert.ok(computeSlotMaxDuration(planned, 0) > computeSlotMaxDuration(rows, 0));
  assert.ok(Math.abs(getSegmentSyncStart(planned[1]) - 1.45) < 1e-9);
  assert.equal(getSegmentSyncStart(planned[3]), 3.6);
  assert.equal(planned[1].speech_onset_sec, rows[1].speech_onset_sec);
  const fragments = [{...rows[0], source_text: "Here is the underlying reason"}, ...rows.slice(1)];
  assert.equal(resolveSegmentTtsText(planDubbingTimeline(fragments), 0), "우리가 지금 확인해야 할 부분이에요,");
  assert.equal(planned[1].start_sec, 1.1);
  const crowded = rows.map(r => ({...r, translated_text: rows[0].translated_text}));
  assert.deepEqual(planDubbingTimeline(crowded), crowded);
  for (const key of ["speaker", "voice_id", "speaker_gender"]) {
    const mixed = [rows[0], {...rows[1], [key]: "different"}, rows[3]];
    assert.deepEqual(planDubbingTimeline(mixed), mixed);
  }
  assert.deepEqual(planDubbingTimeline(rows.map(r => ({...r, speaker: ""}))), rows.map(r => ({...r, speaker: ""})));
});

test("CPU schedule agrees with a fixed-weight, neighbor-masked attention reference", () => {
  let seed = 6421;
  const random = () => {
    seed = (Math.imul(1664525, seed) + 1013904223) >>> 0;
    return seed / 4294967296;
  };
  // Each attention row permits one neighbor. Its softmax is 1, and the value projection is identity.
  // These two ReLU units use fixed coefficients (+1, -1) to clip the propagated slack.
  const clamp = (x, bound) => Math.max(0, x) - Math.max(0, x - bound);
  for (let trial = 0; trial < 400; trial++) {
    const rows = [];
    const slack = [];
    const bounds = [];
    const length = 2 + Math.floor(random() * 14);
    let start = 0;
    for (let i = 0; i < length; i++) {
      const span = 0.65 + 2.5 * random();
      const syllables = Math.max(1, Math.round(span * (0.35 + 1.5 * random()) * 5.94));
      rows.push(cue(i, start, start + span, "S1", "가".repeat(syllables)));
      slack.push(span - 0.06 - Math.max(0.45, syllables / 5.94 + 0.12));
      bounds.push(Math.min(0.35, span - 0.45));
      start += span;
    }
    let reserve = new Array(length).fill(0);
    let delay = new Array(length).fill(0);
    for (let step = 0; step < length; step++) {
      reserve = slack.map((s, i) => clamp(s + (reserve[i + 1] ?? 0), bounds[i]));
    }
    for (let step = 0; step < length; step++) {
      delay = delay.map((_, i) => i === 0 ? 0 : clamp(delay[i - 1] - slack[i - 1], reserve[i]));
    }
    planDubbingTimeline(rows).forEach((seg, i) => {
      assert.ok(Math.abs(getSegmentSyncStart(seg) - rows[i].start_sec - delay[i]) < 1e-9);
    });
  }
});

test("live synthesis uses the planned slot and sends the original source coordinates", async () => {
  const rows = [cue(1, 0, 1.2, "S1", "지금 꼭 확인해야 할 사항이에요."), cue(2, 1.2, 3.5, "S1", "네."), cue(3, 3.5, 5, "S2", "좋아요.")];
  const payloads = [];
  const fetchBefore = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    if (String(url).includes("synthesize")) {
      payloads.push(JSON.parse(init.body));
      return {ok: true, status: 204};
    }
    return {ok: true, json: async () => ({ok: true})};
  };
  const video = {currentTime: 0, paused: false, ended: false, readyState: 4, playbackRate: 1};
  const dubber = createTtsDubber({getSegments: () => rows, getVideo: () => video, getSegmentsRevision: () => 0});
  try {
    dubber.setEnabled(true);
    await new Promise(resolve => setTimeout(resolve, 30));
    const first = payloads.find(p => p.segment_start_sec === 0);
    const second = payloads.find(p => p.segment_start_sec === 1.2);
    assert.equal(first.segment_end_sec, 1.2);
    assert.equal(first.target_duration_sec, 1.55);
    assert.equal(first.max_duration_sec, 1.49);
    assert.equal(second.target_duration_sec, 1.95);
  } finally {
    dubber.setEnabled(false);
    globalThis.fetch = fetchBefore;
  }
});

test("computeTtsContiguousReadyUntil preserves silence gaps and stops at missing speech", () => {
  const rows = [
    cue(1, 0, 2, "S1", "첫 문장."),
    cue(2, 5, 7, "S1", "둘째 문장."),
    cue(3, 7, 9, "S1", ""), // 비발화/무음 큐는 커버된 것으로 처리
    cue(4, 9, 11, "S1", "넷째 문장."),
  ];
  // 1, 2번은 준비되고 4번만 미준비 -> 9초(3번 무음 끝이자 4번 시작)까지 연속 준비
  assert.equal(
    computeTtsContiguousReadyUntil(rows, (seg) => seg.index <= 2, 1.0, 0),
    9
  );
  // 2~5초 무음 구간 재생 중 2번 미준비 -> 무음 끝(5초)까지 준비, 누락으로 오인하지 않음
  assert.equal(
    computeTtsContiguousReadyUntil(rows, () => false, 3.0, 0),
    5
  );
  // 2번 재생 직전/중간에 미준비면 현재 위치에서 정지
  assert.equal(
    computeTtsContiguousReadyUntil(rows, () => false, 5.5, 0),
    5.5
  );
});

test("dubber getTelemetry parses raw duration headers and tracks contiguous TTS buffer", async () => {
  const rows = [cue(1, 0, 2.0, "S1", "테스트 대사입니다.")];
  const fetchBefore = globalThis.fetch;
  const AudioCtxBefore = globalThis.AudioContext;
  globalThis.AudioContext = class {
    constructor() { this.currentTime = 0; this.destination = {}; }
    createGain() { return { gain: { value: 1, setTargetAtTime() {}, setValueAtTime() {}, cancelScheduledValues() {} }, connect() {} }; }
    createMediaElementSource() { return { connect() {} }; }
    createBufferSource() { return { buffer: null, playbackRate: { value: 1 }, connect() {}, start() {}, stop() {} }; }
    async decodeAudioData() { return { duration: 1.95 }; }
  };
  globalThis.fetch = async (url) => {
    if (String(url).includes("synthesize")) {
      return {
        ok: true,
        status: 200,
        headers: new Headers({
          "X-Substream-TTS-Duration": "1.950",
          "X-Substream-TTS-Raw-Duration": "2.600",
          "X-Substream-TTS-Speed": "1.33",
          "X-Substream-TTS-Synth-Ms": "18.4",
          "X-Substream-TTS-Cache": "miss",
        }),
        arrayBuffer: async () => new ArrayBuffer(8),
      };
    }
    return { ok: true, json: async () => ({ ok: true }) };
  };
  const video = { currentTime: 0, paused: false, ended: false, readyState: 4, playbackRate: 1 };
  const dubber = createTtsDubber({ getSegments: () => rows, getVideo: () => video, getSegmentsRevision: () => 0 });
  try {
    dubber.setEnabled(true);
    await new Promise(resolve => setTimeout(resolve, 40));
    const tel = dubber.getTelemetry();
    assert.equal(tel.enabled, true);
    assert.equal(tel.contiguousReadyUntilSec, 2);
    assert.equal(tel.bufferSec, 2);
    assert.equal(tel.synthCount, 1);
    assert.equal(tel.lastSynthMs, 18.4);
    assert.equal(tel.lastClipMeta.rawDurationSec, 2.6);
    assert.equal(tel.lastClipMeta.adjustedDurationSec, 1.95);
    assert.equal(tel.lastClipMeta.requiredSpeed, 1.3);
  } finally {
    dubber.setEnabled(false);
    globalThis.fetch = fetchBefore;
    globalThis.AudioContext = AudioCtxBefore;
  }
});
