// 시스템 캐시/디스크 용량 관리 · 저장된 영상 작업 관리 모달 모듈

function _scTr(key, koFallback, vars = null) {
  if (typeof window !== "undefined" && window.SnapI18n?.tr) {
    return window.SnapI18n.tr(key, koFallback, vars);
  }
  let text = String(koFallback ?? key);
  if (vars && typeof vars === "object") {
    for (const [k, v] of Object.entries(vars)) text = text.replaceAll(`{${k}}`, String(v ?? ""));
  }
  return text;
}

function renderSystemCacheStats(stats) {
  const summaryEl = el("cacheStatsSummary");
  if (!summaryEl || !stats) return;
  const st = stats.session_state || {};
  const tr = stats.translation_cache || {};
  const ch = stats.chapter_cache || {};
  const yt = stats.youtube_cache || {};
  const totalBufBytes = Number(stats.total_buffer_bytes || 0);
  const stCount = Number(st.count || 0);
  const stCompleted = Number(st.completed_count || 0);
  const stBytes = Number(st.compressed_bytes || st.db_bytes || 0);
  const trCount = Number(tr.count || 0);
  const chCount = Number(ch.count || 0);
  const chBytes = Number(ch.compressed_bytes || ch.db_bytes || 0);
  const chPart = chCount > 0 ? _scTr("mod.cacheChaptersPart", " · 챕터 {count}건({size})", { count: chCount, size: formatCompactBytes(chBytes) }) : "";
  summaryEl.textContent =
    _scTr("mod.cacheSavedJobsSummary", "저장된 작업 {count}건(완료 {done}건 · {size})", {
      count: stCount,
      done: stCompleted,
      size: formatCompactBytes(stBytes),
    }) +
    _scTr("mod.cacheTransAndBuf", "{chPart} · 번역 캐시 {trCount}건 · 버퍼·임시 {bufSize}", {
      chPart,
      trCount,
      bufSize: formatCompactBytes(totalBufBytes),
    });

  const previewBytes = Number(stats.preview_cache?.bytes || 0);
  const ytBytes = Number(yt.disk_bytes || 0);
  const tempBytes = Number(stats.temp_files?.bytes || 0);
  const breakdownText = _scTr(
    "mod.cacheBreakdownLine",
    "프리뷰 변환 {preview} · 유튜브 {yt} · 임시 {temp}",
    {
      preview: formatCompactBytes(previewBytes),
      yt: formatCompactBytes(ytBytes),
      temp: formatCompactBytes(tempBytes),
    }
  );
  const breakdownSub = el("cacheBreakdownSub");
  if (breakdownSub) {
    breakdownSub.textContent = _scTr("mod.cacheBreakdownSub", "세부 점유: {text}", { text: breakdownText });
  }
  const btnCountEl = el("savedVideosBtnCount");
  if (btnCountEl) {
    btnCountEl.textContent = stCount > 0 ? _scTr("mod.cacheCountParen", "({count}건)", { count: stCount }) : "";
  }
  const modalBreakdownPill = el("savedStorageBreakdownPill");
  if (modalBreakdownPill) {
    modalBreakdownPill.textContent = _scTr("mod.cacheModalBreakdown", "{text} · 번역 캐시 {trCount}건", {
      text: breakdownText,
      trCount,
    });
  }
  const limitMb = Number(yt.limit_mb ?? 1024);
  const limitBytes = Number(yt.limit_bytes ?? limitMb * 1024 * 1024);
  const usagePct = Number(yt.usage_percent || 0);
  const quotaTextEl = el("youtubeCacheQuotaText");
  if (quotaTextEl) {
    quotaTextEl.textContent =
      limitBytes > 0
        ? `${formatCompactBytes(ytBytes)} / ${formatCompactBytes(limitBytes)} (${usagePct}%)`
        : `${formatCompactBytes(ytBytes)} / ${_scTr("mod.cacheUnlimited", "무제한")}`;
  }
  const quotaBarEl = el("youtubeCacheQuotaBar");
  if (quotaBarEl) {
    quotaBarEl.style.width = limitBytes > 0 ? `${Math.min(100, Math.max(0, usagePct))}%` : "0%";
    quotaBarEl.classList.toggle("is-high", limitBytes > 0 && usagePct >= 85);
  }
  const limitInput = el("youtubeCacheLimitGb");
  if (limitInput && document.activeElement !== limitInput) {
    const gbVal = limitMb <= 0 ? 0 : Math.round((limitMb / 1024) * 10) / 10;
    limitInput.value = String(gbVal);
  }
}

