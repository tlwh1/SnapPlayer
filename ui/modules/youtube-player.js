// YouTube HLS / 적응형 화질 전환 / 페어 오디오 동기화 모듈

function _ytTr(key, koFallback, vars = null) {
  if (typeof window !== "undefined" && window.SnapI18n?.tr) {
    return window.SnapI18n.tr(key, koFallback, vars);
  }
  let text = String(koFallback ?? key);
  if (vars && typeof vars === "object") {
    for (const [k, v] of Object.entries(vars)) text = text.replaceAll(`{${k}}`, String(v ?? ""));
  }
  return text;
}

function cleanupYouTubeStandby() {
  const standby = state.ytStandbyVideo;
  if (!standby) return;
  try {
    standby.pause();
    standby.removeAttribute("src");
    standby.load();
  } catch {
    // 정리 오류 무시
  }
  state.ytStandbyVideo = null;
}

function stopYouTubeAdaptiveMonitor() {
  if (state.ytMonitorTimer) {
    clearInterval(state.ytMonitorTimer);
    state.ytMonitorTimer = null;
  }
  cleanupYouTubeStandby();
  state.ytQualitySwitching = false;
  state.ytSwitchToken += 1;
}

function destroyLiveHlsPlayer() {
  const hls = state.ytHlsInstance;
  state.ytHlsInstance = null;
  state.ytHlsSourceUrl = "";
  state.ytHlsFatalRecovered = false;
  if (hls) {
    try {
      hls.destroy();
    } catch {
      // HLS 인스턴스 정리 오류 무시
    }
  }
}

function findHlsLevelIndexForQuality(hls, targetId) {
  const levels = Array.isArray(hls?.levels) ? hls.levels : [];
  if (!levels.length) return -1;
  const digits = String(targetId || "").replace(/\D+/g, "");
  const targetH = digits ? Number(digits) : 0;
  if (!targetH) return -1;

  let bestExactIdx = -1;
  let bestExactScore = -1;
  let bestLowerIdx = -1;
  let bestLowerH = -1;

  levels.forEach((lvl, idx) => {
    const h = Number(lvl?.height || 0);
    const fps = Number(lvl?.attrs?.["FRAME-RATE"] || 30);
    const codecs = String(lvl?.videoCodec || lvl?.codecs || "").toLowerCase();
    const isH264 = codecs.includes("avc1") ? 1000 : 0;
    const score = isH264 + fps + Number(lvl?.bitrate || 0) / 1e7;
    if (h === targetH && score > bestExactScore) {
      bestExactScore = score;
      bestExactIdx = idx;
    } else if (h > 0 && h < targetH && h >= bestLowerH) {
      bestLowerH = h;
      bestLowerIdx = idx;
    }
  });
  return bestExactIdx >= 0 ? bestExactIdx : bestLowerIdx;
}

