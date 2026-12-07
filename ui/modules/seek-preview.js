(() => {
  /**
   * SnapPlayer 탐색바 스토리보드·썸네일 미리보기 상태 및 타일 계산 컨트롤러.
   *
   * 로컬/YouTube 미디어의 스토리보드 시트 프리로딩, 스프라이트 좌표 계산,
   * 로컬 스토리보드 비동기 폴링 수명을 토큰 기반으로 관리합니다.
   */

  function createController({
    state,
    el,
    isYouTubeUrl,
    fetchImpl = null,
    imageCtor = null,
  }) {
    const _fetch = fetchImpl || (typeof fetch === "function" ? fetch : null);
    const _Image = imageCtor || (typeof Image === "function" ? Image : null);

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
      if (!_Image) {
        const fallbackEntry = { status: "ready", img: null, callbacks: null };
        sb.sheetCache.set(url, fallbackEntry);
        return "ready";
      }
      const entry = { status: "loading", img: null, callbacks: new Set() };
      if (onReady) entry.callbacks.add(onReady);
      sb.sheetCache.set(url, entry);
      const img = new _Image();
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
      if (!videoPath || isYouTubeUrl(videoPath) || !_fetch) return;
      if (state.liveStoryboardToken !== token || state.liveVideoPath !== videoPath) return;
      try {
        const dur = Math.max(0, Number(state.liveDurationSec || el("liveVideo")?.duration || 0));
        const res = await _fetch(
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

    return {
      setLiveStoryboardSpec,
      preloadStoryboardSheet,
      resolveSeekStoryboardTile,
      requestLocalStoryboard,
      setupLiveStoryboardForMedia,
    };
  }

  const exported = { createController };
  if (typeof window !== "undefined") {
    window.SnapPlayerSeekPreview = exported;
  }
  if (typeof module !== "undefined" && module.exports) {
    module.exports = exported;
  }
})();
