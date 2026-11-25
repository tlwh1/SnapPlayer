/**
 * V0 계측 검증 및 2x2 독립 E2E 실험용 Node 드라이버 (실제 ui/tts-dubber.js + 실서버 HTTP/SSE 직결).
 *
 * 사용법:
 *   node dubber_driver.cjs <baseUrl> <sessionId> <outJsonPath> [maxPlaySec=70] [--lifecycle-probe]
 */
"use strict";

const fs = require("node:fs");
const path = require("node:path");

const args = process.argv.slice(2);
const lifecycleProbe = args.includes("--lifecycle-probe");
const gateFirstDub = args.includes("--gate-first-dub");
const positional = args.filter((a) => !a.startsWith("--"));

const BASE_URL = positional[0];
const SESSION_ID = positional[1];
const OUT_JSON = positional[2];
const MAX_PLAY_SEC = Math.max(20, Number(positional[3] || 70));

if (!BASE_URL || !SESSION_ID || !OUT_JSON) {
  console.error("Usage: node dubber_driver.cjs <baseUrl> <sessionId> <outJsonPath> [maxPlaySec] [--lifecycle-probe]");
  process.exit(2);
}

function parseWavDurationSec(arrBuf) {
  const buf = Buffer.from(arrBuf);
  if (buf.length < 44 || buf.toString("ascii", 0, 4) !== "RIFF") return 0;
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
  return byteRate > 0 && dataSize > 0 ? dataSize / byteRate : 0;
}

function percentile(values, p) {
  if (!values.length) return null;
  const sorted = values.slice().sort((a, b) => a - b);
  const idx = Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1));
  return Number(sorted[idx].toFixed(2));
}

const activeSources = new Set();
const playedSegIndices = new Set();
const completedSegIndices = new Set();
const audioPlaybackEvents = [];
let earlyCutCount = 0;
let concurrentOverlapCount = 0;
let firstDubReadySec = null;
let firstAudioPlayWallSec = null;

let seekStopCount = 0;
let userPauseCount = 0;
let nonSeekEarlyCutCount = 0;
let currentStopReason = "none";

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
      gain: { value: 1, setValueAtTime() {}, cancelScheduledValues() {}, setTargetAtTime() {} },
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
      _playing: false,
      connect() {},
      start(when = 0, offset = 0) {
        const dur = Number(src.buffer?.duration || 0);
        const rate = Math.max(0.5, Number(src.playbackRate?.value || 1));
        const remMs = Math.max(20, ((Math.max(0.05, dur - Number(offset || 0))) / rate) * 1000);
        if (activeSources.size > 0) {
          concurrentOverlapCount += 1;
        }
        src._playing = true;
        activeSources.add(src);
        const nowWall = Number(((Date.now() - runStartedMs) / 1000).toFixed(3));
        if (firstAudioPlayWallSec === null) firstAudioPlayWallSec = nowWall;
        const curSpkIdx = dubber?.getState?.()?.speakingIndex ?? -1;
        if (curSpkIdx >= 0) {
          playedSegIndices.add(curSpkIdx);
        }
        audioPlaybackEvents.push({
          wallSec: nowWall,
          videoSec: Number(video.currentTime.toFixed(3)),
          speakingIndex: curSpkIdx,
          durationSec: Number(dur.toFixed(3)),
          offsetSec: Number(offset || 0),
          playbackRate: Number(rate.toFixed(3)),
          delayArg: Number(when || 0),
        });
        src._timer = setTimeout(() => {
          src._timer = null;
          src._playing = false;
          activeSources.delete(src);
          if (curSpkIdx >= 0) {
            completedSegIndices.add(curSpkIdx);
          }
          if (typeof src.onended === "function") src.onended();
        }, remMs);
      },
      stop() {
        if (src._playing) {
          earlyCutCount += 1;
          if (currentStopReason === "seek") seekStopCount += 1;
          else if (currentStopReason === "pause") userPauseCount += 1;
          else if (currentStopReason !== "teardown") nonSeekEarlyCutCount += 1;
        }
        if (src._timer) {
          clearTimeout(src._timer);
          src._timer = null;
        }
        src._playing = false;
        activeSources.delete(src);
      },
    };
    return src;
  }
  async decodeAudioData(arrBuf) {
    const dur = Math.max(0.05, parseWavDurationSec(arrBuf));
    if (firstDubReadySec === null) {
      firstDubReadySec = Number(((Date.now() - runStartedMs) / 1000).toFixed(3));
    }
    return { duration: dur };
  }
}

