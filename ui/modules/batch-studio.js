// 일괄 자막 생성기 · 배치 작업 대기열 · 드래그 앤 드롭 업로드 모듈

function _bsTr(key, koFallback, vars = null) {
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
  const key = el("asrPreset").value;
  const info = state.presets[key];
  el("presetDesc").textContent = info ? info.description : "";
  const backendEl = el("asrBackend");
  if (backendEl && info && backendEl.value !== "whisperjav_cli") {
    const targetBackend = info.backend || "faster_whisper";
    if (backendEl.value !== targetBackend) {
      backendEl.value = targetBackend;
    }
  }
  syncLangProfileButtons();
}

function updateTranslatorFields() {
  const mode = el("translatorBackend").value;
  el("llmExtraBox").classList.toggle("hidden", mode !== "openai_compat");
  el("batchLocalModelBox")?.classList.toggle("hidden", mode !== "llm_local");
}

function getBatchSourceMode() {
  if (el("batchPreferHardsubOcr")?.checked) return "hardsub_ocr";
  if (el("batchPreferSubtitles")?.checked) return "sidecar";
  return "asr";
}

function syncBatchSourceModeUI() {
  const mode = getBatchSourceMode();
  const isOcr = mode === "hardsub_ocr";

  document.querySelectorAll(".batch-source-mode-btn[data-batch-source-mode]").forEach((btn) => {
    const active = btn.dataset.batchSourceMode === mode;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-checked", active ? "true" : "false");
  });

  el("batchHardsubBandRow")?.classList.toggle("hidden", !isOcr);
  el("batchLangPresetGroup")?.classList.toggle("hidden", isOcr);
  el("batchAsrPresetField")?.classList.toggle("hidden", isOcr);
  el("presetDesc")?.classList.toggle("hidden", isOcr);
  el("batchAsrBackendField")?.classList.toggle("hidden", isOcr);
  el("batchKoreanTargetField")?.classList.toggle("hidden", isOcr);
  el("batchAsrAdvancedToggles")?.classList.toggle("hidden", isOcr);
  el("batchLangAsrRow")?.classList.toggle("two-col", !isOcr);

  const srcLabel = el("sourceLangLabel");
  if (srcLabel) {
    srcLabel.textContent = isOcr
      ? _bsTr("batch.srcLangOcr", "화면 자막 언어 (일·영·중·자동)")
      : _bsTr("batch.srcLangSpeech", "원본 음성 언어");
  }
  const startBtn = el("startBtn");
  if (startBtn && !startBtn.disabled) {
    startBtn.textContent = isOcr
      ? _bsTr("batch.startBtnOcr", "하드섭 OCR · 번역 시작")
      : _bsTr("batch.startBtnDefault", "자막 생성 시작");
  }
}

function setBatchSourceMode(mode) {
  const normalized = mode === "hardsub_ocr" || mode === "sidecar" ? mode : "asr";
  if (el("batchPreferHardsubOcr")) {
    el("batchPreferHardsubOcr").checked = normalized === "hardsub_ocr";
  }
  if (el("batchPreferSubtitles")) {
    el("batchPreferSubtitles").checked = normalized === "sidecar";
  }
  syncBatchSourceModeUI();
}

function setBatchRunningButtons(running) {
  const isRunning = Boolean(running);
  if (el("startBtn")) el("startBtn").disabled = isRunning;
  if (el("startRawExtractBtn")) el("startRawExtractBtn").disabled = isRunning;
  if (el("cancelBtn")) el("cancelBtn").disabled = !isRunning;
  if (!isRunning) syncBatchSourceModeUI();
}

