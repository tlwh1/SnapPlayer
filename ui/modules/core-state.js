// UI 전역 상태(Pub/Sub 스토어 백킹) · DOM 헬퍼 · 공용 포맷 유틸리티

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
  if (total < 180) return `+${total}초 확보`;
  const totalMin = Math.round(total / 60);
  const hours = Math.floor(totalMin / 60);
  const mins = totalMin % 60;
  if (hours > 0 && mins > 0) return `+${hours}시간 ${mins}분 확보`;
  if (hours > 0) return `+${hours}시간 확보`;
  return `+${mins}분 확보`;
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
