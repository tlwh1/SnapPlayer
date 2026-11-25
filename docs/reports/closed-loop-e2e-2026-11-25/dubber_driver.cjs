/**
 * SnapPlayer 실서버 + ui/tts-dubber.js 실제 HTTP/SSE 연동 E2E 드라이버.
 *
 * 사용법:
 *   node dubber_driver.mjs <baseUrl> <sessionId> <outJsonPath> [maxPlaySec=90]
 */
"use strict";

const fs = require("node:fs");
const path = require("node:path");

const BASE_URL = process.argv[2];
const SESSION_ID = process.argv[3];
const OUT_JSON = process.argv[4];
const MAX_PLAY_SEC = Math.max(15, Number(process.argv[5] || 90));

if (!BASE_URL || !SESSION_ID || !OUT_JSON) {
  console.error("Usage: node dubber_driver.mjs <baseUrl> <sessionId> <outJsonPath> [maxPlaySec]");
  process.exit(2);
}

function parseWavDurationSec(arrBuf) {
  const buf = Buffer.from(arrBuf);
  if (buf.length < 44 || buf.toString("ascii", 0, 4) !== "RIFF") {
    return 0;
  }
  let pos = 12;
  let byteRate = 0;
  let dataSize = 0;
  while (pos + 8 <= buf.length) {
    const id = buf.toString("ascii", pos, pos + 4);
    const size = buf.readUInt32LE(pos + 4);
    const bodyStart = pos + 8;
    if (id === "fmt " && bodyStart + 12 <= buf.length) {
      byteRate = buf.readUInt32LE(bodyStart + 8);
    } else if (id === "data") {
      dataSize = Math.min(size, Math.max(0, buf.length - bodyStart));
      break;
    }
    pos = bodyStart + size + (size % 2);
  }
  if (byteRate > 0 && dataSize > 0) {
    return dataSize / byteRate;
  }
  return 0;
}

class SimAudioContext {
  constructor() {
    this.currentTime = 0;
    this.state = "running";
    this.destination = {};
  }
  resume() {
    this.state = "running";
    return Promise.resolve();
  }
  createGain() {
    return {
      gain: {
        value: 1,
        setValueAtTime() {},
        cancelScheduledValues() {},
        setTargetAtTime() {},
      },
      connect() {},
    };
  }
  createMediaElementSource() {
    return { connect() {} };
  }
  createBufferSource() {
    const src = {
      buffer: null,
      playbackRate: { value: 1 },
      onended: null,
      _timer: null,
      connect() {},
      start(_when = 0, offset = 0) {
        const dur = Number(src.buffer?.duration || 0);
        const rate = Math.max(0.5, Number(src.playbackRate?.value || 1));
        const remMs = Math.max(20, ((Math.max(0.05, dur - Number(offset || 0))) / rate) * 1000);
        src._timer = setTimeout(() => {
          src._timer = null;
          if (typeof src.onended === "function") src.onended();
        }, remMs);
      },
      stop() {
        if (src._timer) {
          clearTimeout(src._timer);
          src._timer = null;
        }
      },
    };
    return src;
  }
  async decodeAudioData(arrBuf) {
    return { duration: Math.max(0.05, parseWavDurationSec(arrBuf)) };
  }
}

const nativeFetch = globalThis.fetch;
const synthLogs = [];
const condenseLogs = [];
const telemetryTimeline = [];
const errors = [];

globalThis.AudioContext = SimAudioContext;
globalThis.fetch = async (url, init = {}) => {
  const fullUrl = String(url).startsWith("/") ? `${BASE_URL}${url}` : String(url);
  const t0 = performance.now();
  const res = await nativeFetch(fullUrl, init);
  const elapsedMs = Number((performance.now() - t0).toFixed(1));
  if (fullUrl.includes("/api/tts/synthesize")) {
    let reqBody = {};
    try {
      reqBody = JSON.parse(init?.body || "{}");
    } catch {}
    synthLogs.push({
      atSec: Number(((Date.now() - runStartedMs) / 1000).toFixed(2)),
      status: res.status,
      elapsedMs,
      text: reqBody.text || "",
      speed: reqBody.speed,
      voiceId: reqBody.voice_id,
      targetDurationSec: reqBody.target_duration_sec,
      maxDurationSec: reqBody.max_duration_sec,
      rawDurationSec: Number(res.headers.get("X-Substream-TTS-Raw-Duration") || 0) || null,
      adjustedDurationSec: Number(res.headers.get("X-Substream-TTS-Duration") || 0) || null,
      appliedSpeed: Number(res.headers.get("X-Substream-TTS-Speed") || 0) || null,
      isochronous: res.headers.get("X-Substream-TTS-Isochronous") === "1",
      cache: res.headers.get("X-Substream-TTS-Cache") || "",
      synthMs: Number(res.headers.get("X-Substream-TTS-Synth-Ms") || 0) || null,
    });
  } else if (fullUrl.includes("/api/tts/condense-dub")) {
    let reqBody = {};
    try {
      reqBody = JSON.parse(init?.body || "{}");
    } catch {}
    const clone = res.clone();
    let respBody = {};
    try {
      respBody = await clone.json();
    } catch {}
    condenseLogs.push({
      atSec: Number(((Date.now() - runStartedMs) / 1000).toFixed(2)),
      status: res.status,
      elapsedMs,
      req: reqBody,
      resp: respBody,
    });
  }
  return res;
};

