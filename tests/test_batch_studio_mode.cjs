const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function createStubElement(id, extra = {}) {
  const classes = new Set(extra.classes || []);
  const listeners = {};
  return {
    id,
    value: extra.value ?? "",
    checked: Boolean(extra.checked),
    disabled: false,
    textContent: extra.textContent ?? "",
    dataset: extra.dataset || {},
    attrs: {},
    classList: {
      add: (...c) => c.forEach((x) => classes.add(x)),
      remove: (...c) => c.forEach((x) => classes.delete(x)),
      toggle: (c, force) => {
        if (force === undefined) {
          if (classes.has(c)) classes.delete(c);
          else classes.add(c);
        } else if (force) classes.add(c);
        else classes.delete(c);
      },
      contains: (c) => classes.has(c),
    },
    setAttribute(k, v) {
      this.attrs[k] = String(v);
    },
    addEventListener(type, fn) {
      (listeners[type] ||= []).push(fn);
    },
    dispatchEvent(type) {
      for (const fn of listeners[type] || []) fn({ target: this });
    },
  };
}

function loadBatchStudioHarness() {
  const elems = {
    batchPreferHardsubOcr: createStubElement("batchPreferHardsubOcr", { checked: false }),
    batchPreferSubtitles: createStubElement("batchPreferSubtitles", { checked: false }),
    batchHardsubBandRow: createStubElement("batchHardsubBandRow", { classes: ["hidden"] }),
    batchHardsubBand: createStubElement("batchHardsubBand", { value: "bottom_line" }),
    batchLangPresetGroup: createStubElement("batchLangPresetGroup"),
    batchAsrPresetField: createStubElement("batchAsrPresetField"),
    presetDesc: createStubElement("presetDesc"),
    batchAsrBackendField: createStubElement("batchAsrBackendField"),
    batchKoreanTargetField: createStubElement("batchKoreanTargetField"),
    batchAsrAdvancedToggles: createStubElement("batchAsrAdvancedToggles"),
    batchLangAsrRow: createStubElement("batchLangAsrRow", { classes: ["two-col"] }),
    sourceLangLabel: createStubElement("sourceLangLabel", { textContent: "원본 음성 언어" }),
    startBtn: createStubElement("startBtn", { textContent: "자막 생성 시작" }),
    startRawExtractBtn: createStubElement("startRawExtractBtn"),
    cancelBtn: createStubElement("cancelBtn"),
    translatorBackend: createStubElement("translatorBackend", { value: "llm_local" }),
    llmModel: createStubElement("llmModel", { value: "" }),
    llmBaseUrl: createStubElement("llmBaseUrl", { value: "" }),
    llmApiKey: createStubElement("llmApiKey", { value: "" }),
    sourceLang: createStubElement("sourceLang", { value: "ja" }),
    batchKoreanTargetLang: createStubElement("batchKoreanTargetLang", { value: "ko" }),
    saveNextToVideo: createStubElement("saveNextToVideo", { checked: true }),
    asrBackend: createStubElement("asrBackend", { value: "faster_whisper" }),
    asrPreset: createStubElement("asrPreset", { value: "accurate_v3" }),
    bilingualCheck: createStubElement("bilingualCheck", { checked: true }),
    applyAudioFilter: createStubElement("applyAudioFilter", { checked: true }),
    hallucinationFilter: createStubElement("hallucinationFilter", { checked: true }),
    enableDiarization: createStubElement("enableDiarization", { checked: false }),
    diarizationMode: createStubElement("diarizationMode", { value: "gender_fixed" }),
    startSec: createStubElement("startSec", { value: "" }),
    durationSec: createStubElement("durationSec", { value: "" }),
    batchGlossary: createStubElement("batchGlossary", { value: "" }),
    batchAutoGlossary: createStubElement("batchAutoGlossary", { checked: true }),
    batchReflectionPass: createStubElement("batchReflectionPass", { checked: true }),
    batchSelectiveReflection: createStubElement("batchSelectiveReflection", { checked: true }),
    muxVideoCheck: createStubElement("muxVideoCheck", { checked: false }),
    muxContainerSelect: createStubElement("muxContainerSelect", { value: "auto" }),
  };
  const modeBtns = ["asr", "sidecar", "hardsub_ocr"].map((m) =>
    createStubElement(`mode_${m}`, {
      dataset: { batchSourceMode: m },
      classes: m === "asr" ? ["batch-source-mode-btn", "is-active"] : ["batch-source-mode-btn"],
    })
  );

  const code = fs.readFileSync(
    path.resolve(__dirname, "..", "ui", "modules", "batch-studio.js"),
    "utf8"
  );
  const ctx = {
    window: {},
    document: {
      querySelectorAll: (sel) =>
        sel.includes("batch-source-mode-btn") ? modeBtns : [],
    },
    el: (id) => elems[id] || null,
    state: { localLlmModel: "gemma-3-12b", presets: {} },
    savePlayerSettings: () => {},
    updatePlayerSettingSummary: () => {},
    syncLangProfileButtons: () => {},
    syncTranslationProfileButtons: () => {},
    renderBatchQueueUI: () => {},
    setTimeout,
    clearTimeout,
  };
  vm.createContext(ctx);
  vm.runInContext(code, ctx);
  return { ctx, elems, modeBtns };
}