function attachLiveHlsStream(video, videoPath, hlsUrl, mediaMeta = null) {
  if (!video || !hlsUrl || typeof window.Hls !== "function" || !window.Hls.isSupported()) {
    return false;
  }
  if (state.ytHlsInstance && state.ytHlsSourceUrl === hlsUrl) {
    return true;
  }

  destroyLiveHlsPlayer();
  const HlsCtor = window.Hls;
  const hls = new HlsCtor({
    enableWorker: true,
    lowLatencyMode: false,
    backBufferLength: 60,
    maxBufferLength: 35,
    maxMaxBufferLength: 90,
    startLevel: -1,
    abrEwmaDefaultEstimate: 3500000,
    fragLoadingMaxRetry: 4,
    manifestLoadingMaxRetry: 3,
    levelLoadingMaxRetry: 3,
  });

  state.ytHlsInstance = hls;
  state.ytHlsSourceUrl = hlsUrl;
  state.ytHlsUrl = hlsUrl;
  state.ytHlsFatalRecovered = false;
  let networkRetries = 0;

  hls.on(HlsCtor.Events.MANIFEST_PARSED, (_evt, data) => {
    if (state.ytHlsInstance !== hls) return;
    const levels = Array.isArray(data?.levels) && data.levels.length ? data.levels : hls.levels || [];
    const byHeight = new Map();
    levels.forEach((lvl) => {
      const h = Number(lvl?.height || 0);
      if (h <= 0) return;
      const fps = Math.round(Number(lvl?.attrs?.["FRAME-RATE"] || 30));
      const codecs = String(lvl?.videoCodec || lvl?.codecs || "").toLowerCase();
      const prev = byHeight.get(h);
      const isH264 = codecs.includes("avc1") ? 1 : 0;
      const prevH264 = prev && prev.vcodec.includes("avc1") ? 1 : 0;
      const kbps = Math.round(Number(lvl?.bitrate || 0) / 1000);
      if (!prev || isH264 > prevH264 || (isH264 === prevH264 && kbps > prev.tbr)) {
        byHeight.set(h, {
          id: `${h}p`,
          label: `${h}p${fps >= 48 ? fps : ""}`,
          height: h,
          fps,
          tbr: kbps,
          has_audio: true,
          vcodec: codecs,
          ext: "m3u8",
        });
      }
    });
    if (byHeight.size > 0) {
      state.ytQualities = Array.from(byHeight.values()).sort((a, b) => b.height - a.height);
    }

    const pref = String(state.ytQualityPref || "auto").trim();
    if (pref && pref !== "auto") {
      const targetIdx = findHlsLevelIndexForQuality(hls, pref);
      if (targetIdx >= 0) {
        hls.currentLevel = targetIdx;
        state.ytActiveQuality = `${Number(levels[targetIdx]?.height || 0)}p` || pref;
      }
    } else if (levels.length > 0 && hls.currentLevel >= 0 && levels[hls.currentLevel]) {
      state.ytActiveQuality = `${Number(levels[hls.currentLevel].height || 0)}p`;
    } else if (state.ytQualities.length > 0) {
      const mid = state.ytQualities.find((q) => q.height === 720) || state.ytQualities[0];
      state.ytActiveQuality = mid.id;
    }
    state.ytVideoLoadedAt = performance.now();
    syncYouTubeQualityUI();
  });

  hls.on(HlsCtor.Events.LEVEL_SWITCHED, (_evt, data) => {
    if (state.ytHlsInstance !== hls) return;
    const lvl = (hls.levels || [])[Number(data?.level)];
    const h = Number(lvl?.height || 0);
    if (h > 0) {
      state.ytActiveQuality = `${h}p`;
      syncYouTubeQualityUI();
    }
  });

  hls.on(HlsCtor.Events.ERROR, (_evt, data) => {
    if (state.ytHlsInstance !== hls || !data?.fatal) return;
    if (data.type === HlsCtor.ErrorTypes.NETWORK_ERROR && networkRetries < 2) {
      networkRetries += 1;
      hls.startLoad();
      return;
    }
    if (data.type === HlsCtor.ErrorTypes.MEDIA_ERROR && !state.ytHlsFatalRecovered) {
      state.ytHlsFatalRecovered = true;
      hls.recoverMediaError();
      return;
    }

    // HLS 복구 불가 시 기존 직접 프록시 URL로 자동 폴백
    const handoffStaging = Boolean(state.liveHandoffPreload);
    const resumeAt = Math.max(0, Number(video.currentTime || 0));
    const wasPlaying = !video.paused;
    destroyLiveHlsPlayer();
    state.ytHlsUrl = "";
    video.src = buildMediaPreviewSrc(videoPath, mediaMeta?.preview_url || null);
    if (handoffStaging) {
      video.muted = true;
      video.preload = "auto";
    }
    video.load();
    const paired = el("livePairedAudio");
    attachPairedAudioMeta(video, paired, mediaMeta);
    if (handoffStaging && paired) {
      paired.muted = true;
      paired.preload = "auto";
    }
    if (!handoffStaging) {
      if (resumeAt > 0.25) {
        video.addEventListener(
          "loadedmetadata",
          () => {
            try { video.currentTime = resumeAt; } catch {}
            if (wasPlaying) video.play().catch(() => {});
          },
          { once: true }
        );
      } else if (wasPlaying) {
        video.play().catch(() => {});
      }
      showToast(_ytTr("mod.ytStableTitle", "안정 스트림으로 전환"), _ytTr("mod.ytStableBody", "HLS 스트림 응답이 지연되어 표준 스트림으로 전환했습니다."));
    }
  });

  hls.attachMedia(video);
  hls.loadSource(hlsUrl);
  return true;
}

