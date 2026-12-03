// 원문 단어 사전 팝오버 · 어학 단어장(스크랩/내보내기) 모듈

function _dvTr(key, koFallback, vars = null) {
  if (typeof window !== "undefined" && window.SnapI18n?.tr) {
    return window.SnapI18n.tr(key, koFallback, vars);
  }
  let text = String(koFallback ?? key);
  if (vars && typeof vars === "object") {
    for (const [k, v] of Object.entries(vars)) text = text.replaceAll(`{${k}}`, String(v ?? ""));
  }
  return text;
}

// ============================================================================
// LLPlayer 스타일 자막 원문 단어 사전 팝오버
// ============================================================================

const _segmenterCache = new Map();
let _dictAbortCtrl = null;
let _dictActiveWordEl = null;
let _dictCurrentEntry = null;

function _resolveSegLang(langHint, text) {
  const clean = String(langHint || "").trim().toLowerCase();
  if (clean && clean !== "auto") return clean;
  if (/[\u3040-\u30ff\u4e00-\u9fff]/.test(text || "")) return "ja";
  if (/[\uac00-\ud7af]/.test(text || "")) return "ko";
  return "en";
}

const _JA_CONJ_START_RE = /^[\u4e00-\u9fff]{1,2}$/;
const _JA_CONJ_TAIL_RE = /^(?:べ|て|てい|っ|わ|ま|まし|ます|した|た|だ|ない|なかっ|れる|られ|たい|よう)$/;

function _mergeJapaneseInflectionTokens(tokens) {
  const merged = [];
  for (let i = 0; i < tokens.length; i += 1) {
    const cur = tokens[i];
    if (!cur.isWord || !_JA_CONJ_START_RE.test(cur.text)) {
      merged.push(cur);
      continue;
    }
    let combined = cur.text;
    let j = i + 1;
    let joinedCount = 0;
    while (j < tokens.length && tokens[j].isWord && _JA_CONJ_TAIL_RE.test(tokens[j].text) && joinedCount < 3) {
      if (joinedCount === 0 && /^(?:た|だ|ま)$/.test(tokens[j].text) && combined.length >= 2) break;
      combined += tokens[j].text;
      j += 1;
      joinedCount += 1;
    }
    if (joinedCount > 0) {
      merged.push({ text: combined, isWord: true });
      i = j - 1;
    } else {
      merged.push(cur);
    }
  }
  return merged;
}

function segmentSourceWords(text, langHint = "auto") {
  const str = String(text || "");
  if (!str) return [];
  const lang = _resolveSegLang(langHint, str);
  if (typeof Intl !== "undefined" && typeof Intl.Segmenter === "function") {
    let seg = _segmenterCache.get(lang);
    if (!seg) {
      seg = new Intl.Segmenter(lang, { granularity: "word" });
      _segmenterCache.set(lang, seg);
    }
    const tokens = [];
    for (const part of seg.segment(str)) {
      tokens.push({
        text: part.segment,
        isWord: Boolean(part.isWordLike) && /[\p{L}\p{N}]/u.test(part.segment),
      });
    }
    return lang === "ja" ? _mergeJapaneseInflectionTokens(tokens) : tokens;
  }
  const fallback = [];
  const re = /([\p{L}\p{N}]+|[^\p{L}\p{N}]+)/gu;
  let m;
  while ((m = re.exec(str)) !== null) {
    fallback.push({ text: m[0], isWord: /[\p{L}\p{N}]/u.test(m[0]) });
  }
  return fallback;
}

function renderSourceTextTokens(containerEl, text, langHint = "auto") {
  if (!containerEl) return;
  const str = String(text || "");
  const resolvedLang = _resolveSegLang(langHint, str);
  if (containerEl.dataset.rawSource === str && containerEl.dataset.rawLang === resolvedLang) {
    return;
  }
  containerEl.dataset.rawSource = str;
  containerEl.dataset.rawLang = resolvedLang;
  containerEl.textContent = "";
  if (!str) return;

  const frag = document.createDocumentFragment();
  for (const tok of segmentSourceWords(str, resolvedLang)) {
    if (tok.isWord) {
      const span = document.createElement("span");
      span.className = "src-word";
      span.dataset.word = tok.text;
      span.dataset.lang = resolvedLang;
      span.textContent = tok.text;
      frag.appendChild(span);
    } else {
      frag.appendChild(document.createTextNode(tok.text));
    }
  }
  containerEl.appendChild(frag);
}