document.querySelectorAll(".batch-source-mode-btn[data-batch-source-mode]").forEach((btn) => {
  btn.addEventListener("click", () => setBatchSourceMode(btn.dataset.batchSourceMode));
});
el("batchPreferHardsubOcr")?.addEventListener("change", syncBatchSourceModeUI);
el("batchPreferSubtitles")?.addEventListener("change", syncBatchSourceModeUI);
syncBatchSourceModeUI();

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
  ["playerLocalLlmModel", "batchLocalLlmModel"].forEach((id) => {
    const select = el(id);
    if (!select) return;
    select.replaceChildren();
    entries.forEach((m) => {
      const option = document.createElement("option");
      option.value = m.model_id;
      const localizedTitle = window.SnapI18n?.localizeModel?.(m)?.title || m.title;
      const stateTag =
        m.installed == null
          ? _bsTr("modelMgr.presetDefault", "기본 설정")
          : m.installed
          ? _bsTr("modelMgr.installed", "설치됨")
          : _bsTr("modelMgr.needsDownload", "다운로드 필요");
      option.textContent = `${localizedTitle} · ${stateTag}`;
      option.disabled = m.installed === false && m.model_id !== state.localLlmModel;
      select.appendChild(option);
    });
    select.value = state.localLlmModel;
  });
  const selected = models.find((m) => m.model_id === state.localLlmModel);
  const size = selected?.installed_gb || selected?.approx_gb;
  const sizePart = size ? _bsTr("batch.modelHintSize", "모델 파일 약 {size} GB. ", { size }) : "";
  const needDlPart = selected && !selected.installed ? _bsTr("batch.modelHintDownload", " 먼저 모델을 다운로드하세요.") : "";
  const hint = _bsTr("batch.modelHintFull", "{sizePart}모델을 바꾸면 다음 자막 작업부터 적용합니다.{needDlPart}", {
    sizePart,
    needDlPart,
  });
  ["playerLocalModelHint", "batchLocalModelHint"].forEach((id) => { if (el(id)) el(id).textContent = hint; });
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
    _bsTr("modelMgr.selectToastTitle", "번역 모델 선택됨"),
    _bsTr("modelMgr.selectToastBody", "현재 재생은 이어지고 다음 자막 시작부터 선택한 모델을 사용합니다.")
  );
}

function localTranslationModelReady(backend) {
  const model = state.modelsData?.models?.find((m) => m.model_id === state.localLlmModel);
  if (backend !== "llm_local" || !model || model.installed !== false) return true;
  openModelManagerModal();
  setModelNotice(_bsTr("mediaIo.downloadBeforeStart", "선택한 번역 모델을 먼저 다운로드한 뒤 자막 생성을 시작하세요."), true);
  return false;
}

function getSelectedFormats() {
  const boxes = document.querySelectorAll("#formatCheckboxes input[type=checkbox]:checked");
  return Array.from(boxes).map((b) => b.value);
}

function syncBatchSpeakerBadges() {
  const tbody = el("subtitleBody");
  if (!tbody) return;
  const show = hasMultipleSpeakers(state.segments);
  state.segments.forEach((item) => {
    const row = tbody.querySelector(`tr[data-index="${item.index}"]`);
    if (row) {
      applySpeakerBadge(
        row.querySelector(".time-cell"),
        item.speaker,
        show,
        item.speaker_gender,
        item.voice_id
      );
    }
  });
}

function renderSubtitleRow(seg) {
  const tbody = el("subtitleBody");
  const emptyRow = tbody.querySelector(".empty-row");
  if (emptyRow) emptyRow.remove();

  let row = tbody.querySelector(`tr[data-index="${seg.index}"]`);
  if (!row) {
    row = document.createElement("tr");
    row.dataset.index = String(seg.index);
    row.innerHTML = `
      <td>${seg.index}</td>
      <td class="time-cell"><button type="button" class="time-btn">${formatSec(seg.start_sec)}<br>→ ${formatSec(seg.end_sec)}</button> <button type="button" class="card-lexicon-btn batch-lexicon-btn" title="${escapeHtml(_bsTr("batch.rowLexTitle", "이 대사의 용어·TTS 발음을 통합 사전에 등록"))}">${escapeHtml(_bsTr("dict.addLexBtn", "사전+"))}</button> <button type="button" class="card-star-btn batch-star-btn" title="${escapeHtml(_bsTr("batch.rowStarTitle", "이 문장을 단어장에 스크랩"))}">☆</button></td>
      <td class="src-cell"></td>
      <td><textarea class="ko-editor" rows="2"></textarea></td>
    `;
    row.querySelector(".time-btn").addEventListener("click", () => {
      const video = el("videoPreview");
      if (!el("previewBox").classList.contains("hidden")) {
        video.currentTime = seg.start_sec;
        video.play().catch(() => {});
      }
    });
    row.querySelector(".batch-lexicon-btn")?.addEventListener("click", (btnEvt) => {
      btnEvt.stopPropagation();
      const liveSeg = state.segments.find((s) => s.index === seg.index) || seg;
      window.SubstreamLexicon?.openQuickAddForSegment?.(liveSeg);
    });
    row.querySelector(".batch-star-btn").addEventListener("click", (btnEvt) => {
      const liveSeg = state.segments.find((s) => s.index === seg.index) || seg;
      scrapSegmentToVocabulary(liveSeg, {
        mediaPath: state.activeVideoPath || "",
        mediaTitle: (state.activeVideoPath || "").split(/[\\/]/).pop() || "",
        buttonEl: btnEvt.currentTarget,
      });
    });
    const editor = row.querySelector(".ko-editor");
    editor.addEventListener("input", () => {
      const target = state.segments.find((s) => s.index === seg.index);
      if (target) target.translated_text = editor.value;
      syncSubtitleOverlay();
    });
    tbody.appendChild(row);
  }

  applySpeakerBadge(
    row.querySelector(".time-cell"),
    seg.speaker,
    hasMultipleSpeakers(state.segments),
    seg.speaker_gender,
    seg.voice_id
  );
  renderSourceTextTokens(
    row.querySelector(".src-cell"),
    seg.source_text || "",
    seg.source_lang || seg.language || el("sourceLang")?.value || ""
  );
  row.querySelector(".ko-editor").value = seg.translated_text || "";
}