function getVideoForwardBufferSec(video) {
  if (!video || !video.buffered || video.buffered.length === 0) return 0;
  const now = Number(video.currentTime || 0);
  for (let i = 0; i < video.buffered.length; i += 1) {
    const start = video.buffered.start(i);
    const end = video.buffered.end(i);
    if (now >= start - 0.5 && now <= end + 0.1) {
      return Math.max(0, end - now);
    }
  }
  return 0;
}

function syncYouTubeQualityUI(switchingLabel = "") {
  const wrap = el("liveQualityWrap");
  const select = el("liveQualitySelect");
  const readout = el("liveQualityReadout");
  const badge = el("liveQualityBadge");
  if (!wrap || !select || !badge) return;

  const isYt = Boolean(state.liveVideoPath && isYouTubeUrl(state.liveVideoPath));
  const variants = Array.isArray(state.ytQualities) ? state.ytQualities : [];
  if (!isYt || variants.length === 0) {
    wrap.classList.add("hidden");
    badge.classList.add("hidden");
    return;
  }

  wrap.classList.remove("hidden");
  const activeId = state.ytActiveQuality || variants[variants.length - 1]?.id || "";
  const activeVar = variants.find((v) => v.id === activeId);
  const activeLabel = String(activeVar?.label || activeId);
  if (readout) {
    readout.textContent = activeLabel.match(/\b\d{3,4}p(?:\d{2})?\b/i)?.[0] ||
      (activeVar?.height ? `${activeVar.height}p` : activeLabel);
  }
  const autoSuffix = activeId
    ? _ytTr("yt.qualityAutoNamed", "자동 · {label}", { label: activeLabel })
    : _ytTr("yt.qualityAutoBest", "자동 · 최적");
  const isHdActive = Number(activeVar?.height || 0) >= 720;

  const desiredKeys = ["auto", ...variants.map((v) => v.id)];
  const currentKeys = Array.from(select.options).map((o) => o.value);
  const needsRebuild =
    desiredKeys.length !== currentKeys.length ||
    desiredKeys.some((k, idx) => currentKeys[idx] !== k);

  if (needsRebuild) {
    select.innerHTML = "";
    const autoOpt = document.createElement("option");
    autoOpt.value = "auto";
    autoOpt.textContent = autoSuffix;
    select.appendChild(autoOpt);

    variants.forEach((v) => {
      const opt = document.createElement("option");
      opt.value = v.id;
      const hdTag = v.height >= 2160 ? " · 4K" : v.height >= 1440 ? " · QHD" : v.height >= 1080 ? " · FHD" : v.height >= 720 ? " · HD" : "";
      opt.textContent = `${v.label || v.id}${hdTag}`;
      select.appendChild(opt);
    });
  } else if (select.options.length > 0) {
    select.options[0].textContent = autoSuffix;
  }

  if (state.ytQualityPref === "auto") {
    select.value = "auto";
  } else if (variants.some((v) => v.id === state.ytQualityPref)) {
    select.value = state.ytQualityPref;
  } else if (activeId) {
    select.value = activeId;
  } else {
    select.value = "auto";
  }

  wrap.classList.toggle("is-hd", isHdActive && !switchingLabel);
  wrap.classList.toggle("is-switching", Boolean(switchingLabel));
  if (switchingLabel) {
    const switchingText = _ytTr("yt.qualitySwitching", "{label} 전환 중", { label: switchingLabel });
    select.title = switchingText;
    select.setAttribute("aria-description", switchingText);
    badge.textContent = switchingText;
    badge.classList.remove("hidden", "is-hd");
    badge.classList.add("is-switching");
  } else {
    select.title = "";
    select.removeAttribute("aria-description");
    badge.classList.add("hidden");
    badge.classList.remove("is-switching", "is-hd");
  }
  if (typeof syncLiveMediaMetaBar === "function") {
    syncLiveMediaMetaBar();
  }
}