const { createTtsDubber } = require(path.resolve(__dirname, "../../../ui/tts-dubber.js"));

const runStartedMs = Date.now();
let segments = [];
let segmentsRevision = 0;
let generationId = 0;
let closedLoopDubbingFlag = false;
let sessionStatus = "running";
let detectedLanguage = "auto";
let ttfsSec = null;
let lastServerTelemetry = null;
let playbackStartedMs = null;

const video = {
  currentTime: 0,
  paused: true,
  ended: false,
  readyState: 4,
  playbackRate: 1.0,
  volume: 1.0,
  muted: false,
};

function upsertSegment(seg) {
  if (!seg || seg.index === undefined) return;
  const idx = segments.findIndex((s) => s.index === seg.index);
  if (idx >= 0) {
    segments[idx] = seg;
  } else {
    segments.push(seg);
    segments.sort((a, b) => Number(a.start_sec || 0) - Number(b.start_sec || 0));
  }
  segmentsRevision += 1;
}

const dubber = createTtsDubber({
  getVideo: () => video,
  getSegments: () => segments,
  getSegmentsRevision: () => segmentsRevision,
  getSubtitleOffsetSec: () => 0,
  getSessionId: () => SESSION_ID,
  getGenerationId: () => generationId,
  closedLoopRecompress: false,
  enabled: false,
  engine: "supertonic",
  voiceId: "auto",
  speed: 1.08,
  lang: "ko",
  onError: (msg) => errors.push({ atSec: Number(((Date.now() - runStartedMs) / 1000).toFixed(2)), msg }),
});

const sseAbort = new AbortController();

async function consumeSse() {
  const res = await nativeFetch(`${BASE_URL}/api/player/sessions/${SESSION_ID}/stream`, {
    signal: sseAbort.signal,
  });
  if (!res.ok || !res.body) {
    throw new Error(`SSE HTTP ${res.status}`);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let splitIdx;
    while ((splitIdx = buf.indexOf("\n\n")) >= 0) {
      const frame = buf.slice(0, splitIdx);
      buf = buf.slice(splitIdx + 2);
      for (const line of frame.split(/\r?\n/)) {
        if (!line.startsWith("data:")) continue;
        const rawJson = line.slice(5).trim();
        if (!rawJson) continue;
        let msg;
        try {
          msg = JSON.parse(rawJson);
        } catch {
          continue;
        }
        if (msg.type === "session_snapshot") {
          sessionStatus = msg.status || sessionStatus;
          if (msg.detected_language && msg.detected_language !== "auto") {
            detectedLanguage = msg.detected_language;
          }
          if (Array.isArray(msg.segments) && msg.segments.length) {
            segments = msg.segments.slice().sort((a, b) => Number(a.start_sec || 0) - Number(b.start_sec || 0));
            segmentsRevision += 1;
          }
        } else if (msg.type === "subtitle_segment" && msg.segment) {
          upsertSegment(msg.segment);
          if (ttfsSec === null) {
            ttfsSec = Number(((Date.now() - runStartedMs) / 1000).toFixed(2));
          }
          if (video.paused) {
            video.paused = false;
            playbackStartedMs = Date.now();
          }
          dubber.refreshPrefetch();
        } else if (msg.type === "subtitle_update" && msg.segment) {
          upsertSegment(msg.segment);
          dubber.invalidateSegments([msg.segment.index], { clearAudioCache: false });
        } else if (msg.type === "language_detected" && msg.detected_language) {
          detectedLanguage = msg.detected_language;
        } else if (msg.type === "session_completed" || msg.type === "completed") {
          sessionStatus = "completed";
        } else if (msg.type === "session_failed" || msg.type === "error") {
          sessionStatus = "failed";
          errors.push({ atSec: Number(((Date.now() - runStartedMs) / 1000).toFixed(2)), msg: msg.error || msg.message || "sse_error" });
        }
      }
    }
  }
}

