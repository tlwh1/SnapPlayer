(function (root) {
  "use strict";

  function _lxTr(key, koFallback, vars = null) {
    if (typeof root !== "undefined" && root.SnapI18n?.tr) {
      return root.SnapI18n.tr(key, koFallback, vars);
    }
    let text = String(koFallback ?? key);
    if (vars && typeof vars === "object") {
      for (const [k, v] of Object.entries(vars)) text = text.replaceAll(`{${k}}`, String(v ?? ""));
    }
    return text;
  }

  let _ctx = null;
  let _editingId = null;
  let _activeIntent = "both"; // "both" | "tts_only" | "subtitle_only"
  let _contextSegment = null;
  let _previewTimer = null;
  let _quickPreviewTimer = null;
  let _previewAudio = null;
  let _previewAudioUrl = null;
  let _itemsCache = [];
  let _lastAnalytics = null;

  const INTENT_META_SPECS = {
    both: {
      hintKey: "lex.intentBothHint",
      hint: "자막에 보일 표기와 더빙 발음을 함께 지정합니다.",
      subKey: "lex.subtitlePlaceholderBoth",
      subPlaceholder: "예: 제미나이 4 (비우면 원문 유지)",
      ttsKey: "lex.ttsPlaceholderBoth",
      ttsPlaceholder: "예: 제미나이 포 (비우면 자막 그대로)",
    },
    tts_only: {
      hintKey: "lex.intentTtsHint",
      hint: "화면 자막은 원문(또는 지정 표기) 그대로 두고 TTS 더빙 발음만 교정합니다.",
      subKey: "lex.subtitlePlaceholderTtsOnly",
      subPlaceholder: "원문 그대로 유지됨",
      ttsKey: "lex.ttsPlaceholderTtsOnly",
      ttsPlaceholder: "예: 미도스, 앤트로픽 (TTS가 읽을 발음)",
    },
    subtitle_only: {
      hintKey: "lex.intentSubHint",
      hint: "자막 표기만 교정하고 TTS는 바뀐 자막 표기대로 자연스럽게 읽습니다.",
      subKey: "lex.subtitlePlaceholderSubOnly",
      subPlaceholder: "예: 광각 렌즈, 제미나이 4",
      ttsKey: "lex.ttsPlaceholderSubOnly",
      ttsPlaceholder: "자막 표기대로 자동 낭독",
    },
  };
  function _getIntentMeta(mode) {
    const spec = INTENT_META_SPECS[mode] || INTENT_META_SPECS.both;
    return {
      hint: _lxTr(spec.hintKey, spec.hint),
      subPlaceholder: _lxTr(spec.subKey, spec.subPlaceholder),
      ttsPlaceholder: _lxTr(spec.ttsKey, spec.ttsPlaceholder),
    };
  }

  function el(id) {
    return document.getElementById(id);
  }

  function escHtml(text) {
    return String(text || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function applySessionEffect(applied) {
    if (!applied) return;
    try {
      _ctx?.onAppliedToSession?.(applied);
    } catch (applyErr) {
      console.warn("[Lexicon] 세션 UI 즉시 반영 중 예외 무시:", applyErr);
    }
  }

  function setStatus(msg, isError = false) {
    const node = el("lexiconModalStatus");
    if (!node) return;
    node.textContent = String(msg || "");
    node.classList.toggle("is-error", Boolean(isError));
    node.classList.toggle("hidden", !msg);
  }

  function stopPreviewAudio() {
    if (_previewAudio) {
      try {
        _previewAudio.pause();
      } catch {
        // ignore
      }
      _previewAudio = null;
    }
    if (_previewAudioUrl) {
      try {
        URL.revokeObjectURL(_previewAudioUrl);
      } catch {
        // ignore
      }
      _previewAudioUrl = null;
    }
  }

  async function speakTtsSample(text, targetLang = "ko", onStatus = setStatus) {
    const clean = String(text || "").trim();
    if (!clean) {
      onStatus?.(_lxTr("lex.ttsEmptyErr", "미리 들을 발음 텍스트를 입력해 주세요."), true);
      return;
    }
    stopPreviewAudio();
    const ttsOpts = _ctx?.getTtsOptions?.() || {};
    const payload = {
      text: clean,
      engine: ttsOpts.engine || "supertonic",
      voice_id: ttsOpts.voiceId && ttsOpts.voiceId !== "auto" ? ttsOpts.voiceId : "F1",
      lang: targetLang || "ko",
      speed: Number(ttsOpts.speed || 1.08),
    };
    onStatus?.(_lxTr("lex.ttsSynthesizing", "\"{text}\" 발음 합성 중...", { text: clean }));
    try {
      const res = await fetch("/api/tts/synthesize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || _lxTr("lex.ttsPreviewFailHttp", "TTS 미리듣기 실패 (HTTP {status})", { status: res.status }));
      }
      const blob = await res.blob();
      if (!blob || blob.size < 16) {
        throw new Error(_lxTr("lex.ttsAudioEmpty", "합성된 오디오가 비어 있습니다."));
      }
      _previewAudioUrl = URL.createObjectURL(blob);
      _previewAudio = new Audio(_previewAudioUrl);
      _previewAudio.onended = () => stopPreviewAudio();
      await _previewAudio.play();
      onStatus?.(_lxTr("lex.ttsPlaying", "발음 재생 중: \"{text}\"", { text: clean }));
    } catch (err) {
      onStatus?.(err?.message || _lxTr("lex.ttsPreviewFail", "TTS 미리듣기에 실패했습니다."), true);
    }
  }

  function buildTokenChips(text, { isSource = true } = {}) {
    const raw = String(text || "").trim();
    if (!raw) return [];
    const seen = new Set();
    const chips = [];
    const pushChip = (tok) => {
      const clean = String(tok || "").replace(/^[,.;:!?'"“”‘’()[\]]+|[,.;:!?'"“”‘’()[\]]+$/g, "").trim();
      if (!clean || clean.length < 2 || clean.length > 42) return;
      const key = clean.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      chips.push(clean);
    };
    if (isSource) {
      const starters = new Set(["the", "a", "an", "try", "use", "using", "with", "this", "that", "these", "we", "you", "it", "in", "on", "at", "for", "from", "and", "but", "when", "what", "how", "here", "there"]);
      // 연속 대문자 고유명사·버전 구절(예: Gemini 4, GPT-6.2, Wide Angle) 우선 추출
      const phraseMatches = raw.match(/\b[A-Z][A-Za-z0-9+\-.']*(?:\s+(?:[A-Z0-9][A-Za-z0-9+\-.']*|\d+(?:\.\d+)*)){1,2}\b/g) || [];
      phraseMatches.forEach((phrase) => {
        const parts = phrase.split(/\s+/);
        while (parts.length >= 2 && starters.has(parts[0].toLowerCase())) {
          parts.shift();
        }
        if (parts.length >= 2) {
          pushChip(parts.join(" "));
        }
      });
    }
    raw.split(/\s+/).forEach(pushChip);
    return chips.slice(0, 14);
  }

  function inferLexiconIntent(prefill) {
    if (!prefill) return "both";
    const explicit = String(prefill.intent || "").trim();
    if (explicit === "both" || explicit === "tts_only" || explicit === "subtitle_only") {
      return explicit;
    }
    const src = String(prefill.source_term || "").trim();
    const sub = String(prefill.subtitle_target || "").trim();
    const tts = String(prefill.tts_target || "").trim();
    if (src && (!sub || sub.toLowerCase() === src.toLowerCase()) && tts) {
      return "tts_only";
    }
    if (sub && (!tts || tts.toLowerCase() === sub.toLowerCase()) && src.toLowerCase() !== sub.toLowerCase()) {
      return "subtitle_only";
    }
    return "both";
  }

  function resolveFormPayloadByIntent(form, intent = _activeIntent) {
    const src = String(form.source_term || "").trim();
    let sub = String(form.subtitle_target || "").trim();
    let tts = String(form.tts_target || "").trim();
    if (intent === "tts_only") {
      if (!sub) sub = src;
    } else if (intent === "subtitle_only") {
      if (!sub && src) sub = src;
      tts = "";
    } else {
      if (!sub && src) sub = src;
    }
    return {
      ...form,
      source_term: src,
      subtitle_target: sub,
      tts_target: tts,
    };
  }

  function applyIntentUI(intent) {
    const mode = INTENT_META_SPECS[intent] ? intent : "both";
    _activeIntent = mode;
    const tabsWrap = el("lexIntentTabs");
    tabsWrap?.querySelectorAll?.("[data-lex-intent]")?.forEach((btn) => {
      const active = btn.dataset.lexIntent === mode;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    const meta = _getIntentMeta(mode);
    const hintEl = el("lexIntentHint");
    if (hintEl) hintEl.textContent = meta.hint;
    const subWrap = el("lexSubtitleFieldWrap");
    const ttsWrap = el("lexTtsFieldWrap");
    if (subWrap) subWrap.classList.toggle("hidden", mode === "tts_only");
    if (ttsWrap) ttsWrap.classList.toggle("hidden", mode === "subtitle_only");
    const subInput = el("lexSubtitleTargetInput");
    const ttsInput = el("lexTtsTargetInput");
    if (subInput) subInput.placeholder = meta.subPlaceholder;
    if (ttsInput) ttsInput.placeholder = meta.ttsPlaceholder;
  }

  function setIntentMode(mode, { focusTarget = false } = {}) {
    applyIntentUI(mode);
    if (focusTarget) {
      if (mode === "tts_only") {
        el("lexTtsTargetInput")?.focus();
      } else if (mode === "subtitle_only") {
        el("lexSubtitleTargetInput")?.focus();
      }
    }
    schedulePreviewUpdate();
  }

  function renderContextBanner(seg = _contextSegment) {
    const banner = el("lexContextBanner");
    if (!banner) return;
    if (!seg || (!seg.source_text && !seg.translated_text)) {
      banner.classList.add("hidden");
      return;
    }
    banner.classList.remove("hidden");
    const labelEl = el("lexContextLabel");
    if (labelEl) {
      const idxText = seg.index != null ? `#${seg.index} ` : "";
      labelEl.textContent = _lxTr(
        "lex.contextFillGuide",
        "{idx}자막 문맥 · 단어 클릭 시 입력칸 자동 채움 (Shift+클릭 시 오역 금지어 추가)",
        { idx: idxText }
      );
    }
    const srcWrap = el("lexContextSrcChips");
    const tgtWrap = el("lexContextTgtChips");
    if (srcWrap) {
      const srcChips = buildTokenChips(seg.source_text, { isSource: true });
      srcWrap.innerHTML = srcChips
        .map((tok) => `<button type="button" class="lex-token-chip" data-chip-role="src" data-tok="${escHtml(tok)}">${escHtml(tok)}</button>`)
        .join("");
    }
    if (tgtWrap) {
      const tgtChips = buildTokenChips(seg.translated_text, { isSource: false });
      tgtWrap.innerHTML = tgtChips
        .map((tok) => `<button type="button" class="lex-token-chip is-tgt" data-chip-role="tgt" data-tok="${escHtml(tok)}">${escHtml(tok)}</button>`)
        .join("");
    }
  }

  function readFormValues() {
    const srcLang = String(el("lexSrcLangSelect")?.value || "en").trim();
    const tgtLang = String(el("lexTgtLangSelect")?.value || "ko").trim();
    const sourceTerm = String(el("lexSourceTermInput")?.value || "").trim();
    const subtitleTarget = String(el("lexSubtitleTargetInput")?.value || "").trim();
    const ttsTarget = String(el("lexTtsTargetInput")?.value || "").trim();
    const avoidRaw = String(el("lexAvoidInput")?.value || "").trim();
    const scope = String(el("lexScopeSelect")?.value || "global").trim();
    const domainTag = String(el("lexDomainTagInput")?.value || "").trim();
    const mediaIdentity = scope === "media" ? String(_ctx?.getCurrentMediaIdentity?.() || "").trim() : "";
    return resolveFormPayloadByIntent(
      {
        source_lang: srcLang,
        target_lang: tgtLang,
        source_term: sourceTerm,
        subtitle_target: subtitleTarget,
        tts_target: ttsTarget,
        avoid_variants: avoidRaw ? avoidRaw.split(",").map((s) => s.trim()).filter(Boolean) : [],
        scope,
        domain_tag: domainTag,
        media_identity: mediaIdentity,
      },
      _activeIntent
    );
  }

  function resetForm(prefill = null) {
    _editingId = prefill?.id ? Number(prefill.id) : null;
    if (el("lexSrcLangSelect") && prefill?.source_lang) el("lexSrcLangSelect").value = prefill.source_lang;
    if (el("lexTgtLangSelect") && prefill?.target_lang) el("lexTgtLangSelect").value = prefill.target_lang;
    if (el("lexSourceTermInput")) el("lexSourceTermInput").value = prefill?.source_term || "";
    if (el("lexSubtitleTargetInput")) el("lexSubtitleTargetInput").value = prefill?.subtitle_target || "";
    if (el("lexTtsTargetInput")) el("lexTtsTargetInput").value = prefill?.tts_target || "";
    const avStr = Array.isArray(prefill?.avoid_variants)
      ? prefill.avoid_variants.join(", ")
      : String(prefill?.avoid_variants || "");
    if (el("lexAvoidInput")) el("lexAvoidInput").value = avStr;
    if (el("lexScopeSelect")) el("lexScopeSelect").value = prefill?.scope === "media" ? "media" : "global";
    if (el("lexDomainTagInput")) el("lexDomainTagInput").value = prefill?.domain_tag || "";
    const advDetails = el("lexAdvancedDetails");
    if (advDetails) {
      advDetails.open = Boolean(avStr || prefill?.domain_tag || prefill?.scope === "media");
    }
    applyIntentUI(inferLexiconIntent(prefill));
    const saveBtn = el("lexSaveBtn");
    if (saveBtn) {
      saveBtn.textContent = _editingId
        ? _lxTr("lex.updateSaveBtn", "✓ 수정 저장 & 즉시 반영")
        : _lxTr("lex.saveBtn", "+ 저장 & 즉시 반영");
    }
    el("lexCancelEditBtn")?.classList.toggle("hidden", !_editingId);
    renderContextBanner(_contextSegment);
    schedulePreviewUpdate();
  }

  function getSessionSegmentsPayload() {
    const raw = _ctx?.getCurrentSegments?.();
    if (!Array.isArray(raw) || !raw.length) return undefined;
    return raw.slice(0, 600).map((s) => ({
      index: Number(s.index || 0),
      source_text: String(s.source_text || ""),
      translated_text: String(s.translated_text || ""),
    }));
  }

  async function fetchPreviewForDraft(form, ctxSeg = null) {
    const sampleSrc = String(ctxSeg?.source_text || "").trim() || form.source_term || form.subtitle_target;
    const sampleDraft =
      String(ctxSeg?.translated_text || "").trim() || form.avoid_variants?.[0] || form.source_term || form.subtitle_target;
    const sessionId = _ctx?.getActiveSessionId?.() || null;
    const res = await fetch("/api/lexicon/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source_text: sampleSrc,
        translated_text: sampleDraft,
        source_lang: form.source_lang,
        target_lang: form.target_lang,
        media_identity: form.media_identity,
        session_id: sessionId,
        segments: sessionId ? undefined : getSessionSegmentsPayload(),
        draft_entry: form,
      }),
    });
    if (!res.ok) return null;
    return res.json();
  }

  function formatImpactLabel(impact) {
    if (!impact || !impact.matched_count) return "";
    const matched = Number(impact.matched_count || 0);
    const subChg = Number(impact.subtitle_change_count || 0);
    const ttsChg = Number(impact.tts_change_count || 0);
    if (subChg > 0 && ttsChg > 0) {
      return _lxTr("lex.impactSubAndTts", "이 영상 {matched}개 매칭 · 자막 {sub}개 · TTS {tts}개 반영", {
        matched,
        sub: subChg,
        tts: ttsChg,
      });
    }
    if (subChg > 0) {
      return _lxTr("lex.impactSubOnly", "이 영상 {matched}개 매칭 · 자막 {sub}개 교정", { matched, sub: subChg });
    }
    if (ttsChg > 0) {
      return _lxTr("lex.impactTtsOnly", "이 영상 {matched}개 매칭 · TTS {tts}개 발음 반영", { matched, tts: ttsChg });
    }
    return _lxTr("lex.impactAppears", "이 영상 {matched}개 자막 등장", { matched });
  }

  function schedulePreviewUpdate() {
    clearTimeout(_previewTimer);
    _previewTimer = setTimeout(() => {
      void updateLivePreview();
    }, 180);
  }

  async function updateLivePreview() {
    const subOutEl = el("lexPreviewSubtitleOut");
    const ttsOutEl = el("lexPreviewTtsOut");
    const impactEl = el("lexImpactBadge");
    if (!subOutEl || !ttsOutEl) return;
    const form = readFormValues();
    if (!form.source_term && !form.subtitle_target && !form.tts_target) {
      subOutEl.textContent = _lxTr("lex.previewSubExample", "예) 제미나이 4");
      ttsOutEl.textContent = _lxTr("lex.previewTtsExample", "예) 제미나이 포");
      impactEl?.classList.add("hidden");
      return;
    }
    try {
      const data = await fetchPreviewForDraft(form, _contextSegment);
      if (!data) return;
      subOutEl.textContent = data.subtitle_after || form.subtitle_target || form.source_term;
      ttsOutEl.textContent = data.tts_text || form.tts_target || form.subtitle_target || form.source_term;
      if (impactEl) {
        const label = formatImpactLabel(data.session_impact);
        impactEl.textContent = label;
        impactEl.classList.toggle("hidden", !label);
      }
    } catch {
      // ignore preview error
    }
  }

  function renderAnalytics(analytics) {
    const strip = el("lexiconAnalyticsStrip");
    if (!strip || !analytics) return;
    _lastAnalytics = analytics;
    const total = Number(analytics.total_entries || 0);
    const ttsCnt = Number(analytics.tts_custom_entries || 0);
    const fbCnt = Number(analytics.feedback_events_count || 0);
    strip.innerHTML =
      `<span class="pill ok">${escHtml(_lxTr("lex.analyticsTotal", "총 {count}개 등록", { count: total }))}</span>` +
      `<span class="pill">${escHtml(_lxTr("lex.analyticsTts", "TTS 전용 발음 {count}개", { count: ttsCnt }))}</span>` +
      `<span class="pill">${escHtml(_lxTr("lex.analyticsFeedback", "교정 피드백 축적 {count}건", { count: fbCnt }))}</span>`;
  }

  function renderEntries(items) {
    const listEl = el("lexiconEntriesList");
    if (!listEl) return;
    _itemsCache = Array.isArray(items) ? items : [];
    if (!_itemsCache.length) {
      listEl.innerHTML =
        `<div class="lexicon-empty">` +
        `${escHtml(_lxTr("lex.emptyTitle", "등록된 용어·발음 규칙이 없습니다."))}<br>` +
        `<small>${escHtml(_lxTr("lex.emptyHintPrefix", "상단"))} <strong>${escHtml(_lxTr("lex.scanBtn", "미등록 용어 스캔"))}</strong>${escHtml(_lxTr("lex.emptyHintMid", "을 누르거나 자막 목록에서"))} <strong>${escHtml(_lxTr("dict.addLexBtn", "사전+"))}</strong>${escHtml(_lxTr("lex.emptyHintSuffix", "을 눌러 바로 추가해 보세요."))}</small>` +
        `</div>`;
      return;
    }
    const scopeMediaLabel = escHtml(_lxTr("lex.scopeMediaChip", "현재 영상"));
    const scopeGlobalLabel = escHtml(_lxTr("lex.scopeGlobalChip", "전역"));
    const subBadgeTitle = escHtml(_lxTr("lex.rowSubTitle", "화면 자막 표기"));
    const subPrefix = escHtml(_lxTr("lex.rowSubPrefix", "자막"));
    const ttsBadgeTitle = escHtml(_lxTr("lex.rowTtsTitle", "TTS 음성 발음"));
    const ttsPrefix = escHtml(_lxTr("lex.rowTtsPrefix", "음성"));
    const speakBtnTitle = escHtml(_lxTr("lex.speakTitle", "TTS 발음 미리듣기"));
    const speakBtnLabel = escHtml(_lxTr("lex.ttsTestBtn", "듣기"));
    const toggleBtnTitle = escHtml(_lxTr("lex.toggleTitle", "규칙 켜기/끄기"));
    const editBtnLabel = escHtml(_lxTr("common.edit", "수정"));
    const delBtnLabel = escHtml(_lxTr("mod.savedDelBtn", "삭제"));
    listEl.innerHTML = _itemsCache
      .map((item) => {
        const avBadges = (item.avoid_variants || [])
          .map((av) => `<span class="lex-avoid-chip">✕ ${escHtml(av)}</span>`)
          .join("");
        const scopeBadge =
          item.scope === "media"
            ? `<span class="lex-scope-chip is-media">${scopeMediaLabel}</span>`
            : `<span class="lex-scope-chip">${scopeGlobalLabel}</span>`;
        const domainBadge = item.domain_tag ? `<span class="lex-domain-chip">#${escHtml(item.domain_tag)}</span>` : "";
        const hitBadge =
          item.hit_count > 0
            ? `<span class="lex-hit-chip">${escHtml(_lxTr("lex.hitCount", "{count}회 적용", { count: item.hit_count }))}</span>`
            : "";
        const ttsDisplay = item.tts_target || item.subtitle_target;
        return (
          `<div class="lexicon-row ${item.enabled ? "" : "is-disabled"}" data-lex-id="${item.id}">` +
            `<div class="lexicon-row-main">` +
              `<div class="lexicon-row-top">` +
                `<span class="lex-lang-badge">${escHtml(item.source_lang)} → ${escHtml(item.target_lang)}</span>` +
                `<strong class="lex-src-term">${escHtml(item.source_term)}</strong>` +
                `<span class="lex-arrow">→</span>` +
                `<span class="lex-sub-badge" title="${subBadgeTitle}">${subPrefix} ${escHtml(item.subtitle_target)}</span>` +
                `<span class="lex-tts-badge" title="${ttsBadgeTitle}">${ttsPrefix} ${escHtml(ttsDisplay)}</span>` +
                `${scopeBadge}${domainBadge}${hitBadge}` +
              `</div>` +
              (avBadges ? `<div class="lexicon-row-avoid">${avBadges}</div>` : "") +
            `</div>` +
            `<div class="lexicon-row-actions">` +
              `<button type="button" class="btn btn-secondary btn-xs lex-speak-btn" data-lex-id="${item.id}" title="${speakBtnTitle}">${speakBtnLabel}</button>` +
              `<button type="button" class="btn btn-secondary btn-xs lex-toggle-btn" data-lex-id="${item.id}" title="${toggleBtnTitle}">${item.enabled ? "ON" : "OFF"}</button>` +
              `<button type="button" class="btn btn-secondary btn-xs lex-edit-btn" data-lex-id="${item.id}">${editBtnLabel}</button>` +
              `<button type="button" class="btn btn-danger btn-xs lex-del-btn" data-lex-id="${item.id}">${delBtnLabel}</button>` +
            `</div>` +
          `</div>`
        );
      })
      .join("");
  }

  async function refreshList() {
    const q = String(el("lexSearchInput")?.value || "").trim();
    const pairVal = String(el("lexFilterPairSelect")?.value || "all").trim();
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    if (pairVal && pairVal !== "all" && pairVal.includes(":")) {
      const [sLang, tLang] = pairVal.split(":");
      if (sLang) params.set("source_lang", sLang);
      if (tLang) params.set("target_lang", tLang);
    }
    try {
      const res = await fetch(`/api/lexicon?${params.toString()}`);
      if (!res.ok) return;
      const data = await res.json();

      renderAnalytics(data.analytics);
      renderEntries(data.items || []);
    } catch {
      // ignore offline error
    }
  }

  async function saveLexiconPayload(form, extra = {}) {
    const sessionId = _ctx?.getActiveSessionId?.() || null;
    const res = await fetch("/api/lexicon", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...form,
        apply_to_session_id: sessionId,
        ...extra,
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || _lxTr("lex.saveFailErr", "사전 저장에 실패했습니다."));
    }

    applySessionEffect(data.applied);
    return data;
  }

  async function submitForm() {
    const form = readFormValues();
    if (!form.source_term) {
      setStatus(_lxTr("lex.errNoSource", "원문 용어(예: Gemini 4)를 입력해 주세요."), true);
      el("lexSourceTermInput")?.focus();
      return;
    }
    if (_activeIntent === "tts_only" && !form.tts_target) {
      setStatus(_lxTr("lex.errNoTts", "TTS 음성 발음(예: 미도스)을 입력해 주세요."), true);
      el("lexTtsTargetInput")?.focus();
      return;
    }
    if (!form.subtitle_target && !form.tts_target) {
      setStatus(_lxTr("lex.errNoTarget", "자막 표기 또는 TTS 발음을 입력해 주세요."), true);
      el("lexSubtitleTargetInput")?.focus();
      return;
    }
    const sessionId = _ctx?.getActiveSessionId?.() || null;
    const isUpdate = Boolean(_editingId);
    const url = isUpdate ? `/api/lexicon/${_editingId}` : "/api/lexicon";
    const method = isUpdate ? "PATCH" : "POST";
    const body = {
      ...form,
      apply_to_session_id: sessionId,
    };
    try {
      const res = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || _lxTr("lex.saveFailErr", "사전 저장에 실패했습니다."));
      }

      applySessionEffect(data.applied);
      const updCnt = Array.isArray(data.applied?.updated_indices) ? data.applied.updated_indices.length : 0;
      const ttsCnt = Array.isArray(data.applied?.tts_invalidate_indices) ? data.applied.tts_invalidate_indices.length : 0;
      const extra =
        updCnt > 0 || ttsCnt > 0
          ? _lxTr("lex.savedAppliedNow", " · 현재 영상 자막 {sub}개·TTS {tts}개 즉시 반영", { sub: updCnt, tts: ttsCnt })
          : _lxTr("lex.savedAppliedNext", " · 다음 번역·TTS부터 즉시 적용");
      setStatus(_lxTr("lex.savedDoneStatus", "✓ \"{term}\" 저장 완료{extra}", { term: form.source_term, extra }));
      _contextSegment = null;
      resetForm(null);
      await refreshList();
    } catch (err) {
      setStatus(err?.message || _lxTr("lex.saveDuringErr", "사전 저장 중 오류가 발생했습니다."), true);
    }
  }

  async function scanUnhandledTerms() {
    const panel = el("lexScanPanel");
    const summaryEl = el("lexScanSummary");
    const chipsEl = el("lexScanChips");
    if (!panel || !chipsEl) return;
    const sessionId = _ctx?.getActiveSessionId?.() || null;
    const segs = getSessionSegmentsPayload() || [];
    if (!sessionId && !segs.length) {
      panel.classList.remove("hidden");
      if (summaryEl) summaryEl.textContent = _lxTr("lex.scanNoSegs", "스캔할 자막이 아직 없습니다. 영상을 먼저 실행해 주세요.");
      chipsEl.innerHTML = "";
      return;
    }
    panel.classList.remove("hidden");
    if (summaryEl) summaryEl.textContent = _lxTr("lex.scanInProgress", "🔍 현재 영상 자막에서 미등록 용어·고유명사 스캔 중...");
    chipsEl.innerHTML = "";
    try {
      const res = await fetch("/api/lexicon/scan-unhandled", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session_id: sessionId,
          segments: sessionId ? [] : segs,
          source_lang: el("lexSrcLangSelect")?.value || _ctx?.getDefaultSourceLang?.() || "en",
          target_lang: el("lexTgtLangSelect")?.value || _ctx?.getDefaultTargetLang?.() || "ko",
          media_identity: _ctx?.getCurrentMediaIdentity?.() || "",
          limit: 24,
        }),
      });
      if (!res.ok) throw new Error(_lxTr("lex.scanFailErr", "스캔 실패"));
      const data = await res.json();
      const items = Array.isArray(data.items) ? data.items : [];
      if (!items.length) {
        if (summaryEl) {
          summaryEl.textContent = _lxTr(
            "lex.scanNoneFound",
            "✓ 총 {count}개 자막 점검 완료 · 추가로 등록이 필요한 미처리 영문 용어가 없습니다.",
            { count: data.scanned_segments || segs.length }
          );
        }
        return;
      }
      if (summaryEl) {
        summaryEl.textContent = _lxTr(
          "lex.scanFoundCount",
          "미등록 용어·고유명사 후보 {count}개 발견 (클릭하면 아래 폼에 즉시 채워집니다)",
          { count: items.length }
        );
      }
      chipsEl.innerHTML = items
        .map(
          (it, idx) =>
            `<button type="button" class="lex-scan-chip ${it.in_translated ? "is-in-sub" : ""}" data-scan-idx="${idx}" title="${escHtml(_lxTr("lex.scanSampleTitle", "예문: {sample}", { sample: it.sample_source }))}">` +
              `<span>${escHtml(it.term)}</span>` +
              `<span class="lex-scan-count">×${Number(it.count || 1)}</span>` +
            `</button>`
        )
        .join("");
      chipsEl._scanItems = items;
    } catch {
      if (summaryEl) summaryEl.textContent = _lxTr("lex.scanFailedMsg", "미등록 용어 스캔에 실패했습니다.");
    }
  }

  function openLexiconModal(prefill = null, contextSeg = null) {
    const modal = el("lexiconModal");
    if (!modal) return;
    _contextSegment = contextSeg || prefill?.contextSegment || null;
    modal.classList.remove("hidden");
    setStatus("");
    if (prefill) {
      resetForm(prefill);
    } else {
      resetForm({
        source_lang: _ctx?.getDefaultSourceLang?.() || "en",
        target_lang: _ctx?.getDefaultTargetLang?.() || "ko",
      });
    }
    void refreshList();
    setTimeout(() => {
      if (_activeIntent === "tts_only") el("lexTtsTargetInput")?.focus();
      else if (prefill?.source_term) el("lexSubtitleTargetInput")?.focus();
      else el("lexSourceTermInput")?.focus();
    }, 40);
  }

  function closeLexiconModal() {
    stopPreviewAudio();
    el("lexiconModal")?.classList.add("hidden");
  }

  function appendAvoidVariantInput(inputEl, word) {
    if (!inputEl || !word) return;
    const cur = String(inputEl.value || "")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    if (!cur.some((x) => x.toLowerCase() === word.toLowerCase())) {
      cur.push(word);
      inputEl.value = cur.join(", ");
    }
  }

  function findLiveCardForSegment(seg) {
    if (!seg) return null;
    const wrap = el("liveTranscriptWrap");
    if (!wrap || typeof wrap.querySelector !== "function") return null;
    return wrap.querySelector(`.transcript-card[data-index="${seg.index}"]`);
  }

  function closeAllQuickAddBars() {
    document.querySelectorAll?.(".lexicon-inline-quickadd")?.forEach((n) => n.remove());
  }

  function renderInlineQuickAddBar(card, seg, prefill = null) {
    if (!card || !seg) return;
    const existing = card.querySelector?.(".lexicon-inline-quickadd");
    if (existing && !prefill?.source_term) {
      existing.remove();
      return;
    }
    closeAllQuickAddBars();
    removeInlineSuggestBar(card);

    const srcLang = seg.source_lang || _ctx?.getDefaultSourceLang?.() || "en";
    const tgtLang = seg.target_lang || _ctx?.getDefaultTargetLang?.() || "ko";
    const initSrcTerm = String(prefill?.source_term || "").trim();
    const initSubTarget = String(prefill?.subtitle_target || "").trim();
    const initTtsTarget = String(prefill?.tts_target || "").trim();
    let quickIntent = inferLexiconIntent(prefill);
    let avoidList = Array.isArray(prefill?.avoid_variants) ? [...prefill.avoid_variants] : [];

    const srcChips = buildTokenChips(seg.source_text, { isSource: true });
    const tgtChips = buildTokenChips(seg.translated_text, { isSource: false });

    const box = document.createElement("div");
    box.className = "lexicon-inline-quickadd";
    const quickTitle = escHtml(_lxTr("lex.quickTitle", "통합 사전 빠른 등록 (#{idx})", { idx: Number(seg.index || 0) }));
    const closeTitle = escHtml(_lxTr("settings.closePlain", "닫기"));
    const closeQuickAria = escHtml(_lxTr("lex.quickCloseAria", "빠른 등록 닫기"));
    const srcChipTitle = escHtml(_lxTr("lex.quickSrcChipTitle", "클릭: 원문 용어 채우기"));
    const tgtChipTitle = escHtml(_lxTr("lex.quickTgtChipTitle", "클릭: 자막 표기 / Shift+클릭: 오역 금지어 추가"));
    const emptyPreviewMsg = _lxTr("lex.quickPreviewEmpty", "단어를 클릭하거나 입력하면 적용 결과를 미리 봅니다.");
    box.innerHTML =
      `<div class="lex-quick-head">` +
        `<span class="lex-quick-title">${quickTitle}</span>` +
        `<div class="lex-quick-modes">` +
          `<button type="button" class="lex-quick-mode-btn ${quickIntent === "both" ? "is-active" : ""}" data-qmode="both">${escHtml(_lxTr("lex.quickModeBoth", "표기+발음"))}</button>` +
          `<button type="button" class="lex-quick-mode-btn ${quickIntent === "tts_only" ? "is-active" : ""}" data-qmode="tts_only">${escHtml(_lxTr("lex.quickModeTts", "발음만"))}</button>` +
          `<button type="button" class="lex-quick-mode-btn ${quickIntent === "subtitle_only" ? "is-active" : ""}" data-qmode="subtitle_only">${escHtml(_lxTr("lex.quickModeSub", "표기만"))}</button>` +
        `</div>` +
        `<button type="button" class="lex-sug-close lex-quick-close" title="${closeTitle}" aria-label="${closeQuickAria}">×</button>` +
      `</div>` +
      (srcChips.length || tgtChips.length
        ? `<div class="lex-token-chips">` +
            srcChips
              .map((t) => `<button type="button" class="lex-token-chip" data-qchip="src" data-tok="${escHtml(t)}" title="${srcChipTitle}">${escHtml(t)}</button>`)
              .join("") +
            tgtChips
              .map((t) => `<button type="button" class="lex-token-chip is-tgt" data-qchip="tgt" data-tok="${escHtml(t)}" title="${tgtChipTitle}">${escHtml(t)}</button>`)
              .join("") +
          `</div>`
        : "") +
      `<div class="lex-quick-fields">` +
        `<input type="text" class="lex-q-src" value="${escHtml(initSrcTerm)}" placeholder="${escHtml(_lxTr("lex.quickSrcPh", "원문 (위 단어 클릭 또는 입력)"))}" autocomplete="off">` +
        `<input type="text" class="lex-q-sub ${quickIntent === "tts_only" ? "hidden" : ""}" value="${escHtml(initSubTarget)}" placeholder="${escHtml(_lxTr("lex.quickSubPh", "자막 표기 (예: 제미나이 4)"))}" autocomplete="off">` +
        `<input type="text" class="lex-q-tts ${quickIntent === "subtitle_only" ? "hidden" : ""}" value="${escHtml(initTtsTarget)}" placeholder="${escHtml(_lxTr("lex.quickTtsPh", "TTS 발음 (예: 제미나이 포)"))}" autocomplete="off">` +
      `</div>` +
      `<div class="lex-quick-foot">` +
        `<div class="lex-quick-preview">` +
          `<span class="lex-q-preview-txt">${escHtml(emptyPreviewMsg)}</span>` +
          `<span class="lex-impact-badge lex-q-impact hidden"></span>` +
        `</div>` +
        `<div class="lex-quick-actions">` +
          `<button type="button" class="btn btn-secondary btn-xs lex-q-expand" title="${escHtml(_lxTr("lex.quickExpandTitle", "오역 금지어·전체 목록 관리 모달로 열기"))}">${escHtml(_lxTr("lex.quickExpandBtn", "상세 모달 ↗"))}</button>` +
          `<button type="button" class="btn btn-secondary btn-xs lex-q-play" title="${escHtml(_lxTr("lex.speakTitle", "TTS 발음 미리듣기"))}">${escHtml(_lxTr("lex.ttsTestBtn", "듣기"))}</button>` +
          `<button type="button" class="btn btn-primary btn-xs lex-q-save">${escHtml(_lxTr("lex.quickSaveBtn", "저장 (Enter)"))}</button>` +
        `</div>` +
      `</div>`;

    box.addEventListener("click", (e) => e.stopPropagation());
    const srcInput = box.querySelector(".lex-q-src");
    const subInput = box.querySelector(".lex-q-sub");
    const ttsInput = box.querySelector(".lex-q-tts");
    const previewTxtEl = box.querySelector(".lex-q-preview-txt");
    const impactBadge = box.querySelector(".lex-q-impact");

    const buildQuickForm = () =>
      resolveFormPayloadByIntent(
        {
          source_lang: srcLang,
          target_lang: tgtLang,
          source_term: srcInput?.value || "",
          subtitle_target: subInput?.value || "",
          tts_target: ttsInput?.value || "",
          avoid_variants: avoidList,
          scope: "global",
        },
        quickIntent
      );

    const refreshQuickPreview = () => {
      clearTimeout(_quickPreviewTimer);
      _quickPreviewTimer = setTimeout(async () => {
        const form = buildQuickForm();
        if (!form.source_term && !form.subtitle_target && !form.tts_target) {
          if (previewTxtEl) previewTxtEl.textContent = emptyPreviewMsg;
          impactBadge?.classList.add("hidden");
          return;
        }
        try {
          const data = await fetchPreviewForDraft(form, seg);
          if (!data) return;
          if (previewTxtEl) {
            previewTxtEl.textContent = _lxTr("lex.quickPreviewLine", "자막: {sub} · 음성: {tts}", {
              sub: data.subtitle_after || form.subtitle_target,
              tts: data.tts_text || form.tts_target || form.subtitle_target,
            });
          }
          if (impactBadge) {
            const label = formatImpactLabel(data.session_impact);
            impactBadge.textContent = label;
            impactBadge.classList.toggle("hidden", !label);
          }
        } catch {
          // ignore
        }
      }, 180);
    };

    const syncQuickMode = (nextMode) => {
      quickIntent = nextMode;
      box.querySelectorAll(".lex-quick-mode-btn").forEach((btn) => {
        btn.classList.toggle("is-active", btn.dataset.qmode === nextMode);
      });
      subInput?.classList.toggle("hidden", nextMode === "tts_only");
      ttsInput?.classList.toggle("hidden", nextMode === "subtitle_only");
      refreshQuickPreview();
    };

    box.querySelectorAll(".lex-quick-mode-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        syncQuickMode(btn.dataset.qmode || "both");
        if (quickIntent === "tts_only") ttsInput?.focus();
        else if (quickIntent === "subtitle_only") subInput?.focus();
      });
    });

    box.querySelectorAll("[data-qchip]").forEach((chip) => {
      chip.addEventListener("click", (evt) => {
        const tok = chip.dataset.tok || "";
        const role = chip.dataset.qchip;
        if (role === "src" && srcInput) {
          if (evt.shiftKey && srcInput.value.trim()) {
            srcInput.value = `${srcInput.value.trim()} ${tok}`;
          } else {
            srcInput.value = tok;
          }
          if (quickIntent === "tts_only") ttsInput?.focus();
          else subInput?.focus();
        } else if (role === "tgt") {
          if (evt.shiftKey || (subInput && subInput.value.trim() && subInput.value.trim() !== tok)) {
            if (!avoidList.some((x) => x.toLowerCase() === tok.toLowerCase())) {
              avoidList.push(tok);
            }
            if (previewTxtEl) {
              previewTxtEl.textContent = _lxTr("lex.quickAvoidAdded", "오역 금지어 추가됨: {list}", { list: avoidList.join(", ") });
            }
          } else if (quickIntent === "tts_only" && ttsInput) {
            ttsInput.value = tok;
            ttsInput.focus();
          } else if (subInput) {
            subInput.value = tok;
            subInput.focus();
          }
        }
        refreshQuickPreview();
      });
    });

    const saveQuick = async () => {
      const form = buildQuickForm();
      if (!form.source_term) {
        srcInput?.focus();
        return;
      }
      if (quickIntent === "tts_only" && !form.tts_target) {
        ttsInput?.focus();
        return;
      }
      if (!form.subtitle_target && !form.tts_target) {
        subInput?.focus();
        return;
      }
      try {
        const data = await saveLexiconPayload(form, {
          created_from: "quick_inline",
          feedback_source_sentence: String(seg.source_text || "").trim(),
          feedback_before_subtitle: String(seg.translated_text || "").trim(),
        });
        const tr = (k, fb, v) => (typeof window !== "undefined" && window.SnapI18n?.tr ? window.SnapI18n.tr(k, fb, v) : fb);
        const updCnt = Array.isArray(data.applied?.updated_indices) ? data.applied.updated_indices.length : 0;
        const msg =
          updCnt > 0
            ? tr("mod.lexiconSavedSubCount", "{src} → {dst} (자막 {count}개 즉시 반영)", { src: form.source_term, dst: form.subtitle_target, count: updCnt })
            : `${form.source_term} → ${form.tts_target || form.subtitle_target}`;
        _ctx?.showToast?.(tr("mod.lexiconSavedTitle", "통합 사전에 저장됨"), msg);
        box.remove();
      } catch (err) {
        if (previewTxtEl) previewTxtEl.textContent = err?.message || _lxTr("lex.quickSaveFail", "저장에 실패했습니다.");
      }
    };

    [srcInput, subInput, ttsInput].forEach((inp) => {
      inp?.addEventListener("input", refreshQuickPreview);
      inp?.addEventListener("keydown", (evt) => {
        if (evt.key === "Enter" && !evt.isComposing) {
          evt.preventDefault();
          void saveQuick();
        } else if (evt.key === "Escape") {
          evt.preventDefault();
          box.remove();
        }
      });
    });

    box.querySelector(".lex-quick-close")?.addEventListener("click", () => box.remove());
    box.querySelector(".lex-q-play")?.addEventListener("click", () => {
      const form = buildQuickForm();
      const txt = form.tts_target || form.subtitle_target || form.source_term;
      void speakTtsSample(txt, tgtLang, (m) => {
        if (previewTxtEl) previewTxtEl.textContent = m;
      });
    });
    box.querySelector(".lex-q-expand")?.addEventListener("click", () => {
      const form = buildQuickForm();
      box.remove();
      openLexiconModal(
        {
          ...form,
          intent: quickIntent,
        },
        seg
      );
    });
    box.querySelector(".lex-q-save")?.addEventListener("click", () => void saveQuick());

    card.appendChild(box);
    refreshQuickPreview();
    setTimeout(() => {
      if (initSrcTerm) {
        if (quickIntent === "tts_only") ttsInput?.focus();
        else subInput?.focus();
      } else {
        srcInput?.focus();
      }
    }, 10);
  }

  function openQuickAddForSegment(seg, prefill = null) {
    if (!seg) {
      openLexiconModal(prefill);
      return;
    }
    const selectedText = String(window.getSelection?.()?.toString?.() || "").trim();
    const initialSource =
      String(prefill?.source_term || "").trim() || (selectedText && selectedText.length <= 48 ? selectedText : "");
    const nextPrefill = {
      source_lang: seg.source_lang || _ctx?.getDefaultSourceLang?.() || "en",
      target_lang: seg.target_lang || _ctx?.getDefaultTargetLang?.() || "ko",
      source_term: initialSource,
      subtitle_target: prefill?.subtitle_target || "",
      tts_target: prefill?.tts_target || "",
      avoid_variants: prefill?.avoid_variants || [],
      intent: prefill?.intent || (initialSource && prefill?.tts_only ? "tts_only" : undefined),
    };
    const card = findLiveCardForSegment(seg);
    if (card) {
      renderInlineQuickAddBar(card, seg, nextPrefill);
      return;
    }
    openLexiconModal(nextPrefill, seg);
  }

  function removeInlineSuggestBar(card) {
    card?.querySelector?.(".lexicon-inline-suggest")?.remove();
  }

  async function maybeSuggestFromInlineEdit(card, seg, beforeVal, afterVal) {
    if (!card || !seg) return;
    const srcText = String(seg.source_text || "").trim();
    if (!srcText || !beforeVal || !afterVal || beforeVal === afterVal) return;
    try {
      const res = await fetch("/api/lexicon/suggest-from-edit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          source_text: srcText,
          before_translated: beforeVal,
          after_translated: afterVal,
          source_lang: seg.source_lang || _ctx?.getDefaultSourceLang?.() || "en",
          target_lang: seg.target_lang || _ctx?.getDefaultTargetLang?.() || "ko",
        }),
      });
      if (!res.ok) return;
      const data = await res.json();
      const sug = data?.suggestion;
      if (!sug || !sug.source_term || !sug.subtitle_target) return;

      removeInlineSuggestBar(card);
      const bar = document.createElement("div");
      bar.className = "lexicon-inline-suggest";
      const avText = Array.isArray(sug.avoid_variants) ? sug.avoid_variants.join(", ") : "";
      const avoidNote = avText ? _lxTr("lex.suggestAvoidNote", " (오역어: {list})", { list: avText }) : "";
      bar.innerHTML =
        `<div class="lex-sug-head">` +
          `<span class="lex-sug-label">${escHtml(_lxTr("lex.suggestQuestion", "수정한 용어를 통합 사전에 저장할까요?{avoid}", { avoid: avoidNote }))}</span>` +
          `<button type="button" class="lex-sug-close" title="${escHtml(_lxTr("settings.closePlain", "닫기"))}" aria-label="${escHtml(_lxTr("lex.suggestCloseAria", "제안 닫기"))}">×</button>` +
        `</div>` +
        `<div class="lex-sug-fields">` +
          `<input type="text" class="lex-sug-src" value="${escHtml(sug.source_term)}" placeholder="${escHtml(_lxTr("lex.suggestSrcPh", "원문"))}" title="${escHtml(_lxTr("lex.suggestSrcTitle", "원문 용어"))}">` +
          `<span class="lex-sug-arrow">→</span>` +
          `<input type="text" class="lex-sug-sub" value="${escHtml(sug.subtitle_target)}" placeholder="${escHtml(_lxTr("lex.rowSubTitle", "자막 표기"))}" title="${escHtml(_lxTr("lex.rowSubTitle", "자막 표기"))}">` +
          `<input type="text" class="lex-sug-tts" value="${escHtml(sug.tts_target || sug.subtitle_target)}" placeholder="${escHtml(_lxTr("lex.suggestTtsPh", "TTS 발음"))}" title="${escHtml(_lxTr("lex.rowTtsTitle", "TTS 음성 발음"))}">` +
          `<button type="button" class="btn btn-secondary btn-xs lex-sug-play" title="${escHtml(_lxTr("lex.speakTitle", "TTS 발음 미리듣기"))}">${escHtml(_lxTr("lex.ttsTestBtn", "듣기"))}</button>` +
          `<button type="button" class="btn btn-primary btn-xs lex-sug-save">${escHtml(_lxTr("lex.suggestGlobalSaveBtn", "전역 저장"))}</button>` +
        `</div>`;

      bar.addEventListener("click", (e) => e.stopPropagation());
      bar.querySelector(".lex-sug-close")?.addEventListener("click", () => bar.remove());
      bar.querySelector(".lex-sug-play")?.addEventListener("click", () => {
        const ttsTxt = bar.querySelector(".lex-sug-tts")?.value?.trim() || bar.querySelector(".lex-sug-sub")?.value?.trim() || "";
        void speakTtsSample(ttsTxt, sug.target_lang || "ko");
      });
      bar.querySelector(".lex-sug-save")?.addEventListener("click", async () => {
        const srcTerm = String(bar.querySelector(".lex-sug-src")?.value || "").trim();
        const subTgt = String(bar.querySelector(".lex-sug-sub")?.value || "").trim();
        const ttsTgt = String(bar.querySelector(".lex-sug-tts")?.value || "").trim();
        if (!srcTerm || (!subTgt && !ttsTgt)) return;
        const ttsOpts = _ctx?.getTtsOptions?.() || {};
        try {
          const saved = await saveLexiconPayload(
            {
              source_lang: sug.source_lang || "en",
              target_lang: sug.target_lang || "ko",
              source_term: srcTerm,
              subtitle_target: subTgt || srcTerm,
              tts_target: ttsTgt,
              avoid_variants: avText ? avText.split(",").map((x) => x.trim()).filter(Boolean) : [],
              scope: "global",
            },
            {
              created_from: "inline_edit",
              feedback_source_sentence: srcText,
              feedback_before_subtitle: beforeVal,
              feedback_after_subtitle: afterVal,
              feedback_translator_model: _ctx?.getActiveTranslatorModel?.() || "",
              feedback_tts_engine: ttsOpts.engine || "",
            }
          );
          const updCnt = Array.isArray(saved.applied?.updated_indices) ? saved.applied.updated_indices.length : 0;
          const fixedNote = updCnt > 0 ? _lxTr("lex.suggestFixedNote", " ({count}개 자막 즉시 교정)", { count: updCnt }) : "";
          _ctx?.showToast?.(
            _lxTr("mod.lexiconSavedTitle", "통합 사전에 저장됨"),
            `${srcTerm} → '${subTgt}'${fixedNote}`
          );
          bar.remove();
        } catch {
          // ignore
        }
      });
      card.appendChild(bar);
    } catch {
      // ignore suggest failure
    }
  }

  function initLexiconManager(ctx = {}) {
    _ctx = ctx;
    el("lexiconModalBtn")?.addEventListener("click", () => openLexiconModal());
    el("closeLexiconModalBtn")?.addEventListener("click", closeLexiconModal);
    el("lexiconModal")?.addEventListener("click", (e) => {
      if (e.target === el("lexiconModal")) closeLexiconModal();
    });
    el("lexSaveBtn")?.addEventListener("click", () => void submitForm());
    el("lexCancelEditBtn")?.addEventListener("click", () => resetForm(null));
    el("lexScanUnhandledBtn")?.addEventListener("click", () => void scanUnhandledTerms());
    el("lexScanCloseBtn")?.addEventListener("click", () => el("lexScanPanel")?.classList.add("hidden"));
    el("lexContextClearBtn")?.addEventListener("click", () => {
      _contextSegment = null;
      renderContextBanner(null);
      schedulePreviewUpdate();
    });

    el("lexIntentTabs")?.addEventListener("click", (e) => {
      const tab = e.target?.closest?.("[data-lex-intent]");
      if (!tab) return;
      setIntentMode(tab.dataset.lexIntent || "both", { focusTarget: true });
    });

    el("lexContextBanner")?.addEventListener("click", (e) => {
      const chip = e.target?.closest?.("[data-chip-role]");
      if (!chip) return;
      const tok = chip.dataset.tok || "";
      const role = chip.dataset.chipRole;
      if (role === "src") {
        const srcInp = el("lexSourceTermInput");
        if (srcInp) {
          srcInp.value = e.shiftKey && srcInp.value.trim() ? `${srcInp.value.trim()} ${tok}` : tok;
        }
        if (_activeIntent === "tts_only") el("lexTtsTargetInput")?.focus();
        else el("lexSubtitleTargetInput")?.focus();
      } else if (role === "tgt") {
        const subInp = el("lexSubtitleTargetInput");
        if (e.shiftKey || (subInp && subInp.value.trim() && subInp.value.trim() !== tok)) {
          appendAvoidVariantInput(el("lexAvoidInput"), tok);
          const adv = el("lexAdvancedDetails");
          if (adv) adv.open = true;
        } else if (_activeIntent === "tts_only") {
          const ttsInp = el("lexTtsTargetInput");
          if (ttsInp) {
            ttsInp.value = tok;
            ttsInp.focus();
          }
        } else if (subInp) {
          subInp.value = tok;
          subInp.focus();
        }
      }
      schedulePreviewUpdate();
    });

    el("lexScanChips")?.addEventListener("click", (e) => {
      const chip = e.target?.closest?.("[data-scan-idx]");
      if (!chip) return;
      const chipsEl = el("lexScanChips");
      const items = chipsEl?._scanItems || [];
      const picked = items[Number(chip.dataset.scanIdx)];
      if (!picked) return;
      _contextSegment = {
        index: picked.sample_index,
        source_text: picked.sample_source,
        translated_text: picked.sample_translated,
      };
      resetForm({
        source_lang: el("lexSrcLangSelect")?.value || "en",
        target_lang: el("lexTgtLangSelect")?.value || "ko",
        source_term: picked.term,
        intent: picked.in_translated ? "tts_only" : "both",
      });
      if (_activeIntent === "tts_only") el("lexTtsTargetInput")?.focus();
      else el("lexSubtitleTargetInput")?.focus();
    });

    el("lexTtsTestBtn")?.addEventListener("click", () => {
      const form = readFormValues();
      const sample = form.tts_target || form.subtitle_target || form.source_term;
      void speakTtsSample(sample, form.target_lang || "ko");
    });

    for (const inputId of ["lexSourceTermInput", "lexSubtitleTargetInput", "lexTtsTargetInput"]) {
      el(inputId)?.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !e.isComposing) {
          e.preventDefault();
          void submitForm();
        }
      });
    }

    for (const inputId of [
      "lexSrcLangSelect",
      "lexTgtLangSelect",
      "lexSourceTermInput",
      "lexSubtitleTargetInput",
      "lexTtsTargetInput",
      "lexAvoidInput",
    ]) {
      el(inputId)?.addEventListener("input", schedulePreviewUpdate);
      el(inputId)?.addEventListener("change", schedulePreviewUpdate);
    }
    el("lexSearchInput")?.addEventListener("input", () => void refreshList());
    el("lexFilterPairSelect")?.addEventListener("change", () => void refreshList());

    el("lexExportJsonBtn")?.addEventListener("click", () => {
      window.location.href = "/api/lexicon/export?include_feedback=true";
    });
    el("lexImportJsonBtn")?.addEventListener("click", () => {
      el("lexImportFileInput")?.click();
    });
    el("lexImportFileInput")?.addEventListener("change", async (e) => {
      const file = e.target?.files?.[0];
      if (!file) return;
      try {
        const txt = await file.text();
        const pack = JSON.parse(txt);
        const res = await fetch("/api/lexicon/import", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            pack,
            apply_to_session_id: _ctx?.getActiveSessionId?.() || null,
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || _lxTr("lex.importFailErr", "가져오기 실패"));
        applySessionEffect(data.applied);
        setStatus(_lxTr("lex.importDoneStatus", "✓ JSON 팩 가져오기 완료 ({imported}개 등록, {skipped}개 건너뜀)", {
          imported: data.imported,
          skipped: data.skipped,
        }));
        await refreshList();
      } catch (err) {
        setStatus(err?.message || _lxTr("lex.importParseErr", "JSON 파일 파싱에 실패했습니다."), true);
      } finally {
        e.target.value = "";
      }
    });

    el("lexiconEntriesList")?.addEventListener("click", async (e) => {
      const btn = e.target?.closest?.("button[data-lex-id]");
      if (!btn) return;
      const id = Number(btn.dataset.lexId || 0);
      const item = _itemsCache.find((x) => x.id === id);
      if (!item) return;

      if (btn.classList.contains("lex-speak-btn")) {
        void speakTtsSample(item.effective_tts_target || item.tts_target || item.subtitle_target, item.target_lang || "ko");
      } else if (btn.classList.contains("lex-edit-btn")) {
        resetForm(item);
        el("lexSourceTermInput")?.focus();
      } else if (btn.classList.contains("lex-toggle-btn")) {
        try {
          const res = await fetch(`/api/lexicon/${id}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              enabled: !item.enabled,
              apply_to_session_id: _ctx?.getActiveSessionId?.() || null,
            }),
          });
          if (res.ok) {
            const data = await res.json();
            applySessionEffect(data.applied);
            await refreshList();
          }
        } catch {
          // ignore
        }
      } else if (btn.classList.contains("lex-del-btn")) {
        try {
          const sid = _ctx?.getActiveSessionId?.() || "";
          const qs = sid ? `?apply_to_session_id=${encodeURIComponent(sid)}` : "";
          const res = await fetch(`/api/lexicon/${id}${qs}`, { method: "DELETE" });
          if (res.ok) {
            setStatus(_lxTr("lex.deletedStatus", "\"{term}\" 항목을 삭제했습니다.", { term: item.source_term }));
            if (_editingId === id) resetForm(null);
            await refreshList();
          }
        } catch {
          // ignore
        }
      }
    });

    root.addEventListener?.("snapplayer:langchange", () => {
      if (_lastAnalytics) renderAnalytics(_lastAnalytics);
      applyIntentUI(_activeIntent);
      renderContextBanner(_contextSegment);
      renderEntries(_itemsCache);
      const saveBtn = el("lexSaveBtn");
      if (saveBtn) {
        saveBtn.textContent = _editingId
          ? _lxTr("lex.updateSaveBtn", "✓ 수정 저장 & 즉시 반영")
          : _lxTr("lex.saveBtn", "+ 저장 & 즉시 반영");
      }
    });
  }

  root.SubstreamLexicon = {
    initLexiconManager,
    openLexiconModal,
    closeLexiconModal,
    openQuickAddForSegment,
    maybeSuggestFromInlineEdit,
    buildTokenChips,
    inferLexiconIntent,
    resolveFormPayloadByIntent,
  };
})(globalThis);