const nativeFetch = globalThis.fetch;
const synthLogs = [];
const condenseLogs = [];
const telemetryTimeline = [];
const schemaErrors = [];
const errors = [];

globalThis.AudioContext = SimAudioContext;
globalThis.fetch = async (url, init = {}) => {
  const fullUrl = String(url).startsWith("/") ? `${BASE_URL}${url}` : String(url);
  const t0 = performance.now();
  const res = await nativeFetch(fullUrl, init);
  const elapsedMs = Number((performance.now() - t0).toFixed(1));
  if (fullUrl.includes("/api/tts/synthesize")) {
    let reqBody = {};
    try { reqBody = JSON.parse(init?.body || "{}"); } catch {}
    synthLogs.push({
      atSec: Number(((Date.now() - runStartedMs) / 1000).toFixed(3)),
      videoSecAtReq: Number(video.currentTime.toFixed(3)),
      status: res.status,
      elapsedMs,
      text: reqBody.text || "",
      speed: reqBody.speed,
      voiceId: reqBody.voice_id,
      segmentStartSec: reqBody.segment_start_sec,
      segmentEndSec: reqBody.segment_end_sec,
      targetDurationSec: reqBody.target_duration_sec,
      maxDurationSec: reqBody.max_duration_sec,
      rawDurationSec: Number(res.headers.get("X-Substream-TTS-Raw-Duration") || 0) || null,
      adjustedDurationSec: Number(res.headers.get("X-Substream-TTS-Duration") || 0) || null,
      appliedSpeed: Number(res.headers.get("X-Substream-TTS-Speed") || 0) || null,
      effectiveSpeedCap: Number(res.headers.get("X-Substream-TTS-Effective-Cap") || 0) || null,
      isochronous: res.headers.get("X-Substream-TTS-Isochronous") === "1",
      cache: res.headers.get("X-Substream-TTS-Cache") || "",
      synthMs: Number(res.headers.get("X-Substream-TTS-Synth-Ms") || 0) || null,
    });
  } else if (fullUrl.includes("/api/tts/condense-dub")) {
    let reqBody = {};
    try { reqBody = JSON.parse(init?.body || "{}"); } catch {}
    const clone = res.clone();
    let respBody = {};
    try { respBody = await clone.json(); } catch {}
    condenseLogs.push({
      atSec: Number(((Date.now() - runStartedMs) / 1000).toFixed(3)),
      videoSecAtReq: Number(video.currentTime.toFixed(3)),
      status: res.status,
      elapsedMs,
      req: reqBody,
      resp: respBody,
    });
  }
  return res;
};

const { createTtsDubber, getSegmentSyncStart } = require(path.resolve(__dirname, "../../../ui/tts-dubber.js"));

const runStartedMs = Date.now();
let segments = [];
let segmentsRevision = 0;
let generationId = 0;
let closedLoopDubbingFlag = false;
let sessionStatus = "running";
let detectedLanguage = "auto";
let ttfsSec = null;
let playbackStartWallSec = null;
let lastServerTelemetry = null;
let currentLifecycle = "STARTUP";