function closeDictPopover() {
  if (_dictAbortCtrl) {
    _dictAbortCtrl.abort();
    _dictAbortCtrl = null;
  }
  if (_dictActiveWordEl) {
    _dictActiveWordEl.classList.remove("is-lookup-active");
    _dictActiveWordEl = null;
  }
  _dictCurrentEntry = null;
  const pop = el("dictPopover");
  if (pop) pop.classList.add("hidden");
}

function _positionDictPopover(pop, anchorRect) {
  if (!pop || !anchorRect) return;
  const margin = 12;
  const gap = 8;
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const pw = pop.offsetWidth || 340;
  const ph = pop.offsetHeight || 220;

  let left = anchorRect.left;
  if (left + pw > vw - margin) {
    left = Math.max(margin, vw - pw - margin);
  }
  if (left < margin) left = margin;

  let top = anchorRect.bottom + gap;
  if (top + ph > vh - margin && anchorRect.top - ph - gap >= margin) {
    top = anchorRect.top - ph - gap;
  }
  if (top + ph > vh - margin) {
    top = Math.max(margin, vh - ph - margin);
  }
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
}

function _appendWordToGlossary(word, koMeaning = "") {
  const isPlayerActive = el("playerWorkspace") && !el("playerWorkspace").classList.contains("hidden");
  const targetInput = isPlayerActive ? el("playerGlossary") : el("batchGlossary");
  if (!targetInput) return;

  const cleanKo = String(koMeaning || "").trim();
  const entryLine = cleanKo ? `${word}=${cleanKo}` : word;
  const existing = String(targetInput.value || "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  const dup = existing.some((line) => line.split(/=>|->|=/)[0].trim() === word);
  if (dup) {
    showToast(_dvTr("mod.dictDupTitle", "용어집 중복"), _dvTr("mod.dictDupBody", "'{word}' 항목은 이미 용어집에 등록되어 있습니다.", { word }));
    return;
  }
  existing.push(entryLine);
  targetInput.value = existing.join("\n");
  if (isPlayerActive) {
    savePlayerSettings();
    updatePlayerSettingSummary();
  }
  if (cleanKo) {
    const readingText = (el("dictPopReading")?.textContent || "").replace(/^\[|\]$/g, "").trim();
    fetch("/api/dictionary/user-entry", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ word, meaning_ko: cleanKo, reading: readingText }),
    }).catch(() => {});
  }
  showToast(_dvTr("mod.dictAddTitle", "용어집에 추가됨"), _dvTr("mod.dictAddBody", "{entry} (다음 번역부터 반영)", { entry: entryLine }));
}

const DICT_TAB_STORAGE_KEY = "substream.dictPreferredTab.v1";

function _loadPreferredDictTab() {
  try {
    const val = String(window.localStorage.getItem(DICT_TAB_STORAGE_KEY) || "ko").trim();
    return val === "native" ? "native" : "ko";
  } catch {
    return "ko";
  }
}

function _savePreferredDictTab(tab) {
  const clean = tab === "native" ? "native" : "ko";
  _dictActiveTab = clean;
  try {
    window.localStorage.setItem(DICT_TAB_STORAGE_KEY, clean);
  } catch {
    // storage 비활성 환경 무시
  }
}

let _dictLastData = null;
let _dictActiveTab = _loadPreferredDictTab();
let _dictAnchorRect = null;

