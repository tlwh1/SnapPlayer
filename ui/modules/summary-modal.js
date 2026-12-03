// 체계적 요약 타임라인 컨트롤러 (실시간 플레이어 + 일괄 생성 공용)

function _smTr(key, koFallback, vars = null) {
  if (typeof window !== "undefined" && window.SnapI18n?.tr) {
    return window.SnapI18n.tr(key, koFallback, vars);
  }
  let text = String(koFallback ?? key);
  if (vars && typeof vars === "object") {
    for (const [k, v] of Object.entries(vars)) text = text.replaceAll(`{${k}}`, String(v ?? ""));
  }
  return text;
}

const SUMMARY_VIEW_MODE_STORAGE_KEY = "snapplayer.summary.view_mode";

function loadSummaryViewMode() {
  try {
    const raw = window.localStorage?.getItem(SUMMARY_VIEW_MODE_STORAGE_KEY);
    return raw === "detailed" ? "detailed" : "compact";
  } catch {
    return "compact";
  }
}

function saveSummaryViewMode(mode) {
  try {
    window.localStorage?.setItem(SUMMARY_VIEW_MODE_STORAGE_KEY, mode === "detailed" ? "detailed" : "compact");
  } catch {
    // ignore storage errors
  }
}

function formatSummaryRichText(rawText) {
  const escaped = escapeHtml(String(rawText || ""));
  return escaped.replace(/\*\*(.+?)\*\*/g, '<strong class="summary-em">$1</strong>');
}

function buildClientSummaryMarkdown(summary) {
  if (!summary) return "";
  const lines = [];
  lines.push(`# ${summary.title || _smTr("sum.defaultTitle", "영상 요약 타임라인")}`);
  if (summary.category) {
    lines.push(_smTr("sum.mdMetaLine", "- 분류: {cat} | 길이: {dur}", {
      cat: summary.category,
      dur: formatClock(summary.duration_sec || 0),
    }));
  }
  if (summary.overview) {
    lines.push("", `## ${_smTr("sum.mdOverviewHeading", "전체 개요")}`, summary.overview);
  }
  if (Array.isArray(summary.keywords) && summary.keywords.length) {
    lines.push("", _smTr("sum.mdKeywordsPrefix", "핵심 키워드: ") + summary.keywords.map((k) => `\`#${k}\``).join(" "));
  }
  if (Array.isArray(summary.timeline) && summary.timeline.length) {
    lines.push("", `## ${_smTr("sum.mdTimelineHeading", "타임라인 요약")}`);
    summary.timeline.forEach((item, idx) => {
      const ts = formatClock(item.start_sec || 0);
      const endTs = formatClock(item.end_sec || 0);
      const range = Number(item.end_sec || 0) > Number(item.start_sec || 0) + 1 ? `${ts} ~ ${endTs}` : ts;
      const itemTitle = item.title || _smTr("sum.sectionFallback", "구간");
      lines.push(`${item.index || idx + 1}. **${itemTitle}** (${range}): ${item.summary || ""}`);
      (item.key_points || []).forEach((pt) => {
        lines.push(`   - ${pt}`);
      });
    });
  }
  if (Array.isArray(summary.takeaways) && summary.takeaways.length) {
    lines.push("", `## ${_smTr("sum.mdTakeawaysHeading", "핵심 결론 및 인사이트")}`);
    summary.takeaways.forEach((tk) => lines.push(`- ${tk}`));
  }
  return lines.join("\n").trim() + "\n";
}

