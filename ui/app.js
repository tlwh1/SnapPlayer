
function _tr(key, fallback, vars = null) {
  const fn = typeof window !== "undefined" ? window.SnapI18n?.t : null;
  if (typeof fn === "function") {
    const out = fn(key, vars);
    if (out && out !== key) return out;
  }
  if (vars && typeof vars === "object" && typeof fallback === "string") {
    let txt = fallback;
    for (const [k, v] of Object.entries(vars)) {
      txt = txt.replaceAll(`{${k}}`, String(v ?? ""));
    }
    return txt;
  }
  return fallback;
}

const PLAYER_WIDE_MODE_STORAGE_KEY = "substream.playerWideMode.v1";
const PLAYER_SPLIT_STORAGE_KEY = "snapplayer.transcriptWidthPercent.v1";
let systemCudaAvailable = null;
let systemFfmpegAvailable = null;
let youtubeClipboardPreview = null;

function bindPlayerSplitHandle() {
  const grid = el("playerGrid");
  const handle = el("playerSplitHandle");
  const transcript = el("playerTranscriptPanel");
  if (!grid || !handle || !transcript) return;

  let drag = null;
  let preferredPercent = null;
  let widthEdited = false;
  let desktopSplitReady = false;
  let desktopSplitWrite = Promise.resolve(true);
  try {
    const saved = Number(window.localStorage.getItem(PLAYER_SPLIT_STORAGE_KEY));
    if (saved > 0 && saved <= 100) preferredPercent = saved;
  } catch {
    // storage 비활성 환경 무시
  }

  function applyPreferredWidth() {
    if (preferredPercent === null) {
      grid.style.removeProperty("--transcript-width");
    } else {
      grid.style.setProperty("--transcript-width", `${preferredPercent}%`);
    }
  }

  function writeLocalWidth() {
    try {
      if (preferredPercent === null) {
        window.localStorage.removeItem(PLAYER_SPLIT_STORAGE_KEY);
      } else {
        window.localStorage.setItem(PLAYER_SPLIT_STORAGE_KEY, String(preferredPercent));
      }
    } catch {
      // storage 비활성 환경 무시
    }
  }

  function writeDesktopWidth() {
    const api = window.pywebview?.api;
    if (typeof api?.save_player_split !== "function") return;
    const percent = preferredPercent;
    desktopSplitWrite = desktopSplitWrite.then(() => api.save_player_split(percent)).catch(() => false);
  }

  function savePreferredWidth() {
    widthEdited = true;
    writeLocalWidth();
    writeDesktopWidth();
  }

  function restoreDesktopWidth() {
    const api = window.pywebview?.api;
    if (desktopSplitReady || typeof api?.get_player_split !== "function") return;
    desktopSplitReady = true;
    if (widthEdited) {
      writeDesktopWidth();
      return;
    }
    api.get_player_split().then((saved) => {
      if (widthEdited || drag?.moved) return;
      if (saved?.saved) {
        preferredPercent = saved.percent;
        applyPreferredWidth();
        writeLocalWidth();
        syncSplitAccessibility();
      } else if (preferredPercent !== null) {
        writeDesktopWidth();
      }
    }).catch(() => {});
  }

  function getSplitMetrics() {
    const width = grid.clientWidth;
    if (!width || !handle.offsetWidth) return null;
    const style = window.getComputedStyle(grid);
    return {
      width,
      min: (parseFloat(style.getPropertyValue("--transcript-min-width")) / width) * 100,
      max: parseFloat(style.getPropertyValue("--transcript-max-width")),
      current: (transcript.getBoundingClientRect().width / width) * 100,
    };
  }

  function updateSplitAccessibility({ min, max, current }) {
    const percent = Math.round(current);
    handle.setAttribute("aria-valuemin", String(Math.round(min)));
    handle.setAttribute("aria-valuemax", String(Math.round(max)));
    handle.setAttribute("aria-valuenow", String(percent));
    handle.setAttribute("aria-valuetext", `${percent}%`);
  }

  function syncSplitAccessibility() {
    const metrics = getSplitMetrics();
    if (metrics) updateSplitAccessibility(metrics);
  }

  function resetSplit() {
    preferredPercent = null;
    applyPreferredWidth();
    savePreferredWidth();
    syncSplitAccessibility();
  }

  function setPreferredWidth(percent, { min, max }) {
    preferredPercent = Math.min(max, Math.max(min, percent));
    applyPreferredWidth();
    updateSplitAccessibility({ min, max, current: preferredPercent });
  }

  handle.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || drag) return;
    const metrics = getSplitMetrics();
    if (!metrics) return;
    drag = { id: event.pointerId, x: event.clientX, metrics, moved: false };
    handle.setPointerCapture(event.pointerId);
    grid.classList.add("is-resizing-split");
    event.preventDefault();
  });

  handle.addEventListener("pointermove", (event) => {
    if (event.pointerId !== drag?.id) return;
    const delta = drag.x - event.clientX;
    if (!delta && !drag.moved) return;
    drag.moved = true;
    setPreferredWidth(drag.metrics.current + (delta / drag.metrics.width) * 100, drag.metrics);
  });

  function finishDrag(event) {
    if (event.pointerId !== drag?.id) return;
    if (drag.moved) savePreferredWidth();
    drag = null;
    grid.classList.remove("is-resizing-split");
  }

  handle.addEventListener("pointerup", finishDrag);
  handle.addEventListener("pointercancel", finishDrag);
  handle.addEventListener("lostpointercapture", finishDrag);
  handle.addEventListener("dblclick", resetSplit);
  handle.addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const metrics = getSplitMetrics();
    if (!metrics) return;
    const widths = {
      ArrowLeft: metrics.current + 2,
      ArrowRight: metrics.current - 2,
      Home: metrics.min,
      End: metrics.max,
    };
    if (event.key === "Enter") {
      resetSplit();
    } else if (Object.hasOwn(widths, event.key)) {
      setPreferredWidth(widths[event.key], metrics);
      savePreferredWidth();
    } else {
      return;
    }
    event.preventDefault();
    event.stopPropagation();
  });

  applyPreferredWidth();
  syncSplitAccessibility();
  window.addEventListener("pywebviewready", restoreDesktopWidth);
  restoreDesktopWidth();
  if (typeof ResizeObserver === "function") {
    const observer = new ResizeObserver(syncSplitAccessibility);
    observer.observe(grid);
    observer.observe(transcript);
  }
  return () => desktopSplitWrite;
}

const flushPlayerSplitSave = bindPlayerSplitHandle();

function canStackPlayerLayout({ width, height, frameInset, controlsHeight, rowGap }) {
  const maxStackWidth = 1120;
  const minTranscriptHeight = 220;
  const videoHeight = Math.ceil((width - frameInset) * 9 / 16);
  return width > frameInset && width <= maxStackWidth &&
    height >= videoHeight + controlsHeight + rowGap + minTranscriptHeight;
}

function syncResponsivePlayerLayout() {
  const grid = el("playerGrid");
  const videoWrap = el("liveDropZone");
  const player = videoWrap?.parentElement;
  if (!grid?.clientWidth || !player) return;

  const desktop = document.body.classList.contains("desktop-app");
  const width = grid.clientWidth;
  const height = desktop
    ? grid.clientHeight
    : window.innerHeight - grid.getBoundingClientRect().top - window.scrollY;
  const hudHeight = Number(el("livePlayerHud")?.offsetHeight || 0);
  // The lower controls can wrap independently of the video viewport.
  const shouldStack = (!desktop && width <= 720) || canStackPlayerLayout({
    width,
    height,
    frameInset: player.offsetWidth - videoWrap.offsetWidth,
    controlsHeight: (player.offsetHeight - videoWrap.offsetHeight) + hudHeight,
    rowGap: parseFloat(window.getComputedStyle(grid).rowGap) || 0,
  });
  if (shouldStack === grid.classList.contains("is-stacked")) return;
  grid.classList.toggle("is-stacked", shouldStack);
  syncVideoSubtitleScale();
}

function loadPlayerWideMode() {
  try {
    return window.localStorage.getItem(PLAYER_WIDE_MODE_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function computeVideoSubtitleScale(width, height, aspect = 16 / 9) {
  if (!(width > 0 && height > 0 && aspect > 0)) return 1;
  // Object-fit: contain. Letterboxing and the surrounding panels do not count.
  const imageHeight = Math.min(height, width / aspect);
  const ratio = Math.pow(imageHeight / 520, 0.55);
  return Math.min(1.65, Math.max(0.75, ratio));
}

function syncVideoSubtitleScale() {
  const overlay = el("liveSubtitleOverlay");
  const video = el("liveVideo");
  if (!overlay || !video) return;
  const { width, height } = video.getBoundingClientRect();
  if (!width || !height) return;
  const aspect = video.videoWidth > 0 && video.videoHeight > 0 ? video.videoWidth / video.videoHeight : 16 / 9;
  const scale = computeVideoSubtitleScale(width, height, aspect);
  overlay.style.setProperty("--video-sub-scale", scale.toFixed(3));
}

function syncAppShellWideClass() {
  const shell = el("appShell");
  if (!shell) return;
  shell.classList.toggle("is-wide-mode", Boolean(state.playerWideMode) && state.mode !== "batch");
}

function setPlayerWideMode(enabled, { persist = true, focusScroll = true } = {}) {
  const isWide = Boolean(enabled);
  const panelToggle = el("playerTranscriptToggleBtn");
  state.playerWideMode = isWide;

  if (isWide && document.activeElement?.closest?.("#playerTranscriptPanel")) {
    panelToggle?.focus({ preventScroll: true });
  }

  const grid = el("playerGrid");
  if (grid) grid.classList.toggle("is-wide-mode", isWide);
  syncAppShellWideClass();

  if (panelToggle) {
    panelToggle.setAttribute("aria-expanded", String(!isWide));
    panelToggle.title = isWide
      ? _tr("hud.transcriptToggle.openTitle", "자막 패널 열기 (단축키 T)")
      : _tr("hud.transcriptToggle.title", "자막 패널 닫기 (단축키 T)");
  }

  window.requestAnimationFrame(() => {
    syncVideoSubtitleScale();
    liveOverlayCtrl?.syncSizeUi?.();
  });
  appStore?.emit?.("layout", { wideMode: isWide });

  if (persist) {
    try {
      window.localStorage.setItem(PLAYER_WIDE_MODE_STORAGE_KEY, isWide ? "1" : "0");
    } catch {
      // storage 비활성 환경 무시
    }
  }

  if (!isWide && focusScroll && isLiveAutoScrollReady()) {
    const focusSegIdx = state.liveActiveSegIndex ?? state.liveRecentSegIndex;
    if (focusSegIdx !== null) {
      window.requestAnimationFrame(() => {
        const wrap = el("liveTranscriptWrap");
        const curr = wrap?.querySelector(`.transcript-card[data-index="${focusSegIdx}"]`);
        if (wrap && curr) scrollLiveCardToCenter(wrap, curr);
      });
    }
  }
}

window.addEventListener("resize", () => {
  syncResponsivePlayerLayout();
  syncVideoSubtitleScale();
});

if (typeof appStore !== "undefined" && appStore) {
  appStore.subscribe("layout", () => {
    window.requestAnimationFrame(() => {
      syncVideoSubtitleScale();
    });
  });
  appStore.subscribe("segments", () => {
    syncPlayerExportButtons({ disabled: state.liveSegments.length === 0 });
    liveOverlayCtrl?.sync?.();
  });
}
const subtitleScaleVideo = el("liveVideo");
subtitleScaleVideo?.addEventListener("resize", syncVideoSubtitleScale);
if (subtitleScaleVideo && typeof ResizeObserver === "function") {
  new ResizeObserver(syncVideoSubtitleScale).observe(subtitleScaleVideo);
}

function togglePlayerWideMode() {
  setPlayerWideMode(!state.playerWideMode, { persist: true, focusScroll: true });
}

const FULLSCREEN_TRANSCRIPT_WIDTH_STORAGE_KEY = "substream.fullscreenTranscriptWidth.v1";

function getFullscreenTranscriptBounds() {
  const vw = Math.max(window.innerWidth || 0, 640);
  const minW = 280;
  const maxW = Math.max(320, Math.min(640, Math.round(vw * 0.52)));
  return { minW, maxW };
}

function clampFullscreenTranscriptWidth(widthPx) {
  const { minW, maxW } = getFullscreenTranscriptBounds();
  const parsed = Math.round(Number(widthPx));
  if (!Number.isFinite(parsed) || parsed <= 0) return null;
  return Math.max(minW, Math.min(maxW, parsed));
}

function loadSavedFullscreenTranscriptWidth() {
  try {
    return clampFullscreenTranscriptWidth(window.localStorage.getItem(FULLSCREEN_TRANSCRIPT_WIDTH_STORAGE_KEY));
  } catch {
    return null;
  }
}

function applySavedFullscreenTranscriptWidth(stage) {
  if (!stage) return;
  const saved = loadSavedFullscreenTranscriptWidth();
  if (saved) {
    stage.style.setProperty("--fullscreen-transcript-width", `${saved}px`);
  } else {
    stage.style.removeProperty("--fullscreen-transcript-width");
  }
}

const FULLSCREEN_TRANSCRIPT_RIGHT_HOTZONE_PX = 36;
const FULLSCREEN_TRANSCRIPT_WALL_BEZEL_PX = 12;
const FULLSCREEN_TRANSCRIPT_INITIAL_HOLD_MS = 1800;
const FULLSCREEN_TRANSCRIPT_LEAVE_DELAY_MS = 280;
let fsTranscriptHideTimer = null;
let isHoveringFsTranscriptDock = false;

function isFullscreenTranscriptTextFocus(dock) {
  const active = document.activeElement;
  if (!active || !dock?.contains?.(active)) return false;
  const tag = String(active.tagName || "").toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select" || Boolean(active.isContentEditable);
}

function isFullscreenTranscriptDockLocked() {
  const stage = el("liveVideoStage");
  const dock = el("fullscreenTranscriptDock");
  if (!stage || !dock || dock.hidden || !stage.classList.contains("has-fullscreen-transcript")) return false;
  if (isHoveringFsTranscriptDock || stage.classList.contains("is-resizing-fs-transcript")) return true;
  if (isFullscreenTranscriptTextFocus(dock)) return true;
  for (const id of ["dictPopover", "correctionHoverPopover", "lexiconModal"]) {
    const node = el(id);
    if (node && !node.classList.contains("hidden")) return true;
  }
  return false;
}

function clearFullscreenTranscriptHideTimer() {
  if (fsTranscriptHideTimer) {
    clearTimeout(fsTranscriptHideTimer);
    fsTranscriptHideTimer = null;
  }
}

function scheduleFullscreenTranscriptHide(delayMs = FULLSCREEN_TRANSCRIPT_LEAVE_DELAY_MS) {
  const stage = el("liveVideoStage");
  if (!stage) return;
  clearFullscreenTranscriptHideTimer();
  if (!stage.classList.contains("has-fullscreen-transcript") || isFullscreenTranscriptDockLocked()) return;
  fsTranscriptHideTimer = setTimeout(() => {
    fsTranscriptHideTimer = null;
    const curStage = el("liveVideoStage");
    if (!curStage || !curStage.classList.contains("has-fullscreen-transcript")) return;
    if (isFullscreenTranscriptDockLocked()) {
      scheduleFullscreenTranscriptHide(FULLSCREEN_TRANSCRIPT_LEAVE_DELAY_MS);
      return;
    }
    curStage.classList.remove("is-fs-transcript-visible");
  }, Math.max(0, Number(delayMs) || 0));
}

function hideFullscreenTranscriptImmediate() {
  const stage = el("liveVideoStage");
  if (!stage || stage.classList.contains("is-resizing-fs-transcript")) return;
  isHoveringFsTranscriptDock = false;
  clearFullscreenTranscriptHideTimer();
  stage.classList.remove("is-fs-transcript-visible");
}

function wakeFullscreenTranscript(autoHideDelayMs = 0) {
  const stage = el("liveVideoStage");
  const dock = el("fullscreenTranscriptDock");
  if (!stage || !dock || dock.hidden || !stage.classList.contains("has-fullscreen-transcript")) return;
  clearFullscreenTranscriptHideTimer();
  // 풀화면에서는 우측 세로 사이드바와 하단 HUD 컨트롤러가 동시에 겹쳐 보이지 않도록 HUD를 먼저 숨긴다
  window.__hideCustomPlayerHudImmediate?.();
  stage.classList.add("is-fs-transcript-visible");
  if (autoHideDelayMs > 0 && !isFullscreenTranscriptDockLocked()) {
    scheduleFullscreenTranscriptHide(autoHideDelayMs);
  }
}

function isHudClaimingFullscreenBottomBar(stage, event) {
  if (!stage || stage.classList.contains("is-hud-hidden") || stage.classList.contains("is-fs-transcript-visible")) {
    return false;
  }
  const hud = el("livePlayerHud");
  if (!hud) return false;
  if (hud.contains?.(event?.target)) return true;
  if (el("liveChapterMenu") && !el("liveChapterMenu").classList.contains("hidden")) return true;
  for (const id of ["liveHudCaptionPopover", "liveHudTtsPopover", "liveHudSpeedPopover", "liveTtsMixerPopover"]) {
    const p = el(id);
    if (p && !p.classList.contains("hidden")) return true;
  }
  const stageRect = typeof stage.getBoundingClientRect === "function" ? stage.getBoundingClientRect() : null;
  const stageHeight = stageRect && stageRect.height > 0 ? stageRect.height : Math.max(window.innerHeight || 0, 0);
  const stageBottom = stageRect && stageRect.height > 0 ? stageRect.bottom : stageHeight;
  const hudRect = typeof hud.getBoundingClientRect === "function" ? hud.getBoundingClientRect() : null;
  const hudTop =
    hudRect && hudRect.height > 0 && stageHeight > 0 && hudRect.height < stageHeight * 0.5
      ? hudRect.top
      : stageBottom - 104;
  const clientY = Number(event?.clientY);
  return Number.isFinite(clientY) && stageBottom > 0 && clientY >= hudTop - 4;
}

function isFullscreenTranscriptOwningPoint(stage, event) {
  const dock = el("fullscreenTranscriptDock");
  if (!stage || !dock || dock.hidden || !stage.classList.contains("has-fullscreen-transcript")) return false;
  if (stage.classList.contains("is-resizing-fs-transcript")) return true;
  const stageRect = typeof stage.getBoundingClientRect === "function" ? stage.getBoundingClientRect() : null;
  const stageRight = stageRect && stageRect.width > 0 ? stageRect.right : Math.max(window.innerWidth || 0, 0);
  const clientX = Number(event?.clientX);
  const rightDist = Number.isFinite(clientX) && stageRight > 0 ? stageRight - clientX : Infinity;
  const inRightHotzone = rightDist <= FULLSCREEN_TRANSCRIPT_RIGHT_HOTZONE_PX;
  const inRightWallBezel = rightDist <= FULLSCREEN_TRANSCRIPT_WALL_BEZEL_PX;
  const dockRect = typeof dock.getBoundingClientRect === "function" ? dock.getBoundingClientRect() : null;
  const isVisible = stage.classList.contains("is-fs-transcript-visible");
  const inAuxiliary = Boolean(
    event?.target &&
      (dock.contains?.(event.target) ||
        el("dictPopover")?.contains?.(event.target) ||
        el("correctionHoverPopover")?.contains?.(event.target) ||
        el("lexiconModal")?.contains?.(event.target))
  );
  const inVisibleDock =
    isVisible &&
    (inAuxiliary ||
      (Number.isFinite(clientX) && dockRect && dockRect.width > 0 && clientX >= dockRect.left - 8 && clientX <= dockRect.right));
  if (isVisible) {
    return inVisibleDock || inRightHotzone;
  }
  return inRightHotzone && (inRightWallBezel || !isHudClaimingFullscreenBottomBar(stage, event));
}

window.__wakeFullscreenTranscript = wakeFullscreenTranscript;
window.__scheduleFullscreenTranscriptHide = scheduleFullscreenTranscriptHide;
window.__hideFullscreenTranscriptImmediate = hideFullscreenTranscriptImmediate;
window.__isFullscreenTranscriptDockLocked = isFullscreenTranscriptDockLocked;

function bindFullscreenTranscriptAutoHide() {
  const stage = el("liveVideoStage");
  const dock = el("fullscreenTranscriptDock");
  if (!stage || !dock || stage.dataset.fsTranscriptAutoHideBound === "1") return;
  stage.dataset.fsTranscriptAutoHideBound = "1";

  const isStageFullscreenActive = () =>
    Boolean(
      document.fullscreenElement === stage ||
        document.webkitFullscreenElement === stage ||
        stage.classList.contains("is-pseudo-fullscreen") ||
        stage.classList.contains("is-stage-fullscreen")
    );

  const isAuxiliaryOverlayTarget = (node) =>
    Boolean(
      node &&
        (dock.contains?.(node) ||
          el("dictPopover")?.contains?.(node) ||
          el("correctionHoverPopover")?.contains?.(node) ||
          el("lexiconModal")?.contains?.(node))
    );

  dock.addEventListener("mouseenter", () => {
    isHoveringFsTranscriptDock = true;
    wakeFullscreenTranscript(0);
  });

  dock.addEventListener("mouseleave", (event) => {
    if (isAuxiliaryOverlayTarget(event?.relatedTarget)) return;
    isHoveringFsTranscriptDock = false;
    if (!isFullscreenTranscriptDockLocked()) {
      hideFullscreenTranscriptImmediate();
    }
  });

  dock.addEventListener("focusin", () => {
    if (stage.classList.contains("has-fullscreen-transcript")) {
      wakeFullscreenTranscript(0);
    }
  });

  dock.addEventListener("focusout", () => {
    setTimeout(() => {
      if (!isHoveringFsTranscriptDock && !isFullscreenTranscriptDockLocked()) {
        scheduleFullscreenTranscriptHide(FULLSCREEN_TRANSCRIPT_LEAVE_DELAY_MS);
      }
    }, 0);
  });

  stage.addEventListener("mousemove", (event) => {
    if (!isStageFullscreenActive() || !stage.classList.contains("has-fullscreen-transcript") || dock.hidden) {
      return;
    }
    const stageRect = typeof stage.getBoundingClientRect === "function" ? stage.getBoundingClientRect() : null;
    const stageRight = stageRect && stageRect.width > 0 ? stageRect.right : Math.max(window.innerWidth || 0, 0);
    const clientX = Number(event?.clientX);
    const rightDist = Number.isFinite(clientX) && stageRight > 0 ? stageRight - clientX : Infinity;
    const inRightHotzone = rightDist <= FULLSCREEN_TRANSCRIPT_RIGHT_HOTZONE_PX;
    const inRightWallBezel = rightDist <= FULLSCREEN_TRANSCRIPT_WALL_BEZEL_PX;
    const dockRect = typeof dock.getBoundingClientRect === "function" ? dock.getBoundingClientRect() : null;
    const isVisible = stage.classList.contains("is-fs-transcript-visible");
    const inVisibleDock =
      isVisible &&
      (isAuxiliaryOverlayTarget(event?.target) ||
        (Number.isFinite(clientX) && dockRect && dockRect.width > 0 && clientX >= dockRect.left - 8 && clientX <= dockRect.right));

    if (!isVisible && !inRightWallBezel && isHudClaimingFullscreenBottomBar(stage, event)) {
      return;
    }

    if (inRightHotzone || inVisibleDock) {
      if (isHoveringFsTranscriptDock || inVisibleDock) {
        wakeFullscreenTranscript(0);
      } else {
        wakeFullscreenTranscript(FULLSCREEN_TRANSCRIPT_INITIAL_HOLD_MS);
      }
    } else if (isVisible && !isFullscreenTranscriptDockLocked()) {
      // 우측 벽·사이드바 영역을 벗어나면 지연 없이 즉시 사이드바를 접는다
      isHoveringFsTranscriptDock = false;
      hideFullscreenTranscriptImmediate();
    }
  });

  stage.addEventListener("mouseleave", () => {
    isHoveringFsTranscriptDock = false;
    if (stage.classList.contains("is-fs-transcript-visible") && !isFullscreenTranscriptDockLocked()) {
      hideFullscreenTranscriptImmediate();
    }
  });
}

function bindFullscreenTranscriptResize() {
  const stage = el("liveVideoStage");
  const dock = el("fullscreenTranscriptDock");
  const handle = el("fullscreenTranscriptResizeHandle");
  if (!stage || !dock || !handle || handle.dataset.resizeBound === "1") return;
  handle.dataset.resizeBound = "1";

  let dragState = null;

  const commitWidth = (nextPx) => {
    const clamped = clampFullscreenTranscriptWidth(nextPx);
    if (!clamped) return;
    stage.style.setProperty("--fullscreen-transcript-width", `${clamped}px`);
    try {
      window.localStorage.setItem(FULLSCREEN_TRANSCRIPT_WIDTH_STORAGE_KEY, String(clamped));
    } catch {
      // ignore storage failure
    }
    window.__repositionOpenHudPopovers?.();
  };

  const resetWidth = () => {
    stage.style.removeProperty("--fullscreen-transcript-width");
    try {
      window.localStorage.removeItem(FULLSCREEN_TRANSCRIPT_WIDTH_STORAGE_KEY);
    } catch {
      // ignore storage failure
    }
    window.__repositionOpenHudPopovers?.();
  };

  handle.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || dock.hidden) return;
    event.preventDefault();
    event.stopPropagation();
    const curRect = dock.getBoundingClientRect();
    dragState = {
      pointerId: event.pointerId,
      startX: Number(event.clientX || 0),
      startWidth: curRect?.width || loadSavedFullscreenTranscriptWidth() || 360,
    };
    stage.classList.add("is-resizing-fs-transcript");
    wakeFullscreenTranscript(0);
    handle.setPointerCapture?.(event.pointerId);
  });

  handle.addEventListener("pointermove", (event) => {
    if (!dragState || event.pointerId !== dragState.pointerId) return;
    const dx = dragState.startX - Number(event.clientX || 0);
    commitWidth(dragState.startWidth + dx);
  });

  const finishDrag = (event) => {
    if (!dragState || (event.pointerId !== undefined && event.pointerId !== dragState.pointerId)) return;
    if (handle.hasPointerCapture?.(dragState.pointerId)) {
      handle.releasePointerCapture(dragState.pointerId);
    }
    dragState = null;
    stage.classList.remove("is-resizing-fs-transcript");
    window.__repositionOpenHudPopovers?.();
    if (!isHoveringFsTranscriptDock) {
      scheduleFullscreenTranscriptHide(FULLSCREEN_TRANSCRIPT_LEAVE_DELAY_MS);
    }
  };

  handle.addEventListener("pointerup", finishDrag);
  handle.addEventListener("pointercancel", finishDrag);
  handle.addEventListener("lostpointercapture", finishDrag);
  handle.addEventListener("dblclick", (event) => {
    event.preventDefault();
    event.stopPropagation();
    resetWidth();
  });
  handle.addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const curW = dock.getBoundingClientRect?.().width || loadSavedFullscreenTranscriptWidth() || 360;
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      commitWidth(curW + 24);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      commitWidth(curW - 24);
    } else if (event.key === "Enter") {
      event.preventDefault();
      resetWidth();
    }
  });
}

bindFullscreenTranscriptAutoHide();
bindFullscreenTranscriptResize();

function setFullscreenTranscriptOpen(open) {
  const stage = el("liveVideoStage");
  const dock = el("fullscreenTranscriptDock");
  const panel = el("playerTranscriptPanel");
  const grid = el("playerGrid");
  const toggle = el("fullscreenTranscriptToggleBtn");
  if (!stage || !dock || !panel || !grid || !toggle || (panel.parentElement === dock) === open) return;
  if (open && !stage.classList.contains("is-stage-fullscreen") && !stage.classList.contains("is-pseudo-fullscreen")) return;

  const hadPanelFocus = panel.contains(document.activeElement);
  const scrollPositions = ["liveTranscriptWrap", "liveSummaryWrap"].map((id) => {
    const scroller = el(id);
    return [scroller, scroller?.scrollTop ?? 0];
  });
  hideCorrectionHoverPopover();
  closeDictPopover();
  const target = open ? dock : grid;
  target.appendChild(panel);
  for (const id of ["dictPopover", "correctionHoverPopover", "lexiconModal"]) {
    const popover = el(id);
    if (popover) (open ? stage : document.body).appendChild(popover);
  }
  if (open) {
    applySavedFullscreenTranscriptWidth(stage);
    bindFullscreenTranscriptAutoHide();
    bindFullscreenTranscriptResize();
  }
  dock.hidden = !open;
  stage.classList.toggle("has-fullscreen-transcript", open);
  if (open) {
    if (document.activeElement === toggle) {
      toggle.blur?.();
    }
    // 사이드바를 켜는 즉시 사용자에게 패널이 열린 상태를 보여주고, 진입하지 않으면 자연스럽게 숨긴다
    wakeFullscreenTranscript(FULLSCREEN_TRANSCRIPT_INITIAL_HOLD_MS);
  } else {
    isHoveringFsTranscriptDock = false;
    clearFullscreenTranscriptHideTimer();
    stage.classList.remove("is-fs-transcript-visible", "is-resizing-fs-transcript");
  }
  toggle.setAttribute("aria-expanded", String(open));
  toggle.title = open
    ? _tr("hud.fsSidebarCloseTitle", "자막 사이드바 끄기 · 우측 끝 호버 시 표시 (단축키 T)")
    : _tr("hud.fsSidebarOpenTitle", "자막 사이드바 켜기 (단축키 T)");
  for (const [scroller, scrollTop] of scrollPositions) {
    if (scroller) scroller.scrollTop = scrollTop;
  }
  window.__repositionOpenHudPopovers?.();
  if (!open && hadPanelFocus) {
    const focusTarget = stage.classList.contains("is-stage-fullscreen") ? toggle : el("playerTranscriptToggleBtn");
    focusTarget?.focus({ preventScroll: true });
  }
}

function toggleFullscreenTranscript() {
  const willOpen = Boolean(el("fullscreenTranscriptDock")?.hidden);
  setFullscreenTranscriptOpen(willOpen);
  if (!willOpen) {
    window.__wakeCustomPlayerHud?.();
  }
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


function formatLiveStatusLabel(rawStatus) {
  const key = String(rawStatus || "").trim().toLowerCase();
  const map = {
    idle: _tr("status.idle", "대기 중"),
    loading: _tr("status.loading", "준비 중"),
    streaming: _tr("status.streaming", "스트리밍"),
    seeking: _tr("status.seeking", "구간 이동"),
    paused_lookahead: _tr("status.paused_lookahead", "버퍼 완료"),
    completed: _tr("status.completed", "자막 완성"),
    stopped: _tr("status.stopped", "중단됨"),
    cancelled: _tr("status.cancelled", "중단됨"),
    failed: _tr("status.failed", "오류"),
  };
  return map[key] || rawStatus || _tr("status.idle", "대기 중");
}

let _titleTranslateToken = 0;

function cleanHeaderMediaTitle(rawTitle, videoPath) {
  let clean = String(rawTitle || "").trim();
  const pathStr = String(videoPath || "").trim();
  if (!clean && pathStr && !isYouTubeUrl(pathStr)) {
    clean = pathStr.split(/[\\/]/).pop() || "";
  }
  if (!clean) return "";
  if (!isYouTubeUrl(pathStr)) {
    clean = clean.replace(/\.(?:mp4|mkv|webm|mov|avi|m4v|ts|flv|wmv|mp3|m4a|wav)$/i, "");
    if (!/\s/.test(clean) && /[_.]/.test(clean)) {
      clean = clean.replace(/[_]+/g, " ").replace(/\.(?=[A-Za-z가-힣])/g, " ");
    }
  }
  return clean.replace(/\s+/g, " ").trim();
}

function resolveLiveHeaderOutputLang() {
  if (state.liveEffectiveTargetLang) {
    return String(state.liveEffectiveTargetLang).split("-")[0].trim().toLowerCase() || "ko";
  }
  const srcHint = state.liveDetectedLanguage || el("playerSourceLang")?.value || "auto";
  const resolved = resolvePlayerTargetLangForSource(srcHint);
  return String(resolved || "ko").split("-")[0].trim().toLowerCase() || "ko";
}

function needsMediaTitleTranslationClient(title, targetLang) {
  const clean = String(title || "").trim();
  if (!clean) return false;
  const tgt = String(targetLang || "ko").split("-")[0].trim().toLowerCase() || "ko";
  if (tgt === "ko") {
    if (/[가-힣]/.test(clean)) return false;
    return /[A-Za-z\u3040-\u30ff\u4e00-\u9fff]{2,}/.test(clean) && !/^[A-Za-z0-9_-]{1,14}$/.test(clean);
  }
  if (tgt === "ja") {
    return !/[\u3040-\u30ff]/.test(clean) && /[A-Za-z가-힣]{2,}/.test(clean);
  }
  if (tgt === "zh") {
    return !/[\u4e00-\u9fff]/.test(clean) && /[A-Za-z가-힣\u3040-\u30ff]{2,}/.test(clean);
  }
  return /[가-힣\u3040-\u30ff\u4e00-\u9fff]/.test(clean);
}

function sanitizeExternalHttpUrl(rawUrl) {
  const s = String(rawUrl || "").trim();
  if (!/^https?:\/\//i.test(s)) return "";
  return s;
}

function resolveYoutubeChannelHref(meta, uploaderName) {
  const direct = sanitizeExternalHttpUrl(meta?.channel_url || meta?.uploader_url);
  if (direct) return direct;
  const cleanName = String(uploaderName || "").trim();
  if (!cleanName) return "";
  return `https://www.youtube.com/results?search_query=${encodeURIComponent(cleanName)}`;
}

function getChannelAvatarGradient(name) {
  const palette = [
    ["#0284c7", "#1e3a8a"],
    ["#7c3aed", "#312e81"],
    ["#059669", "#064e3b"],
    ["#db2777", "#831843"],
    ["#d97706", "#78350f"],
    ["#2563eb", "#1e1b4b"],
  ];
  const str = String(name || "");
  let hash = 0;
  for (let i = 0; i < str.length; i += 1) {
    hash = (hash * 31 + str.charCodeAt(i)) >>> 0;
  }
  const [c1, c2] = palette[hash % palette.length];
  return `linear-gradient(135deg, ${c1}, ${c2})`;
}

const pendingChannelAvatarLookups = new Set();

async function resolveChannelAvatarAsync(videoPath, mediaMeta) {
  const cleanPath = String(videoPath || "").trim();
  if (!cleanPath || !isYouTubeUrl(cleanPath)) return;
  const meta = mediaMeta && typeof mediaMeta === "object" ? mediaMeta : state.liveMediaMeta;
  if (!meta || typeof meta !== "object") return;
  if (sanitizeExternalHttpUrl(meta.channel_avatar || meta.uploader_avatar)) return;

  const channelUrl = sanitizeExternalHttpUrl(meta.channel_url || meta.uploader_url);
  const videoId = String(meta.video_id || "").trim();
  if (!channelUrl && !videoId) return;

  const lookupKey = `${channelUrl || videoId}`;
  if (pendingChannelAvatarLookups.has(lookupKey)) return;
  pendingChannelAvatarLookups.add(lookupKey);
  try {
    const params = new URLSearchParams();
    if (channelUrl) params.set("channel_url", channelUrl);
    if (videoId) params.set("video_id", videoId);
    params.set("url", cleanPath);
    const res = await fetch(`/api/media/youtube/channel-avatar?${params.toString()}`);
    if (!res.ok) return;
    const data = await res.json();
    const avatarUrl = sanitizeExternalHttpUrl(data?.channel_avatar);
    if (!avatarUrl || state.liveVideoPath !== cleanPath) return;
    state.liveMediaMeta = { ...(state.liveMediaMeta || {}), channel_avatar: avatarUrl };
    syncLiveMediaMetaBar();
  } catch {
    // 아바타 조회 실패 시 이니셜 뱃지 폴백 유지
  } finally {
    pendingChannelAvatarLookups.delete(lookupKey);
  }
}

function syncLiveHeaderTitle() {
  const titleEl = el("liveHeaderTitle");
  const progressWrap = el("liveWorkProgressWrap");
  const path = String(state.liveVideoPath || "").trim();
  const rawTitle = path ? cleanHeaderMediaTitle(state.liveMediaTitle, path) : "";
  const tgtLang = resolveLiveHeaderOutputLang();
  const translated =
    state.liveTranslatedMediaLang === tgtLang ? String(state.liveTranslatedMediaTitle || "").trim() : "";
  const displayTitle = path ? translated || rawTitle : "";
  const meta = state.liveMediaMeta && typeof state.liveMediaMeta === "object" ? state.liveMediaMeta : {};
  const ytHref = path && isYouTubeUrl(path)
    ? sanitizeExternalHttpUrl(meta.webpage_url || path)
    : "";

  if (titleEl) {
    if (titleEl.textContent !== displayTitle) {
      titleEl.textContent = displayTitle;
    }
    const baseTip =
      translated && rawTitle && translated !== rawTitle
        ? _tr("player.headerTitleWithOrig", "{title}\n원제: {raw}", { title: translated, raw: rawTitle })
        : displayTitle;
    const nextTip = ytHref && baseTip
      ? _tr("player.headerTitleOpenYt", "{tip}\n클릭 시 새 탭에서 YouTube 영상 열기 ↗", { tip: baseTip })
      : baseTip;
    if (titleEl.title !== nextTip) {
      titleEl.title = nextTip;
    }
    titleEl.classList.toggle("is-link", Boolean(ytHref && displayTitle));
    if (ytHref && displayTitle) {
      if (typeof titleEl.setAttribute === "function") {
        titleEl.setAttribute("href", ytHref);
      } else {
        titleEl.href = ytHref;
      }
    } else if (typeof titleEl.removeAttribute === "function") {
      titleEl.removeAttribute("href");
    } else {
      titleEl.href = "";
    }
  }
  if (progressWrap) {
    progressWrap.classList.toggle("has-header-title", Boolean(path && displayTitle));
  }
}

async function translateLiveMediaTitleAsync(opts = {}) {
  const path = String(state.liveVideoPath || "").trim();
  const rawTitle = cleanHeaderMediaTitle(state.liveMediaTitle, path);
  const tgtLang = String(opts.targetLang || resolveLiveHeaderOutputLang() || "ko")
    .split("-")[0]
    .trim()
    .toLowerCase();
  syncLiveHeaderTitle();
  if (!path || !rawTitle || typeof fetch !== "function") return;
  if (!opts.forceRefresh && state.liveTranslatedMediaTitle && state.liveTranslatedMediaLang === tgtLang) {
    return;
  }
  if (!opts.forceRefresh && !needsMediaTitleTranslationClient(rawTitle, tgtLang)) {
    return;
  }

  const token = ++_titleTranslateToken;
  try {
    const translator = el("playerTranslatorBackend")?.value || "llm_local";
    const translatorModel =
      translator === "openai_compat"
        ? el("playerRemoteLlmModel")?.value.trim() || ""
        : el("playerLocalLlmModel")?.value || state.localLlmModel || "";
    const res = await fetch("/api/media/title/translate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title: rawTitle,
        source_lang: state.liveDetectedLanguage || el("playerSourceLang")?.value || "auto",
        target_lang: tgtLang,
        korean_target_lang: getEffectiveKoreanTargetLang(),
        translator_backend: translator,
        translator_model: translatorModel,
        llm_base_url: el("playerLlmBaseUrl")?.value.trim() || "",
        force_refresh: Boolean(opts.forceRefresh),
      }),
    });
    if (!res || !res.ok || token !== _titleTranslateToken) return;
    const data = await res.json();
    if (!data || token !== _titleTranslateToken) return;
    const trTitle = String(data.translated_title || "").trim();
    if (trTitle && state.liveVideoPath === path) {
      state.liveTranslatedMediaTitle = trTitle;
      state.liveTranslatedMediaLang = tgtLang;
      syncLiveHeaderTitle();
    }
  } catch {
    // 제목 번역 실패 시 원제 표시 유지
  }
}

function fitLiveMediaMetaItems() {
  const barEl = el("liveMediaMetaBar");
  const textEl = el("liveMediaMetaText");
  if (!barEl || !textEl) return;
  const hostEl = barEl.parentElement;
  const available = Number(hostEl?.clientWidth || 0);
  const fits = () => barEl.scrollWidth <= available + 1 && textEl.scrollWidth <= textEl.clientWidth + 1;

  if (barEl.classList.contains("is-empty")) {
    const fullEmpty = _tr("status.metaEmptyFull", "영상 정보 대기 중");
    const shortEmpty = _tr("status.idle", "대기 중");
    if (
      textEl.dataset?.emptyBase === "1" ||
      textEl.textContent === fullEmpty ||
      textEl.textContent === shortEmpty ||
      textEl.textContent === "영상 정보 대기 중" ||
      textEl.textContent === "대기 중"
    ) {
      textEl.textContent = fullEmpty;
      if (available > 0 && !fits()) {
        textEl.textContent = shortEmpty;
      }
      if (textEl.dataset) textEl.dataset.emptyBase = "1";
    }
    return;
  }

  textEl.removeAttribute?.("data-meta-hidden");
  const items = typeof textEl.querySelectorAll === "function" ? Array.from(textEl.querySelectorAll(".meta-item")) : [];
  const seps = typeof textEl.querySelectorAll === "function" ? Array.from(textEl.querySelectorAll(".meta-sep")) : [];
  if (!items.length) return;

  for (const item of items) {
    item.removeAttribute?.("data-meta-hidden");
    if (item.dataset?.fullText) {
      item.textContent = item.dataset.fullText;
    }
  }
  for (const sep of seps) {
    sep.removeAttribute?.("data-meta-hidden");
  }

  const syncSeparators = () => {
    const children = Array.from(textEl.children || []);
    let sawVisibleItem = false;
    let pendingSeparator = null;
    for (const child of children) {
      const hidden = child.getAttribute?.("data-meta-hidden") === "1";
      if (child.classList?.contains("meta-sep")) {
        child.setAttribute("data-meta-hidden", "1");
        if (sawVisibleItem) pendingSeparator = child;
      } else if (!hidden) {
        pendingSeparator?.removeAttribute("data-meta-hidden");
        pendingSeparator = null;
        sawVisibleItem = true;
      }
    }
  };

  syncSeparators();
  if (available <= 0 || fits()) return;

  // Keep the channel or local resolution readable before removing the primary item.
  for (const kind of ["quality", "date", "ext", "views"]) {
    const item = textEl.querySelector(`[data-meta-kind="${kind}"]`);
    if (!item) continue;
    if (item.dataset.compactText) {
      item.textContent = item.dataset.compactText;
      if (fits()) return;
    }
    item.setAttribute("data-meta-hidden", "1");
    syncSeparators();
    if (fits()) return;
  }

  if (barEl.classList.contains("has-channel-avatar")) {
    textEl.setAttribute?.("data-meta-hidden", "1");
  }
}

let _liveMediaMetaResizeObserver = null;

function ensureLiveMediaMetaResizeObserver() {
  if (_liveMediaMetaResizeObserver || typeof ResizeObserver !== "function") return;
  const barEl = el("liveMediaMetaBar");
  const rowEl = barEl?.closest?.(".preview-row-single") || barEl?.parentElement;
  if (!rowEl) return;
  _liveMediaMetaResizeObserver = new ResizeObserver(() => {
    fitLiveMediaMetaItems();
  });
  _liveMediaMetaResizeObserver.observe(rowEl);
  if (barEl.parentElement && barEl.parentElement !== rowEl) {
    _liveMediaMetaResizeObserver.observe(barEl.parentElement);
  }
}

function syncLiveMediaMetaBar() {
  const barEl = el("liveMediaMetaBar");
  const textEl = el("liveMediaMetaText");
  const avatarEl = el("liveMediaMetaAvatar");
  if (!barEl || !textEl) return;
  ensureLiveMediaMetaResizeObserver();

  const resetAvatar = () => {
    barEl.classList.remove("has-channel-avatar");
    if (avatarEl) {
      avatarEl.classList.add("hidden");
      avatarEl.classList.remove("is-link");
      avatarEl.setAttribute("aria-hidden", "true");
      avatarEl.removeAttribute?.("href");
      avatarEl.removeAttribute?.("title");
      avatarEl.dataset.avatarKey = "";
      avatarEl.innerHTML = "";
    }
  };

  const path = String(state.liveVideoPath || "").trim();
  if (!path) {
    barEl.classList.add("is-empty");
    resetAvatar();
    barEl.title = _tr("status.metaEmptyTitle", "영상을 열면 채널·조회수·업로드일·해상도 정보가 표시됩니다.");
    textEl.removeAttribute?.("data-meta-hidden");
    textEl.textContent = _tr("status.metaEmptyFull", "영상 정보 대기 중");
    if (textEl.dataset) textEl.dataset.emptyBase = "1";
    fitLiveMediaMetaItems();
    return;
  }

  const video = el("liveVideo");
  const meta = state.liveMediaMeta && typeof state.liveMediaMeta === "object" ? state.liveMediaMeta : {};
  const isYt = isYouTubeUrl(path);
  const items = [];
  let ytUploader = "";
  let ytChannelHref = "";

  if (isYt) {
    ytUploader = String(meta.uploader || "").trim();
    if (ytUploader) {
      ytChannelHref = resolveYoutubeChannelHref(meta, ytUploader);
      items.push({
        kind: "channel",
        text: ytUploader,
        cls: ytChannelHref ? "is-channel is-link" : "is-channel",
        channelMenu: true,
      });
    }
    if (meta.is_live) {
      items.push({ kind: "views", text: _tr("status.liveStream", "실시간 스트림"), cls: "" });
    } else {
      const vcText = formatCompactViewCount(meta.view_count);
      if (vcText) {
        items.push({
          kind: "views",
          text: _tr("yt.explore.viewsLabel", "조회수 {count}", { count: vcText }),
          compactText: vcText,
          cls: "is-views",
        });
      }
    }
    const dateText = formatUploadDateDot(meta.upload_date);
    if (dateText) {
      items.push({ kind: "date", text: dateText, cls: "is-date" });
    }
    const qRaw = String(state.ytActiveQuality || meta.active_quality || "").trim();
    const qMatch = qRaw.match(/(\d{3,4}p)/i);
    const qualityLabel = qMatch ? qMatch[1] : video && video.videoHeight > 0 ? `${video.videoHeight}p` : qRaw;
    if (qualityLabel) {
      items.push({ kind: "quality", text: qualityLabel, cls: "is-quality" });
    }
  } else {
    const w = Number(video?.videoWidth || meta.width || 0);
    const h = Number(video?.videoHeight || meta.height || 0);
    if (w > 0 && h > 0) {
      items.push({ kind: "resolution", text: `${w}×${h}`, cls: "is-channel is-resolution" });
    }
    const baseName = path.split(/[\\/]/).pop() || "";
    const extMatch = baseName.match(/\.([A-Za-z0-9]{2,5})$/);
    if (extMatch) {
      items.push({ kind: "ext", text: extMatch[1].toUpperCase(), cls: "is-ext" });
    }
  }

  if (!items.length) {
    barEl.classList.add("is-empty");
    resetAvatar();
    textEl.removeAttribute?.("data-meta-hidden");
    if (textEl.dataset) delete textEl.dataset.emptyBase;
    textEl.textContent = isYt
      ? _tr("status.ytCheckingInfo", "유튜브 정보 확인 중...")
      : (state.liveMediaTitle || path.split(/[\\/]/).pop() || _tr("status.localVideoFallback", "로컬 영상"));
    barEl.title = textEl.textContent;
    return;
  }

  barEl.classList.remove("is-empty");
  if (textEl.dataset) delete textEl.dataset.emptyBase;
  textEl.removeAttribute?.("data-meta-hidden");
  if (isYt && ytUploader && avatarEl) {
    const avatarUrl = sanitizeExternalHttpUrl(meta.channel_avatar || meta.uploader_avatar);
    const initialChar = (Array.from(ytUploader.replace(/^@/, "").trim())[0] || "Y").toUpperCase();
    const avatarKey = `${ytUploader}|${avatarUrl}|${ytChannelHref}`;
    barEl.classList.add("has-channel-avatar");
    avatarEl.classList.remove("hidden");
    avatarEl.classList.toggle("is-link", Boolean(ytChannelHref));
    avatarEl.setAttribute("aria-hidden", "false");
    if (ytChannelHref) {
      avatarEl.setAttribute("href", ytChannelHref);
    } else {
      avatarEl.removeAttribute?.("href");
    }
    if (avatarEl.dataset.avatarKey !== avatarKey) {
      avatarEl.dataset.avatarKey = avatarKey;
      avatarEl.style.background = getChannelAvatarGradient(ytUploader);
      const imgTag = avatarUrl
        ? `<img class="meta-avatar-img" src="${escapeHtml(avatarUrl)}" alt="${escapeHtml(ytUploader)}" referrerpolicy="no-referrer" loading="lazy" decoding="async">`
        : "";
      avatarEl.innerHTML = `<span class="meta-avatar-initial" aria-hidden="true">${escapeHtml(initialChar)}</span>${imgTag}`;
      const img = avatarEl.querySelector?.("img");
      if (img) {
        if (img.complete && Number(img.naturalWidth || 0) > 0) {
          img.classList.add("is-loaded");
        } else {
          img.addEventListener("load", () => img.classList.add("is-loaded"), { once: true });
          img.addEventListener("error", () => img.remove(), { once: true });
        }
      }
    }
  } else {
    resetAvatar();
  }

  const titlePrefix = state.liveMediaTitle ? `${state.liveMediaTitle} — ` : "";
  barEl.title = `${titlePrefix}${items.map((it) => it.text).join(" · ")}`;
  if (isYt && ytUploader && avatarEl) {
    avatarEl.title = `${_tr("player.openChannelMenu", "채널 메뉴 열기")} · ${barEl.title}`;
    avatarEl.setAttribute("aria-label", `${ytUploader} · ${_tr("channel.menuAria", "채널 메뉴")}`);
  }
  textEl.innerHTML = items
    .map((it) => {
      const cls = it.cls ? ` ${it.cls}` : "";
      const kindAttr = it.kind ? ` data-meta-kind="${escapeHtml(it.kind)}"` : "";
      const compactAttr = it.compactText
        ? ` data-full-text="${escapeHtml(it.text)}" data-compact-text="${escapeHtml(it.compactText)}"`
        : "";
      if (it.channelMenu) {
        return `<button type="button" class="meta-item${cls} channel-profile-trigger"${kindAttr} aria-controls="channelProfileMenu" aria-expanded="${document.getElementById("channelProfileMenu")?.matches?.(":popover-open") || false}">${escapeHtml(it.text)} <span aria-hidden="true">▴</span></button>`;
      }
      if (it.href) {
        const tipAttr = it.title ? ` title="${escapeHtml(it.title)}"` : "";
        return `<a class="meta-item${cls}"${kindAttr} href="${escapeHtml(it.href)}" target="_blank" rel="noopener noreferrer"${tipAttr}${compactAttr}>${escapeHtml(it.text)}</a>`;
      }
      return `<span class="meta-item${cls}"${kindAttr}${compactAttr}>${escapeHtml(it.text)}</span>`;
    })
    .join('<span class="meta-sep" aria-hidden="true">·</span>');
  fitLiveMediaMetaItems();
}

function setLiveStatusBadge(rawStatus) {
  const label = formatLiveStatusLabel(rawStatus);
  const textEl = el("liveStatusText");
  if (textEl) {
    textEl.textContent = label;
  } else if (el("liveStatusPill")) {
    el("liveStatusPill").textContent = label;
  }
  el("liveStatusPill")?.setAttribute("aria-label", label);
  const wrapEl = el("liveWorkProgressWrap");
  if (wrapEl) {
    const completed = String(rawStatus || "").trim().toLowerCase() === "completed";
    if (completed !== wrapEl.classList.contains("is-completed")) {
      const interacting = el("liveHudSeekBar")?.classList.contains("is-scrubbing")
        || el("livePlayerHud")?.matches(":hover");
      wrapEl.classList.toggle("is-collapse-deferred", completed && Boolean(interacting));
      wrapEl.classList.toggle("is-completed", completed);
    }
  }
}

function getLiveWorkElapsedSec() {
  if (!state.liveWorkActive || !(state.liveWorkStartedAt > 0)) {
    return "0.0";
  }
  return ((performance.now() - state.liveWorkStartedAt) / 1000).toFixed(1);
}

function syncBufferHoverTooltip() {
  const rounded = Math.max(0, Math.round(Number(state.liveBufferedAheadSec || 0)));
  const bufferedText = formatBufferedSpan(rounded);
  const active = Boolean(state.liveWorkActive);
  const elapsedSec = getLiveWorkElapsedSec();
  const targetLabel =
    state.liveBufferMode === "full"
      ? _tr("buffer.fullAutoLabel", "전체 자동 자막화")
      : state.liveDurationSec > 0 && state.liveDurationSec <= (state.liveLookaheadSec || 180)
      ? _tr("buffer.fullSpanLabel", "전체 구간")
      : _tr("buffer.lookaheadMin", "선행 목표 {min}분", {
          min: Math.max(1, Math.round((state.liveLookaheadSec || 180) / 60)),
        });
  const elapsedPart = active ? _tr("buffer.elapsedSec", " · 경과 {sec}초", { sec: elapsedSec }) : "";
  const summaryTip = `${targetLabel} · ${bufferedText}${elapsedPart}`;
  const timelineEl = el("bufferTimeline");
  if (timelineEl) {
    timelineEl.title = _tr("buffer.timelineTip", "{summary} (클릭한 위치로 즉시 스킵 및 자막 우선 분석)", {
      summary: summaryTip,
    });
  }
  const metaEl = el("liveWorkMetaBox");
  if (metaEl) {
    metaEl.title = summaryTip;
  }
}

function setBufferedAheadLabel(sec) {
  state.liveBufferedAheadSec = Math.max(0, Math.round(Number(sec) || 0));
  syncBufferHoverTooltip();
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
  title = _tr("dialog.alertTitle", "안내"),
  message = "",
  mode = "alert",
  confirmText = _tr("dialog.ok", "확인"),
  cancelText = _tr("dialog.cancel", "취소"),
  altText = "",
  confirmValue = true,
  cancelValue = false,
  altValue = "alt",
  dismissValue = undefined,
  tone = "primary",
  optionLabel = "",
  optionChecked = false,
  transformResult = null,
} = {}) {
  const modal = el("appDialogModal");
  const titleEl = el("appDialogTitle");
  const msgEl = el("appDialogMessage");
  const optionWrap = el("appDialogOptionWrap");
  const optionChk = el("appDialogOptionChk");
  const optionLabelEl = el("appDialogOptionLabel");
  const confirmBtn = el("appDialogConfirmBtn");
  const cancelBtn = el("appDialogCancelBtn");
  const altBtn = el("appDialogAltBtn");
  const closeBtn = el("appDialogCloseBtn");
  const isConfirm = mode === "confirm";
  const resolvedDismiss = dismissValue !== undefined ? dismissValue : (isConfirm ? cancelValue : confirmValue);
  if (!modal || !confirmBtn) {
    return Promise.resolve(isConfirm ? resolvedDismiss : confirmValue);
  }

  if (typeof activeAppDialogCleanup === "function") {
    activeAppDialogCleanup(resolvedDismiss);
  }

  if (titleEl) titleEl.textContent = title || (isConfirm ? _tr("dialog.ok", "확인") : _tr("dialog.alertTitle", "안내"));
  if (msgEl) msgEl.textContent = String(message || "");
  if (optionWrap) {
    const showOpt = Boolean(optionLabel);
    optionWrap.classList.toggle("hidden", !showOpt);
    if (optionLabelEl) optionLabelEl.textContent = String(optionLabel || "");
    if (optionChk) optionChk.checked = showOpt ? Boolean(optionChecked) : false;
  }
  confirmBtn.textContent = confirmText || _tr("dialog.ok", "확인");
  confirmBtn.className = `btn btn-sm ${tone === "danger" ? "btn-danger-solid" : "btn-primary"}`;
  if (cancelBtn) {
    cancelBtn.textContent = cancelText || _tr("dialog.cancel", "취소");
    cancelBtn.classList.toggle("hidden", !isConfirm);
  }
  if (altBtn) {
    altBtn.textContent = String(altText || "");
    altBtn.classList.toggle("hidden", !isConfirm || !altText);
  }

  modal.classList.remove("hidden");

  return new Promise((resolve) => {
    const prevFocus =
      typeof HTMLElement !== "undefined" && document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    let settled = false;

    const finish = (result) => {
      if (settled) return;
      settled = true;
      const isOptChecked = Boolean(optionLabel && optionChk?.checked);
      modal.classList.add("hidden");
      if (altBtn) altBtn.classList.add("hidden");
      if (optionWrap) optionWrap.classList.add("hidden");
      confirmBtn.removeEventListener("click", onConfirm);
      cancelBtn?.removeEventListener("click", onCancel);
      altBtn?.removeEventListener("click", onAlt);
      closeBtn?.removeEventListener("click", onDismiss);
      modal.removeEventListener("click", onBackdrop);
      document.removeEventListener("keydown", onKeyDown, true);
      if (activeAppDialogCleanup === finish) activeAppDialogCleanup = null;
      if (prevFocus && typeof prevFocus.focus === "function") {
        prevFocus.focus();
      }
      resolve(typeof transformResult === "function" ? transformResult(result, isOptChecked) : result);
    };

    const onConfirm = () => finish(confirmValue);
    const onCancel = () => finish(isConfirm ? cancelValue : confirmValue);
    const onAlt = () => finish(altValue);
    const onDismiss = () => finish(resolvedDismiss);
    const onBackdrop = (e) => {
      if (e.target === modal) onDismiss();
    };
    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        onDismiss();
      }
    };

    activeAppDialogCleanup = finish;
    confirmBtn.addEventListener("click", onConfirm);
    cancelBtn?.addEventListener("click", onCancel);
    if (altText) altBtn?.addEventListener("click", onAlt);
    closeBtn?.addEventListener("click", onDismiss);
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
    title: opts.title || _tr("dialog.confirmTitle", "작업 확인"),
    message,
    mode: "confirm",
    confirmText: opts.confirmText || _tr("dialog.ok", "확인"),
    cancelText: opts.cancelText || _tr("dialog.cancel", "취소"),
    tone: opts.tone || "primary",
  });
}

function showAppAlert(message, opts = {}) {
  return showAppDialog({
    title: opts.title || _tr("dialog.alertTitle", "안내"),
    message,
    mode: "alert",
    confirmText: opts.confirmText || _tr("dialog.ok", "확인"),
    tone: opts.tone || "primary",
  });
}

const RECENT_VIDEOS_STORAGE_KEY = "substream.recentVideos.v1";
const RECENT_TITLES_STORAGE_KEY = "substream.recentTitles.v1";
let recentVideosRevision = 0;
let forgottenCurrentMediaKey = "";
let recentThumbnailHover = null;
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

function buildMediaPreviewSrc(videoPath, previewUrlOverride = null) {
  if (previewUrlOverride) return previewUrlOverride;
  if (isYouTubeUrl(videoPath)) {
    return `/api/media/youtube-stream?url=${encodeURIComponent(videoPath)}`;
  }
  return `/api/media/preview?path=${encodeURIComponent(videoPath)}`;
}

async function resolveYouTubeMetadata(rawUrl, qualityPref = state.ytQualityPref, { signal } = {}) {
  const params = new URLSearchParams({ url: rawUrl });
  if (qualityPref && qualityPref !== "auto") {
    params.set("quality", qualityPref);
  }
  const res = await fetch(`/api/media/youtube/resolve?${params.toString()}`, { signal });
  const data = await res.json();
  if (!res.ok) {
    throw new Error(data.detail || _tr("live.ytResolveFail", "유튜브 영상 주소를 불러오지 못했습니다."));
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

function recentMediaKey(videoPath) {
  const path = String(videoPath || "").trim();
  const videoId = isYouTubeUrl(path) && extractYouTubeVideoIdClient(path);
  if (videoId) return `youtube:${videoId}`;
  return /^(?:[a-z]:[\\/]|\\\\)/i.test(path) ? path.replaceAll("/", "\\").toLowerCase() : path;
}

function hideRecentThumbnailPreview() {
  const hover = recentThumbnailHover;
  if (!hover) return;
  recentThumbnailHover = null;
  clearTimeout(hover.timer);
  hover.abort?.abort();
  const preview = el("recentThumbnailPreview");
  preview.classList.add("hidden");
  preview.removeAttribute("src");
  if (hover.objectUrl) URL.revokeObjectURL(hover.objectUrl);
}

function positionRecentThumbnailPreview(preview, slot) {
  const edge = 12;
  const anchor = slot.getBoundingClientRect();
  const { width, height } = preview.getBoundingClientRect();
  const right = anchor.right + edge;
  const left = anchor.left - width - edge;
  const below = anchor.bottom + edge;
  const above = anchor.top - height - edge;
  const maxLeft = Math.max(edge, window.innerWidth - width - edge);
  const maxTop = Math.max(edge, window.innerHeight - height - edge);
  const fitsBeside = right <= maxLeft || left >= edge;
  const x = fitsBeside ? (right <= maxLeft ? right : left) : anchor.left;
  const y = fitsBeside ? anchor.top : (below <= maxTop || above < edge ? below : above);
  preview.style.left = `${Math.max(edge, Math.min(x, maxLeft))}px`;
  preview.style.top = `${Math.max(edge, Math.min(y, maxTop))}px`;
}

async function showRecentThumbnailPreview(hover) {
  const preview = el("recentThumbnailPreview");
  const { width, height } = hover.slot.getBoundingClientRect();
  const scale = 4;
  preview.style.setProperty("--preview-max-width", `${width * scale}px`);
  preview.style.setProperty("--preview-max-height", `${height * scale}px`);
  preview.onload = () => {
    if (recentThumbnailHover !== hover || !hover.slot.getClientRects().length) return;
    preview.classList.remove("hidden");
    positionRecentThumbnailPreview(preview, hover.slot);
  };
  preview.src = hover.source;

  const large = new URL(hover.source, window.location.href);
  large.searchParams.set("prepare", "true");
  large.searchParams.set("preview", "true");
  large.searchParams.delete("uploader");
  hover.abort = new AbortController();
  try {
    const response = await fetch(large, { signal: hover.abort.signal });
    if (!response.ok) return;
    const image = await response.blob();
    if (recentThumbnailHover !== hover || !image.size) return;
    hover.objectUrl = URL.createObjectURL(image);
    preview.src = hover.objectUrl;
  } catch {
    // The saved thumbnail is already displayed while the larger image loads.
  }
}

function bindRecentThumbnailHover(slot, image) {
  if (image.dataset.thumbnailHoverBound) return;
  image.dataset.thumbnailHoverBound = "1";
  slot.addEventListener("pointerenter", (event) => {
    if (event.pointerType === "touch" || !slot.classList.contains("has-image") || !el("recentThumbnailPreview")) return;
    hideRecentThumbnailPreview();
    const hover = { slot, source: image.dataset.thumbnailSrc };
    recentThumbnailHover = hover;
    hover.timer = setTimeout(() => void showRecentThumbnailPreview(hover), 220);
  });
  slot.addEventListener("pointerleave", () => {
    if (recentThumbnailHover?.slot === slot) hideRecentThumbnailPreview();
  });
}

function syncRecentThumbnail(slot, videoPath, { prepare = false, uploader = "" } = {}) {
  const image = slot?.querySelector("img");
  if (!image) return;
  bindRecentThumbnailHover(slot, image);
  const path = String(videoPath || "").trim();
  const videoId = isYouTubeUrl(path) && extractYouTubeVideoIdClient(path);
  const params = new URLSearchParams({ path: videoId ? `https://www.youtube.com/watch?v=${videoId}` : path });
  if (prepare) params.set("prepare", "true");
  if (uploader) params.set("uploader", String(uploader).slice(0, 200));
  const src = path ? `/api/media/recent-thumbnail?${params}` : "";
  if (src === image.dataset.thumbnailSrc) return;
  if (recentThumbnailHover?.slot === slot) hideRecentThumbnailPreview();
  image.dataset.thumbnailSrc = src;
  slot.classList.remove("has-image");
  image.onload = () => slot.classList.add("has-image");
  image.onerror = () => slot.classList.remove("has-image");
  if (src) image.src = src;
  else image.removeAttribute("src");
}

function recordRecentVideo(videoPath) {
  const clean = (videoPath || "").trim();
  if (!clean) return;
  try {
    const key = recentMediaKey(clean);
    const history = loadRecentVideos();
    const previousShortsPath = history.find(path => isRecentShortsPath(path) && recentMediaKey(path) === key);
    const next = [isRecentShortsPath(clean) ? clean : previousShortsPath || clean,
      ...history.filter(path => recentMediaKey(path) !== key)].slice(0, 12);
    window.localStorage.setItem(RECENT_VIDEOS_STORAGE_KEY, JSON.stringify(next));
  } catch {
    // storage 비활성 환경 무시
  }
}

async function fetchServerRecentVideos(limit = 12) {
  const revision = recentVideosRevision;
  try {
    const res = await fetch(`/api/player/recent?limit=${encodeURIComponent(limit)}`);
    if (!res.ok) return state.recentServerItems;
    const data = await res.json();
    if (revision === recentVideosRevision && Array.isArray(data.items)) {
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
  const localPaths = loadRecentVideos();
  const shortsKeys = new Set(localPaths.filter(isRecentShortsPath).map(recentMediaKey));
  const currentKey = recentMediaKey(state.liveVideoPath);
  const currentMeta = state.liveMediaMeta;
  const merged = [];
  const seen = new Set();

  (state.recentServerItems || []).forEach((item) => {
    const vp = String(item.video_path || "").trim();
    const key = recentMediaKey(vp);
    if (!vp || seen.has(key)) return;
    seen.add(key);
    const isYt = Boolean(item.is_youtube) || isYouTubeUrl(vp);
    const fallbackName = vp.split(/[\\/]/).pop() || vp;
    merged.push({
      video_path: vp,
      title: item.title || titlesMap[vp] || fallbackName,
      uploader: String(item.uploader || (key === currentKey && currentMeta?.uploader) || ""),
      is_youtube: isYt,
      is_shorts: isYt && (isRecentShortsPath(vp) || shortsKeys.has(key)),
      duration_sec: Number(item.duration_sec || (key === currentKey && currentMeta?.duration_sec) || 0),
      playback_sec: Number(item.playback_sec || 0),
      covered_sec: Number(item.covered_sec || 0),
      covered_pct: Number(item.covered_pct ?? item.progress_pct ?? 0),
      segment_count: Number(item.segment_count || 0),
      is_completed: Boolean(item.is_completed),
      has_server_state: true,
    });
  });

  localPaths.forEach((vp) => {
    const clean = vp.trim();
    const key = recentMediaKey(clean);
    if (!clean || seen.has(key)) return;
    seen.add(key);
    const isYt = isYouTubeUrl(clean);
    const fallbackName = clean.split(/[\\/]/).pop() || clean;
    merged.push({
      video_path: clean,
      title: titlesMap[clean] || fallbackName,
      uploader: String((key === currentKey && currentMeta?.uploader) || ""),
      is_youtube: isYt,
      is_shorts: isYt && isRecentShortsPath(clean),
      duration_sec: Number((key === currentKey && currentMeta?.duration_sec) || 0),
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

function isRecentShortsPath(path) {
  return isYouTubeUrl(path) && /youtube\.com\/shorts\//i.test(path);
}

function formatRecentSubMeta(entry) {
  const parts = [];
  parts.push(entry.uploader || (entry.is_youtube ? "YouTube" : _tr("mod.localFileLabel", "로컬 파일")));
  if (entry.playback_sec > 3 && entry.duration_sec > 0 && entry.playback_sec < entry.duration_sec - 2) {
    parts.push(_tr("yt.explore.resumeFrom", "{clock}부터 이어보기", { clock: formatClock(entry.playback_sec) }));
  } else if (entry.duration_sec > 0) {
    parts.push(formatClock(entry.duration_sec));
  }
  if (entry.is_completed) {
    parts.push(_tr("recent.subComplete", "자막 완료"));
  } else {
    const covPct = Math.round(Number(entry.covered_pct || 0));
    if (entry.has_server_state && (entry.segment_count > 0 || covPct > 0)) {
      parts.push(_tr("recent.subPct", "자막 {pct}%", { pct: covPct }));
    }
  }
  if (entry.segment_count > 0) {
    parts.push(_tr("recent.segCount", "{count}자막", { count: entry.segment_count }));
  }
  return parts.join(" · ");
}

function forgetRecentVideos(paths = []) {
  recentVideosRevision += 1;
  const keys = new Set(paths.map(recentMediaKey));
  const keep = (path) => keys.size > 0 && !keys.has(recentMediaKey(path));
  if (state.liveVideoPath && !keep(state.liveVideoPath)) {
    forgottenCurrentMediaKey = recentMediaKey(state.liveVideoPath);
  }
  try {
    const videos = loadRecentVideos().filter(keep);
    const titles = Object.fromEntries(Object.entries(loadRecentTitles()).filter(([path]) => keep(path)));
    window.localStorage.setItem(RECENT_VIDEOS_STORAGE_KEY, JSON.stringify(videos));
    window.localStorage.setItem(RECENT_TITLES_STORAGE_KEY, JSON.stringify(titles));
  } catch {
    // storage 비활성 환경 무시
  }
  state.recentServerItems = (state.recentServerItems || []).filter((item) => keep(item.video_path));
}

async function removeRecentVideoEntry(videoPath) {
  try {
    const response = await fetch(`/api/player/recent?path=${encodeURIComponent(videoPath)}`, {
      method: "DELETE",
    });
    if (!response.ok) throw new Error();
    forgetRecentVideos([videoPath]);
  } catch {
    showToast(_tr("toast.recentDelFailTitle", "최근 기록 삭제 실패"), _tr("toast.recentDelFailBody", "잠시 후 다시 시도해 주세요."), true);
  }
}

async function clearAllRecentVideos() {
  try {
    const response = await fetch("/api/player/recent?clear_all=true", { method: "DELETE" });
    if (!response.ok) throw new Error();
    forgetRecentVideos();
  } catch {
    showToast(_tr("toast.recentDelFailTitle", "최근 기록 삭제 실패"), _tr("toast.recentDelFailBody", "잠시 후 다시 시도해 주세요."), true);
  }
}

function renderRecentVideosMenu(filterText = "") {
  const menu = el("recentVideosMenu");
  if (!menu) return;
  if (recentThumbnailHover && menu.contains(recentThumbnailHover.slot)) hideRecentThumbnailPreview();
  const items = mergeRecentEntries(filterText);
  menu.innerHTML = "";

  const header = document.createElement("div");
  header.className = "recent-videos-header";
  header.innerHTML = `
    <span class="recent-videos-heading">${escapeHtml(_tr("recent.heading", "최근 재생 목록"))}</span>
    <span class="recent-header-actions">
      <button type="button" class="recent-manage-btn" title="${escapeHtml(_tr("recent.manageTitle", "저장된 모든 영상 목록·삭제 관리 팝업 열기"))}">${escapeHtml(_tr("recent.manageBtn", "전체 관리"))}</button>
      <button type="button" class="recent-clear-btn">${escapeHtml(_tr("recent.clearBtn", "기록 지우기"))}</button>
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
      ? _tr("recent.emptyFiltered", "일치하는 최근 재생 기록이 없습니다.")
      : _tr("recent.emptyAll", "최근 재생한 영상 기록이 없습니다.");
    menu.appendChild(empty);
    return;
  }

  const currentPath = el("playerVideoPath")?.value.trim() || state.liveVideoPath || "";
  items.forEach((entry) => {
    const row = document.createElement("div");
    row.className = "recent-video-row";
    if (currentPath && recentMediaKey(entry.video_path) === recentMediaKey(currentPath)) {
      row.classList.add("is-active");
    }

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "recent-video-item";
    btn.title = entry.title;
    btn.innerHTML = `
      <span class="media-thumbnail" aria-hidden="true"><img alt="" loading="lazy" decoding="async"></span>
      <span class="recent-video-main">
        <span class="recent-video-heading">
          <span class="recent-badge"></span>
          <span class="recent-video-name"></span>
        </span>
        <span class="recent-video-dir"></span>
      </span>
    `;
    syncRecentThumbnail(btn.querySelector(".media-thumbnail"), entry.video_path, { prepare: entry.is_youtube });
    btn.querySelector(".recent-video-name").textContent = entry.title;
    const badge = btn.querySelector(".recent-badge");
    badge.textContent = entry.is_shorts
      ? _tr("yt.explore.filter.shorts", "쇼츠")
      : entry.is_youtube
      ? _tr("yt.explore.filter.videos", "영상")
      : _tr("recent.badgeFile", "파일");
    badge.classList.toggle("is-shorts", entry.is_shorts);
    badge.classList.toggle("is-video", entry.is_youtube && !entry.is_shorts);
    btn.querySelector(".recent-video-dir").textContent = formatRecentSubMeta(entry);
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      closeRecentVideosMenu();
      loadAndStartLiveVideo(entry.video_path);
    });

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "recent-item-copy";
    copyBtn.title = entry.is_youtube
      ? _tr("savedModal.copyYtTitle", "유튜브 링크 복사")
      : _tr("savedModal.copyPathTitle", "영상 경로 복사");
    copyBtn.setAttribute("aria-label", copyBtn.title);
    copyBtn.innerHTML = `
      <svg class="ui-ico ico-copy" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
      <svg class="ui-ico ico-check" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>
    `;
    copyBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      void copyMediaLinkWithFeedback(entry.video_path, { triggerBtn: copyBtn });
    });

    const rerunBtn = document.createElement("button");
    rerunBtn.type = "button";
    rerunBtn.className = "recent-item-rerun";
    rerunBtn.title = _tr("savedModal.rerunTitle", "설정 바꿔 다시 작업");
    rerunBtn.setAttribute("aria-label", rerunBtn.title);
    rerunBtn.textContent = "↻";
    rerunBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      closeRecentVideosMenu();
      openReprocessModal(entry.video_path, { title: entry.title });
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "recent-item-del";
    delBtn.title = _tr("recent.delTitle", "최근 목록에서 제거 (저장된 자막은 '전체 관리'에 유지)");
    delBtn.setAttribute("aria-label", _tr("recent.delAria", "최근 목록에서 제거"));
    delBtn.textContent = "×";
    delBtn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await removeRecentVideoEntry(entry.video_path);
      renderRecentVideosMenu(filterText);
    });

    row.appendChild(btn);
    row.appendChild(copyBtn);
    row.appendChild(rerunBtn);
    row.appendChild(delBtn);
    menu.appendChild(row);
  });
}

function closeRecentVideosMenu() {
  const menu = el("recentVideosMenu");
  if (recentThumbnailHover && menu?.contains(recentThumbnailHover.slot)) hideRecentThumbnailPreview();
  if (menu) menu.classList.add("hidden");
  el("recentVideosBtn")?.setAttribute("aria-expanded", "false");
}

function openRecentVideosMenu({ filterText = "", refresh = true } = {}) {
  const menu = el("recentVideosMenu");
  if (!menu) return;
  renderRecentVideosMenu(filterText);
  menu.classList.remove("hidden");
  el("recentVideosBtn")?.setAttribute("aria-expanded", "true");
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
    badgeText: _tr("savedModal.filterLocal", "로컬"),
    title: mainTitle,
    sub,
    rawPath: clean,
  };
}

const _copyFeedbackTimers = typeof WeakMap !== "undefined" ? new WeakMap() : null;

async function copyMediaLinkWithFeedback(rawPath, { triggerBtn = null, includeTimestamp = false } = {}) {
  const cleanRaw = String(rawPath || "").trim();
  const videoEl = el("liveVideo");
  const currentTimeSec = Number(videoEl?.currentTime || 0);
  const linkToCopy = buildShareableMediaLink(cleanRaw, {
    includeTimestamp,
    currentTimeSec,
  });
  const ok = Boolean(cleanRaw && await copyTextToClipboard(linkToCopy));
  const status = el("playerCopyStatus");
  if (status) {
    status.textContent = ok
      ? _tr("copy.doneStatus", "복사됨")
      : cleanRaw
      ? _tr("copy.failStatus", "클립보드에 복사하지 못했습니다.")
      : _tr("copy.emptyStatus", "복사할 링크가 없습니다.");
  }
  if (triggerBtn) {
    triggerBtn.classList.toggle("is-copied", ok);
    triggerBtn.classList.toggle("is-copy-failed", !ok);
    clearTimeout(_copyFeedbackTimers?.get(triggerBtn));
    const timer = setTimeout(() => {
      triggerBtn.classList.remove("is-copied", "is-copy-failed");
      _copyFeedbackTimers?.delete(triggerBtn);
    }, ok ? 1500 : 4000);
    _copyFeedbackTimers?.set(triggerBtn, timer);
  }
  return ok;
}

function syncPlayerPathDisplay() {
  const input = el("playerVideoPath");
  const wrap = el("playerPathWrap");
  const displayEl = el("playerPathDisplay");
  const badgeEl = el("playerPathBadge");
  const titleEl = el("playerPathTitle");
  const subEl = el("playerPathSub");
  const thumbnail = el("playerPathThumbnail");
  const copyBtn = el("playerCopyPathBtn");
  if (!input || !wrap || !displayEl || !badgeEl || !titleEl || !subEl) return;

  const isEditing = document.activeElement === input;
  const rawPath = (input.value || "").trim();
  const hasAnyPath = Boolean(rawPath);
  wrap.classList.toggle("has-copy-btn", hasAnyPath);
  if (copyBtn) {
    copyBtn.classList.toggle("hidden", !hasAnyPath);
    if (hasAnyPath) {
      const isYt = isYouTubeUrl(rawPath);
      copyBtn.title = isYt
        ? _tr("topbar.copyPathTitle", "유튜브 링크 복사 (Shift+클릭: 현재 재생 시점 포함)")
        : _tr("savedModal.copyPathTitle", "영상 경로 복사");
      copyBtn.setAttribute(
        "aria-label",
        isYt ? _tr("copy.ariaYt", "현재 유튜브 링크 복사") : _tr("copy.ariaPath", "현재 영상 경로 복사")
      );
    }
  }

  const info = rawPath ? resolvePlayerPathDisplayInfo(rawPath) : null;

  if (!info) {
    syncRecentThumbnail(thumbnail, "");
    wrap.classList.remove("has-rich-display", "is-editing", "is-compact-display");
    displayEl.classList.add("hidden");
    return;
  }

  wrap.classList.add("has-rich-display");
  wrap.classList.toggle("is-editing", isEditing);
  displayEl.classList.toggle("hidden", isEditing);
  if (isEditing && recentThumbnailHover?.slot === thumbnail) hideRecentThumbnailPreview();

  badgeEl.textContent = info.badgeText;
  badgeEl.classList.toggle("is-youtube", info.isYouTube);
  titleEl.textContent = info.title;
  const currentKey = recentMediaKey(rawPath);
  const isCurrentMedia = currentKey === recentMediaKey(state.liveVideoPath) && currentKey !== forgottenCurrentMediaKey;
  if (!isEditing) {
    syncRecentThumbnail(thumbnail, rawPath, {
      prepare: isCurrentMedia,
      uploader: isCurrentMedia ? state.liveMediaMeta?.uploader : "",
    });
  }

  const wrapWidth = wrap.clientWidth || 0;
  const compactMode = wrapWidth > 0 && wrapWidth < 260;
  wrap.classList.toggle("is-compact-display", compactMode);

  const availPx = Math.max(0, wrapWidth - (compactMode ? 76 : 140) - (thumbnail?.offsetWidth || 0));
  const titlePx = _measureUiTextWidth(info.title);
  // 타이틀이 전혀 잘리지 않도록 남은 여유 폭만 주소/경로 영역의 최대 폭으로 제한
  const remainingForSub = Math.floor(availPx - titlePx - 16);
  const showSub = Boolean(info.sub) && wrapWidth > 0 && remainingForSub >= 165;

  if (showSub) {
    subEl.textContent = info.sub;
    subEl.style.maxWidth = `${remainingForSub}px`;
    subEl.title = info.isYouTube
      ? _tr("copy.subYtTitle", "클릭 시 유튜브 링크 복사 ({path})", { path: info.rawPath })
      : _tr("copy.subPathTitle", "클릭 시 영상 경로 복사 ({path})", { path: info.rawPath });
    subEl.classList.remove("hidden");
  } else {
    subEl.textContent = "";
    subEl.style.maxWidth = "";
    subEl.removeAttribute("title");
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
const DEFAULT_OVERLAY_SCALE = 1.49;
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
  const defaultScale = DEFAULT_OVERLAY_SCALE;
  try {
    const raw = window.localStorage.getItem(storageKey);
    const parsed = raw ? JSON.parse(raw) : null;
    if (!parsed || typeof parsed !== "object") return { bottomPct: null, scale: defaultScale };
    const bottomPct =
      parsed.bottomPct === null || parsed.bottomPct === undefined
        ? null
        : Math.max(1.5, Math.min(82, Number(parsed.bottomPct)));
    const scaleNum = Number(parsed.scale ?? defaultScale);
    const scale = Number.isFinite(scaleNum) ? Math.max(0.6, Math.min(2.0, scaleNum)) : defaultScale;
    return {
      bottomPct: bottomPct !== null && Number.isFinite(bottomPct) ? bottomPct : null,
      scale,
    };
  } catch {
    return { bottomPct: null, scale: defaultScale };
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
  const g = String(speakerGender || "").trim().toLowerCase();
  if (g === "female") return _tr("speaker.female", "여자");
  if (g === "male") return _tr("speaker.male", "남자");
  return "";
}

function formatOverlaySpeakerPrefix(seg, segments = []) {
  if (window.SubstreamOverlaySpeaker?.formatOverlaySpeakerPrefix) {
    return window.SubstreamOverlaySpeaker.formatOverlaySpeakerPrefix(seg, segments);
  }
  const g = String(seg?.speaker_gender || "").trim().toLowerCase();
  if (g === "female") return _tr("speaker.femaleShort", "여");
  if (g === "male") return _tr("speaker.maleShort", "남");
  return "";
}

function shouldShowOverlaySpeakerPrefix(opts) {
  if (window.SubstreamOverlaySpeaker?.shouldShowOverlaySpeakerPrefix) {
    return window.SubstreamOverlaySpeaker.shouldShowOverlaySpeakerPrefix(opts);
  }
  const ttsOk = Boolean(opts?.ttsEnabled) && String(opts?.ttsVoiceId || "auto").trim().toLowerCase() === "auto";
  return ttsOk && hasMultipleSpeakers(opts?.segments || []);
}

function shouldShowTranscriptSpeakerBadge(opts) {
  if (window.SubstreamOverlaySpeaker?.shouldShowTranscriptSpeakerBadge) {
    return window.SubstreamOverlaySpeaker.shouldShowTranscriptSpeakerBadge(opts);
  }
  return Boolean(opts?.ttsEnabled) && String(opts?.ttsVoiceId || "auto").trim().toLowerCase() === "auto";
}

function isLiveSpeakerBadgeEnabled() {
  const ttsChk = el("liveTtsEnabled");
  const ttsEnabled = ttsChk
    ? Boolean(ttsChk.checked)
    : Boolean(typeof liveTtsDubber !== "undefined" && liveTtsDubber?.isEnabled?.());
  return shouldShowTranscriptSpeakerBadge({
    ttsEnabled,
    ttsEngine: String(el("liveTtsEngine")?.value || "supertonic"),
    ttsVoiceId: String(el("liveTtsVoice")?.value || "auto"),
  });
}

function speakerColorClass(speaker, speakerGender = "") {
  if (window.SubstreamOverlaySpeaker?.speakerColorClass) {
    return window.SubstreamOverlaySpeaker.speakerColorClass(speaker, speakerGender);
  }
  const g = String(speakerGender || "").trim().toLowerCase();
  if (g === "male") return "gender-male";
  if (g === "female") return "gender-female";
  return "gender-unset";
}

function applySpeakerBadge(containerEl, speaker, show, speakerGender = "", voiceId = "", interactive = false) {
  if (!containerEl) return;
  let badge = containerEl.querySelector(".speaker-badge");
  const legacyGenderBtn = containerEl.querySelector(".speaker-gender-btn");
  if (legacyGenderBtn) legacyGenderBtn.remove();

  const cleanSpk = String(speaker || "").trim().toUpperCase();
  const g = String(speakerGender || "").trim().toLowerCase();
  const genderLabel = formatSpeakerLabel(cleanSpk, g);
  const colorClass = speakerColorClass(cleanSpk, g);
  const v = String(voiceId || "").trim().toUpperCase();

  if (!interactive) {
    if (!show || !genderLabel) {
      if (badge) badge.remove();
      return;
    }
    if (!badge || badge.tagName !== "SPAN") {
      if (badge) badge.remove();
      badge = document.createElement("span");
      containerEl.appendChild(badge);
    }
    badge.className = `speaker-badge ${colorClass}`;
    badge.textContent = genderLabel;
    badge.title = [genderLabel, v ? _tr("speaker.autoVoiceTag", "자동 성우 {v}", { v }) : ""].filter(Boolean).join(" · ");
    return;
  }

  if (!show) {
    if (badge) badge.remove();
    return;
  }

  // AI 더빙 자동(남·여 매칭) 활성 시 단일 [남자] / [여자] 버튼으로 클릭 즉시 성별 전환
  if (!badge || badge.tagName !== "BUTTON") {
    if (badge) badge.remove();
    badge = document.createElement("button");
    badge.type = "button";
    containerEl.appendChild(badge);
  }
  badge.className = `speaker-badge ${colorClass}`;
  badge.textContent = genderLabel || _tr("speaker.unset", "성별 미지정");
  const actionHint =
    g === "male"
      ? _tr("speaker.maleToggleHint", "남자 · 클릭 시 여자로 전환")
      : g === "female"
        ? _tr("speaker.femaleToggleHint", "여자 · 클릭 시 남자로 전환")
        : _tr("speaker.unsetToggleHint", "성별 미지정 · 클릭 시 남자/여자 지정");
  badge.title = [actionHint, v ? _tr("speaker.autoVoiceTag", "자동 성우 {v}", { v }) : ""].filter(Boolean).join(" · ");
}

/**
 * 현재 재생 시각(effectiveTime) 기준 이미 시작·통과한 가장 최근 자막 index를 반환합니다.
 * 아직 첫 자막 시작 전 구간이면 null을 반환합니다.
 */
function findLastPassedSegmentIndex(segmentsList, effectiveTime) {
  if (!Array.isArray(segmentsList) || !segmentsList.length) return null;
  const t = Number(effectiveTime || 0);
  let bestSeg = null;
  for (let i = segmentsList.length - 1; i >= 0; i -= 1) {
    const seg = segmentsList[i];
    if (!seg) continue;
    const startSec = Number(seg.start_sec || 0);
    if (startSec <= t + 0.05) {
      if (!bestSeg || startSec > Number(bestSeg.start_sec || 0)) {
        bestSeg = seg;
      }
    }
  }
  return bestSeg ? bestSeg.index : null;
}

/**
 * 자막 카드/행 목록에 상호 배타적 active-seg(재생 중 파랑)·recent-seg(대기/일시정지 회색) 마킹을 적용합니다.
 */
function updateSegmentHighlightClasses({
  containerEl,
  itemSelector,
  activeKey,
  recentKey,
  segIndex,
  meta = null,
  segmentsList = [],
  onActivated = null,
}) {
  const isPlaying = meta && typeof meta.isPlaying === "boolean" ? meta.isPlaying : true;
  const isVisible = meta && typeof meta.isVisible === "boolean" ? meta.isVisible : true;
  const nextActive = isVisible && segIndex !== null && isPlaying ? segIndex : null;
  let nextRecent = null;
  if (nextActive === null && isVisible) {
    if (segIndex !== null) {
      nextRecent = segIndex;
    } else if (meta && Number.isFinite(meta.effectiveTime)) {
      nextRecent = findLastPassedSegmentIndex(segmentsList, meta.effectiveTime);
    }
  }

  const prevActive = state[activeKey];
  const prevRecent = state[recentKey];
  if (prevActive === nextActive && prevRecent === nextRecent) {
    return { changed: false, nextActive, nextRecent };
  }

  if (containerEl) {
    if (prevActive !== null && prevActive !== nextActive) {
      containerEl.querySelector(`${itemSelector}[data-index="${prevActive}"]`)?.classList.remove("active-seg");
    }
    if (prevRecent !== null && prevRecent !== nextRecent) {
      containerEl.querySelector(`${itemSelector}[data-index="${prevRecent}"]`)?.classList.remove("recent-seg");
    }
    if (nextActive !== null) {
      const activeEl = containerEl.querySelector(`${itemSelector}[data-index="${nextActive}"]`);
      if (activeEl) {
        activeEl.classList.remove("recent-seg");
        activeEl.classList.add("active-seg");
        if (prevActive !== nextActive && typeof onActivated === "function") {
          onActivated(activeEl, nextActive);
        }
      }
    } else if (nextRecent !== null) {
      const recentEl = containerEl.querySelector(`${itemSelector}[data-index="${nextRecent}"]`);
      if (recentEl) {
        recentEl.classList.remove("active-seg");
        recentEl.classList.add("recent-seg");
      }
    }
  }

  state[activeKey] = nextActive;
  state[recentKey] = nextRecent;
  return { changed: true, nextActive, nextRecent };
}

/**
 * Phase 1 / Phase 2 플레이어 공용 하단 자막 오버레이 & 프레임 동기화 컨트롤러.
 */
function createOverlayController(cfg) {
  let rafId = null;
  let fallbackTrack = null;
  let lastCueKey = "";
  const normalLayout = loadSavedOverlayLayout(OVERLAY_LAYOUT_STORAGE_KEY);
  const fullscreenLayout = loadSavedOverlayLayout(OVERLAY_FULLSCREEN_LAYOUT_STORAGE_KEY);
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
        ? _tr("hud.caption.modeBothTitle", "원문과 번역 함께 표시")
        : _tr("hud.caption.modeSingleTitle", "{mode} 자막만 표시", { mode: button.textContent.trim() });
      button.title = _tr("hud.caption.modeCycleTip", "{label} (B로 모드 변경)", { label });
    });
  }

  function setDisplayMode(mode) {
    if (!OVERLAY_DISPLAY_MODES.includes(mode)) return false;
    displayMode = mode;
    saveOverlayMode(cfg.modeStorageKey, displayMode);
    syncModeButtons();
    sync();
    cfg.onSyncState?.();
    return true;
  }

  function _getOverlayModeLabel(mode) {
    if (mode === "translated") return _tr("hud.caption.modeTranslated", "번역");
    if (mode === "source") return _tr("hud.caption.modeSource", "원문");
    if (mode === "both") return _tr("hud.caption.modeBoth", "원문+번역");
    return mode;
  }

  function cycleDisplayMode({ showHudNotice = false } = {}) {
    const currentIndex = OVERLAY_DISPLAY_MODES.indexOf(displayMode);
    const nextMode = OVERLAY_DISPLAY_MODES[(currentIndex + 1) % OVERLAY_DISPLAY_MODES.length];
    setDisplayMode(nextMode);
    if (showHudNotice) {
      showHud(_tr("hud.caption.modeHudToast", "자막 표시: {mode}", { mode: _getOverlayModeLabel(nextMode) }));
    }
    return nextMode;
  }

  function getActiveLayout() {
    return isStageFullscreen() ? fullscreenLayout : normalLayout;
  }

  function getDefaultScale() {
    return DEFAULT_OVERLAY_SCALE;
  }

  function saveActiveLayout() {
    if (isStageFullscreen()) {
      saveOverlayLayout(fullscreenLayout, OVERLAY_FULLSCREEN_LAYOUT_STORAGE_KEY);
    } else {
      saveOverlayLayout(normalLayout, OVERLAY_LAYOUT_STORAGE_KEY);
    }
  }

  function syncSizeUi() {
    const sizeCtrl = cfg.sizeCtrl;
    if (!sizeCtrl) return;
    const pct = Math.round(normalLayout.scale * 100);
    if (sizeCtrl.sliderEl && Number(sizeCtrl.sliderEl.value) !== pct) {
      sizeCtrl.sliderEl.value = String(pct);
    }
    if (sizeCtrl.pctBtnEl) {
      sizeCtrl.pctBtnEl.textContent = `${pct}%`;
      sizeCtrl.pctBtnEl.classList.toggle("is-custom", normalLayout.scale !== getDefaultScale());
    }
    if (typeof syncSubSizePresetButtons === "function") {
      syncSubSizePresetButtons();
    }
  }

  function applyLayout() {
    const o = cfg.overlayEl;
    if (!o) return;
    const active = getActiveLayout();
    o.style.setProperty("--sub-scale", String(normalLayout.scale));
    if (active.bottomPct !== null) {
      o.style.setProperty("--sub-bottom", `${active.bottomPct.toFixed(1)}%`);
    } else {
      o.style.removeProperty("--sub-bottom");
    }
    if (typeof syncVideoSubtitleScale === "function" && o.id === "liveSubtitleOverlay") {
      syncVideoSubtitleScale();
    }
    syncSizeUi();
    cfg.onSyncState?.();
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
    const prefix = _tr("hud.caption.layoutNormalPrefix", "자막");
    const posText =
      active.bottomPct === null
        ? _tr("hud.caption.posDefault", "기본 위치")
        : _tr("hud.caption.posBottom", "하단 {pct}%", { pct: Math.round(active.bottomPct) });
    return _tr("hud.caption.layoutHudLine", "{prefix} {pos} · 크기 {pct}% (Shift+R 초기화)", {
      prefix,
      pos: posText,
      pct: Math.round(normalLayout.scale * 100),
    });
  }

  function nudgePosition(deltaPct) {
    const active = getActiveLayout();
    const base = active.bottomPct !== null ? active.bottomPct : measureCurrentBottomPct();
    active.bottomPct = Math.max(1.5, Math.min(82, Math.round((base + deltaPct) * 10) / 10));
    applyLayout();
    saveActiveLayout();
    showHud(formatLayoutHud());
  }

  function setScale(nextScale, { showFeedback = true } = {}) {
    const num = Number(nextScale);
    if (!Number.isFinite(num)) return;
    normalLayout.scale = Math.max(0.6, Math.min(2.0, Math.round(num * 100) / 100));
    applyLayout();
    saveOverlayLayout(normalLayout);
    if (showFeedback) {
      showHud(formatLayoutHud());
    }
  }

  function adjustScale(deltaScale) {
    setScale(normalLayout.scale + Number(deltaScale || 0), { showFeedback: true });
  }

  function resetLayout() {
    const active = getActiveLayout();
    active.bottomPct = null;
    normalLayout.scale = getDefaultScale();
    applyLayout();
    saveActiveLayout();
    if (isStageFullscreen()) saveOverlayLayout(normalLayout);
    showHud(
      isStageFullscreen()
        ? _tr("hud.caption.resetLayoutFsHud", "전체화면 자막 위치 · 크기 기본값 복원")
        : _tr("hud.caption.resetLayoutHud", "자막 위치 · 크기 기본값 복원")
    );
  }

  function resetSizes() {
    normalLayout.scale = DEFAULT_OVERLAY_SCALE;
    saveOverlayLayout(normalLayout, OVERLAY_LAYOUT_STORAGE_KEY);
    applyLayout();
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

  function hideOverlay(reasonKey) {
    if (lastRenderKey === reasonKey) return;
    lastRenderKey = reasonKey;
    cfg.overlayEl?.classList.add("hidden");
    cfg.overlayEl?.classList.remove("is-bilingual", "is-source-only");
    if (cfg.speakerEl) {
      cfg.speakerEl.textContent = "";
      cfg.speakerEl.className = "overlay-speaker hidden";
    }
    syncNativeFallbackTrack(null, "", "", false);
  }

  function sync() {
    const { videoEl, overlayEl, koEl, srcEl, speakerEl, enabledEl } = cfg;
    if (!videoEl || !cfg.isVisible()) {
      hideOverlay("__hidden__");
      cfg.onActiveSegment(null, {
        seg: null,
        effectiveTime: 0,
        isPlaying: false,
        isVisible: false,
        segmentsList: [],
      });
      return;
    }

    // 활성 세그먼트 추적은 영상 위 자막 오버레이 표시 여부(enabledEl.checked)와 무관하게 항상 수행
    // (영상 자막을 꺼도 자막 피드 하이라이트·자동 스크롤·이전/다음 대사 기준이 정상 동작해야 함)
    const sizeVal = "md";
    const timeOffsetSec = cfg.getTimeOffsetSec ? Number(cfg.getTimeOffsetSec() || 0) : 0;
    const effectiveTime = Math.max(0, Number(videoEl.currentTime || 0) - timeOffsetSec);
    const isActivelyPlaying = Boolean(!videoEl.ended && (!videoEl.paused || lastStablePlaying));
    const segmentsList = cfg.getSegments();
    const overrideSeg = cfg.getOverrideSegment ? cfg.getOverrideSegment(segmentsList, effectiveTime) : null;
    const seg = overrideSeg || findActiveSegmentInList(segmentsList, effectiveTime);
    if (!seg) {
      hideOverlay("__empty__");
      cfg.onActiveSegment(null, {
        seg: null,
        effectiveTime,
        isPlaying: isActivelyPlaying,
        isVisible: true,
        segmentsList,
      });
      return;
    }

    cfg.onActiveSegment(seg.index, {
      seg,
      effectiveTime,
      isPlaying: isActivelyPlaying,
      isVisible: true,
      segmentsList,
    });

    if (!overlayEl || !enabledEl?.checked) {
      hideOverlay("__hidden__");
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
      hideOverlay("__empty__");
      return;
    }

    const allowSpkPrefix = cfg.shouldShowSpeakerPrefix
      ? Boolean(cfg.shouldShowSpeakerPrefix(segmentsList, seg))
      : hasMultipleSpeakers(segmentsList);
    const spkPrefix = allowSpkPrefix ? formatOverlaySpeakerPrefix(seg, segmentsList) : "";
    const spkColor = spkPrefix ? speakerColorClass(seg.speaker, seg.speaker_gender) : "";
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

      const primaryBlock = document.createElement("span");
      primaryBlock.className = "subtitle-language-block";
      if (spkPrefix) {
        const spkInline = document.createElement("span");
        spkInline.className = `overlay-speaker-inline ${spkColor}`;
        spkInline.textContent = spkPrefix;
        primaryBlock.appendChild(spkInline);
      }
      primaryBlock.appendChild(document.createTextNode(primaryText));
      koEl.replaceChildren(primaryBlock);
      if (secondaryText) {
        const secondaryBlock = document.createElement("span");
        secondaryBlock.className = "subtitle-language-block";
        secondaryBlock.textContent = secondaryText;
        srcEl.replaceChildren(secondaryBlock);
        srcEl.classList.remove("hidden");
      } else {
        srcEl.textContent = "";
        srcEl.classList.add("hidden");
      }

      overlayEl.classList.toggle("is-bilingual", Boolean(secondaryText));
      overlayEl.classList.toggle("is-source-only", displayMode === "source");
      overlayEl.classList.remove("hidden");
      syncNativeFallbackTrack(seg, primaryText, secondaryText, true, spkPrefix);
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

  function _isDesktopNativeWindow() {
    return Boolean(window.pywebview?.api?.set_fullscreen) || document.body.classList.contains("desktop-app");
  }

  function enterPseudoFullscreen() {
    const stage = cfg.stageEl;
    if (!stage) return;
    stage.classList.add("is-pseudo-fullscreen");
    if (_isDesktopNativeWindow()) {
      document.body.classList.add("desktop-fullscreen");
      window.pywebview?.api?.set_fullscreen?.(true)?.catch?.(() => {});
    }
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

  function exitFullscreen({ restorePlayback = true, overridePlayingIntent = null } = {}) {
    const stage = cfg.stageEl;
    if (!stage) return false;
    const activeFs = document.fullscreenElement || document.webkitFullscreenElement || null;
    const isCurrentlyFs =
      activeFs === stage ||
      activeFs === cfg.videoEl ||
      stage.classList.contains("is-pseudo-fullscreen") ||
      document.body.classList.contains("desktop-fullscreen");
    if (!isCurrentlyFs) return false;
    if (restorePlayback) {
      _markFsTransitionGuard(overridePlayingIntent);
    }
    stage.classList.remove("is-pseudo-fullscreen");
    document.body.classList.remove("desktop-fullscreen");
    if (_isDesktopNativeWindow()) {
      window.pywebview?.api?.set_fullscreen?.(false)?.catch?.(() => {});
    }
    if (activeFs === stage || activeFs === cfg.videoEl) {
      const exitFn = document.exitFullscreen || document.webkitExitFullscreen;
      if (typeof exitFn === "function") {
        inFlightFullscreen = true;
        Promise.resolve(exitFn.call(document))
          .catch(() => {})
          .finally(() => {
            inFlightFullscreen = false;
            updateFullscreenUi();
            if (restorePlayback) _restorePlaybackAfterFs();
          });
        return true;
      }
    }
    updateFullscreenUi();
    if (restorePlayback) _restorePlaybackAfterFs();
    return true;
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
      exitFullscreen({ restorePlayback: true, overridePlayingIntent });
      return;
    }

    if (_isDesktopNativeWindow()) {
      enterPseudoFullscreen();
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
    cfg.onFullscreenChange?.(isFs);
    window.__syncHudModeForFullscreen?.();

    if (cfg.fullscreenBtnEl) {
      syncFullscreenButtonIcons(cfg.fullscreenBtnEl, isFs);
      const labelSpan = cfg.fullscreenBtnEl.querySelector(".fs-label");
      if (labelSpan) {
        labelSpan.textContent = isFs ? _tr("hud.fs.exitShort", "전체화면 종료") : _tr("hud.fs.enterShort", "전체화면");
      } else {
        cfg.fullscreenBtnEl.textContent = isFs ? _tr("hud.fs.exitShort", "전체화면 종료") : _tr("hud.fs.enterFull", "자막 포함 전체화면");
      }
      cfg.fullscreenBtnEl.title = isFs
        ? _tr("hud.fs.exitTitle", "기본 보기로 돌아가기 (단축키 F / Esc)")
        : _tr("hud.fs.enterTitleShort", "전체화면 (단축키 F)");
    }
    if (cfg.inlineFullscreenBtnEl) {
      syncFullscreenButtonIcons(cfg.inlineFullscreenBtnEl, isFs);
      const label = isFs
        ? _tr("hud.fs.exitTitle", "기본 보기로 돌아가기 (단축키 F / Esc)")
        : _tr("hud.fs.enterTitleFull", "자막 포함 전체화면 (단축키 F)");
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
      sync();
      startLoop();
    });
    v.addEventListener("playing", () => {
      lastStablePlaying = true;
      sync();
      startLoop();
    });
    v.addEventListener("pause", () => {
      if (performance.now() < (window.__substreamFsGuardUntil || 0) && wantPlayingAcrossFs) {
        return;
      }
      if (window.__substreamPipGuard?.isGuardingPause?.()) {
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
      if (typeof syncVideoSubtitleScale === "function" && cfg.overlayEl?.id === "liveSubtitleOverlay") {
        syncVideoSubtitleScale();
      }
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
    const sizeCtrl = cfg.sizeCtrl;
    if (sizeCtrl) {
      sizeCtrl.sliderEl?.addEventListener("input", (e) => {
        setScale(Number(e.target.value) / 100, { showFeedback: true });
      });
      sizeCtrl.downBtnEl?.addEventListener("click", () => adjustScale(-0.05));
      sizeCtrl.upBtnEl?.addEventListener("click", () => adjustScale(0.05));
      sizeCtrl.pctBtnEl?.addEventListener("click", () => setScale(getDefaultScale(), { showFeedback: true }));
    }

    const ov = cfg.overlayEl;
    if (ov) {
      applyLayout();
      if (!cfg.customHud) {
        ov.title = _tr("hud.caption.overlayTitle", "클릭: 번역/원문/원문+번역 전환 · 드래그: 위치 이동 · 휠: 글자 크기 · Shift+더블클릭/Shift+R: 초기화");
      }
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
          exitFullscreen({ restorePlayback: true });
        }
      });
      window.addEventListener("resize", applyLayout);
    }
  }

  return {
    sync,
    bindEvents,
    toggleFullscreen,
    exitFullscreen,
    nudgePosition,
    setScale,
    adjustScale,
    resetLayout,
    resetSizes,
    syncSizeUi,
    showHud,
    cycleDisplayMode,
    setDisplayMode,
    getDisplayMode: () => displayMode,
    getScalePercent: () => Math.max(60, Math.min(200, Math.round((Number(normalLayout.scale) || 1) * 100))),
  };
}

// ============================================================================
// 상단 모드 전환 및 시스템 상태 로드
// ============================================================================

const PLAYER_SETTINGS_STORAGE_KEY = "snapplayer.playerSettings.v1";
const LEGACY_PLAYER_SETTINGS_STORAGE_KEY = "substream.playerSettings.v1";

let _settingsModalDirty = false;
let _settingsModalLastReapplyScope = null;
const SETTINGS_PAGE_KEY = "snapplayer.settingsPage";

let _pipeFocusTimer = null;

function focusSettingsPipelineCard(cardId) {
  const card = el(cardId);
  if (!card) return;
  card.scrollIntoView({ behavior: "smooth", block: "nearest", inline: "nearest" });
  card.classList.remove("is-focus-pulse");
  // 연속 클릭 시 애니메이션 재트리거
  void card.offsetWidth;
  card.classList.add("is-focus-pulse");
  if (_pipeFocusTimer) clearTimeout(_pipeFocusTimer);
  _pipeFocusTimer = setTimeout(() => {
    card.classList.remove("is-focus-pulse");
  }, 1100);
}

function setSettingsModalTab(tabId = "subtitles") {
  const legacyTabMap = { quick: "subtitles", source: "subtitles", storage: "advanced" };
  const mappedTab = legacyTabMap[tabId] || tabId;
  const tabButton = [...document.querySelectorAll("[data-settings-tab]")]
    .find(btn => btn.dataset.settingsTab === mappedTab && !btn.hidden);
  const activeTab = tabButton?.dataset.settingsTab || "subtitles";
  const previousTab = el("settingsModal")?.dataset.activePage;
  document.querySelectorAll("[data-settings-tab]").forEach((btn) => {
    const active = btn.dataset.settingsTab === activeTab;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
    btn.tabIndex = active ? 0 : -1;
  });
  document.querySelectorAll("[data-settings-panel]").forEach((panel) => {
    panel.classList.toggle("is-active", panel.dataset.settingsPanel === activeTab);
  });
  el("settingsModal")?.classList.toggle("is-about-tab", activeTab === "about");
  const modal = el("settingsModal");
  if (modal) modal.dataset.activePage = activeTab;
  const title = el("settingsPageTitle");
  if (title) title.textContent = document.querySelector("[data-settings-tab].is-active")?.textContent.trim() || "";
  if (previousTab !== activeTab && el("settingsTabPanels")) el("settingsTabPanels").scrollTop = 0;
  try { localStorage.setItem(SETTINGS_PAGE_KEY, activeTab); } catch {}
  if (activeTab === "advanced") {
    void refreshModelsState();
    refreshSystemCacheStats();
  }
}

function syncSettingsControlMirrors() {
  const srcLang = el("playerSourceLang")?.value || "auto";
  const output = el("settingsPlayerTargetLang");
  if (output) output.value = el("playerTargetLang")?.value || "auto";
  const uiLangSel = el("settingsUiLang");
  if (uiLangSel && window.SnapI18n) {
    uiLangSel.value = window.SnapI18n.getUiLangPreference();
  }
  const ytTitleSel = el("settingsYoutubeTitleMode");
  if (ytTitleSel && window.SnapI18n) {
    ytTitleSel.value = window.SnapI18n.getYoutubeTitleMode();
  }
  const startupSel = el("settingsStartupView");
  if (startupSel) {
    startupSel.value = getStartupViewPreference();
  }
  const quickSource = el("quickPlayerSourceLang");
  if (quickSource && quickSource.options) {
    const srcOpts = el("playerSourceLang")?.options;
    if (srcOpts) {
      if (!quickSource.options.length) {
        for (const option of srcOpts) {
          const label = option.value === "auto"
            ? (window.SnapI18n?.t?.("lang.autoShort") || "자동 감지")
            : option.text;
          quickSource.add(new Option(label, option.value));
        }
      } else {
        for (let i = 0; i < Math.min(quickSource.options.length, srcOpts.length); i += 1) {
          const qOpt = quickSource.options[i];
          const sOpt = srcOpts[i];
          qOpt.text = sOpt.value === "auto"
            ? (window.SnapI18n?.t?.("lang.autoShort") || "자동 감지")
            : sOpt.text;
        }
      }
    }
    quickSource.value = srcLang;
  }

  const register = el("playerPreferredRegister")?.value || "auto";
  document.querySelectorAll("[data-register-choice]").forEach((btn) => {
    const active = btn.dataset.registerChoice === register;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });

  const hardsub = Boolean(el("playerPreferHardsubOcr")?.checked);
  const sidecar = Boolean(el("playerPreferSubtitles")?.checked);
  const srcPriority = hardsub ? "hardsub_ocr" : sidecar ? "sidecar" : "asr";
  document.querySelectorAll('input[name="playerSourcePriority"]').forEach((r) => {
    r.checked = r.value === srcPriority;
  });
  document.querySelectorAll("[data-quick-source]").forEach((btn) => {
    const active = btn.dataset.quickSource === srcPriority;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });

  syncSettingsTtsMirrors();
}

function syncSettingsTtsMirrors() {
  const liveEnabled = el("liveTtsEnabled");
  const liveEngine = el("liveTtsEngine");
  const liveVoice = el("liveTtsVoice");
  const liveSpeed = el("liveTtsSpeed");
  const isTtsOn = Boolean(liveEnabled?.checked);
  const activeEngine = normalizeTtsEngineChoice(liveEngine?.value || "supertonic");

  if (el("settingsTtsEnabled") && liveEnabled) {
    el("settingsTtsEnabled").checked = isTtsOn;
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
  const savedPrefs = loadTtsPrefs();
  if (el("settingsFemaleVoicePreset")) {
    el("settingsFemaleVoicePreset").value = savedPrefs.femaleVoice;
  }
  if (el("settingsMaleVoicePreset")) {
    el("settingsMaleVoicePreset").value = savedPrefs.maleVoice;
  }

  // 빠른 설정 팝오버(#playerQuickProfilePopover) 3단계 스피커 동기화
  if (el("quickTtsEnabledChk") && liveEnabled) {
    el("quickTtsEnabledChk").checked = isTtsOn;
  }
  syncPreserveBgmControls();
  if (el("quickTtsSubControls")) {
    el("quickTtsSubControls").classList.toggle("is-off", !isTtsOn);
  }
  document.querySelectorAll("[data-quick-tts-engine]").forEach((btn) => {
    const active = normalizeTtsEngineChoice(btn.dataset.quickTtsEngine) === activeEngine;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });
  if (el("quickTtsVoiceSelect") && liveVoice) {
    if (el("quickTtsVoiceSelect").innerHTML !== liveVoice.innerHTML) {
      el("quickTtsVoiceSelect").innerHTML = liveVoice.innerHTML;
    }
    el("quickTtsVoiceSelect").value = liveVoice.value;
  }
  if (el("quickTtsSpeedSelect") && liveSpeed) {
    el("quickTtsSpeedSelect").value = liveSpeed.value;
  }

  if (typeof syncTtsMixerUI === "function") {
    syncTtsMixerUI();
  }
  syncSettingsPipelineSummary();
  updateQuickProfileChipText();
}

function getShortLocalModelLabel(modelId) {
  const id = String(modelId || "").trim();
  const map = {
    "17slever17/translate-gemma-4-sub-e2b-GGUF": "E2B",
    "IndexTeam/Index-Translate-9B-GGUF": "Index-9B",
    "unsloth/gemma-3-12b-it-GGUF": "Gemma-12B",
    "bullerwins/translategemma-12b-it-GGUF": "TransGemma-12B",
  };
  if (map[id]) return map[id];
  const optText = el("playerLocalLlmModel")?.selectedOptions?.[0]?.textContent?.split("(")[0]?.trim();
  return optText || id || _tr("model.localLlmDefault", "로컬 LLM");
}

function findCatalogModelById(modelId) {
  if (!modelId || !state.modelsData || !Array.isArray(state.modelsData.models)) return null;
  return state.modelsData.models.find((m) => m.model_id === modelId) || null;
}

function findCatalogModelByPreset(presetId) {
  if (!presetId || !state.modelsData || !Array.isArray(state.modelsData.models)) return null;
  return state.modelsData.models.find((m) => m.preset_id === presetId) || null;
}

function _applyInstallBadgeToButton(btn, installedState, modelTitle = "", needsRuntime = false) {
  if (!btn) return;
  const isUnknown = installedState === null || installedState === undefined;
  const isInstalled = isUnknown ? true : Boolean(installedState);
  btn.classList.toggle("is-uninstalled", !isInstalled);
  btn.dataset.installed = isUnknown ? "unknown" : isInstalled ? "true" : "false";

  let badge = btn.querySelector(".model-inst-badge");
  if (isUnknown) {
    if (badge) badge.remove();
    return;
  }
  // 빠른 팝오버/설정 모달 모두 미설치 모델은 항상 '미설치' 배지로 명확히 구분,
  // 번역 프로필 버튼은 설치됨/미설치 둘 다 표기해 삭제된 모델과 즉시 대비되도록 함
  const showInstalledTag = Boolean(btn.dataset.translationProfile);
  if (!isInstalled || showInstalledTag) {
    if (!badge) {
      badge = document.createElement("span");
      badge.className = "model-inst-badge";
      btn.appendChild(badge);
    }
    badge.classList.toggle("is-installed", isInstalled);
    badge.classList.toggle("is-uninstalled", !isInstalled);
    badge.textContent = isInstalled
      ? _tr("model.badge.installed", "설치됨")
      : needsRuntime
      ? _tr("model.badge.runtimeMissing", "런타임 미설치")
      : _tr("model.badge.uninstalled", "미설치");
  } else if (badge) {
    badge.remove();
  }

  const displayTitle = modelTitle || _tr("model.genericName", "모델");
  if (needsRuntime) {
    btn.title = _tr("model.badge.titleRuntime", "{title} 모델 다운로드 완료 · Qwen3-TTS 런타임 필요", { title: displayTitle });
  } else if (!isInstalled) {
    btn.title = _tr("model.badge.titleMissing", "{title} 미설치 · 클릭 시 모델 관리에서 설치할 수 있습니다", { title: displayTitle });
  } else if (modelTitle) {
    btn.title = _tr("model.badge.titleInstalled", "{title} (설치됨)", { title: modelTitle });
  }
}

function syncModelInstallBadges() {
  const hasCatalog = Boolean(state.modelsData && Array.isArray(state.modelsData.models));
  const locTitle = (meta, fallback) =>
    (meta && window.SnapI18n?.localizeModel ? window.SnapI18n.localizeModel(meta).title : meta?.title) || fallback;

  // 1) 번역 프로필 버튼 (빠른 팝오버 + 설정 모달 STEP 2 공통)
  document.querySelectorAll("[data-translation-profile]").forEach((btn) => {
    const preset = TRANSLATION_OPTIMIZED_PRESETS[btn.dataset.translationProfile];
    if (!preset) return;
    if (!hasCatalog) {
      _applyInstallBadgeToButton(btn, null);
      return;
    }
    const meta = findCatalogModelById(preset.modelId);
    const installed = meta ? meta.installed !== false : null;
    _applyInstallBadgeToButton(btn, installed, locTitle(meta, preset.modelId));
  });

  // 2) 언어 · ASR 프리셋 버튼 (Parakeet v3 등 미설치 구분)
  document.querySelectorAll("[data-lang-profile]").forEach((btn) => {
    const presetId = btn.dataset.preset || "";
    if (!hasCatalog || !presetId) {
      _applyInstallBadgeToButton(btn, null);
      return;
    }
    const meta = findCatalogModelByPreset(presetId);
    const installed = meta ? meta.installed !== false : null;
    _applyInstallBadgeToButton(btn, installed, locTitle(meta, presetId));
  });

  // 3) 스피커 TTS 엔진 버튼 (Qwen3 / Qwen3 클론 로컬 모델 미설치 구분)
  document.querySelectorAll("[data-quick-tts-engine]").forEach((btn) => {
    const eng = normalizeTtsEngineChoice(btn.dataset.quickTtsEngine);
    if (eng === "supertonic" || eng === "edge_tts") {
      _applyInstallBadgeToButton(btn, null);
      return;
    }
    if (!hasCatalog) {
      _applyInstallBadgeToButton(btn, null);
      return;
    }
    const meta = findCatalogModelByPreset(eng);
    const installed = meta ? meta.installed !== false && meta.runtime_ready !== false : null;
    const needsRuntime = Boolean(meta?.installed && meta.runtime_ready === false);
    _applyInstallBadgeToButton(btn, installed, locTitle(meta, eng), needsRuntime);
  });

  updateQuickProfileChipText();
}

function syncSettingsPipelineSummary() {
  // 1단계: 음성인식 / 자막 소스 요약
  const asrSumEl = el("pipeSummaryAsr");
  if (asrSumEl) {
    const prio = document.querySelector('input[name="playerSourcePriority"]:checked')?.value || "asr";
    const modeLabel =
      prio === "sidecar"
        ? _tr("summary.pipeModeSidecar", "기존자막")
        : prio === "hardsub_ocr"
        ? _tr("summary.pipeModeOcr", "하드섭")
        : _tr("summary.pipeModeAsr", "ASR");
    const presetVal = el("playerAsrPreset")?.value || "accurate_v3";
    const asrShortMap = {
      accurate_v3: "Whisper v3",
      english_fast: "Parakeet v3",
      turbo: "Turbo",
      medium: "Medium",
      small: "Small",
      base: "Base",
    };
    const presetText = el("playerAsrPreset")?.selectedOptions?.[0]?.textContent?.split("(")[0]?.trim();
    const asrLabel = asrShortMap[presetVal] || presetText || presetVal;
    const langVal = el("playerSourceLang")?.value || "auto";
    const langMap = {
      auto: _tr("lang.autoWord", "자동"),
      mixed: _tr("lang.mixedShort", "혼용"),
      ja: _tr("lang.ja", "일본어"),
      en: _tr("lang.en", "영어"),
      zh: _tr("lang.zh", "중국어"),
      ko: _tr("lang.ko", "한국어"),
      es: _tr("lang.es", "스페인어"),
      fr: _tr("lang.fr", "프랑스어"),
      de: _tr("lang.de", "독일어"),
    };
    const langLabel = langMap[langVal] || langVal;
    asrSumEl.textContent = `${modeLabel} · ${asrLabel} (${langLabel})`;
  }

  // 2단계: 번역 모델 / 말투 요약
  const transSumEl = el("pipeSummaryTrans");
  const backend = el("playerTranslatorBackend")?.value || "llm_local";
  el("settingsPipeTransCard")?.classList.toggle("is-passthrough", backend === "passthrough");
  if (transSumEl) {
    if (backend === "passthrough") {
      transSumEl.textContent = _tr("summary.pipeTransOff", "번역 끔 (원문 표시)");
    } else {
      let modelLabel = _tr("summary.pipeLocalLlm", "로컬 LLM");
      if (backend === "openai_compat") {
        modelLabel = (el("playerLlmModel")?.value || _tr("summary.pipeExtLlm", "외부 LLM")).trim();
      } else {
        const localVal = state.localLlmModel || el("playerLocalLlmModel")?.value || "";
        modelLabel = getShortLocalModelLabel(localVal);
      }
      const regVal = el("playerPreferredRegister")?.value || "auto";
      const regMap = {
        auto: _tr("summary.pipeRegAuto", "자동말투"),
        casual: _tr("quick.regCasual", "반말"),
        polite: _tr("quick.regPolite", "해요체"),
        formal: _tr("summary.pipeRegFormal", "격식체"),
      };
      transSumEl.textContent = `${modelLabel} · ${regMap[regVal] || regVal}`;
    }
  }

  // 3단계: 스피커 / AI 더빙 요약
  const ttsSumEl = el("pipeSummaryTts");
  const ttsEnabled = Boolean((el("settingsTtsEnabled") || el("liveTtsEnabled"))?.checked);
  el("settingsPipeTtsCard")?.classList.toggle("is-tts-off", !ttsEnabled);
  if (ttsSumEl) {
    if (!ttsEnabled) {
      ttsSumEl.textContent = _tr("summary.pipeTtsOff", "더빙 끔 (자막 전용)");
    } else {
      const engVal = normalizeTtsEngineChoice(el("settingsTtsEngine")?.value || el("liveTtsEngine")?.value || "supertonic");
      const engMap = {
        supertonic: "Supertonic",
      };
      const voiceSel = el("settingsTtsVoice") || el("liveTtsVoice");
      const voiceVal = String(voiceSel?.value || "auto");
      const savedPrefs = loadTtsPrefs();
      const voiceRaw =
        voiceVal === "female"
          ? _tr("summary.pipeVoiceFemale", "여성({voice})", { voice: savedPrefs.femaleVoice })
          : voiceVal === "male"
            ? _tr("summary.pipeVoiceMale", "남성({voice})", { voice: savedPrefs.maleVoice })
            : _tr("summary.pipeVoiceAuto", "자동({female}/{male})", {
                female: savedPrefs.femaleVoice,
                male: savedPrefs.maleVoice,
              });
      const speedVal = (el("settingsTtsSpeed") || el("liveTtsSpeed"))?.value || "1.0";
      ttsSumEl.textContent = `${engMap[engVal] || engVal} · ${voiceRaw} (${speedVal}x)`;
    }
  }
}

function syncSettingsReapplyBar() {
  const hasPath = Boolean(state.liveVideoPath);
  const scope = _settingsModalLastReapplyScope;
  const canReapply = hasPath && Boolean(scope);
  const reapplyGroup = el("settingsReapplyGroup");
  if (reapplyGroup) reapplyGroup.classList.toggle("hidden", !canReapply);
  const quickReapply = el("quickReapplyVideoBtn");
  if (quickReapply) quickReapply.classList.toggle("hidden", !canReapply);
  const scopeLabel = el("settingsReapplyScopeLabel");
  if (scopeLabel) {
    scopeLabel.textContent =
      scope === "full_asr"
        ? _tr("settings.reapply.fullAsr", "자막 다시 생성")
        : _tr("settings.reapply.retranslate", "번역만 다시");
  }
  const noticeEl = el("settingsDirtyNotice");
  if (noticeEl) {
    noticeEl.classList.toggle("is-dirty", canReapply);
    if (canReapply) {
      noticeEl.textContent = _tr("settings.dirtyReapply", "설정 저장됨 · 현재 영상에 적용하려면 다시 처리하세요.");
    } else if (_settingsModalDirty) {
      noticeEl.textContent = _tr("settings.dirtySaved", "설정을 저장했습니다.");
    } else {
      noticeEl.textContent = _tr("settings.autoSaveNote", "모든 변경 사항은 즉시 자동 저장됩니다.");
    }
  }
}

const modalPreviousFocusMap = new Map();
const MODAL_STACK_TOP_TO_BOTTOM = [
  "appDialogModal",
  "playerDownloadsModal",
  "lexiconModal",
  "vocabularyModal",
  "reprocessModal",
  "modelManagerModal",
  "savedVideosModal",
  "settingsModal",
];

function rememberModalTriggerFocus(modalId) {
  const modal = el(modalId);
  const active = document.activeElement;
  if (active && modal && !modal.contains(active) && typeof active.focus === "function") {
    modalPreviousFocusMap.set(modalId, active);
  }
}

function restoreModalTriggerFocus(modalId) {
  const prev = modalPreviousFocusMap.get(modalId);
  modalPreviousFocusMap.delete(modalId);
  if (prev && prev.isConnected && typeof prev.focus === "function") {
    prev.focus();
  }
}

function getTopmostOpenModal() {
  for (const id of MODAL_STACK_TOP_TO_BOTTOM) {
    const node = el(id);
    if (node && !node.classList.contains("hidden")) return node;
  }
  return document.querySelector(".modal-backdrop:not(.hidden)") || null;
}

function getModalFocusableElements(modal) {
  if (!modal) return [];
  const selector = [
    'a[href]:not([tabindex="-1"])',
    'button:not(:disabled):not([tabindex="-1"])',
    'input:not(:disabled):not([type="hidden"]):not([tabindex="-1"])',
    'select:not(:disabled):not([tabindex="-1"])',
    'textarea:not(:disabled):not([tabindex="-1"])',
    '[tabindex]:not([tabindex="-1"])',
  ].join(",");
  return Array.from(modal.querySelectorAll(selector)).filter((node) => {
    if (node.closest(".hidden")) return false;
    if (typeof window.getComputedStyle === "function") {
      const style = window.getComputedStyle(node);
      if (style.display === "none" || style.visibility === "hidden") return false;
    }
    return true;
  });
}

function bindShortcutsReferenceFilter() {
  const panel = document.querySelector?.('[data-settings-panel="shortcuts"]');
  const input = el("shortcutsSearchInput");
  const clearBtn = el("shortcutsSearchClearBtn");
  const emptyMsg = el("shortcutsEmptyMsg");
  if (!panel || !input || panel.dataset.shortcutsBound === "1") return;
  panel.dataset.shortcutsBound = "1";

  let activeGroup = "all";

  const applyFilter = () => {
    const query = String(input.value || "").trim().toLowerCase();
    if (clearBtn) {
      clearBtn.classList.toggle("hidden", !query);
    }
    const groups = Array.from(panel.querySelectorAll?.(".shortcut-group-card") || []);
    let visibleItemsTotal = 0;
    for (const card of groups) {
      const groupName = String(card.dataset?.shortcutGroup || "");
      const groupMatched = activeGroup === "all" || activeGroup === groupName;
      let groupVisible = 0;
      const items = Array.from(card.querySelectorAll?.(".shortcut-item") || []);
      for (const item of items) {
        const haystack = `${item.textContent || ""} ${item.dataset?.shortcutKeywords || ""}`.toLowerCase();
        const itemMatched = groupMatched && (!query || haystack.includes(query));
        item.classList.toggle("hidden", !itemMatched);
        if (itemMatched) {
          groupVisible += 1;
          visibleItemsTotal += 1;
        }
      }
      card.classList.toggle("hidden", groupVisible === 0);
    }
    if (emptyMsg) {
      emptyMsg.classList.toggle("hidden", visibleItemsTotal > 0);
    }
  };

  input.addEventListener("input", applyFilter);
  clearBtn?.addEventListener("click", () => {
    input.value = "";
    applyFilter();
    input.focus();
  });
  panel.querySelectorAll?.("[data-shortcut-filter]")?.forEach((btn) => {
    btn.addEventListener("click", () => {
      activeGroup = String(btn.dataset?.shortcutFilter || "all");
      panel.querySelectorAll?.("[data-shortcut-filter]")?.forEach((chip) => {
        const on = chip === btn;
        chip.classList.toggle("is-active", on);
        chip.setAttribute("aria-pressed", String(on));
      });
      applyFilter();
    });
  });
  applyFilter();
}

bindShortcutsReferenceFilter();

function openSettingsModal(initialTab = null) {
  closeAllToolbarDropdowns();
  const modal = el("settingsModal");
  if (!modal) return;
  rememberModalTriggerFocus("settingsModal");
  syncSettingsControlMirrors();
  syncLangProfileButtons();
  updatePlayerSettingSummary();
  syncSettingsReapplyBar();
  modal.classList.remove("hidden");
  let lastPage = null;
  try { lastPage = localStorage.getItem(SETTINGS_PAGE_KEY); } catch {}
  setSettingsModalTab(initialTab || lastPage || "subtitles");
  modal.querySelector("[data-settings-tab].is-active")?.focus();
  el("tabSettingsBtn")?.classList.add("is-active");
}

function closeSettingsModal() {
  el("settingsModal")?.classList.add("hidden");
  el("tabSettingsBtn")?.classList.remove("is-active");
  restoreModalTriggerFocus("settingsModal");
}

function switchMode(mode) {
  if (mode === "settings") {
    openSettingsModal();
    return;
  }
  state.mode = "player";
  el("playerWorkspace")?.classList.remove("hidden");
  el("batchWorkspace")?.classList.add("hidden");
  el("tabPlayerBtn")?.classList.add("active");
  el("tabBatchBtn")?.classList.remove("active");
  if (el("modeBadge")) {
    el("modeBadge").textContent = _tr("app.modeBadge", "실시간 플레이어");
  }
  syncAppShellWideClass();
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
    titleKey: "trans.preset.e2bToastTitle",
    toastTitle: "E2B 초고속 · 더빙 최적화 적용",
    descKey: "trans.preset.e2bToastDesc",
    toastDesc: "TranslateGemma E2B · 1줄 단위(그룹=1) · Reflection OFF",
  },
  index9b_balanced: {
    backend: "llm_local",
    modelId: "IndexTeam/Index-Translate-9B-GGUF",
    reflectionPass: false,
    titleKey: "trans.preset.9bToastTitle",
    toastTitle: "Index-Translate 9B 고속 · 정확 최적화 적용",
    descKey: "trans.preset.9bToastDesc",
    toastDesc: "Index-Translate 9B(Q4_K_M) · 4줄 문맥 · Reflection OFF · 일/영/중 고속 번역",
  },
  gemma12b_balanced: {
    backend: "llm_local",
    modelId: "unsloth/gemma-3-12b-it-GGUF",
    reflectionPass: false,
    titleKey: "trans.preset.12bToastTitle",
    toastTitle: "Gemma-3 12B 정밀 · 균형 최적화 적용",
    descKey: "trans.preset.12bToastDesc",
    toastDesc: "Gemma-3 12B · 4줄 문맥 · Reflection OFF · 자연스러운 문장 번역",
  },
};

function syncTranslationProfileButtons() {
  const backend = el("playerTranslatorBackend")?.value || "llm_local";
  const modelId = state.localLlmModel || el("playerLocalLlmModel")?.value || "";
  const reflectionPass = Boolean(el("playerReflectionPass")?.checked);
  document.querySelectorAll("[data-translation-profile]").forEach((btn) => {
    const preset = TRANSLATION_OPTIMIZED_PRESETS[btn.dataset.translationProfile];
    const active = Boolean(
      preset &&
        backend === preset.backend &&
        modelId === preset.modelId &&
        reflectionPass === preset.reflectionPass
    );
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });
}

function applyTranslationProfile(profileId) {
  const preset = TRANSLATION_OPTIMIZED_PRESETS[profileId];
  if (!preset) return;
  const presetTitle = _tr(preset.titleKey, preset.toastTitle);
  const presetDesc = _tr(preset.descKey, preset.toastDesc);
  const modelMeta = findCatalogModelById(preset.modelId);
  if (modelMeta && modelMeta.installed === false) {
    showToast(
      _tr("modelMgr.uninstalledToastTitle", "{title} — 미설치 모델", { title: presetTitle }),
      _tr("modelMgr.uninstalledToastBody", "모델 관리 창에서 먼저 다운로드한 뒤 선택해 주세요."),
      true
    );
    closeAllToolbarDropdowns();
    if (typeof openModelManagerModal === "function") {
      openModelManagerModal();
    }
    return;
  }
  if (el("playerTranslatorBackend")) {
    el("playerTranslatorBackend").value = preset.backend;
    updatePlayerTranslatorFields();
  }
  state.localLlmModel = preset.modelId;
  renderLocalModelOptions();
  if (el("playerReflectionPass")) el("playerReflectionPass").checked = preset.reflectionPass;
  onPlayerSettingChanged();
  showToast(presetTitle, presetDesc);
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
  syncModelInstallBadges();
}

function renderAutoRoutingBar() {
  const bar = el("playerAutoRouteBar");
  if (!bar) return;
  const langVal = el("playerSourceLang")?.value || "auto";
  const presetVal = el("playerAsrPreset")?.value || "accurate_v3";
  const isAutoSmart = langVal === "auto" && presetVal === "accurate_v3";
  bar.classList.toggle("hidden", !isAutoSmart);
  if (!isAutoSmart) {
    bar.innerHTML = "";
    return;
  }
  const routing = state.autoRouting || {};
  const jaSelVal = el("playerAutoSmartJaPreset")?.value || routing.ja_effective_preset || routing.ja_preset || "accurate_v3";
  const parakeetMeta = findCatalogModelByPreset("english_fast");
  const parakeetReady = parakeetMeta ? Boolean(parakeetMeta.installed) : (routing.parakeet_ready !== false);
  const enLabel = parakeetReady ? _tr("autoRoute.parakeet", "Parakeet v3 (무VRAM)") : "Large-v3";
  const jaMap = {
    accurate_v3: "Large-v3",
    anime_whisper: "Anime-Whisper",
  };
  const jaMeta = jaSelVal !== "accurate_v3" ? findCatalogModelByPreset(jaSelVal) : null;
  const jaEffective = jaMeta && jaMeta.installed === false
    ? _tr("autoRoute.largeFallback", "Large-v3 (폴백)")
    : (jaMap[jaSelVal] || "Large-v3");

  bar.innerHTML = "";
  const title = document.createElement("span");
  title.className = "auto-route-title";
  title.textContent = _tr("autoRoute.title", "자동 라우팅");
  bar.appendChild(title);

  const items = [{ lang: _tr("autoRoute.enEuro", "영·유럽어"), model: enLabel, zeroVram: parakeetReady }];
  if (jaEffective === "Anime-Whisper") {
    items.push({ lang: _tr("lang.ja", "일본어"), model: jaEffective, zeroVram: false });
    items.push({ lang: _tr("autoRoute.otherLangs", "기타 다국어"), model: "Large-v3", zeroVram: false });
  } else {
    items.push({ lang: _tr("autoRoute.jaOtherLangs", "일본어·다국어"), model: jaEffective, zeroVram: false });
  }
  items.forEach((it) => {
    const chip = document.createElement("span");
    chip.className = `auto-route-chip${it.zeroVram ? " is-zero-vram" : ""}`;
    chip.innerHTML = `${it.lang} → <strong>${it.model}</strong>`;
    bar.appendChild(chip);
  });
}

function updatePlayerPresetDescription() {
  const key = el("playerAsrPreset")?.value;
  const rawInfo = state.presets[key];
  const info = rawInfo && window.SnapI18n?.localizeAsrPreset ? window.SnapI18n.localizeAsrPreset(key, rawInfo) : rawInfo;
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
        specs.push({ text: _tr("preset.spec.recommended", "추천 프리셋"), cls: "pill ok" });
      }
      specs.push(
        info.word_timestamps !== false
          ? { text: _tr("preset.spec.wordSync", "단어 단위 정밀 싱크"), cls: "pill ok" }
          : { text: _tr("preset.spec.sentSync", "문장 단위 싱크"), cls: "pill" }
      );
      const modelMeta = getModelMetaByPresetMap().get(key);
      if (modelMeta) {
        if (modelMeta.download_state === "downloading") {
          specs.push({ text: _tr("preset.spec.downloading", "모델 다운로드 중"), cls: "pill warn" });
        } else if (modelMeta.installed) {
          specs.push({ text: _tr("preset.spec.installedGb", "설치됨 ({gb} GB)", { gb: modelMeta.installed_gb }), cls: "pill ok" });
        } else {
          specs.push({ text: _tr("preset.spec.missingGb", "미설치 · 자동다운로드 (~{gb} GB)", { gb: modelMeta.approx_gb }), cls: "pill warn" });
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
  renderAutoRoutingBar();
  syncLangProfileButtons();
}

function updatePlayerSettingSummary() {
  const btn = el("playerSettingSummaryBtn");
  const langMap = {
    ja: _tr("lang.ja", "일본어"),
    en: _tr("lang.en", "영어"),
    zh: _tr("lang.zh", "중국어"),
    ko: _tr("lang.ko", "한국어"),
    es: _tr("lang.es", "스페인어"),
    fr: _tr("lang.fr", "프랑스어"),
    de: _tr("lang.de", "독일어"),
    auto: _tr("lang.autoSmart", "자동 스마트"),
    mixed: _tr("lang.mixed", "다국어 혼용"),
  };
  const langCode = el("playerSourceLang")?.value || "auto";
  const detectedCode = String(state.liveDetectedLanguage || "").trim().toLowerCase();
  let langLabel = langMap[langCode] || langCode;
  if (langCode === "auto" && detectedCode && detectedCode !== "auto") {
    const detName = langMap[detectedCode] || detectedCode.toUpperCase();
    langLabel = _tr("summary.langAutoDet", "자동 ({lang})", { lang: detName });
  }

  const configuredPresetKey = el("playerAsrPreset")?.value || "accurate_v3";
  const presetKey =
    langCode === "auto" && configuredPresetKey === "accurate_v3" && state.liveResolvedAsrPreset
      ? state.liveResolvedAsrPreset
      : configuredPresetKey;
  const rawPresetInfo = state.presets[presetKey];
  const presetInfo = rawPresetInfo && window.SnapI18n?.localizeAsrPreset
    ? window.SnapI18n.localizeAsrPreset(presetKey, rawPresetInfo)
    : rawPresetInfo;
  const presetShortMap = {
    accurate_v3:
      langCode === "auto" && !state.liveResolvedAsrPreset
        ? _tr("summary.modelAuto", "모델 자동")
        : _tr("summary.largeV3", "Large-v3 통합"),
    english_fast: _tr("summary.parakeetNoVram", "Parakeet 무VRAM"),
    realtime_turbo: _tr("summary.turboFast", "Turbo 고속"),
    anime_whisper: "Anime-Whisper",
  };
  const presetLabel =
    presetShortMap[presetKey] || presetInfo?.short_label || (presetInfo ? presetInfo.label.split("(")[0].trim() : presetKey);

  const summaryTextEl = el("playerSettingSummaryText");
  const text = `${langLabel} · ${presetLabel}`;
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
  syncSettingsPipelineSummary();
  updateQuickProfileChipText();
}

function updateQuickProfileChipText() {
  const quickChipText = el("playerQuickProfileChipText");
  if (!quickChipText) return;

  // 1) 영상 언어 + 말투 (일반인이 한눈에 읽기 쉬운 표기)
  const langCode = el("playerSourceLang")?.value || "auto";
  const detectedCode = String(state.liveDetectedLanguage || "").trim().toLowerCase();
  const langShortMap = {
    auto: _tr("lang.autoWord", "자동"),
    mixed: _tr("lang.mixedShort", "혼용"),
    ja: _tr("lang.ja", "일본어"),
    en: _tr("lang.en", "영어"),
    zh: _tr("lang.zh", "중국어"),
    ko: _tr("lang.ko", "한국어"),
    es: _tr("lang.es", "스페인어"),
    fr: _tr("lang.fr", "프랑스어"),
    de: _tr("lang.de", "독일어"),
  };
  let langShort = langShortMap[langCode] || langCode;
  if (langCode === "auto" && detectedCode && detectedCode !== "auto") {
    langShort = langShortMap[detectedCode] || detectedCode.toUpperCase();
  }
  const koOutBadge =
    langShortMap[resolvePlayerTargetLangForSource(langCode === "auto" ? detectedCode : langCode)] ||
    _tr("lang.ko", "한국어");
  const quickBtn = el("playerQuickProfileBtn");
  if (quickBtn) {
    quickBtn.title = state.liveLangDetectDetail
      ? _tr("quick.btnTitleDetected", "영상 언어 · 번역 말투 · AI 더빙 설정 (감지됨: {detail})", {
          detail: state.liveLangDetectDetail,
        })
      : _tr("quick.btnTitle", "영상 언어 · 번역 말투 · AI 더빙 설정");
  }

  quickChipText.textContent = `${langShort} → ${koOutBadge}`;
}

function normalizeComparableSubtitleText(text) {
  return String(text || "").replace(/\s+/g, " ").trim();
}

function resolveDefaultTargetLang() {
  return window.SnapI18n?.getDefaultOutputLang?.() || state.systemTargetLang || "ko";
}

function getEffectiveKoreanTargetLang() {
  const rawOut = String(el("playerTargetLang")?.value || "auto").trim().toLowerCase();
  if (rawOut && rawOut !== "auto") return rawOut;
  const enabled = Boolean(el("playerKoreanForeignEnabled")?.checked);
  if (!enabled) return "ko";
  return String(el("playerKoreanForeignLang")?.value || "en").split("-")[0].trim().toLowerCase() || "en";
}

function resolvePlayerTargetLangForSource(srcLang) {
  const output = el("playerTargetLang");
  const rawOut = String(output?.value || "auto").trim().toLowerCase();
  if (rawOut && rawOut !== "auto") return rawOut;
  const baseSrc = String(srcLang || "").split("-")[0].trim().toLowerCase();
  const sysOut = resolveDefaultTargetLang();
  if (baseSrc === "ko") {
    return sysOut === "ko" ? getEffectiveKoreanTargetLang() : sysOut;
  }
  return sysOut;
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
    { value: "fixed:ko", label: _tr("sum.optFixedKo", "요약: 한국어 고정") },
    { value: "fixed:en", label: _tr("sum.optFixedEn", "요약: 영어 고정 (en)") },
    { value: "fixed:ja", label: _tr("sum.optFixedJa", "요약: 일본어 고정 (ja)") },
    { value: "fixed:zh", label: _tr("sum.optFixedZh", "요약: 중국어 고정 (zh)") },
    { value: "fixed:es", label: _tr("sum.optFixedEs", "요약: 스페인어 고정 (es)") },
    { value: "fixed:fr", label: _tr("sum.optFixedFr", "요약: 프랑스어 고정 (fr)") },
    { value: "fixed:de", label: _tr("sum.optFixedDe", "요약: 독일어 고정 (de)") },
    { value: "output", label: _tr("sum.optOutput", "요약: 출력언어 ({code})", { code: outCode }) },
  ];
  const optHtml = opts
    .map(
      (o) =>
        `<option value="${escapeHtml(o.value)}"${o.value === currentVal ? " selected" : ""}>${escapeHtml(o.label)}</option>`
    )
    .join("");
  return `<select class="summary-lang-select" aria-label="${escapeHtml(_tr("sum.langSelectAria", "요약 정리 언어 설정"))}" title="${escapeHtml(_tr("sum.langSelectTitle", "특정 언어 고정 또는 자막 출력 언어 선택"))}">${optHtml}</select>`;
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
const DEFAULT_SUBTITLE_BG_OPACITY = 50;
const DEFAULT_SUBTITLE_OUTLINE = "none";
const DEFAULT_SUBTITLE_FONT = "suite";

const SUBTITLE_FONT_MAP = {
  pretendard: "var(--sub-font-pretendard)",
  nanum_square_neo: "var(--sub-font-nanum-square-neo)",
  suite: "var(--sub-font-suite)",
  suit: "var(--sub-font-suit)",
  maruburi: "var(--sub-font-maruburi)",
};

function normalizeSubtitleHexColor(rawColor) {
  const clean = String(rawColor || "").trim().toLowerCase();
  return /^#[0-9a-f]{6}$/.test(clean) ? clean : DEFAULT_SUBTITLE_TRANSLATED_COLOR;
}

function normalizeSubtitleBgOpacity(rawOpacity) {
  const opacity = Number(rawOpacity ?? DEFAULT_SUBTITLE_BG_OPACITY);
  return Number.isFinite(opacity) ? Math.max(0, Math.min(100, Math.round(opacity))) : DEFAULT_SUBTITLE_BG_OPACITY;
}

function normalizeSubtitleOutline(rawOutline) {
  const clean = String(rawOutline || "").trim().toLowerCase();
  return clean === "strong" || clean === "normal" || clean === "none" ? clean : DEFAULT_SUBTITLE_OUTLINE;
}

function normalizeSubtitleFont(rawFont) {
  const clean = String(rawFont || "").trim().toLowerCase();
  return Object.prototype.hasOwnProperty.call(SUBTITLE_FONT_MAP, clean) ? clean : DEFAULT_SUBTITLE_FONT;
}

function applySubtitleFontSetting(fontKey = null) {
  const resolved = normalizeSubtitleFont(fontKey ?? document.documentElement.dataset.subFont);
  document.documentElement.dataset.subFont = resolved;
  document.documentElement.style.setProperty("--sub-font-family", SUBTITLE_FONT_MAP[resolved]);

  const hudSelect = el("liveHudSubFontSelect");
  if (hudSelect && hudSelect.value !== resolved) {
    hudSelect.value = resolved;
  }
  document.querySelectorAll(".sub-font-chip[data-sub-font]").forEach((btn) => {
    const active = btn.dataset.subFont === resolved;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });
}

function applySubtitleStyleSettings(bgOpacity = null, outlineStyle = null) {
  const slider = el("playerSubBgOpacity");
  const opacity = normalizeSubtitleBgOpacity(bgOpacity ?? slider?.value);
  const resolvedOutline = normalizeSubtitleOutline(outlineStyle ?? document.documentElement.dataset.subOutline);
  document.documentElement.style.setProperty("--sub-bg-opacity", String(opacity / 100));
  document.documentElement.dataset.subOutline = resolvedOutline;

  if (slider) slider.value = String(opacity);
  const opacityLabel = el("playerSubBgOpacityValue");
  if (opacityLabel) opacityLabel.textContent = `${opacity}%`;
  document.querySelectorAll(".sub-style-chip[data-sub-outline]").forEach((btn) => {
    const active = btn.dataset.subOutline === resolvedOutline;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });
}

function applyPlayerDisplaySettings(saved) {
  const legacyOpacity = saved.subBgStyle === "clear" ? 0 : DEFAULT_SUBTITLE_BG_OPACITY;
  applySubtitleStyleSettings(saved.subBgOpacity ?? legacyOpacity, saved.subOutlineStyle || DEFAULT_SUBTITLE_OUTLINE);
  applySubtitleFontSetting(saved.subFont || DEFAULT_SUBTITLE_FONT);
  const showBgmStatus = el("settingsShowBgmStatusChip");
  if (showBgmStatus) showBgmStatus.checked = saved.showBgmStatusChip !== false;
  syncPreserveBgmControls();
}

function syncSubSizePresetButtons() {
  const curPct = Math.round(Number(el("liveSubSizeSlider")?.value || 100));
  const previewScale = Math.max(0.82, Math.min(1.18, curPct / 100));
  document.documentElement.style.setProperty("--preview-sub-scale", previewScale.toFixed(2));
  document.querySelectorAll(".sub-style-chip[data-sub-size-preset]").forEach((btn) => {
    const targetPct = Math.round(Number(btn.dataset.subSizePreset || 100));
    const active = Math.abs(curPct - targetPct) <= 2;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });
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
      outputLang: el("playerTargetLang")?.value === "auto"
        ? "auto"
        : (el("playerTargetLang")?.dataset.explicit === "true" ? el("playerTargetLang").value : ""),
      koreanForeignEnabled: Boolean(el("playerKoreanForeignEnabled")?.checked ?? false),
      koreanForeignLang: el("playerKoreanForeignLang")?.value || "en",
      subTranslatedColor: normalizeSubtitleHexColor(el("playerSubColorPicker")?.value),
      subColorBilingualOnly: Boolean(el("playerSubColorBilingualOnly")?.checked ?? true),
      subBgOpacity: normalizeSubtitleBgOpacity(el("playerSubBgOpacity")?.value),
      subOutlineStyle: normalizeSubtitleOutline(document.documentElement.dataset.subOutline),
      subFont: normalizeSubtitleFont(document.documentElement.dataset.subFont),
      showBgmStatusChip: el("settingsShowBgmStatusChip")?.checked ?? true,
      autoLangPreset: Boolean(el("playerAutoLangPreset")?.checked ?? true),
      autoLangDefaultApplied: true,
      autoUnifiedDefaultApplied: true,
      translatorBackend: el("playerTranslatorBackend")?.value || "llm_local",
      localLlmModel: state.localLlmModel,
      useSavedState: Boolean(el("playerUseSavedState")?.checked ?? true),
      youtubeTrackPolicy: el("playerYoutubeTrackPolicy")?.value || "auto",
      llmBaseUrl: el("playerLlmBaseUrl")?.value || "",
      llmModel: el("playerLlmModel")?.value || "",
      glossary: el("playerGlossary")?.value || "",
      autoGlossary: Boolean(el("playerAutoGlossary")?.checked ?? true),
      reflectionPass: Boolean(el("playerReflectionPass")?.checked ?? false),
      selectiveReflection: Boolean(el("playerSelectiveReflection")?.checked ?? true),
      preferSubtitles: Boolean(el("playerPreferSubtitles")?.checked ?? false),
      preferHardsubOcr: Boolean(el("playerPreferHardsubOcr")?.checked ?? false),
      hardsubBand: el("playerHardsubBand")?.value || "auto",
      preferredRegister: el("playerPreferredRegister")?.value || "auto",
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
    // 기존 수동 '영·유럽어 고속(en + english_fast)' 포함 중복 옵션을 통합 '자동 스마트(auto)'로 일원화
    const output = el("playerTargetLang");
    if (output && saved.outputLang && saved.outputLang !== "auto" && output.options && [...output.options].some(option => option.value === saved.outputLang)) {
      output.value = saved.outputLang;
      output.dataset.explicit = "true";
    } else if (output) {
      delete output.dataset.explicit;
      output.value = output.options && [...output.options].some(option => option.value === "auto") ? "auto" : resolveDefaultTargetLang();
    }
    const legacyPreset = saved.asrPreset;
    const shouldMigrateToAuto =
      (!saved.autoLangDefaultApplied &&
        (!legacyPreset || legacyPreset === "accurate_v3" || legacyPreset === "english_fast")) ||
      (!saved.autoUnifiedDefaultApplied &&
        saved.sourceLang === "en" &&
        (!legacyPreset || legacyPreset === "english_fast"));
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
    if (typeof saved.useSavedState === "boolean" && el("playerUseSavedState")) {
      el("playerUseSavedState").checked = saved.useSavedState;
    }
    if (el("playerYoutubeTrackPolicy")) {
      const pol = String(saved.youtubeTrackPolicy || "auto").trim().toLowerCase();
      el("playerYoutubeTrackPolicy").value = pol === "ai" || pol === "prompt" ? pol : "auto";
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
    if (typeof saved.autoGlossary === "boolean" && el("playerAutoGlossary")) {
      el("playerAutoGlossary").checked = saved.autoGlossary;
    }
    if (typeof saved.reflectionPass === "boolean" && el("playerReflectionPass")) {
      el("playerReflectionPass").checked = saved.reflectionPass;
    }
    if (typeof saved.selectiveReflection === "boolean" && el("playerSelectiveReflection")) {
      el("playerSelectiveReflection").checked = saved.selectiveReflection;
    }
    if (typeof saved.preferSubtitles === "boolean" && el("playerPreferSubtitles")) {
      el("playerPreferSubtitles").checked = saved.preferSubtitles;
    }
    if (typeof saved.preferHardsubOcr === "boolean" && el("playerPreferHardsubOcr")) {
      el("playerPreferHardsubOcr").checked = saved.preferHardsubOcr;
    }
    if (saved.hardsubBand && el("playerHardsubBand")) {
      el("playerHardsubBand").value = saved.hardsubBand;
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
    applyPlayerDisplaySettings(saved);
    syncSubSizePresetButtons();
    syncSettingsControlMirrors();
  } catch {
    // 손상된 로컬 스토리지 무시
  }
}

function updateSystemGpuMemory(used, total) {
  const memory = el("settingsGpuMemory");
  if (memory && total > 0) {
    const text = `${used ?? "—"} / ${total} MB`;
    if (memory.textContent !== text) memory.textContent = text;
  }
}

function syncLiveCudaNotice() {
  el("liveCudaNotice")?.classList.toggle("hidden", !state.liveWorkActive || systemCudaAvailable !== false);
}

function updateSystemInfo(data) {
  const gpu = data.gpu;
  systemCudaAvailable = gpu?.cuda_available ?? null;
  systemFfmpegAvailable = data.ffmpeg_available ?? null;
  const name = el("settingsGpuName");
  if (name) {
    name.textContent = systemCudaAvailable === true
      ? gpu.device_name || _tr("sys.cudaReady", "CUDA 사용 가능")
      : systemCudaAvailable === false
      ? _tr("status.cudaMissing", "CUDA 미감지")
      : _tr("sys.unknown", "확인할 수 없음");
  }
  const memory = el("settingsGpuMemory");
  if (memory) memory.textContent = "—";
  updateSystemGpuMemory(gpu?.used_vram_mb, gpu?.total_vram_mb);
  const ffmpeg = el("settingsFfmpegStatus");
  if (ffmpeg) {
    ffmpeg.textContent =
      systemFfmpegAvailable === null
        ? _tr("sys.unknown", "확인할 수 없음")
        : systemFfmpegAvailable
        ? _tr("sys.available", "사용 가능")
        : _tr("sys.missing", "미감지");
  }
  syncLiveCudaNotice();
}

async function checkFfmpegFor(action, { notify = true } = {}) {
  if (systemFfmpegAvailable !== false) return true;
  try {
    const response = await fetch("/api/system/status");
    if (response.ok) updateSystemInfo(await response.json());
  } catch {
    // 이전 검사 결과 사용
  }
  if (systemFfmpegAvailable !== false) return true;
  if (notify) {
    showToast(
      _tr("toast.ffmpegNeedTitle", "FFmpeg가 필요합니다"),
      _tr("toast.ffmpegNeedBody", "{action}을 하려면 FFmpeg를 설치하고 PATH에 추가하거나 FFMPEG_BIN을 설정해 주세요.", { action }),
      true
    );
  }
  return false;
}

function formatRuntimeCodeRevisionText(runtime) {
  if (!runtime || typeof runtime !== "object") return "—";
  const tr = (key, fallback) => (window?.SnapI18n?.t ? window.SnapI18n.t(key) : fallback);
  const uiRev = String(runtime.ui_rev || "").slice(0, 6) || "—";
  const srvRev = String(runtime.server_rev || "").slice(0, 6) || "—";
  const flags = [];
  if (runtime.launcher_restart_needed) flags.push(tr("about.rev.launcher", "런처 --restart 필요"));
  if (runtime.server_restart_needed) flags.push(tr("about.rev.server", "서버 재시작 필요"));
  if (runtime.ui_reload_needed) flags.push(tr("about.rev.ui", "화면 새로고침 필요"));
  const statusTag = flags.length ? flags.join(" · ") : tr("about.rev.latest", "최신 일치");
  return `UI ${uiRev} · Server ${srvRev} (${statusTag})`;
}

let _lastRuntimeAboutInfo = null;
function updateAboutRuntimeInfo(runtime) {
  if (runtime && typeof runtime === "object") {
    _lastRuntimeAboutInfo = runtime;
  } else {
    runtime = _lastRuntimeAboutInfo;
  }
  if (!runtime || typeof runtime !== "object") return;
  const pidEl = el("settingsRuntimePid");
  if (pidEl) {
    pidEl.textContent = runtime.pid ? String(runtime.pid) : "—";
  }
  const startedEl = el("settingsServerStartedAt");
  if (startedEl) {
    if (runtime.started_at) {
      const parsed = Date.parse(runtime.started_at);
      const localeTag = window?.SnapI18n?.getDateLocale?.() || "ko-KR";
      startedEl.textContent = Number.isFinite(parsed)
        ? new Date(parsed).toLocaleString(localeTag)
        : String(runtime.started_at);
    } else {
      startedEl.textContent = "—";
    }
  }
  const revEl = el("settingsCodeRevision");
  if (revEl) {
    revEl.textContent = formatRuntimeCodeRevisionText(runtime);
  }
}

async function loadSystemStatus() {
  try {
    const res = await fetch("/api/system/status");
    const data = await res.json();

    updateSystemInfo(data);
    updateAboutRuntimeInfo(data.runtime);
    if (typeof window.__snapFinalizeDevReloadCheck === "function") {
      window.__snapFinalizeDevReloadCheck(data.runtime);
    }
    const versionLabel = el("settingsAppVersion");
    if (versionLabel && data.app_version) versionLabel.textContent = `v${data.app_version}`;

    const wjavPill = el("wjavPill");
    if (wjavPill) {
      wjavPill.textContent = data.whisperjav_cli_available
        ? _tr("sys.wjavCliDetected", "WhisperJAV CLI 감지됨")
        : _tr("sys.wjavBuiltinPreset", "내장 WhisperJAV 프리셋 사용");
      wjavPill.className = data.whisperjav_cli_available ? "pill ok" : "pill";
    }

    state.presets = data.presets || {};
    state.autoRouting = data.auto_routing || null;
    if (data.recommended_preset_by_lang) {
      state.recommendedPresetByLang = data.recommended_preset_by_lang;
    }
    if (el("playerAutoSmartJaPreset")) {
      const jaPref =
        (data.auto_routing && data.auto_routing.ja_preset)
        || (data.defaults && data.defaults.auto_smart_ja_preset)
        || "accurate_v3";
      el("playerAutoSmartJaPreset").value = jaPref;
      if (!el("playerAutoSmartJaPreset").value) {
        el("playerAutoSmartJaPreset").value = "accurate_v3";
      }
    }
    state.defaultAsrPreset = (data.defaults && data.defaults.asr_preset) || "accurate_v3";
    if (data.defaults && data.defaults.system_target_lang) {
      state.systemTargetLang = String(data.defaults.system_target_lang).trim().toLowerCase();
    }
    if (data.defaults && data.defaults.source_lang) {
      if (el("sourceLang")) el("sourceLang").value = data.defaults.source_lang;
      if (el("playerSourceLang")) el("playerSourceLang").value = data.defaults.source_lang;
    }
    renderPresetOptions();
    [el("asrPreset"), el("playerAsrPreset")].forEach((sel) => {
      if (sel) sel.value = state.defaultAsrPreset;
    });
    if (typeof updatePresetDescription === "function") updatePresetDescription();

    if (data.defaults.local_llm_model) {
      state.localLlmModel = data.defaults.local_llm_model;
      state.defaultLocalLlmModel = data.defaults.local_llm_model;
    }
    if (data.defaults.translator) {
      if (el("translatorBackend")) el("translatorBackend").value = data.defaults.translator;
      if (el("playerTranslatorBackend")) el("playerTranslatorBackend").value = data.defaults.translator;
    }
    if (el("llmBaseUrl")) el("llmBaseUrl").value = data.defaults.llm_base_url || "http://localhost:11434/v1";
    if (el("llmModel")) el("llmModel").value = data.defaults.llm_model || "qwen2.5:14b";
    if (el("playerLlmBaseUrl")) el("playerLlmBaseUrl").value = data.defaults.llm_base_url || "http://localhost:11434/v1";
    if (el("playerLlmModel")) el("playerLlmModel").value = data.defaults.llm_model || "qwen2.5:14b";

    loadSavedPlayerSettings();
    syncSettingsControlMirrors();
    if (typeof updateTranslatorFields === "function") updateTranslatorFields();
    updatePlayerTranslatorFields();
    updatePlayerPresetDescription();
    syncBufferModeSelection();
    updatePlayerSettingSummary();

    refreshModelsState(false);
  } catch {
    updateSystemInfo({});
  }
}

const batchOverlayCtrl = el("videoPreview")
  ? createOverlayController({
      videoEl: el("videoPreview"),
      stageEl: el("videoStage"),
      overlayEl: el("subtitleOverlay"),
      speakerEl: el("overlaySpeaker"),
      koEl: el("overlayKo"),
      srcEl: el("overlaySrc"),
      enabledEl: el("overlayEnabled"),
      modeButtonsEl: el("overlayMode"),
      modeStorageKey: "substream.overlayMode.preview.v1",
      sizeCtrl: {
        wrapEl: el("batchSubSizeCtrl"),
        sliderEl: el("batchSubSizeSlider"),
        pctBtnEl: el("batchSubSizePctBtn"),
        downBtnEl: el("batchSubSizeDownBtn"),
        upBtnEl: el("batchSubSizeUpBtn"),
      },
      fullscreenBtnEl: el("fullscreenStageBtn"),
      getSegments: () => state.segments,
      isVisible: () => Boolean(el("previewBox") && !el("previewBox").classList.contains("hidden")),
      onActiveSegment: (segIndex, meta = null) => {
        updateSegmentHighlightClasses({
          containerEl: el("subtitleBody"),
          itemSelector: "tr",
          activeKey: "activeSegIndex",
          recentKey: "recentSegIndex",
          segIndex,
          meta,
          segmentsList: meta?.segmentsList || state.segments,
        });
      },
    })
  : null;

function syncSubtitleOverlay() {
  batchOverlayCtrl?.sync();
}


// ============================================================================
// Phase 2: 실시간 스트리밍 AI 영상 플레이어
// ============================================================================

function syncBufferModeSelection() {
  state.liveBufferMode = "full";
  state.liveLookaheadSec = 0;
  const legendEl = el("bufferHorizonLegendText");
  if (legendEl) {
    legendEl.textContent = _tr("buffer.legendDefault", "미처리 · 스마트 전체 목표");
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
  chapterTimeline: null,
};

function getLiveSeekDuration(video) {
  const videoDuration = video?.duration;
  const stateDuration = Number(state.liveDurationSec);
  return Math.max(
    Number.isFinite(videoDuration) ? videoDuration : 0,
    Number.isFinite(stateDuration) ? stateDuration : 0,
  );
}

function timelineSpan(startSec, endSec, duration) {
  if (!(duration > 0) || !Number.isFinite(startSec) || !Number.isFinite(endSec)) return null;
  const start = Math.max(0, startSec);
  const end = Math.min(duration, endSec);
  if (end <= start) return null;
  return { left: `${(start / duration) * 100}%`, width: `${((end - start) / duration) * 100}%` };
}

function subtitleStatusAt(time, duration) {
  if (!(duration > 0)) return "";
  const inRange = (range) => range && time >= range.start_sec &&
    (time < range.end_sec || (time === duration && time === range.end_sec));
  if (state.liveIntervals.some(inRange)) return _tr("buffer.subtitlesReady", "자막 준비됨");
  if (inRange(state.liveActiveChunk)) return _tr("buffer.subtitlesWorking", "자막 처리 중");
  return _tr("buffer.subtitlesPending", "자막 미처리");
}

function renderBufferMap(opts = null) {
  const fromRaf = Boolean(opts && opts.fromAnimationFrame);
  const nowPerf = performance.now();
  if (fromRaf && (nowPerf - _bufferRenderCache.lastPaintAt) < 200) {
    return;
  }
  _bufferRenderCache.lastPaintAt = nowPerf;

  const video = el("liveVideo");
  const dur = getLiveSeekDuration(video);
  const cur = video.currentTime || 0;
  const timeText = `${formatClock(cur)} / ${formatClock(dur)}`;
  if (timeText !== _bufferRenderCache.lastTimeLabel) {
    _bufferRenderCache.lastTimeLabel = timeText;
    el("liveTimeLabel").textContent = timeText;
  }
  const activeLayer = el("bufferActiveLayer");
  renderChapterTicks(dur);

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
    if (typeof renderBgmTimelineLayer === "function") {
      renderBgmTimelineLayer(0);
    }
    return;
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
    const activeKey = ac ? `${dur}|${ac.start_sec}|${ac.end_sec}` : "__none__";
    if (activeKey !== _bufferRenderCache.lastActiveKey) {
      _bufferRenderCache.lastActiveKey = activeKey;
      activeLayer.innerHTML = "";
      const bounds = ac && timelineSpan(Number(ac.start_sec), Number(ac.end_sec), dur);
      if (bounds) {
        const aSpan = document.createElement("div");
        aSpan.className = "buffer-active-span";
        Object.assign(aSpan.style, bounds);
        activeLayer.appendChild(aSpan);
      }
    }
  }

  const coveredSig = state.liveIntervals.length
    ? `${dur}|${state.liveIntervals.map((iv) => `${iv.start_sec}-${iv.end_sec}`).join(",")}`
    : "__empty__";
  if (coveredSig !== _bufferRenderCache.lastCoveredKey) {
    _bufferRenderCache.lastCoveredKey = coveredSig;
    const layer = el("bufferCoveredLayer");
    const frag = document.createDocumentFragment();
    state.liveIntervals.forEach((iv) => {
      const bounds = timelineSpan(Number(iv.start_sec), Number(iv.end_sec), dur);
      if (!bounds) return;
      const span = document.createElement("div");
      span.className = "buffer-covered-span";
      Object.assign(span.style, bounds);
      frag.appendChild(span);
    });
    layer.replaceChildren(frag);
  }

  syncCurrentChapterUI(cur);
  if (typeof renderBgmTimelineLayer === "function") {
    renderBgmTimelineLayer(dur);
  }
}

function isGeneratedChapterSource(source = state.liveChapterSource) {
  return source === "ai_summary" || source === "extractive_summary";
}

function getChapterDisplayTitle(ch, idx = 0) {
  const trn = String(ch?.translated_title || "").trim();
  const raw = String(ch?.title || "").trim();
  return trn || raw || _tr("chapter.numberedDefault", "챕터 {num}", { num: idx + 1 });
}

function renderChapterTicks(dur) {
  const chapters = state.liveChapters;
  const chapSource = String(state.liveChapterSource || "");
  const previous = _bufferRenderCache.chapterTimeline;
  if (previous?.duration === dur && previous.chapters === chapters && previous.source === chapSource) return;
  const entries = dur > 0 && Array.isArray(chapters)
    ? chapters.map((chapter, index) => ({ chapter, index, start: Number(chapter.start_sec) }))
      .filter(({ start }) => Number.isFinite(start) && start >= 0 && start < dur)
      .sort((a, b) => a.start - b.start)
    : [];
  _bufferRenderCache.chapterTimeline = { duration: dur, chapters, source: chapSource, entries };
  el("liveHudSeekChapterHover")?.classList.add("hidden");
  const isGen = isGeneratedChapterSource(chapSource);
  const srcPrefix =
    chapSource === "ai_summary"
      ? _tr("chapter.tickPrefixAi", "[AI 챕터] ")
      : isGen
      ? _tr("chapter.tickPrefixSummary", "[요약 챕터] ")
      : "";
  const frag = document.createDocumentFragment();
  const seekFrag = document.createDocumentFragment();
  entries.forEach(({ chapter: ch, index: idx, start: startSec }) => {
    if (startSec === 0) return;
    const tick = document.createElement("div");
    tick.className = isGen ? "buffer-chapter-tick is-ai-chapter" : "buffer-chapter-tick";
    tick.style.left = `${(startSec / dur) * 100}%`;
    const seekTick = document.createElement("span");
    seekTick.className = isGen ? "cp-seek-chapter-tick is-ai-chapter" : "cp-seek-chapter-tick";
    seekTick.style.left = tick.style.left;
    seekFrag.appendChild(seekTick);
    if (startSec <= 0.5 || startSec >= dur - 0.5) return;
    const dispTitle = getChapterDisplayTitle(ch, idx);
    const origTitle = String(ch.title || "").trim();
    tick.title = origTitle && dispTitle !== origTitle
      ? `${srcPrefix}${formatClock(startSec)} · ${dispTitle} (${origTitle})`
      : `${srcPrefix}${formatClock(startSec)} · ${dispTitle}`;
    frag.appendChild(tick);
  });
  el("bufferChapterLayer")?.replaceChildren(frag);
  el("liveHudSeekChapters")?.replaceChildren(seekFrag);
}

let _chapterTranslateToken = 0;
let _chapterRestoreToken = 0;

const _CHAPTER_LANG_OPTIONS = [
  ["ko", "한국어"],
  ["en", "English"],
  ["ja", "日本語"],
  ["zh", "中文"],
  ["es", "Español"],
  ["fr", "Français"],
  ["de", "Deutsch"],
];

function normalizeChapterLangClient(lang, fallback = "ko") {
  const raw = String(lang || "").trim().toLowerCase();
  if (!raw || raw === "auto") return fallback;
  return raw.split(/[-_]/)[0] || fallback;
}

function resolvePreferredChapterLang() {
  const activeSrcLang = state.liveDetectedLanguage || el("playerSourceLang")?.value || "auto";
  const outputLang = resolvePlayerTargetLangForSource(activeSrcLang);
  if (typeof resolveSummaryTargetLang === "function") {
    return normalizeChapterLangClient(resolveSummaryTargetLang(outputLang), "ko");
  }
  return normalizeChapterLangClient(outputLang, "ko");
}

function getEffectiveChapterSourceKind() {
  const raw = String(state.liveChapterSource || "").trim();
  if (raw === "official" || raw === "ai_summary" || raw === "extractive_summary") {
    return raw;
  }
  if (Array.isArray(state.liveOfficialChapters) && state.liveOfficialChapters.length > 0) {
    return "official";
  }
  return "ai_summary";
}

function hasSavedChapterVariant(sourceKind, lang) {
  const variants = Array.isArray(state.liveChapterVariants) ? state.liveChapterVariants : [];
  const normLang = normalizeChapterLangClient(lang, "ko");
  const wantGen = sourceKind === "ai_summary" || sourceKind === "extractive_summary";
  return variants.some((v) => {
    const vLang = normalizeChapterLangClient(v?.lang, "");
    if (vLang !== normLang) return false;
    const vSrc = String(v?.source_kind || "");
    if (wantGen) return vSrc === "ai_summary" || vSrc === "extractive_summary";
    return vSrc === sourceKind;
  });
}

function setChapterStatusBadge(text, { mode = "status", visible = true } = {}) {
  const badgeEl = el("liveChapterTranslateState");
  if (!badgeEl) return;
  badgeEl.classList.remove("is-ai-generated", "is-extractive-generated");
  if (mode === "ai_summary") {
    badgeEl.classList.add("is-ai-generated");
  } else if (mode === "extractive_summary") {
    badgeEl.classList.add("is-extractive-generated");
  }
  badgeEl.classList.add("chapter-pop-status");
  badgeEl.textContent = text;
  badgeEl.classList.toggle("hidden", !visible || !text);
}

function syncChapterPopoverControls() {
  const offBtn = el("liveChapterSrcOfficialBtn");
  const aiBtn = el("liveChapterSrcAiBtn");
  const langSelect = el("liveChapterLangSelect");
  const retryBtn = el("liveChapterRetryBtn");
  const delBtn = el("liveChapterDeleteBtn");

  const variants = Array.isArray(state.liveChapterVariants) ? state.liveChapterVariants : [];
  const hasOfficial =
    (Array.isArray(state.liveOfficialChapters) && state.liveOfficialChapters.length > 0) ||
    variants.some((v) => v?.source_kind === "official");
  const curSrc = getEffectiveChapterSourceKind();
  const curLang = normalizeChapterLangClient(state.liveChapterLang || resolvePreferredChapterLang(), "ko");
  const busy = Boolean(state.liveChapterBusy);

  if (offBtn) {
    offBtn.classList.toggle("hidden", !hasOfficial);
    offBtn.classList.toggle("is-active", curSrc === "official");
    offBtn.disabled = busy;
  }
  if (aiBtn) {
    const isAi = curSrc === "ai_summary" || curSrc === "extractive_summary";
    aiBtn.classList.toggle("is-active", isAi);
    aiBtn.disabled = busy;
  }
  if (langSelect) {
    const activeSrcForCheck = curSrc === "extractive_summary" ? "ai_summary" : curSrc;
    Array.from(langSelect.options || []).forEach((opt) => {
      const code = normalizeChapterLangClient(opt.value, "ko");
      const baseEntry = _CHAPTER_LANG_OPTIONS.find(([c]) => c === code);
      const baseLabel = baseEntry ? baseEntry[1] : opt.value;
      const savedSameSrc = hasSavedChapterVariant(activeSrcForCheck, code);
      opt.textContent = savedSameSrc ? `${baseLabel} ✓` : baseLabel;
    });
    if (Array.from(langSelect.options || []).some((o) => o.value === curLang)) {
      langSelect.value = curLang;
    }
    langSelect.disabled = busy;
  }
  if (retryBtn) {
    retryBtn.disabled = busy || !state.liveVideoPath;
  }
  if (delBtn) {
    const hasCurSaved = hasSavedChapterVariant(curSrc, curLang);
    delBtn.classList.toggle("hidden", !hasCurSaved);
    delBtn.disabled = busy;
  }
}

function getAvailableStageViewportRight() {
  // 풀화면 사이드바는 영상·자막·HUD 폭을 축소하지 않는 플로팅 오버레이므로 전체 뷰포트 폭을 사용한다
  return Math.max(window.innerWidth || 0, 320);
}

function positionAnchoredHudPopover(pop, anchor, { align = "center" } = {}) {
  if (!pop || !anchor || pop.classList.contains("hidden")) return;
  const anchorRect = anchor.getBoundingClientRect?.();
  if (!anchorRect || (anchorRect.width === 0 && anchorRect.height === 0)) return;
  const popRect = pop.getBoundingClientRect?.() || { width: 280, height: 220 };
  const popW = popRect.width > 0 ? popRect.width : Number(pop.offsetWidth || 280);
  const popH = popRect.height > 0 ? popRect.height : Number(pop.offsetHeight || 220);
  const maxRight = getAvailableStageViewportRight();
  const vh = Math.max(window.innerHeight || 0, 320);

  let left =
    align === "left"
      ? anchorRect.left
      : anchorRect.left + anchorRect.width / 2 - popW / 2;
  left = Math.max(10, Math.min(maxRight - popW - 10, left));

  let top = anchorRect.top - popH - 8;
  if (top < 10) {
    const belowTop = anchorRect.bottom + 8;
    if (belowTop + popH <= vh - 10) {
      top = belowTop;
    } else {
      top = Math.max(10, vh - popH - 10);
    }
  }
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
  pop.style.right = "auto";
  pop.style.bottom = "auto";
}

function syncFloatingPopoverHostParent(pop) {
  if (!pop) return;
  const fsEl = document.fullscreenElement || document.webkitFullscreenElement || null;
  const stage = el("liveVideoStage");
  const isStageFs = Boolean(
    stage &&
      ((fsEl && (fsEl === stage || fsEl === el("liveVideo"))) ||
        stage.classList.contains("is-pseudo-fullscreen") ||
        stage.classList.contains("is-stage-fullscreen"))
  );
  const targetParent = isStageFs ? stage : document.body;
  if (targetParent && pop.parentElement !== targetParent) {
    targetParent.appendChild(pop);
  }
}

function closeChapterMenu() {
  const menu = el("liveChapterMenu");
  const btn = el("liveChapterBtn");
  if (menu) menu.classList.add("hidden");
  if (btn) btn.setAttribute("aria-expanded", "false");
  syncFloatingPopoverHostParent(menu);
  window.__scheduleCustomHudHide?.();
}

function positionChapterMenu() {
  const menu = el("liveChapterMenu");
  const btn = el("liveChapterBtn");
  if (!menu || !btn || menu.classList.contains("hidden")) return;
  syncFloatingPopoverHostParent(menu);
  const rect = btn.getBoundingClientRect();
  const menuRect = menu.getBoundingClientRect();
  const maxRight = getAvailableStageViewportRight();
  const vh = window.innerHeight;
  let left = rect.left;
  if (left + menuRect.width > maxRight - 12) {
    left = Math.max(12, maxRight - menuRect.width - 12);
  }
  const spaceAbove = rect.top - 12;
  const spaceBelow = vh - rect.bottom - 12;
  let top = rect.top - menuRect.height - 6;
  if (top < 12 && spaceBelow > spaceAbove) {
    top = Math.min(vh - menuRect.height - 12, rect.bottom + 6);
  }
  top = Math.max(12, top);
  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(top)}px`;
}

function renderChapterMenuList(activeIdx = 0) {
  const listEl = el("liveChapterMenuList");
  const titleEl = el("liveChapterMenuTitle");
  const badgeEl = el("liveChapterTranslateState");
  if (!listEl) return;
  const chapters = Array.isArray(state.liveChapters) ? state.liveChapters : [];
  const chapSource = String(state.liveChapterSource || "");
  const isAiGen = chapSource === "ai_summary";
  const isExtGen = chapSource === "extractive_summary";
  const isGen = isAiGen || isExtGen;
  listEl.classList.toggle("is-ai-theme", isGen);
  if (titleEl) {
    titleEl.textContent = isAiGen
      ? _tr("chapter.titleAiCount", "AI 생성 챕터 ({count}개)", { count: chapters.length })
      : isExtGen
      ? _tr("chapter.titleSummaryCount", "요약 생성 챕터 ({count}개)", { count: chapters.length })
      : _tr("chapter.titleYtCount", "유튜브 챕터 ({count}개)", { count: chapters.length });
  }
  if (badgeEl && isGen) {
    setChapterStatusBadge(
      state.liveChapterRestored
        ? isAiGen
          ? _tr("chapter.badgeRestoredAi", "저장본 · AI 챕터")
          : _tr("chapter.badgeRestoredSummary", "저장본 · 구간 요약")
        : isAiGen
        ? _tr("chapter.badgeAutoAi", "AI 요약 자동 생성")
        : _tr("chapter.badgeAutoSummary", "구간 요약 자동 생성"),
      { mode: chapSource, visible: true }
    );
  } else if (badgeEl && !isGen) {
    badgeEl.classList.remove("is-ai-generated", "is-extractive-generated");
  }
  syncChapterPopoverControls();
  listEl.innerHTML = "";
  if (!chapters.length) {
    const empty = document.createElement("div");
    empty.className = "chapter-menu-empty";
    empty.style.cssText = "padding:14px 12px;font-size:12px;color:var(--muted);text-align:center;";
    empty.textContent = state.liveChapterBusy
      ? _tr("chapter.emptyBusy", "선택한 언어로 챕터를 생성하고 있습니다...")
      : _tr("chapter.emptyHint", "표시할 챕터가 없습니다. 상단의 AI 챕터 또는 ↻ 버튼으로 바로 생성할 수 있습니다.");
    listEl.appendChild(empty);
    return;
  }
  chapters.forEach((ch, idx) => {
    const startSec = Number(ch.start_sec || 0);
    const disp = getChapterDisplayTitle(ch, idx);
    const orig = String(ch.title || "").trim();
    const summarySub = isGen ? String(ch.summary || "").replace(/\*\*/g, "").trim() : "";
    const subLine = !isGen && orig && disp !== orig ? orig : summarySub && summarySub !== disp ? summarySub : "";

    const itemBtn = document.createElement("button");
    itemBtn.type = "button";
    itemBtn.className = "chapter-menu-item";
    itemBtn.dataset.idx = String(idx);
    itemBtn.dataset.startSec = String(startSec);
    if (idx === activeIdx) itemBtn.classList.add("is-active");
    itemBtn.title = !isGen && subLine
      ? _tr("chapter.itemTitleOrig", "{clock} · {title}\n원문: {orig}", { clock: formatClock(startSec), title: disp, orig: subLine })
      : isGen && subLine
      ? _tr("chapter.itemTitleSummary", "[요약 생성 챕터] {clock} · {title}\n{sub}", { clock: formatClock(startSec), title: disp, sub: subLine })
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

    if (subLine) {
      const subSpan = document.createElement("span");
      subSpan.className = "chapter-item-sub";
      subSpan.textContent = subLine;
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

async function translateLiveChaptersAsync(token, { targetLang = "", forceRefresh = false } = {}) {
  if (isGeneratedChapterSource(state.liveChapterSource)) return;
  const chapters = Array.isArray(state.liveChapters) ? state.liveChapters : [];
  if (!chapters.length) return;
  const resolvedLang = normalizeChapterLangClient(targetLang || resolvePreferredChapterLang(), "ko");
  state.liveChapterLang = resolvedLang;
  const needsTranslate =
    forceRefresh ||
    chapters.some((ch) => {
      const t = String(ch.title || "").trim();
      if (!t) return false;
      if (resolvedLang === "ko") return !/[가-힣]/.test(t);
      if (resolvedLang === "ja") return !/[\u3040-\u30ff]/.test(t);
      if (resolvedLang === "zh") return !/[\u4e00-\u9fff]/.test(t);
      return /[가-힣\u3040-\u30ff\u4e00-\u9fff]/.test(t) || resolvedLang !== "en";
    });
  if (!needsTranslate) {
    setChapterStatusBadge("", { visible: false });
    syncChapterPopoverControls();
    return;
  }
  const tgtLabel = _tr(`lang.${resolvedLang}`, resolvedLang.toUpperCase());
  setChapterStatusBadge(_tr("chapter.translatingLang", "{lang} 번역 중...", { lang: tgtLabel }), { visible: true });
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
        chapter_starts: chapters.map((ch) => Number(ch.start_sec || 0)),
        media_identity: state.liveVideoPath || "",
        video_id: state.liveChapterVideoId || "",
        media_title: state.liveMediaTitle || "",
        source_lang: el("playerSourceLang")?.value || "auto",
        target_lang: resolvedLang,
        translator_backend: translator,
        translator_model: translatorModel,
        llm_base_url: el("playerLlmBaseUrl")?.value.trim() || "",
        force_refresh: Boolean(forceRefresh),
      }),
    });
    if (!res.ok || token !== _chapterTranslateToken) {
      if (token === _chapterTranslateToken) setChapterStatusBadge("", { visible: false });
      return;
    }
    const data = await res.json();
    if (token !== _chapterTranslateToken) return;
    if (Array.isArray(data.variants)) {
      state.liveChapterVariants = data.variants;
    }
    const trList = Array.isArray(data.translated_titles) ? data.translated_titles : [];
    let anyTranslated = false;
    trList.forEach((trTitle, idx) => {
      if (!state.liveChapters[idx]) return;
      const cleanTr = String(trTitle || "").trim();
      if (cleanTr && cleanTr !== state.liveChapters[idx].title) {
        state.liveChapters[idx].translated_title = cleanTr;
        anyTranslated = true;
      } else if (forceRefresh) {
        state.liveChapters[idx].translated_title = "";
      }
    });
    if (anyTranslated) {
      state.liveChapterRestored = true;
      setChapterStatusBadge(
        data.saved_hit
          ? _tr("chapter.savedHit", "저장본 즉시 로드")
          : _tr("chapter.translatedSaved", "{lang} 번역 저장됨", { lang: tgtLabel }),
        { visible: true }
      );
    } else {
      setChapterStatusBadge("", { visible: false });
    }
    _bufferRenderCache.chapterTimeline = null;
    renderChapterTicks(getLiveSeekDuration(el("liveVideo")));
    if (anyTranslated || forceRefresh) {
      const curActiveIdx = Number(el("liveChapterBtn")?.dataset.activeIdx || 0);
      renderChapterMenuList(curActiveIdx);
      positionChapterMenu();
    } else {
      syncChapterPopoverControls();
    }
    syncCurrentChapterUI(el("liveVideo")?.currentTime || 0);
  } catch {
    if (token === _chapterTranslateToken) {
      setChapterStatusBadge("", { visible: false });
    }
  }
}

function setupChaptersForMedia(
  chapters,
  { source = "", lang = "", restored = false, variants = null, skipAutoTranslate = false } = {}
) {
  _chapterTranslateToken += 1;
  const curToken = _chapterTranslateToken;
  closeChapterMenu();
  const rawList = Array.isArray(chapters) ? chapters : [];
  const inferredSource = source || (rawList.length ? String(rawList[0]?.source || "official") : "");
  state.liveChapters = rawList.map((ch, idx) => ({
    ...ch,
    title: String(ch?.title || _tr("chapter.numberedDefault", "챕터 {num}", { num: idx + 1 })),
    translated_title: String(ch?.translated_title || ""),
    source: String(ch?.source || inferredSource || "official"),
  }));
  state.liveChapterSource = state.liveChapters.length ? inferredSource : "";
  state.liveChapterRestored = Boolean(restored && state.liveChapters.length > 0);
  if (Array.isArray(variants)) {
    state.liveChapterVariants = variants;
  }
  if (lang) {
    state.liveChapterLang = normalizeChapterLangClient(lang, "ko");
  }

  const wrap = el("liveChapterWrap");
  const labelEl = el("liveChapterLabel");
  const isGen = isGeneratedChapterSource(state.liveChapterSource);
  const isOfficial = state.liveChapterSource === "official" && state.liveChapters.length > 0;
  if (wrap) {
    wrap.classList.toggle("is-generated-chapters", isGen);
    wrap.classList.toggle("is-official-chapters", isOfficial);
  }
  if (labelEl) {
    labelEl.textContent =
      state.liveChapterSource === "ai_summary"
        ? _tr("chapter.srcAi", "AI 챕터")
        : state.liveChapterSource === "extractive_summary"
        ? _tr("chapter.labelSummary", "요약 챕터")
        : _tr("hud.chapter.label", "챕터");
  }
  if (!wrap) {
    return;
  }

  const hasVariants = Array.isArray(state.liveChapterVariants) && state.liveChapterVariants.length > 0;
  const progressWrap = el("liveWorkProgressWrap");
  if (!state.liveChapters.length && !hasVariants) {
    wrap.classList.add("hidden");
    if (progressWrap) progressWrap.classList.remove("has-chapters");
    const btn = el("liveChapterBtn");
    const btnText = el("liveChapterBtnText");
    if (btnText) btnText.textContent = `00:00 · ${_tr("hud.chapter.label", "챕터")}`;
    if (btn) {
      delete btn.dataset.activeIdx;
      btn.title = _tr("hud.chapter.title", "유튜브·AI 챕터 빠른 이동");
    }
    const listEl = el("liveChapterMenuList");
    if (listEl) listEl.innerHTML = "";
    setChapterStatusBadge("", { visible: false });
    renderChapterTicks(getLiveSeekDuration(el("liveVideo")));
    return;
  }
  wrap.classList.remove("hidden");
  if (progressWrap) progressWrap.classList.add("has-chapters");
  renderChapterTicks(getLiveSeekDuration(el("liveVideo")));
  renderChapterMenuList(0);
  syncCurrentChapterUI(el("liveVideo")?.currentTime || 0);
  if (state.liveChapterSource === "official" && state.liveChapters.length > 0 && !skipAutoTranslate) {
    void translateLiveChaptersAsync(curToken, { targetLang: state.liveChapterLang });
  }
}

async function restoreSavedChaptersForMedia(videoPath, mediaMeta = null) {
  if (!videoPath || typeof fetch !== "function") return;
  const token = ++_chapterRestoreToken;
  const prefLang = resolvePreferredChapterLang();
  const hasOfficial = Array.isArray(mediaMeta?.chapters) && mediaMeta.chapters.length > 0;
  const videoId = String(mediaMeta?.video_id || state.liveChapterVideoId || "");
  try {
    const qs = new URLSearchParams({
      media_identity: videoPath,
      video_id: videoId,
      lang: prefLang,
      prefer_official: hasOfficial ? "true" : "false",
    });
    const res = await fetch(`/api/chapters?${qs.toString()}`);
    if (!res.ok || token !== _chapterRestoreToken || state.liveVideoPath !== videoPath) return;
    const data = await res.json();
    if (token !== _chapterRestoreToken || state.liveVideoPath !== videoPath) return;

    const variants = Array.isArray(data.variants) ? data.variants : [];
    state.liveChapterVariants = variants;
    const track = data.active_track;
    if (track && Array.isArray(track.chapters) && track.chapters.length > 0) {
      if (hasOfficial && track.source_kind === "official" && track.chapters.length === mediaMeta.chapters.length) {
        const mergedOfficial = mediaMeta.chapters.map((origCh, idx) => ({
          ...origCh,
          translated_title: String(track.chapters[idx]?.translated_title || origCh.translated_title || ""),
          source: "official",
        }));
        setupChaptersForMedia(mergedOfficial, {
          source: "official",
          lang: track.lang || prefLang,
          restored: true,
          variants,
          skipAutoTranslate: normalizeChapterLangClient(track.lang) === prefLang,
        });
        setChapterStatusBadge(_tr("chapter.savedHit", "저장본 즉시 로드"), { visible: true });
      } else {
        setupChaptersForMedia(track.chapters, {
          source: track.source_kind || "ai_summary",
          lang: track.lang || prefLang,
          restored: true,
          variants,
          skipAutoTranslate: true,
        });
      }
    } else {
      syncChapterPopoverControls();
    }
  } catch {
    // 저장 챕터 조회 실패는 재생 흐름에 영향 주지 않음
  }
}

async function switchOrGenerateChapters({ sourceKind = "", targetLang = "", forceRefresh = false } = {}) {
  if (!state.liveVideoPath || state.liveChapterBusy) return;
  const effSrc = sourceKind || getEffectiveChapterSourceKind();
  const effLang = normalizeChapterLangClient(targetLang || state.liveChapterLang || resolvePreferredChapterLang(), "ko");

  if (!forceRefresh && effSrc === "official" && hasSavedChapterVariant("official", effLang) === false && Array.isArray(state.liveOfficialChapters) && state.liveOfficialChapters.length > 0) {
    // 공식 원문 챕터로 되돌릴 수 있으므로 일단 세팅 후 번역 시도
    setupChaptersForMedia(state.liveOfficialChapters, {
      source: "official",
      lang: effLang,
      restored: false,
      variants: state.liveChapterVariants,
      skipAutoTranslate: true,
    });
    await translateLiveChaptersAsync(++_chapterTranslateToken, { targetLang: effLang, forceRefresh: false });
    return;
  }

  state.liveChapterBusy = true;
  state.liveChapterLang = effLang;
  syncChapterPopoverControls();
  renderChapterMenuList(Number(el("liveChapterBtn")?.dataset.activeIdx || 0));
  const tgtLabel = _tr(`lang.${effLang}`, effLang.toUpperCase());
  setChapterStatusBadge(
    forceRefresh
      ? _tr("chapter.regenLang", "{lang} 재생성 중...", { lang: tgtLabel })
      : _tr("chapter.procLang", "{lang} 처리 중...", { lang: tgtLabel }),
    {
      mode: effSrc === "ai_summary" ? "ai_summary" : "status",
      visible: true,
    }
  );

  try {
    if (!forceRefresh && hasSavedChapterVariant(effSrc, effLang)) {
      const qs = new URLSearchParams({
        media_identity: state.liveVideoPath,
        video_id: state.liveChapterVideoId || "",
        lang: effLang,
        source_kind: effSrc,
      });
      const getRes = await fetch(`/api/chapters?${qs.toString()}`);
      if (getRes.ok) {
        const getData = await getRes.json();
        if (getData.active_track && Array.isArray(getData.active_track.chapters) && getData.active_track.chapters.length) {
          const loaded = getData.active_track;
          setupChaptersForMedia(loaded.chapters, {
            source: loaded.source_kind || effSrc,
            lang: loaded.lang || effLang,
            restored: true,
            variants: Array.isArray(getData.variants) ? getData.variants : state.liveChapterVariants,
            skipAutoTranslate: true,
          });
          return;
        }
      }
    }

    const translator = el("playerTranslatorBackend")?.value || "llm_local";
    const translatorModel =
      translator === "llm_local"
        ? state.localLlmModel || null
        : translator === "openai_compat"
        ? el("playerRemoteLlmModel")?.value?.trim() || el("playerLlmModel")?.value?.trim() || null
        : null;
    const payload = {
      media_identity: state.liveVideoPath,
      video_id: state.liveChapterVideoId || "",
      media_title: state.liveMediaTitle || "",
      duration_sec: Number(state.liveDurationSec || el("liveVideo")?.duration || 0),
      source_kind: effSrc === "extractive_summary" ? "ai_summary" : effSrc,
      source_lang: state.liveDetectedLanguage || el("playerSourceLang")?.value || "auto",
      target_lang: effLang,
      chapters: Array.isArray(state.liveOfficialChapters) ? state.liveOfficialChapters : [],
      session_id: state.liveSessionId || state.liveExportSessionId || "",
      translator_backend: translator,
      translator_model: translatorModel,
      llm_base_url: el("playerLlmBaseUrl")?.value?.trim() || "",
      allow_cc_fallback: true,
      force_refresh: Boolean(forceRefresh),
    };
    if (!payload.session_id && Array.isArray(state.liveSegments) && state.liveSegments.length) {
      payload.segments = state.liveSegments.map((s, idx) => ({
        index: Number(s.index || idx + 1),
        start_sec: Number(s.start_sec || 0),
        end_sec: Number(s.end_sec || 0),
        source_text: String(s.source_text || ""),
        translated_text: String(s.translated_text || ""),
      }));
    }

    const res = await fetch("/api/chapters/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || _tr("chapter.genFailErr", "챕터 생성에 실패했습니다."));
    }
    const track = data.track;
    const variants = Array.isArray(data.variants) ? data.variants : state.liveChapterVariants;
    if (track && Array.isArray(track.chapters) && track.chapters.length) {
      setupChaptersForMedia(track.chapters, {
        source: track.source_kind || effSrc,
        lang: track.lang || effLang,
        restored: true,
        variants,
        skipAutoTranslate: true,
      });
    } else {
      state.liveChapterVariants = variants;
    }
    if (data.summary && typeof liveSummaryCtrl !== "undefined" && liveSummaryCtrl) {
      const sumTarget = normalizeChapterLangClient(
        typeof resolveSummaryTargetLang === "function"
          ? resolveSummaryTargetLang(resolvePlayerTargetLangForSource(state.liveDetectedLanguage || el("playerSourceLang")?.value || "auto"))
          : effLang
      );
      if (effLang === sumTarget) {
        liveSummaryCtrl.summary = data.summary;
        liveSummaryCtrl.lastCached = Boolean(data.cached);
        liveSummaryCtrl.markdown = buildClientSummaryMarkdown(data.summary);
        liveSummaryCtrl.render?.();
      }
    }
    showToast(
      forceRefresh ? _tr("toast.chapterRegenTitle", "챕터 재생성 완료") : _tr("toast.chapterSavedTitle", "챕터 저장 · 적용"),
      _tr("toast.chapterSavedBody", "{lang} 챕터({count}개)를 저장해 바로 적용했습니다.", { lang: tgtLabel, count: track?.chapters?.length || 0 })
    );
  } catch (err) {
    showToast(_tr("toast.chapterFailTitle", "챕터 처리 실패"), err?.message || _tr("toast.chapterFailBody", "요청을 완료하지 못했습니다."), true);
    setChapterStatusBadge("", { visible: false });
  } finally {
    state.liveChapterBusy = false;
    syncChapterPopoverControls();
    renderChapterMenuList(Number(el("liveChapterBtn")?.dataset.activeIdx || 0));
  }
}

async function deleteCurrentSavedChapterTrack() {
  if (!state.liveVideoPath || state.liveChapterBusy) return;
  const curSrc = getEffectiveChapterSourceKind();
  const curLang = normalizeChapterLangClient(state.liveChapterLang || resolvePreferredChapterLang(), "ko");
  state.liveChapterBusy = true;
  syncChapterPopoverControls();
  try {
    const qs = new URLSearchParams({
      media_identity: state.liveVideoPath,
      video_id: state.liveChapterVideoId || "",
      source_kind: curSrc,
      lang: curLang,
    });
    const res = await fetch(`/api/chapters?${qs.toString()}`, { method: "DELETE" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || _tr("chapter.delFailErr", "챕터 삭제 실패"));
    const variants = Array.isArray(data.variants) ? data.variants : [];
    state.liveChapterVariants = variants;
    if (variants.length > 0) {
      const nextVar = variants[0];
      const nextQs = new URLSearchParams({
        media_identity: state.liveVideoPath,
        video_id: state.liveChapterVideoId || "",
        lang: nextVar.lang || "ko",
        source_kind: nextVar.source_kind || "",
      });
      const nextRes = await fetch(`/api/chapters?${nextQs.toString()}`);
      const nextData = nextRes.ok ? await nextRes.json() : null;
      if (nextData?.active_track?.chapters?.length) {
        setupChaptersForMedia(nextData.active_track.chapters, {
          source: nextData.active_track.source_kind,
          lang: nextData.active_track.lang,
          restored: true,
          variants,
          skipAutoTranslate: true,
        });
      }
    } else if (Array.isArray(state.liveOfficialChapters) && state.liveOfficialChapters.length > 0) {
      setupChaptersForMedia(state.liveOfficialChapters, {
        source: "official",
        lang: curLang,
        restored: false,
        variants: [],
        skipAutoTranslate: true,
      });
    } else {
      setupChaptersForMedia([], { source: "", variants: [] });
    }
    showToast(_tr("toast.chapterDelTitle", "챕터 삭제 완료"), _tr("toast.chapterDelBody", "{lang} 저장 챕터를 삭제했습니다.", { lang: curLang.toUpperCase() }));
  } catch (err) {
    showToast(_tr("toast.chapterDelFailTitle", "챕터 삭제 실패"), err?.message || _tr("toast.chapterDelFailBody", "처리 중 오류가 발생했습니다."), true);
  } finally {
    state.liveChapterBusy = false;
    syncChapterPopoverControls();
    renderChapterMenuList(Number(el("liveChapterBtn")?.dataset.activeIdx || 0));
  }
}

function applySummaryChaptersIfMissing(summary, extra = null) {
  if (extra && Array.isArray(extra.chapter_variants)) {
    state.liveChapterVariants = extra.chapter_variants;
    syncChapterPopoverControls();
  }
  const hasOfficial = state.liveChapterSource === "official" && Array.isArray(state.liveChapters) && state.liveChapters.length > 0;
  // 유튜브 공식 챕터가 이미 활성화되어 있고 사용자가 공식 챕터를 보는 중이면 원 챕터를 유지
  if (hasOfficial) {
    return;
  }
  const timeline = Array.isArray(summary?.timeline) ? summary.timeline : [];
  if (!timeline.length) {
    if (!state.liveChapterRestored && isGeneratedChapterSource(state.liveChapterSource)) {
      setupChaptersForMedia([], { source: "" });
    }
    return;
  }
  const srcKind = summary?.generator_mode === "ai" ? "ai_summary" : "extractive_summary";
  const generated = timeline.map((item, idx) => ({
    start_sec: Math.max(0, Number(item?.start_sec || 0)),
    end_sec: Math.max(0, Number(item?.end_sec || 0)),
    title: String(item?.title || _tr("chapter.segmentFallback", "구간 {num}", { num: idx + 1 })).trim(),
    translated_title: "",
    summary: String(item?.summary || "").replace(/\*\*/g, "").trim(),
    source: srcKind,
  }));
  setupChaptersForMedia(generated, {
    source: srcKind,
    lang: summary?.target_lang || state.liveChapterLang || "ko",
    restored: false,
    variants: Array.isArray(extra?.chapter_variants) ? extra.chapter_variants : null,
  });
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
    const isGen = isGeneratedChapterSource(state.liveChapterSource);
    const prefix =
      state.liveChapterSource === "ai_summary"
        ? _tr("chapter.btnPrefixAi", "AI · ")
        : isGen
        ? _tr("chapter.btnPrefixSummary", "요약 · ")
        : "";
    const time = formatClock(active.start_sec);
    const label = `${prefix}${time} · ${disp}`;
    if (btnText.textContent !== label) {
      btnText.textContent = label;
      const btnTime = el("liveChapterBtnTime");
      if (btnTime) btnTime.textContent = time;
      btn.setAttribute("aria-label", label);
    }
    const openMenuTip = _tr("chapter.btnClickHint", "클릭해 챕터 목록 열기");
    if (isGen) {
      const tagNote = state.liveChapterSource === "ai_summary"
        ? _tr("chapter.btnNoteAi", "요약 타임라인에서 AI가 자동 생성한 챕터입니다 (공식 챕터 없음)")
        : _tr("chapter.btnNoteSummary", "구간 요약을 바탕으로 자동 생성된 챕터입니다 (공식 챕터 없음)");
      btn.title = `${label}\n${tagNote}\n${openMenuTip}`;
    } else {
      btn.title = orig && disp !== orig
        ? `${label}\n${_tr("chapter.origPrefix", "원문: ")}${orig}\n${openMenuTip}`
        : `${label}\n${openMenuTip}`;
    }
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
    if (snap.mediaPaused) {
      if (statusEl) {
        statusEl.textContent = _tr("autoScroll.manualPausedShort", "수동 (일시정지)");
        statusEl.classList.remove("hidden", "is-resumed");
      }
      if (resumeBtn) {
        resumeBtn.textContent = _tr("autoScroll.manualPausedBtn", "⏸ 일시정지 · 수동 스크롤 중 (클릭해 지금 이동)");
        resumeBtn.classList.remove("hidden", "is-resumed");
      }
      return;
    }
    const sec = Math.max(1, Number(snap.remainingSec || 1));
    if (statusEl) {
      statusEl.textContent = _tr("autoScroll.manualWaitShort", "수동 · {sec}초 후 자동", { sec });
      statusEl.classList.remove("hidden", "is-resumed");
    }
    if (resumeBtn) {
      resumeBtn.textContent = _tr("autoScroll.manualWaitBtn", "⏸ 수동 스크롤 중 · {sec}초 후 자동 복귀 (클릭해 지금 이동)", { sec });
      resumeBtn.classList.remove("hidden", "is-resumed");
    }
    return;
  }
  if (snap.resumeNoticeVisible) {
    if (statusEl) {
      statusEl.textContent = _tr("autoScroll.resumedShort", "▶ 자동 복귀됨");
      statusEl.classList.remove("hidden");
      statusEl.classList.add("is-resumed");
    }
    if (resumeBtn) {
      resumeBtn.textContent = _tr("autoScroll.resumedBtn", "▶ 자동 스크롤로 복귀했습니다");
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

function scrollToCurrentLiveCue(opts = {}) {
  const wrap = el("liveTranscriptWrap");
  if (!wrap || !state.liveSegments.length) return false;
  const focusSegIdx = state.liveActiveSegIndex ?? state.liveRecentSegIndex;
  if (focusSegIdx !== null) {
    const curr = wrap.querySelector?.(`.transcript-card[data-index="${focusSegIdx}"]`);
    if (curr) {
      return scrollLiveCardToCenter(wrap, curr, { instant: Boolean(opts.instant) });
    }
  }
  const t = Number(el("liveVideo")?.currentTime || 0);
  return scrollLiveTranscriptToTime(t, { force: true, instant: Boolean(opts.instant) });
}

let _pendingTranscriptScrollSync = false;

function syncLiveTranscriptViewport({ force = false, instant = true } = {}) {
  const wrap = el("liveTranscriptWrap");
  if (!wrap || !state.liveSegments.length) {
    _pendingTranscriptScrollSync = false;
    return false;
  }
  const wrapRect = wrap.getBoundingClientRect ? wrap.getBoundingClientRect() : null;
  const visibleHeight = Number(wrap.clientHeight || wrapRect?.height || 0);
  if (visibleHeight <= 0) {
    // YouTube 홈/요약 탭 등으로 목록이 숨겨진 상태면 표시 전환 직후 재정렬하도록 예약
    _pendingTranscriptScrollSync = true;
    return false;
  }
  liveOverlayCtrl?.sync?.();
  const autoScrollChecked = Boolean(el("liveAutoScroll")?.checked ?? true);
  if (!force && !isLiveAutoScrollReady()) {
    if (!autoScrollChecked) _pendingTranscriptScrollSync = false;
    return false;
  }
  if (force && !autoScrollChecked) {
    _pendingTranscriptScrollSync = false;
    return false;
  }
  resizeAllLiveKoEditors({ onlyPending: true });
  return scrollToCurrentLiveCue({ instant });
}

const liveAutoScrollCtrl = window.SubstreamAutoScroll.createAutoScrollController({
  resumeDelayMs: 5000,
  programmaticGuardMs: 1400,
  requireManualIntent: true,
  initialEnabled: Boolean(el("liveAutoScroll")?.checked ?? true),
  initialMediaPaused: (() => {
    const v = el("liveVideo");
    return !v || Boolean(v.paused || v.ended);
  })(),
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

function scrollLiveCardToCenter(wrap, card, opts = {}) {
  if (!wrap || !card) return false;
  const wrapRect = wrap.getBoundingClientRect ? wrap.getBoundingClientRect() : null;
  const visibleHeight = Number(wrap.clientHeight || wrapRect?.height || 0);
  if (!wrapRect || visibleHeight <= 0) {
    _pendingTranscriptScrollSync = true;
    return false;
  }
  const cardRect = card.getBoundingClientRect();
  const deltaToCenter =
    cardRect.top + cardRect.height / 2 - (wrapRect.top + wrapRect.height / 2);
  const maxScrollTop = Math.max(0, wrap.scrollHeight - wrap.clientHeight);
  const targetTop = Math.max(0, Math.min(maxScrollTop, wrap.scrollTop + deltaToCenter));
  if (Math.abs(targetTop - wrap.scrollTop) < 2) {
    _pendingTranscriptScrollSync = false;
    return true;
  }
  const behavior = opts.instant ? "auto" : "smooth";
  _pendingTranscriptScrollSync = false;
  _programmaticScrollState = {
    active: true,
    targetTop,
    expiresAt: Date.now() + (behavior === "auto" ? 450 : 2000),
  };
  liveAutoScrollCtrl.markProgrammaticScroll(behavior === "auto" ? 450 : 1800);
  wrap.scrollTo({
    top: targetTop,
    behavior,
  });
  return true;
}

function scrollLiveTranscriptToTime(timeSec, opts = {}) {
  if (!state.liveSegments.length) return false;
  if (!opts.force && !isLiveAutoScrollReady()) return false;
  if (!opts.force && state.liveActiveSegIndex !== null) return false;
  const wrap = el("liveTranscriptWrap");
  const nextSeg =
    state.liveSegments.find((s) => Number(s.end_sec || 0) >= timeSec - 1.0) ||
    state.liveSegments[state.liveSegments.length - 1];
  if (!nextSeg) return false;
  const card = wrap?.querySelector?.(`.transcript-card[data-index="${nextSeg.index}"]`);
  if (card) return scrollLiveCardToCenter(wrap, card, { instant: Boolean(opts.instant) });
  return false;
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
  sizeCtrl: {
    wrapEl: el("liveSubSizeCtrl"),
    labelEl: el("liveSubSizeLabel"),
    sliderEl: el("liveSubSizeSlider"),
    pctBtnEl: el("liveSubSizePctBtn"),
    downBtnEl: el("liveSubSizeDownBtn"),
    upBtnEl: el("liveSubSizeUpBtn"),
  },
  inlineFullscreenBtnEl: el("liveInlineFullscreenBtn"),
  customHud: true,
  onSyncState: () => window.__syncCustomHudControls?.(),
  getSegments: () => state.liveSegments,
  shouldShowSpeakerPrefix: (segmentsList) =>
    shouldShowOverlaySpeakerPrefix({
      segments: segmentsList,
      ttsEnabled: Boolean(el("liveTtsEnabled")?.checked ?? liveTtsDubber?.isEnabled?.()),
      ttsVoiceId: String(el("liveTtsVoice")?.value || "auto"),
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
  onFullscreenChange: (isFullscreen) => {
    if (!isFullscreen) setFullscreenTranscriptOpen(false);
  },
  onActiveSegment: (segIndex, meta = null) => {
    const wrap = el("liveTranscriptWrap");
    updateSegmentHighlightClasses({
      containerEl: wrap,
      itemSelector: ".transcript-card",
      activeKey: "liveActiveSegIndex",
      recentKey: "liveRecentSegIndex",
      segIndex,
      meta,
      segmentsList: meta?.segmentsList || state.liveSegments,
      onActivated: (curr) => {
        if (isLiveAutoScrollReady()) {
          scrollLiveCardToCenter(wrap, curr);
        }
      },
    });
  },
});
if (typeof window !== "undefined") {
  window.__snapExitFullscreen = (opts = {}) => liveOverlayCtrl?.exitFullscreen?.(opts);
}

function updatePlayerTranslatorFields() {
  const mode = el("playerTranslatorBackend").value;
  el("playerLlmExtraBox").classList.toggle("hidden", mode !== "openai_compat");
  el("playerLocalModelBox")?.classList.toggle("hidden", mode !== "llm_local");
  syncSettingsPipelineSummary();
}

const TTS_PREFS_STORAGE_KEY = "substream.ttsPrefs.v1";
const TTS_DEFAULT_FEMALE_VOICE = "F2";
const TTS_DEFAULT_MALE_VOICE = "M3";
const TTS_ENGINE_VOICE_OPTIONS = {
  supertonic: [
    { value: "auto", i18nKey: "settings.dubbing.voiceAuto", label: "자동 (남·여 매칭)" },
    { value: "female", i18nKey: "settings.dubbing.voiceFemale", label: "여성" },
    { value: "male", i18nKey: "settings.dubbing.voiceMale", label: "남성" },
  ],
};

const TTS_ENGINE_CATALOG = [
  { id: "supertonic", i18nKey: "tts.engine.supertonicLabel", label: "Supertonic-3 (CPU·초고속)", requiresLocalModel: false },
];

let liveTtsDubber = null;
let liveTtsTickTimer = null;
let syncTtsMixerUI = null;

function isTtsEngineAvailable(engineId) {
  const clean = normalizeTtsEngineChoice(engineId);
  const spec = TTS_ENGINE_CATALOG.find((item) => item.id === clean);
  if (!spec || !spec.requiresLocalModel) return true;
  if (!state.modelsData || !Array.isArray(state.modelsData.models)) return true;
  const meta = findCatalogModelByPreset(clean);
  if (!meta) return false;
  return meta.installed !== false && meta.runtime_ready !== false;
}

function renderTtsEngineOptions() {
  const available = TTS_ENGINE_CATALOG.filter((item) => isTtsEngineAvailable(item.id));
  const allowedIds = new Set(available.map((item) => item.id));
  const liveEngineSel = el("liveTtsEngine");
  const settingsEngineSel = el("settingsTtsEngine");
  const savedPrefs = loadTtsPrefs();
  const prevChoice = normalizeTtsEngineChoice(liveEngineSel?.value || settingsEngineSel?.value || savedPrefs.engine || "supertonic");
  const fallbackEngine = allowedIds.has(prevChoice)
    ? prevChoice
    : (allowedIds.has("supertonic") ? "supertonic" : (available[0]?.id || "supertonic"));
  const fellBack = fallbackEngine !== prevChoice;

  [liveEngineSel, settingsEngineSel].forEach((sel) => {
    if (!sel) return;
    sel.innerHTML = "";
    available.forEach((item) => {
      const opt = document.createElement("option");
      opt.value = item.id;
      if (item.i18nKey) opt.dataset.i18n = item.i18nKey;
      opt.textContent = item.i18nKey ? _tr(item.i18nKey, item.label) : item.label;
      sel.appendChild(opt);
    });
    sel.value = fallbackEngine;
  });

  if (fellBack) {
    const voiceSel = el("liveTtsVoice");
    const nextVoice = populateTtsVoiceOptions(voiceSel, fallbackEngine, "auto");
    saveTtsPrefs({ ...savedPrefs, engine: fallbackEngine, voiceId: nextVoice });
    if (liveTtsDubber && typeof liveTtsDubber.updateConfig === "function") {
      liveTtsDubber.updateConfig({ engine: fallbackEngine, voiceId: nextVoice });
    }
  }
  syncSettingsTtsMirrors();
}

function normalizeTtsEngineChoice(_engine) {
  return "supertonic";
}

function normalizeFemaleVoicePreset(raw) {
  const up = String(raw || "").trim().toUpperCase();
  return /^F[1-5]$/.test(up) ? up : TTS_DEFAULT_FEMALE_VOICE;
}

function normalizeMaleVoicePreset(raw) {
  const up = String(raw || "").trim().toUpperCase();
  return /^M[1-5]$/.test(up) ? up : TTS_DEFAULT_MALE_VOICE;
}

function populateTtsVoiceOptions(voiceSel, engineId, preferredVoiceId = "auto") {
  if (!voiceSel) return "auto";
  const eng = normalizeTtsEngineChoice(engineId);
  const items = TTS_ENGINE_VOICE_OPTIONS[eng] || TTS_ENGINE_VOICE_OPTIONS.supertonic;
  voiceSel.innerHTML = "";
  items.forEach((opt) => {
    const o = document.createElement("option");
    o.value = opt.value;
    if (opt.i18nKey) o.dataset.i18n = opt.i18nKey;
    o.textContent = opt.i18nKey ? _tr(opt.i18nKey, opt.label) : opt.label;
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
      ? _tr("hud.tts.voiceTitleClone", "원음 클론 모드에서는 영상 속 화자(S1/S2)의 목소리를 자동 복제합니다")
      : _tr("hud.tts.voiceTitle", "더빙 성우 선택 (자동 시 화자 성별 맞춤 · 고급에서 세부 음색 변경)");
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
    let femaleVoice = normalizeFemaleVoicePreset(parsed.femaleVoice);
    let maleVoice = normalizeMaleVoicePreset(parsed.maleVoice);
    const rawVoice = String(parsed.voiceId || "auto").trim();
    const rawUp = rawVoice.toUpperCase();
    let voiceId = "auto";
    if (rawVoice === "female" || rawVoice === "male" || rawVoice === "auto") {
      voiceId = rawVoice;
    } else if (/^F[1-5]$/.test(rawUp)) {
      voiceId = "female";
      if (!parsed.femaleVoice) femaleVoice = rawUp;
    } else if (/^M[1-5]$/.test(rawUp)) {
      voiceId = "male";
      if (!parsed.maleVoice) maleVoice = rawUp;
    }
    return {
      v: 5,
      enabled: Boolean(parsed.enabled),
      engine,
      voiceId,
      femaleVoice,
      maleVoice,
      speed: Number(parsed.speed || 1.08),
      ttsVolume: parsed.ttsVolume !== undefined ? normalizeTtsVolume(parsed.ttsVolume) : TTS_MIXER_DEFAULT_VOLUME,
      duckLevel: parsed.duckLevel !== undefined ? normalizeTtsDuckLevel(parsed.duckLevel) : TTS_MIXER_DEFAULT_DUCK,
      adaptiveDegradation: true,
      closedLoopDubbing: true,
      isochronousDubbing: true,
    };
  } catch {
    return {
      v: 5,
      enabled: false,
      engine: "supertonic",
      voiceId: "auto",
      femaleVoice: TTS_DEFAULT_FEMALE_VOICE,
      maleVoice: TTS_DEFAULT_MALE_VOICE,
      speed: 1.08,
      ttsVolume: TTS_MIXER_DEFAULT_VOLUME,
      duckLevel: TTS_MIXER_DEFAULT_DUCK,
      adaptiveDegradation: true,
      closedLoopDubbing: true,
      isochronousDubbing: true,
    };
  }
}

function saveTtsPrefs(prefs) {
  try {
    localStorage.setItem(TTS_PREFS_STORAGE_KEY, JSON.stringify({ ...prefs, v: 5 }));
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
  if (!sid || (!forceEnable && !isAutoTtsRequested())) return;
  const mode = "gender_fixed";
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

function syncLiveTtsControlsEnabled(enabled) {
  const isEn = Boolean(enabled);
  const ttsSubBox = el("liveTtsSubControls");
  if (ttsSubBox) {
    ttsSubBox.classList.remove("hidden");
    ttsSubBox.classList.toggle("is-disabled", !isEn);
  }
  const ctrls = [
    el("liveTtsEngine"),
    el("liveTtsVoice"),
    el("liveTtsSpeed"),
    el("liveTtsMixerBtn"),
    el("liveTtsTestBtn"),
  ];
  ctrls.forEach((c) => {
    if (c) c.disabled = !isEn;
  });
}

function syncLiveTtsForSourceLang(langCode, effectiveTargetOverride = null) {
  const baseLang = String(langCode || "").split("-")[0].trim().toLowerCase();
  const ttsChk = el("liveTtsEnabled");
  const effTarget = String(effectiveTargetOverride || resolvePlayerTargetLangForSource(baseLang))
    .split("-")[0].trim().toLowerCase() || "ko";
  if (typeof liveTtsDubber !== "undefined" && liveTtsDubber) {
    liveTtsDubber.updateConfig({ lang: effTarget });
  }
  if (state.ytNativeDubActive) {
    if (typeof liveTtsDubber !== "undefined" && liveTtsDubber) {
      liveTtsDubber.setEnabled(false);
      syncTtsTickTimer();
    }
    return;
  }
  if (!ttsChk) return;

  if (baseLang === "ko" && effTarget === "ko") {
    if (ttsChk.checked && !state.liveTtsManualKoreanOverride) {
      state.liveTtsAutoPausedForKorean = true;
      ttsChk.checked = false;
      syncLiveTtsControlsEnabled(false);
      if (typeof liveTtsDubber !== "undefined" && liveTtsDubber) {
        liveTtsDubber.setEnabled(false);
        syncTtsTickTimer();
      }
      liveOverlayCtrl.sync();
      syncLiveSpeakerBadges();
      syncSettingsTtsMirrors();
      showToast(
        _tr("toast.koDubPausedTitle", "한국어 영상 감지"),
        _tr("toast.koDubPausedBody", "원음 보호를 위해 AI 더빙을 일시 중지했습니다. 타국어(영어 등) 더빙을 원하면 설정에서 켤 수 있습니다.")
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
    syncLiveTtsControlsEnabled(true);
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

function syncMinimalHudAndDevDiagnostics() {
  const prefs = loadTtsPrefs();
  const dubOn = Boolean(liveTtsDubber?.isEnabled?.() ?? el("liveTtsEnabled")?.checked);
  const ytDubOn = Boolean(state.ytNativeDubActive);
  const srvTel = state.liveTelemetry || null;
  const dubTel = liveTtsDubber?.getTelemetry?.() || null;
  const switchEl = el("liveHudTtsSwitch");
  if (switchEl) {
    switchEl.textContent = ytDubOn
      ? _tr("hud.tts.switchYoutube", "유튜브")
      : dubOn
      ? _tr("hud.tts.switchOn", "켬")
      : _tr("hud.tts.switchOff", "끔");
  }
  const video = el("liveVideo");
  const preparing = !ytDubOn && dubOn && video && !video.paused && !video.ended
    && ["loading", "synth"].includes(state.liveLastTtsPhase);
  el("liveHudTtsPreparing")?.classList.toggle("hidden", !preparing);
  syncYoutubeAudioTrackHudUI();

  const detailsEl = el("settingsDevDiagnosticsDetails");
  const devPre = el("settingsDevDiagnosticsContent");
  if (detailsEl?.open && devPre) {
    const cStats = dubTel?.condenseStats || {};
    const lines = [
      `lifecycle=${srvTel?.lifecycle ?? "-"} adaptive=${srvTel?.adaptive_enabled ? srvTel.adaptive_state : "OFF"}(${srvTel?.adaptive_reason ?? "-"}) startup_fast=${Boolean(srvTel?.startup_fast_path)}`,
      `closed_loop_cfg=${Boolean(prefs.closedLoopDubbing)} active=${Boolean(srvTel?.closed_loop_dubbing)} eligible=${Boolean(dubTel?.engineSpeedProfile?.closedLoopEligible)} isochronous_cfg=${Boolean(prefs.isochronousDubbing)} active=${Boolean(srvTel?.isochronous_dubbing)}`,
      `buf_tts=${dubTel?.bufferSec ?? "-"}s rate=${dubTel?.productionRate ?? "-"} B_srv=${srvTel?.tts_buffer_sec ?? "-"} T_empty=${srvTel?.tts_t_empty_sec ?? "-"}`,
      `condense attempts=${cStats.attempts ?? 0} accepted=${cStats.accepted ?? 0} played=${cStats.playedCondensedCount ?? 0} rejected=${cStats.rejected ?? 0} skipped(deadline=${cStats.skippedDeadline ?? 0}, engine=${cStats.skippedEngine ?? 0}, pre=${cStats.skippedPrePlayback ?? 0}, cancel=${cStats.cancelled ?? 0})`,
      `startup_gate=${JSON.stringify(state.liveStartupMetrics || null)}`,
    ];
    devPre.textContent = lines.join("\n");
  }
}

function renderTtsStatusBadge(statusObj) {
  const badge = el("liveTtsStatusBadge");
  if (!statusObj) return;
  const phase = String(statusObj.phase || "idle");
  state.liveLastTtsPhase = phase;
  if (phase === "speaking" || phase === "ready") {
    state.liveFirstDubDelayed = false;
  }
  syncMinimalHudAndDevDiagnostics();
  syncPlayerWorkAction();
  if (!badge) return;
  const text = String(statusObj.text || _tr("status.idleShort", "대기")).trim();
  const detail = String(statusObj.detail || "").trim();
  const tooltip = detail ? `${text} — ${detail}` : text;
  const tone =
    phase === "error"
      ? "error"
      : phase === "loading" || phase === "synth"
      ? "warning"
      : phase === "speaking" || phase === "ready"
      ? "success"
      : "";
  if (badge.dataset) {
    badge.dataset.phase = phase;
    badge.dataset.tooltipTone = tone;
  }
  badge.title = tooltip;
  badge.setAttribute("aria-label", tooltip);
  badge.classList.toggle("is-hd", phase === "speaking" || phase === "ready");
  badge.classList.toggle("is-switching", phase === "loading" || phase === "synth");
  badge.classList.toggle("is-error", phase === "error");
}

let liveDubbingRevision = 0;

function isVocalRemovalUnlocked() {
  if (state.liveHandoffPreload) return false;
  const handoffAudio = state.liveHandoffAudio;
  if (handoffAudio) {
    if (handoffAudio.phase === "staging") return false;
    if (handoffAudio.phase === "original" && !handoffAudio.vocalSuppressionLatched) return false;
    return true;
  }
  if (state.liveWaitingForFirstDub) return false;
  return true;
}

function hasCurrentTimeCoveredBySubtitles() {
  if (state.liveCompleted) return true;
  const video = el("liveVideo");
  const curTime = Math.max(0, Number(video?.currentTime || 0));
  const subtitleTime = Math.max(0, curTime - (Number(state.liveSubtitleOffsetSec) || 0));
  const lookEnd = state.liveDurationSec > 0
    ? Math.min(subtitleTime + 0.5, Number(state.liveDurationSec))
    : subtitleTime + 0.5;
  if (
    Array.isArray(state.liveIntervals) &&
    state.liveIntervals.some(
      (span) => Number(span.start_sec) <= subtitleTime + 0.25 && Number(span.end_sec) >= lookEnd
    )
  ) {
    return true;
  }
  return Boolean(
    Array.isArray(state.liveSegments) &&
      state.liveSegments.some(
        (seg) =>
          Number(seg.start_sec) <= subtitleTime + 0.75 &&
          Number(seg.end_sec) >= Math.max(0, subtitleTime - 0.5)
      )
  );
}

function canStartBgmSeparation() {
  const ttsOn = Boolean(liveTtsDubber?.isEnabled?.() ?? el("liveTtsEnabled")?.checked);
  if (!ttsOn) return false;
  if (state.liveCompleted) return true;
  if (isVocalRemovalUnlocked()) return true;
  if (state.liveHandoffPreload || state.liveHandoffAudio?.phase === "staging") return false;
  const firstSubAt = Number(state.liveFirstSubArrivedAtMs || 0);
  if (!firstSubAt || !Array.isArray(state.liveSegments) || state.liveSegments.length === 0) {
    return false;
  }
  if (state.liveLastTtsPhase === "loading" || state.liveLastTtsPhase === "synth") {
    return false;
  }
  if (!hasCurrentTimeCoveredBySubtitles()) return false;
  const anchorAt = Math.max(Number(state.liveDubSessionStartedAtMs || 0), firstSubAt);
  return anchorAt > 0 && performance.now() - anchorAt >= 12000;
}

function ensureTtsDubber() {
  if (liveTtsDubber || !window.SubstreamTtsDubber) return liveTtsDubber;
  const prefs = loadTtsPrefs();
  liveTtsDubber = window.SubstreamTtsDubber.createTtsDubber({
    getVideo: () => el("liveVideo"),
    getPairedAudio: () => el("livePairedAudio"),
    isPairedAudioActive: () => Boolean(state.livePairedAudioActive),
    isBgmStemActive: () => Boolean(liveBgmPreserver?.isActive?.()),
    isRealtimeVocalCancelActive: () => {
      if (!isVocalRemovalUnlocked()) return false;
      if (!liveBgmPreserver?.isEnabled?.()) return false;
      const ttsOn = Boolean(liveTtsDubber?.isEnabled?.() ?? el("liveTtsEnabled")?.checked);
      if (!ttsOn || liveBgmPreserver?.isActive?.()) return false;
      return true;
    },
    getSegments: () => state.liveSegments || [],
    getPlaybackFloor: () => state.liveHandoffAudio?.phase === "original" ? state.liveHandoffAudio.positionSec + 0.22 : null,
    isPlaybackStaged: () => Boolean(state.liveHandoffPreload || state.liveHandoffAudio?.phase === "staging"),
    onCueAudioStart: () => {
      state.liveWaitingForFirstDub = false;
      const handoffAudio = state.liveHandoffAudio;
      if (handoffAudio) {
        handoffAudio.vocalSuppressionLatched = true;
        if (handoffAudio.phase === "original") handoffAudio.phase = "dubbing";
      }
      syncVideoInternalAudioRouting();
      liveBgmPreserver?.syncState?.();
      liveBgmPreserver?.syncPlayback?.();
      syncPreserveBgmControls();
    },
    onCueAudioEnd: () => {
      state.liveWaitingForFirstDub = false;
      const handoffAudio = state.liveHandoffAudio;
      if (handoffAudio) {
        handoffAudio.firstDubComplete = true;
        handoffAudio.vocalSuppressionLatched = true;
        if (handoffAudio.phase === "original") handoffAudio.phase = "dubbing";
      }
      liveBgmPreserver?.syncState?.();
      liveBgmPreserver?.syncPlayback();
      syncVideoInternalAudioRouting();
    },
    getSegmentsRevision: () => liveDubbingRevision,
    getSubtitleOffsetSec: () => Number(state.liveSubtitleOffsetSec || 0),
    getSessionId: () => state.liveSessionId || "",
    getGenerationId: () => {
      const gen = Number(state.liveTelemetry?.generation_id);
      return Number.isFinite(gen) && gen >= 0 ? gen : null;
    },
    closedLoopRecompress: Boolean(state.liveTelemetry?.closed_loop_dubbing ?? prefs.closedLoopDubbing),
    closedLoopMinRequiredSpeed: 1.22,
    isochronousMode: Boolean(state.liveTelemetry?.isochronous_dubbing ?? prefs.isochronousDubbing),
    enabled: false, // 페이지 최초 로드는 항상 대기 후 사용자/초기화 시 활성화
    engine: prefs.engine,
    voiceId: prefs.voiceId,
    femaleVoiceId: prefs.femaleVoice,
    maleVoiceId: prefs.maleVoice,
    lang: resolvePlayerTargetLangForSource(state.liveDetectedLanguage || el("playerSourceLang")?.value || "auto"),
    speed: prefs.speed,
    ttsVolume: prefs.ttsVolume,
    duckLevel: prefs.duckLevel,
    onStatus: renderTtsStatusBadge,
    onError: (msg) => showToast(_tr("toast.dubErrTitle", "AI 더빙 오류"), msg, true),
    onSpeakingChange: () => {
      if (liveOverlayCtrl && typeof liveOverlayCtrl.sync === "function") {
        liveOverlayCtrl.sync();
      }
    },
  });
  return liveTtsDubber;
}

let liveBgmPreserver = null;
let liveBgmPhase = "idle";
let liveBgmProgressInfo = {
  phase: "idle",
  backendId: "",
  stemId: "",
  readyStartSec: 0,
  readyEndSec: 0,
  durationSec: 0,
  progressPct: 0,
  etaSec: null,
  stageLabel: "",
  isPartial: false,
  error: "",
};

function resetLiveBgmState() {
  liveBgmPhase = "idle";
  liveBgmProgressInfo = {
    phase: "idle",
    backendId: "",
    stemId: "",
    readyStartSec: 0,
    readyEndSec: 0,
    durationSec: 0,
    progressPct: 0,
    etaSec: null,
    stageLabel: "",
    isPartial: false,
    error: "",
  };
  liveBgmPreserver?.resetMedia?.();
  syncPreserveBgmControls();
  if (typeof syncTtsMixerUI === "function") {
    syncTtsMixerUI();
  }
}

function formatBgmTimeShort(sec) {
  const safe = Math.max(0, Math.round(Number(sec) || 0));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function formatBgmEtaText(etaSec) {
  if (etaSec === null || etaSec === undefined || !Number.isFinite(Number(etaSec))) return "";
  const safe = Math.max(0, Math.round(Number(etaSec)));
  if (safe <= 0) return "";
  if (safe < 60) return _tr("bgm.etaSec", "약 {sec}초 남음", { sec: safe });
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return secs > 0
    ? _tr("bgm.etaMinSec", "약 {min}분 {sec}초 남음", { min: mins, sec: secs })
    : _tr("bgm.etaMin", "약 {min}분 남음", { min: mins });
}

function getEffectiveBgmDurationSec(explicitDur = 0) {
  const candidates = [
    Number(explicitDur || 0),
    Number(liveBgmProgressInfo?.durationSec || 0),
    Number(state?.liveDurationSec || 0),
    Number(el("liveVideo")?.duration || 0),
  ];
  for (const val of candidates) {
    if (Number.isFinite(val) && val > 0) return val;
  }
  return 0;
}

function renderBgmTimelineLayer(explicitDur = 0) {
  const bgmLayer = el("bufferBgmLayer");
  if (!bgmLayer) return;
  const bgmCtrl = ensureBgmPreserver();
  const wanted = Boolean(bgmCtrl?.isEnabled?.());
  const ttsOn = Boolean(liveTtsDubber?.isEnabled?.() ?? el("liveTtsEnabled")?.checked);
  const info = bgmCtrl?.getProgressInfo?.() || liveBgmProgressInfo;
  const dur = getEffectiveBgmDurationSec(explicitDur);
  const startSec = Math.max(0, Number(info?.readyStartSec || 0));
  const endSec = Math.max(startSec, Number(info?.readyEndSec || 0));
  const span = wanted && ttsOn && (info?.phase === "partial" || info?.phase === "ready")
    ? timelineSpan(startSec, endSec, dur) : null;
  if (!span) {
    bgmLayer.classList.add("hidden");
    bgmLayer.classList.remove("is-complete");
    bgmLayer.style.left = "0%";
    bgmLayer.style.width = "0%";
    return;
  }
  Object.assign(bgmLayer.style, span);
  bgmLayer.classList.toggle("is-complete", info.phase === "ready");
  bgmLayer.classList.remove("hidden");
}

function syncPreserveBgmControls() {
  const bgmCtrl = ensureBgmPreserver();
  const wanted = Boolean(bgmCtrl?.isEnabled?.());
  const active = Boolean(bgmCtrl?.isActive?.());
  const ttsOn = Boolean(liveTtsDubber?.isEnabled?.() ?? el("liveTtsEnabled")?.checked);
  const info = bgmCtrl?.getProgressInfo?.() || liveBgmProgressInfo || {};
  const phase = String(info.phase || liveBgmPhase || "idle");
  const keepOriginal = Boolean(
    state.liveHandoffAudio &&
      state.liveHandoffAudio.phase === "original" &&
      !state.liveHandoffAudio.vocalSuppressionLatched &&
      wanted &&
      ttsOn &&
      state.liveVideoPath &&
      !active
  );
  const dryAudioLabel = phase === "error"
    ? _tr("bgm.separationFailed", "보컬 제거 실패")
    : _tr("bgm.waitingForSeparation", "보컬 제거 대기");
  const pct = phase === "ready" ? 100 : Math.max(0, Math.min(100, Math.round(Number(info.progressPct || 0))));
  const etaText = formatBgmEtaText(info.etaSec);
  const endSec = Math.max(0, Number(info.readyEndSec || 0));
  const startSec = Math.max(0, Number(info.readyStartSec || 0));

  ["quickTtsPreserveBgmChk", "liveHudTtsPreserveBgmChk", "settingsTtsPreserveBgmChk"].forEach((id) => {
    const chk = el(id);
    if (chk) chk.checked = wanted;
  });

  const targetMode = wanted ? "bgm_only" : "original";
  document.querySelectorAll("[data-bgm-mode]").forEach((btn) => {
    const isMatch = (btn.dataset.bgmMode || "original") === targetMode;
    btn.classList.toggle("is-active", isMatch);
    btn.setAttribute("aria-pressed", isMatch ? "true" : "false");
  });

  const badge = el("liveTtsBgmModeBadge");
  if (badge) {
    const showBadge = wanted && ttsOn;
    badge.classList.toggle("hidden", !showBadge);
    if (showBadge) {
      if (active) {
        badge.textContent =
          phase === "partial"
            ? _tr("bgm.badgeAiPct", "보컬 제거(AI {pct}%)", { pct })
            : _tr("bgm.badgeAi", "보컬 제거(AI)");
      } else if (keepOriginal) {
        badge.textContent = dryAudioLabel;
      } else if (phase === "error") {
        badge.textContent = _tr("bgm.badgeFilter", "보컬 제거(실시간 필터)");
      } else {
        badge.textContent =
          pct > 0
            ? _tr("bgm.badgeRealtimeAiPct", "보컬 제거(실시간 · AI {pct}%)", { pct })
            : _tr("bgm.badgeRealtime", "보컬 제거(실시간)");
      }
    }
  }

  const chip = el("liveBgmStatusChip");
  if (chip) {
    chip.classList.toggle("hidden", !(el("settingsShowBgmStatusChip")?.checked ?? true));
    chip.disabled = !ttsOn;
    chip.setAttribute("aria-pressed", String(ttsOn && wanted));
    chip.classList.remove("is-realtime", "is-partial", "is-ready", "is-error");
    const toggleHint = wanted
      ? _tr("hud.bgm.hintOff", "원음 보컬 제거 끄기 (보컬 제거 중 배경음 100% 유지)")
      : _tr("hud.bgm.hintOn", "원음 보컬 제거 켜기 (켜면 더빙 중 배경음을 줄이지 않고 100% 유지)");
    chip.style.setProperty("--bgm-pct", "0%");
    const preparing = wanted && ttsOn && state.liveVideoPath && (phase === "separating" || phase === "partial");
    const chipLabel = keepOriginal
      ? dryAudioLabel
      : !preparing
      ? _tr("hud.bgm.chipLabel", "보컬 제거")
      : pct > 0 && pct < 100
      ? _tr("hud.bgm.preparingPct", "보컬 제거 준비 중 {pct}%", { pct })
      : _tr("hud.bgm.preparing", "보컬 제거 준비 중");
    const chipText = chip.querySelector(".bgm-chip-text");
    if (chipText && chipText.textContent !== chipLabel) chipText.textContent = chipLabel;
    chip.title = ttsOn ? toggleHint : _tr("hud.bgm.chipTitle", "한국어 더빙을 켜면 원음 보컬 제거를 사용할 수 있어요.");
    if (wanted && ttsOn && state.liveVideoPath) {
      chip.style.setProperty("--bgm-pct", `${pct}%`);
      if (keepOriginal) {
        chip.classList.toggle("is-error", phase === "error");
        chip.title = phase === "error"
          ? _tr("bgm.originalOnError", "보컬 제거에 실패해 원음을 유지합니다")
          : _tr("bgm.waitForStem", "현재 구간의 반주가 준비되면 원음 보컬을 제거합니다");
      } else if (phase === "ready") {
        chip.classList.add("is-ready");
        chip.title = _tr("bgm.chipReadyTitle", "전체 구간 AI 반주({backend}) 준비됨 · {hint}", {
          backend: info.backendId || "HTDemucs",
          hint: toggleHint,
        });
      } else if (phase === "partial") {
        chip.classList.add("is-partial");
        chip.title = [
          `${info.stageLabel || _tr("bgm.stagePartialDefault", "AI 반주 선행 재생")} ${pct}%`,
          endSec > startSec
            ? _tr("bgm.spanReady", "{start}~{end} 준비됨", {
                start: formatBgmTimeShort(startSec),
                end: formatBgmTimeShort(endSec),
              })
            : "",
          etaText,
          toggleHint,
        ].filter(Boolean).join(" · ");
      } else if (phase === "error") {
        chip.classList.add("is-error");
        chip.title = _tr("bgm.chipErrTitle", "{err} · 실시간 필터 적용 · {hint}", {
          err: info.error || _tr("bgm.aiSepFailDefault", "AI 분리 실패"),
          hint: toggleHint,
        });
      } else {
        chip.classList.add("is-realtime");
        chip.title = [
          _tr("bgm.realtimeWebAudio", "실시간 Web Audio 필터로 보컬 억제 중"),
          `${info.stageLabel || _tr("bgm.stagePreparingDefault", "AI 반주 준비 중")}${pct > 0 ? ` ${pct}%` : ""}`,
          etaText,
          toggleHint,
        ].filter(Boolean).join(" · ");
      }
    }
    chip.setAttribute("aria-label", chip.title);
  }

  renderBgmTimelineLayer();
  syncPlayerWorkAction();
}

function setPreserveBgmMode(nextVal, { fromToggle = true } = {}) {
  const bgmCtrl = ensureBgmPreserver();
  const enabled = Boolean(nextVal);
  if (!bgmCtrl) return;
  bgmCtrl.setEnabled(enabled);
  syncVideoInternalAudioRouting();
  if (fromToggle && enabled && !liveTtsDubber?.isEnabled?.()) {
    showToast(_tr("toast.bgmScheduledTitle", "BGM 유지 예약"), _tr("toast.bgmScheduledBody", "AI 더빙을 켜면 배경음 보존 트랙이 자동으로 동기화됩니다."));
  }
  syncPreserveBgmControls();
  syncTtsMixerUI?.();
}

function ensureBgmPreserver() {
  if (liveBgmPreserver || !window.SnapPlayerBgmPreserver) return liveBgmPreserver;
  liveBgmPreserver = window.SnapPlayerBgmPreserver.createBgmPreserver({
    getVideo: () => el("liveVideo"),
    getSessionId: () => state.liveSessionId || "",
    getVideoPath: () => state.liveVideoPath || el("playerVideoPath")?.value || "",
    isTtsEnabled: () => Boolean(liveTtsDubber?.isEnabled?.()),
    canStartSeparation: () => canStartBgmSeparation(),
    canRouteStem: () => isVocalRemovalUnlocked(),
    setStemOutput: (element, audible, immediate) => Boolean(liveTtsDubber?.setStemOutput?.(element, audible, immediate)),
    onStatus: (info) => {
      if (!info) return;
      const prevPhase = liveBgmPhase;
      liveBgmPhase = String(info.phase || "idle");
      liveBgmProgressInfo = {
        ...liveBgmProgressInfo,
        ...info,
        phase: liveBgmPhase,
      };
      syncPreserveBgmControls();
      if (typeof syncTtsMixerUI === "function") {
        syncTtsMixerUI();
      }
      // 일반 진행/전환(separating/partial/ready)은 상단 상태 칩·타임라인·믹서 진행률 바로 상시 노출되므로 중복 토스트 생략
      if (liveBgmPhase === "error" && prevPhase !== "error" && info.error) {
        if (state.liveHandoffAudio) {
          showToast(_tr("bgm.originalOnError", "보컬 제거에 실패해 원음을 유지합니다"), info.error, true);
        } else {
          showToast(_tr("toast.bgmFallbackTitle", "BGM 실시간 필터 유지"), _tr("toast.bgmFallbackBody", "{err} (내장 실시간 필터 유지)", { err: info.error }), true);
        }
      }
    },
    onRestoreRouting: () => {
      const handoffAudio = state.liveHandoffAudio;
      if (handoffAudio && (handoffAudio.phase !== "original" || handoffAudio.vocalSuppressionLatched)) {
        handoffAudio.phase = liveBgmPreserver?.isActive() ? "instrumental" : "dubbing";
      }
      syncVideoInternalAudioRouting();
      syncPreserveBgmControls();
      if (typeof syncTtsMixerUI === "function") {
        syncTtsMixerUI();
      }
    },
  });
  return liveBgmPreserver;
}

async function runTtsVoiceTestSample(triggerBtn = null) {
  const dubber = ensureTtsDubber();
  if (!dubber) return;
  const ttsEngineSel = el("liveTtsEngine");
  const ttsVoiceSel = el("liveTtsVoice");
  const ttsSpeedSel = el("liveTtsSpeed");
  const liveTestBtn = el("liveTtsTestBtn");
  const popTestBtn = el("liveTtsMixerTestBtn");
  const quickTestBtn = el("quickTtsTestBtn");
  const settingsTestBtn = el("settingsTtsTestBtn");
  const allBtns = [triggerBtn, liveTestBtn, popTestBtn, quickTestBtn, settingsTestBtn].filter(Boolean);
  allBtns.forEach((b) => {
    b.disabled = true;
  });

  const curTtsPrefs = loadTtsPrefs();
  dubber.updateConfig({
    engine: normalizeTtsEngineChoice(ttsEngineSel?.value || el("settingsTtsEngine")?.value || "supertonic"),
    voiceId: ttsVoiceSel?.value || el("settingsTtsVoice")?.value || el("quickTtsVoiceSelect")?.value || "auto",
    femaleVoiceId: curTtsPrefs.femaleVoice,
    maleVoiceId: curTtsPrefs.maleVoice,
    speed: Number(ttsSpeedSel?.value || el("settingsTtsSpeed")?.value || el("quickTtsSpeedSelect")?.value || 1.08),
    lang: resolvePlayerTargetLangForSource(state.liveDetectedLanguage || el("playerSourceLang")?.value || "auto"),
  });

  try {
    const res = await dubber.playTestSample();
    const usedVoice = res.voiceId || ttsVoiceSel?.value || "auto";
    showToast(
      _tr("toast.dubTestTitle", "AI 더빙 테스트 재생"),
      _tr("toast.dubTestBody", "{engine} · {voice} · {sec}초", { engine: res.engine || "supertonic", voice: usedVoice, sec: res.durationSec.toFixed(2) })
    );
  } catch (err) {
    showToast(_tr("toast.dubTestFailTitle", "AI 더빙 테스트 실패"), err?.message || _tr("toast.dubTestFailBody", "샘플 합성 오류"), true);
  } finally {
    const ttsOn = Boolean(el("liveTtsEnabled")?.checked);
    if (liveTestBtn) liveTestBtn.disabled = !ttsOn;
    if (popTestBtn) popTestBtn.disabled = !ttsOn;
    if (quickTestBtn) quickTestBtn.disabled = false;
    if (settingsTestBtn) settingsTestBtn.disabled = false;
    if (triggerBtn && ![liveTestBtn, popTestBtn, quickTestBtn, settingsTestBtn].includes(triggerBtn)) {
      triggerBtn.disabled = false;
    }
  }
}

function syncTtsTickTimer() {
  const active = Boolean(liveTtsDubber?.isEnabled?.());
  if (active && !liveTtsTickTimer) {
    liveTtsTickTimer = setInterval(() => liveTtsDubber?.tick(), 45);
  } else if (!active && liveTtsTickTimer) {
    clearInterval(liveTtsTickTimer);
    liveTtsTickTimer = null;
  }
  ensureBgmPreserver()?.syncState();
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
  if (state.liveHandoffPreload) return;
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


function syncPlayerExportButtons({ disabled = null, ready = null } = {}) {
  ["playerExportSmiBtn", "playerExportSrtBtn", "playerMuxVideoBtn"].forEach((id) => {
    const btn = el(id);
    if (!btn) return;
    if (disabled !== null) {
      btn.disabled = Boolean(disabled) || !(state.liveSessionId || state.liveExportSessionId);
    }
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
  const label = depth > 0 ? _tr("edit.undoCount", "되돌리기 ({count})", { count: depth }) : _tr("edit.undo", "되돌리기");
  el("liveUndoEditLabel").textContent = label;
  btn.setAttribute("aria-label", label);
  btn.title = `${label} (Ctrl+Z)`;
}

function syncLiveSaveButtonUI() {
  const btn = el("liveSaveEditsBtn");
  if (!btn) return;
  const hasSegs = Array.isArray(state.liveSegments) && state.liveSegments.length > 0;
  const exportSid = state.liveSessionId || state.liveExportSessionId;
  btn.classList.toggle("hidden", !hasSegs);
  btn.disabled = !hasSegs || !exportSid || state.liveSavingEdits;
  const dirtyCount = state.livePendingEdits ? state.livePendingEdits.size : 0;
  const failed = hasSegs && Boolean(state.liveSaveError) && !state.liveSavingEdits;
  btn.classList.toggle("is-dirty", dirtyCount > 0 && !state.liveSavingEdits && !failed);
  btn.classList.toggle("is-saved", dirtyCount === 0 && Boolean(state.liveHasSavedState) && !state.liveSavingEdits && !failed);
  btn.classList.toggle("is-saving", Boolean(state.liveSavingEdits));
  btn.classList.toggle("is-error", failed);
  const errorBox = el("liveSaveEditsError");
  if (errorBox) {
    const message = failed ? _tr("edit.saveErrInline", "교정 저장 실패 · {err}", { err: state.liveSaveError }) : "";
    if (errorBox.textContent !== message) errorBox.textContent = message;
    errorBox.classList.toggle("hidden", !failed);
  }
  let label = _tr("edit.saveBtn", "교정 저장");
  if (state.liveSavingEdits) {
    label = _tr("edit.savingBtn", "저장 중");
  } else if (failed) {
    label = _tr("edit.retrySaveBtn", "다시 시도");
  } else if (dirtyCount > 0) {
    label = _tr("edit.saveDirtyCount", "교정 저장 ({count})", { count: dirtyCount });
  } else if (state.liveHasSavedState) {
    label = _tr("edit.savedDoneBtn", "저장됨");
  }
  const labelEl = el("liveSaveEditsLabel");
  if (labelEl.textContent !== label) labelEl.textContent = label;
  btn.setAttribute("aria-label", label);
  btn.title = `${label} (Ctrl+S)`;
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
  const clean = String(rawUrl || "").trim();
  if (!clean) return "";
  try {
    const normalized = /^https?:\/\//i.test(clean) ? clean : `https://${clean}`;
    const u = new URL(normalized);
    const host = u.hostname.toLowerCase();
    const parts = u.pathname.replace(/^\/+|\/+$/g, "").split("/").filter(Boolean);
    if (host === "youtu.be" || host.endsWith(".youtu.be")) {
      return parts[0] || "";
    }
    const vParam = u.searchParams.get("v");
    if (vParam) return vParam;
    if (parts.length >= 2 && ["shorts", "live", "embed", "v"].includes(parts[0].toLowerCase())) {
      return parts[1] || "";
    }
    return "";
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
    if (!res.ok) throw new Error(data.detail || _tr("playlist.loadFailErr", "연속 재생 목록을 불러오지 못했습니다."));
    const items = Array.isArray(data.items) ? data.items : [];
    if (!items.length) {
      if (autoplay) {
        const errMsg = (data.errors || [])[0] || _tr("playlist.noPlayableErr", "재생 가능한 영상을 찾지 못했습니다.");
        showToast(_tr("toast.playlistEmptyTitle", "목록 비어 있음"), errMsg, true);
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
      showToast(_tr("toast.playlistReadyTitle", "연속 시청 목록 준비 완료"), _tr("toast.playlistReadyBody", "{count}편이 대기열에 등록되었습니다.", { count: items.length }));
    }
    return true;
  } catch (err) {
    if (autoplay) showToast(_tr("toast.playlistFailTitle", "목록 로드 실패"), err.message, true);
    return false;
  }
}

async function prepareAndAttachLocalPreview(video, videoPath, prepToken) {
  const previewSrc = buildMediaPreviewSrc(videoPath);
  const applySrcNow = () => {
    if (state.liveVideoPath !== videoPath || state.livePreviewPrepToken !== prepToken) return;
    if (video.getAttribute("src") !== previewSrc) {
      video.src = previewSrc;
      video.load();
    }
    if (state.livePendingPreviewPlay) {
      state.livePendingPreviewPlay = false;
      if (!window.__snapYoutubeHome?.isActive?.()) requestLivePlayback(video);
    }
    syncLiveStageEmptyState();
    liveOverlayCtrl.sync();
  };

  try {
    const statUrl = `/api/media/preview/status?path=${encodeURIComponent(videoPath)}`;
    const statRes = await fetch(statUrl);
    if (!statRes.ok) {
      applySrcNow();
      return;
    }
    let info = await statRes.json();
    if (info.state === "ready") {
      applySrcNow();
      return;
    }

    // 대용량 리먹스·B-프레임 PTS 보정이 필요한 경우 진행률을 표시하며 백그라운드 완료 대기
    if (state.liveVideoPath !== videoPath || state.livePreviewPrepToken !== prepToken) return;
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
        statusEl.textContent = _tr("player.compatOptimizing", "영상 프레임·컨테이너 호환 최적화: {msg}", { msg: info.message });
      }
      await sleep(350);
      const pollRes = await fetch(statUrl);
      if (!pollRes.ok) break;
      info = await pollRes.json();
    }
    applySrcNow();
  } catch {
    applySrcNow();
  }
}

function setLiveStoryboardSpec(spec, videoPath) {
  if (state.liveStoryboardPollTimer) {
    clearTimeout(state.liveStoryboardPollTimer);
    state.liveStoryboardPollTimer = null;
  }
  const sheets = Array.isArray(spec?.sheets) ? spec.sheets.filter((s) => s && s.url) : [];
  if (!videoPath || !sheets.length) {
    state.liveStoryboard = null;
    return null;
  }
  const next = {
    path: videoPath,
    kind: String(spec.kind || "youtube"),
    status: String(spec.status || "ready"),
    frameWidth: Math.max(1, Number(spec.frame_width || 160)),
    frameHeight: Math.max(1, Number(spec.frame_height || 90)),
    sheets,
    sheetCache: new Map(),
  };
  state.liveStoryboard = next;
  return next;
}

function preloadStoryboardSheet(sb, sheetIdx, onReady = null) {
  if (!sb || sheetIdx < 0 || sheetIdx >= sb.sheets.length) return "error";
  const url = sb.sheets[sheetIdx]?.url;
  if (!url) return "error";
  const cached = sb.sheetCache.get(url);
  if (cached) {
    if (cached.status === "ready") return "ready";
    if (onReady && typeof cached.callbacks?.add === "function") cached.callbacks.add(onReady);
    return cached.status;
  }
  if (typeof Image !== "function") {
    const fallbackEntry = { status: "ready", img: null, callbacks: null };
    sb.sheetCache.set(url, fallbackEntry);
    return "ready";
  }
  const entry = { status: "loading", img: null, callbacks: new Set() };
  if (onReady) entry.callbacks.add(onReady);
  sb.sheetCache.set(url, entry);
  const img = new Image();
  entry.img = img;
  img.onload = () => {
    if (state.liveStoryboard !== sb) return;
    entry.status = "ready";
    const pending = Array.from(entry.callbacks);
    entry.callbacks.clear();
    for (const cb of pending) {
      try {
        cb();
      } catch {
        // 콜백 예외가 다른 프리로더를 막지 않도록 무시
      }
    }
  };
  img.onerror = () => {
    entry.status = "error";
    entry.callbacks.clear();
  };
  img.src = url;
  return entry.status;
}

function resolveSeekStoryboardTile(timeSec, onSheetLoaded = null) {
  const sb = state.liveStoryboard;
  if (!sb || sb.path !== state.liveVideoPath || sb.status !== "ready" || !sb.sheets?.length) {
    return null;
  }
  const t = Math.max(0, Number(timeSec) || 0);
  let sheetIdx = sb.sheets.findIndex((s) => t >= Number(s.start_sec || 0) && t < Number(s.end_sec || 0));
  if (sheetIdx < 0) {
    sheetIdx = t >= Number(sb.sheets[sb.sheets.length - 1]?.end_sec || 0) ? sb.sheets.length - 1 : 0;
  }
  const sheet = sb.sheets[sheetIdx];
  const st = preloadStoryboardSheet(sb, sheetIdx, onSheetLoaded);
  if (sheetIdx + 1 < sb.sheets.length) preloadStoryboardSheet(sb, sheetIdx + 1);
  if (st !== "ready") return { ready: false };

  const startSec = Number(sheet.start_sec || 0);
  const endSec = Number(sheet.end_sec || 0);
  const span = Math.max(0.001, endSec - startSec);
  const localRatio = Math.max(0, Math.min(0.999999, (t - startSec) / span));
  const cols = Math.max(1, Number(sheet.cols || 1));
  const rows = Math.max(1, Number(sheet.rows || 1));
  const count = Math.max(1, Number(sheet.count || cols * rows || 1));
  const frameIdx = Math.min(count - 1, Math.max(0, Math.floor(localRatio * count)));
  const col = frameIdx % cols;
  const row = Math.floor(frameIdx / cols);
  const aspect = sb.frameHeight / Math.max(1, sb.frameWidth);
  let cardW = 176;
  let cardH = Math.round(cardW * aspect);
  if (cardH > 132) {
    cardH = 132;
    cardW = Math.max(76, Math.round(cardH / Math.max(0.1, aspect)));
  }
  return {
    ready: true,
    url: sheet.url,
    cardW,
    cardH,
    bgSize: `${cols * cardW}px auto`,
    bgPos: `-${col * cardW}px -${row * cardH}px`,
  };
}

async function requestLocalStoryboard(videoPath, token, attempt = 0) {
  if (!videoPath || isYouTubeUrl(videoPath)) return;
  if (state.liveStoryboardToken !== token || state.liveVideoPath !== videoPath) return;
  try {
    const dur = Math.max(0, Number(state.liveDurationSec || el("liveVideo")?.duration || 0));
    const res = await fetch(
      `/api/media/local-storyboard?path=${encodeURIComponent(videoPath)}&duration=${dur.toFixed(3)}`
    );
    if (!res.ok) return;
    if (state.liveStoryboardToken !== token || state.liveVideoPath !== videoPath) return;
    const data = await res.json();
    if (data?.status === "ready" && Array.isArray(data.sheets) && data.sheets.length > 0) {
      const sb = setLiveStoryboardSpec(data, videoPath);
      if (sb) preloadStoryboardSheet(sb, 0);
      return;
    }
    if (data?.status === "generating" && attempt < 24) {
      const delayMs = attempt < 5 ? 900 : 1800;
      state.liveStoryboardPollTimer = setTimeout(() => {
        void requestLocalStoryboard(videoPath, token, attempt + 1);
      }, delayMs);
    }
  } catch {
    // 스토리보드 생성·조회 실패 시 기존 텍스트 툴팁 유지
  }
}

function setupLiveStoryboardForMedia(videoPath, mediaMeta = null) {
  state.liveStoryboardToken = (state.liveStoryboardToken || 0) + 1;
  const tok = state.liveStoryboardToken;
  if (state.liveStoryboardPollTimer) {
    clearTimeout(state.liveStoryboardPollTimer);
    state.liveStoryboardPollTimer = null;
  }
  if (!videoPath) {
    setLiveStoryboardSpec(null, "");
    return;
  }
  if (mediaMeta?.storyboard?.sheets?.length) {
    const sb = setLiveStoryboardSpec(mediaMeta.storyboard, videoPath);
    if (sb) preloadStoryboardSheet(sb, 0);
    return;
  }
  setLiveStoryboardSpec(null, videoPath);
  if (!isYouTubeUrl(videoPath)) {
    void requestLocalStoryboard(videoPath, tok, 0);
  }
}

function attachLiveVideo(videoPath, mediaMeta = null, initialPreviewSec = null) {
  if (!videoPath) return false;
  const video = el("liveVideo");
  const pairedAudio = el("livePairedAudio");
  if (typeof state._nativeDubErrorCleanup === "function") {
    try {
      state._nativeDubErrorCleanup();
    } catch {}
    state._nativeDubErrorCleanup = null;
  }
  const changed = state.liveVideoPath !== videoPath;
  if (changed) {
    hideYouTubeBootOverlay();
    state.liveVideoPath = videoPath;
    state.liveHandoffAudio = null;
    state.liveWaitingForFirstDub = Boolean(liveTtsDubber?.isEnabled?.() ?? el("liveTtsEnabled")?.checked);
    state.liveDubSessionStartedAtMs = performance.now();
    state.liveFirstSubArrivedAtMs = 0;
    state.liveModelBlockedPath = "";
    state.livePreviewPrepToken = (state.livePreviewPrepToken || 0) + 1;
    state.livePendingPreviewPlay = false;
    state.liveMediaTitle =
      (mediaMeta && mediaMeta.title) || (videoPath ? String(videoPath).split(/[\\/]/).pop() : "");
    state.liveTranslatedMediaTitle = "";
    state.liveTranslatedMediaLang = "";
    state.liveEffectiveTargetLang = "";
    state.liveMediaMeta = mediaMeta ? { ...mediaMeta } : null;
    state.liveExportSessionId = null;
    state.liveDurationSec = mediaMeta?.duration_sec ? Number(mediaMeta.duration_sec) : 0;
    state.liveIntervals = [];
    clearTimeout(state.liveNextUpTimer);
    state.liveNextUpTimer = null;
    clearSwapSnapshot(true);
    liveTtsDubber?.resetMedia();
    resetLiveBgmState();
    state.liveSubtitleOffsetSec = 0;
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
    attachPairedAudioMeta(
      video,
      pairedAudio,
      hlsAttached && !mediaMeta?.force_paired_audio ? null : mediaMeta
    );
    if (!hlsAttached && Number.isFinite(initialPreviewSec) && initialPreviewSec > 0) {
      // Set the initial position before the decoder starts buffering the preview.
      video.currentTime = initialPreviewSec;
      if (state.livePairedAudioActive) pairedAudio.currentTime = initialPreviewSec;
    }
    setupYouTubeQualityForMedia(videoPath, mediaMeta);
    state.ytNativeDubActive = Boolean(mediaMeta?.yt_native_dub_active);
    state.liveOfficialChapters = Array.isArray(mediaMeta?.chapters)
      ? mediaMeta.chapters.map((c) => ({ ...c, source: "official" }))
      : [];
    state.liveChapterVideoId = String(mediaMeta?.video_id || "");
    state.liveChapterVariants = [];
    state.liveChapterRestored = false;
    state.liveChapterLang = resolvePreferredChapterLang();
    setupChaptersForMedia(mediaMeta?.chapters || [], {
      source: state.liveOfficialChapters.length ? "official" : "",
      lang: state.liveChapterLang,
      variants: [],
    });
    state.liveYoutubeSubtitleInfo = mediaMeta?.subtitle_info || null;
    closeLiveSourcePopover();
    updateLiveSubtitleSourceBar({ kind: "", label: "", restoredFromSave: false });
    hideAutoPolicyChip();
    state.liveHasPreviousSource = false;
    el("liveRevertSourceBtn")?.classList.add("hidden");
    rebuildLiveTranscript([]);
    void restoreSavedChaptersForMedia(videoPath, mediaMeta);
    setupLiveStoryboardForMedia(videoPath, mediaMeta);
    setBufferedAheadLabel(0);
    setLiveStatusBadge("idle");
    el("liveStatusMessage").textContent = mediaMeta?.title
      ? _tr("live.ytReadyAutoStart", "YouTube 준비 완료: {title} — 자동으로 실시간 자막을 시작합니다...", { title: mediaMeta.title })
      : _tr("live.newReadyAutoStart", "새 영상 준비 완료 — 자동으로 실시간 자막을 시작합니다...");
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
      const mergedMeta = { ...(state.liveMediaMeta || {}), ...mediaMeta };
      if (!mediaMeta.force_paired_audio) delete mergedMeta.force_paired_audio;
      if (!mediaMeta.yt_native_dub_active) delete mergedMeta.yt_native_dub_active;
      state.liveMediaMeta = mergedMeta;
      state.ytNativeDubActive = Boolean(mediaMeta.yt_native_dub_active);
      const hlsUrl = String(mediaMeta?.hls_url || "").trim();
      const hlsAttached = Boolean(
        hlsUrl && (state.ytHlsSourceUrl === hlsUrl || attachLiveHlsStream(video, videoPath, hlsUrl, mediaMeta))
      );
      attachPairedAudioMeta(
        video,
        pairedAudio,
        hlsAttached && !mediaMeta?.force_paired_audio ? null : mediaMeta
      );
      if (!state.ytQualities.length && mediaMeta?.qualities?.length) {
        setupYouTubeQualityForMedia(videoPath, mediaMeta);
      }
      if (mediaMeta?.storyboard && (!state.liveStoryboard || state.liveStoryboard.path !== videoPath)) {
        setupLiveStoryboardForMedia(videoPath, mediaMeta);
      }
    }
  }
  disableNativeTracks(video);
  ensureBgmPreserver()?.syncState();
  syncLiveStageEmptyState();
  liveOverlayCtrl.sync();
  renderBufferMap();
  syncPlayerPathDisplay();
  syncLiveMediaMetaBar();
  syncLiveHeaderTitle();
  window.__snapYoutubeHome?.syncPlaybackControls?.();
  if (isYouTubeUrl(videoPath) && (state.liveMediaMeta?.uploader || state.liveMediaMeta?.channel_url)) {
    void resolveChannelAvatarAsync(videoPath, state.liveMediaMeta);
  }
  if (changed) {
    void translateLiveMediaTitleAsync();
  }
  return changed;
}

function _applyYouTubeBootThumbnail(primaryUrl, vidId = "") {
  const bg = el("liveYoutubeBootBg");
  if (!bg) return;
  const candidates = [];
  const cleanPrimary = String(primaryUrl || "").trim();
  if (cleanPrimary) candidates.push(cleanPrimary);
  if (vidId) {
    const enc = encodeURIComponent(vidId);
    candidates.push(`https://i.ytimg.com/vi/${enc}/hqdefault.jpg`);
    candidates.push(`https://i.ytimg.com/vi/${enc}/mqdefault.jpg`);
  }
  const unique = [...new Set(candidates)];
  if (!unique.length) {
    bg.onerror = null;
    bg.onload = null;
    bg.removeAttribute("src");
    bg.classList.add("hidden");
    return;
  }
  let idx = 0;
  const tryNext = () => {
    if (idx >= unique.length) {
      bg.onerror = null;
      bg.classList.add("hidden");
      return;
    }
    bg.src = unique[idx++];
  };
  bg.onload = () => {
    bg.classList.remove("hidden");
  };
  bg.onerror = () => {
    tryNext();
  };
  bg.classList.add("hidden");
  tryNext();
}

function showYouTubeBootOverlay(rawUrl) {
  const overlay = el("liveYoutubeBootOverlay");
  const stage = el("liveVideoStage");
  const titleEl = el("liveYoutubeBootTitle");
  state.liveBooting = true;
  if (stage) stage.classList.add("is-booting");
  if (!overlay) return;
  const vidId = extractYouTubeVideoIdClient(rawUrl);
  _applyYouTubeBootThumbnail("", vidId);
  if (titleEl) {
    titleEl.textContent = _tr("ytBoot.analyzingTitle", "유튜브 영상 정보 및 고화질 스트림 분석 중...");
  }
  updateYouTubeBootStage("link");
  const elapsedEl = el("liveYoutubeBootElapsed");
  if (elapsedEl) elapsedEl.textContent = _tr("sum.elapsedSec", "{sec}초", { sec: "0.0" });
  overlay.classList.remove("hidden");
  overlay.setAttribute("aria-hidden", "false");
}

function updateYouTubeBootStage(stepName, customTitle = null) {
  const titleEl = el("liveYoutubeBootTitle");
  if (customTitle && titleEl) titleEl.textContent = customTitle;
  const stepsWrap = el("liveYoutubeBootSteps");
  if (!stepsWrap) return;
  const order = ["link", "stream", "audio"];
  const curIdx = order.indexOf(stepName);
  stepsWrap.querySelectorAll(".yt-boot-step").forEach((node) => {
    const idx = order.indexOf(node.dataset?.bootStep || "");
    node.classList.toggle("is-done", idx >= 0 && idx < curIdx);
    node.classList.toggle("is-active", idx === curIdx);
  });
}

function hideYouTubeBootOverlay() {
  state.liveBooting = false;
  el("liveVideoStage")?.classList.remove("is-booting");
  const overlay = el("liveYoutubeBootOverlay");
  if (!overlay) return;
  overlay.classList.add("hidden");
  overlay.setAttribute("aria-hidden", "true");
}

const YOUTUBE_LANG_LABELS = window.SnapPlayerMediaSession.YOUTUBE_LANG_LABELS;

const mediaSessionCtrl = window.SnapPlayerMediaSession.createController({
  state,
  el,
  resolvePlayerTargetLangForSource: (...args) => resolvePlayerTargetLangForSource(...args),
  showAppDialog: (...args) => showAppDialog(...args),
  attachLiveVideo: (...args) => attachLiveVideo(...args),
  attachPairedAudioMeta: (...args) => attachPairedAudioMeta(...args),
  stopLiveSession: (...args) => stopLiveSession(...args),
  startLiveSession: (...args) => startLiveSession(...args),
  rebuildLiveTranscript: (...args) => rebuildLiveTranscript(...args),
  resolveYouTubeMetadata: (...args) => resolveYouTubeMetadata(...args),
  showYouTubeBootOverlay: (...args) => showYouTubeBootOverlay(...args),
  hideYouTubeBootOverlay: (...args) => hideYouTubeBootOverlay(...args),
  updateYouTubeBootStage: (...args) => updateYouTubeBootStage(...args),
  setLiveStatusBadge: (...args) => setLiveStatusBadge(...args),
  setLiveWorkProgress: (...args) => setLiveWorkProgress(...args),
  syncPlayerWorkAction: (...args) => syncPlayerWorkAction(...args),
  syncPlayerPathDisplay: (...args) => syncPlayerPathDisplay(...args),
  recordRecentTitle: (...args) => recordRecentTitle(...args),
  extractYouTubeVideoIdClient: (...args) => extractYouTubeVideoIdClient(...args),
  applyYouTubeBootThumbnail: (...args) => _applyYouTubeBootThumbnail(...args),
  isYouTubeUrl: (...args) => isYouTubeUrl(...args),
  isMultiSourceOrPlaylistInput: (...args) => isMultiSourceOrPlaylistInput(...args),
  expandPlayerPlaylist: (...args) => expandPlayerPlaylist(...args),
  extractYouTubePlaylistParam: (...args) => extractYouTubePlaylistParam(...args),
  ensureTtsDubber: (...args) => ensureTtsDubber(...args),
  syncTtsTickTimer: (...args) => syncTtsTickTimer(...args),
  updateLiveSubtitleSourceBar: (...args) => updateLiveSubtitleSourceBar(...args),
  showToast: (...args) => showToast(...args),
  getLivePlaybackFeedback: () => livePlaybackFeedback,
  getYoutubeClipboardPreview: () => youtubeClipboardPreview,
  showAutoPolicyChip: (...args) => showAutoPolicyChip(...args),
  syncHudControls: () => {
    syncMinimalHudAndDevDiagnostics();
    window.__syncCustomHudControls?.();
  },
  onYoutubeAudioModePersisted: (mode) => persistActiveSessionAudioMode(mode),
});

function persistActiveSessionAudioMode(audioMode) {
  const sid = String(state.liveSessionId || "").trim();
  if (!sid || typeof fetch !== "function") return;
  void fetch(`/api/player/sessions/${encodeURIComponent(sid)}/audio-mode`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ audio_mode: String(audioMode || "").trim() }),
  }).catch(() => {});
}

function getAvailableYoutubeDubTrack(mediaMeta = state.liveMediaMeta) {
  if (!mediaMeta) return null;
  const matched = findMatchingYoutubeDubTrack(mediaMeta);
  if (matched) return matched;
  const tracks = Array.isArray(mediaMeta?.dubbed_audio_tracks) ? mediaMeta.dubbed_audio_tracks : [];
  return tracks[0] || null;
}

function syncYoutubeAudioTrackHudUI() {
  const row = el("liveHudAudioTrackRow");
  const dubTrack = getAvailableYoutubeDubTrack(state.liveMediaMeta);
  const hasYtDub = Boolean(isYouTubeUrl(state.liveVideoPath || "") && dubTrack);
  if (row) {
    row.classList.toggle("hidden", !hasYtDub);
  }
  const ytBtn = el("liveHudYtDubTrackBtn");
  if (ytBtn && dubTrack) {
    const langLabel = String(dubTrack.label || dubTrack.lang_base || dubTrack.lang || "").trim();
    ytBtn.textContent = langLabel
      ? _tr("hud.tts.trackYtLang", "유튜브 ({lang})", { lang: langLabel })
      : _tr("hud.tts.trackYt", "유튜브 공식");
  }
  const ytDubOn = Boolean(state.ytNativeDubActive);
  const aiDubOn = Boolean(!ytDubOn && (liveTtsDubber?.isEnabled?.() ?? el("liveTtsEnabled")?.checked));
  const activeMode = ytDubOn ? "yt_dub" : aiDubOn ? "ai_dub" : "original";
  document.querySelectorAll("[data-audio-track-mode]").forEach((btn) => {
    const isAct = btn.dataset.audioTrackMode === activeMode;
    btn.classList.toggle("is-active", isAct);
    btn.setAttribute("aria-pressed", isAct ? "true" : "false");
  });
}

function switchYoutubeAudioTrackMode(mode, { quiet = false } = {}) {
  const norm = String(mode || "").trim().toLowerCase();
  const chk = el("liveTtsEnabled");
  const video = el("liveVideo");
  if (norm === "yt_dub") {
    const track = getAvailableYoutubeDubTrack(state.liveMediaMeta);
    if (!track || !state.liveVideoPath) return false;
    state.ytNativeDubPreferred = true;
    activateYoutubeNativeDubPlayback(state.liveVideoPath, state.liveMediaMeta, track, {
      skipPlay: Boolean(video?.paused),
      audioSwapOnly: true,
      preserveSubtitleBar: Boolean(state.liveSessionId),
    });
    if (!quiet) {
      const langLabel = String(track.label || track.lang_base || "ko").trim();
      liveOverlayCtrl?.showHud?.(
        _tr("hud.tts.nativeDubOnHud", "유튜브 공식 더빙({lang}) 켜짐", { lang: langLabel })
      );
    }
    return true;
  }
  const emitTtsChange = () => {
    if (!chk) return;
    if (typeof chk.dispatchEvent === "function") {
      chk.dispatchEvent(typeof Event === "function" ? new Event("change") : { type: "change" });
    }
  };
  if (norm === "ai_dub") {
    state.ytNativeDubPreferred = false;
    if (state.ytNativeDubActive) {
      deactivateYoutubeNativeDubPlayback({ audioSwapOnly: true, targetAiDub: true });
    }
    if (chk) {
      chk.checked = true;
      emitTtsChange();
    }
    if (!quiet) liveOverlayCtrl?.showHud?.(_tr("hud.tts.onHud", "AI 더빙 켜짐"));
    return true;
  }
  state.ytNativeDubPreferred = false;
  if (state.ytNativeDubActive) {
    deactivateYoutubeNativeDubPlayback({ audioSwapOnly: true });
  }
  if (chk && chk.checked) {
    chk.checked = false;
    emitTtsChange();
  } else {
    syncMinimalHudAndDevDiagnostics();
    window.__syncCustomHudControls?.();
  }
  if (!quiet) liveOverlayCtrl?.showHud?.(_tr("hud.tts.nativeDubOffHud", "원어 오디오로 복귀"));
  return true;
}

let _autoPolicyChipTimer = null;

function hideAutoPolicyChip() {
  if (_autoPolicyChipTimer) {
    clearTimeout(_autoPolicyChipTimer);
    _autoPolicyChipTimer = null;
  }
  const chip = el("liveAutoPolicyChip");
  if (chip) chip.classList.add("hidden");
}

function scheduleAutoPolicyChipHide(delayMs = 6000) {
  if (_autoPolicyChipTimer) {
    clearTimeout(_autoPolicyChipTimer);
    _autoPolicyChipTimer = null;
  }
  _autoPolicyChipTimer = setTimeout(() => {
    _autoPolicyChipTimer = null;
    el("liveAutoPolicyChip")?.classList.add("hidden");
  }, delayMs);
}

function showAutoPolicyChip(plan, ctx = {}) {
  const chip = el("liveAutoPolicyChip");
  const textEl = el("liveAutoPolicyText");
  const actionBtn = el("liveAutoPolicyActionBtn");
  if (!chip || !textEl || !plan) return;
  const count = Number(plan.savedCount || 0);
  const langLabel = String(plan.langLabel || "").trim();
  let msg = "";
  let actionLabel = "";
  let onAction = null;

  if (plan.chipKind === "resume") {
    msg = plan.savedDubTrack
      ? _tr("ytChoice.chipResumeDub", "이전 작업({count}문장 · 유튜브 더빙) 이어보는 중", { count })
      : _tr("ytChoice.chipResume", "이전 작업({count}문장)을 이어서 열었습니다.", { count });
    actionLabel = _tr("ytChoice.chipBtnFresh", "새로 생성");
    onAction = () => {
      hideAutoPolicyChip();
      const targetPath = ctx.resolvedPath || state.liveVideoPath;
      if (!targetPath) return;
      if (state.ytNativeDubActive) {
        deactivateYoutubeNativeDubPlayback({ audioSwapOnly: true });
      }
      void startLiveSession({
        videoPath: targetPath,
        mediaMeta: ctx.mediaMeta || state.liveMediaMeta,
        ignoreSavedState: true,
        skipSavedRestore: true,
      });
    };
  } else if (plan.chipKind === "creator_dub_sub") {
    msg = _tr("ytChoice.chipCreatorDubSub", "유튜브 공식 더빙·자막({lang})으로 재생 중", { lang: langLabel });
    actionLabel = _tr("ytChoice.chipBtnSwitchAi", "앱 AI로");
    onAction = () => {
      hideAutoPolicyChip();
      switchYoutubeAudioTrackMode("ai_dub");
      void startLiveSession({
        sourceOverride: "asr",
        ignoreSavedState: true,
        skipSavedRestore: true,
        preserveNativeDubAudio: false,
        audioMode: "",
      });
    };
  } else if (plan.chipKind === "creator_dub_ai_sub") {
    msg = _tr("ytChoice.chipCreatorDubAi", "유튜브 공식 더빙({lang}) 유지 · 자막은 앱 AI 생성 중", { lang: langLabel });
    actionLabel = _tr("ytChoice.chipBtnSwitchAiDub", "앱 AI 더빙으로");
    onAction = () => {
      hideAutoPolicyChip();
      switchYoutubeAudioTrackMode("ai_dub");
    };
  } else if (plan.chipKind === "creator_sub") {
    msg = _tr("ytChoice.chipCreatorSub", "유튜버 공식 자막({lang}) 적용됨", { lang: langLabel });
    actionLabel = _tr("ytChoice.chipBtnSwitchAi", "앱 AI로");
    onAction = () => {
      hideAutoPolicyChip();
      void startLiveSession({
        sourceOverride: "asr",
        ignoreSavedState: true,
        skipSavedRestore: true,
        preserveNativeDubAudio: Boolean(state.ytNativeDubActive),
      });
    };
  } else {
    return;
  }

  textEl.textContent = msg;
  textEl.title = msg;
  if (actionBtn) {
    if (actionLabel && onAction) {
      actionBtn.textContent = actionLabel;
      actionBtn.onclick = (evt) => {
        evt.stopPropagation();
        onAction();
      };
      actionBtn.classList.remove("hidden");
    } else {
      actionBtn.onclick = null;
      actionBtn.classList.add("hidden");
    }
  }
  chip.classList.remove("hidden");
  scheduleAutoPolicyChipHide(6000);
}

function findYoutubeDubTrackByLang(mediaMeta, langCode) {
  return mediaSessionCtrl.findYoutubeDubTrackByLang(mediaMeta, langCode);
}

function resolveYoutubeTargetLangBase(mediaMeta) {
  return mediaSessionCtrl.resolveYoutubeTargetLangBase(mediaMeta);
}

function findMatchingYoutubeDubTrack(mediaMeta) {
  return mediaSessionCtrl.findMatchingYoutubeDubTrack(mediaMeta);
}

function findMatchingYoutubeOfficialSub(mediaMeta) {
  return mediaSessionCtrl.findMatchingYoutubeOfficialSub(mediaMeta);
}

function findMatchingYoutubeAutoTargetSub(mediaMeta) {
  return mediaSessionCtrl.findMatchingYoutubeAutoTargetSub(mediaMeta);
}

function inspectYoutubeCreatorChoices(mediaMeta, opts = {}) {
  return mediaSessionCtrl.inspectYoutubeCreatorChoices(mediaMeta, opts);
}

function promptYoutubeCreatorMediaChoice(choices, mediaMeta = null) {
  return mediaSessionCtrl.promptYoutubeCreatorMediaChoice(choices, mediaMeta);
}

function resolveYoutubeAutoTrackPlan(choices, mediaMeta = null, opts = {}) {
  return mediaSessionCtrl.resolveYoutubeAutoTrackPlan(choices, mediaMeta, opts);
}

function activateYoutubeNativeDubPlayback(videoPath, mediaMeta, track, opts = {}) {
  return mediaSessionCtrl.activateYoutubeNativeDubPlayback(videoPath, mediaMeta, track, opts);
}

function deactivateYoutubeNativeDubPlayback(opts = {}) {
  return mediaSessionCtrl.deactivateYoutubeNativeDubPlayback(opts);
}

async function loadAndStartLiveVideo(videoPath, opts = {}) {
  return mediaSessionCtrl.loadAndStartLiveVideo(videoPath, opts);
}

let _koEditorResizeRafId = null;

function _supportsNativeFieldSizing() {
  return Boolean(
    typeof CSS !== "undefined" &&
      typeof CSS.supports === "function" &&
      CSS.supports("field-sizing", "content")
  );
}

function autoResizeKoEditor(editor) {
  if (!editor) return;
  const rawVal = String(editor.value || "");
  const explicitLines = Math.max(1, rawVal.split(/\r?\n/).length);
  try {
    editor.rows = explicitLines;
  } catch {
    // 무시
  }
  if (_supportsNativeFieldSizing()) {
    editor.style.height = "";
    if (editor.dataset) delete editor.dataset.needsResize;
    return;
  }
  editor.style.height = "auto";
  const sh = Number(editor.scrollHeight || 0);
  if (sh > 0) {
    let borderY = 2;
    try {
      const cs = typeof window !== "undefined" && window.getComputedStyle ? window.getComputedStyle(editor) : null;
      if (cs) {
        const bt = parseFloat(cs.borderTopWidth) || 0;
        const bb = parseFloat(cs.borderBottomWidth) || 0;
        if (bt + bb > 0) borderY = bt + bb;
      }
    } catch {
      // 기본 2px 보더 보정 유지
    }
    editor.style.height = `${Math.ceil(sh + borderY)}px`;
    if (editor.dataset) delete editor.dataset.needsResize;
  } else if (editor.dataset) {
    editor.dataset.needsResize = "1";
  }
}

function resizeAllLiveKoEditors({ onlyPending = false } = {}) {
  const wrap = el("liveTranscriptWrap");
  if (!wrap) return;
  const editors = wrap.querySelectorAll(".ko-editor:not(.hidden), .src-editor:not(.hidden)");
  editors.forEach((editor) => {
    if (onlyPending && editor.dataset?.needsResize !== "1") return;
    autoResizeKoEditor(editor);
  });
}

function scheduleResizeLiveKoEditors({ onlyPending = false } = {}) {
  if (typeof window === "undefined" || typeof window.requestAnimationFrame !== "function") {
    resizeAllLiveKoEditors({ onlyPending });
    if (_pendingTranscriptScrollSync) {
      syncLiveTranscriptViewport({ instant: true });
    }
    return;
  }
  if (_koEditorResizeRafId !== null) return;
  _koEditorResizeRafId = window.requestAnimationFrame(() => {
    _koEditorResizeRafId = null;
    resizeAllLiveKoEditors({ onlyPending });
    if (_pendingTranscriptScrollSync) {
      syncLiveTranscriptViewport({ instant: true });
    }
  });
}

if (typeof window !== "undefined") {
  window.__snapSyncTranscriptViewport = syncLiveTranscriptViewport;
}

if (typeof ResizeObserver === "function" && el("liveTranscriptWrap")) {
  let _lastTranscriptWrapWidth = 0;
  let _lastTranscriptWrapHeight = 0;
  const _transcriptWrapResizeObserver = new ResizeObserver((entries) => {
    const entry = entries[0];
    const nextW = Math.round(entry?.contentRect?.width || 0);
    const nextH = Math.round(entry?.contentRect?.height || 0);
    const becameVisible =
      (_lastTranscriptWrapWidth === 0 || _lastTranscriptWrapHeight === 0) &&
      nextW > 0 &&
      nextH > 0;
    _lastTranscriptWrapHeight = nextH;
    if (nextW > 0 && nextW !== _lastTranscriptWrapWidth) {
      _lastTranscriptWrapWidth = nextW;
      if (becameVisible) _pendingTranscriptScrollSync = true;
      scheduleResizeLiveKoEditors();
    } else if (becameVisible && _pendingTranscriptScrollSync) {
      scheduleResizeLiveKoEditors({ onlyPending: true });
    }
  });
  _transcriptWrapResizeObserver.observe(el("liveTranscriptWrap"));
}
if (typeof document !== "undefined" && document.fonts?.ready?.then) {
  document.fonts.ready.then(() => scheduleResizeLiveKoEditors()).catch(() => {});
}

function _cardMatchesSearchQuery(card, q) {
  if (!q) return true;
  const src = card.querySelector(".transcript-src")?.textContent || "";
  const ko = card.querySelector(".ko-editor")?.value || "";
  return src.toLowerCase().includes(q) || ko.toLowerCase().includes(q);
}

function syncLiveCountPill(matchedCount = null) {
  const total = state.liveSegments.length;
  const fallbackCount = state.liveSegments.filter((s) => s.tier === "fallback").length;
  const q = (state.liveSearchQuery || "").trim();
  const isFiltered = Boolean(q && matchedCount !== null);
  const baseText = isFiltered
    ? _tr("panel.countFiltered", "{matched}/{total}개 자막", { matched: matchedCount, total })
    : _tr("batch.segmentCount", "{count}개 자막", { count: total });
  const pillText =
    fallbackCount > 0
      ? _tr("panel.countWithFallback", "{base} · 미번역 {fb}", { base: baseText, fb: fallbackCount })
      : baseText;
  const countEl = el("liveCountPill");
  if (countEl) countEl.textContent = pillText;
}

async function retranslateLiveSegments(indices) {
  const exportSid = state.liveSessionId || state.liveExportSessionId;
  if (!exportSid || !Array.isArray(indices) || !indices.length) return null;
  const segments = state.liveSegments;
  const stillCurrent = () => segments === state.liveSegments
    && exportSid === (state.liveSessionId || state.liveExportSessionId);
  try {
    const res = await fetch(`/api/player/sessions/${exportSid}/retranslate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ indices }),
    });
    const data = await res.json();
    if (!stillCurrent()) return null;
    if (!res.ok || data?.ok === false) {
      throw new Error(data?.detail || data?.error || _tr("live.retranslateFail", "재번역에 실패했습니다."));
    }
    if (Array.isArray(data.segments)) {
      data.segments.forEach((srvSeg) => {
        const idx = Number(srvSeg.index);
        const unacked = state.livePendingEdits?.has(idx)
          || ((state.liveSegmentEditRevs?.get(idx) || 0) > (state.liveSegmentAckedRevs?.get(idx) || 0));
        if (!unacked) upsertLiveTranscriptCard(srvSeg);
      });
    }
    liveOverlayCtrl.sync();
    syncLiveCountPill();
    showToast(_tr("toast.retransDoneTitle", "문장 재번역 완료"), _tr("toast.retransDoneBody", "{count}개 문장을 다시 번역했습니다.", { count: data.updated_count || indices.length }));
    return data;
  } catch (err) {
    if (!stillCurrent()) return null;
    showToast(_tr("toast.retransFailTitle", "문장 재번역 실패"), err?.message || _tr("toast.recentDelFailBody", "다시 시도해 주세요."), true);
    return null;
  }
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
  scheduleResizeLiveKoEditors({ onlyPending: true });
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
  state.liveSegments.forEach((item) => {
    const card = wrap.querySelector(`.transcript-card[data-index="${item.index}"]`);
    if (card) {
      applySpeakerBadge(
        card.querySelector(".transcript-card-meta"),
        badgeEnabled ? item.speaker : "",
        badgeEnabled,
        badgeEnabled ? item.speaker_gender : "",
        badgeEnabled ? item.voice_id : "",
        badgeEnabled
      );
    }
  });
}

function areAllLiveEditsAcked() {
  if (state.livePendingEdits && state.livePendingEdits.size > 0) return false;
  if (state.liveSegmentEditRevs instanceof Map) {
    for (const [idx, rev] of state.liveSegmentEditRevs.entries()) {
      const acked = state.liveSegmentAckedRevs?.get(idx) || 0;
      if (rev > acked) return false;
    }
  }
  if (state.liveSegmentFieldRevs instanceof Map) {
    for (const [idx, fieldMap] of state.liveSegmentFieldRevs.entries()) {
      const ackMap = state.liveSegmentAckedFieldRevs?.get(idx) || {};
      for (const [field, rev] of Object.entries(fieldMap || {})) {
        if ((rev || 0) > (ackMap[field] || 0)) return false;
      }
    }
  }
  return true;
}

function queueLiveSegmentPatch(segIndex, fields, { immediate = false, syncSidecars = false, invalidateTts = true } = {}) {
  if (segIndex === null || segIndex === undefined) return;
  const key = Number(segIndex);
  const prev = state.livePendingEdits.get(key) || { index: key };
  const nextRev = (state.liveEditRevision || 0) + 1;
  state.liveEditRevision = nextRev;
  if (!(state.liveSegmentEditRevs instanceof Map)) state.liveSegmentEditRevs = new Map();
  if (!(state.liveSegmentFieldRevs instanceof Map)) state.liveSegmentFieldRevs = new Map();
  state.liveSegmentEditRevs.set(key, nextRev);
  const curFieldRevs = { ...(state.liveSegmentFieldRevs.get(key) || {}) };
  for (const fieldName of Object.keys(fields || {})) {
    if (fieldName !== "index") curFieldRevs[fieldName] = nextRev;
  }
  state.liveSegmentFieldRevs.set(key, curFieldRevs);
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

async function flushLiveSegmentEdits({ syncSidecars = false, invalidateTts = false } = {}) {
  const exportSid = state.liveSessionId || state.liveExportSessionId;
  if (!exportSid) return null;
  if (state.liveSavingFlightCount > 0 && state.liveFlushPromise) {
    state.liveFlushQueued = true;
    state.liveQueuedSyncSidecars = Boolean(state.liveQueuedSyncSidecars || syncSidecars);
    state.liveQueuedInvalidateTts = Boolean(state.liveQueuedInvalidateTts || invalidateTts);
    return state.liveFlushPromise;
  }
  const segments = state.liveSegments;
  const stillCurrent = () => segments === state.liveSegments
    && exportSid === (state.liveSessionId || state.liveExportSessionId);
  clearTimeout(state.liveSaveDebounceTimer);
  const pendingList = Array.from(state.livePendingEdits.values());
  if (!pendingList.length && !syncSidecars) {
    syncLiveSaveButtonUI();
    return null;
  }
  const snapshotMap = new Map(pendingList.map((e) => [e.index, { ...e }]));
  const sentRevs = new Map(
    pendingList.map((e) => [e.index, state.liveSegmentEditRevs?.get(e.index) || 0])
  );
  const sentFieldRevs = new Map(
    pendingList.map((e) => {
      const fallbackRev = sentRevs.get(e.index) || 0;
      const latestMap = state.liveSegmentFieldRevs?.get(e.index) || {};
      const fieldRevs = {};
      for (const f of Object.keys(e)) {
        if (f !== "index") fieldRevs[f] = latestMap[f] || fallbackRev;
      }
      return [e.index, fieldRevs];
    })
  );
  const payloadEdits = pendingList.map((e) => ({
    ...e,
    rev: sentRevs.get(e.index) || 0,
  }));
  state.livePendingEdits.clear();
  state.liveSavingFlightCount = (state.liveSavingFlightCount || 0) + 1;
  state.liveSavingEdits = true;
  state.liveSaveError = "";
  syncLiveSaveButtonUI();

  const runFlush = (async () => {
    let flushSucceeded = false;
    try {
      const res = await fetch(`/api/player/sessions/${exportSid}/segments`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          edits: payloadEdits,
          sync_sidecars: Boolean(syncSidecars),
        }),
      });
      const data = await res.json();
      if (!stillCurrent()) return null;
      if (!res.ok || data?.ok === false) {
        throw new Error(data?.detail || data?.error || _tr("edit.saveFailErr", "자막 교정 저장에 실패했습니다."));
      }
      flushSucceeded = true;
      if (!(state.liveSegmentAckedRevs instanceof Map)) state.liveSegmentAckedRevs = new Map();
      if (!(state.liveSegmentAckedFieldRevs instanceof Map)) state.liveSegmentAckedFieldRevs = new Map();
      sentRevs.forEach((sentRev, idx) => {
        const prevAck = state.liveSegmentAckedRevs.get(idx) || 0;
        if (sentRev > prevAck) state.liveSegmentAckedRevs.set(idx, sentRev);
      });
      sentFieldRevs.forEach((fMap, idx) => {
        const ackMap = { ...(state.liveSegmentAckedFieldRevs.get(idx) || {}) };
        for (const [f, rev] of Object.entries(fMap)) {
          if (rev > (ackMap[f] || 0)) ackMap[f] = rev;
        }
        state.liveSegmentAckedFieldRevs.set(idx, ackMap);
      });
      const updatedIdx = [];
      const wrap = el("liveTranscriptWrap");
      if (Array.isArray(data.segments)) {
        data.segments.forEach((srvSeg) => {
          const idx = Number(srvSeg.index);
          const sentRev = sentRevs.get(idx) || 0;
          const latestRev = state.liveSegmentEditRevs?.get(idx) || 0;
          const localSeg = state.liveSegments.find((s) => s.index === srvSeg.index);
          // 요청 시점보다 더 최신 편집이 로컬에 있으면 늦은 서버 응답으로 덮어쓰지 않음
          if (localSeg && !state.livePendingEdits.has(idx) && latestRev <= sentRev) {
            localSeg.speaker = srvSeg.speaker || "";
            localSeg.speaker_gender = srvSeg.speaker_gender || "";
            localSeg.voice_id = srvSeg.voice_id || "";
            localSeg.source_text = srvSeg.source_text;
            localSeg.translated_text = srvSeg.translated_text;
            localSeg.tier = srvSeg.tier || "final";
            const card = wrap?.querySelector?.(`.transcript-card[data-index="${idx}"]`);
            if (card) {
              const koEl = card.querySelector(".transcript-ko");
              if (koEl && !koEl.classList.contains("hidden")) {
                koEl.textContent = formatTranscriptCardDisplayText(localSeg.translated_text || "");
              }
            }
            updatedIdx.push(srvSeg.index);
          }
        });
      }
      state.liveHasSavedState = areAllLiveEditsAcked();
      if (updatedIdx.length) {
        syncLiveSpeakerBadges();
        liveOverlayCtrl.sync();
        if (invalidateTts && liveTtsDubber?.invalidateSegments) {
          liveTtsDubber.invalidateSegments(updatedIdx);
        }
      }
      return data;
    } catch (err) {
      if (!stillCurrent()) return null;
      // 같은 문장의 다른 필드가 후속 대기 중이어도 실패한 필드는 유실 없이 병합 복구
      let restoredAny = false;
      snapshotMap.forEach((val, k) => {
        const curPending = state.livePendingEdits.get(k);
        const fSent = sentFieldRevs.get(k) || {};
        const fLatest = state.liveSegmentFieldRevs?.get(k) || {};
        const fAcked = state.liveSegmentAckedFieldRevs?.get(k) || {};
        const merged = curPending ? { ...curPending } : { index: k };
        let itemRestored = false;
        for (const [field, fieldVal] of Object.entries(val)) {
          if (field === "index") continue;
          if (curPending && Object.hasOwn(curPending, field)) continue;
          const sentFRev = fSent[field] || sentRevs.get(k) || 0;
          const latestFRev = fLatest[field] || 0;
          const ackedFRev = fAcked[field] || 0;
          if (ackedFRev < sentFRev && latestFRev <= sentFRev) {
            merged[field] = fieldVal;
            itemRestored = true;
          }
        }
        if (itemRestored) {
          state.livePendingEdits.set(k, merged);
          restoredAny = true;
        }
      });
      if (restoredAny || !areAllLiveEditsAcked() || pendingList.length === 0) {
        state.liveHasSavedState = false;
        state.liveSaveError = err?.message || _tr("edit.saveErrFallback", "저장 중 오류가 발생했습니다.");
      }
      return null;
    } finally {
      if (stillCurrent()) {
        state.liveSavingFlightCount = Math.max(0, (state.liveSavingFlightCount || 1) - 1);
        state.liveSavingEdits = state.liveSavingFlightCount > 0;
        if (state.liveFlushPromise === runFlush) state.liveFlushPromise = null;
        const shouldFollowUp =
          state.liveFlushQueued && (flushSucceeded || state.livePendingEdits.size > 0);
        const followSync = Boolean(state.liveQueuedSyncSidecars);
        const followTts = Boolean(state.liveQueuedInvalidateTts);
        state.liveFlushQueued = false;
        state.liveQueuedSyncSidecars = false;
        state.liveQueuedInvalidateTts = false;
        syncLiveSaveButtonUI();
        if (shouldFollowUp && (state.livePendingEdits.size > 0 || followSync)) {
          return await flushLiveSegmentEdits({
            syncSidecars: followSync,
            invalidateTts: followTts,
          });
        }
      }
    }
  })();

  state.liveFlushPromise = runFlush;
  return runFlush;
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

function recordSegCorrection(seg, item) {
  if (!seg || !item) return;
  const before = String(item.before || "").trim();
  const after = String(item.after || "").trim();
  if (!before && !after) return;
  if (before === after) return;
  if (!Array.isArray(seg.corrections)) seg.corrections = [];
  const nextEntry = {
    kind: String(item.kind || "user"),
    label: String(item.label || _tr("corr.defaultLabel", "교정")),
    before,
    after,
    rules: Array.isArray(item.rules) ? item.rules.filter(Boolean) : [],
  };
  const last = seg.corrections[seg.corrections.length - 1];
  if (last && last.kind === nextEntry.kind && last.before === nextEntry.before && last.after === nextEntry.after) {
    return;
  }
  seg.corrections.push(nextEntry);
  if (seg.corrections.length > 8) {
    seg.corrections = seg.corrections.slice(-8);
  }
}

function mergeSegCorrections(prevList, nextList) {
  const merged = [];
  const seen = new Set();
  for (const srcList of [prevList, nextList]) {
    if (!Array.isArray(srcList)) continue;
    for (const item of srcList) {
      if (!item) continue;
      const key = `${item.kind || ""}|${item.before || ""}|${item.after || ""}`;
      if (seen.has(key)) continue;
      seen.add(key);
      merged.push(item);
    }
  }
  return merged.slice(-8);
}

function buildCorrectionDiffLinesHtml(beforeText, afterText) {
  const bTokens = String(beforeText || "").trim().split(/(\s+)/);
  const aTokens = String(afterText || "").trim().split(/(\s+)/);
  let prefix = 0;
  while (prefix < bTokens.length && prefix < aTokens.length && bTokens[prefix] === aTokens[prefix]) {
    prefix++;
  }
  let suffix = 0;
  while (
    suffix < bTokens.length - prefix &&
    suffix < aTokens.length - prefix &&
    bTokens[bTokens.length - 1 - suffix] === aTokens[aTokens.length - 1 - suffix]
  ) {
    suffix++;
  }
  const renderHighlighted = (tokens, tagName) => {
    const midEnd = tokens.length - suffix;
    const head = escapeHtml(tokens.slice(0, prefix).join(""));
    const mid = escapeHtml(tokens.slice(prefix, midEnd).join(""));
    const tail = escapeHtml(tokens.slice(midEnd).join(""));
    return `${head}${mid ? `<${tagName}>${mid}</${tagName}>` : ""}${tail}`;
  };
  return (
    `<div class="corr-diff-row">` +
      `<div class="corr-diff-before"><span class="corr-diff-tag is-before">${escapeHtml(_tr("corr.before", "전"))}</span><span class="corr-diff-text">${renderHighlighted(bTokens, "del")}</span></div>` +
      `<div class="corr-diff-after"><span class="corr-diff-tag is-after">${escapeHtml(_tr("corr.after", "후"))}</span><span class="corr-diff-text">${renderHighlighted(aTokens, "ins")}</span></div>` +
    `</div>`
  );
}

function formatTranscriptCardDisplayText(rawText) {
  const clean = String(rawText || "").replace(/\r\n?/g, "\n").trim();
  if (!clean.includes("\n")) return clean;
  // 영상 중앙 오버레이용 2줄 개행(\n)을 사이드바 자막 목록에서는 여유 폭에 맞춰 한 줄로 이어 표시
  const lines = clean.split("\n").map((l) => l.trim()).filter(Boolean);
  if (lines.length <= 1) return lines[0] || "";
  let out = lines[0];
  for (let i = 1; i < lines.length; i += 1) {
    const nextLine = lines[i];
    if (/^[-•*]\s/.test(nextLine) || /^[-•*]\s/.test(lines[i - 1])) {
      out += `\n${nextLine}`;
    } else {
      out += ` ${nextLine}`;
    }
  }
  return out;
}

function syncCardCorrectionTag(card, seg) {
  const idxBadge = card?.querySelector?.(".transcript-card-head .hint-text");
  if (!idxBadge) return;
  const items = Array.isArray(seg?.corrections) ? seg.corrections : [];
  const hasInfo = items.length > 0;
  idxBadge.classList?.toggle?.("has-correction-info", hasInfo);
  idxBadge.setAttribute?.("data-tooltip-disabled", "true");
  idxBadge.removeAttribute?.("title");
  idxBadge.removeAttribute?.("data-tooltip");
  if (hasInfo) {
    idxBadge.tabIndex = 0;
  } else {
    idxBadge.removeAttribute?.("tabindex");
  }
}

function hideCorrectionHoverPopover() {
  el("correctionHoverPopover")?.classList?.add?.("hidden");
}

function showCorrectionHoverPopover(badgeEl, segIndex) {
  const pop = el("correctionHoverPopover");
  if (!pop || !badgeEl) return;
  const seg = state.liveSegments.find((s) => s.index === Number(segIndex));
  const items = Array.isArray(seg?.corrections) ? seg.corrections : [];
  if (!items.length) {
    hideCorrectionHoverPopover();
    return;
  }
  const latest = items[items.length - 1];
  const latestTitle = escapeHtml(latest?.label || _tr("corr.contextCheck", "문맥 검수"));
  const rowsHtml = [...items]
    .reverse()
    .map((it) => {
      const kindCls = it.kind === "lexicon" ? "is-lexicon" : it.kind === "user" ? "is-user" : "";
      const kindTag =
        it.kind === "lexicon"
          ? _tr("corr.kindLex", "사전")
          : it.kind === "user"
          ? _tr("corr.kindUser", "편집")
          : _tr("corr.kindAuto", "자동");
      const rulesHtml = (it.rules || [])
        .map((r) => `<span class="corr-rule-chip">${escapeHtml(r)}</span>`)
        .join("");
      const showSubHead = items.length > 1 || rulesHtml || it.kind === "lexicon" || it.kind === "user";
      return (
        `<div class="corr-item">` +
          (showSubHead
            ? `<div class="corr-item-head">` +
                `<span class="corr-kind-badge ${kindCls}">${escapeHtml(kindTag)} · ${escapeHtml(it.label || _tr("corr.defaultLabel", "교정"))}</span>` +
                `${rulesHtml}` +
              `</div>`
            : "") +
          `${buildCorrectionDiffLinesHtml(it.before, it.after)}` +
        `</div>`
      );
    })
    .join("");
  pop.innerHTML =
    `<div class="corr-hover-head">` +
      `<span class="corr-hover-title">#${Number(segIndex)} · ${latestTitle}</span>` +
      `<span class="corr-count-pill">${escapeHtml(_tr("corr.countPill", "교정 {count}건", { count: items.length }))}</span>` +
    `</div>` +
    `${rowsHtml}`;
  pop.classList.remove("hidden");

  const rect = badgeEl.getBoundingClientRect?.();
  if (!rect) return;
  const popWidth = Math.min(390, (window.innerWidth || 800) - 24);
  const popHeight = Math.min(pop.offsetHeight || 180, 320);
  let left = Math.min(Math.max(12, rect.right - popWidth), Math.max(12, (window.innerWidth || 800) - popWidth - 12));
  let top = rect.bottom + 6;
  if (top + popHeight > (window.innerHeight || 720) - 12 && rect.top - popHeight - 6 > 12) {
    top = rect.top - popHeight - 6;
  }
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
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
  const idxBadge = card.querySelector(".card-status-full");
  if (idxBadge) {
    idxBadge.textContent = edited
      ? _tr("card.idxEdited", "#{idx} · 교정됨", { idx: segIndex })
      : tier === "draft"
      ? _tr("card.idxDraft", "#{idx} · 다듬는 중", { idx: segIndex })
      : tier === "refined"
      ? _tr("card.idxRefined", "#{idx} · 검수됨", { idx: segIndex })
      : `#${segIndex}`;
  }
  const seg = state.liveSegments.find((s) => s.index === Number(segIndex));
  if (seg) syncCardCorrectionTag(card, seg);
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
      _tr("toast.undoSpeakerTitle", "화자 변경 되돌림"),
      `#${seg.index} → ${formatSpeakerLabel(seg.speaker, seg.speaker_gender) || _tr("toast.unassigned", "미지정")}`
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
        const text = card.querySelector(".transcript-ko");
        if (text) text.textContent = formatTranscriptCardDisplayText(entry.prevValue);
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
      _tr("toast.undoSubTitle", "자막 수정 되돌림"),
      _tr("toast.undoSubBody", "#{index} {field} 이전 상태로 복원했습니다.", {
        index: seg.index,
        field: field === "translated_text" ? _tr("toast.fieldTranslated", "번역문") : _tr("toast.fieldSource", "원문"),
      })
    );
    return true;
  }
  return false;
}

const inlineSpeakerToggleCtrl = (() => {
  function resolveGenderIdentity(targetGender) {
    const resolvedGender = targetGender === "female" ? "female" : "male";
    const matchedSeg = state.liveSegments.find(
      (s) => String(s?.speaker_gender || "").trim().toLowerCase() === resolvedGender
    );
    let nextSpeaker = String(matchedSeg?.speaker || "").trim().toUpperCase();
    if (!nextSpeaker) {
      const oppSpeaker = String(
        state.liveSegments.find((s) => {
          const g = String(s?.speaker_gender || "").trim().toLowerCase();
          return g && g !== resolvedGender && String(s?.speaker || "").trim();
        })?.speaker || ""
      )
        .trim()
        .toUpperCase();
      if (resolvedGender === "male") {
        nextSpeaker = oppSpeaker === "S1" ? "S2" : "S1";
      } else {
        nextSpeaker = oppSpeaker === "S2" ? "S1" : "S2";
      }
    }
    const existingVoice = String(
      state.liveSegments.find(
        (s) =>
          String(s?.speaker_gender || "").trim().toLowerCase() === resolvedGender &&
          String(s?.voice_id || "").trim()
      )?.voice_id || ""
    ).trim();
    const resolvedVoice = existingVoice || (resolvedGender === "male" ? "M3" : "F1");
    return { nextSpeaker, resolvedGender, resolvedVoice };
  }

  function applyChange(card, seg, targetGender) {
    const prevSnapshot = {
      speaker: String(seg.speaker || ""),
      speaker_gender: String(seg.speaker_gender || ""),
      voice_id: String(seg.voice_id || ""),
    };
    const prevUserEdited = card?.dataset.userEdited === "1";
    const { nextSpeaker, resolvedGender, resolvedVoice } = resolveGenderIdentity(targetGender);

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
    if (prevSnapshot.speaker_gender !== resolvedGender || prevSnapshot.speaker !== nextSpeaker) {
      const spkFallback = _tr("speaker.defaultName", "화자");
      recordSegCorrection(seg, {
        kind: "user",
        label: _tr("corr.speakerGenderLabel", "화자·성별 변경"),
        before: `${prevSnapshot.speaker || spkFallback} (${prevSnapshot.speaker_gender || "auto"})`,
        after: `${nextSpeaker || spkFallback} (${resolvedGender})`,
      });
    }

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

  function toggleGender(card) {
    if (!card) return;
    const segIdx = Number(card.dataset.index || 0);
    const seg = state.liveSegments.find((s) => s.index === segIdx);
    if (!seg) return;

    const curG = String(seg.speaker_gender || "").trim().toLowerCase();
    const nextG = curG === "male" ? "female" : "male";
    applyChange(card, seg, nextG);
  }

  return { toggleGender };
})();

function buildLiveTranscriptCard(seg, dispStart, dispEnd) {
  const card = document.createElement("div");
  card.className = "transcript-card";
  card.dataset.index = String(seg.index);
  card.dataset.startSec = String(seg.start_sec);
  card.dataset.endSec = String(seg.end_sec);
  card.innerHTML = `
      <div class="transcript-card-head">
        <div class="transcript-card-meta">
          <button type="button" class="time-btn" title="${formatClock(dispStart)} → ${formatClock(dispEnd)}">
            <svg class="ui-ico" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/></svg>
            <span class="card-time-start">${formatClock(dispStart)}</span>
            <span class="card-time-end">→ ${formatClock(dispEnd)}</span>
          </button>
        </div>
        <div class="transcript-card-actions">
          <button type="button" class="card-retranslate-btn hidden" title="${escapeHtml(_tr("card.retransTitle", "이 문장만 다시 번역"))}" aria-label="${escapeHtml(_tr("card.retransTitle", "이 문장만 다시 번역"))}">${escapeHtml(_tr("card.retransBtn", "↻ 재번역"))}</button>
          <button type="button" class="card-lexicon-btn" title="${escapeHtml(_tr("batch.rowLexTitle", "이 대사의 용어·TTS 발음을 통합 사전에 등록"))}" aria-label="${escapeHtml(_tr("card.lexAria", "통합 사전에 등록"))}">
            <span class="card-action-label">${escapeHtml(_tr("dict.addLexBtn", "사전+"))}</span>
            <svg class="card-action-icon ui-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11 19H6a3 3 0 0 1-3-3V5a2 2 0 0 1 2-2h14v8M3 16a3 3 0 0 1 3-3h5m6 0v8m-4-4h8"/></svg>
          </button>
          <button type="button" class="card-edit-src-btn" title="${escapeHtml(_tr("card.editSrcTitle", "원문 자막 수정"))}" aria-label="${escapeHtml(_tr("card.editSrcTitle", "원문 자막 수정"))}">
            <span class="card-action-label">${escapeHtml(_tr("hud.caption.modeSource", "원문"))}</span>
            <svg class="card-action-icon ui-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 5h16M12 5v14m-4 0h8"/></svg>
          </button>
          <button type="button" class="card-edit-ko-btn" title="${escapeHtml(_tr("card.editTransTitle", "번역 자막 수정"))}" aria-label="${escapeHtml(_tr("card.editTransTitle", "번역 자막 수정"))}">✎</button>
          <button type="button" class="card-star-btn live-star-btn" title="${escapeHtml(_tr("batch.rowStarTitle", "이 문장을 단어장에 스크랩"))}">☆</button>
          <span class="hint-text"><span class="card-status-full">#${seg.index}</span><span class="card-status-short" aria-hidden="true">#${seg.index}</span></span>
        </div>
      </div>
      <div class="transcript-src"></div>
      <textarea class="src-editor hidden" rows="1" placeholder="${escapeHtml(_tr("card.srcEditorPh", "원문 자막 수정 (Enter 저장)"))}"></textarea>
      <div class="transcript-ko"></div>
      <textarea class="ko-editor hidden" rows="1" aria-label="${escapeHtml(_tr("card.editTransTitle", "번역 자막 수정"))}"></textarea>
    `;

  const jumpToCard = () => {
    const targetStart = Math.max(0, Number(card.dataset.startSec || 0) + (state.liveSubtitleOffsetSec || 0));
    jumpLiveVideoTo(targetStart, true, { targetSegIndex: seg.index });
  };
  const retranslateBtn = card.querySelector(".card-retranslate-btn");
  retranslateBtn?.addEventListener("click", async (e) => {
    e.stopPropagation();
    if (retranslateBtn.disabled) return;
    retranslateBtn.disabled = true;
    try {
      await retranslateLiveSegments([seg.index]);
    } finally {
      retranslateBtn.disabled = false;
    }
  });
  card.querySelector(".time-btn").addEventListener("click", jumpToCard);
  card.addEventListener("click", (event) => {
    if (event.target.closest?.("button, textarea, a, .src-word, .speaker-badge")) return;
    const selection = window.getSelection?.();
    if (selection?.anchorNode && card.contains(selection.anchorNode) && !selection.isCollapsed) return;
    jumpToCard();
  });
  card.querySelector(".transcript-card-meta")?.addEventListener("click", (metaEvt) => {
    const badgeOrGender = metaEvt.target.closest?.(".speaker-badge, .speaker-gender-btn");
    if (badgeOrGender) {
      metaEvt.stopPropagation();
      inlineSpeakerToggleCtrl.toggleGender(card);
    }
  });
  card.querySelector(".card-lexicon-btn")?.addEventListener("click", (btnEvt) => {
    btnEvt.stopPropagation();
    const target = state.liveSegments.find((s) => s.index === seg.index) || seg;
    window.SubstreamLexicon?.openQuickAddForSegment?.(target);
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
  const statusBadge = card.querySelector(".transcript-card-head .hint-text");
  statusBadge?.addEventListener("mouseenter", () => showCorrectionHoverPopover(statusBadge, card.dataset.index));
  statusBadge?.addEventListener("mouseleave", hideCorrectionHoverPopover);
  statusBadge?.addEventListener("focus", () => showCorrectionHoverPopover(statusBadge, card.dataset.index));
  statusBadge?.addEventListener("blur", hideCorrectionHoverPopover);
  statusBadge?.addEventListener("click", (event) => {
    if (!statusBadge.classList.contains("has-correction-info")) return;
    event.stopPropagation();
    showCorrectionHoverPopover(statusBadge, card.dataset.index);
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
      recordSegCorrection(target, {
        kind: "user",
        label: _tr("corr.directSrcLabel", "직접 교정 (원문)"),
        before: prevSrc,
        after: nextSrc,
      });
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
  const koText = card.querySelector(".transcript-ko");
  const koEditBtn = card.querySelector(".card-edit-ko-btn");
  koEditBtn?.addEventListener("click", (event) => {
    event.stopPropagation();
    const target = state.liveSegments.find((s) => s.index === seg.index) || seg;
    editor.value = String(target.translated_text || "");
    koText?.classList.add("hidden");
    editor.classList.remove("hidden");
    autoResizeKoEditor(editor);
    editor.focus();
  });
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
    recordSegCorrection(target, {
      kind: "user",
      label: _tr("edit.directLabel", "직접 교정 (번역)"),
      before: prevVal,
      after: nextVal,
    });
    setLiveCardEditedMark(card, seg.index, true, "final");
    liveOverlayCtrl.sync();
    queueLiveSegmentPatch(seg.index, { translated_text: nextVal }, { immediate: true, syncSidecars: false, invalidateTts: true });
    window.SubstreamLexicon?.maybeSuggestFromInlineEdit?.(card, target, prevVal, nextVal);
    return true;
  };
  editor.title = _tr("edit.editorTitle", "수정 후 Enter 또는 포커스 해제 시 자동 반영");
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
      editor.blur();
    } else if (evt.key === "Escape") {
      evt.preventDefault();
      const target = state.liveSegments.find((s) => s.index === seg.index) || seg;
      editor.value = String(target.translated_text || "");
      editor.classList.remove("is-edit-pending");
      editor.dataset.cancelRevert = "1";
      editor.blur();
    }
  });
  editor.addEventListener("blur", () => {
    if (editor.dataset.cancelRevert === "1") {
      delete editor.dataset.cancelRevert;
    } else {
      commitKoEdit();
    }
    editor.classList.add("hidden");
    if (koText) {
      koText.textContent = formatTranscriptCardDisplayText(editor.value);
      koText.classList.remove("hidden");
    }
  });
  return card;
}

function syncTranscriptCardContent(card, effectiveSeg, { badgeEnabled, searchQuery = "" }) {
  applySpeakerBadge(
    card.querySelector(".transcript-card-meta"),
    badgeEnabled ? effectiveSeg.speaker : "",
    badgeEnabled,
    badgeEnabled ? effectiveSeg.speaker_gender : "",
    badgeEnabled ? effectiveSeg.voice_id : "",
    badgeEnabled
  );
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
    if (document.activeElement !== editor && !editor.classList.contains("is-edit-pending")) {
      effectiveSeg.translated_text = editor.value;
    }
  } else if (document.activeElement !== editor && !editor.classList.contains("is-edit-pending")) {
    editor.value = formatTranscriptCardDisplayText(effectiveSeg.translated_text || "");
    if (!editor.classList.contains("hidden")) autoResizeKoEditor(editor);
  }
  const koText = card.querySelector(".transcript-ko");
  if (koText && !koText.classList.contains("hidden")) {
    koText.textContent = formatTranscriptCardDisplayText(effectiveSeg.translated_text || "");
  }
  const tier = effectiveSeg.tier || "final";
  card.classList.toggle("is-draft-tier", tier === "draft");
  card.classList.toggle("is-refined-tier", tier === "refined");
  card.classList.toggle("is-fallback-tier", tier === "fallback");
  card.querySelector(".card-retranslate-btn")?.classList.toggle("hidden", tier !== "fallback");
  const idxBadge = card.querySelector(".card-status-full");
  if (idxBadge) {
    const hasLexCorrection = Array.isArray(effectiveSeg.corrections) && effectiveSeg.corrections.some((c) => c.kind === "lexicon");
    if (card.dataset.userEdited === "1") {
      idxBadge.textContent = `#${effectiveSeg.index} · ${_tr("card.statusEdited", "교정됨")}`;
    } else if (hasLexCorrection) {
      idxBadge.textContent = `#${effectiveSeg.index} · ${_tr("card.statusLex", "사전교정")}`;
    } else if (tier === "draft") {
      idxBadge.textContent = `#${effectiveSeg.index} · ${_tr("card.statusDraft", "다듬는 중")}`;
    } else if (tier === "refined") {
      idxBadge.textContent = `#${effectiveSeg.index} · ${_tr("card.statusRefined", "검수됨")}`;
    } else if (tier === "fallback") {
      idxBadge.textContent = `#${effectiveSeg.index} · ${_tr("card.statusFallback", "원문폴백")}`;
    } else {
      idxBadge.textContent = `#${effectiveSeg.index}`;
    }
    syncCardCorrectionTag(card, effectiveSeg);
  }
  const isSearchMatch = !searchQuery || _cardMatchesSearchQuery(card, searchQuery);
  card.classList.toggle("is-search-hidden", !isSearchMatch);
  const isActiveCard = state.liveActiveSegIndex === effectiveSeg.index;
  const isRecentCard = !isActiveCard && state.liveRecentSegIndex === effectiveSeg.index;
  card.classList.toggle("active-seg", isActiveCard);
  card.classList.toggle("recent-seg", isRecentCard);
  return { tier, isSearchMatch };
}

function upsertLiveTranscriptCard(seg) {
  liveDubbingRevision++;
  const wrap = el("liveTranscriptWrap");
  const placeholder = wrap.querySelector(".empty-transcript, .live-waiting-card");
  if (placeholder) placeholder.remove();

  const hadMultiSpeaker = hasMultipleSpeakers(state.liveSegments);
  const existingIdx = state.liveSegments.findIndex((s) => s.index === seg.index);
  let effectiveSeg;
  if (existingIdx >= 0) {
    const prevSeg = state.liveSegments[existingIdx];
    const existingCard = wrap.querySelector(`.transcript-card[data-index="${seg.index}"]`);
    const prevText = String(prevSeg.translated_text || "").trim();
    const nextText = String(seg.translated_text || "").trim();
    const mergedCorrections = mergeSegCorrections(prevSeg.corrections, seg.corrections);
    const hasUnackedLocalEdit =
      state.livePendingEdits?.has(seg.index) ||
      (state.liveSegmentEditRevs?.get(seg.index) || 0) > (state.liveSegmentAckedRevs?.get(seg.index) || 0);
    if (existingCard?.dataset.userEdited === "1" || hasUnackedLocalEdit) {
      // 사용자가 실시간 교정한 카드는 서버 비동기 업데이트가 번역·원문·화자를 덮어쓰지 않도록 유지
      effectiveSeg = {
        ...seg,
        speaker: prevSeg.speaker,
        speaker_gender: prevSeg.speaker_gender,
        voice_id: prevSeg.voice_id,
        source_text: prevSeg.source_text,
        translated_text: prevSeg.translated_text,
        tier: "final",
        corrections: mergedCorrections,
      };
      state.liveSegments[existingIdx] = effectiveSeg;
    } else {
      effectiveSeg = {
        ...seg,
        corrections: mergedCorrections,
      };
      state.liveSegments[existingIdx] = effectiveSeg;
      if (
        prevText &&
        nextText &&
        prevText !== nextText &&
        (!Array.isArray(seg.corrections) || !seg.corrections.length)
      ) {
        recordSegCorrection(effectiveSeg, {
          kind: seg.tier === "refined" ? "refined" : "auto",
          label: seg.tier === "refined" ? _tr("corr.refinedLabel", "AI 문맥 검수") : _tr("corr.autoLabel", "번역 교정"),
          before: prevText,
          after: nextText,
        });
      }
    }
  } else {
    effectiveSeg = {
      ...seg,
      corrections: Array.isArray(seg.corrections) ? [...seg.corrections] : [],
    };
    state.liveSegments.push(effectiveSeg);
    state.liveSegments.sort((a, b) => a.start_sec - b.start_sec);
  }
  const hasMultiSpeakerNow = hasMultipleSpeakers(state.liveSegments);

  let card = wrap.querySelector(`.transcript-card[data-index="${seg.index}"]`);
  const off = state.liveSubtitleOffsetSec || 0;
  const dispStart = Math.max(0, Number(seg.start_sec || 0) + off);
  const dispEnd = Math.max(dispStart + 0.2, Number(seg.end_sec || 0) + off);
  if (!card) {
    card = buildLiveTranscriptCard(seg, dispStart, dispEnd);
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
    const timeButton = card.querySelector(".time-btn");
    if (timeButton) {
      const startLabel = formatClock(dispStart);
      const endLabel = formatClock(dispEnd);
      timeButton.querySelector(".card-time-start").textContent = startLabel;
      timeButton.querySelector(".card-time-end").textContent = `→ ${endLabel}`;
      timeButton.title = `${startLabel} → ${endLabel}`;
    }
  }

  const badgeEnabled = isLiveSpeakerBadgeEnabled();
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

  const searchQuery = (state.liveSearchQuery || "").trim().toLowerCase();
  const { tier } = syncTranscriptCardContent(card, effectiveSeg, { badgeEnabled, searchQuery });

  if (searchQuery) {
    const matchedCount = wrap.querySelectorAll(".transcript-card:not(.is-search-hidden)").length;
    syncLiveCountPill(matchedCount);
  } else {
    syncLiveCountPill(null);
  }
  if (typeof appStore !== "undefined" && appStore) {
    appStore.emit("segments", { segIndex: effectiveSeg.index, tier });
  } else {
    syncPlayerExportButtons({ disabled: state.liveSegments.length === 0 });
  }
}

function _livePhaseRank(phase) {
  if (phase === "extract") return 1;
  if (phase === "asr") return 2;
  if (phase === "translate") return 3;
  if (phase === "ready") return 4;
  return 0;
}

function resolveLivePipelineStages() {
  const workPhase = state.liveWorkPhase || "idle";
  const workActive = Boolean(state.liveWorkActive);
  const workReady = !workActive && workPhase === "ready";
  const hasSubs = Array.isArray(state.liveSegments) && state.liveSegments.length > 0;
  const starting = Boolean(state.liveStarting || state.liveResolving);

  let asrStatus = "queued";
  if (state.liveCompleted || workReady) {
    asrStatus = "done";
  } else if (workActive && (workPhase === "asr" || workPhase === "extract" || workPhase === "probe")) {
    asrStatus = "active";
  } else if (_livePhaseRank(workPhase) >= 3 || hasSubs) {
    asrStatus = "done";
  } else if (workActive || starting) {
    asrStatus = "active";
  }

  let translateStatus = "queued";
  if (state.liveCompleted || workReady) {
    translateStatus = "done";
  } else if (workActive && workPhase === "translate") {
    translateStatus = "active";
  } else if (hasSubs) {
    translateStatus = "done";
  }

  const dubOn = Boolean(
    (typeof liveTtsDubber !== "undefined" && liveTtsDubber?.isEnabled?.()) ??
      el("liveTtsEnabled")?.checked
  );
  const ttsPhase = String(state.liveLastTtsPhase || "idle");
  const ttsTelemetry = typeof liveTtsDubber !== "undefined" ? liveTtsDubber?.getTelemetry?.() : null;
  const cachedCount = Number(ttsTelemetry?.cachedCount || 0);
  const inflightCount = Number(ttsTelemetry?.inflightCount || 0);
  const hasPreparedDub = Boolean(!state.liveWaitingForFirstDub || cachedCount > 0);
  let dubStatus = "off";
  if (dubOn) {
    if (ttsPhase === "error") dubStatus = "error";
    else if (ttsPhase === "loading" || ttsPhase === "synth") dubStatus = "active";
    else if (ttsPhase === "speaking") dubStatus = hasSubs ? "done" : "queued";
    else if (ttsPhase === "ready") {
      if (!hasSubs) dubStatus = "queued";
      else if (hasPreparedDub) dubStatus = "done";
      else dubStatus = inflightCount > 0 ? "active" : "queued";
    } else dubStatus = "queued";
  }

  const bgmCtrl = typeof liveBgmPreserver !== "undefined" ? liveBgmPreserver : null;
  const bgmChecked = Boolean(
    bgmCtrl?.isEnabled?.() ??
      el("liveHudTtsPreserveBgmChk")?.checked ??
      el("quickTtsPreserveBgmChk")?.checked ??
      el("settingsTtsPreserveBgmChk")?.checked
  );
  const bgmInfo = bgmCtrl?.getProgressInfo?.() || liveBgmProgressInfo || {};
  const bgmPhase = String(bgmInfo.phase || liveBgmPhase || "idle");
  const bgmPct =
    bgmPhase === "ready" ? 100 : Math.max(0, Math.min(100, Math.round(Number(bgmInfo.progressPct || 0))));
  let bgmStatus = "off";
  if (dubOn && bgmChecked) {
    if (bgmPhase === "error") bgmStatus = "error";
    else if (bgmPhase === "ready" || bgmCtrl?.isActive?.()) bgmStatus = "done";
    else if (bgmPhase === "separating" || bgmPhase === "partial" || bgmPhase === "loading") {
      bgmStatus = "active";
    } else {
      bgmStatus = "queued";
    }
  }

  return {
    asr: { key: "asr", status: asrStatus, label: _tr("status.stepAsr", "음성인식") },
    translate: { key: "translate", status: translateStatus, label: _tr("status.stepTranslate", "번역") },
    dub: { key: "dub", status: dubStatus, label: _tr("status.stepDub", "더빙") },
    bgm: { key: "bgm", status: bgmStatus, label: _tr("status.stepBgm", "보컬 제거"), pct: bgmPct },
  };
}

function _applyStepClasses(containerEl, phase) {
  if (!containerEl) return;
  const rank = _livePhaseRank(phase);
  const map = { extract: 1, asr: 2, translate: 3 };
  const pipeline = resolveLivePipelineStages();
  containerEl.querySelectorAll?.("[data-step]")?.forEach?.((node) => {
    const stepKey = node.dataset?.step;
    if (stepKey === "dub" || stepKey === "bgm") {
      const st = pipeline[stepKey]?.status || "off";
      node.classList.toggle("done", st === "done");
      node.classList.toggle("active", st === "active");
      node.classList.toggle("off", st === "off");
      node.classList.toggle("error", st === "error");
      return;
    }
    if (stepKey === "asr" || stepKey === "translate") {
      const hasMultiPipe = Boolean(containerEl.querySelector?.('[data-step="dub"], [data-step="bgm"]'));
      if (hasMultiPipe) {
        const st = pipeline[stepKey]?.status || "queued";
        node.classList.toggle("done", st === "done");
        node.classList.toggle("active", st === "active");
        node.classList.remove("off", "error");
        return;
      }
    }
    const stepRank = map[stepKey] || 99;
    node.classList.toggle("done", rank > stepRank);
    node.classList.toggle("active", rank === stepRank);
  });
}

function syncLiveWorkUI() {
  const active = Boolean(state.liveWorkActive);
  const ready = !active && state.liveWorkPhase === "ready";
  const pct = Math.max(0, Math.min(100, Math.round(state.liveWorkPercent || 0)));
  el("liveWorkMetaBox")?.classList.toggle("hidden", !active && !ready);
  syncLiveCudaNotice();
  const chunkPct = Math.max(
    0,
    Math.min(100, Math.round(state.liveWorkChunkPercent || pct || 0))
  );
  const elapsedSec = getLiveWorkElapsedSec();

  const msgEl = el("liveStatusMessage");
  if (msgEl) {
    msgEl.title = msgEl.textContent || "";
  }
  const pillEl = el("liveStatusPill");
  if (pillEl && msgEl) {
    const labelText = (el("liveStatusText")?.textContent || pillEl.textContent || "").trim();
    const progress = active || ready ? `${labelText} · ${pct}%` : labelText;
    pillEl.title = msgEl.textContent ? `${progress} · ${msgEl.textContent}` : progress;
    pillEl.setAttribute("aria-label", progress);
  }
  syncBufferHoverTooltip();

  const wrapEl = el("liveWorkProgressWrap");
  if (wrapEl) {
    wrapEl.classList.remove("hidden");
    wrapEl.classList.toggle("is-working", active);
    wrapEl.classList.toggle("is-ready", ready);
    wrapEl.classList.toggle("is-idle", !active && !ready);
    wrapEl.classList.toggle("has-chapters", Boolean(state.liveChapters && state.liveChapters.length > 0));
    syncLiveHeaderTitle();
    const pctEl = el("liveWorkPercent");
    if (pctEl) pctEl.textContent = `${pct}%`;
    const detailPctEl = el("liveWorkDetailPercent");
    if (detailPctEl) {
      detailPctEl.textContent = `${pct}%`;
      detailPctEl.classList.toggle("hidden", !active && !ready);
    }
    const workFillEl = el("liveWorkFill");
    if (workFillEl) {
      workFillEl.style.width = `${pct}%`;
    }
    _applyStepClasses(el("liveWorkSteps"), ready ? "ready" : active ? state.liveWorkPhase : "idle");
    syncPlayerWorkAction();
  }

  const bootElapsedEl = el("liveYoutubeBootElapsed");
  if (bootElapsedEl && state.liveBooting) {
    bootElapsedEl.textContent = _tr("sum.elapsedSec", "{sec}초", { sec: elapsedSec });
  }

  if (state.liveSegments.length === 0) {
    const transcriptWrap = el("liveTranscriptWrap");
    if (active) {
      let card = transcriptWrap.querySelector(".live-waiting-card");
      if (!card) {
        const firstSubTitle = escapeHtml(_tr("wait.firstSubTitle", "첫 자막 생성 중..."));
        const initElapsed = escapeHtml(_tr("sum.elapsedSec", "{sec}초", { sec: "0.0" }));
        const stepEx = escapeHtml(_tr("status.stepExtract", "오디오 추출"));
        const stepAsr = escapeHtml(_tr("status.stepAsr", "음성인식"));
        const stepTr = escapeHtml(_tr("status.stepTranslate", "번역"));
        transcriptWrap.innerHTML = `
          <div class="live-waiting-card">
            <div class="live-waiting-head">
              <span class="live-waiting-title"><span class="live-pulse-dot"></span>${firstSubTitle}</span>
              <span class="pill live-waiting-elapsed">${initElapsed}</span>
            </div>
            <div class="live-waiting-msg"></div>
            <div class="live-steps live-waiting-steps">
              <span class="live-step" data-step="extract">${stepEx}</span>
              <span class="live-step" data-step="asr">${stepAsr}</span>
              <span class="live-step" data-step="translate">${stepTr}</span>
            </div>
            <div class="progress-track">
              <div class="progress-fill live-work-fill live-waiting-fill" style="width: 0%;"></div>
            </div>
            <div class="live-waiting-tip"></div>
            <div class="live-waiting-skeleton" aria-hidden="true">
              <div class="live-skel-card">
                <div class="live-skel-line is-short"></div>
                <div class="live-skel-line is-long"></div>
                <div class="live-skel-line is-mid"></div>
              </div>
              <div class="live-skel-card">
                <div class="live-skel-line is-short"></div>
                <div class="live-skel-line is-mid"></div>
                <div class="live-skel-line is-long"></div>
              </div>
              <div class="live-skel-card">
                <div class="live-skel-line is-short"></div>
                <div class="live-skel-line is-long"></div>
              </div>
            </div>
          </div>
        `;
        card = transcriptWrap.querySelector(".live-waiting-card");
      }
      if (!card) return;
      const elapsedEl = card.querySelector(".live-waiting-elapsed");
      if (elapsedEl) elapsedEl.textContent = _tr("wait.elapsedLabel", "경과 {sec}초", { sec: elapsedSec });
      const msgEl = card.querySelector(".live-waiting-msg");
      if (msgEl) msgEl.textContent = state.liveWorkMessage || _tr("wait.gpuPrepMsg", "GPU 파이프라인 준비 중...");
      const titleEl = card.querySelector(".live-waiting-title");
      if (titleEl) {
        const label = state.liveResolving
          ? _tr("wait.ytPrepTitle", "유튜브 연결 및 준비 중...")
          : _tr("wait.firstSubTitle", "첫 자막 생성 중...");
        titleEl.innerHTML = `<span class="live-pulse-dot"></span>${escapeHtml(label)}`;
      }
      const tipEl = card.querySelector(".live-waiting-tip");
      if (tipEl) {
        tipEl.textContent = state.liveResolving
          ? _tr("wait.ytPrepTip", "유튜브 스트림 연결이 끝나면 바로 영상이 재생되고 첫 자막부터 순서대로 나타납니다.")
          : _tr("wait.firstSubTip", "첫 자막 생성 후 이후 구간과 타임라인 스킵은 약 2~3초 만에 빠르게 이어집니다.");
      }
      const fillEl = card.querySelector(".live-waiting-fill");
      if (fillEl) fillEl.style.width = `${chunkPct}%`;
      _applyStepClasses(card.querySelector(".live-waiting-steps"), state.liveWorkPhase);
    } else if (!transcriptWrap.querySelector(".empty-transcript")) {
      transcriptWrap.innerHTML =
        `<div class="empty-transcript">${escapeHtml(_tr("wait.emptyTranscript", "영상을 재생하거나 타임라인을 스킵하면 초반 2문장부터 즉시 번역되어 순서대로 나타납니다."))}</div>`;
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
  state.liveRecentSegIndex = null;
  state.livePendingEdits.clear();
  state.liveEditRevision = 0;
  state.liveSegmentEditRevs?.clear();
  state.liveSegmentAckedRevs?.clear();
  state.liveSegmentFieldRevs?.clear();
  state.liveSegmentAckedFieldRevs?.clear();
  state.liveSavingFlightCount = 0;
  state.liveFlushQueued = false;
  state.liveQueuedSyncSidecars = false;
  state.liveQueuedInvalidateTts = false;
  state.liveFlushPromise = null;
  state.liveHasSavedState = false;
  state.liveSavingEdits = false;
  state.liveSaveError = "";
  state.liveUndoStack = [];
  clearTimeout(state.liveSaveDebounceTimer);
  syncLiveUndoButtonUI();
  const wrap = el("liveTranscriptWrap");
  wrap.innerHTML = "";
  _programmaticScrollState.active = false;
  if (typeof wrap.scrollTop === "number") wrap.scrollTop = 0;
  if (!segments || !segments.length) {
    _pendingTranscriptScrollSync = false;
    const countEl = el("liveCountPill");
    if (countEl) countEl.textContent = _tr("live.countPillEmpty", "0개 자막");
    syncPlayerExportButtons({ disabled: true });
    syncLiveWorkUI();
    if (typeof liveSummaryCtrl?.reset === "function") {
      liveSummaryCtrl.reset();
    }
  } else {
    liveDubbingRevision++;
    const byIndex = new Map();
    const speakerMeta = new Map();
    for (const seg of segments) {
      const normalized = {
        ...seg,
        corrections: Array.isArray(seg.corrections) ? [...seg.corrections] : [],
      };
      byIndex.set(normalized.index, normalized);
      if (normalized.speaker && (normalized.voice_id || normalized.speaker_gender)) {
        const cur = speakerMeta.get(normalized.speaker) || {};
        speakerMeta.set(normalized.speaker, {
          voice_id: cur.voice_id || normalized.voice_id || "",
          speaker_gender: cur.speaker_gender || normalized.speaker_gender || "",
        });
      }
    }
    const ordered = Array.from(byIndex.values()).sort((a, b) => a.start_sec - b.start_sec);
    for (const item of ordered) {
      const spk = item.speaker && speakerMeta.get(item.speaker);
      if (spk) {
        if (!item.voice_id && spk.voice_id) item.voice_id = spk.voice_id;
        if (!item.speaker_gender && spk.speaker_gender) item.speaker_gender = spk.speaker_gender;
      }
    }
    state.liveSegments = ordered;

    const badgeEnabled = isLiveSpeakerBadgeEnabled();
    const searchQuery = (state.liveSearchQuery || "").trim().toLowerCase();
    const off = state.liveSubtitleOffsetSec || 0;
    const frag = typeof document.createDocumentFragment === "function" ? document.createDocumentFragment() : null;
    const targetParent = frag || wrap;
    let matchedCount = 0;

    for (const effectiveSeg of ordered) {
      const dispStart = Math.max(0, Number(effectiveSeg.start_sec || 0) + off);
      const dispEnd = Math.max(dispStart + 0.2, Number(effectiveSeg.end_sec || 0) + off);
      const card = buildLiveTranscriptCard(effectiveSeg, dispStart, dispEnd);
      const { isSearchMatch } = syncTranscriptCardContent(card, effectiveSeg, { badgeEnabled, searchQuery });
      if (isSearchMatch) matchedCount++;
      targetParent.appendChild(card);
    }
    if (frag) wrap.appendChild(frag);

    syncLiveCountPill(searchQuery ? matchedCount : null);
    if (typeof appStore !== "undefined" && appStore) {
      appStore.emit("segments", { segIndex: null, tier: "bulk" });
    } else {
      syncPlayerExportButtons({ disabled: ordered.length === 0 });
    }
    syncLiveSaveButtonUI();
    if (typeof liveSummaryCtrl?.refreshEmptyState === "function") {
      liveSummaryCtrl.refreshEmptyState();
    }
  }
  liveOverlayCtrl.sync();
  if (segments && segments.length) {
    syncLiveTranscriptViewport({ instant: true });
  }
}

function notifyLiveSeekImmediate(positionSec) {
  if (!state.liveSessionId || state.liveCompleted) return;
  const sessionId = state.liveSessionId;
  clearTimeout(state.liveSeekDebounceTimer);
  state.liveSeekDebounceTimer = setTimeout(async () => {
    if (state.liveSessionId !== sessionId || state.liveCompleted) return;
    const coverage = state.liveIntervals;
    try {
      const res = await fetch(`/api/player/sessions/${sessionId}/seek`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ position_sec: Math.max(0, Number(positionSec) || 0) }),
      });
      if (res.ok) {
        const ack = await res.json();
        if (state.liveSessionId !== sessionId || state.liveCompleted || state.liveIntervals !== coverage) return;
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

function cancelSeekDubGate() {
  state.liveSeekDubToken = (state.liveSeekDubToken || 0) + 1;
}

function startSeekDubPlaybackHold(video, targetSec, timeoutMs = 2200, targetSegIndex = null) {
  cancelSeekDubGate();
  if (!video) return false;
  const dubEnabled = Boolean(liveTtsDubber?.isEnabled?.() && el("liveTtsEnabled")?.checked);
  if (!dubEnabled || typeof liveTtsDubber?.assessFirstDubReadiness !== "function") return false;
  const status = state.liveCompleted ? "completed" : "running";
  const initial = liveTtsDubber.assessFirstDubReadiness(targetSec, status, targetSegIndex);
  if (!initial || initial.ready || initial.reason !== "awaiting_first_dub") return false;

  const token = state.liveSeekDubToken;
  const startedAt = Date.now();
  try {
    video.pause();
  } catch {
    // 무시
  }

  let pollTimer = null;
  let ignorePlayUntil = Date.now() + 90;
  const cleanup = () => {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    video.removeEventListener?.("play", onManualPlay);
  };
  const onManualPlay = () => {
    if (Date.now() < ignorePlayUntil || state.liveSeekDubToken !== token) return;
    cancelSeekDubGate();
    cleanup();
  };
  video.addEventListener?.("play", onManualPlay);

  const release = () => {
    cleanup();
    if (state.liveSeekDubToken !== token) return;
    state.liveSeekDubToken = token + 1;
    requestLivePlayback(video);
    liveTtsDubber?.tick?.();
  };

  pollTimer = setInterval(() => {
    if (state.liveSeekDubToken !== token) {
      cleanup();
      return;
    }
    if (Math.abs(Number(video.currentTime || 0) - targetSec) > 1.2) {
      cleanup();
      return;
    }
    const curStatus = state.liveCompleted ? "completed" : "running";
    const probe = liveTtsDubber?.assessFirstDubReadiness?.(
      Number(video.currentTime || targetSec),
      curStatus,
      targetSegIndex
    );
    const errMsg = liveTtsDubber?.getState?.()?.lastErrorMessage;
    if (probe?.ready || errMsg || Date.now() - startedAt >= timeoutMs) {
      release();
    }
  }, 60);
  return true;
}

function jumpLiveVideoTo(targetSec, autoPlay = false, opts = null) {
  const video = el("liveVideo");
  const dur = getLiveSeekDuration(video);
  const clamped = Math.max(0, dur > 0 ? Math.min(dur - 0.1, targetSec) : targetSec);
  const rawSegIdx = opts && opts.targetSegIndex !== undefined && opts.targetSegIndex !== null
    ? Number(opts.targetSegIndex)
    : null;
  const targetSegIndex = Number.isFinite(rawSegIdx) ? rawSegIdx : null;
  state.livePendingSeekTarget = { sec: clamped, segIndex: targetSegIndex, setAtMs: performance.now() };
  cancelSeekDubGate();
  if (!state.liveHandoffPreload && state.liveHandoffAudio && state.liveHandoffAudio.phase !== "staging") {
    state.liveHandoffAudio = null;
    syncVideoInternalAudioRouting();
  }
  state.liveWaitingForFirstDub = Boolean(
    (liveTtsDubber?.isEnabled?.() ?? el("liveTtsEnabled")?.checked) && !state.liveCompleted
  );
  state.liveDubSessionStartedAtMs = performance.now();
  video.currentTime = clamped;
  liveTtsDubber?.handleSeek?.({ seekTargetSec: clamped, targetSegIndex });
  if (autoPlay) {
    if (!startSeekDubPlaybackHold(video, clamped, 2200, targetSegIndex)) {
      requestLivePlayback(video);
    }
  }
  renderBufferMap();
  liveOverlayCtrl.sync();
  notifyLiveSeekImmediate(clamped);
  liveTtsDubber?.tick?.();
}

async function sendLiveHeartbeat() {
  const sessionId = state.liveSessionId;
  if (!sessionId || state.liveCompleted || state.liveHandoffPreload) return;
  const coverage = state.liveIntervals;
  const video = el("liveVideo");
  const ttsTelemetry = liveTtsDubber?.getTelemetry?.();
  try {
    const payload = {
      position_sec: Number(video.currentTime || 0),
      paused: Boolean(video.paused),
      playback_rate: Number(video.playbackRate || 1.0),
      tts_active: Boolean(ttsTelemetry?.enabled),
    };
    if (ttsTelemetry?.enabled) {
      payload.tts_ready_until_sec = ttsTelemetry.contiguousReadyUntilSec;
      payload.tts_buffer_sec = ttsTelemetry.bufferSec;
      if (ttsTelemetry.productionRate !== null && ttsTelemetry.productionRate !== undefined) {
        payload.tts_production_rate = ttsTelemetry.productionRate;
      }
    }
    const res = await fetch(`/api/player/sessions/${sessionId}/heartbeat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      const data = await res.json();
      if (state.liveSessionId !== sessionId || state.liveCompleted) return;
      if (data.telemetry) {
        state.liveTelemetry = data.telemetry;
        const cfgPatch = {};
        if (data.telemetry.closed_loop_dubbing !== undefined) {
          cfgPatch.closedLoopRecompress = Boolean(data.telemetry.closed_loop_dubbing);
        }
        if (data.telemetry.isochronous_dubbing !== undefined) {
          cfgPatch.isochronousMode = Boolean(data.telemetry.isochronous_dubbing);
        }
        if (Object.keys(cfgPatch).length) {
          liveTtsDubber?.updateConfig?.(cfgPatch);
        }
        syncMinimalHudAndDevDiagnostics();
      }
      if (state.liveIntervals === coverage) {
        state.liveIntervals = data.covered_intervals || state.liveIntervals;
        setBufferedAheadLabel(data.buffered_ahead_sec || 0);
        if (!state.liveWorkActive && state.liveWorkPhase === "ready" && data.buffer_percent !== undefined) {
          setLiveWorkProgress({
            active: false,
            phase: "ready",
            percent: Number(data.buffer_percent),
          });
        }
      }
      renderBufferMap();
    }
  } catch {
    // 네트워크 일시 오류 무시
  }
}

let activeFirstDubGate = null;
let livePlaybackFeedback = null;

function requestLivePlayback(video) {
  if (video === el("liveVideo") && state.liveVideoPath && !isYouTubeUrl(state.liveVideoPath)
      && !video.getAttribute("src")) {
    state.livePendingPreviewPlay = true;
    return;
  }
  if (livePlaybackFeedback?.video === video) livePlaybackFeedback.request();
  else video.play().catch(() => {});
}

function cancelFirstDubPlaybackGate() {
  if (!activeFirstDubGate) return;
  activeFirstDubGate.cancelled = true;
  if (activeFirstDubGate.timer) {
    clearInterval(activeFirstDubGate.timer);
  }
  if (typeof activeFirstDubGate.cleanupListeners === "function") {
    activeFirstDubGate.cleanupListeners();
  }
  activeFirstDubGate = null;
  livePlaybackFeedback?.setGate(false);
}

function startFirstDubGatedPlayback({
  video,
  sessionId,
  timeoutMs = 18000,
  afterSubtitleTimeoutMs = 4500,
} = {}) {
  cancelFirstDubPlaybackGate();
  if (!video || !sessionId || state.liveSessionId !== sessionId) return;

  const startedAtMs = Date.now();
  state.liveStartupMetrics = {
    sessionId,
    startedAtMs,
    firstSubtitleSec: state.liveSegments.length > 0 ? 0 : null,
    firstDubReadySec: null,
    playbackStartSec: null,
    gateReason: null,
  };

  const dubEnabled = Boolean(liveTtsDubber?.isEnabled?.() || el("liveTtsEnabled")?.checked);
  const localFile = state.liveVideoPath && !isYouTubeUrl(state.liveVideoPath);
  if (!dubEnabled || localFile) {
    state.liveStartupMetrics.playbackStartSec = 0;
    state.liveStartupMetrics.gateReason = localFile && dubEnabled ? "local_playback_first" : "dubbing_disabled";
    requestLivePlayback(video);
    return;
  }

  try {
    video.pause();
  } catch {
    // 무시
  }

  let firstSubtitleSeenAtMs = state.liveSegments.length > 0 ? startedAtMs : null;
  let settled = false;
  let listenersCleaned = false;

  const onUserPlayOrSeek = () => {
    if (settled) return;
    settled = true;
    if (state.liveStartupMetrics && state.liveStartupMetrics.playbackStartSec === null) {
      state.liveStartupMetrics.playbackStartSec = Number(((Date.now() - startedAtMs) / 1000).toFixed(3));
      state.liveStartupMetrics.gateReason = "user_manual_control";
    }
    cancelFirstDubPlaybackGate();
  };

  const cleanupListeners = () => {
    if (listenersCleaned) return;
    listenersCleaned = true;
    video.removeEventListener?.("play", onUserPlayOrSeek);
    video.removeEventListener?.("seeking", onUserPlayOrSeek);
  };
  video.addEventListener?.("play", onUserPlayOrSeek);
  video.addEventListener?.("seeking", onUserPlayOrSeek);

  const gate = {
    cancelled: false,
    timer: null,
    cleanupListeners,
  };
  activeFirstDubGate = gate;
  livePlaybackFeedback?.setGate(true);

  const releasePlayback = (reason) => {
    if (settled || gate.cancelled || state.liveSessionId !== sessionId) {
      cancelFirstDubPlaybackGate();
      return;
    }
    settled = true;
    cleanupListeners();
    if (gate.timer) clearInterval(gate.timer);
    if (activeFirstDubGate === gate) activeFirstDubGate = null;
    livePlaybackFeedback?.setGate(false);
    if (state.liveStartupMetrics) {
      state.liveStartupMetrics.playbackStartSec = Number(((Date.now() - startedAtMs) / 1000).toFixed(3));
      state.liveStartupMetrics.gateReason = reason;
    }
    requestLivePlayback(video);
  };

  const probeReadiness = () => {
    if (gate.cancelled || settled || state.liveSessionId !== sessionId) {
      cancelFirstDubPlaybackGate();
      return;
    }
    const nowMs = Date.now();
    if (firstSubtitleSeenAtMs === null && state.liveSegments.length > 0) {
      firstSubtitleSeenAtMs = nowMs;
      if (state.liveStartupMetrics && state.liveStartupMetrics.firstSubtitleSec === null) {
        state.liveStartupMetrics.firstSubtitleSec = Number(((nowMs - startedAtMs) / 1000).toFixed(3));
      }
    }
    const dubErr = liveTtsDubber?.getState?.()?.lastErrorMessage;
    if (dubErr) {
      releasePlayback("tts_error_fallback");
      return;
    }
    const status = state.liveCompleted ? "completed" : "running";
    const assessment = liveTtsDubber?.assessFirstDubReadiness?.(Number(video.currentTime || 0), status);
    if (assessment?.ready) {
      if (
        state.liveStartupMetrics &&
        state.liveStartupMetrics.firstDubReadySec === null &&
        assessment.reason === "first_dub_ready"
      ) {
        state.liveStartupMetrics.firstDubReadySec = Number(((nowMs - startedAtMs) / 1000).toFixed(3));
      }
      releasePlayback(assessment.reason);
      return;
    }
    if (firstSubtitleSeenAtMs !== null && nowMs - firstSubtitleSeenAtMs >= 1800) {
      state.liveFirstDubDelayed = true;
      syncMinimalHudAndDevDiagnostics();
    }
    if (firstSubtitleSeenAtMs !== null && nowMs - firstSubtitleSeenAtMs >= afterSubtitleTimeoutMs) {
      state.liveFirstDubDelayed = true;
      syncMinimalHudAndDevDiagnostics();
      releasePlayback("after_subtitle_timeout_fallback");
      return;
    }
    if (nowMs - startedAtMs >= timeoutMs) {
      state.liveFirstDubDelayed = true;
      syncMinimalHudAndDevDiagnostics();
      releasePlayback("startup_timeout_fallback");
    }
  };

  gate.timer = setInterval(probeReadiness, 120);
  probeReadiness();
}

async function stopLiveSession(notifyServer = true, opts = {}) {
  cancelFirstDubPlaybackGate();
  if (typeof state._nativeDubErrorCleanup === "function") {
    try {
      state._nativeDubErrorCleanup();
    } catch {}
    state._nativeDubErrorCleanup = null;
  }
  const preserveBootUi = Boolean(opts.preserveBootUi);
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
  state.liveWaitingForFirstDub = false;
  state.liveDubSessionStartedAtMs = 0;
  state.liveActiveChunk = null;
  renderBufferMap();
  state.liveFirstDubDelayed = false;
  state.liveLastTtsPhase = "idle";
  syncMinimalHudAndDevDiagnostics();
  if (typeof clearAbLoop === "function") clearAbLoop({ silent: true });
  el("playerStartBtn").disabled = false;
  syncPlayerWorkAction();
  if (!preserveBootUi && notifyServer && sid) {
    setLiveStatusBadge("stopped");
    el("liveStatusMessage").textContent =
      state.liveSegments.length > 0
        ? _tr("live.stoppedWithSegs", "세션이 중지되었습니다 ({count}개 자막 보관 중 · .SMI/.SRT 저장 가능)", {
            count: state.liveSegments.length,
          })
        : _tr("live.stoppedEmpty", "세션이 중지되었습니다.");
  }
  if (!preserveBootUi) {
    hideYouTubeBootOverlay();
    setLiveWorkProgress({
      active: false,
      phase: "idle",
      percent: 0,
      chunkPercent: 0,
      message: "",
    });
  }

  if (notifyServer && sid) {
    await fetch(`/api/player/sessions/${sid}/stop`, { method: "POST" }).catch(() => {});
  }
}

function markLiveSessionCompleted(msg = {}) {
  state.liveCompleted = true;
  state.liveWaitingForFirstDub = false;
  ensureBgmPreserver()?.syncState?.();
  state.liveActiveChunk = null;
  clearInterval(state.liveHeartbeatTimer);
  state.liveHeartbeatTimer = null;
  if (state.liveEventSource) {
    state.liveEventSource.close();
    state.liveEventSource = null;
  }
  el("playerStartBtn").disabled = false;
  syncPlayerWorkAction();
  setLiveStatusBadge("completed");
  if (state.liveSegments.length > 0) {
    syncPlayerExportButtons({ ready: true });
    if (typeof liveSummaryCtrl?.onCompleted === "function") {
      liveSummaryCtrl.onCompleted({ restoredFromSave: Boolean(msg.restored_from_save) });
    }
    if (state.livePendingRefreshSummary) {
      state.livePendingRefreshSummary = false;
      if (typeof liveSummaryCtrl?.generate === "function") {
        void liveSummaryCtrl.generate({ forceRefresh: true, quiet: true });
      }
    }
  }

  const savedKb =
    msg.saved_bytes > 0
      ? _tr("live.savedKbCompressed", "{kb}KB 압축", { kb: Math.max(1, Math.round(Number(msg.saved_bytes) / 1024)) })
      : "";
  if (msg.restored_from_save) {
    const suffix = savedKb ? ` · ${savedKb}` : "";
    el("liveStatusMessage").textContent = _tr(
      "live.restoredSavedStateMsg",
      "저장된 자막 상태 불러옴 ({count}문장{suffix}) · 즉시 재생/스킵 가능",
      { count: state.liveSegments.length, suffix }
    );
  } else if (msg.message) {
    el("liveStatusMessage").textContent = savedKb
      ? _tr("live.msgWithAutoSaveKb", "{msg} ({kb} 자동저장)", { msg: msg.message, kb: savedKb })
      : msg.message;
  }

  setLiveWorkProgress({
    active: false,
    phase: "ready",
    percent: Number(msg.buffer_percent ?? 100),
    chunkPercent: 100,
    message: "",
  });
  if (msg.subtitle_source_label || msg.subtitle_source_kind) {
    updateLiveSubtitleSourceBar({
      kind: msg.subtitle_source_kind || state.liveSubtitleSourceKind || "",
      label: msg.subtitle_source_label || state.liveSubtitleSourceLabel || "",
      restoredFromSave: Boolean(msg.restored_from_save),
    });
  }
  void refreshLivePreviousSourceButton();
  renderBufferMap();
  syncLiveHeaderTitle();
  void translateLiveMediaTitleAsync();
}

function syncPlayerReprocessBtn() {
  syncPlayerWorkAction();
  syncSettingsReapplyBar();
}

function syncPlayerWorkAction() {
  window.__snapYoutubeHome?.syncPlaybackControls?.();
  const btn = el("playerWorkActionBtn");
  if (!btn) return;
  const hasPath = Boolean((el("playerVideoPath")?.value || state.liveVideoPath || "").trim());
  const running = Boolean(state.liveSessionId && !state.liveCompleted && !state.liveResolving);
  const preparing = !running && Boolean(state.liveStarting || state.liveResolving);
  const reprocess = el("playerReprocessBtn");
  if (reprocess) reprocess.disabled = !hasPath || preparing;
  const action = running ? "stop" : preparing ? "preparing" : "reprocess";
  btn.dataset.action = action;
  btn.disabled = preparing;
  btn.classList.toggle("hidden", !hasPath || action === "reprocess");
  btn.classList.toggle("btn-danger", running);
  btn.classList.toggle("btn-secondary", !running);
  btn.querySelector(".work-stop-icon")?.classList.toggle("hidden", !running);
  const label = el("playerWorkActionLabel");
  if (label) {
    label.textContent = running
      ? _tr("topbar.work.stop", "중단")
      : _tr("topbar.work.preparing", "준비 중");
  }
  const strip = el("playerPipelineStrip");
  const stages = resolveLivePipelineStages();
  if (strip) {
    strip.classList.toggle("hidden", !running);
    strip.querySelectorAll?.("[data-pipe]")?.forEach?.((node) => {
      const info = stages[node.dataset?.pipe];
      const st = info?.status || "off";
      node.classList.toggle("is-active", st === "active");
      node.classList.toggle("is-done", st === "done");
      node.classList.toggle("is-queued", st === "queued");
      node.classList.toggle("is-off", st === "off");
      node.classList.toggle("is-error", st === "error");
    });
  }
  if (running) {
    const stateDesc = (st, extraPct = 0) => {
      if (st === "done") return _tr("topbar.pipeStateDone", "완료");
      if (st === "active") return extraPct > 0 ? _tr("topbar.pipeStateActivePct", "처리 중 ({pct}%)", { pct: extraPct }) : _tr("topbar.pipeStateActive", "처리 중");
      if (st === "error") return _tr("topbar.pipeStateFilter", "실시간 필터");
      if (st === "off") return _tr("topbar.pipeStateOff", "끔");
      return _tr("topbar.pipeStateWait", "대기");
    };
    const subPct = Math.max(0, Math.min(100, Math.round(state.liveWorkPercent || 0)));
    const summary = [
      `①${stages.asr.label} ${stateDesc(stages.asr.status)}`,
      `②${_tr("topbar.pipe.sub", "자막")} ${stateDesc(stages.translate.status, stages.translate.status === "active" ? subPct : 0)}`,
      `③${stages.dub.label} ${stateDesc(stages.dub.status)}`,
      `④${stages.bgm.label} ${stateDesc(stages.bgm.status, stages.bgm.status === "active" ? stages.bgm.pct : 0)}`,
    ].join(" · ");
    btn.title = `${_tr("topbar.work.stopTitle", "현재 자막 작업 중단")} (${summary})`;
  } else {
    btn.title = _tr("topbar.work.preparingTitle", "자막 작업을 시작하는 중");
  }
}

async function startLiveSession(opts = {}) {
  const stagedHandoff = Boolean(opts.stageYoutubeHandoff);
  const staleHandoff = () => stagedHandoff &&
    (opts.handoffSignal?.aborted || opts.loadToken !== state.liveLoadToken);
  const sourceOverride = opts.sourceOverride || "";
  const rerunMode = opts.rerunMode || "none";
  const ignoreSavedState = Boolean(
    opts.ignoreSavedState ||
      rerunMode === "full_asr" ||
      rerunMode === "retranslate_only"
  );
  const skipSavedRestore = Boolean(
    opts.skipSavedRestore || (!ignoreSavedState && Boolean(sourceOverride))
  );
  const forceHardsubOcr = Boolean(opts.forceHardsubOcr || sourceOverride === "hardsub_ocr");
  const ignoreSidecarSubtitles = Boolean(
    opts.ignoreSidecarSubtitles || sourceOverride === "asr"
  );
  const useTranslationCache =
    typeof opts.useTranslationCache === "boolean" ? opts.useTranslationCache : true;
  if (state.liveStarting || state.liveResolving || staleHandoff()) return;
  let videoPath = (opts.videoPath || el("playerVideoPath").value).trim();
  if (!videoPath) {
    await showAppAlert(_tr("toast.inputReqBody", "재생할 영상 파일이나 유튜브 주소를 입력해 주세요."), { title: _tr("toast.inputReqTitle", "입력 확인") });
    return;
  }
  let skipModelReadyCheck = Boolean(opts.skipModelReadyCheck || opts.preferTargetSubtitle);
  const translatorBackendVal = el("playerTranslatorBackend").value;
  if (!skipModelReadyCheck && translatorBackendVal === "llm_local" && !state.modelsData && typeof refreshModelsState === "function") {
    try {
      await refreshModelsState();
    } catch {
      // 초기 모델 목록 조회 실패 시 아래 가드에서 처리
    }
  }
  if (!skipModelReadyCheck && translatorBackendVal === "llm_local") {
    const selectedModel = state.modelsData?.models?.find((m) => m.model_id === state.localLlmModel);
    if (selectedModel && selectedModel.installed === false && !isYouTubeUrl(videoPath)) {
      try {
        const probeRes = await fetch(
          `/api/player/subtitle-sources?video_path=${encodeURIComponent(videoPath)}`
        );
        if (probeRes.ok) {
          const probeData = await probeRes.json();
          if (
            (Array.isArray(probeData?.sidecars) && probeData.sidecars.length > 0) ||
            Boolean(probeData?.previous_source)
          ) {
            skipModelReadyCheck = true;
          }
        }
      } catch {
        // 자막 소스 프로브 실패 시 기존 모델 설치 확인 흐름 유지
      }
    }
  }
  if (!skipModelReadyCheck && !localTranslationModelReady(translatorBackendVal)) {
    if (!isYouTubeUrl(videoPath) && state.liveVideoPath === videoPath) {
      state.liveModelBlockedPath = videoPath;
      requestLivePlayback(el("liveVideo"));
    }
    return;
  }
  state.liveModelBlockedPath = "";
  livePlaybackFeedback?.clearLoadFailure();
  if (forceHardsubOcr && systemFfmpegAvailable === false) {
    state.liveStarting = true;
    syncPlayerWorkAction();
    try {
      if (!(await checkFfmpegFor(_tr("toast.ffmpegActionHardsub", "하드섭 자막 추출")))) return;
    } finally {
      state.liveStarting = false;
      syncPlayerWorkAction();
    }
  }

  let mediaMeta = opts.mediaMeta || null;
  if (isYouTubeUrl(videoPath) && !mediaMeta) {
    state.liveStarting = true;
    syncPlayerWorkAction();
    setLiveStatusBadge("loading");
    el("liveStatusMessage").textContent = _tr("toast.ytAnalyzingShort", "유튜브 영상 정보 및 실시간 스트림 분석 중...");
    try {
      mediaMeta = await resolveYouTubeMetadata(videoPath);
      videoPath = mediaMeta.webpage_url || videoPath;
      el("playerVideoPath").value = videoPath;
      recordRecentTitle(videoPath, mediaMeta.title);
    } catch (err) {
      state.liveStarting = false;
      syncPlayerWorkAction();
      setLiveStatusBadge("failed");
      el("liveStatusMessage").textContent = err.message;
      livePlaybackFeedback?.showLoadFailure(
        _tr("toast.ytOpenErrSimple", "유튜브 영상을 열지 못했습니다. {msg}", { msg: err.message }),
        () => startLiveSession({ ...opts, videoPath })
      );
      return;
    }
    state.liveStarting = false;
    syncPlayerWorkAction();
  }

  if (
    !opts.youtubePlayback &&
    !ignoreSavedState &&
    state.liveCompleted &&
    !state.liveModelDirty &&
    state.liveSessionId &&
    forgottenCurrentMediaKey !== recentMediaKey(videoPath) &&
    state.liveVideoPath === videoPath
  ) {
    el("liveVideo").play().catch(() => {});
    return;
  }

  const prevSessionId = opts.sourceSessionId || state.liveSessionId || null;
  const useSavedState = !ignoreSavedState && Boolean(el("playerUseSavedState")?.checked ?? true);
  const allowAutoResumePos = !ignoreSavedState && useSavedState;
  const handoff = opts.youtubePlayback;
  const autoPlay = handoff?.playing !== false;
  let pendingResumeApplied = stagedHandoff;
  let stagedSessionId = null;

  state.liveStarting = true;
  try {
    if (opts.forceHardsubOcr) {
      showToast(
        _tr("toast.ocrStartTitle", "영상 하드섭 OCR 시작"),
        _tr("toast.ocrStartBody", "화면 자막을 30fps RapidOCR로 추출해 번역 및 같은 폴더에 한/영 .SMI·.TXT를 자동 생성합니다.")
      );
    }
    recordRecentVideo(videoPath);
    syncPlayerReprocessBtn();
    await stopLiveSession(true, { preserveBootUi: Boolean(state.liveBooting) });
    if (staleHandoff()) return false;
    if (!opts.preserveNativeDubAudio) {
      state.ytNativeDubActive = false;
    }
    if (forgottenCurrentMediaKey === recentMediaKey(videoPath)) forgottenCurrentMediaKey = "";
    const pathChanged = stagedHandoff && state.liveVideoPath === videoPath
      ? false : attachLiveVideo(videoPath, mediaMeta);
    rebuildLiveTranscript([]);
    state.liveIntervals = [];
    syncBufferModeSelection();

    const video = el("liveVideo");
    const explicitStartSec = Math.max(0, Number(handoff?.seconds ?? opts.initialStartSec ?? 0));
    const startPos =
      handoff || explicitStartSec > 0
        ? explicitStartSec
        : pathChanged
        ? 0
        : Number(video.currentTime || 0);

    const translator = el("playerTranslatorBackend").value;
    const translatorModel =
      translator === "llm_local"
        ? state.localLlmModel || null
        : translator === "openai_compat"
        ? el("playerLlmModel").value.trim()
        : null;

    state.liveDetectedLanguage = null;
    state.liveResolvedAsrPreset = "";
    state.liveResolvedAsrLabel = "";
    state.liveLangDetectDetail = "";
    state.liveTtsManualKoreanOverride = false;
    syncLiveAutoGlossaryState({});
    updateLiveSubtitleSourceBar({
      kind: sourceOverride || "",
      label:
        sourceOverride === "asr"
          ? _tr("live.srcPrepAsr", "AI 음성인식 준비 중...")
          : sourceOverride === "hardsub_ocr"
          ? _tr("live.srcPrepOcr", "화면 하드섭 OCR 추출 준비 중...")
          : sourceOverride === "custom_file" || sourceOverride === "sidecar"
          ? _tr("live.srcPrepFile", "자막 파일 로드 중 ({name})", {
              name: opts.customSubtitleName || _tr("live.srcExtSubDefault", "외부 자막"),
            })
          : sourceOverride === "embedded"
          ? _tr("live.srcPrepEmbedded", "영상 내장 자막 추출 중...")
          : sourceOverride === "restore_prev"
          ? _tr("live.srcPrepRestore", "직전 자막 소스 복원 중...")
          : _tr("live.srcChecking", "자막 소스 확인 중..."),
      restoredFromSave: false,
    });
    syncLiveTtsForSourceLang(el("playerSourceLang")?.value || "auto");
    const syncDubber = ensureTtsDubber();
    if (syncDubber && el("liveTtsEnabled")) {
      const keepNativeDub = Boolean(opts.preserveNativeDubAudio || (opts.preserveNativeDubAudio !== false && state.ytNativeDubActive));
      syncDubber.setEnabled(keepNativeDub ? false : Boolean(el("liveTtsEnabled").checked));
      syncTtsTickTimer();
    }
    updatePlayerSettingSummary();
    el("playerStartBtn").disabled = true;
    setLiveStatusBadge("loading");
    el("liveStatusMessage").textContent =
      sourceOverride === "custom_file" || sourceOverride === "sidecar"
        ? _tr("live.msgReplacingFile", "선택한 자막 파일({name})로 자막 대체 중...", {
            name: opts.customSubtitleName || _tr("live.srcExtSubDefault", "외부 자막"),
          })
        : sourceOverride === "restore_prev"
        ? _tr("live.msgRestoringPrev", "직전 자막 소스로 즉시 복원 중...")
        : rerunMode === "retranslate_only"
        ? _tr("live.msgRetranslatingOnly", "기존 원문·타임라인 유지 · 새 설정으로 번역만 다시 실행 중...")
        : ignoreSavedState
        ? _tr("live.msgFreshGpuStart", "저장 상태 무시 · 처음부터 GPU 실시간 자막 생성 시작 중...")
        : handoff
        ? _tr("live.msgPrepHandoff", "{time}부터 자막 준비 중…", { time: formatClock(startPos) })
        : _tr("live.msgPrepGpu", "저장 상태 확인 및 GPU 실시간 자막 준비 중...");

    // 전역 설정(playerPreferSubtitles 등)을 변경하지 않고 현재 세션 요청 페이로드에만 소스 오버라이드 반영
    const effPreferExisting =
      sourceOverride === "asr"
        ? false
        : sourceOverride === "hardsub_ocr" ||
          sourceOverride === "sidecar" ||
          sourceOverride === "custom_file" ||
          sourceOverride === "embedded"
        ? true
        : forceHardsubOcr || Boolean(el("playerPreferSubtitles")?.checked ?? false);
    const effPreferHardsub =
      sourceOverride === "asr" ||
      sourceOverride === "sidecar" ||
      sourceOverride === "custom_file" ||
      sourceOverride === "embedded"
        ? false
        : forceHardsubOcr || Boolean(el("playerPreferHardsubOcr")?.checked ?? false);
    const effHardsubBand =
      opts.hardsubBand || el("playerHardsubBand")?.value || "auto";
    setLiveWorkProgress({
      active: true,
      phase: "probe",
      percent: 1,
      chunkPercent: 6,
      message:
        rerunMode === "retranslate_only"
          ? _tr("live.progLoadOrigModel", "기존 원문 로드 및 번역 모델 준비 중...")
          : ignoreSavedState
          ? _tr("live.progClearAndProbe", "저장 상태 초기화 후 영상 오디오 트랙 확인 중...")
          : _tr("live.progInitCheck", "세션 초기화 및 저장된 작업 상태 확인 중..."),
      resetClock: !state.liveWorkStartedAt,
    });

    const effSessionSourceLang = opts.sourceLangOverride || el("playerSourceLang").value;
    const effSessionTargetLang =
      opts.targetLangOverride || resolvePlayerTargetLangForSource(effSessionSourceLang);
    const liveTtsPrefs = loadTtsPrefs();
    const res = await fetch("/api/player/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        video_path: videoPath,
        asr_backend: state.presets?.[el("playerAsrPreset").value]?.backend || "faster_whisper",
        asr_preset: el("playerAsrPreset").value,
        source_lang: effSessionSourceLang,
        target_lang: effSessionTargetLang,
        korean_target_lang: getEffectiveKoreanTargetLang(),
        translator_backend: translator,
        translator_model: translatorModel,
        llm_base_url: el("playerLlmBaseUrl").value.trim(),
        start_sec: startPos,
        ...(handoff ? { playback_handoff: true, first_chunk_sec: 8 } : {}),
        buffer_mode: "full",
        lookahead_sec: 0,
        use_saved_state: useSavedState,
        ignore_saved_state: ignoreSavedState,
        skip_saved_restore: skipSavedRestore,
        resume_state_key: opts.resumeStateKey || null,
        rerun_mode: rerunMode,
        source_session_id: prevSessionId,
        ignore_sidecar_subtitles: ignoreSidecarSubtitles,
        use_translation_cache: useTranslationCache,
        glossary: el("playerGlossary")?.value || "",
        auto_glossary: Boolean(el("playerAutoGlossary")?.checked ?? true),
        reflection_pass: Boolean(el("playerReflectionPass")?.checked ?? false),
        selective_reflection: Boolean(el("playerSelectiveReflection")?.checked ?? true),
        preferred_register: el("playerPreferredRegister")?.value || "auto",
        concise_dubbing: false,
        enable_adaptive_degradation: Boolean(liveTtsPrefs.adaptiveDegradation),
        enable_closed_loop_dubbing: Boolean(liveTtsPrefs.closedLoopDubbing),
        enable_isochronous_dubbing: Boolean(liveTtsPrefs.isochronousDubbing),
        prefer_existing_subtitles: effPreferExisting,
        prefer_target_subtitle: Boolean(opts.preferTargetSubtitle),
        allow_auto_captions: typeof opts.allowAutoCaptions === "boolean" ? opts.allowAutoCaptions : true,
        prefer_hardsub_ocr: effPreferHardsub,
        hardsub_band: effHardsubBand,
        custom_subtitle_path: opts.customSubtitlePath || null,
        custom_subtitle_name: opts.customSubtitleName || "",
        embedded_stream_index:
          opts.embeddedStreamIndex !== undefined && opts.embeddedStreamIndex !== null
            ? Number(opts.embeddedStreamIndex)
            : null,
        restore_previous_source: Boolean(opts.restorePreviousSource || sourceOverride === "restore_prev"),
        audio_mode:
          typeof opts.audioMode === "string"
            ? opts.audioMode
            : state.ytNativeDubActive
            ? `yt_dub:${state.ytNativeDubLang || resolveYoutubeTargetLangBase(state.liveMediaMeta)}`
            : "",
        enable_speaker_diarization: true,
        speaker_diarization_mode: "gender_fixed",
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || _tr("live.startSessionFail", "실시간 세션 시작 실패"));
    if (staleHandoff()) {
      if (data.session_id) void fetch(`/api/player/sessions/${data.session_id}/stop`, { method: "POST" }).catch(() => {});
      return false;
    }

    state.liveSessionId = data.session_id;
    if (stagedHandoff) stagedSessionId = data.session_id;
    state.liveModelDirty = false;
    _settingsModalDirty = false;
    _settingsModalLastReapplyScope = null;
    syncSettingsReapplyBar();
    state.liveExportSessionId = data.session_id;
    state.liveCompleted = data.status === "completed";
    if (!stagedHandoff && !state.liveHandoffPreload) ensureBgmPreserver()?.syncState();
    syncPlayerWorkAction();
    if (data.subtitle_source_label || data.subtitle_source_kind) {
      updateLiveSubtitleSourceBar({
        kind: data.subtitle_source_kind || "",
        label: data.subtitle_source_label || "",
        restoredFromSave: Boolean(data.restored_from_save),
      });
    }
    if (data.auto_glossary_text || data.auto_glossary_count) {
      syncLiveAutoGlossaryState(data);
    }
    if (
      data.restored_from_save &&
      typeof data.audio_mode === "string" &&
      data.audio_mode.startsWith("yt_dub") &&
      !state.ytNativeDubActive &&
      (el("playerYoutubeTrackPolicy")?.value || "auto") !== "ai"
    ) {
      const dubLang = data.audio_mode.includes(":")
        ? data.audio_mode.split(":")[1]
        : resolveYoutubeTargetLangBase(state.liveMediaMeta);
      const track = findYoutubeDubTrackByLang(state.liveMediaMeta, dubLang);
      if (track && state.liveVideoPath) {
        activateYoutubeNativeDubPlayback(state.liveVideoPath, state.liveMediaMeta, track, {
          skipPlay: Boolean(el("liveVideo")?.paused),
          audioSwapOnly: true,
          preserveSubtitleBar: true,
        });
      }
    }
    void refreshLivePreviousSourceButton();

    const applyResumeAtSec = (resumeSec, totalDur, autoPlayAfterSeek = false, forceShort = false) => {
      if (pendingResumeApplied) return false;
      if (handoff) {
        if (totalDur > 0) resumeSec = Math.min(resumeSec, Math.max(0, totalDur - 0.05));
      } else if (!((forceShort ? resumeSec > 0 : resumeSec > 3) && (totalDur <= 0 || resumeSec < totalDur - 2))) return false;
      pendingResumeApplied = true;
      const liveVideo = el("liveVideo");
      const applyResumeSeek = () => {
        if (!liveVideo || state.liveSessionId !== data.session_id) return;
        if (Math.abs((liveVideo.currentTime || 0) - resumeSec) >= (handoff ? 0.05 : 1.0)) {
          try {
            liveVideo.currentTime = resumeSec;
          } catch {
            // ignore
          }
        }
        syncPairedAudioNow(false, true);
        renderBufferMap();
        scrollLiveTranscriptToTime(resumeSec, {
          force: Boolean(el("liveAutoScroll")?.checked ?? true),
          instant: true,
        });
        if (autoPlayAfterSeek && !window.__snapYoutubeHome?.isActive?.()) {
          startFirstDubGatedPlayback({ video: liveVideo, sessionId: data.session_id });
        }
      };
      if (liveVideo.readyState >= 1) {
        applyResumeSeek();
      } else {
        liveVideo.addEventListener("loadedmetadata", applyResumeSeek, { once: true });
      }
      return true;
    };

    const appliedExplicitStart =
      !stagedHandoff &&
      (handoff || explicitStartSec > 0) &&
      applyResumeAtSec(
        explicitStartSec,
        Number(data.duration_sec || state.liveDurationSec || 0),
        autoPlay,
        true
      );
    const deferInitialPlay =
      stagedHandoff || appliedExplicitStart ||
      (allowAutoResumePos &&
        Boolean(data.restored_from_save) &&
        applyResumeAtSec(
          Number(data.position_sec || 0),
          Number(data.duration_sec || state.liveDurationSec || 0),
          true
        ));

    const es = new EventSource(`/api/player/sessions/${data.session_id}/stream`);
    state.liveEventSource = es;

    es.onmessage = (evt) => {
      if (state.liveEventSource !== es) return;
      const msg = JSON.parse(evt.data);

      updateSystemGpuMemory(msg.gpu_used_vram_mb, msg.gpu_total_vram_mb);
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
        if (msg.subtitle_source_label || msg.subtitle_source_kind) {
          updateLiveSubtitleSourceBar({
            kind: msg.subtitle_source_kind || "",
            label: msg.subtitle_source_label || "",
            restoredFromSave: Boolean(msg.restored_from_save),
          });
        }
        if (msg.resolved_asr_preset) {
          state.liveResolvedAsrPreset = String(msg.resolved_asr_preset);
          state.liveResolvedAsrLabel = String(msg.resolved_asr_label || "");
          state.liveLangDetectDetail = String(msg.detection_detail || "");
        }
        if (msg.detected_language && msg.detected_language !== "auto") {
          state.liveDetectedLanguage = msg.detected_language;
          syncLiveTtsForSourceLang(msg.detected_language, msg.effective_target_lang || null);
          updatePlayerSettingSummary();
        }
        if (msg.auto_glossary_text !== undefined || msg.auto_glossary_count !== undefined) {
          syncLiveAutoGlossaryState(msg);
        }
        if (Array.isArray(msg.segments) && msg.segments.length) {
          if (!state.liveFirstSubArrivedAtMs) state.liveFirstSubArrivedAtMs = performance.now();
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
          if (state.liveSegments.some((s) => !(s.speaker_gender || s.voice_id))) {
            ensureActiveSessionSpeakerAnalysis(true);
          }
          return;
        }
        if (state.liveSegments.some((s) => !(s.speaker_gender || s.voice_id))) {
          ensureActiveSessionSpeakerAnalysis(true);
        }
        if (msg.restored_from_save) {
          const kb =
            msg.saved_bytes > 0
              ? ` (${Math.max(1, Math.round(Number(msg.saved_bytes) / 1024))}KB)`
              : "";
          const covNote =
            msg.buffer_percent !== undefined && Number(msg.buffer_percent) > 0
              ? _tr("live.restoredPctSuffix", " · {pct}% 처리됨", { pct: Math.round(Number(msg.buffer_percent)) })
              : "";
          el("liveStatusMessage").textContent = _tr(
            "live.restoredProgressMsg",
            "저장된 진행 상태 복원{kb}{cov} — 미완료 구간 이어서 작업 중...",
            { kb, cov: covNote }
          );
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
        if (msg.subtitle_source_label || msg.subtitle_source_kind) {
          updateLiveSubtitleSourceBar({
            kind: msg.subtitle_source_kind || "",
            label: msg.subtitle_source_label || "",
            restoredFromSave: state.liveRestoredFromSave,
          });
        }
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
        if (msg.subtitle_source_label || msg.subtitle_source_kind) {
          updateLiveSubtitleSourceBar({
            kind: msg.subtitle_source_kind || "",
            label: msg.subtitle_source_label || "",
            restoredFromSave: state.liveRestoredFromSave,
          });
        }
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
            message: msg.message || _tr("live.spanReadyMsg", "구간 자막 확보 완료"),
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
        if (msg.preempted) state.liveActiveChunk = null;
        setLiveStatusBadge(msg.status || "seeking");
        el("liveStatusMessage").textContent = msg.already_covered
          ? _tr("live.seekCovered", "이미 자막 생성 완료된 구간으로 이동했습니다.")
          : _tr("live.seekNew", "스킵 구간 감지! 초기 2문장 우선 자막화로 전환합니다...");
        setBufferedAheadLabel(msg.buffered_ahead_sec || 0);
        if (!msg.already_covered) {
          setLiveWorkProgress({
            active: true,
            phase: "extract",
            percent: Number(msg.buffer_percent ?? 2),
            chunkPercent: 10,
            message: _tr("live.seekPreparing", "스킵 위치 오디오 추출 준비 중..."),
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
        if (!state.liveFirstSubArrivedAtMs) state.liveFirstSubArrivedAtMs = performance.now();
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
        if (liveTtsDubber?.isEnabled?.()) {
          liveTtsDubber.refreshPrefetch?.();
          liveTtsDubber.tick?.();
        }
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
          if (msg.resolved_asr_preset) {
            state.liveResolvedAsrPreset = String(msg.resolved_asr_preset);
            state.liveResolvedAsrLabel = String(msg.resolved_asr_label || "");
            state.liveLangDetectDetail = String(msg.detection_detail || "");
          }
          if (msg.subtitle_source_label || msg.subtitle_source_kind) {
            updateLiveSubtitleSourceBar({
              kind: msg.subtitle_source_kind || "asr",
              label: msg.subtitle_source_label || "",
              restoredFromSave: false,
            });
          }
          syncLiveTtsForSourceLang(detLang, msg.effective_target_lang || null);
          state.liveEffectiveTargetLang = String(
            msg.effective_target_lang || resolvePlayerTargetLangForSource(detLang) || "ko"
          )
            .split("-")[0]
            .trim()
            .toLowerCase();
          syncLiveHeaderTitle();
          void translateLiveMediaTitleAsync({ targetLang: state.liveEffectiveTargetLang });
          updatePlayerSettingSummary();
          const detLabel = _tr(`lang.${detLang}`, YOUTUBE_LANG_LABELS[detLang] || detLang.toUpperCase());
          if (el("liveStatusMessage")) {
            const effTgt = String(msg.effective_target_lang || resolvePlayerTargetLangForSource(detLang)).toLowerCase();
            const tgtLabel = _tr(`lang.${effTgt}`, YOUTUBE_LANG_LABELS[effTgt] || effTgt.toUpperCase());
            const tgtSuffix = detLang === "ko" && effTgt !== "ko"
              ? _tr("live.autoDetectTgtSuffix", " → {lang} 번역·더빙", { lang: tgtLabel })
              : "";
            const modelSuffix = msg.resolved_asr_label
              ? _tr("live.autoDetectModelSuffix", " → {label} 자동 선택", { label: msg.resolved_asr_label })
              : _tr("live.autoDetectSessionFixed", " — 세션 고정");
            const srcNote = msg.detection_detail ? ` (${msg.detection_detail})` : "";
            el("liveStatusMessage").textContent = _tr(
              "live.autoDetectDoneMsg",
              "원어 자동 인지 완료: {lang} ({code}){tgt}{model}{note}",
              { lang: detLabel, code: detLang, tgt: tgtSuffix, model: modelSuffix, note: srcNote }
            );
          }
        }
      } else if (msg.type === "auto_glossary_ready") {
        syncLiveAutoGlossaryState(msg);
      } else if (msg.type === "error") {
        setLiveStatusBadge("failed");
        el("liveStatusMessage").textContent = msg.message || _tr("live.sessionErrDefault", "세션 오류");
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
      if (state.liveEventSource !== es || !state.liveSessionId || state.liveCompleted) return;
      // EventSource 일시 재연결(CONNECTING) 중에는 세션을 즉시 중단하지 않음 (staged handoff 중 조기 취소 방지)
      const isConnecting = typeof EventSource !== "undefined" && es.readyState === EventSource.CONNECTING;
      if (isConnecting) return;
      stopLiveSession(false);
    };

    if (!state.liveCompleted) {
      state.liveHeartbeatTimer = setInterval(sendLiveHeartbeat, 1000);
    }
    if (!deferInitialPlay && autoPlay && !window.__snapYoutubeHome?.isActive?.()) {
      startFirstDubGatedPlayback({ video, sessionId: data.session_id });
    }
    return true;
  } catch (err) {
    if (stagedHandoff) {
      if (stagedSessionId && state.liveSessionId === stagedSessionId) await stopLiveSession(true);
      return false;
    }
    await showAppAlert(err.message, { title: _tr("toast.liveSubErrTitle", "실시간 자막 오류"), tone: "danger" });
    await stopLiveSession(false);
  } finally {
    if (!stagedHandoff || opts.loadToken === state.liveLoadToken) {
      state.liveStarting = false;
      syncPlayerWorkAction();
    }
  }
}

let _liveVolumeOsdTimer = null;

function showLiveVolumeOsd(percent, muted) {
  const osd = el("liveStageVolumeOsd");
  const txt = el("liveStageVolumeOsdText");
  if (!osd || !txt) return;
  const pct = Math.max(0, Math.min(100, Math.round(Number(percent || 0))));
  txt.textContent =
    muted || pct === 0
      ? _tr("player.volMutedOsd", "음소거 (0%)")
      : _tr("player.volLevelOsd", "음량 {pct}%", { pct });
  osd.classList.remove("hidden");
  clearTimeout(_liveVolumeOsdTimer);
  _liveVolumeOsdTimer = setTimeout(() => {
    osd.classList.add("hidden");
  }, 1100);
}

function syncMuteButtonUI() {
  const stageBtn = el("liveStageMuteBtn");
  const stageVol = el("liveStageVolume");
  const stageVolPct = el("liveStageVolumePct");
  const video = el("liveVideo");
  const muted =
    Boolean(video?.muted) ||
    Number(video?.volume ?? 1) === 0;
  const volPct = muted ? 0 : Math.round(Number(video?.volume ?? 1) * 100);
  const titleText = muted
    ? _tr("player.unmuteTitle", "음소거 해제 (단축키 M)")
    : _tr("player.muteTitle", "음소거 (단축키 M)");

  if (stageBtn) {
    stageBtn.classList.toggle("is-muted", muted);
    stageBtn.querySelector(".ico-vol-on")?.classList.toggle("hidden", muted);
    stageBtn.querySelector(".ico-vol-off")?.classList.toggle("hidden", !muted);
    stageBtn.title = titleText;
  }
  if (stageVol && document.activeElement !== stageVol) {
    stageVol.value = String(Math.max(0, Math.min(100, volPct)));
  }
  if (stageVolPct) {
    stageVolPct.textContent = `${Math.max(0, Math.min(100, volPct))}%`;
  }
  const masterRange = el("liveMasterVolumeRange");
  const masterVal = el("liveMasterVolumeVal");
  const clampedPct = Math.max(0, Math.min(100, volPct));
  if (masterRange) {
    if (document.activeElement !== masterRange) {
      masterRange.value = String(clampedPct);
    }
    masterRange.style.setProperty("--pct", `${clampedPct}%`);
  }
  if (masterVal) {
    masterVal.textContent = muted || clampedPct === 0 ? _tr("player.masterVolZeroMuted", "0% · 음소거") : `${clampedPct}%`;
  }
}

function applyLiveMasterVolumePct(rawPct, { showOsd = false } = {}) {
  const video = el("liveVideo");
  if (!video) return;
  const pct = Math.max(0, Math.min(100, Math.round(Number(rawPct) || 0)));
  video.volume = pct / 100;
  video.muted = pct === 0;
  savePlayerAudio(video.muted, video.volume);
  syncPairedAudioNow(!video.paused);
  syncMuteButtonUI();
  if (showOsd) {
    showLiveVolumeOsd(pct, video.muted);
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
    showToast(_tr("toast.pipTitle", "작은 창(PiP)"), _tr("toast.pipNeedVideo", "영상을 먼저 선택하면 작은 창으로 띄울 수 있습니다."));
    return;
  }
  try {
    if (document.pictureInPictureElement === video) {
      window.__substreamPipGuard?.markExiting?.();
      await document.exitPictureInPicture();
    } else {
      await video.requestPictureInPicture();
    }
  } catch {
    showToast(_tr("toast.pipFailTitle", "작은 창(PiP) 전환 실패"), _tr("toast.pipUnsupported", "브라우저가 현재 영상에서 PiP를 지원하지 않습니다."), true);
  }
}

function bindVideoContextMenu(video) {
  const menu = el("liveVideoContextMenu");
  const viewport = el("liveStageViewport");
  if (!viewport || typeof menu?.showPopover !== "function") return;

  const pip = el("livePipMenuBtn");
  const copyLink = el("liveCopyTimestampMenuBtn");
  const copySubtitle = el("liveCopySubtitleMenuBtn");
  const replay = el("liveReplaySubtitleMenuBtn");
  let context = null;

  function openMenu(x, y) {
    menu.hidePopover();
    const path = state.liveVideoPath;
    const seconds = Number(video.currentTime || 0);
    const segment = findActiveSegmentInList(_orderedLiveSegments(), Math.max(0, seconds - (state.liveSubtitleOffsetSec || 0)));
    const source = String(segment?.source_text || "").trim();
    const translated = String(segment?.translated_text || "").trim();
    const mode = liveOverlayCtrl.getDisplayMode();
    const text = mode === "both" && source && translated && source !== translated
      ? `${translated}\n${source}`
      : mode === "source" ? source || translated : translated || source;
    context = { path, seconds, segment, text };
    pip.hidden = !document.pictureInPictureEnabled || typeof video.requestPictureInPicture !== "function";
    el("livePipMenuLabel").textContent = document.pictureInPictureElement === video
      ? _tr("hud.videoActions.closePip", "작은 창 닫기")
      : _tr("hud.videoActions.pip", "작은 창으로 보기 (PiP)");
    copyLink.hidden = !isYouTubeUrl(path);
    copySubtitle.hidden = !text;
    replay.hidden = !text;
    const first = menu.querySelector("button:not([hidden])");
    if (!first) return false;

    menu.showPopover();
    menu.style.left = `${Math.max(8, Math.min(x, window.innerWidth - menu.offsetWidth - 8))}px`;
    menu.style.top = `${Math.max(8, Math.min(y, window.innerHeight - menu.offsetHeight - 8))}px`;
    first.focus();
    return true;
  }

  viewport.addEventListener("contextmenu", (event) => {
    if (!video.getAttribute("src") || !event.target.closest?.("#liveVideo, #liveSubtitleOverlay")) return;
    if (openMenu(event.clientX, event.clientY)) event.preventDefault();
  });
  video.addEventListener("keydown", (event) => {
    if (event.key !== "ContextMenu" && !(event.shiftKey && event.key === "F10")) return;
    if (!video.getAttribute("src")) return;
    const rect = video.getBoundingClientRect();
    if (openMenu(rect.left + 12, rect.bottom - 32)) {
      event.preventDefault();
      event.stopPropagation();
    }
  });
  video.addEventListener("emptied", () => menu.hidePopover());

  for (const [button, run] of [
    [pip, () => toggleLivePip()],
    [copyLink, ({ path, seconds }) => copyTextToClipboard(buildShareableMediaLink(path, { includeTimestamp: true, currentTimeSec: seconds }))],
    [copySubtitle, ({ text }) => copyTextToClipboard(text)],
    [replay, ({ segment }) => replayCurrentSegment(segment)],
  ]) {
    button.addEventListener("click", async (event) => {
      event.stopPropagation();
      const selected = context;
      menu.hidePopover();
      if (!selected || selected.path !== state.liveVideoPath) return;
      const copied = await run(selected);
      if (typeof copied === "boolean") {
        showToast(copied ? _tr("copy.doneStatus", "복사됨") : _tr("copy.failStatus", "클립보드에 복사하지 못했습니다."), "", !copied);
      }
    });
  }
}

function bindLivePlaybackFeedback(video) {
  const notice = el("livePlaybackNotice");
  const text = el("livePlaybackNoticeText");
  const retry = el("livePlaybackRetryBtn");
  if (!notice || !text || !retry) return null;

  let pendingTimer = null;
  let retryTimer = null;
  let lastTime = video.currentTime;
  let waitingForDub = false;
  let playAttempt = 0;
  let reloadAction = null;

  function show(message = "", action = "") {
    if (text.textContent !== message) text.textContent = message;
    notice.classList.toggle("hidden", !message);
    retry.classList.toggle("hidden", !action);
    if (action) retry.textContent = action;
  }

  function clearWatch() {
    clearTimeout(pendingTimer);
    clearTimeout(retryTimer);
    pendingTimer = retryTimer = null;
  }

  function watchProgress() {
    if (reloadAction || pendingTimer !== null || retryTimer !== null || video.paused || video.ended) return;
    pendingTimer = setTimeout(() => {
      if (!video.paused && !video.ended && !waitingForDub) show(_tr("player.noticeStarting", "재생을 시작하는 중…"));
    }, 850);
    retryTimer = setTimeout(() => {
      if (!video.paused && !video.ended && !waitingForDub) {
        show(_tr("player.noticeDelayed", "재생이 지연되고 있어요."), _tr("player.retryBtn", "다시 재생"));
      }
    }, 4200);
  }

  function request() {
    const attempt = ++playAttempt;
    video.play().catch((error) => {
      if (attempt === playAttempt && !reloadAction && error?.name !== "AbortError" && video.getAttribute("src")) {
        clearWatch();
        show(_tr("player.noticeStartFail", "재생을 시작하지 못했어요."), _tr("player.retryBtn", "다시 재생"));
      }
    });
    watchProgress();
  }

  function setGate(active) {
    waitingForDub = active;
    if (reloadAction) return;
    clearWatch();
    show(
      active ? _tr("player.noticePreparingDub", "한국어 음성을 준비하는 중…") : "",
      active ? _tr("player.playNowBtn", "지금 재생") : ""
    );
    if (!active) watchProgress();
  }

  function showLoadFailure(message, action) {
    clearWatch();
    reloadAction = action;
    show(message, _tr("edit.retrySaveBtn", "다시 시도"));
  }

  function clearLoadFailure() {
    if (!reloadAction) return;
    reloadAction = null;
    show();
  }

  retry.addEventListener("click", () => {
    if (reloadAction) {
      const action = reloadAction;
      clearLoadFailure();
      void action();
      return;
    }
    cancelFirstDubPlaybackGate();
    if (!video.paused) video.pause();
    clearWatch();
    show();
    request();
  });
  ["pointerdown", "click", "dblclick"].forEach((eventName) => {
    notice.addEventListener(eventName, (event) => event.stopPropagation());
  });
  ["play", "playing", "waiting", "stalled", "seeked"].forEach((eventName) => {
    video.addEventListener(eventName, watchProgress);
  });
  video.addEventListener("timeupdate", () => {
    if (video.seeking || video.currentTime === lastTime) return;
    lastTime = video.currentTime;
    clearWatch();
    if (!waitingForDub && !reloadAction) show();
    watchProgress();
  });
  ["pause", "ended", "emptied"].forEach((eventName) => {
    video.addEventListener(eventName, () => {
      if (eventName === "pause" && !video.paused) return;
      if (eventName === "emptied") {
        waitingForDub = false;
        clearLoadFailure();
      }
      clearWatch();
      if (!waitingForDub && !reloadAction) show();
    });
  });
  return { video, request, setGate, showLoadFailure, clearLoadFailure };
}

/**
 * 데스크톱(PyWebView) 모드에서 일정 임계 거리(px) 이상 마우스 드래그 시 창 이동을 시작합니다.
 */
function bindDesktopWindowDrag(
  surfaceEl,
  {
    thresholdPx = 5,
    shouldIgnoreTarget = null,
    onDragTriggered = null,
    onDragResult = null,
  } = {}
) {
  if (!surfaceEl || typeof surfaceEl.addEventListener !== "function") {
    return { cancel() {} };
  }
  let pending = null;
  const cancel = () => {
    if (!pending) return;
    document.removeEventListener("mousemove", pending.onMove, true);
    document.removeEventListener("mouseup", cancel, true);
    window.removeEventListener?.("blur", cancel);
    pending = null;
  };

  surfaceEl.addEventListener("mousedown", (e) => {
    if (!e || e.button !== 0 || e.detail >= 2) {
      cancel();
      return;
    }
    if (typeof window.pywebview?.api?.start_drag !== "function") return;
    if (typeof shouldIgnoreTarget === "function" && shouldIgnoreTarget(e.target, e)) return;
    cancel();
    const startX = Number(e.clientX || 0);
    const startY = Number(e.clientY || 0);
    const onMove = (moveEvt) => {
      if (typeof moveEvt?.buttons === "number" && (moveEvt.buttons & 1) === 0) {
        cancel();
        return;
      }
      const dx = Number(moveEvt?.clientX || 0) - startX;
      const dy = Number(moveEvt?.clientY || 0) - startY;
      if (Math.hypot(dx, dy) >= thresholdPx) {
        cancel();
        onDragTriggered?.();
        Promise.resolve(window.pywebview?.api?.start_drag?.())
          .then((res) => {
            onDragResult?.(res);
          })
          .catch(() => {})
          .finally(() => {
            if (state._stageWindowDragSuppressUntil === Infinity) {
              state._stageWindowDragSuppressUntil = performance.now() + 450;
            }
            surfaceEl.classList?.remove?.("is-window-dragging");
          });
      }
    };
    pending = { onMove };
    document.addEventListener("mousemove", onMove, true);
    document.addEventListener("mouseup", cancel, true);
    window.addEventListener?.("blur", cancel, { once: true });
  });

  return { cancel };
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
  const seekTooltipThumb = el("liveHudSeekTooltipThumb");
  const seekTooltipTime = el("liveHudSeekTooltipTime");
  const seekTooltipSource = el("liveHudSeekTooltipSource");
  const seekTooltipChapter = el("liveHudSeekTooltipChapter");
  const seekChapterHover = el("liveHudSeekChapterHover");
  const fullscreenTranscriptInteraction = (target) => target.closest?.(
    "#fullscreenTranscriptDock, #fullscreenTranscriptResizeHandle, #dictPopover, #correctionHoverPopover, #lexiconModal",
  );
  const captionGroup = el("liveHudCaptionGroup");
  const captionBtn = el("liveHudCaptionBtn");
  const captionModeBtn = el("liveHudCaptionModeBtn");
  const captionPopover = el("liveHudCaptionPopover");
  const ttsGroup = el("liveHudTtsGroup");
  const ttsHudBtn = el("liveHudTtsBtn");
  const ttsHudLabel = el("liveHudTtsLabel");
  const ttsHudMenuBtn = el("liveHudTtsMenuBtn");
  const ttsPopover = el("liveHudTtsPopover");
  const qualitySelect = el("liveQualitySelect");
  const speedBtn = el("liveHudSpeedBtn");
  const speedPopover = el("liveHudSpeedPopover");
  const speedSlider = el("liveHudSpeedSlider");
  const speedReadout = el("liveHudSpeedReadout");
  const speedResetBtn = el("liveHudSpeedResetBtn");
  const speedDownBtn = el("liveHudSpeedDownBtn");
  const speedUpBtn = el("liveHudSpeedUpBtn");
  const burstEl = el("liveStagePlayBurst");
  if (!video || !stage || !hud) return;
  livePlaybackFeedback = bindLivePlaybackFeedback(video);

  let hudIdleTimer = null;
  let burstTimer = null;
  let isHoveringHud = false;
  let scrubbing = false;
  let scrubRatio = 0;
  let clickPlayTimer = null;
  let preStageClickPlaying = false;
  let lastStageDownAt = 0;

  const settleProcessingBar = () => {
    if (!scrubbing && !hud.matches(":hover")) {
      el("liveWorkProgressWrap")?.classList.remove("is-collapse-deferred");
    }
  };
  hud.addEventListener("pointerleave", settleProcessingBar);

  const getTotalDuration = () => getLiveSeekDuration(video);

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

  const togglePlayPauseWithBurst = ({ wakeControlBar = true } = {}) => {
    if (!video.getAttribute("src")) return;
    if (wakeControlBar !== false) {
      wakeHud();
    }
    if (video.paused || video.ended) {
      requestLivePlayback(video);
      triggerPlayBurst(true);
    } else {
      window.__substreamPipGuard?.cancelGuard?.();
      video.pause();
      triggerPlayBurst(false);
    }
  };

  const syncPlayBtn = () => {
    if (!playBtn) return;
    const playing = !video.paused && !video.ended;
    playBtn.querySelector(".ico-play")?.classList.toggle("hidden", playing);
    playBtn.querySelector(".ico-pause")?.classList.toggle("hidden", !playing);
    playBtn.title = playing
      ? _tr("hud.play.pauseTitle", "일시정지 (Space, K)")
      : _tr("hud.play.playTitle", "재생 (Space, K)");
  };

  let bufferedKey = "";
  const syncSeekAndTime = () => {
    const dur = getTotalDuration();
    renderChapterTicks(dur);
    const cur = scrubbing
      ? scrubRatio * dur
      : Math.max(0, Number(video.currentTime || 0));
    const pct = dur > 0 ? Math.max(0, Math.min(100, (cur / dur) * 100)) : 0;

    if (seekFill) seekFill.style.width = `${pct.toFixed(2)}%`;
    if (seekThumb) seekThumb.style.left = `${pct.toFixed(2)}%`;
    if (seekBar) {
      seekBar.setAttribute("aria-valuenow", String(Math.round(pct)));
      seekBar.classList.toggle("has-duration", dur > 0);
      const text = dur > 0 ? `${formatClock(cur)} / ${formatClock(dur)} · ${subtitleStatusAt(cur, dur)}` : "";
      if (text && seekBar.getAttribute("aria-valuetext") !== text) seekBar.setAttribute("aria-valuetext", text);
      if (!text) seekBar.removeAttribute("aria-valuetext");
    }
    if (timeEl) {
      const fullClock = `${formatClock(cur)} / ${formatClock(dur)}`;
      const curSpan = timeEl.querySelector?.(".cp-time-cur");
      const totSpan = timeEl.querySelector?.(".cp-time-total");
      if (curSpan && totSpan) {
        curSpan.textContent = formatClock(cur);
        totSpan.textContent = ` / ${formatClock(dur)}`;
        timeEl.title = fullClock;
      } else {
        timeEl.textContent = fullClock;
      }
    }

    if (seekBuffered) {
      const ranges = video.buffered;
      const spans = [];
      for (let index = 0; dur > 0 && index < (ranges?.length ?? 0); index += 1) {
        const span = timelineSpan(ranges.start(index), ranges.end(index), dur);
        if (span) spans.push(span);
      }
      const key = spans.map(({ left, width }) => `${left}:${width}`).join("|");
      if (key !== bufferedKey) {
        bufferedKey = key;
        seekBuffered.replaceChildren(...spans.map((bounds) => {
          const node = document.createElement("span");
          Object.assign(node.style, bounds);
          return node;
        }));
      }
    }
  };

  const clampPlaybackRate = (rawRate) => {
    const num = Number(rawRate);
    if (!Number.isFinite(num)) return 1.0;
    const clamped = Math.max(0.25, Math.min(2.0, num));
    return Number((Math.round(clamped * 20) / 20).toFixed(2));
  };

  const formatPlaybackPill = (rate) => {
    const r = clampPlaybackRate(rate);
    return Number.isInteger(r) ? `${r}.0x` : `${Number(r.toFixed(2))}x`;
  };

  const syncExtraControls = () => {
    const overlayChk = el("liveOverlayEnabled");
    const enabled = Boolean(overlayChk?.checked);
    const curMode = typeof liveOverlayCtrl?.getDisplayMode === "function" ? liveOverlayCtrl.getDisplayMode() : "translated";
    const modeShortMap = {
      translated: _tr("hud.caption.modeTranslatedShort", "번역"),
      source: _tr("hud.caption.modeSourceShort", "원문"),
      both: _tr("hud.caption.modeBothShort", "원+번"),
    };
    const activeModeText = modeShortMap[curMode] || _tr("hud.caption.modeTranslatedShort", "번역");
    if (captionBtn && overlayChk) {
      const modeSpan = captionBtn.querySelector?.(".cp-cc-mode");
      if (modeSpan) {
        modeSpan.textContent = enabled ? ` · ${activeModeText}` : _tr("hud.caption.offShort", " 끔");
      } else {
        captionBtn.textContent = enabled ? `CC · ${activeModeText}` : `CC${_tr("hud.caption.offShort", " 끔")}`;
      }
      captionBtn.classList.toggle("is-active", enabled);
      captionBtn.setAttribute("aria-pressed", String(enabled));
      captionBtn.title = enabled
        ? _tr("hud.caption.btnTitleOn", "영상 자막 끄기 (단축키 C · 우클릭 시 모드 전환 B · 현재: {mode})", {
            mode: activeModeText,
          })
        : _tr("hud.caption.btnTitleOff", "영상 자막 켜기 (단축키 C · 우클릭 시 켜고 모드 전환 B)");
    }
    if (captionModeBtn) {
      captionModeBtn.classList.toggle("is-active", enabled);
      captionModeBtn.setAttribute("aria-expanded", String(Boolean(captionPopover && !captionPopover.classList.contains("hidden"))));
    }
    const ttsChkEl = el("liveTtsEnabled");
    const ttsOn = Boolean(ttsChkEl?.checked);
    const ytDubOn = Boolean(state.ytNativeDubActive);
    const dubActive = Boolean(ytDubOn || ttsOn);
    if (ttsHudBtn) {
      ttsHudBtn.classList.toggle("is-active", dubActive);
      ttsHudBtn.classList.toggle("is-native-dub", ytDubOn);
      ttsHudBtn.setAttribute("aria-pressed", String(dubActive));
      ttsHudBtn.setAttribute("aria-label", _tr("hud.tts.btnLabel", "한국어 더빙"));
      let voiceTag = "";
      if (ttsOn && !ytDubOn) {
        const engVal = normalizeTtsEngineChoice(el("liveTtsEngine")?.value || "supertonic");
        const vSel = el("liveTtsVoice");
        const vVal = String(vSel?.value || "auto");
        if (engVal === "qwen3_clone") {
          voiceTag = _tr("summary.ttsClone", "클론");
        } else if (vVal === "auto") {
          voiceTag = _tr("lang.autoWord", "자동");
        } else {
          const rawTxt = vSel?.selectedOptions?.[0]?.textContent?.split("(")[0]?.trim() || vVal;
          voiceTag = rawTxt.replace(/^(남성|여성|Male|Female)\s*/i, "") || vVal;
        }
      }
      if (ttsHudLabel) {
        syncMinimalHudAndDevDiagnostics();
      }
      ttsHudBtn.title = ytDubOn
        ? _tr(
            "hud.tts.nativeDubBtnTitle",
            "유튜브 공식 더빙({lang}) 끄기 (우클릭·▾: 원어·AI 더빙 전환)",
            { lang: state.ytNativeDubLabel || state.ytNativeDubLang || "" }
          )
        : ttsOn
        ? _tr(
            "hud.tts.btnTitleOn",
            "실시간 한국어 AI 더빙 끄기 (우클릭·▾: 성우·엔진·음량 믹서 설정 · 현재: {voice})",
            { voice: voiceTag }
          )
        : _tr("hud.tts.btnTitleOff", "실시간 한국어 AI 더빙 켜기 (우클릭·▾: 성우·엔진·음량 믹서 설정)");
    }
    if (ttsHudMenuBtn) {
      ttsHudMenuBtn.classList.toggle("is-active", dubActive);
      ttsHudMenuBtn.setAttribute("aria-expanded", String(Boolean(ttsPopover && !ttsPopover.classList.contains("hidden"))));
    }
    const curRate = clampPlaybackRate(video.playbackRate || 1);
    if (speedBtn) {
      speedBtn.textContent = formatPlaybackPill(curRate);
      speedBtn.classList.toggle("is-active", Math.abs(curRate - 1) > 0.01);
      speedBtn.setAttribute("aria-expanded", String(Boolean(speedPopover && !speedPopover.classList.contains("hidden"))));
    }
    if (speedReadout) {
      speedReadout.textContent = `${curRate.toFixed(2)}x`;
    }
    if (speedSlider && Number(speedSlider.value) !== curRate) {
      speedSlider.value = curRate.toFixed(2);
    }
    if (speedResetBtn) {
      speedResetBtn.disabled = Math.abs(curRate - 1) <= 0.01;
    }
    if (speedPopover) {
      speedPopover.querySelectorAll(".cp-speed-preset-btn").forEach((btn) => {
        const presetRate = Number(btn.dataset.speedRate || 1);
        const matched = Math.abs(presetRate - curRate) <= 0.02;
        btn.classList.toggle("is-active", matched);
        btn.setAttribute("aria-pressed", String(matched));
      });
    }
  };
  window.__snapplayerSyncHudControls = syncExtraControls;

  const applyPlaybackRate = (nextRate, { showHudNotice = false, wakeControlBar = true } = {}) => {
    const snapped = clampPlaybackRate(nextRate);
    try {
      video.playbackRate = snapped;
    } catch {
      // ignore unsupported element
    }
    syncExtraControls();
    if (showHudNotice) {
      liveOverlayCtrl.showHud(_tr("player.playbackRateHud", "재생 배속 {rate}x", { rate: snapped.toFixed(2) }));
    }
    if (wakeControlBar !== false) {
      wakeHud();
    }
    return snapped;
  };

  const isMixerPopoverOpen = () => {
    const pop = el("liveTtsMixerPopover");
    return Boolean(pop && !pop.classList.contains("hidden"));
  };

  const isCaptionPopoverOpen = () => Boolean(captionPopover && !captionPopover.classList.contains("hidden"));
  const isTtsPopoverOpen = () => Boolean(ttsPopover && !ttsPopover.classList.contains("hidden"));
  const isSpeedPopoverOpen = () => Boolean(speedPopover && !speedPopover.classList.contains("hidden"));
  const isChapterMenuOpen = () => {
    const menu = el("liveChapterMenu");
    return Boolean(menu && !menu.classList.contains("hidden"));
  };
  const isWorkDetailOpen = () => Boolean(el("liveWorkProgressWrap")?.classList.contains("is-detail-open"));

  const isAnyHudPopoverOpen = () =>
    isMixerPopoverOpen() ||
    isCaptionPopoverOpen() ||
    isTtsPopoverOpen() ||
    isSpeedPopoverOpen() ||
    isChapterMenuOpen() ||
    isWorkDetailOpen() ||
    Boolean(el("channelProfileMenu")?.matches?.(":popover-open")) ||
    Boolean(el("liveSegRepeatSelect") && document.activeElement === el("liveSegRepeatSelect")) ||
    Boolean(qualitySelect && document.activeElement === qualitySelect);

  const HUD_BOTTOM_HOTZONE_PX = 152;
  const isFullscreenStage = () =>
    Boolean(
      document.fullscreenElement === stage ||
        document.webkitFullscreenElement === stage ||
        stage.classList.contains("is-pseudo-fullscreen") ||
        stage.classList.contains("is-stage-fullscreen")
    );

  const closeCaptionPopover = () => {
    if (!captionPopover || captionPopover.classList.contains("hidden")) return;
    captionPopover.classList.add("hidden");
    captionModeBtn?.setAttribute("aria-expanded", "false");
    scheduleHudHide();
  };

  const closeTtsPopover = () => {
    if (!ttsPopover || ttsPopover.classList.contains("hidden")) return;
    ttsPopover.classList.add("hidden");
    ttsHudMenuBtn?.setAttribute("aria-expanded", "false");
    scheduleHudHide();
  };

  const closeSpeedPopover = () => {
    if (!speedPopover || speedPopover.classList.contains("hidden")) return;
    speedPopover.classList.add("hidden");
    speedBtn?.setAttribute("aria-expanded", "false");
    scheduleHudHide();
  };

  const closeWorkDetailPopover = () => {
    const wrapEl = el("liveWorkProgressWrap");
    if (!wrapEl || !wrapEl.classList.contains("is-detail-open")) return;
    wrapEl.classList.remove("is-detail-open");
    el("liveStatusPill")?.setAttribute("aria-expanded", "false");
    scheduleHudHide();
  };

  const isFullscreenTranscriptShown = () =>
    Boolean(
      isFullscreenStage() &&
        (stage.classList.contains("is-fs-transcript-visible") || stage.classList.contains("is-resizing-fs-transcript"))
    );

  let lastKeyboardFocusNavAt = 0;
  const isHudKeyboardFocused = () => {
    const active = document.activeElement;
    if (!active || !hud?.contains?.(active)) return false;
    try {
      if (typeof active.matches === "function" && active.matches(":focus-visible")) {
        return true;
      }
    } catch {
      // 가상 DOM 등 :focus-visible 미지원 환경 폴백
    }
    return performance.now() - lastKeyboardFocusNavAt < 8000;
  };

  const scheduleHudHide = (delayMs = 2200) => {
    clearTimeout(hudIdleTimer);
    if (!isFullscreenStage()) {
      stage.classList.remove("is-hud-hidden");
      return;
    }
    if (isFullscreenTranscriptShown()) {
      isHoveringHud = false;
      stage.classList.add("is-hud-hidden");
      return;
    }
    if (
      video.paused ||
      video.ended ||
      isHoveringHud ||
      document.activeElement?.id === "fullscreenTranscriptToggleBtn" ||
      isHudKeyboardFocused() ||
      scrubbing ||
      isAnyHudPopoverOpen() ||
      stage.classList.contains("is-empty")
    ) {
      stage.classList.remove("is-hud-hidden");
      return;
    }
    hudIdleTimer = setTimeout(() => {
      if (
        isFullscreenStage() &&
        !isFullscreenTranscriptShown() &&
        !video.paused &&
        !video.ended &&
        !isHoveringHud &&
        !scrubbing &&
        !isAnyHudPopoverOpen() &&
        document.activeElement?.id !== "fullscreenTranscriptToggleBtn" &&
        !isHudKeyboardFocused()
      ) {
        stage.classList.add("is-hud-hidden");
      }
    }, delayMs);
  };

  const wakeHud = () => {
    if (isFullscreenStage()) {
      window.__hideFullscreenTranscriptImmediate?.();
    }
    stage.classList.remove("is-hud-hidden");
    scheduleHudHide();
  };

  window.__hideCustomPlayerHudImmediate = () => {
    clearTimeout(hudIdleTimer);
    isHoveringHud = false;
    window.__closeHudPopovers?.();
    closeChapterMenu();
    if (isFullscreenStage()) {
      stage.classList.add("is-hud-hidden");
    }
  };

  const repositionOpenHudPopovers = () => {
    if (isCaptionPopoverOpen()) {
      positionAnchoredHudPopover(captionPopover, captionModeBtn || captionBtn || captionGroup);
    }
    if (isTtsPopoverOpen()) {
      positionAnchoredHudPopover(ttsPopover, ttsHudMenuBtn || ttsHudBtn || ttsGroup);
    }
    if (isSpeedPopoverOpen()) {
      positionAnchoredHudPopover(speedPopover, speedBtn);
    }
    if (isWorkDetailOpen()) {
      positionAnchoredHudPopover(el("liveWorkDetailPopover"), el("liveStatusPill"), { align: "left" });
    }
    if (isChapterMenuOpen()) {
      positionChapterMenu();
    }
  };

  let suppressFsEntryHudUntil = 0;
  let fsEntryMouseOrigin = null;

  window.__noteKeyboardFullscreenToggle = () => {
    suppressFsEntryHudUntil = performance.now() + 900;
    fsEntryMouseOrigin = null;
  };
  window.__wakeCustomPlayerHud = wakeHud;
  window.__scheduleCustomHudHide = scheduleHudHide;
  window.__repositionOpenHudPopovers = repositionOpenHudPopovers;
  window.__applyLivePlaybackRate = (nextRate, opts) => applyPlaybackRate(nextRate, opts);
  window.__closeHudPopovers = () => {
    closeCaptionPopover();
    closeTtsPopover();
    closeSpeedPopover();
    closeWorkDetailPopover();
  };
  window.__syncHudModeForFullscreen = () => {
    if (!isFullscreenStage()) {
      clearTimeout(hudIdleTimer);
      suppressFsEntryHudUntil = 0;
      fsEntryMouseOrigin = null;
      stage.classList.remove("is-hud-hidden");
    } else if (
      performance.now() < suppressFsEntryHudUntil &&
      !video.paused &&
      !video.ended &&
      !isHoveringHud &&
      !isAnyHudPopoverOpen() &&
      !stage.classList.contains("is-empty")
    ) {
      clearTimeout(hudIdleTimer);
      stage.classList.add("is-hud-hidden");
    } else {
      scheduleHudHide(1600);
    }
    repositionOpenHudPopovers();
  };
  window.addEventListener("resize", repositionOpenHudPopovers);
  const fullscreenPanelToggle = el("fullscreenTranscriptToggleBtn");
  fullscreenPanelToggle?.addEventListener("focus", wakeHud);
  fullscreenPanelToggle?.addEventListener("blur", () => requestAnimationFrame(scheduleHudHide));
  window.__toggleLivePlayWithBurst = togglePlayPauseWithBurst;
  window.__syncCustomHudControls = () => {
    syncPlayBtn();
    syncSeekAndTime();
    syncExtraControls();
  };

  el("liveStatusPill")?.addEventListener("click", (e) => {
    e.stopPropagation();
    const wrapEl = el("liveWorkProgressWrap");
    if (!wrapEl) return;
    const nextOpen = !wrapEl.classList.contains("is-detail-open");
    if (nextOpen) {
      closeChapterMenu();
      closeCaptionPopover();
      closeTtsPopover();
      closeSpeedPopover();
    }
    wrapEl.classList.toggle("is-detail-open", nextOpen);
    e.currentTarget.setAttribute("aria-expanded", String(nextOpen));
    if (nextOpen) {
      positionAnchoredHudPopover(el("liveWorkDetailPopover"), e.currentTarget, { align: "left" });
    }
    wakeHud();
  });
  el("liveWorkProgressWrap")?.addEventListener("mouseenter", () => {
    positionAnchoredHudPopover(el("liveWorkDetailPopover"), el("liveStatusPill"), { align: "left" });
  });
  document.addEventListener("click", (e) => {
    if (el("liveWorkProgressWrap")?.contains?.(e.target)) return;
    closeWorkDetailPopover();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeChapterMenu();
      closeWorkDetailPopover();
    }
  });

  hud.addEventListener("pointerdown", (e) => {
    lastKeyboardFocusNavAt = 0;
    e.stopPropagation();
  });
  hud.addEventListener("focusin", () => {
    if (isFullscreenStage() && isHudKeyboardFocused()) {
      wakeHud();
    }
  });
  hud.addEventListener("focusout", () => {
    if (isFullscreenStage()) {
      requestAnimationFrame(() => scheduleHudHide());
    }
  });
  document.addEventListener(
    "keydown",
    (e) => {
      if (e.key === "Tab" || e.key === "Enter" || e.key === " ") {
        lastKeyboardFocusNavAt = performance.now();
        if (
          e.key === "Tab" &&
          isFullscreenStage() &&
          stage.classList.contains("is-hud-hidden") &&
          !isFullscreenTranscriptShown()
        ) {
          wakeHud();
        }
      }
    },
    true
  );
  hud.addEventListener("click", (e) => {
    e.stopPropagation();
    const target = e.target;
    if (target && !captionGroup?.contains?.(target) && !captionPopover?.contains?.(target)) {
      closeCaptionPopover();
    }
    if (target && !ttsGroup?.contains?.(target) && !ttsPopover?.contains?.(target) && !el("liveTtsMixerPopover")?.contains?.(target)) {
      closeTtsPopover();
    }
    if (target && target !== speedBtn && !speedBtn?.contains?.(target) && !speedPopover?.contains?.(target)) {
      closeSpeedPopover();
    }
    if (target && !el("liveChapterWrap")?.contains?.(target) && !el("liveChapterMenu")?.contains?.(target)) {
      closeChapterMenu();
    }
    if (target && !el("liveWorkProgressWrap")?.contains?.(target)) {
      closeWorkDetailPopover();
    }
  });
  hud.addEventListener("dblclick", (e) => e.stopPropagation());
  hud.addEventListener("mouseenter", () => {
    isHoveringHud = true;
    wakeHud();
  });
  hud.addEventListener("mouseleave", () => {
    isHoveringHud = false;
    scheduleHudHide();
  });

  stage.addEventListener("mousemove", (e) => {
    if (!isFullscreenStage()) {
      stage.classList.remove("is-hud-hidden");
      return;
    }
    // F 키로 전체화면 전환 직후 WebView/브라우저 리사이즈로 발생하는 정적 합성 mousemove는 실제 이동 전까지 무시
    if (performance.now() < suppressFsEntryHudUntil) {
      const cx = Number(e?.clientX);
      const cy = Number(e?.clientY);
      const hasCoords = Number.isFinite(cx) && Number.isFinite(cy);
      if (!fsEntryMouseOrigin && hasCoords) {
        fsEntryMouseOrigin = { x: cx, y: cy };
        return;
      }
      if (!hasCoords || (fsEntryMouseOrigin && Math.hypot(cx - fsEntryMouseOrigin.x, cy - fsEntryMouseOrigin.y) < 8)) {
        return;
      }
      suppressFsEntryHudUntil = 0;
    }
    if (isFullscreenTranscriptOwningPoint(stage, e)) {
      window.__hideCustomPlayerHudImmediate?.();
      return;
    }
    if (window.__isFullscreenTranscriptDockLocked?.()) {
      return;
    }
    // 우측 벽·사이드바 영역을 제외한 모든 마우스 움직임은 컨트롤 조작 의도로 보고 즉시 하단 HUD를 표시한다
    wakeHud();
  });
  stage.addEventListener("pointerdown", (e) => {
    if (fullscreenTranscriptInteraction(e.target) || isFullscreenTranscriptOwningPoint(stage, e)) {
      return;
    }
    if (!isFullscreenStage() || isHoveringHud || hud.contains?.(e?.target)) {
      wakeHud();
    } else {
      const rect = typeof stage.getBoundingClientRect === "function" ? stage.getBoundingClientRect() : null;
      const clientY = Number(e?.clientY);
      if (rect && rect.height > 0 && Number.isFinite(clientY) && rect.bottom - clientY <= HUD_BOTTOM_HOTZONE_PX) {
        wakeHud();
      }
    }
    if (
      hud.contains(e.target) ||
      el("liveTtsMixerPopover")?.contains(e.target) ||
      captionPopover?.contains(e.target) ||
      ttsPopover?.contains(e.target) ||
      speedPopover?.contains(e.target) ||
      el("liveSubtitleOverlay")?.contains(e.target) ||
      el("liveEmptyState")?.contains(e.target)
    ) {
      return;
    }
    if (stage.classList.contains("is-fs-transcript-visible")) {
      scheduleFullscreenTranscriptHide(80);
    }
    const now = performance.now();
    if (now - lastStageDownAt > 420) {
      preStageClickPlaying = !video.paused && !video.ended;
    }
    lastStageDownAt = now;
  });
  stage.addEventListener("mouseleave", () => {
    isHoveringHud = false;
    if (
      isFullscreenStage() &&
      !video.paused &&
      !video.ended &&
      !scrubbing &&
      !isAnyHudPopoverOpen() &&
      !isHudKeyboardFocused()
    ) {
      clearTimeout(hudIdleTimer);
      hudIdleTimer = setTimeout(() => {
        if (
          isFullscreenStage() &&
          !video.paused &&
          !video.ended &&
          !isHoveringHud &&
          !scrubbing &&
          !isAnyHudPopoverOpen() &&
          document.activeElement?.id !== "fullscreenTranscriptToggleBtn" &&
          !isHudKeyboardFocused()
        ) {
          stage.classList.add("is-hud-hidden");
        }
      }, 320);
    }
  });

  stage.addEventListener("click", (e) => {
    if (Number(state._stageWindowDragSuppressUntil || 0) > performance.now()) {
      clearTimeout(clickPlayTimer);
      clickPlayTimer = null;
      e.preventDefault?.();
      e.stopPropagation?.();
      return;
    }
    if (
      stage.classList.contains("is-empty") ||
      !video.getAttribute("src") ||
      hud.contains(e.target) ||
      fullscreenTranscriptInteraction(e.target) ||
      el("liveTtsMixerPopover")?.contains(e.target) ||
      captionPopover?.contains(e.target) ||
      ttsPopover?.contains(e.target) ||
      speedPopover?.contains(e.target) ||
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
    stageDragBinder.cancel();
    if (Number(state._stageWindowDragSuppressUntil || 0) > performance.now()) {
      e.preventDefault?.();
      e.stopPropagation?.();
      return;
    }
    if (
      stage.classList.contains("is-empty") ||
      !video.getAttribute("src") ||
      hud.contains(e.target) ||
      fullscreenTranscriptInteraction(e.target) ||
      el("liveTtsMixerPopover")?.contains(e.target) ||
      captionPopover?.contains(e.target) ||
      ttsPopover?.contains(e.target) ||
      speedPopover?.contains(e.target) ||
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

  const isStageWindowDragIgnored = (target) => {
    if (isFullscreenStage() || document.body?.classList?.contains?.("desktop-fullscreen")) {
      return true;
    }
    if (!target) return false;
    if (
      hud.contains?.(target) ||
      fullscreenTranscriptInteraction(target) ||
      el("liveTtsMixerPopover")?.contains?.(target) ||
      captionPopover?.contains?.(target) ||
      ttsPopover?.contains?.(target) ||
      speedPopover?.contains?.(target) ||
      el("liveChapterMenu")?.contains?.(target) ||
      el("channelProfileMenu")?.contains?.(target) ||
      el("liveSubtitleOverlay")?.contains?.(target)
    ) {
      return true;
    }
    return Boolean(
      target.closest?.("button, a, input, select, textarea, label, [role='button']:not(#liveEmptyState), [role='slider'], [contenteditable='true']")
    );
  };

  const stageDragBinder = bindDesktopWindowDrag(stage, {
    thresholdPx: 5,
    shouldIgnoreTarget: isStageWindowDragIgnored,
    onDragTriggered: () => {
      state._stageWindowDragSuppressUntil = Infinity;
      clearTimeout(clickPlayTimer);
      clickPlayTimer = null;
      stage.classList.add("is-window-dragging");
    },
    onDragResult: (res) => {
      state._stageWindowDragSuppressUntil = performance.now() + 450;
      if (res && typeof res.maximized === "boolean") {
        window.__snapSyncMaxButtonIcon?.(res.maximized);
      }
    },
  });

  stage.addEventListener("dragstart", (e) => {
    if (!e?.target?.closest?.("[draggable='true']")) {
      e?.preventDefault?.();
    }
  });

  const isMiddleClickFullscreenIgnored = (target) => {
    if (!target) return false;
    if (
      hud.contains?.(target) ||
      fullscreenTranscriptInteraction(target) ||
      el("liveTtsMixerPopover")?.contains?.(target) ||
      captionPopover?.contains?.(target) ||
      ttsPopover?.contains?.(target) ||
      speedPopover?.contains?.(target) ||
      el("liveChapterMenu")?.contains?.(target) ||
      el("liveSubtitleOverlay")?.contains?.(target)
    ) {
      return true;
    }
    return Boolean(target.closest?.("button, a, input, select, textarea, [role='button'], [role='slider']"));
  };

  let preMiddleClickPlaying = false;
  stage.addEventListener("mousedown", (e) => {
    if (e?.button !== 1 || isMiddleClickFullscreenIgnored(e?.target)) return;
    preMiddleClickPlaying = !video.paused && !video.ended;
    // WebView/브라우저의 휠 클릭 자동 스크롤 커서 진입 차단
    e.preventDefault();
  });

  stage.addEventListener("auxclick", (e) => {
    if (e?.button !== 1 || isMiddleClickFullscreenIgnored(e?.target)) return;
    e.preventDefault();
    e.stopPropagation();
    liveOverlayCtrl.toggleFullscreen(preMiddleClickPlaying);
  });

  playBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    togglePlayPauseWithBurst();
  });

  const cycleCaptionModeFromHud = () => {
    const chk = el("liveOverlayEnabled");
    if (chk && !chk.checked) {
      chk.checked = true;
      chk.dispatchEvent(new Event("change"));
    }
    liveOverlayCtrl.cycleDisplayMode({ showHudNotice: true });
    syncExtraControls();
    wakeHud();
  };

  captionBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    const chk = el("liveOverlayEnabled");
    if (!chk) return;
    chk.checked = !chk.checked;
    chk.dispatchEvent(new Event("change"));
    liveOverlayCtrl.sync();
    syncExtraControls();
    liveOverlayCtrl.showHud(
      chk.checked
        ? _tr("hud.caption.enabledToast", "영상 자막 켜짐 (C)")
        : _tr("hud.caption.disabledToast", "영상 자막 꺼짐 (C)")
    );
    wakeHud();
  });

  captionModeBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    if (!captionPopover) {
      cycleCaptionModeFromHud();
      return;
    }
    const opening = captionPopover.classList.contains("hidden");
    if (opening) {
      closeChapterMenu();
      closeTtsPopover();
      closeSpeedPopover();
      closeWorkDetailPopover();
      captionPopover.classList.remove("hidden");
      syncExtraControls();
      positionAnchoredHudPopover(captionPopover, captionModeBtn || captionBtn || captionGroup);
    } else {
      closeCaptionPopover();
    }
    captionModeBtn.setAttribute("aria-expanded", String(opening));
    wakeHud();
  });

  captionGroup?.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    e.stopPropagation();
    cycleCaptionModeFromHud();
  });
  captionGroup?.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      e.stopPropagation();
      cycleCaptionModeFromHud();
    },
    { passive: false }
  );

  if (captionPopover) {
    captionPopover.addEventListener("pointerdown", (e) => e.stopPropagation());
    captionPopover.addEventListener("click", (e) => e.stopPropagation());
    captionPopover.addEventListener("dblclick", (e) => e.stopPropagation());
    el("liveHudCaptionCloseBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      closeCaptionPopover();
    });
    el("liveHudSubResetBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      liveOverlayCtrl.resetLayout();
      syncExtraControls();
      wakeHud();
    });
    document.addEventListener("click", (evt) => {
      if (!captionPopover || captionPopover.classList.contains("hidden")) return;
      if (captionPopover.contains(evt.target) || captionGroup?.contains(evt.target)) return;
      closeCaptionPopover();
    });
    document.addEventListener("keydown", (evt) => {
      if (evt.key === "Escape") closeCaptionPopover();
    });
  }

  const toggleHudTtsPopover = () => {
    if (!ttsPopover) return;
    const opening = ttsPopover.classList.contains("hidden");
    if (opening) {
      closeChapterMenu();
      closeCaptionPopover();
      closeSpeedPopover();
      closeWorkDetailPopover();
      ttsPopover.classList.remove("hidden");
      syncExtraControls();
      positionAnchoredHudPopover(ttsPopover, ttsHudMenuBtn || ttsHudBtn || ttsGroup);
      void refreshModelsState();
    } else {
      closeTtsPopover();
    }
    ttsHudMenuBtn?.setAttribute("aria-expanded", String(opening));
    wakeHud();
  };

  ttsHudBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    if (state.ytNativeDubActive) {
      switchYoutubeAudioTrackMode("original");
      syncExtraControls();
      wakeHud();
      return;
    }
    const chk = el("liveTtsEnabled");
    if (!chk) return;
    chk.checked = !chk.checked;
    chk.dispatchEvent(new Event("change"));
    syncExtraControls();
    liveOverlayCtrl.showHud(chk.checked ? _tr("hud.tts.onHud", "AI 더빙 켜짐") : _tr("hud.tts.offHud", "AI 더빙 꺼짐"));
    wakeHud();
  });

  document.querySelectorAll("[data-audio-track-mode]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const mode = btn.dataset.audioTrackMode || "original";
      switchYoutubeAudioTrackMode(mode);
      syncExtraControls();
      wakeHud();
    });
  });

  ttsHudMenuBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleHudTtsPopover();
  });

  ttsGroup?.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    e.stopPropagation();
    toggleHudTtsPopover();
  });

  if (ttsPopover) {
    ttsPopover.addEventListener("pointerdown", (e) => e.stopPropagation());
    ttsPopover.addEventListener("click", (e) => e.stopPropagation());
    ttsPopover.addEventListener("dblclick", (e) => e.stopPropagation());
    el("liveHudTtsCloseBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      closeTtsPopover();
    });
    document.addEventListener("click", (evt) => {
      if (!ttsPopover || ttsPopover.classList.contains("hidden")) return;
      if (
        ttsPopover.contains(evt.target) ||
        ttsGroup?.contains(evt.target) ||
        el("liveTtsMixerPopover")?.contains(evt.target)
      ) {
        return;
      }
      closeTtsPopover();
    });
    document.addEventListener("keydown", (evt) => {
      if (evt.key === "Escape") closeTtsPopover();
    });
  }

  qualitySelect?.addEventListener("focus", wakeHud);
  qualitySelect?.addEventListener("change", () => {
    qualitySelect.blur();
    scheduleHudHide();
  });

  const toggleHudSpeedPopover = () => {
    if (!speedPopover) {
      const rates = [0.75, 1, 1.25, 1.5, 2];
      const curRate = Number(video.playbackRate || 1);
      const idx = rates.findIndex((r) => Math.abs(r - curRate) < 0.05);
      applyPlaybackRate(rates[(idx + 1) % rates.length], { showHudNotice: true });
      return;
    }
    const opening = speedPopover.classList.contains("hidden");
    if (opening) {
      closeChapterMenu();
      closeCaptionPopover();
      closeTtsPopover();
      closeWorkDetailPopover();
      speedPopover.classList.remove("hidden");
      syncExtraControls();
      positionAnchoredHudPopover(speedPopover, speedBtn);
    } else {
      closeSpeedPopover();
    }
    speedBtn?.setAttribute("aria-expanded", String(opening));
    wakeHud();
  };

  const handleSpeedWheelStep = (e) => {
    e.preventDefault();
    e.stopPropagation();
    const step = e.shiftKey ? 0.25 : 0.05;
    const dir = e.deltaY < 0 ? 1 : -1;
    applyPlaybackRate((video.playbackRate || 1) + dir * step, { showHudNotice: true });
  };

  speedBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleHudSpeedPopover();
  });
  speedBtn?.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    e.stopPropagation();
    applyPlaybackRate(1.0, { showHudNotice: true });
  });
  speedBtn?.addEventListener("wheel", handleSpeedWheelStep, { passive: false });

  if (speedPopover) {
    speedPopover.addEventListener("pointerdown", (e) => e.stopPropagation());
    speedPopover.addEventListener("click", (e) => e.stopPropagation());
    speedPopover.addEventListener("dblclick", (e) => e.stopPropagation());
    el("liveHudSpeedCloseBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      closeSpeedPopover();
    });
    speedResetBtn?.addEventListener("click", (e) => {
      e.stopPropagation();
      applyPlaybackRate(1.0, { showHudNotice: true });
    });
    speedDownBtn?.addEventListener("click", (e) => {
      e.stopPropagation();
      applyPlaybackRate((video.playbackRate || 1) - 0.05, { showHudNotice: true });
    });
    speedUpBtn?.addEventListener("click", (e) => {
      e.stopPropagation();
      applyPlaybackRate((video.playbackRate || 1) + 0.05, { showHudNotice: true });
    });
    speedSlider?.addEventListener("input", () => {
      applyPlaybackRate(speedSlider.value, { showHudNotice: false });
    });
    speedSlider?.addEventListener("wheel", handleSpeedWheelStep, { passive: false });
    speedPopover.querySelectorAll(".cp-speed-preset-btn").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        applyPlaybackRate(btn.dataset.speedRate || 1, { showHudNotice: true });
      });
    });
    document.addEventListener("click", (evt) => {
      if (!speedPopover || speedPopover.classList.contains("hidden")) return;
      if (speedPopover.contains(evt.target) || speedBtn?.contains(evt.target)) return;
      closeSpeedPopover();
    });
    document.addEventListener("keydown", (evt) => {
      if (evt.key === "Escape") closeSpeedPopover();
    });
  }

  if (seekBar) {
    let previewFrame = 0;
    let previewClientX = 0;
    let previewChapter = null;
    let previewChapterSource = "";
    let lastTooltipRatio = -1;
    const ratioFromClientX = (clientX) => {
      const rect = seekBar.getBoundingClientRect();
      if (!rect.width) return 0;
      return Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    };
    const updateTooltip = (ratio) => {
      if (!seekTooltip) return;
      lastTooltipRatio = ratio;
      const dur = getTotalDuration();
      renderChapterTicks(dur);
      const time = ratio * dur;
      const { entries, source } = _bufferRenderCache.chapterTimeline;
      const index = entries.findLastIndex(({ start }) => start <= time);
      const entry = entries[index] ?? null;
      const label = formatClock(time);
      if (seekTooltipTime.textContent !== label) seekTooltipTime.textContent = label;
      const tile = resolveSeekStoryboardTile(time, () => {
        if (!seekTooltip.classList.contains("hidden") && lastTooltipRatio >= 0) {
          updateTooltip(lastTooltipRatio);
        }
      });
      if (seekTooltipThumb) {
        if (tile && tile.ready) {
          seekTooltipThumb.style.width = `${tile.cardW}px`;
          seekTooltipThumb.style.height = `${tile.cardH}px`;
          seekTooltipThumb.style.backgroundImage = `url("${tile.url}")`;
          seekTooltipThumb.style.backgroundSize = tile.bgSize;
          seekTooltipThumb.style.backgroundPosition = tile.bgPos;
          seekTooltip.classList.add("has-thumb");
          seekTooltip.style.setProperty("--seek-tooltip-inset", `min(${Math.max(48, Math.round(tile.cardW / 2) + 8)}px, 50%)`);
        } else {
          seekTooltipThumb.style.backgroundImage = "";
          seekTooltip.classList.remove("has-thumb");
          seekTooltip.style.removeProperty("--seek-tooltip-inset");
        }
      }
      if (entry !== previewChapter || source !== previewChapterSource) {
        previewChapter = entry;
        previewChapterSource = source;
        const isGenerated = isGeneratedChapterSource(source);
        if (seekTooltipSource) {
          seekTooltipSource.textContent = entry && isGenerated ? "AI" : "";
        }
        if (seekTooltipChapter) {
          seekTooltipChapter.textContent = entry ? getChapterDisplayTitle(entry.chapter, entry.index) : "";
        }
        seekTooltip.classList.toggle("has-chapter", Boolean(entry));
        seekTooltip.classList.toggle("is-ai-chapter", isGenerated);
        if (entry && seekChapterHover) {
          const end = entries[index + 1]?.start ?? dur;
          seekChapterHover.style.left = `${(entry.start / dur) * 100}%`;
          seekChapterHover.style.width = `${((end - entry.start) / dur) * 100}%`;
          seekChapterHover.classList.toggle("is-ai-chapter", isGenerated);
        }
      }
      seekChapterHover?.classList.toggle("hidden", !entry);
      seekTooltip.style.setProperty("--seek-pointer", `${(ratio * 100).toFixed(2)}%`);
      seekTooltip.classList.remove("hidden");
    };

    const hideTooltip = () => {
      cancelAnimationFrame(previewFrame);
      previewFrame = 0;
      lastTooltipRatio = -1;
      seekTooltip?.classList.add("hidden");
      seekChapterHover?.classList.add("hidden");
    };
    seekBar.addEventListener("pointermove", (e) => {
      previewClientX = e.clientX;
      if (previewFrame) return;
      previewFrame = requestAnimationFrame(() => {
        previewFrame = 0;
        const ratio = ratioFromClientX(previewClientX);
        updateTooltip(ratio);
        if (scrubbing) {
          scrubRatio = ratio;
          syncSeekAndTime();
        }
      });
    });
    seekBar.addEventListener("pointerleave", () => {
      if (!scrubbing) hideTooltip();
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
      const commit = e.type === "pointerup";
      if (commit) scrubRatio = ratioFromClientX(e.clientX);
      scrubbing = false;
      seekBar.classList.remove("is-scrubbing");
      try {
        seekBar.releasePointerCapture?.(e.pointerId);
      } catch {
        // ignore
      }
      hideTooltip();
      const dur = getTotalDuration();
      if (commit && dur > 0) {
        jumpLiveVideoTo(scrubRatio * dur, false);
      }
      settleProcessingBar();
      syncSeekAndTime();
      scheduleHudHide();
    };
    seekBar.addEventListener("pointerup", finishScrub);
    seekBar.addEventListener("pointercancel", finishScrub);
    seekBar.addEventListener("lostpointercapture", finishScrub);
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

  const syncVideoAutoScrollPlaybackState = () => {
    liveAutoScrollCtrl.setMediaPaused(Boolean(video.paused || video.ended));
  };

  ["play", "playing", "pause", "ended", "loadedmetadata", "emptied"].forEach((evtName) => {
    video.addEventListener(evtName, () => {
      syncPlayBtn();
      syncSeekAndTime();
      scheduleHudHide();
      syncVideoAutoScrollPlaybackState();
      if (evtName !== "loadedmetadata") syncMinimalHudAndDevDiagnostics();
    });
  });
  ["timeupdate", "progress", "durationchange", "seeked", "seeking"].forEach((evtName) => {
    video.addEventListener(evtName, syncSeekAndTime);
  });
  video.addEventListener("ratechange", syncExtraControls);
  window.addEventListener("snapplayer:langchange", () => {
    syncPlayBtn();
    syncExtraControls();
  });

  syncPlayBtn();
  syncSeekAndTime();
  syncExtraControls();
  syncVideoAutoScrollPlaybackState();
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
    syncLiveMediaMetaBar();
  });
  video.addEventListener("play", () => {
    syncVideoInternalAudioRouting();
    syncPairedAudioNow(true);
    liveBgmPreserver?.syncPlayback?.(false);
    const currentPath = el("playerVideoPath").value.trim();
    if (
      !state.liveStarting && !state.liveHandoffPreload &&
      !state.ytNativeDubActive &&
      currentPath && currentPath !== state.liveModelBlockedPath &&
      (!state.liveSessionId || state.liveVideoPath !== currentPath)
    ) {
      startLiveSession();
    }
    liveTtsDubber?.tick();
  });
  video.addEventListener("playing", () => {
    syncVideoInternalAudioRouting();
    syncPairedAudioNow(true, true);
    liveBgmPreserver?.syncPlayback?.(false);
    liveTtsDubber?.tick();
  });
  video.addEventListener("waiting", () => {
    if (!state.liveHandoffPreload && state.livePairedAudioActive && pairedAudio && !pairedAudio.paused) {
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
      const nextTitle = list[nextIdx]?.title || _tr("toast.nextEpDefault", "다음 화");
      showToast(_tr("toast.nextUpTitle", "다음 화 자동 재생"), `${nextIdx + 1}/${list.length} · ${nextTitle}`);
      clearTimeout(state.liveNextUpTimer);
      state.liveNextUpTimer = setTimeout(() => {
        playPlaylistIndex(nextIdx);
      }, 1500);
    }
  });
  video.addEventListener("seeking", () => {
    const handoffAudio = state.liveHandoffAudio;
    const inCutoverGrace = Boolean(
      handoffAudio &&
        !state.livePendingSeekTarget &&
        Number(handoffAudio.cutoverGraceUntilMs || 0) > performance.now()
    );
    if (!state.liveHandoffPreload && handoffAudio && handoffAudio.phase !== "staging" && !inCutoverGrace) {
      state.liveHandoffAudio = null;
      syncVideoInternalAudioRouting();
      liveBgmPreserver?.syncPlayback(true);
    }
    syncPairedAudioNow(false, true);
    const pendingSeek =
      state.livePendingSeekTarget &&
      performance.now() - state.livePendingSeekTarget.setAtMs <= 2000 &&
      Math.abs(Number(video.currentTime || 0) - state.livePendingSeekTarget.sec) <= 1.2
        ? state.livePendingSeekTarget
        : null;
    liveTtsDubber?.handleSeek({
      seekTargetSec: pendingSeek ? pendingSeek.sec : (video.currentTime || 0),
      targetSegIndex: pendingSeek?.segIndex ?? null,
    });
  });
  video.addEventListener("ratechange", () => syncPairedAudioNow(false));
  video.addEventListener("volumechange", () => {
    syncVideoInternalAudioRouting();
    syncPairedAudioNow(false);
    syncMuteButtonUI();
    if (!state.liveHandoffPreload) savePlayerAudio(video.muted, video.volume);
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
    const pendingSeek =
      state.livePendingSeekTarget &&
      performance.now() - state.livePendingSeekTarget.setAtMs <= 2000 &&
      Math.abs(Number(video.currentTime || 0) - state.livePendingSeekTarget.sec) <= 1.2
        ? state.livePendingSeekTarget
        : null;
    state.livePendingSeekTarget = null;
    liveTtsDubber?.handleSeek({
      seekTargetSec: pendingSeek ? pendingSeek.sec : (video.currentTime || 0),
      targetSegIndex: pendingSeek?.segIndex ?? null,
    });
    liveTtsDubber?.tick();
    liveBgmPreserver?.syncPlayback?.(true);
    renderBufferMap();
    if (!state.liveHandoffPreload) notifyLiveSeekImmediate(video.currentTime || 0);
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
      showToast(_tr("toast.stableStreamTitle", "안정 화질로 자동 전환"), _tr("toast.stableStreamBody", "고화질 스트림 응답이 지연되어 기본 안정 스트림으로 전환했습니다."));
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
    const applyStageVolume = () => applyLiveMasterVolumePct(stageVolEl.value, { showOsd: true });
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
      if (!e.deltaY || Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.ctrlKey || e.metaKey) return;
      e.preventDefault();
      e.stopPropagation();
      window.__wakeCustomPlayerHud?.();
      adjustLiveVolume(e.deltaY < 0 ? 0.05 : -0.05);
    },
    { passive: false }
  );
  const viewport = el("liveStageViewport");
  let volumeWheelOffset = 0;
  let lastVolumeWheelAt = 0;
  viewport?.addEventListener("wheel", (e) => {
    if (e.defaultPrevented || (e.target !== video && e.target !== viewport) ||
        !video.getAttribute("src") || e.ctrlKey || e.shiftKey || e.altKey || e.metaKey ||
        !e.deltaY || Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;
    e.preventDefault();
    e.stopPropagation();

    // Accumulate fine trackpad motion without treating every pixel event as a notch.
    const direction = Math.sign(e.deltaY);
    if (e.timeStamp - lastVolumeWheelAt > 180 || Math.sign(volumeWheelOffset) !== direction) {
      volumeWheelOffset = 0;
    }
    lastVolumeWheelAt = e.timeStamp;
    volumeWheelOffset += e.deltaMode === 0 ? e.deltaY : direction * 48;
    if (Math.abs(volumeWheelOffset) < 48) return;
    volumeWheelOffset = 0;
    adjustLiveVolume(-direction * 0.05);
  }, { passive: false });
  el("liveStageActions")?.addEventListener("pointerdown", (e) => e.stopPropagation());
  el("liveStageActions")?.addEventListener("dblclick", (e) => e.stopPropagation());
  el("liveStageActions")?.addEventListener("click", (e) => e.stopPropagation());

  if (document.pictureInPictureEnabled && typeof video.requestPictureInPicture === "function") {
    window.__substreamPipGuard = window.SubstreamPlayerAudio.bindPipPlaybackGuard(video, {
      onExitRestored: () => {
        syncVideoInternalAudioRouting();
        syncPairedAudioNow(!video.paused, true);
        liveOverlayCtrl.sync();
        window.__syncCustomHudControls?.();
        window.__wakeCustomPlayerHud?.();
      },
    });
  }
  bindVideoContextMenu(video);

  setPlayerWideMode(loadPlayerWideMode(), { persist: false, focusScroll: false });

  el("bufferTimeline").addEventListener("click", (e) => {
    e.stopPropagation();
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
    window.__closeHudPopovers?.();
    window.__wakeCustomPlayerHud?.();
    const activeIdx = Number(btn.dataset.activeIdx || 0);
    renderChapterMenuList(activeIdx);
    menu.classList.remove("hidden");
    btn.setAttribute("aria-expanded", "true");
    positionChapterMenu();
  });
  el("liveChapterSrcOfficialBtn")?.addEventListener("click", (evt) => {
    evt.stopPropagation();
    void switchOrGenerateChapters({ sourceKind: "official", targetLang: state.liveChapterLang });
  });
  el("liveChapterSrcAiBtn")?.addEventListener("click", (evt) => {
    evt.stopPropagation();
    void switchOrGenerateChapters({ sourceKind: "ai_summary", targetLang: state.liveChapterLang });
  });
  el("liveChapterLangSelect")?.addEventListener("change", (evt) => {
    const newLang = normalizeChapterLangClient(evt.target?.value, "ko");
    void switchOrGenerateChapters({
      sourceKind: getEffectiveChapterSourceKind(),
      targetLang: newLang,
    });
  });
  el("liveChapterRetryBtn")?.addEventListener("click", (evt) => {
    evt.stopPropagation();
    void switchOrGenerateChapters({
      sourceKind: getEffectiveChapterSourceKind(),
      targetLang: state.liveChapterLang,
      forceRefresh: true,
    });
  });
  el("liveChapterDeleteBtn")?.addEventListener("click", (evt) => {
    evt.stopPropagation();
    void deleteCurrentSavedChapterTrack();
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
      if (duckPct <= 0) return _tr("mixer.duckZero", "0% · 음소거");
      if (duckPct >= 100) return _tr("mixer.duckFull", "100% · 유지");
      return `${duckPct}%`;
    };

    syncTtsMixerUI = () => {
      const dubPct = Math.round(curTtsVolume * 100);
      const duckPct = Math.round(curDuckLevel * 100);
      const isBoost = dubPct > 100;
      const bgmActive = Boolean(liveBgmPreserver?.isActive?.());
      const bgmWanted = Boolean(liveBgmPreserver?.isEnabled?.() && ttsChk.checked);
      const bgmInfo = liveBgmPreserver?.getProgressInfo?.() || liveBgmProgressInfo || {};
      const bgmPhase = String(bgmInfo.phase || liveBgmPhase || "idle");
      const bgmPct = bgmPhase === "ready" ? 100 : Math.max(0, Math.min(100, Math.round(Number(bgmInfo.progressPct || 0))));
      const readout = el("liveTtsMixerReadout");
      if (readout) {
        if (bgmActive) {
          readout.textContent = _tr("hud.tts.mixerBgm", "더빙 {dub}% · AI BGM 유지", { dub: dubPct });
        } else if (bgmWanted) {
          readout.textContent =
            bgmPct > 0
              ? _tr("hud.tts.mixerRealtimePct", "더빙 {dub}% · 실시간 BGM {pct}%", { dub: dubPct, pct: bgmPct })
              : _tr("hud.tts.mixerRealtime", "더빙 {dub}% · 실시간 BGM 유지", { dub: dubPct });
        } else {
          readout.textContent = _tr("hud.tts.mixerOrig", "더빙 {dub}% · 원음 {duck}%", { dub: dubPct, duck: duckPct });
        }
      }
      const mixerBtn = el("liveTtsMixerBtn");
      if (mixerBtn) {
        mixerBtn.title = bgmWanted
          ? _tr("hud.tts.mixerBtnBgm", "더빙 목소리(최대 200%) 조절 · 보컬 제거 중에는 배경음(BGM) 감쇠 없이 100% 유지됩니다")
          : _tr("hud.tts.mixerBtnOrig", "더빙 목소리(최대 200%) 및 더빙 중 원음 크기 실시간 음량 믹서");
      }
      if (el("liveTtsDuckingLabel")) {
        el("liveTtsDuckingLabel").textContent = bgmWanted
          ? _tr("settings.dubbing.origBgm", "더빙 중 배경음(BGM)")
          : _tr("settings.dubbing.origAudio", "더빙 중 원음");
      }
      if (el("settingsTtsDuckingLabel")) {
        el("settingsTtsDuckingLabel").textContent = bgmWanted
          ? _tr("settings.dubbing.origBgm", "더빙 중 배경음(BGM)")
          : _tr("settings.dubbing.origAudio", "더빙 중 원음");
      }
      syncPreserveBgmControls();
      const bgmProgWrap = el("liveTtsBgmProgressWrap");
      if (bgmProgWrap) {
        bgmProgWrap.classList.toggle("hidden", !bgmWanted);
        bgmProgWrap.classList.toggle("is-ready", bgmPhase === "ready");
        bgmProgWrap.classList.toggle("is-error", bgmPhase === "error");
        if (bgmWanted) {
          const etaText = formatBgmEtaText(bgmInfo.etaSec);
          const spanText =
            Number(bgmInfo.readyEndSec || 0) > Number(bgmInfo.readyStartSec || 0)
              ? `${formatBgmTimeShort(bgmInfo.readyStartSec)}~${formatBgmTimeShort(bgmInfo.readyEndSec)}`
              : "";
          let desc = bgmInfo.stageLabel || _tr("hud.bgm.stagePrep", "실시간 필터 + AI 분리 준비 중");
          if (bgmPhase === "ready") {
            desc = _tr("hud.bgm.stageReady", "전체 구간 AI 반주({backend}) 재생 중", {
              backend: bgmInfo.backendId || "HTDemucs",
            });
          } else if (bgmPhase === "partial") {
            desc = [bgmInfo.stageLabel || _tr("hud.bgm.stagePartial", "AI 롤링 확장"), spanText, etaText]
              .filter(Boolean)
              .join(" · ");
          } else if (bgmPhase === "error") {
            desc = _tr("hud.bgm.stageErr", "{err} · 실시간 필터 유지", {
              err: bgmInfo.error || "AI separation failed",
            });
          } else {
            desc = [bgmInfo.stageLabel || _tr("hud.bgm.stageRealtime", "실시간 필터 재생 중 · AI 분리"), etaText]
              .filter(Boolean)
              .join(" · ");
          }
          if (el("liveTtsBgmProgressText")) el("liveTtsBgmProgressText").textContent = desc;
          if (el("liveTtsBgmProgressPct")) {
            el("liveTtsBgmProgressPct").textContent =
              bgmPhase === "error" ? _tr("hud.bgm.filter", "필터") : `${bgmPct}%`;
          }
          if (el("liveTtsBgmProgressFill")) {
            el("liveTtsBgmProgressFill").style.width = `${bgmPhase === "error" ? 100 : bgmPct}%`;
          }
        }
      }
      if (el("liveTtsMixerFoot")) {
        el("liveTtsMixerFoot").textContent = bgmWanted
          ? _tr("hud.tts.mixerFootBgm", "원음 보컬이 이미 제거되어 보컬 겹침이 없으므로 더빙 중에도 배경음(BGM)을 줄이지 않고 100% 유지합니다")
          : _tr("hud.tts.mixerFootDuck", "더빙 시 원음 보컬 중복을 막기 위해 원음을 자동 감쇠하며, 자막이 없는 구간에서는 100% 복원됩니다");
      }
      const stageMixerBtn = el("liveStageMixerBtn");
      if (stageMixerBtn) {
        const ttsOn = Boolean(ttsChk.checked);
        stageMixerBtn.classList.toggle("hidden", !ttsOn);
      }
      syncMuteButtonUI();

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

      const duckChannelTip = bgmWanted
        ? _tr("hud.tts.duckTipBgm", "원음 보컬이 이미 제거되어 더빙 중 배경음 감쇠(덕킹)가 적용되지 않습니다. ('원음 포함' 선택 시 조절 가능)")
        : _tr("hud.tts.duckTipOrig", "더빙이 말할 때 원음 보컬이 겹치지 않도록 원음 크기를 줄입니다. (0% 음소거 ~ 100% 유지)");
      [
        ["liveTtsDuckingChannel", "liveTtsDuckingSliderWrap", "liveTtsDuckingRange", "liveTtsDuckingVal"],
        ["settingsTtsDuckingChannel", "settingsTtsDuckingSliderWrap", "settingsTtsDuckingRange", "settingsTtsDuckingVal"],
      ].forEach(([chId, wrapId, rangeId, valId]) => {
        const ch = el(chId);
        const wrap = el(wrapId);
        const r = el(rangeId);
        const v = el(valId);
        if (ch) {
          ch.classList.toggle("is-ducking-bypassed", bgmWanted);
          ch.title = duckChannelTip;
        }
        if (wrap) {
          wrap.title = duckChannelTip;
        }
        if (r) {
          r.disabled = bgmWanted;
          const displayPct = bgmWanted ? 100 : duckPct;
          r.value = String(displayPct);
          setRangeFill(r, displayPct, false);
          r.title = duckChannelTip;
        }
        if (v) {
          v.classList.toggle("is-bypassed", bgmWanted);
          v.textContent = bgmWanted ? _tr("hud.tts.bypassedPct", "미적용 · 100%") : formatDuckPctText(duckPct);
          v.title = duckChannelTip;
        }
      });

      const resetBtn = el("liveTtsMixerResetBtn");
      if (resetBtn) {
        resetBtn.title = bgmWanted
          ? _tr("mixer.resetBgmTitle", "더빙 목소리를 권장값(130%)으로 되돌리기 (보컬 제거 중 배경음 100% 유지)")
          : _tr("mixer.resetTitle", "추천 밸런스(더빙 130% · 원음 15%)로 되돌리기");
      }

      const presetTitles = {
        dub_only: _tr("mixer.presetFocusTitle", "더빙 145% · 원음 0% (더빙 음성만 듣기)"),
        balanced: _tr("mixer.presetBalancedTitle", "더빙 130% · 원음 15% (또렷한 더빙 + 현장감)"),
        blend: _tr("mixer.presetBlendTitle", "더빙 115% · 원음 35% (원어 억양 함께 듣기)"),
        study: _tr("mixer.presetStudyTitle", "더빙 100% · 원음 65% (어학 리스닝 보조)"),
      };
      document.querySelectorAll("[data-tts-preset]").forEach((btn) => {
        const key = btn.dataset.ttsPreset;
        const preset = TTS_MIXER_PRESETS[key];
        const matched = Boolean(
          preset &&
            Math.abs(preset.ttsVolume - curTtsVolume) < 0.026 &&
            (bgmWanted || Math.abs(preset.duckLevel - curDuckLevel) < 0.026)
        );
        btn.classList.toggle("is-active", matched);
        if (preset) {
          btn.title = bgmWanted
            ? _tr("mixer.presetBgmTitle", "더빙 {pct}% 적용 (보컬 제거 중 배경음 100% 유지)", {
                pct: Math.round(preset.ttsVolume * 100),
              })
            : (presetTitles[key] || btn.title);
        }
      });
    };

    const persistAndApplyTts = (toggleEnabled = null) => {
      const prevPrefs = loadTtsPrefs();
      const nextEngine = normalizeTtsEngineChoice(ttsEngineSel?.value || "supertonic");
      const nextVoice = populateTtsVoiceOptions(ttsVoiceSel, nextEngine, ttsVoiceSel?.value || "auto");
      const nextFemale = normalizeFemaleVoicePreset(
        el("settingsFemaleVoicePreset")?.value || prevPrefs.femaleVoice
      );
      const nextMale = normalizeMaleVoicePreset(
        el("settingsMaleVoicePreset")?.value || prevPrefs.maleVoice
      );
      const next = {
        ...prevPrefs,
        enabled: Boolean(toggleEnabled !== null ? toggleEnabled : ttsChk.checked),
        engine: nextEngine,
        voiceId: nextVoice,
        femaleVoice: nextFemale,
        maleVoice: nextMale,
        speed: Number(ttsSpeedSel?.value || 1.08),
        ttsVolume: curTtsVolume,
        duckLevel: curDuckLevel,
      };
      saveTtsPrefs(next);
      syncLiveTtsControlsEnabled(next.enabled);
      dubber.updateConfig({
        engine: next.engine,
        voiceId: next.voiceId,
        femaleVoiceId: next.femaleVoice,
        maleVoiceId: next.maleVoice,
        speed: next.speed,
        ttsVolume: next.ttsVolume,
        duckLevel: next.duckLevel,
      });
      liveBgmPreserver?.syncPlayback?.(false);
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
      window.__syncCustomHudControls?.();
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
      syncFloatingPopoverHostParent(el("liveTtsMixerPopover"));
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
      el("liveStageMixerBtn")?.setAttribute("aria-expanded", "false");
      activeMixerAnchor = null;
      window.__wakeCustomPlayerHud?.();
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
      el("liveStageMixerBtn")?.setAttribute("aria-expanded", String(anchorBtn === el("liveStageMixerBtn")));
      positionTtsMixerPopover();
      window.__wakeCustomPlayerHud?.();
    };

    el("liveTtsMixerBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleTtsMixerPopover(el("liveTtsMixerBtn"));
    });
    el("liveStageMixerBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleTtsMixerPopover(el("liveStageMixerBtn"));
    });
    el("liveTtsMixerResetBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const bgmWantedNow = Boolean(liveBgmPreserver?.isEnabled?.() && ttsChk.checked);
      applyTtsMixerLevels(
        bgmWantedNow
          ? { nextVolume: TTS_MIXER_DEFAULT_VOLUME }
          : { nextVolume: TTS_MIXER_DEFAULT_VOLUME, nextDuck: TTS_MIXER_DEFAULT_DUCK }
      );
    });
    el("liveTtsMixerTestBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      void runTtsVoiceTestSample(el("liveTtsMixerTestBtn"));
    });
    el("liveTtsMixerCloseBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      closeTtsMixerPopover();
    });

    const bindMixerRange = (rangeId, onPct, wheelStep = null) => {
      const r = el(rangeId);
      if (!r) return;
      r.addEventListener("input", () => {
        if (r.disabled) return;
        onPct(Number(r.value) / 100);
      });
      r.addEventListener(
        "wheel",
        (e) => {
          if (r.disabled) return;
          e.preventDefault();
          const step = Number(wheelStep || r.step || 5);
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

    bindMixerRange("liveMasterVolumeRange", (v) => applyLiveMasterVolumePct(v * 100), 5);
    bindMixerRange("liveTtsVolumeRange", (v) => applyTtsMixerLevels({ nextVolume: v }));
    bindMixerRange("liveTtsDuckingRange", (d) => applyTtsMixerLevels({ nextDuck: d }));
    bindMixerRange("settingsTtsVolumeRange", (v) => applyTtsMixerLevels({ nextVolume: v }));
    bindMixerRange("settingsTtsDuckingRange", (d) => applyTtsMixerLevels({ nextDuck: d }));

    document.querySelectorAll("[data-tts-preset]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const preset = TTS_MIXER_PRESETS[btn.dataset.ttsPreset];
        if (!preset) return;
        const bgmWantedNow = Boolean(liveBgmPreserver?.isEnabled?.() && ttsChk.checked);
        applyTtsMixerLevels(
          bgmWantedNow
            ? { nextVolume: preset.ttsVolume }
            : { nextVolume: preset.ttsVolume, nextDuck: preset.duckLevel }
        );
      });
    });

    document.addEventListener("click", (evt) => {
      const pop = el("liveTtsMixerPopover");
      if (!pop || pop.classList.contains("hidden")) return;
      if (
        pop.contains(evt.target) ||
        evt.target.closest?.("#liveTtsMixerBtn") ||
        evt.target.closest?.("#liveStageMixerBtn")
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

    syncLiveTtsControlsEnabled(ttsChk.checked);
    syncTtsMixerUI();
    syncSettingsTtsMirrors();
    if (ttsChk.checked) {
      dubber.setEnabled(true);
      syncTtsTickTimer();
      ensureActiveSessionSpeakerAnalysis();
    }

    ttsChk.addEventListener("change", () => {
      if (ttsChk.checked && state.ytNativeDubActive) {
        deactivateYoutubeNativeDubPlayback({ audioSwapOnly: true, targetAiDub: true });
      }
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
    ttsTestBtn?.addEventListener("click", () => {
      void runTtsVoiceTestSample(ttsTestBtn);
    });
  }

  const isEditableInputFocused = (activeEl, { allowDropdownBlur = false, keyCode = "" } = {}) => {
    if (!activeEl) return false;
    const tag = (activeEl.tagName || "").toUpperCase();
    if (activeEl.isContentEditable || tag === "TEXTAREA") return true;
    if (tag === "INPUT") {
      const inputType = String(activeEl.type || "text").toLowerCase();
      return !["range", "checkbox", "radio", "button", "submit"].includes(inputType);
    }
    if (tag === "SELECT") {
      const dropdownNavKeys = new Set(["Space", "Enter", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Escape", "Tab"]);
      if (allowDropdownBlur && !dropdownNavKeys.has(keyCode)) {
        activeEl.blur();
        return false;
      }
      return true;
    }
    return false;
  };

  const isSpaceActionControlFocused = (activeEl) => {
    if (!activeEl) return false;
    const tag = (activeEl.tagName || "").toUpperCase();
    if (tag === "BUTTON" || tag === "SUMMARY") return true;
    if (tag === "A" && activeEl.hasAttribute("href")) return true;
    const role = String(activeEl.getAttribute?.("role") || "").toLowerCase();
    if (["button", "checkbox", "radio", "switch", "menuitem", "tab", "option"].includes(role)) {
      return true;
    }
    if (tag === "INPUT") {
      const inputType = String(activeEl.type || "text").toLowerCase();
      return ["checkbox", "radio", "button", "submit", "reset", "file"].includes(inputType);
    }
    return false;
  };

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
      const isSliderInput = (activeEl?.tagName || "").toUpperCase() === "INPUT" && String(activeEl.type || "").toLowerCase() === "range";
      const code = e.code || "";
      if (code === "Space" && isSpaceActionControlFocused(activeEl)) return;
      if (activeEl?.id === "livePlaybackRetryBtn" && code === "Space") return;
      if (activeEl?.id === "playerSplitHandle" && (code === "ArrowLeft" || code === "ArrowRight")) return;
      if (isEditableInputFocused(activeEl, { allowDropdownBlur: true, keyCode: code })) {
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
      if ((e.shiftKey || e.altKey) && code === "ArrowUp") {
        if (isSliderInput) activeEl.blur();
        e.preventDefault();
        e.stopPropagation();
        activeOverlayCtrl.nudgePosition(2.5);
        return;
      }
      if ((e.shiftKey || e.altKey) && code === "ArrowDown") {
        if (isSliderInput) activeEl.blur();
        e.preventDefault();
        e.stopPropagation();
        activeOverlayCtrl.nudgePosition(-2.5);
        return;
      }
      if ((e.shiftKey || e.altKey) && (key === "r" || code === "KeyR")) {
        if (isSliderInput) activeEl.blur();
        e.preventDefault();
        e.stopPropagation();
        activeOverlayCtrl.resetLayout();
        return;
      }
      if (
        e.key === "+" ||
        e.key === "=" ||
        code === "Equal" ||
        code === "NumpadAdd"
      ) {
        if (isSliderInput) activeEl.blur();
        e.preventDefault();
        e.stopPropagation();
        activeOverlayCtrl.adjustScale(0.05);
        return;
      }
      if (
        e.key === "-" ||
        e.key === "_" ||
        code === "Minus" ||
        code === "NumpadSubtract"
      ) {
        if (isSliderInput) activeEl.blur();
        e.preventDefault();
        e.stopPropagation();
        activeOverlayCtrl.adjustScale(-0.05);
        return;
      }
    },
    true
  );

  const jumpToRelativeChapter = (delta) => {
    const rawChapters = Array.isArray(state.liveChapters) ? state.liveChapters : [];
    const sorted = rawChapters
      .map((ch, idx) => ({
        ch,
        idx,
        start: Number(ch?.start_sec),
      }))
      .filter((entry) => Number.isFinite(entry.start) && entry.start >= 0)
      .sort((a, b) => a.start - b.start);
    if (!sorted.length) {
      liveOverlayCtrl.showHud(_tr("hud.chapter.noneToast", "이동할 챕터가 없습니다"));
      return;
    }
    const curSec = Number(video.currentTime || 0);
    let picked = null;
    if (delta < 0) {
      for (let i = sorted.length - 1; i >= 0; i -= 1) {
        if (sorted[i].start < curSec - 1.5) {
          picked = sorted[i];
          break;
        }
      }
      if (!picked) picked = sorted[0];
    } else {
      picked = sorted.find((entry) => entry.start > curSec + 0.5) || sorted[sorted.length - 1];
    }
    jumpLiveVideoTo(picked.start, false);
    const title = typeof getChapterDisplayTitle === "function"
      ? getChapterDisplayTitle(picked.ch, picked.idx)
      : _tr("chapter.numberedDefault", "챕터 {num}", { num: picked.idx + 1 });
    liveOverlayCtrl.showHud(`${delta < 0 ? "⏮" : "⏭"} ${title}`);
  };

  const focusTranscriptSearchShortcut = (inStageFs) => {
    if (inStageFs) {
      if (el("fullscreenTranscriptDock")?.hidden) {
        setFullscreenTranscriptOpen(true);
      } else {
        wakeFullscreenTranscript(0);
      }
    } else if (document.body?.classList?.contains("is-player-wide")) {
      setPlayerWideMode(false);
    }
    const bar = el("liveSearchBar");
    const input = el("liveSearchInput");
    if (bar && input) {
      bar.classList.remove("hidden");
      applyTranscriptSearchFilter();
      input.focus();
      input.select?.();
    }
  };

  const cycleSegmentRepeatShortcut = () => {
    const sel = el("liveSegRepeatSelect");
    if (!sel) return;
    const order = ["1", "2", "3", "0"];
    const curVal = String(sel.value ?? state.shadowing?.repeatCount ?? "1");
    const nextVal = order[(order.indexOf(curVal) + 1) % order.length];
    sel.value = nextVal;
    sel.dispatchEvent(new Event("change"));
    const label =
      nextVal === "0"
        ? _tr("hud.shadow.repeatInfLabel", "무한 반복")
        : _tr("hud.shadow.repeatCountLabel", "{count}회 반복", { count: nextVal });
    liveOverlayCtrl.showHud(_tr("hud.shadow.repeatHudToast", "대사 반복 · {label}", { label }));
  };

  document.addEventListener(
    "keydown",
    (e) => {
      const stageEl = el("liveVideoStage");
      const inStageFs =
        document.fullscreenElement === stageEl ||
        document.fullscreenElement === video ||
        Boolean(stageEl?.classList.contains("is-pseudo-fullscreen")) ||
        Boolean(stageEl?.classList.contains("is-stage-fullscreen"));
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const activeEl = document.activeElement;
      const isSliderInput = (activeEl?.tagName || "").toUpperCase() === "INPUT" && String(activeEl.type || "").toLowerCase() === "range";
      const code = e.code || "";
      if (code === "Space" && isSpaceActionControlFocused(activeEl)) return;
      if (isEditableInputFocused(activeEl, { allowDropdownBlur: true, keyCode: code })) {
        return;
      }

      const key = (e.key || "").toLowerCase();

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
        }
        return;
      }

      if (state.mode !== "player" && !inStageFs) return;
      const openModal = document.querySelector(".modal-backdrop:not(.hidden)");
      if (openModal) return;
      if (isSliderInput) activeEl.blur();

      if (!e.shiftKey && (key === "t" || code === "KeyT")) {
        e.preventDefault();
        e.stopPropagation();
        if (inStageFs) toggleFullscreenTranscript();
        else togglePlayerWideMode();
        return;
      }

      if (!e.shiftKey && (key === "f" || code === "KeyF")) {
        e.preventDefault();
        e.stopPropagation();
        window.__noteKeyboardFullscreenToggle?.();
        liveOverlayCtrl.toggleFullscreen();
        return;
      }

      if (!e.shiftKey && (key === "c" || code === "KeyC")) {
        e.preventDefault();
        e.stopPropagation();
        const chk = el("liveOverlayEnabled");
        if (chk) {
          chk.checked = !chk.checked;
          liveOverlayCtrl.sync();
        }
        return;
      }

      if (!e.shiftKey && (key === "b" || code === "KeyB")) {
        e.preventDefault();
        e.stopPropagation();
        const chk = el("liveOverlayEnabled");
        if (chk && !chk.checked) {
          chk.checked = true;
          chk.dispatchEvent(new Event("change"));
        }
        liveOverlayCtrl.cycleDisplayMode({ showHudNotice: true });
        return;
      }

      if (!e.shiftKey && (key === "d" || code === "KeyD")) {
        e.preventDefault();
        e.stopPropagation();
        const chk = el("liveTtsEnabled");
        if (chk) {
          chk.checked = !chk.checked;
          chk.dispatchEvent(new Event("change"));
          liveOverlayCtrl.showHud(chk.checked ? _tr("hud.tts.onShortcutHud", "AI 더빙 켜짐 (D)") : _tr("hud.tts.offShortcutHud", "AI 더빙 꺼짐 (D)"));
        }
        return;
      }

      if (!e.shiftKey && (key === "v" || code === "KeyV")) {
        e.preventDefault();
        e.stopPropagation();
        const bgmCtrl = ensureBgmPreserver();
        if (bgmCtrl) {
          const nextOn = !bgmCtrl.isEnabled();
          setPreserveBgmMode(nextOn, { fromToggle: true });
          liveOverlayCtrl.showHud(
            nextOn
              ? _tr("hud.bgm.onShortcutHud", "원음 보컬 제거 켜짐 (V)")
              : _tr("hud.bgm.offShortcutHud", "원음 포함 복귀 (V)")
          );
        }
        return;
      }

      if (!e.shiftKey && (e.key === "/" || code === "Slash")) {
        e.preventDefault();
        e.stopPropagation();
        focusTranscriptSearchShortcut(inStageFs);
        return;
      }

      if (!video.getAttribute("src")) return;

      if (code === "Space" || (!e.shiftKey && (key === "k" || code === "KeyK"))) {
        e.preventDefault();
        e.stopPropagation();
        if (typeof window.__toggleLivePlayWithBurst === "function") {
          window.__toggleLivePlayWithBurst({ wakeControlBar: false });
        } else if (video.paused) {
          video.play().catch(() => {});
        } else {
          video.pause();
        }
      } else if ((code === "ArrowUp" || code === "ArrowDown") && !e.shiftKey) {
        e.preventDefault();
        e.stopPropagation();
        adjustLiveVolume(code === "ArrowUp" ? 0.05 : -0.05);
      } else if (e.shiftKey && (code === "ArrowLeft" || code === "ArrowRight")) {
        e.preventDefault();
        e.stopPropagation();
        jumpToRelativeChapter(code === "ArrowLeft" ? -1 : 1);
      } else if (!e.shiftKey && code === "ArrowLeft") {
        e.preventDefault();
        e.stopPropagation();
        jumpLiveVideoTo((video.currentTime || 0) - 5, false);
      } else if (!e.shiftKey && code === "ArrowRight") {
        e.preventDefault();
        e.stopPropagation();
        jumpLiveVideoTo((video.currentTime || 0) + 5, false);
      } else if (!e.shiftKey && (key === "j" || code === "KeyJ")) {
        e.preventDefault();
        e.stopPropagation();
        jumpLiveVideoTo((video.currentTime || 0) - 10, false);
      } else if (!e.shiftKey && (key === "l" || code === "KeyL")) {
        e.preventDefault();
        e.stopPropagation();
        jumpLiveVideoTo((video.currentTime || 0) + 10, false);
      } else if (!e.shiftKey && (key === "z" || code === "KeyZ")) {
        e.preventDefault();
        e.stopPropagation();
        window.__applyLivePlaybackRate?.((video.playbackRate || 1) - 0.1, { showHudNotice: true, wakeControlBar: false });
      } else if (!e.shiftKey && (key === "x" || code === "KeyX")) {
        e.preventDefault();
        e.stopPropagation();
        window.__applyLivePlaybackRate?.((video.playbackRate || 1) + 0.1, { showHudNotice: true, wakeControlBar: false });
      } else if (!e.shiftKey && (key === "s" || code === "KeyS")) {
        e.preventDefault();
        e.stopPropagation();
        window.__applyLivePlaybackRate?.(1.0, { showHudNotice: true, wakeControlBar: false });
      } else if (!e.shiftKey && (key === "m" || code === "KeyM")) {
        e.preventDefault();
        e.stopPropagation();
        toggleLiveMute();
      } else if (!e.shiftKey && (key === "p" || code === "KeyP")) {
        e.preventDefault();
        e.stopPropagation();
        toggleLivePip();
      } else if (e.key === "[" || e.key === "{" || code === "BracketLeft") {
        e.preventDefault();
        e.stopPropagation();
        setAbPointA();
      } else if (e.key === "]" || e.key === "}" || code === "BracketRight") {
        e.preventDefault();
        e.stopPropagation();
        setAbPointB();
      } else if (e.key === "\\" || e.key === "|" || code === "Backslash") {
        if (state.abLoop?.a !== null || state.abLoop?.b !== null) {
          e.preventDefault();
          e.stopPropagation();
          clearAbLoop();
        }
      } else if (e.key === "," || e.key === "<" || code === "Comma" || code === "PageUp") {
        e.preventDefault();
        e.stopPropagation();
        jumpToRelativeSegment(-1);
      } else if (e.key === "." || e.key === ">" || code === "Period" || code === "PageDown") {
        e.preventDefault();
        e.stopPropagation();
        jumpToRelativeSegment(1);
      } else if (!e.shiftKey && (key === "r" || code === "KeyR")) {
        e.preventDefault();
        e.stopPropagation();
        replayCurrentSegment();
      } else if (!e.shiftKey && (key === "n" || code === "KeyN")) {
        e.preventDefault();
        e.stopPropagation();
        cycleSegmentRepeatShortcut();
      } else if (!e.shiftKey && (key === "u" || code === "KeyU")) {
        e.preventDefault();
        e.stopPropagation();
        const chk = el("liveSegAutoPauseChk");
        if (chk) {
          chk.checked = !chk.checked;
          chk.dispatchEvent(new Event("change"));
        }
      } else if (!e.shiftKey && e.key >= "0" && e.key <= "9") {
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
    if (videoEl.dataset.h264FallbackApplied === "1") return false;
    const rawSrc = videoEl.getAttribute("src") || "";
    if (!rawSrc.startsWith("/api/media/preview") || rawSrc.includes("force_h264=1")) return false;
    videoEl.dataset.h264FallbackApplied = "1";
    const mediaPath = String(getPathFn() || "").trim();
    const resumeTime = Number(videoEl.currentTime || 0);
    const wasPlaying = !videoEl.paused;
    const sep = rawSrc.includes("?") ? "&" : "?";
    const nextSrc = `${rawSrc}${sep}force_h264=1`;
    const statusEl = typeof getStatusElFn === "function" ? getStatusElFn() : null;

    if (statusEl) statusEl.textContent = _tr("player.compatTranscoding", "영상 호환 형식으로 변환 중…");
    if (!mediaPath) {
      applyConvertedSrc(nextSrc, resumeTime, wasPlaying);
      return true;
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
            statusEl.textContent = info.message || _tr("player.compatH264Busy", "H.264 호환 변환 중...");
          }
          await sleep(500);
          const sRes = await fetch(statUrl);
          if (!sRes.ok) break;
          info = await sRes.json();
        }
        if (statusEl && info.state === "ready") {
          statusEl.textContent = _tr("player.compatH264Ready", "H.264/AAC 호환 스트림 준비 완료");
        }
      }
    } catch {
      // 비동기 상태 폴백 실패 시 직접 요청으로 이어서 처리
    }
    applyConvertedSrc(nextSrc, resumeTime, wasPlaying);
    return true;
  };
  videoEl.addEventListener("error", async () => {
    const source = videoEl.getAttribute("src");
    if (await triggerH264Retry()) return;
    if (videoEl !== livePlaybackFeedback?.video || !source || source !== videoEl.getAttribute("src")
      || !videoEl.error || videoEl.error.code === 1 || isYouTubeUrl(state.liveVideoPath)) return;
    const message = videoEl.error.code === 4
      ? _tr("player.videoFormatErr", "이 영상 형식을 재생할 수 없습니다.")
      : _tr("player.videoReadErr", "영상 파일을 읽지 못했습니다.");
    livePlaybackFeedback.showLoadFailure(message, () => {
      videoEl.load();
      livePlaybackFeedback.request();
    });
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
if (el("videoPreview")) {
  bindVideoCodecFallback(el("videoPreview"), () => state.activeVideoPath, () => el("statusMessage"));
}

el("tabPlayerBtn")?.addEventListener("click", () => switchMode("player"));
el("tabBatchBtn")?.addEventListener("click", () => switchMode("batch"));
if (el("tabSettingsBtn")) {
  el("tabSettingsBtn").addEventListener("click", () => {
    const modal = el("settingsModal");
    if (modal && !modal.classList.contains("hidden")) closeSettingsModal();
    else openSettingsModal();
  });
}
if (el("playerSettingSummaryBtn")) {
  el("playerSettingSummaryBtn").addEventListener("click", () => openSettingsModal("subtitles"));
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
    setSettingsModalTab(btn.dataset.settingsTab);
  });
  const panel = document.querySelector(`[data-settings-panel="${btn.dataset.settingsTab}"]`);
  if (panel) {
    btn.id ||= "settingsTab-" + btn.dataset.settingsTab;
    panel.id ||= "settingsPanel-" + btn.dataset.settingsTab;
    btn.setAttribute("aria-controls", panel.id);
    panel.setAttribute("aria-labelledby", btn.id);
  }
});
document.querySelector(".settings-topbar-tabs")?.addEventListener("keydown", event => {
  if (!["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
  const tabs = [...event.currentTarget.querySelectorAll("[data-settings-tab]:not([hidden])")];
  const current = tabs.indexOf(document.activeElement);
  if (current < 0) return;
  event.preventDefault();
  event.stopPropagation();
  const offset = ["ArrowUp", "ArrowLeft"].includes(event.key) ? -1 : 1;
  const index = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 :
    (current + offset + tabs.length) % tabs.length;
  tabs[index].click();
  tabs[index].focus();
});

document.querySelectorAll("#settingsPipelineStrip [data-pipe-focus]").forEach((chip) => {
  chip.addEventListener("click", () => {
    const focusId = chip.dataset.pipeFocus;
    setSettingsModalTab(focusId === "settingsPipeTtsCard" ? "dubbing" : "advanced");
    focusSettingsPipelineCard(focusId);
  });
});
if (el("settingsOpenModelsBtn")) {
  el("settingsOpenModelsBtn").addEventListener("click", openModelManagerModal);
}

// 일괄 자막 폐기 후에도 DOM이 남아있는 경우만 선택적으로 바인딩
if (el("asrPreset") && typeof updatePresetDescription === "function") {
  el("asrPreset").addEventListener("change", updatePresetDescription);
}
if (el("translatorBackend") && typeof updateTranslatorFields === "function") {
  el("translatorBackend").addEventListener("change", updateTranslatorFields);
}
if (el("startBtn") && typeof startJob === "function") {
  el("startBtn").addEventListener("click", () => startJob());
}
if (el("startRawExtractBtn") && typeof startJob === "function") {
  el("startRawExtractBtn").addEventListener("click", () => startJob({ forcePassthrough: true }));
}
if (el("cancelBtn") && typeof cancelJob === "function") {
  el("cancelBtn").addEventListener("click", cancelJob);
}
if (el("browseBtn")) {
  el("browseBtn").addEventListener("click", () =>
    browseLocalVideo("videoPathInput", el("browseBtn"), attachVideoSource)
  );
}
if (el("batchMuxNowBtn") && typeof muxBatchCurrentJob === "function") {
  el("batchMuxNowBtn").addEventListener("click", muxBatchCurrentJob);
}
if (el("saveEditedBtn") && typeof saveEdited === "function") {
  el("saveEditedBtn").addEventListener("click", saveEdited);
}
if (el("dropZone") && typeof bindFileDropZone === "function") {
  bindFileDropZone(
    el("dropZone"),
    (path, _filename, uploadedList) => {
      const paths = (uploadedList || []).map((u) => u.path).filter(Boolean);
      if ((paths.length > 1 || state.batchQueueItems.length > 0) && typeof expandAndAddSourcesToQueue === "function") {
        expandAndAddSourcesToQueue(paths);
      } else if (path && typeof attachVideoSource === "function") {
        if (el("videoPathInput")) el("videoPathInput").value = path;
        attachVideoSource(path);
      }
    },
    { allowMultiple: true }
  );
}
batchOverlayCtrl?.bindEvents();

// Phase 2 & 설정 모달 바인딩
const onPlayerSettingChanged = (suggestedScope = null) => {
  state.liveModelDirty = true;
  _settingsModalDirty = true;
  if (suggestedScope === "full_asr" || (suggestedScope === "retranslate_only" && !_settingsModalLastReapplyScope)) {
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
    }
  }
  updatePlayerPresetDescription();
  onPlayerSettingChanged("full_asr");
});
el("playerAutoSmartJaPreset")?.addEventListener("change", async () => {
  const jaPreset = el("playerAutoSmartJaPreset")?.value || "accurate_v3";
  renderAutoRoutingBar();
  try {
    const res = await fetch("/api/system/auto-routing", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ja_preset: jaPreset }),
    });
    const data = await res.json();
    if (res.ok && data?.auto_routing) {
      state.autoRouting = data.auto_routing;
      renderAutoRoutingBar();
      showToast(
        _tr("toast.autoJaChangedTitle", "자동 스마트 일본어 모델 변경"),
        _tr("toast.autoJaChangedBody", "일본어 감지 시 {label}로 자동 선택됩니다.", { label: data.auto_routing.ja_label })
      );
    }
  } catch {
    // 네트워크 일시 오류 무시
  }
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
    const asrMeta = findCatalogModelByPreset(preset);
    if (asrMeta && asrMeta.installed === false) {
      const asrLocTitle = (window.SnapI18n?.localizeModel ? window.SnapI18n.localizeModel(asrMeta).title : asrMeta.title) || preset;
      showToast(
        _tr("modelMgr.uninstalledToastTitle", "{title} — 미설치 모델", { title: asrLocTitle }),
        _tr("modelMgr.uninstalledToastBody", "모델 관리 창에서 먼저 다운로드한 뒤 선택해 주세요."),
        true
      );
      closeAllToolbarDropdowns();
      if (typeof openModelManagerModal === "function") openModelManagerModal();
      return;
    }
    if (el("playerSourceLang")) el("playerSourceLang").value = lang;
    if (el("playerAsrPreset") && state.presets?.[preset]) {
      el("playerAsrPreset").value = preset;
      renderPresetOptions();
    }
    updatePlayerPresetDescription();
    onPlayerSettingChanged("full_asr");
  });
});
document.querySelectorAll("[data-translation-profile]").forEach((btn) => {
  btn.addEventListener("click", () => {
    applyTranslationProfile(btn.dataset.translationProfile || "");
  });
});
el("quickPlayerSourceLang")?.addEventListener("change", (event) => {
  el("playerSourceLang").value = event.target.value;
  el("playerSourceLang").dispatchEvent(new Event("change"));
});
el("playerTargetLang")?.addEventListener("change", (event) => {
  if (String(event.target.value || "").trim().toLowerCase() === "auto") {
    delete event.target.dataset.explicit;
  } else {
    event.target.dataset.explicit = "true";
    if (el("playerKoreanForeignEnabled")) el("playerKoreanForeignEnabled").checked = false;
  }
  syncKoreanForeignUiDisabledState();
  onPlayerSettingChanged("retranslate_only");
});
el("settingsPlayerTargetLang")?.addEventListener("change", event => {
  const output = el("playerTargetLang");
  if (!output) return;
  output.value = event.target.value;
  output.dispatchEvent(new Event("change"));
});
document.querySelectorAll("[data-register-choice]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const nextReg = btn.dataset.registerChoice || "auto";
    if (el("playerPreferredRegister")) el("playerPreferredRegister").value = nextReg;
    onPlayerSettingChanged("retranslate_only");
  });
});
document.querySelectorAll("[data-quick-source]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const val = btn.dataset.quickSource || "asr";
    if (el("playerPreferSubtitles")) el("playerPreferSubtitles").checked = val === "sidecar";
    if (el("playerPreferHardsubOcr")) el("playerPreferHardsubOcr").checked = val === "hardsub_ocr";
    onPlayerSettingChanged("full_asr");
  });
});
el("quickTtsEnabledChk")?.addEventListener("change", () => {
  if (!el("liveTtsEnabled")) return;
  el("liveTtsEnabled").checked = Boolean(el("quickTtsEnabledChk").checked);
  el("liveTtsEnabled").dispatchEvent(new Event("change"));
});
["quickTtsPreserveBgmChk", "liveHudTtsPreserveBgmChk", "settingsTtsPreserveBgmChk"].forEach((id) => {
  el(id)?.addEventListener("change", (evt) => {
    setPreserveBgmMode(Boolean(evt.target?.checked), { fromToggle: true });
  });
});
el("liveBgmStatusChip")?.addEventListener("click", () => {
  if (el("liveBgmStatusChip")?.disabled) return;
  setPreserveBgmMode(!ensureBgmPreserver()?.isEnabled(), { fromToggle: false });
});
document.querySelectorAll("[data-bgm-mode]").forEach((btn) => {
  btn.addEventListener("click", (evt) => {
    evt.stopPropagation();
    const wantsBgm = (btn.dataset.bgmMode || "original") === "bgm_only";
    setPreserveBgmMode(wantsBgm, { fromToggle: true });
  });
});
syncPreserveBgmControls();
document.querySelectorAll("[data-quick-tts-engine]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const eng = normalizeTtsEngineChoice(btn.dataset.quickTtsEngine);
    if (eng === "qwen3" || eng === "qwen3_clone") {
      if (!isTtsEngineAvailable(eng)) await refreshModelsState();
      const meta = findCatalogModelByPreset(eng);
      if (meta && (meta.installed === false || meta.runtime_ready === false)) {
        const metaLocTitle = (window.SnapI18n?.localizeModel ? window.SnapI18n.localizeModel(meta).title : meta.title) || eng;
        const missingNote = meta.installed === false
          ? _tr("toast.ttsMissingInstall", "모델 관리 창에서 먼저 설치한 뒤 선택해 주세요.")
          : _tr("toast.ttsMissingRuntime", "Qwen3-TTS 격리 런타임(qwen_tts_venv)이 없어 실행할 수 없습니다.");
        showToast(_tr("toast.ttsUnavailableTitle", "{title} — 사용 불가", { title: metaLocTitle }), missingNote, true);
        closeAllToolbarDropdowns();
        if (typeof openModelManagerModal === "function") openModelManagerModal();
        return;
      }
    }
    if (!el("liveTtsEngine")) return;
    el("liveTtsEngine").value = eng;
    el("liveTtsEngine").dispatchEvent(new Event("change"));
  });
});
el("quickTtsVoiceSelect")?.addEventListener("change", () => {
  if (!el("liveTtsVoice")) return;
  el("liveTtsVoice").value = el("quickTtsVoiceSelect").value;
  el("liveTtsVoice").dispatchEvent(new Event("change"));
});
el("quickTtsSpeedSelect")?.addEventListener("change", () => {
  if (!el("liveTtsSpeed")) return;
  el("liveTtsSpeed").value = el("quickTtsSpeedSelect").value;
  el("liveTtsSpeed").dispatchEvent(new Event("change"));
});
el("quickTtsTestBtn")?.addEventListener("click", (e) => {
  e.stopPropagation();
  void runTtsVoiceTestSample(el("quickTtsTestBtn"));
});
el("quickOpenModelsBtn")?.addEventListener("click", () => {
  closeAllToolbarDropdowns();
  if (typeof openModelManagerModal === "function") {
    openModelManagerModal();
  } else {
    el("modelManagerBtn")?.click();
  }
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
const onGenderVoicePresetChanged = () => {
  const prevPrefs = loadTtsPrefs();
  const nextFemale = normalizeFemaleVoicePreset(el("settingsFemaleVoicePreset")?.value);
  const nextMale = normalizeMaleVoicePreset(el("settingsMaleVoicePreset")?.value);
  saveTtsPrefs({ ...prevPrefs, femaleVoice: nextFemale, maleVoice: nextMale });
  if (liveTtsDubber && typeof liveTtsDubber.updateConfig === "function") {
    liveTtsDubber.updateConfig({ femaleVoiceId: nextFemale, maleVoiceId: nextMale });
  }
  syncSettingsTtsMirrors();
};
el("settingsFemaleVoicePreset")?.addEventListener("change", onGenderVoicePresetChanged);
el("settingsMaleVoicePreset")?.addEventListener("change", onGenderVoicePresetChanged);
el("settingsTtsSpeed")?.addEventListener("change", () => {
  if (!el("liveTtsSpeed")) return;
  el("liveTtsSpeed").value = el("settingsTtsSpeed").value;
  el("liveTtsSpeed").dispatchEvent(new Event("change"));
});
el("settingsTtsTestBtn")?.addEventListener("click", (e) => {
  e.stopPropagation();
  void runTtsVoiceTestSample(el("settingsTtsTestBtn"));
});

el("settingsDevDiagnosticsDetails")?.addEventListener("toggle", () => {
  syncMinimalHudAndDevDiagnostics();
});
el("quickOpenFullSettingsBtn")?.addEventListener("click", () => {
  openSettingsModal("subtitles");
});
el("quickOpenAdvancedSettingsBtn")?.addEventListener("click", () => {
  openSettingsModal("advanced");
});
el("liveHudOpenAppearanceSettings")?.addEventListener("click", () => {
  el("liveHudCaptionCloseBtn")?.click();
  openSettingsModal("appearance");
});
el("liveHudOpenDubbingSettings")?.addEventListener("click", () => {
  el("liveHudTtsCloseBtn")?.click();
  openSettingsModal("dubbing");
});

const reapplyCurrentVideoFromSettings = async (forcedScope = null) => {
  const pathVal = state.liveVideoPath;
  if (!pathVal) {
    showToast(_tr("toast.selectVideoFirst", "영상을 먼저 선택해 주세요"), "", true);
    return;
  }
  const scope = forcedScope || _settingsModalLastReapplyScope;
  if (!scope) return;
  if (state.liveStarting || state.liveResolving) {
    showToast(_tr("toast.videoPreparingTitle", "영상 준비 중"), _tr("toast.videoPreparingBody", "준비가 끝난 뒤 다시 적용해 주세요."));
    return;
  }
  const preferSrc = Boolean(el("playerPreferSubtitles")?.checked || el("playerPreferHardsubOcr")?.checked);
  closeAllToolbarDropdowns();
  closeSettingsModal();
  await startLiveSession({
    videoPath: pathVal,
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
  if (el("playerTargetLang")) {
    el("playerTargetLang").value = el("playerTargetLang").options && [...el("playerTargetLang").options].some(o => o.value === "auto")
      ? "auto"
      : resolveDefaultTargetLang();
    delete el("playerTargetLang").dataset.explicit;
  }
  if (el("playerAutoLangPreset")) el("playerAutoLangPreset").checked = true;
  if (el("playerAsrPreset")) el("playerAsrPreset").value = getRecommendedPresetForLang("auto");
  if (el("playerTranslatorBackend")) el("playerTranslatorBackend").value = "llm_local";
  state.localLlmModel = state.defaultLocalLlmModel;
  state.liveModelDirty = true;
  renderLocalModelOptions();
  if (el("playerUseSavedState")) el("playerUseSavedState").checked = true;
  if (el("playerYoutubeTrackPolicy")) el("playerYoutubeTrackPolicy").value = "auto";
  if (el("playerPreferSubtitles")) el("playerPreferSubtitles").checked = false;
  if (el("playerPreferHardsubOcr")) el("playerPreferHardsubOcr").checked = false;
  if (el("playerAutoGlossary")) el("playerAutoGlossary").checked = true;
  if (el("playerReflectionPass")) el("playerReflectionPass").checked = false;
  if (el("playerSelectiveReflection")) el("playerSelectiveReflection").checked = true;
  if (el("playerPreferredRegister")) el("playerPreferredRegister").value = "auto";
  if (el("playerKoreanForeignEnabled")) el("playerKoreanForeignEnabled").checked = false;
  if (el("playerKoreanForeignLang")) el("playerKoreanForeignLang").value = "en";
  syncKoreanForeignUiDisabledState();
  if (el("playerSummaryLangMode")) el("playerSummaryLangMode").value = "fixed";
  if (el("playerSummaryFixedLang")) el("playerSummaryFixedLang").value = "ko";
  syncSummaryLangUiDisabledState();
  applySubtitleColorSettings(DEFAULT_SUBTITLE_TRANSLATED_COLOR, true);
  applyPlayerDisplaySettings({});
  liveOverlayCtrl.resetSizes();
  if (el("playerGlossary")) el("playerGlossary").value = "";
  renderPresetOptions();
  updatePlayerTranslatorFields();
  updatePlayerPresetDescription();
  syncBufferModeSelection();
  onPlayerSettingChanged("full_asr");
  liveOverlayCtrl.sync();
  syncLiveSpeakerBadges();
  showToast(_tr("toast.resetSettingsTitle", "플레이어 설정 초기화"), _tr("toast.resetSettingsBody", "권장 기본값으로 복원했습니다."));
});
el("playerTranslatorBackend").addEventListener("change", () => {
  updatePlayerTranslatorFields();
  onPlayerSettingChanged("retranslate_only");
});
el("playerUseSavedState").addEventListener("change", () => onPlayerSettingChanged());
el("playerYoutubeTrackPolicy")?.addEventListener("change", () => savePlayerSettings());
el("liveAutoPolicyDismissBtn")?.addEventListener("click", (evt) => {
  evt.stopPropagation();
  hideAutoPolicyChip();
});
el("liveAutoPolicyChip")?.addEventListener("mouseenter", () => {
  if (_autoPolicyChipTimer) {
    clearTimeout(_autoPolicyChipTimer);
    _autoPolicyChipTimer = null;
  }
});
el("liveAutoPolicyChip")?.addEventListener("mouseleave", () => {
  if (!el("liveAutoPolicyChip")?.classList.contains("hidden")) {
    scheduleAutoPolicyChipHide(4000);
  }
});
el("playerLlmBaseUrl").addEventListener("change", () => onPlayerSettingChanged("retranslate_only"));
el("playerLlmModel").addEventListener("change", () => onPlayerSettingChanged("retranslate_only"));
el("playerGlossary")?.addEventListener("change", () => onPlayerSettingChanged("retranslate_only"));
el("playerAutoGlossary")?.addEventListener("change", () => onPlayerSettingChanged("retranslate_only"));
el("playerReflectionPass")?.addEventListener("change", () => onPlayerSettingChanged("retranslate_only"));
el("playerSelectiveReflection")?.addEventListener("change", () => onPlayerSettingChanged("retranslate_only"));
el("playerPreferSubtitles")?.addEventListener("change", () => onPlayerSettingChanged("full_asr"));
el("playerPreferHardsubOcr")?.addEventListener("change", () => onPlayerSettingChanged("full_asr"));
el("playerHardsubBand")?.addEventListener("change", () => onPlayerSettingChanged("full_asr"));
el("playerPreferredRegister")?.addEventListener("change", () => onPlayerSettingChanged("retranslate_only"));
el("playerKoreanForeignEnabled")?.addEventListener("change", () => {
  if (el("playerTargetLang")) {
    delete el("playerTargetLang").dataset.explicit;
    el("playerTargetLang").value = el("playerTargetLang").options && [...el("playerTargetLang").options].some(o => o.value === "auto")
      ? "auto"
      : resolveDefaultTargetLang();
  }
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
el("playerSubBgOpacity")?.addEventListener("input", (e) => {
  applySubtitleStyleSettings(e.target.value);
  savePlayerSettings();
});
el("settingsShowBgmStatusChip")?.addEventListener("change", () => {
  syncPreserveBgmControls();
  savePlayerSettings();
});
document.querySelectorAll(".sub-style-chip[data-sub-outline]").forEach((btn) => {
  btn.addEventListener("click", () => {
    applySubtitleStyleSettings(null, btn.dataset.subOutline);
    savePlayerSettings();
  });
});
document.querySelectorAll(".sub-font-chip[data-sub-font]").forEach((btn) => {
  btn.addEventListener("click", () => {
    applySubtitleFontSetting(btn.dataset.subFont);
    savePlayerSettings();
  });
});
el("liveHudSubFontSelect")?.addEventListener("change", (e) => {
  applySubtitleFontSetting(e.target?.value);
  savePlayerSettings();
});
document.querySelectorAll(".sub-style-chip[data-sub-size-preset]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const pct = Math.round(Number(btn.dataset.subSizePreset || 100));
    const slider = el("liveSubSizeSlider");
    if (slider) {
      slider.value = String(pct);
      slider.dispatchEvent(new Event("input", { bubbles: true }));
    }
    syncSubSizePresetButtons();
  });
});
el("liveSubSizeSlider")?.addEventListener("input", () => {
  syncSubSizePresetButtons();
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
    badge.dataset.points = a !== null && b !== null ? "both" : a !== null ? "start" : "end";
    badge.title = badge.textContent;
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
  liveOverlayCtrl?.showHud?.(_tr("hud.ab.setAToast", "구간 시작 A: {clock}", { clock: formatClock(state.abLoop.a) }));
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
  liveOverlayCtrl?.showHud?.(
    _tr("hud.ab.setBToast", "구간 반복: {a} ↔ {b}", {
      a: formatClock(state.abLoop.a),
      b: formatClock(state.abLoop.b),
    })
  );
  if (video && state.abLoop.a !== null && (video.currentTime || 0) >= state.abLoop.b) {
    video.currentTime = state.abLoop.a;
    syncPairedAudioNow(!video.paused, true);
  }
}

function clearAbLoop({ silent = false } = {}) {
  const hadActiveLoop =
    state.abLoop?.a !== null && state.abLoop?.a !== undefined
      ? true
      : state.abLoop?.b !== null && state.abLoop?.b !== undefined;
  state.abLoop = { a: null, b: null };
  syncAbLoopUi();
  if (!silent && hadActiveLoop) {
    liveOverlayCtrl?.showHud?.(_tr("hud.ab.clearedToast", "A-B 구간 반복 해제"));
  }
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
  btn.textContent = _tr("glossary.extractingBtn", "⏳ 추출 중...");
  if (hint) hint.textContent = _tr("glossary.extractingHint", "제목·기존 자막·초기 대사에서 고유명사를 추출하고 있습니다...");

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
    if (!res.ok) throw new Error(data.detail || _tr("glossary.extractFailErr", "용어집 자동 추출 실패"));

    textarea.value = data.glossary_text || textarea.value;
    if (isPlayer) savePlayerSettings();
    if (hint) {
      const ctxHint = data.source_hint || _tr("glossary.contextFallback", "컨텍스트");
      hint.textContent =
        data.added_count > 0
          ? _tr("glossary.extractAddedHint", "{src} 기준 {count}개 용어 추가 완료", { src: ctxHint, count: data.added_count })
          : _tr("glossary.extractNoneHint", "검토 완료 ({src}) · 새로 추가할 고유명사가 없습니다.", { src: ctxHint });
    }
  } catch (err) {
    if (hint) hint.textContent = _tr("glossary.extractErrHint", "추출 안내: {msg}", { msg: err.message || err });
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

const SMART_OPEN_MODE_STORAGE_KEY = "snapplayer.smart_open_mode";

function loadSmartOpenMode() {
  try {
    const val = window.localStorage.getItem(SMART_OPEN_MODE_STORAGE_KEY) || "smart";
    return val === "browse" || val === "paste" ? val : "smart";
  } catch {
    return "smart";
  }
}

function saveSmartOpenMode(mode) {
  const safe = mode === "browse" || mode === "paste" ? mode : "smart";
  try {
    window.localStorage.setItem(SMART_OPEN_MODE_STORAGE_KEY, safe);
  } catch {
    // ignore
  }
  return safe;
}

function syncSmartOpenButtonUi(mode = loadSmartOpenMode()) {
  const labelEl = el("playerSmartOpenLabel");
  const mainBtn = el("playerSmartOpenBtn");
  const meta = {
    smart: {
      label: _tr("topbar.open.smartLabel", "열기 · 붙여넣기"),
      title: _tr(
        "topbar.open.smartTitle",
        "클립보드에 새 유튜브 링크·경로가 있으면 바로 붙여넣어 재생하고, 없으면 파일 열기 창을 엽니다 (Ctrl+V)"
      ),
    },
    browse: {
      label: _tr("topbar.open.browseLabel", "영상 열기"),
      title: _tr(
        "topbar.open.browseTitle",
        "클릭 시 로컬 영상 파일 열기 창을 엽니다 (▾ 메뉴에서 붙여넣기·모드 전환 가능)"
      ),
    },
    paste: {
      label: _tr("topbar.open.pasteLabel", "링크 붙여넣기"),
      title: _tr(
        "topbar.open.pasteTitle",
        "클릭 시 클립보드 링크·경로를 즉시 붙여넣어 재생합니다 (▾ 메뉴에서 열기·모드 전환 가능)"
      ),
    },
  }[mode] || {
    label: _tr("topbar.open.smartLabel", "열기 · 붙여넣기"),
    title: _tr("topbar.open.smartTitle", "클립보드 링크 자동 감지 또는 파일 열기"),
  };
  if (labelEl) labelEl.textContent = meta.label;
  if (mainBtn) mainBtn.title = meta.title;
  document.querySelectorAll("[data-smart-open-mode]").forEach((opt) => {
    const active = opt.dataset.smartOpenMode === mode;
    opt.classList.toggle("is-active", active);
    opt.setAttribute("aria-checked", active ? "true" : "false");
  });
}

async function readClipboardRawTextSafe() {
  // 1) 독립 데스크톱 창 브릿지(권한 팝업 없음)
  if (typeof window.pywebview?.api?.read_clipboard === "function") {
    try {
      const nativeRes = await window.pywebview.api.read_clipboard();
      if (nativeRes?.ok) {
        return String(nativeRes.text || "");
      }
    } catch {
      // 로컬 서버 클립보드 API 폴백
    }
  }

  // 2) 로컬 서버 OS 클립보드 읽기(브라우저 권한 팝업 없음)
  try {
    const res = await fetch("/api/system/clipboard");
    if (res.ok) {
      const data = await res.json();
      if (data?.ok) {
        return String(data.text || "");
      }
    }
  } catch {
    // 무시
  }

  // 3) 로컬 API 불가 시에도 이미 'granted' 권한일 때만 navigator.clipboard.readText 사용 (팝업 차단)
  if (navigator.clipboard && typeof navigator.clipboard.readText === "function") {
    try {
      const perm = await navigator.permissions?.query?.({ name: "clipboard-read" });
      if (perm?.state === "granted") {
        return String((await navigator.clipboard.readText()) || "");
      }
    } catch {
      // 권한 팝업을 띄우지 않기 위해 폴백 종료
    }
  }
  return "";
}

function setupYouTubeClipboardPreview() {
  const panel = el("youtubeClipboardPreview");
  const preference = el("settingsClipboardYoutubePreview");
  const feature = window.SnapPlayerClipboardYouTube;
  if (!panel || !preference || !feature) return;
  const desktop = new URLSearchParams(window.location.search).get("desktop") === "1" || Boolean(window.pywebview?.api);
  el("settingsClipboardYoutubeRow")?.classList.toggle("hidden", !desktop);
  el("settingsClipboardRemotePrepareRow")?.classList.toggle("hidden", !desktop);
  el("settingsClipboardDesktopNoticeRow")?.classList.toggle("hidden", !desktop);
  if (!desktop) return;

  const canOpen = () => state.mode === "player" && !state.liveStarting && !state.liveResolving
    && !document.fullscreenElement && !el("liveVideoStage")?.classList.contains("is-pseudo-fullscreen")
    && !document.querySelector(".modal-backdrop:not(.hidden), dialog[open]");
  youtubeClipboardPreview = feature.bind({
    panel,
    title: el("youtubeClipboardTitle"),
    detail: el("youtubeClipboardDetail"),
    progress: el("youtubeClipboardProgress"),
    thumbnail: el("youtubeClipboardThumb"),
    openButton: el("youtubeClipboardOpen"),
    dismissButton: el("youtubeClipboardDismiss"),
    preference,
    remotePreference: el("settingsClipboardRemotePrepare"),
    desktopPreference: el("settingsClipboardDesktopNotice"),
    pendingButton: el("playerPendingClipboardBtn"),
    read: async () => {
      const result = await window.pywebview.api.read_clipboard();
      return result?.ok ? String(result.text || "") : null;
    },
    canRead: () => !document.body.inert && typeof window.pywebview?.api?.read_clipboard === "function",
    canShow: () => {
      const focused = document.activeElement;
      return !document.hidden && document.hasFocus() && canOpen()
        && !focused?.isContentEditable && !["INPUT", "TEXTAREA", "SELECT"].includes(focused?.tagName);
    },
    canOpen,
    updateNotice: (notice) => window.pywebview?.api?.update_clipboard_notice?.(notice),
    takeNoticeAction: () => window.pywebview?.api?.take_clipboard_notice_action?.(),
    currentPath: () => state.liveVideoPath,
    open: (url) => {
      closeAllToolbarDropdowns();
      void loadAndStartLiveVideo(url, { forceReplace: true });
    },
  });
}

function setupLanguagePreferences() {
  const i18n = window.SnapI18n;
  if (!i18n) return;
  const uiLangSel = el("settingsUiLang");
  const ytTitleSel = el("settingsYoutubeTitleMode");
  if (uiLangSel) {
    uiLangSel.value = i18n.getUiLangPreference();
    uiLangSel.addEventListener("change", () => {
      i18n.setUiLang(uiLangSel.value);
    });
  }
  if (ytTitleSel) {
    ytTitleSel.value = i18n.getYoutubeTitleMode();
    ytTitleSel.addEventListener("change", () => {
      i18n.setYoutubeTitleMode(ytTitleSel.value);
    });
  }
  window.addEventListener("snapplayer:langchange", () => {
    const output = el("playerTargetLang");
    if (output && output.dataset.explicit !== "true") {
      output.value = output.options && [...output.options].some(o => o.value === "auto") ? "auto" : resolveDefaultTargetLang();
    }
    if (el("liveTtsVoice")) {
      populateTtsVoiceOptions(el("liveTtsVoice"), el("liveTtsEngine")?.value || "supertonic", el("liveTtsVoice").value || "auto");
    }
    renderTtsEngineOptions();
    syncSettingsControlMirrors();
    syncSettingsReapplyBar();
    updateAboutRuntimeInfo();
    updatePlayerPresetDescription();
    updatePlayerSettingSummary();
    syncModelInstallBadges();
    syncLiveMediaMetaBar();
    syncSmartOpenButtonUi();
    syncPlayerWorkAction();
    syncMinimalHudAndDevDiagnostics();
    syncPreserveBgmControls();
    window.__snapplayerSyncHudControls?.();
    syncMuteButtonUI?.();
    syncLiveCountPill?.();
    syncLiveUndoButtonUI?.();
    syncLiveSaveButtonUI?.();
    syncShadowingBadge?.();
    syncTtsMixerUI?.();
    syncPlaylistBarUI?.();
    syncBufferHoverTooltip?.();
    renderAutoRoutingBar?.();
    liveOverlayCtrl?.syncSizeUi?.();
    liveOverlayCtrl?.sync?.();
    if (!el("recentVideosMenu")?.classList.contains("hidden")) {
      renderRecentVideosMenu?.();
    }
    if (typeof syncBatchSourceModeUI === "function") {
      syncBatchSourceModeUI();
    }
    if (el("liveStatusText")) {
      const activeStatus = el("liveStatusPill")?.dataset?.status || (state.liveCompleted ? "completed" : state.liveSessionId ? "streaming" : "idle");
      el("liveStatusText").textContent = formatLiveStatusLabel(activeStatus);
    }
    updateLiveSubtitleSourceBar({
      kind: state.liveSubtitleSourceKind || "",
      label: state.liveSubtitleSourceLabel || "",
      restoredFromSave: Boolean(state.liveRestoredFromSave),
    });
    if (typeof renderLocalModelOptions === "function" && state.modelsData) {
      renderLocalModelOptions();
    }
    const activeTabTitle = document.querySelector("[data-settings-tab].is-active")?.textContent?.trim();
    if (activeTabTitle && el("settingsPageTitle")) {
      el("settingsPageTitle").textContent = activeTabTitle;
    }
    if (typeof liveSummaryCtrl?.render === "function") {
      liveSummaryCtrl.render();
    }
    if (typeof batchSummaryCtrl?.render === "function") {
      batchSummaryCtrl.render();
    }
  });
  i18n.apply(document);
  const output = el("playerTargetLang");
  if (output && output.dataset.explicit !== "true") {
    output.value = output.options && [...output.options].some(o => o.value === "auto") ? "auto" : resolveDefaultTargetLang();
  }
  syncSettingsControlMirrors();
}

const STARTUP_VIEW_STORAGE_KEY = "snapplayer.startupView.v1";

function getStartupViewPreference() {
  try {
    const saved = String(localStorage.getItem(STARTUP_VIEW_STORAGE_KEY) || "player").trim();
    return saved === "youtube" ? "youtube" : "player";
  } catch {
    return "player";
  }
}

function setupStartupViewPreferences() {
  const sel = el("settingsStartupView");
  if (!sel) return;
  sel.value = getStartupViewPreference();
  sel.addEventListener("change", () => {
    const next = sel.value === "youtube" ? "youtube" : "player";
    try {
      localStorage.setItem(STARTUP_VIEW_STORAGE_KEY, next);
    } catch {}
  });
}

setupLanguagePreferences();
setupStartupViewPreferences();
setupYouTubeClipboardPreview();

function triggerLocalVideoBrowse(triggerBtn = null) {
  closeAllToolbarDropdowns();
  const targetBtn = triggerBtn || el("playerSmartOpenBtn") || el("playerBrowseBtn");
  browseLocalVideo("playerVideoPath", targetBtn, (path) => {
    loadAndStartLiveVideo(path, { forceReplace: true });
  });
}

async function pasteAndStartLiveVideo() {
  closeAllToolbarDropdowns();
  const btn = el("playerSmartOpenBtn") || el("playerPastePlayBtn");
  const labelSpan = btn?.querySelector("#playerSmartOpenLabel") || btn?.querySelector("span");
  const prevLabel = labelSpan?.textContent || _tr("topbar.open.smart", "열기 · 붙여넣기");
  if (btn) btn.disabled = true;
  if (labelSpan) labelSpan.textContent = _tr("common.readingClip", "읽는 중...");
  try {
    const rawClip = await readClipboardRawTextSafe();
    const clipPath = cleanClipboardMediaInput(rawClip);
    const inputEl = el("playerVideoPath");
    const typedPath = (inputEl?.value || "").trim();
    const targetPath = clipPath || typedPath;

    if (!targetPath) {
      showToast(_tr("toast.clipEmptyTitle", "클립보드가 비어 있습니다"), _tr("toast.clipEmptyBody", "유튜브 링크나 영상 경로를 먼저 복사(Ctrl+C)해 주세요."), true);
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
    if (btn) btn.disabled = false;
    if (labelSpan) labelSpan.textContent = prevLabel;
    syncSmartOpenButtonUi();
  }
}

async function smartOpenOrPasteLiveVideo() {
  closeAllToolbarDropdowns();
  const mode = loadSmartOpenMode();
  if (mode === "browse") {
    triggerLocalVideoBrowse(el("playerSmartOpenBtn"));
    return;
  }
  if (mode === "paste") {
    await pasteAndStartLiveVideo();
    return;
  }

  const rawClip = await readClipboardRawTextSafe();
  const clipPath = cleanClipboardMediaInput(rawClip);
  const currentActive = String(state.liveVideoPath || el("playerVideoPath")?.value || "").trim();
  if (_looksLikeDirectMediaPaste(clipPath) && clipPath !== currentActive) {
    const inputEl = el("playerVideoPath");
    if (inputEl) {
      inputEl.value = clipPath;
      syncPlayerPathDisplay();
      inputEl.blur();
    }
    closeRecentVideosMenu();
    state.liveLastCommittedInput = clipPath;
    showToast(_tr("toast.clipDetectTitle", "클립보드 영상 감지"), _tr("toast.clipDetectBody", "복사된 링크·경로를 바로 불러와 재생합니다."));
    await loadAndStartLiveVideo(clipPath, { forceReplace: true });
    return;
  }

  triggerLocalVideoBrowse(el("playerSmartOpenBtn"));
}

function mergeGlossaryLinesClient(baseText, additionText, maxEntries = 40) {
  const result = [];
  const seenKeys = new Set();
  const pushLines = (raw) => {
    String(raw || "")
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean)
      .forEach((line) => {
        if (result.length >= maxEntries) return;
        const eqIdx = line.indexOf("=");
        const key = (eqIdx >= 0 ? line.slice(0, eqIdx) : line).trim().toLowerCase();
        if (!key || seenKeys.has(key)) return;
        seenKeys.add(key);
        result.push(line);
      });
  };
  pushLines(baseText);
  const beforeCount = result.length;
  pushLines(additionText);
  return {
    mergedText: result.join("\n"),
    addedCount: Math.max(0, result.length - beforeCount),
  };
}

function syncLiveAutoGlossaryState(payload = {}) {
  const autoText = String(payload.auto_glossary_text || "").trim();
  const autoHotwords = String(payload.auto_glossary_hotwords || "").trim();
  const lines = autoText
    ? autoText
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean)
    : [];
  const count = Number.isFinite(Number(payload.auto_glossary_count))
    ? Math.max(lines.length, Number(payload.auto_glossary_count))
    : lines.length;
  state.liveAutoGlossaryText = autoText;
  state.liveAutoGlossaryHotwords = autoHotwords;
  state.liveAutoGlossaryCount = count;

  const mergeBtn = el("playerApplyAutoGlossaryBtn");
  if (mergeBtn) {
    mergeBtn.classList.toggle("hidden", !autoText);
  }
  const hint = el("playerGlossaryHint");
  if (hint) {
    if (autoText && count > 0) {
      const preview = lines.slice(0, 4).join(", ");
      const more = lines.length > 4 ? _tr("glossary.autoSeedingMore", " 외 {count}개", { count: lines.length - 4 }) : "";
      hint.textContent = _tr("glossary.autoSeedingActive", "자동 시딩 활성 ({count}개): {preview}{more}", {
        count,
        preview,
        more,
      });
      hint.dataset.autoSeeded = "1";
    } else if (!hint.textContent || hint.dataset.autoSeeded === "1" || hint.textContent.startsWith("자동 시딩 활성")) {
      hint.textContent = "";
      delete hint.dataset.autoSeeded;
    }
  }
}

function applyLiveAutoGlossaryToInput() {
  const autoText = String(state.liveAutoGlossaryText || "").trim();
  const textarea = el("playerGlossary");
  if (!autoText || !textarea) return;
  const { mergedText, addedCount } = mergeGlossaryLinesClient(textarea.value || "", autoText);
  textarea.value = mergedText;
  onPlayerSettingChanged("retranslate_only");
  const hint = el("playerGlossaryHint");
  if (hint) {
    hint.textContent =
      addedCount > 0
        ? _tr("glossary.mergedHint", "자동 추출 용어 {count}개를 내 용어집에 병합했습니다.", { count: addedCount })
        : _tr("glossary.alreadyMergedHint", "자동 추출 용어가 이미 용어집에 포함되어 있습니다.");
  }
  showToast(
    addedCount > 0 ? _tr("toast.glossaryMergedTitle", "자동 용어 {count}개 병합 완료", { count: addedCount }) : _tr("toast.glossaryDupTitle", "이미 모두 포함됨"),
    addedCount > 0 ? _tr("toast.glossaryMergedBody", "수동 용어집과 함께 저장했습니다.") : _tr("toast.glossaryDupBody", "추가할 새 용어가 없습니다.")
  );
}

el("playerApplyAutoGlossaryBtn")?.addEventListener("click", applyLiveAutoGlossaryToInput);
el("batchExtractGlossaryBtn")?.addEventListener("click", () => runAutoGlossaryExtract("batch"));
el("playerExtractGlossaryBtn")?.addEventListener("click", () => runAutoGlossaryExtract("player"));
el("playerSmartOpenBtn")?.addEventListener("click", () => {
  void smartOpenOrPasteLiveVideo();
});
document.querySelectorAll("[data-smart-open-mode]").forEach((opt) => {
  opt.addEventListener("click", () => {
    const next = saveSmartOpenMode(opt.dataset.smartOpenMode);
    syncSmartOpenButtonUi(next);
    closeAllToolbarDropdowns();
    const modeName =
      next === "browse"
        ? _tr("toast.openModeBrowse", "항상 파일 열기 우선")
        : next === "paste"
        ? _tr("toast.openModePaste", "항상 붙여넣기 우선")
        : _tr("toast.openModeSmart", "스마트 자동 감지");
    showToast(
      _tr("toast.openModeChangedTitle", "열기 버튼 동작 변경"),
      _tr("toast.openModeChangedBody", "파란 버튼을 '{mode}' 모드로 설정했습니다.", { mode: modeName })
    );
  });
});
syncSmartOpenButtonUi();
el("playerPastePlayBtn")?.addEventListener("click", () => pasteAndStartLiveVideo());
el("playerCopyPathBtn")?.addEventListener("click", (e) => {
  e.stopPropagation();
  const raw = (el("playerVideoPath")?.value || state.liveVideoPath || "").trim();
  void copyMediaLinkWithFeedback(raw, {
    triggerBtn: el("playerCopyPathBtn"),
    includeTimestamp: Boolean(e.shiftKey),
  });
});
el("playerPathSub")?.addEventListener("click", (e) => {
  e.stopPropagation();
  const raw = (el("playerVideoPath")?.value || state.liveVideoPath || "").trim();
  if (!raw) return;
  void copyMediaLinkWithFeedback(raw, {
    triggerBtn: el("playerCopyPathBtn"),
    includeTimestamp: Boolean(e.shiftKey),
  });
});
el("playerBrowseBtn")?.addEventListener("click", () => triggerLocalVideoBrowse(el("playerSmartOpenBtn")));
el("playerBrowseFolderBtn")?.addEventListener("click", async () => {
  closeAllToolbarDropdowns();
  const btn = el("playerBrowseFolderBtn");
  const prevLabel = btn?.querySelector("span")?.textContent || _tr("topbar.open.folderShort", "폴더 연속");
  if (btn) {
    btn.disabled = true;
    const sp = btn.querySelector("span");
    if (sp) sp.textContent = _tr("common.opening", "여는 중...");
  }
  try {
    const res = await fetch("/api/system/browse-folder", { method: "POST" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || _tr("toast.folderOpenErr", "폴더 선택 창을 열지 못했습니다."));
    if (!data.cancelled && data.path) {
      await expandPlayerPlaylist([data.path], { autoplay: true });
    }
  } catch (err) {
    showToast(_tr("toast.folderFailTitle", "폴더 선택 실패"), err.message, true);
  } finally {
    if (btn) {
      btn.disabled = false;
      const sp = btn.querySelector("span");
      if (sp) sp.textContent = prevLabel;
    }
  }
});
el("playerVideoPath").addEventListener("focus", syncPlayerPathDisplay);
function showRecentVideosForPathInput() {
  if (el("recentVideosMenu")?.classList.contains("hidden")) {
    openRecentVideosMenu({ filterText: "", refresh: true });
  }
}
el("playerVideoPath").addEventListener("click", showRecentVideosForPathInput);
el("playerVideoPath").addEventListener("blur", () => {
  syncPlayerPathDisplay();
});
el("playerVideoPath").addEventListener("input", () => {
  state.liveLastCommittedInput = "";
  syncPlayerPathDisplay();
  closeRecentVideosMenu();
});
function _looksLikeDirectMediaPaste(val) {
  const s = String(val || "").trim();
  if (!s) return false;
  if (isYouTubeUrl(s) || isMultiSourceOrPlaylistInput(s)) return true;
  if (/^https?:\/\/\S+/i.test(s)) return true;
  if (/^(?:[A-Za-z]:[\\/]|\\\\|\/)/.test(s)) return true;
  return /\.(mp4|mkv|webm|mov|avi|m4v|ts|m3u8|flv)(\?.*)?$/i.test(s);
}
el("playerVideoPath").addEventListener("paste", (e) => {
  const rawClip = e.clipboardData?.getData("text") || "";
  const pasted = cleanClipboardMediaInput(rawClip);
  if (!_looksLikeDirectMediaPaste(pasted)) return;
  e.preventDefault();
  el("playerVideoPath").value = pasted;
  state.liveLastCommittedInput = pasted;
  syncPlayerPathDisplay();
  closeRecentVideosMenu();
  el("playerVideoPath").blur();
  void loadAndStartLiveVideo(pasted, { forceReplace: true });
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
let _reprocessTargetPath = "";

function syncReprocessModalFields() {
  const scope = document.querySelector('input[name="reprocessScope"]:checked')?.value || "retranslate_only";
  const isFullAsr = scope === "full_asr";
  const srcModeEl = el("reprocessSourceMode");
  const srcMode = srcModeEl?.value || "asr";
  const asrSelect = el("reprocessAsrPreset");
  const srcSelect = el("reprocessSourceLang");
  const srcModeGroup = el("reprocessSourceModeGroup");
  const bandGroup = el("reprocessHardsubBandGroup");

  if (srcModeEl) srcModeEl.disabled = !isFullAsr;
  if (srcModeGroup) srcModeGroup.classList.toggle("hidden", !isFullAsr);
  if (bandGroup) bandGroup.classList.toggle("hidden", !(isFullAsr && srcMode === "hardsub_ocr"));
  if (asrSelect) asrSelect.disabled = !isFullAsr || srcMode !== "asr";
  if (srcSelect) srcSelect.disabled = !isFullAsr;

  const backend = el("reprocessTranslatorBackend")?.value || "llm_local";
  el("reprocessLocalModelGroup")?.classList.toggle("hidden", backend !== "llm_local");
  el("reprocessRemoteModelGroup")?.classList.toggle("hidden", backend !== "openai_compat");
  syncReprocessProfileButtons();
}

function syncReprocessProfileButtons() {
  const backend = el("reprocessTranslatorBackend")?.value || "llm_local";
  const modelId = el("reprocessLocalLlmModel")?.value || "";
  const reflectionPass = Boolean(el("reprocessReflectionPass")?.checked);
  document.querySelectorAll("[data-reprocess-profile]").forEach((btn) => {
    const preset = TRANSLATION_OPTIMIZED_PRESETS[btn.dataset.reprocessProfile];
    const active = Boolean(
      preset &&
        backend === preset.backend &&
        modelId === preset.modelId &&
        reflectionPass === preset.reflectionPass
    );
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  });
}

function openReprocessModal(explicitPath = "", opts = {}) {
  const pathVal = (explicitPath || el("playerVideoPath")?.value || state.liveVideoPath || "").trim();
  if (!pathVal) {
    showToast(_tr("toast.selectVideoFirst", "영상을 먼저 선택해 주세요"), "", true);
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

  // 현재 활성 자막 소스(asr / sidecar / hardsub_ocr) · OCR 영역 동기화
  const curSourceMode = Boolean(el("playerPreferHardsubOcr")?.checked)
    ? "hardsub_ocr"
    : Boolean(el("playerPreferSubtitles")?.checked)
    ? "sidecar"
    : "asr";
  if (el("reprocessSourceMode")) {
    el("reprocessSourceMode").value = curSourceMode;
  }
  if (el("reprocessHardsubBand") && el("playerHardsubBand")) {
    el("reprocessHardsubBand").value = el("playerHardsubBand").value || "auto";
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
  if (el("reprocessTtsEnabled")) {
    el("reprocessTtsEnabled").checked = Boolean(liveTtsDubber?.isEnabled?.() ?? el("liveTtsEnabled")?.checked);
  }
  if (el("reprocessPreserveBgm")) {
    el("reprocessPreserveBgm").checked = Boolean(ensureBgmPreserver()?.isEnabled?.());
  }
  if (el("reprocessRefreshSummary")) {
    el("reprocessRefreshSummary").checked = Boolean(liveSummaryCtrl?.summary);
  }
  if (el("reprocessGlossary") && el("playerGlossary")) {
    el("reprocessGlossary").value = el("playerGlossary").value;
  }
  if (el("reprocessSelectiveReflection") && el("playerSelectiveReflection")) {
    el("reprocessSelectiveReflection").checked = Boolean(el("playerSelectiveReflection").checked);
  }
  if (el("reprocessAutoGlossary") && el("playerAutoGlossary")) {
    el("reprocessAutoGlossary").checked = Boolean(el("playerAutoGlossary").checked);
  }
  if (el("reprocessReflectionPass") && el("playerReflectionPass")) {
    el("reprocessReflectionPass").checked = Boolean(el("playerReflectionPass").checked);
  }
  if (el("reprocessBypassCache")) {
    el("reprocessBypassCache").checked = true;
  }
  const defaultScope = document.querySelector('input[name="reprocessScope"][value="retranslate_only"]');
  if (defaultScope) defaultScope.checked = true;

  syncReprocessModalFields();
  rememberModalTriggerFocus("reprocessModal");
  modal.classList.remove("hidden");
  el("closeReprocessModalBtn")?.focus();
}

function closeReprocessModal() {
  el("reprocessModal")?.classList.add("hidden");
  restoreModalTriggerFocus("reprocessModal");
}

el("closeReprocessModalBtn")?.addEventListener("click", closeReprocessModal);
el("cancelReprocessModalBtn")?.addEventListener("click", closeReprocessModal);
el("reprocessModal")?.addEventListener("click", (e) => {
  if (e.target === el("reprocessModal")) closeReprocessModal();
});
document.querySelectorAll('input[name="reprocessScope"]').forEach((r) => {
  r.addEventListener("change", syncReprocessModalFields);
});
el("reprocessSourceMode")?.addEventListener("change", syncReprocessModalFields);
el("reprocessTranslatorBackend")?.addEventListener("change", syncReprocessModalFields);
el("reprocessLocalLlmModel")?.addEventListener("change", syncReprocessProfileButtons);
el("reprocessReflectionPass")?.addEventListener("change", syncReprocessProfileButtons);
el("reprocessPreserveBgm")?.addEventListener("change", () => {
  // 원음 보컬 제거를 켜면 실시간 AI 더빙도 함께 활성화해 즉시 체감 가능하도록 연동
  if (el("reprocessPreserveBgm")?.checked && el("reprocessTtsEnabled")) {
    el("reprocessTtsEnabled").checked = true;
  }
});
document.querySelectorAll("[data-reprocess-profile]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const preset = TRANSLATION_OPTIMIZED_PRESETS[btn.dataset.reprocessProfile];
    if (!preset) return;
    if (el("reprocessTranslatorBackend")) el("reprocessTranslatorBackend").value = preset.backend;
    if (el("reprocessLocalLlmModel")) el("reprocessLocalLlmModel").value = preset.modelId;
    if (el("reprocessReflectionPass")) el("reprocessReflectionPass").checked = preset.reflectionPass;
    syncReprocessModalFields();
    const modelMeta = state.modelsData?.models?.find((m) => m.model_id === preset.modelId);
    if (modelMeta && modelMeta.installed === false) {
      showToast(
        _tr("modelMgr.uninstalledToastTitle", "{title} — 미설치 모델", { title: preset.toastTitle }),
        _tr("modelMgr.uninstalledToastBody", "모델 관리 창에서 먼저 다운로드한 뒤 선택해 주세요."),
        true
      );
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
  const srcMode = el("reprocessSourceMode")?.value || "asr";
  const hardsubBand = el("reprocessHardsubBand")?.value || "auto";
  const wantTts = Boolean(el("reprocessTtsEnabled")?.checked);
  const wantPreserveBgm = Boolean(el("reprocessPreserveBgm")?.checked);
  const wantRefreshSummary = Boolean(el("reprocessRefreshSummary")?.checked);

  // 모달에서 고른 설정을 메인 플레이어 설정 UI에도 반영
  if (el("reprocessSourceLang") && el("playerSourceLang")) {
    el("playerSourceLang").value = el("reprocessSourceLang").value;
  }
  if (el("reprocessAsrPreset") && el("playerAsrPreset")) {
    el("playerAsrPreset").value = el("reprocessAsrPreset").value;
    updatePlayerPresetDescription();
  }
  if (scope === "full_asr") {
    if (el("playerPreferSubtitles")) el("playerPreferSubtitles").checked = srcMode === "sidecar";
    if (el("playerPreferHardsubOcr")) el("playerPreferHardsubOcr").checked = srcMode === "hardsub_ocr";
    if (el("playerHardsubBand")) el("playerHardsubBand").value = hardsubBand;
    if (typeof syncQuickProfileUI === "function") {
      syncQuickProfileUI();
    }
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
  const effectiveTts = wantTts || Boolean(el("playerKoreanForeignEnabled")?.checked);
  if (el("liveTtsEnabled") && Boolean(el("liveTtsEnabled").checked) !== effectiveTts) {
    el("liveTtsEnabled").checked = effectiveTts;
    el("liveTtsEnabled").dispatchEvent(new Event("change"));
  }
  if (typeof setPreserveBgmMode === "function") {
    setPreserveBgmMode(wantPreserveBgm, { fromToggle: false });
  }
  if (el("reprocessGlossary") && el("playerGlossary")) {
    el("playerGlossary").value = el("reprocessGlossary").value;
  }
  if (el("reprocessSelectiveReflection") && el("playerSelectiveReflection")) {
    el("playerSelectiveReflection").checked = Boolean(el("reprocessSelectiveReflection").checked);
  }
  if (el("reprocessAutoGlossary") && el("playerAutoGlossary")) {
    el("playerAutoGlossary").checked = Boolean(el("reprocessAutoGlossary").checked);
  }
  if (el("reprocessReflectionPass") && el("playerReflectionPass")) {
    el("playerReflectionPass").checked = Boolean(el("reprocessReflectionPass").checked);
  }
  onPlayerSettingChanged();

  const ignoreSidecar = scope === "full_asr" && srcMode === "asr";
  const useCache = !Boolean(el("reprocessBypassCache")?.checked ?? true);
  state.livePendingRefreshSummary = wantRefreshSummary;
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
    ...(scope === "full_asr" ? { sourceOverride: srcMode, hardsubBand } : {}),
  });
});

el("playerStartBtn").addEventListener("click", () => startLiveSession({ ignoreSavedState: false }));
el("playerWorkActionBtn")?.addEventListener("click", (event) => {
  const btn = event.currentTarget;
  if (btn.disabled) return;
  if (btn.dataset.action === "stop") void stopLiveSession(true);
});
el("playerReprocessBtn").addEventListener("click", () => openReprocessModal());
el("playerHardsubOcrBtn")?.addEventListener("click", async () => {
  const pathVal = el("playerVideoPath").value.trim();
  if (!pathVal) {
    showToast(_tr("toast.selectVideoFirst", "영상을 먼저 선택해 주세요"), "", true);
    return;
  }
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
      !el("playerPathWrap")?.contains(e.target)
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
  const canScrollFeed = () => wrap.clientHeight > 0 && wrap.scrollHeight > wrap.clientHeight + 4;
  const triggerManualPause = () => {
    _programmaticScrollState.active = false;
    if (canScrollFeed()) {
      liveAutoScrollCtrl.armManualIntent(500);
      liveAutoScrollCtrl.notifyManualScroll();
    }
  };
  const isPointerOnScrollbar = (e) => {
    if (!e) return false;
    if (e.button === 1) return true;
    if (e.target !== wrap) return false;
    const rect = wrap.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return false;
    const hasVerticalBar = wrap.scrollHeight > wrap.clientHeight + 1;
    const hasHorizontalBar = wrap.scrollWidth > wrap.clientWidth + 1;
    const onVerticalBar = hasVerticalBar && e.clientX >= rect.left + (wrap.clientLeft || 0) + wrap.clientWidth - 2;
    const onHorizontalBar = hasHorizontalBar && e.clientY >= rect.top + (wrap.clientTop || 0) + wrap.clientHeight - 2;
    return onVerticalBar || onHorizontalBar;
  };

  let scrollbarDragHeld = false;
  const releaseScrollbarDrag = () => {
    if (!scrollbarDragHeld) return;
    scrollbarDragHeld = false;
    liveAutoScrollCtrl.releaseManualIntent(250);
  };

  wrap.addEventListener(
    "wheel",
    (e) => {
      if (e.ctrlKey) return;
      if (Math.abs(Number(e.deltaY || 0)) < 0.5 && Math.abs(Number(e.deltaX || 0)) < 0.5) return;
      triggerManualPause();
    },
    { passive: true }
  );
  wrap.addEventListener("touchmove", triggerManualPause, { passive: true });
  wrap.addEventListener(
    "pointerdown",
    (e) => {
      if (!canScrollFeed() || !isPointerOnScrollbar(e)) return;
      _programmaticScrollState.active = false;
      scrollbarDragHeld = true;
      liveAutoScrollCtrl.armManualIntent(1200, { hold: true });
    },
    { passive: true }
  );
  window.addEventListener?.(
    "pointermove",
    (e) => {
      if (!scrollbarDragHeld) return;
      if ((e.buttons & 1) === 0 && (e.buttons & 4) === 0) {
        scrollbarDragHeld = false;
        liveAutoScrollCtrl.releaseManualIntent(150);
      } else {
        liveAutoScrollCtrl.armManualIntent(1200, { hold: true });
      }
    },
    { passive: true }
  );
  window.addEventListener?.("pointerup", releaseScrollbarDrag, { passive: true });
  window.addEventListener?.("pointercancel", releaseScrollbarDrag, { passive: true });
  window.addEventListener?.("blur", releaseScrollbarDrag);

  const SCROLL_KEYS = new Set(["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "]);
  wrap.addEventListener(
    "keydown",
    (e) => {
      if (!SCROLL_KEYS.has(e.key)) return;
      const tag = String(e.target?.tagName || "").toUpperCase();
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.target?.isContentEditable) return;
      if (!canScrollFeed()) return;
      _programmaticScrollState.active = false;
      liveAutoScrollCtrl.armManualIntent(450);
    },
    { passive: true }
  );

  // 창 크기 조정, 패널 크기 변경, 브라우저 탭 전환으로 인한 비의도적 scroll 이벤트 차단
  if (typeof ResizeObserver === "function") {
    let lastW = wrap.clientWidth;
    let lastH = wrap.clientHeight;
    const ro = new ResizeObserver(() => {
      const nextW = wrap.clientWidth;
      const nextH = wrap.clientHeight;
      if (nextW === lastW && nextH === lastH) return;
      lastW = nextW;
      lastH = nextH;
      liveAutoScrollCtrl.suppressScrollDetection(650);
    });
    ro.observe(wrap);
  }
  window.addEventListener?.("resize", () => {
    liveAutoScrollCtrl.suppressScrollDetection(650);
  });
  document.addEventListener?.("visibilitychange", () => {
    liveAutoScrollCtrl.suppressScrollDetection(800);
    if (!document.hidden && isLiveAutoScrollReady()) {
      window.requestAnimationFrame?.(() => {
        if (isLiveAutoScrollReady()) scrollToCurrentLiveCue();
      });
    }
  });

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



function closeAllToolbarDropdowns(exceptMenuId = "") {
  [
    ["playerOpenMenuBtn", "playerOpenMenu"],
    ["playerMoreMenuBtn", "playerMoreMenu"],
    ["playerQuickProfileBtn", "playerQuickProfilePopover"],
    ["liveSourceSwitchBtn", "liveSourcePopover"],
  ].forEach(([btnId, menuId]) => {
    if (exceptMenuId && menuId === exceptMenuId) return;
    el(menuId)?.classList.add("hidden");
    el(btnId)?.setAttribute("aria-expanded", "false");
  });
  window.__snapYoutubeHome?.sync?.();
}

function getSourceIconForKind(kind) {
  switch (String(kind || "").trim().toLowerCase()) {
    case "asr":
      return "ASR";
    case "sidecar":
    case "existing":
      return "SUB";
    case "uploaded_subtitle":
    case "custom_file":
      return "FILE";
    case "embedded":
      return "TRK";
    case "hardsub_ocr":
      return "OCR";
    case "youtube":
      return "YT";
    case "saved":
    case "restore_prev":
      return "SAVED";
    default:
      return "CC";
  }
}

function updateLiveSubtitleSourceBar({ kind = "", label = "", restoredFromSave = false } = {}) {
  state.liveSubtitleSourceKind = String(kind || "").trim();
  state.liveSubtitleSourceLabel = String(label || "").trim();
  state.liveRestoredFromSave = Boolean(restoredFromSave);

  const btn = el("liveSourceSwitchBtn");
  const iconEl = el("liveSourceBadgeIcon");
  const textEl = el("liveSourceBadgeText");
  const restoredEl = el("liveSourceRestoredTag");
  const activeBox = el("liveSourceActiveBox");

  const displayText = state.liveSubtitleSourceLabel || _tr("panel.source.idle", "대기 중");
  const icon = getSourceIconForKind(state.liveSubtitleSourceKind);

  if (btn) {
    btn.dataset.sourceKind = state.liveSubtitleSourceKind || "idle";
  }
  if (iconEl) iconEl.textContent = icon;
  if (textEl) textEl.textContent = displayText;
  if (restoredEl) restoredEl.classList.toggle("hidden", !state.liveRestoredFromSave);
  if (activeBox) {
    const restoredTag = state.liveRestoredFromSave ? _tr("panel.source.activeRestoredSuffix", " (저장본 복원)") : "";
    activeBox.textContent = _tr("panel.source.activeFmt", "현재 출처: {icon} {label}{restored}", {
      icon,
      label: displayText,
      restored: restoredTag,
    });
  }
}

async function fetchLiveSubtitleSourcesPayload() {
  const videoPath = (el("playerVideoPath")?.value || state.liveVideoPath || "").trim();
  const sid = String(state.liveSessionId || "").trim();
  if (!videoPath && !sid) return null;
  const params = new URLSearchParams();
  if (videoPath) params.set("video_path", videoPath);
  if (sid) params.set("session_id", sid);
  try {
    const res = await fetch(`/api/player/subtitle-sources?${params.toString()}`);
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

async function refreshLivePreviousSourceButton() {
  const revertBtn = el("liveRevertSourceBtn");
  if (!revertBtn) return;
  const data = await fetchLiveSubtitleSourcesPayload();
  const prev = data?.previous_source;
  if (prev && prev.available) {
    state.liveHasPreviousSource = true;
    revertBtn.classList.remove("hidden");
    revertBtn.title = _tr("live.revertSourceTitle", "직전 소스로 복원: {label} ({count}문장)", {
      label: prev.source_label || _tr("live.prevSubDefault", "이전 자막"),
      count: prev.segment_count || 0,
    });
  } else {
    state.liveHasPreviousSource = false;
    revertBtn.classList.add("hidden");
  }
}

function closeLiveSourcePopover() {
  el("liveSourcePopover")?.classList.add("hidden");
  el("liveSourceSwitchBtn")?.setAttribute("aria-expanded", "false");
}

function renderLiveSourcePopoverCandidates(data) {
  const box = el("liveSourceCandidates");
  if (!box) return;
  box.innerHTML = "";

  const videoPath = (el("playerVideoPath")?.value || state.liveVideoPath || "").trim();
  if (!videoPath) {
    const emptyMsg = document.createElement("div");
    emptyMsg.className = "source-active-box";
    emptyMsg.textContent = _tr("live.srcPopEmptyVideo", "먼저 영상 파일을 열면 사용 가능한 자막 소스를 탐색합니다.");
    box.appendChild(emptyMsg);
    return;
  }

  const addCandBtn = (titleText, tagText, onClick) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "source-cand-btn";
    const main = document.createElement("span");
    main.className = "source-cand-main";
    main.textContent = titleText;
    const tag = document.createElement("span");
    tag.className = "source-cand-tag";
    tag.textContent = tagText;
    b.appendChild(main);
    b.appendChild(tag);
    b.addEventListener("click", () => {
      closeLiveSourcePopover();
      onClick();
    });
    box.appendChild(b);
  };

  if (data?.previous_source?.available) {
    const p = data.previous_source;
    addCandBtn(
      _tr("live.srcPopRestore", "↩ 직전 소스로 즉시 복원 ({label})", {
        label: p.source_label || _tr("live.prevSubDefault", "이전 자막"),
      }),
      _tr("live.srcPopSegCount", "{count}문장", { count: p.segment_count || 0 }),
      () => {
        void startLiveSession({
          sourceOverride: "restore_prev",
          restorePreviousSource: true,
          ignoreSavedState: true,
          preserveNativeDubAudio: Boolean(state.ytNativeDubActive),
        });
      }
    );
  }

  const asrName = el("playerAsrPreset")?.selectedOptions?.[0]?.textContent || el("playerAsrPreset")?.value || "ASR";
  if (isYouTubeUrl(videoPath) && state.liveMediaMeta) {
    const metaForSource = state.liveMediaMeta;
    const savedState = metaForSource?.saved_state;
    if (state.liveRestoredFromSave || (savedState?.has_saved && Number(savedState?.segment_count || 0) > 0)) {
      addCandBtn(
        _tr("live.srcPopFresh", "저장본 무시 · 처음부터 새로 생성"),
        _tr("live.srcPopFreshTag", "새로 생성"),
        () => {
          void startLiveSession({
            ignoreSavedState: true,
            skipSavedRestore: true,
            preserveNativeDubAudio: Boolean(state.ytNativeDubActive),
          });
        }
      );
    }
    const ytOffSub = findMatchingYoutubeOfficialSub(metaForSource);
    if (ytOffSub) {
      addCandBtn(
        _tr("live.srcPopYtOfficial", "유튜버 공식 자막 ({lang}) 사용", { lang: ytOffSub.label || ytOffSub.lang }),
        _tr("live.srcPopYtOfficialTag", "공식 자막"),
        () => {
          void startLiveSession({
            sourceOverride: "sidecar",
            preferTargetSubtitle: true,
            allowAutoCaptions: false,
            ignoreSavedState: true,
            skipSavedRestore: true,
            preserveNativeDubAudio: Boolean(state.ytNativeDubActive),
          });
        }
      );
    }
    const ytAutoSub = !ytOffSub ? findMatchingYoutubeAutoTargetSub(metaForSource) : null;
    if (ytAutoSub) {
      addCandBtn(
        _tr("live.srcPopYtAuto", "유튜브 자동 생성 자막 ({lang}) 사용", { lang: ytAutoSub.label || ytAutoSub.lang }),
        _tr("live.srcPopYtAutoTag", "자동 자막"),
        () => {
          void startLiveSession({
            sourceOverride: "sidecar",
            preferTargetSubtitle: true,
            allowAutoCaptions: true,
            ignoreSavedState: true,
            skipSavedRestore: true,
            preserveNativeDubAudio: Boolean(state.ytNativeDubActive),
          });
        }
      );
    }
  }
  addCandBtn(
    _tr("live.srcPopAsr", "AI 음성인식으로 새로 따기 ({name})", { name: asrName }),
    _tr("live.srcPopAsrTag", "음성 ASR"),
    () => {
    void startLiveSession({
      sourceOverride: "asr",
      ignoreSavedState: true,
      ignoreSidecarSubtitles: true,
      preserveNativeDubAudio: Boolean(state.ytNativeDubActive),
    });
  });

  const sidecars = Array.isArray(data?.sidecars) ? data.sidecars : [];
  sidecars.forEach((sc) => {
    const sizeKb = sc.size_bytes > 0 ? `${Math.max(1, Math.round(sc.size_bytes / 1024))}KB` : sc.ext || "SUB";
    addCandBtn(
      `${sc.filename}`,
      sc.stem_match ? _tr("live.srcPopFolderSub", "폴더 자막 · {size}", { size: sizeKb }) : sizeKb,
      () => {
        void startLiveSession({
          sourceOverride: "sidecar",
          customSubtitlePath: sc.path,
          customSubtitleName: sc.filename,
          ignoreSavedState: true,
          preserveNativeDubAudio: Boolean(state.ytNativeDubActive),
        });
      }
    );
  });

  const embedded = Array.isArray(data?.embedded_streams) ? data.embedded_streams : [];
  embedded.forEach((tr) => {
    const trDesc = tr.title ? ` · ${tr.title}` : "";
    addCandBtn(
      _tr("live.srcPopEmbedded", "영상 내장 자막 #{idx} [{lang}]{desc}", {
        idx: tr.stream_index,
        lang: tr.language,
        desc: trDesc,
      }),
      tr.codec || _tr("live.srcPopTrackTag", "트랙"),
      () => {
        void startLiveSession({
          sourceOverride: "embedded",
          embeddedStreamIndex: tr.stream_index,
          ignoreSavedState: true,
          preserveNativeDubAudio: Boolean(state.ytNativeDubActive),
        });
      }
    );
  });

  if (data?.active_source?.label) {
    updateLiveSubtitleSourceBar({
      kind: data.active_source.kind || state.liveSubtitleSourceKind,
      label: data.active_source.label || state.liveSubtitleSourceLabel,
      restoredFromSave: Boolean(data.active_source.restored_from_save),
    });
  }
}

async function replaceLiveSubtitleWithFile(file) {
  if (!file) return;
  const videoPath = (el("playerVideoPath")?.value || state.liveVideoPath || "").trim();
  if (!videoPath) {
    showToast(_tr("toast.selectVideoFirst", "영상을 먼저 선택해 주세요"), _tr("toast.subOnlyErrBody", "자막 파일만 단독으로 열 수는 없습니다."), true);
    return;
  }
  const name = String(file.name || "").trim();
  if (!/\.(smi|sami|srt|vtt|ass|ssa)$/i.test(name)) {
    showToast(_tr("toast.subFmtTitle", "지원하지 않는 자막 형식입니다"), _tr("toast.subFmtBody", ".smi, .srt, .vtt, .ass 파일만 사용할 수 있습니다."), true);
    return;
  }

  closeLiveSourcePopover();
  const formData = new FormData();
  formData.append("file", file);
  try {
    const res = await fetch("/api/player/upload-subtitle", {
      method: "POST",
      body: formData,
    });
    const uploaded = await res.json();
    if (!res.ok) {
      throw new Error(uploaded.detail || _tr("live.subUploadFail", "자막 파일 업로드 실패"));
    }
    showToast(_tr("toast.subReplaceTitle", "자막 파일 대체 시작"), _tr("toast.subReplaceBody", "{name} 기준으로 자막을 다시 구성합니다.", { name: uploaded.filename }));
    await startLiveSession({
      sourceOverride: "custom_file",
      customSubtitlePath: uploaded.path,
      customSubtitleName: uploaded.filename,
      ignoreSavedState: true,
    });
  } catch (err) {
    showToast(_tr("toast.subApplyFailTitle", "자막 파일 적용 실패"), err?.message || _tr("toast.subApplyFailBody", "파일 처리 오류"), true);
  }
}

el("liveSourceSwitchBtn")?.addEventListener("click", async (evt) => {
  evt.stopPropagation();
  const pop = el("liveSourcePopover");
  const btn = el("liveSourceSwitchBtn");
  if (!pop || !btn) return;
  const opening = pop.classList.contains("hidden");
  closeAllToolbarDropdowns(opening ? "liveSourcePopover" : "");
  if (!opening) return;

  pop.classList.remove("hidden");
  btn.setAttribute("aria-expanded", "true");
  const box = el("liveSourceCandidates");
  if (box) {
    box.innerHTML = `<div class="source-active-box">${escapeHtml(_tr("live.srcPopSearching", "사용 가능한 자막 소스 조회 중..."))}</div>`;
  }
  if (el("liveSourceOcrBand") && el("playerHardsubBand")) {
    el("liveSourceOcrBand").value = el("playerHardsubBand").value || "auto";
  }
  const data = await fetchLiveSubtitleSourcesPayload();
  if (!pop.classList.contains("hidden")) {
    renderLiveSourcePopoverCandidates(data);
  }
});

el("liveSourceRunOcrBtn")?.addEventListener("click", () => {
  const pathVal = (el("playerVideoPath")?.value || state.liveVideoPath || "").trim();
  if (!pathVal) {
    showToast(_tr("toast.selectVideoFirst", "영상을 먼저 선택해 주세요"), "", true);
    return;
  }
  const bandVal = el("liveSourceOcrBand")?.value || el("playerHardsubBand")?.value || "auto";
  closeLiveSourcePopover();
  showToast(
    _tr("toast.ocrBandStartTitle", "화면 하드섭 OCR 추출 시작"),
    _tr("toast.ocrBandStartBody", "영상 화면 자막({band})을 8-워커 RapidOCR로 추출합니다. (전역 설정 유지)", { band: bandVal })
  );
  void startLiveSession({
    sourceOverride: "hardsub_ocr",
    forceHardsubOcr: true,
    hardsubBand: bandVal,
    ignoreSavedState: true,
  });
});

el("liveSourcePickFileBtn")?.addEventListener("click", () => {
  el("liveCustomSubFileInput")?.click();
});

el("liveCustomSubFileInput")?.addEventListener("change", (evt) => {
  const file = evt.target?.files?.[0];
  if (evt.target) evt.target.value = "";
  if (file) {
    void replaceLiveSubtitleWithFile(file);
  }
});

el("liveRevertSourceBtn")?.addEventListener("click", () => {
  void startLiveSession({
    sourceOverride: "restore_prev",
    restorePreviousSource: true,
    ignoreSavedState: true,
  });
});

(() => {
  const panel = el("playerTranscriptPanel");
  const dropOverlay = el("liveSubDropOverlay");
  if (!panel || !dropOverlay) return;
  let dragDepth = 0;

  const hasSubtitleOrFileDrag = (evt) => {
    const types = Array.from(evt.dataTransfer?.types || []);
    return types.includes("Files");
  };

  panel.addEventListener("dragenter", (evt) => {
    if (!hasSubtitleOrFileDrag(evt)) return;
    evt.preventDefault();
    dragDepth += 1;
    dropOverlay.classList.remove("hidden");
  });

  panel.addEventListener("dragover", (evt) => {
    if (!hasSubtitleOrFileDrag(evt)) return;
    evt.preventDefault();
    if (evt.dataTransfer) evt.dataTransfer.dropEffect = "copy";
    dropOverlay.classList.remove("hidden");
  });

  panel.addEventListener("dragleave", (evt) => {
    if (!hasSubtitleOrFileDrag(evt)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) {
      dropOverlay.classList.add("hidden");
    }
  });

  panel.addEventListener("drop", (evt) => {
    dragDepth = 0;
    dropOverlay.classList.add("hidden");
    const file = evt.dataTransfer?.files?.[0];
    if (!file) return;
    if (/\.(smi|sami|srt|vtt|ass|ssa)$/i.test(String(file.name || ""))) {
      evt.preventDefault();
      evt.stopPropagation();
      void replaceLiveSubtitleWithFile(file);
    }
  });
})();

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
      if (menuId === "playerQuickProfilePopover") void refreshModelsState();
      if (menuId === "playerMoreMenu") playerExports.updateDestination();
    }
  });
  menu.addEventListener("click", (evt) => {
    if (evt.target.closest?.(".dropdown-action-item")) {
      closeAllToolbarDropdowns();
    }
  });
}

bindToolbarDropdown("playerOpenMenuBtn", "playerOpenMenu");
bindToolbarDropdown("playerMoreMenuBtn", "playerMoreMenu");
bindToolbarDropdown("playerQuickProfileBtn", "playerQuickProfilePopover");
document.addEventListener("click", (evt) => {
  if (!evt.target.closest?.(".toolbar-popover-wrap") && !evt.target.closest?.("#liveSourcePopoverWrap")) {
    closeAllToolbarDropdowns();
  }
});

playerExports.bind();
el("liveSaveEditsBtn")?.addEventListener("click", () => {
  void flushLiveSegmentEdits({ syncSidecars: false, invalidateTts: true });
});
el("liveUndoEditBtn")?.addEventListener("click", () => {
  void undoLastLiveEdit();
});
document.addEventListener("keydown", (evt) => {
  if (evt.key === "Escape") {
    closeAllToolbarDropdowns();
  }
  if (!el("playerDownloadsModal").classList.contains("hidden")) return;
  const key = String(evt.key || "").toLowerCase();
  if ((evt.ctrlKey || evt.metaKey) && key === "s" && state.mode === "player" && state.liveSegments.length) {
    evt.preventDefault();
    void flushLiveSegmentEdits({ syncSidecars: false, invalidateTts: true });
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
async function resetWorkspaceToInitial() {
  if (state.mode !== "player" && el("tabPlayerBtn")) {
    el("tabPlayerBtn").click();
  }
  await stopLiveSession(true);
  stopYouTubeAdaptiveMonitor();
  destroyLiveHlsPlayer();
  clearTimeout(state.liveNextUpTimer);
  state.liveNextUpTimer = null;
  clearSwapSnapshot(true);
  liveTtsDubber?.resetMedia?.();
  resetLiveBgmState();
  closeLiveSourcePopover();
  closeDictPopover?.();
  closeRecentVideosMenu?.();

  const video = el("liveVideo");
  const pairedAudio = el("livePairedAudio");
  if (video) {
    try {
      video.pause();
    } catch {
      // ignore
    }
    if (video.hasAttribute("src")) {
      video.removeAttribute("src");
      video.load();
    }
  }
  if (pairedAudio) {
    try {
      pairedAudio.pause();
    } catch {
      // ignore
    }
    if (pairedAudio.hasAttribute("src")) {
      pairedAudio.removeAttribute("src");
      pairedAudio.load();
    }
  }

  state.livePreviewPrepToken = (state.livePreviewPrepToken || 0) + 1;
  state.livePendingPreviewPlay = false;
  state.livePairedAudioActive = false;
  state.liveVideoPath = "";
  state.liveHandoffAudio = null;
  state.liveMediaTitle = "";
  state.liveTranslatedMediaTitle = "";
  state.liveTranslatedMediaLang = "";
  state.liveEffectiveTargetLang = "";
  state.liveMediaMeta = null;
  state.liveDurationSec = 0;
  state.liveExportSessionId = null;
  state.liveIntervals = [];
  state.liveDetectedLanguage = null;
  state.liveResolvedAsrPreset = "";
  state.liveResolvedAsrLabel = "";
  state.liveLangDetectDetail = "";
  state.liveYoutubeSubtitleInfo = null;
  state.livePlaylist = [];
  state.livePlaylistIndex = -1;
  state.liveSubtitleOffsetSec = 0;
  state.liveHasPreviousSource = false;
  state.liveSearchQuery = "";
  _chapterRestoreToken += 1;
  state.liveOfficialChapters = [];
  state.liveChapterVideoId = "";
  state.liveChapterVariants = [];
  state.liveChapterRestored = false;

  if (el("playerVideoPath")) {
    el("playerVideoPath").value = "";
  }
  if (el("liveSearchInput")) {
    el("liveSearchInput").value = "";
  }
  el("liveSearchBar")?.classList.add("hidden");
  el("liveRevertSourceBtn")?.classList.add("hidden");
  updateLiveSubtitleSourceBar({ kind: "", label: "", restoredFromSave: false });
  syncPlayerPathDisplay();
  syncLiveMediaMetaBar();
  syncLiveHeaderTitle();
  setupYouTubeQualityForMedia("", null);
  setupChaptersForMedia([], { variants: [] });
  syncPlaylistBarUI();
  rebuildLiveTranscript([]);
  if (el("liveCountPill")) {
    el("liveCountPill").textContent = "0";
  }
  setBufferedAheadLabel(0);
  setLiveStatusBadge("idle");
  syncLiveStageEmptyState();
  syncPlayerExportButtons({ disabled: true, ready: false });
  syncPlayerReprocessBtn();
  _bufferRenderCache.lastTimeLabel = "00:00 / 00:00";
  if (el("liveTimeLabel")) {
    el("liveTimeLabel").textContent = "00:00 / 00:00";
  }
  renderBufferMap();
  setLiveWorkProgress({
    active: false,
    phase: "idle",
    percent: 0,
    chunkPercent: 0,
    message: "",
  });
  if (el("liveStatusMessage")) {
    el("liveStatusMessage").textContent = _tr("status.idleMsg", "영상을 선택하거나 드래그해서 놓으면 즉시 자막을 생성하며 재생합니다.");
  }
  state._openedFromYoutubeHome = false;
  window.__snapYoutubeHome?.leave?.({ resumePlayback: false });
}

el("wideBrandBtn")?.addEventListener("click", () => {
  el("brandResetBtn")?.click();
});
el("playerTranscriptToggleBtn")?.addEventListener("click", togglePlayerWideMode);
el("fullscreenTranscriptToggleBtn")?.addEventListener("click", toggleFullscreenTranscript);

el("brandResetBtn")?.addEventListener("click", () => {
  void resetWorkspaceToInitial();
});

liveOverlayCtrl.bindEvents();
setupLivePlayerControls();
syncLiveStageEmptyState();

if (el("liveVideo")) {
  el("liveVideo").addEventListener("emptied", syncLiveStageEmptyState);
}

if (el("liveEmptyState")) {
  const triggerEmptyStageAction = (e) => {
    if (Number(state._stageWindowDragSuppressUntil || 0) > performance.now()) {
      e?.preventDefault?.();
      e?.stopPropagation?.();
      return;
    }
    if (e) e.stopPropagation();
    const pathInput = el("playerVideoPath");
    if (pathInput) {
      pathInput.focus();
      openRecentVideosMenu({ filterText: "", refresh: true });
    }
  };
  el("liveEmptyState").addEventListener("click", triggerEmptyStageAction);
  el("liveEmptyState").addEventListener("keydown", (e) => {
    if (e.target !== el("liveEmptyState")) return;
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      triggerEmptyStageAction(e);
    }
  });
  el("emptyBrowseBtn")?.addEventListener("click", (e) => {
    e.stopPropagation();
    triggerLocalVideoBrowse(el("emptyBrowseBtn"));
  });
  el("emptyPasteBtn")?.addEventListener("click", (e) => {
    e.stopPropagation();
    void pasteAndStartLiveVideo();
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
  if (e.key === "Tab") {
    const topModal = getTopmostOpenModal();
    if (topModal) {
      const focusables = getModalFocusableElements(topModal);
      if (focusables.length > 0) {
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement;
        if (e.shiftKey) {
          if (!topModal.contains(active) || active === first) {
            e.preventDefault();
            last.focus();
          }
        } else if (!topModal.contains(active) || active === last) {
          e.preventDefault();
          first.focus();
        }
      }
    }
    return;
  }
  if (e.key === "Escape") {
    closeDictPopover();
    if (el("appDialogModal") && !el("appDialogModal").classList.contains("hidden")) {
      return;
    }
    if (!el("playerDownloadsModal").classList.contains("hidden")) {
      playerExports.close();
      return;
    }
    if (el("lexiconModal") && !el("lexiconModal").classList.contains("hidden")) {
      if (typeof window.SubstreamLexicon?.closeModal === "function") {
        window.SubstreamLexicon.closeModal();
      } else {
        el("lexiconModal")?.classList.add("hidden");
      }
      return;
    }
    if (el("vocabularyModal") && !el("vocabularyModal").classList.contains("hidden")) {
      el("vocabularyModal")?.classList.add("hidden");
      restoreModalTriggerFocus("vocabularyModal");
      return;
    }
    if (el("reprocessModal") && !el("reprocessModal").classList.contains("hidden")) {
      closeReprocessModal();
      return;
    }
    const modelModal = el("modelManagerModal");
    if (modelModal && !modelModal.classList.contains("hidden")) {
      closeModelManagerModal();
      return;
    }
    const savedModal = el("savedVideosModal");
    if (savedModal && !savedModal.classList.contains("hidden")) {
      closeSavedVideosModal();
      return;
    }
    const settingsModal = el("settingsModal");
    if (settingsModal && !settingsModal.classList.contains("hidden")) {
      closeSettingsModal();
      return;
    }
    const openMenuIds = [
      "recentVideosMenu",
      "playerOpenMenu",
      "playerMoreMenu",
      "playerQuickProfilePopover",
      "liveSourcePopover",
    ];
    if (openMenuIds.some((id) => el(id) && !el(id).classList.contains("hidden"))) {
      const moreOpen = !el("playerMoreMenu")?.classList.contains("hidden");
      closeRecentVideosMenu();
      closeAllToolbarDropdowns();
      if (moreOpen) el("playerMoreMenuBtn")?.focus();
      return;
    }
    const inStageFs = Boolean(
      document.fullscreenElement || el("liveVideoStage")?.classList?.contains("is-pseudo-fullscreen")
    );
    if (!inStageFs && window.__snapYoutubeHome?.isActive?.()) {
      window.__snapYoutubeHome.leave({ resumePlayback: true });
    }
    return;
  }
  if (!el("playerDownloadsModal").classList.contains("hidden")) return;
  const active = document.activeElement;
  const tag = String(active?.tagName || "").toUpperCase();
  const editingField = tag === "TEXTAREA" || tag === "INPUT" || tag === "SELECT" || active?.isContentEditable;
  if (!editingField && e.altKey && !e.ctrlKey && !e.metaKey && e.key === "ArrowLeft") {
    if (!window.__snapYoutubeHome?.isActive?.() && (state._openedFromYoutubeHome || isYouTubeUrl(state.liveVideoPath))) {
      e.preventDefault();
      if (typeof window.__snapExitFullscreen === "function") {
        window.__snapExitFullscreen({ restorePlayback: false });
      } else {
        liveOverlayCtrl?.exitFullscreen?.({ restorePlayback: false });
      }
      window.__snapYoutubeHome?.enter?.({ pausePlayback: true });
      return;
    }
  }
  if (!editingField && e.altKey && !e.ctrlKey && !e.metaKey && e.key === "ArrowRight") {
    if (window.__snapYoutubeHome?.isActive?.() && state.liveVideoPath) {
      e.preventDefault();
      window.__snapYoutubeHome.leave({ resumePlayback: true });
      return;
    }
  }
  if ((e.ctrlKey || e.metaKey) && e.key === ",") {
    e.preventDefault();
    openSettingsModal();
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

document.addEventListener("paste", (e) => {
  if (state.mode !== "player") return;
  const active = document.activeElement;
  const tag = String(active?.tagName || "").toUpperCase();
  const editingField = tag === "TEXTAREA" || tag === "INPUT" || tag === "SELECT" || active?.isContentEditable;
  if (editingField) return;
  const blockingModalIds = ["settingsModal", "savedVideosModal", "modelManagerModal", "vocabModal", "lexiconModal", "appDialogModal", "playerDownloadsModal"];
  if (blockingModalIds.some((id) => el(id) && !el(id).classList.contains("hidden"))) return;
  const rawClip = e.clipboardData?.getData("text") || "";
  const pasted = cleanClipboardMediaInput(rawClip);
  if (!_looksLikeDirectMediaPaste(pasted)) return;
  e.preventDefault();
  const inputEl = el("playerVideoPath");
  if (inputEl) {
    inputEl.value = pasted;
    syncPlayerPathDisplay();
  }
  state.liveLastCommittedInput = pasted;
  closeRecentVideosMenu();
  void loadAndStartLiveVideo(pasted, { forceReplace: true });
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
  if (repeat === 0) parts.push(_tr("hud.shadow.repInfLabel", "∞ 반복"));
  else if (repeat > 1) parts.push(`↻ ${sh.playedCount}/${repeat}`);
  if (sh.autoPause) parts.push(_tr("hud.shadow.pauseEndBadge", "⏸ 끝 정지"));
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

function replayCurrentSegment(segment = null) {
  const video = el("liveVideo");
  const segs = _orderedLiveSegments();
  if (!video || !segs.length) return;
  const off = state.liveSubtitleOffsetSec || 0;
  const eff = Math.max(0, Number(video.currentTime || 0) - off);
  const target =
    segment || findActiveSegmentInList(segs, eff) ||
    segs.slice().reverse().find((s) => Number(s.start_sec || 0) <= eff + 0.15) ||
    segs[0];
  if (!target) return;
  state.shadowing.trackedSegIndex = target.index;
  state.shadowing.playedCount = 1;
  state.shadowing.pausedForSegIndex = null;
  state.shadowing.seekGuardUntil = performance.now() + 260;
  jumpLiveVideoTo(Math.max(0, Number(target.start_sec || 0) + off), true, { targetSegIndex: target.index });
  syncShadowingBadge(target);
  liveOverlayCtrl?.showHud?.(_tr("hud.shadow.replayHudToast", "↻ 현재 대사 #{idx}", { idx: target.index }));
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
  jumpLiveVideoTo(Math.max(0, Number(target.start_sec || 0) + off), true, { targetSegIndex: target.index });
  syncShadowingBadge(target);
  const navPrefix = delta < 0 ? _tr("playlist.prevBtn", "◀ 이전") : _tr("playlist.nextBtn", "다음 ▶");
  liveOverlayCtrl?.showHud?.(_tr("hud.shadow.jumpHudToast", "{dir} 대사 #{idx}", { dir: navPrefix, idx: target.index }));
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




if (typeof updateTranslatorFields === "function") updateTranslatorFields();
if (typeof updatePlayerTranslatorFields === "function") updatePlayerTranslatorFields();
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
(() => {
  try {
    const saved = JSON.parse(window.localStorage.getItem(PLAYER_SETTINGS_STORAGE_KEY) || "{}");
    applyPlayerDisplaySettings(saved);
  } catch {
    applyPlayerDisplaySettings({});
  }
  syncSubSizePresetButtons();
})();
loadSystemStatus();
refreshSystemCacheStats();

// ============================================================================
// 체계적 요약 타임라인 컨트롤러 (실시간 플레이어 + 일괄 생성 공용)
// ============================================================================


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
      chapters: state.liveChapterSource === "official" ? (state.liveChapters || []) : [],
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
  onTabChange: (tabName) => {
    liveAutoScrollCtrl.suppressScrollDetection(700);
    if (tabName === "primary") {
      scheduleResizeLiveKoEditors();
      if (isLiveAutoScrollReady()) {
        window.requestAnimationFrame?.(() => {
          if (isLiveAutoScrollReady()) scrollToCurrentLiveCue();
        });
      }
    }
  },
  onSummaryChange: (summary, extra) => applySummaryChaptersIfMissing(summary, extra),
});

batchSummaryCtrl = el("batchTableWrap") && el("batchSummaryWrap")
  ? createSummaryController({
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
          showToast(_tr("toast.previewNoneTitle", "미리보기 영상 없음"), _tr("toast.previewNoneBody", "영상 미리보기가 로드된 상태에서 타임라인 이동이 가능합니다."), true);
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
    })
  : null;

el("videoPreview")?.addEventListener("timeupdate", () => {
  batchSummaryCtrl?.syncPlaybackTime(Number(el("videoPreview")?.currentTime || 0));
});

window.SubstreamLexicon?.initLexiconManager?.({
  getActiveSessionId: () => state.liveSessionId || state.liveExportSessionId || null,
  getCurrentMediaIdentity: () => state.liveVideoPath || "",
  getCurrentSegments: () => (state.liveSegments?.length ? state.liveSegments : state.segments),
  getDefaultSourceLang: () => {
    const raw = String(state.liveDetectedLanguage || el("playerSourceLang")?.value || "en").trim().toLowerCase();
    return raw && raw !== "auto" ? raw : "en";
  },
  getDefaultTargetLang: () => {
    const raw = String(el("playerTargetLang")?.value || "auto").trim().toLowerCase();
    return (raw && raw !== "auto") ? raw : resolveDefaultTargetLang();
  },
  getActiveTranslatorModel: () => String(el("playerLlmModel")?.value || "").trim(),
  getTtsOptions: () => ({
    engine: String(el("liveTtsEngine")?.value || el("settingsTtsEngine")?.value || "supertonic"),
    voiceId: String(el("liveTtsVoice")?.value || el("settingsTtsVoice")?.value || "auto"),
    speed: Number(el("liveTtsSpeed")?.value || el("settingsTtsSpeed")?.value || 1.08),
  }),
  showToast: (title, msg, isErr = false) => showToast(title, msg, isErr),
  onAppliedToSession: (applied) => {
    if (!applied) return;
    const updSegs = Array.isArray(applied.updated_segments) ? applied.updated_segments : [];
    const wrap = el("liveTranscriptWrap");
    for (const seg of updSegs) {
      upsertLiveTranscriptCard(seg);
      const card = wrap?.querySelector?.(`.transcript-card[data-index="${seg.index}"]`);
      if (card?.classList) {
        card.classList.remove("is-lexicon-flash");
        void card.offsetWidth;
        card.classList.add("is-lexicon-flash");
      }
    }
    const ttsIndices = Array.isArray(applied.tts_invalidate_indices) ? applied.tts_invalidate_indices : [];
    if (ttsIndices.length && typeof liveTtsDubber?.invalidateSegments === "function") {
      liveTtsDubber.invalidateSegments(ttsIndices);
    }
    liveOverlayCtrl?.sync?.();
  },
});

// ============================================================================
// 독립 데스크톱 앱 창(pywebview) 타이틀바 드래그 · 창 제어 · 안전 종료 UI 연동
// ============================================================================
let devReloadWaiting = false;
let devReloadReady = false;
let pendingDevReloadPayload = null;
window.__snapDevReloadNotice = (message, opts = {}) => {
  const raw = String(message || "").trim();
  if (!raw) return;
  const text = raw === "기존 창에서 서버를 다시 시작합니다."
    ? _tr("devReload.serverRestarting", raw)
    : raw === "코드를 적용하지 못했습니다. 다시 실행해 주세요."
    ? _tr("devReload.cancelApplyFail", raw)
    : raw;
  console.info(_tr("devReload.noticeTitle", "코드 새로고침"), text);
  if (typeof showToast === "function") {
    showToast(opts.title || _tr("devReload.noticeTitle", "코드 새로고침"), text, Boolean(opts.isError));
  }
};
window.__snapPrepareDevReload = needsServer => {
  if (devReloadReady) return true;
  const settings = el("settingsModal");
  if (settings && !settings.classList.contains("hidden")) closeSettingsModal();
  document.querySelector("dialog.channel-library[open]")?.close();
  closeAllToolbarDropdowns();
  closeRecentVideosMenu();
  for (const popover of document.querySelectorAll(":popover-open")) popover.hidePopover();
  const video = el("liveVideo");
  const blocked = (video && !video.paused && !video.ended) ||
    state.liveStarting || state.liveResolving || (state.liveSessionId && !state.liveCompleted) ||
    document.fullscreenElement || el("liveVideoStage")?.classList.contains("is-pseudo-fullscreen") ||
    document.querySelector(".modal-backdrop:not(.hidden), dialog[open], #appShutdownOverlay:not(.hidden)");
  if (blocked) {
    if (!devReloadWaiting) {
      devReloadWaiting = true;
      window.__snapDevReloadNotice(_tr("devReload.waitPlay", "재생이나 자막 작업이 끝나고 진행 중인 대화상자가 닫히면 초기화합니다."));
    }
    return false;
  }
  if (!document.body.inert) {
    document.body.inert = true;
    if (!needsServer) window.__snapDevReloadNotice(_tr("devReload.reloadingUi", "화면 코드를 새로 불러옵니다."));
    youtubeClipboardPreview?.dismiss();
    void Promise.race([
      Promise.resolve().then(() => flushPlayerSplitSave?.()),
      new Promise(resolve => setTimeout(resolve, 700)),
    ]).catch(() => {}).finally(() => { devReloadReady = true; });
  }
  return false;
};
window.__snapDeferDevReload = () => {
  devReloadReady = false;
  document.body.inert = false;
  if (!devReloadWaiting) {
    devReloadWaiting = true;
    window.__snapDevReloadNotice(_tr("devReload.deferWork", "백그라운드 작업이 끝나면 코드를 적용합니다."));
  }
};
window.__snapCancelDevReload = message => {
  devReloadWaiting = devReloadReady = false;
  document.body.inert = false;
  window.__snapDevReloadNotice(message, { title: _tr("devReload.failTitle", "코드 새로고침 실패"), isError: true });
};
window.__snapVerifyDevReloadPayload = (payload, runtime) => {
  if (!payload) return null;
  const tr = (key, fallback, vars = null) => (
    typeof window !== "undefined" && window?.SnapI18n?.tr ? window.SnapI18n.tr(key, fallback, vars) : fallback
  );
  if (typeof payload === "string") {
    return { title: tr("devReload.noticeTitle", "코드 새로고침"), body: payload, isError: false };
  }
  const serverMismatch = Boolean(
    runtime && (runtime.server_restart_needed || (payload.nextServerRev && runtime.server_rev && runtime.server_rev !== payload.nextServerRev))
  );
  const pidText = payload.serverChanged && payload.prevPid && runtime?.pid
    ? `PID ${payload.prevPid}→${runtime.pid}`
    : runtime?.pid ? `PID ${runtime.pid}` : "";
  const uiTag = (runtime?.ui_rev || payload.nextUiRev || "").slice(0, 6);
  const srvTag = (runtime?.server_rev || payload.nextServerRev || "").slice(0, 6);
  const revParts = [uiTag ? `UI ${uiTag}` : "", srvTag ? `Server ${srvTag}` : "", pidText].filter(Boolean);
  const detailLine = revParts.length ? ` (${revParts.join(" · ")})` : "";
  if (serverMismatch) {
    return {
      title: tr("devReload.mismatchTitle", "서버 코드 불일치 감지"),
      body: tr(
        "devReload.mismatchBody",
        `서버가 이전 리비전(${srvTag || "unknown"})으로 응답했습니다. start_snapplayer.bat --restart로 다시 시작해 주세요.`,
        { rev: srvTag || "unknown" }
      ),
      isError: true,
    };
  }
  const hasI18n = typeof window !== "undefined" && Boolean(window?.SnapI18n?.tr);
  const resolvedBody = !hasI18n
    ? String(payload.message || "")
    : payload.launcherChanged
    ? tr("devReload.bodyLauncher", payload.message || "화면을 초기화했습니다. 창 실행 코드 변경은 --restart가 필요합니다.")
    : payload.serverChanged && payload.uiChanged
    ? tr("devReload.bodyServerUi", payload.message || "서버 재시작과 화면 새로고침으로 최신 코드를 적용했습니다.")
    : payload.serverChanged
    ? tr("devReload.bodyServerOnly", payload.message || "서버를 재시작해 백엔드 최신 코드를 적용했습니다.")
    : payload.uiChanged
    ? tr("devReload.bodyUiOnly", payload.message || "화면 코드를 새로 불러와 UI 변경을 적용했습니다.")
    : tr("devReload.bodyNoChange", payload.message || "변경된 파일이 없어 현재 화면만 초기화했습니다.");
  if (payload.launcherChanged) {
    return {
      title: tr("devReload.launcherTitle", "화면 갱신 · 런처 재시작 필요"),
      body: `${resolvedBody}${detailLine}`,
      isError: true,
    };
  }
  return {
    title: tr("devReload.okTitle", "코드 갱신 확인됨"),
    body: `${resolvedBody}${detailLine}`,
    isError: false,
  };
};
window.__snapFinalizeDevReloadCheck = runtime => {
  if (!pendingDevReloadPayload) return;
  const payload = pendingDevReloadPayload;
  pendingDevReloadPayload = null;
  const verdict = window.__snapVerifyDevReloadPayload(payload, runtime);
  if (verdict) {
    window.__snapDevReloadNotice(verdict.body, { title: verdict.title, isError: verdict.isError });
  }
};
try {
  const rawReload = sessionStorage.getItem("snapplayer.devReload");
  sessionStorage.removeItem("snapplayer.devReload");
  if (rawReload) {
    try {
      const parsed = JSON.parse(rawReload);
      pendingDevReloadPayload = parsed && typeof parsed === "object" ? parsed : rawReload;
    } catch {
      pendingDevReloadPayload = rawReload;
    }
    setTimeout(() => {
      if (pendingDevReloadPayload) window.__snapFinalizeDevReloadCheck(null);
    }, 2500);
  }
} catch {}

window.__snapDesktopUpdateShutdown = function __snapDesktopUpdateShutdown(payload) {
  const overlay = el("appShutdownOverlay");
  if (!overlay) return;
  youtubeClipboardPreview?.dismiss();
  overlay.classList.remove("hidden");

  const spinner = el("appShutdownSpinner");
  const titleEl = el("appShutdownTitle");
  const footerEl = el("appShutdownFooterText");
  const isDone = Boolean(payload?.done);
  const steps = Array.isArray(payload?.steps) ? payload.steps : [];
  const environmentFailed = steps.some((step) => step.id === "environment" && step.status === "error");
  if (spinner) spinner.classList.toggle("is-done", isDone);
  if (titleEl) titleEl.textContent = isDone ? _tr("shutdown.doneTitle", "안전 종료 완료") : _tr("shutdown.runningTitle", "SnapPlayer 안전 종료 중…");
  if (footerEl) {
    footerEl.textContent = isDone
      ? (environmentFailed ? _tr("shutdown.doneEnvErrFooter", "일부 창 환경을 저장하지 못했습니다. 서버 정리를 마치고 창을 닫습니다.") : _tr("shutdown.doneFooter", "환경 저장과 서버 정리를 마쳤습니다."))
      : _tr("shutdown.footer", "창을 강제로 닫지 않아도 정리가 끝나면 자동으로 종료됩니다.");
  }

  for (const step of steps) {
    const li = overlay.querySelector(`.shutdown-step[data-step-id="${step.id}"]`);
    if (!li) continue;
    li.classList.toggle("is-running", step.status === "running");
    li.classList.toggle("is-done", step.status === "done");
    li.classList.toggle("is-error", step.status === "error");
    const detailEl = li.querySelector(".shutdown-step-detail");
    if (detailEl) {
      if (step.detail) {
        detailEl.textContent = step.detail;
      } else if (step.status === "done") {
        detailEl.textContent = _tr("shutdown.stepDone", "완료");
      } else if (step.status === "running") {
        detailEl.textContent = _tr("shutdown.stepRunning", "진행 중…");
      } else {
        detailEl.textContent = _tr("shutdown.stepWait", "대기 중");
      }
    }
  }
};

function initDesktopShellIntegration() {
  let bound = false;

  const syncMaxButtonIcon = (maximized) => {
    const isMax = Boolean(maximized);
    document.body.classList.toggle("desktop-maximized", isMax);
    const maxBtn = el("winMaxBtn");
    if (!maxBtn) return;
    maxBtn.querySelector(".ico-win-max")?.classList.toggle("hidden", isMax);
    maxBtn.querySelector(".ico-win-restore")?.classList.toggle("hidden", !isMax);
    maxBtn.title = isMax ? _tr("win.restore", "이전 크기로 복원") : _tr("win.maximize", "최대화");
  };
  window.__snapSyncMaxButtonIcon = syncMaxButtonIcon;

  const activateDesktopShell = () => {
    const isDesktop =
      Boolean(window.pywebview?.api) ||
      new URLSearchParams(window.location.search).get("desktop") === "1";
    if (!isDesktop) return;
    document.body.classList.add("desktop-app");

    window.pywebview?.api?.get_window_state?.()?.then?.((st) => {
      if (st && typeof st.maximized === "boolean") syncMaxButtonIcon(st.maximized);
    })?.catch?.(() => {});

    if (bound) {
      return;
    }
    bound = true;

    const topbar = el("desktopTopbar");
    if (topbar) {
      const isInteractiveTopbarTarget = (target) =>
        Boolean(target?.closest?.("button, a, input, select, textarea, [role='button'], .window-controls"));

      const topbarDragBinder = bindDesktopWindowDrag(topbar, {
        thresholdPx: 4,
        shouldIgnoreTarget: isInteractiveTopbarTarget,
        onDragResult: (res) => {
          if (res && typeof res.maximized === "boolean") syncMaxButtonIcon(res.maximized);
        },
      });

      topbar.addEventListener("dblclick", (e) => {
        topbarDragBinder.cancel();
        if (isInteractiveTopbarTarget(e.target)) return;
        window.pywebview?.api?.toggle_maximize?.()?.then?.((res) => {
          if (res && typeof res.maximized === "boolean") syncMaxButtonIcon(res.maximized);
        })?.catch?.(() => {});
      });
    }

    el("winMinBtn")?.addEventListener("click", () => {
      window.pywebview?.api?.minimize?.();
    });
    el("winMaxBtn")?.addEventListener("click", () => {
      window.pywebview?.api?.toggle_maximize?.()?.then?.((res) => {
        if (res && typeof res.maximized === "boolean") syncMaxButtonIcon(res.maximized);
      })?.catch?.(() => {});
    });
    el("winCloseBtn")?.addEventListener("click", async () => {
      if (window.pywebview?.api?.request_app_close) {
        window.__snapDesktopUpdateShutdown({ active: true, done: false, steps: [] });
        const splitSaved = !flushPlayerSplitSave || await Promise.race([
          flushPlayerSplitSave(), new Promise((resolve) => setTimeout(() => resolve(false), 500)),
        ]);
        window.pywebview.api.request_app_close(splitSaved);
      }
    });

    el("windowResizeEdges")?.querySelectorAll("[data-resize-edge]")?.forEach((edgeEl) => {
      edgeEl.addEventListener("mousedown", (e) => {
        if (e.button !== 0) return;
        const edge = edgeEl.getAttribute("data-resize-edge");
        if (edge) window.pywebview?.api?.start_resize?.(edge);
      });
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "F11" && document.body.classList.contains("desktop-app")) {
        e.preventDefault();
        liveOverlayCtrl?.toggleFullscreen?.();
      }
    });
  };

  activateDesktopShell();
  window.addEventListener("pywebviewready", activateDesktopShell);
}

initDesktopShellIntegration();
el("playerPathThumbnail")?.addEventListener("click", () => {
  el("playerVideoPath")?.focus();
  showRecentVideosForPathInput();
});
window.addEventListener("resize", hideRecentThumbnailPreview);
window.addEventListener("blur", hideRecentThumbnailPreview);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") hideRecentThumbnailPreview();
}, true);
document.addEventListener("scroll", (event) => {
  if (recentThumbnailHover && event.target.contains?.(recentThumbnailHover.slot)) hideRecentThumbnailPreview();
}, true);
syncResponsivePlayerLayout();
el("playerWorkspace")?.addEventListener("mouseup", (e) => {
  if (e.button !== 3) return;
  if (window.__snapYoutubeHome?.isActive?.()) return;
  if (state._openedFromYoutubeHome || isYouTubeUrl(state.liveVideoPath)) {
    e.preventDefault();
    if (typeof window.__snapExitFullscreen === "function") {
      window.__snapExitFullscreen({ restorePlayback: false });
    } else {
      liveOverlayCtrl?.exitFullscreen?.({ restorePlayback: false });
    }
    window.__snapYoutubeHome?.enter?.({ pausePlayback: true });
  }
});
if (typeof ResizeObserver === "function" && el("liveDropZone")?.parentElement) {
  const playerLayoutObserver = new ResizeObserver(syncResponsivePlayerLayout);
  playerLayoutObserver.observe(el("playerGrid"));
  playerLayoutObserver.observe(el("liveDropZone"));
}