function _syncDictTabButtons() {
  const tabsWrap = el("dictLangTabs");
  if (!tabsWrap) return;
  tabsWrap.querySelectorAll("[data-dict-tab]").forEach((btn) => {
    const active = btn.dataset.dictTab === _dictActiveTab;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
}

function _renderDictEntriesIntoBody(entries, emptyMsg, fallbackSwitchTab = null) {
  const bodyEl = el("dictPopBody");
  if (!bodyEl) return;
  bodyEl.innerHTML = "";
  if (!entries.length) {
    const msg = document.createElement("div");
    msg.className = "dict-status-msg";
    msg.textContent = emptyMsg || _dvTr("dict.notFound", "일치하는 사전 항목을 찾지 못했습니다.");
    bodyEl.appendChild(msg);
    if (fallbackSwitchTab) {
      const switchBtn = document.createElement("button");
      switchBtn.type = "button";
      switchBtn.className = "btn btn-secondary btn-xs";
      switchBtn.style.alignSelf = "flex-start";
      switchBtn.textContent =
        fallbackSwitchTab === "native"
          ? _dvTr("dict.switchToNative", "원어 사전 보기 →")
          : _dvTr("dict.switchToTranslated", "한국어 사전 보기 →");
      switchBtn.addEventListener("click", () => renderDictActiveTab(fallbackSwitchTab));
      bodyEl.appendChild(switchBtn);
    }
    return;
  }

  entries.forEach((entry, idx) => {
    const block = document.createElement("div");
    block.className = "dict-entry-block";
    if (idx > 0 || (entry.word && entry.word !== el("dictPopWord").textContent)) {
      const head = document.createElement("div");
      head.className = "dict-entry-head";
      head.textContent = entry.reading ? `${entry.word} [${entry.reading}]` : entry.word;
      block.appendChild(head);
    }
    (entry.senses || []).forEach((sense, sIdx) => {
      const row = document.createElement("div");
      row.className = "dict-sense-row";
      if (sense.parts_of_speech && sense.parts_of_speech.length) {
        const pos = document.createElement("span");
        pos.className = "dict-pos";
        pos.textContent = `[${sense.parts_of_speech.slice(0, 2).join(", ")}]`;
        row.appendChild(pos);
      }
      const defs = document.createElement("span");
      defs.className = "dict-defs";
      defs.textContent = `${sIdx + 1}. ${(sense.definitions || []).join("; ")}`;
      row.appendChild(defs);
      block.appendChild(row);
    });
    bodyEl.appendChild(block);
  });
}

function renderDictActiveTab(tab, { persist = false } = {}) {
  const pop = el("dictPopover");
  if (!_dictLastData || !pop) return;
  const koEntries = Array.isArray(_dictLastData.korean_entries) ? _dictLastData.korean_entries : [];
  const nativeEntries = Array.isArray(_dictLastData.entries) ? _dictLastData.entries : [];
  const nextTab = tab === "native" ? "native" : "ko";
  if (persist) {
    _savePreferredDictTab(nextTab);
  } else {
    _dictActiveTab = nextTab;
  }
  _syncDictTabButtons();

  if (_dictActiveTab === "ko") {
    _renderDictEntriesIntoBody(
      koEntries,
      _dictLastData.message || _dvTr("dict.emptyTranslated", "한국어 사전 항목이 없습니다."),
      nativeEntries.length ? "native" : null
    );
  } else {
    _renderDictEntriesIntoBody(
      nativeEntries,
      _dictLastData.message || _dvTr("dict.emptyNative", "원어 사전 항목이 없습니다."),
      koEntries.length ? "ko" : null
    );
  }
  if (_dictAnchorRect) {
    _positionDictPopover(pop, _dictAnchorRect);
  }
}

async function openDictPopover({ word, lang = "auto", anchorRect, wordEl = null }) {
  const cleanWord = String(word || "").trim();
  const pop = el("dictPopover");
  if (!cleanWord || !pop) return;

  closeDictPopover();
  _dictAnchorRect = anchorRect;
  _dictLastData = null;
  if (wordEl) {
    _dictActiveWordEl = wordEl;
    wordEl.classList.add("is-lookup-active");
  }

  el("dictPopWord").textContent = cleanWord;
  el("dictPopReading").textContent = "";
  el("dictPopMeta").innerHTML = "";
  el("dictLangTabs")?.classList.add("hidden");
  el("dictPopBody").innerHTML = `<div class="dict-status-msg">${escapeHtml(_dvTr("dict.searching", "사전 검색 중..."))}</div>`;
  el("dictPopLinks").innerHTML = "";
  el("dictPopGlossaryRow")?.classList.add("hidden");
  const glossaryInput = el("dictPopGlossaryKo");
  if (glossaryInput) {
    glossaryInput.value = "";
    glossaryInput.classList.add("hidden");
  }

  pop.classList.remove("hidden");
  _positionDictPopover(pop, anchorRect);

  const ctrl = new AbortController();
  _dictAbortCtrl = ctrl;

  try {
    const res = await fetch(
      `/api/dictionary/lookup?q=${encodeURIComponent(cleanWord)}&lang=${encodeURIComponent(lang)}`,
      { signal: ctrl.signal }
    );
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || _dvTr("dict.lookupFail", "사전 조회 실패"));
    if (_dictAbortCtrl !== ctrl) return;

    _dictLastData = data;
    const entries = Array.isArray(data.entries) ? data.entries : [];
    const koEntries = Array.isArray(data.korean_entries) ? data.korean_entries : [];
    const primary = entries[0] || koEntries[0] || null;
    el("dictPopWord").textContent = (primary && primary.word) || cleanWord;
    const readingText = (primary && primary.reading) || (koEntries[0] && koEntries[0].reading) || "";
    el("dictPopReading").textContent = readingText ? `[${readingText}]` : "";

    const metaWrap = el("dictPopMeta");
    metaWrap.innerHTML = "";
    if (primary && primary.is_common) {
      const b = document.createElement("span");
      b.className = "dict-badge is-common";
      b.textContent = _dvTr("dict.badgeCommon", "상용어");
      metaWrap.appendChild(b);
    }
    if (primary && Array.isArray(primary.jlpt)) {
      primary.jlpt.forEach((tag) => {
        const b = document.createElement("span");
        b.className = "dict-badge";
        b.textContent = tag.toUpperCase();
        metaWrap.appendChild(b);
      });
    }
    if (data.cached) {
      const b = document.createElement("span");
      b.className = "dict-badge";
      b.textContent = _dvTr("dict.badgeCached", "캐시");
      metaWrap.appendChild(b);
    }

    const tabsWrap = el("dictLangTabs");
    if (tabsWrap) {
      tabsWrap.classList.toggle("hidden", !(koEntries.length || entries.length));
      const nativeTabBtn = tabsWrap.querySelector('[data-dict-tab="native"]');
      if (nativeTabBtn) {
        nativeTabBtn.textContent = data.lang === "en" ? _dvTr("dict.tabMonolingual", "영영") : _dvTr("dict.tabNative", "원어");
      }
    }

    const preferredTab = _loadPreferredDictTab();
    const initialTab =
      preferredTab === "native"
        ? (entries.length ? "native" : (koEntries.length ? "ko" : "native"))
        : (koEntries.length ? "ko" : (entries.length ? "native" : "ko"));
    renderDictActiveTab(initialTab, { persist: false });

    const primaryKo = String(data.primary_ko || "").trim();
    const firstDef = primary?.senses?.[0]?.definitions?.[0] || "";
    const koreanHint = primaryKo || (/[\uac00-\ud7af]/.test(firstDef) ? firstDef : "");
    const firstPos = primary?.senses?.[0]?.parts_of_speech?.slice(0, 2).join(", ") || "";
    _dictCurrentEntry = {
      word: (primary && primary.word) || cleanWord,
      reading: readingText,
      meaningKo: koreanHint,
      partOfSpeech: firstPos,
      lang: data.lang || lang || "ja",
      exampleSource: _dictLookupContext?.exampleSource || "",
      exampleTranslated: _dictLookupContext?.exampleTranslated || "",
      mediaPath: _dictLookupContext?.mediaPath || "",
      mediaTitle: _dictLookupContext?.mediaTitle || "",
      timestampSec: Number(_dictLookupContext?.timestampSec || 0),
    };
    if (glossaryInput) {
      // 좌하단에 자막 전체 문장을 기본 노출하지 않고, 사전에서 찾은 짧은 한국어 뜻만 보관
      glossaryInput.value = koreanHint;
    }
    el("dictPopGlossaryRow")?.classList.remove("hidden");

    const linksWrap = el("dictPopLinks");
    linksWrap.innerHTML = "";
    (data.external_links || []).forEach((lnk) => {
      const a = document.createElement("a");
      a.className = "dict-ext-link";
      a.href = lnk.url;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = `${lnk.label} ↗`;
      linksWrap.appendChild(a);
    });

    _positionDictPopover(pop, anchorRect);
  } catch (err) {
    if (err && err.name === "AbortError") return;
    el("dictPopBody").innerHTML = `<div class="dict-status-msg">${escapeHtml(_dvTr("dict.lookupErr", "사전 조회 오류: {msg}", { msg: err.message }))}</div>`;
    _positionDictPopover(pop, anchorRect);
  }
}

let _dictLookupContext = null;

function _extractLookupContext(srcHolder) {
  const card = srcHolder.closest(".transcript-card");
  if (card) {
    const idx = Number(card.dataset.index);
    const seg = state.liveSegments.find((s) => s.index === idx);
    return {
      segIndex: idx,
      seg: seg || {
        index: idx,
        source_text: "",
        translated_text: card.querySelector(".ko-editor")?.value || "",
      },
      exampleSource: seg?.source_text || "",
      exampleTranslated: seg?.translated_text || card.querySelector(".ko-editor")?.value || "",
      mediaPath: state.liveVideoPath || "",
      mediaTitle: state.liveMediaTitle || "",
      timestampSec: Number(seg?.start_sec ?? card.dataset.startSec ?? 0),
    };
  }
  const row = srcHolder.closest("tr[data-index]");
  if (row) {
    const idx = Number(row.dataset.index);
    const seg = state.segments.find((s) => s.index === idx);
    const vp = state.activeVideoPath || "";
    return {
      segIndex: idx,
      seg: seg || {
        index: idx,
        source_text: "",
        translated_text: row.querySelector(".ko-editor")?.value || "",
      },
      exampleSource: seg?.source_text || "",
      exampleTranslated: seg?.translated_text || row.querySelector(".ko-editor")?.value || "",
      mediaPath: vp,
      mediaTitle: vp ? String(vp).split(/[\\/]/).pop() : "",
      timestampSec: Number(seg?.start_sec || 0),
    };
  }
  return null;
}

function _bindSourceLookupContainer(containerEl) {
  if (!containerEl) return;
  containerEl.addEventListener("mouseup", (e) => {
    const srcHolder = e.target.closest(".transcript-src, .src-cell");
    if (!srcHolder) return;
    _dictLookupContext = _extractLookupContext(srcHolder);

    const sel = window.getSelection ? window.getSelection() : null;
    const selectedText = sel ? sel.toString().trim() : "";
    if (selectedText && selectedText.length <= 60 && sel.rangeCount > 0) {
      const range = sel.getRangeAt(0);
      if (srcHolder.contains(range.commonAncestorContainer)) {
        const rect = range.getBoundingClientRect();
        if (rect && (rect.width > 0 || rect.height > 0)) {
          openDictPopover({
            word: selectedText,
            lang: srcHolder.dataset.rawLang || "auto",
            anchorRect: rect,
          });
          return;
        }
      }
    }

    const wordEl = e.target.closest(".src-word");
    if (wordEl && wordEl.dataset.word) {
      openDictPopover({
        word: wordEl.dataset.word,
        lang: wordEl.dataset.lang || srcHolder.dataset.rawLang || "auto",
        anchorRect: wordEl.getBoundingClientRect(),
        wordEl,
      });
    }
  });
}

_bindSourceLookupContainer(el("liveTranscriptWrap"));
_bindSourceLookupContainer(el("subtitleBody"));

if (el("dictPopCloseBtn")) {
  el("dictPopCloseBtn").addEventListener("click", closeDictPopover);
}
el("dictLangTabs")?.addEventListener("click", (evt) => {
  const tabBtn = evt.target.closest?.("[data-dict-tab]");
  if (!tabBtn) return;
  renderDictActiveTab(tabBtn.dataset.dictTab, { persist: true });
});
el("dictPopEditKoBtn")?.addEventListener("click", () => {
  const input = el("dictPopGlossaryKo");
  const pop = el("dictPopover");
  if (!input) return;
  const opening = input.classList.contains("hidden");
  input.classList.toggle("hidden", !opening);
  if (opening) {
    input.focus();
    input.select();
  }
  if (pop && _dictAnchorRect) _positionDictPopover(pop, _dictAnchorRect);
});
if (el("dictPopAddLexiconBtn")) {
  el("dictPopAddLexiconBtn").addEventListener("click", () => {
    if (!_dictCurrentEntry) return;
    const koVal = (el("dictPopGlossaryKo")?.value || _dictCurrentEntry.meaningKo || "").trim();
    const ctxSeg =
      _dictLookupContext?.seg ||
      {
        index: _dictLookupContext?.segIndex || 0,
        source_text: _dictCurrentEntry.exampleSource || _dictCurrentEntry.word || "",
        translated_text: _dictCurrentEntry.exampleTranslated || "",
        source_lang: _dictCurrentEntry.lang || "",
      };
    const word = String(_dictCurrentEntry.word || "").trim();
    closeDictPopover();
    window.SubstreamLexicon?.openQuickAddForSegment?.(ctxSeg, {
      source_term: word,
      subtitle_target: koVal && koVal.toLowerCase() !== word.toLowerCase() ? koVal : "",
      tts_target: "",
    });
  });
}
if (el("dictPopAddGlossaryBtn")) {
  el("dictPopAddGlossaryBtn").addEventListener("click", () => {
    if (_dictCurrentEntry) {
      const koVal = (el("dictPopGlossaryKo")?.value || _dictCurrentEntry.meaningKo || "").trim();
      _appendWordToGlossary(_dictCurrentEntry.word, koVal);
    }
  });
}
if (el("dictPopSaveVocabBtn")) {
  el("dictPopSaveVocabBtn").addEventListener("click", async () => {
    if (!_dictCurrentEntry) return;
    const koVal = (el("dictPopGlossaryKo")?.value || _dictCurrentEntry.meaningKo || "").trim();
    const ok = await saveVocabularyEntry({
      word: _dictCurrentEntry.word,
      reading: _dictCurrentEntry.reading || "",
      meaning_ko: koVal,
      part_of_speech: _dictCurrentEntry.partOfSpeech || "",
      source_lang: _dictCurrentEntry.lang || "ja",
      example_source: _dictCurrentEntry.exampleSource || "",
      example_translated: _dictCurrentEntry.exampleTranslated || "",
      media_path: _dictCurrentEntry.mediaPath || state.liveVideoPath || "",
      media_title: _dictCurrentEntry.mediaTitle || state.liveMediaTitle || "",
      timestamp_sec: Number(_dictCurrentEntry.timestampSec || 0),
      entry_kind: "word",
    });
    if (ok) {
      showToast(_dvTr("mod.vocabSavedTitle", "단어장에 저장됨"), `${_dictCurrentEntry.word}${koVal ? ` = ${koVal}` : ""}`);
    }
  });
}
if (el("dictPopGlossaryKo")) {
  el("dictPopGlossaryKo").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && _dictCurrentEntry) {
      e.preventDefault();
      _appendWordToGlossary(_dictCurrentEntry.word, el("dictPopGlossaryKo").value || "");
    }
  });
}
document.addEventListener("mousedown", (e) => {
  const pop = el("dictPopover");
  if (!pop || pop.classList.contains("hidden")) return;
  if (pop.contains(e.target) || e.target.closest(".src-word")) return;
  const sel = window.getSelection ? window.getSelection().toString().trim() : "";
  if (sel && e.target.closest(".transcript-src, .src-cell")) return;
  closeDictPopover();
});