async function preparePairedAudioForVariant(targetVariant) {
  const pairedAudio = el("livePairedAudio");
  const video = el("liveVideo");
  const needPaired = Boolean(!targetVariant.has_audio || state.ytDubbedMismatch);
  if (!pairedAudio || !needPaired || !state.ytAudioPreviewUrl) {
    state.livePairedAudioActive = false;
    if (pairedAudio && !needPaired && pairedAudio.hasAttribute("src")) {
      pairedAudio.pause();
      pairedAudio.removeAttribute("src");
      pairedAudio.load();
    }
    syncVideoInternalAudioRouting();
    return;
  }

  state.livePairedAudioActive = true;
  if (pairedAudio.getAttribute("src") !== state.ytAudioPreviewUrl) {
    pairedAudio.src = state.ytAudioPreviewUrl;
    pairedAudio.load();
  }
  pairedAudio.playbackRate = video.playbackRate || 1.0;
  pairedAudio.volume = video.volume;
  pairedAudio.muted = video.muted;
  syncVideoInternalAudioRouting();

  if (pairedAudio.readyState < 2) {
    await new Promise((resolve) => {
      const done = () => {
        clearTimeout(timer);
        pairedAudio.removeEventListener("canplay", done);
        pairedAudio.removeEventListener("loadeddata", done);
        pairedAudio.removeEventListener("error", done);
        resolve();
      };
      const timer = setTimeout(done, 4500);
      pairedAudio.addEventListener("canplay", done, { once: true });
      pairedAudio.addEventListener("loadeddata", done, { once: true });
      pairedAudio.addEventListener("error", done, { once: true });
    });
  }
}