function rebuildTable(segments) {
  const tbody = el("subtitleBody");
  tbody.innerHTML = "";
  state.segments = segments.map((s) => ({ ...s }));
  state.activeSegIndex = null;
  if (!state.segments.length) {
    tbody.innerHTML = `<tr class="empty-row"><td colspan="4">${escapeHtml(_bsTr("batch.noSegments", "추출된 자막이 없습니다."))}</td></tr>`;
    if (typeof batchSummaryCtrl?.reset === "function") {
      batchSummaryCtrl.reset();
    }
  } else {
    state.segments.forEach(renderSubtitleRow);
    if (typeof batchSummaryCtrl?.refreshEmptyState === "function") {
      batchSummaryCtrl.refreshEmptyState();
    }
  }
  el("segmentCounter").textContent = _bsTr("batch.segmentCount", "{count}개 자막", { count: state.segments.length });
  syncSubtitleOverlay();
}

function attachVideoSource(videoPath) {
  if (!videoPath) return;
  const box = el("previewBox");
  const video = el("videoPreview");
  if (state.activeVideoPath !== videoPath) {
    if (state.eventSource) {
      state.eventSource.close();
      state.eventSource = null;
    }
    state.activeVideoPath = videoPath;
    video.pause();
    video.dataset.h264FallbackApplied = "";
    video.src = buildMediaPreviewSrc(videoPath);
    video.load();
    el("subtitleTrack").removeAttribute("src");
    rebuildTable([]);
    el("outputBar").classList.add("hidden");
    el("progressBar").style.width = "0%";
    el("stageBadge").textContent = _bsTr("status.idle", "대기 중");
    el("statusMessage").textContent = _bsTr("batch.newVideoMsg", "새 영상이 선택되었습니다. '자막 생성 시작'을 누르세요.");
  }
  disableNativeTracks(video);
  box.classList.remove("hidden");
  syncSubtitleOverlay();
}

function attachPreview(videoPath, jobId, hasVtt) {
  attachVideoSource(videoPath);
  const video = el("videoPreview");
  const track = el("subtitleTrack");
  if (hasVtt && jobId) {
    track.src = `/api/jobs/${jobId}/download/vtt?t=${Date.now()}`;
  }
  disableNativeTracks(video);
  syncSubtitleOverlay();
}

function renderOutputLinks(jobId, filesMap, linksEl = el("outputLinks")) {
  if (!linksEl) return;
  linksEl.innerHTML = "";
  Object.entries(filesMap || {}).forEach(([fmt, path]) => {
    const a = document.createElement("a");
    a.className = fmt === "muxed" ? "dl-link dl-link-muxed" : "dl-link";
    a.href = `/api/jobs/${jobId}/download/${fmt}`;
    a.title = path;
    a.textContent =
      fmt === "muxed"
        ? _bsTr("batch.dlMuxed", "병합 영상 다운로드")
        : _bsTr("batch.dlFmt", "⬇ .{fmt} 다운로드", { fmt: fmt.toUpperCase() });
    linksEl.appendChild(a);
  });
}