function createSummaryController({
  scope,
  panelEl = null,
  primaryTabBtnEl,
  summaryTabBtnEl,
  badgeEl,
  primaryWrapEl,
  summaryWrapEl,
  getSegments,
  getMeta,
  getRequestTarget,
  hasFastCcSource = () => false,
  onJumpToTime,
  onJumpToTranscript = null,
  onKeywordFilter = null,
  onTabChange = null,
  onSummaryChange = null,
}) {
  const ctrl = {
    activeTab: "primary",
    summary: null,
    markdown: "",
    loading: false,
    error: "",
    activeKeyword: "",
    currentTimelineIdx: -1,
    requestSeq: 0,
    lastCompletedSignature: "",
    fastPrefetched: false,
    startedAtMs: 0,
    elapsedTimerId: null,
    lastElapsedSec: null,
    lastCached: false,
    viewMode: loadSummaryViewMode(),

    setViewMode(mode) {
      const next = mode === "detailed" ? "detailed" : "compact";
      if (ctrl.viewMode === next) return;
      ctrl.viewMode = next;
      saveSummaryViewMode(next);
      ctrl.render();
    },

    _formatElapsed(ms) {
      const sec = Math.max(0, Number(ms || 0) / 1000);
      if (sec < 60) return _smTr("sum.elapsedSec", "{sec}초", { sec: sec.toFixed(1) });
      const m = Math.floor(sec / 60);
      const rem = (sec % 60).toFixed(0).padStart(2, "0");
      return `${m}:${rem}`;
    },

    _syncElapsedDisplays() {
      if (!ctrl.loading || !ctrl.startedAtMs) return;
      const elapsedMs = Date.now() - ctrl.startedAtMs;
      const elapsedSecInt = Math.floor(elapsedMs / 1000);
      ctrl._setBadge(
        elapsedSecInt >= 1
          ? _smTr("sum.badgeGeneratingSec", "생성 중 {sec}초", { sec: elapsedSecInt })
          : _smTr("sum.badgeGenerating", "생성 중"),
        {
          loading: true,
          visible: true,
        }
      );
      const clockEl = summaryWrapEl?.querySelector(".summary-elapsed-clock");
      if (clockEl) {
        clockEl.textContent = _smTr("sum.elapsedClock", "⏱ 경과 {elapsed}", { elapsed: ctrl._formatElapsed(elapsedMs) });
      }
      const refreshBtn = summaryWrapEl?.querySelector(".summary-refresh-btn");
      if (refreshBtn && ctrl.summary) {
        refreshBtn.textContent = _smTr("sum.refreshBtnGenerating", "생성 중 {elapsed}", { elapsed: ctrl._formatElapsed(elapsedMs) });
      }
    },

    _startElapsedTimer() {
      ctrl._stopElapsedTimer({ saveElapsed: false });
      ctrl.startedAtMs = Date.now();
      ctrl.elapsedTimerId = setInterval(() => {
        ctrl._syncElapsedDisplays();
      }, 200);
    },

    _stopElapsedTimer({ saveElapsed = false } = {}) {
      if (ctrl.elapsedTimerId !== null) {
        clearInterval(ctrl.elapsedTimerId);
        ctrl.elapsedTimerId = null;
      }
      if (saveElapsed && ctrl.startedAtMs > 0) {
        ctrl.lastElapsedSec = Math.max(0.1, (Date.now() - ctrl.startedAtMs) / 1000);
      }
      ctrl.startedAtMs = 0;
    },

    _syncAiTheme(isAiOverride = null) {
      const isAi =
        isAiOverride !== null
          ? Boolean(isAiOverride)
          : Boolean(ctrl.summary && ctrl.summary.generator_mode === "ai");
      summaryTabBtnEl?.classList?.toggle("is-ai-theme", isAi);
      badgeEl?.classList?.toggle("is-ai-theme", isAi);
      summaryWrapEl?.classList?.toggle("is-ai-theme", isAi);
      return isAi;
    },

    _setBadge(text, { loading = false, visible = true, isAi = null } = {}) {
      ctrl._syncAiTheme(isAi);
      if (!badgeEl) return;
      badgeEl.textContent = text;
      badgeEl.classList.toggle("is-loading", Boolean(loading));
      badgeEl.classList.toggle("hidden", !visible || !text);
    },

    _buildSegSignature(segs) {
      if (!Array.isArray(segs) || !segs.length) return "";
      const last = segs[segs.length - 1];
      return `${segs.length}:${Number(last?.end_sec || 0).toFixed(1)}:${String(last?.translated_text || last?.source_text || "").slice(0, 24)}`;
    },

    switchTab(tabName) {
      const targetTab = tabName === "summary" ? "summary" : "primary";
      ctrl.activeTab = targetTab;
      if (primaryTabBtnEl) {
        const isPrimary = targetTab === "primary";
        primaryTabBtnEl.classList.toggle("is-active", isPrimary);
        primaryTabBtnEl.setAttribute("aria-selected", isPrimary ? "true" : "false");
      }
      if (summaryTabBtnEl) {
        const isSum = targetTab === "summary";
        summaryTabBtnEl.classList.toggle("is-active", isSum);
        summaryTabBtnEl.setAttribute("aria-selected", isSum ? "true" : "false");
      }
      if (panelEl) {
        panelEl.classList.toggle("is-summary-tab", targetTab === "summary");
      }
      if (primaryWrapEl && !panelEl) {
        primaryWrapEl.classList.toggle("hidden", targetTab !== "primary");
      }
      if (summaryWrapEl) {
        summaryWrapEl.classList.toggle("hidden", targetTab !== "summary");
      }
      if (typeof onTabChange === "function") {
        try {
          onTabChange(targetTab);
        } catch {
          // 탭 전환 후크 예외로 UI 전환이 중단되지 않도록 보호
        }
      }

      if (targetTab === "summary" && !ctrl.summary && !ctrl.loading) {
        const segs = getSegments() || [];
        if (segs.length > 0 || hasFastCcSource()) {
          void ctrl.generate({ forceRefresh: false, quiet: false });
        } else {
          ctrl.render();
        }
      }
    },

    reset() {
      ctrl.requestSeq += 1;
      ctrl._stopElapsedTimer({ saveElapsed: false });
      ctrl.summary = null;
      ctrl.markdown = "";
      ctrl.loading = false;
      ctrl.error = "";
      ctrl.activeKeyword = "";
      ctrl.currentTimelineIdx = -1;
      ctrl.lastCompletedSignature = "";
      ctrl.fastPrefetched = false;
      ctrl.lastElapsedSec = null;
      ctrl.lastCached = false;
      ctrl._setBadge(hasFastCcSource() ? _smTr("sum.badgeCcAvail", "CC 가능") : "", { visible: hasFastCcSource() });
      if (typeof onSummaryChange === "function") {
        try {
          onSummaryChange(null);
        } catch {
          // 콜백 오류가 초기화 흐름을 막지 않도록 보호
        }
      }
      if (ctrl.activeTab !== "primary") {
        ctrl.switchTab("primary");
      }
      ctrl.render();
    },

    refreshEmptyState() {
      if (!ctrl.summary && !ctrl.loading) {
        if (hasFastCcSource()) {
          ctrl._setBadge(_smTr("sum.badgeCcAvail", "CC 가능"), { loading: false, visible: true });
        }
        ctrl.render();
      }
    },

    maybePrefetchFastSummary() {
      if (ctrl.fastPrefetched || ctrl.summary || ctrl.loading) return;
      if (!hasFastCcSource()) return;
      ctrl.fastPrefetched = true;
      void ctrl.generate({ forceRefresh: false, quiet: true });
    },

    onCompleted({ restoredFromSave = false } = {}) {
      const segs = getSegments() || [];
      if (!segs.length) return;
      const sig = ctrl._buildSegSignature(segs);
      if (ctrl.summary && sig === ctrl.lastCompletedSignature) return;
      if (
        ctrl.summary &&
        ctrl.summary.summary_source === "youtube_official_cc" &&
        ctrl.summary.generator_mode === "ai"
      ) {
        ctrl.lastCompletedSignature = sig;
        return;
      }
      ctrl.lastCompletedSignature = sig;
      void ctrl.generate({ forceRefresh: false, quiet: true, restoredFromSave });
    },

    async generate({ forceRefresh = false, quiet = false } = {}) {
      const segs = (getSegments() || []).filter(
        (s) => String(s?.translated_text || s?.source_text || "").trim()
      );
      const canUseCc = Boolean(hasFastCcSource());
      if (!segs.length && !canUseCc) {
        if (!quiet) {
          showToast(_smTr("mod.sumNoSubTitle", "요약할 자막 없음"), _smTr("mod.sumNoSubBody", "자막 또는 번역 문장이 생성된 뒤 다시 시도해 주세요."), true);
        }
        ctrl.render();
        return;
      }

      const seq = ++ctrl.requestSeq;
      ctrl.loading = true;
      ctrl.error = "";
      ctrl._startElapsedTimer();
      ctrl._setBadge(_smTr("sum.badgeGenerating", "생성 중"), { loading: true, visible: true });
      ctrl.render();

      const meta = getMeta ? getMeta() : {};
      const target = getRequestTarget ? getRequestTarget() : { url: "/api/summary/generate", includeSegments: true };
      const payload = {
        video_path: meta.mediaIdentity || "",
        media_title: meta.mediaTitle || "",
        media_identity: meta.mediaIdentity || "",
        duration_sec: Number(meta.durationSec || 0),
        source_lang: meta.sourceLang || "auto",
        target_lang: meta.targetLang || "ko",
        summary_lang_mode: meta.summaryLangMode || "fixed",
        summary_fixed_lang: meta.summaryFixedLang || "ko",
        translator_backend: meta.translatorBackend || "llm_local",
        translator_model: meta.translatorModel || null,
        llm_base_url: meta.llmBaseUrl || null,
        chapters: Array.isArray(meta.chapters) ? meta.chapters : [],
        allow_cc_fallback: true,
        interactive: !quiet,
        force_refresh: Boolean(forceRefresh),
        cache_only: false,
      };
      if ((target.includeSegments || forceRefresh) && segs.length) {
        payload.segments = segs.map((s, idx) => ({
          index: Number(s.index || idx + 1),
          start_sec: Number(s.start_sec || 0),
          end_sec: Number(s.end_sec || 0),
          source_text: String(s.source_text || ""),
          translated_text: String(s.translated_text || ""),
          speaker: String(s.speaker || ""),
          speaker_gender: String(s.speaker_gender || ""),
          voice_id: String(s.voice_id || ""),
          speech_onset_sec: s.speech_onset_sec ?? null,
        }));
      }

      try {
        const res = await fetch(target.url, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (seq !== ctrl.requestSeq) return;
        if (!res.ok) {
          throw new Error(data.detail || _smTr("sum.generateErrDefault", "요약 타임라인 생성에 실패했습니다."));
        }
        ctrl.summary = data.summary || null;
        ctrl.fallbackReason = data.fallback_reason || "";
        ctrl.lastCached = Boolean(data.cached);
        ctrl.markdown = data.markdown || buildClientSummaryMarkdown(ctrl.summary);
        ctrl.activeKeyword = "";
        ctrl.loading = false;
        ctrl._stopElapsedTimer({ saveElapsed: true });
        ctrl.error = "";
        const itemCount = Array.isArray(ctrl.summary?.timeline) ? ctrl.summary.timeline.length : 0;
        ctrl._setBadge(
          itemCount
            ? _smTr("sum.badgeSectionCount", "{count}구간", { count: itemCount })
            : _smTr("sum.badgeDone", "완료"),
          { loading: false, visible: true }
        );
        if (typeof onSummaryChange === "function") {
          try {
            onSummaryChange(ctrl.summary, data);
          } catch {
            // 챕터 동기화 콜백 예외 격리
          }
        }
        ctrl.render();
        if (forceRefresh && !quiet) {
          showToast(_smTr("mod.sumRefreshTitle", "요약 타임라인 갱신"), _smTr("mod.sumRefreshBody", "{count}개 타임라인 구간으로 체계화했습니다.", { count: itemCount }));
        }
      } catch (err) {
        if (seq !== ctrl.requestSeq) return;
        ctrl.loading = false;
        ctrl._stopElapsedTimer({ saveElapsed: false });
        ctrl.error = err?.message || _smTr("sum.generateErrDuring", "요약 타임라인 생성 중 오류가 발생했습니다.");
        ctrl._setBadge(_smTr("sum.badgeError", "오류"), { loading: false, visible: Boolean(ctrl.summary) });
        ctrl.render();
        if (!quiet) {
          showToast(_smTr("mod.sumFailTitle", "요약 생성 실패"), ctrl.error, true);
        }
      }
    },

    syncPlaybackTime(currentSec) {
      if (!ctrl.summary || !Array.isArray(ctrl.summary.timeline) || !ctrl.summary.timeline.length || !summaryWrapEl) {
        return;
      }
      const items = ctrl.summary.timeline;
      const t = Number(currentSec || 0);
      let activeIdx = -1;
      for (let i = 0; i < items.length; i += 1) {
        const st = Number(items[i].start_sec || 0);
        const en = i + 1 < items.length ? Number(items[i + 1].start_sec || 0) : Infinity;
        if (t + 0.35 >= st && t < en) {
          activeIdx = i;
          break;
        }
      }
      if (ctrl.currentTimelineIdx === activeIdx) return;
      ctrl.currentTimelineIdx = activeIdx;
      const cards = summaryWrapEl.querySelectorAll(".summary-timeline-item");
      cards.forEach((card, idx) => {
        card.classList.toggle("is-current", idx === activeIdx);
      });
    },

    async copyMarkdown() {
      const md = ctrl.markdown || buildClientSummaryMarkdown(ctrl.summary);
      if (!md) return;
      const ok = await copyTextToClipboard(md);
      if (ok) {
        showToast(_smTr("mod.sumCopyTitle", "요약 복사 완료"), _smTr("mod.sumCopyBody", "마크다운 형식 요약 타임라인을 클립보드에 복사했습니다."));
      } else {
        showToast(_smTr("mod.sumCopyFailTitle", "클립보드 복사 실패"), _smTr("mod.sumCopyFailBody", "브라우저 권한으로 인해 복사에 실패했습니다."), true);
      }
    },

    downloadMarkdown() {
      const md = ctrl.markdown || buildClientSummaryMarkdown(ctrl.summary);
      if (!md) return;
      const rawTitle = String(ctrl.summary?.title || "snapplayer_summary")
        .replace(/[<>:"/\\|?*]+/g, "_")
        .trim()
        .slice(0, 64);
      const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${rawTitle || "snapplayer_summary"}_${_smTr("sum.downloadSuffix", "요약타임라인")}.md`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },

    render() {
      if (!summaryWrapEl) return;
      ctrl._syncAiTheme();
      if (ctrl.loading && !ctrl.summary) {
        const curElapsed = ctrl.startedAtMs ? ctrl._formatElapsed(Date.now() - ctrl.startedAtMs) : ctrl._formatElapsed(0);
        const loadingTitle = escapeHtml(_smTr("sum.loadingTitle", "체계적 요약 타임라인 생성 중..."));
        const loadingClock = escapeHtml(_smTr("sum.elapsedClock", "⏱ 경과 {elapsed}", { elapsed: curElapsed }));
        const loadingDesc = escapeHtml(_smTr("sum.loadingDesc", "자막 흐름과 주제를 분석해 클릭 가능한 타임라인 목차와 핵심 인사이트를 구성하고 있습니다."));
        summaryWrapEl.innerHTML = `
          <div class="summary-loading-card">
            <div class="summary-spinner" aria-hidden="true"></div>
            <div class="summary-empty-title">${loadingTitle}</div>
            <div class="summary-elapsed-clock">${loadingClock}</div>
            <p class="summary-empty-desc">${loadingDesc}</p>
          </div>
        `;
        return;
      }

      if (!ctrl.summary) {
        const segs = getSegments() || [];
        const hasSegs = segs.length > 0;
        const fastCc = Boolean(hasFastCcSource());
        const metaInfo = getMeta ? getMeta() : {};
        const langSelectHtml = buildSummaryLangSelectHtml(metaInfo.outputTargetLang || "ko");
        const errHtml = ctrl.error
          ? `<p class="summary-empty-desc" style="color:var(--red-300);">${escapeHtml(ctrl.error)}</p>`
          : "";
        const emptyDesc =
          fastCc && !hasSegs
            ? _smTr("sum.emptyFastCcNoSegs", "유튜브 원문/자동 자막이 감지되었습니다. Whisper 번역 완료를 기다리지 않고 지금 바로 전체 타임라인을 요약할 수 있습니다.")
            : fastCc && hasSegs
            ? _smTr("sum.emptyFastCcWithSegs", "유튜브 원문/자동 자막으로 전체 타임라인을 즉시 요약할 수 있습니다 (현재 자막 {count}개 확보됨).", { count: segs.length })
            : hasSegs
            ? _smTr("sum.emptyWithSegs", "현재 {count}개 자막이 확보되었습니다. 완료 시 자동 생성되며, 지금 바로 요약을 만들 수도 있습니다.", { count: segs.length })
            : _smTr("sum.emptyDefault", "자막화 또는 번역이 완료되면 영상 전체 개요, 핵심 키워드, 클릭 시 영상이 이동되는 타임라인 목차가 생성됩니다.");
        const genBtnLabel = fastCc
          ? _smTr("sum.btnFastCcNow", "원문/자동 자막으로 즉시 요약")
          : _smTr("sum.btnGenerateNow", "지금 요약 타임라인 생성");
        summaryWrapEl.innerHTML = `
          <div class="summary-empty-card">
            <div class="summary-empty-title">${escapeHtml(_smTr("sum.defaultTitle", "요약 타임라인"))}</div>
            <p class="summary-empty-desc">${escapeHtml(emptyDesc)}</p>
            ${errHtml}
            <div class="summary-toolbar-actions" style="justify-content:center;margin-top:6px;">
              ${langSelectHtml}
              ${
                hasSegs || fastCc
                  ? `<button type="button" class="btn btn-primary btn-sm summary-generate-now-btn">${escapeHtml(genBtnLabel)}</button>`
                  : ""
              }
            </div>
          </div>
        `;
        summaryWrapEl.querySelector(".summary-lang-select")?.addEventListener("change", (ev) => {
          applySummaryToolbarSelectChange(ev.target?.value);
          if (hasSegs || fastCc) {
            void ctrl.generate({ forceRefresh: false, quiet: false });
          } else {
            ctrl.render();
          }
        });
        summaryWrapEl.querySelector(".summary-generate-now-btn")?.addEventListener("click", () => {
          void ctrl.generate({ forceRefresh: false, quiet: false });
        });
        return;
      }

      const s = ctrl.summary;
      const isCompact = ctrl.viewMode !== "detailed";
      const isAi = s.generator_mode === "ai";
      const isFastCc = ["youtube_official_cc", "youtube_auto_cc", "local_subtitles"].includes(s.summary_source || "");
      const sourceBadgeText = s.summary_source_label ? `${s.summary_source_label}` : "";
      const timeline = Array.isArray(s.timeline) ? s.timeline : [];
      const keywords = Array.isArray(s.keywords) ? s.keywords : [];
      const takeaways = Array.isArray(s.takeaways) ? s.takeaways : [];
      const kwFilter = (ctrl.activeKeyword || "").trim().toLowerCase();

      const kwChipTitle = escapeHtml(_smTr("sum.kwHighlightTitle", "클릭해 관련 타임라인 강조"));
      const kwHtml = !isCompact && keywords.length
        ? `<div class="summary-keyword-row">${keywords
            .map((kw) => {
              const active = kwFilter && kw.toLowerCase() === kwFilter;
              return `<button type="button" class="summary-keyword-chip${active ? " is-active" : ""}" data-kw="${escapeHtml(kw)}" title="${kwChipTitle}">#${escapeHtml(kw)}</button>`;
            })
            .join("")}</div>`
        : "";

      const timelineHtml = timeline
        .map((item, idx) => {
          const st = Number(item.start_sec || 0);
          const en = Number(item.end_sec || 0);
          const tsLabel = formatClock(st);
          const rangeLabel = !isCompact && en > st + 1 ? `~ ${formatClock(en)}` : "";
          const pts = !isCompact && Array.isArray(item.key_points) ? item.key_points : [];
          const ptsHtml = pts.length
            ? `<ul class="summary-key-points">${pts.map((p) => `<li>${formatSummaryRichText(p)}</li>`).join("")}</ul>`
            : "";
          const haystack = `${item.title || ""} ${item.summary || ""} ${(item.key_points || []).join(" ")}`.toLowerCase();
          const kwMatched = kwFilter ? haystack.includes(kwFilter) : false;
          const kwClass = kwFilter ? (kwMatched ? " is-keyword-match" : " is-keyword-dimmed") : "";
          const curClass = idx === ctrl.currentTimelineIdx ? " is-current" : "";
          const itemTitleText = item.title || _smTr("sum.sectionNumbered", "구간 {num}", { num: idx + 1 });
          const jumpBtnTitle = escapeHtml(_smTr("sum.jumpTsTitle", "클릭하면 {ts} 위치로 이동해 재생됩니다", { ts: tsLabel }));
          const scriptBtnTitle = escapeHtml(_smTr("sum.jumpScriptTitle", "자막 피드에서 이 시점 대사 보기"));
          if (isCompact) {
            return `
              <article class="summary-timeline-item is-compact${curClass}${kwClass}" data-start-sec="${st}" data-timeline-idx="${idx}">
                <div class="summary-compact-head">
                  <button type="button" class="summary-ts-btn is-compact" data-jump-sec="${st}" title="${jumpBtnTitle}">
                    <span>▶ ${escapeHtml(tsLabel)}</span>
                  </button>
                  <div class="summary-item-title is-compact">${escapeHtml(itemTitleText)}</div>
                  ${
                    onJumpToTranscript
                      ? `<button type="button" class="summary-script-jump-btn is-compact-hover" data-script-sec="${st}" title="${scriptBtnTitle}">${escapeHtml(_smTr("sum.scriptBtnCompact", "대본"))}</button>`
                      : ""
                  }
                </div>
                ${item.summary ? `<p class="summary-item-desc is-compact">${formatSummaryRichText(item.summary)}</p>` : ""}
              </article>
            `;
          }
          return `
            <article class="summary-timeline-item${curClass}${kwClass}" data-start-sec="${st}" data-timeline-idx="${idx}">
              <div class="summary-item-head">
                <div class="summary-item-head-left">
                  <span class="summary-index-pill">${String(item.index || idx + 1).padStart(2, "0")}</span>
                  <button type="button" class="summary-ts-btn" data-jump-sec="${st}" title="${jumpBtnTitle}">
                    <span>▶ ${escapeHtml(tsLabel)}</span>
                  </button>
                  ${rangeLabel ? `<span class="summary-range-hint">${escapeHtml(rangeLabel)}</span>` : ""}
                </div>
                ${
                  onJumpToTranscript
                    ? `<button type="button" class="summary-script-jump-btn" data-script-sec="${st}" title="${scriptBtnTitle}">${escapeHtml(_smTr("sum.scriptBtnFull", "대본 보기"))}</button>`
                    : ""
                }
              </div>
              <div class="summary-item-title">${escapeHtml(itemTitleText)}</div>
              ${item.summary ? `<p class="summary-item-desc">${formatSummaryRichText(item.summary)}</p>` : ""}
              ${ptsHtml}
            </article>
          `;
        })
        .join("");

      const takeawaysHtml = !isCompact && takeaways.length
        ? `
          <div class="summary-takeaways-card">
            <div class="summary-takeaways-title">${escapeHtml(_smTr("sum.takeawaysTitle", "핵심 결론 · 인사이트"))}</div>
            <ul class="summary-takeaways-list">
              ${takeaways.map((tk) => `<li>${formatSummaryRichText(tk)}</li>`).join("")}
            </ul>
          </div>
        `
        : "";

      const metaInfo = getMeta ? getMeta() : {};
      const langSelectHtml = buildSummaryLangSelectHtml(metaInfo.outputTargetLang || "ko");
      const elapsedBadge = ctrl.lastCached
        ? _smTr("sum.elapsedCached", " · 캐시 즉시")
        : ctrl.lastElapsedSec !== null
        ? _smTr("sum.elapsedSecDot", " · {sec}초", { sec: ctrl.lastElapsedSec.toFixed(1) })
        : "";
      const modeTitleTip = !isAi && ctrl.fallbackReason
        ? ctrl.fallbackReason
        : [sourceBadgeText, s.model_name ? String(s.model_name).split("/").pop() : ""].filter(Boolean).join(" · ");
      const countLineText = isCompact
        ? _smTr("sum.sectionCountShort", "{sections}구간", { sections: timeline.length })
        : _smTr("sum.sectionCountFull", "{sections}구간 · {sents}문장", {
            sections: timeline.length,
            sents: Number(s.segment_count || 0),
          });
      summaryWrapEl.innerHTML = `
        <div class="summary-toolbar">
          <div class="summary-toolbar-meta">
            <span class="summary-mode-pill${isAi ? "" : " is-extractive"}"${
              modeTitleTip ? ` title="${escapeHtml(modeTitleTip)}"` : ""
            }>${escapeHtml(isAi ? _smTr("sum.modeAi", "AI 요약") : _smTr("sum.modeStruct", "구조 요약"))}</span>
            <span>${escapeHtml(countLineText)}${escapeHtml(elapsedBadge)}</span>
          </div>
          <div class="summary-toolbar-actions">
            <div class="summary-density-toggle" role="group" aria-label="${escapeHtml(_smTr("sum.densityAria", "요약 보기 밀도"))}">
              <button type="button" class="summary-density-btn${isCompact ? " is-active" : ""}" data-density="compact" title="${escapeHtml(_smTr("sum.densityCompactTitle", "한눈에 보는 1~2줄 간략 목차"))}">${escapeHtml(_smTr("sum.densityCompact", "간략"))}</button>
              <button type="button" class="summary-density-btn${!isCompact ? " is-active" : ""}" data-density="detailed" title="${escapeHtml(_smTr("sum.densityDetailedTitle", "세부 불릿·핵심 결론 포함 상세 보기"))}">${escapeHtml(_smTr("sum.densityDetailed", "상세"))}</button>
            </div>
            ${langSelectHtml}
            <button type="button" class="btn btn-secondary btn-xs summary-refresh-btn" ${ctrl.loading ? "disabled" : ""} title="${escapeHtml(_smTr("sum.refreshTitle", "현재 자막 기준으로 요약 타임라인 다시 생성"))}">${escapeHtml(ctrl.loading ? _smTr("sum.refreshGenerating", "생성 중...") : _smTr("sum.refreshBtn", "↻ 재생성"))}</button>
            <button type="button" class="btn btn-secondary btn-xs summary-copy-btn" title="${escapeHtml(_smTr("sum.copyTitle", "마크다운 형식으로 클립보드 복사"))}">${escapeHtml(_smTr("savedModal.copyBtn", "복사"))}</button>
            <button type="button" class="btn btn-secondary btn-xs summary-download-btn" title="${escapeHtml(_smTr("sum.downloadTitle", ".md 파일로 저장"))}">⬇ .md</button>
          </div>
        </div>

        <section class="summary-overview-card${isCompact ? " is-compact" : ""}">
          <div class="summary-overview-badges">
            <span class="summary-cat-badge">${escapeHtml(s.category || _smTr("sum.catDefault", "영상 요약"))}</span>
            ${!isCompact && sourceBadgeText ? `<span class="summary-source-pill${isFastCc ? " is-fast-cc" : ""}">${escapeHtml(sourceBadgeText)}</span>` : ""}
            <span class="summary-stat-badge">${escapeHtml(_smTr("sum.totalDur", "전체 {dur}", { dur: formatClock(s.duration_sec || 0) }))}</span>
            ${!isCompact && s.model_name && isAi ? `<span class="summary-stat-badge">${escapeHtml(String(s.model_name).split("/").pop())}</span>` : ""}
          </div>
          <h3 class="summary-main-title${isCompact ? " is-compact" : ""}">${escapeHtml(s.title || _smTr("sum.defaultTitle", "영상 요약 타임라인"))}</h3>
          <p class="summary-overview-text${isCompact ? " is-compact" : ""}" title="${escapeHtml(String(s.overview || "").replace(/\*\*/g, ""))}">${formatSummaryRichText(s.overview || "")}</p>
          ${kwHtml}
        </section>

        ${
          isCompact && !kwFilter
            ? ""
            : `<div class="summary-section-heading">
                 <span>${escapeHtml(_smTr("sum.timelineHeading", "⏱️ 타임라인별 주요 내용 (시간 클릭 시 즉시 이동)"))}</span>
                 ${kwFilter ? `<button type="button" class="summary-script-jump-btn summary-kw-clear-btn">${escapeHtml(_smTr("sum.kwClearBtn", "필터 해제 ({kw})", { kw: ctrl.activeKeyword }))}</button>` : ""}
               </div>`
        }

        <div class="summary-timeline-list${isCompact ? " is-compact" : ""}">
          ${timelineHtml}
        </div>

        ${takeawaysHtml}
      `;

      summaryWrapEl.querySelectorAll(".summary-density-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          ctrl.setViewMode(btn.dataset.density === "detailed" ? "detailed" : "compact");
        });
      });

      summaryWrapEl.querySelector(".summary-lang-select")?.addEventListener("change", (ev) => {
        applySummaryToolbarSelectChange(ev.target?.value);
        void ctrl.generate({ forceRefresh: false, quiet: false });
      });
      summaryWrapEl.querySelector(".summary-refresh-btn")?.addEventListener("click", () => {
        void ctrl.generate({ forceRefresh: true, quiet: false });
      });
      summaryWrapEl.querySelector(".summary-copy-btn")?.addEventListener("click", () => {
        void ctrl.copyMarkdown();
      });
      summaryWrapEl.querySelector(".summary-download-btn")?.addEventListener("click", () => {
        ctrl.downloadMarkdown();
      });
      summaryWrapEl.querySelector(".summary-kw-clear-btn")?.addEventListener("click", () => {
        ctrl.activeKeyword = "";
        ctrl.render();
      });
      summaryWrapEl.querySelectorAll(".summary-keyword-chip").forEach((chip) => {
        chip.addEventListener("click", () => {
          const kw = chip.dataset.kw || "";
          ctrl.activeKeyword = ctrl.activeKeyword.toLowerCase() === kw.toLowerCase() ? "" : kw;
          if (onKeywordFilter && ctrl.activeKeyword) {
            onKeywordFilter(ctrl.activeKeyword);
          }
          ctrl.render();
        });
      });
      summaryWrapEl.querySelectorAll(".summary-ts-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const sec = Number(btn.dataset.jumpSec || 0);
          onJumpToTime(sec);
        });
      });
      summaryWrapEl.querySelectorAll(".summary-script-jump-btn[data-script-sec]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const sec = Number(btn.dataset.scriptSec || 0);
          ctrl.switchTab("primary");
          if (onJumpToTranscript) onJumpToTranscript(sec);
        });
      });
    },
  };

  primaryTabBtnEl?.addEventListener("click", () => ctrl.switchTab("primary"));
  summaryTabBtnEl?.addEventListener("click", () => ctrl.switchTab("summary"));
  return ctrl;
}