async function applyYoutubeCacheLimit() {
  const limitInput = el("youtubeCacheLimitGb");
  const applyBtn = el("applyYoutubeCacheLimitBtn");
  if (!limitInput) return;

  const rawGb = Number(limitInput.value);
  if (!Number.isFinite(rawGb) || rawGb < 0 || rawGb > 100) {
    showToast(_scTr("mod.cacheInvalidTitle", "잘못된 입력"), _scTr("mod.cacheInvalidBody", "유튜브 캐시 상한은 0(무제한) 또는 0.25 ~ 100 GB 사이로 입력해 주세요."), true);
    return;
  }
  if (rawGb > 0 && rawGb < 0.25) {
    showToast(_scTr("mod.cacheMinTitle", "최소 용량 안내"), _scTr("mod.cacheMinBody", "유튜브 캐시 상한은 최소 0.25 GB(256 MB) 이상이거나 0(무제한)이어야 합니다."), true);
    return;
  }

  const limitMb = rawGb === 0 ? 0 : Math.round(rawGb * 1024);
  if (applyBtn) applyBtn.disabled = true;
  try {
    const res = await fetch("/api/system/cache/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ youtube_cache_max_mb: limitMb }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || _scTr("mod.cacheLimitSaveErr", "캐시 상한 저장 실패"));

    if (data.stats) renderSystemCacheStats(data.stats);
    const label = limitMb === 0 ? _scTr("mod.cacheUnlimited", "무제한") : `${(limitMb / 1024).toFixed(1).replace(/\.0$/, "")} GB`;
    const freedNote =
      data.pruned_files > 0
        ? _scTr("mod.cacheFreedNote", " · 초과 캐시 {count}개({size}) 자동 정리됨", { count: data.pruned_files, size: formatCompactBytes(data.freed_bytes || 0) })
        : "";
    showToast(_scTr("mod.cacheAppliedTitle", "캐시 상한 적용"), _scTr("mod.cacheAppliedBody", "유튜브 캐시 상한을 {label}로 저장했습니다{freed}.", { label, freed: freedNote }));
  } catch (err) {
    showToast(_scTr("mod.cacheFailTitle", "적용 실패"), err.message || _scTr("mod.cacheFailBody", "설정 저장 중 오류가 발생했습니다."), true);
  } finally {
    if (applyBtn) applyBtn.disabled = false;
  }
}

async function refreshYoutubeAuthConfig() {
  const badge = el("ytAuthStatusBadge");
  try {
    const res = await fetch("/api/system/youtube-auth");
    if (!res.ok) return;
    const data = await res.json();
    if (el("ytCookieMode") && data.mode) el("ytCookieMode").value = data.mode;
    if (el("ytCookieBrowser") && data.browser) el("ytCookieBrowser").value = data.browser;
    if (badge) {
      badge.textContent = data.has_cookies_file
        ? _scTr("mod.ytAuthBadgeCookies", "cookies.txt 등록됨 ({size})", { size: formatCompactBytes(data.cookies_file_bytes || 0) })
        : data.mode === "browser"
        ? _scTr("mod.ytAuthBadgeBrowser", "{browser} 브라우저 연동", { browser: data.browser || "firefox" })
        : data.mode === "none"
        ? _scTr("mod.ytAuthBadgeNone", "쿠키 미사용")
        : _scTr("mod.ytAuthBadgeAuto", "자동 감지 (cookies.txt 미등록)");
    }
    if (el("ytCookiesPathHint") && data.cookies_path) {
      el("ytCookiesPathHint").textContent = _scTr(
        "mod.ytAuthPathHint",
        "저장 위치: {path} · Chrome/Edge 사용자는 확장(Get cookies.txt LOCALLY)으로 내보낸 cookies.txt 등록 시 브라우저 종료 없이 19금 영상 재생 가능",
        { path: data.cookies_path }
      );
    }
  } catch {
    // 무시
  }
}

async function saveYoutubeAuthConfig({ cookiesContent = null, clearCookiesFile = false } = {}) {
  const mode = el("ytCookieMode")?.value || "auto";
  const browser = el("ytCookieBrowser")?.value || "firefox";
  const pasted = cookiesContent !== null ? cookiesContent : (el("ytCookiesPaste")?.value || "").trim();
  const saveBtn = el("ytCookiesSaveBtn");
  if (saveBtn) saveBtn.disabled = true;
  try {
    const res = await fetch("/api/system/youtube-auth", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        mode,
        browser,
        cookies_content: pasted || null,
        clear_cookies_file: Boolean(clearCookiesFile),
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || _scTr("mod.ytAuthSaveErr", "유튜브 인증 설정 저장 실패"));
    if (el("ytCookiesPaste") && (pasted || clearCookiesFile)) {
      el("ytCookiesPaste").value = "";
    }
    await refreshYoutubeAuthConfig();
    showToast(
      clearCookiesFile ? _scTr("mod.ytCookieDelTitle", "유튜브 쿠키 삭제됨") : _scTr("mod.ytAuthSavedTitle", "유튜브 인증 설정 저장됨"),
      data.has_cookies_file
        ? _scTr("mod.ytAuthCookieLoaded", "등록된 cookies.txt로 19금·로그인 영상을 로드합니다.")
        : _scTr("mod.ytAuthMode", "방식: {mode} ({browser})", { mode: data.mode, browser: data.browser })
    );
  } catch (err) {
    showToast(_scTr("mod.ytAuthErrTitle", "유튜브 인증 설정 오류"), err.message || _scTr("mod.cacheFailBody", "저장 중 오류가 발생했습니다."), true);
  } finally {
    if (saveBtn) saveBtn.disabled = false;
  }
}

async function refreshSystemCacheStats() {
  const summaryEl = el("cacheStatsSummary");
  if (!summaryEl) return;
  refreshYoutubeAuthConfig();
  try {
    const res = await fetch("/api/system/cache");
    if (!res.ok) return;
    const data = await res.json();
    renderSystemCacheStats(data);
  } catch {
    // 네트워크 일시 오류 시 기존 텍스트 유지
  }
}

async function runSystemCacheClear(scope) {
  const dialogSpec = {
    state: {
      title: _scTr("mod.cacheResetStateTitle", "저장된 작업 상태 초기화"),
      confirmText: _scTr("mod.cacheResetStateBtn", "작업 상태 비우기"),
      tone: "danger",
      message: _scTr(
        "mod.cacheResetStateMsg",
        "저장된 모든 영상의 자막·진행 구간·이어보기 상태를 초기화합니다.\n현재 실행 중인 실시간 세션이 있다면 중단되며, 이후 영상을 열면 처음부터 새로 분석합니다."
      ),
    },
    buffer: {
      title: _scTr("mod.cacheResetBufTitle", "버퍼 · 번역 캐시 비우기"),
      confirmText: _scTr("mod.cacheResetBufBtn", "버퍼 비우기"),
      tone: "primary",
      message: _scTr(
        "mod.cacheResetBufMsg",
        "선행 스트림 메모리 버퍼, 번역 캐시, 유튜브/미리보기 임시 캐시 파일을 비웁니다.\n(저장된 자막 작업 상태는 유지되며, 새 번역·스트리밍 로직 확인에 유용합니다)"
      ),
    },
    all: {
      title: _scTr("mod.cacheResetAllTitle", "작업 상태 · 버퍼 전체 초기화"),
      confirmText: _scTr("mod.cacheResetAllBtn", "전체 초기화"),
      tone: "danger",
      message: _scTr(
        "mod.cacheResetAllMsg",
        "저장된 작업 상태, 번역 캐시, 스트림·유튜브·미리보기 버퍼를 모두 초기화합니다.\n현재 실행 중인 실시간 세션도 중단되어 완전히 깨끗한 상태로 전환됩니다."
      ),
    },
  }[scope];
  if (!dialogSpec) return;

  const confirmed = await showAppConfirm(dialogSpec.message, {
    title: dialogSpec.title,
    confirmText: dialogSpec.confirmText,
    tone: dialogSpec.tone,
  });
  if (!confirmed) return;

  const btnIds = ["clearSavedStatesBtn", "clearBuffersBtn", "clearAllCacheBtn", "refreshCacheStatsBtn"];
  btnIds.forEach((id) => {
    const b = el(id);
    if (b) b.disabled = true;
  });

  try {
    const res = await fetch("/api/system/cache/clear", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scope, include_downloaded_media: true }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || _scTr("mod.cacheClearReqErr", "초기화 요청 실패"));

    if (data.stats) {
      renderSystemCacheStats(data.stats);
    } else {
      await refreshSystemCacheStats();
    }

    if (scope === "state" || scope === "all") {
      await stopLiveSession(false);
      state.liveIntervals = [];
      rebuildLiveTranscript([]);
      renderBufferMap();
      setLiveStatusBadge("idle");
      if (el("liveStatusMessage")) {
        el("liveStatusMessage").textContent = _scTr(
          "mod.cacheResetStatusMsg",
          "작업 상태가 초기화되었습니다. 영상을 열거나 URL을 붙여넣으면 새 분석이 바로 시작됩니다."
        );
      }
      forgetRecentVideos();
      renderRecentVideosMenu();
    }

    const parts = [];
    if (data.cleared_states > 0 || scope === "state" || scope === "all") {
      parts.push(_scTr("mod.cachePartState", "작업 상태 {count}건", { count: data.cleared_states || 0 }));
    }
    if (data.cleared_translation_entries > 0 || scope === "buffer" || scope === "all") {
      parts.push(_scTr("mod.cachePartTrans", "번역 캐시 {count}건", { count: data.cleared_translation_entries || 0 }));
    }
    if (scope === "buffer" || scope === "all") {
      const freed = Number(data.cleared_proxy_bytes || 0) + Number(data.freed_disk_bytes || 0);
      parts.push(_scTr("mod.cachePartBuf", "버퍼 {size}", { size: formatCompactBytes(freed) }));
    }
    showToast(_scTr("mod.cacheDoneTitle", "초기화 완료"), _scTr("mod.cacheDoneBody", "{parts} 정리되었습니다.", { parts: parts.join(" · ") }));
  } catch (err) {
    showToast(_scTr("mod.cacheResetFailTitle", "초기화 실패"), err.message || _scTr("toast.chapterDelFailBody", "처리 중 오류가 발생했습니다."), true);
  } finally {
    btnIds.forEach((id) => {
      const b = el(id);
      if (b) b.disabled = false;
    });
  }
}