function buildBatchJobPayload(videoPath, formats, { forcePassthrough = false } = {}) {
  const translator = forcePassthrough ? "passthrough" : el("translatorBackend").value;
  const translatorModel =
    translator === "llm_local"
      ? state.localLlmModel || null
      : translator === "openai_compat"
      ? el("llmModel").value.trim()
      : null;

  const batchSourceLang = el("sourceLang").value;
  const batchKoTgt = el("batchKoreanTargetLang")?.value || "ko";
  return {
    video_path: videoPath,
    save_next_to_video: el("saveNextToVideo").checked,
    output_formats: formats,
    asr_backend: el("asrBackend").value,
    asr_preset: el("asrPreset").value,
    source_lang: batchSourceLang,
    target_lang: batchSourceLang === "ko" ? batchKoTgt : "ko",
    korean_target_lang: batchKoTgt,
    translator_backend: translator,
    translator_model: translatorModel,
    llm_base_url: el("llmBaseUrl").value.trim(),
    llm_api_key: el("llmApiKey").value.trim(),
    bilingual: forcePassthrough ? false : el("bilingualCheck").checked,
    apply_audio_filter: el("applyAudioFilter").checked,
    enable_hallucination_filter: el("hallucinationFilter").checked,
    enable_speaker_diarization: true,
    speaker_diarization_mode: "gender_fixed",
    include_speaker_labels: Boolean(el("batchShowSpeakerCheck")?.checked ?? false),
    start_sec: el("startSec").value ? Number(el("startSec").value) : null,
    duration_sec: el("durationSec").value ? Number(el("durationSec").value) : null,
    glossary: el("batchGlossary")?.value || "",
    auto_glossary: forcePassthrough ? false : Boolean(el("batchAutoGlossary")?.checked ?? true),
    reflection_pass: forcePassthrough ? false : Boolean(el("batchReflectionPass")?.checked ?? false),
    selective_reflection: forcePassthrough ? false : Boolean(el("batchSelectiveReflection")?.checked ?? true),
    preferred_register: el("playerPreferredRegister")?.value || "auto",
    prefer_existing_subtitles: Boolean(el("batchPreferSubtitles")?.checked ?? false),
    prefer_hardsub_ocr: Boolean(el("batchPreferHardsubOcr")?.checked ?? false),
    hardsub_band: el("batchHardsubBand")?.value || "auto",
    mux_video: forcePassthrough ? false : Boolean(el("muxVideoCheck")?.checked ?? false),
    mux_container: el("muxContainerSelect")?.value || "auto",
  };
}

function attachJobEventSource(jobId, videoPath, { managedByQueue = false } = {}) {
  if (state.eventSource) {
    state.eventSource.close();
    state.eventSource = null;
  }
  state.currentJobId = jobId;
  state.segments = [];
  state.activeSegIndex = null;
  el("subtitleBody").innerHTML = `<tr class="empty-row"><td colspan="4">${escapeHtml(_bsTr("batch.analyzingSpeech", "음성 분석 시작 중..."))}</td></tr>`;
  el("segmentCounter").textContent = _bsTr("batch.segmentCount", "{count}개 자막", { count: 0 });
  el("outputBar").classList.add("hidden");
  if (videoPath) attachVideoSource(videoPath);

  const es = new EventSource(`/api/jobs/${jobId}/stream`);
  state.eventSource = es;

  es.onmessage = (evt) => {
    const msg = JSON.parse(evt.data);
    el("stageLabel").textContent = msg.stage;
    el("progressText").textContent = msg.message || "";
    el("percentText").textContent = `${Math.round(msg.percent || 0)}%`;
    el("progressBar").style.width = `${Math.min(100, msg.percent || 0)}%`;

    updateSystemGpuMemory(msg.gpu_used_vram_mb, msg.gpu_total_vram_mb);

    if (msg.segment) {
      const idx = state.segments.findIndex((s) => s.index === msg.segment.index);
      if (idx >= 0) state.segments[idx] = msg.segment;
      else state.segments.push(msg.segment);
      renderSubtitleRow(msg.segment);
      if (msg.segment.speaker) syncBatchSpeakerBadges();
      el("segmentCounter").textContent = _bsTr("batch.segmentCount", "{count}개 자막", { count: state.segments.length });
      syncSubtitleOverlay();
    } else if (msg.asr_segment) {
      renderSubtitleRow({
        index: msg.asr_segment.index,
        start_sec: msg.asr_segment.start_sec,
        end_sec: msg.asr_segment.end_sec,
        source_text: msg.asr_segment.text,
        translated_text: _bsTr("batch.pendingTrans", "(번역 대기 중...)"),
        speaker: msg.asr_segment.speaker || "",
      });
    }

    if (msg.stage === "result_summary") {
      rebuildTable(msg.segments || []);
      const files = msg.output_files || {};
      renderOutputLinks(jobId, files);
      el("outputBar").classList.remove("hidden");
      attachPreview(videoPath || state.activeVideoPath, jobId, Boolean(files.vtt));
      if (state.segments.length > 0 && typeof batchSummaryCtrl?.onCompleted === "function") {
        batchSummaryCtrl.onCompleted();
      }
      es.close();
      if (!managedByQueue) {
        setBatchRunningButtons(false);
      }
    } else if (msg.stage === "failed" || msg.stage === "cancelled") {
      es.close();
      if (!managedByQueue) {
        setBatchRunningButtons(false);
      }
    }
  };

  es.onerror = () => {
    es.close();
    if (!managedByQueue) {
      setBatchRunningButtons(false);
    }
  };
}

function _queueStatusLabel(item) {
  const st = item.status || "queued";
  if (st === "running") return _bsTr("batch.queueRunning", "진행 {pct}%", { pct: Math.round(Number(item.percent || 0)) });
  if (st === "completed") return _bsTr("savedModal.statusDone", "완료");
  if (st === "failed") return _bsTr("batch.queueFailed", "실패");
  if (st === "cancelled") return _bsTr("common.cancel", "취소");
  return _bsTr("batch.queueWaiting", "대기");
}