// ============================================================================
// 1순위: 나만의 어학 단어장 · 문장 스크랩 + Anki / CSV 내보내기
// ============================================================================

let _vocabItemsCache = [];
let _vocabSearchTimer = null;

async function saveVocabularyEntry(payload) {
  try {
    const res = await fetch("/api/vocabulary", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || _dvTr("vocab.saveErr", "저장 실패"));
    if (!el("vocabularyModal")?.classList.contains("hidden")) {
      loadVocabularyList();
    }
    return data.item;
  } catch (err) {
    showToast(_dvTr("mod.vocabErrTitle", "단어장 저장 오류"), err?.message || _dvTr("mod.vocabErrBody", "저장하지 못했습니다."));
    return null;
  }
}

async function scrapSegmentToVocabulary(seg, { mediaPath = "", mediaTitle = "", buttonEl = null } = {}) {
  if (!seg) return;
  const srcText = String(seg.source_text || "").trim();
  const trText = String(seg.translated_text || "").trim();
  if (!srcText) return;
  const saved = await saveVocabularyEntry({
    word: srcText,
    meaning_ko: trText,
    source_lang: seg.source_lang || seg.language || el("playerSourceLang")?.value || "ja",
    example_source: srcText,
    example_translated: trText,
    media_path: mediaPath,
    media_title: mediaTitle,
    timestamp_sec: Number(seg.start_sec || 0),
    entry_kind: "sentence",
  });
  if (saved) {
    if (buttonEl) {
      buttonEl.textContent = "★";
      buttonEl.classList.add("is-saved");
    }
    showToast(_dvTr("mod.vocabScrapTitle", "문장 스크랩 완료"), _dvTr("mod.vocabScrapBody", "{clock} · 단어장에 저장되었습니다.", { clock: formatClock(Number(seg.start_sec || 0)) }));
  }
}