el("refreshCacheStatsBtn")?.addEventListener("click", refreshSystemCacheStats);
el("applyYoutubeCacheLimitBtn")?.addEventListener("click", applyYoutubeCacheLimit);
el("youtubeCacheLimitGb")?.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    applyYoutubeCacheLimit();
  }
});
el("clearSavedStatesBtn")?.addEventListener("click", () => runSystemCacheClear("state"));
el("clearBuffersBtn")?.addEventListener("click", () => runSystemCacheClear("buffer"));
el("clearAllCacheBtn")?.addEventListener("click", () => runSystemCacheClear("all"));
el("ytCookiesPickBtn")?.addEventListener("click", () => el("ytCookiesFileInput")?.click());
el("ytCookiesFileInput")?.addEventListener("change", async (e) => {
  const file = e.target?.files?.[0];
  if (!file) return;
  try {
    const text = await file.text();
    if (el("ytCookieMode") && el("ytCookieMode").value === "none") {
      el("ytCookieMode").value = "auto";
    }
    await saveYoutubeAuthConfig({ cookiesContent: text });
  } finally {
    e.target.value = "";
  }
});
el("ytCookiesSaveBtn")?.addEventListener("click", () => saveYoutubeAuthConfig());
el("ytCookiesClearBtn")?.addEventListener("click", () => saveYoutubeAuthConfig({ clearCookiesFile: true }));

