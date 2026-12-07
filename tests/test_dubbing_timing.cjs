const test = require("node:test");
const assert = require("node:assert/strict");
const {
  planDubbingTimeline,
  joinKoreanDubbingCues,
  computeSlotMaxDuration,
  computeTtsContiguousReadyUntil,
  assessInitialDubReadiness,
  resolveEngineClosedLoopProfile,
  computeClosedLoopRequiredSlackSec,
  evaluateClosedLoopResynthAdoption,
  resolveMinimalDubHudState,
  getSegmentSyncStart,
  resolveSegmentTtsText,
  createTtsDubber,
} = require("../ui/tts-dubber.js");

function cue(index, start, end, speaker, text) {
  return {index, start_sec: start, end_sec: end, speaker, translated_text: text};
}

test("joined dubbing uses two source cues only across an unbroken same-speaker clause", () => {
  const first = {...cue(1, 5, 6.22, "S1", "이 분야에서 정식"), source_lang: "en", target_lang: "ko",
    source_text: "He had no formal"};
  const next = {...cue(2, 6.27, 7.8, "S1", "교육을 받은 적이 없었어요."), source_lang: "en", target_lang: "ko",
    source_text: "training in the field."};
  const clean = joinKoreanDubbingCues([first, next], () => true);
  assert.equal(clean.length, 1);
  assert.equal(clean[0].translated_text, "이 분야에서 정식 교육을 받은 적이 없었어요.");
  assert.equal(clean[0].source_text, "He had no formal training in the field.");
  assert.equal(clean[0].start_sec, 5);
  assert.equal(clean[0].end_sec, 7.8);
  assert.equal(clean[0].dubbingContinuationIndex, 2);
  assert.equal(first.end_sec, 6.22);
  assert.equal(next.translated_text, "교육을 받은 적이 없었어요.");
  for (const unsafe of [
    {...next, speaker: "S2"},
    {...next, start_sec: 6.5},
    {...next, dub_text: "사용자가 고친 문장"},
    {...next, target_lang: "ja"},
  ]) assert.deepEqual(joinKoreanDubbingCues([first, unsafe], () => true), [first, unsafe]);
  // timing_fit 자동 축약(dub_text_auto=true) 큐는 미완결 절 병합을 차단하지 않고 원 번역으로 자연 결합
  const autoFirst = {...first, translated_text: "이 영상은", dub_text: "이 영상,", dub_text_auto: true, source_text: "And if you watch,"};
  const autoJoined = joinKoreanDubbingCues([autoFirst, next], () => true);
  assert.equal(autoJoined.length, 1);
  assert.equal(autoJoined[0].dub_text, "");
  assert.equal(autoJoined[0].translated_text, "이 영상은 교육을 받은 적이 없었어요.");
  assert.deepEqual(joinKoreanDubbingCues([first, next], () => false), [first, next]);
});

test("pre-synthesis planning uses one clip and falls back to original text on timeout", async () => {
  const original = "물과 함께 여섯 시간마다 약을 두 알씩 꼭 복용해 주세요.";
  const shorter = "물과 함께 6시간마다 2알씩 드세요.";
  const row = {...cue(1, 7, 8.15, "S1", original), source_lang: "en", target_lang: "ko",
    source_text: "Take two tablets with water every six hours."};
  const oldFetch = globalThis.fetch;
  const oldAudio = globalThis.AudioContext;
  globalThis.AudioContext = createFakeAudioCtxClass();
  try {
    for (const timeout of [false, true]) {
      const calls = [];
      let resolveClip;
      const clipRequested = new Promise(resolve => { resolveClip = resolve; });
      globalThis.fetch = async (url, init) => {
        if (String(url).includes("condense-dub")) {
          const body = JSON.parse(init.body);
          calls.push({kind: "predict", body});
          if (timeout) {
            await new Promise((_, reject) => {
              init.signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), {once: true});
            });
          }
          return {ok: true, json: async () => ({accepted: true, dub_text: shorter, reason: "condensed"})};
        }
        if (String(url).includes("synthesize")) {
          calls.push({kind: "synthesize", body: JSON.parse(init.body)});
          resolveClip();
          return {ok: true, status: 200, headers: new Headers({"X-Substream-TTS-Raw-Duration": "1.05"}),
            arrayBuffer: async () => makeAudioArrayBuf(1.05)};
        }
        return {ok: true, json: async () => ({ok: true})};
      };
      const video = {currentTime: 0, paused: false, ended: false, readyState: 4, playbackRate: 1};
      const dubber = createTtsDubber({
        getSegments: () => [row], getVideo: () => video, getSessionId: () => "silent-test",
        getGenerationId: () => 3, getSegmentsRevision: () => 0, closedLoopRecompress: true,
      });
      let deadline;
      try {
        dubber.setEnabled(true);
        await Promise.race([clipRequested, new Promise((_, reject) => {
          deadline = setTimeout(() => reject(new Error("No synthesis request after preflight")), 2400);
        })]);
        assert.deepEqual(calls.map(c => c.kind), ["predict", "synthesize"]);
        assert.ok(calls[0].body.prediction_voice_id);
        assert.equal(calls[1].body.text, timeout ? original : shorter);
        assert.equal(row.translated_text, original);
      } finally {
        clearTimeout(deadline);
        dubber.setEnabled(false);
      }
    }
  } finally {
    globalThis.fetch = oldFetch;
    globalThis.AudioContext = oldAudio;
  }
});

