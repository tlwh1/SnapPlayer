(() => {
  const PREFERENCE_KEY = "snapplayer.youtubeClipboardPreview";
  const REMOTE_PREPARE_KEY = "snapplayer.youtubeClipboardRemotePrepare";
  const DESKTOP_NOTICE_KEY = "snapplayer.youtubeClipboardDesktopNotice";

  function _cyTr(key, koFallback, vars = null) {
    if (typeof window !== "undefined" && window.SnapI18n?.tr) {
      return window.SnapI18n.tr(key, koFallback, vars);
    }
    let text = String(koFallback ?? key);
    if (vars && typeof vars === "object") {
      for (const [k, v] of Object.entries(vars)) text = text.replaceAll(`{${k}}`, String(v ?? ""));
    }
    return text;
  }

  function findLastYouTubeVideo(text) {
    if (typeof text !== "string" || text.length > 16000) return null;
    let last = null;
    for (const token of text.split(/\s+/)) {
      const link = token.replace(/^[<("'\[]+|[>)"'\],.!?]+$/g, "");
      if (!/^(?:https?:\/\/)?(?:(?:www|m|music)\.)?(?:youtube\.com|youtu\.be)\//i.test(link)) continue;
      try {
        const url = new URL(/^https?:\/\//i.test(link) ? link : `https://${link}`);
        const [section, pathId] = url.pathname.split("/").filter(Boolean);
        const id = url.hostname === "youtu.be"
          ? section
          : section === "watch" ? url.searchParams.get("v")
          : ["shorts", "live", "embed", "v"].includes(section) ? pathId : null;
        if (!/^[A-Za-z0-9_-]{11}$/.test(id ?? "")) continue;
        const isShort = url.hostname !== "youtu.be" && section === "shorts";
        const hashTime = url.hash ? new URLSearchParams(url.hash.replace(/^#/, "")).get("t") : "";
        const timeParam = String(
          url.searchParams.get("t") || url.searchParams.get("start") || hashTime || ""
        ).trim();
        const canonicalBase = isShort
          ? `https://www.youtube.com/shorts/${id}`
          : `https://www.youtube.com/watch?v=${id}`;
        const canonicalUrl = timeParam
          ? `${canonicalBase}${canonicalBase.includes("?") ? "&" : "?"}t=${encodeURIComponent(timeParam)}`
          : canonicalBase;
        last = {
          id,
          url: canonicalUrl,
          isShort,
          label: isShort ? "YouTube Shorts" : _cyTr("clip.ytVideoLabel", "YouTube 영상"),
        };
      } catch {
        // Malformed links do not qualify for automatic preview.
      }
    }
    return last;
  }

  function bind({ panel, title, detail, progress, thumbnail, openButton, dismissButton, preference,
    remotePreference, desktopPreference, pendingButton,
    read, canRead, canShow, canOpen, currentPath, open, updateNotice, takeNoticeAction }) {
    let enabled = true;
    let remoteEnabled = true;
    let desktopEnabled = true;
    try {
      enabled = window.localStorage.getItem(PREFERENCE_KEY) !== "0";
      if (remotePreference) {
        remoteEnabled = window.localStorage.getItem(REMOTE_PREPARE_KEY) !== "0";
      }
      desktopEnabled = window.localStorage.getItem(DESKTOP_NOTICE_KEY) !== "0";
    } catch {}
    preference.checked = enabled;
    if (remotePreference) {
      remotePreference.checked = remoteEnabled;
      remotePreference.disabled = !enabled;
    }
    if (desktopPreference) {
      desktopPreference.checked = desktopEnabled;
      desktopPreference.disabled = !enabled;
    }
    let lastObserved;
    let candidate = null;
    let reading = null;
    let noticeState = "null";
    let noticeQueue = Promise.resolve();
    let sequence = 0;
    const nonce = Date.now().toString(36);

    function sendNotice(notice) {
      const next = JSON.stringify(notice);
      if (noticeState === next) return;
      noticeState = next;
      noticeQueue = noticeQueue.catch(() => {}).then(() => {
        if (noticeState === next) return updateNotice?.(notice);
      }).catch(() => {});
    }

    function dismiss() {
      candidate?.controller.abort();
      candidate = null;
      panel.classList.add("hidden");
      thumbnail.removeAttribute("src");
      pendingButton?.classList.add("hidden");
      sendNotice(null);
    }

    function render() {
      const video = candidate;
      const readyToDisplay = Boolean(video && (!remoteEnabled || video.previewReady || video.playRequested));
      const visible = Boolean(readyToDisplay && enabled && canRead() && canShow());
      panel.classList.toggle("hidden", !visible);
      if (!video || !readyToDisplay) return;
      const labelText = video.isShort ? "YouTube Shorts" : _cyTr("clip.ytVideoLabel", video.label || "YouTube 영상");
      const heading = video.title || _cyTr("clip.linkDetected", "{label} 링크 감지", { label: labelText });
      const status = video.playRequested
        ? _cyTr("clip.waitingPlay", "재생 대기 중 · 현재 작업이 끝나면 열어요")
        : video.statusKey
        ? _cyTr(video.statusKey, video.status || "")
        : video.status;
      const description = video.channel
        ? `${labelText} · ${video.channel}`
        : remoteEnabled
        ? labelText
        : _cyTr("clip.previewOffMeta", "youtu.be/{id} · 미리보기 꺼짐 (설정에서 켜기)", { id: video.id });
      sendNotice(desktopEnabled ? {
        token: video.token,
        videoId: remoteEnabled ? video.id : "",
        remotePrepare: remoteEnabled,
        title: heading,
        status: description,
        waiting: Boolean(video.playRequested),
      } : null);
      if (pendingButton) {
        pendingButton.classList.remove("hidden");
        pendingButton.title = heading;
      }
      if (!visible) return;
      if (remoteEnabled) {
        if (thumbnail.dataset.videoId !== video.id || !thumbnail.getAttribute("src")) {
          thumbnail.dataset.videoId = video.id;
          thumbnail.classList.remove("hidden");
          thumbnail.src = `https://i.ytimg.com/vi/${video.id}/mqdefault.jpg`;
        }
      } else {
        delete thumbnail.dataset.videoId;
        thumbnail.classList.add("hidden");
        thumbnail.removeAttribute("src");
      }
      if (title.textContent !== heading) title.textContent = heading;
      if (detail.textContent !== description) detail.textContent = description;

      if (progress) {
        const displayStatus = status || (!remoteEnabled ? _cyTr("clip.localDetected", "로컬 링크 감지 · 영상 열기를 누르면 정보를 불러옵니다") : "");
        progress.classList.toggle("hidden", !displayStatus);
        if (progress.textContent !== displayStatus) progress.textContent = displayStatus;
      }
      openButton.textContent = video.playRequested ? _cyTr("clip.openWaitingBtn", "열기 대기 중") : _cyTr("clip.openBtn", "영상 열기");
    }

    async function prepare(video) {
      if (!remoteEnabled) {
        video.previewReady = true;
        render();
        return;
      }
      const signal = video.controller.signal;
      function setStatus(status, statusKey = "") {
        if (candidate !== video) return;
        video.status = status;
        video.statusKey = statusKey;
        render();
      }
      // 짧은 코얼레싱 지연 후 메타데이터(oEmbed)와 썸네일을 병렬로 선행 조회해 완료 즉시 표시
      await new Promise(resolve => setTimeout(resolve, 30));
      if (signal.aborted) return;
      if (typeof Image === "function") {
        try {
          const warmImg = new Image();
          warmImg.referrerPolicy = "no-referrer";
          warmImg.src = `https://i.ytimg.com/vi/${video.id}/mqdefault.jpg`;
        } catch {}
      }
      void fetch(`/api/media/youtube/metadata-preview?video_id=${video.id}`, { signal })
        .then(response => response.ok ? response.json() : null)
        .then(data => {
          if (!data || candidate !== video || video.ready) return;
          video.title = String(data.title || "");
          video.channel = String(data.channel || "");
        })
        .catch(() => {})
        .finally(() => {
          if (candidate !== video || signal.aborted) return;
          video.previewReady = true;
          render();
        });
      try {
        const deadline = Date.now() + 60000;
        while (!signal.aborted) {
          const response = await fetch(`/api/media/youtube/clipboard-prepare?video_id=${video.id}`, {
            method: "POST",
            signal,
          });
          if (response.status === 409 && Date.now() < deadline) {
            await new Promise(resolve => setTimeout(resolve, 1500));
            continue;
          }
          if (!response.ok) throw new Error("Preparation unavailable");
          const data = await response.json();
          if (candidate !== video) return;
          video.ready = true;
          video.previewReady = true;
          video.title = data.title || video.title;
          video.channel = data.channel || video.channel;
          setStatus("재생 준비 완료", "clip.ready");
          return;
        }
      } catch {
        if (!signal.aborted) {
          video.previewReady = true;
          setStatus("미리 준비하지 못했어요. 영상 열기로 다시 시도할 수 있어요.", "clip.prepFailed");
        }
      }
    }

    function playWhenAvailable() {
      if (!candidate?.playRequested || (typeof canOpen === "function" && !canOpen())) return;
      const { url } = candidate;
      dismiss();
      open(url);
    }

    function scan() {
      if (!enabled || !canRead()) {
        panel.classList.add("hidden");
        return Promise.resolve(false);
      }
      if (reading) return reading;
      reading = (async () => {
        try {
          const text = await read();
          if (!enabled || !canRead() || typeof text !== "string") return false;
          const video = findLastYouTubeVideo(text);
          const key = video?.id ?? null;
          if (lastObserved === undefined) {
            lastObserved = key;
            return true;
          }
          if (key !== lastObserved) {
            lastObserved = key;
            if (video && candidate?.id !== video.id && findLastYouTubeVideo(currentPath())?.id !== video.id) {
              dismiss();
              candidate = {
                ...video, token: `${nonce}-${++sequence}`, status: "",
                controller: new AbortController(),
              };
              if (remoteEnabled) {
                void prepare(candidate);
              }
            }
          }
          if (candidate && findLastYouTubeVideo(currentPath())?.id === candidate.id) dismiss();
          const action = await takeNoticeAction?.();
          if (candidate && action?.token === candidate.token) {
            if (action.name === "cancel") dismiss();
            if (action.name === "play") candidate.playRequested = true;
          }
          playWhenAvailable();
          render();
          return true;
        } catch {
          // Clipboard access can fail temporarily while another app is writing to it.
          return false;
        }
      })().finally(() => { reading = null; });
      return reading;
    }

    openButton.addEventListener("click", async () => {
      const selection = candidate;
      if (!selection || openButton.disabled) return;
      openButton.disabled = true;
      try {
        const confirmed = await scan();
        if (!confirmed || candidate !== selection) return;
        selection.playRequested = true;
        playWhenAvailable();
        render();
      } finally {
        openButton.disabled = false;
      }
    });
    pendingButton?.addEventListener("click", () => openButton.click());
    dismissButton.addEventListener("click", dismiss);
    thumbnail.addEventListener("error", () => thumbnail.classList.add("hidden"));
    preference.addEventListener("change", () => {
      enabled = preference.checked;
      if (remotePreference) remotePreference.disabled = !enabled;
      if (desktopPreference) desktopPreference.disabled = !enabled;
      lastObserved = undefined;
      dismiss();
      try { window.localStorage.setItem(PREFERENCE_KEY, enabled ? "1" : "0"); } catch {}
      void scan();
    });
    remotePreference?.addEventListener("change", () => {
      remoteEnabled = remotePreference.checked;
      try { window.localStorage.setItem(REMOTE_PREPARE_KEY, remoteEnabled ? "1" : "0"); } catch {}
      if (!remoteEnabled && candidate) {
        candidate.controller.abort();
        candidate.controller = new AbortController();
        candidate.status = "";
        candidate.previewReady = true;
      } else if (remoteEnabled && candidate && !candidate.ready) {
        void prepare(candidate);
      }
      render();
    });
    desktopPreference?.addEventListener("change", () => {
      desktopEnabled = desktopPreference.checked;
      try { window.localStorage.setItem(DESKTOP_NOTICE_KEY, desktopEnabled ? "1" : "0"); } catch {}
      render();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !panel.classList.contains("hidden") && canShow()) {
        event.preventDefault();
        dismiss();
      }
    });
    window.addEventListener("focus", scan);
    window.addEventListener("blur", () => panel.classList.add("hidden"));
    window.addEventListener("pywebviewready", scan);
    window.addEventListener?.("snapplayer:langchange", render);
    setInterval(scan, 900);
    void scan();
    return { dismiss, scan };
  }

  window.SnapPlayerClipboardYouTube = { bind, findLastYouTubeVideo };
})();