// ============================================================================
// 저장된 영상 · 자막 작업 개별 관리 모달 (#savedVideosModal)
// ============================================================================

const savedVideosCtrl = {
  items: [],
  filter: "all",
  selectedPaths: new Set(),
};

function _formatIsoShort(isoStr) {
  const raw = String(isoStr || "").trim();
  if (!raw) return "";
  const dt = new Date(raw);
  if (Number.isNaN(dt.getTime())) return raw.slice(0, 16).replace("T", " ");
  const pad = (n) => String(n).padStart(2, "0");
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
}

function _displayVideoTitle(item) {
  if (item.title && String(item.title).trim()) return String(item.title).trim();
  const raw = String(item.video_path || "").trim();
  if (!raw) return _scTr("mod.savedUntitled", "제목 없는 영상");
  if (item.is_youtube) return raw;
  const normalized = raw.replace(/\\/g, "/");
  return normalized.split("/").pop() || raw;
}

function _getFilteredSavedVideos() {
  const q = String(el("savedVideosSearchInput")?.value || "").trim().toLowerCase();
  return (savedVideosCtrl.items || []).filter((item) => {
    if (savedVideosCtrl.filter === "youtube" && !item.is_youtube) return false;
    if (savedVideosCtrl.filter === "local" && item.is_youtube) return false;
    if (savedVideosCtrl.filter === "incomplete" && item.is_completed) return false;
    if (!q) return true;
    const title = _displayVideoTitle(item).toLowerCase();
    const path = String(item.video_path || "").toLowerCase();
    return title.includes(q) || path.includes(q);
  });
}

function _syncSavedSelectionUI(visibleItems) {
  const list = visibleItems || _getFilteredSavedVideos();
  const selSet = savedVideosCtrl.selectedPaths;
  const visibleSelectedCount = list.filter((it) => selSet.has(it.video_path)).length;
  const totalSelectedCount = selSet.size;
  const delBtn = el("savedVideosDeleteSelectedBtn");
  if (delBtn) {
    delBtn.disabled = totalSelectedCount === 0;
    delBtn.textContent = _scTr("savedModal.deleteSelectedBtn", "🗑 선택 삭제 ({count})", { count: totalSelectedCount });
  }
  const selectAllChk = el("savedVideosSelectAllChk");
  if (selectAllChk) {
    selectAllChk.checked = list.length > 0 && visibleSelectedCount === list.length;
    selectAllChk.indeterminate = visibleSelectedCount > 0 && visibleSelectedCount < list.length;
  }
}