test("setBatchSourceMode toggles hardsub OCR UI and hides ASR-only sections", () => {
  const { ctx, elems, modeBtns } = loadBatchStudioHarness();
  assert.equal(ctx.getBatchSourceMode(), "asr");

  ctx.setBatchSourceMode("hardsub_ocr");
  assert.equal(elems.batchPreferHardsubOcr.checked, true);
  assert.equal(elems.batchPreferSubtitles.checked, false);
  assert.equal(elems.batchHardsubBandRow.classList.contains("hidden"), false);
  assert.equal(elems.batchLangPresetGroup.classList.contains("hidden"), true);
  assert.equal(elems.batchAsrPresetField.classList.contains("hidden"), true);
  assert.equal(elems.batchAsrBackendField.classList.contains("hidden"), true);
  assert.equal(elems.batchAsrAdvancedToggles.classList.contains("hidden"), true);
  assert.equal(elems.startBtn.textContent, "하드섭 OCR · 번역 시작");
  assert.equal(modeBtns[2].classList.contains("is-active"), true);

  ctx.setBatchSourceMode("asr");
  assert.equal(elems.batchPreferHardsubOcr.checked, false);
  assert.equal(elems.batchHardsubBandRow.classList.contains("hidden"), true);
  assert.equal(elems.batchLangPresetGroup.classList.contains("hidden"), false);
  assert.equal(elems.startBtn.textContent, "자막 생성 시작");
});

test("buildBatchJobPayload supports forcePassthrough without mutating translatorBackend", () => {
  const { ctx, elems } = loadBatchStudioHarness();
  ctx.setBatchSourceMode("hardsub_ocr");
  const rawPayload = ctx.buildBatchJobPayload("demo.mp4", ["smi"], { forcePassthrough: true });
  assert.equal(rawPayload.translator_backend, "passthrough");
  assert.equal(rawPayload.prefer_hardsub_ocr, true);
  assert.equal(rawPayload.hardsub_band, "bottom_line");
  assert.equal(rawPayload.bilingual, false);
  assert.equal(rawPayload.auto_glossary, false);
  assert.equal(rawPayload.selective_reflection, false);
  assert.equal(elems.translatorBackend.value, "llm_local");

  const normalPayload = ctx.buildBatchJobPayload("demo.mp4", ["smi"], { forcePassthrough: false });
  assert.equal(normalPayload.auto_glossary, true);
  assert.equal(normalPayload.selective_reflection, true);
});
