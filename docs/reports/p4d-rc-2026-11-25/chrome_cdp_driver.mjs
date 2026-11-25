/**
 * V1 실제 Chrome Headless CDP 기반 WebAudio / <video> / SubstreamTtsDubber 검증 드라이버.
 * (외부 npm 패키지 없이 Node 22 내장 fetch + WebSocket 사용)
 */
import fs from "node:fs";
import path from "node:path";
import { spawn } from "node:child_process";

const CHROME_EXE = process.env.CHROME_EXE || "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const BASE_URL = process.argv[2];
const PREVIEW_URL = process.argv[3];
const OUT_JSON = process.argv[4];
const TMP_USER_DATA = process.argv[5];

if (!BASE_URL || !PREVIEW_URL || !OUT_JSON || !TMP_USER_DATA) {
  console.error("Usage: node chrome_cdp_driver.mjs <baseUrl> <previewUrl> <outJson> <tmpUserData>");
  process.exit(2);
}

class CdpClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.nextId = 1;
    this.pending = new Map();
    this.openPromise = new Promise((resolve, reject) => {
      this.ws.addEventListener("open", () => resolve());
      this.ws.addEventListener("error", (err) => reject(err));
    });
    this.ws.addEventListener("message", (evt) => {
      const msg = JSON.parse(String(evt.data));
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(msg.error.message || JSON.stringify(msg.error)));
        else resolve(msg.result);
      }
    });
  }
  async connect() {
    await this.openPromise;
  }
  send(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async evaluate(expression, { userGesture = false, awaitPromise = true } = {}) {
    const res = await this.send("Runtime.evaluate", {
      expression,
      userGesture,
      awaitPromise,
      returnByValue: true,
    });
    if (res.exceptionDetails) {
      throw new Error(`Browser eval exception: ${res.exceptionDetails.text} ${res.exceptionDetails.exception?.description || ""}`);
    }
    return res.result?.value;
  }
  close() {
    try {
      this.ws.close();
    } catch {}
  }
}

async function waitCdpTarget(port, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(`http://127.0.0.1:${port}/json/list`);
      if (res.ok) {
        const list = await res.json();
        const page = list.find((t) => t.type === "page" && t.webSocketDebuggerUrl);
        if (page) return page.webSocketDebuggerUrl;
      }
    } catch {}
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error("Timed out waiting for Chrome DevTools target");
}