function renderSavedVideosList() {
  const listEl = el("savedVideosList");
  if (!listEl) return;
  const visible = _getFilteredSavedVideos();
  const allItems = savedVideosCtrl.items || [];
  const incompleteCount = allItems.filter((it) => !it.is_completed).length;
  const incompleteFilterBtn = document.querySelector('#savedVideosModal [data-saved-filter="incomplete"]');
  if (incompleteFilterBtn) {
    incompleteFilterBtn.textContent =
      incompleteCount > 0
        ? _scTr("savedModal.filterIncompleteCount", "미완료 ({count})", { count: incompleteCount })
        : _scTr("savedModal.filterIncomplete", "미완료");
  }
  const summaryLine = el("savedVideosSummaryLine");
  if (summaryLine) {
    const totalStates = allItems.reduce((acc, it) => acc + Number(it.state_count || 1), 0);
    const totalBytes = allItems.reduce((acc, it) => acc + Number(it.total_compressed_bytes || 0), 0);
    const incNote =
      incompleteCount > 0
        ? _scTr("savedModal.summaryIncNote", " (미완료 {count}개)", { count: incompleteCount })
        : _scTr("savedModal.summaryAllDone", " (모두 완료)");
    summaryLine.textContent = _scTr(
      "savedModal.summaryLine",
      "영상 {count}개{incNote} · 저장 작업 {states}건 ({size})",
      {
        count: allItems.length,
        incNote,
        states: totalStates,
        size: formatCompactBytes(totalBytes),
      }
    );
  }

  _syncSavedSelectionUI(visible);
  listEl.replaceChildren();

  if (!visible.length) {
    const empty = document.createElement("div");
    empty.className = "saved-video-empty";
    empty.textContent = allItems.length
      ? _scTr("savedModal.emptyFiltered", "검색 또는 필터 조건에 일치하는 영상이 없습니다.")
      : _scTr("savedModal.emptyAll", "저장된 영상 작업 기록이 없습니다.");
    listEl.appendChild(empty);
    return;
  }

  const currentPath = (el("playerVideoPath")?.value || state.liveVideoPath || "").trim().toLowerCase();

  visible.forEach((item) => {
    const isSelected = savedVideosCtrl.selectedPaths.has(item.video_path);
    const row = document.createElement("div");
    row.className = `saved-video-row${isSelected ? " is-selected" : ""}`;

    const chk = document.createElement("input");
    chk.type = "checkbox";
    chk.className = "saved-video-chk";
    chk.checked = isSelected;
    chk.setAttribute("aria-label", _scTr("savedModal.itemSelectAria", "{title} 선택", { title: _displayVideoTitle(item) }));
    chk.addEventListener("change", () => {
      if (chk.checked) savedVideosCtrl.selectedPaths.add(item.video_path);
      else savedVideosCtrl.selectedPaths.delete(item.video_path);
      row.classList.toggle("is-selected", chk.checked);
      _syncSavedSelectionUI(visible);
    });

    const info = document.createElement("div");
    info.className = "saved-video-info";

    const titleRow = document.createElement("div");
    titleRow.className = "saved-video-title-row";

    const kindBadge = document.createElement("span");
    kindBadge.className = `recent-badge ${item.is_youtube ? "is-youtube" : ""}`;
    kindBadge.textContent = item.is_youtube ? "YouTube" : _scTr("savedModal.filterLocal", "로컬");
    titleRow.appendChild(kindBadge);

    const covPct = Math.round(Number(item.covered_pct ?? item.progress_pct ?? 0));
    const statusBadge = document.createElement("span");
    if (item.is_active_processing) {
      statusBadge.className = "saved-mini-pill";
      statusBadge.style.borderColor = "rgb(var(--accent-400-rgb) / 0.5)";
      statusBadge.style.color = "var(--accent-300)";
      statusBadge.textContent = _scTr("savedModal.statusProcessing", "처리 중 · 자막 {pct}%", { pct: covPct });
      statusBadge.title = _scTr("savedModal.statusProcessingTitle", "현재 실시간 자막화·번역을 진행 중입니다.");
    } else if (item.is_completed) {
      statusBadge.className = "saved-mini-pill ok";
      statusBadge.textContent = _scTr("savedModal.statusDone", "완료");
    } else {
      statusBadge.className = "saved-mini-pill warn";
      statusBadge.textContent = _scTr("savedModal.statusIncomplete", "미완료 · 자막 {pct}%", { pct: covPct });
      statusBadge.title = _scTr("savedModal.statusIncompleteTitle", "전체 영상 자막이 아직 완료되지 않았습니다. '이어서 처리'를 누르면 남은 구간부터 이어서 작업합니다.");
    }
    titleRow.appendChild(statusBadge);

    if (Number(item.state_count || 1) > 1) {
      const verBadge = document.createElement("span");
      verBadge.className = "saved-mini-pill";
      verBadge.textContent = _scTr("savedModal.verBadge", "{count}버전", { count: item.state_count });
      verBadge.title = _scTr("savedModal.verBadgeTitle", "다른 번역 모델·옵션으로 저장된 작업 기록 개수");
      titleRow.appendChild(verBadge);
    }

    if (!item.is_completed && item.has_completed_version) {
      const compVerBadge = document.createElement("span");
      compVerBadge.className = "saved-mini-pill ok";
      compVerBadge.textContent = _scTr("savedModal.prevDoneBadge", "이전 완료본 있음");
      compVerBadge.title = _scTr("savedModal.prevDoneTitle", "현재 설정 작업은 미완료 상태이지만, 다른 옵션/모델로 완료된 이전 버전이 있습니다.");
      titleRow.appendChild(compVerBadge);
    }

    if (Array.isArray(item.chapter_variants) && item.chapter_variants.length > 0) {
      const chLangs = Array.from(
        new Set(
          item.chapter_variants
            .map((v) => String(v?.lang || "").trim().toUpperCase())
            .filter(Boolean)
        )
      );
      const chBadge = document.createElement("span");
      chBadge.className = "saved-mini-pill";
      chBadge.textContent = chLangs.length
        ? _scTr("savedModal.chapterBadgeLangs", "📑 챕터 {langs}", { langs: chLangs.join("·") })
        : _scTr("savedModal.chapterBadgeCount", "📑 챕터 {count}", { count: item.chapter_variants.length });
      chBadge.title = _scTr("savedModal.chapterBadgeTitle", "영구 저장된 챕터 트랙(언어) — 영상 열면 중복 처리 없이 즉시 로드됩니다.");
      titleRow.appendChild(chBadge);
    }

    if (currentPath && item.video_path.toLowerCase() === currentPath) {
      const curBadge = document.createElement("span");
      curBadge.className = "saved-mini-pill ok";
      curBadge.textContent = _scTr("savedModal.currentOpenBadge", "현재 열림");
      titleRow.appendChild(curBadge);
    }

    const titleEl = document.createElement("span");
    titleEl.className = "saved-video-title";
    titleEl.textContent = _displayVideoTitle(item);
    titleEl.title = _displayVideoTitle(item);
    titleRow.appendChild(titleEl);
    info.appendChild(titleRow);

    const metaEl = document.createElement("div");
    metaEl.className = "saved-video-meta";
    const durVal = Number(item.duration_sec || 0);
    const covSec = Number(item.covered_sec || 0);
    const pbSec = Number(item.playback_sec || 0);
    let durText = _scTr("savedModal.durationUnknown", "재생시간 미상");
    if (durVal > 0) {
      durText = !item.is_completed
        ? _scTr("savedModal.durPartial", "자막처리 {cov}/{dur} · 시청 {pb}", { cov: formatClock(covSec), dur: formatClock(durVal), pb: formatClock(pbSec) })
        : _scTr("savedModal.durDone", "시청 {pb} / {dur}", { pb: formatClock(pbSec), dur: formatClock(durVal) });
    }
    const dateText = _formatIsoShort(item.updated_at);
    metaEl.textContent = _scTr("savedModal.rowMeta", "자막 {segs}줄 · {dur} · {size}", {
      segs: Number(item.segment_count || 0),
      dur: durText,
      size: formatCompactBytes(item.total_compressed_bytes || 0),
    }) + (dateText ? ` · ${dateText}` : "");
    info.appendChild(metaEl);

    const pathEl = document.createElement("div");
    pathEl.className = "saved-video-path";
    pathEl.textContent = item.video_path;
    pathEl.title = item.video_path;
    info.appendChild(pathEl);

    const actions = document.createElement("div");
    actions.className = "saved-video-actions";

    const openBtn = document.createElement("button");
    openBtn.type = "button";
    openBtn.className = "btn btn-primary btn-xs";
    openBtn.textContent = !item.is_completed && !item.is_active_processing
      ? _scTr("savedModal.resumeBtn", "▶ 이어서 처리")
      : _scTr("savedModal.openBtn", "▶ 열기");
    openBtn.title = !item.is_completed
      ? _scTr("savedModal.resumeTitle", "저장된 자막을 불러오고 미처리 구간부터 이어서 처리합니다")
      : _scTr("savedModal.openTitle", "저장된 자막으로 바로 이어보기");
    openBtn.addEventListener("click", () => {
      closeSavedVideosModal();
      closeSettingsModal();
      loadAndStartLiveVideo(
        item.video_path,
        item?.state_key ? { resumeStateKey: String(item.state_key) } : {}
      );
    });

    const rerunBtn = document.createElement("button");
    rerunBtn.type = "button";
    rerunBtn.className = "btn btn-secondary btn-xs";
    rerunBtn.textContent = "↻";
    rerunBtn.title = _scTr("savedModal.rerunTitle", "설정 바꿔 다시 작업");
    rerunBtn.addEventListener("click", () => {
      closeSavedVideosModal();
      closeSettingsModal();
      openReprocessModal(item.video_path, { title: _displayVideoTitle(item) });
    });

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "btn btn-secondary btn-xs saved-video-copy-btn";
    copyBtn.textContent = _scTr("savedModal.copyBtn", "복사");
    copyBtn.title = isYouTubeUrl(item.video_path)
      ? _scTr("savedModal.copyYtTitle", "유튜브 링크 복사")
      : _scTr("savedModal.copyPathTitle", "영상 경로 복사");
    copyBtn.addEventListener("click", () => {
      if (typeof copyMediaLinkWithFeedback === "function") {
        void copyMediaLinkWithFeedback(item.video_path, { triggerBtn: copyBtn });
      } else {
        void copyTextToClipboard(item.video_path);
      }
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn btn-danger btn-xs";
    delBtn.textContent = _scTr("mod.savedDelBtn", "삭제");
    delBtn.title = _scTr("savedModal.delTitle", "이 영상의 저장된 작업 상태·자막 기록 삭제");
    delBtn.addEventListener("click", () => {
      void deleteSavedVideoPaths([item.video_path], _displayVideoTitle(item));
    });

    actions.appendChild(openBtn);
    actions.appendChild(copyBtn);
    actions.appendChild(rerunBtn);
    actions.appendChild(delBtn);

    row.appendChild(chk);
    row.appendChild(info);
    row.appendChild(actions);
    listEl.appendChild(row);
  });
}

async function loadSavedVideosList() {
  const listEl = el("savedVideosList");
  if (listEl && !savedVideosCtrl.items.length) {
    listEl.innerHTML = `<div class="saved-video-empty">${escapeHtml(_scTr("savedModal.loadingList", "저장된 영상 목록을 불러오는 중..."))}</div>`;
  }
  try {
    const res = await fetch("/api/system/saved-videos?limit=200");
    if (!res.ok) throw new Error(_scTr("savedModal.fetchListErr", "목록 조회 실패"));
    const data = await res.json();
    savedVideosCtrl.items = Array.isArray(data.items) ? data.items : [];
    const existingSet = new Set(savedVideosCtrl.items.map((it) => it.video_path));
    for (const p of Array.from(savedVideosCtrl.selectedPaths)) {
      if (!existingSet.has(p)) savedVideosCtrl.selectedPaths.delete(p);
    }
    if (data.stats) renderSystemCacheStats(data.stats);
    renderSavedVideosList();
  } catch (err) {
    if (listEl) {
      listEl.innerHTML = `<div class="saved-video-empty">${escapeHtml(_scTr("savedModal.loadListErr", "목록을 불러오지 못했습니다: {msg}", { msg: err.message || "" }))}</div>`;
    }
  }
}

async function deleteSavedVideoPaths(paths, singleTitle = "") {
  const targets = (paths || []).filter(Boolean);
  if (!targets.length) return;
  const msg =
    targets.length === 1
      ? _scTr(
          "mod.savedDelMsgOne",
          "'{name}'\n이 영상의 저장된 자막·교정본·포터블 백업(.substream.json)·시청 기록을 영구 삭제할까요?\n(원본 영상과 기존 외부 .srt/.smi 파일은 삭제되지 않으며, 현재 열린 동일 세션의 자동 저장도 중지됩니다)",
          { name: singleTitle || targets[0] }
        )
      : _scTr(
          "mod.savedDelMsgMany",
          "선택한 {count}개 영상의 저장된 자막·교정본·포터블 백업(.substream.json)·시청 기록을 영구 삭제할까요?\n(원본 영상과 기존 외부 .srt/.smi 파일은 삭제되지 않습니다)",
          { count: targets.length }
        );
  const ok = await showAppConfirm(msg, {
    title: _scTr("mod.savedDelTitle", "저장된 영상 기록 삭제"),
    confirmText: _scTr("mod.savedDelBtn", "삭제"),
    tone: "danger",
  });
  if (!ok) return;

  try {
    const res = await fetch("/api/system/saved-videos/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paths: targets }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || _scTr("savedModal.delReqErr", "삭제 요청 실패"));

    const delSet = new Set(targets.map((p) => p.toLowerCase()));
    targets.forEach((p) => savedVideosCtrl.selectedPaths.delete(p));
    savedVideosCtrl.items = Array.isArray(data.items)
      ? data.items
      : savedVideosCtrl.items.filter((it) => !delSet.has(it.video_path.toLowerCase()));
    forgetRecentVideos(targets);
    renderRecentVideosMenu();
    if (data.stats) renderSystemCacheStats(data.stats);
    renderSavedVideosList();
    const failedFiles = Array.isArray(data.failed_files) ? data.failed_files.filter(Boolean) : [];
    if (failedFiles.length > 0) {
      const preview = failedFiles.slice(0, 2).join(", ");
      const suffix = failedFiles.length > 2 ? _scTr("mod.savedDelPartialMore", " 외 {count}건", { count: failedFiles.length - 2 }) : "";
      showToast(
        _scTr("mod.savedDelPartialTitle", "일부 백업 파일 삭제 실패"),
        _scTr("mod.savedDelPartialBody", "DB 기록은 정리됐지만 잠금/권한 문제로 삭제하지 못한 파일이 있습니다: {files}", { files: `${preview}${suffix}` }),
        true,
      );
    } else {
      showToast(_scTr("mod.savedDelDoneTitle", "저장 기록 삭제 완료"), _scTr("mod.savedDelDoneBody", "{videos}개 영상 ({jobs}건 작업) 삭제되었습니다.", { videos: targets.length, jobs: data.deleted_count || 0 }));
    }
  } catch (err) {
    showToast(_scTr("mod.savedDelFailTitle", "삭제 실패"), err.message || _scTr("toast.chapterDelFailBody", "처리 중 오류가 발생했습니다."), true);
  }
}

function openSavedVideosModal() {
  const modal = el("savedVideosModal");
  if (!modal) return;
  if (typeof rememberModalTriggerFocus === "function") {
    rememberModalTriggerFocus("savedVideosModal");
  }
  savedVideosCtrl.selectedPaths.clear();
  modal.classList.remove("hidden");
  el("closeSavedVideosModalBtn")?.focus();
  void loadSavedVideosList();
}

function closeSavedVideosModal() {
  el("savedVideosModal")?.classList.add("hidden");
  if (typeof restoreModalTriggerFocus === "function") {
    restoreModalTriggerFocus("savedVideosModal");
  }
}

el("openSavedVideosBtn")?.addEventListener("click", openSavedVideosModal);
el("cacheOpenSavedVideosBtn")?.addEventListener("click", openSavedVideosModal);
el("closeSavedVideosModalBtn")?.addEventListener("click", closeSavedVideosModal);
el("savedVideosModal")?.addEventListener("click", (e) => {
  if (e.target === el("savedVideosModal")) closeSavedVideosModal();
});
el("savedModalRefreshBtn")?.addEventListener("click", () => void loadSavedVideosList());
el("savedModalClearBuffersBtn")?.addEventListener("click", async () => {
  await runSystemCacheClear("buffer");
  void loadSavedVideosList();
});
el("savedVideosSearchInput")?.addEventListener("input", renderSavedVideosList);
document.querySelectorAll("[data-saved-filter]").forEach((btn) => {
  btn.addEventListener("click", () => {
    savedVideosCtrl.filter = btn.dataset.savedFilter || "all";
    document.querySelectorAll("[data-saved-filter]").forEach((b) => {
      b.classList.toggle("is-active", b === btn);
    });
    renderSavedVideosList();
  });
});
el("savedVideosSelectAllChk")?.addEventListener("change", (e) => {
  const visible = _getFilteredSavedVideos();
  if (e.target.checked) visible.forEach((it) => savedVideosCtrl.selectedPaths.add(it.video_path));
  else visible.forEach((it) => savedVideosCtrl.selectedPaths.delete(it.video_path));
  renderSavedVideosList();
});
el("savedVideosDeleteSelectedBtn")?.addEventListener("click", () => {
  void deleteSavedVideoPaths(Array.from(savedVideosCtrl.selectedPaths));
});

window.addEventListener?.("snapplayer:langchange", () => {
  if (lastSystemCacheStats) renderSystemCacheStats(lastSystemCacheStats);
  if (!el("savedVideosModal")?.classList.contains("hidden")) {
    renderSavedVideosList();
  }
});
