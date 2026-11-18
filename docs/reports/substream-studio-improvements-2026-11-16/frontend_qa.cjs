/* Isolated browser QA: real frontend, read-only live APIs, synthetic session events.
   All non-GET API calls are intercepted in this fresh context. No live job is started. */
const { chromium } = require('playwright');
const fs = require('node:fs/promises');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const assert = require('node:assert/strict');

async function main() {
  const out = __dirname;
  const assets = path.join(out, 'assets');
  await fs.mkdir(assets, { recursive: true });
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' });
  const page = await context.newPage();
  const errors = [], consoleWarnings = [], blockedWrites = [], checks = {};
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', m => { if (['warning', 'error'].includes(m.type())) consoleWarnings.push({ type: m.type(), text: m.text().slice(0, 500) }); });
  const json = (route, obj) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(obj) });
  const cues = [
    { index: 1, start_sec: 0.3, end_sec: 5.0, source_text: 'This is a synthetic frontend review fixture.', translated_text: '프런트 검증을 위한 합성 자막입니다.', source_lang: 'en', target_lang: 'ko', speaker: 'S1', speaker_gender: 'female', voice_id: 'F1', tier: 'final' },
    { index: 2, start_sec: 6.0, end_sec: 11.0, source_text: 'Subtitles should stay editable after seeking.', translated_text: '장면을 이동한 뒤에도 자막을 수정할 수 있어야 합니다.', source_lang: 'en', target_lang: 'ko', speaker: 'S2', speaker_gender: 'male', voice_id: 'M1', tier: 'refined' },
    { index: 3, start_sec: 12.0, end_sec: 18.0, source_text: 'No private media or AI model is used here.', translated_text: '개인 영상이나 AI 모델을 사용하지 않은 화면 검증입니다.', source_lang: 'en', target_lang: 'ko', speaker: 'S1', speaker_gender: 'female', voice_id: 'F1', tier: 'final' },
  ];
  const syntheticRequests = [];
  const smallModel = 'mradermacher/translategemma-4b-it-GGUF';
  let smallInstalled = false;
  await page.route('**/api/**', async route => {
    const req = route.request(), url = new URL(req.url());
    if (url.pathname === '/api/models' && req.method() === 'GET') {
      const response = await route.fetch();
      const body = await response.json();
      const model = body.models.find(m => m.model_id === smallModel);
      assert.ok(model, '4B catalog entry exists');
      Object.assign(model, { installed: smallInstalled, installed_gb: smallInstalled ? 2.6 : 0, download_state: smallInstalled ? 'completed' : null });
      return json(route, body);
    }
    if (url.pathname === '/api/models/download' && req.method() === 'POST') {
      blockedWrites.push({ method: req.method(), path: url.pathname });
      assert.equal(req.postDataJSON().model_id, smallModel);
      smallInstalled = true;
      return json(route, { ok: true });
    }
    if (url.pathname === '/api/player/recent') return json(route, { items: [] });
    if (url.pathname === '/api/player/sessions' && req.method() === 'POST') {
      syntheticRequests.push({ path: url.pathname, body: req.postDataJSON() });
      return json(route, { session_id: 'review-synthetic', status: 'completed', duration_sec: 20, buffer_mode: 'full', lookahead_sec: 0, saved_bytes: 0 });
    }
    if (url.pathname === '/api/player/sessions/review-synthetic/stream') {
      const snapshot = { type: 'session_snapshot', session_id: 'review-synthetic', status: 'completed', duration_sec: 20, segments: cues, covered_intervals: [{ start_sec: 0, end_sec: 20 }], buffer_percent: 100, buffered_ahead_sec: 20, message: '합성 프런트 검증 자막 3개 준비 완료' };
      return route.fulfill({ status: 200, contentType: 'text/event-stream', headers: { 'Cache-Control': 'no-cache' }, body: `data: ${JSON.stringify(snapshot)}\n\n` });
    }
    if (url.pathname.startsWith('/api/media/preview/status')) return json(route, { state: 'ready', mode: 'direct' });
    if (url.pathname === '/api/media/preview') {
      const video = await fs.readFile(path.join(assets, 'review-fixture.mp4'));
      const range = req.headers()['range'];
      if (range) {
        const match = /bytes=(\d+)-(\d*)/.exec(range);
        const start = Number(match?.[1] || 0), end = Math.min(video.length - 1, match?.[2] ? Number(match[2]) : video.length - 1);
        return route.fulfill({ status: 206, contentType: 'video/mp4', headers: { 'Content-Range': `bytes ${start}-${end}/${video.length}`, 'Accept-Ranges': 'bytes' }, body: video.subarray(start, end + 1) });
      }
      return route.fulfill({ status: 200, contentType: 'video/mp4', headers: { 'Accept-Ranges': 'bytes' }, body: video });
    }
    if (req.method() !== 'GET') {
      blockedWrites.push({ method: req.method(), path: url.pathname });
      if (url.pathname.endsWith('/segments')) return json(route, { ok: true, updated: 1, segments: cues });
      if (url.pathname.endsWith('/seek')) return json(route, { ok: true, already_covered: true, position_sec: 6, status: 'completed', covered_intervals: [{ start_sec: 0, end_sec: 20 }] });
      return json(route, { ok: true });
    }
    return route.continue();
  });

  try {
    await page.goto('http://127.0.0.1:4900/', { waitUntil: 'networkidle' });
    await page.locator('#playerLocalLlmModel option').filter({ hasText: 'TranslateGemma 4B' }).waitFor({ state: 'attached' });
    checks.liveFrontendLoaded = await page.title();
    await page.screenshot({ path: path.join(assets, 'studio-desktop.jpg'), type: 'jpeg', quality: 80 });
    await page.locator('#playerStartBtn').click();
    await page.locator('#appDialogModal:not(.hidden)').waitFor();
    checks.emptyInputValidation = await page.locator('#appDialogMessage').innerText();
    await page.locator('#appDialogConfirmBtn').click();

    await page.locator('#tabSettingsBtn').click();
    checks.settingsVisible = await page.locator('#settingsWorkspace').isVisible();
    checks.translationBackends = await page.locator('#playerTranslatorBackend option').allTextContents();
    checks.localModelSelectors = await page.locator('#settingsWorkspace select').evaluateAll(els => els.filter(e => /model/i.test(e.id)).map(e => ({ id: e.id, visible: !!e.getBoundingClientRect().width })));
    await page.screenshot({ path: path.join(assets, 'studio-settings.jpg'), type: 'jpeg', quality: 80 });
    checks.smallModelUnavailableBeforeDownload = await page.locator(`#playerLocalLlmModel option[value='${smallModel}']`).isDisabled();
    assert.equal(checks.smallModelUnavailableBeforeDownload, true);
    await page.locator('#playerLocalModelsBtn').click();
    await page.locator('#modelManagerList').filter({ hasText: 'TranslateGemma 4B' }).waitFor();
    checks.modelModalFocusOnOpen = await page.evaluate(() => ({ activeId: document.activeElement.id, insideModal: document.getElementById('modelManagerModal').contains(document.activeElement), role: document.getElementById('modelManagerModal').getAttribute('role'), ariaModal: document.getElementById('modelManagerModal').getAttribute('aria-modal') }));
    await page.keyboard.press('Tab');
    checks.modelModalFocusAfterTab = await page.evaluate(() => ({ activeId: document.activeElement.id, insideModal: document.getElementById('modelManagerModal').contains(document.activeElement) }));
    assert.equal(checks.modelModalFocusOnOpen.insideModal, true);
    assert.equal(checks.modelModalFocusAfterTab.insideModal, true);
    await page.locator('.model-card').filter({ hasText: smallModel }).getByRole('button', { name: '다운로드' }).click();
    await page.waitForFunction(id => !document.querySelector(`#playerLocalLlmModel option[value='${id}']`).disabled, smallModel);
    await page.screenshot({ path: path.join(assets, 'studio-models.jpg'), type: 'jpeg', quality: 80 });
    await page.keyboard.press('Escape');
    checks.modalEscapeCloses = await page.locator('#modelManagerModal').evaluate(e => e.classList.contains('hidden'));
    checks.modelModalRestoresFocus = await page.evaluate(() => document.activeElement.id === 'playerLocalModelsBtn');
    assert.equal(checks.modalEscapeCloses, true);
    assert.equal(checks.modelModalRestoresFocus, true);
    await page.locator('#playerLocalLlmModel').selectOption(smallModel);
    checks.batchSharesSelectedModel = await page.locator('#batchLocalLlmModel').inputValue();
    assert.equal(checks.batchSharesSelectedModel, smallModel);
    checks.smallModelHint = await page.locator('#playerLocalModelHint').innerText();
    await page.reload({ waitUntil: 'networkidle' });
    await page.waitForFunction(id => document.querySelector('#playerLocalLlmModel').value === id, smallModel);
    checks.smallModelPersistsAfterReload = await page.locator('#playerLocalLlmModel').inputValue();
    assert.equal(checks.smallModelPersistsAfterReload, smallModel);
    await page.locator('#tabSettingsBtn').click();
    await page.screenshot({ path: path.join(assets, 'studio-settings.jpg'), type: 'jpeg', quality: 85 });
    await page.locator('#tabBatchBtn').click();
    checks.batchVisible = await page.locator('#batchWorkspace').isVisible();
    await page.locator('#tabPlayerBtn').click();
    checks.tabsAria = await page.locator('.mode-tabs button').evaluateAll(els => els.map(e => ({ id: e.id, role: e.getAttribute('role'), selected: e.getAttribute('aria-selected') })));

    await page.setViewportSize({ width: 390, height: 844 });
    checks.mobile = await page.evaluate(() => {
      const msg = document.getElementById('liveStatusMessage').getBoundingClientRect();
      const hud = document.getElementById('livePlayerHud').getBoundingClientRect();
      return { viewport: innerWidth, documentWidth: document.documentElement.scrollWidth, statusMessage: { width: msg.width, height: msg.height }, hud: { left: hud.left, right: hud.right }, overflowingControls: [...document.querySelectorAll('#livePlayerHud button')].filter(e => e.getBoundingClientRect().right > innerWidth).map(e => e.id) };
    });
    assert.ok(checks.mobile.statusMessage.width > 200);
    assert.ok(checks.mobile.statusMessage.height < 90);
    assert.equal(checks.mobile.documentWidth, checks.mobile.viewport);
    assert.deepEqual(checks.mobile.overflowingControls, []);
    await page.screenshot({ path: path.join(assets, 'studio-mobile.jpg'), type: 'jpeg', quality: 85, fullPage: true });

    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.locator('#playerVideoPath').fill('review-fixture.mp4');
    await page.locator('#playerStartBtn').click();
    await page.locator('#liveTranscriptWrap .transcript-card').nth(2).waitFor();
    await page.waitForFunction(() => document.getElementById('liveVideo').readyState >= 2);
    await page.locator('#liveVideo').evaluate(v => { v.pause(); v.currentTime = 1.0; });
    await page.locator('#liveTranscriptWrap .ko-editor').first().click();
    await page.locator('#liveTranscriptWrap .ko-editor').first().fill('화면에서 수정한 합성 검증 문장입니다.');
    await page.locator('#liveTranscriptWrap .ko-editor').first().press('Enter');
    checks.syntheticCueCount = await page.locator('#liveTranscriptWrap .transcript-card').count();
    checks.syntheticEdited = await page.locator('#liveTranscriptWrap .transcript-card').first().getAttribute('data-user-edited');
    checks.syntheticExportEnabled = await page.locator('#playerExportMenuBtn').isEnabled();
    await page.locator('#liveTranscriptWrap .transcript-card').nth(1).locator('.time-btn').click();
    await page.waitForFunction(() => document.getElementById('liveVideo').currentTime >= 5.8, null, { timeout: 3000 });
    checks.syntheticSeekTime = await page.locator('#liveVideo').evaluate(v => v.currentTime);
    await page.locator('#liveVideo').evaluate(v => v.pause());
    await page.waitForFunction(() => document.getElementById('liveHudTime').textContent.startsWith('00:06'), null, { timeout: 3000 });
    await page.screenshot({ path: path.join(assets, 'studio-synthetic-cues.jpg'), type: 'jpeg', quality: 85 });
    checks.noActualSessionCreated = syntheticRequests.length === 1;
    checks.sessionRequestedModel = syntheticRequests[0].body.translator_model;
    assert.equal(checks.sessionRequestedModel, smallModel);
    assert.equal(errors.length, 0);
    assert.equal(checks.syntheticCueCount, 3);
    assert.equal(checks.syntheticEdited, '1');
    assert.equal(checks.syntheticExportEnabled, true);
    assert.ok(checks.syntheticSeekTime >= 5.9 && checks.syntheticSeekTime < 8);
    const result = { scope: 'Real app DOM/assets and read-only API responses; synthetic session/SSE/media/edit/seek data. Model install/download state is simulated (no model download). No ASR/LLM/TTS inference. Every non-GET API request intercepted.', checks, pageErrors: errors, consoleWarnings, interceptedWrites: blockedWrites, screenshots: ['studio-desktop.jpg', 'studio-settings.jpg', 'studio-models.jpg', 'studio-mobile.jpg', 'studio-synthetic-cues.jpg'] };
    await fs.writeFile(path.join(out, 'frontend-evidence.json'), JSON.stringify(result, null, 2));
    console.log(JSON.stringify(result, null, 2));
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
