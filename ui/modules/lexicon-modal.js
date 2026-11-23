(function (root) {
  "use strict";

  let _ctx = null;
  let _editingId = null;
  let _previewTimer = null;
  let _previewAudio = null;
  let _previewAudioUrl = null;
  let _itemsCache = [];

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

  function setStatus(msg, isError = false) {
    const node = el("lexiconModalStatus");
    if (!node) return;
    node.textContent = String(msg || "");
    node.classList.toggle("is-error", Boolean(isError));
    node.classList.toggle("hidden", !msg);
  }

  function updateCountBadges(total) {
    const num = Math.max(0, Number(total || 0));
    const pill = el("lexiconCountPill");
    if (pill) pill.textContent = String(num);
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

  async function speakTtsSample(text, targetLang = "ko") {
    const clean = String(text || "").trim();
    if (!clean) {
      setStatus("미리 들을 발음 텍스트를 입력해 주세요.", true);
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
    setStatus(`🔊 "${clean}" 발음 합성 중...`);
    try {
      const res = await fetch("/api/tts/synthesize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `TTS 미리듣기 실패 (HTTP ${res.status})`);
      }
      const blob = await res.blob();
      if (!blob || blob.size < 16) {
        throw new Error("합성된 오디오가 비어 있습니다.");
      }
      _previewAudioUrl = URL.createObjectURL(blob);
      _previewAudio = new Audio(_previewAudioUrl);
      _previewAudio.onended = () => stopPreviewAudio();
      await _previewAudio.play();
      setStatus(`🔊 발음 재생 중: "${clean}"`);
    } catch (err) {
      setStatus(err?.message || "TTS 미리듣기에 실패했습니다.", true);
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
    return {
      source_lang: srcLang,
      target_lang: tgtLang,
      source_term: sourceTerm,
      subtitle_target: subtitleTarget,
      tts_target: ttsTarget,
      avoid_variants: avoidRaw ? avoidRaw.split(",").map((s) => s.trim()).filter(Boolean) : [],
      scope,
      domain_tag: domainTag,
      media_identity: mediaIdentity,
    };
  }

  function resetForm(prefill = null) {
    _editingId = prefill?.id ? Number(prefill.id) : null;
    if (el("lexSrcLangSelect") && prefill?.source_lang) el("lexSrcLangSelect").value = prefill.source_lang;
    if (el("lexTgtLangSelect") && prefill?.target_lang) el("lexTgtLangSelect").value = prefill.target_lang;
    if (el("lexSourceTermInput")) el("lexSourceTermInput").value = prefill?.source_term || "";
    if (el("lexSubtitleTargetInput")) el("lexSubtitleTargetInput").value = prefill?.subtitle_target || "";
    if (el("lexTtsTargetInput")) el("lexTtsTargetInput").value = prefill?.tts_target || "";
    if (el("lexAvoidInput")) {
      const av = Array.isArray(prefill?.avoid_variants) ? prefill.avoid_variants.join(", ") : String(prefill?.avoid_variants || "");
      el("lexAvoidInput").value = av;
    }
    if (el("lexScopeSelect")) el("lexScopeSelect").value = prefill?.scope === "media" ? "media" : "global";
    if (el("lexDomainTagInput")) el("lexDomainTagInput").value = prefill?.domain_tag || "";
    const saveBtn = el("lexSaveBtn");
    if (saveBtn) saveBtn.textContent = _editingId ? "✓ 수정 저장 & 즉시 반영" : "+ 사전에 저장 & 즉시 반영";
    el("lexCancelEditBtn")?.classList.toggle("hidden", !_editingId);
    schedulePreviewUpdate();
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
    if (!subOutEl || !ttsOutEl) return;
    const form = readFormValues();
    if (!form.source_term && !form.subtitle_target && !form.tts_target) {
      subOutEl.textContent = "예) 제미나이 4";
      ttsOutEl.textContent = "예) 제미나이 포";
      return;
    }
    const sampleSrc = form.source_term || form.subtitle_target;
    const sampleDraft = form.avoid_variants[0] || form.source_term || form.subtitle_target;
    try {
      const res = await fetch("/api/lexicon/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          source_text: sampleSrc,
          translated_text: sampleDraft,
          source_lang: form.source_lang,
          target_lang: form.target_lang,
          media_identity: form.media_identity,
          draft_entry: form,
        }),
      });
      if (!res.ok) return;
      const data = await res.json();
      subOutEl.textContent = data.subtitle_after || form.subtitle_target || form.source_term;
      ttsOutEl.textContent = data.tts_text || form.tts_target || form.subtitle_target || form.source_term;
    } catch {
      // ignore preview error
    }
  }

  function renderAnalytics(analytics) {
    const strip = el("lexiconAnalyticsStrip");
    if (!strip || !analytics) return;
    const total = Number(analytics.total_entries || 0);
    const ttsCnt = Number(analytics.tts_custom_entries || 0);
    const fbCnt = Number(analytics.feedback_events_count || 0);
    strip.innerHTML =
      `<span class="pill ok">총 ${total}개 등록</span>` +
      `<span class="pill">TTS 전용 발음 ${ttsCnt}개</span>` +
      `<span class="pill">교정 피드백 축적 ${fbCnt}건</span>`;
  }

  function renderEntries(items) {
    const listEl = el("lexiconEntriesList");
    if (!listEl) return;
    _itemsCache = Array.isArray(items) ? items : [];
    if (!_itemsCache.length) {
      listEl.innerHTML =
        `<div class="lexicon-empty">` +
        `등록된 용어·발음 규칙이 없습니다.<br>` +
        `<small>예: 원문 <strong>Gemini 4</strong> → 자막 <strong>제미나이 4</strong> / TTS 발음 <strong>제미나이 포</strong> / 오역 금지어 <strong>제미니4</strong></small>` +
        `</div>`;
      return;
    }
    listEl.innerHTML = _itemsCache
      .map((item) => {
        const avBadges = (item.avoid_variants || [])
          .map((av) => `<span class="lex-avoid-chip">✕ ${escHtml(av)}</span>`)
          .join("");
        const scopeBadge =
          item.scope === "media"
            ? `<span class="lex-scope-chip is-media">현재 영상</span>`
            : `<span class="lex-scope-chip">전역</span>`;
        const domainBadge = item.domain_tag ? `<span class="lex-domain-chip">#${escHtml(item.domain_tag)}</span>` : "";
        const hitBadge = item.hit_count > 0 ? `<span class="lex-hit-chip">${item.hit_count}회 적용</span>` : "";
        const ttsDisplay = item.tts_target || item.subtitle_target;
        return (
          `<div class="lexicon-row ${item.enabled ? "" : "is-disabled"}" data-lex-id="${item.id}">` +
            `<div class="lexicon-row-main">` +
              `<div class="lexicon-row-top">` +
                `<span class="lex-lang-badge">${escHtml(item.source_lang)} → ${escHtml(item.target_lang)}</span>` +
                `<strong class="lex-src-term">${escHtml(item.source_term)}</strong>` +
                `<span class="lex-arrow">→</span>` +
                `<span class="lex-sub-badge" title="화면 자막 표기">💬 ${escHtml(item.subtitle_target)}</span>` +
                `<span class="lex-tts-badge" title="TTS 음성 발음">🔊 ${escHtml(ttsDisplay)}</span>` +
                `${scopeBadge}${domainBadge}${hitBadge}` +
              `</div>` +
              (avBadges ? `<div class="lexicon-row-avoid">${avBadges}</div>` : "") +
            `</div>` +
            `<div class="lexicon-row-actions">` +
              `<button type="button" class="btn btn-secondary btn-xs lex-speak-btn" data-lex-id="${item.id}" title="TTS 발음 미리듣기">🔊</button>` +
              `<button type="button" class="btn btn-secondary btn-xs lex-toggle-btn" data-lex-id="${item.id}" title="규칙 켜기/끄기">${item.enabled ? "ON" : "OFF"}</button>` +
              `<button type="button" class="btn btn-secondary btn-xs lex-edit-btn" data-lex-id="${item.id}">수정</button>` +
              `<button type="button" class="btn btn-danger btn-xs lex-del-btn" data-lex-id="${item.id}">삭제</button>` +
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
      updateCountBadges(data.enabled_total ?? data.total ?? 0);
      renderAnalytics(data.analytics);
      renderEntries(data.items || []);
    } catch {
      // ignore offline error
    }
  }

  async function refreshCount() {
    try {
      const res = await fetch("/api/lexicon?limit=1&include_analytics=false");
      if (!res.ok) return;
      const data = await res.json();
      updateCountBadges(data.enabled_total ?? data.total ?? 0);
    } catch {
      // ignore
    }
  }

  async function submitForm() {
    const form = readFormValues();
    if (!form.source_term) {
      setStatus("원문 용어(예: Gemini 4)를 입력해 주세요.", true);
      el("lexSourceTermInput")?.focus();
      return;
    }
    if (!form.subtitle_target && !form.tts_target) {
      setStatus("자막 표기 또는 TTS 발음을 입력해 주세요.", true);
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
        throw new Error(data.detail || "사전 저장에 실패했습니다.");
      }
      updateCountBadges(data.enabled_total ?? data.total ?? 0);
      if (data.applied) {
        try {
          _ctx?.onAppliedToSession?.(data.applied);
        } catch (applyErr) {
          console.warn("[Lexicon] 세션 UI 즉시 반영 중 예외 무시:", applyErr);
        }
      }
      const updCnt = Array.isArray(data.applied?.updated_indices) ? data.applied.updated_indices.length : 0;
      const ttsCnt = Array.isArray(data.applied?.tts_invalidate_indices) ? data.applied.tts_invalidate_indices.length : 0;
      const extra =
        updCnt > 0 || ttsCnt > 0
          ? ` · 현재 영상 자막 ${updCnt}개·TTS ${ttsCnt}개 즉시 반영`
          : " · 다음 번역·TTS부터 즉시 적용";
      setStatus(`✓ "${form.source_term}" 저장 완료${extra}`);
      resetForm(null);
      await refreshList();
    } catch (err) {
      setStatus(err?.message || "사전 저장 중 오류가 발생했습니다.", true);
    }
  }

  function openLexiconModal(prefill = null) {
    const modal = el("lexiconModal");
    if (!modal) return;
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
    setTimeout(() => el("lexSourceTermInput")?.focus(), 40);
  }

  function closeLexiconModal() {
    stopPreviewAudio();
    el("lexiconModal")?.classList.add("hidden");
  }

  function openQuickAddForSegment(seg) {
    if (!seg) {
      openLexiconModal();
      return;
    }
    const selectedText = String(window.getSelection?.()?.toString?.() || "").trim();
    openLexiconModal({
      source_lang: seg.source_lang || _ctx?.getDefaultSourceLang?.() || "en",
      target_lang: seg.target_lang || _ctx?.getDefaultTargetLang?.() || "ko",
      source_term: selectedText && selectedText.length <= 48 ? selectedText : "",
      subtitle_target: "",
      tts_target: "",
    });
  }

  function removeInlineSuggestBar(card) {
    card?.querySelector(".lexicon-inline-suggest")?.remove();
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
      bar.innerHTML =
        `<div class="lex-sug-head">` +
          `<span class="lex-sug-label">💡 사전에 저장할까요?</span>` +
          `<button type="button" class="lex-sug-close" title="닫기" aria-label="제안 닫기">×</button>` +
        `</div>` +
        `<div class="lex-sug-fields">` +
          `<input type="text" class="lex-sug-src" value="${escHtml(sug.source_term)}" placeholder="원문" title="원문 용어">` +
          `<span class="lex-sug-arrow">→</span>` +
          `<input type="text" class="lex-sug-sub" value="${escHtml(sug.subtitle_target)}" placeholder="자막 표기" title="자막 표기">` +
          `<input type="text" class="lex-sug-tts" value="${escHtml(sug.tts_target || sug.subtitle_target)}" placeholder="TTS 발음" title="TTS 음성 발음">` +
          `<button type="button" class="btn btn-secondary btn-xs lex-sug-play" title="TTS 발음 미리듣기">🔊</button>` +
          `<button type="button" class="btn btn-primary btn-xs lex-sug-save">전역 저장</button>` +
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
          const saveRes = await fetch("/api/lexicon", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              source_lang: sug.source_lang || "en",
              target_lang: sug.target_lang || "ko",
              source_term: srcTerm,
              subtitle_target: subTgt,
              tts_target: ttsTgt,
              avoid_variants: avText ? avText.split(",").map((x) => x.trim()).filter(Boolean) : [],
              scope: "global",
              created_from: "inline_edit",
              apply_to_session_id: _ctx?.getActiveSessionId?.() || null,
              feedback_source_sentence: srcText,
              feedback_before_subtitle: beforeVal,
              feedback_after_subtitle: afterVal,
              feedback_translator_model: _ctx?.getActiveTranslatorModel?.() || "",
              feedback_tts_engine: ttsOpts.engine || "",
            }),
          });
          if (!saveRes.ok) return;
          const saved = await saveRes.json();
          updateCountBadges(saved.enabled_total ?? saved.total ?? 0);
          if (saved.applied) {
            _ctx?.onAppliedToSession?.(saved.applied);
          }
          _ctx?.showToast?.("통합 사전에 저장됨", `${srcTerm} → 자막 '${subTgt}' / 발음 '${ttsTgt || subTgt}'`);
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
    el("lexTtsTestBtn")?.addEventListener("click", () => {
      const form = readFormValues();
      const sample = form.tts_target || form.subtitle_target || form.source_term;
      void speakTtsSample(sample, form.target_lang || "ko");
    });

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
        if (!res.ok) throw new Error(data.detail || "가져오기 실패");
        if (data.applied) _ctx?.onAppliedToSession?.(data.applied);
        setStatus(`✓ JSON 팩 가져오기 완료 (${data.imported}개 등록, ${data.skipped}개 건너뜀)`);
        await refreshList();
      } catch (err) {
        setStatus(err?.message || "JSON 파일 파싱에 실패했습니다.", true);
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
            if (data.applied) _ctx?.onAppliedToSession?.(data.applied);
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
            setStatus(`"${item.source_term}" 항목을 삭제했습니다.`);
            if (_editingId === id) resetForm(null);
            await refreshList();
          }
        } catch {
          // ignore
        }
      }
    });

    void refreshCount();
  }

  root.SubstreamLexicon = {
    initLexiconManager,
    openLexiconModal,
    closeLexiconModal,
    openQuickAddForSegment,
    maybeSuggestFromInlineEdit,
    refreshCount,
  };
})(globalThis);
