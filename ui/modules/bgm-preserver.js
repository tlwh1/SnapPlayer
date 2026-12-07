/**
 * SnapPlayer 배경음(BGM/SFX) 보존 AI 더빙 컨트롤러.
 *
 * 원음 보컬을 제거한 반주 스템(/api/audio/separation/{stem_id}/instrumental)을
 * 비동기 생성·폴링한 뒤 <video> 재생 위치·배속과 동기화해
 * AI 더빙 발화 중에도 영화·강의의 BGM/효과음을 자연스럽게 유지합니다.
 */
(function initSnapPlayerBgmPreserver(globalScope) {
  "use strict";

  const STORAGE_KEY = "snapplayer.tts.preserve_bgm";
  const POLL_FAST_MS = 350;
  const POLL_INTERVAL_MS = 950;
  const DRIFT_TOLERANCE_SEC = 0.25;
  const SEEK_COOLDOWN_MS = 380;

  function _bpTr(key, koFallback) {
    if (typeof window !== "undefined" && window.SnapI18n?.tr) {
      return window.SnapI18n.tr(key, koFallback);
    }
    return String(koFallback ?? key);
  }

  function loadPreserveBgmPref() {
    try {
      return globalScope.localStorage?.getItem(STORAGE_KEY) === "1";
    } catch {
      return false;
    }
  }

  function savePreserveBgmPref(enabled) {
    try {
      globalScope.localStorage?.setItem(STORAGE_KEY, enabled ? "1" : "0");
    } catch {
      // 스토리지 접근 불가 환경에서는 무시
    }
  }

  function createBgmPreserver(opts = {}) {
    const getVideo = opts.getVideo || (() => null);
    const getSessionId = opts.getSessionId || (() => "");
    const getVideoPath = opts.getVideoPath || (() => "");
    const isTtsEnabled = opts.isTtsEnabled || (() => false);
    const canStartSeparation = opts.canStartSeparation || (() => true);
    const canRouteStem = opts.canRouteStem || (() => true);
    const hasCustomStemOutput = typeof opts.setStemOutput === "function";
    const setStemOutput = opts.setStemOutput || (() => false);
    const onStatus = opts.onStatus || (() => {});
    const onRestoreRouting = opts.onRestoreRouting || (() => {});

    let enabled = loadPreserveBgmPref();
    let audioEl = null;
    let standbyAudioEl = null;
    let swapToken = 0;
    let cleanupStandbyListeners = null;
    let activeKey = "";
    let activeStemId = "";
    let readyUrl = "";
    let readyIsPartial = false;
    let readyRevision = 0;
    let readyStartSec = 0;
    let readyEndSec = 0;
    let durationSec = 0;
    let progressPct = 0;
    let etaSec = null;
    let stageLabel = "";
    let lastBackendId = "";
    let currentPhase = "idle";
    let lastError = "";
    let stemActive = false;
    let stemRouted = false;
    let playingSpan = null;
    let pollTimer = null;
    let syncTimer = null;
    let destroyed = false;
    let lastSeekAtMs = 0;
    let lastForcedPollAtMs = 0;
    let startingInFlightKey = "";

    function bindAudioReadiness(element) {
      if (element.dataset.bgmBound) return;
      element.dataset.bgmBound = "1";
      for (const event of ["loadedmetadata", "canplay", "playing"]) {
        element.addEventListener(event, () => {
          if (audioEl === element) syncPlayback(event === "loadedmetadata");
        });
      }
      for (const event of ["waiting", "seeking", "error", "ended"]) {
        element.addEventListener(event, () => {
          if (audioEl !== element) return;
          routeStem(false, true);
        });
      }
    }

    function buildStatusPayload(extra = {}) {
      return {
        phase: currentPhase,
        backendId: lastBackendId,
        stemId: activeStemId,
        readyStartSec,
        readyEndSec,
        durationSec,
        progressPct,
        etaSec,
        stageLabel,
        isPartial: readyIsPartial,
        error: lastError,
        ...extra,
      };
    }

    function applyTelemetryFromResponse(data) {
      if (!data || typeof data !== "object") return;
      if (data.backend_id) {
        lastBackendId = String(data.backend_id);
      }
      if (Number.isFinite(Number(data.duration_sec)) && Number(data.duration_sec) > 0) {
        durationSec = Number(data.duration_sec);
      }
      if (Number.isFinite(Number(data.ready_start_sec))) {
        readyStartSec = Math.max(0, Number(data.ready_start_sec));
      }
      if (Number.isFinite(Number(data.ready_end_sec))) {
        readyEndSec = Math.max(readyStartSec, Number(data.ready_end_sec));
      }
      if (Number.isFinite(Number(data.progress_pct))) {
        progressPct = Math.max(0, Math.min(100, Number(data.progress_pct)));
      }
      if (data.eta_sec !== undefined && data.eta_sec !== null && Number.isFinite(Number(data.eta_sec))) {
        etaSec = Math.max(0, Number(data.eta_sec));
      } else if (data.status === "completed") {
        etaSec = 0;
      }
      if (typeof data.stage_label === "string") {
        stageLabel = data.stage_label;
      }
    }

    function ensureAudioElement() {
      if (audioEl || typeof document === "undefined") return audioEl;
      let existing = document.getElementById("liveBgmAudio");
      if (!existing) {
        existing = document.createElement("audio");
        existing.id = "liveBgmAudio";
        existing.preload = "auto";
        existing.style.display = "none";
        document.body.appendChild(existing);
      }
      bindAudioReadiness(existing);
      audioEl = existing;
      return audioEl;
    }

    function ensureStandbyAudioElement() {
      if (typeof document === "undefined") return null;
      if (standbyAudioEl && standbyAudioEl !== audioEl) return standbyAudioEl;
      let existing = document.getElementById("liveBgmAudioStandby");
      if (!existing || existing === audioEl) {
        existing = document.createElement("audio");
        existing.id = "liveBgmAudioStandby";
        existing.preload = "auto";
        existing.style.display = "none";
        document.body.appendChild(existing);
      }
      if (existing === audioEl) return null;
      bindAudioReadiness(existing);
      standbyAudioEl = existing;
      return standbyAudioEl;
    }

    function clearTimers() {
      if (pollTimer) {
        clearTimeout(pollTimer);
        pollTimer = null;
      }
      if (syncTimer) {
        clearInterval(syncTimer);
        syncTimer = null;
      }
    }

    function cancelStemOnServer(stemId) {
      const cleanId = String(stemId || "").trim();
      if (!cleanId) return;
      try {
        fetch(`/api/audio/separation/${encodeURIComponent(cleanId)}/cancel`, {
          method: "POST",
          keepalive: true,
        }).catch(() => {});
      } catch {
        // 테스트·언로드 환경에서는 무시
      }
    }

    function cancelPendingSeparationIfAny() {
      startingInFlightKey = "";
      const pendingId = activeStemId;
      const isIncomplete = Boolean(pendingId && (!readyUrl || readyIsPartial));
      if (isIncomplete) {
        cancelStemOnServer(pendingId);
      }
      if (!readyUrl || readyIsPartial) {
        activeKey = "";
        activeStemId = "";
        readyUrl = "";
        readyIsPartial = false;
        readyRevision = 0;
        readyStartSec = 0;
        readyEndSec = 0;
        progressPct = 0;
        etaSec = null;
        stageLabel = "";
        currentPhase = "idle";
        lastError = "";
      }
    }

    function releaseAudioAndMute() {
      swapToken += 1;
      if (cleanupStandbyListeners) {
        cleanupStandbyListeners();
        cleanupStandbyListeners = null;
      }
      clearTimers();
      for (const node of [audioEl, standbyAudioEl]) {
        if (!node) continue;
        try {
          node.pause();
        } catch {
          // ignore
        }
      }
      stemActive = false;
      routeStem(false, true);
    }

    function routeStem(next, immediate = false) {
      let targetRouted = Boolean(next);
      if (audioEl) {
        const managed = setStemOutput(audioEl, targetRouted, immediate);
        if (targetRouted && hasCustomStemOutput && !managed) {
          targetRouted = false;
        }
        audioEl.muted = Boolean(getVideo()?.muted || (!targetRouted && (!managed || immediate)));
      }
      if (stemRouted === targetRouted) return;
      stemRouted = targetRouted;
      onRestoreRouting();
    }

    function syncPlayback(forceSeek = false) {
      if (!enabled || !isTtsEnabled() || !readyUrl || !audioEl) return;
      const video = getVideo();
      if (!video || !playingSpan) return;

      const videoTime = Number(video.currentTime || 0);
      const { partial, startSec, endSec } = playingSpan;
      if (partial) {
        const endBound = endSec > startSec + 1.0 ? endSec - (stemRouted ? 0.12 : 0.5) : endSec;
        const inWindow =
          videoTime >= startSec && (endSec <= startSec || videoTime <= endBound);
        if (!inWindow) {
          if (!audioEl.paused) {
            try {
              audioEl.pause();
            } catch {
              // ignore
            }
          }
          if (stemActive) {
            stemActive = false;
          }
          routeStem(false, true);
          // 스킵/경계 이탈 시 백엔드 커서 추적 분리 가속을 위해 즉시 상태 폴링 예약
          if (readyIsPartial && activeStemId && activeKey && pollTimer) {
            const nowPollMs = typeof performance !== "undefined" ? performance.now() : Date.now();
            if (nowPollMs - lastForcedPollAtMs >= 280) {
              lastForcedPollAtMs = nowPollMs;
              clearTimeout(pollTimer);
              const snapStemId = activeStemId;
              const snapKey = activeKey;
              pollTimer = setTimeout(() => pollJob(snapStemId, snapKey), 50);
            }
          }
          return;
        }
        if (!stemActive) {
          stemActive = true;
          onRestoreRouting();
        }
      }

      // 마스터 음소거·볼륨 UI(video.muted / video.volume)는 건드리지 않고 그대로 추종하여 TTS 성우 음성과 공존
      if (!stemRouted) audioEl.muted = true;

      const targetRate = Number(video.playbackRate || 1.0);
      if (Math.abs((audioEl.playbackRate || 1.0) - targetRate) > 0.01) {
        try {
          audioEl.playbackRate = targetRate;
        } catch {
          // ignore
        }
      }

      // 보컬 제거 스템은 이미 원음 보컬이 빠져 있으므로 더빙 중 원음 감쇠(덕킹)를 적용하지 않고 메인 음량 그대로 재생한다
      const targetVol = Math.max(0, Math.min(1, Number(video.volume ?? 1.0)));
      if (Math.abs((audioEl.volume ?? 1.0) - targetVol) > 0.02) {
        audioEl.volume = targetVol;
      }

      const targetTime = Math.max(0, partial ? videoTime - startSec : videoTime);
      const audioReady = audioEl.readyState === undefined || Number(audioEl.readyState) >= 1;
      const isSeeking = Boolean(audioEl.seeking);
      const nowMs = typeof performance !== "undefined" ? performance.now() : Date.now();
      const timeDiff = Math.abs((audioEl.currentTime || 0) - targetTime);
      const alignmentTolerance = DRIFT_TOLERANCE_SEC;
      const canSeekNow =
        audioReady &&
        !isSeeking &&
        (forceSeek ? timeDiff > 0.06 : timeDiff > alignmentTolerance && nowMs - lastSeekAtMs >= SEEK_COOLDOWN_MS);
      if (canSeekNow) {
        try {
          if (!Number.isNaN(targetTime) && Number.isFinite(targetTime)) {
            audioEl.currentTime = Math.max(0, targetTime);
            lastSeekAtMs = nowMs;
          }
        } catch {
          // 메타데이터 로드 전 탐색은 loadedmetadata/다음 tick에서 보정
        }
      }

      const videoReadyToPlay = video.readyState === undefined || Number(video.readyState) >= 3;
      if (video.paused || video.ended || !videoReadyToPlay) {
        if (typeof audioEl.pause === "function") {
          audioEl.pause();
        }
        if (standbyAudioEl && standbyAudioEl !== audioEl && typeof standbyAudioEl.pause === "function") {
          standbyAudioEl.pause();
        }
      } else if (audioEl.paused && audioReady) {
        const started = audioEl;
        void started.play().then(() => {
          const curVideo = getVideo();
          if (!curVideo || curVideo.paused || curVideo.ended) {
            try { started.pause(); } catch {}
            return;
          }
          if (started === audioEl) syncPlayback();
        }).catch(() => {});
      }
      const aligned = Math.abs(Number(audioEl.currentTime || 0) - targetTime) <= alignmentTolerance;
      const ready = Boolean(videoReadyToPlay && !video.paused && !video.seeking && !video.ended && !audioEl.paused &&
        !audioEl.seeking && !audioEl.ended && (audioEl.readyState === undefined || audioEl.readyState >= 3) && aligned);
      routeStem(ready && canRouteStem(stemRouted), !ready);
    }

    function activateReadyStem(url, backendId, meta = {}) {
      readyUrl = url;
      if (backendId) {
        lastBackendId = String(backendId);
      }
      if (Object.prototype.hasOwnProperty.call(meta, "isPartial")) {
        readyIsPartial = Boolean(meta.isPartial);
        readyRevision = Number(meta.revision || 0);
        readyStartSec = Number(meta.readyStartSec || 0);
        readyEndSec = Number(meta.readyEndSec || 0);
      }
      currentPhase = readyIsPartial ? "partial" : "ready";
      lastError = "";
      if (readyIsPartial) {
        if (Number.isFinite(Number(meta.progressPct))) {
          progressPct = Math.max(progressPct, Math.min(99, Number(meta.progressPct)));
        }
        if (meta.etaSec !== undefined && meta.etaSec !== null && Number.isFinite(Number(meta.etaSec))) {
          etaSec = Math.max(0, Number(meta.etaSec));
        }
      } else {
        progressPct = 100;
        etaSec = 0;
      }
      const el = ensureAudioElement();
      if (!el) return;
      const nextSpan = { partial: readyIsPartial, startSec: readyStartSec, endSec: readyEndSec };
      const isNewSrc = el.getAttribute("src") !== url;
      const prevSrc = el.getAttribute("src");
      const standby =
        stemActive &&
        isNewSrc &&
        prevSrc &&
        !el.paused &&
        typeof el.removeEventListener === "function"
          ? ensureStandbyAudioElement()
          : null;
      const canDoubleBuffer = Boolean(
        standby && standby !== el && typeof standby.removeEventListener === "function"
      );

      if (canDoubleBuffer) {
        // 기존 스템을 유지하면서 보조 <audio>에 다음 리비전을 준비·시크·재생 완료한 뒤 무중단 교체한다.
        if (cleanupStandbyListeners) {
          cleanupStandbyListeners();
          cleanupStandbyListeners = null;
        }
        const myToken = ++swapToken;
        let swapped = false;
        const computeStandbyTarget = () => {
          const video = getVideo();
          const videoTime = Number(video?.currentTime || 0);
          return Math.max(0, nextSpan.partial ? videoTime - nextSpan.startSec : videoTime);
        };
        const detachListeners = () => {
          standby.removeEventListener("loadedmetadata", onMetaReady);
          standby.removeEventListener("canplay", onBufferReady);
          standby.removeEventListener("seeked", onBufferReady);
          standby.removeEventListener("playing", tryCommitSwap);
          standby.removeEventListener("error", abortSwap);
          if (cleanupStandbyListeners === detachListeners) {
            cleanupStandbyListeners = null;
          }
        };
        const isSwapValid = () =>
          !swapped && !destroyed && myToken === swapToken && enabled && isTtsEnabled();
        const tryCommitSwap = () => {
          if (!isSwapValid()) {
            detachListeners();
            if (!swapped) {
              try {
                standby.pause();
              } catch {
                // ignore
              }
            }
            return;
          }
          const video = getVideo();
          const mustPlay = Boolean(video && !video.paused && !video.ended);
          if (standby.seeking || (standby.readyState !== undefined && standby.readyState < 3)) return;
          if (mustPlay && standby.paused) return;
          swapped = true;
          detachListeners();
          const wasRouted = stemRouted;
          const oldEl = audioEl;
          try {
            standby.playbackRate = Number(video?.playbackRate || 1.0);
            standby.volume = Math.max(0, Math.min(1, Number(video?.volume ?? el.volume ?? 1.0)));
          } catch {
            // ignore
          }
          audioEl = standby;
          playingSpan = nextSpan;
          standbyAudioEl = oldEl;
          lastSeekAtMs = 0;
          if (oldEl && oldEl !== audioEl) {
            try {
              setStemOutput(oldEl, false, true);
              oldEl.muted = true;
              oldEl.pause();
            } catch {
              // ignore
            }
          }
          if (wasRouted && canRouteStem(true)) {
            routeStem(true, true);
          }
          syncPlayback(false);
        };
        const onMetaReady = () => {
          if (!isSwapValid()) return;
          const targetTime = computeStandbyTarget();
          if (standby.seeking) return;
          try {
            if (Number.isFinite(targetTime) && Math.abs(Number(standby.currentTime || 0) - targetTime) > 0.08) {
              standby.currentTime = targetTime;
            }
          } catch {
            // ignore
          }
        };
        const onBufferReady = () => {
          if (!isSwapValid()) return;
          const targetTime = computeStandbyTarget();
          if (standby.seeking) return;
          try {
            if (Number.isFinite(targetTime) && Math.abs(Number(standby.currentTime || 0) - targetTime) > DRIFT_TOLERANCE_SEC) {
              standby.currentTime = targetTime;
              return;
            }
            standby.muted = true;
            standby.playbackRate = Number(getVideo()?.playbackRate || 1.0);
            standby.volume = Math.max(0, Math.min(1, Number(getVideo()?.volume ?? el.volume ?? 1.0)));
          } catch {
            // ignore
          }
          const video = getVideo();
          if (video && !video.paused && !video.ended) {
            void Promise.resolve(standby.play()).then(() => {
              const curVideo = getVideo();
              if (!curVideo || curVideo.paused || curVideo.ended) {
                try { standby.pause(); } catch {}
                return;
              }
              if (isSwapValid()) tryCommitSwap();
            }).catch(() => abortSwap());
          } else {
            tryCommitSwap();
          }
        };
        const abortSwap = () => {
          detachListeners();
        };
        cleanupStandbyListeners = detachListeners;
        standby.addEventListener("loadedmetadata", onMetaReady);
        standby.addEventListener("canplay", onBufferReady);
        standby.addEventListener("seeked", onBufferReady);
        standby.addEventListener("playing", tryCommitSwap);
        standby.addEventListener("error", abortSwap);
        standby.muted = true;
        standby.src = url;
        standby.load();
      } else if (isNewSrc) {
        if (cleanupStandbyListeners) {
          cleanupStandbyListeners();
          cleanupStandbyListeners = null;
        }
        swapToken += 1;
        routeStem(false, true);
        playingSpan = nextSpan;
        lastSeekAtMs = 0;
        el.muted = true;
        el.src = url;
        el.load();
      } else if (Object.prototype.hasOwnProperty.call(meta, "isPartial")) {
        playingSpan = nextSpan;
      }
      if (!stemActive) {
        stemActive = true;
        onRestoreRouting();
      }
      onStatus(buildStatusPayload());
      // 새 소스 로드 직후에는 loadedmetadata/canplay 이벤트가 준비된 뒤 첫 Seek를 실행해 Range 연결 중단 최소화
      if (!canDoubleBuffer && (!isNewSrc || Number(el.readyState || 0) >= 1)) {
        syncPlayback(true);
      }
      if (!syncTimer) {
        syncTimer = setInterval(() => syncPlayback(false), 180);
      }
    }

    async function pollJob(stemId, key) {
      if (destroyed || !enabled || !isTtsEnabled() || key !== activeKey) return;
      try {
        const curPb = Number(getVideo()?.currentTime);
        const pbQuery = Number.isFinite(curPb) && curPb >= 0 ? `?playback_sec=${curPb.toFixed(2)}` : "";
        const res = await fetch(`/api/audio/separation/${encodeURIComponent(stemId)}${pbQuery}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        if (destroyed || key !== activeKey || !enabled || !isTtsEnabled()) {
          if (data?.stem_id && data?.status !== "completed") {
            cancelStemOnServer(data.stem_id);
          }
          return;
        }

        applyTelemetryFromResponse(data);

        if (data.status === "partial" && data.instrumental_url) {
          const nextRev = Number(data.revision || 1);
          if (data.instrumental_url !== readyUrl || nextRev !== readyRevision || !readyIsPartial) {
            activateReadyStem(data.instrumental_url, data.backend_id || "auto", {
              isPartial: true,
              revision: nextRev,
              readyStartSec: Number(data.ready_start_sec || 0),
              readyEndSec: Number(data.ready_end_sec || 0),
              progressPct,
              etaSec,
            });
          } else {
            currentPhase = "partial";
            onStatus(buildStatusPayload());
          }
          const nearEdge =
            readyEndSec > 0 &&
            Number.isFinite(curPb) &&
            (readyEndSec - curPb <= 8.0 || curPb < readyStartSec || curPb > readyEndSec);
          pollTimer = setTimeout(() => pollJob(stemId, key), nearEdge ? POLL_FAST_MS : POLL_INTERVAL_MS);
          return;
        }
        if (data.status === "completed" && data.instrumental_url) {
          activateReadyStem(data.instrumental_url, data.backend_id || "auto", {
            isPartial: false,
            revision: Number(data.revision || 2),
            readyStartSec: 0,
            readyEndSec: Number(data.ready_end_sec || data.duration_sec || 0),
          });
          return;
        }
        if (data.status === "cancelled") {
          releaseAudioAndMute();
          currentPhase = "idle";
          progressPct = 0;
          etaSec = null;
          stageLabel = "";
          lastError = "";
          onStatus(buildStatusPayload());
          return;
        }
        if (data.status === "failed") {
          currentPhase = "error";
          lastError = data.error || _bpTr("mod.bgmSepFail", "음원 분리 실패");
          onStatus(buildStatusPayload());
          releaseAudioAndMute();
          return;
        }
        currentPhase = "separating";
        onStatus(buildStatusPayload());
        pollTimer = setTimeout(() => pollJob(stemId, key), readyUrl ? POLL_INTERVAL_MS : POLL_FAST_MS);
      } catch (err) {
        currentPhase = "error";
        lastError = err?.message || _bpTr("mod.bgmPollFail", "상태 조회 실패");
        onStatus(buildStatusPayload());
        releaseAudioAndMute();
      }
    }

    async function ensureSeparationStarted() {
      if (!enabled || !isTtsEnabled()) {
        releaseAudioAndMute();
        currentPhase = "idle";
        onStatus(buildStatusPayload());
        return;
      }
      const sessionId = String(getSessionId() || "").trim();
      const videoPath = String(getVideoPath() || "").trim();
      if (!sessionId && !videoPath) {
        currentPhase = "idle";
        onStatus(buildStatusPayload());
        return;
      }
      if (!canStartSeparation()) {
        currentPhase = "idle";
        onStatus(buildStatusPayload());
        return;
      }

      const isRemoteUrl = /^https?:\/\//i.test(videoPath);
      if (isRemoteUrl && !sessionId) {
        // 유튜브/원격 URL은 세션 확정(audio_source_url 해석 완료) 직후 시작해 중복 해석 방지
        currentPhase = "idle";
        onStatus(buildStatusPayload());
        return;
      }
      const key = isRemoteUrl ? `sess:${sessionId}` : `file:${videoPath || sessionId}`;
      if (key === activeKey && readyUrl) {
        activateReadyStem(readyUrl, lastBackendId || "cached");
        if (readyIsPartial && activeStemId && !pollTimer) {
          pollTimer = setTimeout(() => pollJob(activeStemId, key), POLL_INTERVAL_MS);
        }
        return;
      }
      if (key === activeKey && ((activeStemId && pollTimer) || startingInFlightKey === key)) {
        return;
      }

      activeKey = key;
      activeStemId = "";
      startingInFlightKey = key;
      readyUrl = "";
      readyIsPartial = false;
      readyRevision = 0;
      readyStartSec = 0;
      readyEndSec = 0;
      progressPct = 0;
      etaSec = null;
      stageLabel = "";
      lastError = "";
      currentPhase = "separating";
      clearTimers();
      onStatus(buildStatusPayload());

      const currentVideoTime = Math.max(0, Number(getVideo()?.currentTime || 0));
      try {
        const res = await fetch("/api/audio/separation/start", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            session_id: sessionId || null,
            video_path: videoPath || null,
            backend: "auto",
            initial_seek_sec: Number.isFinite(currentVideoTime) ? currentVideoTime : 0,
          }),
        });
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }
        const data = await res.json();
        if (destroyed || key !== activeKey || !enabled || !isTtsEnabled()) {
          if (data?.stem_id && data?.status !== "completed") {
            cancelStemOnServer(data.stem_id);
          }
          return;
        }
        activeStemId = data.stem_id || "";
        applyTelemetryFromResponse(data);
        if (data.status === "partial" && data.instrumental_url) {
          activateReadyStem(data.instrumental_url, data.backend_id || "auto", {
            isPartial: true,
            revision: Number(data.revision || 1),
            readyStartSec: Number(data.ready_start_sec || 0),
            readyEndSec: Number(data.ready_end_sec || 0),
            progressPct,
            etaSec,
          });
          if (activeStemId) {
            pollTimer = setTimeout(() => pollJob(activeStemId, key), POLL_INTERVAL_MS);
          }
        } else if (data.status === "completed" && data.instrumental_url) {
          activateReadyStem(data.instrumental_url, data.backend_id || "auto", {
            isPartial: false,
            revision: Number(data.revision || 2),
            readyStartSec: 0,
            readyEndSec: Number(data.ready_end_sec || data.duration_sec || 0),
          });
        } else if (activeStemId) {
          onStatus(buildStatusPayload());
          pollTimer = setTimeout(() => pollJob(activeStemId, key), POLL_FAST_MS);
        }
      } catch (err) {
        currentPhase = "error";
        lastError = err?.message || _bpTr("mod.bgmStartFail", "음원 분리 요청 실패");
        onStatus(buildStatusPayload());
        releaseAudioAndMute();
      } finally {
        if (startingInFlightKey === key) {
          startingInFlightKey = "";
        }
      }
    }

    function setEnabled(nextEnabled) {
      enabled = Boolean(nextEnabled);
      savePreserveBgmPref(enabled);
      if (enabled && isTtsEnabled()) {
        ensureSeparationStarted();
      } else {
        cancelPendingSeparationIfAny();
        releaseAudioAndMute();
        currentPhase = "idle";
        progressPct = 0;
        etaSec = null;
        stageLabel = "";
        lastError = "";
        onStatus(buildStatusPayload());
      }
    }

    function resetMedia() {
      cancelPendingSeparationIfAny();
      activeKey = "";
      activeStemId = "";
      readyUrl = "";
      readyIsPartial = false;
      readyRevision = 0;
      readyStartSec = 0;
      readyEndSec = 0;
      durationSec = 0;
      progressPct = 0;
      etaSec = null;
      stageLabel = "";
      lastBackendId = "";
      currentPhase = "idle";
      lastError = "";
      releaseAudioAndMute();
      playingSpan = null;
      for (const node of [audioEl, standbyAudioEl]) {
        if (!node) continue;
        node.removeAttribute("src");
        try {
          node.load();
        } catch {
          // ignore
        }
      }
      onStatus(buildStatusPayload());
    }

    return {
      isEnabled: () => enabled,
      isActive: () => Boolean(enabled && isTtsEnabled() && stemRouted && readyUrl),
      getProgressInfo: () => buildStatusPayload(),
      setEnabled,
      syncState: () => {
        if (enabled && isTtsEnabled()) {
          ensureSeparationStarted();
        } else {
          cancelPendingSeparationIfAny();
          releaseAudioAndMute();
          onStatus(buildStatusPayload());
        }
      },
      syncPlayback,
      resetMedia,
      destroy: () => {
        destroyed = true;
        resetMedia();
      },
    };
  }

  globalScope.SnapPlayerBgmPreserver = {
    createBgmPreserver,
    loadPreserveBgmPref,
    savePreserveBgmPref,
  };
})(typeof window !== "undefined" ? window : globalThis);
