const state = {
  mode: "player",
  presets: {},
  recommendedPresetByLang: {
    ja: "accurate_v3",
    en: "english_fast",
    zh: "accurate_v3",
    ko: "accurate_v3",
    auto: "accurate_v3",
  },
  sampleVideoPath: "",
  localLlmModel: "unsloth/gemma-3-12b-it-GGUF",
  defaultLocalLlmModel: "unsloth/gemma-3-12b-it-GGUF",
  liveModelDirty: false,
  // Phase 1 일괄 생성 & 큐 상태
  currentJobId: null,
  eventSource: null,
  segments: [],
  activeVideoPath: "",
  activeSegIndex: null,
  batchQueueId: null,
  batchQueueEventSource: null,
  batchQueueItems: [],
  batchQueueRunning: false,
  batchQueueLocked: false,
  // Phase 2 실시간 플레이어 상태
  liveSessionId: null,
  liveExportSessionId: null,
  liveCompleted: false,
  liveStarting: false,
  liveEventSource: null,
  liveVideoPath: "",
  liveSegments: [],
  liveIntervals: [],
  liveActiveChunk: null,
  liveDurationSec: 0,
  liveBufferMode: "lookahead_3m",
  liveLookaheadSec: 180,
  liveActiveSegIndex: null,
  liveHeartbeatTimer: null,
  liveSeekDebounceTimer: null,
  liveWorkActive: false,
  liveWorkPhase: "idle",
  liveWorkPercent: 0,
  liveWorkChunkPercent: 0,
  liveWorkMessage: "",
  liveWorkStartedAt: 0,
  liveWorkTimer: null,
  livePendingEdits: new Map(),
  liveSaveDebounceTimer: null,
  liveSavingEdits: false,
  liveHasSavedState: false,
  liveUndoStack: [],
  // 모델 저장소 / 용량 관리 상태
  modelsData: null,
  modelPollTimer: null,
  recentServerItems: [],
  liveSearchQuery: "",
  liveLastCommittedInput: "",
  abLoop: { a: null, b: null },
  ytQualities: [],
  ytActiveQuality: "",
  ytQualityPref: "auto",
  ytStreamBaseUrl: "",
  ytAudioPreviewUrl: "",
  ytDubbedMismatch: false,
  ytQualitySwitching: false,
  ytSwitchToken: 0,
  ytWaitingTimestamps: [],
  ytLastSwitchAt: 0,
  ytLastSeekAt: 0,
  ytVideoLoadedAt: 0,
  ytDowngradedAt: 0,
  ytAutoCapHeight: null,
  ytMeasuredKbps: null,
  ytStatsFetchAt: 0,
  ytMonitorTimer: null,
  ytStandbyVideo: null,
  ytSnapshotTimer: null,
  ytHlsUrl: "",
  ytHlsInstance: null,
  ytHlsSourceUrl: "",
  ytHlsFatalRecovered: false,
  liveChapters: [],
  liveYoutubeSubtitleInfo: null,
  livePlaylist: [],
  livePlaylistIndex: -1,
  liveNextUpTimer: null,
  liveSubtitleOffsetSec: 0,
  liveMediaTitle: "",
  liveTtsAutoPausedForKorean: false,
  liveTtsManualKoreanOverride: false,
  playerWideMode: false,
  shadowing: {
    autoPause: false,
    repeatCount: 1,
    trackedSegIndex: null,
    playedCount: 1,
    pausedForSegIndex: null,
    seekGuardUntil: 0,
  },
};

const el = (id) => document.getElementById(id);
let liveSummaryCtrl = null;
let batchSummaryCtrl = null;

const PLAYER_WIDE_MODE_STORAGE_KEY = "substream.playerWideMode.v1";

function loadPlayerWideMode() {
  try {
    return window.localStorage.getItem(PLAYER_WIDE_MODE_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function syncWideModeSubtitleScale() {
  const overlay = el("liveSubtitleOverlay");
  const stage = el("liveVideoStage");
  if (!overlay) return;
  if (!state.playerWideMode || !stage) {
    overlay.style.setProperty("--wide-sub-scale", "1");
    return;
  }

  const stageRect = stage.getBoundingClientRect();
  if (!stageRect.width || !stageRect.height) {
    overlay.style.setProperty("--wide-sub-scale", "1");
    return;
  }

  // 기본 보기(사이드바 420px + 간격 10px) 대비 실제 영상 프레임 확대 비율 산출
  const grid = el("playerGrid");
  const gridRect = grid?.getBoundingClientRect();
  const baseStageW = state.normalStageSize?.width
    ? state.normalStageSize.width
    : window.innerWidth <= 1120
      ? stageRect.width
      : Math.max(320, (gridRect?.width || stageRect.width) - 430);
  const baseStageH = state.normalStageSize?.height
    ? state.normalStageSize.height
    : baseStageW / (16 / 9);

  const videoEl = el("liveVideo");
  const aspect =
    videoEl && videoEl.videoWidth > 0 && videoEl.videoHeight > 0
      ? videoEl.videoWidth / videoEl.videoHeight
      : 16 / 9;

  const baseRenderW = Math.min(baseStageW, baseStageH * aspect);
  const wideRenderW = Math.min(stageRect.width, stageRect.height * aspect);
  const ratio = baseRenderW > 0 ? wideRenderW / baseRenderW : 1;
  const clamped = Math.max(1, Math.min(2.0, Number(ratio.toFixed(3)) || 1));
  overlay.style.setProperty("--wide-sub-scale", String(clamped));
}

function setPlayerWideMode(enabled, { persist = true, focusScroll = true } = {}) {
  const isWide = Boolean(enabled);
  const stage = el("liveVideoStage");
  if (!state.playerWideMode && isWide && stage) {
    const r = stage.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) {
      state.normalStageSize = { width: r.width, height: r.height };
    }
  }
  state.playerWideMode = isWide;

  const grid = el("playerGrid");
  if (grid) grid.classList.toggle("is-wide-mode", isWide);

  const wideLabel = isWide
    ? "기본 보기 · 자막 사이드바 열기 (단축키 T)"
    : "와이드 모드 · 자막 사이드바 닫기 (단축키 T)";

  const hudWideBtn = el("liveHudWideBtn");
  if (hudWideBtn) {
    hudWideBtn.classList.toggle("is-active", isWide);
    hudWideBtn.setAttribute("aria-pressed", isWide ? "true" : "false");
    hudWideBtn.querySelector(".ico-wide-enter")?.classList.toggle("hidden", isWide);
    hudWideBtn.querySelector(".ico-wide-exit")?.classList.toggle("hidden", !isWide);
    hudWideBtn.title = wideLabel;
    hudWideBtn.setAttribute("aria-label", wideLabel);
  }

  window.requestAnimationFrame(() => {
    syncWideModeSubtitleScale();
  });

  if (persist) {
    try {
      window.localStorage.setItem(PLAYER_WIDE_MODE_STORAGE_KEY, isWide ? "1" : "0");
    } catch {
      // storage 비활성 환경 무시
    }
  }

  if (!isWide && focusScroll && state.liveActiveSegIndex !== null && isLiveAutoScrollReady()) {
    window.requestAnimationFrame(() => {
      const wrap = el("liveTranscriptWrap");
      const curr = wrap?.querySelector(`.transcript-card[data-index="${state.liveActiveSegIndex}"]`);
      if (wrap && curr) scrollLiveCardToCenter(wrap, curr);
    });
  }
}

window.addEventListener("resize", () => {
  if (!state.playerWideMode) {
    const stage = el("liveVideoStage");
    const r = stage?.getBoundingClientRect();
    if (r && r.width > 0 && r.height > 0) {
      state.normalStageSize = { width: r.width, height: r.height };
    }
  }
  syncWideModeSubtitleScale();
});
el("liveVideo")?.addEventListener("loadedmetadata", syncWideModeSubtitleScale);

function togglePlayerWideMode() {
  setPlayerWideMode(!state.playerWideMode, { persist: true, focusScroll: true });
}

const YOUTUBE_QUALITY_STORAGE_KEY = "substream.youtubeQualityPref.v1";

function loadYouTubeQualityPref() {
  try {
    const val = String(window.localStorage.getItem(YOUTUBE_QUALITY_STORAGE_KEY) || "auto").trim();
    return val || "auto";
  } catch {
    return "auto";
  }
}

function saveYouTubeQualityPref(val) {
  const clean = String(val || "auto").trim() || "auto";
  state.ytQualityPref = clean;
  try {
    window.localStorage.setItem(YOUTUBE_QUALITY_STORAGE_KEY, clean);
  } catch {
    // storage 비활성 환경 무시
  }
}

state.ytQualityPref = loadYouTubeQualityPref();

const audioLaunch = window.SubstreamPlayerAudio.readLaunch(window.location.href);
window.history.replaceState(window.history.state, "", audioLaunch.cleanUrl);

function formatSec(sec) {
  const s = Math.max(0, Number(sec) || 0);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rem = (s % 60).toFixed(1).padStart(4, "0");
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${rem}`;
}

function formatClock(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  if (h > 0) {
    return `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  }
  return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

function formatBufferedSpan(sec) {
  const total = Math.max(0, Math.round(Number(sec) || 0));
  if (total < 180) return `+${total}초 확보`;
  const totalMin = Math.round(total / 60);
  const hours = Math.floor(totalMin / 60);
  const mins = totalMin % 60;
  if (hours > 0 && mins > 0) return `+${hours}시간 ${mins}분 확보`;
  if (hours > 0) return `+${hours}시간 확보`;
  return `+${mins}분 확보`;
}

function formatLiveStatusLabel(rawStatus) {
  const key = String(rawStatus || "").trim().toLowerCase();
  const map = {
    idle: "대기 중",
    loading: "준비 중",
    streaming: "스트리밍",
    seeking: "구간 이동",
    paused_lookahead: "버퍼 완료",
    completed: "자막 완성",
    stopped: "중단됨",
    cancelled: "중단됨",
    failed: "오류",
  };
  return map[key] || rawStatus || "대기 중";
}

function setLiveStatusBadge(rawStatus) {
  const label = formatLiveStatusLabel(rawStatus);
  const textEl = el("liveStatusText");
  if (textEl) {
    textEl.textContent = label;
  } else if (el("liveStatusPill")) {
    el("liveStatusPill").textContent = label;
  }
  const wrapEl = el("liveWorkProgressWrap");
  if (wrapEl) {
    wrapEl.classList.toggle("is-completed", String(rawStatus || "").trim().toLowerCase() === "completed");
  }
}

function setBufferedAheadLabel(sec) {
  const rounded = Math.max(0, Math.round(Number(sec) || 0));
  const textEl = el("liveBufferedPillText");
  const pillEl = el("liveBufferedPill");
  const label = formatBufferedSpan(rounded);
  if (textEl) {
    textEl.textContent = label;
  } else if (pillEl) {
    pillEl.textContent = label;
  }
  if (pillEl) {
    pillEl.title = `현재 재생 위치 기준 +${rounded.toLocaleString()}초 확보`;
  }
}

function showToast(title, body = "", isError = false) {
  const container = el("toastContainer");
  if (!container) return;
  const card = document.createElement("div");
  card.className = `toast-card${isError ? " is-error" : ""}`;
  card.innerHTML = `<div class="toast-title"></div>${body ? '<div class="toast-body"></div>' : ""}`;
  card.querySelector(".toast-title").textContent = title;
  if (body) {
    card.querySelector(".toast-body").textContent = body;
  }
  container.appendChild(card);
  setTimeout(() => {
    card.style.opacity = "0";
    card.style.transition = "opacity 0.25s ease";
    setTimeout(() => card.remove(), 260);
  }, 3800);
}

let activeAppDialogCleanup = null;

/**
 * 크롬 기본 alert/confirm 팝업을 대체하는 공용 인앱 미니 모달 다이얼로그.
 */
function showAppDialog({
  title = "안내",
  message = "",
  mode = "alert",
  confirmText = "확인",
  cancelText = "취소",
  tone = "primary",
} = {}) {
  const modal = el("appDialogModal");
  const titleEl = el("appDialogTitle");
  const msgEl = el("appDialogMessage");
  const confirmBtn = el("appDialogConfirmBtn");
  const cancelBtn = el("appDialogCancelBtn");
  const closeBtn = el("appDialogCloseBtn");
  if (!modal || !confirmBtn) {
    return Promise.resolve(mode === "alert");
  }

  if (typeof activeAppDialogCleanup === "function") {
    activeAppDialogCleanup(false);
  }

  const isConfirm = mode === "confirm";
  if (titleEl) titleEl.textContent = title || (isConfirm ? "확인" : "안내");
  if (msgEl) msgEl.textContent = String(message || "");
  confirmBtn.textContent = confirmText || "확인";
  confirmBtn.className = `btn btn-sm ${tone === "danger" ? "btn-danger-solid" : "btn-primary"}`;
  if (cancelBtn) {
    cancelBtn.textContent = cancelText || "취소";
    cancelBtn.classList.toggle("hidden", !isConfirm);
  }

  modal.classList.remove("hidden");

  return new Promise((resolve) => {
    const prevFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    let settled = false;

    const finish = (result) => {
      if (settled) return;
      settled = true;
      modal.classList.add("hidden");
      confirmBtn.removeEventListener("click", onConfirm);
      cancelBtn?.removeEventListener("click", onCancel);
      closeBtn?.removeEventListener("click", onCancel);
      modal.removeEventListener("click", onBackdrop);
      document.removeEventListener("keydown", onKeyDown, true);
      if (activeAppDialogCleanup === finish) activeAppDialogCleanup = null;
      if (prevFocus && typeof prevFocus.focus === "function") {
        prevFocus.focus();
      }
      resolve(Boolean(result));
    };

    const onConfirm = () => finish(true);
    const onCancel = () => finish(isConfirm ? false : true);
    const onBackdrop = (e) => {
      if (e.target === modal) onCancel();
    };
    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        onCancel();
      }
    };

    activeAppDialogCleanup = finish;
    confirmBtn.addEventListener("click", onConfirm);
    cancelBtn?.addEventListener("click", onCancel);
    closeBtn?.addEventListener("click", onCancel);
    modal.addEventListener("click", onBackdrop);
    document.addEventListener("keydown", onKeyDown, true);

    requestAnimationFrame(() => {
      if (isConfirm && tone === "danger" && cancelBtn) {
        cancelBtn.focus();
      } else {
        confirmBtn.focus();
      }
    });
  });
}

function showAppConfirm(message, opts = {}) {
  return showAppDialog({
    title: opts.title || "작업 확인",
    message,
    mode: "confirm",
    confirmText: opts.confirmText || "확인",
    cancelText: opts.cancelText || "취소",
    tone: opts.tone || "primary",
  });
}

function showAppAlert(message, opts = {}) {
  return showAppDialog({
    title: opts.title || "안내",
    message,
    mode: "alert",
    confirmText: opts.confirmText || "확인",
    tone: opts.tone || "primary",
  });
}

const RECENT_VIDEOS_STORAGE_KEY = "substream.recentVideos.v1";
const RECENT_TITLES_STORAGE_KEY = "substream.recentTitles.v1";
const PLAYER_AUDIO_STORAGE_KEY = "substream.playerAudio.v2";

function loadSavedPlayerAudio() {
  try {
    const raw = window.localStorage.getItem(PLAYER_AUDIO_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : null;
    if (!parsed || typeof parsed !== "object") return { muted: false, volume: 1 };
    const vol = Number(parsed.volume);
    return {
      muted: Boolean(parsed.muted),
      volume: Number.isFinite(vol) ? Math.max(0, Math.min(1, vol)) : 1,
    };
  } catch {
    return { muted: false, volume: 1 };
  }
}

function savePlayerAudio(muted, volume) {
  if (audioLaunch.development) return;
  try {
    const vol = Number.isFinite(Number(volume)) ? Math.max(0, Math.min(1, Number(volume))) : 1;
    window.localStorage.setItem(
      PLAYER_AUDIO_STORAGE_KEY,
      JSON.stringify({ muted: Boolean(muted), volume: vol })
    );
  } catch {
    // storage 비활성 환경 무시
  }
}

function isYouTubeUrl(raw) {
  const text = (raw || "").trim();
  if (!text) return false;
  return /^(?:https?:\/\/)?(?:(?:www|m|music)\.)?(?:youtube\.com\/(?:watch\?[^\s]*v=|shorts\/|live\/|embed\/|v\/)|youtu\.be\/)[A-Za-z0-9_-]{6,}/i.test(
    text
  );
}

function buildMediaPreviewSrc(videoPath, previewUrlOverride = null) {
  if (previewUrlOverride) return previewUrlOverride;
  if (isYouTubeUrl(videoPath)) {
    return `/api/media/youtube-stream?url=${encodeURIComponent(videoPath)}`;
  }
  return `/api/media/preview?path=${encodeURIComponent(videoPath)}`;
}

async function resolveYouTubeMetadata(rawUrl, qualityPref = state.ytQualityPref) {
  const params = new URLSearchParams({ url: rawUrl });
  if (qualityPref && qualityPref !== "auto") {
    params.set("quality", qualityPref);
  }
  const res = await fetch(`/api/media/youtube/resolve?${params.toString()}`);
  const data = await res.json();
  if (!res.ok) {
    throw new Error(data.detail || "유튜브 영상 주소를 불러오지 못했습니다.");
  }
  return data;
}

function loadRecentTitles() {
  try {
    const raw = window.localStorage.getItem(RECENT_TITLES_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

function recordRecentTitle(key, title) {
  if (!key || !title) return;
  try {
    const map = loadRecentTitles();
    map[key] = title;
    window.localStorage.setItem(RECENT_TITLES_STORAGE_KEY, JSON.stringify(map));
  } catch {
    // storage 비활성 환경 무시
  }
  syncPlayerPathDisplay();
}

function loadRecentVideos() {
  try {
    const raw = window.localStorage.getItem(RECENT_VIDEOS_STORAGE_KEY);
    const list = raw ? JSON.parse(raw) : [];
    return Array.isArray(list) ? list.filter((p) => typeof p === "string" && p.trim()) : [];
  } catch {
    return [];
  }
}

function recordRecentVideo(videoPath) {
  const clean = (videoPath || "").trim();
  if (!clean) return;
  try {
    const next = [clean, ...loadRecentVideos().filter((p) => p !== clean)].slice(0, 12);
    window.localStorage.setItem(RECENT_VIDEOS_STORAGE_KEY, JSON.stringify(next));
  } catch {
    // storage 비활성 환경 무시
  }
}

async function fetchServerRecentVideos(limit = 12) {
  try {
    const res = await fetch(`/api/player/recent?limit=${encodeURIComponent(limit)}`);
    if (!res.ok) return state.recentServerItems;
    const data = await res.json();
    if (Array.isArray(data.items)) {
      state.recentServerItems = data.items;
      syncPlayerPathDisplay();
    }
  } catch {
    // 오프라인/일시 오류 시 로컬 캐시만 표시
  }
  return state.recentServerItems;
}

function mergeRecentEntries(filterText = "") {
  const titlesMap = loadRecentTitles();
  const merged = [];
  const seen = new Set();

  (state.recentServerItems || []).forEach((item) => {
    const vp = String(item.video_path || "").trim();
    if (!vp || seen.has(vp)) return;
    seen.add(vp);
    const isYt = Boolean(item.is_youtube) || isYouTubeUrl(vp);
    const fallbackName = vp.split(/[\\/]/).pop() || vp;
    merged.push({
      video_path: vp,
      title: item.title || titlesMap[vp] || fallbackName,
      is_youtube: isYt,
      duration_sec: Number(item.duration_sec || 0),
      playback_sec: Number(item.playback_sec || 0),
      covered_sec: Number(item.covered_sec || 0),
      covered_pct: Number(item.covered_pct ?? item.progress_pct ?? 0),
      segment_count: Number(item.segment_count || 0),
      is_completed: Boolean(item.is_completed),
      has_server_state: true,
    });
  });

  loadRecentVideos().forEach((vp) => {
    const clean = vp.trim();
    if (!clean || seen.has(clean)) return;
    seen.add(clean);
    const isYt = isYouTubeUrl(clean);
    const fallbackName = clean.split(/[\\/]/).pop() || clean;
    merged.push({
      video_path: clean,
      title: titlesMap[clean] || fallbackName,
      is_youtube: isYt,
      duration_sec: 0,
      playback_sec: 0,
      segment_count: 0,
      is_completed: false,
      has_server_state: false,
    });
  });

  const q = (filterText || "").trim().toLowerCase();
  if (!q) return merged.slice(0, 12);
  return merged
    .filter(
      (entry) =>
        entry.title.toLowerCase().includes(q) || entry.video_path.toLowerCase().includes(q)
    )
    .slice(0, 12);
}

function formatRecentSubMeta(entry) {
  const parts = [];
  if (entry.is_completed) {
    parts.push("완료");
  } else {
    const covPct = Math.round(Number(entry.covered_pct || 0));
    if (entry.has_server_state && (entry.segment_count > 0 || covPct > 0)) {
      parts.push(`미완료 ${covPct}%`);
    }
    if (entry.playback_sec > 3 && entry.duration_sec > 0) {
      parts.push(`이어보기 ${formatClock(entry.playback_sec)} / ${formatClock(entry.duration_sec)}`);
    } else if (entry.duration_sec > 0) {
      parts.push(formatClock(entry.duration_sec));
    }
  }
  if (entry.segment_count > 0) {
    parts.push(`${entry.segment_count}자막`);
  }
  if (parts.length > 0) return parts.join(" · ");
  if (entry.is_youtube) return entry.video_path;
  const dirParts = entry.video_path.split(/[\\/]/);
  dirParts.pop();
  return dirParts.join("/") || entry.video_path;
}

async function removeRecentVideoEntry(videoPath) {
  try {
    const next = loadRecentVideos().filter((p) => p !== videoPath);
    window.localStorage.setItem(RECENT_VIDEOS_STORAGE_KEY, JSON.stringify(next));
  } catch {
    // storage 비활성 환경 무시
  }
  state.recentServerItems = (state.recentServerItems || []).filter(
    (item) => item.video_path !== videoPath
  );
  try {
    await fetch(`/api/player/recent?path=${encodeURIComponent(videoPath)}`, {
      method: "DELETE",
    });
  } catch {
    // 무시
  }
}

async function clearAllRecentVideos() {
  try {
    window.localStorage.removeItem(RECENT_VIDEOS_STORAGE_KEY);
  } catch {
    // storage 비활성 환경 무시
  }
  state.recentServerItems = [];
  try {
    await fetch("/api/player/recent?clear_all=true", { method: "DELETE" });
  } catch {
    // 무시
  }
}

function renderRecentVideosMenu(filterText = "") {
  const menu = el("recentVideosMenu");
  if (!menu) return;
  const items = mergeRecentEntries(filterText);
  menu.innerHTML = "";

  const header = document.createElement("div");
  header.className = "recent-videos-header";
  header.innerHTML = `
    <span class="recent-videos-heading">최근 재생 목록</span>
    <span class="recent-header-actions">
      <button type="button" class="recent-manage-btn" title="저장된 모든 영상 목록·삭제 관리 팝업 열기">전체 관리</button>
      <button type="button" class="recent-clear-btn">기록 지우기</button>
    </span>
  `;
  const manageBtn = header.querySelector(".recent-manage-btn");
  manageBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    closeRecentVideosMenu();
    openSavedVideosModal();
  });
  const clearBtn = header.querySelector(".recent-clear-btn");
  clearBtn.addEventListener("click", async (e) => {
    e.stopPropagation();
    await clearAllRecentVideos();
    renderRecentVideosMenu("");
  });
  menu.appendChild(header);

  if (!items.length) {
    clearBtn.classList.add("hidden");
    const empty = document.createElement("div");
    empty.className = "recent-video-empty";
    empty.textContent = filterText
      ? "일치하는 최근 재생 기록이 없습니다."
      : "최근 재생한 영상 기록이 없습니다.";
    menu.appendChild(empty);
    return;
  }

  const currentPath = el("playerVideoPath")?.value.trim() || state.liveVideoPath || "";
  items.forEach((entry) => {
    const row = document.createElement("div");
    row.className = "recent-video-row";
    if (currentPath && entry.video_path === currentPath) {
      row.classList.add("is-active");
    }

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "recent-video-item";
    btn.title = entry.video_path;
    btn.innerHTML = `
      <span class="recent-video-main">
        <span class="recent-badge ${entry.is_youtube ? "is-youtube" : ""}">${
      entry.is_youtube ? "YouTube" : "로컬"
    }</span>
        <span class="recent-video-name"></span>
      </span>
      <span class="recent-video-dir"></span>
    `;
    btn.querySelector(".recent-video-name").textContent = entry.title;
    btn.querySelector(".recent-video-dir").textContent = formatRecentSubMeta(entry);
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      closeRecentVideosMenu();
      loadAndStartLiveVideo(entry.video_path);
    });

    const rerunBtn = document.createElement("button");
    rerunBtn.type = "button";
    rerunBtn.className = "recent-item-rerun";
    rerunBtn.title = "설정 바꿔 다시 작업";
    rerunBtn.setAttribute("aria-label", "설정 바꿔 다시 작업");
    rerunBtn.textContent = "↻";
    rerunBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      closeRecentVideosMenu();
      openReprocessModal(entry.video_path, { title: entry.title });
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "recent-item-del";
    delBtn.title = "목록에서 제거";
    delBtn.setAttribute("aria-label", "목록에서 제거");
    delBtn.textContent = "×";
    delBtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await removeRecentVideoEntry(entry.video_path);
      renderRecentVideosMenu(filterText);
    });

    row.appendChild(btn);
    row.appendChild(rerunBtn);
    row.appendChild(delBtn);
    menu.appendChild(row);
  });
}

function closeRecentVideosMenu() {
  const menu = el("recentVideosMenu");
  if (menu) menu.classList.add("hidden");
}

function openRecentVideosMenu({ filterText = "", refresh = true } = {}) {
  const menu = el("recentVideosMenu");
  if (!menu) return;
  renderRecentVideosMenu(filterText);
  menu.classList.remove("hidden");
  if (refresh) {
    fetchServerRecentVideos().then(() => {
      if (!menu.classList.contains("hidden")) {
        renderRecentVideosMenu(filterText);
      }
    });
  }
}

let _uiMeasureCanvasCtx = null;
function _measureUiTextWidth(text, font = "600 12.5px Inter, Pretendard, 'Segoe UI', sans-serif") {
  const clean = String(text || "");
  if (!clean) return 0;
  try {
    if (!_uiMeasureCanvasCtx && typeof document !== "undefined") {
      const canvas = document.createElement("canvas");
      _uiMeasureCanvasCtx = canvas.getContext("2d");
    }
    if (_uiMeasureCanvasCtx) {
      _uiMeasureCanvasCtx.font = font;
      return _uiMeasureCanvasCtx.measureText(clean).width;
    }
  } catch {
    // headless 환경 폴백
  }
  return clean.length * 8;
}

function resolvePlayerPathDisplayInfo(rawPath) {
  const clean = String(rawPath || "").trim();
  if (!clean) return null;
  const isYt = isYouTubeUrl(clean);
  const recentItem = (state.recentServerItems || []).find(
    (it) => String(it.video_path || "").trim() === clean
  );
  const titlesMap = loadRecentTitles();
  const cachedTitle =
    (state.liveVideoPath === clean && state.liveMediaTitle && state.liveMediaTitle !== clean
      ? state.liveMediaTitle
      : "") ||
    (recentItem && recentItem.title ? String(recentItem.title) : "") ||
    (titlesMap[clean] ? String(titlesMap[clean]) : "");

  const looksLocalMedia =
    !isYt &&
    (/[\\/]/.test(clean) ||
      /\.[a-z0-9]{2,5}$/i.test(clean) ||
      state.liveVideoPath === clean ||
      Boolean(recentItem));

  if (!isYt && !looksLocalMedia) {
    return null;
  }

  if (isYt) {
    const cleanTitle = cachedTitle.trim();
    const hasDistinctTitle = Boolean(cleanTitle && cleanTitle !== clean);
    return {
      isYouTube: true,
      badgeText: "YouTube",
      title: hasDistinctTitle ? cleanTitle : clean,
      sub: hasDistinctTitle ? clean : "",
      rawPath: clean,
    };
  }

  const parts = clean.split(/[\\/]/);
  const fileName = parts.pop() || clean;
  const dirPath = parts.join("/");
  const cleanTitle = cachedTitle.trim();
  const mainTitle = cleanTitle && cleanTitle !== clean ? cleanTitle : fileName;
  const sub = dirPath && dirPath !== mainTitle ? dirPath : "";
  return {
    isYouTube: false,
    badgeText: "로컬",
    title: mainTitle,
    sub,
    rawPath: clean,
  };
}

function syncPlayerPathDisplay() {
  const input = el("playerVideoPath");
  const wrap = el("playerPathWrap");
  const displayEl = el("playerPathDisplay");
  const badgeEl = el("playerPathBadge");
  const titleEl = el("playerPathTitle");
  const subEl = el("playerPathSub");
  if (!input || !wrap || !displayEl || !badgeEl || !titleEl || !subEl) return;

  const isEditing = document.activeElement === input;
  const rawPath = (input.value || "").trim();
  const info = rawPath ? resolvePlayerPathDisplayInfo(rawPath) : null;

  if (!info) {
    wrap.classList.remove("has-rich-display", "is-editing", "is-compact-display");
    displayEl.classList.add("hidden");
    input.title = "클릭하면 최근 재생 목록이 열립니다 · 로컬 영상 경로 또는 유튜브 URL 입력";
    return;
  }

  wrap.classList.add("has-rich-display");
  wrap.classList.toggle("is-editing", isEditing);
  displayEl.classList.toggle("hidden", isEditing);

  badgeEl.textContent = info.badgeText;
  badgeEl.classList.toggle("is-youtube", info.isYouTube);
  titleEl.textContent = info.title;
  input.title = info.sub
    ? `${info.title}\n${info.rawPath}\n\n클릭해 최근 재생 선택 또는 주소 직접 수정`
    : `${info.rawPath}\n\n클릭해 최근 재생 선택 또는 주소 직접 수정`;

  const wrapWidth = wrap.clientWidth || 0;
  const compactMode = wrapWidth > 0 && wrapWidth < 260;
  wrap.classList.toggle("is-compact-display", compactMode);

  const availPx = Math.max(0, wrapWidth - (compactMode ? 50 : 114));
  const titlePx = _measureUiTextWidth(info.title);
  // 타이틀이 전혀 잘리지 않도록 남은 여유 폭만 주소/경로 영역의 최대 폭으로 제한
  const remainingForSub = Math.floor(availPx - titlePx - 16);
  const showSub = Boolean(info.sub) && wrapWidth > 0 && remainingForSub >= 165;

  if (showSub) {
    subEl.textContent = info.sub;
    subEl.style.maxWidth = `${remainingForSub}px`;
    subEl.classList.remove("hidden");
  } else {
    subEl.textContent = "";
    subEl.style.maxWidth = "";
    subEl.classList.add("hidden");
  }
}

function findActiveSegmentInList(segments, timeSec) {
  const n = segments.length;
  if (!n) return null;
  if (n <= 64) {
    for (let i = n - 1; i >= 0; i -= 1) {
      const seg = segments[i];
      if (timeSec >= Number(seg.start_sec) && timeSec <= Number(seg.end_sec)) {
        return seg;
      }
    }
    return null;
  }
  // 정렬된 대용량 자막(장편 영상)에서는 이진 탐색으로 start_sec <= timeSec 상한 인덱스를 먼저 찾는다.
  let lo = 0;
  let hi = n - 1;
  let upper = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (Number(segments[mid].start_sec) <= timeSec) {
      upper = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  const minScan = Math.max(0, upper - 16);
  for (let i = upper; i >= minScan; i -= 1) {
    const seg = segments[i];
    if (timeSec >= Number(seg.start_sec) && timeSec <= Number(seg.end_sec)) {
      return seg;
    }
  }
  return null;
}

function disableNativeTracks(video) {
  if (!video || !video.textTracks) return;
  for (let i = 0; i < video.textTracks.length; i += 1) {
    const tr = video.textTracks[i];
    if (tr.label === "SnapPlayer Live" || tr.label === "SubStream Live") continue;
    tr.mode = "disabled";
  }
}

const OVERLAY_LAYOUT_STORAGE_KEY = "substream.overlayLayout.v1";
const OVERLAY_FULLSCREEN_LAYOUT_STORAGE_KEY = "substream.overlayLayout.fullscreen.v1";
const OVERLAY_DISPLAY_MODES = ["translated", "source", "both"];

function loadSavedOverlayMode(storageKey) {
  try {
    const saved = window.localStorage.getItem(storageKey);
    return OVERLAY_DISPLAY_MODES.includes(saved) ? saved : "translated";
  } catch {
    return "translated";
  }
}

function saveOverlayMode(storageKey, mode) {
  try {
    window.localStorage.setItem(storageKey, mode);
  } catch {
    // storage 비활성 환경 무시
  }
}

function loadSavedOverlayLayout(storageKey = OVERLAY_LAYOUT_STORAGE_KEY) {
  try {
    const raw = window.localStorage.getItem(storageKey);
    const parsed = raw ? JSON.parse(raw) : null;
    if (!parsed || typeof parsed !== "object") return { bottomPct: null, scale: 1 };
    const bottomPct =
      parsed.bottomPct === null || parsed.bottomPct === undefined
        ? null
        : Math.max(1.5, Math.min(82, Number(parsed.bottomPct)));
    const scaleNum = Number(parsed.scale);
    const scale = Number.isFinite(scaleNum) ? Math.max(0.6, Math.min(2.0, scaleNum)) : 1;
    return {
      bottomPct: bottomPct !== null && Number.isFinite(bottomPct) ? bottomPct : null,
      scale,
    };
  } catch {
    return { bottomPct: null, scale: 1 };
  }
}

function saveOverlayLayout(layout, storageKey = OVERLAY_LAYOUT_STORAGE_KEY) {
  try {
    window.localStorage.setItem(storageKey, JSON.stringify(layout));
  } catch {
    // storage 비활성 환경 무시
  }
}

function hasMultipleSpeakers(segments) {
  if (window.SubstreamOverlaySpeaker?.hasMultipleSpeakers) {
    return window.SubstreamOverlaySpeaker.hasMultipleSpeakers(segments);
  }
  const seen = new Set();
  for (const s of segments || []) {
    const spk = String(s?.speaker || "").trim();
    if (spk) {
      seen.add(spk);
      if (seen.size >= 2) return true;
    }
  }
  return false;
}

function formatSpeakerLabel(speaker, speakerGender = "") {
  const clean = String(speaker || "").trim().toUpperCase();
  if (!clean) return "";
  let base = clean;
  if (clean.startsWith("S") && /^\d+$/.test(clean.slice(1))) {
    base = `화자 ${Number(clean.slice(1))}`;
  }
  const g = String(speakerGender || "").trim().toLowerCase();
  if (g === "female") return `${base} ♀`;
  if (g === "male") return `${base} ♂`;
  return base;
}

function formatOverlaySpeakerPrefix(seg, segments = []) {
  if (window.SubstreamOverlaySpeaker?.formatOverlaySpeakerPrefix) {
    return window.SubstreamOverlaySpeaker.formatOverlaySpeakerPrefix(seg, segments);
  }
  return formatSpeakerLabel(seg?.speaker, seg?.speaker_gender);
}

function shouldShowOverlaySpeakerPrefix(opts) {
  if (window.SubstreamOverlaySpeaker?.shouldShowOverlaySpeakerPrefix) {
    return window.SubstreamOverlaySpeaker.shouldShowOverlaySpeakerPrefix(opts);
  }
  return hasMultipleSpeakers(opts?.segments || []);
}

function shouldShowTranscriptSpeakerBadge(opts) {
  if (window.SubstreamOverlaySpeaker?.shouldShowTranscriptSpeakerBadge) {
    return window.SubstreamOverlaySpeaker.shouldShowTranscriptSpeakerBadge(opts);
  }
  return Boolean(opts && opts.diarizationEnabled);
}

function isLiveSpeakerBadgeEnabled() {
  const ttsChk = el("liveTtsEnabled");
  const ttsEnabled = ttsChk
    ? Boolean(ttsChk.checked)
    : Boolean(typeof liveTtsDubber !== "undefined" && liveTtsDubber?.isEnabled?.());
  return shouldShowTranscriptSpeakerBadge({
    diarizationEnabled: Boolean(el("playerDiarization")?.checked ?? false),
    ttsEnabled,
    ttsEngine: String(el("liveTtsEngine")?.value || "supertonic"),
    ttsVoiceId: String(el("liveTtsVoice")?.value || "auto"),
  });
}

function speakerColorClass(speaker) {
  if (window.SubstreamOverlaySpeaker?.speakerColorClass) {
    return window.SubstreamOverlaySpeaker.speakerColorClass(speaker);
  }
  const clean = String(speaker || "").trim().toUpperCase();
  if (clean.startsWith("S") && /^\d+$/.test(clean.slice(1))) {
    const idx = ((Number(clean.slice(1)) - 1) % 6) + 1;
    return `spk-${idx}`;
  }
  return "spk-1";
}

function applySpeakerBadge(containerEl, speaker, show, speakerGender = "", voiceId = "", interactive = false) {
  if (!containerEl) return;
  let badge = containerEl.querySelector(".speaker-badge");
  let genderBtn = containerEl.querySelector(".speaker-gender-btn");
  const cleanSpk = String(speaker || "").trim().toUpperCase();

  if (!interactive) {
    if (genderBtn) genderBtn.remove();
    const label = show ? formatSpeakerLabel(cleanSpk, speakerGender) : "";
    if (!label) {
      if (badge) badge.remove();
      return;
    }
    if (!badge || badge.tagName !== "SPAN") {
      if (badge) badge.remove();
      badge = document.createElement("span");
      containerEl.appendChild(badge);
    }
    badge.className = `speaker-badge ${speakerColorClass(cleanSpk)}`;
    badge.textContent = label;
    const g = String(speakerGender || "").trim().toLowerCase();
    const gKo = g === "female" ? "여성" : g === "male" ? "남성" : "";
    const v = String(voiceId || "").trim().toUpperCase();
    const metaParts = [gKo, v ? `자동 성우 ${v}` : ""].filter(Boolean);
    badge.title = metaParts.join(" · ");
    return;
  }

  // 실시간 플레이어 인라인 토글 모드: [화자 1] [♂] 형태로 클릭 즉시 순환 전환
  const spkLabel = cleanSpk ? formatSpeakerLabel(cleanSpk, "") : (show ? "화자 지정" : "화자 +");
  if (!badge || badge.tagName !== "BUTTON") {
    if (badge) badge.remove();
    badge = document.createElement("button");
    badge.type = "button";
    containerEl.appendChild(badge);
  }
  const spkClass = cleanSpk ? speakerColorClass(cleanSpk) : "spk-unassigned";
  badge.className = `speaker-badge ${spkClass}`;
  badge.textContent = spkLabel;
  badge.title = cleanSpk
    ? "클릭: 화자 번호 즉시 전환 (Shift+클릭: 새 화자 추가)"
    : "클릭: 화자 1 즉시 지정";

  if (!cleanSpk) {
    if (genderBtn) genderBtn.remove();
    return;
  }

  if (!genderBtn || genderBtn.tagName !== "BUTTON") {
    if (genderBtn) genderBtn.remove();
    genderBtn = document.createElement("button");
    genderBtn.type = "button";
    badge.insertAdjacentElement("afterend", genderBtn);
  }
  const g = String(speakerGender || "").trim().toLowerCase();
  const gClass = g === "male" ? "gender-male" : g === "female" ? "gender-female" : "gender-unset";
  genderBtn.className = `speaker-gender-btn ${gClass}`;
  genderBtn.textContent = g === "male" ? "♂" : g === "female" ? "♀" : "♂/♀";
  const gKo = g === "male" ? "남성" : g === "female" ? "여성" : "성별 미지정";
  const v = String(voiceId || "").trim().toUpperCase();
  genderBtn.title = [gKo, v ? `성우 ${v}` : "", "클릭: 성별 즉시 전환 (♂ ↔ ♀)"].filter(Boolean).join(" · ");
}

/**
 * Phase 1 / Phase 2 플레이어 공용 하단 자막 오버레이 & 프레임 동기화 컨트롤러.
 */
function createOverlayController(cfg) {
  let rafId = null;
  let fallbackTrack = null;
  let lastCueKey = "";
  let normalLayout = loadSavedOverlayLayout(OVERLAY_LAYOUT_STORAGE_KEY);
  let fullscreenLayout = loadSavedOverlayLayout(OVERLAY_FULLSCREEN_LAYOUT_STORAGE_KEY);
  let displayMode = loadSavedOverlayMode(cfg.modeStorageKey);
  let hudEl = null;
  let hudHideTimer = null;
  let wasStageFullscreen = false;
  let upgradingVideoFullscreen = false;
  let inFlightFullscreen = false;
  let wantPlayingAcrossFs = false;
  let lastStablePlaying = false;
  let preClickWasPlaying = false;
  let lastPointerDownAt = 0;
  let lastFsUiKey = "";
  let lastRenderKey = "";
  let lastTickVideoTime = -1;
  let lastTickSegCount = -1;

  function syncModeButtons() {
    cfg.modeButtonsEl?.querySelectorAll("[data-overlay-mode]").forEach((button) => {
      const active = button.dataset.overlayMode === displayMode;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-pressed", String(active));
      const label = button.dataset.overlayMode === "both"
        ? "원문과 번역 함께 표시"
        : `${button.textContent.trim()} 자막만 표시`;
      button.title = `${label} (B로 모드 변경)`;
    });
  }

  function setDisplayMode(mode) {
    if (!OVERLAY_DISPLAY_MODES.includes(mode)) return false;
    displayMode = mode;
    saveOverlayMode(cfg.modeStorageKey, displayMode);
    syncModeButtons();
    sync();
    return true;
  }

  const OVERLAY_MODE_LABELS = {
    translated: "번역",
    source: "원문",
    both: "원문+번역",
  };

  function cycleDisplayMode({ showHudNotice = false } = {}) {
    const currentIndex = OVERLAY_DISPLAY_MODES.indexOf(displayMode);
    const nextMode = OVERLAY_DISPLAY_MODES[(currentIndex + 1) % OVERLAY_DISPLAY_MODES.length];
    setDisplayMode(nextMode);
    if (showHudNotice) {
      showHud(`자막 표시: ${OVERLAY_MODE_LABELS[nextMode] || nextMode}`);
    }
    return nextMode;
  }

  function getActiveLayout() {
    return isStageFullscreen() ? fullscreenLayout : normalLayout;
  }

  function saveActiveLayout() {
    if (isStageFullscreen()) {
      saveOverlayLayout(fullscreenLayout, OVERLAY_FULLSCREEN_LAYOUT_STORAGE_KEY);
    } else {
      saveOverlayLayout(normalLayout, OVERLAY_LAYOUT_STORAGE_KEY);
    }
  }

  function applyLayout() {
    const o = cfg.overlayEl;
    if (!o) return;
    const active = getActiveLayout();
    o.style.setProperty("--sub-scale", String(active.scale));
    if (active.bottomPct !== null) {
      o.style.setProperty("--sub-bottom", `${active.bottomPct.toFixed(1)}%`);
    } else {
      o.style.removeProperty("--sub-bottom");
    }
  }

  function showHud(text) {
    if (!cfg.stageEl) return;
    if (!hudEl) {
      hudEl = document.createElement("div");
      hudEl.className = "subtitle-adjust-hud hidden";
      cfg.stageEl.appendChild(hudEl);
    }
    hudEl.textContent = text;
    hudEl.classList.remove("hidden");
    clearTimeout(hudHideTimer);
    hudHideTimer = setTimeout(() => {
      hudEl?.classList.add("hidden");
    }, 1300);
  }

  function isStageFullscreen() {
    const stage = cfg.stageEl;
    if (!stage) return false;
    const activeFs = document.fullscreenElement || document.webkitFullscreenElement || null;
    return (
      activeFs === stage ||
      activeFs === cfg.videoEl ||
      stage.classList.contains("is-pseudo-fullscreen")
    );
  }

  function measureCurrentBottomPct() {
    if (!cfg.stageEl || !cfg.overlayEl) return 8;
    const isFs = isStageFullscreen();
    const stageRect = isFs
      ? { bottom: window.innerHeight, height: window.innerHeight }
      : cfg.stageEl.getBoundingClientRect();
    const stageH = Math.max(120, stageRect.height || window.innerHeight);
    const overRect = cfg.overlayEl.getBoundingClientRect();
    if (!overRect.height) return 8;
    return Math.max(1.5, Math.min(82, ((stageRect.bottom - overRect.bottom) / stageH) * 100));
  }

  function formatLayoutHud() {
    const active = getActiveLayout();
    const prefix = isStageFullscreen() ? "전체화면 자막" : "자막";
    const posText = active.bottomPct === null ? "기본 위치" : `하단 ${Math.round(active.bottomPct)}%`;
    return `${prefix} ${posText} · 크기 ${Math.round(active.scale * 100)}% (Shift+R 초기화)`;
  }

  function nudgePosition(deltaPct) {
    const active = getActiveLayout();
    const base = active.bottomPct !== null ? active.bottomPct : measureCurrentBottomPct();
    active.bottomPct = Math.max(1.5, Math.min(82, Math.round((base + deltaPct) * 10) / 10));
    applyLayout();
    saveActiveLayout();
    showHud(formatLayoutHud());
  }

  function adjustScale(deltaScale) {
    const active = getActiveLayout();
    active.scale = Math.max(0.6, Math.min(2.0, Math.round((active.scale + deltaScale) * 100) / 100));
    applyLayout();
    saveActiveLayout();
    showHud(formatLayoutHud());
  }

  function resetLayout() {
    if (isStageFullscreen()) {
      fullscreenLayout = { bottomPct: null, scale: 1 };
    } else {
      normalLayout = { bottomPct: null, scale: 1 };
    }
    applyLayout();
    saveActiveLayout();
    showHud(isStageFullscreen() ? "전체화면 자막 위치 · 크기 기본값 복원" : "자막 위치 · 크기 기본값 복원");
  }

  function ensureFallbackTrack() {
    const v = cfg.videoEl;
    if (!v || typeof v.addTextTrack !== "function") return null;
    if (fallbackTrack && v.textTracks) {
      for (let i = 0; i < v.textTracks.length; i += 1) {
        if (v.textTracks[i] === fallbackTrack) return fallbackTrack;
      }
    }
    if (v.textTracks) {
      for (let i = 0; i < v.textTracks.length; i += 1) {
        if (v.textTracks[i].label === "SnapPlayer Live" || v.textTracks[i].label === "SubStream Live") {
          fallbackTrack = v.textTracks[i];
          return fallbackTrack;
        }
      }
    }
    try {
      fallbackTrack = v.addTextTrack("subtitles", "SnapPlayer Live", "ko");
      fallbackTrack.mode = "hidden";
      return fallbackTrack;
    } catch {
      return null;
    }
  }

  function syncNativeFallbackTrack(seg, koText, srcText, visible, spkPrefix = "") {
    const v = cfg.videoEl;
    const track = ensureFallbackTrack();
    if (!track || !v) return;
    const needNativeDisplay =
      visible &&
      (document.fullscreenElement === v || document.pictureInPictureElement === v);
    track.mode = needNativeDisplay ? "showing" : "hidden";

    if (!visible || !seg || !koText) {
      if (lastCueKey !== "") {
        lastCueKey = "";
        while (track.cues && track.cues.length > 0) {
          track.removeCue(track.cues[0]);
        }
      }
      return;
    }

    const headText = spkPrefix ? `[${spkPrefix}] ${koText}` : koText;
    const cueText = srcText ? `${headText}\n${srcText}` : headText;
    const start = Math.max(0, Number(seg.start_sec) || 0);
    const end = Math.max(start + 0.35, Number(seg.end_sec) || start + 1.0);
    const activeLayout = getActiveLayout();
    const bottomPctVal = activeLayout && activeLayout.bottomPct !== null ? Math.round(activeLayout.bottomPct) : null;
    const cueKey = `${start.toFixed(2)}|${end.toFixed(2)}|${bottomPctVal ?? "def"}|${cueText}`;
    if (cueKey === lastCueKey) return;
    lastCueKey = cueKey;

    while (track.cues && track.cues.length > 0) {
      track.removeCue(track.cues[0]);
    }
    if (typeof window.VTTCue === "function") {
      try {
        const cue = new window.VTTCue(start, end, cueText);
        if (bottomPctVal !== null) {
          cue.snapToLines = false;
          cue.line = Math.max(8, Math.min(92, 100 - bottomPctVal));
        }
        track.addCue(cue);
      } catch {
        // 일부 브라우저 제한 무시
      }
    }
  }

  function sync() {
    const { videoEl, overlayEl, koEl, srcEl, speakerEl, enabledEl, sizeEl } = cfg;
    if (!overlayEl || !videoEl || !enabledEl.checked || !cfg.isVisible()) {
      if (lastRenderKey !== "__hidden__") {
        lastRenderKey = "__hidden__";
        overlayEl?.classList.add("hidden");
        overlayEl?.classList.remove("is-bilingual", "is-source-only");
        if (speakerEl) {
          speakerEl.textContent = "";
          speakerEl.className = "overlay-speaker hidden";
        }
        syncNativeFallbackTrack(null, "", "", false);
        cfg.onActiveSegment(null);
      }
      return;
    }

    const sizeVal = (sizeEl && sizeEl.value) || "md";
    const timeOffsetSec = cfg.getTimeOffsetSec ? Number(cfg.getTimeOffsetSec() || 0) : 0;
    const effectiveTime = Math.max(0, Number(videoEl.currentTime || 0) - timeOffsetSec);
    const segmentsList = cfg.getSegments();
    const overrideSeg = cfg.getOverrideSegment ? cfg.getOverrideSegment(segmentsList, effectiveTime) : null;
    const seg = overrideSeg || findActiveSegmentInList(segmentsList, effectiveTime);
    if (!seg) {
      if (lastRenderKey !== "__empty__") {
        lastRenderKey = "__empty__";
        overlayEl.classList.add("hidden");
        overlayEl.classList.remove("is-bilingual", "is-source-only");
        if (speakerEl) {
          speakerEl.textContent = "";
          speakerEl.className = "overlay-speaker hidden";
        }
        syncNativeFallbackTrack(null, "", "", false);
        cfg.onActiveSegment(null);
      }
      return;
    }

    const sourceText = (seg.source_text || "").trim();
    const translatedText = (seg.translated_text || "").trim();
    const primaryText = displayMode === "source"
      ? sourceText || translatedText
      : translatedText || sourceText;
    const isSameNormalized =
      normalizeComparableSubtitleText(sourceText) === normalizeComparableSubtitleText(primaryText);
    const secondaryText =
      displayMode === "both" && sourceText && !isSameNormalized
        ? sourceText
        : "";
    if (!primaryText) {
      if (lastRenderKey !== "__empty__") {
        lastRenderKey = "__empty__";
        overlayEl.classList.add("hidden");
        overlayEl.classList.remove("is-bilingual", "is-source-only");
        if (speakerEl) {
          speakerEl.textContent = "";
          speakerEl.className = "overlay-speaker hidden";
        }
        syncNativeFallbackTrack(null, "", "", false);
        cfg.onActiveSegment(null);
      }
      return;
    }

    const allowSpkPrefix = cfg.shouldShowSpeakerPrefix
      ? Boolean(cfg.shouldShowSpeakerPrefix(segmentsList, seg))
      : hasMultipleSpeakers(segmentsList);
    const spkPrefix = allowSpkPrefix ? formatOverlaySpeakerPrefix(seg, segmentsList) : "";
    const spkColor = spkPrefix ? speakerColorClass(seg.speaker) : "";
    const renderKey = `${seg.index}|${displayMode}|${sizeVal}|${spkPrefix}|${spkColor}|${primaryText}|${secondaryText}`;
    if (renderKey !== lastRenderKey) {
      lastRenderKey = renderKey;
      if (overlayEl.dataset.size !== sizeVal) {
        overlayEl.dataset.size = sizeVal;
      }
      if (speakerEl) {
        // 영상 위 자막에서 화자 배지가 별도 윗줄을 독차지하지 않도록 항상 숨김 처리
        speakerEl.textContent = "";
        speakerEl.className = "overlay-speaker hidden";
      }

      koEl.textContent = "";
      if (spkPrefix) {
        const spkInline = document.createElement("span");
        spkInline.className = `overlay-speaker-inline ${spkColor}`;
        spkInline.textContent = spkPrefix;
        koEl.appendChild(spkInline);
      }
      koEl.appendChild(document.createTextNode(primaryText));
      if (secondaryText) {
        srcEl.textContent = secondaryText;
        srcEl.classList.remove("hidden");
      } else {
        srcEl.textContent = "";
        srcEl.classList.add("hidden");
      }

      overlayEl.classList.toggle("is-bilingual", Boolean(secondaryText));
      overlayEl.classList.toggle("is-source-only", displayMode === "source");
      overlayEl.classList.remove("hidden");
      syncNativeFallbackTrack(seg, primaryText, secondaryText, true, spkPrefix);
      cfg.onActiveSegment(seg.index);
    }
  }

  function startLoop() {
    if (rafId !== null) return;
    const tick = () => {
      const v = cfg.videoEl;
      const curTime = v ? Number(v.currentTime || 0) : -1;
      const segLen = (cfg.getSegments() || []).length;
      if (curTime !== lastTickVideoTime || segLen !== lastTickSegCount || lastRenderKey === "") {
        lastTickVideoTime = curTime;
        lastTickSegCount = segLen;
        sync();
      }
      if (cfg.onFrameTick) cfg.onFrameTick({ fromAnimationFrame: true });
      if (v && !v.paused && !v.ended) {
        rafId = requestAnimationFrame(tick);
      } else {
        rafId = null;
      }
    };
    rafId = requestAnimationFrame(tick);
  }

  function stopLoop() {
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
    sync();
    if (cfg.onFrameTick) cfg.onFrameTick({ fromAnimationFrame: false });
  }

  function enterPseudoFullscreen() {
    const stage = cfg.stageEl;
    if (!stage) return;
    stage.classList.add("is-pseudo-fullscreen");
    updateFullscreenUi();
  }

  function syncFullscreenButtonIcons(btnEl, isFs) {
    if (!btnEl) return;
    btnEl.querySelector(".ico-fs-enter")?.classList.toggle("hidden", isFs);
    btnEl.querySelector(".ico-fs-exit")?.classList.toggle("hidden", !isFs);
    btnEl.classList.toggle("is-fullscreen-active", isFs);
    btnEl.setAttribute("aria-pressed", String(isFs));
  }

  function _markFsTransitionGuard(desiredPlaying = null) {
    const v = cfg.videoEl;
    if (desiredPlaying !== null) {
      wantPlayingAcrossFs = Boolean(desiredPlaying);
    } else if (v) {
      wantPlayingAcrossFs = lastStablePlaying || (!v.paused && !v.ended);
    }
    window.__substreamFsGuardUntil = performance.now() + 650;
  }

  function _restorePlaybackAfterFs() {
    const v = cfg.videoEl;
    if (!wantPlayingAcrossFs || !v || v.ended) return;
    requestAnimationFrame(() => {
      if (wantPlayingAcrossFs && v.paused && !v.ended) {
        v.play().catch(() => {});
      }
      if (cfg.onFullscreenSettled) cfg.onFullscreenSettled();
    });
  }

  function toggleFullscreen(overridePlayingIntent = null) {
    const stage = cfg.stageEl;
    if (!stage) return;
    _markFsTransitionGuard(overridePlayingIntent);
    const activeFs = document.fullscreenElement || document.webkitFullscreenElement || null;
    const isCurrentlyFs =
      activeFs === stage ||
      activeFs === cfg.videoEl ||
      stage.classList.contains("is-pseudo-fullscreen");

    if (isCurrentlyFs) {
      stage.classList.remove("is-pseudo-fullscreen");
      if (activeFs === stage || activeFs === cfg.videoEl) {
        const exitFn = document.exitFullscreen || document.webkitExitFullscreen;
        if (typeof exitFn === "function") {
          inFlightFullscreen = true;
          Promise.resolve(exitFn.call(document))
            .catch(() => {})
            .finally(() => {
              inFlightFullscreen = false;
              updateFullscreenUi();
              _restorePlaybackAfterFs();
            });
          return;
        }
      }
      updateFullscreenUi();
      _restorePlaybackAfterFs();
      return;
    }

    const reqFn = stage.requestFullscreen || stage.webkitRequestFullscreen;
    if (document.fullscreenEnabled === false || typeof reqFn !== "function") {
      enterPseudoFullscreen();
      _restorePlaybackAfterFs();
      return;
    }
    let settled = false;
    inFlightFullscreen = true;
    const fallbackTimer = setTimeout(() => {
      const nowFs = document.fullscreenElement || document.webkitFullscreenElement || null;
      if (!settled && nowFs !== stage && nowFs !== cfg.videoEl) {
        settled = true;
        inFlightFullscreen = false;
        enterPseudoFullscreen();
        _restorePlaybackAfterFs();
      }
    }, 480);
    Promise.resolve(reqFn.call(stage))
      .then(() => {
        if (settled) return;
        settled = true;
        inFlightFullscreen = false;
        clearTimeout(fallbackTimer);
        const nowFs = document.fullscreenElement || document.webkitFullscreenElement || null;
        if (nowFs !== stage && nowFs !== cfg.videoEl) {
          enterPseudoFullscreen();
        } else {
          updateFullscreenUi();
        }
        _restorePlaybackAfterFs();
      })
      .catch(() => {
        if (settled) return;
        settled = true;
        inFlightFullscreen = false;
        clearTimeout(fallbackTimer);
        enterPseudoFullscreen();
        _restorePlaybackAfterFs();
      });
  }

  function updateFullscreenUi() {
    const fsEl = document.fullscreenElement || document.webkitFullscreenElement || null;
    // 사용자가 <video> 기본 컨트롤 등에서 <video> 단독 전체화면으로 진입한 경우 스테이지로 승격 시도
    if (fsEl === cfg.videoEl && cfg.stageEl && typeof cfg.stageEl.requestFullscreen === "function") {
      _markFsTransitionGuard(lastStablePlaying);
      if (wasStageFullscreen) {
        wasStageFullscreen = false;
        upgradingVideoFullscreen = false;
        document.exitFullscreen()
          .catch(() => {})
          .finally(() => _restorePlaybackAfterFs());
        return;
      }
      if (!upgradingVideoFullscreen) {
        upgradingVideoFullscreen = true;
        cfg.stageEl
          .requestFullscreen()
          .catch(() => {})
          .finally(() => {
            upgradingVideoFullscreen = false;
            _restorePlaybackAfterFs();
          });
      }
      return;
    }
    wasStageFullscreen = fsEl === cfg.stageEl;

    if (fsEl === cfg.stageEl && cfg.stageEl?.classList.contains("is-pseudo-fullscreen")) {
      cfg.stageEl.classList.remove("is-pseudo-fullscreen");
    }
    const isFs = isStageFullscreen();
    lastFsUiKey = `${isFs ? "1" : "0"}|${fsEl === cfg.videoEl ? "v" : fsEl === cfg.stageEl ? "s" : "n"}`;
    cfg.stageEl?.classList.toggle("is-stage-fullscreen", isFs);

    if (cfg.fullscreenBtnEl) {
      syncFullscreenButtonIcons(cfg.fullscreenBtnEl, isFs);
      const labelSpan = cfg.fullscreenBtnEl.querySelector(".fs-label");
      if (labelSpan) {
        labelSpan.textContent = isFs ? "전체화면 종료" : "전체화면";
      } else {
        cfg.fullscreenBtnEl.textContent = isFs ? "전체화면 종료" : "자막 포함 전체화면";
      }
      cfg.fullscreenBtnEl.title = isFs ? "기본 보기로 돌아가기 (단축키 F / Esc)" : "전체화면 (단축키 F)";
    }
    if (cfg.inlineFullscreenBtnEl) {
      syncFullscreenButtonIcons(cfg.inlineFullscreenBtnEl, isFs);
      const label = isFs ? "기본 보기로 돌아가기 (단축키 F / Esc)" : "자막 포함 전체화면 (단축키 F)";
      cfg.inlineFullscreenBtnEl.title = label;
      cfg.inlineFullscreenBtnEl.setAttribute("aria-label", label);
    }
    applyLayout();
    _restorePlaybackAfterFs();
  }

  function bindEvents() {
    const v = cfg.videoEl;
    v.addEventListener("play", () => {
      lastStablePlaying = true;
      startLoop();
    });
    v.addEventListener("playing", () => {
      lastStablePlaying = true;
      startLoop();
    });
    v.addEventListener("pause", () => {
      if (performance.now() < (window.__substreamFsGuardUntil || 0) && wantPlayingAcrossFs) {
        return;
      }
      lastStablePlaying = false;
      stopLoop();
    });
    v.addEventListener("ended", () => {
      lastStablePlaying = false;
      stopLoop();
    });
    v.addEventListener("seeked", sync);
    v.addEventListener("timeupdate", sync);
    v.addEventListener("enterpictureinpicture", sync);
    v.addEventListener("leavepictureinpicture", sync);
    // 더블클릭 직전의 첫 클릭(pointerdown)에서 크롬 기본 재생/일시정지 토글 전 실제 재생 의도를 보존
    if (!cfg.customHud) {
      v.addEventListener("pointerdown", () => {
        const now = performance.now();
        if (now - lastPointerDownAt > 420) {
          preClickWasPlaying = !v.paused && !v.ended;
        }
        lastPointerDownAt = now;
      });
      v.addEventListener("dblclick", (e) => {
        e.preventDefault();
        e.stopPropagation();
        toggleFullscreen(preClickWasPlaying);
      });
    }
    v.addEventListener("loadedmetadata", () => {
      disableNativeTracks(v);
      sync();
      if (cfg.onFrameTick) cfg.onFrameTick();
    });

    cfg.enabledEl.addEventListener("change", () => {
      sync();
      if (cfg.onSyncState) cfg.onSyncState();
    });
    if (cfg.modeButtonsEl) {
      cfg.modeButtonsEl.addEventListener("click", (event) => {
        const button = event.target.closest("[data-overlay-mode]");
        if (button && cfg.modeButtonsEl.contains(button)) {
          setDisplayMode(button.dataset.overlayMode);
        }
      });
      syncModeButtons();
    }
    if (cfg.sizeEl) {
      cfg.sizeEl.addEventListener("change", () => {
        getActiveLayout().scale = 1;
        applyLayout();
        saveActiveLayout();
        sync();
      });
    }

    const ov = cfg.overlayEl;
    if (ov) {
      applyLayout();
      ov.title = "클릭: 번역/원문/원문+번역 전환 · 드래그: 위치 이동 · 휠: 글자 크기 · Shift+더블클릭/Shift+R: 초기화";
      let dragState = null;
      let suppressNextClick = false;

      ov.addEventListener("pointerdown", (e) => {
        if (e.button !== 0) return;
        e.stopPropagation();
        e.preventDefault();
        const isFs = isStageFullscreen();
        const stageH = isFs
          ? Math.max(120, window.innerHeight)
          : Math.max(120, cfg.stageEl?.getBoundingClientRect().height || 360);
        const active = getActiveLayout();
        const startPct = active.bottomPct !== null ? active.bottomPct : measureCurrentBottomPct();
        dragState = {
          pointerId: e.pointerId,
          startX: e.clientX,
          startY: e.clientY,
          startPct,
          stageH,
          moved: false,
        };
        ov.setPointerCapture?.(e.pointerId);
      });

      ov.addEventListener("pointermove", (e) => {
        if (!dragState || e.pointerId !== dragState.pointerId) return;
        const dx = e.clientX - dragState.startX;
        const dy = dragState.startY - e.clientY;
        if (!dragState.moved) {
          if (Math.hypot(dx, dy) <= 4) return;
          dragState.moved = true;
          ov.classList.add("is-dragging");
        }
        getActiveLayout().bottomPct = Math.max(
          1.5,
          Math.min(82, Math.round((dragState.startPct + (dy / dragState.stageH) * 100) * 10) / 10)
        );
        applyLayout();
        showHud(formatLayoutHud());
      });

      const endDrag = (e) => {
        if (!dragState || e.pointerId !== dragState.pointerId) return;
        ov.classList.remove("is-dragging");
        try {
          ov.releasePointerCapture?.(e.pointerId);
        } catch {
          // ignore
        }
        if (dragState.moved) {
          saveActiveLayout();
          suppressNextClick = true;
        }
        dragState = null;
      };
      ov.addEventListener("pointerup", endDrag);
      ov.addEventListener("pointercancel", endDrag);

      ov.addEventListener(
        "wheel",
        (e) => {
          e.preventDefault();
          e.stopPropagation();
          adjustScale(e.deltaY < 0 ? 0.06 : -0.06);
        },
        { passive: false }
      );

      ov.addEventListener("click", (e) => {
        e.stopPropagation();
        if (suppressNextClick) {
          suppressNextClick = false;
          return;
        }
        cycleDisplayMode({ showHudNotice: true });
      });
      ov.addEventListener("dblclick", (e) => {
        e.stopPropagation();
        e.preventDefault();
        if (e.shiftKey) {
          resetLayout();
        }
      });
    }

    if (cfg.stageEl) {
      cfg.stageEl.addEventListener(
        "wheel",
        (e) => {
          const isFs = isStageFullscreen();
          if (!isFs && !e.shiftKey && !e.ctrlKey) return;
          if (e.target && cfg.overlayEl?.contains(e.target)) return;
          if (!e.shiftKey && !e.ctrlKey) return;
          e.preventDefault();
          e.stopPropagation();
          adjustScale(e.deltaY < 0 ? 0.06 : -0.06);
        },
        { passive: false }
      );
    }

    if (cfg.fullscreenBtnEl) {
      cfg.fullscreenBtnEl.addEventListener("click", () => toggleFullscreen());
    }
    if (cfg.inlineFullscreenBtnEl) {
      cfg.inlineFullscreenBtnEl.addEventListener("click", (e) => {
        e.stopPropagation();
        toggleFullscreen();
      });
      cfg.inlineFullscreenBtnEl.addEventListener("dblclick", (e) => e.stopPropagation());
    }
    if (cfg.fullscreenBtnEl || cfg.inlineFullscreenBtnEl || cfg.stageEl) {
      // document 버블링 단일 감시로 전환 시 2~4회 중복 레이아웃 갱신 제거
      document.addEventListener("fullscreenchange", updateFullscreenUi);
      document.addEventListener("webkitfullscreenchange", updateFullscreenUi);
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && cfg.stageEl?.classList.contains("is-pseudo-fullscreen")) {
          e.preventDefault();
          cfg.stageEl.classList.remove("is-pseudo-fullscreen");
          updateFullscreenUi();
          _restorePlaybackAfterFs();
        }
      });
      window.addEventListener("resize", applyLayout);
    }
  }

  return {
    sync,
    bindEvents,
    toggleFullscreen,
    nudgePosition,
    adjustScale,
    resetLayout,
    cycleDisplayMode,
    getDisplayMode: () => displayMode,
  };
}

// ============================================================================
// 상단 모드 전환 및 시스템 상태 로드
// ============================================================================

const PLAYER_SETTINGS_STORAGE_KEY = "snapplayer.playerSettings.v1";
const LEGACY_PLAYER_SETTINGS_STORAGE_KEY = "substream.playerSettings.v1";

let _settingsModalDirty = false;
let _settingsModalLastReapplyScope = "retranslate_only";

function setSettingsModalTab(tabId = "quick") {
  const validTabs = new Set(["quick", "dubbing", "source", "storage", "advanced", "shortcuts"]);
  const activeTab = validTabs.has(tabId) ? tabId : "quick";
  document.querySelectorAll("[data-settings-tab]").forEach((btn) => {
    const active = btn.dataset.settingsTab === activeTab;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  document.querySelectorAll("[data-settings-panel]").forEach((panel) => {
    panel.classList.toggle("is-active", panel.dataset.settingsPanel === activeTab);
  });
  if (activeTab === "storage") {
    refreshSystemCacheStats();
  }
}

function syncSettingsControlMirrors() {
  const register = el("playerPreferredRegister")?.value || "auto";
  document.querySelectorAll("[data-register-choice]").forEach((btn) => {
    const active = btn.dataset.registerChoice === register;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });

  const concise = Boolean(el("playerConciseDubbing")?.checked);
  if (el("quickConciseDubbingChk")) {
    el("quickConciseDubbingChk").checked = concise;
  }

  const hardsub = Boolean(el("playerPreferHardsubOcr")?.checked);
  const sidecar = Boolean(el("playerPreferSubtitles")?.checked);
  const srcPriority = hardsub ? "hardsub_ocr" : sidecar ? "sidecar" : "asr";
  document.querySelectorAll('input[name="playerSourcePriority"]').forEach((r) => {
    r.checked = r.value === srcPriority;
  });

  const bufVal = el("playerLookaheadSec")?.value === "full" ? "full" : "180";
  document.querySelectorAll('input[name="playerBufferStrategy"]').forEach((r) => {
    r.checked = r.value === bufVal;
  });

  syncSettingsTtsMirrors();
}

function syncSettingsTtsMirrors() {
  const liveEnabled = el("liveTtsEnabled");
  const liveEngine = el("liveTtsEngine");
  const liveVoice = el("liveTtsVoice");
  const liveSpeed = el("liveTtsSpeed");

  if (el("settingsTtsEnabled") && liveEnabled) {
    el("settingsTtsEnabled").checked = Boolean(liveEnabled.checked);
  }
  if (el("settingsTtsEngine") && liveEngine) {
    el("settingsTtsEngine").value = liveEngine.value;
  }
  if (el("settingsTtsVoice") && liveVoice) {
    if (el("settingsTtsVoice").innerHTML !== liveVoice.innerHTML) {
      el("settingsTtsVoice").innerHTML = liveVoice.innerHTML;
    }
    el("settingsTtsVoice").value = liveVoice.value;
  }
  if (el("settingsTtsSpeed") && liveSpeed) {
    el("settingsTtsSpeed").value = liveSpeed.value;
  }
  if (typeof syncTtsMixerUI === "function") {
    syncTtsMixerUI();
  }
}

function syncSettingsReapplyBar() {
  const hasPath = Boolean((el("playerVideoPath")?.value || state.liveVideoPath || "").trim());
  const reapplyGroup = el("settingsReapplyGroup");
  if (reapplyGroup) reapplyGroup.classList.toggle("hidden", !hasPath);
  const quickReapply = el("quickReapplyVideoBtn");
  if (quickReapply) quickReapply.classList.toggle("hidden", !hasPath);
  const scopeSel = el("settingsReapplyScope");
  if (scopeSel && _settingsModalLastReapplyScope) {
    scopeSel.value = _settingsModalLastReapplyScope;
  }
  const noticeEl = el("settingsDirtyNotice");
  if (noticeEl) {
    const dirty = Boolean(_settingsModalDirty || state.liveModelDirty);
    noticeEl.classList.toggle("is-dirty", dirty);
    if (dirty && hasPath) {
      noticeEl.textContent = "● 설정이 변경되었습니다. 다음 영상 자동 적용 또는 현재 영상에 바로 적용할 수 있습니다.";
    } else if (dirty) {
      noticeEl.textContent = "● 설정이 변경되어 자동 저장되었습니다.";
    } else {
      noticeEl.textContent = "모든 변경 사항은 즉시 자동 저장됩니다.";
    }
  }
}

function openSettingsModal(initialTab = "quick") {
  closeAllToolbarDropdowns();
  const modal = el("settingsModal");
  if (!modal) return;
  syncSettingsControlMirrors();
  syncLangProfileButtons();
  updatePlayerSettingSummary();
  syncSettingsReapplyBar();
  setSettingsModalTab(initialTab);
  modal.classList.remove("hidden");
  el("tabSettingsBtn")?.classList.add("is-active");
  if (initialTab !== "storage") {
    refreshSystemCacheStats();
  }
}

function closeSettingsModal() {
  el("settingsModal")?.classList.add("hidden");
  el("tabSettingsBtn")?.classList.remove("is-active");
}

function switchMode(mode) {
  if (mode === "settings") {
    openSettingsModal("quick");
    return;
  }
  if (mode === "batch") {
    state.mode = "batch";
  } else {
    state.mode = "player";
  }
  el("playerWorkspace").classList.toggle("hidden", state.mode !== "player");
  el("batchWorkspace").classList.toggle("hidden", state.mode !== "batch");
  el("tabPlayerBtn").classList.toggle("active", state.mode === "player");
  el("tabBatchBtn").classList.toggle("active", state.mode === "batch");
  const badgeMap = {
    player: "실시간 플레이어",
    batch: "일괄 자막 생성",
  };
  el("modeBadge").textContent = badgeMap[state.mode] || "실시간 플레이어";
}

function getRecommendedPresetForLang(langCode) {
  const code = String(langCode || "auto").trim().toLowerCase();
  const map = state.recommendedPresetByLang || {};
  const mapped = map[code] || (code === "en" ? "english_fast" : state.defaultAsrPreset || "accurate_v3");
  if (state.presets && state.presets[mapped]) return mapped;
  return state.defaultAsrPreset || "accurate_v3";
}

function getModelMetaByPresetMap() {
  const map = new Map();
  if (state.modelsData && Array.isArray(state.modelsData.models)) {
    state.modelsData.models.forEach((m) => {
      if (m.preset_id) map.set(m.preset_id, m);
    });
  }
  return map;
}

const TRANSLATION_OPTIMIZED_PRESETS = {
  e2b_fast: {
    backend: "llm_local",
    modelId: "17slever17/translate-gemma-4-sub-e2b-GGUF",
    reflectionPass: false,
    conciseDubbing: true,
    toastTitle: "E2B 초고속 · 더빙 최적화 적용",
    toastDesc: "TranslateGemma E2B · 1줄 단위(그룹=1) · Reflection OFF · 간결한 더빙 ON",
  },
  gemma12b_balanced: {
    backend: "llm_local",
    modelId: "unsloth/gemma-3-12b-it-GGUF",
    reflectionPass: false,
    conciseDubbing: false,
    toastTitle: "Gemma-3 12B 정밀 · 균형 최적화 적용",
    toastDesc: "Gemma-3 12B · 4줄 문맥 · Reflection OFF · 자연스러운 문장 번역",
  },
};

function syncTranslationProfileButtons() {
  const backend = el("playerTranslatorBackend")?.value || "llm_local";
  const modelId = state.localLlmModel || el("playerLocalLlmModel")?.value || "";
  const reflectionPass = Boolean(el("playerReflectionPass")?.checked);
  const conciseDubbing = Boolean(el("playerConciseDubbing")?.checked);
  document.querySelectorAll("[data-translation-profile]").forEach((btn) => {
    const preset = TRANSLATION_OPTIMIZED_PRESETS[btn.dataset.translationProfile];
    const active = Boolean(
      preset &&
        backend === preset.backend &&
        modelId === preset.modelId &&
        reflectionPass === preset.reflectionPass &&
        conciseDubbing === preset.conciseDubbing
    );
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });
}

function applyTranslationProfile(profileId) {
  const preset = TRANSLATION_OPTIMIZED_PRESETS[profileId];
  if (!preset) return;
  if (el("playerTranslatorBackend")) {
    el("playerTranslatorBackend").value = preset.backend;
    updatePlayerTranslatorFields();
  }
  state.localLlmModel = preset.modelId;
  renderLocalModelOptions();
  if (el("playerReflectionPass")) el("playerReflectionPass").checked = preset.reflectionPass;
  if (el("playerConciseDubbing")) el("playerConciseDubbing").checked = preset.conciseDubbing;
  onPlayerSettingChanged();
  const modelMeta = state.modelsData?.models?.find((m) => m.model_id === preset.modelId);
  if (modelMeta && modelMeta.installed === false) {
    showToast(`${preset.toastTitle} (미설치 모델)`, "모델 다운로드·관리에서 해당 모델을 먼저 다운로드해 주세요.", true);
    return;
  }
  showToast(preset.toastTitle, preset.toastDesc);
}

function syncLangProfileButtons() {
  const pLang = el("playerSourceLang")?.value || "auto";
  const pPreset = el("playerAsrPreset")?.value || "accurate_v3";
  document.querySelectorAll("[data-lang-profile]").forEach((btn) => {
    const active = btn.dataset.langProfile === pLang && btn.dataset.preset === pPreset;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });

  const bLang = el("sourceLang")?.value || "auto";
  const bPreset = el("asrPreset")?.value || "accurate_v3";
  document.querySelectorAll("[data-batch-lang-profile]").forEach((btn) => {
    const active = btn.dataset.batchLangProfile === bLang && btn.dataset.preset === bPreset;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });
  syncTranslationProfileButtons();
}

function updatePlayerPresetDescription() {
  const key = el("playerAsrPreset")?.value;
  const info = state.presets[key];
  const descEl = el("playerPresetDesc");
  if (descEl) {
    descEl.textContent = info ? info.description : "";
  }
  const pillsEl = el("playerPresetSpecPills");
  if (pillsEl) {
    pillsEl.innerHTML = "";
    if (info) {
      const specs = [];
      if (info.recommended !== false) {
        specs.push({ text: "추천 프리셋", cls: "pill ok" });
      }
      specs.push(
        info.word_timestamps !== false
          ? { text: "단어 단위 정밀 싱크", cls: "pill ok" }
          : { text: "문장 단위 싱크", cls: "pill" }
      );
      const modelMeta = getModelMetaByPresetMap().get(key);
      if (modelMeta) {
        if (modelMeta.download_state === "downloading") {
          specs.push({ text: "모델 다운로드 중", cls: "pill warn" });
        } else if (modelMeta.installed) {
          specs.push({ text: `설치됨 (${modelMeta.installed_gb} GB)`, cls: "pill ok" });
        } else {
          specs.push({ text: `미설치 · 자동다운로드 (~${modelMeta.approx_gb} GB)`, cls: "pill warn" });
        }
      }
      specs.forEach((item) => {
        const span = document.createElement("span");
        span.className = item.cls;
        span.textContent = item.text;
        pillsEl.appendChild(span);
      });
    }
  }
  syncLangProfileButtons();
}

function updatePlayerSettingSummary() {
  const btn = el("playerSettingSummaryBtn");
  const langMap = { ja: "일본어", en: "영어", zh: "중국어", ko: "한국어", auto: "자동 스마트" };
  const langCode = el("playerSourceLang")?.value || "auto";
  const detectedCode = String(state.liveDetectedLanguage || "").trim().toLowerCase();
  let langLabel = langMap[langCode] || langCode;
  if (langCode === "auto" && detectedCode && detectedCode !== "auto") {
    const detName = langMap[detectedCode] || detectedCode.toUpperCase();
    langLabel = `자동 (${detName})`;
  }

  const presetKey = el("playerAsrPreset")?.value || "accurate_v3";
  const presetInfo = state.presets[presetKey];
  const presetShortMap = {
    accurate_v3: "Large-v3 통합",
    english_fast: "Distil 영어초고속",
    realtime_turbo: "Turbo 고속",
    jav_noise_robust: "Kotoba 노이즈특화",
  };
  const presetLabel =
    presetShortMap[presetKey] || presetInfo?.short_label || (presetInfo ? presetInfo.label.split("(")[0].trim() : presetKey);

  const bufRaw = el("playerLookaheadSec")?.value || "180";
  const bufLabel = bufRaw === "full" ? "Full 전체" : "3분 버퍼";

  const summaryTextEl = el("playerSettingSummaryText");
  const text = `${langLabel} · ${presetLabel} · ${bufLabel}`;
  if (btn) {
    if (summaryTextEl) {
      summaryTextEl.textContent = text;
    } else {
      btn.textContent = `${text} ▾`;
    }
  }
  const settingsBadge = el("settingsActiveProfileBadge");
  if (settingsBadge) {
    settingsBadge.textContent = text;
  }

  const quickChipText = el("playerQuickProfileChipText");
  if (quickChipText) {
    const backend = el("playerTranslatorBackend")?.value || "llm_local";
    const regMap = { auto: "자동말투", polite: "해요체", casual: "반말" };
    const regLabel = regMap[el("playerPreferredRegister")?.value || "auto"] || "자동말투";
    let modelShort = "원문";
    if (backend === "llm_local") {
      if (state.localLlmModel === "17slever17/translate-gemma-4-sub-e2b-GGUF") modelShort = "⚡ E2B";
      else if (state.localLlmModel === "unsloth/gemma-3-12b-it-GGUF") modelShort = "💎 12B";
      else modelShort = "로컬 LLM";
    } else if (backend === "openai_compat") {
      modelShort = "외부 LLM";
    }
    const langShortMap = { auto: "자동", ja: "일어", en: "영어", zh: "중국어", ko: "한국어", es: "스페인어", fr: "프랑스어", de: "독일어" };
    const srcShort = langShortMap[langCode] || langCode;
    const effKoTgt = getEffectiveKoreanTargetLang();
    const koOutBadge =
      effKoTgt !== "ko" && (langCode === "ko" || String(state.liveDetectedLanguage || "").startsWith("ko"))
        ? `→${langShortMap[effKoTgt] || effKoTgt.toUpperCase()}`
        : "";
    quickChipText.textContent = `${modelShort} · ${srcShort}${koOutBadge} · ${regLabel}`;
  }
}

function normalizeComparableSubtitleText(text) {
  return String(text || "").replace(/\s+/g, " ").trim();
}

function getEffectiveKoreanTargetLang() {
  const enabled = Boolean(el("playerKoreanForeignEnabled")?.checked);
  if (!enabled) return "ko";
  return String(el("playerKoreanForeignLang")?.value || "en").split("-")[0].trim().toLowerCase() || "en";
}

function resolvePlayerTargetLangForSource(srcLang) {
  const baseSrc = String(srcLang || "").split("-")[0].trim().toLowerCase();
  if (baseSrc === "ko") {
    return getEffectiveKoreanTargetLang();
  }
  return "ko";
}

function syncKoreanForeignUiDisabledState() {
  const sel = el("playerKoreanForeignLang");
  if (sel) {
    sel.disabled = !Boolean(el("playerKoreanForeignEnabled")?.checked);
  }
}

function getSummaryLanguageConfig() {
  const modeRaw = String(el("playerSummaryLangMode")?.value || "fixed").trim().toLowerCase();
  const mode = modeRaw === "output" ? "output" : "fixed";
  const fixedRaw = String(el("playerSummaryFixedLang")?.value || "ko").split("-")[0].trim().toLowerCase();
  return {
    mode,
    fixedLang: fixedRaw || "ko",
  };
}

function resolveSummaryTargetLang(outputTargetLang = "ko") {
  const { mode, fixedLang } = getSummaryLanguageConfig();
  if (mode === "output") {
    return String(outputTargetLang || "ko").split("-")[0].trim().toLowerCase() || "ko";
  }
  return fixedLang || "ko";
}

function syncSummaryLangUiDisabledState() {
  const fixedSel = el("playerSummaryFixedLang");
  if (fixedSel) {
    fixedSel.disabled = getSummaryLanguageConfig().mode === "output";
  }
}

function buildSummaryLangSelectHtml(outputTargetLang = "ko") {
  const { mode, fixedLang } = getSummaryLanguageConfig();
  const currentVal = mode === "output" ? "output" : `fixed:${fixedLang}`;
  const outCode = String(outputTargetLang || "ko").split("-")[0].trim().toLowerCase() || "ko";
  const opts = [
    { value: "fixed:ko", label: "요약: 한국어 고정" },
    { value: "fixed:en", label: "요약: 영어 고정 (en)" },
    { value: "fixed:ja", label: "요약: 일본어 고정 (ja)" },
    { value: "fixed:zh", label: "요약: 중국어 고정 (zh)" },
    { value: "fixed:es", label: "요약: 스페인어 고정 (es)" },
    { value: "fixed:fr", label: "요약: 프랑스어 고정 (fr)" },
    { value: "fixed:de", label: "요약: 독일어 고정 (de)" },
    { value: "output", label: `요약: 출력언어 (${outCode})` },
  ];
  const optHtml = opts
    .map(
      (o) =>
        `<option value="${escapeHtml(o.value)}"${o.value === currentVal ? " selected" : ""}>${escapeHtml(o.label)}</option>`
    )
    .join("");
  return `<select class="summary-lang-select" aria-label="요약 정리 언어 설정" title="특정 언어 고정 또는 자막 출력 언어 선택">${optHtml}</select>`;
}

function applySummaryToolbarSelectChange(selectedValue) {
  const val = String(selectedValue || "fixed:ko");
  if (val === "output") {
    if (el("playerSummaryLangMode")) el("playerSummaryLangMode").value = "output";
  } else if (val.startsWith("fixed:")) {
    const langCode = val.slice("fixed:".length) || "ko";
    if (el("playerSummaryLangMode")) el("playerSummaryLangMode").value = "fixed";
    if (el("playerSummaryFixedLang")) el("playerSummaryFixedLang").value = langCode;
  }
  syncSummaryLangUiDisabledState();
  savePlayerSettings();
}

const DEFAULT_SUBTITLE_TRANSLATED_COLOR = "#fde68a";

function normalizeSubtitleHexColor(rawColor) {
  const clean = String(rawColor || "").trim().toLowerCase();
  return /^#[0-9a-f]{6}$/.test(clean) ? clean : DEFAULT_SUBTITLE_TRANSLATED_COLOR;
}

function applySubtitleColorSettings(colorHex = null, bilingualOnly = null) {
  const resolvedColor = normalizeSubtitleHexColor(
    colorHex ?? el("playerSubColorPicker")?.value ?? DEFAULT_SUBTITLE_TRANSLATED_COLOR
  );
  const isBilingualOnly =
    bilingualOnly !== null
      ? Boolean(bilingualOnly)
      : Boolean(el("playerSubColorBilingualOnly")?.checked ?? true);

  document.documentElement.style.setProperty("--overlay-tr-accent", resolvedColor);
  document.documentElement.dataset.subColorScope = isBilingualOnly ? "bilingual" : "always";

  if (el("playerSubColorPicker") && el("playerSubColorPicker").value.toLowerCase() !== resolvedColor) {
    el("playerSubColorPicker").value = resolvedColor;
  }
  if (el("playerSubColorBilingualOnly")) {
    el("playerSubColorBilingualOnly").checked = isBilingualOnly;
  }
  document.querySelectorAll(".sub-color-swatch[data-sub-color]").forEach((btn) => {
    const swatchHex = normalizeSubtitleHexColor(btn.dataset.subColor);
    const active = swatchHex === resolvedColor;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });
}

function savePlayerSettings() {
  try {
    const payload = {
      asrPreset: el("playerAsrPreset")?.value || "",
      sourceLang: el("playerSourceLang")?.value || "auto",
      koreanForeignEnabled: Boolean(el("playerKoreanForeignEnabled")?.checked ?? false),
      koreanForeignLang: el("playerKoreanForeignLang")?.value || "en",
      subTranslatedColor: normalizeSubtitleHexColor(el("playerSubColorPicker")?.value),
      subColorBilingualOnly: Boolean(el("playerSubColorBilingualOnly")?.checked ?? true),
      autoLangPreset: Boolean(el("playerAutoLangPreset")?.checked ?? true),
      autoLangDefaultApplied: true,
      translatorBackend: el("playerTranslatorBackend")?.value || "llm_local",
      localLlmModel: state.localLlmModel,
      lookaheadSec: el("playerLookaheadSec")?.value || "180",
      useSavedState: Boolean(el("playerUseSavedState")?.checked ?? true),
      llmBaseUrl: el("playerLlmBaseUrl")?.value || "",
      llmModel: el("playerLlmModel")?.value || "",
      glossary: el("playerGlossary")?.value || "",
      reflectionPass: Boolean(el("playerReflectionPass")?.checked ?? false),
      preferSubtitles: Boolean(el("playerPreferSubtitles")?.checked ?? false),
      preferHardsubOcr: Boolean(el("playerPreferHardsubOcr")?.checked ?? false),
      speakerDiarization: Boolean(el("playerDiarization")?.checked ?? false),
      speakerDiarizationMode: el("playerDiarizationMode")?.value || "gender_fixed",
      preferredRegister: el("playerPreferredRegister")?.value || "auto",
      conciseDubbing: Boolean(el("playerConciseDubbing")?.checked ?? false),
      summaryLangMode: getSummaryLanguageConfig().mode,
      summaryFixedLang: getSummaryLanguageConfig().fixedLang,
    };
    window.localStorage.setItem(PLAYER_SETTINGS_STORAGE_KEY, JSON.stringify(payload));
  } catch {
    // storage 비활성 환경 무시
  }
}

function loadSavedPlayerSettings() {
  try {
    let raw = window.localStorage.getItem(PLAYER_SETTINGS_STORAGE_KEY);
    if (!raw) {
      raw = window.localStorage.getItem(LEGACY_PLAYER_SETTINGS_STORAGE_KEY);
      if (raw) {
        window.localStorage.setItem(PLAYER_SETTINGS_STORAGE_KEY, raw);
      }
    }
    if (!raw) return;
    const saved = JSON.parse(raw);
    if (typeof saved.localLlmModel === "string" && saved.localLlmModel.trim()) {
      state.localLlmModel = saved.localLlmModel.trim();
    }
    if (typeof saved.autoLangPreset === "boolean" && el("playerAutoLangPreset")) {
      el("playerAutoLangPreset").checked = saved.autoLangPreset;
    }
    // 구버전 기본값(ja/en 수동 전환) 사용자는 통합 '자동 스마트' 모드로 1회 마이그레이션
    const legacyPreset = saved.asrPreset;
    const shouldMigrateToAuto =
      !saved.autoLangDefaultApplied &&
      (!legacyPreset || legacyPreset === "accurate_v3" || legacyPreset === "english_fast");
    if (shouldMigrateToAuto) {
      if (el("playerSourceLang")) el("playerSourceLang").value = "auto";
      if (el("playerAsrPreset")) el("playerAsrPreset").value = getRecommendedPresetForLang("auto");
    } else {
      if (saved.sourceLang && el("playerSourceLang")) {
        el("playerSourceLang").value = saved.sourceLang;
      }
      if (el("playerAsrPreset")) {
        const targetLang = el("playerSourceLang")?.value || "auto";
        if (legacyPreset && state.presets && state.presets[legacyPreset]) {
          el("playerAsrPreset").value = legacyPreset;
        } else {
          el("playerAsrPreset").value = getRecommendedPresetForLang(targetLang);
        }
      }
    }
    if (saved.translatorBackend && el("playerTranslatorBackend")) {
      el("playerTranslatorBackend").value = saved.translatorBackend;
    }
    if (saved.lookaheadSec && el("playerLookaheadSec")) {
      el("playerLookaheadSec").value = saved.lookaheadSec;
    }
    if (typeof saved.useSavedState === "boolean" && el("playerUseSavedState")) {
      el("playerUseSavedState").checked = saved.useSavedState;
    }
    if (saved.llmBaseUrl && el("playerLlmBaseUrl")) {
      el("playerLlmBaseUrl").value = saved.llmBaseUrl;
    }
    if (saved.llmModel && el("playerLlmModel")) {
      el("playerLlmModel").value = saved.llmModel;
    }
    if (typeof saved.glossary === "string" && el("playerGlossary")) {
      el("playerGlossary").value = saved.glossary;
    }
    if (typeof saved.reflectionPass === "boolean" && el("playerReflectionPass")) {
      el("playerReflectionPass").checked = saved.reflectionPass;
    }
    if (typeof saved.preferSubtitles === "boolean" && el("playerPreferSubtitles")) {
      el("playerPreferSubtitles").checked = saved.preferSubtitles;
    }
    if (typeof saved.preferHardsubOcr === "boolean" && el("playerPreferHardsubOcr")) {
      el("playerPreferHardsubOcr").checked = saved.preferHardsubOcr;
    }
    if (typeof saved.speakerDiarization === "boolean" && el("playerDiarization")) {
      el("playerDiarization").checked = saved.speakerDiarization;
    }
    if (saved.speakerDiarizationMode && el("playerDiarizationMode")) {
      el("playerDiarizationMode").value = saved.speakerDiarizationMode;
    }
    if (saved.preferredRegister && el("playerPreferredRegister")) {
      el("playerPreferredRegister").value = saved.preferredRegister;
    }
    if (typeof saved.koreanForeignEnabled === "boolean" && el("playerKoreanForeignEnabled")) {
      el("playerKoreanForeignEnabled").checked = saved.koreanForeignEnabled;
    }
    if (saved.koreanForeignLang && el("playerKoreanForeignLang")) {
      el("playerKoreanForeignLang").value = saved.koreanForeignLang;
    }
    syncKoreanForeignUiDisabledState();
    if (el("playerSummaryLangMode")) {
      el("playerSummaryLangMode").value = saved.summaryLangMode === "output" ? "output" : "fixed";
    }
    if (el("playerSummaryFixedLang")) {
      el("playerSummaryFixedLang").value = saved.summaryFixedLang || "ko";
    }
    syncSummaryLangUiDisabledState();
    applySubtitleColorSettings(
      saved.subTranslatedColor || DEFAULT_SUBTITLE_TRANSLATED_COLOR,
      typeof saved.subColorBilingualOnly === "boolean" ? saved.subColorBilingualOnly : true
    );
    if (typeof saved.conciseDubbing === "boolean" && el("playerConciseDubbing")) {
      el("playerConciseDubbing").checked = saved.conciseDubbing;
    }
    syncSettingsControlMirrors();
  } catch {
    // 손상된 로컬 스토리지 무시
  }
}

async function loadSystemStatus() {
  try {
    const res = await fetch("/api/system/status");
    const data = await res.json();

    const gpuPill = el("gpuPill");
    const gpuTextEl = el("gpuPillText");
    if (data.gpu.cuda_available) {
      const gpuLabel = `${data.gpu.device_name} (${data.gpu.used_vram_mb}/${data.gpu.total_vram_mb} MB)`;
      if (gpuTextEl) gpuTextEl.textContent = gpuLabel;
      else gpuPill.textContent = gpuLabel;
      gpuPill.className = "pill status-pill ok";
    } else {
      if (gpuTextEl) gpuTextEl.textContent = "CUDA 미감지 (CPU 모드)";
      else gpuPill.textContent = "CUDA 미감지 (CPU 모드)";
      gpuPill.className = "pill status-pill warn";
    }

    const ffmpegPill = el("ffmpegPill");
    const ffmpegTextEl = el("ffmpegPillText");
    const ffLabel = data.ffmpeg_available ? "FFmpeg 준비됨" : "FFmpeg 미설치";
    if (ffmpegTextEl) ffmpegTextEl.textContent = ffLabel;
    else ffmpegPill.textContent = ffLabel;
    ffmpegPill.className = data.ffmpeg_available ? "pill status-pill ok" : "pill status-pill warn";

    const wjavPill = el("wjavPill");
    if (wjavPill) {
      wjavPill.textContent = data.whisperjav_cli_available
        ? "WhisperJAV CLI 감지됨"
        : "내장 WhisperJAV 프리셋 사용";
      wjavPill.className = data.whisperjav_cli_available ? "pill ok" : "pill";
    }

    state.presets = data.presets || {};
    if (data.recommended_preset_by_lang) {
      state.recommendedPresetByLang = data.recommended_preset_by_lang;
    }
    state.defaultAsrPreset = (data.defaults && data.defaults.asr_preset) || "accurate_v3";
    if (data.defaults && data.defaults.source_lang) {
      if (el("sourceLang")) el("sourceLang").value = data.defaults.source_lang;
      if (el("playerSourceLang")) el("playerSourceLang").value = data.defaults.source_lang;
    }
    renderPresetOptions();
    [el("asrPreset"), el("playerAsrPreset")].forEach((sel) => {
      if (sel) sel.value = state.defaultAsrPreset;
    });
    updatePresetDescription();

    if (data.defaults.local_llm_model) {
      state.localLlmModel = data.defaults.local_llm_model;
      state.defaultLocalLlmModel = data.defaults.local_llm_model;
    }
    if (data.defaults.translator) {
      el("translatorBackend").value = data.defaults.translator;
      el("playerTranslatorBackend").value = data.defaults.translator;
    }
    el("llmBaseUrl").value = data.defaults.llm_base_url || "http://localhost:11434/v1";
    el("llmModel").value = data.defaults.llm_model || "qwen2.5:14b";
    el("playerLlmBaseUrl").value = data.defaults.llm_base_url || "http://localhost:11434/v1";
    el("playerLlmModel").value = data.defaults.llm_model || "qwen2.5:14b";

    loadSavedPlayerSettings();
    updateTranslatorFields();
    updatePlayerTranslatorFields();
    updatePlayerPresetDescription();
    syncBufferModeSelection();
    updatePlayerSettingSummary();

    if (data.sample_video_path) {
      state.sampleVideoPath = data.sample_video_path;
      el("loadSampleBtn").classList.remove("hidden");
    }
    refreshModelsState(false);
  } catch {
    const gpuTextEl = el("gpuPillText");
    if (gpuTextEl) gpuTextEl.textContent = "상태 조회 실패";
    else if (el("gpuPill")) el("gpuPill").textContent = "상태 조회 실패";
  }
}

// ============================================================================
// Phase 1: 일괄 자막 생성기 & 미리보기 오버레이
// ============================================================================

const batchOverlayCtrl = createOverlayController({
  videoEl: el("videoPreview"),
  stageEl: el("videoStage"),
  overlayEl: el("subtitleOverlay"),
  speakerEl: el("overlaySpeaker"),
  koEl: el("overlayKo"),
  srcEl: el("overlaySrc"),
  enabledEl: el("overlayEnabled"),
  modeButtonsEl: el("overlayMode"),
  modeStorageKey: "substream.overlayMode.preview.v1",
  sizeEl: el("overlaySize"),
  fullscreenBtnEl: el("fullscreenStageBtn"),
  getSegments: () => state.segments,
  isVisible: () => !el("previewBox").classList.contains("hidden"),
  onActiveSegment: (segIndex) => {
    if (state.activeSegIndex === segIndex) return;
    const tbody = el("subtitleBody");
    if (state.activeSegIndex !== null) {
      const prev = tbody.querySelector(`tr[data-index="${state.activeSegIndex}"]`);
      if (prev) prev.classList.remove("active-seg");
    }
    if (segIndex !== null) {
      const curr = tbody.querySelector(`tr[data-index="${segIndex}"]`);
      if (curr) curr.classList.add("active-seg");
    }
    state.activeSegIndex = segIndex;
  },
});

function syncSubtitleOverlay() {
  batchOverlayCtrl.sync();
}

function updatePresetDescription() {
  const key = el("asrPreset").value;
  const info = state.presets[key];
  el("presetDesc").textContent = info ? info.description : "";
  const backendEl = el("asrBackend");
  if (backendEl && info && backendEl.value !== "whisperjav_cli") {
    const targetBackend = info.backend || "faster_whisper";
    if (backendEl.value !== targetBackend) {
      backendEl.value = targetBackend;
    }
  }
  syncLangProfileButtons();
}

function updateTranslatorFields() {
  const mode = el("translatorBackend").value;
  el("llmExtraBox").classList.toggle("hidden", mode !== "openai_compat");
  el("batchLocalModelBox")?.classList.toggle("hidden", mode !== "llm_local");
}

function renderLocalModelOptions() {
  const models = (state.modelsData?.models || []).filter((m) => m.category === "llm");
  const entries = [...models];
  if (!entries.some((m) => m.model_id === state.localLlmModel)) {
    state.localLlmModel = state.defaultLocalLlmModel;
    savePlayerSettings();
  }
  ["playerLocalLlmModel", "batchLocalLlmModel"].forEach((id) => {
    const select = el(id);
    if (!select) return;
    select.replaceChildren();
    entries.forEach((m) => {
      const option = document.createElement("option");
      option.value = m.model_id;
      option.textContent = `${m.title} · ${m.installed == null ? "기본 설정" : m.installed ? "설치됨" : "다운로드 필요"}`;
      option.disabled = m.installed === false && m.model_id !== state.localLlmModel;
      select.appendChild(option);
    });
    select.value = state.localLlmModel;
  });
  const selected = models.find((m) => m.model_id === state.localLlmModel);
  const size = selected?.installed_gb || selected?.approx_gb;
  const hint = `${size ? `모델 파일 약 ${size} GB. ` : ""}모델을 바꾸면 다음 자막 작업부터 적용합니다.${selected && !selected.installed ? " 먼저 모델을 다운로드하세요." : ""}`;
  ["playerLocalModelHint", "batchLocalModelHint"].forEach((id) => { if (el(id)) el(id).textContent = hint; });
  syncTranslationProfileButtons();
  updatePlayerSettingSummary();
}

function selectLocalTranslationModel(modelId) {
  if (!modelId || modelId === state.localLlmModel) return;
  state.localLlmModel = modelId;
  state.liveModelDirty = true;
  _settingsModalDirty = true;
  _settingsModalLastReapplyScope = "retranslate_only";
  renderLocalModelOptions();
  savePlayerSettings();
  updatePlayerSettingSummary();
  syncSettingsReapplyBar();
  showToast("번역 모델 선택됨", "현재 재생은 이어지고 다음 자막 시작부터 선택한 모델을 사용합니다.");
}

function localTranslationModelReady(backend) {
  const model = state.modelsData?.models?.find((m) => m.model_id === state.localLlmModel);
  if (backend !== "llm_local" || !model || model.installed !== false) return true;
  openModelManagerModal();
  setModelNotice("선택한 번역 모델을 먼저 다운로드한 뒤 자막 생성을 시작하세요.", true);
  return false;
}

function getSelectedFormats() {
  const boxes = document.querySelectorAll("#formatCheckboxes input[type=checkbox]:checked");
  return Array.from(boxes).map((b) => b.value);
}

function syncBatchSpeakerBadges() {
  const tbody = el("subtitleBody");
  if (!tbody) return;
  const show = hasMultipleSpeakers(state.segments);
  state.segments.forEach((item) => {
    const row = tbody.querySelector(`tr[data-index="${item.index}"]`);
    if (row) {
      applySpeakerBadge(
        row.querySelector(".time-cell"),
        item.speaker,
        show,
        item.speaker_gender,
        item.voice_id
      );
    }
  });
}

function renderSubtitleRow(seg) {
  const tbody = el("subtitleBody");
  const emptyRow = tbody.querySelector(".empty-row");
  if (emptyRow) emptyRow.remove();

  let row = tbody.querySelector(`tr[data-index="${seg.index}"]`);
  if (!row) {
    row = document.createElement("tr");
    row.dataset.index = String(seg.index);
    row.innerHTML = `
      <td>${seg.index}</td>
      <td class="time-cell"><button type="button" class="time-btn">${formatSec(seg.start_sec)}<br>→ ${formatSec(seg.end_sec)}</button> <button type="button" class="card-star-btn batch-star-btn" title="이 문장을 단어장에 스크랩">☆</button></td>
      <td class="src-cell"></td>
      <td><textarea class="ko-editor" rows="2"></textarea></td>
    `;
    row.querySelector(".time-btn").addEventListener("click", () => {
      const video = el("videoPreview");
      if (!el("previewBox").classList.contains("hidden")) {
        video.currentTime = seg.start_sec;
        video.play().catch(() => {});
      }
    });
    row.querySelector(".batch-star-btn").addEventListener("click", (btnEvt) => {
      const liveSeg = state.segments.find((s) => s.index === seg.index) || seg;
      scrapSegmentToVocabulary(liveSeg, {
        mediaPath: state.activeVideoPath || "",
        mediaTitle: (state.activeVideoPath || "").split(/[\\/]/).pop() || "",
        buttonEl: btnEvt.currentTarget,
      });
    });
    const editor = row.querySelector(".ko-editor");
    editor.addEventListener("input", () => {
      const target = state.segments.find((s) => s.index === seg.index);
      if (target) target.translated_text = editor.value;
      syncSubtitleOverlay();
    });
    tbody.appendChild(row);
  }

  applySpeakerBadge(
    row.querySelector(".time-cell"),
    seg.speaker,
    hasMultipleSpeakers(state.segments),
    seg.speaker_gender,
    seg.voice_id
  );
  renderSourceTextTokens(
    row.querySelector(".src-cell"),
    seg.source_text || "",
    seg.source_lang || seg.language || el("sourceLang")?.value || ""
  );
  row.querySelector(".ko-editor").value = seg.translated_text || "";
}

function rebuildTable(segments) {
  const tbody = el("subtitleBody");
  tbody.innerHTML = "";
  state.segments = segments.map((s) => ({ ...s }));
  state.activeSegIndex = null;
  if (!state.segments.length) {
    tbody.innerHTML = '<tr class="empty-row"><td colspan="4">추출된 자막이 없습니다.</td></tr>';
    if (typeof batchSummaryCtrl?.reset === "function") {
      batchSummaryCtrl.reset();
    }
  } else {
    state.segments.forEach(renderSubtitleRow);
    if (typeof batchSummaryCtrl?.refreshEmptyState === "function") {
      batchSummaryCtrl.refreshEmptyState();
    }
  }
  el("segmentCounter").textContent = `${state.segments.length}개 자막`;
  syncSubtitleOverlay();
}

function attachVideoSource(videoPath) {
  if (!videoPath) return;
  const box = el("previewBox");
  const video = el("videoPreview");
  if (state.activeVideoPath !== videoPath) {
    if (state.eventSource) {
      state.eventSource.close();
      state.eventSource = null;
    }
    state.activeVideoPath = videoPath;
    video.pause();
    video.dataset.h264FallbackApplied = "";
    video.src = buildMediaPreviewSrc(videoPath);
    video.load();
    el("subtitleTrack").removeAttribute("src");
    rebuildTable([]);
    el("outputBar").classList.add("hidden");
    el("progressBar").style.width = "0%";
    el("stageBadge").textContent = "대기 중";
    el("statusMessage").textContent = "새 영상이 선택되었습니다. '자막 생성 시작'을 누르세요.";
  }
  disableNativeTracks(video);
  box.classList.remove("hidden");
  syncSubtitleOverlay();
}

function attachPreview(videoPath, jobId, hasVtt) {
  attachVideoSource(videoPath);
  const video = el("videoPreview");
  const track = el("subtitleTrack");
  if (hasVtt && jobId) {
    track.src = `/api/jobs/${jobId}/download/vtt?t=${Date.now()}`;
  }
  disableNativeTracks(video);
  syncSubtitleOverlay();
}

function renderOutputLinks(jobId, filesMap, linksEl = el("outputLinks")) {
  if (!linksEl) return;
  linksEl.innerHTML = "";
  Object.entries(filesMap || {}).forEach(([fmt, path]) => {
    const a = document.createElement("a");
    a.className = fmt === "muxed" ? "dl-link dl-link-muxed" : "dl-link";
    a.href = `/api/jobs/${jobId}/download/${fmt}`;
    a.title = path;
    a.textContent =
      fmt === "muxed"
        ? "🎬 병합 영상 다운로드"
        : `⬇ .${fmt.toUpperCase()} 다운로드`;
    linksEl.appendChild(a);
  });
}

function buildBatchJobPayload(videoPath, formats) {
  const translator = el("translatorBackend").value;
  const translatorModel =
    translator === "llm_local"
      ? state.localLlmModel || null
      : translator === "openai_compat"
      ? el("llmModel").value.trim()
      : null;

  const batchSourceLang = el("sourceLang").value;
  const batchKoTgt = el("batchKoreanTargetLang")?.value || "ko";
  return {
    video_path: videoPath,
    save_next_to_video: el("saveNextToVideo").checked,
    output_formats: formats,
    asr_backend: el("asrBackend").value,
    asr_preset: el("asrPreset").value,
    source_lang: batchSourceLang,
    target_lang: batchSourceLang === "ko" ? batchKoTgt : "ko",
    korean_target_lang: batchKoTgt,
    translator_backend: translator,
    translator_model: translatorModel,
    llm_base_url: el("llmBaseUrl").value.trim(),
    llm_api_key: el("llmApiKey").value.trim(),
    bilingual: el("bilingualCheck").checked,
    apply_audio_filter: el("applyAudioFilter").checked,
    enable_hallucination_filter: el("hallucinationFilter").checked,
    enable_speaker_diarization: Boolean(el("enableDiarization")?.checked ?? false),
    speaker_diarization_mode: el("diarizationMode")?.value || "gender_fixed",
    start_sec: el("startSec").value ? Number(el("startSec").value) : null,
    duration_sec: el("durationSec").value ? Number(el("durationSec").value) : null,
    glossary: el("batchGlossary")?.value || "",
    reflection_pass: Boolean(el("batchReflectionPass")?.checked ?? false),
    prefer_existing_subtitles: Boolean(el("batchPreferSubtitles")?.checked ?? false),
    prefer_hardsub_ocr: Boolean(el("batchPreferHardsubOcr")?.checked ?? false),
    mux_video: Boolean(el("muxVideoCheck")?.checked ?? false),
    mux_container: el("muxContainerSelect")?.value || "auto",
  };
}

function attachJobEventSource(jobId, videoPath, { managedByQueue = false } = {}) {
  if (state.eventSource) {
    state.eventSource.close();
    state.eventSource = null;
  }
  state.currentJobId = jobId;
  state.segments = [];
  state.activeSegIndex = null;
  el("subtitleBody").innerHTML = '<tr class="empty-row"><td colspan="4">음성 분석 시작 중...</td></tr>';
  el("segmentCounter").textContent = "0개 자막";
  el("outputBar").classList.add("hidden");
  if (videoPath) attachVideoSource(videoPath);

  const es = new EventSource(`/api/jobs/${jobId}/stream`);
  state.eventSource = es;

  es.onmessage = (evt) => {
    const msg = JSON.parse(evt.data);
    el("stageLabel").textContent = msg.stage;
    el("progressText").textContent = msg.message || "";
    el("percentText").textContent = `${Math.round(msg.percent || 0)}%`;
    el("progressBar").style.width = `${Math.min(100, msg.percent || 0)}%`;

    if (msg.gpu_total_vram_mb > 0) {
      const gpuLabel = `RTX GPU (${msg.gpu_used_vram_mb}/${msg.gpu_total_vram_mb} MB)`;
      const gpuTextEl = el("gpuPillText");
      if (gpuTextEl) gpuTextEl.textContent = gpuLabel;
      else el("gpuPill").textContent = gpuLabel;
    }

    if (msg.segment) {
      const idx = state.segments.findIndex((s) => s.index === msg.segment.index);
      if (idx >= 0) state.segments[idx] = msg.segment;
      else state.segments.push(msg.segment);
      renderSubtitleRow(msg.segment);
      if (msg.segment.speaker) syncBatchSpeakerBadges();
      el("segmentCounter").textContent = `${state.segments.length}개 자막`;
      syncSubtitleOverlay();
    } else if (msg.asr_segment) {
      renderSubtitleRow({
        index: msg.asr_segment.index,
        start_sec: msg.asr_segment.start_sec,
        end_sec: msg.asr_segment.end_sec,
        source_text: msg.asr_segment.text,
        translated_text: "(번역 대기 중...)",
        speaker: msg.asr_segment.speaker || "",
      });
    }

    if (msg.stage === "result_summary") {
      rebuildTable(msg.segments || []);
      const files = msg.output_files || {};
      renderOutputLinks(jobId, files);
      el("outputBar").classList.remove("hidden");
      attachPreview(videoPath || state.activeVideoPath, jobId, Boolean(files.vtt));
      if (state.segments.length > 0 && typeof batchSummaryCtrl?.onCompleted === "function") {
        batchSummaryCtrl.onCompleted();
      }
      es.close();
      if (!managedByQueue) {
        el("startBtn").disabled = false;
        el("cancelBtn").disabled = true;
      }
    } else if (msg.stage === "failed" || msg.stage === "cancelled") {
      es.close();
      if (!managedByQueue) {
        el("startBtn").disabled = false;
        el("cancelBtn").disabled = true;
      }
    }
  };

  es.onerror = () => {
    es.close();
    if (!managedByQueue) {
      el("startBtn").disabled = false;
      el("cancelBtn").disabled = true;
    }
  };
}

function _queueStatusLabel(item) {
  const st = item.status || "queued";
  if (st === "running") return `진행 ${Math.round(Number(item.percent || 0))}%`;
  if (st === "completed") return "완료";
  if (st === "failed") return "실패";
  if (st === "cancelled") return "취소";
  return "대기";
}

function renderBatchQueueUI() {
  const box = el("batchQueueBox");
  const listEl = el("batchQueueList");
  const countPill = el("batchQueueCountPill");
  const retryBtn = el("retryQueueFailedBtn");
  const clearBtn = el("clearQueueBtn");
  if (!box || !listEl) return;

  const items = state.batchQueueItems || [];
  box.classList.toggle("hidden", items.length === 0);
  if (!items.length) {
    listEl.innerHTML = "";
    return;
  }

  const doneCount = items.filter((it) => it.status === "completed").length;
  const failCount = items.filter((it) => it.status === "failed" || it.status === "cancelled").length;
  if (countPill) {
    countPill.textContent = state.batchQueueLocked
      ? `${doneCount}/${items.length} 완료`
      : `${items.length}건 대기`;
  }
  if (retryBtn) {
    retryBtn.classList.toggle("hidden", !(state.batchQueueId && !state.batchQueueRunning && failCount > 0));
  }
  if (clearBtn) {
    clearBtn.disabled = state.batchQueueRunning;
  }

  listEl.innerHTML = "";
  items.forEach((item, idx) => {
    const row = document.createElement("div");
    const st = item.status || "queued";
    row.className = `batch-queue-item is-${st}`;
    if (item.job_id) row.classList.add("is-clickable");
    if (item.job_id && item.job_id === state.currentJobId) row.classList.add("is-selected");

    const main = document.createElement("div");
    main.className = "batch-queue-item-main";
    const titleEl = document.createElement("div");
    titleEl.className = "batch-queue-item-title";
    titleEl.textContent = `${idx + 1}. ${item.title || item.source}`;
    const subEl = document.createElement("div");
    subEl.className = "batch-queue-item-sub";
    subEl.textContent = item.error ? item.error : (item.message && item.message !== "대기 중" ? item.message : item.source);
    main.append(titleEl, subEl);

    const right = document.createElement("div");
    right.className = "batch-queue-item-right";
    const badge = document.createElement("span");
    badge.className = `queue-status-badge ${st}`;
    badge.textContent = _queueStatusLabel(item);
    right.appendChild(badge);

    if (!state.batchQueueLocked) {
      const rmBtn = document.createElement("button");
      rmBtn.type = "button";
      rmBtn.className = "btn btn-secondary btn-xs";
      rmBtn.textContent = "×";
      rmBtn.title = "큐에서 제거";
      rmBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        state.batchQueueItems.splice(idx, 1);
        renderBatchQueueUI();
      });
      right.appendChild(rmBtn);
    }

    if (item.job_id) {
      row.addEventListener("click", () => {
        attachJobEventSource(item.job_id, item.source, { managedByQueue: state.batchQueueRunning });
        renderBatchQueueUI();
      });
    }

    row.append(main, right);
    listEl.appendChild(row);
  });
}

async function expandAndAddSourcesToQueue(rawSources, { clearInput = false } = {}) {
  const sources = (Array.isArray(rawSources) ? rawSources : [rawSources])
    .map((s) => String(s || "").trim())
    .filter(Boolean);
  if (!sources.length) return [];

  if (state.batchQueueRunning && state.batchQueueId) {
    const res = await fetch(`/api/batch-queues/${state.batchQueueId}/append`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sources, expand_playlists: true }),
    });
    const data = await res.json();
    if (!res.ok) {
      showToast("큐 추가 실패", data.detail || "항목을 추가하지 못했습니다.", true);
      return [];
    }
    state.batchQueueItems = data.items || [];
    renderBatchQueueUI();
    if (clearInput && el("videoPathInput")) el("videoPathInput").value = "";
    showToast("실행 중인 큐에 추가", `${sources.length}개 입력을 큐 뒤에 추가했습니다.`);
    return data.items || [];
  }

  const res = await fetch("/api/batch-queues/expand", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sources, expand_playlists: true }),
  });
  const data = await res.json();
  if (!res.ok) {
    showToast("목록 확장 실패", data.detail || "경로나 URL을 확인해 주세요.", true);
    return [];
  }
  const incoming = data.items || [];
  if (state.batchQueueLocked) {
    state.batchQueueItems = [];
    state.batchQueueLocked = false;
    state.batchQueueId = null;
  }
  const existingKeys = new Set(state.batchQueueItems.map((it) => String(it.source || "").toLowerCase()));
  let addedCount = 0;
  incoming.forEach((item) => {
    const key = String(item.source || "").toLowerCase();
    if (!key || existingKeys.has(key)) return;
    existingKeys.add(key);
    state.batchQueueItems.push({ ...item, status: "queued", percent: 0, message: "대기 중" });
    addedCount += 1;
  });
  renderBatchQueueUI();
  if (clearInput && addedCount > 0 && el("videoPathInput")) el("videoPathInput").value = "";
  if (addedCount > 0) {
    showToast("일괄 큐에 추가", `${addedCount}개 영상이 대기 큐에 담겼습니다.`);
  } else if ((data.errors || []).length) {
    showToast("경로 확인 필요", data.errors[0], true);
  }
  return incoming;
}

function subscribeBatchQueueStream(queueId) {
  if (state.batchQueueEventSource) {
    state.batchQueueEventSource.close();
    state.batchQueueEventSource = null;
  }
  state.batchQueueId = queueId;
  state.batchQueueRunning = true;
  state.batchQueueLocked = true;
  el("startBtn").disabled = true;
  el("cancelBtn").disabled = false;

  const qes = new EventSource(`/api/batch-queues/${queueId}/stream`);
  state.batchQueueEventSource = qes;

  qes.onmessage = (evt) => {
    const snap = JSON.parse(evt.data);
    state.batchQueueItems = snap.items || [];
    const activeItem =
      state.batchQueueItems.find((it) => it.item_id === snap.active_item_id) ||
      state.batchQueueItems.find((it) => it.status === "running");

    if (activeItem?.job_id && activeItem.job_id !== state.currentJobId) {
      attachJobEventSource(activeItem.job_id, activeItem.source, { managedByQueue: true });
    }
    renderBatchQueueUI();

    const qStatus = snap.status || "running";
    if (qStatus === "completed" || qStatus === "partial_failed" || qStatus === "cancelled") {
      state.batchQueueRunning = false;
      qes.close();
      state.batchQueueEventSource = null;
      el("startBtn").disabled = false;
      el("cancelBtn").disabled = true;
      renderBatchQueueUI();
      showToast(
        qStatus === "completed" ? "일괄 큐 완료" : qStatus === "cancelled" ? "일괄 큐 취소됨" : "일괄 큐 일부 실패",
        `완료 ${snap.completed || 0}건 / 전체 ${snap.total || 0}건`
      );
    }
  };

  qes.onerror = () => {
    state.batchQueueRunning = false;
    qes.close();
    state.batchQueueEventSource = null;
    el("startBtn").disabled = false;
    el("cancelBtn").disabled = true;
    renderBatchQueueUI();
  };
}

async function startJob() {
  if (!localTranslationModelReady(el("translatorBackend").value)) return;
  const formats = getSelectedFormats();
  if (!formats.length) {
    await showAppAlert("최소 1개 이상의 출력 자막 포맷(.srt, .smi 등)을 선택하세요.", { title: "출력 포맷 확인" });
    return;
  }

  const rawText = (el("videoPathInput").value || "").trim();
  const rawLines = rawText
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);

  if (state.batchQueueLocked && state.batchQueueItems.length > 0 && !state.batchQueueRunning) {
    state.batchQueueItems = [];
    state.batchQueueLocked = false;
    state.batchQueueId = null;
    renderBatchQueueUI();
  }

  const hasMultiOrPlaylist =
    state.batchQueueItems.length > 0 ||
    rawLines.length > 1 ||
    rawLines.some((line) => /[?&]list=/i.test(line) || /\/playlist/i.test(line));

  if (!hasMultiOrPlaylist && rawLines.length === 1) {
    const singleInput = rawLines[0];
    // 단일 로컬 경로가 폴더일 수도 있으므로 먼저 확장 체크(단일 파일/단일 유튜브면 기존 단일 Job 경로)
    try {
      const expRes = await fetch("/api/batch-queues/expand", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sources: [singleInput], expand_playlists: true }),
      });
      if (expRes.ok) {
        const expData = await expRes.json();
        if ((expData.items || []).length > 1) {
          await expandAndAddSourcesToQueue([singleInput], { clearInput: true });
          return startJob();
        }
      }
    } catch {
      // 단일 작업으로 계속 진행
    }

    const payload = buildBatchJobPayload(singleInput, formats);
    el("startBtn").disabled = true;
    el("cancelBtn").disabled = false;
    try {
      const res = await fetch("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "작업 시작 실패");
      attachJobEventSource(data.job_id, singleInput, { managedByQueue: false });
    } catch (err) {
      await showAppAlert(err.message, { title: "작업 시작 오류", tone: "danger" });
      el("startBtn").disabled = false;
      el("cancelBtn").disabled = true;
    }
    return;
  }

  if (rawLines.length > 0) {
    await expandAndAddSourcesToQueue(rawLines, { clearInput: true });
  }
  if (!state.batchQueueItems.length) {
    await showAppAlert("영상 파일 경로, 폴더 또는 유튜브 URL을 입력하거나 큐에 추가해 주세요.", { title: "입력 확인" });
    return;
  }

  const queuePayload = {
    ...buildBatchJobPayload("", formats),
    items: state.batchQueueItems.map((it) => ({
      source: it.source,
      title: it.title || "",
      kind: it.kind || "",
      duration_sec: Number(it.duration_sec || 0),
    })),
  };

  el("startBtn").disabled = true;
  el("cancelBtn").disabled = false;
  try {
    const res = await fetch("/api/batch-queues", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(queuePayload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "일괄 큐 시작 실패");
    state.batchQueueItems = data.items || [];
    subscribeBatchQueueStream(data.queue_id);
  } catch (err) {
    await showAppAlert(err.message, { title: "일괄 큐 오류", tone: "danger" });
    el("startBtn").disabled = false;
    el("cancelBtn").disabled = true;
  }
}

async function cancelJob() {
  if (state.batchQueueRunning && state.batchQueueId) {
    await fetch(`/api/batch-queues/${state.batchQueueId}/cancel`, { method: "POST" });
    return;
  }
  if (!state.currentJobId) return;
  await fetch(`/api/jobs/${state.currentJobId}/cancel`, { method: "POST" });
}

async function browseLocalVideo(targetInputId, btnEl, onSelected) {
  btnEl.disabled = true;
  try {
    const res = await fetch("/api/system/browse-video", { method: "POST" });
    const data = await res.json();
    if (!data.cancelled && data.path) {
      el(targetInputId).value = data.path;
      onSelected(data.path);
    }
  } finally {
    btnEl.disabled = false;
  }
}

async function saveEdited() {
  if (!state.currentJobId || !state.segments.length) return;
  const formats = getSelectedFormats();
  const res = await fetch(`/api/jobs/${state.currentJobId}/export`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      segments: state.segments,
      formats,
      bilingual: el("bilingualCheck").checked,
      save_next_to_video: el("saveNextToVideo").checked,
    }),
  });
  const data = await res.json();
  if (res.ok) {
    await showAppAlert(`수정된 자막이 저장되었습니다:\n${Object.values(data.saved).join("\n")}`, { title: "저장 완료" });
  } else {
    await showAppAlert(data.detail || "저장 실패", { title: "저장 오류", tone: "danger" });
  }
}

async function muxBatchCurrentJob() {
  if (!state.currentJobId || !state.segments.length) return;
  const btn = el("batchMuxNowBtn");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "병합 중...";
  }
  try {
    const res = await fetch(`/api/jobs/${state.currentJobId}/mux`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        segments: state.segments,
        container: el("muxContainerSelect")?.value || "auto",
        bilingual: Boolean(el("bilingualCheck")?.checked),
        save_next_to_video: Boolean(el("saveNextToVideo")?.checked ?? true),
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "영상 병합 실패");
    const linksEl = el("outputLinks");
    if (linksEl && !linksEl.querySelector(".dl-link-muxed")) {
      const a = document.createElement("a");
      a.className = "dl-link dl-link-muxed";
      a.href = data.download_url || `/api/jobs/${state.currentJobId}/download/muxed`;
      a.title = data.output_path;
      a.textContent = "🎬 병합 영상 다운로드";
      linksEl.appendChild(a);
    }
    showToast("무손실 영상+자막 병합 완료", data.output_path || data.filename);
  } catch (err) {
    showToast("영상 병합 실패", err.message, true);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "🎬 영상+자막 병합";
    }
  }
}

function _extractDroppedUriPaths(dataTransfer) {
  const filePaths = [];
  const externalUrls = [];
  const rawUriList = String(dataTransfer?.getData?.("text/uri-list") || "");
  const rawPlain = String(dataTransfer?.getData?.("text/plain") || "");
  const lines = `${rawUriList}\n${rawPlain}`
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter((s) => s && !s.startsWith("#"));
  for (const line of lines) {
    if (/^file:\/\//i.test(line)) {
      try {
        let p = decodeURIComponent(line.replace(/^file:\/\//i, ""));
        if (/^\/[a-zA-Z]:/.test(p)) {
          p = p.slice(1);
        }
        p = p.replace(/\//g, "\\");
        if (p) filePaths.push(p);
      } catch {
        // URI 디코딩 실패 무시
      }
    } else if (/^https?:\/\//i.test(line)) {
      externalUrls.push(line);
    }
  }
  return { filePaths, externalUrls };
}

async function _computeFileSampleFingerprint(file, sampleBytes = 65536) {
  const size = Number(file?.size || 0);
  if (!file || !Number.isFinite(size) || size < 0 || !window.crypto?.subtle?.digest) {
    return null;
  }
  const slices = [];
  if (size <= sampleBytes * 3) {
    slices.push(await file.slice(0, size).arrayBuffer());
  } else {
    slices.push(await file.slice(0, sampleBytes).arrayBuffer());
    const mid = Math.max(0, Math.floor((size - sampleBytes) / 2));
    slices.push(await file.slice(mid, mid + sampleBytes).arrayBuffer());
    const tail = Math.max(0, size - sampleBytes);
    slices.push(await file.slice(tail, size).arrayBuffer());
  }
  const totalBytes = slices.reduce((acc, buf) => acc + buf.byteLength, 0);
  const joined = new Uint8Array(totalBytes);
  let offset = 0;
  for (const buf of slices) {
    joined.set(new Uint8Array(buf), offset);
    offset += buf.byteLength;
  }
  const hashBuf = await window.crypto.subtle.digest("SHA-256", joined);
  const sampleSha = Array.from(new Uint8Array(hashBuf))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
  return {
    filename: file.name || "video.mp4",
    size,
    sample_sha256: sampleSha,
    sample_bytes: sampleBytes,
    direct_path: typeof file.path === "string" && file.path.trim() ? file.path.trim() : null,
  };
}

function _uploadMediaFileWithProgress(file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/media/upload");
    xhr.responseType = "json";
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable && ev.total > 0 && typeof onProgress === "function") {
        onProgress(Math.min(100, Math.round((ev.loaded / ev.total) * 100)));
      }
    };
    xhr.onload = () => {
      const data = xhr.response && typeof xhr.response === "object" ? xhr.response : null;
      if (xhr.status >= 200 && xhr.status < 300 && data?.path) {
        resolve({ path: data.path, filename: data.filename || file.name });
      } else {
        reject(new Error(data?.detail || `업로드 실패 (${xhr.status})`));
      }
    };
    xhr.onerror = () => reject(new Error("네트워크 업로드 오류"));
    const form = new FormData();
    form.append("file", file);
    xhr.send(form);
  });
}

async function resolveOrUploadDroppedFiles(targetFiles, dataTransfer, statusEl) {
  const { filePaths: uriPaths } = _extractDroppedUriPaths(dataTransfer);
  const sampleItems = [];
  for (let i = 0; i < targetFiles.length; i += 1) {
    const file = targetFiles[i];
    const fp = await _computeFileSampleFingerprint(file).catch(() => null);
    if (fp) {
      if (!fp.direct_path && uriPaths.length === targetFiles.length) {
        fp.direct_path = uriPaths[i];
      }
      sampleItems.push({ index: i, file, fp });
    }
  }

  const resolvedMap = new Map();
  if (sampleItems.length) {
    if (statusEl) {
      statusEl.textContent =
        targetFiles.length > 1
          ? `로컬 원본 파일 ${targetFiles.length}개 경로 확인 중...`
          : `로컬 원본 경로 확인 중: ${targetFiles[0].name}`;
    }
    const hintPaths = [];
    if (state.liveVideoPath) hintPaths.push(state.liveVideoPath);
    const curInputPath = el("playerVideoPath")?.value?.trim();
    if (curInputPath) hintPaths.push(curInputPath);
    if (Array.isArray(state.recentServerItems)) {
      state.recentServerItems.slice(0, 24).forEach((item) => {
        if (item?.video_path) hintPaths.push(item.video_path);
      });
    }
    try {
      const res = await fetch("/api/media/resolve-local", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          items: sampleItems.map((s) => s.fp),
          hint_paths: Array.from(new Set(hintPaths)).slice(0, 48),
        }),
      });
      if (res.ok) {
        const data = await res.json();
        const resList = Array.isArray(data?.results) ? data.results : [];
        sampleItems.forEach((entry, k) => {
          const hit = resList[k];
          if (hit?.found && hit.path) {
            resolvedMap.set(entry.index, {
              path: hit.path,
              filename: hit.filename || entry.file.name,
              direct: true,
            });
          }
        });
      }
    } catch {
      // 로컬 탐색 실패 시 업로드 폴백
    }
  }

  const out = [];
  for (let i = 0; i < targetFiles.length; i += 1) {
    const directHit = resolvedMap.get(i);
    if (directHit) {
      out.push(directHit);
      continue;
    }
    const file = targetFiles[i];
    const uploaded = await _uploadMediaFileWithProgress(file, (pct) => {
      if (statusEl) {
        statusEl.textContent =
          targetFiles.length > 1
            ? `임시 업로드 중 (${i + 1}/${targetFiles.length} · ${pct}%): ${file.name}...`
            : `임시 업로드 중 (${pct}%): ${file.name}...`;
      }
    });
    out.push({ ...uploaded, direct: false });
  }
  return out;
}

function _isFileOrUriDrag(dataTransfer) {
  const types = Array.from(dataTransfer?.types || []);
  return types.includes("Files") || types.includes("text/uri-list");
}

function bindFileDropZone(zoneEl, onUploaded, { allowMultiple = false, onDropUrl = null } = {}) {
  if (!zoneEl) return;
  let dragDepth = 0;
  const setDragActive = (active) => {
    zoneEl.classList.toggle("drag-over", Boolean(active));
  };

  zoneEl.addEventListener("dragenter", (e) => {
    if (!_isFileOrUriDrag(e.dataTransfer)) return;
    e.preventDefault();
    e.stopPropagation();
    dragDepth += 1;
    setDragActive(true);
  });
  zoneEl.addEventListener("dragover", (e) => {
    if (!_isFileOrUriDrag(e.dataTransfer)) return;
    e.preventDefault();
    e.stopPropagation();
    if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
    if (!zoneEl.classList.contains("drag-over")) {
      setDragActive(true);
    }
  });
  zoneEl.addEventListener("dragleave", (e) => {
    if (!_isFileOrUriDrag(e.dataTransfer)) return;
    e.preventDefault();
    e.stopPropagation();
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0 || !e.relatedTarget) {
      dragDepth = 0;
      setDragActive(false);
    }
  });
  window.addEventListener("dragend", () => {
    dragDepth = 0;
    setDragActive(false);
  });

  const handleDataTransferDrop = async (dataTransfer) => {
    const files = Array.from(dataTransfer?.files || []);
    if (!files.length) {
      if (typeof onDropUrl === "function") {
        const { filePaths, externalUrls } = _extractDroppedUriPaths(dataTransfer);
        const directSource = filePaths[0] || externalUrls[0] || "";
        if (directSource) {
          onDropUrl(directSource);
          return true;
        }
      }
      return false;
    }
    const statusEl = zoneEl.classList.contains("live-drop-stage-wrap")
      ? el("liveStatusMessage")
      : zoneEl;
    const prevText = statusEl ? statusEl.textContent : "";
    const targetFiles = allowMultiple ? files : [files[0]];
    try {
      const resolvedList = await resolveOrUploadDroppedFiles(targetFiles, dataTransfer, statusEl);
      if (resolvedList.length) {
        if (statusEl) {
          const allDirect = resolvedList.every((item) => item.direct);
          statusEl.textContent =
            resolvedList.length > 1
              ? `${allDirect ? "바로 열기" : "불러오기 완료"}: ${resolvedList.length}개 파일`
              : `${allDirect ? "바로 열기" : "불러오기 완료"}: ${resolvedList[0].filename}`;
        }
        onUploaded(resolvedList[0].path, resolvedList[0].filename, resolvedList);
        return true;
      }
      if (statusEl) statusEl.textContent = prevText;
    } catch {
      if (statusEl) {
        statusEl.textContent = "드래그 파일 열기 실패 — '열기' 버튼을 사용해 주세요.";
      }
    }
    return false;
  };

  zoneEl.__handleDropTransfer = handleDataTransferDrop;
  zoneEl.addEventListener("drop", async (e) => {
    if (!_isFileOrUriDrag(e.dataTransfer)) return;
    e.preventDefault();
    e.stopPropagation();
    dragDepth = 0;
    setDragActive(false);
    await handleDataTransferDrop(e.dataTransfer);
  });
}

// ============================================================================
// Phase 2: 실시간 스트리밍 AI 영상 플레이어
// ============================================================================

function syncBufferModeSelection() {
  const raw = el("playerLookaheadSec")?.value || "180";
  if (raw === "full") {
    state.liveBufferMode = "full";
    state.liveLookaheadSec = 0;
  } else {
    state.liveBufferMode = "lookahead_3m";
    state.liveLookaheadSec = Number(raw || 180);
  }
  const legendEl = el("bufferHorizonLegendText");
  if (legendEl) {
    legendEl.textContent =
      state.liveBufferMode === "full"
        ? "미처리 · 스마트 전체 목표"
        : "미처리 · 선행 목표 (3분)";
  }
  syncLiveWorkUI();
  renderBufferMap();
}

const _bufferRenderCache = {
  lastPaintAt: 0,
  lastTimeLabel: "",
  lastPlayheadStyle: "",
  lastHorizonLeft: "",
  lastHorizonWidth: "",
  lastActiveKey: "",
  lastCoveredKey: "",
  lastChapterKey: "",
};

function renderBufferMap(opts = null) {
  const fromRaf = Boolean(opts && opts.fromAnimationFrame);
  const nowPerf = performance.now();
  if (fromRaf && (nowPerf - _bufferRenderCache.lastPaintAt) < 200) {
    return;
  }
  _bufferRenderCache.lastPaintAt = nowPerf;

  const video = el("liveVideo");
  const dur = state.liveDurationSec || video.duration || 0;
  const cur = video.currentTime || 0;
  const timeText = `${formatClock(cur)} / ${formatClock(dur)}`;
  if (timeText !== _bufferRenderCache.lastTimeLabel) {
    _bufferRenderCache.lastTimeLabel = timeText;
    el("liveTimeLabel").textContent = timeText;
  }
  const fallbackFill = el("bufferFallbackFill");
  const activeLayer = el("bufferActiveLayer");

  if (dur <= 0) {
    if (_bufferRenderCache.lastPlayheadStyle !== "0%") {
      _bufferRenderCache.lastPlayheadStyle = "0%";
      el("bufferPlayhead").style.left = "0%";
    }
    if (_bufferRenderCache.lastHorizonWidth !== "0%") {
      _bufferRenderCache.lastHorizonWidth = "0%";
      el("bufferHorizonBand").style.width = "0%";
    }
    if (_bufferRenderCache.lastCoveredKey !== "__empty__") {
      _bufferRenderCache.lastCoveredKey = "__empty__";
      el("bufferCoveredLayer").innerHTML = "";
    }
    if (activeLayer && _bufferRenderCache.lastActiveKey !== "__empty__") {
      _bufferRenderCache.lastActiveKey = "__empty__";
      activeLayer.innerHTML = "";
    }
    if (fallbackFill) {
      const pctFallback = Math.max(0, Math.min(100, Math.round(state.liveWorkPercent || 0)));
      fallbackFill.style.width = `${pctFallback}%`;
    }
    return;
  }

  if (fallbackFill && fallbackFill.style.width !== "0%") {
    fallbackFill.style.width = "0%";
  }

  const pct = (sec) => Math.max(0, Math.min(100, (sec / dur) * 100));
  const curPctStr = `${pct(cur).toFixed(3)}%`;
  if (curPctStr !== _bufferRenderCache.lastPlayheadStyle) {
    _bufferRenderCache.lastPlayheadStyle = curPctStr;
    el("bufferPlayhead").style.left = curPctStr;
  }

  const horizonEnd =
    state.liveBufferMode === "full"
      ? dur
      : Math.min(dur, cur + (state.liveLookaheadSec || 180));
  const hLeftStr = curPctStr;
  const hWidthStr = `${Math.max(0, pct(horizonEnd) - pct(cur)).toFixed(3)}%`;
  if (hLeftStr !== _bufferRenderCache.lastHorizonLeft) {
    _bufferRenderCache.lastHorizonLeft = hLeftStr;
    el("bufferHorizonBand").style.left = hLeftStr;
  }
  if (hWidthStr !== _bufferRenderCache.lastHorizonWidth) {
    _bufferRenderCache.lastHorizonWidth = hWidthStr;
    el("bufferHorizonBand").style.width = hWidthStr;
  }

  if (activeLayer) {
    const ac = state.liveActiveChunk;
    const activeKey =
      ac && Number(ac.end_sec) > Number(ac.start_sec)
        ? `${dur.toFixed(2)}|${Number(ac.start_sec).toFixed(2)}|${Number(ac.end_sec).toFixed(2)}`
        : "__none__";
    if (activeKey !== _bufferRenderCache.lastActiveKey) {
      _bufferRenderCache.lastActiveKey = activeKey;
      activeLayer.innerHTML = "";
      if (activeKey !== "__none__") {
        const aLeft = pct(Number(ac.start_sec));
        const aWidth = Math.max(0.6, pct(Number(ac.end_sec)) - aLeft);
        const aSpan = document.createElement("div");
        aSpan.className = "buffer-active-span";
        aSpan.style.left = `${aLeft}%`;
        aSpan.style.width = `${aWidth}%`;
        activeLayer.appendChild(aSpan);
      }
    }
  }

  const coveredSig = state.liveIntervals.length
    ? `${dur.toFixed(2)}|${state.liveIntervals.map((iv) => `${iv.start_sec.toFixed(2)}-${iv.end_sec.toFixed(2)}`).join(",")}`
    : `${dur.toFixed(2)}|0`;
  if (coveredSig !== _bufferRenderCache.lastCoveredKey) {
    _bufferRenderCache.lastCoveredKey = coveredSig;
    const layer = el("bufferCoveredLayer");
    const frag = document.createDocumentFragment();
    state.liveIntervals.forEach((iv) => {
      const left = pct(iv.start_sec);
      const width = Math.max(0.5, pct(iv.end_sec) - left);
      const span = document.createElement("div");
      span.className = "buffer-covered-span";
      span.style.left = `${left}%`;
      span.style.width = `${width}%`;
      frag.appendChild(span);
    });
    layer.replaceChildren(frag);
  }

  renderChapterTicks(dur);
  syncCurrentChapterUI(cur);
}

function getChapterDisplayTitle(ch, idx = 0) {
  const trn = String(ch?.translated_title || "").trim();
  const raw = String(ch?.title || "").trim();
  return trn || raw || `챕터 ${idx + 1}`;
}

function renderChapterTicks(dur) {
  const chLayer = el("bufferChapterLayer");
  if (!chLayer) return;
  const chapters = Array.isArray(state.liveChapters) ? state.liveChapters : [];
  const chapKey = `${Number(dur || 0).toFixed(2)}|${chapters.length}|${chapters[0]?.start_sec ?? ""}|${chapters.map((c) => c.translated_title || c.title || "").join("|")}`;
  if (chapKey === _bufferRenderCache.lastChapterKey) return;
  _bufferRenderCache.lastChapterKey = chapKey;

  chLayer.innerHTML = "";
  if (!dur || dur <= 0 || !chapters.length) {
    return;
  }
  const frag = document.createDocumentFragment();
  chapters.forEach((ch, idx) => {
    const startSec = Number(ch.start_sec || 0);
    if (startSec <= 0.5 || startSec >= dur - 0.5) return;
    const tick = document.createElement("div");
    tick.className = "buffer-chapter-tick";
    tick.style.left = `${Math.max(0, Math.min(100, (startSec / dur) * 100))}%`;
    const dispTitle = getChapterDisplayTitle(ch, idx);
    const origTitle = String(ch.title || "").trim();
    tick.title = origTitle && dispTitle !== origTitle
      ? `${formatClock(startSec)} · ${dispTitle} (${origTitle})`
      : `${formatClock(startSec)} · ${dispTitle}`;
    frag.appendChild(tick);
  });
  chLayer.replaceChildren(frag);
}

let _chapterTranslateToken = 0;

function closeChapterMenu() {
  const menu = el("liveChapterMenu");
  const btn = el("liveChapterBtn");
  if (menu) menu.classList.add("hidden");
  if (btn) btn.setAttribute("aria-expanded", "false");
}

function positionChapterMenu() {
  const menu = el("liveChapterMenu");
  const btn = el("liveChapterBtn");
  if (!menu || !btn || menu.classList.contains("hidden")) return;
  const rect = btn.getBoundingClientRect();
  const menuRect = menu.getBoundingClientRect();
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  let left = rect.left;
  if (left + menuRect.width > vw - 12) {
    left = Math.max(12, vw - menuRect.width - 12);
  }
  const spaceAbove = rect.top - 12;
  const spaceBelow = vh - rect.bottom - 12;
  let top = rect.bottom + 6;
  if (spaceBelow < Math.min(240, menuRect.height + 12) && spaceAbove > spaceBelow) {
    top = Math.max(12, rect.top - menuRect.height - 6);
  }
  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(top)}px`;
}

function renderChapterMenuList(activeIdx = 0) {
  const listEl = el("liveChapterMenuList");
  const titleEl = el("liveChapterMenuTitle");
  if (!listEl) return;
  const chapters = Array.isArray(state.liveChapters) ? state.liveChapters : [];
  if (titleEl) {
    titleEl.textContent = `유튜브 챕터 (${chapters.length}개)`;
  }
  listEl.innerHTML = "";
  chapters.forEach((ch, idx) => {
    const startSec = Number(ch.start_sec || 0);
    const disp = getChapterDisplayTitle(ch, idx);
    const orig = String(ch.title || "").trim();
    const hasDiff = Boolean(orig && disp !== orig);

    const itemBtn = document.createElement("button");
    itemBtn.type = "button";
    itemBtn.className = "chapter-menu-item";
    itemBtn.dataset.idx = String(idx);
    itemBtn.dataset.startSec = String(startSec);
    if (idx === activeIdx) itemBtn.classList.add("is-active");
    itemBtn.title = hasDiff
      ? `${formatClock(startSec)} · ${disp}\n원문: ${orig}`
      : `${formatClock(startSec)} · ${disp}`;

    const timeSpan = document.createElement("span");
    timeSpan.className = "chapter-item-time";
    timeSpan.textContent = formatClock(startSec);

    const textsWrap = document.createElement("span");
    textsWrap.className = "chapter-item-texts";

    const mainSpan = document.createElement("span");
    mainSpan.className = "chapter-item-main";
    mainSpan.textContent = disp;
    textsWrap.appendChild(mainSpan);

    if (hasDiff) {
      const subSpan = document.createElement("span");
      subSpan.className = "chapter-item-sub";
      subSpan.textContent = orig;
      textsWrap.appendChild(subSpan);
    }

    itemBtn.appendChild(timeSpan);
    itemBtn.appendChild(textsWrap);
    itemBtn.addEventListener("click", () => {
      closeChapterMenu();
      if (Number.isFinite(startSec) && startSec >= 0) {
        jumpLiveVideoTo(startSec, true);
      }
    });
    listEl.appendChild(itemBtn);
  });
}

async function translateLiveChaptersAsync(token) {
  const chapters = Array.isArray(state.liveChapters) ? state.liveChapters : [];
  if (!chapters.length) return;
  const activeSrcLang = state.liveDetectedLanguage || el("playerSourceLang")?.value || "auto";
  const targetLang = resolvePlayerTargetLangForSource(activeSrcLang);
  const needsTranslate = chapters.some((ch) => {
    const t = String(ch.title || "").trim();
    if (!t) return false;
    if (targetLang === "ko") return !/[가-힣]/.test(t);
    return /[가-힣\u3040-\u30ff\u4e00-\u9fff]/.test(t);
  });
  const badge = el("liveChapterTranslateState");
  if (!needsTranslate) {
    if (badge) badge.classList.add("hidden");
    return;
  }
  const tgtLabelMap = { ko: "한국어", en: "영어", ja: "일본어", zh: "중국어", es: "스페인어", fr: "프랑스어", de: "독일어" };
  const tgtLabel = tgtLabelMap[targetLang] || targetLang.toUpperCase();
  if (badge) {
    badge.textContent = `${tgtLabel} 번역 중...`;
    badge.classList.remove("hidden");
  }
  try {
    const translator = el("playerTranslatorBackend")?.value || "llm_local";
    const translatorModel =
      translator === "openai_compat"
        ? el("playerRemoteLlmModel")?.value.trim() || ""
        : el("playerLocalLlmModel")?.value || state.localLlmModel;
    const res = await fetch("/api/youtube/chapters/translate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        titles: chapters.map((ch) => String(ch.title || "")),
        source_lang: el("playerSourceLang")?.value || "auto",
        target_lang: targetLang,
        translator_backend: translator,
        translator_model: translatorModel,
        llm_base_url: el("playerLlmBaseUrl")?.value.trim() || "",
      }),
    });
    if (!res.ok || token !== _chapterTranslateToken) {
      if (badge && token === _chapterTranslateToken) badge.classList.add("hidden");
      return;
    }
    const data = await res.json();
    if (token !== _chapterTranslateToken) return;
    const trList = Array.isArray(data.translated_titles) ? data.translated_titles : [];
    let anyTranslated = false;
    trList.forEach((trTitle, idx) => {
      if (!state.liveChapters[idx]) return;
      const cleanTr = String(trTitle || "").trim();
      if (cleanTr && cleanTr !== state.liveChapters[idx].title) {
        state.liveChapters[idx].translated_title = cleanTr;
        anyTranslated = true;
      }
    });
    if (badge) {
      if (anyTranslated) {
        badge.textContent = "한국어 번역됨";
        badge.classList.remove("hidden");
      } else {
        badge.classList.add("hidden");
      }
    }
    _bufferRenderCache.lastChapterKey = "";
    renderChapterTicks(state.liveDurationSec || el("liveVideo")?.duration || 0);
    if (anyTranslated) {
      const curActiveIdx = Number(el("liveChapterBtn")?.dataset.activeIdx || 0);
      renderChapterMenuList(curActiveIdx);
      positionChapterMenu();
    }
    syncCurrentChapterUI(el("liveVideo")?.currentTime || 0);
  } catch {
    if (badge && token === _chapterTranslateToken) {
      badge.classList.add("hidden");
    }
  }
}

function setupChaptersForMedia(chapters) {
  _chapterTranslateToken += 1;
  const curToken = _chapterTranslateToken;
  closeChapterMenu();
  state.liveChapters = Array.isArray(chapters)
    ? chapters.map((ch, idx) => ({
        ...ch,
        title: String(ch?.title || `챕터 ${idx + 1}`),
        translated_title: String(ch?.translated_title || ""),
      }))
    : [];
  const wrap = el("liveChapterWrap");
  if (!wrap) return;

  if (!state.liveChapters.length) {
    wrap.classList.add("hidden");
    return;
  }
  wrap.classList.remove("hidden");
  _bufferRenderCache.lastChapterKey = "";
  renderChapterTicks(state.liveDurationSec || el("liveVideo")?.duration || 0);
  renderChapterMenuList(0);
  syncCurrentChapterUI(el("liveVideo")?.currentTime || 0);
  void translateLiveChaptersAsync(curToken);
}

function syncCurrentChapterUI(curSec) {
  const btn = el("liveChapterBtn");
  const btnText = el("liveChapterBtnText");
  const chapters = Array.isArray(state.liveChapters) ? state.liveChapters : [];
  if (!btn || !btnText || !chapters.length) return;
  const now = Number(curSec || 0);
  let activeIdx = 0;
  for (let i = 0; i < chapters.length; i += 1) {
    if (Number(chapters[i].start_sec || 0) <= now + 0.35) {
      activeIdx = i;
    } else {
      break;
    }
  }
  const active = chapters[activeIdx];
  if (active) {
    const disp = getChapterDisplayTitle(active, activeIdx);
    const orig = String(active.title || "").trim();
    const label = `${formatClock(active.start_sec)} · ${disp}`;
    if (btnText.textContent !== label) btnText.textContent = label;
    btn.title = orig && disp !== orig
      ? `${label}\n원문: ${orig}\n클릭해 챕터 목록 열기`
      : `${label}\n클릭해 챕터 목록 열기`;
    btn.dataset.activeIdx = String(activeIdx);
  }
  // 재생 중 매 timeupdate마다 DOM을 재생성하면 클릭 이벤트가 증발하므로 .is-active만 갱신
  el("liveChapterMenuList")?.querySelectorAll(".chapter-menu-item").forEach((item) => {
    item.classList.toggle("is-active", Number(item.dataset.idx) === activeIdx);
  });
}

function syncAutoScrollStatusUi(snap) {
  const statusEl = el("liveAutoScrollStatus");
  const resumeBtn = el("liveAutoScrollResumeBtn");
  if (!snap || !snap.enabled) {
    if (statusEl) {
      statusEl.classList.add("hidden");
      statusEl.classList.remove("is-resumed");
    }
    if (resumeBtn) {
      resumeBtn.classList.add("hidden");
      resumeBtn.classList.remove("is-resumed");
    }
    return;
  }
  if (snap.paused) {
    const sec = Math.max(1, Number(snap.remainingSec || 1));
    if (statusEl) {
      statusEl.textContent = `수동 · ${sec}초 후 자동`;
      statusEl.classList.remove("hidden", "is-resumed");
    }
    if (resumeBtn) {
      resumeBtn.textContent = `⏸ 수동 스크롤 중 · ${sec}초 후 자동 복귀 (클릭해 지금 이동)`;
      resumeBtn.classList.remove("hidden", "is-resumed");
    }
    return;
  }
  if (snap.resumeNoticeVisible) {
    if (statusEl) {
      statusEl.textContent = "▶ 자동 복귀됨";
      statusEl.classList.remove("hidden");
      statusEl.classList.add("is-resumed");
    }
    if (resumeBtn) {
      resumeBtn.textContent = "▶ 자동 스크롤로 복귀했습니다";
      resumeBtn.classList.remove("hidden");
      resumeBtn.classList.add("is-resumed");
    }
    return;
  }
  if (statusEl) {
    statusEl.classList.add("hidden");
    statusEl.classList.remove("is-resumed");
  }
  if (resumeBtn) {
    resumeBtn.classList.add("hidden");
    resumeBtn.classList.remove("is-resumed");
  }
}

function scrollToCurrentLiveCue() {
  const wrap = el("liveTranscriptWrap");
  if (!wrap || !state.liveSegments.length) return;
  if (state.liveActiveSegIndex !== null) {
    const curr = wrap.querySelector(`.transcript-card[data-index="${state.liveActiveSegIndex}"]`);
    if (curr) {
      scrollLiveCardToCenter(wrap, curr);
      return;
    }
  }
  const t = Number(el("liveVideo")?.currentTime || 0);
  scrollLiveTranscriptToTime(t, { force: true });
}

const liveAutoScrollCtrl = window.SubstreamAutoScroll.createAutoScrollController({
  resumeDelayMs: 5000,
  programmaticGuardMs: 1400,
  initialEnabled: Boolean(el("liveAutoScroll")?.checked ?? true),
  onStateChange: syncAutoScrollStatusUi,
  onResume: () => {
    if (document.activeElement?.classList?.contains("ko-editor")) return;
    scrollToCurrentLiveCue();
  },
});

let _programmaticScrollState = {
  active: false,
  targetTop: 0,
  expiresAt: 0,
};

function isLiveAutoScrollReady() {
  if (!el("liveAutoScroll")?.checked) return false;
  if (document.activeElement?.classList?.contains("ko-editor")) return false;
  return liveAutoScrollCtrl.canAutoScroll();
}

function scrollLiveCardToCenter(wrap, card) {
  if (!wrap || !card) return;
  const wrapRect = wrap.getBoundingClientRect();
  const cardRect = card.getBoundingClientRect();
  const deltaToCenter =
    cardRect.top + cardRect.height / 2 - (wrapRect.top + wrapRect.height / 2);
  const maxScrollTop = Math.max(0, wrap.scrollHeight - wrap.clientHeight);
  const targetTop = Math.max(0, Math.min(maxScrollTop, wrap.scrollTop + deltaToCenter));
  if (Math.abs(targetTop - wrap.scrollTop) < 2) {
    return;
  }
  _programmaticScrollState = {
    active: true,
    targetTop,
    expiresAt: Date.now() + 2000,
  };
  liveAutoScrollCtrl.markProgrammaticScroll(1800);
  wrap.scrollTo({
    top: targetTop,
    behavior: "smooth",
  });
}

function scrollLiveTranscriptToTime(timeSec, opts = {}) {
  if (!state.liveSegments.length) return;
  if (!opts.force && !isLiveAutoScrollReady()) return;
  if (!opts.force && state.liveActiveSegIndex !== null) return;
  const wrap = el("liveTranscriptWrap");
  const nextSeg =
    state.liveSegments.find((s) => Number(s.end_sec || 0) >= timeSec - 1.0) ||
    state.liveSegments[state.liveSegments.length - 1];
  if (!nextSeg) return;
  const card = wrap.querySelector(`.transcript-card[data-index="${nextSeg.index}"]`);
  if (card) scrollLiveCardToCenter(wrap, card);
}

const liveOverlayCtrl = createOverlayController({
  videoEl: el("liveVideo"),
  stageEl: el("liveVideoStage"),
  overlayEl: el("liveSubtitleOverlay"),
  speakerEl: el("liveOverlaySpeaker"),
  koEl: el("liveOverlayKo"),
  srcEl: el("liveOverlaySrc"),
  enabledEl: el("liveOverlayEnabled"),
  modeButtonsEl: el("liveOverlayMode"),
  modeStorageKey: "substream.overlayMode.player.v1",
  sizeEl: el("liveOverlaySize"),
  inlineFullscreenBtnEl: el("liveInlineFullscreenBtn"),
  customHud: true,
  onSyncState: () => window.__syncCustomHudControls?.(),
  getSegments: () => state.liveSegments,
  shouldShowSpeakerPrefix: (segmentsList) =>
    shouldShowOverlaySpeakerPrefix({
      segments: segmentsList,
      ttsEnabled: Boolean(el("liveTtsEnabled")?.checked ?? liveTtsDubber?.isEnabled?.()),
      ttsVoiceId: String(el("liveTtsVoice")?.value || "auto"),
      diarizationEnabled: Boolean(el("playerDiarization")?.checked ?? false),
    }),
  getOverrideSegment: (segmentsList, effectiveTime) => {
    if (!liveTtsDubber || !liveTtsDubber.isEnabled || !liveTtsDubber.isEnabled() || !Array.isArray(segmentsList)) {
      return null;
    }
    const meta = liveTtsDubber.getSpeakingSegment ? liveTtsDubber.getSpeakingSegment() : null;
    let seg = null;
    if (meta && meta.segIndex !== null && meta.segIndex !== undefined) {
      seg = segmentsList.find((s) => s && s.index === meta.segIndex) || null;
    }
    if (!seg) {
      const spkIdx = liveTtsDubber.getSpeakingSegmentIndex ? liveTtsDubber.getSpeakingSegmentIndex() : -1;
      if (spkIdx >= 0 && spkIdx < segmentsList.length) {
        seg = segmentsList[spkIdx];
      }
    }
    if (!seg) return null;
    // 음성 지연이 원 자막 종료 후 0.7초를 넘기면 낡은 자막으로 현재 장면을 가리지 않고 즉시 해제
    const tNow = Number(effectiveTime || 0);
    if (tNow < Number(seg.start_sec || 0) - 0.15 || tNow > Number(seg.end_sec || 0) + 0.70) {
      return null;
    }
    return seg;
  },
  getTimeOffsetSec: () => state.liveSubtitleOffsetSec || 0,
  isVisible: () => Boolean(el("liveVideo").getAttribute("src")),
  onFrameTick: (meta = null) => {
    renderBufferMap(meta);
    tickShadowing();
    const curVideo = el("liveVideo");
    if (curVideo && typeof liveSummaryCtrl?.syncPlaybackTime === "function") {
      liveSummaryCtrl.syncPlaybackTime(Number(curVideo.currentTime || 0));
    }
  },
  onFullscreenSettled: () => {
    const v = el("liveVideo");
    if (v) syncPairedAudioNow(!v.paused, false);
  },
  onActiveSegment: (segIndex) => {
    if (state.liveActiveSegIndex === segIndex) return;
    const wrap = el("liveTranscriptWrap");
    if (state.liveActiveSegIndex !== null) {
      const prev = wrap.querySelector(`.transcript-card[data-index="${state.liveActiveSegIndex}"]`);
      if (prev) prev.classList.remove("active-seg");
    }
    if (segIndex !== null) {
      const curr = wrap.querySelector(`.transcript-card[data-index="${segIndex}"]`);
      if (curr) {
        curr.classList.add("active-seg");
        if (isLiveAutoScrollReady()) {
          scrollLiveCardToCenter(wrap, curr);
        }
      }
    }
    state.liveActiveSegIndex = segIndex;
  },
});

function updatePlayerTranslatorFields() {
  const mode = el("playerTranslatorBackend").value;
  el("playerLlmExtraBox").classList.toggle("hidden", mode !== "openai_compat");
  el("playerLocalModelBox")?.classList.toggle("hidden", mode !== "llm_local");
}

const TTS_PREFS_STORAGE_KEY = "substream.ttsPrefs.v1";
const TTS_ENGINE_VOICE_OPTIONS = {
  supertonic: [
    { value: "auto", label: "자동 (남·여 매칭)" },
    { value: "F1", label: "여성 F1 (차분)" },
    { value: "F2", label: "여성 F2 (또렷)" },
    { value: "F3", label: "여성 F3 (부드러움)" },
    { value: "F4", label: "여성 F4 (밝음)" },
    { value: "F5", label: "여성 F5 (활기)" },
    { value: "M1", label: "남성 M1 (차분)" },
    { value: "M2", label: "남성 M2 (또렷)" },
    { value: "M3", label: "남성 M3 (부드러움)" },
    { value: "M4", label: "남성 M4 (중저음)" },
    { value: "M5", label: "남성 M5 (묵직함)" },
  ],
  qwen3: [
    { value: "auto", label: "자동 (성별·음색 매칭)" },
    { value: "sohee", label: "여성 소희 (차분·한국어)" },
    { value: "serena", label: "여성 세레나 (부드러움)" },
    { value: "vivian", label: "여성 비비안 (선명함)" },
    { value: "ryan", label: "남성 라이언 (중저음)" },
    { value: "dylan", label: "남성 딜런 (자연스러움)" },
    { value: "aiden", label: "남성 에이든 (또렷함)" },
  ],
  qwen3_clone: [
    { value: "clone", label: "원본 화자 자동 복제" },
  ],
};

let liveTtsDubber = null;
let liveTtsTickTimer = null;
let syncTtsMixerUI = null;

function normalizeTtsEngineChoice(engine) {
  const clean = String(engine || "supertonic").trim().toLowerCase();
  if (clean === "qwen3" || clean === "qwen3_clone") return clean;
  return "supertonic";
}

function populateTtsVoiceOptions(voiceSel, engineId, preferredVoiceId = "auto") {
  if (!voiceSel) return "auto";
  const eng = normalizeTtsEngineChoice(engineId);
  const items = TTS_ENGINE_VOICE_OPTIONS[eng] || TTS_ENGINE_VOICE_OPTIONS.supertonic;
  voiceSel.innerHTML = "";
  items.forEach((opt) => {
    const o = document.createElement("option");
    o.value = opt.value;
    o.textContent = opt.label;
    voiceSel.appendChild(o);
  });
  const allowed = new Set(items.map((x) => x.value));
  let chosen = String(preferredVoiceId || "").trim();
  if (!allowed.has(chosen)) {
    chosen = items[0].value;
  }
  voiceSel.value = chosen;
  voiceSel.disabled = eng === "qwen3_clone";
  voiceSel.title =
    eng === "qwen3_clone"
      ? "원음 클론 모드에서는 영상 속 화자(S1/S2)의 목소리를 자동 복제합니다"
      : "더빙 성우 목소리 (자동 시 화자 성별·음색 자동 배정)";
  return chosen;
}

const TTS_MIXER_DEFAULT_VOLUME = 1.3;
const TTS_MIXER_DEFAULT_DUCK = 0.15;
const TTS_MIXER_PRESETS = {
  dub_only: { ttsVolume: 1.45, duckLevel: 0.0 },
  balanced: { ttsVolume: 1.3, duckLevel: 0.15 },
  blend: { ttsVolume: 1.15, duckLevel: 0.35 },
  study: { ttsVolume: 1.0, duckLevel: 0.65 },
};

function normalizeTtsVolume(rawValue) {
  const num = Number(rawValue);
  if (!Number.isFinite(num)) return TTS_MIXER_DEFAULT_VOLUME;
  const clamped = Math.max(0, Math.min(2.0, num));
  return Math.round(clamped * 20) / 20;
}

function normalizeTtsDuckLevel(rawValue) {
  const num = Number(rawValue);
  if (!Number.isFinite(num)) return TTS_MIXER_DEFAULT_DUCK;
  const clamped = Math.max(0, Math.min(1.0, num));
  return Math.round(clamped * 20) / 20;
}

function loadTtsPrefs() {
  try {
    const parsed = JSON.parse(localStorage.getItem(TTS_PREFS_STORAGE_KEY) || "{}");
    const engine = normalizeTtsEngineChoice(parsed.engine);
    const items = TTS_ENGINE_VOICE_OPTIONS[engine] || TTS_ENGINE_VOICE_OPTIONS.supertonic;
    const allowed = new Set(items.map((x) => x.value));
    const migratedVoice = parsed.v >= 2
      ? String(parsed.voiceId || items[0].value)
      : (!parsed.voiceId || parsed.voiceId === "F1" ? "auto" : String(parsed.voiceId));
    const voiceId = allowed.has(migratedVoice) ? migratedVoice : items[0].value;
    return {
      v: 4,
      enabled: Boolean(parsed.enabled),
      engine,
      voiceId,
      speed: Number(parsed.speed || 1.08),
      ttsVolume: parsed.ttsVolume !== undefined ? normalizeTtsVolume(parsed.ttsVolume) : TTS_MIXER_DEFAULT_VOLUME,
      duckLevel: parsed.duckLevel !== undefined ? normalizeTtsDuckLevel(parsed.duckLevel) : TTS_MIXER_DEFAULT_DUCK,
    };
  } catch {
    return {
      v: 4,
      enabled: false,
      engine: "supertonic",
      voiceId: "auto",
      speed: 1.08,
      ttsVolume: TTS_MIXER_DEFAULT_VOLUME,
      duckLevel: TTS_MIXER_DEFAULT_DUCK,
    };
  }
}

function saveTtsPrefs(prefs) {
  try {
    localStorage.setItem(TTS_PREFS_STORAGE_KEY, JSON.stringify({ ...prefs, v: 4 }));
  } catch {
    // 무시
  }
}

function isAutoTtsRequested() {
  const chk = el("liveTtsEnabled");
  const engineSel = el("liveTtsEngine");
  const voiceSel = el("liveTtsVoice");
  if (chk) {
    const eng = normalizeTtsEngineChoice(engineSel?.value);
    const voice = String(voiceSel?.value || "auto").trim().toLowerCase();
    return Boolean(chk.checked && (voice === "auto" || voice === "clone" || eng === "qwen3_clone"));
  }
  const prefs = loadTtsPrefs();
  return Boolean(
    prefs.enabled &&
      (String(prefs.voiceId || "auto").toLowerCase() === "auto" || prefs.engine === "qwen3_clone")
  );
}

let speakerBackfillPollTimer = null;

function stopSpeakerBackfillPoll() {
  if (speakerBackfillPollTimer) {
    clearTimeout(speakerBackfillPollTimer);
    speakerBackfillPollTimer = null;
  }
}

function applySpeakerUpdatesList(updates) {
  if (!Array.isArray(updates) || !updates.length) return false;
  let updated = false;
  updates.forEach((u) => {
    const existing = state.liveSegments.find((s) => s.index === u.index);
    if (!existing) return;
    const nextStart = u.start_sec !== undefined ? Number(u.start_sec) : Number(existing.start_sec);
    const nextEnd = u.end_sec !== undefined ? Number(u.end_sec) : Number(existing.end_sec);
    const nextOnset =
      u.speech_onset_sec !== undefined && u.speech_onset_sec !== null
        ? Number(u.speech_onset_sec)
        : existing.speech_onset_sec;
    const timingChanged =
      Math.abs(nextStart - Number(existing.start_sec)) >= 0.005 ||
      Math.abs(nextEnd - Number(existing.end_sec)) >= 0.005 ||
      nextOnset !== existing.speech_onset_sec;
    const speakerChanged =
      existing.speaker !== (u.speaker || "") ||
      existing.speaker_gender !== (u.speaker_gender || "") ||
      existing.voice_id !== (u.voice_id || "");
    if (speakerChanged || timingChanged) {
      upsertLiveTranscriptCard({
        ...existing,
        start_sec: nextStart,
        end_sec: nextEnd,
        ...(nextOnset !== undefined && nextOnset !== null ? { speech_onset_sec: nextOnset } : {}),
        speaker: u.speaker || existing.speaker || "",
        speaker_gender: u.speaker_gender || existing.speaker_gender || "",
        voice_id: u.voice_id || existing.voice_id || "",
      });
      updated = true;
    }
  });
  if (updated) {
    liveOverlayCtrl.sync();
    liveTtsDubber?.refreshPrefetch?.();
  }
  return updated;
}

function scheduleSpeakerBackfillPoll(sessionId, attempt = 0) {
  stopSpeakerBackfillPoll();
  if (!sessionId || state.liveSessionId !== sessionId || attempt >= 90) return;
  speakerBackfillPollTimer = setTimeout(async () => {
    speakerBackfillPollTimer = null;
    if (!sessionId || state.liveSessionId !== sessionId) return;
    try {
      const res = await fetch(`/api/player/sessions/${encodeURIComponent(sessionId)}/speakers`);
      if (!res.ok) return;
      const data = await res.json();
      applySpeakerUpdatesList(data?.segments || []);
      if (data?.backfill_running) {
        scheduleSpeakerBackfillPoll(sessionId, attempt + 1);
      }
    } catch {
      // 일시 네트워크 오류 무시
    }
  }, 850);
}

function ensureActiveSessionSpeakerAnalysis(forceEnable = false) {
  const sid = state.liveSessionId;
  if (!sid || (!forceEnable && !isAutoTtsRequested() && !el("playerDiarization")?.checked)) return;
  const mode = el("playerDiarizationMode")?.value || "gender_fixed";
  fetch(
    `/api/player/sessions/${encodeURIComponent(sid)}/enable-speaker-analysis?mode=${encodeURIComponent(mode)}`,
    {
      method: "POST",
    }
  )
    .then((res) => (res.ok ? res.json() : null))
    .then((data) => {
      if (!data || state.liveSessionId !== sid) return;
      if (!state.liveEventSource && (data.backfill_scheduled || Number(data.pending_segments || 0) > 0)) {
        scheduleSpeakerBackfillPoll(sid, 0);
      } else if (data.speakers) {
        fetch(`/api/player/sessions/${encodeURIComponent(sid)}/speakers`)
          .then((r) => (r.ok ? r.json() : null))
          .then((spkData) => {
            if (spkData?.segments) applySpeakerUpdatesList(spkData.segments);
          })
          .catch(() => {});
      }
    })
    .catch(() => {});
}

function syncLiveTtsForSourceLang(langCode, effectiveTargetOverride = null) {
  const baseLang = String(langCode || "").split("-")[0].trim().toLowerCase();
  const ttsChk = el("liveTtsEnabled");
  const ttsSubBox = el("liveTtsSubControls");
  const effTarget =
    baseLang === "ko"
      ? String(effectiveTargetOverride || getEffectiveKoreanTargetLang()).split("-")[0].trim().toLowerCase() || "ko"
      : "ko";
  if (typeof liveTtsDubber !== "undefined" && liveTtsDubber) {
    liveTtsDubber.updateConfig({ lang: effTarget });
  }
  if (!ttsChk) return;

  if (baseLang === "ko" && effTarget === "ko") {
    if (ttsChk.checked && !state.liveTtsManualKoreanOverride) {
      state.liveTtsAutoPausedForKorean = true;
      ttsChk.checked = false;
      if (ttsSubBox) ttsSubBox.classList.add("hidden");
      if (typeof liveTtsDubber !== "undefined" && liveTtsDubber) {
        liveTtsDubber.setEnabled(false);
        syncTtsTickTimer();
      }
      liveOverlayCtrl.sync();
      syncLiveSpeakerBadges();
      syncSettingsTtsMirrors();
      showToast(
        "한국어 영상 감지",
        "원음 보호를 위해 AI 더빙을 일시 중지했습니다. 타국어(영어 등) 더빙을 원하면 설정에서 켤 수 있습니다."
      );
    }
    return;
  }

  const wantsForeignKoDubbing = baseLang === "ko" && effTarget !== "ko";
  if (
    ((baseLang && baseLang !== "auto") && state.liveTtsAutoPausedForKorean) ||
    (wantsForeignKoDubbing && state.liveTtsAutoPausedForKorean)
  ) {
    state.liveTtsAutoPausedForKorean = false;
    ttsChk.checked = true;
    if (ttsSubBox) ttsSubBox.classList.remove("hidden");
    const dubber = ensureTtsDubber();
    if (dubber) {
      dubber.updateConfig({ lang: effTarget });
      dubber.setEnabled(true);
      syncTtsTickTimer();
      if (isAutoTtsRequested()) {
        ensureActiveSessionSpeakerAnalysis();
      }
    }
    liveOverlayCtrl.sync();
    syncLiveSpeakerBadges();
    syncSettingsTtsMirrors();
  }
}

function renderTtsStatusBadge(statusObj) {
  const badge = el("liveTtsStatusBadge");
  if (!badge || !statusObj) return;
  badge.textContent = statusObj.text || "대기";
  badge.title = statusObj.detail || "";
  badge.classList.toggle("is-hd", statusObj.phase === "speaking" || statusObj.phase === "ready");
  badge.classList.toggle("is-switching", statusObj.phase === "loading" || statusObj.phase === "synth");
  badge.classList.toggle("is-error", statusObj.phase === "error");
}

function ensureTtsDubber() {
  if (liveTtsDubber || !window.SubstreamTtsDubber) return liveTtsDubber;
  const prefs = loadTtsPrefs();
  liveTtsDubber = window.SubstreamTtsDubber.createTtsDubber({
    getVideo: () => el("liveVideo"),
    getPairedAudio: () => el("livePairedAudio"),
    isPairedAudioActive: () => Boolean(state.livePairedAudioActive),
    getSegments: () => state.liveSegments || [],
    getSubtitleOffsetSec: () => Number(state.liveSubtitleOffsetSec || 0),
    getSessionId: () => state.liveSessionId || "",
    enabled: false, // 페이지 최초 로드는 항상 대기 후 사용자/초기화 시 활성화
    engine: prefs.engine,
    voiceId: prefs.voiceId,
    lang: resolvePlayerTargetLangForSource(state.liveDetectedLanguage || el("playerSourceLang")?.value || "auto"),
    speed: prefs.speed,
    ttsVolume: prefs.ttsVolume,
    duckLevel: prefs.duckLevel,
    onStatus: renderTtsStatusBadge,
    onError: (msg) => showToast("AI 더빙 오류", msg, true),
    onSpeakingChange: () => {
      if (liveOverlayCtrl && typeof liveOverlayCtrl.sync === "function") {
        liveOverlayCtrl.sync();
      }
    },
  });
  return liveTtsDubber;
}

function syncTtsTickTimer() {
  const active = Boolean(liveTtsDubber?.isEnabled?.());
  if (active && !liveTtsTickTimer) {
    liveTtsTickTimer = setInterval(() => liveTtsDubber?.tick(), 45);
  } else if (!active && liveTtsTickTimer) {
    clearInterval(liveTtsTickTimer);
    liveTtsTickTimer = null;
  }
}

/**
 * 페어링 원어 오디오(<audio>) 및 실시간 AI 더빙(TTS) 사용 시 통합 WebAudio Gain 그래프를 통해
 * 내장 트랙 차단 및 더빙 발화 중 원음 오토 더킹(Auto-Ducking)을 제어합니다.
 */
function syncVideoInternalAudioRouting() {
  const dubber = ensureTtsDubber();
  if (dubber) {
    dubber.syncMediaRouting();
  }
  syncMuteButtonUI();
}

function syncPairedAudioNow(forcePlay = false, forceSeek = false) {
  const video = el("liveVideo");
  const audio = el("livePairedAudio");
  if (!video || !audio || !state.livePairedAudioActive || !audio.getAttribute("src")) return;
  if (performance.now() < (window.__substreamFsGuardUntil || 0) && video.paused && !forcePlay) {
    return;
  }
  window.SubstreamPlayerAudio.syncPaired(video, audio, forcePlay, forceSeek);
}

function syncLiveStageEmptyState() {
  const stageEl = el("liveVideoStage");
  const video = el("liveVideo");
  if (!stageEl || !video) return;
  const hasSrc = Boolean(video.getAttribute("src"));
  stageEl.classList.toggle("is-empty", !hasSrc);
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
    const resumeAt = Math.max(0, Number(video.currentTime || 0));
    const wasPlaying = !video.paused;
    destroyLiveHlsPlayer();
    state.ytHlsUrl = "";
    video.src = buildMediaPreviewSrc(videoPath, mediaMeta?.preview_url || null);
    video.load();
    attachPairedAudioMeta(video, el("livePairedAudio"), mediaMeta);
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
    showToast("안정 스트림으로 전환", "HLS 스트림 응답이 지연되어 표준 스트림으로 전환했습니다.");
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
  const autoSuffix = activeId ? `자동 (${activeVar?.label || activeId})` : "자동 (최적)";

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

  if (switchingLabel) {
    badge.textContent = `${switchingLabel} 버퍼링…`;
    badge.classList.remove("hidden", "is-hd");
    badge.classList.add("is-switching");
  } else if (activeId) {
    badge.textContent = activeVar?.label || activeId;
    badge.classList.remove("hidden", "is-switching");
    badge.classList.toggle("is-hd", Number(activeVar?.height || 0) >= 720);
  } else {
    badge.classList.add("hidden");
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
        showToast(`유튜브 화질: ${nextLabel}`, "HLS 적응형 버퍼를 즉시 전환했습니다.");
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
        "화질 전환 실패",
        `${targetVariant.label || targetVariant.id} 스트림을 바로 불러오지 못했습니다. 기존 화질을 유지합니다.`,
        true
      );
    }
    return false;
  }

  await preparePairedAudioForVariant(targetVariant);
  if (token !== state.ytSwitchToken) return false;

  const resumePos = Math.max(0, Number(video.currentTime || 0));
  const wasPlaying = !video.paused && !video.ended;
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
  video.src = targetUrl;
  video.load();
  await swapReady;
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
      reason === "upgrade" ? "자동 고화질 전환" : "화질 변경 완료",
      `${targetVariant.label || targetVariant.id} 화질로 전환되었습니다.`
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
  if (state.ytHlsInstance) return;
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

function syncPlayerExportButtons({ disabled = null, ready = null } = {}) {
  ["playerExportMenuBtn", "playerExportSmiBtn", "playerExportSrtBtn", "playerMuxVideoBtn"].forEach((id) => {
    const btn = el(id);
    if (!btn) return;
    if (disabled !== null) btn.disabled = Boolean(disabled);
    if (ready !== null) btn.classList.toggle("is-ready", Boolean(ready));
  });
  syncLiveSaveButtonUI();
  syncLiveUndoButtonUI();
}

function syncLiveUndoButtonUI() {
  const btn = el("liveUndoEditBtn");
  if (!btn) return;
  const hasSegs = Array.isArray(state.liveSegments) && state.liveSegments.length > 0;
  const depth = Array.isArray(state.liveUndoStack) ? state.liveUndoStack.length : 0;
  btn.classList.toggle("hidden", !hasSegs);
  btn.disabled = !hasSegs || depth === 0 || Boolean(state.liveSavingEdits);
  btn.textContent = depth > 0 ? `↶ 되돌리기 (${depth})` : "↶ 되돌리기";
}

function syncLiveSaveButtonUI() {
  const btn = el("liveSaveEditsBtn");
  if (!btn) return;
  const hasSegs = Array.isArray(state.liveSegments) && state.liveSegments.length > 0;
  const exportSid = state.liveSessionId || state.liveExportSessionId;
  btn.classList.toggle("hidden", !hasSegs);
  btn.disabled = !hasSegs || !exportSid || state.liveSavingEdits;
  const dirtyCount = state.livePendingEdits ? state.livePendingEdits.size : 0;
  btn.classList.toggle("is-dirty", dirtyCount > 0 && !state.liveSavingEdits);
  btn.classList.toggle("is-saved", dirtyCount === 0 && Boolean(state.liveHasSavedState) && !state.liveSavingEdits);
  if (state.liveSavingEdits) {
    btn.textContent = "저장 중...";
  } else if (dirtyCount > 0) {
    btn.textContent = `● 교정 저장 (${dirtyCount})`;
  } else if (state.liveHasSavedState) {
    btn.textContent = "✓ 저장됨";
  } else {
    btn.textContent = "교정 저장";
  }
  syncLiveUndoButtonUI();
}

function captureSwapSnapshot(video) {
  const canvas = el("liveSwapSnapshotCanvas");
  if (!canvas || !video || !video.videoWidth || !video.videoHeight || video.readyState < 2) {
    return false;
  }
  try {
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    const ctx = canvas.getContext("2d");
    if (!ctx) return false;
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    canvas.classList.remove("hidden", "is-fading");
    clearTimeout(state.ytSnapshotTimer);
    state.ytSnapshotTimer = setTimeout(() => clearSwapSnapshot(true), 3500);
    return true;
  } catch {
    return false;
  }
}

function clearSwapSnapshot(immediate = false) {
  const canvas = el("liveSwapSnapshotCanvas");
  clearTimeout(state.ytSnapshotTimer);
  state.ytSnapshotTimer = null;
  if (!canvas) return;
  if (immediate) {
    canvas.classList.add("hidden");
    canvas.classList.remove("is-fading");
    return;
  }
  if (!canvas.classList.contains("hidden")) {
    canvas.classList.add("is-fading");
    setTimeout(() => {
      canvas.classList.add("hidden");
      canvas.classList.remove("is-fading");
    }, 170);
  }
}

function setLiveSubtitleOffset(nextOffsetSec, { silent = false } = {}) {
  const clamped = Math.max(-30, Math.min(30, Math.round((Number(nextOffsetSec) || 0) * 10) / 10));
  state.liveSubtitleOffsetSec = Object.is(clamped, -0) ? 0 : clamped;
  const resetBtn = el("liveSyncResetBtn");
  if (resetBtn) {
    const sign = state.liveSubtitleOffsetSec > 0 ? "+" : "";
    resetBtn.textContent = `${sign}${state.liveSubtitleOffsetSec.toFixed(1)}s`;
    resetBtn.classList.toggle("is-shifted", Math.abs(state.liveSubtitleOffsetSec) >= 0.05);
  }
  refreshLiveTranscriptTimestamps();
  liveOverlayCtrl.sync();
  if (!silent) {
    const msg =
      state.liveSubtitleOffsetSec === 0
        ? "자막 싱크가 0.0초(기본값)로 초기화되었습니다."
        : `자막 싱크 오프셋: ${state.liveSubtitleOffsetSec > 0 ? "+" : ""}${state.liveSubtitleOffsetSec.toFixed(1)}초`;
    showToast("자막 싱크 조정", msg);
  }
}

function refreshLiveTranscriptTimestamps() {
  const wrap = el("liveTranscriptWrap");
  if (!wrap) return;
  const off = state.liveSubtitleOffsetSec || 0;
  wrap.querySelectorAll(".transcript-card").forEach((card) => {
    const startBase = Number(card.dataset.startSec || 0);
    const endBase = Number(card.dataset.endSec || startBase + 1);
    const span = card.querySelector(".time-btn span");
    if (span) {
      const s = Math.max(0, startBase + off);
      const e = Math.max(s + 0.2, endBase + off);
      span.textContent = `${formatClock(s)} → ${formatClock(e)}`;
    }
  });
}

function isMultiSourceOrPlaylistInput(rawText) {
  const text = String(rawText || "").trim();
  if (!text) return false;
  if (text.includes("\n")) return true;
  if (/youtube\.com\/playlist\b/i.test(text)) return true;
  // 로컬 디렉토리 경로(확장자 없음 + 파일 구분자 포함) 판별
  if (!/^https?:\/\//i.test(text) && (/^[a-zA-Z]:[\\/]/.test(text) || text.startsWith("/"))) {
    const lastSeg = text.split(/[\\/]/).pop() || "";
    if (!lastSeg || !/\.[a-z0-9]{2,5}$/i.test(lastSeg)) return true;
  }
  return false;
}

function extractYouTubePlaylistParam(rawUrl) {
  try {
    const u = new URL(String(rawUrl || "").trim());
    const listId = u.searchParams.get("list") || "";
    if (!listId) return "";
    const isPlaylistPage = u.pathname.startsWith("/playlist");
    if (listId.startsWith("RD") && !isPlaylistPage) return "";
    return listId;
  } catch {
    return "";
  }
}

function extractYouTubeVideoIdClient(rawUrl) {
  try {
    const u = new URL(String(rawUrl || "").trim());
    if (u.hostname.includes("youtu.be")) {
      return u.pathname.replace(/^\/+/, "").split("/")[0] || "";
    }
    return u.searchParams.get("v") || "";
  } catch {
    return "";
  }
}

function syncPlaylistBarUI() {
  const bar = el("livePlaylistBar");
  const sel = el("livePlaylistSelect");
  const counter = el("livePlaylistCounter");
  const prevBtn = el("livePrevEpBtn");
  const nextBtn = el("liveNextEpBtn");
  if (!bar || !sel) return;

  const list = Array.isArray(state.livePlaylist) ? state.livePlaylist : [];
  if (!list.length) {
    bar.classList.add("hidden");
    sel.innerHTML = "";
    return;
  }

  bar.classList.remove("hidden");
  sel.innerHTML = "";
  list.forEach((item, idx) => {
    const opt = document.createElement("option");
    opt.value = String(idx);
    opt.textContent = `${idx + 1}. ${item.title || item.source}`;
    sel.appendChild(opt);
  });

  const idx = Math.max(0, Math.min(list.length - 1, state.livePlaylistIndex >= 0 ? state.livePlaylistIndex : 0));
  state.livePlaylistIndex = idx;
  sel.value = String(idx);
  if (counter) counter.textContent = `${idx + 1} / ${list.length}`;
  if (prevBtn) prevBtn.disabled = idx <= 0;
  if (nextBtn) nextBtn.disabled = idx >= list.length - 1;
}

async function playPlaylistIndex(index) {
  const list = Array.isArray(state.livePlaylist) ? state.livePlaylist : [];
  if (index < 0 || index >= list.length) return false;
  clearTimeout(state.liveNextUpTimer);
  state.liveNextUpTimer = null;
  state.livePlaylistIndex = index;
  syncPlaylistBarUI();
  const target = list[index];
  if (target?.source) {
    await loadAndStartLiveVideo(target.source, { keepPlaylist: true });
    return true;
  }
  return false;
}

async function expandPlayerPlaylist(sources, { preferredVideoId = "", autoplay = true } = {}) {
  try {
    const res = await fetch("/api/batch-queues/expand", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        sources: Array.isArray(sources) ? sources : [String(sources || "")],
        recursive: false,
        expand_playlists: true,
        max_items: 100,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "연속 재생 목록을 불러오지 못했습니다.");
    const items = Array.isArray(data.items) ? data.items : [];
    if (!items.length) {
      if (autoplay) {
        const errMsg = (data.errors || [])[0] || "재생 가능한 영상을 찾지 못했습니다.";
        showToast("목록 비어 있음", errMsg, true);
      }
      return false;
    }

    state.livePlaylist = items;
    let startIdx = 0;
    if (preferredVideoId) {
      const matched = items.findIndex(
        (it) => extractYouTubeVideoIdClient(it.source) === preferredVideoId
      );
      if (matched >= 0) startIdx = matched;
    }
    state.livePlaylistIndex = startIdx;
    syncPlaylistBarUI();

    if (autoplay) {
      await loadAndStartLiveVideo(items[startIdx].source, { keepPlaylist: true });
    } else {
      showToast("연속 시청 목록 준비 완료", `${items.length}편이 대기열에 등록되었습니다.`);
    }
    return true;
  } catch (err) {
    if (autoplay) showToast("목록 로드 실패", err.message, true);
    return false;
  }
}

async function prepareAndAttachLocalPreview(video, videoPath, prepToken) {
  const previewSrc = buildMediaPreviewSrc(videoPath);
  const applySrcNow = (shouldAutoPlay = false) => {
    if (state.liveVideoPath !== videoPath || state.livePreviewPrepToken !== prepToken) return;
    if (video.getAttribute("src") !== previewSrc) {
      video.src = previewSrc;
      video.load();
    }
    if (shouldAutoPlay || state.livePendingPreviewPlay) {
      state.livePendingPreviewPlay = false;
      video.play().catch(() => {});
    }
    syncLiveStageEmptyState();
    liveOverlayCtrl.sync();
  };

  try {
    const statUrl = `/api/media/preview/status?path=${encodeURIComponent(videoPath)}`;
    const statRes = await fetch(statUrl);
    if (!statRes.ok) {
      applySrcNow(false);
      return;
    }
    let info = await statRes.json();
    if (info.state === "ready") {
      applySrcNow(false);
      return;
    }

    // 대용량 리먹스·B-프레임 PTS 보정이 필요한 경우 진행률을 표시하며 백그라운드 완료 대기
    state.livePendingPreviewPlay = true;
    const prepRes = await fetch(`/api/media/preview/prepare?path=${encodeURIComponent(videoPath)}`, {
      method: "POST",
    });
    if (prepRes.ok) {
      info = await prepRes.json();
    }
    const started = Date.now();
    while (
      (info.state === "running" || info.state === "needed") &&
      state.liveVideoPath === videoPath &&
      state.livePreviewPrepToken === prepToken &&
      Date.now() - started < 15 * 60 * 1000
    ) {
      const statusEl = el("liveStatusMessage");
      if (statusEl && info.message) {
        statusEl.textContent = `영상 프레임·컨테이너 호환 최적화: ${info.message}`;
      }
      await sleep(350);
      const pollRes = await fetch(statUrl);
      if (!pollRes.ok) break;
      info = await pollRes.json();
    }
    applySrcNow(info.state === "ready");
  } catch {
    applySrcNow(false);
  }
}

function attachLiveVideo(videoPath, mediaMeta = null) {
  if (!videoPath) return false;
  const video = el("liveVideo");
  const pairedAudio = el("livePairedAudio");
  const changed = state.liveVideoPath !== videoPath;
  if (changed) {
    state.liveVideoPath = videoPath;
    state.livePreviewPrepToken = (state.livePreviewPrepToken || 0) + 1;
    state.livePendingPreviewPlay = false;
    state.liveMediaTitle =
      (mediaMeta && mediaMeta.title) || (videoPath ? String(videoPath).split(/[\\/]/).pop() : "");
    state.liveExportSessionId = null;
    state.liveDurationSec = mediaMeta?.duration_sec ? Number(mediaMeta.duration_sec) : 0;
    state.liveIntervals = [];
    clearTimeout(state.liveNextUpTimer);
    state.liveNextUpTimer = null;
    clearSwapSnapshot(true);
    liveTtsDubber?.resetMedia();
    setLiveSubtitleOffset(0, { silent: true });
    video.pause();
    video.dataset.h264FallbackApplied = "";
    video.dataset.ytAutoFallbackApplied = "";
    const hlsUrl = String(mediaMeta?.hls_url || "").trim();
    const hlsAttached = Boolean(hlsUrl && attachLiveHlsStream(video, videoPath, hlsUrl, mediaMeta));
    if (!hlsAttached) {
      destroyLiveHlsPlayer();
      state.ytHlsUrl = "";
      if (!isYouTubeUrl(videoPath) && !mediaMeta?.preview_url) {
        video.removeAttribute("src");
        video.load();
        void prepareAndAttachLocalPreview(video, videoPath, state.livePreviewPrepToken);
      } else {
        video.src = buildMediaPreviewSrc(videoPath, mediaMeta?.preview_url || null);
        video.load();
      }
    }
    attachPairedAudioMeta(video, pairedAudio, hlsAttached ? null : mediaMeta);
    setupYouTubeQualityForMedia(videoPath, mediaMeta);
    setupChaptersForMedia(mediaMeta?.chapters || []);
    state.liveYoutubeSubtitleInfo = mediaMeta?.subtitle_info || null;
    rebuildLiveTranscript([]);
    setBufferedAheadLabel(0);
    setLiveStatusBadge("idle");
    el("liveStatusMessage").textContent = mediaMeta?.title
      ? `YouTube 준비 완료: ${mediaMeta.title} — 자동으로 실시간 자막을 시작합니다...`
      : "새 영상 준비 완료 — 자동으로 실시간 자막을 시작합니다...";
    syncPlayerExportButtons({ ready: false });
    syncPlayerReprocessBtn();
  } else {
    if (mediaMeta?.duration_sec && !state.liveDurationSec) {
      state.liveDurationSec = Number(mediaMeta.duration_sec);
    }
    if (mediaMeta?.subtitle_info) {
      state.liveYoutubeSubtitleInfo = mediaMeta.subtitle_info;
    }
    if (mediaMeta) {
      const hlsUrl = String(mediaMeta?.hls_url || "").trim();
      const hlsAttached = Boolean(
        hlsUrl && (state.ytHlsSourceUrl === hlsUrl || attachLiveHlsStream(video, videoPath, hlsUrl, mediaMeta))
      );
      attachPairedAudioMeta(video, pairedAudio, hlsAttached ? null : mediaMeta);
      if (!state.ytQualities.length && mediaMeta?.qualities?.length) {
        setupYouTubeQualityForMedia(videoPath, mediaMeta);
      }
    }
  }
  disableNativeTracks(video);
  syncLiveStageEmptyState();
  liveOverlayCtrl.sync();
  renderBufferMap();
  syncPlayerPathDisplay();
  return changed;
}

async function loadAndStartLiveVideo(videoPath, opts = {}) {
  const cleanPath = (videoPath || "").trim();
  if (!cleanPath) return;
  const forceReplace = Boolean(opts.forceReplace);
  if (!forceReplace && (state.liveStarting || state.liveResolving)) return;

  const loadToken = (state.liveLoadToken || 0) + 1;
  state.liveLoadToken = loadToken;
  if (forceReplace) {
    state.liveStarting = false;
    state.liveResolving = false;
  }

  if (!opts.keepPlaylist && isMultiSourceOrPlaylistInput(cleanPath)) {
    const rawLines = cleanPath.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    const expandedOk = await expandPlayerPlaylist(rawLines, { autoplay: true });
    if (expandedOk) return;
  }
  if (loadToken !== state.liveLoadToken) return;

  if (!opts.keepPlaylist) {
    const plistId = extractYouTubePlaylistParam(cleanPath);
    if (plistId) {
      const vidId = extractYouTubeVideoIdClient(cleanPath);
      expandPlayerPlaylist([`https://www.youtube.com/playlist?list=${encodeURIComponent(plistId)}`], {
        preferredVideoId: vidId,
        autoplay: false,
      });
    }
  }

  el("playerVideoPath").value = cleanPath;
  syncPlayerPathDisplay();
  state.liveResolving = true;
  let resolvedPath = cleanPath;
  let mediaMeta = null;
  try {
    await stopLiveSession(true);
    if (loadToken !== state.liveLoadToken) return;
    if (isYouTubeUrl(cleanPath)) {
      setLiveStatusBadge("loading");
      el("liveStatusMessage").textContent = "유튜브 영상 정보 및 실시간 스트림 분석 중...";
      try {
        mediaMeta = await resolveYouTubeMetadata(cleanPath);
        if (loadToken !== state.liveLoadToken) return;
        resolvedPath = mediaMeta.webpage_url || cleanPath;
        el("playerVideoPath").value = resolvedPath;
        recordRecentTitle(resolvedPath, mediaMeta.title);
        syncPlayerPathDisplay();
      } catch (err) {
        if (loadToken !== state.liveLoadToken) return;
        setLiveStatusBadge("failed");
        el("liveStatusMessage").textContent = err.message;
        showToast("유튜브 로드 실패", err.message, true);
        return;
      }
    }
    if (loadToken !== state.liveLoadToken) return;
    attachLiveVideo(resolvedPath, mediaMeta);
  } finally {
    if (loadToken === state.liveLoadToken) {
      state.liveResolving = false;
    }
  }
  if (loadToken !== state.liveLoadToken) return;

  await startLiveSession({ mediaMeta, loadToken });
}

function autoResizeKoEditor(editor) {
  if (!editor) return;
  editor.style.height = "auto";
  if (editor.scrollHeight > 0) {
    editor.style.height = `${editor.scrollHeight}px`;
  }
}

function _cardMatchesSearchQuery(card, q) {
  if (!q) return true;
  const src = card.querySelector(".transcript-src")?.textContent || "";
  const ko = card.querySelector(".ko-editor")?.value || "";
  return src.toLowerCase().includes(q) || ko.toLowerCase().includes(q);
}

function syncLiveCountPill(matchedCount = null) {
  const total = state.liveSegments.length;
  const q = (state.liveSearchQuery || "").trim();
  const isFiltered = Boolean(q && matchedCount !== null);
  const pillText = isFiltered ? `${matchedCount}/${total}개 자막` : `${total}개 자막`;
  const countEl = el("liveCountPill");
  if (countEl) countEl.textContent = pillText;
}

function applyTranscriptSearchFilter() {
  const wrap = el("liveTranscriptWrap");
  if (!wrap) return;
  const q = (state.liveSearchQuery || "").trim().toLowerCase();
  const cards = wrap.querySelectorAll(".transcript-card");
  let matchedCount = 0;
  cards.forEach((card) => {
    const matched = _cardMatchesSearchQuery(card, q);
    card.classList.toggle("is-search-hidden", !matched);
    if (matched) matchedCount += 1;
  });
  syncLiveCountPill(q ? matchedCount : null);
  const toggleBtn = el("liveSearchToggleBtn");
  const bar = el("liveSearchBar");
  if (toggleBtn) {
    toggleBtn.classList.toggle("is-active", Boolean(q) || (bar && !bar.classList.contains("hidden")));
  }
}

function syncLiveSpeakerBadges() {
  const wrap = el("liveTranscriptWrap");
  if (!wrap) return;
  const badgeEnabled = isLiveSpeakerBadgeEnabled();
  const showMulti = badgeEnabled && hasMultipleSpeakers(state.liveSegments);
  state.liveSegments.forEach((item) => {
    const card = wrap.querySelector(`.transcript-card[data-index="${item.index}"]`);
    if (card) {
      applySpeakerBadge(
        card.querySelector(".transcript-card-meta"),
        badgeEnabled ? item.speaker : "",
        showMulti,
        badgeEnabled ? item.speaker_gender : "",
        badgeEnabled ? item.voice_id : "",
        badgeEnabled
      );
    }
  });
}

function queueLiveSegmentPatch(segIndex, fields, { immediate = false, syncSidecars = false, invalidateTts = true } = {}) {
  if (segIndex === null || segIndex === undefined) return;
  const key = Number(segIndex);
  const prev = state.livePendingEdits.get(key) || { index: key };
  state.livePendingEdits.set(key, { ...prev, ...fields, index: key });
  state.liveHasSavedState = false;
  syncLiveSaveButtonUI();
  clearTimeout(state.liveSaveDebounceTimer);
  if (immediate) {
    void flushLiveSegmentEdits({ syncSidecars, invalidateTts });
  } else {
    state.liveSaveDebounceTimer = setTimeout(() => {
      void flushLiveSegmentEdits({ syncSidecars: false, invalidateTts });
    }, 550);
  }
}

async function flushLiveSegmentEdits({ syncSidecars = false, invalidateTts = false, showNotice = false } = {}) {
  const exportSid = state.liveSessionId || state.liveExportSessionId;
  if (!exportSid) return null;
  clearTimeout(state.liveSaveDebounceTimer);
  const pendingList = Array.from(state.livePendingEdits.values());
  if (!pendingList.length && !syncSidecars) {
    syncLiveSaveButtonUI();
    return null;
  }
  const snapshotMap = new Map(pendingList.map((e) => [e.index, e]));
  state.livePendingEdits.clear();
  state.liveSavingEdits = true;
  syncLiveSaveButtonUI();
  try {
    const res = await fetch(`/api/player/sessions/${exportSid}/segments`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        edits: pendingList,
        sync_sidecars: Boolean(syncSidecars),
      }),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "자막 교정 저장에 실패했습니다.");
    }
    const updatedIdx = [];
    if (Array.isArray(data.segments)) {
      data.segments.forEach((srvSeg) => {
        const localSeg = state.liveSegments.find((s) => s.index === srvSeg.index);
        if (localSeg) {
          localSeg.speaker = srvSeg.speaker || "";
          localSeg.speaker_gender = srvSeg.speaker_gender || "";
          localSeg.voice_id = srvSeg.voice_id || "";
          localSeg.source_text = srvSeg.source_text;
          localSeg.translated_text = srvSeg.translated_text;
          localSeg.tier = srvSeg.tier || "final";
        }
        updatedIdx.push(srvSeg.index);
      });
    }
    state.liveHasSavedState = true;
    syncLiveSpeakerBadges();
    liveOverlayCtrl.sync();
    if (invalidateTts && liveTtsDubber?.invalidateSegments && updatedIdx.length) {
      liveTtsDubber.invalidateSegments(updatedIdx);
    }
    if (showNotice) {
      const backupName = data.backup_file ? String(data.backup_file).split(/[\\/]/).pop() : "";
      const sidecars = Array.isArray(data.synced_files) && data.synced_files.length
        ? `\n기존 자막 파일 동기화: ${data.synced_files.map((p) => String(p).split(/[\\/]/).pop()).join(", ")}`
        : "\n다음 영상 재열람 시에도 교정 내용이 유지됩니다.";
      const backupNote = backupName ? `\n폴더 포터블 백업: ${backupName}` : "";
      showToast("화자 · 자막 교정 영구 저장 완료", `작업 상태 DB 반영${backupNote}${sidecars}`);
    }
    return data;
  } catch (err) {
    // 저장 실패 시 재시도할 수 있도록 실패 항목 복구
    snapshotMap.forEach((val, k) => {
      if (!state.livePendingEdits.has(k)) {
        state.livePendingEdits.set(k, val);
      }
    });
    showToast("교정 저장 실패", err?.message || "저장 중 오류가 발생했습니다.", true);
    return null;
  } finally {
    state.liveSavingEdits = false;
    syncLiveSaveButtonUI();
  }
}

function pushLiveUndoEntry(entry) {
  if (!entry) return;
  if (!Array.isArray(state.liveUndoStack)) state.liveUndoStack = [];
  state.liveUndoStack.push(entry);
  if (state.liveUndoStack.length > 50) {
    state.liveUndoStack.splice(0, state.liveUndoStack.length - 50);
  }
  syncLiveUndoButtonUI();
}

function setLiveCardEditedMark(card, segIndex, edited, tier = "final") {
  if (!card) return;
  if (edited) {
    card.dataset.userEdited = "1";
    card.classList.add("is-user-edited");
  } else {
    delete card.dataset.userEdited;
    card.classList.remove("is-user-edited");
  }
  const idxBadge = card.querySelector(".transcript-card-head .hint-text");
  if (idxBadge) {
    idxBadge.textContent = edited
      ? `#${segIndex} · 교정됨`
      : tier === "draft"
      ? `#${segIndex} · 다듬는 중`
      : tier === "refined"
      ? `#${segIndex} · 검수됨`
      : `#${segIndex}`;
  }
}

async function undoLastLiveEdit() {
  if (!Array.isArray(state.liveUndoStack) || !state.liveUndoStack.length) {
    return false;
  }
  const entry = state.liveUndoStack.pop();
  syncLiveUndoButtonUI();
  const seg = state.liveSegments.find((s) => s.index === entry.index);
  if (!seg) return false;
  const card = el("liveTranscriptWrap")?.querySelector(`.transcript-card[data-index="${seg.index}"]`);

  if (entry.kind === "speaker") {
    seg.speaker = entry.prev.speaker || "";
    seg.speaker_gender = entry.prev.speaker_gender || "";
    seg.voice_id = entry.prev.voice_id || "";
    setLiveCardEditedMark(card, seg.index, Boolean(entry.prevUserEdited), seg.tier || "final");
    syncLiveSpeakerBadges();
    liveOverlayCtrl.sync();
    queueLiveSegmentPatch(
      seg.index,
      {
        speaker: seg.speaker,
        speaker_gender: seg.speaker_gender,
        voice_id: seg.voice_id,
      },
      { immediate: true, syncSidecars: false, invalidateTts: true }
    );
    showToast(
      "화자 변경 되돌림",
      `#${seg.index} → ${formatSpeakerLabel(seg.speaker, seg.speaker_gender) || "미지정"}`
    );
    return true;
  }

  if (entry.kind === "text") {
    const field = entry.field;
    seg[field] = entry.prevValue;
    if (card) {
      if (field === "translated_text") {
        const editor = card.querySelector(".ko-editor");
        if (editor) {
          editor.value = entry.prevValue;
          editor.dataset.preEditValue = entry.prevValue;
          editor.classList.remove("is-edit-pending");
          autoResizeKoEditor(editor);
        }
      } else if (field === "source_text") {
        const srcBox = card.querySelector(".transcript-src");
        const srcEditor = card.querySelector(".src-editor");
        if (srcEditor) {
          srcEditor.value = entry.prevValue;
          srcEditor.classList.remove("is-edit-pending");
          srcEditor.classList.add("hidden");
        }
        srcBox?.classList.remove("hidden");
        card.querySelector(".card-edit-src-btn")?.classList.remove("is-active");
        if (srcBox) {
          renderSourceTextTokens(
            srcBox,
            entry.prevValue,
            seg.source_lang || seg.language || el("playerSourceLang")?.value || ""
          );
        }
      }
      setLiveCardEditedMark(card, seg.index, Boolean(entry.prevUserEdited), seg.tier || "final");
    }
    liveOverlayCtrl.sync();
    queueLiveSegmentPatch(
      seg.index,
      { [field]: entry.prevValue },
      { immediate: true, syncSidecars: false, invalidateTts: field === "translated_text" }
    );
    showToast(
      "자막 수정 되돌림",
      `#${seg.index} ${field === "translated_text" ? "번역문" : "원문"} 이전 상태로 복원했습니다.`
    );
    return true;
  }
  return false;
}

const inlineSpeakerToggleCtrl = (() => {
  function collectSpeakerPool() {
    const map = new Map();
    state.liveSegments.forEach((s) => {
      const spk = String(s.speaker || "").trim().toUpperCase();
      if (!spk) return;
      const g = String(s.speaker_gender || "").trim().toLowerCase();
      if (!map.has(spk)) {
        map.set(spk, g);
      } else if (!map.get(spk) && g) {
        map.set(spk, g);
      }
    });
    // 최소 화자 1 · 화자 2는 항상 1클릭 전환 후보에 포함
    if (!map.has("S1")) map.set("S1", "");
    if (!map.has("S2")) map.set("S2", "");
    return Array.from(map.entries())
      .sort((a, b) => {
        const na = /^S(\d+)$/.test(a[0]) ? Number(a[0].slice(1)) : 99;
        const nb = /^S(\d+)$/.test(b[0]) ? Number(b[0].slice(1)) : 99;
        return na - nb || a[0].localeCompare(b[0]);
      })
      .map(([speaker, gender]) => ({ speaker, gender }));
  }

  function applyChange(card, seg, nextSpeaker, nextGender) {
    const prevSnapshot = {
      speaker: String(seg.speaker || ""),
      speaker_gender: String(seg.speaker_gender || ""),
      voice_id: String(seg.voice_id || ""),
    };
    const prevUserEdited = card?.dataset.userEdited === "1";
    const resolvedGender = String(nextGender || "").trim().toLowerCase();
    const resolvedVoice = resolvedGender === "male" ? "M3" : resolvedGender === "female" ? "F1" : "";

    pushLiveUndoEntry({
      kind: "speaker",
      index: seg.index,
      prev: prevSnapshot,
      next: {
        speaker: nextSpeaker,
        speaker_gender: resolvedGender,
        voice_id: resolvedVoice,
      },
      prevUserEdited,
    });

    seg.speaker = nextSpeaker;
    seg.speaker_gender = resolvedGender;
    seg.voice_id = resolvedVoice;
    seg.tier = "final";

    setLiveCardEditedMark(card, seg.index, true, "final");
    syncLiveSpeakerBadges();
    liveOverlayCtrl.sync();
    queueLiveSegmentPatch(
      seg.index,
      {
        speaker: seg.speaker,
        speaker_gender: seg.speaker_gender,
        voice_id: seg.voice_id,
      },
      { immediate: true, syncSidecars: false, invalidateTts: true }
    );
  }

  function cycleSpeaker(card, { addNew = false } = {}) {
    if (!card) return;
    const segIdx = Number(card.dataset.index || 0);
    const seg = state.liveSegments.find((s) => s.index === segIdx);
    if (!seg) return;

    const pool = collectSpeakerPool();
    const curSpk = String(seg.speaker || "").trim().toUpperCase();
    let targetSpk = "S1";
    let targetGender = String(seg.speaker_gender || "").trim().toLowerCase();

    if (!curSpk) {
      targetSpk = "S1";
      const match = pool.find((p) => p.speaker === "S1");
      if (match?.gender) targetGender = match.gender;
    } else if (addNew) {
      const existingSet = new Set(pool.map((p) => p.speaker));
      let n = 1;
      while (existingSet.has(`S${n}`) && n < 20) n += 1;
      targetSpk = `S${n}`;
    } else {
      const curPos = pool.findIndex((p) => p.speaker === curSpk);
      const nextItem = pool[(curPos + 1) % pool.length] || { speaker: "S1", gender: "" };
      targetSpk = nextItem.speaker;
      if (nextItem.gender) {
        targetGender = nextItem.gender;
      }
    }

    applyChange(card, seg, targetSpk, targetGender);
  }

  function toggleGender(card) {
    if (!card) return;
    const segIdx = Number(card.dataset.index || 0);
    const seg = state.liveSegments.find((s) => s.index === segIdx);
    if (!seg) return;

    const curSpk = String(seg.speaker || "").trim().toUpperCase() || "S1";
    const curG = String(seg.speaker_gender || "").trim().toLowerCase();
    const nextG = curG === "male" ? "female" : "male";
    applyChange(card, seg, curSpk, nextG);
  }

  return { cycleSpeaker, toggleGender };
})();

function upsertLiveTranscriptCard(seg) {
  const wrap = el("liveTranscriptWrap");
  const placeholder = wrap.querySelector(".empty-transcript, .live-waiting-card");
  if (placeholder) placeholder.remove();

  const hadMultiSpeaker = hasMultipleSpeakers(state.liveSegments);
  const existingIdx = state.liveSegments.findIndex((s) => s.index === seg.index);
  if (existingIdx >= 0) {
    const existingCard = wrap.querySelector(`.transcript-card[data-index="${seg.index}"]`);
    if (existingCard?.dataset.userEdited === "1") {
      // 사용자가 실시간 교정한 카드는 서버 비동기 업데이트가 번역·원문·화자를 덮어쓰지 않도록 유지
      state.liveSegments[existingIdx] = {
        ...seg,
        speaker: state.liveSegments[existingIdx].speaker,
        speaker_gender: state.liveSegments[existingIdx].speaker_gender,
        voice_id: state.liveSegments[existingIdx].voice_id,
        source_text: state.liveSegments[existingIdx].source_text,
        translated_text: state.liveSegments[existingIdx].translated_text,
        tier: "final",
      };
    } else {
      state.liveSegments[existingIdx] = { ...seg };
    }
  } else {
    state.liveSegments.push({ ...seg });
    state.liveSegments.sort((a, b) => a.start_sec - b.start_sec);
  }
  const hasMultiSpeakerNow = hasMultipleSpeakers(state.liveSegments);

  let card = wrap.querySelector(`.transcript-card[data-index="${seg.index}"]`);
  const off = state.liveSubtitleOffsetSec || 0;
  const dispStart = Math.max(0, Number(seg.start_sec || 0) + off);
  const dispEnd = Math.max(dispStart + 0.2, Number(seg.end_sec || 0) + off);
  if (!card) {
    card = document.createElement("div");
    card.className = "transcript-card";
    card.dataset.index = String(seg.index);
    card.dataset.startSec = String(seg.start_sec);
    card.dataset.endSec = String(seg.end_sec);
    card.innerHTML = `
      <div class="transcript-card-head">
        <div class="transcript-card-meta" style="display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap;">
          <button type="button" class="time-btn">
            <svg class="ui-ico" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/></svg>
            <span>${formatClock(dispStart)} → ${formatClock(dispEnd)}</span>
          </button>
        </div>
        <div style="display:inline-flex;align-items:center;gap:4px;">
          <button type="button" class="card-edit-src-btn" title="원문 자막 직접 수정">✎</button>
          <button type="button" class="card-star-btn live-star-btn" title="이 문장을 단어장에 스크랩">☆</button>
          <span class="hint-text" style="margin:0;">#${seg.index}</span>
        </div>
      </div>
      <div class="transcript-src"></div>
      <textarea class="src-editor hidden" rows="1" placeholder="원문 자막 수정 (Enter 저장)"></textarea>
      <textarea class="ko-editor" rows="1"></textarea>
    `;

    card.querySelector(".time-btn").addEventListener("click", () => {
      const targetStart = Math.max(0, Number(card.dataset.startSec || 0) + (state.liveSubtitleOffsetSec || 0));
      jumpLiveVideoTo(targetStart, true);
    });
    card.querySelector(".transcript-card-meta")?.addEventListener("click", (metaEvt) => {
      const genderBtn = metaEvt.target.closest?.(".speaker-gender-btn");
      if (genderBtn) {
        metaEvt.stopPropagation();
        inlineSpeakerToggleCtrl.toggleGender(card);
        return;
      }
      const badge = metaEvt.target.closest?.(".speaker-badge");
      if (badge) {
        metaEvt.stopPropagation();
        inlineSpeakerToggleCtrl.cycleSpeaker(card, { addNew: Boolean(metaEvt.shiftKey) });
      }
    });
    card.querySelector(".live-star-btn")?.addEventListener("click", (btnEvt) => {
      btnEvt.stopPropagation();
      const target = state.liveSegments.find((s) => s.index === seg.index) || seg;
      scrapSegmentToVocabulary(target, {
        mediaPath: state.liveVideoPath || "",
        mediaTitle: state.liveMediaTitle || "",
        buttonEl: btnEvt.currentTarget,
      });
    });

    const srcBox = card.querySelector(".transcript-src");
    const srcEditor = card.querySelector(".src-editor");
    const srcEditBtn = card.querySelector(".card-edit-src-btn");
    const commitSrcEdit = () => {
      if (!srcEditor || srcEditor.classList.contains("hidden")) return;
      const target = state.liveSegments.find((s) => s.index === seg.index) || seg;
      const prevSrc = String(target.source_text || "");
      const nextSrc = srcEditor.value;
      srcEditor.classList.remove("is-edit-pending");
      srcEditor.classList.add("hidden");
      srcBox?.classList.remove("hidden");
      srcEditBtn?.classList.remove("is-active");
      if (nextSrc !== prevSrc) {
        const prevUserEdited = card.dataset.userEdited === "1";
        pushLiveUndoEntry({
          kind: "text",
          index: target.index,
          field: "source_text",
          prevValue: prevSrc,
          nextValue: nextSrc,
          prevUserEdited,
        });
        target.source_text = nextSrc;
        target.tier = "final";
        setLiveCardEditedMark(card, seg.index, true, "final");
        renderSourceTextTokens(
          srcBox,
          nextSrc,
          target.source_lang || target.language || el("playerSourceLang")?.value || ""
        );
        liveOverlayCtrl.sync();
        queueLiveSegmentPatch(seg.index, { source_text: nextSrc }, { immediate: true, syncSidecars: false, invalidateTts: false });
      }
    };
    srcEditBtn?.addEventListener("click", (e) => {
      e.stopPropagation();
      if (!srcEditor || !srcBox) return;
      const opening = srcEditor.classList.contains("hidden");
      if (opening) {
        const target = state.liveSegments.find((s) => s.index === seg.index) || seg;
        srcEditor.value = target.source_text || "";
        srcEditor.classList.remove("is-edit-pending");
        srcBox.classList.add("hidden");
        srcEditor.classList.remove("hidden");
        srcEditBtn.classList.add("is-active");
        autoResizeKoEditor(srcEditor);
        srcEditor.focus();
        srcEditor.setSelectionRange(srcEditor.value.length, srcEditor.value.length);
      } else {
        commitSrcEdit();
      }
    });
    srcEditor?.addEventListener("input", () => {
      const target = state.liveSegments.find((s) => s.index === seg.index) || seg;
      const changed = srcEditor.value !== String(target.source_text || "");
      srcEditor.classList.toggle("is-edit-pending", changed);
      autoResizeKoEditor(srcEditor);
    });
    srcEditor?.addEventListener("blur", () => {
      if (srcEditor.dataset.cancelRevert === "1") {
        delete srcEditor.dataset.cancelRevert;
        return;
      }
      commitSrcEdit();
    });
    srcEditor?.addEventListener("keydown", (evt) => {
      if (evt.key === "Enter" && !evt.shiftKey && !evt.isComposing) {
        evt.preventDefault();
        commitSrcEdit();
      } else if (evt.key === "Escape") {
        evt.preventDefault();
        const target = state.liveSegments.find((s) => s.index === seg.index) || seg;
        srcEditor.value = String(target.source_text || "");
        srcEditor.classList.remove("is-edit-pending");
        srcEditor.dataset.cancelRevert = "1";
        srcEditor.classList.add("hidden");
        srcBox?.classList.remove("hidden");
        srcEditBtn?.classList.remove("is-active");
      }
    });

    const editor = card.querySelector(".ko-editor");
    const commitKoEdit = () => {
      const target = state.liveSegments.find((s) => s.index === seg.index) || seg;
      const prevVal = String(target.translated_text || "");
      const nextVal = editor.value;
      editor.classList.remove("is-edit-pending");
      if (nextVal === prevVal) return false;
      const prevUserEdited = card.dataset.userEdited === "1";
      pushLiveUndoEntry({
        kind: "text",
        index: target.index,
        field: "translated_text",
        prevValue: prevVal,
        nextValue: nextVal,
        prevUserEdited,
      });
      target.translated_text = nextVal;
      target.tier = "final";
      setLiveCardEditedMark(card, seg.index, true, "final");
      liveOverlayCtrl.sync();
      queueLiveSegmentPatch(seg.index, { translated_text: nextVal }, { immediate: true, syncSidecars: false, invalidateTts: true });
      return true;
    };
    editor.title = "수정 후 Enter 또는 포커스 해제 시 자동 반영";
    editor.addEventListener("focus", () => {
      const target = state.liveSegments.find((s) => s.index === seg.index) || seg;
      editor.dataset.preEditValue = String(target.translated_text || editor.value || "");
    });
    editor.addEventListener("input", () => {
      const target = state.liveSegments.find((s) => s.index === seg.index) || seg;
      const dirty = editor.value !== String(target.translated_text || "");
      editor.classList.toggle("is-edit-pending", dirty);
      autoResizeKoEditor(editor);
    });
    editor.addEventListener("keydown", (evt) => {
      if (evt.key === "Enter" && !evt.shiftKey && !evt.isComposing) {
        evt.preventDefault();
        commitKoEdit();
        editor.blur();
      } else if (evt.key === "Escape") {
        evt.preventDefault();
        const target = state.liveSegments.find((s) => s.index === seg.index) || seg;
        editor.value = String(target.translated_text || "");
        editor.classList.remove("is-edit-pending");
        autoResizeKoEditor(editor);
        editor.dataset.cancelRevert = "1";
        editor.blur();
      }
    });
    editor.addEventListener("blur", () => {
      if (editor.dataset.cancelRevert === "1") {
        delete editor.dataset.cancelRevert;
        return;
      }
      commitKoEdit();
    });

    // 정방향 추가 시 O(1) 빠른 append 우선 체크 후 필요 시만 정렬 삽입
    const lastCard = wrap.lastElementChild;
    if (!lastCard || Number(lastCard.dataset.startSec || 0) <= seg.start_sec) {
      wrap.appendChild(card);
    } else {
      const nextCard = Array.from(wrap.querySelectorAll(".transcript-card")).find(
        (node) => Number(node.dataset.startSec || 0) > seg.start_sec
      );
      if (nextCard) wrap.insertBefore(card, nextCard);
      else wrap.appendChild(card);
    }
  } else {
    card.dataset.startSec = String(seg.start_sec);
    card.dataset.endSec = String(seg.end_sec);
    const timeLabel = card.querySelector(".time-btn span");
    if (timeLabel) {
      timeLabel.textContent = `${formatClock(dispStart)} → ${formatClock(dispEnd)}`;
    }
  }

  const effectiveSeg = state.liveSegments.find((s) => s.index === seg.index) || seg;
  const badgeEnabled = isLiveSpeakerBadgeEnabled();
  applySpeakerBadge(
    card.querySelector(".transcript-card-meta"),
    badgeEnabled ? effectiveSeg.speaker : "",
    badgeEnabled && hasMultiSpeakerNow,
    badgeEnabled ? effectiveSeg.speaker_gender : "",
    badgeEnabled ? effectiveSeg.voice_id : "",
    badgeEnabled
  );
  if (effectiveSeg.speaker && (effectiveSeg.voice_id || effectiveSeg.speaker_gender)) {
    let spkMetaChanged = false;
    state.liveSegments.forEach((item) => {
      if (item.speaker === effectiveSeg.speaker) {
        if (
          (effectiveSeg.voice_id && !item.voice_id)
          || (effectiveSeg.speaker_gender && !item.speaker_gender)
        ) {
          if (effectiveSeg.voice_id && !item.voice_id) item.voice_id = effectiveSeg.voice_id;
          if (effectiveSeg.speaker_gender && !item.speaker_gender) item.speaker_gender = effectiveSeg.speaker_gender;
          spkMetaChanged = true;
        }
      }
    });
    if (spkMetaChanged) {
      syncLiveSpeakerBadges();
    }
  }
  if (hasMultiSpeakerNow && !hadMultiSpeaker) {
    syncLiveSpeakerBadges();
  }

  if (card.dataset.userEdited !== "1") {
    const srcEl = card.querySelector(".transcript-src");
    const rawSrc = String(effectiveSeg.source_text || "").trim();
    const rawTr = String(effectiveSeg.translated_text || "").trim();
    const isSameText = Boolean(
      rawSrc &&
        rawTr &&
        normalizeComparableSubtitleText(rawSrc) === normalizeComparableSubtitleText(rawTr)
    );
    if (srcEl) {
      srcEl.classList.toggle("hidden", isSameText);
    }
    renderSourceTextTokens(
      srcEl,
      effectiveSeg.source_text || "",
      effectiveSeg.source_lang || effectiveSeg.language || el("playerSourceLang")?.value || ""
    );
  }
  const editor = card.querySelector(".ko-editor");
  if (card.dataset.userEdited === "1") {
    // 사용자가 직접 수정한 자막 카드는 Tier-2 비동기 검수 업데이트가 덮어쓰지 않음
    if (document.activeElement !== editor && !editor.classList.contains("is-edit-pending")) {
      const target = state.liveSegments.find((s) => s.index === seg.index);
      if (target) target.translated_text = editor.value;
    }
  } else if (document.activeElement !== editor && !editor.classList.contains("is-edit-pending")) {
    editor.value = effectiveSeg.translated_text || "";
    autoResizeKoEditor(editor);
  }
  const tier = effectiveSeg.tier || "final";
  card.classList.toggle("is-draft-tier", tier === "draft");
  card.classList.toggle("is-refined-tier", tier === "refined");
  const idxBadge = card.querySelector(".transcript-card-head .hint-text");
  if (idxBadge) {
    if (card.dataset.userEdited === "1") {
      idxBadge.textContent = `#${effectiveSeg.index} · 교정됨`;
    } else if (tier === "draft") {
      idxBadge.textContent = `#${effectiveSeg.index} · 다듬는 중`;
    } else if (tier === "refined") {
      idxBadge.textContent = `#${effectiveSeg.index} · 검수됨`;
    } else {
      idxBadge.textContent = `#${effectiveSeg.index}`;
    }
  }

  const q = (state.liveSearchQuery || "").trim().toLowerCase();
  if (q) {
    card.classList.toggle("is-search-hidden", !_cardMatchesSearchQuery(card, q));
    const matchedCount = wrap.querySelectorAll(".transcript-card:not(.is-search-hidden)").length;
    syncLiveCountPill(matchedCount);
  } else {
    card.classList.remove("is-search-hidden");
    syncLiveCountPill(null);
  }
  syncPlayerExportButtons({ disabled: state.liveSegments.length === 0 });
}

function _livePhaseRank(phase) {
  if (phase === "extract") return 1;
  if (phase === "asr") return 2;
  if (phase === "translate") return 3;
  if (phase === "ready") return 4;
  return 0;
}

function _applyStepClasses(containerEl, phase) {
  if (!containerEl) return;
  const rank = _livePhaseRank(phase);
  const map = { extract: 1, asr: 2, translate: 3 };
  containerEl.querySelectorAll("[data-step]").forEach((node) => {
    const stepRank = map[node.dataset.step] || 99;
    node.classList.toggle("done", rank > stepRank);
    node.classList.toggle("active", rank === stepRank);
  });
}

function syncLiveWorkUI() {
  const active = Boolean(state.liveWorkActive);
  const ready = !active && state.liveWorkPhase === "ready";
  const pct = Math.max(0, Math.min(100, Math.round(state.liveWorkPercent || 0)));
  const chunkPct = Math.max(
    0,
    Math.min(100, Math.round(state.liveWorkChunkPercent || pct || 0))
  );
  const elapsedSec =
    active && state.liveWorkStartedAt > 0
      ? ((performance.now() - state.liveWorkStartedAt) / 1000).toFixed(1)
      : "0.0";

  const elapsedEl = el("liveWorkElapsed");
  const elapsedTextEl = el("liveWorkElapsedText");
  const elapsedLabel = active
    ? `경과 ${elapsedSec}초`
    : ready
    ? "버퍼 확보"
    : "대기 0.0초";
  if (elapsedTextEl) {
    elapsedTextEl.textContent = elapsedLabel;
  } else if (elapsedEl) {
    elapsedEl.textContent = elapsedLabel;
  }

  const wrapEl = el("liveWorkProgressWrap");
  if (wrapEl) {
    wrapEl.classList.remove("hidden");
    wrapEl.classList.toggle("is-working", active);
    wrapEl.classList.toggle("is-ready", ready);
    wrapEl.classList.toggle("is-idle", !active && !ready);
    const labelEl = el("liveWorkLabel");
    if (labelEl) {
      if (state.liveBufferMode === "full") {
        labelEl.textContent = "전체 영상 스마트 자막화";
      } else {
        const lookaheadMin = Math.max(1, Math.round((state.liveLookaheadSec || 180) / 60));
        labelEl.textContent =
          state.liveDurationSec > 0 && state.liveDurationSec <= (state.liveLookaheadSec || 180)
            ? "전체 구간 버퍼"
            : `목표 선행 버퍼 (${lookaheadMin}분)`;
      }
    }
    el("liveWorkPercent").textContent = `${pct}%`;
    const workFillEl = el("liveWorkFill");
    if (workFillEl) {
      workFillEl.style.width = `${pct}%`;
    }
    const fallbackFill = el("bufferFallbackFill");
    if (fallbackFill && (state.liveDurationSec || 0) <= 0) {
      fallbackFill.style.width = `${pct}%`;
    }
    _applyStepClasses(el("liveWorkSteps"), ready ? "ready" : active ? state.liveWorkPhase : "idle");
  }

  if (state.liveSegments.length === 0) {
    const transcriptWrap = el("liveTranscriptWrap");
    if (active) {
      let card = transcriptWrap.querySelector(".live-waiting-card");
      if (!card) {
        transcriptWrap.innerHTML = `
          <div class="live-waiting-card">
            <div class="live-waiting-head">
              <span class="live-waiting-title"><span class="live-pulse-dot"></span>첫 자막 생성 중...</span>
              <span class="pill live-waiting-elapsed">0.0초</span>
            </div>
            <div class="live-waiting-msg"></div>
            <div class="live-steps live-waiting-steps">
              <span class="live-step" data-step="extract">1. 오디오 추출</span>
              <span class="live-step" data-step="asr">2. GPU 음성인식</span>
              <span class="live-step" data-step="translate">3. Gemma-3 번역</span>
            </div>
            <div class="progress-track">
              <div class="progress-fill live-work-fill live-waiting-fill" style="width: 0%;"></div>
            </div>
            <div class="live-waiting-tip">
              최초 1회 GPU 모델 로드(Large-v3 + Gemma-3 12B)에 약 15초가 소요되며, 이후 구간/스킵은 약 2~3초 만에 표시됩니다.
            </div>
          </div>
        `;
        card = transcriptWrap.querySelector(".live-waiting-card");
      }
      card.querySelector(".live-waiting-elapsed").textContent = `경과 ${elapsedSec}초`;
      card.querySelector(".live-waiting-msg").textContent =
        state.liveWorkMessage || "GPU 파이프라인 준비 중...";
      card.querySelector(".live-waiting-fill").style.width = `${chunkPct}%`;
      _applyStepClasses(card.querySelector(".live-waiting-steps"), state.liveWorkPhase);
    } else if (!transcriptWrap.querySelector(".empty-transcript")) {
      transcriptWrap.innerHTML =
        '<div class="empty-transcript">영상을 재생하거나 타임라인을 스킵하면 초반 2문장부터 즉시 번역되어 순서대로 나타납니다.</div>';
    }
  }
}

function setLiveWorkProgress({
  active,
  phase,
  percent,
  chunkPercent,
  message,
  resetClock = false,
}) {
  state.liveWorkActive = Boolean(active);
  if (phase !== undefined) state.liveWorkPhase = phase;
  if (percent !== undefined) state.liveWorkPercent = percent;
  if (chunkPercent !== undefined) state.liveWorkChunkPercent = chunkPercent;
  if (message !== undefined) state.liveWorkMessage = message;

  if (state.liveWorkActive) {
    if (resetClock || !state.liveWorkStartedAt) {
      state.liveWorkStartedAt = performance.now();
    }
    if (!state.liveWorkTimer) {
      state.liveWorkTimer = setInterval(syncLiveWorkUI, 200);
    }
  } else {
    clearInterval(state.liveWorkTimer);
    state.liveWorkTimer = null;
    state.liveWorkStartedAt = 0;
  }
  syncLiveWorkUI();
}

function rebuildLiveTranscript(segments) {
  state.liveSegments = [];
  state.liveActiveSegIndex = null;
  state.livePendingEdits.clear();
  state.liveHasSavedState = false;
  state.liveUndoStack = [];
  clearTimeout(state.liveSaveDebounceTimer);
  syncLiveUndoButtonUI();
  const wrap = el("liveTranscriptWrap");
  wrap.innerHTML = "";
  if (!segments || !segments.length) {
    const countEl = el("liveCountPill");
    if (countEl) countEl.textContent = "0개 자막";
    syncPlayerExportButtons({ disabled: true });
    syncLiveWorkUI();
    if (typeof liveSummaryCtrl?.reset === "function") {
      liveSummaryCtrl.reset();
    }
  } else {
    segments.forEach(upsertLiveTranscriptCard);
    syncLiveSaveButtonUI();
    if (typeof liveSummaryCtrl?.refreshEmptyState === "function") {
      liveSummaryCtrl.refreshEmptyState();
    }
  }
  liveOverlayCtrl.sync();
}

function notifyLiveSeekImmediate(positionSec) {
  if (!state.liveSessionId || state.liveCompleted) return;
  clearTimeout(state.liveSeekDebounceTimer);
  state.liveSeekDebounceTimer = setTimeout(async () => {
    if (!state.liveSessionId) return;
    try {
      const res = await fetch(`/api/player/sessions/${state.liveSessionId}/seek`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ position_sec: Math.max(0, Number(positionSec) || 0) }),
      });
      if (res.ok) {
        const ack = await res.json();
        state.liveIntervals = ack.covered_intervals || state.liveIntervals;
        setBufferedAheadLabel(ack.buffered_ahead_sec || 0);
        if (ack.already_covered && ack.buffer_percent !== undefined) {
          setLiveWorkProgress({
            active: state.liveWorkActive,
            phase: state.liveWorkActive ? state.liveWorkPhase : "ready",
            percent: Number(ack.buffer_percent),
          });
        }
        renderBufferMap();
      }
    } catch {
      // 세션 종료 등 무시
    }
  }, 150);
}

function jumpLiveVideoTo(targetSec, autoPlay = false) {
  const video = el("liveVideo");
  const dur = state.liveDurationSec || video.duration || 0;
  const clamped = Math.max(0, dur > 0 ? Math.min(dur - 0.1, targetSec) : targetSec);
  video.currentTime = clamped;
  if (autoPlay) video.play().catch(() => {});
  renderBufferMap();
  liveOverlayCtrl.sync();
  notifyLiveSeekImmediate(clamped);
}

async function sendLiveHeartbeat() {
  if (!state.liveSessionId) return;
  const video = el("liveVideo");
  try {
    const res = await fetch(`/api/player/sessions/${state.liveSessionId}/heartbeat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        position_sec: Number(video.currentTime || 0),
        paused: Boolean(video.paused),
      }),
    });
    if (res.ok) {
      const data = await res.json();
      state.liveIntervals = data.covered_intervals || state.liveIntervals;
      setBufferedAheadLabel(data.buffered_ahead_sec || 0);
      if (!state.liveWorkActive && state.liveWorkPhase === "ready" && data.buffer_percent !== undefined) {
        setLiveWorkProgress({
          active: false,
          phase: "ready",
          percent: Number(data.buffer_percent),
        });
      }
      renderBufferMap();
    }
  } catch {
    // 네트워크 일시 오류 무시
  }
}

async function stopLiveSession(notifyServer = true) {
  stopSpeakerBackfillPoll();
  clearInterval(state.liveHeartbeatTimer);
  state.liveHeartbeatTimer = null;
  clearTimeout(state.liveSeekDebounceTimer);

  if (state.liveEventSource) {
    state.liveEventSource.close();
    state.liveEventSource = null;
  }

  const sid = state.liveSessionId;
  state.liveSessionId = null;
  state.liveCompleted = false;
  state.liveActiveChunk = null;
  if (typeof clearAbLoop === "function") clearAbLoop();
  el("playerStartBtn").disabled = false;
  el("playerStopBtn").disabled = true;
  if (notifyServer && sid) {
    setLiveStatusBadge("stopped");
    el("liveStatusMessage").textContent =
      state.liveSegments.length > 0
        ? `세션이 중지되었습니다 (${state.liveSegments.length}개 자막 보관 중 · .SMI/.SRT 저장 가능)`
        : "세션이 중지되었습니다.";
  }
  setLiveWorkProgress({
    active: false,
    phase: "idle",
    percent: 0,
    chunkPercent: 0,
    message: "",
  });

  if (notifyServer && sid) {
    await fetch(`/api/player/sessions/${sid}/stop`, { method: "POST" }).catch(() => {});
  }
}

function markLiveSessionCompleted(msg = {}) {
  state.liveCompleted = true;
  state.liveActiveChunk = null;
  clearInterval(state.liveHeartbeatTimer);
  state.liveHeartbeatTimer = null;
  if (state.liveEventSource) {
    state.liveEventSource.close();
    state.liveEventSource = null;
  }
  el("playerStartBtn").disabled = false;
  el("playerStopBtn").disabled = true;
  setLiveStatusBadge("completed");
  if (state.liveSegments.length > 0) {
    syncPlayerExportButtons({ ready: true });
    if (typeof liveSummaryCtrl?.onCompleted === "function") {
      liveSummaryCtrl.onCompleted({ restoredFromSave: Boolean(msg.restored_from_save) });
    }
  }

  const savedKb =
    msg.saved_bytes > 0 ? `${Math.max(1, Math.round(Number(msg.saved_bytes) / 1024))}KB 압축` : "";
  if (msg.restored_from_save) {
    const suffix = savedKb ? ` · ${savedKb}` : "";
    el("liveStatusMessage").textContent =
      `저장된 자막 상태 불러옴 (${state.liveSegments.length}문장${suffix}) · 즉시 재생/스킵 가능`;
  } else if (msg.message) {
    el("liveStatusMessage").textContent = savedKb
      ? `${msg.message} (${savedKb} 자동저장)`
      : msg.message;
  }

  setLiveWorkProgress({
    active: false,
    phase: "ready",
    percent: Number(msg.buffer_percent ?? 100),
    chunkPercent: 100,
    message: "",
  });
  renderBufferMap();
}

function syncPlayerReprocessBtn() {
  const btn = el("playerToolbarReprocessBtn");
  const hasPath = Boolean((el("playerVideoPath")?.value || state.liveVideoPath || "").trim());
  if (btn) btn.classList.toggle("hidden", !hasPath);
  syncSettingsReapplyBar();
}

async function startLiveSession(opts = {}) {
  const rerunMode = opts.rerunMode || "none";
  const ignoreSavedState = Boolean(opts.ignoreSavedState || rerunMode === "full_asr" || rerunMode === "retranslate_only");
  const forceHardsubOcr = Boolean(opts.forceHardsubOcr);
  const ignoreSidecarSubtitles = Boolean(opts.ignoreSidecarSubtitles);
  const useTranslationCache =
    typeof opts.useTranslationCache === "boolean" ? opts.useTranslationCache : true;
  if (state.liveStarting || state.liveResolving) return;
  if (!localTranslationModelReady(el("playerTranslatorBackend").value)) return;
  let videoPath = el("playerVideoPath").value.trim();
  if (!videoPath) {
    await showAppAlert("재생할 영상 파일이나 유튜브 주소를 입력해 주세요.", { title: "입력 확인" });
    return;
  }

  let mediaMeta = opts.mediaMeta || null;
  if (isYouTubeUrl(videoPath) && !mediaMeta) {
    state.liveStarting = true;
    setLiveStatusBadge("loading");
    el("liveStatusMessage").textContent = "유튜브 영상 정보 및 실시간 스트림 분석 중...";
    try {
      mediaMeta = await resolveYouTubeMetadata(videoPath);
      videoPath = mediaMeta.webpage_url || videoPath;
      el("playerVideoPath").value = videoPath;
      recordRecentTitle(videoPath, mediaMeta.title);
    } catch (err) {
      state.liveStarting = false;
      setLiveStatusBadge("failed");
      el("liveStatusMessage").textContent = err.message;
      showToast("유튜브 로드 실패", err.message, true);
      return;
    }
    state.liveStarting = false;
  }

  if (
    !ignoreSavedState &&
    state.liveCompleted &&
    !state.liveModelDirty &&
    state.liveSessionId &&
    state.liveVideoPath === videoPath
  ) {
    el("liveVideo").play().catch(() => {});
    return;
  }

  const prevSessionId = opts.sourceSessionId || state.liveSessionId || null;
  const useSavedState = !ignoreSavedState && Boolean(el("playerUseSavedState")?.checked ?? true);
  const allowAutoResumePos = !ignoreSavedState && useSavedState;
  let pendingResumeApplied = false;

  state.liveStarting = true;
  recordRecentVideo(videoPath);
  syncPlayerReprocessBtn();
  await stopLiveSession(true);
  const pathChanged = attachLiveVideo(videoPath, mediaMeta);
  rebuildLiveTranscript([]);
  state.liveIntervals = [];
  syncBufferModeSelection();

  const video = el("liveVideo");
  const startPos = pathChanged ? 0 : Number(video.currentTime || 0);

  const translator = el("playerTranslatorBackend").value;
  const translatorModel =
    translator === "llm_local"
      ? state.localLlmModel || null
      : translator === "openai_compat"
      ? el("playerLlmModel").value.trim()
      : null;

  state.liveDetectedLanguage = null;
  state.liveTtsManualKoreanOverride = false;
  syncLiveTtsForSourceLang(el("playerSourceLang")?.value || "auto");
  updatePlayerSettingSummary();
  el("playerStartBtn").disabled = true;
  el("playerStopBtn").disabled = false;
  setLiveStatusBadge("loading");
  el("liveStatusMessage").textContent =
    rerunMode === "retranslate_only"
      ? "기존 원문·타임라인 유지 · 새 설정으로 번역만 다시 실행 중..."
      : ignoreSavedState
      ? "저장 상태 무시 · 처음부터 GPU 실시간 자막 생성 시작 중..."
      : "저장 상태 확인 및 GPU 실시간 자막 준비 중...";
  setLiveWorkProgress({
    active: true,
    phase: "probe",
    percent: 1,
    chunkPercent: 6,
    message:
      rerunMode === "retranslate_only"
        ? "기존 원문 로드 및 번역 모델 준비 중..."
        : ignoreSavedState
        ? "저장 상태 초기화 후 영상 오디오 트랙 확인 중..."
        : "세션 초기화 및 저장된 작업 상태 확인 중...",
    resetClock: true,
  });

  try {
    const res = await fetch("/api/player/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        video_path: videoPath,
        asr_backend: state.presets?.[el("playerAsrPreset").value]?.backend || "faster_whisper",
        asr_preset: el("playerAsrPreset").value,
        source_lang: el("playerSourceLang").value,
        target_lang: resolvePlayerTargetLangForSource(el("playerSourceLang").value),
        korean_target_lang: getEffectiveKoreanTargetLang(),
        translator_backend: translator,
        translator_model: translatorModel,
        llm_base_url: el("playerLlmBaseUrl").value.trim(),
        start_sec: startPos,
        buffer_mode: forceHardsubOcr ? "full" : state.liveBufferMode,
        lookahead_sec: forceHardsubOcr || state.liveBufferMode === "full" ? 0 : state.liveLookaheadSec,
        use_saved_state: useSavedState,
        ignore_saved_state: ignoreSavedState,
        rerun_mode: rerunMode,
        source_session_id: prevSessionId,
        ignore_sidecar_subtitles: ignoreSidecarSubtitles,
        use_translation_cache: useTranslationCache,
        glossary: el("playerGlossary")?.value || "",
        reflection_pass: Boolean(el("playerReflectionPass")?.checked ?? false),
        preferred_register: el("playerPreferredRegister")?.value || "auto",
        concise_dubbing: Boolean(el("playerConciseDubbing")?.checked ?? false),
        prefer_existing_subtitles:
          forceHardsubOcr || Boolean(el("playerPreferSubtitles")?.checked ?? false),
        prefer_hardsub_ocr:
          forceHardsubOcr || Boolean(el("playerPreferHardsubOcr")?.checked ?? false),
        enable_speaker_diarization: Boolean(el("playerDiarization")?.checked ?? false) || isAutoTtsRequested(),
        speaker_diarization_mode: el("playerDiarizationMode")?.value || "gender_fixed",
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "실시간 세션 시작 실패");

    state.liveSessionId = data.session_id;
    state.liveModelDirty = false;
    state.liveExportSessionId = data.session_id;
    state.liveCompleted = data.status === "completed";

    const applyResumeAtSec = (resumeSec, totalDur, autoPlayAfterSeek = false) => {
      if (pendingResumeApplied) return false;
      if (!(resumeSec > 3 && (totalDur <= 0 || resumeSec < totalDur - 2))) return false;
      pendingResumeApplied = true;
      const liveVideo = el("liveVideo");
      const applyResumeSeek = () => {
        if (!liveVideo) return;
        if (Math.abs((liveVideo.currentTime || 0) - resumeSec) >= 1.0) {
          try {
            liveVideo.currentTime = resumeSec;
          } catch {
            // ignore
          }
        }
        syncPairedAudioNow(false, true);
        renderBufferMap();
        scrollLiveTranscriptToTime(resumeSec);
        if (autoPlayAfterSeek) {
          liveVideo.play().catch(() => {});
        }
      };
      if (liveVideo.readyState >= 1) {
        applyResumeSeek();
      } else {
        liveVideo.addEventListener("loadedmetadata", applyResumeSeek, { once: true });
      }
      showToast("이어보기 복원", `${formatClock(resumeSec)}부터 이어서 재생합니다.`);
      return true;
    };

    const deferInitialPlay = allowAutoResumePos && Boolean(data.restored_from_save) &&
      applyResumeAtSec(
        Number(data.position_sec || 0),
        Number(data.duration_sec || state.liveDurationSec || 0),
        true
      );

    const es = new EventSource(`/api/player/sessions/${data.session_id}/stream`);
    state.liveEventSource = es;

    es.onmessage = (evt) => {
      const msg = JSON.parse(evt.data);

      if (msg.gpu_total_vram_mb > 0) {
        const gpuLabel = `RTX GPU (${msg.gpu_used_vram_mb}/${msg.gpu_total_vram_mb} MB)`;
        const gpuTextEl = el("gpuPillText");
        if (gpuTextEl) gpuTextEl.textContent = gpuLabel;
        else el("gpuPill").textContent = gpuLabel;
      }
      if (msg.duration_sec > 0) {
        state.liveDurationSec = msg.duration_sec;
      }
      if (Array.isArray(msg.covered_intervals)) {
        state.liveIntervals = msg.covered_intervals;
      }
      if (Array.isArray(msg.active_chunk) && msg.active_chunk.length >= 2) {
        state.liveActiveChunk = {
          start_sec: Number(msg.active_chunk[0]),
          end_sec: Number(msg.active_chunk[1]),
        };
      } else if (msg.active_chunk === null) {
        state.liveActiveChunk = null;
      }

      if (msg.type === "session_snapshot") {
        if (msg.detected_language && msg.detected_language !== "auto") {
          state.liveDetectedLanguage = msg.detected_language;
          syncLiveTtsForSourceLang(msg.detected_language, msg.effective_target_lang || null);
          updatePlayerSettingSummary();
        }
        if (Array.isArray(msg.segments) && msg.segments.length) {
          rebuildLiveTranscript(msg.segments);
        }
        setLiveStatusBadge(msg.status);
        setBufferedAheadLabel(msg.buffered_ahead_sec || 0);
        if (allowAutoResumePos && !pendingResumeApplied && msg.restored_from_save) {
          applyResumeAtSec(
            Number(msg.position_sec || 0),
            Number(msg.duration_sec || state.liveDurationSec || 0),
            false
          );
        }
        if (msg.status === "completed") {
          markLiveSessionCompleted(msg);
          if (
            isAutoTtsRequested() &&
            state.liveSegments.some((s) => !(s.speaker_gender || s.voice_id))
          ) {
            ensureActiveSessionSpeakerAnalysis();
          }
          return;
        }
        if (
          isAutoTtsRequested() &&
          state.liveSegments.some((s) => !(s.speaker_gender || s.voice_id))
        ) {
          ensureActiveSessionSpeakerAnalysis();
        }
        if (msg.restored_from_save) {
          const kb =
            msg.saved_bytes > 0
              ? ` (${Math.max(1, Math.round(Number(msg.saved_bytes) / 1024))}KB)`
              : "";
          const covNote =
            msg.buffer_percent !== undefined && Number(msg.buffer_percent) > 0
              ? ` · ${Math.round(Number(msg.buffer_percent))}% 처리됨`
              : "";
          el("liveStatusMessage").textContent =
            `저장된 진행 상태 복원${kb}${covNote} — 미완료 구간 이어서 작업 중...`;
        }
        if (msg.buffer_percent !== undefined) {
          const isReady = msg.status === "paused_lookahead";
          setLiveWorkProgress({
            active: !isReady && ["loading", "seeking", "streaming"].includes(msg.status),
            phase: isReady ? "ready" : state.liveWorkPhase,
            percent: Number(msg.buffer_percent),
          });
        }
        renderBufferMap();
      } else if (msg.type === "work_progress") {
        if (msg.status) setLiveStatusBadge(msg.status);
        if (msg.message) el("liveStatusMessage").textContent = msg.message;
        if (
          msg.chunk_start !== null &&
          msg.chunk_start !== undefined &&
          msg.chunk_end !== null &&
          msg.chunk_end !== undefined &&
          Number(msg.chunk_end) > Number(msg.chunk_start)
        ) {
          state.liveActiveChunk = {
            start_sec: Number(msg.chunk_start),
            end_sec: Number(msg.chunk_end),
          };
          renderBufferMap();
        }
        setLiveWorkProgress({
          active: true,
          phase: msg.phase || "asr",
          percent: Number(msg.percent ?? state.liveWorkPercent),
          chunkPercent: Number(msg.chunk_percent ?? msg.percent ?? state.liveWorkChunkPercent),
          message: msg.message || "",
        });
      } else if (msg.type === "status" || msg.type === "buffer_progress") {
        if (msg.status) setLiveStatusBadge(msg.status);
        if (msg.message) el("liveStatusMessage").textContent = msg.message;
        if (msg.buffered_ahead_sec !== undefined) {
          setBufferedAheadLabel(msg.buffered_ahead_sec);
        }
        if (msg.type === "status" && msg.status === "completed") {
          markLiveSessionCompleted(msg);
          return;
        }
        if (msg.type === "status" && msg.status === "paused_lookahead") {
          state.liveActiveChunk = null;
          setLiveWorkProgress({
            active: false,
            phase: "ready",
            percent: Number(msg.buffer_percent ?? 100),
            chunkPercent: 100,
            message: msg.message || "",
          });
          if (typeof liveSummaryCtrl?.maybePrefetchFastSummary === "function") {
            liveSummaryCtrl.maybePrefetchFastSummary();
          }
        } else if (
          msg.type === "status" &&
          ["cancelled", "failed"].includes(msg.status)
        ) {
          state.liveActiveChunk = null;
          setLiveWorkProgress({
            active: false,
            phase: "idle",
            percent: 0,
            chunkPercent: 0,
            message: msg.message || "",
          });
        } else if (msg.type === "buffer_progress") {
          setLiveWorkProgress({
            active: true,
            phase: "translate",
            percent: Number(msg.percent ?? msg.buffer_percent ?? state.liveWorkPercent),
            chunkPercent: 100,
            message: msg.message || "구간 자막 확보 완료",
          });
        } else if (msg.message) {
          setLiveWorkProgress({
            active: true,
            percent:
              msg.buffer_percent !== undefined
                ? Number(msg.buffer_percent)
                : state.liveWorkPercent,
            message: msg.message,
          });
        }
        renderBufferMap();
      } else if (msg.type === "seek_ack") {
        if (msg.already_covered) state.liveActiveChunk = null;
        setLiveStatusBadge(msg.status || "seeking");
        el("liveStatusMessage").textContent = msg.already_covered
          ? "이미 자막 생성 완료된 구간으로 이동했습니다."
          : "스킵 구간 감지! 초기 2문장 우선 자막화로 전환합니다...";
        setBufferedAheadLabel(msg.buffered_ahead_sec || 0);
        if (!msg.already_covered) {
          setLiveWorkProgress({
            active: true,
            phase: "extract",
            percent: Number(msg.buffer_percent ?? 2),
            chunkPercent: 10,
            message: "스킵 위치 오디오 추출 준비 중...",
            resetClock: true,
          });
        } else if (msg.buffer_percent !== undefined) {
          setLiveWorkProgress({
            active: state.liveWorkActive,
            phase: state.liveWorkActive ? state.liveWorkPhase : "ready",
            percent: Number(msg.buffer_percent),
          });
        }
        renderBufferMap();
      } else if (msg.type === "subtitle_segment" && msg.segment) {
        upsertLiveTranscriptCard(msg.segment);
        setLiveWorkProgress({
          active: true,
          percent:
            msg.percent !== undefined ? Number(msg.percent) : state.liveWorkPercent,
          chunkPercent:
            msg.chunk_percent !== undefined
              ? Number(msg.chunk_percent)
              : state.liveWorkChunkPercent,
        });
        liveOverlayCtrl.sync();
        renderBufferMap();
        if (state.liveActiveSegIndex === null) {
          scrollLiveTranscriptToTime(el("liveVideo")?.currentTime || 0);
        }
      } else if (msg.type === "subtitle_update" && msg.segment) {
        upsertLiveTranscriptCard(msg.segment);
        liveOverlayCtrl.sync();
        if (
          msg.segment.voice_id ||
          msg.segment.speaker_gender ||
          msg.segment.speech_onset_sec !== undefined
        ) {
          liveTtsDubber?.refreshPrefetch?.();
        }
      } else if (msg.type === "language_detected" && msg.detected_language) {
        const detLang = String(msg.detected_language).trim().toLowerCase();
        if (detLang && detLang !== "auto") {
          state.liveDetectedLanguage = detLang;
          syncLiveTtsForSourceLang(detLang, msg.effective_target_lang || null);
          updatePlayerSettingSummary();
          const langKoMap = { ja: "일본어", en: "영어", zh: "중국어", ko: "한국어", es: "스페인어", fr: "프랑스어", de: "독일어" };
          const detLabel = langKoMap[detLang] || detLang.toUpperCase();
          if (el("liveStatusMessage")) {
            const effTgt = String(msg.effective_target_lang || resolvePlayerTargetLangForSource(detLang)).toLowerCase();
            const tgtSuffix = detLang === "ko" && effTgt !== "ko" ? ` → ${langKoMap[effTgt] || effTgt.toUpperCase()} 번역·더빙` : "";
            el("liveStatusMessage").textContent = `원어 자동 인식 완료: ${detLabel} (${detLang})${tgtSuffix} — 세션 고정`;
          }
        }
      } else if (msg.type === "error") {
        setLiveStatusBadge("failed");
        el("liveStatusMessage").textContent = msg.message || "세션 오류";
        setLiveWorkProgress({
          active: false,
          phase: "idle",
          percent: 0,
          chunkPercent: 0,
          message: "",
        });
        stopLiveSession(false);
      }
    };

    es.onerror = () => {
      if (state.liveSessionId && !state.liveCompleted) {
        stopLiveSession(false);
      }
    };

    if (!state.liveCompleted) {
      state.liveHeartbeatTimer = setInterval(sendLiveHeartbeat, 1000);
    }
    if (!deferInitialPlay) {
      video.play().catch(() => {});
    }
  } catch (err) {
    await showAppAlert(err.message, { title: "실시간 자막 오류", tone: "danger" });
    await stopLiveSession(false);
  } finally {
    state.liveStarting = false;
  }
}

async function exportLiveSubtitles(fmt) {
  const exportSid = state.liveSessionId || state.liveExportSessionId;
  if (!exportSid || !state.liveSegments.length) return;
  const offsetSec = Number(state.liveSubtitleOffsetSec || 0);
  const res = await fetch(`/api/player/sessions/${exportSid}/export`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      segments: state.liveSegments,
      formats: [fmt],
      bilingual: liveOverlayCtrl.getDisplayMode() === "both",
      save_next_to_video: true,
      offset_sec: offsetSec,
    }),
  });
  const data = await res.json();
  if (res.ok) {
    state.livePendingEdits.clear();
    state.liveHasSavedState = true;
    syncLiveSaveButtonUI();
    if (isYouTubeUrl(state.liveVideoPath)) {
      const bilingual = liveOverlayCtrl.getDisplayMode() === "both" ? "true" : "false";
      const dlLink = document.createElement("a");
      dlLink.href = `/api/player/sessions/${exportSid}/download/${encodeURIComponent(fmt)}?bilingual=${bilingual}&offset_sec=${encodeURIComponent(offsetSec)}`;
      dlLink.download = "";
      dlLink.style.display = "none";
      document.body.appendChild(dlLink);
      dlLink.click();
      dlLink.remove();
    }
    showToast(
      `.${fmt.toUpperCase()} 자막 저장 완료`,
      Object.values(data.saved || {}).join("\n")
    );
  } else {
    showToast("자막 저장 실패", data.detail || "저장 중 오류가 발생했습니다.", true);
  }
}

async function muxLiveVideo() {
  const exportSid = state.liveSessionId || state.liveExportSessionId;
  if (!exportSid || !state.liveSegments.length) return;
  const offsetSec = Number(state.liveSubtitleOffsetSec || 0);
  const btn = el("playerMuxVideoBtn");
  const labelSpan = btn?.querySelector("span");
  const prevLabel = labelSpan?.textContent || "영상병합";
  if (btn) btn.disabled = true;
  if (labelSpan) labelSpan.textContent = "병합 중";
  try {
    const res = await fetch(`/api/player/sessions/${exportSid}/mux`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        segments: state.liveSegments,
        container: el("muxContainerSelect")?.value || "auto",
        bilingual: liveOverlayCtrl.getDisplayMode() === "both",
        save_next_to_video: true,
        offset_sec: offsetSec,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "영상 병합 실패");
    if (isYouTubeUrl(state.liveVideoPath) && data.download_url) {
      const dlLink = document.createElement("a");
      dlLink.href = data.download_url;
      dlLink.download = data.filename || "";
      dlLink.style.display = "none";
      document.body.appendChild(dlLink);
      dlLink.click();
      dlLink.remove();
    }
    showToast("무손실 영상+자막 병합 완료", data.output_path || data.filename);
  } catch (err) {
    showToast("영상 병합 실패", err.message, true);
  } finally {
    if (btn) btn.disabled = state.liveSegments.length === 0;
    if (labelSpan) labelSpan.textContent = prevLabel;
  }
}

let _liveVolumeOsdTimer = null;

function showLiveVolumeOsd(percent, muted) {
  const osd = el("liveStageVolumeOsd");
  const txt = el("liveStageVolumeOsdText");
  if (!osd || !txt) return;
  const pct = Math.max(0, Math.min(100, Math.round(Number(percent || 0))));
  txt.textContent = muted || pct === 0 ? "🔇 음소거 (0%)" : `🔊 ${pct}%`;
  osd.classList.remove("hidden");
  clearTimeout(_liveVolumeOsdTimer);
  _liveVolumeOsdTimer = setTimeout(() => {
    osd.classList.add("hidden");
  }, 1100);
}

function syncMuteButtonUI() {
  const stageBtn = el("liveStageMuteBtn");
  const stageAudioCtrl = el("liveStageAudioCtrl");
  const stageVol = el("liveStageVolume");
  const stageVolPct = el("liveStageVolumePct");
  const video = el("liveVideo");
  const muted =
    Boolean(video?.muted) ||
    Number(video?.volume ?? 1) === 0;
  const volPct = muted ? 0 : Math.round(Number(video?.volume ?? 1) * 100);
  const titleText = muted
    ? "음소거 해제 (단축키 M)"
    : "음소거 (단축키 M)";

  if (stageBtn) {
    stageBtn.classList.toggle("is-muted", muted);
    stageBtn.querySelector(".ico-vol-on")?.classList.toggle("hidden", muted);
    stageBtn.querySelector(".ico-vol-off")?.classList.toggle("hidden", !muted);
    stageBtn.title = titleText;
  }
  if (stageAudioCtrl) {
    stageAudioCtrl.classList.toggle("is-paired-audio", Boolean(state.livePairedAudioActive));
  }
  if (stageVol && document.activeElement !== stageVol) {
    stageVol.value = String(Math.max(0, Math.min(100, volPct)));
  }
  if (stageVolPct) {
    stageVolPct.textContent = `${Math.max(0, Math.min(100, volPct))}%`;
  }
}

function adjustLiveVolume(delta) {
  const video = el("liveVideo");
  if (!video) return;
  const res = window.SubstreamPlayerAudio.adjustVolume(video, delta);
  savePlayerAudio(video.muted, video.volume);
  syncPairedAudioNow(!video.paused);
  syncMuteButtonUI();
  showLiveVolumeOsd(res.percent, res.muted);
}

function toggleLiveMute() {
  const video = el("liveVideo");
  if (!video) return;
  window.SubstreamPlayerAudio.toggle(video);
  savePlayerAudio(video.muted, video.volume);
  syncPairedAudioNow(!video.paused);
  syncMuteButtonUI();
  showLiveVolumeOsd(Math.round(Number(video.volume ?? 1) * 100), Boolean(video.muted));
}

async function toggleLivePip() {
  const video = el("liveVideo");
  if (!video || !document.pictureInPictureEnabled) return;
  if (!video.getAttribute("src")) {
    showToast("작은 창(PiP)", "영상을 먼저 선택하면 작은 창으로 띄울 수 있습니다.");
    return;
  }
  try {
    if (document.pictureInPictureElement === video) {
      await document.exitPictureInPicture();
    } else {
      await video.requestPictureInPicture();
    }
  } catch {
    showToast("작은 창(PiP) 전환 실패", "브라우저가 현재 영상에서 PiP를 지원하지 않습니다.", true);
  }
}

function setupCustomPlayerHud(video) {
  const stage = el("liveVideoStage");
  const hud = el("livePlayerHud");
  const playBtn = el("liveHudPlayBtn");
  const timeEl = el("liveHudTime");
  const seekBar = el("liveHudSeekBar");
  const seekBuffered = el("liveHudSeekBuffered");
  const seekFill = el("liveHudSeekFill");
  const seekThumb = el("liveHudSeekThumb");
  const seekTooltip = el("liveHudSeekTooltip");
  const captionBtn = el("liveHudCaptionBtn");
  const speedBtn = el("liveHudSpeedBtn");
  const burstEl = el("liveStagePlayBurst");
  if (!video || !stage || !hud) return;

  let hudIdleTimer = null;
  let burstTimer = null;
  let isHoveringHud = false;
  let scrubbing = false;
  let scrubRatio = 0;
  let clickPlayTimer = null;
  let preStageClickPlaying = false;
  let lastStageDownAt = 0;

  const getTotalDuration = () => {
    const vidDur = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0;
    const stateDur = Number(state.liveDurationSec || 0);
    return Math.max(vidDur, stateDur);
  };

  const triggerPlayBurst = (isPlayingNow) => {
    if (!burstEl) return;
    burstEl.querySelector(".ico-burst-play")?.classList.toggle("hidden", !isPlayingNow);
    burstEl.querySelector(".ico-burst-pause")?.classList.toggle("hidden", isPlayingNow);
    burstEl.classList.remove("hidden");
    void burstEl.offsetWidth;
    clearTimeout(burstTimer);
    burstTimer = setTimeout(() => {
      burstEl.classList.add("hidden");
    }, 440);
  };

  const togglePlayPauseWithBurst = () => {
    if (!video.getAttribute("src")) return;
    wakeHud();
    if (video.paused || video.ended) {
      video.play().catch(() => {});
      triggerPlayBurst(true);
    } else {
      video.pause();
      triggerPlayBurst(false);
    }
  };

  const syncPlayBtn = () => {
    if (!playBtn) return;
    const playing = !video.paused && !video.ended;
    playBtn.querySelector(".ico-play")?.classList.toggle("hidden", playing);
    playBtn.querySelector(".ico-pause")?.classList.toggle("hidden", !playing);
    playBtn.title = playing ? "일시정지 (Space, K)" : "재생 (Space, K)";
  };

  const syncSeekAndTime = () => {
    const dur = getTotalDuration();
    const cur = scrubbing
      ? scrubRatio * dur
      : Math.max(0, Number(video.currentTime || 0));
    const pct = dur > 0 ? Math.max(0, Math.min(100, (cur / dur) * 100)) : 0;

    if (seekFill) seekFill.style.width = `${pct.toFixed(2)}%`;
    if (seekThumb) seekThumb.style.left = `${pct.toFixed(2)}%`;
    if (seekBar) seekBar.setAttribute("aria-valuenow", String(Math.round(pct)));
    if (timeEl) timeEl.textContent = `${formatClock(cur)} / ${formatClock(dur)}`;

    if (seekBuffered) {
      let bufEnd = 0;
      try {
        for (let i = 0; i < video.buffered.length; i += 1) {
          const s = video.buffered.start(i);
          const e = video.buffered.end(i);
          if (cur >= s - 1 && e > bufEnd) bufEnd = e;
          else if (e > bufEnd && i === video.buffered.length - 1) bufEnd = e;
        }
      } catch {
        // ignore
      }
      const bufPct = dur > 0 ? Math.max(0, Math.min(100, (bufEnd / dur) * 100)) : 0;
      seekBuffered.style.width = `${bufPct.toFixed(2)}%`;
    }
  };

  const syncExtraControls = () => {
    const overlayChk = el("liveOverlayEnabled");
    if (captionBtn && overlayChk) {
      const enabled = Boolean(overlayChk.checked);
      captionBtn.classList.toggle("is-active", enabled);
      captionBtn.setAttribute("aria-pressed", String(enabled));
      captionBtn.title = enabled ? "영상 자막 끄기 (단축키 C)" : "영상 자막 켜기 (단축키 C)";
    }
    if (speedBtn) {
      const rate = Number(video.playbackRate || 1);
      speedBtn.textContent = `${Number(rate.toFixed(2))}x`;
      speedBtn.classList.toggle("is-active", Math.abs(rate - 1) > 0.01);
    }
  };

  const scheduleHudHide = () => {
    clearTimeout(hudIdleTimer);
    if (video.paused || video.ended || isHoveringHud || scrubbing || stage.classList.contains("is-empty")) {
      stage.classList.remove("is-hud-hidden");
      return;
    }
    hudIdleTimer = setTimeout(() => {
      if (!video.paused && !video.ended && !isHoveringHud && !scrubbing) {
        stage.classList.add("is-hud-hidden");
      }
    }, 2200);
  };

  const wakeHud = () => {
    stage.classList.remove("is-hud-hidden");
    scheduleHudHide();
  };

  window.__wakeCustomPlayerHud = wakeHud;
  window.__toggleLivePlayWithBurst = togglePlayPauseWithBurst;
  window.__syncCustomHudControls = () => {
    syncPlayBtn();
    syncSeekAndTime();
    syncExtraControls();
  };

  hud.addEventListener("pointerdown", (e) => e.stopPropagation());
  hud.addEventListener("click", (e) => e.stopPropagation());
  hud.addEventListener("dblclick", (e) => e.stopPropagation());
  hud.addEventListener("mouseenter", () => {
    isHoveringHud = true;
    wakeHud();
  });
  hud.addEventListener("mouseleave", () => {
    isHoveringHud = false;
    scheduleHudHide();
  });

  stage.addEventListener("mousemove", wakeHud);
  stage.addEventListener("pointerdown", (e) => {
    wakeHud();
    if (
      hud.contains(e.target) ||
      el("liveSubtitleOverlay")?.contains(e.target) ||
      el("liveEmptyState")?.contains(e.target)
    ) {
      return;
    }
    const now = performance.now();
    if (now - lastStageDownAt > 420) {
      preStageClickPlaying = !video.paused && !video.ended;
    }
    lastStageDownAt = now;
  });
  stage.addEventListener("mouseleave", () => {
    isHoveringHud = false;
    if (!video.paused && !video.ended && !scrubbing) {
      clearTimeout(hudIdleTimer);
      hudIdleTimer = setTimeout(() => {
        if (!video.paused && !video.ended && !isHoveringHud && !scrubbing) {
          stage.classList.add("is-hud-hidden");
        }
      }, 320);
    }
  });

  stage.addEventListener("click", (e) => {
    if (
      stage.classList.contains("is-empty") ||
      !video.getAttribute("src") ||
      hud.contains(e.target) ||
      el("liveTtsMixerPopover")?.contains(e.target) ||
      el("liveSubtitleOverlay")?.contains(e.target) ||
      el("liveEmptyState")?.contains(e.target)
    ) {
      return;
    }
    if (e.detail >= 2) {
      clearTimeout(clickPlayTimer);
      clickPlayTimer = null;
      return;
    }
    clearTimeout(clickPlayTimer);
    clickPlayTimer = setTimeout(() => {
      clickPlayTimer = null;
      togglePlayPauseWithBurst();
    }, 185);
  });

  stage.addEventListener("dblclick", (e) => {
    if (
      stage.classList.contains("is-empty") ||
      !video.getAttribute("src") ||
      hud.contains(e.target) ||
      el("liveTtsMixerPopover")?.contains(e.target) ||
      el("liveSubtitleOverlay")?.contains(e.target) ||
      el("liveEmptyState")?.contains(e.target)
    ) {
      return;
    }
    clearTimeout(clickPlayTimer);
    clickPlayTimer = null;
    e.preventDefault();
    e.stopPropagation();
    liveOverlayCtrl.toggleFullscreen(preStageClickPlaying);
  });

  playBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    togglePlayPauseWithBurst();
  });

  captionBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    const chk = el("liveOverlayEnabled");
    if (!chk) return;
    chk.checked = !chk.checked;
    chk.dispatchEvent(new Event("change"));
    liveOverlayCtrl.sync();
    syncExtraControls();
  });

  speedBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    const rates = [0.75, 1, 1.25, 1.5];
    const curRate = Number(video.playbackRate || 1);
    const idx = rates.findIndex((r) => Math.abs(r - curRate) < 0.05);
    const nextRate = rates[(idx + 1) % rates.length];
    video.playbackRate = nextRate;
    syncExtraControls();
  });

  el("liveHudWideBtn")?.addEventListener("click", (e) => {
    e.stopPropagation();
    togglePlayerWideMode();
  });

  if (seekBar) {
    const ratioFromClientX = (clientX) => {
      const rect = seekBar.getBoundingClientRect();
      if (!rect.width) return 0;
      return Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    };
    const updateTooltip = (ratio) => {
      if (!seekTooltip) return;
      const dur = getTotalDuration();
      seekTooltip.textContent = formatClock(ratio * dur);
      seekTooltip.style.left = `${Math.max(4, Math.min(96, ratio * 100)).toFixed(2)}%`;
      seekTooltip.classList.remove("hidden");
    };

    seekBar.addEventListener("pointermove", (e) => {
      const r = ratioFromClientX(e.clientX);
      updateTooltip(r);
      if (scrubbing) {
        scrubRatio = r;
        syncSeekAndTime();
      }
    });
    seekBar.addEventListener("pointerleave", () => {
      if (!scrubbing) seekTooltip?.classList.add("hidden");
    });
    seekBar.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      e.stopPropagation();
      scrubbing = true;
      seekBar.classList.add("is-scrubbing");
      seekBar.setPointerCapture?.(e.pointerId);
      scrubRatio = ratioFromClientX(e.clientX);
      updateTooltip(scrubRatio);
      syncSeekAndTime();
      wakeHud();
    });
    const finishScrub = (e) => {
      if (!scrubbing) return;
      scrubbing = false;
      seekBar.classList.remove("is-scrubbing");
      try {
        seekBar.releasePointerCapture?.(e.pointerId);
      } catch {
        // ignore
      }
      seekTooltip?.classList.add("hidden");
      const dur = getTotalDuration();
      if (dur > 0) {
        jumpLiveVideoTo(scrubRatio * dur, false);
      }
      syncSeekAndTime();
      scheduleHudHide();
    };
    seekBar.addEventListener("pointerup", finishScrub);
    seekBar.addEventListener("pointercancel", finishScrub);
    seekBar.addEventListener("keydown", (e) => {
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        jumpLiveVideoTo((video.currentTime || 0) - 5, false);
        wakeHud();
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        jumpLiveVideoTo((video.currentTime || 0) + 5, false);
        wakeHud();
      }
    });
  }

  ["play", "playing", "pause", "ended", "loadedmetadata", "emptied"].forEach((evtName) => {
    video.addEventListener(evtName, () => {
      syncPlayBtn();
      syncSeekAndTime();
      scheduleHudHide();
    });
  });
  ["timeupdate", "progress", "durationchange", "seeked", "seeking"].forEach((evtName) => {
    video.addEventListener(evtName, syncSeekAndTime);
  });
  video.addEventListener("ratechange", syncExtraControls);

  syncPlayBtn();
  syncSeekAndTime();
  syncExtraControls();
  scheduleHudHide();
}

function setupLivePlayerControls() {
  const video = el("liveVideo");
  const pairedAudio = el("livePairedAudio");
  const savedAudio = loadSavedPlayerAudio();
  const initialAudio = window.SubstreamPlayerAudio.initialPreferences(audioLaunch, savedAudio);
  video.muted = initialAudio.muted;
  video.volume = initialAudio.volume;
  if (pairedAudio) {
    pairedAudio.muted = video.muted;
    pairedAudio.volume = video.volume;
  }
  if (audioLaunch.legacyMute) savePlayerAudio(video.muted, video.volume);
  syncMuteButtonUI();

  video.addEventListener("loadedmetadata", () => {
    syncMuteButtonUI();
    syncVideoInternalAudioRouting();
  });
  video.addEventListener("play", () => {
    syncVideoInternalAudioRouting();
    syncPairedAudioNow(true);
    const currentPath = el("playerVideoPath").value.trim();
    if (
      !state.liveStarting &&
      currentPath &&
      (!state.liveSessionId || state.liveVideoPath !== currentPath)
    ) {
      startLiveSession();
    }
    liveTtsDubber?.tick();
  });
  video.addEventListener("playing", () => {
    syncVideoInternalAudioRouting();
    syncPairedAudioNow(true, true);
    liveTtsDubber?.tick();
  });
  video.addEventListener("waiting", () => {
    if (state.livePairedAudioActive && pairedAudio && !pairedAudio.paused) {
      pairedAudio.pause();
    }
    if (
      state.ytQualityPref === "auto" &&
      !state.ytQualitySwitching &&
      performance.now() - state.ytLastSeekAt > 1500 &&
      performance.now() - state.ytLastSwitchAt > 2500
    ) {
      state.ytWaitingTimestamps.push(performance.now());
    }
  });
  video.addEventListener("pause", () => {
    syncPairedAudioNow(false, true);
    liveTtsDubber?.tick();
  });
  video.addEventListener("ended", () => {
    syncPairedAudioNow(false);
    liveTtsDubber?.tick();
    const list = Array.isArray(state.livePlaylist) ? state.livePlaylist : [];
    const hasNext = state.livePlaylistIndex >= 0 && state.livePlaylistIndex < list.length - 1;
    if (hasNext && el("liveAutoNextChk")?.checked) {
      const nextIdx = state.livePlaylistIndex + 1;
      const nextTitle = list[nextIdx]?.title || "다음 화";
      showToast("다음 화 자동 재생", `${nextIdx + 1}/${list.length} · ${nextTitle}`);
      clearTimeout(state.liveNextUpTimer);
      state.liveNextUpTimer = setTimeout(() => {
        playPlaylistIndex(nextIdx);
      }, 1500);
    }
  });
  video.addEventListener("seeking", () => {
    syncPairedAudioNow(false, true);
    liveTtsDubber?.handleSeek();
  });
  video.addEventListener("ratechange", () => syncPairedAudioNow(false));
  video.addEventListener("volumechange", () => {
    syncVideoInternalAudioRouting();
    syncPairedAudioNow(false);
    syncMuteButtonUI();
    savePlayerAudio(video.muted, video.volume);
  });
  video.addEventListener("timeupdate", () => {
    syncPairedAudioNow(false);
    liveTtsDubber?.tick();
    const ab = state.abLoop;
    if (
      ab &&
      ab.a !== null &&
      ab.b !== null &&
      ab.b > ab.a + 0.15 &&
      (video.currentTime || 0) >= ab.b
    ) {
      video.currentTime = ab.a;
      syncPairedAudioNow(!video.paused, true);
    }
  });
  video.addEventListener("seeked", () => {
    state.ytLastSeekAt = performance.now();
    syncPairedAudioNow(false, true);
    liveTtsDubber?.handleSeek();
    liveTtsDubber?.tick();
    renderBufferMap();
    notifyLiveSeekImmediate(video.currentTime || 0);
    scrollLiveTranscriptToTime(video.currentTime || 0);
  });
  video.addEventListener("error", () => {
    if (
      state.liveVideoPath &&
      isYouTubeUrl(state.liveVideoPath) &&
      state.ytStreamBaseUrl &&
      !video.dataset.ytAutoFallbackApplied &&
      String(video.currentSrc || video.src || "").includes("quality=")
    ) {
      const resumeAt = Math.max(0, Number(video.currentTime || 0));
      video.dataset.ytAutoFallbackApplied = "1";
      state.ytQualityPref = "auto";
      saveYouTubeQualityPref("auto");
      state.ytActiveQuality = "";
      syncYouTubeQualityUI();
      video.src = state.ytStreamBaseUrl;
      video.load();
      if (resumeAt > 0.25) {
        video.addEventListener("loadedmetadata", () => {
          try { video.currentTime = resumeAt; } catch {}
        }, { once: true });
      }
      showToast("안정 화질로 자동 전환", "고화질 스트림 응답이 지연되어 기본 안정 스트림으로 전환했습니다.");
    }
  });
  if (pairedAudio) {
    pairedAudio.addEventListener("loadeddata", () => {
      if (!video.paused) syncPairedAudioNow(true);
    });
    pairedAudio.addEventListener("canplay", () => {
      if (!video.paused) syncPairedAudioNow(true);
    });
  }

  el("liveStageMuteBtn")?.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleLiveMute();
  });
  const stageVolEl = el("liveStageVolume");
  if (stageVolEl) {
    const applyStageVolume = () => {
      const pct = Math.max(0, Math.min(100, Number(stageVolEl.value || 0)));
      const nextVol = pct / 100;
      video.volume = nextVol;
      video.muted = pct === 0;
      savePlayerAudio(video.muted, video.volume);
      syncPairedAudioNow(!video.paused);
      syncMuteButtonUI();
      showLiveVolumeOsd(pct, video.muted);
    };
    stageVolEl.addEventListener("input", applyStageVolume);
    stageVolEl.addEventListener("change", () => {
      applyStageVolume();
      stageVolEl.blur();
    });
    stageVolEl.addEventListener("pointerup", () => stageVolEl.blur());
  }
  el("liveStageAudioCtrl")?.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      e.stopPropagation();
      window.__wakeCustomPlayerHud?.();
      adjustLiveVolume(e.deltaY < 0 ? 0.05 : -0.05);
    },
    { passive: false }
  );
  el("liveStageActions")?.addEventListener("pointerdown", (e) => e.stopPropagation());
  el("liveStageActions")?.addEventListener("dblclick", (e) => e.stopPropagation());
  el("liveStageActions")?.addEventListener("click", (e) => e.stopPropagation());

  const pipBtn = el("livePipBtn");
  if (pipBtn && document.pictureInPictureEnabled && typeof video.requestPictureInPicture === "function") {
    pipBtn.classList.remove("hidden");
    pipBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleLivePip();
    });
    video.addEventListener("enterpictureinpicture", () => pipBtn.classList.add("is-active"));
    video.addEventListener("leavepictureinpicture", () => pipBtn.classList.remove("is-active"));
  }

  setPlayerWideMode(loadPlayerWideMode(), { persist: false, focusScroll: false });

  el("bufferTimeline").addEventListener("click", (e) => {
    const dur = state.liveDurationSec || video.duration || 0;
    if (dur <= 0) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const ratio = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    jumpLiveVideoTo(ratio * dur, false);
  });

  setupCustomPlayerHud(video);

  el("liveQualitySelect")?.addEventListener("change", (e) => {
    const val = String(e.target.value || "auto").trim() || "auto";
    saveYouTubeQualityPref(val);
    if (val === "auto") {
      state.ytWaitingTimestamps = [];
      state.ytLastSwitchAt = performance.now() - 8000;
      if (state.ytHlsInstance) {
        switchYouTubeQuality("auto", { reason: "manual", force: true });
      } else {
        syncYouTubeQualityUI();
        evaluateAdaptiveYouTubeQuality();
      }
      showToast("유튜브 화질: 자동", "스트리밍 여유에 따라 최적 화질로 자동 전환합니다.");
    } else {
      switchYouTubeQuality(val, { reason: "manual", force: true });
    }
  });

  el("liveChapterBtn")?.addEventListener("click", (evt) => {
    evt.stopPropagation();
    const menu = el("liveChapterMenu");
    const btn = el("liveChapterBtn");
    if (!menu || !btn) return;
    const opening = menu.classList.contains("hidden");
    if (!opening) {
      closeChapterMenu();
      return;
    }
    const activeIdx = Number(btn.dataset.activeIdx || 0);
    renderChapterMenuList(activeIdx);
    menu.classList.remove("hidden");
    btn.setAttribute("aria-expanded", "true");
    positionChapterMenu();
  });
  document.addEventListener("click", (evt) => {
    const menu = el("liveChapterMenu");
    if (!menu || menu.classList.contains("hidden")) return;
    if (menu.contains(evt.target) || evt.target.closest?.("#liveChapterWrap")) return;
    closeChapterMenu();
  });
  document.addEventListener("keydown", (evt) => {
    if (evt.key === "Escape") {
      closeChapterMenu();
    }
  });
  window.addEventListener("resize", positionChapterMenu);

  document.querySelectorAll(".sync-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const delta = Number(btn.dataset.syncDelta || 0);
      setLiveSubtitleOffset((state.liveSubtitleOffsetSec || 0) + delta);
    });
  });
  el("liveSyncResetBtn")?.addEventListener("click", () => {
    setLiveSubtitleOffset(0);
  });

  el("livePrevEpBtn")?.addEventListener("click", () => {
    if (state.livePlaylistIndex > 0) playPlaylistIndex(state.livePlaylistIndex - 1);
  });
  el("liveNextEpBtn")?.addEventListener("click", () => {
    if (state.livePlaylistIndex < state.livePlaylist.length - 1) {
      playPlaylistIndex(state.livePlaylistIndex + 1);
    }
  });
  el("livePlaylistSelect")?.addEventListener("change", (e) => {
    const idx = Number(e.target.value);
    if (Number.isInteger(idx)) playPlaylistIndex(idx);
  });
  el("livePlaylistCloseBtn")?.addEventListener("click", () => {
    clearTimeout(state.liveNextUpTimer);
    state.liveNextUpTimer = null;
    state.livePlaylist = [];
    state.livePlaylistIndex = -1;
    syncPlaylistBarUI();
  });

  el("liveLoopABtn")?.addEventListener("click", () => setAbPointA());
  el("liveLoopBBtn")?.addEventListener("click", () => setAbPointB());
  el("liveLoopClearBtn")?.addEventListener("click", () => clearAbLoop());

  initShadowingControls();

  const ttsChk = el("liveTtsEnabled");
  const ttsSubBox = el("liveTtsSubControls");
  const ttsEngineSel = el("liveTtsEngine");
  const ttsVoiceSel = el("liveTtsVoice");
  const ttsSpeedSel = el("liveTtsSpeed");
  const ttsTestBtn = el("liveTtsTestBtn");
  const dubber = ensureTtsDubber();
  if (ttsChk && dubber) {
    const initialPrefs = loadTtsPrefs();
    let curTtsVolume = normalizeTtsVolume(initialPrefs.ttsVolume);
    let curDuckLevel = normalizeTtsDuckLevel(initialPrefs.duckLevel);
    if (ttsEngineSel) ttsEngineSel.value = initialPrefs.engine;
    populateTtsVoiceOptions(ttsVoiceSel, initialPrefs.engine, initialPrefs.voiceId);
    if (ttsSpeedSel) ttsSpeedSel.value = String(initialPrefs.speed);
    ttsChk.checked = Boolean(initialPrefs.enabled);

    let activeMixerAnchor = null;

    const setRangeFill = (rangeEl, pctVal, isDub) => {
      if (!rangeEl) return;
      const clampedPct = Math.max(0, Math.min(100, pctVal));
      rangeEl.style.setProperty("--pct", `${clampedPct.toFixed(1)}%`);
      if (isDub) {
        rangeEl.classList.toggle("is-boost", Number(rangeEl.value || 0) > 100);
      }
    };

    const formatDuckPctText = (duckPct) => {
      if (duckPct <= 0) return "0% · 음소거";
      if (duckPct >= 100) return "100% · 유지";
      return `${duckPct}%`;
    };

    syncTtsMixerUI = () => {
      const dubPct = Math.round(curTtsVolume * 100);
      const duckPct = Math.round(curDuckLevel * 100);
      const isBoost = dubPct > 100;
      const readout = el("liveTtsMixerReadout");
      if (readout) {
        readout.textContent = `더빙 ${dubPct}% · 원음 ${duckPct}%`;
      }
      const hudMixerBtn = el("liveHudTtsMixerBtn");
      if (hudMixerBtn) {
        const ttsOn = Boolean(ttsChk.checked);
        hudMixerBtn.classList.toggle("hidden", !ttsOn);
        hudMixerBtn.textContent = `더빙 ${dubPct}% · 원음 ${duckPct}%`;
      }

      [
        ["liveTtsVolumeRange", "liveTtsVolumeVal", "liveTtsVolumeBoostTag"],
        ["settingsTtsVolumeRange", "settingsTtsVolumeVal", "settingsTtsVolumeBoostTag"],
      ].forEach(([rangeId, valId, tagId]) => {
        const r = el(rangeId);
        const v = el(valId);
        const tag = el(tagId);
        if (r) {
          r.value = String(dubPct);
          setRangeFill(r, (dubPct / 200) * 100, true);
        }
        if (v) v.textContent = `${dubPct}%`;
        if (tag) tag.classList.toggle("hidden", !isBoost);
      });

      [
        ["liveTtsDuckingRange", "liveTtsDuckingVal"],
        ["settingsTtsDuckingRange", "settingsTtsDuckingVal"],
      ].forEach(([rangeId, valId]) => {
        const r = el(rangeId);
        const v = el(valId);
        if (r) {
          r.value = String(duckPct);
          setRangeFill(r, duckPct, false);
        }
        if (v) v.textContent = formatDuckPctText(duckPct);
      });

      document.querySelectorAll("[data-tts-preset]").forEach((btn) => {
        const key = btn.dataset.ttsPreset;
        const preset = TTS_MIXER_PRESETS[key];
        const matched = Boolean(
          preset &&
            Math.abs(preset.ttsVolume - curTtsVolume) < 0.026 &&
            Math.abs(preset.duckLevel - curDuckLevel) < 0.026
        );
        btn.classList.toggle("is-active", matched);
      });
    };

    const persistAndApplyTts = (toggleEnabled = null) => {
      const nextEngine = normalizeTtsEngineChoice(ttsEngineSel?.value || "supertonic");
      const nextVoice = populateTtsVoiceOptions(ttsVoiceSel, nextEngine, ttsVoiceSel?.value || "auto");
      const next = {
        enabled: Boolean(toggleEnabled !== null ? toggleEnabled : ttsChk.checked),
        engine: nextEngine,
        voiceId: nextVoice,
        speed: Number(ttsSpeedSel?.value || 1.08),
        ttsVolume: curTtsVolume,
        duckLevel: curDuckLevel,
      };
      saveTtsPrefs(next);
      if (ttsSubBox) ttsSubBox.classList.toggle("hidden", !next.enabled);
      dubber.updateConfig({
        engine: next.engine,
        voiceId: next.voiceId,
        speed: next.speed,
        ttsVolume: next.ttsVolume,
        duckLevel: next.duckLevel,
      });
      if (toggleEnabled !== null || dubber.isEnabled() !== next.enabled) {
        dubber.setEnabled(next.enabled);
        syncTtsTickTimer();
      }
      if (!next.enabled) {
        closeTtsMixerPopover();
      }
      if (
        next.enabled &&
        (String(next.voiceId).toLowerCase() === "auto" || next.engine === "qwen3_clone")
      ) {
        ensureActiveSessionSpeakerAnalysis();
      }
      liveOverlayCtrl.sync();
      syncLiveSpeakerBadges();
      syncSettingsTtsMirrors();
    };

    const applyTtsMixerLevels = ({ nextVolume = null, nextDuck = null } = {}) => {
      if (nextVolume !== null && nextVolume !== undefined) {
        curTtsVolume = normalizeTtsVolume(nextVolume);
      }
      if (nextDuck !== null && nextDuck !== undefined) {
        curDuckLevel = normalizeTtsDuckLevel(nextDuck);
      }
      syncTtsMixerUI();
      persistAndApplyTts(null);
    };

    const syncMixerHostParent = () => {
      const pop = el("liveTtsMixerPopover");
      if (!pop) return;
      const fsEl = document.fullscreenElement || null;
      const targetParent = fsEl && (fsEl === el("liveVideoStage") || fsEl === el("liveVideo"))
        ? el("liveVideoStage")
        : document.body;
      if (targetParent && pop.parentElement !== targetParent) {
        targetParent.appendChild(pop);
      }
    };

    const positionTtsMixerPopover = () => {
      const pop = el("liveTtsMixerPopover");
      if (!pop || pop.classList.contains("hidden")) return;
      const anchor = activeMixerAnchor || el("liveTtsMixerBtn");
      if (!anchor) return;
      syncMixerHostParent();
      const rect = anchor.getBoundingClientRect();
      const popRect = pop.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      let left = rect.left + rect.width / 2 - popRect.width / 2;
      left = Math.max(12, Math.min(vw - popRect.width - 12, left));
      const spaceAbove = rect.top - 12;
      const spaceBelow = vh - rect.bottom - 12;
      let top = spaceAbove >= popRect.height + 8 || spaceAbove > spaceBelow
        ? Math.max(12, rect.top - popRect.height - 8)
        : Math.min(vh - popRect.height - 12, rect.bottom + 8);
      pop.style.left = `${Math.round(left)}px`;
      pop.style.top = `${Math.round(top)}px`;
    };

    const closeTtsMixerPopover = () => {
      const pop = el("liveTtsMixerPopover");
      if (pop) {
        pop.classList.add("hidden");
        if (pop.parentElement !== document.body && !document.fullscreenElement) {
          document.body.appendChild(pop);
        }
      }
      el("liveTtsMixerBtn")?.setAttribute("aria-expanded", "false");
      el("liveHudTtsMixerBtn")?.setAttribute("aria-expanded", "false");
      activeMixerAnchor = null;
    };

    const toggleTtsMixerPopover = (anchorBtn) => {
      const pop = el("liveTtsMixerPopover");
      if (!pop || !anchorBtn) return;
      const isOpen = !pop.classList.contains("hidden");
      if (isOpen && activeMixerAnchor === anchorBtn) {
        closeTtsMixerPopover();
        return;
      }
      activeMixerAnchor = anchorBtn;
      syncTtsMixerUI();
      pop.classList.remove("hidden");
      el("liveTtsMixerBtn")?.setAttribute("aria-expanded", String(anchorBtn === el("liveTtsMixerBtn")));
      el("liveHudTtsMixerBtn")?.setAttribute("aria-expanded", String(anchorBtn === el("liveHudTtsMixerBtn")));
      positionTtsMixerPopover();
    };

    el("liveTtsMixerBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleTtsMixerPopover(el("liveTtsMixerBtn"));
    });
    el("liveHudTtsMixerBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleTtsMixerPopover(el("liveHudTtsMixerBtn"));
    });
    el("liveTtsMixerResetBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      applyTtsMixerLevels({
        nextVolume: TTS_MIXER_DEFAULT_VOLUME,
        nextDuck: TTS_MIXER_DEFAULT_DUCK,
      });
    });
    el("liveTtsMixerTestBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      ttsTestBtn?.click();
    });

    const bindMixerRange = (rangeId, onPct) => {
      const r = el(rangeId);
      if (!r) return;
      r.addEventListener("input", () => onPct(Number(r.value) / 100));
      r.addEventListener(
        "wheel",
        (e) => {
          e.preventDefault();
          const step = Number(r.step || 5);
          const minV = Number(r.min || 0);
          const maxV = Number(r.max || 100);
          const dir = e.deltaY < 0 ? 1 : -1;
          const nextPct = Math.max(minV, Math.min(maxV, Number(r.value || 0) + dir * step));
          r.value = String(nextPct);
          onPct(nextPct / 100);
        },
        { passive: false }
      );
    };

    bindMixerRange("liveTtsVolumeRange", (v) => applyTtsMixerLevels({ nextVolume: v }));
    bindMixerRange("liveTtsDuckingRange", (d) => applyTtsMixerLevels({ nextDuck: d }));
    bindMixerRange("settingsTtsVolumeRange", (v) => applyTtsMixerLevels({ nextVolume: v }));
    bindMixerRange("settingsTtsDuckingRange", (d) => applyTtsMixerLevels({ nextDuck: d }));

    document.querySelectorAll("[data-tts-preset]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const preset = TTS_MIXER_PRESETS[btn.dataset.ttsPreset];
        if (!preset) return;
        applyTtsMixerLevels({ nextVolume: preset.ttsVolume, nextDuck: preset.duckLevel });
      });
    });

    document.addEventListener("click", (evt) => {
      const pop = el("liveTtsMixerPopover");
      if (!pop || pop.classList.contains("hidden")) return;
      if (
        pop.contains(evt.target) ||
        evt.target.closest?.("#liveTtsMixerBtn") ||
        evt.target.closest?.("#liveHudTtsMixerBtn")
      ) {
        return;
      }
      closeTtsMixerPopover();
    });
    document.addEventListener("keydown", (evt) => {
      if (evt.key === "Escape") closeTtsMixerPopover();
    });
    document.addEventListener("fullscreenchange", () => {
      syncMixerHostParent();
      positionTtsMixerPopover();
    });
    window.addEventListener("resize", positionTtsMixerPopover);

    if (ttsSubBox) ttsSubBox.classList.toggle("hidden", !ttsChk.checked);
    syncTtsMixerUI();
    syncSettingsTtsMirrors();
    if (ttsChk.checked) {
      dubber.setEnabled(true);
      syncTtsTickTimer();
      ensureActiveSessionSpeakerAnalysis();
    }

    ttsChk.addEventListener("change", () => {
      const curLang = String(state.liveDetectedLanguage || el("playerSourceLang")?.value || "")
        .split("-")[0]
        .trim()
        .toLowerCase();
      if (ttsChk.checked && curLang === "ko") {
        state.liveTtsManualKoreanOverride = true;
        state.liveTtsAutoPausedForKorean = false;
      } else if (!ttsChk.checked) {
        state.liveTtsAutoPausedForKorean = false;
      }
      persistAndApplyTts(ttsChk.checked);
    });
    ttsEngineSel?.addEventListener("change", () => {
      // 엔진 변경 시 해당 엔진의 기본 추천 목소리(auto / clone)로 자연 전환
      if (ttsVoiceSel) {
        const nextEngine = normalizeTtsEngineChoice(ttsEngineSel.value);
        populateTtsVoiceOptions(ttsVoiceSel, nextEngine, nextEngine === "qwen3_clone" ? "clone" : "auto");
      }
      persistAndApplyTts(null);
    });
    ttsVoiceSel?.addEventListener("change", () => persistAndApplyTts(null));
    ttsSpeedSel?.addEventListener("change", () => persistAndApplyTts(null));
    ttsTestBtn?.addEventListener("click", async () => {
      ttsTestBtn.disabled = true;
      const popTestBtn = el("liveTtsMixerTestBtn");
      if (popTestBtn) popTestBtn.disabled = true;
      try {
        const res = await dubber.playTestSample();
        const usedVoice = res.voiceId || ttsVoiceSel?.value || "auto";
        showToast("AI 더빙 테스트 재생", `${res.engine || "supertonic"} · ${usedVoice} · ${res.durationSec.toFixed(2)}초`);
      } catch (err) {
        showToast("AI 더빙 테스트 실패", err?.message || "샘플 합성 오류", true);
      } finally {
        ttsTestBtn.disabled = false;
        if (popTestBtn) popTestBtn.disabled = false;
      }
    });
  }

  document.addEventListener(
    "keydown",
    (e) => {
      const inStageFs =
        document.fullscreenElement === el("liveVideoStage") ||
        document.fullscreenElement === video ||
        Boolean(el("liveVideoStage")?.classList.contains("is-pseudo-fullscreen"));
      if (state.mode !== "player" && state.mode !== "batch" && !inStageFs) return;
      if (e.ctrlKey || e.metaKey) return;
      const activeEl = document.activeElement;
      const tag = (activeEl?.tagName || "").toUpperCase();
      const isStageVolInput = activeEl === el("liveStageVolume");
      if (
        !isStageVolInput &&
        (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || activeEl?.isContentEditable)
      ) {
        return;
      }

      const activeOverlayCtrl =
        state.mode === "batch" && !inStageFs
          ? el("videoPreview")?.getAttribute("src")
            ? batchOverlayCtrl
            : null
          : video.getAttribute("src")
            ? liveOverlayCtrl
            : null;
      if (!activeOverlayCtrl) return;

      const key = (e.key || "").toLowerCase();
      if ((e.shiftKey || e.altKey) && e.code === "ArrowUp") {
        if (isStageVolInput) activeEl.blur();
        e.preventDefault();
        e.stopPropagation();
        activeOverlayCtrl.nudgePosition(2.5);
        return;
      }
      if ((e.shiftKey || e.altKey) && e.code === "ArrowDown") {
        if (isStageVolInput) activeEl.blur();
        e.preventDefault();
        e.stopPropagation();
        activeOverlayCtrl.nudgePosition(-2.5);
        return;
      }
      if ((e.shiftKey || e.altKey) && (key === "r" || e.code === "KeyR")) {
        if (isStageVolInput) activeEl.blur();
        e.preventDefault();
        e.stopPropagation();
        activeOverlayCtrl.resetLayout();
        return;
      }
      if (
        e.key === "+" ||
        e.key === "=" ||
        e.code === "Equal" ||
        e.code === "NumpadAdd"
      ) {
        if (isStageVolInput) activeEl.blur();
        e.preventDefault();
        e.stopPropagation();
        activeOverlayCtrl.adjustScale(0.08);
        return;
      }
      if (
        e.key === "-" ||
        e.key === "_" ||
        e.code === "Minus" ||
        e.code === "NumpadSubtract"
      ) {
        if (isStageVolInput) activeEl.blur();
        e.preventDefault();
        e.stopPropagation();
        activeOverlayCtrl.adjustScale(-0.08);
        return;
      }
    },
    true
  );

  document.addEventListener(
    "keydown",
    (e) => {
      const inStageFs =
        document.fullscreenElement === el("liveVideoStage") ||
        document.fullscreenElement === video ||
        Boolean(el("liveVideoStage")?.classList.contains("is-pseudo-fullscreen"));
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const activeEl = document.activeElement;
      const tag = (activeEl?.tagName || "").toUpperCase();
      const isStageVolInput = activeEl === el("liveStageVolume");
      if (
        !isStageVolInput &&
        (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || activeEl?.isContentEditable)
      ) {
        return;
      }

      const key = (e.key || "").toLowerCase();
      const code = e.code || "";

      // 일괄 처리 미리보기 플레이어에서도 ↑/↓ 키 볼륨 조절 지원
      if (state.mode === "batch" && !inStageFs && !e.shiftKey) {
        const previewVideo = el("videoPreview");
        if (previewVideo?.getAttribute("src") && (code === "ArrowUp" || code === "ArrowDown")) {
          e.preventDefault();
          e.stopPropagation();
          const res = window.SubstreamPlayerAudio.adjustVolume(
            previewVideo,
            code === "ArrowUp" ? 0.05 : -0.05
          );
          savePlayerAudio(previewVideo.muted, previewVideo.volume);
          showToast("미리보기 음량", res.muted ? "음소거 (0%)" : `${res.percent}%`);
        }
        return;
      }

      if (state.mode !== "player" && !inStageFs) return;
      if (isStageVolInput) activeEl.blur();

      if ((key === "t" || code === "KeyT") && !inStageFs) {
        e.preventDefault();
        e.stopPropagation();
        togglePlayerWideMode();
        return;
      }

      if (!video.getAttribute("src")) return;

      if (code === "Space" || key === "k" || code === "KeyK") {
        e.preventDefault();
        e.stopPropagation();
        if (typeof window.__toggleLivePlayWithBurst === "function") {
          window.__toggleLivePlayWithBurst();
        } else if (video.paused) {
          video.play().catch(() => {});
        } else {
          video.pause();
        }
      } else if ((code === "ArrowUp" || code === "ArrowDown") && !e.shiftKey) {
        e.preventDefault();
        e.stopPropagation();
        window.__wakeCustomPlayerHud?.();
        adjustLiveVolume(code === "ArrowUp" ? 0.05 : -0.05);
      } else if (code === "ArrowLeft") {
        e.preventDefault();
        e.stopPropagation();
        window.__wakeCustomPlayerHud?.();
        jumpLiveVideoTo((video.currentTime || 0) - 5, false);
      } else if (code === "ArrowRight") {
        e.preventDefault();
        e.stopPropagation();
        window.__wakeCustomPlayerHud?.();
        jumpLiveVideoTo((video.currentTime || 0) + 5, false);
      } else if (key === "j" || code === "KeyJ") {
        e.preventDefault();
        e.stopPropagation();
        window.__wakeCustomPlayerHud?.();
        jumpLiveVideoTo((video.currentTime || 0) - 10, false);
      } else if (key === "l" || code === "KeyL") {
        e.preventDefault();
        e.stopPropagation();
        window.__wakeCustomPlayerHud?.();
        jumpLiveVideoTo((video.currentTime || 0) + 10, false);
      } else if (key === "m" || code === "KeyM") {
        e.preventDefault();
        e.stopPropagation();
        window.__wakeCustomPlayerHud?.();
        toggleLiveMute();
      } else if (key === "p" || code === "KeyP") {
        e.preventDefault();
        e.stopPropagation();
        toggleLivePip();
      } else if (key === "f" || code === "KeyF") {
        e.preventDefault();
        e.stopPropagation();
        window.__wakeCustomPlayerHud?.();
        liveOverlayCtrl.toggleFullscreen();
      } else if (key === "c" || code === "KeyC") {
        e.preventDefault();
        e.stopPropagation();
        window.__wakeCustomPlayerHud?.();
        el("liveOverlayEnabled").checked = !el("liveOverlayEnabled").checked;
        liveOverlayCtrl.sync();
      } else if (key === "b" || code === "KeyB") {
        e.preventDefault();
        e.stopPropagation();
        liveOverlayCtrl.cycleDisplayMode({ showHudNotice: true });
      } else if (e.key === "[" || code === "BracketLeft") {
        e.preventDefault();
        e.stopPropagation();
        setAbPointA();
      } else if (e.key === "]" || code === "BracketRight") {
        e.preventDefault();
        e.stopPropagation();
        setAbPointB();
      } else if (e.key === "\\" || code === "Backslash") {
        if (state.abLoop?.a !== null || state.abLoop?.b !== null) {
          e.preventDefault();
          e.stopPropagation();
          clearAbLoop();
        }
      } else if (e.key === "," || code === "Comma") {
        e.preventDefault();
        e.stopPropagation();
        jumpToRelativeSegment(-1);
      } else if (e.key === "." || code === "Period") {
        e.preventDefault();
        e.stopPropagation();
        jumpToRelativeSegment(1);
      } else if (key === "r" || code === "KeyR") {
        e.preventDefault();
        e.stopPropagation();
        replayCurrentSegment();
      } else if (key === "u" || code === "KeyU") {
        e.preventDefault();
        e.stopPropagation();
        const chk = el("liveSegAutoPauseChk");
        if (chk) {
          chk.checked = !chk.checked;
          chk.dispatchEvent(new Event("change"));
          showToast(
            chk.checked ? "문장 끝 자동 정지 ON" : "문장 끝 자동 정지 OFF",
            chk.checked ? "각 자막 문장이 끝나면 일시정지합니다." : "연속 재생 모드로 복귀합니다."
          );
        }
      } else if (e.key >= "0" && e.key <= "9") {
        const dur = state.liveDurationSec || video.duration || 0;
        if (dur > 0) {
          e.preventDefault();
          e.stopPropagation();
          jumpLiveVideoTo((Number(e.key) / 10) * dur, false);
        }
      }
    },
    true
  );
}

function bindVideoCodecFallback(videoEl, getPathFn, getStatusElFn = null) {
  if (!videoEl) return;
  const AUDIO_ONLY_EXTS = new Set([".m4a", ".mp3", ".wav", ".ogg", ".aac", ".flac", ".opus"]);
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  const applyConvertedSrc = (nextSrc, resumeTime, wasPlaying) => {
    videoEl.src = nextSrc;
    videoEl.load();
    if (resumeTime > 0.5 || wasPlaying) {
      videoEl.addEventListener(
        "loadedmetadata",
        () => {
          if (resumeTime > 0.5 && Number.isFinite(videoEl.duration)) {
            videoEl.currentTime = Math.min(resumeTime, Math.max(0, videoEl.duration - 0.5));
          }
          if (wasPlaying) videoEl.play().catch(() => {});
        },
        { once: true }
      );
    }
  };

  const triggerH264Retry = async () => {
    if (videoEl.dataset.h264FallbackApplied === "1") return;
    const rawSrc = videoEl.getAttribute("src") || "";
    if (!rawSrc.startsWith("/api/media/preview") || rawSrc.includes("force_h264=1")) return;
    videoEl.dataset.h264FallbackApplied = "1";
    const mediaPath = String(getPathFn() || "").trim();
    const resumeTime = Number(videoEl.currentTime || 0);
    const wasPlaying = !videoEl.paused;
    const sep = rawSrc.includes("?") ? "&" : "?";
    const nextSrc = `${rawSrc}${sep}force_h264=1`;
    const statusEl = typeof getStatusElFn === "function" ? getStatusElFn() : null;

    showToast("미지원 코덱 감지", "브라우저 호환 H.264/AAC 스트림 변환을 시작합니다.");
    if (!mediaPath) {
      applyConvertedSrc(nextSrc, resumeTime, wasPlaying);
      return;
    }

    try {
      const prepUrl = `/api/media/preview/prepare?path=${encodeURIComponent(mediaPath)}&force_h264=1`;
      const statUrl = `/api/media/preview/status?path=${encodeURIComponent(mediaPath)}&force_h264=1`;
      const prepRes = await fetch(prepUrl, { method: "POST" });
      if (prepRes.ok) {
        let info = await prepRes.json();
        const started = Date.now();
        while (info.state === "running" && Date.now() - started < 10 * 60 * 1000) {
          if (statusEl) {
            statusEl.textContent = info.message || "H.264 호환 변환 중...";
          }
          await sleep(500);
          const sRes = await fetch(statUrl);
          if (!sRes.ok) break;
          info = await sRes.json();
        }
        if (statusEl && info.state === "ready") {
          statusEl.textContent = "H.264/AAC 호환 스트림 준비 완료";
        }
      }
    } catch {
      // 비동기 상태 폴백 실패 시 직접 요청으로 이어서 처리
    }
    applyConvertedSrc(nextSrc, resumeTime, wasPlaying);
  };
  videoEl.addEventListener("error", () => {
    triggerH264Retry();
  });
  videoEl.addEventListener("loadedmetadata", () => {
    const mediaPath = String(getPathFn() || "").trim().toLowerCase();
    const dotIdx = mediaPath.lastIndexOf(".");
    const ext = dotIdx >= 0 ? mediaPath.slice(dotIdx) : "";
    if (ext && !AUDIO_ONLY_EXTS.has(ext) && Number(videoEl.videoWidth || 0) === 0) {
      triggerH264Retry();
    }
  });
}

// ============================================================================
// 이벤트 바인딩 및 초기화
// ============================================================================

bindVideoCodecFallback(el("liveVideo"), () => state.liveVideoPath, () => el("liveStatusMessage"));
bindVideoCodecFallback(el("videoPreview"), () => state.activeVideoPath, () => el("statusMessage"));

el("tabPlayerBtn").addEventListener("click", () => switchMode("player"));
el("tabBatchBtn").addEventListener("click", () => switchMode("batch"));
if (el("tabSettingsBtn")) {
  el("tabSettingsBtn").addEventListener("click", () => {
    const modal = el("settingsModal");
    if (modal && !modal.classList.contains("hidden")) closeSettingsModal();
    else openSettingsModal("quick");
  });
}
if (el("playerSettingSummaryBtn")) {
  el("playerSettingSummaryBtn").addEventListener("click", () => openSettingsModal("quick"));
}
if (el("closeSettingsModalBtn")) {
  el("closeSettingsModalBtn").addEventListener("click", closeSettingsModal);
}
if (el("closeSettingsFooterBtn")) {
  el("closeSettingsFooterBtn").addEventListener("click", closeSettingsModal);
}
if (el("settingsModal")) {
  el("settingsModal").addEventListener("click", (e) => {
    if (e.target === el("settingsModal")) closeSettingsModal();
  });
}
document.querySelectorAll("[data-settings-tab]").forEach((btn) => {
  btn.addEventListener("click", () => {
    setSettingsModalTab(btn.dataset.settingsTab || "quick");
  });
});
if (el("settingsOpenModelsBtn")) {
  el("settingsOpenModelsBtn").addEventListener("click", openModelManagerModal);
}

// Phase 1 바인딩
el("asrPreset").addEventListener("change", updatePresetDescription);
el("sourceLang")?.addEventListener("change", () => {
  const lang = el("sourceLang")?.value || "auto";
  const rec = getRecommendedPresetForLang(lang);
  if (el("asrPreset") && state.presets?.[rec]) {
    el("asrPreset").value = rec;
    renderPresetOptions();
  }
  updatePresetDescription();
  syncLangProfileButtons();
});
document.querySelectorAll("[data-batch-lang-profile]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const lang = btn.dataset.batchLangProfile || "auto";
    const preset = btn.dataset.preset || getRecommendedPresetForLang(lang);
    if (el("sourceLang")) el("sourceLang").value = lang;
    if (el("asrPreset") && state.presets?.[preset]) {
      el("asrPreset").value = preset;
      renderPresetOptions();
    }
    updatePresetDescription();
    syncLangProfileButtons();
  });
});
if (el("asrBackend")) {
  el("asrBackend").addEventListener("change", () => {
    const backend = el("asrBackend").value;
    const presetSel = el("asrPreset");
    if (!presetSel || !state.presets) return;
    const curInfo = state.presets[presetSel.value];
    if (backend === "qwen3_asr" && curInfo?.backend !== "qwen3_asr") {
      const firstQwen = Object.keys(state.presets).find((k) => state.presets[k]?.backend === "qwen3_asr");
      if (firstQwen) {
        presetSel.value = firstQwen;
        updatePresetDescription();
      }
    } else if (backend === "faster_whisper" && curInfo?.backend === "qwen3_asr") {
      const fallbackPreset = state.presets[state.defaultAsrPreset]?.backend === "qwen3_asr"
        ? "accurate_v3"
        : (state.defaultAsrPreset || "accurate_v3");
      if (state.presets[fallbackPreset]) {
        presetSel.value = fallbackPreset;
        updatePresetDescription();
      }
    }
  });
}
el("translatorBackend").addEventListener("change", updateTranslatorFields);
el("startBtn").addEventListener("click", startJob);
el("cancelBtn").addEventListener("click", cancelJob);
el("browseBtn").addEventListener("click", () =>
  browseLocalVideo("videoPathInput", el("browseBtn"), attachVideoSource)
);
el("browseMultiBtn")?.addEventListener("click", async () => {
  const btn = el("browseMultiBtn");
  if (btn) btn.disabled = true;
  try {
    const res = await fetch("/api/system/browse-videos", { method: "POST" });
    const data = await res.json();
    if (!data.cancelled && (data.paths || []).length) {
      await expandAndAddSourcesToQueue(data.paths);
    }
  } finally {
    if (btn) btn.disabled = false;
  }
});
el("browseFolderBtn")?.addEventListener("click", async () => {
  const btn = el("browseFolderBtn");
  if (btn) btn.disabled = true;
  try {
    const res = await fetch("/api/system/browse-folder", { method: "POST" });
    const data = await res.json();
    if (!data.cancelled && data.path) {
      await expandAndAddSourcesToQueue([data.path]);
    }
  } finally {
    if (btn) btn.disabled = false;
  }
});
el("addToQueueBtn")?.addEventListener("click", async () => {
  const raw = (el("videoPathInput")?.value || "").trim();
  if (!raw) return;
  await expandAndAddSourcesToQueue([raw], { clearInput: true });
});
el("clearQueueBtn")?.addEventListener("click", () => {
  if (state.batchQueueRunning) return;
  state.batchQueueItems = [];
  state.batchQueueLocked = false;
  state.batchQueueId = null;
  renderBatchQueueUI();
});
el("retryQueueFailedBtn")?.addEventListener("click", async () => {
  if (!state.batchQueueId || state.batchQueueRunning) return;
  const res = await fetch(`/api/batch-queues/${state.batchQueueId}/retry-failed`, { method: "POST" });
  const data = await res.json();
  if (res.ok) {
    state.batchQueueItems = data.items || [];
    subscribeBatchQueueStream(data.queue_id);
  }
});
el("batchMuxNowBtn")?.addEventListener("click", muxBatchCurrentJob);
el("saveEditedBtn").addEventListener("click", saveEdited);
bindFileDropZone(
  el("dropZone"),
  (path, _filename, uploadedList) => {
    const paths = (uploadedList || []).map((u) => u.path).filter(Boolean);
    if (paths.length > 1 || state.batchQueueItems.length > 0) {
      expandAndAddSourcesToQueue(paths);
    } else if (path) {
      el("videoPathInput").value = path;
      attachVideoSource(path);
    }
  },
  { allowMultiple: true }
);
batchOverlayCtrl.bindEvents();

// Phase 2 & 설정 모달 바인딩
const onPlayerSettingChanged = (suggestedScope = null) => {
  state.liveModelDirty = true;
  _settingsModalDirty = true;
  if (suggestedScope === "full_asr" || suggestedScope === "retranslate_only") {
    _settingsModalLastReapplyScope = suggestedScope;
  }
  savePlayerSettings();
  updatePlayerSettingSummary();
  syncLangProfileButtons();
  syncSettingsControlMirrors();
  syncSettingsReapplyBar();
};
el("playerAsrPreset").addEventListener("change", () => {
  updatePlayerPresetDescription();
  onPlayerSettingChanged("full_asr");
});
el("playerSourceLang").addEventListener("change", () => {
  const lang = el("playerSourceLang")?.value || "ja";
  const autoEnabled = el("playerAutoLangPreset")?.checked ?? true;
  if (autoEnabled && el("playerAsrPreset")) {
    const rec = getRecommendedPresetForLang(lang);
    if (state.presets?.[rec] && el("playerAsrPreset").value !== rec) {
      el("playerAsrPreset").value = rec;
      renderPresetOptions();
      updatePlayerPresetDescription();
    }
  }
  onPlayerSettingChanged("full_asr");
});
el("playerAutoLangPreset")?.addEventListener("change", () => {
  if (el("playerAutoLangPreset").checked && el("playerAsrPreset")) {
    const rec = getRecommendedPresetForLang(el("playerSourceLang")?.value || "ja");
    if (state.presets?.[rec]) {
      el("playerAsrPreset").value = rec;
      renderPresetOptions();
      updatePlayerPresetDescription();
    }
  }
  onPlayerSettingChanged("full_asr");
});
document.querySelectorAll("[data-lang-profile]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const lang = btn.dataset.langProfile || "auto";
    const preset = btn.dataset.preset || getRecommendedPresetForLang(lang);
    if (el("playerSourceLang")) el("playerSourceLang").value = lang;
    if (el("playerAsrPreset") && state.presets?.[preset]) {
      el("playerAsrPreset").value = preset;
      renderPresetOptions();
    }
    updatePlayerPresetDescription();
    onPlayerSettingChanged("full_asr");
    const labelMap = {
      auto: "자동 스마트 통합 (일·영·다국어 Large-v3 · VAD 언어 자동고정)",
      en: "영어 특화 (Distil-Large-v3 초고속)",
      ja: "일본어 고정 (Large-v3 초정밀)",
    };
    showToast("언어 · 프리셋 적용", labelMap[lang] || labelMap.auto);
  });
});
document.querySelectorAll("[data-translation-profile]").forEach((btn) => {
  btn.addEventListener("click", () => {
    _settingsModalLastReapplyScope = "retranslate_only";
    applyTranslationProfile(btn.dataset.translationProfile || "");
  });
});
document.querySelectorAll("[data-register-choice]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const nextReg = btn.dataset.registerChoice || "auto";
    if (el("playerPreferredRegister")) el("playerPreferredRegister").value = nextReg;
    onPlayerSettingChanged("retranslate_only");
    if (btn.closest("#playerQuickProfilePopover")) {
      const regText = { auto: "자동 감지", polite: "해요체 고정", casual: "반말 고정" }[nextReg] || nextReg;
      showToast("말투 기준 변경", regText);
    }
  });
});
el("quickConciseDubbingChk")?.addEventListener("change", () => {
  if (el("playerConciseDubbing")) {
    el("playerConciseDubbing").checked = Boolean(el("quickConciseDubbingChk").checked);
  }
  onPlayerSettingChanged("retranslate_only");
});
document.querySelectorAll('input[name="playerSourcePriority"]').forEach((radio) => {
  radio.addEventListener("change", () => {
    if (!radio.checked) return;
    const val = radio.value;
    if (el("playerPreferSubtitles")) el("playerPreferSubtitles").checked = val === "sidecar";
    if (el("playerPreferHardsubOcr")) el("playerPreferHardsubOcr").checked = val === "hardsub_ocr";
    onPlayerSettingChanged("full_asr");
  });
});
document.querySelectorAll('input[name="playerBufferStrategy"]').forEach((radio) => {
  radio.addEventListener("change", () => {
    if (!radio.checked) return;
    if (el("playerLookaheadSec")) el("playerLookaheadSec").value = radio.value;
    syncBufferModeSelection();
    onPlayerSettingChanged();
  });
});
el("settingsTtsEnabled")?.addEventListener("change", () => {
  if (!el("liveTtsEnabled")) return;
  el("liveTtsEnabled").checked = Boolean(el("settingsTtsEnabled").checked);
  el("liveTtsEnabled").dispatchEvent(new Event("change"));
});
el("settingsTtsEngine")?.addEventListener("change", () => {
  if (!el("liveTtsEngine")) return;
  el("liveTtsEngine").value = el("settingsTtsEngine").value;
  el("liveTtsEngine").dispatchEvent(new Event("change"));
});
el("settingsTtsVoice")?.addEventListener("change", () => {
  if (!el("liveTtsVoice")) return;
  el("liveTtsVoice").value = el("settingsTtsVoice").value;
  el("liveTtsVoice").dispatchEvent(new Event("change"));
});
el("settingsTtsSpeed")?.addEventListener("change", () => {
  if (!el("liveTtsSpeed")) return;
  el("liveTtsSpeed").value = el("settingsTtsSpeed").value;
  el("liveTtsSpeed").dispatchEvent(new Event("change"));
});
el("settingsTtsTestBtn")?.addEventListener("click", () => {
  el("liveTtsTestBtn")?.click();
});
el("quickOpenFullSettingsBtn")?.addEventListener("click", () => {
  openSettingsModal("quick");
});

const reapplyCurrentVideoFromSettings = async (forcedScope = null) => {
  const pathVal = (el("playerVideoPath")?.value || state.liveVideoPath || "").trim();
  if (!pathVal) {
    showToast("영상을 먼저 선택해 주세요", "", true);
    return;
  }
  const scope = forcedScope || el("settingsReapplyScope")?.value || "retranslate_only";
  const preferSrc = Boolean(el("playerPreferSubtitles")?.checked || el("playerPreferHardsubOcr")?.checked);
  _settingsModalDirty = false;
  syncSettingsReapplyBar();
  closeAllToolbarDropdowns();
  closeSettingsModal();
  await startLiveSession({
    ignoreSavedState: true,
    rerunMode: scope,
    ignoreSidecarSubtitles: scope === "full_asr" && !preferSrc,
    useTranslationCache: false,
  });
};

el("settingsReapplyNowBtn")?.addEventListener("click", () => {
  void reapplyCurrentVideoFromSettings();
});
el("quickReapplyVideoBtn")?.addEventListener("click", () => {
  void reapplyCurrentVideoFromSettings(_settingsModalLastReapplyScope || "retranslate_only");
});

el("resetPlayerSettingsBtn")?.addEventListener("click", () => {
  try {
    window.localStorage.removeItem(PLAYER_SETTINGS_STORAGE_KEY);
  } catch {
    // ignore
  }
  if (el("playerSourceLang")) el("playerSourceLang").value = "auto";
  if (el("playerAutoLangPreset")) el("playerAutoLangPreset").checked = true;
  if (el("playerAsrPreset")) el("playerAsrPreset").value = getRecommendedPresetForLang("auto");
  if (el("playerTranslatorBackend")) el("playerTranslatorBackend").value = "llm_local";
  state.localLlmModel = state.defaultLocalLlmModel;
  state.liveModelDirty = true;
  renderLocalModelOptions();
  if (el("playerLookaheadSec")) el("playerLookaheadSec").value = "180";
  if (el("playerUseSavedState")) el("playerUseSavedState").checked = true;
  if (el("playerPreferSubtitles")) el("playerPreferSubtitles").checked = false;
  if (el("playerPreferHardsubOcr")) el("playerPreferHardsubOcr").checked = false;
  if (el("playerReflectionPass")) el("playerReflectionPass").checked = false;
  if (el("playerDiarization")) el("playerDiarization").checked = false;
  if (el("playerDiarizationMode")) el("playerDiarizationMode").value = "gender_fixed";
  if (el("playerPreferredRegister")) el("playerPreferredRegister").value = "auto";
  if (el("playerKoreanForeignEnabled")) el("playerKoreanForeignEnabled").checked = false;
  if (el("playerKoreanForeignLang")) el("playerKoreanForeignLang").value = "en";
  syncKoreanForeignUiDisabledState();
  if (el("playerSummaryLangMode")) el("playerSummaryLangMode").value = "fixed";
  if (el("playerSummaryFixedLang")) el("playerSummaryFixedLang").value = "ko";
  syncSummaryLangUiDisabledState();
  applySubtitleColorSettings(DEFAULT_SUBTITLE_TRANSLATED_COLOR, true);
  if (el("playerConciseDubbing")) el("playerConciseDubbing").checked = false;
  if (el("playerGlossary")) el("playerGlossary").value = "";
  _settingsModalLastReapplyScope = "retranslate_only";
  renderPresetOptions();
  updatePlayerTranslatorFields();
  updatePlayerPresetDescription();
  syncBufferModeSelection();
  onPlayerSettingChanged();
  liveOverlayCtrl.sync();
  syncLiveSpeakerBadges();
  showToast("플레이어 설정 초기화", "권장 기본값으로 복원했습니다.");
});
el("playerLookaheadSec").addEventListener("change", () => {
  syncBufferModeSelection();
  onPlayerSettingChanged();
});
el("playerTranslatorBackend").addEventListener("change", () => {
  updatePlayerTranslatorFields();
  onPlayerSettingChanged("retranslate_only");
});
el("playerUseSavedState").addEventListener("change", () => onPlayerSettingChanged());
el("playerLlmBaseUrl").addEventListener("change", () => onPlayerSettingChanged("retranslate_only"));
el("playerLlmModel").addEventListener("change", () => onPlayerSettingChanged("retranslate_only"));
el("playerGlossary")?.addEventListener("change", () => onPlayerSettingChanged("retranslate_only"));
el("playerReflectionPass")?.addEventListener("change", () => onPlayerSettingChanged("retranslate_only"));
el("playerPreferSubtitles")?.addEventListener("change", () => onPlayerSettingChanged("full_asr"));
el("playerPreferHardsubOcr")?.addEventListener("change", () => onPlayerSettingChanged("full_asr"));
el("playerDiarization")?.addEventListener("change", () => {
  onPlayerSettingChanged("full_asr");
  liveOverlayCtrl.sync();
  syncLiveSpeakerBadges();
});
el("playerDiarizationMode")?.addEventListener("change", () => {
  onPlayerSettingChanged("retranslate_only");
  ensureActiveSessionSpeakerAnalysis(false);
});
el("playerPreferredRegister")?.addEventListener("change", () => onPlayerSettingChanged("retranslate_only"));
el("playerKoreanForeignEnabled")?.addEventListener("change", () => {
  syncKoreanForeignUiDisabledState();
  const dubber = ensureTtsDubber();
  if (dubber) {
    dubber.updateConfig({
      lang: resolvePlayerTargetLangForSource(state.liveDetectedLanguage || el("playerSourceLang")?.value || "auto"),
    });
  }
  if (el("playerKoreanForeignEnabled")?.checked && el("liveTtsEnabled") && !el("liveTtsEnabled").checked) {
    el("liveTtsEnabled").checked = true;
    el("liveTtsEnabled").dispatchEvent(new Event("change"));
  }
  onPlayerSettingChanged("retranslate_only");
});
el("playerKoreanForeignLang")?.addEventListener("change", () => {
  const dubber = ensureTtsDubber();
  if (dubber) {
    dubber.updateConfig({
      lang: resolvePlayerTargetLangForSource(state.liveDetectedLanguage || el("playerSourceLang")?.value || "auto"),
    });
  }
  onPlayerSettingChanged("retranslate_only");
});
const _onSummaryLangSettingChanged = () => {
  syncSummaryLangUiDisabledState();
  savePlayerSettings();
  if (typeof liveSummaryCtrl !== "undefined" && liveSummaryCtrl) {
    if (liveSummaryCtrl.summary || liveSummaryCtrl.activeTab === "summary") {
      void liveSummaryCtrl.generate({ forceRefresh: false, quiet: liveSummaryCtrl.activeTab !== "summary" });
    } else {
      liveSummaryCtrl.render();
    }
  }
  if (typeof batchSummaryCtrl !== "undefined" && batchSummaryCtrl) {
    if (batchSummaryCtrl.summary || batchSummaryCtrl.activeTab === "summary") {
      void batchSummaryCtrl.generate({ forceRefresh: false, quiet: batchSummaryCtrl.activeTab !== "summary" });
    } else {
      batchSummaryCtrl.render();
    }
  }
};
el("playerSummaryLangMode")?.addEventListener("change", _onSummaryLangSettingChanged);
el("playerSummaryFixedLang")?.addEventListener("change", _onSummaryLangSettingChanged);
el("playerConciseDubbing")?.addEventListener("change", () => onPlayerSettingChanged("retranslate_only"));
document.querySelectorAll(".sub-color-swatch[data-sub-color]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const chosen = normalizeSubtitleHexColor(btn.dataset.subColor);
    applySubtitleColorSettings(chosen, null);
    savePlayerSettings();
  });
});
el("playerSubColorPicker")?.addEventListener("input", (e) => {
  applySubtitleColorSettings(e.target?.value, null);
  savePlayerSettings();
});
el("playerSubColorBilingualOnly")?.addEventListener("change", () => {
  applySubtitleColorSettings(null, Boolean(el("playerSubColorBilingualOnly")?.checked ?? true));
  savePlayerSettings();
});

function syncAbLoopUi() {
  const aBtn = el("liveLoopABtn");
  const bBtn = el("liveLoopBBtn");
  const clrBtn = el("liveLoopClearBtn");
  const badge = el("liveLoopBadge");
  const { a, b } = state.abLoop || { a: null, b: null };
  const hasAny = a !== null || b !== null;
  if (aBtn) aBtn.classList.toggle("is-active", a !== null);
  if (bBtn) bBtn.classList.toggle("is-active", b !== null);
  if (clrBtn) clrBtn.classList.toggle("hidden", !hasAny);
  if (badge) {
    if (!hasAny) {
      badge.classList.add("hidden");
      badge.textContent = "";
    } else if (a !== null && b !== null) {
      badge.classList.remove("hidden");
      badge.textContent = `${formatClock(a)} ↔ ${formatClock(b)}`;
    } else if (a !== null) {
      badge.classList.remove("hidden");
      badge.textContent = `A ${formatClock(a)} → B?`;
    } else {
      badge.classList.remove("hidden");
      badge.textContent = `A? → B ${formatClock(b)}`;
    }
  }
}

function setAbPointA(customSec = null) {
  const video = el("liveVideo");
  const cur = customSec !== null ? Number(customSec) : Number(video?.currentTime || 0);
  if (!Number.isFinite(cur)) return;
  state.abLoop.a = Math.max(0, cur);
  if (state.abLoop.b !== null && state.abLoop.b <= state.abLoop.a + 0.3) {
    state.abLoop.b = null;
  }
  syncAbLoopUi();
}

function setAbPointB(customSec = null) {
  const video = el("liveVideo");
  const cur = customSec !== null ? Number(customSec) : Number(video?.currentTime || 0);
  if (!Number.isFinite(cur)) return;
  let bVal = Math.max(0.3, cur);
  if (state.abLoop.a === null) {
    state.abLoop.a = Math.max(0, bVal - 5.0);
  } else if (bVal <= state.abLoop.a + 0.25) {
    const aPrev = state.abLoop.a;
    state.abLoop.a = bVal;
    bVal = aPrev <= bVal + 0.25 ? bVal + 2.0 : aPrev;
  }
  state.abLoop.b = bVal;
  syncAbLoopUi();
  if (video && state.abLoop.a !== null && (video.currentTime || 0) >= state.abLoop.b) {
    video.currentTime = state.abLoop.a;
    syncPairedAudioNow(!video.paused, true);
  }
}

function clearAbLoop() {
  state.abLoop = { a: null, b: null };
  syncAbLoopUi();
}

async function runAutoGlossaryExtract(targetMode) {
  const isPlayer = targetMode === "player";
  const btn = el(isPlayer ? "playerExtractGlossaryBtn" : "batchExtractGlossaryBtn");
  const textarea = el(isPlayer ? "playerGlossary" : "batchGlossary");
  const hint = el(isPlayer ? "playerGlossaryHint" : "batchGlossaryHint");
  const backendEl = el(isPlayer ? "playerTranslatorBackend" : "translatorBackend");
  const sourceLangEl = el(isPlayer ? "playerSourceLang" : "sourceLang");
  const videoInputEl = el(isPlayer ? "playerVideoPath" : "videoPath");
  const baseUrlEl = el(isPlayer ? "playerLlmBaseUrl" : "llmBaseUrl");
  const modelEl = el(isPlayer ? "playerLlmModel" : "llmModel");
  if (!btn || !textarea) return;

  const backend = backendEl?.value || "llm_local";
  const translatorModel =
    backend === "llm_local"
      ? state.localLlmModel || null
      : backend === "openai_compat"
      ? modelEl?.value?.trim() || null
      : null;

  const prevLabel = btn.textContent;
  btn.disabled = true;
  btn.textContent = "⏳ 추출 중...";
  if (hint) hint.textContent = "제목·기존 자막·초기 대사에서 고유명사를 추출하고 있습니다...";

  try {
    const res = await fetch("/api/glossary/extract", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        video_path: videoInputEl?.value?.trim() || "",
        session_id: isPlayer ? state.liveSessionId || "" : "",
        source_lang: sourceLangEl?.value || "ja",
        target_lang: "ko",
        translator_backend: backend,
        translator_model: translatorModel,
        llm_base_url: baseUrlEl?.value?.trim() || null,
        existing_glossary: textarea.value || "",
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "용어집 자동 추출 실패");

    textarea.value = data.glossary_text || textarea.value;
    if (isPlayer) savePlayerSettings();
    if (hint) {
      hint.textContent =
        data.added_count > 0
          ? `✨ ${data.source_hint || "컨텍스트"} 기준 ${data.added_count}개 용어 추가 완료`
          : `검토 완료 (${data.source_hint || "컨텍스트"}) · 새로 추가할 고유명사가 없습니다.`;
    }
  } catch (err) {
    if (hint) hint.textContent = `추출 안내: ${err.message || err}`;
  } finally {
    btn.disabled = false;
    btn.textContent = prevLabel;
  }
}

function cleanClipboardMediaInput(rawText) {
  let clean = String(rawText || "").trim();
  if (!clean) return "";
  if (/^(['"]).+\1$/.test(clean)) {
    clean = clean.slice(1, -1).trim();
  }
  const lines = clean
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  if (!lines.length) return "";
  if (lines.length === 1) return lines[0];
  return clean;
}

async function pasteAndStartLiveVideo() {
  const btn = el("playerPastePlayBtn");
  const prevLabel = btn?.querySelector("span")?.textContent || "붙여넣기";
  if (btn) {
    btn.disabled = true;
    const sp = btn.querySelector("span");
    if (sp) sp.textContent = "읽는 중...";
  }
  try {
    let rawClip = "";
    if (navigator.clipboard && typeof navigator.clipboard.readText === "function") {
      try {
        rawClip = await navigator.clipboard.readText();
      } catch {
        // 브라우저 권한 거부 시 로컬 서버 클립보드 폴백 사용
      }
    }
    if (!String(rawClip || "").trim()) {
      try {
        const res = await fetch("/api/system/clipboard");
        if (res.ok) {
          const data = await res.json();
          if (data?.ok && data.text) rawClip = String(data.text);
        }
      } catch {
        // 무시
      }
    }

    const clipPath = cleanClipboardMediaInput(rawClip);
    const inputEl = el("playerVideoPath");
    const typedPath = (inputEl?.value || "").trim();
    const targetPath = clipPath || typedPath;

    if (!targetPath) {
      showToast("클립보드가 비어 있습니다", "유튜브 링크나 영상 경로를 먼저 복사(Ctrl+C)해 주세요.", true);
      if (inputEl) inputEl.focus();
      return;
    }

    if (inputEl) {
      inputEl.value = targetPath;
      syncPlayerPathDisplay();
      inputEl.blur();
    }
    closeRecentVideosMenu();
    state.liveLastCommittedInput = targetPath;
    await loadAndStartLiveVideo(targetPath, { forceReplace: true });
  } finally {
    if (btn) {
      btn.disabled = false;
      const sp = btn.querySelector("span");
      if (sp) sp.textContent = prevLabel;
    }
  }
}

el("batchExtractGlossaryBtn")?.addEventListener("click", () => runAutoGlossaryExtract("batch"));
el("playerExtractGlossaryBtn")?.addEventListener("click", () => runAutoGlossaryExtract("player"));
el("playerPastePlayBtn")?.addEventListener("click", () => pasteAndStartLiveVideo());
el("playerBrowseBtn").addEventListener("click", () =>
  browseLocalVideo("playerVideoPath", el("playerBrowseBtn"), (path) => {
    loadAndStartLiveVideo(path, { forceReplace: true });
  })
);
el("playerBrowseFolderBtn")?.addEventListener("click", async () => {
  const btn = el("playerBrowseFolderBtn");
  const prevLabel = btn?.querySelector("span")?.textContent || "폴더 연속";
  if (btn) {
    btn.disabled = true;
    const sp = btn.querySelector("span");
    if (sp) sp.textContent = "여는 중...";
  }
  try {
    const res = await fetch("/api/system/browse-folder", { method: "POST" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "폴더 선택 창을 열지 못했습니다.");
    if (!data.cancelled && data.path) {
      await expandPlayerPlaylist([data.path], { autoplay: true });
    }
  } catch (err) {
    showToast("폴더 선택 실패", err.message, true);
  } finally {
    if (btn) {
      btn.disabled = false;
      const sp = btn.querySelector("span");
      if (sp) sp.textContent = prevLabel;
    }
  }
});
el("playerVideoPath").addEventListener("focus", () => {
  syncPlayerPathDisplay();
  openRecentVideosMenu({ filterText: "", refresh: true });
});
el("playerVideoPath").addEventListener("blur", () => {
  syncPlayerPathDisplay();
});
el("playerVideoPath").addEventListener("click", (e) => {
  e.stopPropagation();
  const menu = el("recentVideosMenu");
  if (menu && menu.classList.contains("hidden")) {
    openRecentVideosMenu({ filterText: "", refresh: true });
  }
});
el("playerVideoPath").addEventListener("input", () => {
  state.liveLastCommittedInput = "";
  syncPlayerPathDisplay();
  const raw = el("playerVideoPath").value.trim();
  const filterText = raw && raw !== state.liveVideoPath ? raw : "";
  openRecentVideosMenu({ filterText, refresh: false });
});
el("playerVideoPath").addEventListener("change", () => {
  syncPlayerPathDisplay();
  const nextPath = el("playerVideoPath").value.trim();
  if (
    nextPath &&
    nextPath !== state.liveVideoPath &&
    nextPath !== state.liveLastCommittedInput
  ) {
    state.liveLastCommittedInput = nextPath;
    closeRecentVideosMenu();
    loadAndStartLiveVideo(nextPath);
  }
});
el("playerVideoPath").addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    closeRecentVideosMenu();
    el("playerVideoPath").blur();
    return;
  }
  if (e.key === "Enter") {
    e.preventDefault();
    const nextPath = el("playerVideoPath").value.trim();
    if (nextPath) {
      state.liveLastCommittedInput = nextPath;
      closeRecentVideosMenu();
      el("playerVideoPath").blur();
      loadAndStartLiveVideo(nextPath);
    }
  }
});
if (el("playerPathWrap")) {
  if (typeof ResizeObserver !== "undefined") {
    const pathWrapObserver = new ResizeObserver(() => {
      syncPlayerPathDisplay();
    });
    pathWrapObserver.observe(el("playerPathWrap"));
  }
  window.addEventListener("resize", syncPlayerPathDisplay);
  syncPlayerPathDisplay();
}
el("loadSampleBtn").addEventListener("click", () => {
  if (!state.sampleVideoPath) return;
  closeRecentVideosMenu();
  loadAndStartLiveVideo(state.sampleVideoPath);
});
let _reprocessTargetPath = "";

function syncReprocessModalFields() {
  const scope = document.querySelector('input[name="reprocessScope"]:checked')?.value || "retranslate_only";
  const isFullAsr = scope === "full_asr";
  const asrSelect = el("reprocessAsrPreset");
  const srcSelect = el("reprocessSourceLang");
  const sidecarRow = el("reprocessIgnoreSidecarRow");
  if (asrSelect) asrSelect.disabled = !isFullAsr;
  if (srcSelect) srcSelect.disabled = !isFullAsr;
  if (sidecarRow) sidecarRow.classList.toggle("hidden", !isFullAsr);

  const backend = el("reprocessTranslatorBackend")?.value || "llm_local";
  el("reprocessLocalModelGroup")?.classList.toggle("hidden", backend !== "llm_local");
  el("reprocessRemoteModelGroup")?.classList.toggle("hidden", backend !== "openai_compat");
  syncReprocessProfileButtons();
}

function syncReprocessProfileButtons() {
  const backend = el("reprocessTranslatorBackend")?.value || "llm_local";
  const modelId = el("reprocessLocalLlmModel")?.value || "";
  const reflectionPass = Boolean(el("reprocessReflectionPass")?.checked);
  const conciseDubbing = Boolean(el("reprocessConciseDubbing")?.checked);
  document.querySelectorAll("[data-reprocess-profile]").forEach((btn) => {
    const preset = TRANSLATION_OPTIMIZED_PRESETS[btn.dataset.reprocessProfile];
    const active = Boolean(
      preset &&
        backend === preset.backend &&
        modelId === preset.modelId &&
        reflectionPass === preset.reflectionPass &&
        conciseDubbing === preset.conciseDubbing
    );
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });
}

function openReprocessModal(explicitPath = "", opts = {}) {
  const pathVal = (explicitPath || el("playerVideoPath")?.value || state.liveVideoPath || "").trim();
  if (!pathVal) {
    showToast("영상을 먼저 선택해 주세요", "", true);
    return;
  }
  _reprocessTargetPath = pathVal;
  const modal = el("reprocessModal");
  if (!modal) {
    startLiveSession({ ignoreSavedState: true });
    return;
  }
  const titleLabel = opts.title || (pathVal === state.liveVideoPath ? state.liveMediaTitle : "") || pathVal;
  if (el("reprocessVideoLabel")) {
    el("reprocessVideoLabel").textContent = titleLabel;
  }

  // 프리셋 / 로컬 모델 셀렉트 옵션 동기화
  if (el("reprocessAsrPreset") && el("playerAsrPreset")) {
    el("reprocessAsrPreset").innerHTML = el("playerAsrPreset").innerHTML;
    el("reprocessAsrPreset").value = el("playerAsrPreset").value;
  }
  if (el("reprocessLocalLlmModel") && el("playerLocalLlmModel")) {
    el("reprocessLocalLlmModel").innerHTML = el("playerLocalLlmModel").innerHTML;
    el("reprocessLocalLlmModel").value = state.localLlmModel || el("playerLocalLlmModel").value;
  }
  if (el("reprocessSourceLang") && el("playerSourceLang")) {
    el("reprocessSourceLang").value = el("playerSourceLang").value;
  }
  if (el("reprocessTranslatorBackend") && el("playerTranslatorBackend")) {
    el("reprocessTranslatorBackend").value = el("playerTranslatorBackend").value;
  }
  if (el("reprocessLlmModel") && el("playerLlmModel")) {
    el("reprocessLlmModel").value = el("playerLlmModel").value;
  }
  if (el("reprocessPreferredRegister") && el("playerPreferredRegister")) {
    el("reprocessPreferredRegister").value = el("playerPreferredRegister").value;
  }
  if (el("reprocessKoreanForeignEnabled") && el("playerKoreanForeignEnabled")) {
    el("reprocessKoreanForeignEnabled").checked = Boolean(el("playerKoreanForeignEnabled").checked);
  }
  if (el("reprocessKoreanForeignLang") && el("playerKoreanForeignLang")) {
    el("reprocessKoreanForeignLang").value = el("playerKoreanForeignLang").value || "en";
    el("reprocessKoreanForeignLang").disabled = !Boolean(el("reprocessKoreanForeignEnabled")?.checked);
  }
  if (el("reprocessGlossary") && el("playerGlossary")) {
    el("reprocessGlossary").value = el("playerGlossary").value;
  }
  if (el("reprocessReflectionPass") && el("playerReflectionPass")) {
    el("reprocessReflectionPass").checked = Boolean(el("playerReflectionPass").checked);
  }
  if (el("reprocessConciseDubbing") && el("playerConciseDubbing")) {
    el("reprocessConciseDubbing").checked = Boolean(el("playerConciseDubbing").checked);
  }
  if (el("reprocessIgnoreSidecar")) {
    el("reprocessIgnoreSidecar").checked = true;
  }
  if (el("reprocessBypassCache")) {
    el("reprocessBypassCache").checked = true;
  }
  const defaultScope = document.querySelector('input[name="reprocessScope"][value="retranslate_only"]');
  if (defaultScope) defaultScope.checked = true;

  syncReprocessModalFields();
  modal.classList.remove("hidden");
}

function closeReprocessModal() {
  el("reprocessModal")?.classList.add("hidden");
}

el("closeReprocessModalBtn")?.addEventListener("click", closeReprocessModal);
el("cancelReprocessModalBtn")?.addEventListener("click", closeReprocessModal);
el("reprocessModal")?.addEventListener("click", (e) => {
  if (e.target === el("reprocessModal")) closeReprocessModal();
});
document.querySelectorAll('input[name="reprocessScope"]').forEach((r) => {
  r.addEventListener("change", syncReprocessModalFields);
});
el("reprocessTranslatorBackend")?.addEventListener("change", syncReprocessModalFields);
el("reprocessLocalLlmModel")?.addEventListener("change", syncReprocessProfileButtons);
el("reprocessReflectionPass")?.addEventListener("change", syncReprocessProfileButtons);
el("reprocessConciseDubbing")?.addEventListener("change", syncReprocessProfileButtons);
document.querySelectorAll("[data-reprocess-profile]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const preset = TRANSLATION_OPTIMIZED_PRESETS[btn.dataset.reprocessProfile];
    if (!preset) return;
    if (el("reprocessTranslatorBackend")) el("reprocessTranslatorBackend").value = preset.backend;
    if (el("reprocessLocalLlmModel")) el("reprocessLocalLlmModel").value = preset.modelId;
    if (el("reprocessReflectionPass")) el("reprocessReflectionPass").checked = preset.reflectionPass;
    if (el("reprocessConciseDubbing")) el("reprocessConciseDubbing").checked = preset.conciseDubbing;
    syncReprocessModalFields();
    const modelMeta = state.modelsData?.models?.find((m) => m.model_id === preset.modelId);
    if (modelMeta && modelMeta.installed === false) {
      showToast(`${preset.toastTitle} (미설치 모델)`, "모델 다운로드·관리에서 해당 모델을 먼저 다운로드해 주세요.", true);
    } else {
      showToast(preset.toastTitle, preset.toastDesc);
    }
  });
});
el("reprocessKoreanForeignEnabled")?.addEventListener("change", () => {
  if (el("reprocessKoreanForeignLang")) {
    el("reprocessKoreanForeignLang").disabled = !Boolean(el("reprocessKoreanForeignEnabled")?.checked);
  }
});
el("reprocessSourceLang")?.addEventListener("change", () => {
  const autoEnabled = el("playerAutoLangPreset")?.checked ?? true;
  const lang = el("reprocessSourceLang")?.value || "auto";
  if (autoEnabled && el("reprocessAsrPreset")) {
    const rec = getRecommendedPresetForLang(lang);
    if (state.presets?.[rec]) el("reprocessAsrPreset").value = rec;
  }
});

el("confirmReprocessModalBtn")?.addEventListener("click", async () => {
  const targetPath = (_reprocessTargetPath || el("playerVideoPath")?.value || "").trim();
  if (!targetPath) return;
  const scope = document.querySelector('input[name="reprocessScope"]:checked')?.value || "retranslate_only";

  // 모달에서 고른 설정을 메인 플레이어 설정 UI에도 반영
  if (el("reprocessSourceLang") && el("playerSourceLang")) {
    el("playerSourceLang").value = el("reprocessSourceLang").value;
  }
  if (el("reprocessAsrPreset") && el("playerAsrPreset")) {
    el("playerAsrPreset").value = el("reprocessAsrPreset").value;
    updatePlayerPresetDescription();
  }
  if (el("reprocessTranslatorBackend") && el("playerTranslatorBackend")) {
    el("playerTranslatorBackend").value = el("reprocessTranslatorBackend").value;
    updatePlayerTranslatorFields();
  }
  if (el("reprocessLocalLlmModel") && el("reprocessLocalLlmModel").value) {
    state.localLlmModel = el("reprocessLocalLlmModel").value;
    renderLocalModelOptions();
  }
  if (el("reprocessLlmModel") && el("playerLlmModel")) {
    el("playerLlmModel").value = el("reprocessLlmModel").value;
  }
  if (el("reprocessPreferredRegister") && el("playerPreferredRegister")) {
    el("playerPreferredRegister").value = el("reprocessPreferredRegister").value;
  }
  if (el("reprocessKoreanForeignEnabled") && el("playerKoreanForeignEnabled")) {
    el("playerKoreanForeignEnabled").checked = Boolean(el("reprocessKoreanForeignEnabled").checked);
  }
  if (el("reprocessKoreanForeignLang") && el("playerKoreanForeignLang")) {
    el("playerKoreanForeignLang").value = el("reprocessKoreanForeignLang").value || "en";
    syncKoreanForeignUiDisabledState();
  }
  if (el("playerKoreanForeignEnabled")?.checked && el("liveTtsEnabled") && !el("liveTtsEnabled").checked) {
    el("liveTtsEnabled").checked = true;
    el("liveTtsEnabled").dispatchEvent(new Event("change"));
  }
  if (el("reprocessGlossary") && el("playerGlossary")) {
    el("playerGlossary").value = el("reprocessGlossary").value;
  }
  if (el("reprocessReflectionPass") && el("playerReflectionPass")) {
    el("playerReflectionPass").checked = Boolean(el("reprocessReflectionPass").checked);
  }
  if (el("reprocessConciseDubbing") && el("playerConciseDubbing")) {
    el("playerConciseDubbing").checked = Boolean(el("reprocessConciseDubbing").checked);
  }
  onPlayerSettingChanged();

  const ignoreSidecar = scope === "full_asr" && Boolean(el("reprocessIgnoreSidecar")?.checked ?? true);
  const useCache = !Boolean(el("reprocessBypassCache")?.checked ?? true);
  closeReprocessModal();

  if (el("playerVideoPath").value.trim() !== targetPath) {
    el("playerVideoPath").value = targetPath;
    syncPlayerPathDisplay();
  }
  await startLiveSession({
    ignoreSavedState: true,
    rerunMode: scope,
    ignoreSidecarSubtitles: ignoreSidecar,
    useTranslationCache: useCache,
  });
});

el("playerStartBtn").addEventListener("click", () => startLiveSession({ ignoreSavedState: false }));
el("playerToolbarReprocessBtn")?.addEventListener("click", () => openReprocessModal());
el("playerReprocessBtn").addEventListener("click", () => openReprocessModal());
el("playerHardsubOcrBtn")?.addEventListener("click", async () => {
  const pathVal = el("playerVideoPath").value.trim();
  if (!pathVal) {
    showToast("영상을 먼저 선택해 주세요", "", true);
    return;
  }
  showToast(
    "영상 하드섭 OCR 시작",
    "화면 자막을 30fps RapidOCR로 추출해 번역 및 같은 폴더에 한/영 .SMI·.TXT를 자동 생성합니다."
  );
  startLiveSession({ ignoreSavedState: true, forceHardsubOcr: true });
});
if (el("recentVideosBtn") && el("recentVideosMenu")) {
  fetchServerRecentVideos();
  el("recentVideosBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    const menu = el("recentVideosMenu");
    if (menu.classList.contains("hidden")) {
      openRecentVideosMenu({ filterText: "", refresh: true });
    } else {
      closeRecentVideosMenu();
    }
  });
  document.addEventListener("click", (e) => {
    const menu = el("recentVideosMenu");
    if (!menu || menu.classList.contains("hidden")) return;
    if (
      !menu.contains(e.target) &&
      e.target !== el("recentVideosBtn") &&
      e.target !== el("playerVideoPath")
    ) {
      closeRecentVideosMenu();
    }
  });
}
if (el("liveSearchToggleBtn") && el("liveSearchBar") && el("liveSearchInput")) {
  const closeTranscriptSearch = () => {
    state.liveSearchQuery = "";
    el("liveSearchInput").value = "";
    el("liveSearchBar").classList.add("hidden");
    applyTranscriptSearchFilter();
  };
  el("liveSearchToggleBtn").addEventListener("click", () => {
    const bar = el("liveSearchBar");
    if (bar.classList.contains("hidden")) {
      bar.classList.remove("hidden");
      applyTranscriptSearchFilter();
      el("liveSearchInput").focus();
    } else {
      closeTranscriptSearch();
    }
  });
  el("liveSearchInput").addEventListener("input", () => {
    state.liveSearchQuery = el("liveSearchInput").value;
    applyTranscriptSearchFilter();
  });
  el("liveSearchInput").addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      closeTranscriptSearch();
    }
  });
  el("liveSearchClearBtn")?.addEventListener("click", closeTranscriptSearch);
}
el("liveAutoScroll").addEventListener("change", (e) => {
  liveAutoScrollCtrl.setEnabled(Boolean(e.target.checked));
});
el("liveAutoScrollResumeBtn")?.addEventListener("click", (e) => {
  e.preventDefault();
  e.stopPropagation();
  liveAutoScrollCtrl.resumeNow({ showNotice: true, triggerScroll: true });
});
(() => {
  const wrap = el("liveTranscriptWrap");
  if (!wrap) return;
  const canScrollFeed = () => wrap.scrollHeight > wrap.clientHeight + 4;
  const triggerManualPause = () => {
    _programmaticScrollState.active = false;
    if (canScrollFeed()) liveAutoScrollCtrl.notifyManualScroll();
  };
  wrap.addEventListener("wheel", triggerManualPause, { passive: true });
  wrap.addEventListener("touchmove", triggerManualPause, { passive: true });
  wrap.addEventListener("scrollend", () => {
    if (_programmaticScrollState.active) {
      _programmaticScrollState.active = false;
      liveAutoScrollCtrl.clearProgrammaticScroll(120);
    }
  });
  wrap.addEventListener("scroll", () => {
    if (!canScrollFeed()) return;
    if (_programmaticScrollState.active) {
      const now = Date.now();
      if (now < _programmaticScrollState.expiresAt) {
        if (Math.abs(wrap.scrollTop - _programmaticScrollState.targetTop) <= 2) {
          _programmaticScrollState.active = false;
          liveAutoScrollCtrl.clearProgrammaticScroll(120);
        } else {
          liveAutoScrollCtrl.markProgrammaticScroll(600);
        }
        return;
      }
      _programmaticScrollState.active = false;
    }
    liveAutoScrollCtrl.handleScrollEvent();
  });
})();
// ============================================================================
// 로컬 AI 모델 저장소 / 용량 관리 모달
// ============================================================================

function escapeHtml(text) {
  return String(text ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderPresetOptions() {
  const modelByPreset = getModelMetaByPresetMap();

  [el("asrPreset"), el("playerAsrPreset")].forEach((sel) => {
    if (!sel) return;
    const prevValue = sel.value || state.defaultAsrPreset || "accurate_v3";
    sel.innerHTML = "";
    const entries = Object.entries(state.presets || {}).filter(([key, info]) => {
      if (info && info.recommended !== false) return true;
      const modelMeta = modelByPreset.get(key);
      if (modelMeta && modelMeta.installed) return true;
      return key === prevValue && Boolean(modelMeta?.installed);
    });
    const listToRender = entries.length > 0 ? entries : Object.entries(state.presets || {});
    listToRender.forEach(([key, info]) => {
      const opt = document.createElement("option");
      opt.value = key;
      let label = info.label || key;
      const modelMeta = modelByPreset.get(key);
      if (modelMeta) {
        if (modelMeta.download_state === "downloading") {
          label += " [다운로드 중]";
        } else {
          label += modelMeta.installed ? " [설치됨]" : " [미설치·자동다운]";
        }
      }
      opt.textContent = label;
      sel.appendChild(opt);
    });
    const allowedKeys = new Set(listToRender.map(([k]) => k));
    const langSelId = sel.id === "playerAsrPreset" ? "playerSourceLang" : "sourceLang";
    const langRec = getRecommendedPresetForLang(el(langSelId)?.value || "ja");
    if (allowedKeys.has(prevValue)) {
      sel.value = prevValue;
    } else if (allowedKeys.has(langRec)) {
      sel.value = langRec;
    } else if (allowedKeys.has(state.defaultAsrPreset)) {
      sel.value = state.defaultAsrPreset;
    } else if (listToRender.length > 0) {
      sel.value = listToRender[0][0];
    }
  });
  updatePresetDescription();
  updatePlayerPresetDescription();
  updatePlayerSettingSummary();
}

function setModelNotice(message, isError = false) {
  const box = el("modelManagerNotice");
  if (!box) return;
  if (!message) {
    box.textContent = "";
    box.classList.add("hidden");
    return;
  }
  box.textContent = message;
  box.style.borderColor = isError ? "rgba(239, 68, 68, 0.55)" : "rgba(59, 130, 246, 0.45)";
  box.style.background = isError ? "rgba(239, 68, 68, 0.14)" : "rgba(59, 130, 246, 0.14)";
  box.style.color = isError ? "#fecaca" : "#bfdbfe";
  box.classList.remove("hidden");
}

function scheduleModelPolling(hasDownloading) {
  if (state.modelPollTimer) {
    clearTimeout(state.modelPollTimer);
    state.modelPollTimer = null;
  }
  if (hasDownloading) {
    state.modelPollTimer = setTimeout(() => {
      refreshModelsState(false);
    }, 1500);
  }
}

async function refreshModelsState(renderModal = false) {
  try {
    const res = await fetch("/api/models");
    if (!res.ok) return;
    const data = await res.json();
    state.modelsData = data;
    renderLocalModelOptions();

    const btn = el("modelManagerBtn");
    const btnText = el("modelManagerBtnText");
    if (btnText) {
      btnText.textContent = `모델 ${data.total_used_gb} GB`;
    } else if (btn) {
      btn.textContent = `📦 모델 ${data.total_used_gb} GB`;
    }
    renderPresetOptions();

    const modal = el("modelManagerModal");
    const isModalOpen = modal && !modal.classList.contains("hidden");
    if (renderModal || isModalOpen) {
      renderModelManager(data);
    }

    const downloading = Array.isArray(data.models)
      && data.models.some((m) => m.download_state === "downloading");
    scheduleModelPolling(downloading);
  } catch {
    // 네트워크 일시 오류 시 다음 폴링/사용자 열기에서 재시도
  }
}

function renderModelManager(data) {
  if (!data) return;
  const pathEl = el("modelCachePathText");
  if (pathEl) pathEl.textContent = `저장 경로: ${data.models_dir}`;
  const usedPill = el("modelTotalUsedPill");
  if (usedPill) usedPill.textContent = `사용 용량: ${data.total_used_gb} GB`;
  const freePill = el("modelDiskFreePill");
  if (freePill) freePill.textContent = `남은 디스크: ${data.disk_free_gb} GB`;

  const pruneBtn = el("pruneModelsBtn");
  const hasPrunable = Array.isArray(data.models)
    && data.models.some((m) => m.installed && !m.is_active_default);
  if (pruneBtn) {
    pruneBtn.disabled = !hasPrunable;
  }

  const list = el("modelManagerList");
  if (!list) return;
  list.innerHTML = "";

  const visibleModels = (data.models || []).filter(
    (m) => m.recommended !== false || m.installed || m.download_state === "downloading"
  );
  visibleModels.forEach((m) => {
    const card = document.createElement("div");
    card.className = `model-card${m.is_active_default ? " is-default" : ""}`;

    let statusBadge = `<span class="pill">미설치</span>`;
    if (m.download_state === "downloading") {
      statusBadge = `<span class="pill warn">다운로드 중...</span>`;
    } else if (m.installed && m.is_active_default) {
      statusBadge = `<span class="pill ok">기본 프리셋 · 설치됨</span>`;
    } else if (m.installed) {
      statusBadge = `<span class="pill ok">설치됨</span>`;
    } else if (m.is_active_default) {
      statusBadge = `<span class="pill warn">기본 프리셋 · 미설치</span>`;
    }

    const categoryLabel =
      m.category === "llm" ? "번역 LLM" : m.category === "other" ? "기타 캐시" : "음성 인식 (ASR)";
    const sizeText = m.installed
      ? `${m.installed_gb} GB (${m.installed_mb} MB)`
      : `예상 약 ${m.approx_gb} GB`;
    const dlMsg = m.download_message ? ` · ${escapeHtml(m.download_message)}` : "";

    card.innerHTML = `
      <div class="model-card-info">
        <div class="model-card-title-row">
          <span class="model-card-title">${escapeHtml(m.title)}</span>
          ${statusBadge}
          <span class="pill">${categoryLabel}</span>
        </div>
        <div class="model-card-id">${escapeHtml(m.model_id)}</div>
        <div class="model-card-lang">지원 언어: ${escapeHtml(m.languages)}</div>
        <div class="model-card-desc">${escapeHtml(m.description)}${dlMsg}</div>
      </div>
      <div class="model-card-actions">
        <span class="pill">${sizeText}</span>
        <div class="model-btn-row"></div>
      </div>
    `;

    const btnRow = card.querySelector(".model-btn-row");
    if (m.download_state === "downloading") {
      const waitBtn = document.createElement("button");
      waitBtn.type = "button";
      waitBtn.className = "btn btn-secondary btn-xs";
      waitBtn.disabled = true;
      waitBtn.textContent = "다운로드 중...";
      btnRow.appendChild(waitBtn);
    } else if (!m.installed) {
      const dlBtn = document.createElement("button");
      dlBtn.type = "button";
      dlBtn.className = "btn btn-primary btn-xs";
      dlBtn.textContent = "⬇ 다운로드";
      dlBtn.addEventListener("click", () => triggerModelDownload(m.model_id));
      btnRow.appendChild(dlBtn);
    } else {
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger btn-xs";
      delBtn.textContent = "🗑 삭제";
      delBtn.addEventListener("click", () => triggerModelDelete(m.model_id, m.is_active_default));
      btnRow.appendChild(delBtn);
    }

    list.appendChild(card);
  });
}

async function triggerModelDownload(modelId) {
  setModelNotice(`'${modelId}' 백그라운드 다운로드를 시작합니다...`, false);
  try {
    const res = await fetch("/api/models/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model_id: modelId }),
    });
    const body = await res.json();
    if (!res.ok) {
      setModelNotice(body.detail || "모델 다운로드 요청 실패", true);
      return;
    }
    setModelNotice(`'${modelId}' 다운로드를 진행 중입니다. 완료되면 자동으로 상태가 갱신됩니다.`, false);
    await refreshModelsState(true);
  } catch (err) {
    setModelNotice(`다운로드 요청 오류: ${err.message}`, true);
  }
}

async function triggerModelDelete(modelId, isDefault) {
  if (isDefault) {
    const ok = await showAppConfirm(
      `'${modelId}'는 현재 기본 프리셋 모델입니다.\n삭제하면 용량이 확보되지만, 다음 자막 작업 시 다시 다운로드됩니다.\n정말 삭제할까요?`,
      { title: "기본 모델 삭제", confirmText: "삭제", tone: "danger" }
    );
    if (!ok) return;
  }
  try {
    const res = await fetch("/api/models/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model_id: modelId }),
    });
    const body = await res.json();
    if (!res.ok) {
      setModelNotice(body.detail || "모델 삭제 실패", true);
      return;
    }
    setModelNotice(`'${modelId}' 삭제 완료 (${body.freed_mb} MB 확보)`, false);
    await refreshModelsState(true);
  } catch (err) {
    setModelNotice(`삭제 요청 오류: ${err.message}`, true);
  }
}

async function triggerModelPrune() {
  const ok = await showAppConfirm(
    "현재 기본 프리셋 외의 미사용 모델을 모두 삭제해 디스크 용량을 정리할까요?",
    { title: "미사용 모델 정리", confirmText: "정리", tone: "danger" }
  );
  if (!ok) return;
  try {
    const res = await fetch("/api/models/prune", { method: "POST" });
    const body = await res.json();
    if (!res.ok) {
      setModelNotice(body.detail || "미사용 모델 정리 실패", true);
      return;
    }
    const count = Array.isArray(body.deleted_models) ? body.deleted_models.length : 0;
    setModelNotice(
      count > 0
        ? `미사용 모델 ${count}개 정리 완료 (${body.freed_gb} GB 확보)`
        : "정리할 미사용 모델이 없습니다.",
      false
    );
    await refreshModelsState(true);
  } catch (err) {
    setModelNotice(`정리 요청 오류: ${err.message}`, true);
  }
}

function openModelManagerModal() {
  const modal = el("modelManagerModal");
  if (!modal) return;
  setModelNotice("");
  modal.classList.remove("hidden");
  modelModalPreviousFocus = document.activeElement;
  el("closeModelModalBtn")?.focus();
  refreshModelsState(true);
}

function closeModelManagerModal() {
  const modal = el("modelManagerModal");
  if (modal) modal.classList.add("hidden");
  modelModalPreviousFocus?.focus?.();
}

let modelModalPreviousFocus = null;
["playerLocalLlmModel", "batchLocalLlmModel"].forEach((id) => {
  el(id)?.addEventListener("change", (event) => selectLocalTranslationModel(event.target.value));
});
["playerLocalModelsBtn", "batchLocalModelsBtn"].forEach((id) => {
  el(id)?.addEventListener("click", openModelManagerModal);
});
el("modelManagerModal")?.addEventListener("keydown", (event) => {
  if (event.key !== "Tab") return;
  const buttons = [...el("modelManagerModal").querySelectorAll("button:not(:disabled),[tabindex='0']")]
    .filter((node) => node.getBoundingClientRect().width > 0);
  if (!buttons.length) return;
  const first = buttons[0], last = buttons[buttons.length - 1];
  if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
  else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
});

function closeAllToolbarDropdowns(exceptMenuId = "") {
  [
    ["playerMoreMenuBtn", "playerMoreMenu"],
    ["playerExportMenuBtn", "playerExportMenu"],
    ["playerQuickProfileBtn", "playerQuickProfilePopover"],
  ].forEach(([btnId, menuId]) => {
    if (exceptMenuId && menuId === exceptMenuId) return;
    el(menuId)?.classList.add("hidden");
    el(btnId)?.setAttribute("aria-expanded", "false");
  });
}

function bindToolbarDropdown(btnId, menuId) {
  const btn = el(btnId);
  const menu = el(menuId);
  if (!btn || !menu) return;
  btn.addEventListener("click", (evt) => {
    evt.stopPropagation();
    const opening = menu.classList.contains("hidden");
    closeAllToolbarDropdowns(opening ? menuId : "");
    if (opening) {
      menu.classList.remove("hidden");
      btn.setAttribute("aria-expanded", "true");
    }
  });
  menu.addEventListener("click", (evt) => {
    if (evt.target.closest?.(".dropdown-action-item")) {
      closeAllToolbarDropdowns();
    }
  });
}

bindToolbarDropdown("playerMoreMenuBtn", "playerMoreMenu");
bindToolbarDropdown("playerExportMenuBtn", "playerExportMenu");
bindToolbarDropdown("playerQuickProfileBtn", "playerQuickProfilePopover");
document.addEventListener("click", (evt) => {
  if (!evt.target.closest?.(".toolbar-popover-wrap")) {
    closeAllToolbarDropdowns();
  }
});

el("playerStopBtn").addEventListener("click", () => stopLiveSession(true));
el("playerExportSmiBtn").addEventListener("click", () => exportLiveSubtitles("smi"));
el("playerExportSrtBtn").addEventListener("click", () => exportLiveSubtitles("srt"));
el("playerMuxVideoBtn")?.addEventListener("click", muxLiveVideo);
el("liveSaveEditsBtn")?.addEventListener("click", () => {
  void flushLiveSegmentEdits({ syncSidecars: true, invalidateTts: true, showNotice: true });
});
el("liveUndoEditBtn")?.addEventListener("click", () => {
  void undoLastLiveEdit();
});
document.addEventListener("keydown", (evt) => {
  if (evt.key === "Escape") {
    closeAllToolbarDropdowns();
  }
  const key = String(evt.key || "").toLowerCase();
  if ((evt.ctrlKey || evt.metaKey) && key === "s" && state.mode === "player" && state.liveSegments.length) {
    evt.preventDefault();
    void flushLiveSegmentEdits({ syncSidecars: true, invalidateTts: true, showNotice: true });
    return;
  }
  if ((evt.ctrlKey || evt.metaKey) && !evt.shiftKey && key === "z" && state.mode === "player" && state.liveUndoStack?.length) {
    const active = document.activeElement;
    const tag = String(active?.tagName || "").toUpperCase();
    const editingField = tag === "TEXTAREA" || tag === "INPUT" || active?.isContentEditable;
    if (!editingField) {
      evt.preventDefault();
      void undoLastLiveEdit();
    }
  }
});
bindFileDropZone(
  el("liveDropZone"),
  (path, _filename, uploadedList) => {
    if (Array.isArray(uploadedList) && uploadedList.length > 1) {
      state.livePlaylist = uploadedList.map((item) => ({
        source: item.path,
        title: item.filename || item.path,
        kind: "file",
      }));
      state.livePlaylistIndex = 0;
      syncPlaylistBarUI();
      loadAndStartLiveVideo(uploadedList[0].path, { keepPlaylist: true, forceReplace: true });
    } else {
      loadAndStartLiveVideo(path, { forceReplace: true });
    }
  },
  {
    allowMultiple: true,
    onDropUrl: (urlOrPath) => {
      loadAndStartLiveVideo(urlOrPath, { forceReplace: true });
    },
  }
);
// 재생 중 플레이어 영역 어디에 끌어놓아도 즉시 새 파일로 전환하며, 브라우저 기본 파일 이동을 차단
let _playerWindowDragTimer = null;
document.addEventListener("dragover", (e) => {
  if (!_isFileOrUriDrag(e.dataTransfer)) return;
  e.preventDefault();
  if (e.dataTransfer) e.dataTransfer.dropEffect = state.mode === "player" ? "copy" : "none";
  const liveZone = el("liveDropZone");
  const overPlayer = Boolean(
    e.target?.closest?.("#playerWorkspace, .live-drop-stage-wrap") ||
      (document.fullscreenElement && document.fullscreenElement.contains(liveZone))
  );
  if (state.mode === "player" && liveZone && overPlayer) {
    liveZone.classList.add("drag-over");
    clearTimeout(_playerWindowDragTimer);
    _playerWindowDragTimer = setTimeout(() => liveZone.classList.remove("drag-over"), 180);
  }
});
document.addEventListener("drop", (e) => {
  if (!_isFileOrUriDrag(e.dataTransfer)) return;
  e.preventDefault();
  const liveZone = el("liveDropZone");
  liveZone?.classList.remove("drag-over");
  clearTimeout(_playerWindowDragTimer);
  const dropInsidePlayer = Boolean(
    e.target?.closest?.("#playerWorkspace") ||
      (document.fullscreenElement && document.fullscreenElement.contains(liveZone))
  );
  if (
    state.mode === "player" &&
    dropInsidePlayer &&
    liveZone?.__handleDropTransfer &&
    !el("dropZone")?.contains(e.target) &&
    !liveZone.contains(e.target)
  ) {
    void liveZone.__handleDropTransfer(e.dataTransfer);
  }
});
liveOverlayCtrl.bindEvents();
setupLivePlayerControls();
syncLiveStageEmptyState();

if (el("liveVideo")) {
  el("liveVideo").addEventListener("emptied", syncLiveStageEmptyState);
}

if (el("liveEmptyState")) {
  const triggerEmptyStageAction = (e) => {
    if (e) e.stopPropagation();
    const pathInput = el("playerVideoPath");
    if (pathInput) {
      pathInput.focus();
      openRecentVideosMenu({ filterText: "", refresh: true });
    }
  };
  el("liveEmptyState").addEventListener("click", triggerEmptyStageAction);
  el("liveEmptyState").addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      triggerEmptyStageAction(e);
    }
  });
}

if (el("modelManagerBtn")) {
  el("modelManagerBtn").addEventListener("click", openModelManagerModal);
}
if (el("closeModelModalBtn")) {
  el("closeModelModalBtn").addEventListener("click", closeModelManagerModal);
}
if (el("modelManagerModal")) {
  el("modelManagerModal").addEventListener("click", (e) => {
    if (e.target === el("modelManagerModal")) closeModelManagerModal();
  });
}
if (el("pruneModelsBtn")) {
  el("pruneModelsBtn").addEventListener("click", triggerModelPrune);
}
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    closeDictPopover();
    const modal = el("modelManagerModal");
    if (modal && !modal.classList.contains("hidden")) {
      closeModelManagerModal();
    }
    const settingsModal = el("settingsModal");
    const savedModal = el("savedVideosModal");
    const appDialogOpen = el("appDialogModal") && !el("appDialogModal").classList.contains("hidden");
    if (savedModal && !savedModal.classList.contains("hidden") && !appDialogOpen) {
      closeSavedVideosModal();
      return;
    }
    if (settingsModal && !settingsModal.classList.contains("hidden") && !appDialogOpen) {
      closeSettingsModal();
    }
    return;
  }
  const active = document.activeElement;
  const tag = String(active?.tagName || "").toUpperCase();
  const editingField = tag === "TEXTAREA" || tag === "INPUT" || tag === "SELECT" || active?.isContentEditable;
  if ((e.ctrlKey || e.metaKey) && e.key === ",") {
    e.preventDefault();
    openSettingsModal("quick");
    return;
  }
  if (!editingField && !e.ctrlKey && !e.metaKey && !e.altKey && e.key === "?") {
    e.preventDefault();
    const settingsModal = el("settingsModal");
    const savedModal = el("savedVideosModal");
    const appDialogOpen = el("appDialogModal") && !el("appDialogModal").classList.contains("hidden");
    if (savedModal && !savedModal.classList.contains("hidden") && !appDialogOpen) {
      closeSavedVideosModal();
      return;
    }
    if (settingsModal && !settingsModal.classList.contains("hidden") && !appDialogOpen) {
      closeSettingsModal();
    } else {
      openSettingsModal("shortcuts");
    }
  }
});

// ============================================================================
// LLPlayer 스타일 자막 원문 단어 사전 팝오버
// ============================================================================

const _segmenterCache = new Map();
let _dictAbortCtrl = null;
let _dictActiveWordEl = null;
let _dictCurrentEntry = null;

function _resolveSegLang(langHint, text) {
  const clean = String(langHint || "").trim().toLowerCase();
  if (clean && clean !== "auto") return clean;
  if (/[\u3040-\u30ff\u4e00-\u9fff]/.test(text || "")) return "ja";
  if (/[\uac00-\ud7af]/.test(text || "")) return "ko";
  return "en";
}

const _JA_CONJ_START_RE = /^[\u4e00-\u9fff]{1,2}$/;
const _JA_CONJ_TAIL_RE = /^(?:べ|て|てい|っ|わ|ま|まし|ます|した|た|だ|ない|なかっ|れる|られ|たい|よう)$/;

function _mergeJapaneseInflectionTokens(tokens) {
  const merged = [];
  for (let i = 0; i < tokens.length; i += 1) {
    const cur = tokens[i];
    if (!cur.isWord || !_JA_CONJ_START_RE.test(cur.text)) {
      merged.push(cur);
      continue;
    }
    let combined = cur.text;
    let j = i + 1;
    let joinedCount = 0;
    while (j < tokens.length && tokens[j].isWord && _JA_CONJ_TAIL_RE.test(tokens[j].text) && joinedCount < 3) {
      if (joinedCount === 0 && /^(?:た|だ|ま)$/.test(tokens[j].text) && combined.length >= 2) break;
      combined += tokens[j].text;
      j += 1;
      joinedCount += 1;
    }
    if (joinedCount > 0) {
      merged.push({ text: combined, isWord: true });
      i = j - 1;
    } else {
      merged.push(cur);
    }
  }
  return merged;
}

function segmentSourceWords(text, langHint = "auto") {
  const str = String(text || "");
  if (!str) return [];
  const lang = _resolveSegLang(langHint, str);
  if (typeof Intl !== "undefined" && typeof Intl.Segmenter === "function") {
    let seg = _segmenterCache.get(lang);
    if (!seg) {
      seg = new Intl.Segmenter(lang, { granularity: "word" });
      _segmenterCache.set(lang, seg);
    }
    const tokens = [];
    for (const part of seg.segment(str)) {
      tokens.push({
        text: part.segment,
        isWord: Boolean(part.isWordLike) && /[\p{L}\p{N}]/u.test(part.segment),
      });
    }
    return lang === "ja" ? _mergeJapaneseInflectionTokens(tokens) : tokens;
  }
  const fallback = [];
  const re = /([\p{L}\p{N}]+|[^\p{L}\p{N}]+)/gu;
  let m;
  while ((m = re.exec(str)) !== null) {
    fallback.push({ text: m[0], isWord: /[\p{L}\p{N}]/u.test(m[0]) });
  }
  return fallback;
}

function renderSourceTextTokens(containerEl, text, langHint = "auto") {
  if (!containerEl) return;
  const str = String(text || "");
  const resolvedLang = _resolveSegLang(langHint, str);
  if (containerEl.dataset.rawSource === str && containerEl.dataset.rawLang === resolvedLang) {
    return;
  }
  containerEl.dataset.rawSource = str;
  containerEl.dataset.rawLang = resolvedLang;
  containerEl.textContent = "";
  if (!str) return;

  const frag = document.createDocumentFragment();
  for (const tok of segmentSourceWords(str, resolvedLang)) {
    if (tok.isWord) {
      const span = document.createElement("span");
      span.className = "src-word";
      span.dataset.word = tok.text;
      span.dataset.lang = resolvedLang;
      span.textContent = tok.text;
      frag.appendChild(span);
    } else {
      frag.appendChild(document.createTextNode(tok.text));
    }
  }
  containerEl.appendChild(frag);
}

function closeDictPopover() {
  if (_dictAbortCtrl) {
    _dictAbortCtrl.abort();
    _dictAbortCtrl = null;
  }
  if (_dictActiveWordEl) {
    _dictActiveWordEl.classList.remove("is-lookup-active");
    _dictActiveWordEl = null;
  }
  _dictCurrentEntry = null;
  const pop = el("dictPopover");
  if (pop) pop.classList.add("hidden");
}

function _positionDictPopover(pop, anchorRect) {
  if (!pop || !anchorRect) return;
  const margin = 12;
  const gap = 8;
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const pw = pop.offsetWidth || 340;
  const ph = pop.offsetHeight || 220;

  let left = anchorRect.left;
  if (left + pw > vw - margin) {
    left = Math.max(margin, vw - pw - margin);
  }
  if (left < margin) left = margin;

  let top = anchorRect.bottom + gap;
  if (top + ph > vh - margin && anchorRect.top - ph - gap >= margin) {
    top = anchorRect.top - ph - gap;
  }
  if (top + ph > vh - margin) {
    top = Math.max(margin, vh - ph - margin);
  }
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
}

function _appendWordToGlossary(word, koMeaning = "") {
  const isPlayerActive = el("playerWorkspace") && !el("playerWorkspace").classList.contains("hidden");
  const targetInput = isPlayerActive ? el("playerGlossary") : el("batchGlossary");
  if (!targetInput) return;

  const cleanKo = String(koMeaning || "").trim();
  const entryLine = cleanKo ? `${word}=${cleanKo}` : word;
  const existing = String(targetInput.value || "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  const dup = existing.some((line) => line.split(/=>|->|=/)[0].trim() === word);
  if (dup) {
    showToast("용어집 중복", `'${word}' 항목은 이미 용어집에 등록되어 있습니다.`);
    return;
  }
  existing.push(entryLine);
  targetInput.value = existing.join("\n");
  if (isPlayerActive) {
    savePlayerSettings();
    updatePlayerSettingSummary();
  }
  if (cleanKo) {
    const readingText = (el("dictPopReading")?.textContent || "").replace(/^\[|\]$/g, "").trim();
    fetch("/api/dictionary/user-entry", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ word, meaning_ko: cleanKo, reading: readingText }),
    }).catch(() => {});
  }
  showToast("용어집에 추가됨", `${entryLine} (다음 번역부터 반영)`);
}

const DICT_TAB_STORAGE_KEY = "substream.dictPreferredTab.v1";

function _loadPreferredDictTab() {
  try {
    const val = String(window.localStorage.getItem(DICT_TAB_STORAGE_KEY) || "ko").trim();
    return val === "native" ? "native" : "ko";
  } catch {
    return "ko";
  }
}

function _savePreferredDictTab(tab) {
  const clean = tab === "native" ? "native" : "ko";
  _dictActiveTab = clean;
  try {
    window.localStorage.setItem(DICT_TAB_STORAGE_KEY, clean);
  } catch {
    // storage 비활성 환경 무시
  }
}

let _dictLastData = null;
let _dictActiveTab = _loadPreferredDictTab();
let _dictAnchorRect = null;

function _syncDictTabButtons() {
  const tabsWrap = el("dictLangTabs");
  if (!tabsWrap) return;
  tabsWrap.querySelectorAll("[data-dict-tab]").forEach((btn) => {
    const active = btn.dataset.dictTab === _dictActiveTab;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
}

function _renderDictEntriesIntoBody(entries, emptyMsg, fallbackSwitchTab = null) {
  const bodyEl = el("dictPopBody");
  if (!bodyEl) return;
  bodyEl.innerHTML = "";
  if (!entries.length) {
    const msg = document.createElement("div");
    msg.className = "dict-status-msg";
    msg.textContent = emptyMsg || "일치하는 사전 항목을 찾지 못했습니다.";
    bodyEl.appendChild(msg);
    if (fallbackSwitchTab) {
      const switchBtn = document.createElement("button");
      switchBtn.type = "button";
      switchBtn.className = "btn btn-secondary btn-xs";
      switchBtn.style.alignSelf = "flex-start";
      switchBtn.textContent = fallbackSwitchTab === "native" ? "원어 사전 보기 →" : "한국어 사전 보기 →";
      switchBtn.addEventListener("click", () => renderDictActiveTab(fallbackSwitchTab));
      bodyEl.appendChild(switchBtn);
    }
    return;
  }

  entries.forEach((entry, idx) => {
    const block = document.createElement("div");
    block.className = "dict-entry-block";
    if (idx > 0 || (entry.word && entry.word !== el("dictPopWord").textContent)) {
      const head = document.createElement("div");
      head.className = "dict-entry-head";
      head.textContent = entry.reading ? `${entry.word} [${entry.reading}]` : entry.word;
      block.appendChild(head);
    }
    (entry.senses || []).forEach((sense, sIdx) => {
      const row = document.createElement("div");
      row.className = "dict-sense-row";
      if (sense.parts_of_speech && sense.parts_of_speech.length) {
        const pos = document.createElement("span");
        pos.className = "dict-pos";
        pos.textContent = `[${sense.parts_of_speech.slice(0, 2).join(", ")}]`;
        row.appendChild(pos);
      }
      const defs = document.createElement("span");
      defs.className = "dict-defs";
      defs.textContent = `${sIdx + 1}. ${(sense.definitions || []).join("; ")}`;
      row.appendChild(defs);
      block.appendChild(row);
    });
    bodyEl.appendChild(block);
  });
}

function renderDictActiveTab(tab, { persist = false } = {}) {
  const pop = el("dictPopover");
  if (!_dictLastData || !pop) return;
  const koEntries = Array.isArray(_dictLastData.korean_entries) ? _dictLastData.korean_entries : [];
  const nativeEntries = Array.isArray(_dictLastData.entries) ? _dictLastData.entries : [];
  const nextTab = tab === "native" ? "native" : "ko";
  if (persist) {
    _savePreferredDictTab(nextTab);
  } else {
    _dictActiveTab = nextTab;
  }
  _syncDictTabButtons();

  if (_dictActiveTab === "ko") {
    _renderDictEntriesIntoBody(
      koEntries,
      _dictLastData.message || "한국어 사전 항목이 없습니다.",
      nativeEntries.length ? "native" : null
    );
  } else {
    _renderDictEntriesIntoBody(
      nativeEntries,
      _dictLastData.message || "원어 사전 항목이 없습니다.",
      koEntries.length ? "ko" : null
    );
  }
  if (_dictAnchorRect) {
    _positionDictPopover(pop, _dictAnchorRect);
  }
}

async function openDictPopover({ word, lang = "auto", anchorRect, wordEl = null }) {
  const cleanWord = String(word || "").trim();
  const pop = el("dictPopover");
  if (!cleanWord || !pop) return;

  closeDictPopover();
  _dictAnchorRect = anchorRect;
  _dictLastData = null;
  if (wordEl) {
    _dictActiveWordEl = wordEl;
    wordEl.classList.add("is-lookup-active");
  }

  el("dictPopWord").textContent = cleanWord;
  el("dictPopReading").textContent = "";
  el("dictPopMeta").innerHTML = "";
  el("dictLangTabs")?.classList.add("hidden");
  el("dictPopBody").innerHTML = `<div class="dict-status-msg">사전 검색 중...</div>`;
  el("dictPopLinks").innerHTML = "";
  el("dictPopGlossaryRow")?.classList.add("hidden");
  const glossaryInput = el("dictPopGlossaryKo");
  if (glossaryInput) {
    glossaryInput.value = "";
    glossaryInput.classList.add("hidden");
  }

  pop.classList.remove("hidden");
  _positionDictPopover(pop, anchorRect);

  const ctrl = new AbortController();
  _dictAbortCtrl = ctrl;

  try {
    const res = await fetch(
      `/api/dictionary/lookup?q=${encodeURIComponent(cleanWord)}&lang=${encodeURIComponent(lang)}`,
      { signal: ctrl.signal }
    );
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "사전 조회 실패");
    if (_dictAbortCtrl !== ctrl) return;

    _dictLastData = data;
    const entries = Array.isArray(data.entries) ? data.entries : [];
    const koEntries = Array.isArray(data.korean_entries) ? data.korean_entries : [];
    const primary = entries[0] || koEntries[0] || null;
    el("dictPopWord").textContent = (primary && primary.word) || cleanWord;
    const readingText = (primary && primary.reading) || (koEntries[0] && koEntries[0].reading) || "";
    el("dictPopReading").textContent = readingText ? `[${readingText}]` : "";

    const metaWrap = el("dictPopMeta");
    metaWrap.innerHTML = "";
    if (primary && primary.is_common) {
      const b = document.createElement("span");
      b.className = "dict-badge is-common";
      b.textContent = "상용어";
      metaWrap.appendChild(b);
    }
    if (primary && Array.isArray(primary.jlpt)) {
      primary.jlpt.forEach((tag) => {
        const b = document.createElement("span");
        b.className = "dict-badge";
        b.textContent = tag.toUpperCase();
        metaWrap.appendChild(b);
      });
    }
    if (data.cached) {
      const b = document.createElement("span");
      b.className = "dict-badge";
      b.textContent = "캐시";
      metaWrap.appendChild(b);
    }

    const tabsWrap = el("dictLangTabs");
    if (tabsWrap) {
      tabsWrap.classList.toggle("hidden", !(koEntries.length || entries.length));
      const nativeTabBtn = tabsWrap.querySelector('[data-dict-tab="native"]');
      if (nativeTabBtn) {
        nativeTabBtn.textContent = data.lang === "en" ? "영영" : data.lang === "ja" ? "원어" : "원어";
      }
    }

    const preferredTab = _loadPreferredDictTab();
    const initialTab =
      preferredTab === "native"
        ? (entries.length ? "native" : (koEntries.length ? "ko" : "native"))
        : (koEntries.length ? "ko" : (entries.length ? "native" : "ko"));
    renderDictActiveTab(initialTab, { persist: false });

    const primaryKo = String(data.primary_ko || "").trim();
    const firstDef = primary?.senses?.[0]?.definitions?.[0] || "";
    const koreanHint = primaryKo || (/[\uac00-\ud7af]/.test(firstDef) ? firstDef : "");
    const firstPos = primary?.senses?.[0]?.parts_of_speech?.slice(0, 2).join(", ") || "";
    _dictCurrentEntry = {
      word: (primary && primary.word) || cleanWord,
      reading: readingText,
      meaningKo: koreanHint,
      partOfSpeech: firstPos,
      lang: data.lang || lang || "ja",
      exampleSource: _dictLookupContext?.exampleSource || "",
      exampleTranslated: _dictLookupContext?.exampleTranslated || "",
      mediaPath: _dictLookupContext?.mediaPath || "",
      mediaTitle: _dictLookupContext?.mediaTitle || "",
      timestampSec: Number(_dictLookupContext?.timestampSec || 0),
    };
    if (glossaryInput) {
      // 좌하단에 자막 전체 문장을 기본 노출하지 않고, 사전에서 찾은 짧은 한국어 뜻만 보관
      glossaryInput.value = koreanHint;
    }
    el("dictPopGlossaryRow")?.classList.remove("hidden");

    const linksWrap = el("dictPopLinks");
    linksWrap.innerHTML = "";
    (data.external_links || []).forEach((lnk) => {
      const a = document.createElement("a");
      a.className = "dict-ext-link";
      a.href = lnk.url;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = `${lnk.label} ↗`;
      linksWrap.appendChild(a);
    });

    _positionDictPopover(pop, anchorRect);
  } catch (err) {
    if (err && err.name === "AbortError") return;
    el("dictPopBody").innerHTML = `<div class="dict-status-msg">사전 조회 오류: ${escapeHtml(err.message)}</div>`;
    _positionDictPopover(pop, anchorRect);
  }
}

let _dictLookupContext = null;

function _extractLookupContext(srcHolder) {
  const card = srcHolder.closest(".transcript-card");
  if (card) {
    const idx = Number(card.dataset.index);
    const seg = state.liveSegments.find((s) => s.index === idx);
    return {
      exampleSource: seg?.source_text || "",
      exampleTranslated: seg?.translated_text || card.querySelector(".ko-editor")?.value || "",
      mediaPath: state.liveVideoPath || "",
      mediaTitle: state.liveMediaTitle || "",
      timestampSec: Number(seg?.start_sec ?? card.dataset.startSec ?? 0),
    };
  }
  const row = srcHolder.closest("tr[data-index]");
  if (row) {
    const idx = Number(row.dataset.index);
    const seg = state.segments.find((s) => s.index === idx);
    const vp = state.activeVideoPath || "";
    return {
      exampleSource: seg?.source_text || "",
      exampleTranslated: seg?.translated_text || row.querySelector(".ko-editor")?.value || "",
      mediaPath: vp,
      mediaTitle: vp ? String(vp).split(/[\\/]/).pop() : "",
      timestampSec: Number(seg?.start_sec || 0),
    };
  }
  return null;
}

function _bindSourceLookupContainer(containerEl) {
  if (!containerEl) return;
  containerEl.addEventListener("mouseup", (e) => {
    const srcHolder = e.target.closest(".transcript-src, .src-cell");
    if (!srcHolder) return;
    _dictLookupContext = _extractLookupContext(srcHolder);

    const sel = window.getSelection ? window.getSelection() : null;
    const selectedText = sel ? sel.toString().trim() : "";
    if (selectedText && selectedText.length <= 60 && sel.rangeCount > 0) {
      const range = sel.getRangeAt(0);
      if (srcHolder.contains(range.commonAncestorContainer)) {
        const rect = range.getBoundingClientRect();
        if (rect && (rect.width > 0 || rect.height > 0)) {
          openDictPopover({
            word: selectedText,
            lang: srcHolder.dataset.rawLang || "auto",
            anchorRect: rect,
          });
          return;
        }
      }
    }

    const wordEl = e.target.closest(".src-word");
    if (wordEl && wordEl.dataset.word) {
      openDictPopover({
        word: wordEl.dataset.word,
        lang: wordEl.dataset.lang || srcHolder.dataset.rawLang || "auto",
        anchorRect: wordEl.getBoundingClientRect(),
        wordEl,
      });
    }
  });
}

_bindSourceLookupContainer(el("liveTranscriptWrap"));
_bindSourceLookupContainer(el("subtitleBody"));

if (el("dictPopCloseBtn")) {
  el("dictPopCloseBtn").addEventListener("click", closeDictPopover);
}
el("dictLangTabs")?.addEventListener("click", (evt) => {
  const tabBtn = evt.target.closest?.("[data-dict-tab]");
  if (!tabBtn) return;
  renderDictActiveTab(tabBtn.dataset.dictTab, { persist: true });
});
el("dictPopEditKoBtn")?.addEventListener("click", () => {
  const input = el("dictPopGlossaryKo");
  const pop = el("dictPopover");
  if (!input) return;
  const opening = input.classList.contains("hidden");
  input.classList.toggle("hidden", !opening);
  if (opening) {
    input.focus();
    input.select();
  }
  if (pop && _dictAnchorRect) _positionDictPopover(pop, _dictAnchorRect);
});
if (el("dictPopAddGlossaryBtn")) {
  el("dictPopAddGlossaryBtn").addEventListener("click", () => {
    if (_dictCurrentEntry) {
      const koVal = (el("dictPopGlossaryKo")?.value || _dictCurrentEntry.meaningKo || "").trim();
      _appendWordToGlossary(_dictCurrentEntry.word, koVal);
    }
  });
}
if (el("dictPopSaveVocabBtn")) {
  el("dictPopSaveVocabBtn").addEventListener("click", async () => {
    if (!_dictCurrentEntry) return;
    const koVal = (el("dictPopGlossaryKo")?.value || _dictCurrentEntry.meaningKo || "").trim();
    const ok = await saveVocabularyEntry({
      word: _dictCurrentEntry.word,
      reading: _dictCurrentEntry.reading || "",
      meaning_ko: koVal,
      part_of_speech: _dictCurrentEntry.partOfSpeech || "",
      source_lang: _dictCurrentEntry.lang || "ja",
      example_source: _dictCurrentEntry.exampleSource || "",
      example_translated: _dictCurrentEntry.exampleTranslated || "",
      media_path: _dictCurrentEntry.mediaPath || state.liveVideoPath || "",
      media_title: _dictCurrentEntry.mediaTitle || state.liveMediaTitle || "",
      timestamp_sec: Number(_dictCurrentEntry.timestampSec || 0),
      entry_kind: "word",
    });
    if (ok) {
      showToast("단어장에 저장됨", `${_dictCurrentEntry.word}${koVal ? ` = ${koVal}` : ""}`);
    }
  });
}
if (el("dictPopGlossaryKo")) {
  el("dictPopGlossaryKo").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && _dictCurrentEntry) {
      e.preventDefault();
      _appendWordToGlossary(_dictCurrentEntry.word, el("dictPopGlossaryKo").value || "");
    }
  });
}
document.addEventListener("mousedown", (e) => {
  const pop = el("dictPopover");
  if (!pop || pop.classList.contains("hidden")) return;
  if (pop.contains(e.target) || e.target.closest(".src-word")) return;
  const sel = window.getSelection ? window.getSelection().toString().trim() : "";
  if (sel && e.target.closest(".transcript-src, .src-cell")) return;
  closeDictPopover();
});

// ============================================================================
// 2순위: 문장 단위 쉐도잉 · 받아쓰기 학습 컨트롤러
// ============================================================================

const SHADOWING_STORAGE_KEY = "substream.shadowing.v1";

function loadShadowingPrefs() {
  try {
    const raw = window.localStorage.getItem(SHADOWING_STORAGE_KEY);
    if (!raw) return;
    const parsed = JSON.parse(raw);
    if (typeof parsed.autoPause === "boolean") state.shadowing.autoPause = parsed.autoPause;
    if (parsed.repeatCount !== undefined) {
      const r = Number(parsed.repeatCount);
      if ([0, 1, 2, 3].includes(r)) state.shadowing.repeatCount = r;
    }
  } catch {
    // ignore
  }
}

function saveShadowingPrefs() {
  try {
    window.localStorage.setItem(
      SHADOWING_STORAGE_KEY,
      JSON.stringify({
        autoPause: Boolean(state.shadowing.autoPause),
        repeatCount: Number(state.shadowing.repeatCount ?? 1),
      })
    );
  } catch {
    // ignore
  }
}

function syncShadowingBadge(seg = null) {
  const badge = el("liveShadowBadge");
  if (!badge) return;
  const sh = state.shadowing;
  const repeat = Number(sh.repeatCount ?? 1);
  const parts = [];
  if (repeat === 0) parts.push("∞ 반복");
  else if (repeat > 1) parts.push(`↻ ${sh.playedCount}/${repeat}`);
  if (sh.autoPause) parts.push("⏸ 끝 정지");
  if (!parts.length) {
    badge.classList.add("hidden");
    badge.textContent = "";
    return;
  }
  badge.textContent = parts.join(" · ");
  badge.classList.remove("hidden");
  badge.classList.toggle("is-active", Boolean(seg));
}

function initShadowingControls() {
  loadShadowingPrefs();
  const sel = el("liveSegRepeatSelect");
  const chk = el("liveSegAutoPauseChk");
  if (sel) {
    sel.value = String(state.shadowing.repeatCount ?? 1);
    sel.addEventListener("change", () => {
      state.shadowing.repeatCount = Number(sel.value ?? 1);
      state.shadowing.playedCount = 1;
      state.shadowing.pausedForSegIndex = null;
      saveShadowingPrefs();
      syncShadowingBadge();
    });
  }
  if (chk) {
    chk.checked = Boolean(state.shadowing.autoPause);
    chk.addEventListener("change", () => {
      state.shadowing.autoPause = Boolean(chk.checked);
      state.shadowing.pausedForSegIndex = null;
      saveShadowingPrefs();
      syncShadowingBadge();
    });
  }
  el("livePrevSegBtn")?.addEventListener("click", () => jumpToRelativeSegment(-1));
  el("liveReplaySegBtn")?.addEventListener("click", () => replayCurrentSegment());
  el("liveNextSegBtn")?.addEventListener("click", () => jumpToRelativeSegment(1));
  syncShadowingBadge();
}

function _orderedLiveSegments() {
  return Array.isArray(state.liveSegments) ? state.liveSegments : [];
}

function replayCurrentSegment() {
  const video = el("liveVideo");
  const segs = _orderedLiveSegments();
  if (!video || !segs.length) return;
  const off = state.liveSubtitleOffsetSec || 0;
  const eff = Math.max(0, Number(video.currentTime || 0) - off);
  let target =
    findActiveSegmentInList(segs, eff) ||
    segs.slice().reverse().find((s) => Number(s.start_sec || 0) <= eff + 0.15) ||
    segs[0];
  if (!target) return;
  state.shadowing.trackedSegIndex = target.index;
  state.shadowing.playedCount = 1;
  state.shadowing.pausedForSegIndex = null;
  state.shadowing.seekGuardUntil = performance.now() + 260;
  jumpLiveVideoTo(Math.max(0, Number(target.start_sec || 0) + off), true);
  syncShadowingBadge(target);
}

function jumpToRelativeSegment(delta) {
  const video = el("liveVideo");
  const segs = _orderedLiveSegments();
  if (!video || !segs.length) return;
  const off = state.liveSubtitleOffsetSec || 0;
  const eff = Math.max(0, Number(video.currentTime || 0) - off);

  let idx = segs.findIndex((s) => s.index === state.liveActiveSegIndex);
  if (idx < 0) {
    idx = segs.findIndex((s) => eff >= Number(s.start_sec || 0) && eff <= Number(s.end_sec || 0));
  }
  if (idx < 0) {
    if (delta < 0) {
      const prevList = segs.filter((s) => Number(s.start_sec || 0) < eff - 0.15);
      idx = prevList.length ? prevList.length - 1 : 0;
    } else {
      const nextPos = segs.findIndex((s) => Number(s.start_sec || 0) > eff + 0.15);
      idx = nextPos >= 0 ? nextPos : segs.length - 1;
    }
  } else {
    idx = Math.max(0, Math.min(segs.length - 1, idx + delta));
  }
  const target = segs[idx];
  if (!target) return;
  state.shadowing.trackedSegIndex = target.index;
  state.shadowing.playedCount = 1;
  state.shadowing.pausedForSegIndex = null;
  state.shadowing.seekGuardUntil = performance.now() + 260;
  jumpLiveVideoTo(Math.max(0, Number(target.start_sec || 0) + off), true);
  syncShadowingBadge(target);
}

function tickShadowing() {
  const sh = state.shadowing;
  const repeat = Number(sh.repeatCount ?? 1);
  if (!sh.autoPause && repeat === 1) return;

  const video = el("liveVideo");
  if (!video || video.paused || video.ended) return;
  if (performance.now() < (sh.seekGuardUntil || 0)) return;
  // A-B 수동 구간 반복이 켜져 있으면 A-B 반복을 우선
  if (state.abLoop && state.abLoop.a !== null && state.abLoop.b !== null) return;

  const segs = _orderedLiveSegments();
  if (!segs.length) return;
  const off = state.liveSubtitleOffsetSec || 0;
  const eff = Math.max(0, Number(video.currentTime || 0) - off);

  const curSeg = findActiveSegmentInList(segs, eff);
  if (curSeg && sh.trackedSegIndex !== curSeg.index) {
    sh.trackedSegIndex = curSeg.index;
    sh.playedCount = 1;
    if (sh.pausedForSegIndex !== curSeg.index) {
      sh.pausedForSegIndex = null;
    }
    syncShadowingBadge(curSeg);
  }

  const tracked = segs.find((s) => s.index === sh.trackedSegIndex) || curSeg;
  if (!tracked) return;
  const segEnd = Number(tracked.end_sec || 0);
  const segStart = Number(tracked.start_sec || 0);
  if (segEnd - segStart < 0.18) return;

  // 사용자가 현재 tracked 구간 끝 직전(0.03s 여유)에 도달했을 때 반복/자동정지 판정
  if (eff >= segEnd - 0.03 && eff <= segEnd + 0.6) {
    if (repeat === 0 || sh.playedCount < repeat) {
      sh.playedCount += 1;
      sh.seekGuardUntil = performance.now() + 260;
      video.currentTime = Math.max(0, segStart + off);
      syncPairedAudioNow(true, true);
      syncShadowingBadge(tracked);
      return;
    }
    if (sh.autoPause && sh.pausedForSegIndex !== tracked.index) {
      sh.pausedForSegIndex = tracked.index;
      sh.playedCount = 1;
      video.pause();
      syncShadowingBadge(tracked);
    }
  }
}

// ============================================================================
// 1순위: 나만의 어학 단어장 · 문장 스크랩 + Anki / CSV 내보내기
// ============================================================================

let _vocabItemsCache = [];
let _vocabSearchTimer = null;

async function refreshVocabularyCount() {
  try {
    const res = await fetch("/api/vocabulary?limit=1");
    if (!res.ok) return;
    const data = await res.json();
    const pill = el("vocabCountPill");
    if (pill) pill.textContent = String(Number(data.total || 0));
  } catch {
    // ignore
  }
}

async function saveVocabularyEntry(payload) {
  try {
    const res = await fetch("/api/vocabulary", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "저장 실패");
    const pill = el("vocabCountPill");
    if (pill && data.total !== undefined) pill.textContent = String(data.total);
    if (!el("vocabularyModal")?.classList.contains("hidden")) {
      loadVocabularyList();
    }
    return data.item;
  } catch (err) {
    showToast("단어장 저장 오류", err?.message || "저장하지 못했습니다.");
    return null;
  }
}

async function scrapSegmentToVocabulary(seg, { mediaPath = "", mediaTitle = "", buttonEl = null } = {}) {
  if (!seg) return;
  const srcText = String(seg.source_text || "").trim();
  const trText = String(seg.translated_text || "").trim();
  if (!srcText) return;
  const saved = await saveVocabularyEntry({
    word: srcText,
    meaning_ko: trText,
    source_lang: seg.source_lang || seg.language || el("playerSourceLang")?.value || "ja",
    example_source: srcText,
    example_translated: trText,
    media_path: mediaPath,
    media_title: mediaTitle,
    timestamp_sec: Number(seg.start_sec || 0),
    entry_kind: "sentence",
  });
  if (saved) {
    if (buttonEl) {
      buttonEl.textContent = "★";
      buttonEl.classList.add("is-saved");
    }
    showToast("문장 스크랩 완료", `${formatClock(Number(seg.start_sec || 0))} · 단어장에 저장되었습니다.`);
  }
}

function _syncVocabExportLinks() {
  const q = encodeURIComponent(el("vocabSearchInput")?.value || "");
  const lang = encodeURIComponent(el("vocabLangFilter")?.value || "all");
  const kind = encodeURIComponent(el("vocabKindFilter")?.value || "all");
  const qs = `q=${q}&lang=${lang}&kind=${kind}`;
  if (el("vocabExportAnkiBtn")) el("vocabExportAnkiBtn").href = `/api/vocabulary/export?fmt=anki&${qs}`;
  if (el("vocabExportCsvBtn")) el("vocabExportCsvBtn").href = `/api/vocabulary/export?fmt=csv&${qs}`;
  if (el("vocabExportTsvBtn")) el("vocabExportTsvBtn").href = `/api/vocabulary/export?fmt=tsv&${qs}`;
}

async function loadVocabularyList() {
  _syncVocabExportLinks();
  const q = el("vocabSearchInput")?.value || "";
  const lang = el("vocabLangFilter")?.value || "all";
  const kind = el("vocabKindFilter")?.value || "all";
  const listEl = el("vocabList");
  const summaryEl = el("vocabSummaryLine");
  if (!listEl) return;

  try {
    const res = await fetch(
      `/api/vocabulary?q=${encodeURIComponent(q)}&lang=${encodeURIComponent(lang)}&kind=${encodeURIComponent(kind)}&limit=300`
    );
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "조회 실패");
    const items = Array.isArray(data.items) ? data.items : [];
    _vocabItemsCache = items;
    if (el("vocabCountPill")) el("vocabCountPill").textContent = String(data.total ?? items.length);
    if (summaryEl) {
      summaryEl.textContent = `전체 ${data.total ?? items.length}개 중 ${items.length}개 표시 · Anki 카드로 바로 가져오기 지원`;
    }
    renderVocabularyList(items);
  } catch (err) {
    listEl.innerHTML = `<div class="empty-transcript">단어장 조회 실패: ${escapeHtml(err.message)}</div>`;
  }
}

function renderVocabularyList(items) {
  const listEl = el("vocabList");
  if (!listEl) return;
  if (!items.length) {
    listEl.innerHTML = `<div class="empty-transcript">저장된 항목이 없습니다. 대본 원문 단어를 클릭하거나 문장 우측 ☆ 버튼을 눌러 추가하세요.</div>`;
    return;
  }
  listEl.innerHTML = "";
  items.forEach((it) => {
    const card = document.createElement("div");
    card.className = "vocab-card";
    const kindLabel = it.entry_kind === "sentence" ? "문장" : "단어";
    const posHtml = it.part_of_speech ? `<span class="vocab-kind-pill">${escapeHtml(it.part_of_speech)}</span>` : "";
    const readingHtml = it.reading ? `<span class="vocab-reading">[${escapeHtml(it.reading)}]</span>` : "";
    const jumpLabel = it.media_title
      ? `🎬 ${it.media_title} · ${it.timestamp_label}`
      : it.media_path
      ? `🎬 ${it.timestamp_label}`
      : "";

    card.innerHTML = `
      <div class="vocab-card-top">
        <div class="vocab-card-wordline">
          <span class="vocab-kind-pill">${kindLabel} · ${escapeHtml((it.source_lang || "").toUpperCase())}</span>
          <span class="vocab-word-main">${escapeHtml(it.word)}</span>
          ${readingHtml}
          ${posHtml}
        </div>
        <div class="vocab-actions">
          ${jumpLabel ? `<button type="button" class="vocab-jump-btn" title="클릭해 해당 영상 위치로 이동">${escapeHtml(jumpLabel)}</button>` : ""}
          <button type="button" class="btn btn-secondary btn-xs vocab-review-btn" title="복습 완료 (+1)">✓ ${it.review_count || 0}</button>
          <button type="button" class="btn btn-danger btn-xs vocab-del-btn" title="삭제">삭제</button>
        </div>
      </div>
      ${
        it.example_source && it.example_source !== it.word
          ? `<div class="vocab-example-box"><div>${escapeHtml(it.example_source)}</div>${
              it.example_translated ? `<div class="vocab-example-tr">${escapeHtml(it.example_translated)}</div>` : ""
            }</div>`
          : ""
      }
      <div class="vocab-edit-row">
        <input type="text" class="vocab-meaning-input" value="${escapeHtml(it.meaning_ko || "")}" placeholder="한국어 뜻">
        <input type="text" class="vocab-note-input" value="${escapeHtml(it.note || "")}" placeholder="학습 메모 (선택)">
        <button type="button" class="btn btn-secondary btn-xs vocab-save-btn">저장</button>
      </div>
    `;

    card.querySelector(".vocab-jump-btn")?.addEventListener("click", async () => {
      el("vocabularyModal")?.classList.add("hidden");
      if (state.mode !== "player") {
        switchMode("player");
      }
      const ts = Number(it.timestamp_sec || 0);
      if (it.media_path && state.liveVideoPath !== it.media_path) {
        if (el("playerVideoPath")) {
          el("playerVideoPath").value = it.media_path;
          syncPlayerPathDisplay();
        }
        await startLiveSession();
      }
      if (el("liveVideo")?.getAttribute("src")) {
        jumpLiveVideoTo(ts, true);
      }
    });

    card.querySelector(".vocab-review-btn")?.addEventListener("click", async (evt) => {
      const res = await fetch(`/api/vocabulary/${it.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ increment_review: true }),
      });
      if (res.ok) {
        const d = await res.json();
        evt.currentTarget.textContent = `✓ ${d.item?.review_count || (it.review_count || 0) + 1}`;
      }
    });

    card.querySelector(".vocab-save-btn")?.addEventListener("click", async () => {
      const meaningKo = card.querySelector(".vocab-meaning-input")?.value || "";
      const note = card.querySelector(".vocab-note-input")?.value || "";
      const res = await fetch(`/api/vocabulary/${it.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ meaning_ko: meaningKo, note }),
      });
      if (res.ok) {
        showToast("수정 저장", `'${it.word}' 항목을 업데이트했습니다.`);
      }
    });

    card.querySelector(".vocab-del-btn")?.addEventListener("click", async () => {
      const res = await fetch(`/api/vocabulary/${it.id}`, { method: "DELETE" });
      if (res.ok) {
        loadVocabularyList();
      }
    });

    listEl.appendChild(card);
  });
}

el("vocabModalBtn")?.addEventListener("click", () => {
  el("vocabularyModal")?.classList.remove("hidden");
  loadVocabularyList();
});
el("closeVocabModalBtn")?.addEventListener("click", () => {
  el("vocabularyModal")?.classList.add("hidden");
});
el("vocabularyModal")?.addEventListener("click", (e) => {
  if (e.target === el("vocabularyModal")) el("vocabularyModal").classList.add("hidden");
});
el("vocabSearchInput")?.addEventListener("input", () => {
  clearTimeout(_vocabSearchTimer);
  _vocabSearchTimer = setTimeout(loadVocabularyList, 200);
});
el("vocabLangFilter")?.addEventListener("change", loadVocabularyList);
el("vocabKindFilter")?.addEventListener("change", loadVocabularyList);
el("vocabApplyGlossaryBtn")?.addEventListener("click", () => {
  let addedCount = 0;
  _vocabItemsCache
    .filter((it) => it.entry_kind === "word" && it.meaning_ko)
    .forEach((it) => {
      const targetInput =
        el("playerWorkspace") && !el("playerWorkspace").classList.contains("hidden")
          ? el("playerGlossary")
          : el("batchGlossary");
      if (!targetInput) return;
      const existing = String(targetInput.value || "")
        .split(/\r?\n/)
        .map((l) => l.split(/=>|->|=/)[0].trim())
        .filter(Boolean);
      if (!existing.includes(it.word)) {
        targetInput.value = (targetInput.value ? `${targetInput.value.trim()}\n` : "") + `${it.word}=${it.meaning_ko}`;
        addedCount += 1;
      }
    });
  if (addedCount > 0) {
    savePlayerSettings();
    updatePlayerSettingSummary();
    showToast("용어집 일괄 반영", `${addedCount}개 단어를 번역 용어집에 추가했습니다.`);
  } else {
    showToast("반영할 새 단어 없음", "한국어 뜻이 입력된 미등록 단어가 없습니다.");
  }
});

function formatCompactBytes(bytes) {
  const num = Number(bytes || 0);
  if (num <= 0) return "0 B";
  if (num < 1024) return `${num} B`;
  const kb = num / 1024;
  if (kb < 1024) return `${kb < 10 ? kb.toFixed(1) : Math.round(kb)} KB`;
  const mb = kb / 1024;
  if (mb < 1024) return `${mb.toFixed(1)} MB`;
  return `${(mb / 1024).toFixed(2)} GB`;
}

function renderSystemCacheStats(stats) {
  const summaryEl = el("cacheStatsSummary");
  if (!summaryEl || !stats) return;
  const st = stats.session_state || {};
  const tr = stats.translation_cache || {};
  const yt = stats.youtube_cache || {};
  const totalBufBytes = Number(stats.total_buffer_bytes || 0);
  const stCount = Number(st.count || 0);
  const stCompleted = Number(st.completed_count || 0);
  const stBytes = Number(st.compressed_bytes || st.db_bytes || 0);
  const trCount = Number(tr.count || 0);
  summaryEl.textContent =
    `저장된 작업 ${stCount}건(완료 ${stCompleted}건 · ${formatCompactBytes(stBytes)})` +
    ` · 번역 캐시 ${trCount}건 · 버퍼·임시 ${formatCompactBytes(totalBufBytes)}`;

  const previewBytes = Number(stats.preview_cache?.bytes || 0);
  const ytBytes = Number(yt.disk_bytes || 0);
  const tempBytes = Number(stats.temp_files?.bytes || 0);
  const breakdownText =
    `프리뷰 변환 ${formatCompactBytes(previewBytes)} · 유튜브 ${formatCompactBytes(ytBytes)} · 임시 ${formatCompactBytes(tempBytes)}`;
  const breakdownSub = el("cacheBreakdownSub");
  if (breakdownSub) {
    breakdownSub.textContent = `세부 점유: ${breakdownText}`;
  }
  const btnCountEl = el("savedVideosBtnCount");
  if (btnCountEl) {
    btnCountEl.textContent = stCount > 0 ? `(${stCount}건)` : "";
  }
  const modalBreakdownPill = el("savedStorageBreakdownPill");
  if (modalBreakdownPill) {
    modalBreakdownPill.textContent = `${breakdownText} · 번역 캐시 ${trCount}건`;
  }
  const limitMb = Number(yt.limit_mb ?? 1024);
  const limitBytes = Number(yt.limit_bytes ?? limitMb * 1024 * 1024);
  const usagePct = Number(yt.usage_percent || 0);
  const quotaTextEl = el("youtubeCacheQuotaText");
  if (quotaTextEl) {
    quotaTextEl.textContent =
      limitBytes > 0
        ? `${formatCompactBytes(ytBytes)} / ${formatCompactBytes(limitBytes)} (${usagePct}%)`
        : `${formatCompactBytes(ytBytes)} / 무제한`;
  }
  const quotaBarEl = el("youtubeCacheQuotaBar");
  if (quotaBarEl) {
    quotaBarEl.style.width = limitBytes > 0 ? `${Math.min(100, Math.max(0, usagePct))}%` : "0%";
    quotaBarEl.classList.toggle("is-high", limitBytes > 0 && usagePct >= 85);
  }
  const limitInput = el("youtubeCacheLimitGb");
  if (limitInput && document.activeElement !== limitInput) {
    const gbVal = limitMb <= 0 ? 0 : Math.round((limitMb / 1024) * 10) / 10;
    limitInput.value = String(gbVal);
  }
}

async function applyYoutubeCacheLimit() {
  const limitInput = el("youtubeCacheLimitGb");
  const applyBtn = el("applyYoutubeCacheLimitBtn");
  if (!limitInput) return;

  const rawGb = Number(limitInput.value);
  if (!Number.isFinite(rawGb) || rawGb < 0 || rawGb > 100) {
    showToast("잘못된 입력", "유튜브 캐시 상한은 0(무제한) 또는 0.25 ~ 100 GB 사이로 입력해 주세요.", true);
    return;
  }
  if (rawGb > 0 && rawGb < 0.25) {
    showToast("최소 용량 안내", "유튜브 캐시 상한은 최소 0.25 GB(256 MB) 이상이거나 0(무제한)이어야 합니다.", true);
    return;
  }

  const limitMb = rawGb === 0 ? 0 : Math.round(rawGb * 1024);
  if (applyBtn) applyBtn.disabled = true;
  try {
    const res = await fetch("/api/system/cache/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ youtube_cache_max_mb: limitMb }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "캐시 상한 저장 실패");

    if (data.stats) renderSystemCacheStats(data.stats);
    const label = limitMb === 0 ? "무제한" : `${(limitMb / 1024).toFixed(1).replace(/\.0$/, "")} GB`;
    const freedNote =
      data.pruned_files > 0
        ? ` · 초과 캐시 ${data.pruned_files}개(${formatCompactBytes(data.freed_bytes || 0)}) 자동 정리됨`
        : "";
    showToast("캐시 상한 적용", `유튜브 캐시 상한을 ${label}로 저장했습니다${freedNote}.`);
  } catch (err) {
    showToast("적용 실패", err.message || "설정 저장 중 오류가 발생했습니다.", true);
  } finally {
    if (applyBtn) applyBtn.disabled = false;
  }
}

async function refreshSystemCacheStats() {
  const summaryEl = el("cacheStatsSummary");
  if (!summaryEl) return;
  try {
    const res = await fetch("/api/system/cache");
    if (!res.ok) return;
    const data = await res.json();
    renderSystemCacheStats(data);
  } catch {
    // 네트워크 일시 오류 시 기존 텍스트 유지
  }
}

async function runSystemCacheClear(scope) {
  const dialogSpec = {
    state: {
      title: "저장된 작업 상태 초기화",
      confirmText: "작업 상태 비우기",
      tone: "danger",
      message:
        "저장된 모든 영상의 자막·진행 구간·이어보기 상태를 초기화합니다.\n현재 실행 중인 실시간 세션이 있다면 중단되며, 이후 영상을 열면 처음부터 새로 분석합니다.",
    },
    buffer: {
      title: "버퍼 · 번역 캐시 비우기",
      confirmText: "버퍼 비우기",
      tone: "primary",
      message:
        "선행 스트림 메모리 버퍼, 번역 캐시, 유튜브/미리보기 임시 캐시 파일을 비웁니다.\n(저장된 자막 작업 상태는 유지되며, 새 번역·스트리밍 로직 확인에 유용합니다)",
    },
    all: {
      title: "작업 상태 · 버퍼 전체 초기화",
      confirmText: "전체 초기화",
      tone: "danger",
      message:
        "저장된 작업 상태, 번역 캐시, 스트림·유튜브·미리보기 버퍼를 모두 초기화합니다.\n현재 실행 중인 실시간 세션도 중단되어 완전히 깨끗한 상태로 전환됩니다.",
    },
  }[scope];
  if (!dialogSpec) return;

  const confirmed = await showAppConfirm(dialogSpec.message, {
    title: dialogSpec.title,
    confirmText: dialogSpec.confirmText,
    tone: dialogSpec.tone,
  });
  if (!confirmed) return;

  const btnIds = ["clearSavedStatesBtn", "clearBuffersBtn", "clearAllCacheBtn", "refreshCacheStatsBtn"];
  btnIds.forEach((id) => {
    const b = el(id);
    if (b) b.disabled = true;
  });

  try {
    const res = await fetch("/api/system/cache/clear", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scope, include_downloaded_media: true }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "초기화 요청 실패");

    if (data.stats) {
      renderSystemCacheStats(data.stats);
    } else {
      await refreshSystemCacheStats();
    }

    if (scope === "state" || scope === "all") {
      await stopLiveSession(false);
      state.liveIntervals = [];
      rebuildLiveTranscript([]);
      renderBufferMap();
      setLiveStatusBadge("idle");
      if (el("liveStatusMessage")) {
        el("liveStatusMessage").textContent =
          "작업 상태가 초기화되었습니다. ▶ 재생 · 자막 시작으로 새 로직 분석을 시작할 수 있습니다.";
      }
      state.recentServerItems = [];
      renderRecentVideosMenu();
    }

    const parts = [];
    if (data.cleared_states > 0 || scope === "state" || scope === "all") {
      parts.push(`작업 상태 ${data.cleared_states || 0}건`);
    }
    if (data.cleared_translation_entries > 0 || scope === "buffer" || scope === "all") {
      parts.push(`번역 캐시 ${data.cleared_translation_entries || 0}건`);
    }
    if (scope === "buffer" || scope === "all") {
      const freed = Number(data.cleared_proxy_bytes || 0) + Number(data.freed_disk_bytes || 0);
      parts.push(`버퍼 ${formatCompactBytes(freed)}`);
    }
    showToast("초기화 완료", parts.join(" · ") + " 정리되었습니다.");
  } catch (err) {
    showToast("초기화 실패", err.message || "처리 중 오류가 발생했습니다.", true);
  } finally {
    btnIds.forEach((id) => {
      const b = el(id);
      if (b) b.disabled = false;
    });
  }
}

el("refreshCacheStatsBtn")?.addEventListener("click", refreshSystemCacheStats);
el("applyYoutubeCacheLimitBtn")?.addEventListener("click", applyYoutubeCacheLimit);
el("youtubeCacheLimitGb")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    applyYoutubeCacheLimit();
  }
});
el("clearSavedStatesBtn")?.addEventListener("click", () => runSystemCacheClear("state"));
el("clearBuffersBtn")?.addEventListener("click", () => runSystemCacheClear("buffer"));
el("clearAllCacheBtn")?.addEventListener("click", () => runSystemCacheClear("all"));

// ============================================================================
// 저장된 영상 · 자막 작업 개별 관리 모달 (#savedVideosModal)
// ============================================================================

const savedVideosCtrl = {
  items: [],
  filter: "all",
  selectedPaths: new Set(),
};

function _formatIsoShort(isoStr) {
  const raw = String(isoStr || "").trim();
  if (!raw) return "";
  const dt = new Date(raw);
  if (Number.isNaN(dt.getTime())) return raw.slice(0, 16).replace("T", " ");
  const pad = (n) => String(n).padStart(2, "0");
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
}

function _displayVideoTitle(item) {
  if (item.title && String(item.title).trim()) return String(item.title).trim();
  const raw = String(item.video_path || "").trim();
  if (!raw) return "제목 없는 영상";
  if (item.is_youtube) return raw;
  const normalized = raw.replace(/\\/g, "/");
  return normalized.split("/").pop() || raw;
}

function _getFilteredSavedVideos() {
  const q = String(el("savedVideosSearchInput")?.value || "").trim().toLowerCase();
  return (savedVideosCtrl.items || []).filter((item) => {
    if (savedVideosCtrl.filter === "youtube" && !item.is_youtube) return false;
    if (savedVideosCtrl.filter === "local" && item.is_youtube) return false;
    if (savedVideosCtrl.filter === "incomplete" && item.is_completed) return false;
    if (!q) return true;
    const title = _displayVideoTitle(item).toLowerCase();
    const path = String(item.video_path || "").toLowerCase();
    return title.includes(q) || path.includes(q);
  });
}

function _syncSavedSelectionUI(visibleItems) {
  const list = visibleItems || _getFilteredSavedVideos();
  const selSet = savedVideosCtrl.selectedPaths;
  const visibleSelectedCount = list.filter((it) => selSet.has(it.video_path)).length;
  const totalSelectedCount = selSet.size;
  const delBtn = el("savedVideosDeleteSelectedBtn");
  if (delBtn) {
    delBtn.disabled = totalSelectedCount === 0;
    delBtn.textContent = `🗑 선택 삭제 (${totalSelectedCount})`;
  }
  const selectAllChk = el("savedVideosSelectAllChk");
  if (selectAllChk) {
    selectAllChk.checked = list.length > 0 && visibleSelectedCount === list.length;
    selectAllChk.indeterminate = visibleSelectedCount > 0 && visibleSelectedCount < list.length;
  }
}

function renderSavedVideosList() {
  const listEl = el("savedVideosList");
  if (!listEl) return;
  const visible = _getFilteredSavedVideos();
  const allItems = savedVideosCtrl.items || [];
  const incompleteCount = allItems.filter((it) => !it.is_completed).length;
  const incompleteFilterBtn = document.querySelector('#savedVideosModal [data-saved-filter="incomplete"]');
  if (incompleteFilterBtn) {
    incompleteFilterBtn.textContent = incompleteCount > 0 ? `미완료 (${incompleteCount})` : "미완료";
  }
  const summaryLine = el("savedVideosSummaryLine");
  if (summaryLine) {
    const totalStates = allItems.reduce((acc, it) => acc + Number(it.state_count || 1), 0);
    const totalBytes = allItems.reduce((acc, it) => acc + Number(it.total_compressed_bytes || 0), 0);
    const incNote = incompleteCount > 0 ? ` (미완료 ${incompleteCount}개)` : " (모두 완료)";
    summaryLine.textContent = `영상 ${allItems.length}개${incNote} · 저장 작업 ${totalStates}건 (${formatCompactBytes(totalBytes)})`;
  }

  _syncSavedSelectionUI(visible);
  listEl.replaceChildren();

  if (!visible.length) {
    const empty = document.createElement("div");
    empty.className = "saved-video-empty";
    empty.textContent = allItems.length
      ? "검색 또는 필터 조건에 일치하는 영상이 없습니다."
      : "저장된 영상 작업 기록이 없습니다.";
    listEl.appendChild(empty);
    return;
  }

  const currentPath = (el("playerVideoPath")?.value || state.liveVideoPath || "").trim().toLowerCase();

  visible.forEach((item) => {
    const isSelected = savedVideosCtrl.selectedPaths.has(item.video_path);
    const row = document.createElement("div");
    row.className = `saved-video-row${isSelected ? " is-selected" : ""}`;

    const chk = document.createElement("input");
    chk.type = "checkbox";
    chk.className = "saved-video-chk";
    chk.checked = isSelected;
    chk.setAttribute("aria-label", `${_displayVideoTitle(item)} 선택`);
    chk.addEventListener("change", () => {
      if (chk.checked) savedVideosCtrl.selectedPaths.add(item.video_path);
      else savedVideosCtrl.selectedPaths.delete(item.video_path);
      row.classList.toggle("is-selected", chk.checked);
      _syncSavedSelectionUI(visible);
    });

    const info = document.createElement("div");
    info.className = "saved-video-info";

    const titleRow = document.createElement("div");
    titleRow.className = "saved-video-title-row";

    const kindBadge = document.createElement("span");
    kindBadge.className = `recent-badge ${item.is_youtube ? "is-youtube" : ""}`;
    kindBadge.textContent = item.is_youtube ? "YouTube" : "로컬";
    titleRow.appendChild(kindBadge);

    const covPct = Math.round(Number(item.covered_pct ?? item.progress_pct ?? 0));
    const statusBadge = document.createElement("span");
    if (item.is_active_processing) {
      statusBadge.className = "saved-mini-pill";
      statusBadge.style.borderColor = "rgba(56, 189, 248, 0.5)";
      statusBadge.style.color = "#7dd3fc";
      statusBadge.textContent = `처리 중 · 자막 ${covPct}%`;
      statusBadge.title = "현재 실시간 자막화·번역을 진행 중입니다.";
    } else if (item.is_completed) {
      statusBadge.className = "saved-mini-pill ok";
      statusBadge.textContent = "완료";
    } else {
      statusBadge.className = "saved-mini-pill warn";
      statusBadge.textContent = `미완료 · 자막 ${covPct}%`;
      statusBadge.title = "전체 영상 자막이 아직 완료되지 않았습니다. '이어서 처리'를 누르면 남은 구간부터 이어서 작업합니다.";
    }
    titleRow.appendChild(statusBadge);

    if (Number(item.state_count || 1) > 1) {
      const verBadge = document.createElement("span");
      verBadge.className = "saved-mini-pill";
      verBadge.textContent = `${item.state_count}버전`;
      verBadge.title = "다른 번역 모델·옵션으로 저장된 작업 기록 개수";
      titleRow.appendChild(verBadge);
    }

    if (!item.is_completed && item.has_completed_version) {
      const compVerBadge = document.createElement("span");
      compVerBadge.className = "saved-mini-pill ok";
      compVerBadge.textContent = "이전 완료본 있음";
      compVerBadge.title = "현재 설정 작업은 미완료 상태이지만, 다른 옵션/모델로 완료된 이전 버전이 있습니다.";
      titleRow.appendChild(compVerBadge);
    }

    if (currentPath && item.video_path.toLowerCase() === currentPath) {
      const curBadge = document.createElement("span");
      curBadge.className = "saved-mini-pill ok";
      curBadge.textContent = "현재 열림";
      titleRow.appendChild(curBadge);
    }

    const titleEl = document.createElement("span");
    titleEl.className = "saved-video-title";
    titleEl.textContent = _displayVideoTitle(item);
    titleEl.title = _displayVideoTitle(item);
    titleRow.appendChild(titleEl);
    info.appendChild(titleRow);

    const metaEl = document.createElement("div");
    metaEl.className = "saved-video-meta";
    const durVal = Number(item.duration_sec || 0);
    const covSec = Number(item.covered_sec || 0);
    const pbSec = Number(item.playback_sec || 0);
    let durText = "재생시간 미상";
    if (durVal > 0) {
      durText = !item.is_completed
        ? `자막처리 ${formatClock(covSec)}/${formatClock(durVal)} · 시청 ${formatClock(pbSec)}`
        : `시청 ${formatClock(pbSec)} / ${formatClock(durVal)}`;
    }
    const dateText = _formatIsoShort(item.updated_at);
    metaEl.textContent = `자막 ${Number(item.segment_count || 0)}줄 · ${durText} · ${formatCompactBytes(item.total_compressed_bytes || 0)}${dateText ? ` · ${dateText}` : ""}`;
    info.appendChild(metaEl);

    const pathEl = document.createElement("div");
    pathEl.className = "saved-video-path";
    pathEl.textContent = item.video_path;
    pathEl.title = item.video_path;
    info.appendChild(pathEl);

    const actions = document.createElement("div");
    actions.className = "saved-video-actions";

    const openBtn = document.createElement("button");
    openBtn.type = "button";
    openBtn.className = "btn btn-primary btn-xs";
    openBtn.textContent = !item.is_completed && !item.is_active_processing ? "▶ 이어서 처리" : "▶ 열기";
    openBtn.title = !item.is_completed
      ? "저장된 자막을 불러오고 미처리 구간부터 이어서 처리합니다"
      : "저장된 자막으로 바로 이어보기";
    openBtn.addEventListener("click", () => {
      closeSavedVideosModal();
      closeSettingsModal();
      loadAndStartLiveVideo(item.video_path);
    });

    const rerunBtn = document.createElement("button");
    rerunBtn.type = "button";
    rerunBtn.className = "btn btn-secondary btn-xs";
    rerunBtn.textContent = "↻";
    rerunBtn.title = "설정 바꿔 다시 작업";
    rerunBtn.addEventListener("click", () => {
      closeSavedVideosModal();
      closeSettingsModal();
      openReprocessModal(item.video_path, { title: _displayVideoTitle(item) });
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn btn-danger btn-xs";
    delBtn.textContent = "삭제";
    delBtn.title = "이 영상의 저장된 작업 상태·자막 기록 삭제";
    delBtn.addEventListener("click", () => {
      void deleteSavedVideoPaths([item.video_path], _displayVideoTitle(item));
    });

    actions.appendChild(openBtn);
    actions.appendChild(rerunBtn);
    actions.appendChild(delBtn);

    row.appendChild(chk);
    row.appendChild(info);
    row.appendChild(actions);
    listEl.appendChild(row);
  });
}

async function loadSavedVideosList() {
  const listEl = el("savedVideosList");
  if (listEl && !savedVideosCtrl.items.length) {
    listEl.innerHTML = `<div class="saved-video-empty">저장된 영상 목록을 불러오는 중...</div>`;
  }
  try {
    const res = await fetch("/api/system/saved-videos?limit=200");
    if (!res.ok) throw new Error("목록 조회 실패");
    const data = await res.json();
    savedVideosCtrl.items = Array.isArray(data.items) ? data.items : [];
    const existingSet = new Set(savedVideosCtrl.items.map((it) => it.video_path));
    for (const p of Array.from(savedVideosCtrl.selectedPaths)) {
      if (!existingSet.has(p)) savedVideosCtrl.selectedPaths.delete(p);
    }
    if (data.stats) renderSystemCacheStats(data.stats);
    renderSavedVideosList();
  } catch (err) {
    if (listEl) {
      listEl.innerHTML = `<div class="saved-video-empty">목록을 불러오지 못했습니다: ${escapeHtml(err.message || "")}</div>`;
    }
  }
}

async function deleteSavedVideoPaths(paths, singleTitle = "") {
  const targets = (paths || []).filter(Boolean);
  if (!targets.length) return;
  const msg =
    targets.length === 1
      ? `'${singleTitle || targets[0]}'\n이 영상의 저장된 자막·시청 기록을 삭제할까요?\n(원본 영상 파일은 삭제되지 않습니다)`
      : `선택한 ${targets.length}개 영상의 저장된 자막·시청 기록을 삭제할까요?\n(원본 영상 파일은 삭제되지 않습니다)`;
  const ok = await showAppConfirm(msg, {
    title: "저장된 영상 기록 삭제",
    confirmText: "삭제",
    tone: "danger",
  });
  if (!ok) return;

  try {
    const res = await fetch("/api/system/saved-videos/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paths: targets }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "삭제 요청 실패");

    const delSet = new Set(targets.map((p) => p.toLowerCase()));
    targets.forEach((p) => savedVideosCtrl.selectedPaths.delete(p));
    savedVideosCtrl.items = Array.isArray(data.items)
      ? data.items
      : savedVideosCtrl.items.filter((it) => !delSet.has(it.video_path.toLowerCase()));
    state.recentServerItems = (state.recentServerItems || []).filter(
      (it) => !delSet.has(String(it.video_path || "").toLowerCase())
    );
    renderRecentVideosMenu();
    if (data.stats) renderSystemCacheStats(data.stats);
    renderSavedVideosList();
    showToast("저장 기록 삭제 완료", `${targets.length}개 영상 (${data.deleted_count || 0}건 작업) 삭제되었습니다.`);
  } catch (err) {
    showToast("삭제 실패", err.message || "처리 중 오류가 발생했습니다.", true);
  }
}

function openSavedVideosModal() {
  const modal = el("savedVideosModal");
  if (!modal) return;
  savedVideosCtrl.selectedPaths.clear();
  modal.classList.remove("hidden");
  void loadSavedVideosList();
}

function closeSavedVideosModal() {
  el("savedVideosModal")?.classList.add("hidden");
}

el("openSavedVideosBtn")?.addEventListener("click", openSavedVideosModal);
el("cacheOpenSavedVideosBtn")?.addEventListener("click", openSavedVideosModal);
el("closeSavedVideosModalBtn")?.addEventListener("click", closeSavedVideosModal);
el("savedVideosModal")?.addEventListener("click", (e) => {
  if (e.target === el("savedVideosModal")) closeSavedVideosModal();
});
el("savedModalRefreshBtn")?.addEventListener("click", () => void loadSavedVideosList());
el("savedModalClearBuffersBtn")?.addEventListener("click", async () => {
  await runSystemCacheClear("buffer");
  void loadSavedVideosList();
});
el("savedVideosSearchInput")?.addEventListener("input", renderSavedVideosList);
document.querySelectorAll("[data-saved-filter]").forEach((btn) => {
  btn.addEventListener("click", () => {
    savedVideosCtrl.filter = btn.dataset.savedFilter || "all";
    document.querySelectorAll("[data-saved-filter]").forEach((b) => {
      b.classList.toggle("is-active", b === btn);
    });
    renderSavedVideosList();
  });
});
el("savedVideosSelectAllChk")?.addEventListener("change", (e) => {
  const visible = _getFilteredSavedVideos();
  if (e.target.checked) visible.forEach((it) => savedVideosCtrl.selectedPaths.add(it.video_path));
  else visible.forEach((it) => savedVideosCtrl.selectedPaths.delete(it.video_path));
  renderSavedVideosList();
});
el("savedVideosDeleteSelectedBtn")?.addEventListener("click", () => {
  void deleteSavedVideoPaths(Array.from(savedVideosCtrl.selectedPaths));
});

updateTranslatorFields();
updatePlayerTranslatorFields();
applySubtitleColorSettings(
  (() => {
    try {
      const saved = JSON.parse(window.localStorage.getItem(PLAYER_SETTINGS_STORAGE_KEY) || "{}");
      return saved.subTranslatedColor || DEFAULT_SUBTITLE_TRANSLATED_COLOR;
    } catch {
      return DEFAULT_SUBTITLE_TRANSLATED_COLOR;
    }
  })(),
  (() => {
    try {
      const saved = JSON.parse(window.localStorage.getItem(PLAYER_SETTINGS_STORAGE_KEY) || "{}");
      return typeof saved.subColorBilingualOnly === "boolean" ? saved.subColorBilingualOnly : true;
    } catch {
      return true;
    }
  })()
);
loadSystemStatus();
refreshVocabularyCount();
refreshSystemCacheStats();

// ============================================================================
// 체계적 요약 타임라인 컨트롤러 (실시간 플레이어 + 일괄 생성 공용)
// ============================================================================

function formatSummaryRichText(rawText) {
  const escaped = escapeHtml(String(rawText || ""));
  return escaped.replace(/\*\*(.+?)\*\*/g, '<strong class="summary-em">$1</strong>');
}

function buildClientSummaryMarkdown(summary) {
  if (!summary) return "";
  const lines = [];
  lines.push(`# ${summary.title || "영상 요약 타임라인"}`);
  if (summary.category) {
    lines.push(`- 분류: ${summary.category} | 길이: ${formatClock(summary.duration_sec || 0)}`);
  }
  if (summary.overview) {
    lines.push("", "## 전체 개요", summary.overview);
  }
  if (Array.isArray(summary.keywords) && summary.keywords.length) {
    lines.push("", "핵심 키워드: " + summary.keywords.map((k) => `\`#${k}\``).join(" "));
  }
  if (Array.isArray(summary.timeline) && summary.timeline.length) {
    lines.push("", "## 타임라인 요약");
    summary.timeline.forEach((item, idx) => {
      const ts = formatClock(item.start_sec || 0);
      const endTs = formatClock(item.end_sec || 0);
      const range = Number(item.end_sec || 0) > Number(item.start_sec || 0) + 1 ? `${ts} ~ ${endTs}` : ts;
      lines.push(`${item.index || idx + 1}. **${item.title || "구간"}** (${range}): ${item.summary || ""}`);
      (item.key_points || []).forEach((pt) => {
        lines.push(`   - ${pt}`);
      });
    });
  }
  if (Array.isArray(summary.takeaways) && summary.takeaways.length) {
    lines.push("", "## 핵심 결론 및 인사이트");
    summary.takeaways.forEach((tk) => lines.push(`- ${tk}`));
  }
  return lines.join("\n").trim() + "\n";
}

function createSummaryController({
  scope,
  panelEl = null,
  primaryTabBtnEl,
  summaryTabBtnEl,
  badgeEl,
  primaryWrapEl,
  summaryWrapEl,
  getSegments,
  getMeta,
  getRequestTarget,
  hasFastCcSource = () => false,
  onJumpToTime,
  onJumpToTranscript = null,
  onKeywordFilter = null,
}) {
  const ctrl = {
    activeTab: "primary",
    summary: null,
    markdown: "",
    loading: false,
    error: "",
    activeKeyword: "",
    currentTimelineIdx: -1,
    requestSeq: 0,
    lastCompletedSignature: "",
    fastPrefetched: false,
    startedAtMs: 0,
    elapsedTimerId: null,
    lastElapsedSec: null,
    lastCached: false,

    _formatElapsed(ms) {
      const sec = Math.max(0, Number(ms || 0) / 1000);
      if (sec < 60) return `${sec.toFixed(1)}초`;
      const m = Math.floor(sec / 60);
      const rem = (sec % 60).toFixed(0).padStart(2, "0");
      return `${m}:${rem}`;
    },

    _syncElapsedDisplays() {
      if (!ctrl.loading || !ctrl.startedAtMs) return;
      const elapsedMs = Date.now() - ctrl.startedAtMs;
      const elapsedSecInt = Math.floor(elapsedMs / 1000);
      ctrl._setBadge(elapsedSecInt >= 1 ? `생성 중 ${elapsedSecInt}초` : "생성 중", {
        loading: true,
        visible: true,
      });
      const clockEl = summaryWrapEl?.querySelector(".summary-elapsed-clock");
      if (clockEl) {
        clockEl.textContent = `⏱ 경과 ${ctrl._formatElapsed(elapsedMs)}`;
      }
      const refreshBtn = summaryWrapEl?.querySelector(".summary-refresh-btn");
      if (refreshBtn && ctrl.summary) {
        refreshBtn.textContent = `생성 중 ${ctrl._formatElapsed(elapsedMs)}`;
      }
    },

    _startElapsedTimer() {
      ctrl._stopElapsedTimer({ saveElapsed: false });
      ctrl.startedAtMs = Date.now();
      ctrl.elapsedTimerId = setInterval(() => {
        ctrl._syncElapsedDisplays();
      }, 200);
    },

    _stopElapsedTimer({ saveElapsed = false } = {}) {
      if (ctrl.elapsedTimerId !== null) {
        clearInterval(ctrl.elapsedTimerId);
        ctrl.elapsedTimerId = null;
      }
      if (saveElapsed && ctrl.startedAtMs > 0) {
        ctrl.lastElapsedSec = Math.max(0.1, (Date.now() - ctrl.startedAtMs) / 1000);
      }
      ctrl.startedAtMs = 0;
    },

    _setBadge(text, { loading = false, visible = true } = {}) {
      if (!badgeEl) return;
      badgeEl.textContent = text;
      badgeEl.classList.toggle("is-loading", Boolean(loading));
      badgeEl.classList.toggle("hidden", !visible || !text);
    },

    _buildSegSignature(segs) {
      if (!Array.isArray(segs) || !segs.length) return "";
      const last = segs[segs.length - 1];
      return `${segs.length}:${Number(last?.end_sec || 0).toFixed(1)}:${String(last?.translated_text || last?.source_text || "").slice(0, 24)}`;
    },

    switchTab(tabName) {
      const targetTab = tabName === "summary" ? "summary" : "primary";
      ctrl.activeTab = targetTab;
      if (primaryTabBtnEl) {
        const isPrimary = targetTab === "primary";
        primaryTabBtnEl.classList.toggle("is-active", isPrimary);
        primaryTabBtnEl.setAttribute("aria-selected", isPrimary ? "true" : "false");
      }
      if (summaryTabBtnEl) {
        const isSum = targetTab === "summary";
        summaryTabBtnEl.classList.toggle("is-active", isSum);
        summaryTabBtnEl.setAttribute("aria-selected", isSum ? "true" : "false");
      }
      if (panelEl) {
        panelEl.classList.toggle("is-summary-tab", targetTab === "summary");
      }
      if (primaryWrapEl && !panelEl) {
        primaryWrapEl.classList.toggle("hidden", targetTab !== "primary");
      }
      if (summaryWrapEl) {
        summaryWrapEl.classList.toggle("hidden", targetTab !== "summary");
      }

      if (targetTab === "summary" && !ctrl.summary && !ctrl.loading) {
        const segs = getSegments() || [];
        if (segs.length > 0 || hasFastCcSource()) {
          void ctrl.generate({ forceRefresh: false, quiet: false });
        } else {
          ctrl.render();
        }
      }
    },

    reset() {
      ctrl.requestSeq += 1;
      ctrl._stopElapsedTimer({ saveElapsed: false });
      ctrl.summary = null;
      ctrl.markdown = "";
      ctrl.loading = false;
      ctrl.error = "";
      ctrl.activeKeyword = "";
      ctrl.currentTimelineIdx = -1;
      ctrl.lastCompletedSignature = "";
      ctrl.fastPrefetched = false;
      ctrl.lastElapsedSec = null;
      ctrl.lastCached = false;
      ctrl._setBadge(hasFastCcSource() ? "CC 가능" : "", { visible: hasFastCcSource() });
      if (ctrl.activeTab !== "primary") {
        ctrl.switchTab("primary");
      }
      ctrl.render();
    },

    refreshEmptyState() {
      if (!ctrl.summary && !ctrl.loading) {
        if (hasFastCcSource()) {
          ctrl._setBadge("CC 가능", { loading: false, visible: true });
        }
        ctrl.render();
      }
    },

    maybePrefetchFastSummary() {
      if (ctrl.fastPrefetched || ctrl.summary || ctrl.loading) return;
      if (!hasFastCcSource()) return;
      ctrl.fastPrefetched = true;
      void ctrl.generate({ forceRefresh: false, quiet: true });
    },

    onCompleted({ restoredFromSave = false } = {}) {
      const segs = getSegments() || [];
      if (!segs.length) return;
      const sig = ctrl._buildSegSignature(segs);
      if (ctrl.summary && sig === ctrl.lastCompletedSignature) return;
      if (
        ctrl.summary &&
        ctrl.summary.summary_source === "youtube_official_cc" &&
        ctrl.summary.generator_mode === "ai"
      ) {
        ctrl.lastCompletedSignature = sig;
        return;
      }
      ctrl.lastCompletedSignature = sig;
      void ctrl.generate({ forceRefresh: false, quiet: true, restoredFromSave });
    },

    async generate({ forceRefresh = false, quiet = false } = {}) {
      const segs = (getSegments() || []).filter(
        (s) => String(s?.translated_text || s?.source_text || "").trim()
      );
      const canUseCc = Boolean(hasFastCcSource());
      if (!segs.length && !canUseCc) {
        if (!quiet) {
          showToast("요약할 자막 없음", "자막 또는 번역 문장이 생성된 뒤 다시 시도해 주세요.", true);
        }
        ctrl.render();
        return;
      }

      const seq = ++ctrl.requestSeq;
      ctrl.loading = true;
      ctrl.error = "";
      ctrl._startElapsedTimer();
      ctrl._setBadge("생성 중", { loading: true, visible: true });
      ctrl.render();

      const meta = getMeta ? getMeta() : {};
      const target = getRequestTarget ? getRequestTarget() : { url: "/api/summary/generate", includeSegments: true };
      const payload = {
        video_path: meta.mediaIdentity || "",
        media_title: meta.mediaTitle || "",
        media_identity: meta.mediaIdentity || "",
        duration_sec: Number(meta.durationSec || 0),
        source_lang: meta.sourceLang || "auto",
        target_lang: meta.targetLang || "ko",
        summary_lang_mode: meta.summaryLangMode || "fixed",
        summary_fixed_lang: meta.summaryFixedLang || "ko",
        translator_backend: meta.translatorBackend || "llm_local",
        translator_model: meta.translatorModel || null,
        llm_base_url: meta.llmBaseUrl || null,
        chapters: Array.isArray(meta.chapters) ? meta.chapters : [],
        allow_cc_fallback: true,
        interactive: !quiet,
        force_refresh: Boolean(forceRefresh),
        cache_only: false,
      };
      if ((target.includeSegments || forceRefresh) && segs.length) {
        payload.segments = segs.map((s, idx) => ({
          index: Number(s.index || idx + 1),
          start_sec: Number(s.start_sec || 0),
          end_sec: Number(s.end_sec || 0),
          source_text: String(s.source_text || ""),
          translated_text: String(s.translated_text || ""),
          speaker: String(s.speaker || ""),
          speaker_gender: String(s.speaker_gender || ""),
          voice_id: String(s.voice_id || ""),
          speech_onset_sec: s.speech_onset_sec ?? null,
        }));
      }

      try {
        const res = await fetch(target.url, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (seq !== ctrl.requestSeq) return;
        if (!res.ok) {
          throw new Error(data.detail || "요약 타임라인 생성에 실패했습니다.");
        }
        ctrl.summary = data.summary || null;
        ctrl.fallbackReason = data.fallback_reason || "";
        ctrl.lastCached = Boolean(data.cached);
        ctrl.markdown = data.markdown || buildClientSummaryMarkdown(ctrl.summary);
        ctrl.activeKeyword = "";
        ctrl.loading = false;
        ctrl._stopElapsedTimer({ saveElapsed: true });
        ctrl.error = "";
        const itemCount = Array.isArray(ctrl.summary?.timeline) ? ctrl.summary.timeline.length : 0;
        ctrl._setBadge(itemCount ? `${itemCount}구간` : "완료", { loading: false, visible: true });
        ctrl.render();
        if (forceRefresh && !quiet) {
          showToast("요약 타임라인 갱신", `${itemCount}개 타임라인 구간으로 체계화했습니다.`);
        }
      } catch (err) {
        if (seq !== ctrl.requestSeq) return;
        ctrl.loading = false;
        ctrl._stopElapsedTimer({ saveElapsed: false });
        ctrl.error = err?.message || "요약 타임라인 생성 중 오류가 발생했습니다.";
        ctrl._setBadge("오류", { loading: false, visible: Boolean(ctrl.summary) });
        ctrl.render();
        if (!quiet) {
          showToast("요약 생성 실패", ctrl.error, true);
        }
      }
    },

    syncPlaybackTime(currentSec) {
      if (!ctrl.summary || !Array.isArray(ctrl.summary.timeline) || !ctrl.summary.timeline.length || !summaryWrapEl) {
        return;
      }
      const items = ctrl.summary.timeline;
      const t = Number(currentSec || 0);
      let activeIdx = -1;
      for (let i = 0; i < items.length; i += 1) {
        const st = Number(items[i].start_sec || 0);
        const en = i + 1 < items.length ? Number(items[i + 1].start_sec || 0) : Infinity;
        if (t + 0.35 >= st && t < en) {
          activeIdx = i;
          break;
        }
      }
      if (ctrl.currentTimelineIdx === activeIdx) return;
      ctrl.currentTimelineIdx = activeIdx;
      const cards = summaryWrapEl.querySelectorAll(".summary-timeline-item");
      cards.forEach((card, idx) => {
        card.classList.toggle("is-current", idx === activeIdx);
      });
    },

    async copyMarkdown() {
      const md = ctrl.markdown || buildClientSummaryMarkdown(ctrl.summary);
      if (!md) return;
      try {
        await navigator.clipboard.writeText(md);
        showToast("요약 복사 완료", "마크다운 형식 요약 타임라인을 클립보드에 복사했습니다.");
      } catch {
        showToast("클립보드 복사 실패", "브라우저 권한으로 인해 복사에 실패했습니다.", true);
      }
    },

    downloadMarkdown() {
      const md = ctrl.markdown || buildClientSummaryMarkdown(ctrl.summary);
      if (!md) return;
      const rawTitle = String(ctrl.summary?.title || "snapplayer_summary")
        .replace(/[<>:"/\\|?*]+/g, "_")
        .trim()
        .slice(0, 64);
      const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${rawTitle || "snapplayer_summary"}_요약타임라인.md`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },

    render() {
      if (!summaryWrapEl) return;
      if (ctrl.loading && !ctrl.summary) {
        const curElapsed = ctrl.startedAtMs ? ctrl._formatElapsed(Date.now() - ctrl.startedAtMs) : "0.0초";
        summaryWrapEl.innerHTML = `
          <div class="summary-loading-card">
            <div class="summary-spinner" aria-hidden="true"></div>
            <div class="summary-empty-title">체계적 요약 타임라인 생성 중...</div>
            <div class="summary-elapsed-clock">⏱ 경과 ${escapeHtml(curElapsed)}</div>
            <p class="summary-empty-desc">자막 흐름과 주제를 분석해 클릭 가능한 타임라인 목차와 핵심 인사이트를 구성하고 있습니다.</p>
          </div>
        `;
        return;
      }

      if (!ctrl.summary) {
        const segs = getSegments() || [];
        const hasSegs = segs.length > 0;
        const fastCc = Boolean(hasFastCcSource());
        const metaInfo = getMeta ? getMeta() : {};
        const langSelectHtml = buildSummaryLangSelectHtml(metaInfo.outputTargetLang || "ko");
        const errHtml = ctrl.error
          ? `<p class="summary-empty-desc" style="color:#fca5a5;">${escapeHtml(ctrl.error)}</p>`
          : "";
        summaryWrapEl.innerHTML = `
          <div class="summary-empty-card">
            <div class="summary-empty-title">✨ 체계적 요약 타임라인</div>
            <p class="summary-empty-desc">${
              fastCc && !hasSegs
                ? "⚡ 유튜브 원문/자동 자막이 감지되었습니다. Whisper 번역 완료를 기다리지 않고 지금 바로 전체 타임라인을 요약할 수 있습니다."
                : fastCc && hasSegs
                ? `⚡ 유튜브 원문/자동 자막으로 전체 타임라인을 즉시 요약할 수 있습니다 (현재 자막 ${segs.length}개 확보됨).`
                : hasSegs
                ? `현재 ${segs.length}개 자막이 확보되었습니다. 완료 시 자동 생성되며, 지금 바로 요약을 만들 수도 있습니다.`
                : "자막화 또는 번역이 완료되면 영상 전체 개요, 핵심 키워드, 클릭 시 영상이 이동되는 타임라인 목차가 생성됩니다."
            }</p>
            ${errHtml}
            <div class="summary-toolbar-actions" style="justify-content:center;margin-top:6px;">
              ${langSelectHtml}
              ${
                hasSegs || fastCc
                  ? `<button type="button" class="btn btn-primary btn-sm summary-generate-now-btn">${
                      fastCc ? "⚡ 원문/자동 자막으로 즉시 타임라인 요약" : "✨ 지금 요약 타임라인 생성"
                    }</button>`
                  : ""
              }
            </div>
          </div>
        `;
        summaryWrapEl.querySelector(".summary-lang-select")?.addEventListener("change", (ev) => {
          applySummaryToolbarSelectChange(ev.target?.value);
          if (hasSegs || fastCc) {
            void ctrl.generate({ forceRefresh: false, quiet: false });
          } else {
            ctrl.render();
          }
        });
        summaryWrapEl.querySelector(".summary-generate-now-btn")?.addEventListener("click", () => {
          void ctrl.generate({ forceRefresh: false, quiet: false });
        });
        return;
      }

      const s = ctrl.summary;
      const isAi = s.generator_mode === "ai";
      const isFastCc = ["youtube_official_cc", "youtube_auto_cc", "local_subtitles"].includes(s.summary_source || "");
      const sourceBadgeText = s.summary_source_label
        ? `${isFastCc ? "⚡ " : ""}${s.summary_source_label}`
        : "";
      const timeline = Array.isArray(s.timeline) ? s.timeline : [];
      const keywords = Array.isArray(s.keywords) ? s.keywords : [];
      const takeaways = Array.isArray(s.takeaways) ? s.takeaways : [];
      const kwFilter = (ctrl.activeKeyword || "").trim().toLowerCase();

      const kwHtml = keywords.length
        ? `<div class="summary-keyword-row">${keywords
            .map((kw) => {
              const active = kwFilter && kw.toLowerCase() === kwFilter;
              return `<button type="button" class="summary-keyword-chip${active ? " is-active" : ""}" data-kw="${escapeHtml(kw)}" title="클릭해 관련 타임라인 강조">#${escapeHtml(kw)}</button>`;
            })
            .join("")}</div>`
        : "";

      const timelineHtml = timeline
        .map((item, idx) => {
          const st = Number(item.start_sec || 0);
          const en = Number(item.end_sec || 0);
          const tsLabel = formatClock(st);
          const rangeLabel = en > st + 1 ? `~ ${formatClock(en)}` : "";
          const pts = Array.isArray(item.key_points) ? item.key_points : [];
          const ptsHtml = pts.length
            ? `<ul class="summary-key-points">${pts.map((p) => `<li>${formatSummaryRichText(p)}</li>`).join("")}</ul>`
            : "";
          const haystack = `${item.title || ""} ${item.summary || ""} ${pts.join(" ")}`.toLowerCase();
          const kwMatched = kwFilter ? haystack.includes(kwFilter) : false;
          const kwClass = kwFilter ? (kwMatched ? " is-keyword-match" : " is-keyword-dimmed") : "";
          const curClass = idx === ctrl.currentTimelineIdx ? " is-current" : "";
          return `
            <article class="summary-timeline-item${curClass}${kwClass}" data-start-sec="${st}" data-timeline-idx="${idx}">
              <div class="summary-item-head">
                <div class="summary-item-head-left">
                  <span class="summary-index-pill">${String(item.index || idx + 1).padStart(2, "0")}</span>
                  <button type="button" class="summary-ts-btn" data-jump-sec="${st}" title="클릭하면 영상이 ${escapeHtml(tsLabel)} 위치로 이동해 재생됩니다">
                    <span>▶ ${escapeHtml(tsLabel)}</span>
                  </button>
                  ${rangeLabel ? `<span class="summary-range-hint">${escapeHtml(rangeLabel)}</span>` : ""}
                </div>
                ${
                  onJumpToTranscript
                    ? `<button type="button" class="summary-script-jump-btn" data-script-sec="${st}" title="자막 피드에서 이 시점 대사 보기">대본 보기</button>`
                    : ""
                }
              </div>
              <div class="summary-item-title">${escapeHtml(item.title || `구간 ${idx + 1}`)}</div>
              ${item.summary ? `<p class="summary-item-desc">${formatSummaryRichText(item.summary)}</p>` : ""}
              ${ptsHtml}
            </article>
          `;
        })
        .join("");

      const takeawaysHtml = takeaways.length
        ? `
          <div class="summary-takeaways-card">
            <div class="summary-takeaways-title">💡 핵심 결론 · 인사이트</div>
            <ul class="summary-takeaways-list">
              ${takeaways.map((tk) => `<li>${formatSummaryRichText(tk)}</li>`).join("")}
            </ul>
          </div>
        `
        : "";

      const metaInfo = getMeta ? getMeta() : {};
      const langSelectHtml = buildSummaryLangSelectHtml(metaInfo.outputTargetLang || "ko");
      const elapsedBadge = ctrl.lastCached
        ? " · 캐시 즉시"
        : ctrl.lastElapsedSec !== null
        ? ` · ${ctrl.lastElapsedSec.toFixed(1)}초`
        : "";
      summaryWrapEl.innerHTML = `
        <div class="summary-toolbar">
          <div class="summary-toolbar-meta">
            <span class="summary-mode-pill${isAi ? "" : " is-extractive"}"${
              !isAi && ctrl.fallbackReason ? ` title="${escapeHtml(ctrl.fallbackReason)}"` : ""
            }>${isAi ? "✨ AI 체계적 요약" : "📋 구간 구조 요약"}</span>
            <span>${timeline.length}개 구간 · ${Number(s.segment_count || 0)}문장${escapeHtml(elapsedBadge)}</span>
          </div>
          <div class="summary-toolbar-actions">
            ${langSelectHtml}
            <button type="button" class="btn btn-secondary btn-xs summary-refresh-btn" ${ctrl.loading ? "disabled" : ""} title="현재 자막 기준으로 요약 타임라인 다시 생성">${ctrl.loading ? "생성 중..." : "↻ 재생성"}</button>
            <button type="button" class="btn btn-secondary btn-xs summary-copy-btn" title="마크다운 형식으로 클립보드 복사">📋 복사</button>
            <button type="button" class="btn btn-secondary btn-xs summary-download-btn" title=".md 파일로 저장">⬇ .md</button>
          </div>
        </div>

        <section class="summary-overview-card">
          <div class="summary-overview-badges">
            <span class="summary-cat-badge">${escapeHtml(s.category || "영상 요약")}</span>
            ${sourceBadgeText ? `<span class="summary-source-pill${isFastCc ? " is-fast-cc" : ""}">${escapeHtml(sourceBadgeText)}</span>` : ""}
            <span class="summary-stat-badge">전체 ${escapeHtml(formatClock(s.duration_sec || 0))}</span>
            ${s.model_name && isAi ? `<span class="summary-stat-badge">${escapeHtml(String(s.model_name).split("/").pop())}</span>` : ""}
          </div>
          <h3 class="summary-main-title">${escapeHtml(s.title || "영상 요약 타임라인")}</h3>
          <p class="summary-overview-text">${formatSummaryRichText(s.overview || "")}</p>
          ${kwHtml}
        </section>

        <div class="summary-section-heading">
          <span>⏱️ 타임라인별 주요 내용 (시간 클릭 시 즉시 이동)</span>
          ${kwFilter ? `<button type="button" class="summary-script-jump-btn summary-kw-clear-btn">필터 해제 (${escapeHtml(ctrl.activeKeyword)})</button>` : ""}
        </div>

        <div class="summary-timeline-list">
          ${timelineHtml}
        </div>

        ${takeawaysHtml}
      `;

      summaryWrapEl.querySelector(".summary-lang-select")?.addEventListener("change", (ev) => {
        applySummaryToolbarSelectChange(ev.target?.value);
        void ctrl.generate({ forceRefresh: false, quiet: false });
      });
      summaryWrapEl.querySelector(".summary-refresh-btn")?.addEventListener("click", () => {
        void ctrl.generate({ forceRefresh: true, quiet: false });
      });
      summaryWrapEl.querySelector(".summary-copy-btn")?.addEventListener("click", () => {
        void ctrl.copyMarkdown();
      });
      summaryWrapEl.querySelector(".summary-download-btn")?.addEventListener("click", () => {
        ctrl.downloadMarkdown();
      });
      summaryWrapEl.querySelector(".summary-kw-clear-btn")?.addEventListener("click", () => {
        ctrl.activeKeyword = "";
        ctrl.render();
      });
      summaryWrapEl.querySelectorAll(".summary-keyword-chip").forEach((chip) => {
        chip.addEventListener("click", () => {
          const kw = chip.dataset.kw || "";
          ctrl.activeKeyword = ctrl.activeKeyword.toLowerCase() === kw.toLowerCase() ? "" : kw;
          if (onKeywordFilter && ctrl.activeKeyword) {
            onKeywordFilter(ctrl.activeKeyword);
          }
          ctrl.render();
        });
      });
      summaryWrapEl.querySelectorAll(".summary-ts-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const sec = Number(btn.dataset.jumpSec || 0);
          onJumpToTime(sec);
        });
      });
      summaryWrapEl.querySelectorAll(".summary-script-jump-btn[data-script-sec]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const sec = Number(btn.dataset.scriptSec || 0);
          ctrl.switchTab("primary");
          if (onJumpToTranscript) onJumpToTranscript(sec);
        });
      });
    },
  };

  primaryTabBtnEl?.addEventListener("click", () => ctrl.switchTab("primary"));
  summaryTabBtnEl?.addEventListener("click", () => ctrl.switchTab("summary"));
  return ctrl;
}

liveSummaryCtrl = createSummaryController({
  scope: "live",
  panelEl: el("playerTranscriptPanel"),
  primaryTabBtnEl: el("liveTabTranscriptBtn"),
  summaryTabBtnEl: el("liveTabSummaryBtn"),
  badgeEl: el("liveSummaryTabBadge"),
  primaryWrapEl: el("liveTranscriptWrap"),
  summaryWrapEl: el("liveSummaryWrap"),
  getSegments: () => state.liveSegments,
  getMeta: () => {
    const translator = el("playerTranslatorBackend")?.value || "llm_local";
    const translatorModel =
      translator === "llm_local"
        ? state.localLlmModel || null
        : translator === "openai_compat"
        ? el("playerLlmModel")?.value?.trim() || null
        : null;
    const srcLang = el("playerSourceLang")?.value || "auto";
    const outputLang = resolvePlayerTargetLangForSource(state.liveDetectedLanguage || srcLang);
    const sumCfg = getSummaryLanguageConfig();
    return {
      mediaTitle: state.liveMediaTitle || (state.liveVideoPath || "").split(/[\\/]/).pop() || "",
      mediaIdentity: state.liveVideoPath || "",
      durationSec: Number(state.liveDurationSec || el("liveVideo")?.duration || 0),
      sourceLang: state.liveDetectedLanguage || srcLang,
      outputTargetLang: outputLang,
      targetLang: resolveSummaryTargetLang(outputLang),
      summaryLangMode: sumCfg.mode,
      summaryFixedLang: sumCfg.fixedLang,
      translatorBackend: translator,
      translatorModel,
      llmBaseUrl: el("playerLlmBaseUrl")?.value?.trim() || "",
      chapters: state.liveChapters || [],
    };
  },
  getRequestTarget: () => {
    const sid = state.liveSessionId || state.liveExportSessionId;
    if (sid) {
      return { url: `/api/player/sessions/${sid}/summary`, includeSegments: false };
    }
    return { url: "/api/summary/generate", includeSegments: true };
  },
  hasFastCcSource: () => Boolean(state.liveYoutubeSubtitleInfo?.summary_ready),
  onJumpToTime: (sec) => {
    const targetSec = Math.max(0, Number(sec || 0) + (state.liveSubtitleOffsetSec || 0));
    jumpLiveVideoTo(targetSec, true);
  },
  onJumpToTranscript: (sec) => {
    const targetSec = Math.max(0, Number(sec || 0) + (state.liveSubtitleOffsetSec || 0));
    scrollLiveTranscriptToTime(targetSec, { highlight: true });
  },
});

batchSummaryCtrl = createSummaryController({
  scope: "batch",
  panelEl: null,
  primaryTabBtnEl: el("batchTabTableBtn"),
  summaryTabBtnEl: el("batchTabSummaryBtn"),
  badgeEl: el("batchSummaryTabBadge"),
  primaryWrapEl: el("batchTableWrap"),
  summaryWrapEl: el("batchSummaryWrap"),
  getSegments: () => state.segments,
  getMeta: () => {
    const translator = el("translatorBackend")?.value || "llm_local";
    const translatorModel =
      translator === "llm_local"
        ? state.localLlmModel || null
        : translator === "openai_compat"
        ? el("llmModel")?.value?.trim() || null
        : null;
    const srcLang = el("sourceLang")?.value || "auto";
    const koTgt = el("batchKoreanTargetLang")?.value || "ko";
    const outputLang = srcLang === "ko" ? koTgt : "ko";
    const sumCfg = getSummaryLanguageConfig();
    return {
      mediaTitle: (state.activeVideoPath || "").split(/[\\/]/).pop() || "",
      mediaIdentity: state.activeVideoPath || "",
      durationSec: Number(el("videoPreview")?.duration || 0),
      sourceLang: srcLang,
      outputTargetLang: outputLang,
      targetLang: resolveSummaryTargetLang(outputLang),
      summaryLangMode: sumCfg.mode,
      summaryFixedLang: sumCfg.fixedLang,
      translatorBackend: translator,
      translatorModel,
      llmBaseUrl: el("llmBaseUrl")?.value?.trim() || "",
      chapters: [],
    };
  },
  getRequestTarget: () => {
    if (state.currentJobId) {
      return { url: `/api/jobs/${state.currentJobId}/summary`, includeSegments: false };
    }
    return { url: "/api/summary/generate", includeSegments: true };
  },
  onJumpToTime: (sec) => {
    const video = el("videoPreview");
    if (!video) return;
    const previewBox = el("previewBox");
    if (previewBox && !previewBox.classList.contains("hidden")) {
      video.currentTime = Math.max(0, Number(sec || 0));
      video.play().catch(() => {});
    } else {
      showToast("미리보기 영상 없음", "영상 미리보기가 로드된 상태에서 타임라인 이동이 가능합니다.", true);
    }
  },
  onJumpToTranscript: (sec) => {
    const segs = state.segments || [];
    if (!segs.length) return;
    const target = segs.reduce((best, cur) =>
      Math.abs(Number(cur.start_sec || 0) - sec) < Math.abs(Number(best.start_sec || 0) - sec) ? cur : best
    );
    const row = el("subtitleBody")?.querySelector(`tr[data-index="${target.index}"]`);
    if (row) {
      row.scrollIntoView({ behavior: "smooth", block: "center" });
      row.classList.add("active-seg");
    }
  },
});

el("videoPreview")?.addEventListener("timeupdate", () => {
  batchSummaryCtrl.syncPlaybackTime(Number(el("videoPreview")?.currentTime || 0));
});
