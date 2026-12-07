const test = require("node:test");
const assert = require("node:assert/strict");

const dubberMod = require("../ui/tts-dubber.js");

test("computeSlotMaxDuration caps overlapping interval against next subtitle", () => {
  const segs = [
    { start_sec: 1.0, end_sec: 5.0, translated_text: "첫 문장" },
    { start_sec: 3.1, end_sec: 6.0, translated_text: "둘째 문장" },
    { start_sec: 15.0, end_sec: 17.0, translated_text: "셋째 문장" },
  ];
  // 1번은 다음 자막이 3.1초에 시작하므로 3.1 - 1.0 - 0.06 = 2.04초 이내로 제한
  assert.equal(dubberMod.computeSlotMaxDuration(segs, 0, 0), 2.04);
  // 2번은 다음 자막이 15초라 여유가 있으므로 15.0 - 3.1 - 0.06 = 11.84초까지 압축 없이 허용
  assert.equal(dubberMod.computeSlotMaxDuration(segs, 1, 0), 11.84);
  assert.equal(dubberMod.computePlaybackSlotEnd(segs, 1, 0), 14.94);
});

test("findActiveSegmentIndex handles binary search and offset shifts", () => {
  const segs = [
    { start_sec: 2.0, end_sec: 4.5, translated_text: "하나" },
    { start_sec: 7.0, end_sec: 10.0, translated_text: "둘" },
  ];
  assert.equal(dubberMod.findActiveSegmentIndex(segs, 1.0, 0), -1);
  assert.equal(dubberMod.findActiveSegmentIndex(segs, 2.5, 0), 0);
  assert.equal(dubberMod.findActiveSegmentIndex(segs, 5.5, 0), -1);
  assert.equal(dubberMod.findActiveSegmentIndex(segs, 8.2, 0), 1);
  // +1.0초 싱크 오프셋 적용 시 7초 자막은 8초에 활성화
  assert.equal(dubberMod.findActiveSegmentIndex(segs, 7.5, 1.0), -1);
  assert.equal(dubberMod.findActiveSegmentIndex(segs, 8.2, 1.0), 1);
});

test("selectPrefetchIndices skips empty cues and limits horizon/count", () => {
  const segs = [
    { start_sec: 0.5, end_sec: 2.0, translated_text: "과거" },
    { start_sec: 5.0, end_sec: 7.0, translated_text: "" },
    { start_sec: 6.0, end_sec: 8.0, translated_text: "현재1" },
    { start_sec: 9.0, end_sec: 11.0, translated_text: "현재2" },
    { start_sec: 45.0, end_sec: 48.0, translated_text: "먼 미래" },
  ];
  assert.deepEqual(dubberMod.selectPrefetchIndices(segs, 5.5, 20, 0, 5), [2, 3]);
});