function renderBatchQueueUI() {
  const box = el("batchQueueBox");
  const listEl = el("batchQueueList");
  const countPill = el("batchQueueCountPill");
  const retryBtn = el("retryQueueFailedBtn");
  const clearBtn = el("clearQueueBtn");
  if (!box || !listEl) return;

  const items = state.batchQueueItems || [];
  box.classList.toggle("hidden", items.length === 0);
  if (!items.length) {
    listEl.innerHTML = "";
    return;
  }

  const doneCount = items.filter((it) => it.status === "completed").length;
  const failCount = items.filter((it) => it.status === "failed" || it.status === "cancelled").length;
  if (countPill) {
    countPill.textContent = state.batchQueueLocked
      ? _bsTr("batch.queueCountDone", "{done}/{total} 완료", { done: doneCount, total: items.length })
      : _bsTr("batch.queueCountPending", "{total}건 대기", { total: items.length });
  }
  if (retryBtn) {
    retryBtn.classList.toggle("hidden", !(state.batchQueueId && !state.batchQueueRunning && failCount > 0));
  }
  if (clearBtn) {
    clearBtn.disabled = state.batchQueueRunning;
  }

  listEl.innerHTML = "";
  items.forEach((item, idx) => {
    const row = document.createElement("div");
    const st = item.status || "queued";
    row.className = `batch-queue-item is-${st}`;
    if (item.job_id) row.classList.add("is-clickable");
    if (item.job_id && item.job_id === state.currentJobId) row.classList.add("is-selected");

    const main = document.createElement("div");
    main.className = "batch-queue-item-main";
    const titleEl = document.createElement("div");
    titleEl.className = "batch-queue-item-title";
    titleEl.textContent = `${idx + 1}. ${item.title || item.source}`;
    const subEl = document.createElement("div");
    subEl.className = "batch-queue-item-sub";
    subEl.textContent = item.error
      ? item.error
      : item.message && item.message !== "대기 중" && item.message !== _bsTr("status.idle", "대기 중")
      ? item.message
      : item.source;
    main.append(titleEl, subEl);

    const right = document.createElement("div");
    right.className = "batch-queue-item-right";
    const badge = document.createElement("span");
    badge.className = `queue-status-badge ${st}`;
    badge.textContent = _queueStatusLabel(item);
    right.appendChild(badge);

    if (!state.batchQueueLocked) {
      const rmBtn = document.createElement("button");
      rmBtn.type = "button";
      rmBtn.className = "btn btn-secondary btn-xs";
      rmBtn.textContent = "×";
      rmBtn.title = _bsTr("batch.queueRemoveTitle", "큐에서 제거");
      rmBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        state.batchQueueItems.splice(idx, 1);
        renderBatchQueueUI();
      });
      right.appendChild(rmBtn);
    }

    if (item.job_id) {
      row.addEventListener("click", () => {
        attachJobEventSource(item.job_id, item.source, { managedByQueue: state.batchQueueRunning });
        renderBatchQueueUI();
      });
    }

    row.append(main, right);
    listEl.appendChild(row);
  });
}

async function expandAndAddSourcesToQueue(rawSources, { clearInput = false } = {}) {
  const sources = (Array.isArray(rawSources) ? rawSources : [rawSources])
    .map((s) => String(s || "").trim())
    .filter(Boolean);
  if (!sources.length) return [];

  if (state.batchQueueRunning && state.batchQueueId) {
    const res = await fetch(`/api/batch-queues/${state.batchQueueId}/append`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sources, expand_playlists: true }),
    });
    const data = await res.json();
    if (!res.ok) {
      showToast(_bsTr("mod.batchQueueAddFailTitle", "큐 추가 실패"), data.detail || _bsTr("mod.batchQueueAddFailBody", "항목을 추가하지 못했습니다."), true);
      return [];
    }
    state.batchQueueItems = data.items || [];
    renderBatchQueueUI();
    if (clearInput && el("videoPathInput")) el("videoPathInput").value = "";
    showToast(_bsTr("mod.batchQueueAppendedTitle", "실행 중인 큐에 추가"), _bsTr("mod.batchQueueAppendedBody", "{count}개 입력을 큐 뒤에 추가했습니다.", { count: sources.length }));
    return data.items || [];
  }

  const res = await fetch("/api/batch-queues/expand", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sources, expand_playlists: true }),
  });
  const data = await res.json();
  if (!res.ok) {
    showToast(_bsTr("mod.batchExpandFailTitle", "목록 확장 실패"), data.detail || _bsTr("mod.batchExpandFailBody", "경로나 URL을 확인해 주세요."), true);
    return [];
  }
  const incoming = data.items || [];
  if (state.batchQueueLocked) {
    state.batchQueueItems = [];
    state.batchQueueLocked = false;
    state.batchQueueId = null;
  }
  const existingKeys = new Set(state.batchQueueItems.map((it) => String(it.source || "").toLowerCase()));
  let addedCount = 0;
  incoming.forEach((item) => {
    const key = String(item.source || "").toLowerCase();
    if (!key || existingKeys.has(key)) return;
    existingKeys.add(key);
    state.batchQueueItems.push({ ...item, status: "queued", percent: 0, message: _bsTr("status.idle", "대기 중") });
    addedCount += 1;
  });
  renderBatchQueueUI();
  if (clearInput && addedCount > 0 && el("videoPathInput")) el("videoPathInput").value = "";
  if (addedCount > 0) {
    showToast(_bsTr("mod.batchQueuedTitle", "일괄 큐에 추가"), _bsTr("mod.batchQueuedBody", "{count}개 영상이 대기 큐에 담겼습니다.", { count: addedCount }));
  } else if ((data.errors || []).length) {
    showToast(_bsTr("mod.batchPathCheckTitle", "경로 확인 필요"), data.errors[0], true);
  }
  return incoming;
}

