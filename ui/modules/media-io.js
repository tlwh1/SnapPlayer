// 공용 로컬 모델 옵션 렌더링 · 설정 필드 연동 · 파일 탐색 · 드래그앤드롭 미디어 해석 모듈

function _mioTr(key, koFallback, vars = null) {
  if (typeof window !== "undefined" && window.SnapI18n?.tr) {
    return window.SnapI18n.tr(key, koFallback, vars);
  }
  let text = String(koFallback ?? key);
  if (vars && typeof vars === "object") {
    for (const [k, v] of Object.entries(vars)) text = text.replaceAll(`{${k}}`, String(v ?? ""));
  }
  return text;
}

function updatePresetDescription() {
  const key = el("asrPreset")?.value;
  const info = key ? state.presets?.[key] : null;
  if (el("presetDesc")) {
    el("presetDesc").textContent = info ? info.description : "";
  }
  const backendEl = el("asrBackend");
  if (backendEl && info && backendEl.value !== "whisperjav_cli") {
    const targetBackend = info.backend || "faster_whisper";
    if (backendEl.value !== targetBackend) {
      backendEl.value = targetBackend;
    }
  }
  if (typeof syncLangProfileButtons === "function") {
    syncLangProfileButtons();
  }
}

function updateTranslatorFields() {
  const mode = el("translatorBackend")?.value;
  if (!mode) return;
  el("llmExtraBox")?.classList.toggle("hidden", mode !== "openai_compat");
  el("batchLocalModelBox")?.classList.toggle("hidden", mode !== "llm_local");
}

function _ioTr(key, fallback, vars = null) {
  const fn = window.SnapI18n?.t;
  if (typeof fn === "function") {
    const out = fn(key, vars);
    if (out && out !== key) return out;
  }
  if (vars && typeof vars === "object" && typeof fallback === "string") {
    let txt = fallback;
    for (const [k, v] of Object.entries(vars)) txt = txt.replaceAll(`{${k}}`, String(v ?? ""));
    return txt;
  }
  return fallback;
}

function renderLocalModelOptions() {
  const models = (state.modelsData?.models || []).filter(
    (m) => m.category === "llm" && m.preset_id !== "summary_sidecar"
  );
  const entries = [...models];
  if (!entries.some((m) => m.model_id === state.localLlmModel)) {
    state.localLlmModel = state.defaultLocalLlmModel;
    savePlayerSettings();
  }
  const activeEntry = entries.find((m) => m.model_id === state.localLlmModel);
  if (activeEntry && activeEntry.installed === false) {
    const installedFallback = entries.find((m) => m.installed === true);
    if (installedFallback) {
      state.localLlmModel = installedFallback.model_id;
      savePlayerSettings();
    }
  }
  const select = el("playerLocalLlmModel");
  if (select) {
    select.replaceChildren();
    entries.forEach((m) => {
      const option = document.createElement("option");
      option.value = m.model_id;
      const locMeta = window.SnapI18n?.localizeModel ? window.SnapI18n.localizeModel(m) : m;
      const statusLabel =
        m.installed == null
          ? _ioTr("mediaIo.defaultConfig", "기본 설정")
          : m.installed
          ? _ioTr("mediaIo.installed", "설치됨")
          : _ioTr("mediaIo.downloadNeeded", "다운로드 필요");
      option.textContent = `${locMeta.title || m.title} · ${statusLabel}`;
      option.disabled = m.installed === false && m.model_id !== state.localLlmModel;
      select.appendChild(option);
    });
    select.value = state.localLlmModel;
  }
  const selected = models.find((m) => m.model_id === state.localLlmModel);
  const size = selected?.installed_gb || selected?.approx_gb;
  const sizePrefix = size ? _ioTr("mediaIo.modelSizePrefix", "모델 파일 약 {size} GB. ", { size }) : "";
  const changeHint = _ioTr("mediaIo.modelChangeHint", "모델을 바꾸면 다음 자막 작업부터 적용합니다.");
  const dlFirst = selected && !selected.installed ? _ioTr("mediaIo.downloadFirst", " 먼저 모델을 다운로드하세요.") : "";
  const hint = `${sizePrefix}${changeHint}${dlFirst}`;
  if (el("playerLocalModelHint")) {
    el("playerLocalModelHint").textContent = hint;
  }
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
  showToast(
    _ioTr("modelMgr.selectToastTitle", "번역 모델 선택됨"),
    _ioTr("modelMgr.selectToastBody", "현재 재생은 이어지고 다음 자막 시작부터 선택한 모델을 사용합니다.")
  );
}

function localTranslationModelReady(backend) {
  const model = state.modelsData?.models?.find((m) => m.model_id === state.localLlmModel);
  if (backend !== "llm_local" || !model || model.installed !== false) return true;
  openModelManagerModal();
  setModelNotice(_ioTr("mediaIo.downloadBeforeStart", "선택한 번역 모델을 먼저 다운로드한 뒤 자막 생성을 시작하세요."), true);
  return false;
}