const REQUIRED_TELEMETRY_KEYS = [
  "generation_id",
  "playhead_sec",
  "playback_rate",
  "paused",
  "idle_state",
  "contiguous_asr_ready_until",
  "contiguous_translation_ready_until",
  "contiguous_tts_ready_until",
  "asr_buffer_sec",
  "translation_buffer_sec",
  "tts_buffer_sec",
  "asr_production_rate",
  "translation_production_rate",
  "tts_production_rate",
  "tts_t_empty_sec",
  "translation_t_empty_sec",
  "asr_ms",
  "translate_ms",
  "queue_wait_ms",
  "adaptive_enabled",
  "adaptive_state",
  "adaptive_reason",
  "closed_loop_dubbing",
];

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
  if (idx >= 0) segments[idx] = seg;
  else {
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
  onError: (msg) => errors.push({ atSec: Number(((Date.now() - runStartedMs) / 1000).toFixed(3)), msg }),
});

const sseAbort = new AbortController();

async function consumeSse() {
  const res = await nativeFetch(`${BASE_URL}/api/player/sessions/${SESSION_ID}/stream`, { signal: sseAbort.signal });
  if (!res.ok || !res.body) throw new Error(`SSE HTTP ${res.status}`);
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
        try { msg = JSON.parse(rawJson); } catch { continue; }
        if (msg.type === "session_snapshot") {
          sessionStatus = msg.status || sessionStatus;
          if (msg.detected_language && msg.detected_language !== "auto") detectedLanguage = msg.detected_language;
          if (Array.isArray(msg.segments) && msg.segments.length) {
            segments = msg.segments.slice().sort((a, b) => Number(a.start_sec || 0) - Number(b.start_sec || 0));
            segmentsRevision += 1;
          }
        } else if (msg.type === "subtitle_segment" && msg.segment) {
          upsertSegment(msg.segment);
          if (ttfsSec === null) ttfsSec = Number(((Date.now() - runStartedMs) / 1000).toFixed(3));
          if (!gateFirstDub && video.paused && currentLifecycle === "STARTUP") {
            video.paused = false;
            currentLifecycle = "PLAYING";
            playbackStartWallSec = Number(((Date.now() - runStartedMs) / 1000).toFixed(3));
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
          errors.push({ atSec: Number(((Date.now() - runStartedMs) / 1000).toFixed(3)), msg: msg.error || msg.message || "sse_error" });
        }
      }
    }
  }
}