function subscribeBatchQueueStream(queueId) {
  if (state.batchQueueEventSource) {
    state.batchQueueEventSource.close();
    state.batchQueueEventSource = null;
  }
  state.batchQueueId = queueId;
  state.batchQueueRunning = true;
  state.batchQueueLocked = true;
  setBatchRunningButtons(true);

  const qes = new EventSource(`/api/batch-queues/${queueId}/stream`);
  state.batchQueueEventSource = qes;

  qes.onmessage = (evt) => {
    const snap = JSON.parse(evt.data);
    state.batchQueueItems = snap.items || [];
    const activeItem =
      state.batchQueueItems.find((it) => it.item_id === snap.active_item_id) ||
      state.batchQueueItems.find((it) => it.status === "running");

    if (activeItem?.job_id && activeItem.job_id !== state.currentJobId) {
      attachJobEventSource(activeItem.job_id, activeItem.source, { managedByQueue: true });
    }
    renderBatchQueueUI();

    const qStatus = snap.status || "running";
    if (qStatus === "completed" || qStatus === "partial_failed" || qStatus === "cancelled") {
      state.batchQueueRunning = false;
      qes.close();
      state.batchQueueEventSource = null;
      setBatchRunningButtons(false);
      renderBatchQueueUI();
      showToast(
        qStatus === "completed"
          ? _bsTr("mod.batchQueueDoneTitle", "일괄 큐 완료")
          : qStatus === "cancelled"
          ? _bsTr("mod.batchQueueCancelTitle", "일괄 큐 취소됨")
          : _bsTr("mod.batchQueuePartFailTitle", "일괄 큐 일부 실패"),
        _bsTr("mod.batchQueueSummaryBody", "완료 {done}건 / 전체 {total}건", { done: snap.completed || 0, total: snap.total || 0 })
      );
    }
  };

  qes.onerror = () => {
    state.batchQueueRunning = false;
    qes.close();
    state.batchQueueEventSource = null;
    setBatchRunningButtons(false);
    renderBatchQueueUI();
  };
}

