/**
 * 실제 Chromium(Chrome/Edge) CDP 기반 SnapPlayer Core Player UI E2E 및 3,000행 자막 피드 성능 스모크 스크립트.
 * 외부 npm 패키지(Playwright 등) 없이 Node 22 내장 WebSocket + fetch로 동작합니다.
 *
 * 사용법:
 *   node scripts/browser_e2e_smoke.mjs --url http://127.0.0.1:4999 --media C:/path/to/sample.mp4
 */

import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i].startsWith("--") && i + 1 < argv.length) {
      out[argv[i].slice(2)] = argv[i + 1];
      i += 1;
    }
  }
  return out;
}

export function findLocalBrowserBinary() {
  const candidates = process.platform === "win32"
    ? [
        path.join(process.env.ProgramFiles || "C:\\Program Files", "Microsoft", "Edge", "Application", "msedge.exe"),
        path.join(process.env["ProgramFiles(x86)"] || "C:\\Program Files (x86)", "Microsoft", "Edge", "Application", "msedge.exe"),
        path.join(process.env.ProgramFiles || "C:\\Program Files", "Google", "Chrome", "Application", "chrome.exe"),
        path.join(process.env.LOCALAPPDATA || "", "Google", "Chrome", "Application", "chrome.exe"),
      ]
    : ["/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/microsoft-edge"];
  return candidates.find((p) => p && fs.existsSync(p)) || null;
}

class CdpClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.nextId = 1;
    this.pending = new Map();
    this.listeners = new Map();
  }

  async connect() {
    await new Promise((resolve, reject) => {
      this.ws.addEventListener("open", resolve, { once: true });
      this.ws.addEventListener("error", (err) => reject(err?.error || new Error("CDP WebSocket error")), { once: true });
    });
    this.ws.addEventListener("message", (evt) => {
      const msg = JSON.parse(String(evt.data));
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(msg.error.message || JSON.stringify(msg.error)));
        else resolve(msg.result);
      } else if (msg.method) {
        const handlers = this.listeners.get(msg.method) || [];
        for (const fn of handlers) fn(msg.params || {});
      }
    });
  }

  on(method, fn) {
    if (!this.listeners.has(method)) this.listeners.set(method, []);
    this.listeners.get(method).push(fn);
  }

  send(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async eval(expression) {
    const res = await this.send("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });
    if (res.exceptionDetails) {
      const desc = res.exceptionDetails.exception?.description || res.exceptionDetails.text || "Eval error";
      throw new Error(desc);
    }
    return res.result?.value;
  }

  close() {
    try { this.ws.close(); } catch {}
  }
}

async function waitFor(fn, { timeoutMs = 15000, intervalMs = 100, label = "condition" } = {}) {
  const deadline = Date.now() + timeoutMs;
  let lastVal = null;
  while (Date.now() < deadline) {
    lastVal = await fn();
    if (lastVal) return lastVal;
    await new Promise((r) => setTimeout(r, intervalMs));
  }
  throw new Error(`Timeout waiting for ${label} (last=${JSON.stringify(lastVal)})`);
}

async function checkPlayerExports(cdp, downloadDir) {
  const queued = await cdp.eval(`(() => {
    for (const id of ["playerExportSmiBtn", "playerExportSrtBtn", "playerMuxVideoBtn"]) {
      el("playerMoreMenuBtn").click();
      el(id).click();
      if (el("playerDownloadsModal").classList.contains("hidden")) throw new Error("Export did not open the queue");
      el("closePlayerDownloadsBtn").click();
    }
    el("playerMoreMenuBtn").click();
    el("playerMoreDownloadsBtn").click();
    return Array.from(el("playerDownloadsList").children, (row) => row.dataset.state);
  })()`);
  if (queued.join(",") !== "working,queued,queued") {
    throw new Error(`Unexpected export queue: ${JSON.stringify(queued)}`);
  }
  const files = await waitFor(() => cdp.eval(`(() => {
    const list = el("playerDownloadsList");
    const failed = list.querySelector('[data-state="failed"]');
    if (failed) throw new Error(failed.innerText);
    const files = Array.from(list.querySelectorAll('[data-state="done"] .export-queue-path'), (node) => node.textContent);
    return files.length === 3 ? files : null;
  })()`), { label: "SMI, SRT and muxed video saved" });
  if (files.some((file) => !fs.statSync(file).size)) throw new Error("Export produced an empty file");
  await cdp.send("Page.setDownloadBehavior", { behavior: "allow", downloadPath: downloadDir });
  for (const ext of [".smi", ".srt", ".mp4"]) {
    const saved = files.find((file) => file.endsWith(ext));
    if (!saved) throw new Error(`Saved ${ext} not listed`);
    const filename = path.basename(saved);
    await cdp.eval(`Array.from(el("playerDownloadsList").children)
      .find((row) => row.querySelector(".export-queue-filename")?.textContent === ${JSON.stringify(filename)})
      .querySelector(".export-queue-actions .btn-primary").click()`);
    const downloaded = path.join(downloadDir, filename);
    await waitFor(() => fs.existsSync(downloaded) && fs.readFileSync(downloaded).equals(fs.readFileSync(saved)), {
      label: `browser downloaded the exported ${ext}`,
    });
  }

  const openedPath = await cdp.eval(`(async () => {
    let openedPath = "";
    window.pywebview = { api: { open_export_folder: async (file) => { openedPath = file; return true; } } };
    try {
      el("closePlayerDownloadsBtn").click();
      el("playerMoreMenuBtn").click();
      el("playerMoreDownloadsBtn").click();
      el("playerDownloadsList").querySelector(".export-queue-actions .btn-primary").click();
      el("closePlayerDownloadsBtn").click();
    } finally {
      delete window.pywebview;
    }
    return openedPath;
  })()`);
  if (!files.includes(openedPath)) throw new Error("Desktop folder action did not use the saved file path");
}

async function run() {
  const args = parseArgs(process.argv.slice(2));
  const baseUrl = args.url;
  const mediaPath = args.media;
  const profileDir = args.profile || path.join(path.dirname(mediaPath || "."), "chrome_profile");
  if (!baseUrl || !mediaPath) {
    throw new Error("Usage: node scripts/browser_e2e_smoke.mjs --url <http://127.0.0.1:PORT> --media <path>");
  }
  const browserBin = args.browser || findLocalBrowserBinary();
  if (!browserBin) {
    throw new Error("No local Edge/Chrome binary found");
  }
  fs.mkdirSync(profileDir, { recursive: true });

  const chromeProc = spawn(
    browserBin,
    [
      "--headless=new",
      "--disable-gpu",
      "--no-first-run",
      "--no-default-browser-check",
      "--autoplay-policy=no-user-gesture-required",
      "--remote-debugging-port=0",
      `--user-data-dir=${profileDir}`,
      "--window-size=1360,860",
      "about:blank",
    ],
    { stdio: ["ignore", "pipe", "pipe"] },
  );

  let stderrBuf = "";
  chromeProc.stderr.on("data", (chunk) => { stderrBuf += chunk.toString(); });

  let cdp = null;
  try {
    const devToolsLine = await waitFor(
      () => stderrBuf.match(/DevTools listening on (ws:\/\/127\.0\.0\.1:\d+\/devtools\/browser\/[^\s]+)/)?.[1] || null,
      { timeoutMs: 10000, intervalMs: 50, label: "DevTools WebSocket URL" },
    );
    const portMatch = devToolsLine.match(/127\.0\.0\.1:(\d+)/);
    const cdpPort = portMatch[1];

    const targets = await (await fetch(`http://127.0.0.1:${cdpPort}/json/list`)).json();
    const pageTarget = targets.find((t) => t.type === "page") || targets[0];
    if (!pageTarget?.webSocketDebuggerUrl) {
      throw new Error("No CDP page target found");
    }

    cdp = new CdpClient(pageTarget.webSocketDebuggerUrl);
    await cdp.connect();
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Network.enable");

    const pageExceptions = [];
    const serverErrors = [];
    cdp.on("Runtime.exceptionThrown", (params) => {
      pageExceptions.push(params.exceptionDetails?.text || "exception");
    });
    cdp.on("Network.responseReceived", (params) => {
      if (params.response?.status >= 500 && params.response.url.startsWith(baseUrl)) {
        serverErrors.push(`${params.response.status} ${params.response.url}`);
      }
    });

    await cdp.send("Page.navigate", { url: baseUrl });
    await waitFor(
      () => cdp.eval(`document.readyState === "complete" && typeof loadAndStartLiveVideo === "function" && Boolean(document.getElementById("openYoutubeExplore"))`),
      { timeoutMs: 12000, label: "app bootstrap" },
    );

    // 1) CSS 디자인 토큰 적용 및 초기 빈 화면 확인
    const initialCheck = await cdp.eval(`(() => ({
      emptyVisible: !document.getElementById("liveEmptyState")?.classList.contains("hidden"),
      bg: getComputedStyle(document.body).backgroundColor,
    }))()`);
    if (!initialCheck.emptyVisible) throw new Error("Expected initial #liveEmptyState visible");

    // 2) 로컬 합성 영상 + sidecar .ko.srt 열기 및 실제 자막 오버레이 표시 확인
    const srtPath = args.srt || "";
    const openResult = await cdp.eval(`(async () => {
      const trSel = document.getElementById("playerTranslatorBackend");
      if (trSel) {
        if (![...trSel.options].some((o) => o.value === "passthrough")) {
          trSel.add(new Option("Passthrough", "passthrough"));
        }
        trSel.value = "passthrough";
      }
      const tgtSel = document.getElementById("playerTargetLang");
      if (tgtSel && /\\.ko\\.(srt|smi|vtt|ass|ssa)$/i.test(${JSON.stringify(srtPath)})) {
        tgtSel.value = "ko";
        tgtSel.dataset.explicit = "true";
      }
      await loadAndStartLiveVideo(${JSON.stringify(mediaPath)}, { forceReplace: true });
      return { sessionId: state.liveSessionId };
    })()`);

    let subtitleLoaded;
    try {
      subtitleLoaded = await waitFor(
        () => cdp.eval(`(() => {
          const video = document.getElementById("liveVideo");
          const src = video?.getAttribute("src") || "";
          const segCount = (state.liveSegments || []).length;
          if (!video || !src || segCount < 2 || video.readyState < 1) return false;
          return { sessionId: state.liveSessionId, src, segCount, duration: video.duration, readyState: video.readyState };
        })()`),
        { timeoutMs: 25000, label: "video preview & subtitle segments loaded" },
      );
    } catch (err) {
      const diag = await cdp.eval(`(() => {
        const video = document.getElementById("liveVideo");
        return {
          src: video?.getAttribute("src") || "",
          readyState: video?.readyState ?? -1,
          networkState: video?.networkState ?? -1,
          videoErr: video?.error?.code ?? null,
          segCount: (state.liveSegments || []).length,
          sessionId: state.liveSessionId || "",
          statusText: document.getElementById("liveStatusMessage")?.textContent || "",
          targetLang: document.getElementById("playerTargetLang")?.value || "",
        };
      })()`).catch(() => ({}));
      throw new Error(`${err.message} diag=${JSON.stringify(diag)}`);
    }

    // 1.5초 지점으로 이동 -> 첫 번째 자막 오버레이 확인 후 ArrowRight 키보드 탐색(+5초) 검증
    await cdp.eval(`(() => {
      const video = document.getElementById("liveVideo");
      video.currentTime = 1.5;
      if (typeof syncSubtitleOverlay === "function") syncSubtitleOverlay();
    })()`);
    const firstOverlay = await waitFor(
      () => cdp.eval(`(() => {
        const txt = document.getElementById("liveSubtitleOverlay")?.innerText || "";
        return txt.includes("안녕하세요") ? txt : null;
      })()`),
      { timeoutMs: 5000, label: "first subtitle overlay" },
    );

    const wheelControls = await cdp.eval(`(() => {
      const video = el("liveVideo");
      const originalVolume = video.volume;
      const originalRate = video.playbackRate;
      const originalSize = liveOverlayCtrl.getScalePercent();
      const wheel = (id, options) => el(id).dispatchEvent(new WheelEvent("wheel", {
        bubbles: true, cancelable: true, deltaY: 120, ...options,
      }));
      applyLiveMasterVolumePct(50);
      wheel("liveVideo");
      const videoChangesVolume = Math.abs(video.volume - 0.45) < 0.001;
      for (let i = 0; i < 3; i++) wheel("liveVideo", { deltaY: -16 });
      const trackpadAccumulates = Math.abs(video.volume - 0.50) < 0.001;
      const horizontalScroll = wheel("liveVideo", { deltaX: 120, deltaY: 4 });
      const transcriptScroll = wheel("liveTranscriptWrap");
      wheel("liveSubtitleOverlay");
      wheel("liveHudSpeedBtn");
      const otherControlsKeepTheirOwnActions = Math.abs(video.volume - 0.50) < 0.001 &&
        video.playbackRate !== originalRate && liveOverlayCtrl.getScalePercent() !== originalSize;
      applyLiveMasterVolumePct(originalVolume * 100);
      window.__applyLivePlaybackRate(originalRate);
      liveOverlayCtrl.setScale(originalSize / 100, { showFeedback: false });
      return { videoChangesVolume, trackpadAccumulates, horizontalScroll, transcriptScroll, otherControlsKeepTheirOwnActions };
    })()`);
    if (Object.values(wheelControls).some((value) => !value)) {
      throw new Error(`Invalid wheel controls: ${JSON.stringify(wheelControls)}`);
    }

    const videoMenu = await cdp.eval(`(() => {
      const video = el("liveVideo");
      const menu = el("liveVideoContextMenu");
      video.dispatchEvent(new MouseEvent("contextmenu", {
        bubbles: true, cancelable: true, clientX: innerWidth - 1, clientY: innerHeight - 1,
      }));
      const { right, bottom } = menu.getBoundingClientRect();
      const handoff = el("resumeInYoutubeBtn");
      const result = {
        open: menu.matches(":popover-open"),
        insideViewport: right <= innerWidth && bottom <= innerHeight,
        pip: !el("livePipMenuBtn").hidden === Boolean(document.pictureInPictureEnabled && video.requestPictureInPicture),
        scoped: el("liveCopyTimestampMenuBtn").hidden && !el("liveCopySubtitleMenuBtn").hidden && !el("liveReplaySubtitleMenuBtn").hidden,
        handoffBeforeFullscreen: handoff.nextElementSibling?.classList.contains("cp-fullscreen-actions"),
      };
      menu.hidePopover();
      return result;
    })()`);
    if (Object.values(videoMenu).some((value) => !value)) {
      throw new Error(`Invalid video context menu or handoff placement: ${JSON.stringify(videoMenu)}`);
    }

    await cdp.eval(`(() => {
      document.activeElement?.blur?.();
      document.getElementById("liveVideo")?.focus();
    })()`);
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "ArrowRight", code: "ArrowRight", windowsVirtualKeyCode: 39 });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "ArrowRight", code: "ArrowRight", windowsVirtualKeyCode: 39 });
    const seekedTime = await waitFor(
      () => cdp.eval(`(() => {
        const t = document.getElementById("liveVideo")?.currentTime || 0;
        return t >= 5.0 ? t : null;
      })()`),
      { timeoutMs: 4000, label: "ArrowRight keyboard seek (+5s)" },
    );

    await checkPlayerExports(cdp, path.join(profileDir, "export-test-downloads"));

    // 3) YouTube 홈 인라인 스테이지 전환 및 Escape 플레이어 복귀 확인
    await cdp.eval(`document.getElementById("openYoutubeExplore")?.click()`);
    const exploreOpened = await waitFor(
      () => cdp.eval(`Boolean(
        document.getElementById("playerGrid")?.classList.contains("is-youtube-home") &&
        !document.getElementById("youtubeHomeView")?.classList.contains("hidden")
      )`),
      { timeoutMs: 3000, label: "YouTube home inline open" },
    );
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
    const exploreClosed = await waitFor(
      () => cdp.eval(`Boolean(
        !document.getElementById("playerGrid")?.classList.contains("is-youtube-home") &&
        document.getElementById("youtubeHomeView")?.classList.contains("hidden")
      )`),
      { timeoutMs: 3000, label: "YouTube home inline Escape close" },
    );

    // 3.5) 최소 폭/좁은 폭에서도 플레이어 하단 2줄(컨트롤 + 메타/쉐도잉) 유지 검증
    const narrowDeckMetrics = [];
    try {
      for (const vp of [{ width: 1000, height: 660 }, { width: 820, height: 660 }]) {
        await cdp.send("Emulation.setDeviceMetricsOverride", {
          width: vp.width,
          height: vp.height,
          deviceScaleFactor: 1,
          mobile: false,
        });
        const metrics = await waitFor(async () => {
          const m = await cdp.eval(`(() => {
            const row1 = document.getElementById("liveStageActions");
            const row2 = document.getElementById("playerBottomToolbar");
            const stage = document.querySelector(".live-video-stage");
            if (!row1 || !row2 || !stage) return null;
            const topBar = document.querySelector(".player-media-bar");
            const r1 = row1.getBoundingClientRect();
            const r2 = row2.getBoundingClientRect();
            const tb = topBar ? topBar.getBoundingClientRect() : null;
            const sr = stage.getBoundingClientRect();
            const visibleBand = (els) => {
              const rects = Array.from(els)
                .map((el) => el.getBoundingClientRect())
                .filter((rc) => rc.width > 1 && rc.height > 1);
              if (!rects.length) return 0;
              return Math.max(...rects.map((x) => x.bottom)) - Math.min(...rects.map((x) => x.top));
            };
            const row1Band = visibleBand(row1.querySelectorAll("button, .cp-status-badge, .cp-time"));
            const row2Band = visibleBand(row2.querySelectorAll("button, select, label.shadowing-pause-toggle"));
            return {
              vw: window.innerWidth,
              stageW: Math.round(sr.width),
              topBarH: tb ? Math.round(tb.height) : 0,
              row1H: Math.round(r1.height),
              row2H: Math.round(r2.height),
              row1Band: Math.round(row1Band),
              row2Band: Math.round(row2Band),
              row1Overflow: row1.scrollWidth - row1.clientWidth,
              row2Overflow: row2.scrollWidth - row2.clientWidth,
              row1Right: Math.round(r1.right),
              row2Right: Math.round(r2.right),
            };
          })()`);
          if (!m || m.vw !== vp.width) return null;
          return m;
        }, { timeoutMs: 3000, label: `Narrow viewport layout (${vp.width}x${vp.height})` });
        if (vp.width >= 1000 && metrics.topBarH > 64) {
          throw new Error(`Top media bar wrapped onto 2 lines at ${vp.width}px: ${JSON.stringify(metrics)}`);
        }
        if (metrics.row1H > 44 || metrics.row2H > 44 || metrics.row1Band > 38 || metrics.row2Band > 38) {
          throw new Error(`Player deck wrapped beyond 2 rows at ${vp.width}px: ${JSON.stringify(metrics)}`);
        }
        if (metrics.row1Right > metrics.vw + 2 || metrics.row2Right > metrics.vw + 2) {
          throw new Error(`Player deck overflowed viewport right edge at ${vp.width}px: ${JSON.stringify(metrics)}`);
        }
        narrowDeckMetrics.push(metrics);
      }
      // Check a dense YouTube deck without loading a remote video or requiring network access.
      for (const width of [1600, 1260, 1000]) {
        await cdp.send("Emulation.setDeviceMetricsOverride", { width, height: 760, deviceScaleFactor: 1, mobile: false });
        for (const sidebar of [true, false]) {
          const metrics = await cdp.eval(`(() => {
            const media = {
              liveVideoPath: "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
              liveMediaMeta: { uploader: "Mads Peter Iversen Photography", view_count: 125000,
                upload_date: "20260115", active_quality: "1080p60", duration_sec: 4865 },
              ytQualities: [{ id: "720p", height: 720 }, { id: "1080p60", height: 1080 }],
              ytActiveQuality: "1080p60",
            };
            const previousMedia = Object.fromEntries(Object.keys(media).map(key => [key, state[key]]));
            const grid = el("playerGrid");
            const previousWide = state.playerWideMode;
            const previousDesktop = document.body.classList.contains("desktop-app");
            const previousWidth = grid.style.getPropertyValue("--transcript-width");
            const time = el("liveHudTime");
            const current = time.querySelector(".cp-time-cur");
            const total = time.querySelector(".cp-time-total");
            const fixtureIds = ["liveWorkProgressWrap", "liveWorkMetaBox", "liveBgmStatusChip", "liveChapterWrap",
              "liveShadowBadge", "liveLoopClearBtn", "liveLoopBadge", "resumeInYoutubeBtn"];
            const classes = fixtureIds.map(id => [el(id), el(id).className]);
            const originalTime = [current.textContent, total.textContent];
            const content = [["liveWorkPercent", "73%"], ["liveShadowBadge", "2/3회"],
              ["liveLoopBadge", "1:01:32 ↔ 1:02:25"], ["liveChapterBtnText", "1:03:22 · A detailed chapter title"]];
            const originalContent = content.map(([id]) => [el(id), el(id).textContent]);
            const bgm = el("liveBgmStatusChip");
            const wasDisabled = bgm.disabled;
            try {
              Object.assign(state, media);
              document.body.classList.add("desktop-app");
              setPlayerWideMode(${!sidebar}, { persist: false, focusScroll: false });
              grid.style.setProperty("--transcript-width", "45%");
              for (const [node] of classes) node.classList.remove("hidden", "is-idle", "is-completed");
              bgm.disabled = false;
              for (const [id, label] of content) el(id).textContent = label;
              current.textContent = "1:07:42";
              total.textContent = " / 1:21:05";
              syncYouTubeQualityUI("1080p60");
              const row = el("liveStageActions");
              const toolbar = el("playerBottomToolbar");
              const metaText = el("liveMediaMetaText");
              const stage = el("liveVideoStage").getBoundingClientRect();
              const quality = el("liveQualitySelect");
              const visible = node => node && node.getBoundingClientRect().width > 0;
              const priorFocus = document.activeElement;
              quality.focus({ preventScroll: true });
              const qualityFocusable = document.activeElement === quality;
              if (priorFocus === document.body) quality.blur();
              else priorFocus?.focus({ preventScroll: true });
              const controls = ["liveHudPlayBtn", "liveStageMuteBtn", "liveHudCaptionBtn", "liveHudTtsBtn",
                "liveHudSpeedBtn", "resumeInYoutubeBtn", "liveInlineFullscreenBtn", "playerTranscriptToggleBtn",
                "liveChapterBtn", "liveLoopClearBtn", "liveQualitySelect"];
              const clipped = controls.filter(id => {
                const rect = el(id).getBoundingClientRect();
                return !visible(el(id)) || rect.right > stage.right + 1;
              });
              return { width: innerWidth, sidebar: ${sidebar}, stage: Math.round(stage.width), clipped,
                rowOverflow: row.scrollWidth - row.clientWidth, toolbarOverflow: toolbar.scrollWidth - toolbar.clientWidth,
                total: visible(total), channel: visible(metaText.querySelector(".is-channel")),
                metaOverflow: metaText.scrollWidth - metaText.clientWidth,
                qualityFocusable,
                qualityOptions: Array.from(quality.options, option => option.value),
                activeQuality: el("liveQualityReadout").textContent };
            } finally {
              Object.assign(state, previousMedia);
              document.body.classList.toggle("desktop-app", previousDesktop);
              for (const [node, className] of classes) node.className = className;
              for (const [node, label] of originalContent) node.textContent = label;
              bgm.disabled = wasDisabled;
              [current.textContent, total.textContent] = originalTime;
              setPlayerWideMode(previousWide, { persist: false, focusScroll: false });
              grid.style.setProperty("--transcript-width", previousWidth);
              syncYouTubeQualityUI();
            }
          })()`);
          if (metrics.clipped.length || metrics.rowOverflow > 1 || metrics.toolbarOverflow > 1 ||
              metrics.metaOverflow > 1 || !metrics.total || !metrics.channel || !metrics.qualityFocusable ||
              metrics.activeQuality !== "1080p60" ||
              metrics.qualityOptions.join(",") !== "auto,720p,1080p60") {
            throw new Error(`Dense YouTube deck at ${width}px: ${JSON.stringify(metrics)}`);
          }
          narrowDeckMetrics.push(metrics);
        }
      }
      const prevLang = await cdp.eval(`window.SnapI18n?.getLanguage?.() || "auto"`);
      await cdp.eval(`window.SnapI18n?.setLanguage?.("en")`);
      await cdp.send("Emulation.setDeviceMetricsOverride", {
        width: 1260, height: 760, deviceScaleFactor: 1, mobile: false,
      });
      await new Promise((resolve) => setTimeout(resolve, 80));
      const enDenseMetrics = await cdp.eval(`(() => {
        const media = {
          liveVideoPath: "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
          liveMediaMeta: { uploader: "Mads Peter Iversen Photography", view_count: 125000,
            upload_date: "20260115", active_quality: "1080p60", duration_sec: 4865 },
          ytQualities: [{ id: "720p", height: 720 }, { id: "1080p60", height: 1080 }],
          ytActiveQuality: "1080p60",
        };
        const previousMedia = Object.fromEntries(Object.keys(media).map(key => [key, state[key]]));
        const grid = el("playerGrid");
        const previousWide = state.playerWideMode;
        const previousDesktop = document.body.classList.contains("desktop-app");
        const previousWidth = grid.style.getPropertyValue("--transcript-width");
        const time = el("liveHudTime");
        const current = time.querySelector(".cp-time-cur");
        const total = time.querySelector(".cp-time-total");
        const fixtureIds = ["liveWorkProgressWrap", "liveWorkMetaBox", "liveBgmStatusChip", "liveChapterWrap",
          "liveShadowBadge", "liveLoopClearBtn", "liveLoopBadge", "resumeInYoutubeBtn"];
        const classes = fixtureIds.map(id => [el(id), el(id).className]);
        const originalTime = [current.textContent, total.textContent];
        const bgm = el("liveBgmStatusChip");
        const wasDisabled = bgm.disabled;
        try {
          Object.assign(state, media);
          document.body.classList.add("desktop-app");
          setPlayerWideMode(false, { persist: false, focusScroll: false });
          grid.style.setProperty("--transcript-width", "45%");
          for (const [node] of classes) node.classList.remove("hidden", "is-idle", "is-completed");
          bgm.disabled = false;
          el("liveWorkPercent").textContent = "73%";
          current.textContent = "1:07:42";
          total.textContent = " / 1:21:05";
          syncYouTubeQualityUI("1080p60");
          const row = el("liveStageActions");
          const stage = el("liveVideoStage").getBoundingClientRect();
          const fsRect = el("liveInlineFullscreenBtn").getBoundingClientRect();
          return {
            stage: Math.round(stage.width),
            rowOverflow: row.scrollWidth - row.clientWidth,
            fsClipped: fsRect.width <= 0 || fsRect.right > stage.right + 1,
          };
        } finally {
          Object.assign(state, previousMedia);
          document.body.classList.toggle("desktop-app", previousDesktop);
          for (const [node, className] of classes) node.className = className;
          bgm.disabled = wasDisabled;
          [current.textContent, total.textContent] = originalTime;
          setPlayerWideMode(previousWide, { persist: false, focusScroll: false });
          grid.style.setProperty("--transcript-width", previousWidth);
          syncYouTubeQualityUI();
        }
      })()`);
      await cdp.eval(`window.SnapI18n?.setLanguage?.(${JSON.stringify("auto")}); if (${JSON.stringify(prevLang)} && ${JSON.stringify(prevLang)} !== "auto") window.SnapI18n?.setLanguage?.(${JSON.stringify(prevLang)});`);
      if (enDenseMetrics.fsClipped || enDenseMetrics.rowOverflow > 1) {
        throw new Error(`Dense English YouTube deck at 1260px: ${JSON.stringify(enDenseMetrics)}`);
      }
    } finally {
      await cdp.send("Emulation.clearDeviceMetricsOverride").catch(() => {});
    }

    // 4) 3,000행 대용량 자막 피드 실렌더링 지연 측정
    const benchMs = await cdp.eval(`(() => {
      const bulk = Array.from({ length: 3000 }, (_, idx) => ({
        index: idx + 1,
        start_sec: idx * 2.0,
        end_sec: idx * 2.0 + 1.8,
        source_text: "Sample source line number " + (idx + 1),
        translated_text: "테스트 번역 자막 문장 " + (idx + 1),
        speaker: idx % 2 === 0 ? "S1" : "S2",
      }));
      const t0 = performance.now();
      rebuildLiveTranscript(bulk);
      const count = document.getElementById("liveTranscriptWrap")?.children.length || 0;
      const elapsed = performance.now() - t0;
      return { count, elapsedMs: Math.round(elapsed * 100) / 100 };
    })()`);

    if (benchMs.count < 3000) {
      throw new Error(`Expected 3000 feed items, got ${benchMs.count}`);
    }
    await cdp.eval(`(() => {
      const originalFetch = window.fetch;
      window.fetch = (url, options) => {
        if (String(url).endsWith("/export") && options?.method === "POST") return new Promise(() => {});
        return originalFetch(url, options);
      };
      el("playerMoreMenuBtn").click();
      el("playerExportSrtBtn").click();
      el("closePlayerDownloadsBtn").click();
      el("playerMoreMenuBtn").click();
      el("playerExportSmiBtn").click();
      const active = [...el("playerDownloadsList").children].map((row) => row.dataset.state);
      if (active[0] !== "working" || active[1] !== "queued") throw new Error("Expected two unfinished exports before reload");
    })()`);
    await cdp.send("Page.reload");
    await waitFor(() => cdp.eval(`(() => {
      if (document.readyState !== "complete" || typeof playerExports === "undefined") return false;
      el("playerMoreMenuBtn").click();
      el("playerMoreDownloadsBtn").click();
      const list = el("playerDownloadsList");
      if (list.querySelectorAll('[data-state="done"]').length !== 3) {
        throw new Error("Export history did not survive reload");
      }
      if (list.querySelectorAll('[data-state="interrupted"]').length !== 2) {
        throw new Error("Unfinished exports should be visible after reload");
      }
      return true;
    })()`), { label: "export history after reload" });
    if (pageExceptions.length || serverErrors.length) {
      throw new Error(`Runtime errors: exceptions=${JSON.stringify(pageExceptions)} server=${JSON.stringify(serverErrors)}`);
    }

    console.log(JSON.stringify({
      ok: true,
      browser: path.basename(browserBin),
      initialBg: initialCheck.bg,
      subtitleSegmentsLoaded: subtitleLoaded.segCount,
      firstOverlaySample: firstOverlay.trim(),
      seekedTimeSec: Math.round(seekedTime * 100) / 100,
      exploreKeyboardVerified: Boolean(exploreOpened && exploreClosed),
      narrowDeckMetrics,
      transcript3000Rows: benchMs,
    }));
  } finally {
    if (cdp) cdp.close();
    try { chromeProc.kill(); } catch {}
  }
}

if (import.meta.url === new URL(`file:///${process.argv[1].replace(/\\/g, "/")}`).href) {
  run().catch((err) => {
    console.error(err?.stack || String(err));
    process.exit(1);
  });
}