test("a joined clip keeps the original subtitle positions while it speaks", async () => {
  const rows = [
    {...cue(11, 5, 6.2, "S1", "이 분야에서 정식"), source_lang: "en", target_lang: "ko",
      source_text: "He had no formal"},
    {...cue(12, 6.24, 7.8, "S1", "교육을 받은 적이 없었어요."), source_lang: "en", target_lang: "ko",
      source_text: "training in the field."},
    {...cue(13, 7.9, 9.1, "S2", "그렇군요."), source_lang: "en", target_lang: "ko",
      source_text: "I see."},
  ];
  const oldFetch = globalThis.fetch;
  const oldAudio = globalThis.AudioContext;
  globalThis.AudioContext = createFakeAudioCtxClass();
  const payloads = [];
  globalThis.fetch = async (url, init) => {
    if (String(url).includes("synthesize")) {
      const body = JSON.parse(init.body);
      payloads.push(body);
      const duration = body.speaker === "S1" ? 2.7 : 0.8;
      return {ok: true, status: 200, headers: new Headers({"X-Substream-TTS-Duration": String(duration)}),
        arrayBuffer: async () => makeAudioArrayBuf(duration)};
    }
    return {ok: true, json: async () => ({ok: true})};
  };
  const video = {currentTime: 0, paused: false, ended: false, readyState: 4, playbackRate: 1};
  const dubber = createTtsDubber({
    getSegments: () => rows, getVideo: () => video, getSegmentsRevision: () => 0,
    isochronousMode: true,
  });
  try {
    dubber.setEnabled(true);
    await new Promise(resolve => setTimeout(resolve, 35));
    const speaking = payloads.filter(row => row.speaker === "S1");
    assert.equal(speaking.length, 1);
    assert.equal(speaking[0].segment_start_sec, 5);
    assert.equal(speaking[0].segment_end_sec, 7.8);
    assert.ok(speaking[0].max_duration_sec <= 2.84);
    video.currentTime = 5.02;
    dubber.tick();
    assert.equal(dubber.getSpeakingSegment()?.segIndex, 11);
    video.currentTime = 6.26;
    dubber.tick();
    assert.equal(dubber.getSpeakingSegment()?.segIndex, 12);
    assert.equal(dubber.getSpeakingSegmentIndex(), 1);
    assert.equal(rows[0].end_sec, 6.2);
  } finally {
    dubber.setEnabled(false);
    globalThis.fetch = oldFetch;
    globalThis.AudioContext = oldAudio;
  }
});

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

