// 로컬 AI 모델(ASR / 번역 / 저장소) 관리 모달 모듈

function _mmTr(key, koFallback, vars = null) {
  if (typeof window !== "undefined" && window.SnapI18n?.t) {
    const out = window.SnapI18n.t(key, vars);
    if (out && out !== key) return out;
  }
  let text = String(koFallback ?? "");
  if (vars && typeof vars === "object") {
    for (const [k, v] of Object.entries(vars)) {
      text = text.replaceAll(`{${k}}`, String(v ?? ""));
    }
  }
  return text;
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
      const locInfo = window.SnapI18n?.localizeAsrPreset ? window.SnapI18n.localizeAsrPreset(key, info) : info;
      let label = locInfo?.label || key;
      const modelMeta = modelByPreset.get(key);
      if (modelMeta) {
        if (modelMeta.download_state === "downloading") {
          label += ` ${_mmTr("model.badge.downloadingBracket", "[다운로드 중]")}`;
        } else {
          label += modelMeta.installed
            ? ` ${_mmTr("model.badge.installedBracket", "[설치됨]")}`
            : ` ${_mmTr("model.badge.autoDownloadShort", "[미설치·자동다운]")}`;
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
  box.style.borderColor = isError ? "rgb(var(--red-500-rgb) / 0.55)" : "rgb(var(--accent-500-rgb) / 0.45)";
  box.style.background = isError ? "rgb(var(--red-500-rgb) / 0.14)" : "rgb(var(--accent-500-rgb) / 0.14)";
  box.style.color = isError ? "var(--red-200)" : "var(--accent-200)";
  box.classList.remove("hidden");
}

function scheduleModelPolling() {
  if (state.modelPollTimer) {
    clearTimeout(state.modelPollTimer);
    state.modelPollTimer = null;
  }
  const models = state.modelsData?.models;
  if (!Array.isArray(models)) return;
  const hasDownloading = models.some((m) => m.download_state === "downloading")
    || state.modelsData?.bundle_state?.state === "downloading";
  const waitingForRuntime = models.some((m) => m.installed && m.runtime_ready === false)
    && ["modelManagerModal", "settingsModal", "playerQuickProfilePopover", "liveHudTtsPopover"]
      .some((id) => el(id)?.classList.contains("hidden") === false);
  if (hasDownloading || waitingForRuntime) {
    state.modelPollTimer = setTimeout(() => {
      refreshModelsState(false);
    }, hasDownloading ? 1500 : 5000);
  }
}

async function refreshModelsState(renderModal = false) {
  try {
    const res = await fetch("/api/models");
    if (!res.ok) return;
    const data = await res.json();
    state.modelsData = data;
    renderLocalModelOptions();

    renderPresetOptions();
    renderModelBundlePanels(data);
    if (typeof renderTtsEngineOptions === "function") {
      renderTtsEngineOptions();
    }
    if (typeof syncModelInstallBadges === "function") {
      syncModelInstallBadges();
    }

    const modal = el("modelManagerModal");
    const isModalOpen = modal && !modal.classList.contains("hidden");
    if (renderModal || isModalOpen) {
      renderModelManager(data);
    }
  } catch {
    // 네트워크 일시 오류 시 다음 폴링/사용자 열기에서 재시도
  } finally {
    scheduleModelPolling();
  }
}

let activeModelTab = "all";
let modelInstalledOnly = false;

function _syncModelTabUI(counts) {
  const tabsWrap = el("modelCategoryTabs");
  if (!tabsWrap) return;
  if (activeModelTab === "other" && !counts.other) {
    activeModelTab = "all";
  }
  tabsWrap.querySelectorAll("[data-model-tab]").forEach((btn) => {
    const tabKey = btn.dataset.modelTab;
    if (tabKey === "other") {
      btn.classList.toggle("hidden", !counts.other);
    }
    const isActive = tabKey === activeModelTab;
    btn.classList.toggle("is-active", isActive);
    btn.setAttribute("aria-selected", isActive ? "true" : "false");
    const countEl = btn.querySelector("[data-tab-count]");
    if (countEl) {
      countEl.textContent = String(counts[tabKey] ?? 0);
    }
  });
}

function renderModelBundlePanels(data) {
  const bundles = Array.isArray(data?.bundles) ? data.bundles : [];
  const std = bundles.find((b) => b.bundle_id === "standard");
  const lite = bundles.find((b) => b.bundle_id === "lite");
  const bundleState = data?.bundle_state || {};
  const isDownloading = bundleState.state === "downloading";
  const vramMb = Number(state.gpu?.total_vram_mb || 0);
  const preferLite = vramMb > 0 && vramMb <= 8700;
  const recommended = preferLite && lite ? lite : (std || lite);

  const buildContent = (container, isBanner) => {
    if (!container) return;
    if (!bundles.length || (!isDownloading && std?.all_installed && isBanner)) {
      container.classList.add("hidden");
      container.innerHTML = "";
      return;
    }
    if (isBanner) {
      let dismissed = false;
      try { dismissed = sessionStorage.getItem("snapplayer.dismissModelBanner") === "1"; } catch {}
      if (dismissed && !isDownloading) {
        container.classList.add("hidden");
        return;
      }
      if (lite?.all_installed && !isDownloading && preferLite) {
        container.classList.add("hidden");
        return;
      }
    }

    container.classList.remove("hidden");
    const stdMissing = std?.approx_missing_gb ?? 0;
    const liteMissing = lite?.approx_missing_gb ?? 0;
    const titleText = isDownloading
      ? _mmTr("modelMgr.bundleDownloadingTitle", "기본 AI 모델 일괄 설치 진행 중")
      : std?.all_installed
        ? _mmTr("modelMgr.bundleInstalledTitle", "작성자 권장 기본 AI 세팅 설치 완료")
        : _mmTr("modelMgr.bundleSetupTitle", "처음 실행 안내 · 권장 기본 AI 세팅 일괄 설치");
    const vramBadge = vramMb > 0 ? `<span class="pill">GPU ${(vramMb / 1024).toFixed(1)} GB</span>` : "";
    const diskBadge = data?.disk_free_gb != null
      ? `<span class="pill">${escapeHtml(_mmTr("modelMgr.bundleFreeDisk", "여유 {gb} GB", { gb: data.disk_free_gb }))}</span>`
      : "";
    const recMeta = recommended?.bundle_id === "lite"
      ? _mmTr("modelMgr.bundleLiteName", "경량(8GB)")
      : _mmTr("modelMgr.bundleStdName", "표준");
    const descText = isDownloading
      ? escapeHtml(bundleState.message || "")
      : std?.all_installed
        ? _mmTr("modelMgr.bundleReadyDesc", "음성인식(Whisper·Parakeet), 번역(Index-9B), 요약(Qwen3-4B), 언어판별 모델이 모두 준비되었습니다.")
        : _mmTr(
            "modelMgr.bundleSetupDesc",
            "초기 사용을 위해 작성자 기본 모델 묶음을 한 번에 설치할 수 있습니다. ({name} {installed}/{total}개 설치됨 · 추가 약 {missing} GB)",
            {
              name: recommended?.bundle_id ? recMeta : (recommended?.title || recMeta),
              installed: recommended?.installed_count ?? std?.installed_count ?? 0,
              total: recommended?.total_models ?? std?.total_models ?? 5,
              missing: recommended?.approx_missing_gb ?? stdMissing,
            }
          );

    container.innerHTML = `
      <div class="model-bundle-copy">
        <div class="model-bundle-title-row">
          <span>${escapeHtml(titleText)}</span>
          ${vramBadge}
          ${diskBadge}
        </div>
        <div class="model-bundle-desc">${descText}</div>
      </div>
      <div class="model-bundle-actions"></div>
    `;
    const actions = container.querySelector(".model-bundle-actions");
    if (std && !std.all_installed) {
      const stdBtn = document.createElement("button");
      stdBtn.type = "button";
      stdBtn.className = `btn ${preferLite ? "btn-secondary" : "btn-primary"} btn-xs`;
      stdBtn.disabled = isDownloading;
      stdBtn.textContent = isDownloading && bundleState.bundle_id === "standard"
        ? _mmTr("modelMgr.bundleInstallingBtn", "설치 중...")
        : _mmTr("modelMgr.bundleInstallFullBtn", "표준 풀세팅 일괄 설치 (~{gb} GB)", { gb: stdMissing });
      stdBtn.addEventListener("click", () => void triggerBundleDownload("standard"));
      actions.appendChild(stdBtn);
    }
    if (lite && !lite.all_installed) {
      const liteBtn = document.createElement("button");
      liteBtn.type = "button";
      liteBtn.className = `btn ${preferLite ? "btn-primary" : "btn-secondary"} btn-xs`;
      liteBtn.disabled = isDownloading;
      liteBtn.textContent = isDownloading && bundleState.bundle_id === "lite"
        ? _mmTr("modelMgr.bundleInstallingBtn", "설치 중...")
        : _mmTr("modelMgr.bundleInstallLiteBtn", "8GB 이하 경량 설치 (~{gb} GB)", { gb: liteMissing });
      liteBtn.addEventListener("click", () => void triggerBundleDownload("lite"));
      actions.appendChild(liteBtn);
    }
    if (isBanner) {
      const openMgrBtn = document.createElement("button");
      openMgrBtn.type = "button";
      openMgrBtn.className = "btn btn-secondary btn-xs";
      openMgrBtn.textContent = _mmTr("settings.adv.modelMgrBtn", "모델 관리");
      openMgrBtn.addEventListener("click", openModelManagerModal);
      actions.appendChild(openMgrBtn);
      if (!isDownloading) {
        const laterBtn = document.createElement("button");
        laterBtn.type = "button";
        laterBtn.className = "btn btn-secondary btn-xs";
        laterBtn.textContent = _mmTr("modelMgr.bundleLaterBtn", "나중에");
        laterBtn.addEventListener("click", () => {
          try { sessionStorage.setItem("snapplayer.dismissModelBanner", "1"); } catch {}
          container.classList.add("hidden");
        });
        actions.appendChild(laterBtn);
      }
    }
  };

  buildContent(el("firstRunModelBanner"), true);
  buildContent(el("modelBundlePanel"), false);
}

async function triggerBundleDownload(bundleId = "standard") {
  setModelNotice(_mmTr("modelMgr.bundleStartNotice", "기본 AI 모델 일괄 설치를 시작합니다..."), false);
  try {
    const res = await fetch("/api/models/download-bundle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ bundle_id: bundleId }),
    });
    const body = await res.json();
    if (!res.ok) {
      setModelNotice(body.detail || _mmTr("modelMgr.bundleFailNotice", "모델 일괄 설치 요청 실패"), true);
      return;
    }
    setModelNotice(body.message || _mmTr("modelMgr.bundleProgressNotice", "기본 AI 모델 일괄 설치를 진행 중입니다."), false);
    await refreshModelsState(false);
  } catch (err) {
    setModelNotice(_mmTr("modelMgr.bundleErrNotice", "일괄 설치 요청 오류: {msg}", { msg: err.message }), true);
  }
}

function renderModelManager(data) {
  if (!data) return;
  const pathEl = el("modelCachePathText");
  if (pathEl) pathEl.textContent = _mmTr("modelMgr.pathPrefix", "저장 경로: {dir}", { dir: data.models_dir });
  const usedPill = el("modelTotalUsedPill");
  if (usedPill) usedPill.textContent = _mmTr("modelMgr.usedPill", "사용 용량: {gb} GB", { gb: data.total_used_gb });
  const freePill = el("modelDiskFreePill");
  if (freePill) freePill.textContent = _mmTr("modelMgr.freePill", "남은 디스크: {gb} GB", { gb: data.disk_free_gb });

  const pruneBtn = el("pruneModelsBtn");
  const hasPrunable = Array.isArray(data.models)
    && data.models.some((m) => m.installed && !m.is_active_default);
  if (pruneBtn) {
    pruneBtn.disabled = !hasPrunable;
  }

  const list = el("modelManagerList");
  if (!list) return;
  list.innerHTML = "";

  const baseVisible = (data.models || []).filter(
    (m) => m.recommended !== false || m.installed || m.download_state === "downloading"
  );
  const stateFiltered = modelInstalledOnly
    ? baseVisible.filter((m) => m.installed || m.download_state === "downloading")
    : baseVisible;

  const counts = { all: stateFiltered.length, llm: 0, asr: 0, tts: 0, other: 0 };
  stateFiltered.forEach((m) => {
    const key = m.category in counts ? m.category : "other";
    counts[key] += 1;
  });
  _syncModelTabUI(counts);

  const visibleModels = activeModelTab === "all"
    ? stateFiltered
    : stateFiltered.filter((m) => {
      const cat = m.category in counts ? m.category : "other";
      return cat === activeModelTab;
    });

  if (!visibleModels.length) {
    const empty = document.createElement("div");
    empty.className = "model-empty-state";
    empty.textContent = modelInstalledOnly
      ? _mmTr("modelMgr.emptyInstalled", "이 분류에 설치된 모델이 없습니다.")
      : _mmTr("modelMgr.emptyAll", "이 분류에 표시할 모델이 없습니다.");
    list.appendChild(empty);
    return;
  }

  const categoryMeta = {
    llm: { label: _mmTr("modelMgr.catLlm", "번역 (LLM)"), cls: "pill-cat-llm" },
    asr: { label: _mmTr("modelMgr.catAsr", "음성 인식 (ASR)"), cls: "pill-cat-asr" },
    tts: { label: _mmTr("modelMgr.catTts", "음성 출력 (TTS)"), cls: "pill-cat-tts" },
    other: { label: _mmTr("modelMgr.catOther", "기타 캐시"), cls: "pill-cat-other" },
  };

  visibleModels.forEach((m) => {
    const locMeta = window.SnapI18n?.localizeModel ? window.SnapI18n.localizeModel(m) : m;
    const card = document.createElement("div");
    card.className = `model-card${m.is_active_default ? " is-default" : ""}`;

    let statusBadge = `<span class="pill">${escapeHtml(_mmTr("modelMgr.statusUninstalled", "미설치"))}</span>`;
    if (m.download_state === "downloading") {
      statusBadge = `<span class="pill warn">${escapeHtml(_mmTr("modelMgr.statusDownloading", "다운로드 중..."))}</span>`;
    } else if (m.installed && m.runtime_ready === false) {
      statusBadge = `<span class="pill warn">${escapeHtml(_mmTr("modelMgr.statusRuntimeMissing", "모델 설치됨 · 런타임 미설치"))}</span>`;
    } else if (m.installed && m.is_active_default) {
      statusBadge = `<span class="pill ok">${escapeHtml(_mmTr("modelMgr.statusDefaultInstalled", "기본 프리셋 · 설치됨"))}</span>`;
    } else if (m.installed) {
      statusBadge = `<span class="pill ok">${escapeHtml(_mmTr("modelMgr.statusInstalled", "설치됨"))}</span>`;
    } else if (m.is_active_default) {
      statusBadge = `<span class="pill warn">${escapeHtml(_mmTr("modelMgr.statusDefaultMissing", "기본 프리셋 · 미설치"))}</span>`;
    }

    const catInfo = categoryMeta[m.category] || categoryMeta.other;
    const sizeText = m.installed
      ? `${m.installed_gb} GB (${m.installed_mb} MB)`
      : _mmTr("modelMgr.approxSize", "예상 약 {gb} GB", { gb: m.approx_gb });
    const dlMsg = m.download_message ? ` · ${escapeHtml(m.download_message)}` : "";

    card.innerHTML = `
      <div class="model-card-info">
        <div class="model-card-title-row">
          <span class="model-card-title">${escapeHtml(locMeta.title || m.title)}</span>
          ${statusBadge}
          <span class="pill ${catInfo.cls}">${escapeHtml(catInfo.label)}</span>
        </div>
        <div class="model-card-id">${escapeHtml(m.model_id)}</div>
        <div class="model-card-lang">${escapeHtml(_mmTr("modelMgr.supportedLangs", "지원 언어: {langs}", { langs: locMeta.languages || m.languages || "" }))}</div>
        <div class="model-card-desc">${escapeHtml(locMeta.description || m.description || "")}${dlMsg}</div>
      </div>
      <div class="model-card-actions">
        <span class="pill">${escapeHtml(sizeText)}</span>
        <div class="model-btn-row"></div>
      </div>
    `;

    const btnRow = card.querySelector(".model-btn-row");
    if (m.download_state === "downloading") {
      const waitBtn = document.createElement("button");
      waitBtn.type = "button";
      waitBtn.className = "btn btn-secondary btn-xs";
      waitBtn.disabled = true;
      waitBtn.textContent = _mmTr("modelMgr.statusDownloading", "다운로드 중...");
      btnRow.appendChild(waitBtn);
    } else if (!m.installed) {
      const dlBtn = document.createElement("button");
      dlBtn.type = "button";
      dlBtn.className = "btn btn-primary btn-xs";
      dlBtn.textContent = _mmTr("modelMgr.downloadBtn", "⬇ 다운로드");
      dlBtn.addEventListener("click", () => triggerModelDownload(m.model_id));
      btnRow.appendChild(dlBtn);
    } else {
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger btn-xs";
      delBtn.textContent = _mmTr("modelMgr.deleteBtn", "🗑 삭제");
      delBtn.addEventListener("click", () => triggerModelDelete(m.model_id, m.is_active_default));
      btnRow.appendChild(delBtn);
    }

    list.appendChild(card);
  });
}

async function triggerModelDownload(modelId) {
  setModelNotice(_mmTr("modelMgr.dlStartNotice", "'{id}' 백그라운드 다운로드를 시작합니다...", { id: modelId }), false);
  try {
    const res = await fetch("/api/models/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model_id: modelId }),
    });
    const body = await res.json();
    if (!res.ok) {
      setModelNotice(body.detail || _mmTr("modelMgr.dlFailNotice", "모델 다운로드 요청 실패"), true);
      return;
    }
    setModelNotice(_mmTr("modelMgr.dlProgressNotice", "'{id}' 다운로드를 진행 중입니다. 완료되면 자동으로 상태가 갱신됩니다.", { id: modelId }), false);
    await refreshModelsState(true);
  } catch (err) {
    setModelNotice(_mmTr("modelMgr.dlErrNotice", "다운로드 요청 오류: {msg}", { msg: err.message }), true);
  }
}

