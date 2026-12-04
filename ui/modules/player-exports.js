const playerExports = (() => {
  const modalId = "playerDownloadsModal";
  const storageKey = "snapplayer.exportHistory.v1";
  const historyLimit = 20;
  const exportButtons = {
    smi: "playerExportSmiBtn",
    srt: "playerExportSrtBtn",
    mux: "playerMuxVideoBtn",
  };
  let entries = [];
  let rows = new Map();
  const downloading = new Set();
  const downloadErrors = new WeakSet();
  let processing = false;
  let returnFocusId = "";

  const t = (key, vars) => _tr(key, key, vars);
  const hasNativeFolder = () => typeof window.pywebview?.api?.open_export_folder === "function";
  const isPending = (entry) => entry.status === "queued" || entry.status === "working";

  function loadHistory() {
    try {
      const saved = JSON.parse(localStorage.getItem(storageKey));
      if (Array.isArray(saved)) {
        entries = saved.filter((entry) => Object.hasOwn(exportButtons, entry?.kind)
          && (isPending(entry) || ["done", "failed", "interrupted"].includes(entry.status)))
          .slice(-historyLimit)
          .map((entry) => isPending(entry) ? { ...entry, status: "interrupted" } : entry);
      }
    } catch { /* The list still works when storage is unavailable. */ }
  }

  function saveHistory() {
    const recent = entries.filter((entry) => !isPending(entry)).slice(-historyLimit);
    entries = entries.filter((entry) => isPending(entry) || recent.includes(entry));
    try {
      const history = entries.slice(-historyLimit).map(({ body, ...entry }) => entry);
      localStorage.setItem(storageKey, JSON.stringify(history));
    } catch { /* Keep the list available in this window. */ }
  }

  function updateDestination() {
    const hint = el("playerExportDestination");
    let key = "exportQueue.needSubtitles";
    if (!el(exportButtons.srt).disabled) {
      if (isYouTubeUrl(state.liveVideoPath)) {
        key = hasNativeFolder() ? "exportQueue.appFolder" : "exportQueue.browserFolder";
      } else {
        key = "exportQueue.videoFolder";
      }
    }
    hint.dataset.i18n = key;
    hint.textContent = t(key);
  }

  function fileType(entry) {
    return entry.kind === "mux"
      ? t("exportQueue.muxedVideo")
      : t("export.subFmtLabel", { fmt: entry.kind.toUpperCase() });
  }

  function entryStatus(entry, native) {
    if (entry.status === "working") {
      return t(entry.kind === "mux" ? "toast.muxWorking" : "exportQueue.saving");
    }
    if (entry.status !== "done") return t(`exportQueue.${entry.status}`);
    if (entry.remote && !native && entry.downloadExpired) return t("exportQueue.downloadExpired");
    return t(entry.remote && !native ? "exportQueue.ready" : "exportQueue.saved");
  }

  function textElement(tag, className, text) {
    const element = document.createElement(tag);
    element.className = className;
    element.textContent = text;
    return element;
  }

  function actionButton(label, primary, onClick) {
    const button = textElement("button", `btn btn-${primary ? "primary" : "secondary"} btn-sm`, label);
    button.type = "button";
    button.addEventListener("click", onClick);
    return button;
  }

  async function showFileLocation(entry) {
    if (hasNativeFolder()) {
      if (!await window.pywebview.api.open_export_folder(entry.path).catch(() => false)) {
        showToast(t("toast.exportOpenFolderFail"), entry.path, true);
      }
      return;
    }
    const copied = await copyTextToClipboard(entry.path);
    showToast(t(copied ? "toast.exportCopiedPath" : "toast.exportCopyPathFail"), "", !copied);
  }

  async function downloadFile(entry) {
    if (entry.downloadExpired || downloading.has(entry)) return;
    downloading.add(entry);
    downloadErrors.delete(entry);
    render();
    try {
      const response = await fetch(entry.downloadUrl, { method: "HEAD", cache: "no-store" });
      if (response.status === 404 || response.status === 410) {
        entry.downloadExpired = true;
        saveHistory();
        return;
      }
      if (!response.ok) throw new Error();
      const link = document.createElement("a");
      link.href = entry.downloadUrl;
      link.download = entry.filename;
      link.hidden = true;
      document.body.appendChild(link);
      link.click();
      link.remove();
      entry.downloadRequested = true;
      saveHistory();
    } catch {
      downloadErrors.add(entry);
    } finally {
      downloading.delete(entry);
      render();
      const feedback = rows.get(entry)?.querySelector(".export-download-feedback");
      if (feedback && !el(modalId).classList.contains("hidden")) {
        el("playerDownloadsAnnouncement").textContent = feedback.textContent;
      }
    }
  }

  function renderEntry(entry, native) {
    const row = document.createElement("li");
    row.className = "export-queue-item";
    row.dataset.state = entry.status;
    const head = document.createElement("div");
    head.className = "export-queue-item-head";
    head.append(
      textElement("strong", "export-queue-filename", entry.filename || fileType(entry)),
      textElement("span", "export-queue-state", entryStatus(entry, native)),
    );
    row.append(head);
    if (entry.title) row.append(textElement("div", "export-queue-detail", entry.title));
    if (entry.error) row.append(textElement("div", "export-queue-error", entry.error));
    if (entry.status === "interrupted") {
      row.append(textElement("div", "export-queue-detail", t("exportQueue.interruptedHelp")));
    }
    if (entry.status !== "done") return row;

    const showPath = entry.path && (native || !entry.remote);
    if (showPath) row.append(textElement("div", "export-queue-path", entry.path));
    if (entry.fallbackCount > 0) {
      row.append(textElement("div", "export-queue-detail", t("exportQueue.untranslated", { count: entry.fallbackCount })));
    }
    const actions = document.createElement("div");
    actions.className = "export-queue-actions";
    if (showPath) {
      actions.append(actionButton(t(native ? "toast.exportOpenFolder" : "toast.exportCopyPath"), native, () => showFileLocation(entry)));
    }
    if (!native && entry.downloadUrl) {
      let message = "";
      if (downloading.has(entry)) message = "exportQueue.checkingDownload";
      else if (entry.downloadExpired) message = "exportQueue.expired";
      else if (downloadErrors.has(entry)) message = "exportQueue.downloadFailed";
      else if (entry.downloadRequested) message = "exportQueue.browserRequested";
      const feedback = textElement("div", "export-queue-detail export-download-feedback", message ? t(message) : "");
      const download = actionButton(t("exportQueue.download"), true, () => downloadFile(entry));
      if (entry.downloadExpired || downloading.has(entry)) download.setAttribute("aria-disabled", "true");
      actions.prepend(download);
      row.append(actions, feedback);
    } else if (actions.childElementCount) {
      row.append(actions);
    }
    return row;
  }

  function render(changedEntry) {
    const pending = entries.filter(isPending);
    const badge = el("playerExportPendingCount");
    badge.textContent = pending.length;
    badge.classList.toggle("hidden", !pending.length);
    badge.setAttribute("aria-label", t("exportQueue.pendingCount", { count: pending.length }));

    if (el(modalId).classList.contains("hidden")) return;
    const list = el("playerDownloadsList");
    const active = document.activeElement;
    const [focusedEntry, focusRow] = Array.from(rows).find(([, row]) => row.contains(active)) || [];
    const focusIndex = focusRow ? Array.from(focusRow.querySelectorAll("button")).indexOf(active) : -1;
    const native = hasNativeFolder();
    const history = entries.filter((entry) => !isPending(entry)).reverse();
    const displayed = pending.concat(history);
    rows = new Map(displayed.map((entry) => [entry, renderEntry(entry, native)]));
    list.replaceChildren(...rows.values());
    if (focusRow) {
      (rows.get(focusedEntry)?.querySelectorAll("button")[focusIndex] || el("closePlayerDownloadsBtn")).focus();
    }
    list.classList.toggle("hidden", !entries.length);
    el("playerDownloadsEmpty").classList.toggle("hidden", !!entries.length);
    if (changedEntry) {
      el("playerDownloadsAnnouncement").textContent = `${changedEntry.filename || fileType(changedEntry)} · ${entryStatus(changedEntry, native)}`;
    }
  }

  function open(triggerId) {
    const modal = el(modalId);
    if (modal.classList.contains("hidden")) returnFocusId = triggerId;
    closeAllToolbarDropdowns();
    modal.classList.remove("hidden");
    render();
    el("closePlayerDownloadsBtn").focus();
  }

  function close() {
    el(modalId).classList.add("hidden");
    el("playerDownloadsAnnouncement").textContent = "";
    el(returnFocusId)?.focus();
    returnFocusId = "";
  }

  async function exportFile(entry) {
    const mux = entry.kind === "mux";
    if (mux && !await checkFfmpegFor(t("toast.ffmpegActionMux"), { notify: false })) {
      throw new Error(t("toast.muxNeedFfmpeg"));
    }
    const endpoint = mux ? "mux" : "export";
    const response = await fetch(`/api/player/sessions/${entry.sessionId}/${endpoint}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: entry.body,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(typeof data.detail === "string" ? data.detail : t("toast.retryPlease"));
    }
    const path = mux ? data.output_path : data.saved?.[entry.kind];
    const downloadUrl = mux ? data.download_url : data.download_urls?.[entry.kind];
    if (!path || (entry.remote && !hasNativeFolder() && !downloadUrl)) {
      throw new Error(t("export.savedFileNotFound"));
    }
    return {
      path,
      filename: data.filename || path.split(/[\\/]/).pop(),
      downloadUrl,
      fallbackCount: Number(data.fallback_count || 0),
    };
  }

  async function processQueue() {
    if (processing) return;
    processing = true;
    try {
      let entry;
      while ((entry = entries.find((item) => item.status === "queued"))) {
        entry.status = "working";
        render(entry);
        try {
          Object.assign(entry, await exportFile(entry), { status: "done" });
        } catch (error) {
          entry.status = "failed";
          entry.error = error.message || t("toast.retryPlease");
        } finally {
          delete entry.body;
          saveHistory();
          render(entry);
        }
        if (el(modalId).classList.contains("hidden")) {
          showToast(entryStatus(entry, hasNativeFolder()), entry.filename || entry.error, entry.status === "failed");
        }
      }
    } finally {
      processing = false;
    }
  }

  function enqueue(kind) {
    const sessionId = state.liveSessionId || state.liveExportSessionId;
    if (!sessionId || !state.liveSegments.length) return;
    open("playerMoreMenuBtn");
    if (entries.some((entry) => isPending(entry) && entry.sessionId === sessionId && entry.kind === kind)) return;
    const format = kind === "mux" ? { container: el("muxContainerSelect")?.value || "auto" } : { formats: [kind] };
    entries.push({
      kind,
      sessionId,
      status: "queued",
      title: cleanHeaderMediaTitle(state.liveMediaTitle, state.liveVideoPath),
      remote: isYouTubeUrl(state.liveVideoPath),
      body: JSON.stringify({
        ...format,
        segments: state.liveSegments,
        bilingual: liveOverlayCtrl.getDisplayMode() === "both",
        save_next_to_video: true,
        offset_sec: Number(state.liveSubtitleOffsetSec || 0),
      }),
    });
    saveHistory();
    render(entries[entries.length - 1]);
    void processQueue();
  }

  function bind() {
    loadHistory();
    for (const [kind, id] of Object.entries(exportButtons)) {
      el(id).addEventListener("click", () => enqueue(kind));
    }
    el("playerMoreDownloadsBtn").addEventListener("click", () => open("playerMoreMenuBtn"));
    el("closePlayerDownloadsBtn").addEventListener("click", close);
    el(modalId).addEventListener("click", (event) => {
      if (event.target === el(modalId)) close();
    });
    for (const event of ["snapplayer:langchange", "pywebviewready"]) {
      window.addEventListener(event, () => {
        updateDestination();
        render();
      });
    }
    updateDestination();
    render();
  }

  return { bind, close, updateDestination };
})();