async function browseLocalVideo(targetInputId, btnEl, onSelected) {
  if (btnEl) btnEl.disabled = true;
  try {
    const res = await fetch("/api/system/browse-video", { method: "POST" });
    const data = await res.json();
    if (!data.cancelled && data.path) {
      if (el(targetInputId)) el(targetInputId).value = data.path;
      onSelected(data.path);
    }
  } finally {
    if (btnEl) btnEl.disabled = false;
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
        reject(new Error(data?.detail || _mioTr("mediaIo.uploadFail", "업로드 실패 ({status})", { status: xhr.status })));
      }
    };
    xhr.onerror = () => reject(new Error(_mioTr("mediaIo.uploadNetworkErr", "네트워크 업로드 오류")));
    const form = new FormData();
    form.append("file", file);
    xhr.send(form);
  });
}

function _isLoopbackHost() {
  try {
    const host = String(window?.location?.hostname || "").trim().toLowerCase();
    return host === "localhost" || host === "127.0.0.1" || host === "::1" || host === "[::1]";
  } catch {
    return false;
  }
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
          ? _mioTr("mediaIo.resolvingMany", "로컬 원본 파일 {count}개 경로 확인 중...", { count: targetFiles.length })
          : _mioTr("mediaIo.resolvingOne", "로컬 원본 경로 확인 중: {name}", { name: targetFiles[0].name });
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
      // 로컬 탐색 실패 처리
    }
  }

  const out = [];
  const unresolvedIndices = [];
  for (let i = 0; i < targetFiles.length; i += 1) {
    const directHit = resolvedMap.get(i);
    if (directHit) {
      out.push(directHit);
    } else {
      unresolvedIndices.push(i);
    }
  }

  if (unresolvedIndices.length > 0 && _isLoopbackHost()) {
    const firstFile = targetFiles[unresolvedIndices[0]];
    const totalUnresolvedSize = unresolvedIndices.reduce((acc, idx) => acc + Number(targetFiles[idx]?.size || 0), 0);
    if (totalUnresolvedSize > 5 * 1024 * 1024) {
      const confirmUpload =
        typeof showAppConfirm === "function"
          ? await showAppConfirm({
              title: _ioTr("mod.dropPathFailTitle", "원본 경로 자동 찾기 실패"),
              message: _ioTr(
                "mod.dropPathFailMsg",
                "'{name}'의 로컬 원본 경로를 자동으로 찾지 못했습니다.\n\n임시 폴더로 복사(업로드)하지 않고 원본 경로에서 바로 재생·처리하려면 [취소] 후 [열기] 버튼을 사용해 주세요.\n(확인 시 임시 폴더로 복사 업로드 후 진행합니다.)",
                { name: firstFile.name }
              ),
              confirmText: _ioTr("mod.dropConfirmCopy", "임시 복사 후 열기"),
              cancelText: _ioTr("mod.dropCancelDirect", "취소 (직접 열기)"),
            })
          : false;
      if (!confirmUpload) {
        if (statusEl) {
          statusEl.textContent = _ioTr("mod.dropSkippedStatus", "임시 업로드를 건너뛰었습니다 — 원본 경로 실행을 위해 '열기' 버튼을 사용해 주세요.");
        }
        if (typeof showToast === "function") {
          showToast(
            _ioTr("mod.dropPathFailTitle", "원본 경로 자동 찾기 실패"),
            _ioTr("mod.dropSkippedToast", "임시 업로드를 건너뛰었습니다. '열기' 버튼으로 원본 파일을 직접 선택해 주세요."),
            true
          );
        }
        return out;
      }
    }
  }

  for (const idx of unresolvedIndices) {
    const file = targetFiles[idx];
    const uploaded = await _uploadMediaFileWithProgress(file, (pct) => {
      if (statusEl) {
        statusEl.textContent =
          targetFiles.length > 1
            ? _mioTr("mediaIo.uploadingMany", "임시 업로드 중 ({idx}/{total} · {pct}%): {name}...", { idx: idx + 1, total: targetFiles.length, pct, name: file.name })
            : _mioTr("mediaIo.uploadingOne", "임시 업로드 중 ({pct}%): {name}...", { pct, name: file.name });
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
          const actionPrefix = allDirect
            ? _mioTr("mediaIo.openDirectPrefix", "바로 열기")
            : _mioTr("mediaIo.loadDonePrefix", "불러오기 완료");
          statusEl.textContent =
            resolvedList.length > 1
              ? _mioTr("mediaIo.openResultMany", "{prefix}: {count}개 파일", { prefix: actionPrefix, count: resolvedList.length })
              : _mioTr("mediaIo.openResultOne", "{prefix}: {name}", { prefix: actionPrefix, name: resolvedList[0].filename });
        }
        onUploaded(resolvedList[0].path, resolvedList[0].filename, resolvedList);
        return true;
      }
      const skippedNotice = _mioTr("mediaIo.tempUploadSkippedToken", "임시 업로드를 건너뛰었습니다");
      if (statusEl && !String(statusEl.textContent || "").includes(skippedNotice)) {
        statusEl.textContent = prevText;
      }
    } catch {
      if (statusEl) {
        statusEl.textContent = _mioTr("mediaIo.dropOpenFail", "드래그 파일 열기 실패 — '열기' 버튼을 사용해 주세요.");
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