test("createTtsDubber manages prefetch, playback, ducking, and seek reset", async () => {
  const sourcesCreated = [];
  const gainOps = [];

  class FakeGain {
    constructor() {
      this.gain = {
        value: 1,
        setTargetAtTime(val) {
          this.value = val;
          gainOps.push(val);
        },
        setValueAtTime(val) {
          this.value = val;
          gainOps.push(val);
        },
      };
    }
    connect() {}
  }

  class FakeAudioCtx {
    constructor() {
      this.currentTime = 0;
      this.state = "running";
      this.destination = {};
    }
    createGain() {
      return new FakeGain();
    }
    createMediaElementSource() {
      return { connect() {} };
    }
    createBufferSource() {
      const src = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        connect() {},
        start(when, off) {
          src.startedAt = { when, off };
          sourcesCreated.push(src);
        },
        stop() {
          src.stopped = true;
        },
      };
      return src;
    }
    async decodeAudioData() {
      return { duration: 1.8 };
    }
    async resume() {}
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url) => {
    if (String(url).includes("/api/tts/warmup")) {
      return { ok: true, json: async () => ({ ok: true }) };
    }
    return {
      ok: true,
      status: 200,
      headers: { get: () => "1.800" },
      arrayBuffer: async () => new ArrayBuffer(128),
    };
  };

  try {
    const fakeVideo = { currentTime: 2.2, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    const segs = [{ start_sec: 2.0, end_sec: 4.5, translated_text: "테스트 문장입니다" }];
    const statuses = [];
    const dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      duckLevel: 0.2,
      onStatus: (s) => statuses.push(s),
    });

    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 25));
    dubber.tick();

    assert.equal(sourcesCreated.length, 1);
    assert.equal(sourcesCreated[0].startedAt.off, 0);
    assert.equal(dubber.getState().ducked, true);

    // 발화 종료 시 원음 더킹 자동 해제
    sourcesCreated[0].onended();
    assert.equal(dubber.getState().ducked, false);

    // 시크 후 같은 구간으로 돌아오면 재재생 가능
    dubber.handleSeek();
    dubber.tick();
    assert.equal(sourcesCreated.length, 2);
  } finally {
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("resolveSegmentVoiceId & auto mode send per-speaker voice_id per segment", async () => {
  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S1", speaker_gender: "male", voice_id: "M4" }, "auto"),
    "M4"
  );
  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S2", speaker_gender: "female", voice_id: "" }, "auto"),
    "F2"
  );
  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S2", speaker_gender: "female", voice_id: "" }, "female"),
    "F2"
  );
  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S1", speaker_gender: "female", voice_id: "" }, "male"),
    "M3"
  );
  assert.equal(
    dubberMod.resolveSegmentVoiceId(
      { speaker: "S2", speaker_gender: "female", voice_id: "" },
      "female",
      null,
      "supertonic",
      { femaleVoiceId: "F4", maleVoiceId: "M1" }
    ),
    "F4"
  );
  // 남·여 자동(auto) 모드에서도 고급에서 선택한 남·여 목소리를 기본값으로 사용
  assert.equal(
    dubberMod.resolveSegmentVoiceId(
      { speaker: "S1", speaker_gender: "female", voice_id: "F2" },
      "auto",
      null,
      "supertonic",
      { femaleVoiceId: "F4", maleVoiceId: "M1" }
    ),
    "F4"
  );
  assert.equal(
    dubberMod.resolveSegmentVoiceId(
      { speaker: "S2", speaker_gender: "male", voice_id: "M3" },
      "auto",
      null,
      "supertonic",
      { femaleVoiceId: "F4", maleVoiceId: "M1" }
    ),
    "M1"
  );
  // 구 기본값 F1이 내려와도 기본 여성값 F2로 정제
  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S1", speaker_gender: "female", voice_id: "F1" }, "auto"),
    "F2"
  );
  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S2", speaker_gender: "female", voice_id: "F2" }, "M5"),
    "M5"
  );
  const overrides = new Map([["S1", "F5"]]);
  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S1", speaker_gender: "female", voice_id: "F2" }, "auto", overrides),
    "F5"
  );

  const synthRequests = [];
  class FakeGain {
    constructor() {
      this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {} };
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() {
      this.currentTime = 0;
      this.state = "running";
      this.destination = {};
    }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    createBufferSource() {
      return { buffer: null, playbackRate: { value: 1 }, onended: null, connect() {}, start() {}, stop() {} };
    }
    async decodeAudioData() { return { duration: 1.5 }; }
    async resume() {}
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url, init) => {
    const u = String(url);
    if (u.includes("/api/tts/warmup")) return { ok: true, json: async () => ({ ok: true }) };
    if (u.includes("/api/tts/synthesize")) {
      synthRequests.push(JSON.parse(init.body));
    }
    return { ok: true, status: 200, headers: { get: () => "1.5" }, arrayBuffer: async () => new ArrayBuffer(64) };
  };

  try {
    const fakeVideo = { currentTime: 1.2, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    const segs = [
      { start_sec: 1.0, end_sec: 3.0, translated_text: "여성 대사입니다.", speaker: "S1", speaker_gender: "female", voice_id: "F2" },
      { start_sec: 4.0, end_sec: 6.0, translated_text: "남성 대사입니다.", speaker: "S2", speaker_gender: "male", voice_id: "M4" },
    ];
    const dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      voiceId: "auto",
    });
    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 30));

    const voicesUsed = synthRequests.map((r) => r.voice_id);
    assert.ok(voicesUsed.includes("F2"), `expected F2 in ${JSON.stringify(voicesUsed)}`);
    assert.ok(voicesUsed.includes("M4"), `expected M4 in ${JSON.stringify(voicesUsed)}`);

    // 소급 화자/성별 분석으로 뒤늦게 voice_id가 할당되면 refreshPrefetch가 즉시 새 성우로 재프리페치해야 함
    segs.push({ start_sec: 7.0, end_sec: 9.0, translated_text: "소급 남성 대사입니다." });
    fakeVideo.currentTime = 4.2;
    dubber.refreshPrefetch();
    await new Promise((r) => setTimeout(r, 20));
    const beforeCount = synthRequests.length;
    segs[2].speaker = "S3";
    segs[2].speaker_gender = "male";
    segs[2].voice_id = "M5";
    dubber.refreshPrefetch();
    await new Promise((r) => setTimeout(r, 30));
    const afterVoices = synthRequests.slice(beforeCount).map((r) => r.voice_id);
    assert.ok(afterVoices.includes("M5"), `expected backfilled M5 in ${JSON.stringify(afterVoices)}`);
  } finally {
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("tick queues overlapping next segment without mid-word cutoff and applies catchup rate on handoff", async () => {
  const sourcesCreated = [];
  class FakeGain {
    constructor() {
      this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {} };
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() {
      this.currentTime = 0;
      this.state = "running";
      this.destination = {};
    }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    createBufferSource() {
      const node = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        stopped: false,
        startedAt: null,
        connect() {},
        start(w, off) { node.startedAt = { w, off }; },
        stop() { node.stopped = true; },
      };
      sourcesCreated.push(node);
      return node;
    }
    async decodeAudioData() { return { duration: 2.2 }; }
    async resume() {}
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes("/api/tts/warmup")) return { ok: true, json: async () => ({ ok: true }) };
    return { ok: true, status: 200, headers: { get: () => "2.2" }, arrayBuffer: async () => new ArrayBuffer(64) };
  };

  try {
    const fakeVideo = { currentTime: 0.2, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    const segs = [
      { start_sec: 0.0, end_sec: 1.0, translated_text: "첫 번째 문장이 조금 깁니다" },
      { start_sec: 1.05, end_sec: 3.4, translated_text: "곧바로 이어지는 두 번째 문장" },
    ];
    const dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      getSubtitleOffsetSec: () => 0,
      voiceId: "F1",
    });

    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 30));
    dubber.tick();

    assert.equal(sourcesCreated.length, 1);
    assert.equal(sourcesCreated[0].stopped, false);

    // 1.1초(+0.9초 전진, seek 아님)로 진입 -> 두 번째 자막 텀이지만 첫 번째 대사가 아직 ~1.9초 미만 남음
    fakeVideo.currentTime = 1.1;
    dubber.tick();

    // 중간 절단 없이 큐 대기 상태여야 하며, 첫 번째 음성은 stopped 되지 않고 음정 변조 없는 미세 캐치업(<=1.035x)만 적용됨
    assert.equal(sourcesCreated[0].stopped, false);
    assert.equal(sourcesCreated.length, 1);
    assert.equal(dubber.getState().queuedCount, 1);
    assert.ok(sourcesCreated[0].playbackRate.value > 1.005 && sourcesCreated[0].playbackRate.value <= 1.036);

    // 앞 대사 자연 종료 시 대기 중이던 두 번째 대사가 자동 연속 재생 + 미세 캐치업 배속 적용
    sourcesCreated[0].onended();
    assert.equal(sourcesCreated.length, 2);
    assert.equal(dubber.getState().queuedCount, 0);
    assert.ok(sourcesCreated[1].playbackRate.value >= 1.0 && sourcesCreated[1].playbackRate.value <= 1.036);

    // 시크 시 재생 중인 소스가 정리됨
    dubber.handleSeek();
    assert.equal(sourcesCreated[1].stopped, true);
  } finally {
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("onSpeakingChange and getSpeakingSegmentIndex lock UI subtitle to active voice across cue transition", async () => {
  const sourcesCreated = [];
  class FakeGain {
    constructor() {
      this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {} };
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() {
      this.state = "running";
      this.currentTime = 0;
      this.destination = {};
    }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
    close() { return Promise.resolve(); }
    decodeAudioData() { return Promise.resolve({ duration: 2.2 }); }
    createBufferSource() {
      const src = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        stopped: false,
        connect() {},
        start() {},
        stop() { this.stopped = true; },
        disconnect() {},
      };
      sourcesCreated.push(src);
      return src;
    }
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes("/api/tts/warmup")) return { ok: true, json: async () => ({ ok: true }) };
    return { ok: true, status: 200, headers: { get: () => "2.2" }, arrayBuffer: async () => new ArrayBuffer(64) };
  };

  try {
    const fakeVideo = { currentTime: 0.2, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    const segs = [
      { start_sec: 0.0, end_sec: 1.0, translated_text: "첫 번째 빠른 대사입니다" },
      { start_sec: 1.05, end_sec: 3.4, translated_text: "이어지는 두 번째 대사입니다" },
    ];
    const speakingEvents = [];
    const dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      getSubtitleOffsetSec: () => 0,
      voiceId: "F1",
      onSpeakingChange: (idx) => speakingEvents.push(idx),
    });

    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 30));
    dubber.tick();

    assert.equal(dubber.getSpeakingSegmentIndex(), 0);
    assert.equal(dubber.getState().speakingIndex, 0);
    assert.deepEqual(speakingEvents, [0]);

    // 영상 시간은 2번 자막(1.05~)으로 넘어갔어도 음성이 0번을 읽는 중이면 speakingIndex는 0으로 고정되어야 함
    fakeVideo.currentTime = 1.2;
    dubber.tick();
    assert.equal(dubber.getSpeakingSegmentIndex(), 0);
    assert.equal(dubber.getState().queuedCount, 1);

    // 0번 음성 완독 후 1번으로 전환될 때 speakingIndex=1 통지
    sourcesCreated[0].onended();
    assert.equal(dubber.getSpeakingSegmentIndex(), 1);
    assert.equal(dubber.getState().speakingIndex, 1);
    assert.deepEqual(speakingEvents, [0, 1]);

    // 1번 음성까지 모두 끝나면 -1 복귀
    sourcesCreated[1].onended();
    assert.equal(dubber.getSpeakingSegmentIndex(), -1);
    assert.deepEqual(speakingEvents, [0, 1, -1]);
  } finally {
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("zero-drift scheduler cuts excessive overrun, rejects stale queue (>0.75s), and tracks segIndex across array reorder", async () => {
  const sourcesCreated = [];
  class FakeGain {
    constructor() {
      this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {} };
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() {
      this.state = "running";
      this.currentTime = 0;
      this.destination = {};
    }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
    close() { return Promise.resolve(); }
    decodeAudioData() { return Promise.resolve({ duration: 2.0 }); }
    createBufferSource() {
      const src = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        stopped: false,
        startedAt: null,
        connect() {},
        start(w, off) { src.startedAt = { w, off }; },
        stop() { this.stopped = true; },
        disconnect() {},
      };
      sourcesCreated.push(src);
      return src;
    }
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  const abortedSignals = [];
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url, init) => {
    const u = String(url);
    if (u.includes("/api/tts/warmup")) return { ok: true, json: async () => ({ ok: true }) };
    if (init && init.signal) {
      init.signal.addEventListener("abort", () => abortedSignals.push(u));
    }
    return { ok: true, status: 200, headers: { get: () => "2.0" }, arrayBuffer: async () => new ArrayBuffer(64) };
  };

  try {
    const fakeVideo = { currentTime: 0.35, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    const segs = [
      { index: 101, start_sec: 0.0, end_sec: 1.0, translated_text: "첫 대사입니다." },
      { index: 102, start_sec: 1.05, end_sec: 3.1, translated_text: "둘째 대사입니다." },
      { index: 103, start_sec: 3.15, end_sec: 5.5, translated_text: "셋째 대사입니다." },
    ];
    const dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      voiceId: "F1",
    });

    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 30));
    dubber.tick();
    assert.equal(sourcesCreated.length, 1);
    assert.equal(dubber.getSpeakingSegment().segIndex, 101);

    // 배열 앞부분 삽입으로 idx가 밀려도 segIndex 추적이 유지되어야 함
    segs.unshift({ index: 100, start_sec: 0.0, end_sec: 0.01, translated_text: "" });
    assert.equal(dubber.getSpeakingSegmentIndex(), 1);
    assert.equal(dubber.getSpeakingSegment().segIndex, 101);
    segs.shift();

    // +0.85초 전진(seek 아님) -> 101번 종료(1.0) 직후라 최대 1개 대기열(102번)만 허용
    fakeVideo.currentTime = 1.2;
    dubber.tick();
    assert.equal(dubber.getState().queuedCount, 1);

    // +0.80초 추가 전진(2.0s): 발화 중인 대사를 단어 중간에 자르지 않고 끝까지 완결(stopped=false)한 뒤 다음 시크에 정시 전환
    fakeVideo.currentTime = 2.0;
    dubber.tick();
    assert.equal(Boolean(sourcesCreated[0].stopped), false);
    assert.equal(sourcesCreated.length, 1);
    assert.equal(dubber.getSpeakingSegment().segIndex, 101);

    // 시크 후 +1.25초(3.25s) 이동해 103번 구간 정시 재생 확인
    fakeVideo.currentTime = 3.25;
    dubber.handleSeek();
    dubber.tick();
    assert.equal(sourcesCreated.length, 2);
    assert.equal(dubber.getSpeakingSegment().segIndex, 103);
  } finally {
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("refreshPrefetch keeps matching inflight fetches alive and aborts only stale voice fetches", async () => {
  const pendingResolvers = [];
  let abortedCount = 0;
  class FakeGain {
    constructor() { this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {} }; }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
    decodeAudioData() { return Promise.resolve({ duration: 1.5 }); }
    createBufferSource() {
      return { buffer: null, playbackRate: { value: 1 }, onended: null, connect() {}, start() {}, stop() {} };
    }
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = (url, init) => {
    const u = String(url);
    if (u.includes("/api/tts/warmup")) {
      return Promise.resolve({ ok: true, json: async () => ({ ok: true }) });
    }
    return new Promise((resolve, reject) => {
      if (init && init.signal) {
        init.signal.addEventListener("abort", () => {
          abortedCount += 1;
          const err = new Error("Aborted");
          err.name = "AbortError";
          reject(err);
        });
      }
      pendingResolvers.push(() =>
        resolve({ ok: true, status: 200, headers: { get: () => "1.5" }, arrayBuffer: async () => new ArrayBuffer(64) })
      );
    });
  };

  let dubber = null;
  try {
    const fakeVideo = { currentTime: 0.1, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    const segs = [
      { index: 1, start_sec: 0.0, end_sec: 2.0, translated_text: "유지 대사", speaker: "S1", voice_id: "F1" },
      { index: 2, start_sec: 2.1, end_sec: 4.0, translated_text: "변경 대사", speaker: "S2", voice_id: "F1" },
    ];
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      voiceId: "auto",
    });

    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 15));
    // 세그먼트 변화 없이 refreshPrefetch 호출 -> 기존 inflight 2건 모두 취소되지 않아야 함
    dubber.refreshPrefetch();
    assert.equal(abortedCount, 0);

    // 2번 화자만 M4로 바뀌면 M4 키만 달라지므로 기존 2번(F1) 1건만 취소되고 1번(F1)은 유지되어야 함
    segs[1].voice_id = "M4";
    dubber.refreshPrefetch();
    assert.equal(abortedCount, 1);
  } finally {
    dubber?.setEnabled(false);
    while (pendingResolvers.length > 0) {
      pendingResolvers.shift()();
    }
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("speech_onset_sec 우선 동기화 및 Web Audio 미래 정밀 예약 스케줄링 검증", async () => {
  const seg = { index: 1, start_sec: 4.1, speech_onset_sec: 5.0, end_sec: 7.2, translated_text: "정밀 동기화 테스트" };
  assert.equal(dubberMod.getSegmentSyncStart(seg, 0), 5.0);
  assert.equal(dubberMod.getSegmentSyncStart(seg, 0.25), 5.25);

  // speech_onset_sec=5.0 이면 4.5초 시점에는 아직 트리거되지 않아야 함
  assert.equal(dubberMod.findActiveSegmentIndex([seg], 4.5, 0), -1);
  assert.equal(dubberMod.findActiveSegmentIndex([seg], 5.05, 0), 0);

  const startedCalls = [];
  class FakeGain {
    constructor() {
      this.gain = { value: 1, setValueAtTime() {}, linearRampToValueAtTime() {}, setTargetAtTime() {}, cancelScheduledValues() {} };
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() {
      this.state = "running";
      this.currentTime = 10.0;
      this.destination = {};
    }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
    decodeAudioData() { return Promise.resolve({ duration: 1.6 }); }
    createBufferSource() {
      const node = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        connect() {},
        start(when, off) { startedCalls.push({ when, off }); },
        stop() {},
      };
      return node;
    }
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url) => {
    if (String(url).includes("/api/tts/warmup")) return { ok: true, json: async () => ({ ok: true }) };
    return { ok: true, status: 200, headers: { get: () => "1.6" }, arrayBuffer: async () => new ArrayBuffer(64) };
  };

  let dubber = null;
  try {
    // speech_onset_sec=5.0 직전 60ms(t=4.94)에서 사전 예약 스케줄링 검증
    const fakeVideo = { currentTime: 4.94, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => [seg],
    });
    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 25));
    dubber.tick();

    assert.equal(startedCalls.length, 1);
    assert.ok(startedCalls[0].when >= 10.05 && startedCalls[0].when <= 10.07);
    assert.equal(startedCalls[0].off, 0);

    // 시크 후 미세 폴링 지연(5.06초, +60ms) 진입 시 첫 음절 절단 없이 offset=0으로 시작해야 함
    dubber.handleSeek();
    fakeVideo.currentTime = 5.06;
    dubber.tick();
    assert.equal(startedCalls.length, 2);
    assert.equal(startedCalls[1].off, 0);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("tts-dubber: BGM 보존 스템 활성화 시 video.muted를 강제하지 않고 WebAudio videoGain만 0으로 낮춰 TTS 성우 음성을 보존한다", () => {
  const createdGains = [];
  class FakeGainParam {
    constructor() { this.value = 1; this.targets = []; }
    setValueAtTime(v) { this.value = v; this.targets.push(v); }
    setTargetAtTime(v) { this.value = v; this.targets.push(v); }
  }
  class FakeGain {
    constructor() {
      this.gain = new FakeGainParam();
      createdGains.push(this);
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  let bgmStemActive = false;
  const fakeVideo = { currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 0.85, playbackRate: 1 };
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      isBgmStemActive: () => bgmStemActive,
      getSegments: () => [],
      ttsVolume: 1.0,
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // Gain 생성 순서: [0]=ttsGain, [1]=videoGain
    const ttsGain = createdGains[0];
    const videoGain = createdGains[1];
    assert.ok(ttsGain && videoGain);
    assert.equal(fakeVideo.muted, false);
    assert.ok(videoGain.gain.value > 0.9);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 활성화 -> video.muted는 false 유지, videoGain만 0으로 뮤트, ttsGain은 마스터 볼륨(0.85) 유지!
    bgmStemActive = true;
    dubber.syncMediaRouting();
    assert.equal(fakeVideo.muted, false);
    assert.equal(videoGain.gain.value, 0);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 비활성화 -> videoGain 즉시 복구
    bgmStemActive = false;
    dubber.syncMediaRouting();
    assert.ok(videoGain.gain.value > 0.9);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});

test("resolveSegmentVoiceId & buildClipKey support qwen3 and qwen3_clone engines", () => {
  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S1", speaker_gender: "female" }, "auto", null, "qwen3"),
    "sohee"
  );
  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S1", speaker_gender: "male" }, "auto", null, "qwen3"),
    "ryan"
  );
  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S2", speaker_gender: "male" }, "auto", null, "qwen3"),
    "dylan"
  );
  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S1", speaker_gender: "female" }, "ryan", null, "qwen3"),
    "ryan"
  );
  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S1", speaker_gender: "male" }, "auto", null, "qwen3_clone"),
    "clone"
  );

  const s1Key = dubberMod.buildClipKey({ speaker: "S1", translated_text: "안녕" }, "clone", 1.08, 2.0, "qwen3_clone");
  const s2Key = dubberMod.buildClipKey({ speaker: "S2", translated_text: "안녕" }, "clone", 1.08, 2.0, "qwen3_clone");
  const stKey = dubberMod.buildClipKey({ speaker: "S1", translated_text: "안녕" }, "F1", 1.08, 2.0, "supertonic");
  assert.notEqual(s1Key, s2Key);
  assert.notEqual(s1Key, stKey);
});