async function startJob(options = {}) {
  const forcePassthrough = Boolean(options?.forcePassthrough);
  if (!forcePassthrough && !localTranslationModelReady(el("translatorBackend").value)) return;
  const formats = getSelectedFormats();
  if (!formats.length) {
    await showAppAlert(_bsTr("mod.batchFmtReqBody", "최소 1개 이상의 출력 자막 포맷(.srt, .smi 등)을 선택하세요."), { title: _bsTr("mod.batchFmtReqTitle", "출력 포맷 확인") });
    return;
  }

  const rawText = (el("videoPathInput").value || "").trim();
  const rawLines = rawText
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);

  if (state.batchQueueLocked && state.batchQueueItems.length > 0 && !state.batchQueueRunning) {
    state.batchQueueItems = [];
    state.batchQueueLocked = false;
    state.batchQueueId = null;
    renderBatchQueueUI();
  }

  const hasMultiOrPlaylist =
    state.batchQueueItems.length > 0 ||
    rawLines.length > 1 ||
    rawLines.some((line) => /[?&]list=/i.test(line) || /\/playlist/i.test(line));

  if (!hasMultiOrPlaylist && rawLines.length === 1) {
    const singleInput = rawLines[0];
    // 단일 로컬 경로가 폴더일 수도 있으므로 먼저 확장 체크(단일 파일/단일 유튜브면 기존 단일 Job 경로)
    try {
      const expRes = await fetch("/api/batch-queues/expand", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sources: [singleInput], expand_playlists: true }),
      });
      if (expRes.ok) {
        const expData = await expRes.json();
        if ((expData.items || []).length > 1) {
          await expandAndAddSourcesToQueue([singleInput], { clearInput: true });
          return startJob({ forcePassthrough });
        }
      }
    } catch {
      // 단일 작업으로 계속 진행
    }

    const payload = buildBatchJobPayload(singleInput, formats, { forcePassthrough });
    setBatchRunningButtons(true);
    try {
      const res = await fetch("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || _bsTr("batch.startFail", "작업 시작 실패"));
      attachJobEventSource(data.job_id, singleInput, { managedByQueue: false });
    } catch (err) {
      await showAppAlert(err.message, { title: _bsTr("mod.batchStartErrTitle", "작업 시작 오류"), tone: "danger" });
      setBatchRunningButtons(false);
    }
    return;
  }

  if (rawLines.length > 0) {
    await expandAndAddSourcesToQueue(rawLines, { clearInput: true });
  }
  if (!state.batchQueueItems.length) {
    await showAppAlert(_bsTr("mod.batchInputReqMsg", "영상 파일 경로, 폴더 또는 유튜브 URL을 입력하거나 큐에 추가해 주세요."), { title: _bsTr("toast.inputReqTitle", "입력 확인") });
    return;
  }

  const queuePayload = {
    ...buildBatchJobPayload("", formats, { forcePassthrough }),
    items: state.batchQueueItems.map((it) => ({
      source: it.source,
      title: it.title || "",
      kind: it.kind || "",
      duration_sec: Number(it.duration_sec || 0),
    })),
  };

  setBatchRunningButtons(true);
  try {
    const res = await fetch("/api/batch-queues", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(queuePayload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || _bsTr("batch.queueStartFail", "일괄 큐 시작 실패"));
    state.batchQueueItems = data.items || [];
    subscribeBatchQueueStream(data.queue_id);
  } catch (err) {
    await showAppAlert(err.message, { title: _bsTr("mod.batchQueueErrTitle", "일괄 큐 오류"), tone: "danger" });
    setBatchRunningButtons(false);
  }
}

async function cancelJob() {
  if (state.batchQueueRunning && state.batchQueueId) {
    await fetch(`/api/batch-queues/${state.batchQueueId}/cancel`, { method: "POST" });
    return;
  }
  if (!state.currentJobId) return;
  await fetch(`/api/jobs/${state.currentJobId}/cancel`, { method: "POST" });
}

async function browseLocalVideo(targetInputId, btnEl, onSelected) {
  btnEl.disabled = true;
  try {
    const res = await fetch("/api/system/browse-video", { method: "POST" });
    const data = await res.json();
    if (!data.cancelled && data.path) {
      el(targetInputId).value = data.path;
      onSelected(data.path);
    }
  } finally {
    btnEl.disabled = false;
  }
}

async function saveEdited() {
  if (!state.currentJobId || !state.segments.length) return;
  const formats = getSelectedFormats();
  const res = await fetch(`/api/jobs/${state.currentJobId}/export`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      segments: state.segments,
      formats,
      bilingual: el("bilingualCheck").checked,
      save_next_to_video: el("saveNextToVideo").checked,
      include_speaker_labels: Boolean(el("batchShowSpeakerCheck")?.checked ?? false),
    }),
  });
  const data = await res.json();
  if (res.ok) {
    await showAppAlert(_bsTr("mod.batchSaveDoneMsg", "수정된 자막이 저장되었습니다:\n{paths}", { paths: Object.values(data.saved).join("\n") }), { title: _bsTr("mod.batchSaveDoneTitle", "저장 완료") });
  } else {
    await showAppAlert(data.detail || _bsTr("mod.batchSaveFailFallback", "저장 실패"), { title: _bsTr("mod.batchSaveErrTitle", "저장 오류"), tone: "danger" });
  }
}