test("the synthesis budget excludes silence before the source speech onset", async () => {
  const row = {...cue(1, 0, 2.6, "S1", "이제 시작할게요."), speech_onset_sec: 0.4};
  const savedFetch = globalThis.fetch;
  let synthesis;
  globalThis.fetch = async (url, init) => {
    if (String(url).includes("synthesize")) {
      synthesis = JSON.parse(init.body);
      return {ok: true, status: 204};
    }
    return {ok: true, json: async () => ({ok: true})};
  };
  const video = {currentTime: 0.4, paused: false, ended: false, readyState: 4, playbackRate: 1};
  const dubber = createTtsDubber({getSegments: () => [row], getVideo: () => video, getSegmentsRevision: () => 0});
  try {
    dubber.setEnabled(true);
    await new Promise(resolve => setTimeout(resolve, 30));
    assert.equal(synthesis.segment_start_sec, 0);
    assert.equal(synthesis.segment_end_sec, 2.6);
    assert.equal(synthesis.target_duration_sec, 2.2);
  } finally {
    dubber.setEnabled(false);
    globalThis.fetch = savedFetch;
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

function createFakeAudioCtxClass() {
  return class {
    constructor() { this.currentTime = 0; this.destination = {}; }
    createGain() { return { gain: { value: 1, setTargetAtTime() {}, setValueAtTime() {}, cancelScheduledValues() {} }, connect() {} }; }
    createMediaElementSource() { return { connect() {} }; }
    createBufferSource() { return { buffer: null, playbackRate: { value: 1 }, connect() {}, start() {}, stop() {} }; }
    async decodeAudioData(buf) {
      const view = new Float64Array(buf);
      return { duration: view[0] > 0 ? view[0] : 1.5 };
    }
  };
}

function makeAudioArrayBuf(durationSec) {
  const arr = new Float64Array([durationSec]);
  return arr.buffer;
}

test("handoff prefetches while staged, keeps the in-progress original line, and starts the next dub at its onset", async () => {
  let clock;
  const scheduled = [];
  const events = [];
  const previousAudio = globalThis.AudioContext;
  const previousFetch = globalThis.fetch;
  const BaseAudio = createFakeAudioCtxClass();
  globalThis.AudioContext = class extends BaseAudio {
    constructor() { super(); clock = this; }
    createBufferSource() {
      const node = super.createBufferSource();
      node.start = (when, offset) => scheduled.push({ node, when, offset });
      return node;
    }
  };
  const calls = [];
  globalThis.fetch = async (url, init) => {
    if (String(url).includes("synthesize")) {
      calls.push(JSON.parse(init.body).text);
      return { ok: true, status: 200, headers: new Headers(), arrayBuffer: async () => makeAudioArrayBuf(1) };
    }
    return { ok: true, json: async () => ({ ok: true }) };
  };
  const rows = [cue(1, 3, 4.5, "S1", "이미 진행 중인 대사"), cue(2, 4.55, 5.8, "S2", "다음 대사")];
  const video = { currentTime: 3.4, paused: false, readyState: 4, playbackRate: 1 };
  let staged = true;
  let dubFloor = 3.62;
  const dubber = createTtsDubber({ getSegments: () => rows, getVideo: () => video, isPlaybackStaged: () => staged,
    getPlaybackFloor: () => dubFloor, engine: "supertonic",
    onCueAudioStart: () => { events.push("dub-start"); dubFloor = null; },
    onCueAudioEnd: () => events.push("dub-end"),
  });
  try {
    dubber.setEnabled(true);
    dubber.tick();
    await new Promise((resolve) => setTimeout(resolve, 35));
    assert.ok(calls.includes("다음 대사"));
    assert.equal(scheduled.length, 0);
    staged = false;
    dubber.tick();
    assert.equal(scheduled.length, 0);
    video.currentTime = 4.49;
    dubber.tick();
    assert.equal(scheduled.length, 1);
    assert.equal(scheduled[0].offset, 0);
    assert.ok(scheduled[0].when > clock.currentTime);
    assert.equal(dubber.getState().ducked, false);
    assert.deepEqual(events, []);
    clock.currentTime = scheduled[0].when + 0.01;
    video.currentTime = 4.56;
    dubber.tick();
    assert.deepEqual(events, ["dub-start"]);
    assert.equal(dubber.getState().ducked, true);
    scheduled[0].node.onended();
    assert.deepEqual(events, ["dub-start", "dub-end"]);
  } finally {
    dubber.setEnabled(false);
    globalThis.AudioContext = previousAudio;
    globalThis.fetch = previousFetch;
  }
});

test("a playing cue survives subtitle revisions and a late tick, and the following clip starts at its first syllable", async () => {
  let clock;
  const sources = [];
  const BaseAudio = createFakeAudioCtxClass();
  const oldAudio = globalThis.AudioContext;
  const oldFetch = globalThis.fetch;
  globalThis.AudioContext = class extends BaseAudio {
    constructor() { super(); clock = this; }
    createBufferSource() {
      const source = super.createBufferSource();
      source.start = (_at, offset) => { source.offset = offset; sources.push(source); };
      source.stop = () => { source.stopped = true; };
      return source;
    }
  };
  const fetched = [];
  globalThis.fetch = async (url, init) => {
    if (String(url).includes("synthesize")) {
      const body = JSON.parse(init.body);
      fetched.push(body.text);
      return { ok: true, status: 200, headers: new Headers(), arrayBuffer: async () => makeAudioArrayBuf(2.5) };
    }
    return { ok: true, json: async () => ({ ok: true }) };
  };
  let revision = 0;
  const rows = [cue(10, 0.4, 1.2, "S1", "첫 대사"), cue(11, 1.25, 4.5, "S2", "다음 대사")];
  const video = { currentTime: 0, paused: false, readyState: 4, playbackRate: 1 };
  const dubber = createTtsDubber({ getSegments: () => rows, getVideo: () => video,
    getSegmentsRevision: () => revision, engine: "edge", voiceId: "ko-KR-SunHiNeural" });
  try {
    dubber.setEnabled(true);
    await new Promise((resolve) => setTimeout(resolve, 40));
    video.currentTime = 0.42;
    dubber.tick();
    assert.equal(sources.length, 1);
    rows[0] = { ...rows[0], translated_text: "반영된 첫 대사", tier: "final" };
    revision++;
    clock.currentTime = 0.23;
    video.currentTime = 0.65;
    dubber.tick();
    await new Promise((resolve) => setTimeout(resolve, 30));
    dubber.tick();
    assert.equal(sources.length, 1);
    assert.equal(sources[0].stopped, undefined);

    clock.currentTime = 0.77;
    video.currentTime = 2.9;
    dubber.tick();
    assert.equal(sources[0].stopped, undefined);

    assert.ok(fetched.includes("다음 대사"));
    sources[0].onended();
    dubber.tick();
    assert.equal(sources.length, 2);
    assert.equal(sources[1].offset, 0);

    clock.currentTime = 1.67;
    video.paused = true;
    dubber.tick();
    video.paused = false;
    dubber.tick();
    assert.equal(sources.length, 3);
    assert.ok(sources[2].offset > 0.7 && sources[2].offset < 1.0, `resume offset ${sources[2].offset}`);
  } finally {
    dubber.setEnabled(false);
    globalThis.AudioContext = oldAudio;
    globalThis.fetch = oldFetch;
  }
});

test("closedLoopRecompress defaults to false and avoids condense-dub call", async () => {
  const rows = [
    { ...cue(1, 5.0, 7.0, "S1", "물과 함께 여섯 시간마다 두 알씩 꼭 복용하세요."), source_text: "Take 2 pills every 6 hours with water." },
  ];
  const fetchBefore = globalThis.fetch;
  const AudioCtxBefore = globalThis.AudioContext;
  const calls = [];
  globalThis.AudioContext = createFakeAudioCtxClass();
  globalThis.fetch = async (url) => {
    calls.push(String(url));
    if (String(url).includes("synthesize")) {
      return {
        ok: true,
        status: 200,
        headers: new Headers({
          "X-Substream-TTS-Duration": "2.000",
          "X-Substream-TTS-Raw-Duration": "3.100",
          "X-Substream-TTS-Speed": "1.55",
          "X-Substream-TTS-Synth-Ms": "15",
        }),
        arrayBuffer: async () => makeAudioArrayBuf(2.0),
      };
    }
    return { ok: true, json: async () => ({ ok: true }) };
  };
  const video = { currentTime: 0, paused: false, ended: false, readyState: 4, playbackRate: 1 };
  const dubber = createTtsDubber({ getSegments: () => rows, getVideo: () => video, getSegmentsRevision: () => 0 });
  try {
    dubber.setEnabled(true);
    await new Promise(resolve => setTimeout(resolve, 40));
    assert.equal(calls.some(u => u.includes("condense-dub")), false);
    assert.equal(dubber.getTelemetry().closedLoopRecompress, false);
  } finally {
    dubber.setEnabled(false);
    globalThis.fetch = fetchBefore;
    globalThis.AudioContext = AudioCtxBefore;
  }
});

test("closedLoopRecompress condenses once when requiredSpeed >= 1.35 and keeps subtitle text unchanged", async () => {
  const origText = "물과 함께 여섯 시간마다 알약 두 알을 복용해 주세요.";
  const condensedText = "6시간마다 2알씩 드세요.";
  const rows = [
    { ...cue(1, 5.0, 7.0, "S1", origText), source_text: "Take 2 pills every 6 hours with water." },
  ];
  const fetchBefore = globalThis.fetch;
  const AudioCtxBefore = globalThis.AudioContext;
  const synthTexts = [];
  let condenseCount = 0;
  globalThis.AudioContext = createFakeAudioCtxClass();
  globalThis.fetch = async (url, init) => {
    const u = String(url);
    if (u.includes("condense-dub")) {
      condenseCount += 1;
      return {
        ok: true,
        status: 200,
        json: async () => ({ ok: true, accepted: true, dub_text: condensedText, reason: "condensed", risks: [] }),
      };
    }
    if (u.includes("synthesize")) {
      const body = JSON.parse(init.body);
      synthTexts.push(body.text);
      const isSecond = body.text === condensedText;
      return {
        ok: true,
        status: 200,
        headers: new Headers({
          "X-Substream-TTS-Duration": isSecond ? "1.900" : "2.000",
          "X-Substream-TTS-Raw-Duration": isSecond ? "1.900" : "3.200",
          "X-Substream-TTS-Speed": isSecond ? "1.08" : "1.55",
          "X-Substream-TTS-Synth-Ms": "12",
        }),
        arrayBuffer: async () => makeAudioArrayBuf(isSecond ? 1.9 : 2.0),
      };
    }
    return { ok: true, json: async () => ({ ok: true }) };
  };
  const video = { currentTime: 0, paused: false, ended: false, readyState: 4, playbackRate: 1 };
  const dubber = createTtsDubber({
    getSegments: () => rows,
    getVideo: () => video,
    getSegmentsRevision: () => 1,
    getGenerationId: () => 3,
    closedLoopRecompress: true,
  });
  try {
    dubber.setEnabled(true);
    await new Promise(resolve => setTimeout(resolve, 60));
    assert.equal(condenseCount, 1);
    assert.deepEqual(synthTexts, [origText, condensedText]);
    assert.equal(rows[0].translated_text, origText);
    const tel = dubber.getTelemetry();
    assert.equal(tel.closedLoopRecompress, true);
    assert.equal(tel.condenseStats.attempts, 1);
    assert.equal(tel.condenseStats.accepted, 1);
    assert.equal(tel.condenseStats.rejected, 0);
    assert.equal(
      tel.condenseStats.attempts,
      tel.condenseStats.accepted + tel.condenseStats.rejected + tel.condenseStats.failed + tel.condenseStats.cancelled
    );
    // 프리페치 채택만 완료되고 아직 재생 시점(5.0초) 미도달 -> playedCondensedCount == 0
    assert.equal(tel.condenseStats.playedCondensedCount, 0);
    assert.equal(tel.lastClipMeta.rawDurationSec, 1.9);

    // 실제 5.0초 재생 시점에서만 playedCondensedCount가 1로 증가해야 함
    video.currentTime = 5.05;
    dubber.tick();
    assert.equal(dubber.getTelemetry().condenseStats.playedCondensedCount, 1);
  } finally {
    dubber.setEnabled(false);
    globalThis.fetch = fetchBefore;
    globalThis.AudioContext = AudioCtxBefore;
  }
});

test("closedLoopRecompress rejects non-shorter re-synthesis and respects deadline slack", async () => {
  const rows = [
    { ...cue(1, 5.0, 7.0, "S1", "매우 긴 첫 번째 한국어 대사입니다."), source_text: "First very long source sentence." },
    { ...cue(2, 1.8, 3.8, "S1", "마감 임박 두 번째 한국어 대사입니다."), source_text: "Second urgent source sentence." },
  ];
  const fetchBefore = globalThis.fetch;
  const AudioCtxBefore = globalThis.AudioContext;
  let condenseCount = 0;
  globalThis.AudioContext = createFakeAudioCtxClass();
  globalThis.fetch = async (url, init) => {
    const u = String(url);
    if (u.includes("condense-dub")) {
      condenseCount += 1;
      return {
        ok: true,
        status: 200,
        json: async () => ({ ok: true, accepted: true, dub_text: "더 길어진 후보 문장입니다만.", reason: "condensed", risks: [] }),
      };
    }
    if (u.includes("synthesize")) {
      const body = JSON.parse(init.body);
      const isSecond = body.text === "더 길어진 후보 문장입니다만.";
      return {
        ok: true,
        status: 200,
        headers: new Headers({
          "X-Substream-TTS-Duration": "2.000",
          // 재합성이 원시 길이(3.2초)보다 길거나 같으면(3.4초) 기각하고 기존 오디오 유지
          "X-Substream-TTS-Raw-Duration": isSecond ? "3.400" : "3.200",
          "X-Substream-TTS-Speed": "1.55",
          "X-Substream-TTS-Synth-Ms": "12",
        }),
        arrayBuffer: async () => makeAudioArrayBuf(2.0),
      };
    }
    return { ok: true, json: async () => ({ ok: true }) };
  };
  // currentTime=1.0 -> 큐 2(1.8초 시작)는 slack=0.8초 < 1.2초이므로 폐루프 생략, 큐 1(5.0초 시작)만 시도 후 길이 미감소로 기각
  const video = { currentTime: 1.0, paused: false, ended: false, readyState: 4, playbackRate: 1 };
  const dubber = createTtsDubber({
    getSegments: () => rows,
    getVideo: () => video,
    getSegmentsRevision: () => 0,
    closedLoopRecompress: true,
  });
  try {
    dubber.setEnabled(true);
    await new Promise(resolve => setTimeout(resolve, 60));
    assert.equal(condenseCount, 1);
    const tel = dubber.getTelemetry();
    assert.equal(tel.condenseStats.attempts, 1);
    assert.equal(tel.condenseStats.accepted, 0);
    assert.equal(tel.condenseStats.rejected, 1);
    assert.equal(tel.condenseStats.rejectedNotShorter, 1);
    assert.equal(tel.condenseStats.skippedDeadline, 1);
    assert.equal(tel.lastClipMeta.rawDurationSec, 3.2);
  } finally {
    dubber.setEnabled(false);
    globalThis.fetch = fetchBefore;
    globalThis.AudioContext = AudioCtxBefore;
  }
});

test("assessInitialDubReadiness gates first playback until first dub audio is ready and bypasses initial silence", () => {
  // 자막 미도착 -> 대기
  assert.deepEqual(
    assessInitialDubReadiness([], () => false, 0, 0, "running"),
    { ready: false, reason: "awaiting_subtitles", targetIndex: -1 }
  );
  // 세션 종료(무자막) -> 즉시 재생 허용
  assert.deepEqual(
    assessInitialDubReadiness([], () => false, 0, 0, "completed"),
    { ready: true, reason: "session_ended_empty", targetIndex: -1 }
  );
  // 영상 시작부 정상 무음 (첫 발화가 12초부터) -> 불필요한 대기 없이 즉시 재생 허용
  const lateSpeech = [cue(1, 12.0, 14.5, "S1", "인트로 이후 첫 대사입니다.")];
  assert.deepEqual(
    assessInitialDubReadiness(lateSpeech, () => false, 0, 0, "running"),
    { ready: true, reason: "initial_silence", targetIndex: 0 }
  );
  // 0.2초부터 시작하는 첫 발화 -> 미합성이면 대기, 합성 완료 시 즉시 준비 완료
  const earlySpeech = [cue(1, 0.2, 2.5, "S1", "안녕하세요.")];
  assert.deepEqual(
    assessInitialDubReadiness(earlySpeech, () => false, 0, 0, "running"),
    { ready: false, reason: "awaiting_first_dub", targetIndex: 0 }
  );
  assert.deepEqual(
    assessInitialDubReadiness(earlySpeech, () => true, 0, 0, "running"),
    { ready: true, reason: "first_dub_ready", targetIndex: 0 }
  );
});

test("dubber assessFirstDubReadiness transitions from awaiting_first_dub to first_dub_ready and bypasses when disabled", async () => {
  const rows = [cue(1, 0.2, 2.4, "S1", "첫 문장입니다.")];
  const fetchBefore = globalThis.fetch;
  const AudioCtxBefore = globalThis.AudioContext;
  globalThis.AudioContext = createFakeAudioCtxClass();
  globalThis.fetch = async (url) => {
    if (String(url).includes("synthesize")) {
      return {
        ok: true,
        status: 200,
        headers: new Headers({
          "X-Substream-TTS-Duration": "2.000",
          "X-Substream-TTS-Raw-Duration": "2.100",
          "X-Substream-TTS-Speed": "1.08",
          "X-Substream-TTS-Synth-Ms": "10",
        }),
        arrayBuffer: async () => makeAudioArrayBuf(2.0),
      };
    }
    return { ok: true, json: async () => ({ ok: true }) };
  };
  const video = { currentTime: 0, paused: true, ended: false, readyState: 4, playbackRate: 1 };
  const dubber = createTtsDubber({ getSegments: () => rows, getVideo: () => video, getSegmentsRevision: () => 0 });
  try {
    // 더빙 OFF 시에는 항상 즉시 재생 가능
    assert.equal(dubber.assessFirstDubReadiness().ready, true);
    assert.equal(dubber.assessFirstDubReadiness().reason, "dubbing_disabled");

    // 더빙 ON 직후 아직 합성 전 -> false, 합성 완료 후 -> true
    dubber.setEnabled(true);
    assert.equal(dubber.assessFirstDubReadiness().ready, false);
    assert.equal(dubber.assessFirstDubReadiness().reason, "awaiting_first_dub");
    await new Promise(resolve => setTimeout(resolve, 45));
    assert.equal(dubber.assessFirstDubReadiness().ready, true);
    assert.equal(dubber.assessFirstDubReadiness().reason, "first_dub_ready");
  } finally {
    dubber.setEnabled(false);
    globalThis.fetch = fetchBefore;
    globalThis.AudioContext = AudioCtxBefore;
  }
});

test("resolveEngineClosedLoopProfile distinguishes WSOLA 1.42x vs native 1.58x and excludes GPU TTS", () => {
  const supWsola = resolveEngineClosedLoopProfile("supertonic", { isochronousMode: true, baseSpeed: 1.08 });
  assert.equal(supWsola.closedLoopEligible, true);
  assert.equal(supWsola.wsolaStretchCap, 1.42);
  assert.equal(supWsola.requiredRatioCap, 1.42);

  const supNative = resolveEngineClosedLoopProfile("supertonic", { isochronousMode: false, baseSpeed: 1.08 });
  assert.equal(supNative.closedLoopEligible, true);
  assert.equal(supNative.nativeSpeedCap, 1.58);
  assert.equal(supNative.effectiveSpeedCap, 1.58);

  assert.equal(resolveEngineClosedLoopProfile("qwen3").closedLoopEligible, false);
  assert.equal(resolveEngineClosedLoopProfile("qwen3_clone").closedLoopEligible, false);
  assert.equal(resolveEngineClosedLoopProfile("edge_tts").closedLoopEligible, false);
});

test("evaluateClosedLoopResynthAdoption blocks micro-gains unless crossing effective cap or 1.35x", () => {
  // 1) WSOLA 1.42x 상한 하회 교차 (1.462 -> 1.400): 채택
  const capCross = evaluateClosedLoopResynthAdoption(
    { rawDurationSec: 2.924, adjustedDurationSec: 2.06, targetDurationSec: 2.0, requiredSpeed: 1.462 },
    { rawDurationSec: 2.8, adjustedDurationSec: 2.0, targetDurationSec: 2.0, requiredSpeed: 1.4 },
    { effectiveCap: 1.42, targetSpeedThreshold: 1.35 }
  );
  assert.equal(capCross.adopt, true);
  assert.equal(capCross.reason, "accepted_cap_cross");

  // 2) 미미한 감소 (1.40 -> 1.38, raw 감소 < 0.15초, 상한/1.35 교차 없음): 기각
  const tiny = evaluateClosedLoopResynthAdoption(
    { rawDurationSec: 2.8, adjustedDurationSec: 2.0, targetDurationSec: 2.0, requiredSpeed: 1.4 },
    { rawDurationSec: 2.76, adjustedDurationSec: 1.98, targetDurationSec: 2.0, requiredSpeed: 1.38 },
    { effectiveCap: 1.42, targetSpeedThreshold: 1.35 }
  );
  assert.equal(tiny.adopt, false);
  assert.equal(tiny.reason, "insufficient_gain");

  // 3) 1.35x 목표 상한 하회 교차 (1.40 -> 1.32): 채택
  const targetCross = evaluateClosedLoopResynthAdoption(
    { rawDurationSec: 2.8, adjustedDurationSec: 2.0, targetDurationSec: 2.0, requiredSpeed: 1.4 },
    { rawDurationSec: 2.64, adjustedDurationSec: 1.95, targetDurationSec: 2.0, requiredSpeed: 1.32 },
    { effectiveCap: 1.42, targetSpeedThreshold: 1.35 }
  );
  assert.equal(targetCross.adopt, true);
  assert.equal(targetCross.reason, "accepted_target_cross");

  // 4) 조정 재생 길이(adjusted)가 오히려 나빠지면 기각
  const worseAdj = evaluateClosedLoopResynthAdoption(
    { rawDurationSec: 3.1, adjustedDurationSec: 2.0, targetDurationSec: 2.0, requiredSpeed: 1.55 },
    { rawDurationSec: 2.8, adjustedDurationSec: 2.25, targetDurationSec: 2.0, requiredSpeed: 1.4 },
    { effectiveCap: 1.42 }
  );
  assert.equal(worseAdj.adopt, false);
  assert.equal(worseAdj.reason, "adjusted_duration_worse");
});

test("closedLoopRecompress skips GPU TTS engines and respects dynamic deadline slack", async () => {
  const rows = [
    { ...cue(1, 2.2, 4.2, "S1", "마감 부족 구간 한국어 대사입니다."), source_text: "Deadline tight sentence." },
  ];
  const fetchBefore = globalThis.fetch;
  const AudioCtxBefore = globalThis.AudioContext;
  let condenseCalls = 0;
  globalThis.AudioContext = createFakeAudioCtxClass();
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes("condense-dub")) {
      condenseCalls += 1;
      return { ok: true, status: 200, json: async () => ({ ok: true, accepted: true, dub_text: "짧은 대사." }) };
    }
    if (u.includes("synthesize")) {
      return {
        ok: true,
        status: 200,
        headers: new Headers({
          "X-Substream-TTS-Duration": "2.000",
          "X-Substream-TTS-Raw-Duration": "3.100",
          "X-Substream-TTS-Speed": "1.55",
          "X-Substream-TTS-Isochronous": "1",
          "X-Substream-TTS-Synth-Ms": "12",
        }),
        arrayBuffer: async () => makeAudioArrayBuf(2.0),
      };
    }
    return { ok: true, json: async () => ({ ok: true }) };
  };

  const reqSlack = computeClosedLoopRequiredSlackSec({});
  assert.equal(reqSlack, 3.0);

  // currentTime=0.5, cueStart=2.2 -> slack=1.7s < 3.0s 동적 마감 -> 스킵
  const video = { currentTime: 0.5, paused: false, ended: false, readyState: 4, playbackRate: 1 };
  const supDubber = createTtsDubber({
    getSegments: () => rows,
    getVideo: () => video,
    getSegmentsRevision: () => 0,
    closedLoopRecompress: true,
    engine: "supertonic",
  });
  try {
    supDubber.setEnabled(true);
    await new Promise(resolve => setTimeout(resolve, 45));
    assert.equal(condenseCalls, 0);
    assert.equal(supDubber.getTelemetry().condenseStats.skippedDeadline, 1);
    const stSup = supDubber.getTelemetry().condenseStats;
    assert.equal(stSup.attempts, stSup.accepted + stSup.rejected + stSup.failed + stSup.cancelled);

    // GPU 엔진(qwen3)은 여유 시간이 충분해도 자동 폐루프 제외
    video.currentTime = 0;
    const rowsFar = [{ ...cue(1, 8.0, 10.0, "S1", "GPU 엔진 테스트 대사입니다."), source_text: "GPU engine sentence." }];
    const gpuDubber = createTtsDubber({
      getSegments: () => rowsFar,
      getVideo: () => video,
      getSegmentsRevision: () => 0,
      closedLoopRecompress: true,
      engine: "qwen3",
    });
    gpuDubber.setEnabled(true);
    await new Promise(resolve => setTimeout(resolve, 45));
    assert.equal(condenseCalls, 0);
    assert.equal(gpuDubber.getTelemetry().condenseStats.skippedEngine, 1);
    gpuDubber.setEnabled(false);
  } finally {
    supDubber.setEnabled(false);
    globalThis.fetch = fetchBefore;
    globalThis.AudioContext = AudioCtxBefore;
  }
});

test("resolveMinimalDubHudState emits only concise 5-state user labels", () => {
  assert.equal(resolveMinimalDubHudState({ dubbingEnabled: false }).text, "더빙 끔");
  assert.equal(resolveMinimalDubHudState({ dubbingEnabled: true, ttsPhase: "loading" }).text, "준비 중");
  assert.equal(resolveMinimalDubHudState({ dubbingEnabled: true, ttsPhase: "speaking" }).text, "더빙 중");
  assert.equal(
    resolveMinimalDubHudState({
      dubbingEnabled: true,
      ttsPhase: "speaking",
      adaptiveEnabled: true,
      adaptiveState: "EMERGENCY",
    }).text,
    "안정화"
  );
  assert.equal(
    resolveMinimalDubHudState({
      dubbingEnabled: true,
      ttsPhase: "ready",
      closedLoopEnabled: true,
      closedLoopActive: true,
    }).text,
    "최적화"
  );
  assert.equal(
    resolveMinimalDubHudState({
      dubbingEnabled: true,
      ttsPhase: "loading",
      firstDubDelayed: true,
    }).text,
    "지연 중"
  );
});

test("short overbudget unlabeled cue borrows headroom without shifting subtitle timing or pitch", async () => {
  const { computePlaybackSlotEnd, estimateSegmentSpeechSec, applyOverflowSlackBorrowing } = require("../ui/tts-dubber.js");
  // 스크린샷 사례(#2 1.0s 과밀 + #3 4.0s 여유) 재현: 화자 미지정(speaker="")에서도 안전 대여 및 슬롯 완화 동작
  const rows = [
    { index: 2, start_sec: 3.0, end_sec: 4.0, speaker: "", source_lang: "en", target_lang: "ko",
      source_text: "Around us, everything is made of normal",
      translated_text: "우리 주변에 있는 모든 건 평범한 물질로 만들어져 있어." },
    { index: 3, start_sec: 4.0, end_sec: 8.0, speaker: "", source_lang: "en", target_lang: "ko",
      source_text: "matter consisting of protons.",
      translated_text: "양성자로 이루어진 물질이야." },
    { index: 4, start_sec: 8.1, end_sec: 10.0, speaker: "", source_lang: "en", target_lang: "ko",
      source_text: "Wait.",
      translated_text: "잠깐." },
  ];

  // normal mode computeSlotMaxDuration: 0.94s로 극단 압축하지 않고 #3 여유분까지 부드럽게 확장
  const relaxedCap = computeSlotMaxDuration(rows, 0, 0);
  assert.ok(relaxedCap > 1.35, `expected expanded slot > 1.35s, got ${relaxedCap}`);

  // isochronous overflow borrowing: #3 여유 범위 내에서만 차용하고 #4 시작(8.1s)은 절대 밀지 않음
  const borrowed = applyOverflowSlackBorrowing(rows, 1.08);
  assert.ok(borrowed[0].dubbingTargetSec > 1.35);
  assert.ok(borrowed[1].dubbingStartSec > 4.0 && borrowed[1].dubbingStartSec < 5.0);
  assert.equal(borrowed[2].start_sec, 8.1);
  assert.equal(borrowed[2].dubbingStartSec, undefined);
  assert.equal(rows[1].start_sec, 4.0);

  // joinKoreanDubbingCues도 화자 미지정 연속 구절을 정상 병합(단, 상이 화자는 여전히 분리)
  const unlabeledPair = [
    { index: 1, start_sec: 1.0, end_sec: 2.0, speaker: "", source_lang: "en", target_lang: "ko",
      source_text: "This device works", translated_text: "이 장치는 아주" },
    { index: 2, start_sec: 2.05, end_sec: 4.0, speaker: "", source_lang: "en", target_lang: "ko",
      source_text: "without any power.", translated_text: "전원 없이 작동해." },
  ];
  assert.equal(joinKoreanDubbingCues(unlabeledPair, () => true).length, 1);
  assert.ok(estimateSegmentSpeechSec(rows[0], 1.08) > 3.0);
  assert.equal(computePlaybackSlotEnd(rows, 1, 0), 8.04);
});

test("invalidateSegments does not replay unrelated or past cues when joined turns are active", async () => {
  const fetchOrig = globalThis.fetch;
  const audioOrig = globalThis.AudioContext;
  const startedTexts = [];

  const startedSources = [];

  class FakeGain {
    constructor() { this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {} }; }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    async resume() {}
    async decodeAudioData() { return { duration: 1.0 }; }
    createBufferSource() {
      const src = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        connect() {},
        start() {
          startedTexts.push(src._label || "started");
          startedSources.push(src);
        },
        stop() {},
      };
      return src;
    }
  }
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url) => {
    if (String(url).includes("/api/tts/warmup")) {
      return { ok: true, json: async () => ({ ok: true }) };
    }
    return {
      ok: true,
      status: 200,
      headers: new Headers({ "X-Substream-TTS-Duration": "1.0" }),
      arrayBuffer: async () => new ArrayBuffer(64),
    };
  };

  let dubber = null;
  try {
    const segs = [
      { index: 1, start_sec: 1.0, end_sec: 2.0, speaker: "S1", source_lang: "en", target_lang: "ko",
        source_text: "Right now we are", translated_text: "지금 우리는" },
      { index: 2, start_sec: 2.04, end_sec: 3.5, speaker: "S1", source_lang: "en", target_lang: "ko",
        source_text: "opening the panel.", translated_text: "패널을 열고 있어." },
      { index: 3, start_sec: 5.0, end_sec: 7.0, speaker: "S1", source_lang: "en", target_lang: "ko",
        source_text: "Look at the sky.", translated_text: "하늘을 봐." },
      { index: 4, start_sec: 10.0, end_sec: 12.0, speaker: "S1", source_lang: "en", target_lang: "ko",
        source_text: "And adjust contrast.", translated_text: "그리고 대비를 조절해." },
    ];
    const video = { currentTime: 1.1, paused: false, ended: false, readyState: 4, playbackRate: 1 };
    dubber = createTtsDubber({
      getVideo: () => video,
      getSegments: () => segs,
      getSegmentsRevision: () => 1,
      isochronousMode: true,
    });
    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 35));
    dubber.tick();
    assert.equal(startedTexts.length, 1);

    // 4번 자막이 수정되어 invalidateSegments([4])를 호출해도, 방금 시작한 1+2 합본이 중복 재발화되지 않아야 함
    segs[3].translated_text = "대비를 조금 높여 봐.";
    dubber.invalidateSegments([4]);
    await new Promise((r) => setTimeout(r, 20));
    dubber.tick();
    assert.equal(startedTexts.length, 1);

    // 1+2 합본 재생이 끝난 뒤 5.1초에 3번을 재생하고, 과거 완료된 1번을 무효화해도 이미 지난 1번을 다시 읽지 않아야 함
    startedSources[0].onended?.();
    video.currentTime = 5.1;
    dubber.tick();
    assert.equal(startedTexts.length, 2);
    startedSources[1].onended?.();
    dubber.invalidateSegments([1]);
    dubber.tick();
    assert.equal(startedTexts.length, 2);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = audioOrig;
    globalThis.fetch = fetchOrig;
  }
});