async function sendHeartbeat() {
  const ttsTel = dubber.getTelemetry();
  const payload = {
    position_sec: Number(video.currentTime.toFixed(3)),
    paused: Boolean(video.paused),
    playback_rate: Number(video.playbackRate || 1.0),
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
  if (!res.ok) {
    errors.push({ atSec: Number(((Date.now() - runStartedMs) / 1000).toFixed(3)), msg: `heartbeat HTTP ${res.status}` });
    return;
  }
  const data = await res.json();
  const tel = data.telemetry;
  if (!tel) {
    schemaErrors.push("missing_telemetry_object");
    return;
  }
  for (const k of REQUIRED_TELEMETRY_KEYS) {
    if (!(k in tel)) {
      schemaErrors.push(`missing_key:${k}`);
    }
  }
  lastServerTelemetry = tel;
  if (typeof tel.generation_id === "number") generationId = tel.generation_id;
  if (tel.closed_loop_dubbing !== undefined) {
    closedLoopDubbingFlag = Boolean(tel.closed_loop_dubbing);
    dubber.updateConfig({ closedLoopRecompress: closedLoopDubbingFlag });
  }
  telemetryTimeline.push({
    wallSec: Number(((Date.now() - runStartedMs) / 1000).toFixed(3)),
    videoSec: Number(video.currentTime.toFixed(3)),
    paused: Boolean(video.paused),
    lifecycle: currentLifecycle,
    segCount: segments.length,
    ttsBufferSec: ttsTel.bufferSec,
    ttsReadyUntilSec: ttsTel.contiguousReadyUntilSec,
    ttsProductionRate: ttsTel.productionRate,
    condenseStats: ttsTel.condenseStats,
    server: {
      generationId: tel.generation_id,
      idleState: tel.idle_state,
      adaptiveEnabled: tel.adaptive_enabled,
      adaptiveState: tel.adaptive_state,
      adaptiveReason: tel.adaptive_reason,
      serverLifecycle: tel.lifecycle ?? null,
      startupFastPath: Boolean(tel.startup_fast_path),
      asrBufferSec: tel.asr_buffer_sec,
      translationBufferSec: tel.translation_buffer_sec,
      ttsBufferSecSrv: tel.tts_buffer_sec,
      asrProductionRate: tel.asr_production_rate,
      translationProductionRate: tel.translation_production_rate,
      ttsProductionRateSrv: tel.tts_production_rate,
      translationTEmptySec: tel.translation_t_empty_sec,
      ttsTEmptySec: tel.tts_t_empty_sec,
      asrLastMs: tel.asr_ms?.last_ms ?? null,
      asrP95Ms: tel.asr_ms?.p95_ms ?? null,
      llmLastMs: tel.translate_ms?.last_ms ?? null,
      llmP95Ms: tel.translate_ms?.p95_ms ?? null,
      queueWaitP95Ms: tel.queue_wait_ms?.p95_ms ?? null,
      closedLoopDubbing: Boolean(tel.closed_loop_dubbing),
    },
  });
}

// 3.1 정밀 오디오 이벤트 & 고갈 분류 (정상 발화 후 무음 vs 실제 합성 미완료 누락 vs 초반 첫 더빙 지연)
let missingSynthUnderrunEvents = 0;
let missingSynthUnderrunTicks = 0;
let missingSynthUnderrunSec = 0;
let inMissingUnderrun = false;

let firstDubDelayEvents = 0;
let firstDubDelaySec = 0;
let inFirstDubDelay = false;

let normalPostSpeechSilenceTicks = 0;
let normalPostSpeechSilenceSec = 0;

let lastUnderrunCheckWallMs = Date.now();
let pauseTested = false;
let seekTested = false;
let pauseUntilMs = 0;

function sampleUnderrun() {
  const nowMs = Date.now();
  const dt = Math.min(0.5, Math.max(0, (nowMs - lastUnderrunCheckWallMs) / 1000));
  lastUnderrunCheckWallMs = nowMs;
  if (video.paused || currentLifecycle !== "PLAYING") {
    inMissingUnderrun = false;
    inFirstDubDelay = false;
    return;
  }
  const t = Number(video.currentTime || 0);
  let activeSegIdx = -1;
  const activeSeg = segments.find((s, i) => {
    const hasText = Boolean(String(s.translated_text || s.source_text || "").trim());
    if (!hasText) return false;
    const st = getSegmentSyncStart(s, 0);
    const en = Math.max(st + 0.35, Number(s.end_sec || 0));
    if (t >= st + 0.15 && t <= en - 0.08) {
      activeSegIdx = i;
      return true;
    }
    return false;
  });

  if (!activeSeg) {
    // 자연 무음 구간 — 절대 underrun에 포함하지 않음
    inMissingUnderrun = false;
    inFirstDubDelay = false;
    return;
  }

  const dubState = dubber.getState();
  const hasSoundNow = activeSources.size > 0 || dubState.speakingIndex >= 0;
  if (hasSoundNow) {
    inMissingUnderrun = false;
    inFirstDubDelay = false;
    return;
  }

  // 이미 해당 세그먼트를 정상 재생 완료(또는 재생 시작)한 뒤 남은 여유 시간 -> 정상 발화 종료 후 무음!
  if (completedSegIndices.has(activeSegIdx) || playedSegIndices.has(activeSegIdx)) {
    normalPostSpeechSilenceTicks += 1;
    normalPostSpeechSilenceSec += dt;
    inMissingUnderrun = false;
    inFirstDubDelay = false;
    return;
  }

  // 첫 더빙 오디오가 아직 한 번도 준비되지 않은 상태에서 재생 중 -> 첫 더빙 준비 지연
  if (firstDubReadySec === null) {
    if (!inFirstDubDelay) {
      firstDubDelayEvents += 1;
      inFirstDubDelay = true;
    }
    firstDubDelaySec += dt;
    inMissingUnderrun = false;
    return;
  }

  // 실제 합성 미완료/미준비로 인한 재생 누락
  missingSynthUnderrunTicks += 1;
  if (!inMissingUnderrun) {
    missingSynthUnderrunEvents += 1;
    inMissingUnderrun = true;
  }
  missingSynthUnderrunSec += dt;
}

async function main() {
  await sendHeartbeat();
  dubber.setEnabled(true);

  const sseTask = consumeSse().catch((err) => {
    if (err?.name !== "AbortError") {
      errors.push({ atSec: Number(((Date.now() - runStartedMs) / 1000).toFixed(3)), msg: String(err?.message || err) });
    }
  });

  let lastLoopMs = Date.now();
  let lastHbMs = 0;
  let firstDubGateReason = gateFirstDub ? null : "disabled_legacy_mode";
  const maxWallMs = (MAX_PLAY_SEC + 160) * 1000;

  while (Date.now() - runStartedMs < maxWallMs) {
    const now = Date.now();
    const dt = (now - lastLoopMs) / 1000;
    lastLoopMs = now;

    if (gateFirstDub && video.paused && currentLifecycle === "STARTUP") {
      const readiness = dubber.assessFirstDubReadiness(video.currentTime, sessionStatus);
      const dubErr = dubber.getState()?.lastErrorMessage;
      const wallElapsedSec = (now - runStartedMs) / 1000;
      const sinceSubSec = ttfsSec !== null ? wallElapsedSec - ttfsSec : 0;
      if (readiness.ready || dubErr || sinceSubSec >= 4.5 || wallElapsedSec >= 22.0) {
        firstDubGateReason = dubErr ? "tts_error_fallback" : (readiness.ready ? readiness.reason : "timeout_fallback");
        video.paused = false;
        currentLifecycle = "PLAYING";
        playbackStartWallSec = Number(wallElapsedSec.toFixed(3));
      }
    }

    if (lifecycleProbe) {
      if (!pauseTested && !video.paused && video.currentTime >= 25.0) {
        pauseTested = true;
        currentStopReason = "pause";
        video.paused = true;
        currentLifecycle = "PAUSED";
        pauseUntilMs = now + 3200;
        dubber.tick();
        currentStopReason = "none";
        await sendHeartbeat();
      } else if (currentLifecycle === "PAUSED" && now >= pauseUntilMs) {
        video.paused = false;
        currentLifecycle = "PLAYING";
      } else if (!seekTested && currentLifecycle === "PLAYING" && video.currentTime >= 35.0) {
        seekTested = true;
        currentLifecycle = "SEEKING";
        const seekTarget = Math.min(MAX_PLAY_SEC - 12.0, 52.0);
        await nativeFetch(`${BASE_URL}/api/player/sessions/${SESSION_ID}/seek`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ position_sec: seekTarget }),
        });
        currentStopReason = "seek";
        video.currentTime = seekTarget;
        dubber.tick();
        currentStopReason = "none";
        await sendHeartbeat();
        currentLifecycle = "PLAYING";
      }
    }

    if (!video.paused) {
      video.currentTime = Math.min(MAX_PLAY_SEC, video.currentTime + dt);
    }
    dubber.tick();
    sampleUnderrun();

    if (now - lastHbMs >= 1000) {
      lastHbMs = now;
      await sendHeartbeat();
    }
    if (sessionStatus === "failed") break;
    if (video.currentTime >= MAX_PLAY_SEC && playbackStartWallSec !== null) {
      await new Promise((r) => setTimeout(r, 2200));
      await sendHeartbeat();
      break;
    }
    await new Promise((r) => setTimeout(r, 150));
  }

  const finalDubberTelemetry = dubber.getTelemetry();
  currentStopReason = "teardown";
  dubber.setEnabled(false);
  currentStopReason = "none";
  sseAbort.abort();
  await sseTask;

  // 적응 상태 체류 시간 및 전이 집계
  const adaptiveDurationsSec = {};
  let adaptiveTransitionCount = 0;
  for (let i = 0; i < telemetryTimeline.length; i += 1) {
    const st = telemetryTimeline[i].server?.adaptiveState || "UNKNOWN";
    const dtStep =
      i + 1 < telemetryTimeline.length
        ? Math.max(0, telemetryTimeline[i + 1].wallSec - telemetryTimeline[i].wallSec)
        : 1.0;
    adaptiveDurationsSec[st] = Number(((adaptiveDurationsSec[st] || 0) + dtStep).toFixed(2));
    if (i > 0 && telemetryTimeline[i - 1].server?.adaptiveState !== st) {
      adaptiveTransitionCount += 1;
    }
  }

  const okSynths = synthLogs.filter((s) => s.status === 200 && s.rawDurationSec);
  const synthLatencies = okSynths.map((s) => s.synthMs || s.elapsedMs).filter((v) => Number.isFinite(v));
  const slotOverflowCount = okSynths.filter(
    (s) => s.targetDurationSec && s.adjustedDurationSec && s.adjustedDurationSec > s.targetDurationSec * 1.03
  ).length;

  const out = {
    sessionId: SESSION_ID,
    lifecycleProbe,
    gateFirstDub,
    firstDubGateReason,
    maxPlaySec: MAX_PLAY_SEC,
    wallTotalSec: Number(((Date.now() - runStartedMs) / 1000).toFixed(3)),
    ttfsSec,
    firstDubReadySec,
    playbackStartWallSec,
    firstAudioPlayWallSec,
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
    ttsMetrics: {
      totalCalls: synthLogs.length,
      okCalls: okSynths.length,
      p50Ms: percentile(synthLatencies, 50),
      p95Ms: percentile(synthLatencies, 95),
    },
    audioPlaybackQuality: {
      playEventsCount: audioPlaybackEvents.length,
      underrunCount: missingSynthUnderrunEvents,
      underrunTotalSec: Number(missingSynthUnderrunSec.toFixed(3)),
      underrunSampleTicks: missingSynthUnderrunTicks,
      firstDubDelayEvents,
      firstDubDelaySec: Number(firstDubDelaySec.toFixed(3)),
      normalPostSpeechSilenceTicks,
      normalPostSpeechSilenceSec: Number(normalPostSpeechSilenceSec.toFixed(3)),
      seekStopCount,
      userPauseCount,
      earlyCutCount,
      nonSeekEarlyCutCount,
      concurrentOverlapCount,
      slotOverflowCount,
    },
    simAudioLimitations: "Node SimAudioContext uses WAV header duration and setTimeout; real Chrome WebAudio GainNode ramping, device buffer latency, and autoplay gesture lock are not executed here.",
    adaptiveSummary: {
      durationsSec: adaptiveDurationsSec,
      transitionCountFromTimeline: adaptiveTransitionCount,
    },
    schemaErrors: Array.from(new Set(schemaErrors)),
    finalDubberTelemetry,
    lastServerTelemetry,
    telemetryTimeline,
    synthLogs,
    condenseLogs,
    audioPlaybackEvents,
    errors,
  };
  fs.mkdirSync(path.dirname(OUT_JSON), { recursive: true });
  fs.writeFileSync(OUT_JSON, JSON.stringify(out, null, 2), "utf-8");
  if (schemaErrors.length > 0) {
    console.error("Schema validation errors:", schemaErrors);
    process.exit(3);
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