async function muxBatchCurrentJob() {
  if (!state.currentJobId || !state.segments.length) return;
  const btn = el("batchMuxNowBtn");
  if (btn) {
    btn.disabled = true;
    btn.textContent = _bsTr("mod.batchMuxWorking", "병합 중...");
  }
  try {
    const res = await fetch(`/api/jobs/${state.currentJobId}/mux`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        segments: state.segments,
        container: el("muxContainerSelect")?.value || "auto",
        bilingual: Boolean(el("bilingualCheck")?.checked),
        save_next_to_video: Boolean(el("saveNextToVideo")?.checked ?? true),
        include_speaker_labels: Boolean(el("batchShowSpeakerCheck")?.checked ?? false),
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || _bsTr("toast.muxFailTitle", "영상 병합 실패"));
    const linksEl = el("outputLinks");
    if (linksEl && !linksEl.querySelector(".dl-link-muxed")) {
      const a = document.createElement("a");
      a.className = "dl-link dl-link-muxed";
      a.href = data.download_url || `/api/jobs/${state.currentJobId}/download/muxed`;
      a.title = data.output_path;
      a.textContent = _bsTr("mod.batchMuxDlText", "병합 영상 다운로드");
      linksEl.appendChild(a);
    }
    showToast(_bsTr("mod.batchMuxDoneTitle", "무손실 영상+자막 병합 완료"), data.output_path || data.filename);
  } catch (err) {
    showToast(_bsTr("toast.muxFailTitle", "영상 병합 실패"), err.message, true);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = _bsTr("mod.batchMuxBtnText", "영상+자막 병합");
    }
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
        reject(new Error(data?.detail || _bsTr("mediaIo.uploadFail", "업로드 실패 ({status})", { status: xhr.status })));
      }
    };
    xhr.onerror = () => reject(new Error(_bsTr("mediaIo.uploadNetworkErr", "네트워크 업로드 오류")));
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
          ? _bsTr("mediaIo.resolvingMany", "로컬 원본 파일 {count}개 경로 확인 중...", { count: targetFiles.length })
          : _bsTr("mediaIo.resolvingOne", "로컬 원본 경로 확인 중: {name}", { name: targetFiles[0].name });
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
    // 로컬 환경에서는 대용량 영사 파일의 의도치 않은 임시 복사 업로드를 차단하고 사용자 확인 시에만 진행
    if (totalUnresolvedSize > 5 * 1024 * 1024) {
      const confirmUpload =
        typeof showAppConfirm === "function"
          ? await showAppConfirm({
              title: _bsTr("mod.dropPathFailTitle", "원본 경로 자동 찾기 실패"),
              message: _bsTr(
                "mod.dropPathFailMsg",
                "'{name}'의 로컬 원본 경로를 자동으로 찾지 못했습니다.\n\n임시 폴더로 복사(업로드)하지 않고 원본 경로에서 바로 재생·처리하려면 [취소] 후 [열기] 버튼을 사용해 주세요.\n(확인 시 임시 폴더로 복사 업로드 후 진행합니다.)",
                { name: firstFile.name }
              ),
              confirmText: _bsTr("mod.dropConfirmCopy", "임시 복사 후 열기"),
              cancelText: _bsTr("mod.dropCancelDirect", "취소 (직접 열기)"),
            })
          : false;
      if (!confirmUpload) {
        if (statusEl) {
          statusEl.textContent = _bsTr("mod.dropSkippedStatus", "임시 업로드를 건너뛰었습니다 — 원본 경로 실행을 위해 '열기' 버튼을 사용해 주세요.");
        }
        if (typeof showToast === "function") {
          showToast(
            _bsTr("mod.dropPathFailTitle", "원본 경로 자동 찾기 실패"),
            _bsTr("mod.dropSkippedToast", "임시 업로드를 건너뛰었습니다. '열기' 버튼으로 원본 파일을 직접 선택해 주세요."),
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
            ? _bsTr("mediaIo.uploadingMany", "임시 업로드 중 ({idx}/{total} · {pct}%): {name}...", { idx: idx + 1, total: targetFiles.length, pct, name: file.name })
            : _bsTr("mediaIo.uploadingOne", "임시 업로드 중 ({pct}%): {name}...", { pct, name: file.name });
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
            ? _bsTr("mediaIo.openDirectPrefix", "바로 열기")
            : _bsTr("mediaIo.loadDonePrefix", "불러오기 완료");
          statusEl.textContent =
            resolvedList.length > 1
              ? _bsTr("mediaIo.openResultMany", "{prefix}: {count}개 파일", { prefix: actionPrefix, count: resolvedList.length })
              : _bsTr("mediaIo.openResultOne", "{prefix}: {name}", { prefix: actionPrefix, name: resolvedList[0].filename });
        }
        onUploaded(resolvedList[0].path, resolvedList[0].filename, resolvedList);
        return true;
      }
      const skippedNotice = _bsTr("mediaIo.tempUploadSkippedToken", "임시 업로드를 건너뛰었습니다");
      if (statusEl && !String(statusEl.textContent || "").includes(skippedNotice)) {
        statusEl.textContent = prevText;
      }
    } catch {
      if (statusEl) {
        statusEl.textContent = _bsTr("mediaIo.dropOpenFail", "드래그 파일 열기 실패 — '열기' 버튼을 사용해 주세요.");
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
