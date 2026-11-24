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
    const isDubbingSpeaking = opts.isDubbingSpeaking || (() => false);
    const getDuckLevel = opts.getDuckLevel || (() => 0.15);
    const onStatus = opts.onStatus || (() => {});
    const onRestoreRouting = opts.onRestoreRouting || (() => {});

    let enabled = loadPreserveBgmPref();
    let audioEl = null;
    let activeKey = "";
    let activeStemId = "";
    let readyUrl = "";
    let readyIsPartial = false;
    let readyRevision = 0;
    let readyStartSec = 0;
    let readyEndSec = 0;
    let stemActive = false;
    let pollTimer = null;
    let syncTimer = null;
    let destroyed = false;
    let lastSeekAtMs = 0;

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
      if (!existing.dataset.bgmBound) {
        existing.dataset.bgmBound = "1";
        existing.addEventListener("loadedmetadata", () => {
          syncPlayback(true);
        });
        existing.addEventListener("canplay", () => {
          syncPlayback(false);
        });
      }
      audioEl = existing;
      return audioEl;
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
      }
    }

    function releaseAudioAndMute() {
      clearTimers();
      if (audioEl) {
        try {
          audioEl.pause();
        } catch {
          // ignore
        }
      }
      if (stemActive) {
        stemActive = false;
        onRestoreRouting();
      }
    }

    function syncPlayback(forceSeek = false) {
      if (!enabled || !isTtsEnabled() || !readyUrl || !audioEl) return;
      const video = getVideo();
      if (!video) return;

      const videoTime = Number(video.currentTime || 0);
      if (readyIsPartial) {
        const endBound = readyEndSec > readyStartSec + 1.0 ? readyEndSec - 0.25 : readyEndSec;
        const inWindow =
          videoTime >= readyStartSec - 0.15 && (readyEndSec <= readyStartSec || videoTime <= endBound);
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
            onRestoreRouting();
          }
          return;
        }
        if (!stemActive) {
          stemActive = true;
          onRestoreRouting();
        }
      }

      // 마스터 음소거·볼륨 UI(video.muted / video.volume)는 건드리지 않고 그대로 추종하여 TTS 성우 음성과 공존
      audioEl.muted = Boolean(video.muted);

      const targetRate = Number(video.playbackRate || 1.0);
      if (Math.abs((audioEl.playbackRate || 1.0) - targetRate) > 0.01) {
        try {
          audioEl.playbackRate = targetRate;
        } catch {
          // ignore
        }
      }

      const rawDuck = Number(getDuckLevel());
      const safeDuck = Number.isFinite(rawDuck) ? Math.max(0, Math.min(1, rawDuck)) : 0.15;
      const bgmDuckScale = isDubbingSpeaking() ? safeDuck : 0.90;
      const targetVol = Math.max(0, Math.min(1, Number(video.volume ?? 1.0) * bgmDuckScale));
      if (Math.abs((audioEl.volume ?? 1.0) - targetVol) > 0.02) {
        audioEl.volume = targetVol;
      }

      const targetTime = Math.max(0, readyIsPartial ? videoTime - readyStartSec : videoTime);
      const audioReady = audioEl.readyState === undefined || Number(audioEl.readyState) >= 1;
      const isSeeking = Boolean(audioEl.seeking);
      const nowMs = typeof performance !== "undefined" ? performance.now() : Date.now();
      const timeDiff = Math.abs((audioEl.currentTime || 0) - targetTime);
      const canSeekNow =
        audioReady &&
        !isSeeking &&
        (forceSeek ? timeDiff > 0.06 : timeDiff > DRIFT_TOLERANCE_SEC && nowMs - lastSeekAtMs >= SEEK_COOLDOWN_MS);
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
        if (!audioEl.paused) {
          audioEl.pause();
        }
      } else if (audioEl.paused && audioReady) {
        audioEl.play().catch(() => {});
      }
    }

    function activateReadyStem(url, backendId, meta = {}) {
      readyUrl = url;
      if (Object.prototype.hasOwnProperty.call(meta, "isPartial")) {
        readyIsPartial = Boolean(meta.isPartial);
        readyRevision = Number(meta.revision || 0);
        readyStartSec = Number(meta.readyStartSec || 0);
        readyEndSec = Number(meta.readyEndSec || 0);
      }
      const el = ensureAudioElement();
      if (!el) return;
      const isNewSrc = el.getAttribute("src") !== url;
      if (isNewSrc) {
        lastSeekAtMs = 0;
        el.src = url;
        el.load();
      }
      if (!stemActive) {
        stemActive = true;
        onRestoreRouting();
      }
      onStatus({
        phase: readyIsPartial ? "partial" : "ready",
        backendId,
        stemId: activeStemId,
        readyStartSec,
        readyEndSec,
      });
      // 새 소스 로드 직후에는 loadedmetadata/canplay 이벤트가 준비된 뒤 첫 Seek를 실행해 Range 연결 중단 최소화
      if (!isNewSrc || Number(el.readyState || 0) >= 1) {
        syncPlayback(true);
      }
      if (!syncTimer) {
        syncTimer = setInterval(() => syncPlayback(false), 180);
      }
    }

    async function pollJob(stemId, key) {
      if (destroyed || !enabled || !isTtsEnabled() || key !== activeKey) return;
      try {
        const res = await fetch(`/api/audio/separation/${encodeURIComponent(stemId)}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        if (destroyed || key !== activeKey || !enabled || !isTtsEnabled()) {
          if (data?.stem_id && data?.status !== "completed") {
            cancelStemOnServer(data.stem_id);
          }
          return;
        }

        if (data.status === "partial" && data.instrumental_url) {
          const nextRev = Number(data.revision || 1);
          if (data.instrumental_url !== readyUrl || nextRev !== readyRevision || !readyIsPartial) {
            activateReadyStem(data.instrumental_url, data.backend_id || "auto", {
              isPartial: true,
              revision: nextRev,
              readyStartSec: Number(data.ready_start_sec || 0),
              readyEndSec: Number(data.ready_end_sec || 0),
            });
          }
          pollTimer = setTimeout(() => pollJob(stemId, key), POLL_INTERVAL_MS);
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
          onStatus({ phase: "idle" });
          return;
        }
        if (data.status === "failed") {
          onStatus({ phase: "error", error: data.error || "음원 분리 실패" });
          releaseAudioAndMute();
          return;
        }
        pollTimer = setTimeout(() => pollJob(stemId, key), readyUrl ? POLL_INTERVAL_MS : POLL_FAST_MS);
      } catch (err) {
        onStatus({ phase: "error", error: err?.message || "상태 조회 실패" });
        releaseAudioAndMute();
      }
    }

    async function ensureSeparationStarted() {
      if (!enabled || !isTtsEnabled()) {
        releaseAudioAndMute();
        onStatus({ phase: "idle" });
        return;
      }
      const sessionId = String(getSessionId() || "").trim();
      const videoPath = String(getVideoPath() || "").trim();
      if (!sessionId && !videoPath) {
        onStatus({ phase: "idle" });
        return;
      }

      const isRemoteUrl = /^https?:\/\//i.test(videoPath);
      if (isRemoteUrl && !sessionId) {
        // 유튜브/원격 URL은 세션 확정(audio_source_url 해석 완료) 직후 시작해 중복 해석 방지
        onStatus({ phase: "idle" });
        return;
      }
      const key = isRemoteUrl ? `sess:${sessionId}` : `file:${videoPath || sessionId}`;
      if (key === activeKey && readyUrl) {
        activateReadyStem(readyUrl, "cached");
        if (readyIsPartial && activeStemId && !pollTimer) {
          pollTimer = setTimeout(() => pollJob(activeStemId, key), POLL_INTERVAL_MS);
        }
        return;
      }
      if (key === activeKey && activeStemId && pollTimer) {
        return;
      }

      activeKey = key;
      activeStemId = "";
      readyUrl = "";
      readyIsPartial = false;
      readyRevision = 0;
      readyStartSec = 0;
      readyEndSec = 0;
      clearTimers();
      onStatus({ phase: "separating" });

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
        if (data.status === "partial" && data.instrumental_url) {
          activateReadyStem(data.instrumental_url, data.backend_id || "auto", {
            isPartial: true,
            revision: Number(data.revision || 1),
            readyStartSec: Number(data.ready_start_sec || 0),
            readyEndSec: Number(data.ready_end_sec || 0),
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
          pollTimer = setTimeout(() => pollJob(activeStemId, key), POLL_FAST_MS);
        }
      } catch (err) {
        onStatus({ phase: "error", error: err?.message || "음원 분리 요청 실패" });
        releaseAudioAndMute();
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
        onStatus({ phase: "idle" });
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
      releaseAudioAndMute();
      if (audioEl) {
        audioEl.removeAttribute("src");
        try {
          audioEl.load();
        } catch {
          // ignore
        }
      }
      onStatus({ phase: "idle" });
    }

    return {
      isEnabled: () => enabled,
      isActive: () => Boolean(enabled && isTtsEnabled() && stemActive && readyUrl),
      setEnabled,
      syncState: () => {
        if (enabled && isTtsEnabled()) {
          ensureSeparationStarted();
        } else {
          cancelPendingSeparationIfAny();
          releaseAudioAndMute();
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