function _syncVocabExportLinks() {
  const q = encodeURIComponent(el("vocabSearchInput")?.value || "");
  const lang = encodeURIComponent(el("vocabLangFilter")?.value || "all");
  const kind = encodeURIComponent(el("vocabKindFilter")?.value || "all");
  const qs = `q=${q}&lang=${lang}&kind=${kind}`;
  if (el("vocabExportAnkiBtn")) el("vocabExportAnkiBtn").href = `/api/vocabulary/export?fmt=anki&${qs}`;
  if (el("vocabExportCsvBtn")) el("vocabExportCsvBtn").href = `/api/vocabulary/export?fmt=csv&${qs}`;
  if (el("vocabExportTsvBtn")) el("vocabExportTsvBtn").href = `/api/vocabulary/export?fmt=tsv&${qs}`;
}

async function loadVocabularyList() {
  _syncVocabExportLinks();
  const q = el("vocabSearchInput")?.value || "";
  const lang = el("vocabLangFilter")?.value || "all";
  const kind = el("vocabKindFilter")?.value || "all";
  const listEl = el("vocabList");
  const summaryEl = el("vocabSummaryLine");
  if (!listEl) return;

  try {
    const res = await fetch(
      `/api/vocabulary?q=${encodeURIComponent(q)}&lang=${encodeURIComponent(lang)}&kind=${encodeURIComponent(kind)}&limit=300`
    );
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || _dvTr("vocab.fetchErr", "조회 실패"));
    const items = Array.isArray(data.items) ? data.items : [];
    _vocabItemsCache = items;
    if (summaryEl) {
      summaryEl.textContent = _dvTr("vocab.summaryLine", "전체 {total}개 중 {shown}개 표시 · Anki 카드로 바로 가져오기 지원", {
        total: data.total ?? items.length,
        shown: items.length,
      });
    }
    renderVocabularyList(items);
  } catch (err) {
    listEl.innerHTML = `<div class="empty-transcript">${escapeHtml(_dvTr("vocab.loadFail", "단어장 조회 실패: {msg}", { msg: err.message }))}</div>`;
  }
}

