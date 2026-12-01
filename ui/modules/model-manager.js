// 로컬 AI 모델(ASR / 번역 / 저장소) 관리 모달 모듈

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
      let label = info.label || key;
      const modelMeta = modelByPreset.get(key);
      if (modelMeta) {
        if (modelMeta.download_state === "downloading") {
          label += " [다운로드 중]";
        } else {
          label += modelMeta.installed ? " [설치됨]" : " [미설치·자동다운]";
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
  const hasDownloading = models.some((m) => m.download_state === "downloading");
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

function renderModelManager(data) {
  if (!data) return;
  const pathEl = el("modelCachePathText");
  if (pathEl) pathEl.textContent = `저장 경로: ${data.models_dir}`;
  const usedPill = el("modelTotalUsedPill");
  if (usedPill) usedPill.textContent = `사용 용량: ${data.total_used_gb} GB`;
  const freePill = el("modelDiskFreePill");
  if (freePill) freePill.textContent = `남은 디스크: ${data.disk_free_gb} GB`;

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
      ? "이 분류에 설치된 모델이 없습니다."
      : "이 분류에 표시할 모델이 없습니다.";
    list.appendChild(empty);
    return;
  }

  const categoryMeta = {
    llm: { label: "번역 (LLM)", cls: "pill-cat-llm" },
    asr: { label: "음성 인식 (ASR)", cls: "pill-cat-asr" },
    tts: { label: "음성 출력 (TTS)", cls: "pill-cat-tts" },
    other: { label: "기타 캐시", cls: "pill-cat-other" },
  };

  visibleModels.forEach((m) => {
    const card = document.createElement("div");
    card.className = `model-card${m.is_active_default ? " is-default" : ""}`;

    let statusBadge = `<span class="pill">미설치</span>`;
    if (m.download_state === "downloading") {
      statusBadge = `<span class="pill warn">다운로드 중...</span>`;
    } else if (m.installed && m.runtime_ready === false) {
      statusBadge = `<span class="pill warn">모델 설치됨 · 런타임 미설치</span>`;
    } else if (m.installed && m.is_active_default) {
      statusBadge = `<span class="pill ok">기본 프리셋 · 설치됨</span>`;
    } else if (m.installed) {
      statusBadge = `<span class="pill ok">설치됨</span>`;
    } else if (m.is_active_default) {
      statusBadge = `<span class="pill warn">기본 프리셋 · 미설치</span>`;
    }

    const catInfo = categoryMeta[m.category] || categoryMeta.other;
    const sizeText = m.installed
      ? `${m.installed_gb} GB (${m.installed_mb} MB)`
      : `예상 약 ${m.approx_gb} GB`;
    const dlMsg = m.download_message ? ` · ${escapeHtml(m.download_message)}` : "";

    card.innerHTML = `
      <div class="model-card-info">
        <div class="model-card-title-row">
          <span class="model-card-title">${escapeHtml(m.title)}</span>
          ${statusBadge}
          <span class="pill ${catInfo.cls}">${catInfo.label}</span>
        </div>
        <div class="model-card-id">${escapeHtml(m.model_id)}</div>
        <div class="model-card-lang">지원 언어: ${escapeHtml(m.languages)}</div>
        <div class="model-card-desc">${escapeHtml(m.description)}${dlMsg}</div>
      </div>
      <div class="model-card-actions">
        <span class="pill">${sizeText}</span>
        <div class="model-btn-row"></div>
      </div>
    `;

    const btnRow = card.querySelector(".model-btn-row");
    if (m.download_state === "downloading") {
      const waitBtn = document.createElement("button");
      waitBtn.type = "button";
      waitBtn.className = "btn btn-secondary btn-xs";
      waitBtn.disabled = true;
      waitBtn.textContent = "다운로드 중...";
      btnRow.appendChild(waitBtn);
    } else if (!m.installed) {
      const dlBtn = document.createElement("button");
      dlBtn.type = "button";
      dlBtn.className = "btn btn-primary btn-xs";
      dlBtn.textContent = "⬇ 다운로드";
      dlBtn.addEventListener("click", () => triggerModelDownload(m.model_id));
      btnRow.appendChild(dlBtn);
    } else {
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-danger btn-xs";
      delBtn.textContent = "🗑 삭제";
      delBtn.addEventListener("click", () => triggerModelDelete(m.model_id, m.is_active_default));
      btnRow.appendChild(delBtn);
    }

    list.appendChild(card);
  });
}

async function triggerModelDownload(modelId) {
  setModelNotice(`'${modelId}' 백그라운드 다운로드를 시작합니다...`, false);
  try {
    const res = await fetch("/api/models/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model_id: modelId }),
    });
    const body = await res.json();
    if (!res.ok) {
      setModelNotice(body.detail || "모델 다운로드 요청 실패", true);
      return;
    }
    setModelNotice(`'${modelId}' 다운로드를 진행 중입니다. 완료되면 자동으로 상태가 갱신됩니다.`, false);
    await refreshModelsState(true);
  } catch (err) {
    setModelNotice(`다운로드 요청 오류: ${err.message}`, true);
  }
}

async function triggerModelDelete(modelId, isDefault) {
  if (isDefault) {
    const ok = await showAppConfirm(
      `'${modelId}'는 현재 기본 프리셋 모델입니다.\n삭제하면 용량이 확보되지만, 다음 자막 작업 시 다시 다운로드됩니다.\n정말 삭제할까요?`,
      { title: "기본 모델 삭제", confirmText: "삭제", tone: "danger" }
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
      setModelNotice(body.detail || "모델 삭제 실패", true);
      return;
    }
    setModelNotice(`'${modelId}' 삭제 완료 (${body.freed_mb} MB 확보)`, false);
    await refreshModelsState(true);
  } catch (err) {
    setModelNotice(`삭제 요청 오류: ${err.message}`, true);
  }
}

async function triggerModelPrune() {
  const ok = await showAppConfirm(
    "현재 기본 프리셋 외의 미사용 모델을 모두 삭제해 디스크 용량을 정리할까요?",
    { title: "미사용 모델 정리", confirmText: "정리", tone: "danger" }
  );
  if (!ok) return;
  try {
    const res = await fetch("/api/models/prune", { method: "POST" });
    const body = await res.json();
    if (!res.ok) {
      setModelNotice(body.detail || "미사용 모델 정리 실패", true);
      return;
    }
    const count = Array.isArray(body.deleted_models) ? body.deleted_models.length : 0;
    setModelNotice(
      count > 0
        ? `미사용 모델 ${count}개 정리 완료 (${body.freed_gb} GB 확보)`
        : "정리할 미사용 모델이 없습니다.",
      false
    );
    await refreshModelsState(true);
  } catch (err) {
    setModelNotice(`정리 요청 오류: ${err.message}`, true);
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