async function switchYouTubeQuality(targetId, { reason = "manual", force = false } = {}) {
  const video = el("liveVideo");
  if (state.ytHlsInstance && video && state.liveVideoPath && isYouTubeUrl(state.liveVideoPath)) {
    const hls = state.ytHlsInstance;
    if (targetId === "auto") {
      hls.currentLevel = -1;
      hls.loadLevel = -1;
      syncYouTubeQualityUI();
      return true;
    }
    const lvlIdx = findHlsLevelIndexForQuality(hls, targetId);
    if (lvlIdx >= 0) {
      hls.currentLevel = lvlIdx;
      const lvl = (hls.levels || [])[lvlIdx];
      const nextLabel = Number(lvl?.height || 0) > 0 ? `${lvl.height}p` : targetId;
      state.ytActiveQuality = nextLabel;
      state.ytQualitySwitching = false;
      syncYouTubeQualityUI();
      if (reason === "manual") {
        showToast(_ytTr("mod.ytQualityTitle", "유튜브 화질: {label}", { label: nextLabel }), _ytTr("mod.ytQualityBody", "HLS 적응형 버퍼를 즉시 전환했습니다."));
      }
      return true;
    }
  }
  const variants = Array.isArray(state.ytQualities) ? state.ytQualities : [];
  if (!video || !state.liveVideoPath || !isYouTubeUrl(state.liveVideoPath) || !variants.length) {
    return false;
  }
  const targetVariant = variants.find((v) => v.id === targetId);
  if (!targetVariant) return false;
  if (!force && targetVariant.id === state.ytActiveQuality && !state.ytQualitySwitching) {
    return false;
  }
  if (!state.ytStreamBaseUrl) return false;

  cleanupYouTubeStandby();
  const token = ++state.ytSwitchToken;
  state.ytQualitySwitching = true;
  syncYouTubeQualityUI(targetVariant.label || targetVariant.id);

  const sep = state.ytStreamBaseUrl.includes("?") ? "&" : "?";
  const targetUrl = `${state.ytStreamBaseUrl}${sep}quality=${encodeURIComponent(targetVariant.id)}`;

  // 숨겨진 standby <video>로 대상 화질 스트림 프리버퍼 및 재생 가능 여부를 사전 검증
  const standby = document.createElement("video");
  standby.muted = true;
  standby.playsInline = true;
  standby.preload = "auto";
  standby.src = targetUrl;
  state.ytStandbyVideo = standby;

  const standbyOk = await new Promise((resolve) => {
    let settled = false;
    const finish = (ok) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      standby.removeEventListener("loadedmetadata", onMeta);
      standby.removeEventListener("canplay", onCanPlay);
      standby.removeEventListener("canplaythrough", onCanPlay);
      standby.removeEventListener("error", onErr);
      resolve(ok);
    };
    const onMeta = () => {
      if (token !== state.ytSwitchToken) return finish(false);
      const pos = Math.max(0, Number(video.currentTime || 0));
      if (pos > 0.4 && Number.isFinite(standby.duration || Infinity)) {
        try {
          standby.currentTime = pos + (video.paused ? 0 : 0.25);
        } catch {
          // 탐색 미지원 시 현재 위치에서 버퍼 확인
        }
      }
      if (standby.readyState >= 3) finish(true);
    };
    const onCanPlay = () => {
      if (token !== state.ytSwitchToken) return finish(false);
      finish(true);
    };
    const onErr = () => finish(false);
    const timeoutMs = reason === "manual" ? 12000 : 8500;
    const timer = setTimeout(() => finish(standby.readyState >= 2), timeoutMs);
    standby.addEventListener("loadedmetadata", onMeta);
    standby.addEventListener("canplay", onCanPlay);
    standby.addEventListener("canplaythrough", onCanPlay);
    standby.addEventListener("error", onErr);
    standby.load();
  });

  cleanupYouTubeStandby();
  if (token !== state.ytSwitchToken) return false;

  if (!standbyOk) {
    state.ytQualitySwitching = false;
    state.ytLastSwitchAt = performance.now();
    syncYouTubeQualityUI();
    if (reason === "manual") {
      showToast(
        _ytTr("mod.ytQualityFailTitle", "화질 전환 실패"),
        _ytTr("mod.ytQualityFailBody", "{label} 스트림을 바로 불러오지 못했습니다. 기존 화질을 유지합니다.", { label: targetVariant.label || targetVariant.id }),
        true
      );
    }
    return false;
  }

  await preparePairedAudioForVariant(targetVariant);
  if (token !== state.ytSwitchToken) return false;

  const resumePos = Math.max(0, Number(video.currentTime || 0));
  let wasPlaying = !video.paused && !video.ended;
  let internalSwapPause = false;
  const onUserPauseDuringSwitch = () => {
    if (!internalSwapPause && token === state.ytSwitchToken) {
      wasPlaying = false;
    }
  };
  video.addEventListener("pause", onUserPauseDuringSwitch);
  const rate = Number(video.playbackRate || 1.0);
  const wasMuted = Boolean(video.muted);
  const wasVolume = Number(video.volume ?? 1.0);

  // 전환 순간 검은 화면/재탐색 깜빡임을 방지하는 동일 프레임 브리지 캡처
  captureSwapSnapshot(video);

  const swapReady = new Promise((resolve) => {
    let done = false;
    const finishSwap = () => {
      if (done) return;
      done = true;
      clearTimeout(swapTimer);
      video.removeEventListener("loadedmetadata", onLoadedMeta);
      video.removeEventListener("seeked", onSeeked);
      video.removeEventListener("canplay", onCanPlayLive);
      resolve();
    };
    const onLoadedMeta = () => {
      video.playbackRate = rate;
      video.muted = wasMuted;
      video.volume = wasVolume;
      syncVideoInternalAudioRouting();
      if (resumePos > 0.25) {
        try {
          state.ytLastSeekAt = performance.now();
          video.currentTime = resumePos;
        } catch {
          finishSwap();
        }
      } else {
        finishSwap();
      }
    };
    const onSeeked = () => finishSwap();
    const onCanPlayLive = () => {
      if (resumePos <= 0.25 || Math.abs((video.currentTime || 0) - resumePos) < 1.2) {
        finishSwap();
      }
    };
    const swapTimer = setTimeout(finishSwap, 4500);
    video.addEventListener("loadedmetadata", onLoadedMeta, { once: true });
    video.addEventListener("seeked", onSeeked);
    video.addEventListener("canplay", onCanPlayLive);
  });

  state.ytLastSeekAt = performance.now();
  internalSwapPause = true;
  try {
    video.src = targetUrl;
    video.load();
  } finally {
    internalSwapPause = false;
  }
  await swapReady;
  video.removeEventListener("pause", onUserPauseDuringSwitch);
  if (token !== state.ytSwitchToken) {
    clearSwapSnapshot(true);
    return false;
  }

  state.ytActiveQuality = targetVariant.id;
  state.ytQualitySwitching = false;
  state.ytLastSwitchAt = performance.now();
  state.ytWaitingTimestamps = [];
  syncVideoInternalAudioRouting();
  syncPairedAudioNow(wasPlaying, true);
  if (wasPlaying) {
    video.play().catch(() => {});
  } else {
    video.pause();
  }
  const revealSwappedFrame = () => {
    clearSwapSnapshot(false);
  };
  if (typeof video.requestVideoFrameCallback === "function") {
    video.requestVideoFrameCallback(revealSwappedFrame);
  } else {
    setTimeout(revealSwappedFrame, 90);
  }
  syncYouTubeQualityUI();

  if (reason === "upgrade" || reason === "manual") {
    showToast(
      reason === "upgrade" ? _ytTr("mod.ytQualityUpTitle", "자동 고화질 전환") : _ytTr("mod.ytQualityDoneTitle", "화질 변경 완료"),
      _ytTr("mod.ytQualityDoneBody", "{label} 화질로 전환되었습니다.", { label: targetVariant.label || targetVariant.id })
    );
  }
  return true;
}