async function triggerModelDelete(modelId, isDefault) {
  if (isDefault) {
    const ok = await showAppConfirm(
      _mmTr(
        "modelMgr.delConfirmMsg",
        "'{id}'는 현재 기본 프리셋 모델입니다.\n삭제하면 용량이 확보되지만, 다음 자막 작업 시 다시 다운로드됩니다.\n정말 삭제할까요?",
        { id: modelId }
      ),
      {
        title: _mmTr("modelMgr.delConfirmTitle", "기본 모델 삭제"),
        confirmText: _mmTr("modelMgr.delConfirmOk", "삭제"),
        tone: "danger",
      }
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
      setModelNotice(body.detail || _mmTr("modelMgr.delFailNotice", "모델 삭제 실패"), true);
      return;
    }
    setModelNotice(_mmTr("modelMgr.delDoneNotice", "'{id}' 삭제 완료 ({mb} MB 확보)", { id: modelId, mb: body.freed_mb }), false);
    await refreshModelsState(true);
  } catch (err) {
    setModelNotice(_mmTr("modelMgr.delErrNotice", "삭제 요청 오류: {msg}", { msg: err.message }), true);
  }
}

async function triggerModelPrune() {
  const ok = await showAppConfirm(
    _mmTr("modelMgr.pruneConfirmMsg", "현재 기본 프리셋 외의 미사용 모델을 모두 삭제해 디스크 용량을 정리할까요?"),
    {
      title: _mmTr("modelMgr.pruneConfirmTitle", "미사용 모델 정리"),
      confirmText: _mmTr("modelMgr.pruneConfirmOk", "정리"),
      tone: "danger",
    }
  );
  if (!ok) return;
  try {
    const res = await fetch("/api/models/prune", { method: "POST" });
    const body = await res.json();
    if (!res.ok) {
      setModelNotice(body.detail || _mmTr("modelMgr.pruneFailNotice", "미사용 모델 정리 실패"), true);
      return;
    }
    const count = Array.isArray(body.deleted_models) ? body.deleted_models.length : 0;
    setModelNotice(
      count > 0
        ? _mmTr("modelMgr.pruneDoneNotice", "미사용 모델 {count}개 정리 완료 ({gb} GB 확보)", { count, gb: body.freed_gb })
        : _mmTr("modelMgr.pruneNoneNotice", "정리할 미사용 모델이 없습니다."),
      false
    );
    await refreshModelsState(true);
  } catch (err) {
    setModelNotice(_mmTr("modelMgr.pruneErrNotice", "정리 요청 오류: {msg}", { msg: err.message }), true);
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
el("modelCategoryTabs")?.addEventListener("click", (event) => {
  const btn = event.target.closest("[data-model-tab]");
  if (!btn) return;
  activeModelTab = btn.dataset.modelTab || "all";
  if (state.modelsData) {
    renderModelManager(state.modelsData);
  }
});
el("modelInstalledOnlyChk")?.addEventListener("change", (event) => {
  modelInstalledOnly = Boolean(event.target.checked);
  if (state.modelsData) {
    renderModelManager(state.modelsData);
  }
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
window.addEventListener("snapplayer:langchange", () => {
  if (typeof renderPresetOptions === "function" && state.presets) {
    renderPresetOptions();
  }
  if (state.modelsData) {
    renderModelBundlePanels(state.modelsData);
    renderModelManager(state.modelsData);
  }
});