function renderVocabularyList(items) {
  const listEl = el("vocabList");
  if (!listEl) return;
  if (!items.length) {
    listEl.innerHTML = `<div class="empty-transcript">${escapeHtml(_dvTr("vocab.empty", "저장된 항목이 없습니다. 대본 원문 단어를 클릭하거나 문장 우측 ☆ 버튼을 눌러 추가하세요."))}</div>`;
    return;
  }
  listEl.innerHTML = "";
  items.forEach((it) => {
    const card = document.createElement("div");
    card.className = "vocab-card";
    const kindLabel = it.entry_kind === "sentence" ? _dvTr("vocab.kindSentenceShort", "문장") : _dvTr("vocab.kindWordShort", "단어");
    const posHtml = it.part_of_speech ? `<span class="vocab-kind-pill">${escapeHtml(it.part_of_speech)}</span>` : "";
    const readingHtml = it.reading ? `<span class="vocab-reading">[${escapeHtml(it.reading)}]</span>` : "";
    const jumpLabel = it.media_title
      ? `${it.media_title} · ${it.timestamp_label}`
      : it.media_path
      ? `${it.timestamp_label}`
      : "";

    const jumpTitle = escapeHtml(_dvTr("vocab.jumpTitle", "클릭해 해당 영상 위치로 이동"));
    const reviewTitle = escapeHtml(_dvTr("vocab.reviewTitle", "복습 완료 (+1)"));
    const delTitle = escapeHtml(_dvTr("vocab.delBtn", "삭제"));
    const meaningPh = escapeHtml(_dvTr("vocab.meaningPlaceholder", "한국어 뜻"));
    const notePh = escapeHtml(_dvTr("vocab.notePlaceholder", "학습 메모 (선택)"));
    const saveText = escapeHtml(_dvTr("vocab.saveBtn", "저장"));

    card.innerHTML = `
      <div class="vocab-card-top">
        <div class="vocab-card-wordline">
          <span class="vocab-kind-pill">${escapeHtml(kindLabel)} · ${escapeHtml((it.source_lang || "").toUpperCase())}</span>
          <span class="vocab-word-main">${escapeHtml(it.word)}</span>
          ${readingHtml}
          ${posHtml}
        </div>
        <div class="vocab-actions">
          ${jumpLabel ? `<button type="button" class="vocab-jump-btn" title="${jumpTitle}">${escapeHtml(jumpLabel)}</button>` : ""}
          <button type="button" class="btn btn-secondary btn-xs vocab-review-btn" title="${reviewTitle}">✓ ${it.review_count || 0}</button>
          <button type="button" class="btn btn-danger btn-xs vocab-del-btn" title="${delTitle}">${delTitle}</button>
        </div>
      </div>
      ${
        it.example_source && it.example_source !== it.word
          ? `<div class="vocab-example-box"><div>${escapeHtml(it.example_source)}</div>${
              it.example_translated ? `<div class="vocab-example-tr">${escapeHtml(it.example_translated)}</div>` : ""
            }</div>`
          : ""
      }
      <div class="vocab-edit-row">
        <input type="text" class="vocab-meaning-input" value="${escapeHtml(it.meaning_ko || "")}" placeholder="${meaningPh}">
        <input type="text" class="vocab-note-input" value="${escapeHtml(it.note || "")}" placeholder="${notePh}">
        <button type="button" class="btn btn-secondary btn-xs vocab-save-btn">${saveText}</button>
      </div>
    `;

    card.querySelector(".vocab-jump-btn")?.addEventListener("click", async () => {
      el("vocabularyModal")?.classList.add("hidden");
      if (state.mode !== "player") {
        switchMode("player");
      }
      const ts = Number(it.timestamp_sec || 0);
      if (it.media_path && state.liveVideoPath !== it.media_path) {
        if (el("playerVideoPath")) {
          el("playerVideoPath").value = it.media_path;
          syncPlayerPathDisplay();
        }
        await startLiveSession();
      }
      if (el("liveVideo")?.getAttribute("src")) {
        jumpLiveVideoTo(ts, true);
      }
    });

    card.querySelector(".vocab-review-btn")?.addEventListener("click", async (evt) => {
      const res = await fetch(`/api/vocabulary/${it.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ increment_review: true }),
      });
      if (res.ok) {
        const d = await res.json();
        evt.currentTarget.textContent = `✓ ${d.item?.review_count || (it.review_count || 0) + 1}`;
      }
    });

    card.querySelector(".vocab-save-btn")?.addEventListener("click", async () => {
      const meaningKo = card.querySelector(".vocab-meaning-input")?.value || "";
      const note = card.querySelector(".vocab-note-input")?.value || "";
      const res = await fetch(`/api/vocabulary/${it.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ meaning_ko: meaningKo, note }),
      });
      if (res.ok) {
        showToast(_dvTr("mod.vocabEditTitle", "수정 저장"), _dvTr("mod.vocabEditBody", "'{word}' 항목을 업데이트했습니다.", { word: it.word }));
      }
    });

    card.querySelector(".vocab-del-btn")?.addEventListener("click", async () => {
      const res = await fetch(`/api/vocabulary/${it.id}`, { method: "DELETE" });
      if (res.ok) {
        loadVocabularyList();
      }
    });

    listEl.appendChild(card);
  });
}