async function refreshYouTubeStreamStats() {
  if (!state.liveVideoPath || !isYouTubeUrl(state.liveVideoPath)) return null;
  const now = performance.now();
  if (now - state.ytStatsFetchAt < 2200) return state.ytMeasuredKbps;
  state.ytStatsFetchAt = now;
  try {
    const q = encodeURIComponent(state.ytActiveQuality || "auto");
    const u = encodeURIComponent(state.liveVideoPath);
    const res = await fetch(`/api/media/youtube-stream-stats?url=${u}&quality=${q}`);
    if (!res.ok) return state.ytMeasuredKbps;
    const data = await res.json();
    const kbps = Number(data?.measured_kbps || 0);
    if (kbps > 0) state.ytMeasuredKbps = kbps;
    return state.ytMeasuredKbps;
  } catch {
    return state.ytMeasuredKbps;
  }
}

async function evaluateAdaptiveYouTubeQuality() {
  if (state.ytHlsInstance || state.liveHandoffPreload) return;
  if (state.ytQualityPref !== "auto" || state.ytQualitySwitching) return;
  const video = el("liveVideo");
  const variants = Array.isArray(state.ytQualities) ? state.ytQualities : [];
  if (!video || !state.liveVideoPath || !isYouTubeUrl(state.liveVideoPath) || variants.length < 2) {
    return;
  }
  if (video.paused || video.ended || video.readyState < 3) return;

  const now = performance.now();
  if (now - state.ytVideoLoadedAt < 7500) return;
  if (now - state.ytLastSwitchAt < 10000) return;

  const curIdx = variants.findIndex((v) => v.id === state.ytActiveQuality);
  if (curIdx < 0) return;
  const curVar = variants[curIdx];

  // 최근 12초 내 2회 이상 버퍼링 발생 시 자동 1단계 하향 보호 + 핑퐁 방지 상한 설정
  state.ytWaitingTimestamps = state.ytWaitingTimestamps.filter((ts) => now - ts < 12000);
  if (state.ytWaitingTimestamps.length >= 2 && curIdx < variants.length - 1) {
    const lowerVar = variants[curIdx + 1];
    if (lowerVar) {
      state.ytDowngradedAt = now;
      const lowerH = Number(lowerVar.height || 0);
      if (lowerH > 0) {
        state.ytAutoCapHeight = state.ytAutoCapHeight
          ? Math.min(state.ytAutoCapHeight, lowerH)
          : lowerH;
      }
      switchYouTubeQuality(lowerVar.id, { reason: "downgrade" });
      return;
    }
  }

  // 데이터 절약 모드이거나 최근 15초 내 스톨이 있었으면 승격 보류
  const conn = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
  if (conn?.saveData) return;
  if (state.ytWaitingTimestamps.length > 0) return;
  // 하향 전환 직후 30초 동안은 성급한 재승격(요요 현상) 방지
  if (state.ytDowngradedAt > 0 && now - state.ytDowngradedAt < 30000) return;
  if (state.ytDowngradedAt > 0 && now - state.ytDowngradedAt >= 90000) {
    state.ytAutoCapHeight = null;
  }

  const bufAhead = getVideoForwardBufferSec(video);
  const measuredKbps = await refreshYouTubeStreamStats();
  const downlinkMbps = typeof conn?.downlink === "number" && conn.downlink > 0 ? conn.downlink : null;
  const effectiveKbps = measuredKbps && measuredKbps > 0
    ? measuredKbps
    : downlinkMbps !== null
      ? downlinkMbps * 1000
      : null;

  // 스트리밍 버퍼 여유(>= 7.5초) 확인
  if (bufAhead < 7.5) return;

  // 자동 모드 상한은 기본 1080p(높은 여유 + 실측 대역폭 16Mbps+면 1440p까지, 4K는 수동 선택)
  let autoMaxHeight = bufAhead >= 14.0 && effectiveKbps !== null && effectiveKbps >= 16000 ? 1440 : 1080;
  if (state.ytAutoCapHeight) {
    autoMaxHeight = Math.min(autoMaxHeight, state.ytAutoCapHeight);
  }
  const upgradeCandidates = variants.filter(
    (v) =>
      Number(v.height || 0) > Number(curVar.height || 0) &&
      Number(v.height || 0) <= autoMaxHeight
  );
  if (!upgradeCandidates.length) return;

  // 한 단계씩 상승하되 720p 이상 직행 여유가 충분하면 720p 우선 선택
  upgradeCandidates.sort((a, b) => Number(a.height || 0) - Number(b.height || 0));
  let nextVar = upgradeCandidates[0];
  if (
    Number(curVar.height || 0) <= 480 &&
    bufAhead >= 9.0 &&
    (effectiveKbps === null || effectiveKbps >= 6000)
  ) {
    const hd720 = upgradeCandidates.find((v) => Number(v.height || 0) === 720);
    if (hd720) nextVar = hd720;
  }

  // 목표 화질 비트레이트 대비 서버 실측 처리량 여유(1.55배 이상) 검증
  const targetKbps = Number(nextVar.tbr || 0);
  if (effectiveKbps !== null && targetKbps > 0 && effectiveKbps < targetKbps * 1.55) {
    return;
  }

  switchYouTubeQuality(nextVar.id, { reason: "upgrade" });
}