async function main() {
  const cdpPort = 19222 + Math.floor(Math.random() * 1000);
  fs.mkdirSync(TMP_USER_DATA, { recursive: true });
  const chromeArgs = [
    "--headless=new",
    "--disable-gpu",
    "--mute-audio",
    "--no-first-run",
    "--no-default-browser-check",
    `--remote-debugging-port=${cdpPort}`,
    `--user-data-dir=${TMP_USER_DATA}`,
    `${BASE_URL}/`,
  ];
  const chromeProc = spawn(CHROME_EXE, chromeArgs, { stdio: "ignore" });
  let cdp = null;
  try {
    const wsUrl = await waitCdpTarget(cdpPort);
    cdp = new CdpClient(wsUrl);
    await cdp.connect();
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");

    // 페이지 스크립트 로드 대기
    for (let i = 0; i < 40; i++) {
      const loaded = await cdp.evaluate("Boolean(window.SubstreamTtsDubber && window.SnapPlayerBgmPreserver)");
      if (loaded) break;
      await new Promise((r) => setTimeout(r, 200));
    }

    // 1) 사용자 제스처 이전 AudioContext 자동재생 차단(suspended) vs 제스처 후 resume('running') 확인
    const autoplayCheck = await cdp.evaluate(`(async () => {
      const preCtx = new (window.AudioContext || window.webkitAudioContext)();
      const stateBefore = preCtx.state;
      const sampleRate = preCtx.sampleRate;
      await preCtx.close();
      return { stateBefore, sampleRate };
    })()`);

    const postGestureCheck = await cdp.evaluate(`(async () => {
      window.__v1GestureCtx = new (window.AudioContext || window.webkitAudioContext)();
      await window.__v1GestureCtx.resume();
      const stateAfter = window.__v1GestureCtx.state;
      await window.__v1GestureCtx.close();
      return { stateAfter };
    })()`, { userGesture: true });

    // 2.5) UI 설정 토글 3종 기본 OFF · 미지원 엔진 안내 · 최소 HUD 텍스트 DOM 검증
    const uiDomCheck = await cdp.evaluate(`(() => {
      const c1 = document.getElementById("settingsOptAdaptiveDegradation");
      const c2 = document.getElementById("settingsOptClosedLoopDubbing");
      const c3 = document.getElementById("settingsOptIsochronousDubbing");
      const notice = document.getElementById("settingsOptClosedLoopNotice");
      const hudLabel = document.getElementById("liveHudTtsLabel");
      const engSel = document.getElementById("settingsTtsEngine");
      const defaultsAllOff = Boolean(c1 && c2 && c3 && !c1.checked && !c2.checked && !c3.checked);
      const initialHudText = hudLabel ? hudLabel.textContent.trim() : "";

      if (c2) {
        c2.checked = true;
        c2.dispatchEvent(new Event("change", { bubbles: true }));
      }
      if (engSel) {
        engSel.value = "qwen3";
        engSel.dispatchEvent(new Event("change", { bubbles: true }));
      }
      const noticeVisibleForQwen = Boolean(notice && !notice.classList.contains("hidden") && notice.textContent.includes("qwen3"));

      // 원상 복구(저장 상태 오염 방지)
      if (c2) {
        c2.checked = false;
        c2.dispatchEvent(new Event("change", { bubbles: true }));
      }
      if (engSel) {
        engSel.value = "supertonic";
        engSel.dispatchEvent(new Event("change", { bubbles: true }));
      }
      try { localStorage.removeItem("substream_live_tts_prefs_v1"); } catch {}

      return { defaultsAllOff, initialHudText, noticeVisibleForQwen };
    })()`);

    // 3) 실제 <video> 로드 + 실제 Supertonic-3 TTS WAV decodeAudioData + GainNode 덕킹 + 첫더빙 게이트 + 일시정지/재개/Seek/속도/고밀도 + 오류 폴백 검증
    const browserE2e = await cdp.evaluate(`(async () => {
      const wait = (ms) => new Promise((r) => setTimeout(r, ms));
      const vid = document.createElement("video");
      vid.src = ${JSON.stringify(PREVIEW_URL)};
      vid.muted = false;
      vid.preload = "auto";
      vid.playsInline = true;
      vid.style.width = "320px";
      document.body.appendChild(vid);

      await new Promise((resolve, reject) => {
        const tm = setTimeout(() => reject(new Error("video metadata timeout")), 10000);
        vid.onloadedmetadata = () => { clearTimeout(tm); resolve(); };
        vid.onerror = () => { clearTimeout(tm); reject(new Error("video load error")); };
      });

      const segs = [
        { index: 1, start_sec: 0.3, end_sec: 2.3, speaker: "S1", source_text: "First quick line.", translated_text: "첫 번째 빠른 한국어 더빙 문장입니다." },
        { index: 2, start_sec: 2.4, end_sec: 4.5, speaker: "S1", source_text: "Second rapid line.", translated_text: "두 번째 문장도 바로 이어서 재생됩니다." },
        { index: 3, start_sec: 12.0, end_sec: 14.5, speaker: "S1", source_text: "Post seek line.", translated_text: "탐색 이후 새 위치의 문장입니다." },
      ];
      let rev = 1;
      let genId = 1;
      const statusEvents = [];
      const speakingEvents = [];

      // AudioBufferSourceNode 시작/정지 추적 (stop() 동기 차감으로 실제 무정지 중첩만 탐지)
      let activeNativeCount = 0;
      let maxConcurrentNative = 0;
      const origCreateSrc = AudioContext.prototype.createBufferSource;
      AudioContext.prototype.createBufferSource = function () {
        const src = origCreateSrc.call(this);
        const origStart = src.start.bind(src);
        const origStop = src.stop.bind(src);
        let active = false;
        const release = () => {
          if (active) {
            active = false;
            activeNativeCount = Math.max(0, activeNativeCount - 1);
          }
        };
        src.start = (...args) => {
          if (!active) {
            active = true;
            activeNativeCount += 1;
            if (activeNativeCount > maxConcurrentNative) maxConcurrentNative = activeNativeCount;
            src.addEventListener("ended", release, { once: true });
          }
          return origStart(...args);
        };
        src.stop = (...args) => {
          release();
          return origStop(...args);
        };
        return src;
      };

      const dubber = window.SubstreamTtsDubber.createTtsDubber({
        getVideo: () => vid,
        getSegments: () => segs,
        getSegmentsRevision: () => rev,
        getGenerationId: () => genId,
        onStatus: (st) => statusEvents.push({ phase: st.phase, text: st.text, ducked: st.ducked }),
        onSpeakingChange: (sp) => speakingEvents.push(sp),
      });

      // (a) 더빙 OFF 호환성 확인
      const offReadiness = dubber.assessFirstDubReadiness(0, "running");

      // (b) 초기 무음 구간(>2.5s) 바이패스 확인
      const silenceBypass = window.SubstreamTtsDubber.assessInitialDubReadiness(
        [{ index: 99, start_sec: 10.0, end_sec: 12.0, translated_text: "늦은 대사." }],
        () => false, 0, 0, "running"
      );

      // (c) 더빙 ON + 첫 더빙 게이트(미준비 -> decodeAudioData 완료 후 ready=true)
      dubber.setEnabled(true);
      const preGate = dubber.assessFirstDubReadiness(0, "running");

      let postGate = preGate;
      for (let i = 0; i < 60; i++) {
        await wait(100);
        postGate = dubber.assessFirstDubReadiness(0, "running");
        if (postGate.ready) break;
      }

      // (d) 실제 <video> play + WebAudio 동시 재생 및 덕킹/일시정지/재개/배속 확인
      await vid.play();
      let observedSpeaking = false;
      let observedDucked = false;
      for (let i = 0; i < 35; i++) {
        dubber.tick();
        const st = dubber.getState();
        if (st.speakingIndex >= 0) observedSpeaking = true;
        if (st.ducked) observedDucked = true;
        if (observedSpeaking && observedDucked) break;
        await wait(80);
      }

      // 배속 1.25x 변경 시 정상 반영
      vid.playbackRate = 1.25;
      dubber.tick();
      const rateDuring125 = vid.playbackRate;

      // 일시정지 & 재개
      vid.pause();
      dubber.tick();
      const afterPauseSpeaking = dubber.getState().speakingIndex;
      await vid.play();
      dubber.tick();
      await wait(120);

      // (e) Seek 후 이전 오디오 즉시 정지 & 새 구간 처리 + stale generation 차단 확인
      genId = 2;
      vid.currentTime = 11.8;
      dubber.handleSeek();
      dubber.tick();
      await wait(250);
      const afterSeekSpeakingIdx = dubber.getState().speakingIndex;

      // (f) TTS 500 오류 시 오류 상태 & 폴백 확인 (더빙 차단으로 영상 멈춤 금지)
      const origFetch = window.fetch.bind(window);
      window.fetch = async (url, opts) => {
        if (String(url).includes("/api/tts/synthesize")) {
          return new Response(JSON.stringify({ detail: "Simulated 500" }), { status: 500, headers: { "Content-Type": "application/json" } });
        }
        return origFetch(url, opts);
      };
      segs.push({ index: 4, start_sec: 14.8, end_sec: 16.0, speaker: "S1", translated_text: "오류 테스트 대사입니다." });
      rev += 1;
      dubber.invalidateSegments(4);
      vid.currentTime = 14.9;
      dubber.tick();
      await wait(250);
      const errMsgCaptured = dubber.getState().lastErrorMessage;
      window.fetch = origFetch;

      // BGM preserver duckLevel 확인
      const bgm = window.SnapPlayerBgmPreserver ? window.SnapPlayerBgmPreserver : null;
      const tel = dubber.getTelemetry();
      vid.pause();
      dubber.setEnabled(false);
      vid.remove();

      return {
        videoDurationSec: Number(vid.duration.toFixed(2)),
        offReadiness,
        silenceBypass,
        preGate,
        postGate,
        observedSpeaking,
        observedDucked,
        rateDuring125,
        afterPauseSpeaking,
        afterSeekSpeakingIdx,
        errMsgCaptured,
        maxConcurrentNative,
        telemetry: tel,
        hasBgmPreserver: Boolean(bgm),
        statusSampleCount: statusEvents.length,
      };
    })()`, { userGesture: true });

    const result = {
      chromeExe: CHROME_EXE,
      autoplayCheck,
      postGestureCheck,
      uiDomCheck,
      browserE2e,
      passed: Boolean(
        autoplayCheck.stateBefore === "suspended" &&
        postGestureCheck.stateAfter === "running" &&
        uiDomCheck.defaultsAllOff === true &&
        uiDomCheck.noticeVisibleForQwen === true &&
        browserE2e.offReadiness.reason === "dubbing_disabled" &&
        browserE2e.silenceBypass.reason === "initial_silence" &&
        browserE2e.preGate.ready === false &&
        browserE2e.postGate.ready === true &&
        browserE2e.postGate.reason === "first_dub_ready" &&
        browserE2e.observedSpeaking === true &&
        browserE2e.observedDucked === true &&
        browserE2e.maxConcurrentNative <= 1 &&
        Boolean(browserE2e.errMsgCaptured)
      ),
    };
    fs.mkdirSync(path.dirname(OUT_JSON), { recursive: true });
    fs.writeFileSync(OUT_JSON, JSON.stringify(result, null, 2), "utf-8");
    console.log("CHROME_V1_RESULT:", JSON.stringify({ passed: result.passed, autoplayBefore: autoplayCheck.stateBefore, after: postGestureCheck.stateAfter, maxConcurrentNative: browserE2e.maxConcurrentNative, postGate: browserE2e.postGate }));
    if (!result.passed) process.exit(1);
  } finally {
    if (cdp) cdp.close();
    try { chromeProc.kill("SIGKILL"); } catch {}
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