el("vocabModalBtn")?.addEventListener("click", () => {
  el("vocabularyModal")?.classList.remove("hidden");
  loadVocabularyList();
});
el("closeVocabModalBtn")?.addEventListener("click", () => {
  el("vocabularyModal")?.classList.add("hidden");
});
el("vocabularyModal")?.addEventListener("click", (e) => {
  if (e.target === el("vocabularyModal")) el("vocabularyModal").classList.add("hidden");
});
el("vocabSearchInput")?.addEventListener("input", () => {
  clearTimeout(_vocabSearchTimer);
  _vocabSearchTimer = setTimeout(loadVocabularyList, 200);
});
el("vocabLangFilter")?.addEventListener("change", loadVocabularyList);
el("vocabKindFilter")?.addEventListener("change", loadVocabularyList);
el("vocabApplyGlossaryBtn")?.addEventListener("click", () => {
  let addedCount = 0;
  _vocabItemsCache
    .filter((it) => it.entry_kind === "word" && it.meaning_ko)
    .forEach((it) => {
      const targetInput =
        el("playerWorkspace") && !el("playerWorkspace").classList.contains("hidden")
          ? el("playerGlossary")
          : el("batchGlossary");
      if (!targetInput) return;
      const existing = String(targetInput.value || "")
        .split(/\r?\n/)
        .map((l) => l.split(/=>|->|=/)[0].trim())
        .filter(Boolean);
      if (!existing.includes(it.word)) {
        targetInput.value = (targetInput.value ? `${targetInput.value.trim()}\n` : "") + `${it.word}=${it.meaning_ko}`;
        addedCount += 1;
      }
    });
  if (addedCount > 0) {
    savePlayerSettings();
    updatePlayerSettingSummary();
    showToast(_dvTr("mod.vocabBulkTitle", "용어집 일괄 반영"), _dvTr("mod.vocabBulkBody", "{count}개 단어를 번역 용어집에 추가했습니다.", { count: addedCount }));
  } else {
    showToast(_dvTr("mod.vocabNoneTitle", "반영할 새 단어 없음"), _dvTr("mod.vocabNoneBody", "한국어 뜻이 입력된 미등록 단어가 없습니다."));
  }
});