async function sendHeartbeat() {
  const ttsTel = dubber.getTelemetry();
  const payload = {
    position_sec: Number(video.currentTime.toFixed(2)),
    paused: Boolean(video.paused),
    playback_rate: 1.0,
    tts_active: true,
    tts_ready_until_sec: ttsTel.contiguousReadyUntilSec,
    tts_buffer_sec: ttsTel.bufferSec,
  };
  if (ttsTel.productionRate !== null && ttsTel.productionRate !== undefined) {
    payload.tts_production_rate = ttsTel.productionRate;
  }
  const res = await nativeFetch(`${BASE_URL}/api/player/sessions/${SESSION_ID}/heartbeat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) return;
  const data = await res.json();
  if (data.telemetry) {
    lastServerTelemetry = data.telemetry;
    if (typeof data.telemetry.generation_id === "number") {
      generationId = data.telemetry.generation_id;
    }
    if (data.telemetry.closed_loop_dubbing !== undefined) {
      closedLoopDubbingFlag = Boolean(data.telemetry.closed_loop_dubbing);
      dubber.updateConfig({ closedLoopRecompress: closedLoopDubbingFlag });
    }
    telemetryTimeline.push({
      wallSec: Number(((Date.now() - runStartedMs) / 1000).toFixed(2)),
      videoSec: Number(video.currentTime.toFixed(2)),
      paused: Boolean(video.paused),
      segCount: segments.length,
      ttsBufferSec: ttsTel.bufferSec,
      ttsReadyUntilSec: ttsTel.contiguousReadyUntilSec,
      ttsProductionRate: ttsTel.productionRate,
      condenseStats: ttsTel.condenseStats,
      server: {
        adaptiveState: data.telemetry.adaptive_state,
        adaptiveReason: data.telemetry.adaptive_reason,
        depletionEtaSec: data.telemetry.tts_t_empty_sec ?? data.telemetry.translation_t_empty_sec,
        asrBufferSec: data.telemetry.asr_buffer_sec,
        translationBufferSec: data.telemetry.translation_buffer_sec,
        ttsBufferSecSrv: data.telemetry.tts_buffer_sec,
        translationProductionRate: data.telemetry.translation_production_rate,
        ttsProductionRateSrv: data.telemetry.tts_production_rate,
        asrLastMs: data.telemetry.asr_ms?.last_ms ?? null,
        asrP95Ms: data.telemetry.asr_ms?.p95_ms ?? null,
        llmLastMs: data.telemetry.translate_ms?.last_ms ?? null,
        llmP95Ms: data.telemetry.translate_ms?.p95_ms ?? null,
        queueWaitP95Ms: data.telemetry.queue_wait_ms?.p95_ms ?? null,
        closedLoopDubbing: Boolean(data.telemetry.closed_loop_dubbing),
      },
    });
  }
}

async function main() {
  // 초기 heartbeat로 closed_loop_dubbing 플래그 동기화 후 dubber 활성화
  await sendHeartbeat();
  dubber.setEnabled(true);

  const sseTask = consumeSse().catch((err) => {
    if (err?.name !== "AbortError") {
      errors.push({ atSec: Number(((Date.now() - runStartedMs) / 1000).toFixed(2)), msg: String(err?.message || err) });
    }
  });

  let lastLoopMs = Date.now();
  let lastHbMs = 0;
  const maxWallMs = (MAX_PLAY_SEC + 150) * 1000;

  while (Date.now() - runStartedMs < maxWallMs) {
    const now = Date.now();
    const dt = (now - lastLoopMs) / 1000;
    lastLoopMs = now;
    if (!video.paused) {
      video.currentTime = Math.min(MAX_PLAY_SEC, video.currentTime + dt);
    }
    dubber.tick();

    if (now - lastHbMs >= 1000) {
      lastHbMs = now;
      await sendHeartbeat();
    }
    if (sessionStatus === "failed") break;
    if (video.currentTime >= MAX_PLAY_SEC && (now - playbackStartedMs) >= 1500) {
      // 남은 in-flight 합성이 마무리되도록 2초 추가 대기
      await new Promise((r) => setTimeout(r, 2000));
      await sendHeartbeat();
      break;
    }
    await new Promise((r) => setTimeout(r, 200));
  }

  const finalDubberTelemetry = dubber.getTelemetry();
  dubber.setEnabled(false);
  sseAbort.abort();
  await sseTask;

  // 세션 중지 전 최종 세그먼트 저장
  const out = {
    sessionId: SESSION_ID,
    maxPlaySec: MAX_PLAY_SEC,
    wallTotalSec: Number(((Date.now() - runStartedMs) / 1000).toFixed(2)),
    ttfsSec,
    detectedLanguage,
    sessionStatus,
    closedLoopDubbingFlag,
    segmentCount: segments.length,
    segments: segments.map((s) => ({
      index: s.index,
      start_sec: s.start_sec,
      end_sec: s.end_sec,
      speaker: s.speaker,
      source_text: s.source_text,
      translated_text: s.translated_text,
    })),
    finalDubberTelemetry,
    lastServerTelemetry,
    telemetryTimeline,
    synthLogs,
    condenseLogs,
    errors,
  };
  fs.mkdirSync(path.dirname(OUT_JSON), { recursive: true });
  fs.writeFileSync(OUT_JSON, JSON.stringify(out, null, 2), "utf-8");
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