test("createTtsDubber forwards engine, session_id, speaker on qwen3_clone switch", async () => {
  const fetchCalls = [];
  class FakeGain {
    constructor() { this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {} }; }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
    decodeAudioData() { return Promise.resolve({ duration: 1.5 }); }
    createBufferSource() {
      return { buffer: null, playbackRate: { value: 1 }, onended: null, connect() {}, start() {}, stop() {} };
    }
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url, init = {}) => {
    fetchCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : null });
    if (String(url).includes("/api/tts/warmup")) {
      return { ok: true, json: async () => ({ ok: true }) };
    }
    return { ok: true, status: 200, headers: { get: () => "1.500" }, arrayBuffer: async () => new ArrayBuffer(64) };
  };

  let dubber = null;
  try {
    const fakeVideo = { currentTime: 1.0, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    const segs = [{ index: 1, start_sec: 1.0, end_sec: 3.5, speaker: "S1", speaker_gender: "male", translated_text: "테스트입니다." }];
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      getSessionId: () => "sess_qwen_1",
      engine: "qwen3_clone",
      voiceId: "clone",
    });
    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 25));

    const warmupCall = fetchCalls.find((c) => c.url.includes("/api/tts/warmup"));
    assert.ok(warmupCall && warmupCall.url.includes("engine=qwen3_clone"));
    const synthCall = fetchCalls.find((c) => c.url.includes("/api/tts/synthesize"));
    assert.ok(synthCall);
    assert.equal(synthCall.body.engine, "qwen3_clone");
    assert.equal(synthCall.body.voice_id, "clone");
    assert.equal(synthCall.body.session_id, "sess_qwen_1");
    assert.equal(synthCall.body.speaker, "S1");
    assert.equal(synthCall.body.speaker_gender, "male");
    assert.equal(synthCall.body.segment_start_sec, 1);
    assert.equal(synthCall.body.segment_end_sec, 3.5);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("tts-dubber: BGM 보존 스템 활성화 시 video.muted를 강제하지 않고 WebAudio videoGain만 0으로 낮춰 TTS 성우 음성을 보존한다", () => {
  const createdGains = [];
  class FakeGainParam {
    constructor() { this.value = 1; this.targets = []; }
    setValueAtTime(v) { this.value = v; this.targets.push(v); }
    setTargetAtTime(v) { this.value = v; this.targets.push(v); }
  }
  class FakeGain {
    constructor() {
      this.gain = new FakeGainParam();
      createdGains.push(this);
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  let bgmStemActive = false;
  const fakeVideo = { currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 0.85, playbackRate: 1 };
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      isBgmStemActive: () => bgmStemActive,
      getSegments: () => [],
      ttsVolume: 1.0,
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // Gain 생성 순서: [0]=ttsGain, [1]=videoGain
    const ttsGain = createdGains[0];
    const videoGain = createdGains[1];
    assert.ok(ttsGain && videoGain);
    assert.equal(fakeVideo.muted, false);
    assert.ok(videoGain.gain.value > 0.9);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 활성화 -> video.muted는 false 유지, videoGain만 0으로 뮤트, ttsGain은 마스터 볼륨(0.85) 유지!
    bgmStemActive = true;
    dubber.syncMediaRouting();
    assert.equal(fakeVideo.muted, false);
    assert.equal(videoGain.gain.value, 0);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 비활성화 -> videoGain 즉시 복구
    bgmStemActive = false;
    dubber.syncMediaRouting();
    assert.ok(videoGain.gain.value > 0.9);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});

test("createTtsDubber pauses retry storm cleanly on HTTP 503 and reports error", async () => {
  const fetchCalls = [];
  const errors = [];
  const statuses = [];

  class FakeGain {
    constructor() { this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {} }; }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
    decodeAudioData() { return Promise.resolve({ duration: 1.5 }); }
    createBufferSource() {
      return { buffer: null, playbackRate: { value: 1 }, onended: null, connect() {}, start() {}, stop() {} };
    }
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url) => {
    fetchCalls.push(String(url));
    if (String(url).includes("/api/tts/warmup")) {
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    return {
      ok: false,
      status: 503,
      json: async () => ({ detail: "GPU VRAM 여유 부족 (1200MB)" }),
    };
  };

  let dubber = null;
  try {
    const fakeVideo = { currentTime: 1.0, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    const segs = [
      { index: 1, start_sec: 1.0, end_sec: 3.5, translated_text: "오류 테스트 문장 1" },
      { index: 2, start_sec: 4.0, end_sec: 6.5, translated_text: "오류 테스트 문장 2" },
    ];
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      engine: "qwen3",
      voiceId: "sohee",
      onStatus: (s) => statuses.push(s),
      onError: (m) => errors.push(m),
    });
    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 25));

    // 동일·후속 클립 재-틱 시 전역 5xx 쿨다운으로 반복 재요청 금지
    const callsAfterFirst = fetchCalls.length;
    dubber.tick();
    fakeVideo.currentTime = 4.2;
    dubber.tick();
    await new Promise((r) => setTimeout(r, 15));
    assert.equal(fetchCalls.length, callsAfterFirst);
    assert.ok(errors.some((e) => e.includes("GPU VRAM 여유 부족")));
    assert.equal(statuses[statuses.length - 1].phase, "error");
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("tts-dubber: BGM 보존 스템 활성화 시 video.muted를 강제하지 않고 WebAudio videoGain만 0으로 낮춰 TTS 성우 음성을 보존한다", () => {
  const createdGains = [];
  class FakeGainParam {
    constructor() { this.value = 1; this.targets = []; }
    setValueAtTime(v) { this.value = v; this.targets.push(v); }
    setTargetAtTime(v) { this.value = v; this.targets.push(v); }
  }
  class FakeGain {
    constructor() {
      this.gain = new FakeGainParam();
      createdGains.push(this);
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  let bgmStemActive = false;
  const fakeVideo = { currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 0.85, playbackRate: 1 };
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      isBgmStemActive: () => bgmStemActive,
      getSegments: () => [],
      ttsVolume: 1.0,
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // Gain 생성 순서: [0]=ttsGain, [1]=videoGain
    const ttsGain = createdGains[0];
    const videoGain = createdGains[1];
    assert.ok(ttsGain && videoGain);
    assert.equal(fakeVideo.muted, false);
    assert.ok(videoGain.gain.value > 0.9);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 활성화 -> video.muted는 false 유지, videoGain만 0으로 뮤트, ttsGain은 마스터 볼륨(0.85) 유지!
    bgmStemActive = true;
    dubber.syncMediaRouting();
    assert.equal(fakeVideo.muted, false);
    assert.equal(videoGain.gain.value, 0);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 비활성화 -> videoGain 즉시 복구
    bgmStemActive = false;
    dubber.syncMediaRouting();
    assert.ok(videoGain.gain.value > 0.9);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});

test("tts-dubber: GPU 엔진 워밍업 중 tick() 반복 호출 시 스탬피드(동시 폭주) 없이 현재 세그먼트만 순차 합성한다", async () => {
  const synthTexts = [];
  let resolveWarmup = null;

  class FakeGain {
    constructor() {
      this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {}, cancelScheduledValues() {}, linearRampToValueAtTime() {} };
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
    decodeAudioData() { return Promise.resolve({ duration: 1.5 }); }
    createBufferSource() {
      return { buffer: null, playbackRate: { value: 1 }, onended: null, connect() {}, start() {}, stop() {} };
    }
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url, opts) => {
    if (String(url).includes("/api/tts/warmup")) {
      await new Promise((r) => { resolveWarmup = r; });
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    const body = JSON.parse(opts?.body || "{}");
    synthTexts.push(body.text);
    await new Promise((r) => setTimeout(r, 20));
    return {
      ok: true,
      status: 200,
      headers: { get: () => null },
      arrayBuffer: async () => new ArrayBuffer(16),
    };
  };

  let dubber = null;
  try {
    const fakeVideo = { currentTime: 1.0, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    const segs = [
      { index: 1, start_sec: 0.5, end_sec: 2.5, translated_text: "과거 구간 문장 1" },
      { index: 2, start_sec: 10.0, end_sec: 13.0, translated_text: "현재 재생 문장 2" },
      { index: 3, start_sec: 13.2, end_sec: 16.0, translated_text: "다음 예열 문장 3" },
    ];
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      engine: "qwen3",
      voiceId: "sohee",
    });
    dubber.setEnabled(true);
    // 워밍업 대기 중 비디오 시간이 10.5초로 진행되며 tick() 다중 호출
    for (let i = 0; i < 10; i += 1) {
      fakeVideo.currentTime = 1.0 + i * 1.0;
      dubber.tick();
    }
    fakeVideo.currentTime = 10.5;
    dubber.tick();
    assert.equal(synthTexts.length, 0);

    // 워밍업 완료 시 이미 지나간 1번 구간(end=2.5s)은 건너뛰고 2번 구간부터 단 1개씩 순차 합성
    resolveWarmup();
    await new Promise((r) => setTimeout(r, 10));
    assert.deepEqual(synthTexts, ["현재 재생 문장 2"]);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("tts-dubber: BGM 보존 스템 활성화 시 video.muted를 강제하지 않고 WebAudio videoGain만 0으로 낮춰 TTS 성우 음성을 보존한다", () => {
  const createdGains = [];
  class FakeGainParam {
    constructor() { this.value = 1; this.targets = []; }
    setValueAtTime(v) { this.value = v; this.targets.push(v); }
    setTargetAtTime(v) { this.value = v; this.targets.push(v); }
  }
  class FakeGain {
    constructor() {
      this.gain = new FakeGainParam();
      createdGains.push(this);
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  let bgmStemActive = false;
  const fakeVideo = { currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 0.85, playbackRate: 1 };
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      isBgmStemActive: () => bgmStemActive,
      getSegments: () => [],
      ttsVolume: 1.0,
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // Gain 생성 순서: [0]=ttsGain, [1]=videoGain
    const ttsGain = createdGains[0];
    const videoGain = createdGains[1];
    assert.ok(ttsGain && videoGain);
    assert.equal(fakeVideo.muted, false);
    assert.ok(videoGain.gain.value > 0.9);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 활성화 -> video.muted는 false 유지, videoGain만 0으로 뮤트, ttsGain은 마스터 볼륨(0.85) 유지!
    bgmStemActive = true;
    dubber.syncMediaRouting();
    assert.equal(fakeVideo.muted, false);
    assert.equal(videoGain.gain.value, 0);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 비활성화 -> videoGain 즉시 복구
    bgmStemActive = false;
    dubber.syncMediaRouting();
    assert.ok(videoGain.gain.value > 0.9);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});

test("tts-dubber: GPU 엔진(qwen3) 합성 완료 직후 다음 미합성 자막 구간에 진입해도 앞 음절 잘림 없이(offset=0) 즉시 재생한다", async () => {
  const startedSources = [];
  let resolveSynth1 = null;

  class FakeGain {
    constructor() {
      this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {}, cancelScheduledValues() {}, linearRampToValueAtTime() {} };
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
    decodeAudioData() { return Promise.resolve({ duration: 2.2 }); }
    createBufferSource() {
      const src = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        connect() {},
        start(when, offset) {
          startedSources.push({ when, offset, rate: this.playbackRate.value });
        },
        stop() {},
      };
      return src;
    }
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url, opts) => {
    if (String(url).includes("/api/tts/warmup")) {
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    const body = JSON.parse(opts?.body || "{}");
    if (body.text === "연속 자막 첫 문장") {
      await new Promise((r) => { resolveSynth1 = r; });
    } else {
      await new Promise((r) => setTimeout(r, 80));
    }
    return {
      ok: true,
      status: 200,
      headers: { get: () => null },
      arrayBuffer: async () => new ArrayBuffer(16),
    };
  };

  let dubber = null;
  try {
    const fakeVideo = { currentTime: 1.0, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    const segs = [
      { index: 1, start_sec: 1.0, end_sec: 3.0, translated_text: "연속 자막 첫 문장" },
      { index: 2, start_sec: 3.05, end_sec: 5.5, translated_text: "연속 자막 둘째 문장" },
    ];
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      engine: "qwen3",
      voiceId: "sohee",
    });
    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 15));

    // GPU 합성(2.2초 소요) 완료 시점에 비디오는 이미 3.2초(2번 자막 구간)로 넘어간 상황
    fakeVideo.currentTime = 3.2;
    resolveSynth1();
    await new Promise((r) => setTimeout(r, 20));

    assert.equal(startedSources.length, 1);
    assert.equal(startedSources[0].offset, 0);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("tts-dubber: BGM 보존 스템 활성화 시 video.muted를 강제하지 않고 WebAudio videoGain만 0으로 낮춰 TTS 성우 음성을 보존한다", () => {
  const createdGains = [];
  class FakeGainParam {
    constructor() { this.value = 1; this.targets = []; }
    setValueAtTime(v) { this.value = v; this.targets.push(v); }
    setTargetAtTime(v) { this.value = v; this.targets.push(v); }
  }
  class FakeGain {
    constructor() {
      this.gain = new FakeGainParam();
      createdGains.push(this);
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  let bgmStemActive = false;
  const fakeVideo = { currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 0.85, playbackRate: 1 };
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      isBgmStemActive: () => bgmStemActive,
      getSegments: () => [],
      ttsVolume: 1.0,
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // Gain 생성 순서: [0]=ttsGain, [1]=videoGain
    const ttsGain = createdGains[0];
    const videoGain = createdGains[1];
    assert.ok(ttsGain && videoGain);
    assert.equal(fakeVideo.muted, false);
    assert.ok(videoGain.gain.value > 0.9);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 활성화 -> video.muted는 false 유지, videoGain만 0으로 뮤트, ttsGain은 마스터 볼륨(0.85) 유지!
    bgmStemActive = true;
    dubber.syncMediaRouting();
    assert.equal(fakeVideo.muted, false);
    assert.equal(videoGain.gain.value, 0);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 비활성화 -> videoGain 즉시 복구
    bgmStemActive = false;
    dubber.syncMediaRouting();
    assert.ok(videoGain.gain.value > 0.9);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});

test("short subtitle with wide silence gap before next subtitle does not compress or rush playback", async () => {
  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  const startedSources = [];
  const synthPayloads = [];

  class FakeAudioContext {
    constructor() {
      this.state = "running";
      this.currentTime = 0;
      this.destination = {};
    }
    resume() { return Promise.resolve(); }
    close() { return Promise.resolve(); }
    createGain() {
      return {
        gain: { value: 1, setTargetAtTime() {}, setValueAtTime() {}, cancelScheduledValues() {} },
        connect() {},
        disconnect() {},
      };
    }
    createMediaElementSource() {
      return { connect() {} };
    }
    createBufferSource() {
      const node = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        connect() {},
        disconnect() {},
        start(when, offset) {
          startedSources.push({ when, offset, rate: node.playbackRate.value, node });
        },
        stop() {
          node.stopped = true;
        },
      };
      return node;
    }
    decodeAudioData() {
      // 실제 한국어 대사 길이(2.4초)가 자막 표시 구간(1초)보다 길지만 다음 자막까지 공백이 충분한 상황
      return Promise.resolve({ duration: 2.4 });
    }
  }

  globalThis.AudioContext = FakeAudioContext;
  globalThis.fetch = async (url, opts) => {
    if (String(url).includes("/api/tts/warmup")) {
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    const body = JSON.parse(opts.body);
    synthPayloads.push(body);
    return {
      ok: true,
      status: 200,
      headers: { get: () => "2.400" },
      arrayBuffer: async () => new ArrayBuffer(16),
    };
  };

  let dubber = null;
  try {
    // 사용자 보고 사례: #62 (07:23 -> 07:24), 다음 #63 (07:32 -> 07:32)
    const segs = [
      { index: 62, start_sec: 443.0, end_sec: 444.0, translated_text: "해리, 난 완전히 누구네 할머니 꼴이잖아." },
      { index: 63, start_sec: 452.0, end_sec: 452.8, translated_text: "뭐가 그렇게 웃긴데?" },
    ];
    const fakeVideo = { currentTime: 443.0, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      engine: "edge",
      voiceId: "ko-KR-InJoonNeural",
    });
    dubber.setEnabled(true);
    dubber.tick();
    await new Promise((r) => setTimeout(r, 25));
    dubber.tick();

    assert.equal(synthPayloads[0].max_duration_sec, 8.94);
    assert.equal(startedSources.length, 1);
    assert.equal(startedSources[0].rate, 1);

    // 443.8 -> 444.5 -> 445.0(원본 자막 end_sec=444.0 이후 공백 구간)에서도 #62 음성이 조기 중단되거나 가속되지 않아야 함
    fakeVideo.currentTime = 443.8;
    dubber.tick();
    fakeVideo.currentTime = 444.5;
    dubber.tick();
    fakeVideo.currentTime = 445.0;
    dubber.tick();
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(Boolean(startedSources[0].node.stopped), false);
    assert.equal(startedSources[0].node.playbackRate.value, 1);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("tts-dubber: BGM 보존 스템 활성화 시 video.muted를 강제하지 않고 WebAudio videoGain만 0으로 낮춰 TTS 성우 음성을 보존한다", () => {
  const createdGains = [];
  class FakeGainParam {
    constructor() { this.value = 1; this.targets = []; }
    setValueAtTime(v) { this.value = v; this.targets.push(v); }
    setTargetAtTime(v) { this.value = v; this.targets.push(v); }
  }
  class FakeGain {
    constructor() {
      this.gain = new FakeGainParam();
      createdGains.push(this);
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  let bgmStemActive = false;
  const fakeVideo = { currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 0.85, playbackRate: 1 };
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      isBgmStemActive: () => bgmStemActive,
      getSegments: () => [],
      ttsVolume: 1.0,
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // Gain 생성 순서: [0]=ttsGain, [1]=videoGain
    const ttsGain = createdGains[0];
    const videoGain = createdGains[1];
    assert.ok(ttsGain && videoGain);
    assert.equal(fakeVideo.muted, false);
    assert.ok(videoGain.gain.value > 0.9);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 활성화 -> video.muted는 false 유지, videoGain만 0으로 뮤트, ttsGain은 마스터 볼륨(0.85) 유지!
    bgmStemActive = true;
    dubber.syncMediaRouting();
    assert.equal(fakeVideo.muted, false);
    assert.equal(videoGain.gain.value, 0);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 비활성화 -> videoGain 즉시 복구
    bgmStemActive = false;
    dubber.syncMediaRouting();
    assert.ok(videoGain.gain.value > 0.9);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});

test("tts-dubber: 실시간 화자 변환·자막 교정 후 invalidateSegments 호출 시 즉시 새 화자/텍스트로 재합성한다", async () => {
  const synthCalls = [];
  class FakeGain {
    constructor() {
      this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {}, cancelScheduledValues() {}, linearRampToValueAtTime() {} };
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
    decodeAudioData() { return Promise.resolve({ duration: 0.9 }); }
    createBufferSource() {
      return { buffer: null, playbackRate: { value: 1 }, onended: null, connect() {}, start() {}, stop() {} };
    }
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url, opts) => {
    if (String(url).includes("/api/tts/warmup")) {
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    const body = JSON.parse(opts?.body || "{}");
    synthCalls.push(body);
    return {
      ok: true,
      status: 200,
      headers: { get: () => null },
      arrayBuffer: async () => new ArrayBuffer(16),
    };
  };

  let dubber = null;
  try {
    const segs = [
      {
        index: 2,
        start_sec: 10.0,
        end_sec: 12.0,
        source_text: "PADFOOT",
        translated_text: "— 패드풋으로부터",
        speaker: "S2",
        speaker_gender: "female",
        voice_id: "F1",
      },
    ];
    const fakeVideo = { currentTime: 10.0, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      engine: "supertonic",
      voiceId: "auto",
    });
    dubber.setEnabled(true);
    dubber.tick();
    await new Promise((r) => setTimeout(r, 25));

    assert.equal(synthCalls[0].speaker, "S2");
    assert.equal(synthCalls[0].voice_id, "F1");
    assert.equal(synthCalls[0].text, "— 패드풋으로부터");

    // 사용자가 화자를 S1 남성, 자막을 '패드풋이 보냈어.'로 실시간 교정
    segs[0].speaker = "S1";
    segs[0].speaker_gender = "male";
    segs[0].voice_id = "M3";
    segs[0].translated_text = "패드풋이 보냈어.";
    dubber.invalidateSegments([2]);
    await new Promise((r) => setTimeout(r, 25));

    assert.equal(synthCalls.length >= 2, true);
    const latest = synthCalls[synthCalls.length - 1];
    assert.equal(latest.speaker, "S1");
    assert.equal(latest.speaker_gender, "male");
    assert.equal(latest.voice_id, "M3");
    assert.equal(latest.text, "패드풋이 보냈어.");
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("tts-dubber: BGM 보존 스템 활성화 시 video.muted를 강제하지 않고 WebAudio videoGain만 0으로 낮춰 TTS 성우 음성을 보존한다", () => {
  const createdGains = [];
  class FakeGainParam {
    constructor() { this.value = 1; this.targets = []; }
    setValueAtTime(v) { this.value = v; this.targets.push(v); }
    setTargetAtTime(v) { this.value = v; this.targets.push(v); }
  }
  class FakeGain {
    constructor() {
      this.gain = new FakeGainParam();
      createdGains.push(this);
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  let bgmStemActive = false;
  const fakeVideo = { currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 0.85, playbackRate: 1 };
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      isBgmStemActive: () => bgmStemActive,
      getSegments: () => [],
      ttsVolume: 1.0,
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // Gain 생성 순서: [0]=ttsGain, [1]=videoGain
    const ttsGain = createdGains[0];
    const videoGain = createdGains[1];
    assert.ok(ttsGain && videoGain);
    assert.equal(fakeVideo.muted, false);
    assert.ok(videoGain.gain.value > 0.9);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 활성화 -> video.muted는 false 유지, videoGain만 0으로 뮤트, ttsGain은 마스터 볼륨(0.85) 유지!
    bgmStemActive = true;
    dubber.syncMediaRouting();
    assert.equal(fakeVideo.muted, false);
    assert.equal(videoGain.gain.value, 0);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 비활성화 -> videoGain 즉시 복구
    bgmStemActive = false;
    dubber.syncMediaRouting();
    assert.ok(videoGain.gain.value > 0.9);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});

test("tts-dubber: 재생 중 일시정지 후 다시 재생 시 현재 자막을 건너뛰지 않고 멈춘 위치부터 이어 재생한다", async () => {
  const startedCalls = [];
  let latestPauseAudioCtx = null;

  class FakeGain {
    constructor() {
      this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {}, cancelScheduledValues() {}, linearRampToValueAtTime() {} };
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; latestPauseAudioCtx = this; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
    decodeAudioData() { return Promise.resolve({ duration: 2.2 }); }
    createBufferSource() {
      return {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        connect() {},
        start(when, offset) {
          startedCalls.push({ when, offset });
        },
        stop() {},
      };
    }
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url) => {
    if (String(url).includes("/api/tts/warmup")) {
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    return {
      ok: true,
      status: 200,
      headers: { get: () => null },
      arrayBuffer: async () => new ArrayBuffer(16),
    };
  };

  let dubber = null;
  try {
    const segs = [
      { index: 1, start_sec: 1.0, end_sec: 4.0, translated_text: "일시정지 후 이어서 말할 첫 문장" },
      { index: 2, start_sec: 5.0, end_sec: 7.0, translated_text: "그다음 두 번째 문장" },
    ];
    const fakeVideo = { currentTime: 1.0, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      engine: "supertonic",
      voiceId: "F1",
    });
    dubber.setEnabled(true);
    dubber.tick();
    await new Promise((r) => setTimeout(r, 25));

    assert.equal(startedCalls.length, 1);
    assert.equal(startedCalls[0].offset, 0);

    // 0.4초가량 재생되다가 Space로 일시정지
    await new Promise((r) => setTimeout(r, 400));
    if (latestPauseAudioCtx) latestPauseAudioCtx.currentTime = 0.4;
    fakeVideo.currentTime = 1.4;
    fakeVideo.paused = true;
    dubber.tick();
    assert.equal(dubber.getSpeakingSegmentIndex(), -1);

    // 다시 Space로 재생 -> 다음 자막(#2)으로 패싱되지 않고 #1의 멈춘 위치 근처에서 재개
    fakeVideo.paused = false;
    dubber.tick();
    assert.equal(startedCalls.length, 2);
    assert.equal(startedCalls[1].offset > 0.1, true);
    assert.equal(startedCalls[1].offset < 1.5, true);
    assert.equal(dubber.getSpeakingSegmentIndex(), 0);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("tts-dubber: BGM 보존 스템 활성화 시 video.muted를 강제하지 않고 WebAudio videoGain만 0으로 낮춰 TTS 성우 음성을 보존한다", () => {
  const createdGains = [];
  class FakeGainParam {
    constructor() { this.value = 1; this.targets = []; }
    setValueAtTime(v) { this.value = v; this.targets.push(v); }
    setTargetAtTime(v) { this.value = v; this.targets.push(v); }
  }
  class FakeGain {
    constructor() {
      this.gain = new FakeGainParam();
      createdGains.push(this);
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  let bgmStemActive = false;
  const fakeVideo = { currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 0.85, playbackRate: 1 };
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      isBgmStemActive: () => bgmStemActive,
      getSegments: () => [],
      ttsVolume: 1.0,
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // Gain 생성 순서: [0]=ttsGain, [1]=videoGain
    const ttsGain = createdGains[0];
    const videoGain = createdGains[1];
    assert.ok(ttsGain && videoGain);
    assert.equal(fakeVideo.muted, false);
    assert.ok(videoGain.gain.value > 0.9);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 활성화 -> video.muted는 false 유지, videoGain만 0으로 뮤트, ttsGain은 마스터 볼륨(0.85) 유지!
    bgmStemActive = true;
    dubber.syncMediaRouting();
    assert.equal(fakeVideo.muted, false);
    assert.equal(videoGain.gain.value, 0);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 비활성화 -> videoGain 즉시 복구
    bgmStemActive = false;
    dubber.syncMediaRouting();
    assert.ok(videoGain.gain.value > 0.9);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});

test("tts-dubber: seg.target_lang 및 updateConfig({ lang })에 따라 TTS 요청 언어와 캐시 키를 동적으로 전환한다", async () => {
  const dubberMod = require("../ui/tts-dubber.js");
  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;

  const sentPayloads = [];
  globalThis.AudioContext = class FakeAudioContext {
    constructor() {
      this.currentTime = 0;
      this.state = "running";
      this.destination = {};
    }
    resume() { return Promise.resolve(); }
    createGain() {
      return { gain: { value: 1, setTargetAtTime() {} }, connect() {} };
    }
    createBufferSource() {
      return { buffer: null, playbackRate: { value: 1 }, connect() {}, start() {}, stop() {}, onended: null };
    }
    decodeAudioData() {
      return Promise.resolve({ duration: 1.0 });
    }
  };
  globalThis.fetch = async (url, init) => {
    if (String(url).includes("/api/tts/warmup")) {
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    sentPayloads.push(JSON.parse(String(init?.body || "{}")));
    return {
      ok: true,
      status: 200,
      headers: { get: () => "1.0" },
      arrayBuffer: async () => new ArrayBuffer(16),
    };
  };

  let dubber = null;
  try {
    const segs = [
      {
        index: 1,
        start_sec: 1.0,
        end_sec: 3.0,
        source_text: "꾸준히 뛰면 심박수가 낮아집니다.",
        translated_text: "If you run steadily, your heart rate drops.",
        target_lang: "en",
      },
    ];
    const fakeVideo = { currentTime: 1.0, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      engine: "supertonic",
      voiceId: "F1",
      lang: "ko",
    });
    dubber.setEnabled(true);
    dubber.tick();
    await new Promise((r) => setTimeout(r, 30));

    assert.equal(sentPayloads.length, 1);
    assert.equal(sentPayloads[0].lang, "en");

    dubber.updateConfig({ lang: "ja" });
    await dubber.playTestSample();
    assert.equal(sentPayloads.length, 2);
    assert.equal(sentPayloads[1].lang, "ja");
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("tts-dubber: BGM 보존 스템 활성화 시 video.muted를 강제하지 않고 WebAudio videoGain만 0으로 낮춰 TTS 성우 음성을 보존한다", () => {
  const createdGains = [];
  class FakeGainParam {
    constructor() { this.value = 1; this.targets = []; }
    setValueAtTime(v) { this.value = v; this.targets.push(v); }
    setTargetAtTime(v) { this.value = v; this.targets.push(v); }
  }
  class FakeGain {
    constructor() {
      this.gain = new FakeGainParam();
      createdGains.push(this);
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  let bgmStemActive = false;
  const fakeVideo = { currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 0.85, playbackRate: 1 };
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      isBgmStemActive: () => bgmStemActive,
      getSegments: () => [],
      ttsVolume: 1.0,
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // Gain 생성 순서: [0]=ttsGain, [1]=videoGain
    const ttsGain = createdGains[0];
    const videoGain = createdGains[1];
    assert.ok(ttsGain && videoGain);
    assert.equal(fakeVideo.muted, false);
    assert.ok(videoGain.gain.value > 0.9);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 활성화 -> video.muted는 false 유지, videoGain만 0으로 뮤트, ttsGain은 마스터 볼륨(0.85) 유지!
    bgmStemActive = true;
    dubber.syncMediaRouting();
    assert.equal(fakeVideo.muted, false);
    assert.equal(videoGain.gain.value, 0);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 비활성화 -> videoGain 즉시 복구
    bgmStemActive = false;
    dubber.syncMediaRouting();
    assert.ok(videoGain.gain.value > 0.9);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});

test("tts-dubber: UI 콜백(onSpeakingChange/onStatus)이 예외를 던져도 연속 자막 src.start 및 onended가 중단되지 않는다", async () => {
  const dubberMod = require("../ui/tts-dubber.js");
  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;

  const startedSources = [];
  class FakeGain {
    constructor() { this.gain = { value: 1, setValueAtTime() {}, setTargetAtTime() {} }; }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() {
      this.currentTime = 0;
      this.state = "running";
      this.destination = {};
    }
    resume() { return Promise.resolve(); }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    decodeAudioData() { return Promise.resolve({ duration: 0.9 }); }
    createBufferSource() {
      const src = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        connect() {},
        start(when, offset) { startedSources.push({ when, offset, src }); },
        stop() {},
      };
      return src;
    }
  }
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url) => {
    if (String(url).includes("/api/tts/warmup")) {
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    return {
      ok: true,
      status: 200,
      headers: { get: () => "0.9" },
      arrayBuffer: async () => new ArrayBuffer(16),
    };
  };

  let dubber = null;
  try {
    const segs = [
      { index: 1, start_sec: 1.0, end_sec: 2.0, translated_text: "첫 번째 자막입니다." },
      { index: 2, start_sec: 2.5, end_sec: 3.5, translated_text: "두 번째 자막입니다." },
    ];
    const fakeVideo = { currentTime: 1.0, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      voiceId: "M1",
      onSpeakingChange: () => {
        throw new ReferenceError("simulated overlay error");
      },
      onStatus: () => {
        throw new Error("simulated status error");
      },
    });

    dubber.setEnabled(true);
    dubber.tick();
    await new Promise((r) => setTimeout(r, 25));

    // 첫 번째 자막이 콜백 예외와 무관하게 정상 start & onended 바인딩 되어야 함
    assert.equal(startedSources.length, 1);
    assert.equal(typeof startedSources[0].src.onended, "function");
    startedSources[0].src.onended();

    // 두 번째 자막도 원음 더킹 후 침묵에 빠지지 않고 정상 재생되어야 함
    fakeVideo.currentTime = 2.5;
    dubber.tick();
    assert.equal(startedSources.length, 2);
    assert.equal(dubber.getSpeakingSegmentIndex(), 1);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("tts-dubber: BGM 보존 스템 활성화 시 video.muted를 강제하지 않고 WebAudio videoGain만 0으로 낮춰 TTS 성우 음성을 보존한다", () => {
  const createdGains = [];
  class FakeGainParam {
    constructor() { this.value = 1; this.targets = []; }
    setValueAtTime(v) { this.value = v; this.targets.push(v); }
    setTargetAtTime(v) { this.value = v; this.targets.push(v); }
  }
  class FakeGain {
    constructor() {
      this.gain = new FakeGainParam();
      createdGains.push(this);
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  let bgmStemActive = false;
  const fakeVideo = { currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 0.85, playbackRate: 1 };
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      isBgmStemActive: () => bgmStemActive,
      getSegments: () => [],
      ttsVolume: 1.0,
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // Gain 생성 순서: [0]=ttsGain, [1]=videoGain
    const ttsGain = createdGains[0];
    const videoGain = createdGains[1];
    assert.ok(ttsGain && videoGain);
    assert.equal(fakeVideo.muted, false);
    assert.ok(videoGain.gain.value > 0.9);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 활성화 -> video.muted는 false 유지, videoGain만 0으로 뮤트, ttsGain은 마스터 볼륨(0.85) 유지!
    bgmStemActive = true;
    dubber.syncMediaRouting();
    assert.equal(fakeVideo.muted, false);
    assert.equal(videoGain.gain.value, 0);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 비활성화 -> videoGain 즉시 복구
    bgmStemActive = false;
    dubber.syncMediaRouting();
    assert.ok(videoGain.gain.value > 0.9);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});

test("app.js syncNativeFallbackTrack은 독립 레이아웃 분리를 위해 getActiveLayout()을 사용한다", () => {
  const fs = require("node:fs");
  const path = require("node:path");
  const appJs = fs.readFileSync(path.join(__dirname, "..", "ui", "app.js"), "utf8");
  const fnStart = appJs.indexOf("function syncNativeFallbackTrack(");
  assert.ok(fnStart >= 0, "syncNativeFallbackTrack 함수가 존재해야 합니다");
  const fnBody = appJs.slice(fnStart, fnStart + 1500);
  assert.match(fnBody, /getActiveLayout\(\)/);
  assert.doesNotMatch(fnBody, /\blayout\.bottomPct\b/);
});

test("tts-dubber: 실시간 updateConfig({ ttsVolume, duckLevel })로 최대 200% 더빙 증폭 및 원음 덕킹을 발화 중단 없이 즉시 반영한다", async () => {
  const dubberMod = require("../ui/tts-dubber.js");
  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;

  const gainEvents = { tts: [], video: [] };
  const startedSources = [];
  class FakeGain {
    constructor(tag) {
      const self = this;
      this.gain = {
        value: 1,
        setValueAtTime(v) { gainEvents[tag].push(v); },
        setTargetAtTime(v) {
          self.gain.value = v;
          gainEvents[tag].push(v);
        },
      };
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() {
      this.currentTime = 0;
      this.state = "running";
      this.destination = {};
      this._gainCount = 0;
    }
    resume() { return Promise.resolve(); }
    createGain() {
      this._gainCount += 1;
      return new FakeGain(this._gainCount === 1 ? "tts" : "video");
    }
    createDynamicsCompressor() {
      return {
        threshold: { value: 0 },
        knee: { value: 0 },
        ratio: { value: 1 },
        attack: { value: 0 },
        release: { value: 0 },
        connect() {},
      };
    }
    createMediaElementSource() { return { connect() {} }; }
    decodeAudioData() { return Promise.resolve({ duration: 2.0 }); }
    createBufferSource() {
      const src = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        stopped: false,
        connect() {},
        start(when, offset) { startedSources.push({ when, offset, src }); },
        stop() { this.stopped = true; },
      };
      return src;
    }
  }

  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url) => {
    if (String(url).includes("/api/tts/warmup")) {
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    return {
      ok: true,
      status: 200,
      headers: { get: () => "2.0" },
      arrayBuffer: async () => new ArrayBuffer(16),
    };
  };

  let dubber = null;
  try {
    const segs = [
      { index: 1, start_sec: 1.0, end_sec: 3.5, translated_text: "실시간 믹서 테스트입니다." },
    ];
    const fakeVideo = { currentTime: 1.0, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      ttsVolume: 1.3,
      duckLevel: 0.15,
    });

    dubber.setEnabled(true);
    dubber.tick();
    await new Promise((r) => setTimeout(r, 25));

    assert.equal(startedSources.length, 1);
    assert.equal(gainEvents.tts[gainEvents.tts.length - 1], 1.3);
    assert.equal(gainEvents.video[gainEvents.video.length - 1], 0.15);

    // 발화 중 더빙 음량 190% 부스트 + 원음 40% 실시간 조정 -> 발화 끊김 없이 게인만 갱신
    dubber.updateConfig({ ttsVolume: 1.9, duckLevel: 0.4 });
    assert.equal(startedSources[0].src.stopped, false);
    assert.equal(gainEvents.tts[gainEvents.tts.length - 1], 1.9);
    assert.equal(gainEvents.video[gainEvents.video.length - 1], 0.4);
    assert.equal(dubber.getState().ttsVolume, 1.9);
    assert.equal(dubber.getState().duckLevel, 0.4);

    // 상한 200% 클램핑 검증
    dubber.updateConfig({ ttsVolume: 3.0 });
    assert.equal(gainEvents.tts[gainEvents.tts.length - 1], 2.0);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("tts-dubber: BGM 보존 스템 활성화 시 video.muted를 강제하지 않고 WebAudio videoGain만 0으로 낮춰 TTS 성우 음성을 보존한다", () => {
  const createdGains = [];
  class FakeGainParam {
    constructor() { this.value = 1; this.targets = []; }
    setValueAtTime(v) { this.value = v; this.targets.push(v); }
    setTargetAtTime(v) { this.value = v; this.targets.push(v); }
  }
  class FakeGain {
    constructor() {
      this.gain = new FakeGainParam();
      createdGains.push(this);
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  let bgmStemActive = false;
  const fakeVideo = { currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 0.85, playbackRate: 1 };
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      isBgmStemActive: () => bgmStemActive,
      getSegments: () => [],
      ttsVolume: 1.0,
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // Gain 생성 순서: [0]=ttsGain, [1]=videoGain
    const ttsGain = createdGains[0];
    const videoGain = createdGains[1];
    assert.ok(ttsGain && videoGain);
    assert.equal(fakeVideo.muted, false);
    assert.ok(videoGain.gain.value > 0.9);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 활성화 -> video.muted는 false 유지, videoGain만 0으로 뮤트, ttsGain은 마스터 볼륨(0.85) 유지!
    bgmStemActive = true;
    dubber.syncMediaRouting();
    assert.equal(fakeVideo.muted, false);
    assert.equal(videoGain.gain.value, 0);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 비활성화 -> videoGain 즉시 복구
    bgmStemActive = false;
    dubber.syncMediaRouting();
    assert.ok(videoGain.gain.value > 0.9);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});

test("edge_tts engine voice mapping, gender marks, and UI burden ordering", () => {
  const fs = require("node:fs");
  const path = require("node:path");

  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S1", speaker_gender: "female" }, "auto", null, "edge_tts"),
    "ko-KR-SunHiNeural"
  );
  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S1", speaker_gender: "male" }, "auto", null, "edge_tts"),
    "ko-KR-InJoonNeural"
  );
  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S2", speaker_gender: "male" }, "auto", null, "edge_tts"),
    "ko-KR-HyunsuMultilingualNeural"
  );
  assert.equal(
    dubberMod.resolveSegmentVoiceId({ speaker: "S1", speaker_gender: "male" }, "ko-KR-SunHiNeural", null, "edge_tts"),
    "ko-KR-SunHiNeural"
  );
  assert.equal(dubberMod.genderMarkForVoice("ko-KR-InJoonNeural"), "♂");
  assert.equal(dubberMod.genderMarkForVoice("ko-KR-SunHiNeural"), "♀");

  // ui/index.html 내 더빙 엔진 단일화(supertonic) 및 일반 성우 드롭다운(auto/female/male) 검증
  const html = fs.readFileSync(path.join(__dirname, "..", "ui", "index.html"), "utf8");
  for (const selectId of ["liveTtsEngine", "settingsTtsEngine"]) {
    const m = html.match(new RegExp(`<select[^>]*id="${selectId}"[\\s\\S]*?<\\/select>`));
    assert.ok(m, `${selectId} select missing`);
    const opts = Array.from(m[0].matchAll(/value="([^"]+)"/g)).map((x) => x[1]);
    assert.deepEqual(opts, ["supertonic"]);
  }
  const voiceMatch = html.match(/<select[^>]*id="liveTtsVoice"[\s\S]*?<\/select>/);
  assert.ok(voiceMatch, "liveTtsVoice select missing");
  const voiceOpts = Array.from(voiceMatch[0].matchAll(/value="([^"]+)"/g)).map((x) => x[1]);
  assert.deepEqual(voiceOpts, ["auto", "female", "male"]);
});

test("tts-dubber: playTestSample은 영상 미로드/일시정지/음소거 상태 및 tick() 반복 호출에도 끊기지 않고 독립 재생된다", async () => {
  const fs = require("node:fs");
  const path = require("node:path");
  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;

  const startedSamples = [];
  const stoppedSamples = [];
  class FakeGain {
    constructor() { this.gain = { value: 1, setValueAtTime() {}, setTargetAtTime() {} }; }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() {
      this.currentTime = 0;
      this.state = "suspended";
      this.destination = {};
      this.resumedCount = 0;
    }
    resume() {
      this.state = "running";
      this.resumedCount += 1;
      return Promise.resolve();
    }
    createGain() { return new FakeGain(); }
    createDynamicsCompressor() {
      return { threshold: { value: 0 }, knee: { value: 0 }, ratio: { value: 0 }, attack: { value: 0 }, release: { value: 0 }, connect() {} };
    }
    createMediaElementSource() { return { connect() {} }; }
    decodeAudioData() { return Promise.resolve({ duration: 2.8 }); }
    createBufferSource() {
      const src = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        connect() {},
        start(when, offset) { startedSamples.push({ when, offset, src }); },
        stop() { stoppedSamples.push(src); },
      };
      return src;
    }
  }
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url) => {
    if (String(url).includes("/api/tts/warmup")) {
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    return {
      ok: true,
      status: 200,
      headers: { get: () => "2.80" },
      arrayBuffer: async () => new ArrayBuffer(16),
    };
  };

  let dubber = null;
  try {
    const unloadedPausedMutedVideo = {
      currentTime: 0,
      paused: true,
      ended: false,
      readyState: 0,
      muted: true,
      volume: 1,
      playbackRate: 1,
    };
    const phases = [];
    dubber = dubberMod.createTtsDubber({
      getVideo: () => unloadedPausedMutedVideo,
      getSegments: () => [],
      engine: "supertonic",
      voiceId: "M3",
      ttsVolume: 1.3,
      onStatus: (info) => phases.push(info?.phase),
    });

    // AI 더빙이 켜져 있어도(tick 주기 실행 중) 영상 미로드/일시정지 상태에서 테스트 음성이 정지되지 않아야 함
    dubber.setEnabled(true);
    const res = await dubber.playTestSample();
    assert.equal(res.voiceId, "M3");
    assert.equal(startedSamples.length, 1);

    for (let i = 0; i < 10; i += 1) {
      dubber.tick();
    }
    assert.equal(stoppedSamples.length, 0, "tick()이 영상 일시정지/미로드 이유로 테스트 음성을 끊어서는 안 됨");

    // 종료 콜백 전 AI 더빙 OFF 전환 시에도 진행 중인 테스트 음성은 계속 재생
    dubber.setEnabled(false);
    assert.equal(stoppedSamples.length, 0);

    startedSamples[0].src.onended();
    assert.equal(phases[phases.length - 1], "idle");

    // quickTtsTestBtn / settingsTtsTestBtn이 외부 버튼 .click() 버블링 대신 runTtsVoiceTestSample 직접 호출하는지 확인
    const appJs = fs.readFileSync(path.join(__dirname, "..", "ui", "app.js"), "utf8");
    assert.ok(appJs.includes("async function runTtsVoiceTestSample("));
    assert.ok(!appJs.includes('el("liveTtsTestBtn")?.click()'));
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("tts-dubber: BGM 보존 스템 활성화 시 video.muted를 강제하지 않고 WebAudio videoGain만 0으로 낮춰 TTS 성우 음성을 보존한다", () => {
  const createdGains = [];
  class FakeGainParam {
    constructor() { this.value = 1; this.targets = []; }
    setValueAtTime(v) { this.value = v; this.targets.push(v); }
    setTargetAtTime(v) { this.value = v; this.targets.push(v); }
  }
  class FakeGain {
    constructor() {
      this.gain = new FakeGainParam();
      createdGains.push(this);
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  let bgmStemActive = false;
  const fakeVideo = { currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 0.85, playbackRate: 1 };
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      isBgmStemActive: () => bgmStemActive,
      getSegments: () => [],
      ttsVolume: 1.0,
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // Gain 생성 순서: [0]=ttsGain, [1]=videoGain
    const ttsGain = createdGains[0];
    const videoGain = createdGains[1];
    assert.ok(ttsGain && videoGain);
    assert.equal(fakeVideo.muted, false);
    assert.ok(videoGain.gain.value > 0.9);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 활성화 -> video.muted는 false 유지, videoGain만 0으로 뮤트, ttsGain은 마스터 볼륨(0.85) 유지!
    bgmStemActive = true;
    dubber.syncMediaRouting();
    assert.equal(fakeVideo.muted, false);
    assert.equal(videoGain.gain.value, 0);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 비활성화 -> videoGain 즉시 복구
    bgmStemActive = false;
    dubber.syncMediaRouting();
    assert.ok(videoGain.gain.value > 0.9);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});

test("tts-dubber: 슬롯 초과 클립 재생 시 WebAudio playbackRate는 피치 변조 방지를 위해 1.035x(+0.6반음 미만) 이하로 유지된다", async () => {
  const sourcesCreated = [];
  class FakeGain {
    constructor() {
      this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {} };
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() {
      this.state = "running";
      this.currentTime = 0;
      this.destination = {};
    }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    createBufferSource() {
      const node = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        connect() {},
        start() {},
        stop() {},
      };
      sourcesCreated.push(node);
      return node;
    }
    async decodeAudioData() { return { duration: 4.5 }; }
    async resume() {}
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes("/api/tts/warmup")) return { ok: true, json: async () => ({ ok: true }) };
    return { ok: true, status: 200, headers: { get: () => "4.5" }, arrayBuffer: async () => new ArrayBuffer(64) };
  };

  let dubber = null;
  try {
    const fakeVideo = { currentTime: 21.6, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    const segs = [
      { start_sec: 21.0, end_sec: 23.0, translated_text: "이 천에 들어가면 가만히 안 있거든." },
      { start_sec: 23.0, end_sec: 26.0, translated_text: "그 질량이 주변 공간을 휘게 만들어." },
    ];
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      getSubtitleOffsetSec: () => 0,
      voiceId: "F1",
    });
    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 30));
    dubber.tick();

    assert.equal(sourcesCreated.length, 1);
    assert.ok(
      sourcesCreated[0].playbackRate.value > 1.0 && sourcesCreated[0].playbackRate.value <= 1.036,
      `WebAudio 고피치 방지 상한 초과: ${sourcesCreated[0].playbackRate.value}`
    );
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("tts-dubber: BGM 보존 스템 활성화 시 video.muted를 강제하지 않고 WebAudio videoGain만 0으로 낮춰 TTS 성우 음성을 보존한다", () => {
  const createdGains = [];
  class FakeGainParam {
    constructor() { this.value = 1; this.targets = []; }
    setValueAtTime(v) { this.value = v; this.targets.push(v); }
    setTargetAtTime(v) { this.value = v; this.targets.push(v); }
  }
  class FakeGain {
    constructor() {
      this.gain = new FakeGainParam();
      createdGains.push(this);
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  let bgmStemActive = false;
  const fakeVideo = { currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 0.85, playbackRate: 1 };
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      isBgmStemActive: () => bgmStemActive,
      getSegments: () => [],
      ttsVolume: 1.0,
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // Gain 생성 순서: [0]=ttsGain, [1]=videoGain
    const ttsGain = createdGains[0];
    const videoGain = createdGains[1];
    assert.ok(ttsGain && videoGain);
    assert.equal(fakeVideo.muted, false);
    assert.ok(videoGain.gain.value > 0.9);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 활성화 -> video.muted는 false 유지, videoGain만 0으로 뮤트, ttsGain은 마스터 볼륨(0.85) 유지!
    bgmStemActive = true;
    dubber.syncMediaRouting();
    assert.equal(fakeVideo.muted, false);
    assert.equal(videoGain.gain.value, 0);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 비활성화 -> videoGain 즉시 복구
    bgmStemActive = false;
    dubber.syncMediaRouting();
    assert.ok(videoGain.gain.value > 0.9);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});

test("tts-dubber: 0.37초 초단편 미완결 세그먼트도 0.6초로 압축하지 않고 쉼표 억양으로 다음 대사와 자연스럽게 이어 발음한다", async () => {
  const segs = [
    {
      index: 4,
      start_sec: 8.16,
      end_sec: 8.53,
      speaker: "S1",
      source_text: "At first, it looks like",
      translated_text: "처음엔 마치.",
    },
    {
      index: 5,
      start_sec: 8.55,
      end_sec: 11.59,
      speaker: "S1",
      source_text: "the entire structure could collapse at any moment,",
      translated_text: "전체 구조가 언제든 무너질 것 같지만,",
    },
  ];

  assert.equal(dubberMod.resolveSegmentTtsText(segs, 0, 0), "처음엔 마치,");
  assert.equal(dubberMod.resolveSegmentTtsText(segs, 1, 0), "전체 구조가 언제든 무너질 것 같지만,");
  // 기존 0.60초 압축 대신 1.10초 자연 발화 예산 확보
  assert.equal(dubberMod.computeSlotMaxDuration(segs, 0, 0), 1.1);

  const synthPayloads = [];
  const sourcesCreated = [];
  class FakeGain {
    constructor() { this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {} }; }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
    decodeAudioData() { return Promise.resolve({ duration: 1.05 }); }
    createBufferSource() {
      const src = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        connect() {},
        start(w, off) { src.startedAt = { w, off }; sourcesCreated.push(src); },
        stop() {},
      };
      return src;
    }
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url, init) => {
    const u = String(url);
    if (u.includes("/api/tts/warmup")) return { ok: true, json: async () => ({ ok: true }) };
    if (u.includes("/api/tts/synthesize")) {
      synthPayloads.push(JSON.parse(init.body));
    }
    return { ok: true, status: 200, headers: { get: () => "1.05" }, arrayBuffer: async () => new ArrayBuffer(64) };
  };

  let dubber = null;
  try {
    const fakeVideo = { currentTime: 8.16, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      voiceId: "M4",
    });
    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 35));
    dubber.tick();

    assert.ok(synthPayloads.some((p) => p.text === "처음엔 마치," && p.max_duration_sec === 1.1));
    assert.equal(sourcesCreated.length, 1);
    assert.equal(dubber.getSpeakingSegment().segIndex, 4);

    // 8.65초(5번 구간 진입) -> 4번이 끝나자마자 5번으로 끊김 없이 handoff
    fakeVideo.currentTime = 8.65;
    dubber.tick();
    assert.equal(dubber.getState().queuedCount, 1);

    fakeVideo.currentTime = 9.20;
    sourcesCreated[0].onended();
    assert.equal(sourcesCreated.length, 2);
    assert.equal(dubber.getSpeakingSegment().segIndex, 5);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("tts-dubber: BGM 보존 스템 활성화 시 video.muted를 강제하지 않고 WebAudio videoGain만 0으로 낮춰 TTS 성우 음성을 보존한다", () => {
  const createdGains = [];
  class FakeGainParam {
    constructor() { this.value = 1; this.targets = []; }
    setValueAtTime(v) { this.value = v; this.targets.push(v); }
    setTargetAtTime(v) { this.value = v; this.targets.push(v); }
  }
  class FakeGain {
    constructor() {
      this.gain = new FakeGainParam();
      createdGains.push(this);
    }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  let bgmStemActive = false;
  const fakeVideo = { currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 0.85, playbackRate: 1 };
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      isBgmStemActive: () => bgmStemActive,
      getSegments: () => [],
      ttsVolume: 1.0,
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // Gain 생성 순서: [0]=ttsGain, [1]=videoGain
    const ttsGain = createdGains[0];
    const videoGain = createdGains[1];
    assert.ok(ttsGain && videoGain);
    assert.equal(fakeVideo.muted, false);
    assert.ok(videoGain.gain.value > 0.9);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 활성화 -> video.muted는 false 유지, videoGain만 0으로 뮤트, ttsGain은 마스터 볼륨(0.85) 유지!
    bgmStemActive = true;
    dubber.syncMediaRouting();
    assert.equal(fakeVideo.muted, false);
    assert.equal(videoGain.gain.value, 0);
    assert.ok(ttsGain.gain.value > 0.8);

    // BGM 보존 비활성화 -> videoGain 즉시 복구
    bgmStemActive = false;
    dubber.syncMediaRouting();
    assert.ok(videoGain.gain.value > 0.9);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});


test("tts-dubber: 실시간 WebAudio 3밴드 보컬 제거 버스가 0ms로 ON/OFF 전환되고 AI 스템 준비 시 양보한다", () => {
  const createdGains = [];
  const createdFilters = [];
  class FakeGainParam {
    constructor() { this.value = 1; }
    setValueAtTime(v) { this.value = v; }
    setTargetAtTime(v) { this.value = v; }
  }
  class FakeGain {
    constructor() { this.gain = new FakeGainParam(); createdGains.push(this); }
    connect() {}
  }
  class FakeFilter {
    constructor() { this.type = ""; this.frequency = { value: 0 }; this.Q = { value: 0 }; createdFilters.push(this); }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createBiquadFilter() { return new FakeFilter(); }
    createChannelSplitter() { return { connect() {} }; }
    createChannelMerger() { return { connect() {} }; }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  let realtimeVocalCancel = false;
  let bgmStemActive = false;
  const fakeVideo = { currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 1.0, playbackRate: 1 };
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      isBgmStemActive: () => bgmStemActive,
      isRealtimeVocalCancelActive: () => realtimeVocalCancel,
      getSegments: () => [],
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // [0]=ttsGain, [1]=videoGain, [2]=dryGain, [3]=wetGain, [4]=highTrim, [5..8]=l2l,r2l,l2r,r2r
    const videoGain = createdGains[1];
    const dryGain = createdGains[2];
    const wetGain = createdGains[3];
    const l2l = createdGains[5];
    const r2l = createdGains[6];
    assert.equal(dryGain.gain.value, 1);
    assert.equal(wetGain.gain.value, 0);
    assert.ok(createdFilters.some((f) => f.type === "lowpass" && f.frequency.value === 135));
    assert.ok(createdFilters.some((f) => f.type === "highpass" && f.frequency.value === 6200));
    assert.ok(Math.abs(l2l.gain.value - 0.63) < 1e-6);
    assert.ok(Math.abs(r2l.gain.value + 0.55) < 1e-6);

    // 토글 ON 즉시(0ms): dry -> 0, wet -> 1 (3밴드 실시간 필터 활성화)
    realtimeVocalCancel = true;
    dubber.syncMediaRouting();
    assert.equal(dryGain.gain.value, 0);
    assert.equal(wetGain.gain.value, 1);
    assert.ok(videoGain.gain.value > 0.9);

    // 토글 OFF 즉시(0ms): dry -> 1, wet -> 0 (원음 복구)
    realtimeVocalCancel = false;
    dubber.syncMediaRouting();
    assert.equal(dryGain.gain.value, 1);
    assert.equal(wetGain.gain.value, 0);

    // AI 스템 활성화 시 videoGain -> 0으로 양보
    realtimeVocalCancel = true;
    bgmStemActive = true;
    dubber.syncMediaRouting();
    assert.equal(videoGain.gain.value, 0);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});

test("tts-dubber: 짧은 슬롯 초과 시에도 후속 자막에 여유가 있으면 중간 피치 가속(playbackRate) 없이 원음 톤을 유지한다", async () => {
  const sourcesCreated = [];
  class FakeGain {
    constructor() { this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {} }; }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
    decodeAudioData() { return Promise.resolve({ duration: 1.65 }); }
    createBufferSource() {
      const node = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        connect() {},
        start() {},
        stop() {},
      };
      sourcesCreated.push(node);
      return node;
    }
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url) => {
    const u = String(url);
    if (u.includes("/api/tts/warmup")) return { ok: true, json: async () => ({ ok: true }) };
    return { ok: true, status: 200, headers: { get: () => "1.65" }, arrayBuffer: async () => new ArrayBuffer(64) };
  };

  let dubber = null;
  try {
    const fakeVideo = { currentTime: 3.05, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    const segs = [
      { start_sec: 3.0, end_sec: 4.0, translated_text: "우리 주변에 있는 모든 건 평범한 물질로 만들어져 있어." },
      { start_sec: 4.0, end_sec: 8.0, translated_text: "짧은 다음 문장입니다." },
    ];
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      voiceId: "F1",
    });
    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 30));
    dubber.tick();
    assert.equal(sourcesCreated.length, 1);
    assert.equal(sourcesCreated[0].playbackRate.value, 1);

    // 4.0초 자막 전환 지점(+0.97s 전진, seek 아님, 남은 ~0.68s)에서도 다음 4초 자막 여유가 충분하므로 피치 상승 없이 1.0x 유지
    fakeVideo.currentTime = 4.02;
    dubber.tick();
    assert.equal(dubber.getState().queuedCount, 1);
    assert.equal(sourcesCreated[0].playbackRate.value, 1);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("seek preserves matching in-flight synthesis across seeked and plays the clicked short segment instead of skipping to next", async () => {
  const sourcesCreated = [];
  const synthRequests = [];
  let abortedCount = 0;
  let resolveSlowClip = null;
  class FakeGain {
    constructor() { this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {} }; }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
    decodeAudioData() { return Promise.resolve({ duration: 0.9 }); }
    createBufferSource() {
      const node = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        connect() {},
        start() {},
        stop() {},
      };
      sourcesCreated.push(node);
      return node;
    }
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url, init) => {
    const u = String(url);
    if (u.includes("/api/tts/warmup")) return { ok: true, json: async () => ({ ok: true }) };
    const body = JSON.parse(init?.body || "{}");
    synthRequests.push(body.text);
    if (body.text === "클릭한 짧은 문장" && synthRequests.filter((t) => t === "클릭한 짧은 문장").length === 1) {
      init?.signal?.addEventListener?.("abort", () => { abortedCount += 1; });
      await new Promise((resolve) => { resolveSlowClip = resolve; });
    }
    return { ok: true, status: 200, headers: { get: () => "0.90" }, arrayBuffer: async () => new ArrayBuffer(64) };
  };

  let dubber = null;
  try {
    const fakeVideo = { currentTime: 1.0, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    const segs = [
      { index: 1, start_sec: 1.0, end_sec: 3.0, translated_text: "첫 번째 문장" },
      { index: 2, start_sec: 44.0, end_sec: 44.95, translated_text: "직전 꼬리 문장" },
      { index: 3, start_sec: 45.0, end_sec: 46.1, translated_text: "클릭한 짧은 문장" },
      { index: 4, start_sec: 47.0, end_sec: 49.0, translated_text: "그다음 문장" },
    ];
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      voiceId: "F1",
    });
    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 25));

    // 사용자가 45.0초 자막을 클릭 -> seeking -> 40ms 뒤 seeked
    fakeVideo.currentTime = 45.0;
    dubber.handleSeek({ seekTargetSec: 45.0 });
    await new Promise((r) => setTimeout(r, 10));
    fakeVideo.currentTime = 45.03;
    dubber.handleSeek({ seekTargetSec: 45.03 });
    await new Promise((r) => setTimeout(r, 10));

    assert.equal(abortedCount, 0);
    assert.equal(synthRequests.filter((t) => t === "클릭한 짧은 문장").length, 1);

    // 합성 완료 시점에 재생 위치가 이미 45.95s (rawElapsed >= decoded.duration - 0.12) 여도 클릭한 45.0s 대사를 재생해야 함
    fakeVideo.currentTime = 45.95;
    resolveSlowClip?.();
    await new Promise((r) => setTimeout(r, 30));

    assert.equal(dubber.getSpeakingSegment()?.segIndex, 3);
    assert.ok(sourcesCreated.length >= 2);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("clicking continuation cue inside a merged Korean dubbing group splits the merge and dubs the clicked cue even on sub-frame keyframe drift", async () => {
  const sourcesCreated = [];
  const synthRequests = [];
  class FakeGain {
    constructor() { this.gain = { value: 1, setTargetAtTime() {}, setValueAtTime() {} }; }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
    decodeAudioData() { return Promise.resolve({ duration: 1.8 }); }
    createBufferSource() {
      const node = {
        buffer: null,
        playbackRate: { value: 1 },
        onended: null,
        connect() {},
        start(when, off) { node.startedAt = { when, off }; },
        stop() { node.stopped = true; },
      };
      sourcesCreated.push(node);
      return node;
    }
  }

  const origAudioCtx = globalThis.AudioContext;
  const origFetch = globalThis.fetch;
  globalThis.AudioContext = FakeAudioCtx;
  globalThis.fetch = async (url, init) => {
    const u = String(url);
    if (u.includes("/api/tts/warmup")) return { ok: true, json: async () => ({ ok: true }) };
    const body = JSON.parse(init?.body || "{}");
    synthRequests.push(body.text);
    return { ok: true, status: 200, headers: new Headers({ "X-Substream-TTS-Duration": "1.8" }), arrayBuffer: async () => new ArrayBuffer(64) };
  };

  let dubber = null;
  try {
    // 실제 제보 사례(#95: 774.239~777.119 + #96: 777.119~779.279 '마스크...') 재현
    const segs = [
      {
        index: 95,
        start_sec: 774.239,
        end_sec: 777.119,
        speaker: "S1",
        speaker_gender: "male",
        voice_id: "M3",
        source_lang: "en",
        target_lang: "ko",
        source_text: "Is that not only can you use it on your entire image globally,",
        translated_text: "전체 이미지에 한 번에 적용할 수도 있고,",
      },
      {
        index: 96,
        start_sec: 777.119,
        end_sec: 779.279,
        speaker: "S1",
        speaker_gender: "male",
        voice_id: "M3",
        source_lang: "en",
        target_lang: "ko",
        source_text: "but you can also use it inside of a mask.",
        translated_text: "마스크 안에서도 쓸 수 있다는 거지.",
      },
      {
        index: 97,
        start_sec: 779.444,
        end_sec: 783.359,
        speaker: "S1",
        speaker_gender: "male",
        voice_id: "M3",
        source_lang: "en",
        target_lang: "ko",
        source_text: "And what that means is obviously you can get very targeted with where you apply the glow",
        translated_text: "그래서 글로우를 아주 정밀하게 원하는 곳에 적용할 수 있는 거야.",
      },
    ];
    const fakeVideo = { currentTime: 770.0, paused: false, ended: false, readyState: 4, muted: false, volume: 1, playbackRate: 1 };
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getSegments: () => segs,
      getSegmentsRevision: () => 1,
      engine: "supertonic",
      voiceId: "auto",
    });
    dubber.setEnabled(true);
    await new Promise((r) => setTimeout(r, 30));

    // 선형 재생 중에는 #95+#96이 자연스럽게 병합되어 프리페치됨
    assert.ok(synthRequests.some((t) => t.includes("전체 이미지에 한 번에 적용할 수도 있고") && t.includes("마스크 안에서도")));

    // 사용자가 #96 ('마스크...') 클릭 -> seeked가 keyframe 오차로 777.08s(직전 #95 끝 직전)로 보고되더라도 #96을 분리 재생
    synthRequests.length = 0;
    fakeVideo.currentTime = 777.119;
    dubber.handleSeek({ seekTargetSec: 777.119, targetSegIndex: 96 });
    fakeVideo.currentTime = 777.08;
    dubber.handleSeek({ seekTargetSec: 777.08 });
    await new Promise((r) => setTimeout(r, 35));
    dubber.tick();

    assert.equal(dubber.getSpeakingSegment()?.segIndex, 96);
    assert.ok(synthRequests.includes("마스크 안에서도 쓸 수 있다는 거지."));
    assert.equal(synthRequests.some((t) => t.includes("전체 이미지에 한 번에")), false);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
    globalThis.fetch = origFetch;
  }
});

test("preparePlaybackAudio defers createMediaElementSource while AudioContext is suspended and attaches after running", async () => {
  const dubberMod = require("../ui/tts-dubber.js");
  const origAudioCtx = globalThis.AudioContext;
  const mediaSourceAttached = [];
  let createdCtx = null;

  class SuspendedAudioCtx {
    constructor() {
      this.state = "suspended";
      this.currentTime = 0;
      this.destination = { id: "dest" };
      this._listeners = new Map();
      createdCtx = this;
    }
    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, []);
      this._listeners.get(type).push(fn);
    }
    createGain() {
      return { gain: { value: 1, setValueAtTime() {}, setTargetAtTime() {}, cancelScheduledValues() {} }, connect() {} };
    }
    createMediaElementSource(el) {
      mediaSourceAttached.push(el.id);
      return { connect() {} };
    }
    async resume() {
      // 배경에서는 suspended 유지(사용자 제스처 전)
    }
  }
  globalThis.AudioContext = SuspendedAudioCtx;
  try {
    const video = { id: "liveVideo", muted: false, volume: 1, playbackRate: 1 };
    const paired = { id: "livePairedAudio", muted: false, volume: 1, playbackRate: 1 };
    const dubber = dubberMod.createTtsDubber({
      getVideo: () => video,
      getPairedAudio: () => paired,
      isPairedAudioActive: () => true,
      getSegments: () => [],
      engine: "supertonic",
    });

    const isUnlocked = dubber.preparePlaybackAudio();
    assert.equal(isUnlocked(), false);
    assert.deepEqual(mediaSourceAttached, []);

    dubber.syncMediaRouting();
    assert.deepEqual(mediaSourceAttached, []);

    createdCtx.state = "running";
    for (const fn of createdCtx._listeners.get("statechange") || []) fn();
    assert.equal(isUnlocked(), true);
    assert.ok(mediaSourceAttached.includes("liveVideo"));
    assert.ok(mediaSourceAttached.includes("livePairedAudio"));
  } finally {
    globalThis.AudioContext = origAudioCtx;
  }
});

test("tts-dubber: 보컬 제거 상태에서 일시정지 시 videoGain과 pairedGain을 0으로 즉시 고정해 -22dB 원음 보컬 잔류음을 차단한다", () => {
  const createdGains = [];
  class FakeGainParam {
    constructor() { this.value = 1; this.cancelled = 0; }
    setValueAtTime(v) { this.value = v; }
    setTargetAtTime(v) { this.value = v; }
    cancelScheduledValues() { this.cancelled += 1; }
  }
  class FakeGain {
    constructor() { this.gain = new FakeGainParam(); createdGains.push(this); }
    connect() {}
  }
  class FakeFilter {
    constructor() { this.type = ""; this.frequency = { value: 0 }; this.Q = { value: 0 }; }
    connect() {}
  }
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
    createGain() { return new FakeGain(); }
    createBiquadFilter() { return new FakeFilter(); }
    createChannelSplitter() { return { connect() {} }; }
    createChannelMerger() { return { connect() {} }; }
    createMediaElementSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
  }

  const origAudioCtx = globalThis.AudioContext;
  globalThis.AudioContext = FakeAudioCtx;
  const fakeVideo = { id: "v", currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 1.0, playbackRate: 1 };
  const fakePaired = { id: "p", currentTime: 10, paused: false, ended: false, readyState: 4, muted: false, volume: 1.0, playbackRate: 1 };
  let bgmStemActive = true;
  let realtimeCancel = true;
  let dubber = null;
  try {
    dubber = dubberMod.createTtsDubber({
      getVideo: () => fakeVideo,
      getPairedAudio: () => fakePaired,
      isPairedAudioActive: () => true,
      isBgmStemActive: () => bgmStemActive,
      isRealtimeVocalCancelActive: () => !bgmStemActive && realtimeCancel,
      getSegments: () => [],
    });
    dubber.setEnabled(true);
    dubber.syncMediaRouting();

    // [0]=ttsGain, [1]=videoGain, [2..8]=vBus(7 gains), [9]=pairedGain, [10..16]=pBus
    const videoGain = createdGains[1];
    const pairedGain = createdGains[9];
    assert.equal(videoGain.gain.value, 0);
    assert.equal(pairedGain.gain.value, 0);

    // 일시정지 전환 + 스템 비활성화(realtimeCancel=true) -> 영상 일시정지 중에는 videoGain/pairedGain이 0으로 즉시 유지되어야 함
    fakeVideo.paused = true;
    bgmStemActive = false;
    dubber.syncMediaRouting();
    assert.equal(videoGain.gain.value, 0);
    assert.equal(pairedGain.gain.value, 0);

    // 재개 -> pairedGain 즉시 복원
    fakeVideo.paused = false;
    dubber.syncMediaRouting();
    assert.equal(videoGain.gain.value, 0);
    assert.equal(pairedGain.gain.value, 1);
  } finally {
    dubber?.setEnabled(false);
    globalThis.AudioContext = origAudioCtx;
  }
});