test("joinKoreanDubbingCues combines up to 3 broken clause fragments into one fluent line", () => {
  const rows = [
    { index: 4, start_sec: 11.92, end_sec: 15.20, speaker: "S1", speaker_gender: "male", voice_id: "M3",
      source_lang: "en", target_lang: "ko",
      source_text: "make sure to grab the raw file from the link,", translated_text: "링크에서 원본 파일을 꼭 받아두고," },
    { index: 5, start_sec: 15.20, end_sec: 15.92, speaker: "S1", speaker_gender: "male", voice_id: "M3",
      source_lang: "en", target_lang: "ko",
      source_text: "and now let's", translated_text: "자, 이제" },
    { index: 6, start_sec: 15.92, end_sec: 16.80, speaker: "S1", speaker_gender: "male", voice_id: "M3",
      source_lang: "en", target_lang: "ko",
      source_text: "jump into it.", translated_text: "바로 시작해 보자." },
  ];
  const joined = joinKoreanDubbingCues(rows, () => true);
  assert.equal(joined.length, 1);
  assert.deepEqual(joined[0].dubbingContinuationIndices, [5, 6]);
  assert.equal(joined[0].end_sec, 16.80);
});

test("resolveSegmentTtsText prefers pre-condensed dub_text on standalone cues", () => {
  const segs = [
    {
      index: 1,
      start_sec: 1.0,
      end_sec: 2.2,
      source_lang: "en",
      target_lang: "ko",
      source_text: "Starting with scarcity.",
      translated_text: "희소성이라는 개념부터 시작하죠.",
      dub_text: "희소성 개념부터 시작해요.",
      dub_text_auto: true,
    },
  ];
  assert.equal(resolveSegmentTtsText(segs, 0), "희소성 개념부터 시작해요.");
});
