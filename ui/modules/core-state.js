// UI 전역 상태(Pub/Sub 스토어 백킹) · DOM 헬퍼 · 공용 포맷 유틸리티

function _csTr(key, koFallback, vars = null) {
  if (typeof window !== "undefined" && window.SnapI18n?.tr) {
    return window.SnapI18n.tr(key, koFallback, vars);
  }
  let text = String(koFallback ?? key);
  if (vars && typeof vars === "object") {
    for (const [k, v] of Object.entries(vars)) text = text.replaceAll(`{${k}}`, String(v ?? ""));
  }
  return text;
}

const appStore = window.SubstreamStore.createStore({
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
  localLlmModel: "IndexTeam/Index-Translate-9B-GGUF",
  defaultLocalLlmModel: "IndexTeam/Index-Translate-9B-GGUF",
  liveModelDirty: false,
  // Phase 1 일괄 생성 & 큐 상태
  currentJobId: null,
  eventSource: null,
  segments: [],
  activeVideoPath: "",
  activeSegIndex: null,
  recentSegIndex: null,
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
  liveBufferMode: "full",
  liveLookaheadSec: 0,
  liveActiveSegIndex: null,
  liveRecentSegIndex: null,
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
  liveEditRevision: 0,
  liveSegmentEditRevs: new Map(),
  liveSegmentAckedRevs: new Map(),
  liveSegmentFieldRevs: new Map(),
  liveSegmentAckedFieldRevs: new Map(),
  liveSavingFlightCount: 0,
  liveFlushQueued: false,
  liveQueuedSyncSidecars: false,
  liveQueuedInvalidateTts: false,
  liveFlushPromise: null,
  liveSaveDebounceTimer: null,
  liveSavingEdits: false,
  liveHasSavedState: false,
  liveSaveError: "",
  liveUndoStack: [],
  // 모델 저장소 / 용량 관리 상태
  modelsData: null,
  autoRouting: null,
  liveResolvedAsrPreset: "",
  liveResolvedAsrLabel: "",
  liveLangDetectDetail: "",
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
  liveChapterSource: "",
  liveChapterLang: "ko",
  liveChapterVariants: [],
  liveOfficialChapters: [],
  liveChapterVideoId: "",
  liveChapterRestored: false,
  liveChapterBusy: false,
  liveStoryboard: null,
  liveStoryboardToken: 0,
  liveStoryboardPollTimer: null,
  liveYoutubeSubtitleInfo: null,
  livePlaylist: [],
  livePlaylistIndex: -1,
  liveNextUpTimer: null,
  liveSubtitleOffsetSec: 0,
  liveMediaTitle: "",
  liveTranslatedMediaTitle: "",
  liveTranslatedMediaLang: "",
  liveEffectiveTargetLang: "",
  liveMediaMeta: null,
  liveAutoGlossaryText: "",
  liveAutoGlossaryHotwords: "",
  liveAutoGlossaryCount: 0,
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
});
const state = appStore.state;

const el = (id) => document.getElementById(id);
let liveSummaryCtrl = null;
let batchSummaryCtrl = null;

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
  if (total < 180) return _csTr("fmt.bufSec", "+{sec}초 확보", { sec: total });
  const totalMin = Math.round(total / 60);
  const hours = Math.floor(totalMin / 60);
  const mins = totalMin % 60;
  if (hours > 0 && mins > 0) return _csTr("fmt.bufHourMin", "+{hours}시간 {mins}분 확보", { hours, mins });
  if (hours > 0) return _csTr("fmt.bufHour", "+{hours}시간 확보", { hours });
  return _csTr("fmt.bufMin", "+{mins}분 확보", { mins });
}

function escapeHtml(text) {
  return String(text ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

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

function formatCompactViewCount(count) {
  const num = Number(count || 0);
  if (!Number.isFinite(num) || num <= 0) return "";
  const notation = _csTr("fmt.viewNotation", "east_asian");
  const dateLoc = typeof window !== "undefined" && window.SnapI18n?.getDateLocale ? window.SnapI18n.getDateLocale() : "ko-KR";
  if (notation === "western") {
    try {
      const formatted = new Intl.NumberFormat(dateLoc, { notation: "compact", maximumFractionDigits: 1 }).format(Math.round(num));
      return _csTr("fmt.viewCountCompact", "{val} views", { val: formatted });
    } catch {
      return _csTr("fmt.viewCountCompact", "{val} views", { val: Math.round(num).toLocaleString(dateLoc) });
    }
  }
  if (num >= 100000000) {
    const v = num / 100000000;
    return _csTr("fmt.viewHundredM", "{val}억회", { val: v >= 10 ? Math.round(v) : v.toFixed(1).replace(/\.0$/, "") });
  }
  if (num >= 10000) {
    const v = num / 10000;
    return _csTr("fmt.viewTenK", "{val}만회", { val: v >= 100 ? Math.round(v) : v.toFixed(1).replace(/\.0$/, "") });
  }
  return _csTr("fmt.viewPlain", "{val}회", { val: Math.round(num).toLocaleString(dateLoc) });
}

function formatUploadDateDot(rawDate) {
  const clean = String(rawDate || "").trim();
  if (!clean) return "";
  const digits = clean.replace(/[^0-9]/g, "");
  if (digits.length === 8) {
    return `${digits.slice(0, 4)}.${digits.slice(4, 6)}.${digits.slice(6, 8)}`;
  }
  return clean;
}

function isYouTubeUrl(raw) {
  const text = (raw || "").trim();
  if (!text) return false;
  return /^(?:https?:\/\/)?(?:(?:www|m|music)\.)?(?:youtube\.com\/(?:watch\?[^\s]*v=|shorts\/|live\/|embed\/|v\/)|youtu\.be\/)[A-Za-z0-9_-]{6,}/i.test(
    text
  );
}

function buildShareableMediaLink(rawPath, { includeTimestamp = false, currentTimeSec = 0 } = {}) {
  const clean = String(rawPath || "").trim();
  if (!clean) return "";
  if (!includeTimestamp || !isYouTubeUrl(clean)) return clean;

  const sec = Math.floor(Number(currentTimeSec || 0));
  if (!Number.isFinite(sec) || sec <= 0) return clean;

  try {
    const normalized = /^https?:\/\//i.test(clean) ? clean : `https://${clean}`;
    const parsed = new URL(normalized);
    parsed.searchParams.set("t", `${sec}s`);
    return parsed.toString();
  } catch {
    return clean;
  }
}

async function copyTextToClipboard(text) {
  const clean = String(text ?? "");
  if (!clean) return false;

  if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    try {
      await navigator.clipboard.writeText(clean);
      return true;
    } catch {
      // 브라우저 권한/비보안 컨텍스트 제한 시 폴백 진행
    }
  }

  if (typeof document !== "undefined" && document.createElement && document.body) {
    try {
      const ta = document.createElement("textarea");
      ta.value = clean;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.left = "-9999px";
      ta.style.top = "-9999px";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      ta.setSelectionRange(0, clean.length);
      const copied = typeof document.execCommand === "function" && document.execCommand("copy");
      ta.remove();
      if (copied) return true;
    } catch {
      // execCommand 폴백 실패 시 로컬 서버 클립보드 폴백 시도
    }
  }

  if (typeof fetch === "function") {
    try {
      const res = await fetch("/api/system/clipboard", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: clean }),
      });
      if (res.ok) {
        const data = await res.json();
        return Boolean(data?.ok);
      }
    } catch {
      // 무시
    }
  }

  return false;
}