function setupYouTubeQualityForMedia(videoPath, mediaMeta) {
  stopYouTubeAdaptiveMonitor();
  state.ytWaitingTimestamps = [];
  state.ytDowngradedAt = 0;
  state.ytAutoCapHeight = null;
  state.ytMeasuredKbps = null;
  state.ytStatsFetchAt = 0;
  state.ytVideoLoadedAt = performance.now();
  state.ytLastSwitchAt = state.ytVideoLoadedAt;

  if (!isYouTubeUrl(videoPath) || !mediaMeta || !Array.isArray(mediaMeta.qualities) || !mediaMeta.qualities.length) {
    state.ytQualities = [];
    state.ytActiveQuality = "";
    state.ytStreamBaseUrl = "";
    state.ytAudioPreviewUrl = mediaMeta?.audio_preview_url || "";
    state.ytDubbedMismatch = false;
    syncYouTubeQualityUI();
    return;
  }

  state.ytQualities = mediaMeta.qualities;
  state.ytActiveQuality = mediaMeta.active_quality || mediaMeta.default_quality || mediaMeta.qualities[0]?.id || "";
  state.ytStreamBaseUrl =
    mediaMeta.stream_base_url || `/api/media/youtube-stream?url=${encodeURIComponent(mediaMeta.webpage_url || videoPath)}`;
  state.ytAudioPreviewUrl = mediaMeta.audio_preview_url || "";
  const activeVar = mediaMeta.qualities.find((v) => v.id === state.ytActiveQuality);
  state.ytDubbedMismatch = Boolean(mediaMeta.paired_audio && activeVar?.has_audio);
  syncYouTubeQualityUI();

  if (mediaMeta.qualities.length > 1) {
    state.ytMonitorTimer = setInterval(evaluateAdaptiveYouTubeQuality, 2500);
  }
}

function attachPairedAudioMeta(video, pairedAudio, mediaMeta) {
  if (!pairedAudio) {
    state.livePairedAudioActive = false;
    syncVideoInternalAudioRouting();
    return;
  }
  pairedAudio.pause();
  if (mediaMeta?.paired_audio && mediaMeta?.audio_preview_url) {
    state.livePairedAudioActive = true;
    if (pairedAudio.getAttribute("src") !== mediaMeta.audio_preview_url) {
      pairedAudio.src = mediaMeta.audio_preview_url;
      pairedAudio.load();
    }
    pairedAudio.playbackRate = video.playbackRate || 1.0;
    pairedAudio.volume = video.volume;
    pairedAudio.muted = video.muted;
  } else {
    state.livePairedAudioActive = false;
    if (pairedAudio.hasAttribute("src")) {
      pairedAudio.removeAttribute("src");
      pairedAudio.load();
    }
  }
  syncVideoInternalAudioRouting();
}
