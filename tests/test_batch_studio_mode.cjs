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
    batchShowSpeakerCheck: createStubElement("batchShowSpeakerCheck", { checked: false }),
    applyAudioFilter: createStubElement("applyAudioFilter", { checked: true }),
    hallucinationFilter: createStubElement("hallucinationFilter", { checked: true }),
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
  assert.equal(normalPayload.enable_speaker_diarization, true);
  assert.equal(normalPayload.speaker_diarization_mode, "gender_fixed");
  assert.equal(normalPayload.include_speaker_labels, false);

  elems.batchShowSpeakerCheck.checked = true;
  const withSpeakerPayload = ctx.buildBatchJobPayload("demo.mp4", ["smi"], { forcePassthrough: false });
  assert.equal(withSpeakerPayload.include_speaker_labels, true);

  const indexHtml = fs.readFileSync(
    path.resolve(__dirname, "..", "ui", "index.html"),
    "utf8"
  );
  assert.match(indexHtml, /<input id="batchShowSpeakerCheck" type="checkbox">/);
});

test("resolveOrUploadDroppedFiles resolves direct local path without uploading and blocks unconfirmed upload on localhost", async () => {
  const code = fs.readFileSync(
    path.resolve(__dirname, "..", "ui", "modules", "batch-studio.js"),
    "utf8"
  );
  const fetchCalls = [];
  let confirmCalls = 0;
  let uploadAttempted = false;
  class FakeXmlHttpRequest {
    open(_method, url) {
      if (String(url).includes("/api/media/upload")) uploadAttempted = true;
    }
    send() {}
  }
  const fakeWindow = {
    location: { hostname: "127.0.0.1" },
    crypto: {
      subtle: {
        digest: async () => new Uint8Array(32).buffer,
      },
    },
  };
  const ctx = {
    window: fakeWindow,
    document: { querySelectorAll: () => [] },
    el: () => null,
    state: { recentServerItems: [] },
    XMLHttpRequest: FakeXmlHttpRequest,
    FormData: class { append() {} },
    fetch: async (url, init) => {
      fetchCalls.push({ url, init });
      const body = JSON.parse(init.body);
      const name = body.items[0].filename;
      if (name === "DLDSS-517.mp4") {
        return {
          ok: true,
          json: async () => ({
            results: [{ found: true, path: "E:\\토렌트\\2D\\DLDSS-517.mp4", filename: "DLDSS-517.mp4" }],
          }),
        };
      }
      return { ok: true, json: async () => ({ results: [{ found: false, path: "", filename: name }] }) };
    },
    showAppConfirm: async () => {
      confirmCalls += 1;
      return false;
    },
    showToast: () => {},
    setTimeout,
    clearTimeout,
  };
  vm.createContext(ctx);
  vm.runInContext(code, ctx);

  const mkFakeFile = (name, size) => ({
    name,
    size,
    slice: () => ({ arrayBuffer: async () => new Uint8Array(16).buffer }),
  });
  const statusEl = { textContent: "" };

  // 1) 원본 경로 탐색 성공 시 업로드 없이 즉시 원본 경로 반환
  const hitRes = await ctx.resolveOrUploadDroppedFiles([mkFakeFile("DLDSS-517.mp4", 7173269771)], null, statusEl);
  assert.equal(hitRes.length, 1);
  assert.equal(hitRes[0].path, "E:\\토렌트\\2D\\DLDSS-517.mp4");
  assert.equal(hitRes[0].direct, true);
  assert.equal(uploadAttempted, false);

  // 2) localhost에서 원본 경로 미확인 + 대용량 파일 -> 확인 거부 시 임시 업로드 차단
  const missRes = await ctx.resolveOrUploadDroppedFiles([mkFakeFile("MISSING-999.mp4", 500 * 1024 * 1024)], null, statusEl);
  assert.equal(missRes.length, 0);
  assert.equal(confirmCalls, 1);
  assert.equal(uploadAttempted, false);
  assert.match(statusEl.textContent, /임시 업로드를 건너뛰었습니다/);
});
