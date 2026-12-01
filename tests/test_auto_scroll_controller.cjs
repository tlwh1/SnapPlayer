const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createAutoScrollController } = require('../ui/auto-scroll-controller.js');

function makeFakeClock() {
  let nowMs = 1000;
  let nextId = 1;
  const timers = new Map();

  return {
    now: () => nowMs,
    setTimeout(fn, delay) {
      const id = nextId++;
      timers.set(id, { at: nowMs + delay, every: null, fn });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    setInterval(fn, interval) {
      const id = nextId++;
      timers.set(id, { at: nowMs + interval, every: interval, fn });
      return id;
    },
    clearInterval(id) {
      timers.delete(id);
    },
    advance(ms) {
      const target = nowMs + ms;
      while (true) {
        let earliestId = null;
        let earliestAt = Infinity;
        for (const [id, entry] of timers.entries()) {
          if (entry.at <= target && entry.at < earliestAt) {
            earliestAt = entry.at;
            earliestId = id;
          }
        }
        if (earliestId === null) break;
        const entry = timers.get(earliestId);
        nowMs = entry.at;
        if (entry.every !== null) {
          entry.at = nowMs + entry.every;
        } else {
          timers.delete(earliestId);
        }
        entry.fn();
      }
      nowMs = target;
    },
  };
}

test('ignores programmatic scroll guard and pauses on manual scroll until 5s inactivity', () => {
  const clock = makeFakeClock();
  const states = [];
  let resumeCount = 0;

  const ctrl = createAutoScrollController({
    resumeDelayMs: 5000,
    programmaticGuardMs: 600,
    now: clock.now,
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    setInterval: clock.setInterval,
    clearInterval: clock.clearInterval,
    onStateChange: (snap) => states.push(snap),
    onResume: () => { resumeCount += 1; },
  });

  assert.equal(ctrl.canAutoScroll(), true);

  // 프로그램 스크롤 보호 시간 내 scroll 이벤트는 수동 스크롤로 오인하지 않아야 함
  ctrl.markProgrammaticScroll();
  clock.advance(200);
  assert.equal(ctrl.handleScrollEvent(), false);
  assert.equal(ctrl.canAutoScroll(), true);

  // 사용자가 직접 스크롤하면 일시 수동 모드로 전환되고 5초 카운트다운 시작
  assert.equal(ctrl.notifyManualScroll(), true);
  assert.equal(ctrl.canAutoScroll(), false);
  assert.equal(ctrl.getSnapshot().paused, true);
  assert.equal(ctrl.getSnapshot().remainingSec, 5);

  // 3초 뒤 다시 수동 스크롤하면 타이머가 5초로 재연장됨
  clock.advance(3000);
  assert.equal(ctrl.getSnapshot().remainingSec, 2);
  ctrl.notifyManualScroll();
  assert.equal(ctrl.getSnapshot().remainingSec, 5);

  // 4초 경과 시 아직 수동 모드, 5초 도달 시 자동 스크롤 복귀
  clock.advance(4000);
  assert.equal(ctrl.canAutoScroll(), false);
  clock.advance(1000);
  assert.equal(ctrl.canAutoScroll(), true);
  assert.equal(ctrl.getSnapshot().paused, false);
  assert.equal(ctrl.getSnapshot().resumeNoticeVisible, true);
  assert.equal(resumeCount, 1);

  // 1.4초 후 복귀 완료 배지 자동 숨김
  clock.advance(1500);
  assert.equal(ctrl.getSnapshot().resumeNoticeVisible, false);
  assert.ok(states.length >= 4);
});

test('disabling checkbox cancels pending auto-resume and immediate resume works', () => {
  const clock = makeFakeClock();
  let resumeCount = 0;

  const ctrl = createAutoScrollController({
    resumeDelayMs: 5000,
    now: clock.now,
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    setInterval: clock.setInterval,
    clearInterval: clock.clearInterval,
    onResume: () => { resumeCount += 1; },
  });

  ctrl.notifyManualScroll();
  assert.equal(ctrl.getSnapshot().paused, true);

  // 배지 클릭 등으로 즉시 복귀
  ctrl.resumeNow();
  assert.equal(ctrl.canAutoScroll(), true);
  assert.equal(resumeCount, 1);

  // 수동 스크롤 도중 사용자가 자동 스크롤 체크박스를 끄면 자동 복귀하지 않음
  ctrl.notifyManualScroll();
  ctrl.setEnabled(false);
  clock.advance(6000);
  assert.equal(ctrl.canAutoScroll(), false);
  assert.equal(ctrl.notifyManualScroll(), false);
  assert.equal(resumeCount, 1);
});

test('resumeNow protects long smooth-scroll tail frames and wheel cancels guard immediately', () => {
  const clock = makeFakeClock();
  const ctrl = createAutoScrollController({
    resumeDelayMs: 5000,
    programmaticGuardMs: 650,
    now: clock.now,
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    setInterval: clock.setInterval,
    clearInterval: clock.clearInterval,
  });

  ctrl.notifyManualScroll();
  assert.equal(ctrl.getSnapshot().paused, true);

  // resumeNow 직후 장거리 smooth scroll 중 900ms 시점까지 발생하는 scroll 이벤트는 수동 스크롤로 오인하지 않아야 함
  ctrl.resumeNow({ showNotice: true, triggerScroll: true });
  clock.advance(900);
  assert.equal(ctrl.handleScrollEvent(), false);
  assert.equal(ctrl.canAutoScroll(), true);

  // 반면 사용자가 직접 wheel 조작으로 notifyManualScroll을 호출하면 보호 중이라도 즉시 일시 수동 모드로 전환됨
  assert.equal(ctrl.notifyManualScroll(), true);
  assert.equal(ctrl.getSnapshot().paused, true);
  assert.equal(ctrl.canAutoScroll(), false);

  // scrollend 후 짧은 tail 보호 동작 검증
  ctrl.resumeNow({ showNotice: true, triggerScroll: true });
  ctrl.clearProgrammaticScroll(120);
  clock.advance(80);
  assert.equal(ctrl.handleScrollEvent(), false);
  clock.advance(100);
  assert.equal(ctrl.handleScrollEvent(), true);
  assert.equal(ctrl.getSnapshot().paused, true);
});

test('requireManualIntent ignores layout/resize/tab-switch scroll events and only pauses on intentional user scroll', () => {
  const clock = makeFakeClock();
  const ctrl = createAutoScrollController({
    resumeDelayMs: 5000,
    programmaticGuardMs: 600,
    requireManualIntent: true,
    manualIntentHoldTimeoutMs: 1200,
    now: clock.now,
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    setInterval: clock.setInterval,
    clearInterval: clock.clearInterval,
  });

  // 1) 의도적 입력(휠/스크롤바/터치/키보드) 없이 발생한 scroll 이벤트(리사이즈·탭전환·스크롤 앵커링)는 무시됨
  assert.equal(ctrl.handleScrollEvent(), false);
  assert.equal(ctrl.canAutoScroll(), true);
  assert.equal(ctrl.getSnapshot().paused, false);

  // 2) 스크롤바 드래그 시작(hold: true) 후 scroll 발생 시 수동 스크롤 모드 진입
  assert.equal(ctrl.armManualIntent(800, { hold: true }), true);
  clock.advance(100);
  assert.equal(ctrl.handleScrollEvent(), true);
  assert.equal(ctrl.getSnapshot().paused, true);

  // 드래그를 놓은 뒤 tailMs(250ms)가 지나면 의도 상태가 자동 해제됨
  ctrl.releaseManualIntent(250);
  clock.advance(300);
  assert.equal(ctrl.isManualIntentActive(), false);

  // 5초 뒤 자동 복귀 후, 다시 의도 없는 scroll 이벤트가 와도 수동 알림이 뜨지 않음
  clock.advance(5000);
  assert.equal(ctrl.canAutoScroll(), true);
  assert.equal(ctrl.handleScrollEvent(), false);
  assert.equal(ctrl.getSnapshot().paused, false);

  // 3) 키보드/트랙 클릭 의도(450ms) 중 레이아웃 리사이즈 억제가 걸리면 일시 차단됨
  ctrl.armManualIntent(450);
  ctrl.suppressScrollDetection(650);
  assert.equal(ctrl.handleScrollEvent(), false);
  assert.equal(ctrl.getSnapshot().paused, false);

  // 반면 직접 휠/터치(notifyManualScroll)는 레이아웃 억제 중에도 즉시 수동 전환됨
  assert.equal(ctrl.notifyManualScroll(), true);
  assert.equal(ctrl.getSnapshot().paused, true);
});

test('overlay controller keeps tracking active segment for feed auto-scroll even when video subtitle overlay is unchecked', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const vm = require('node:vm');

  const appSrc = fs.readFileSync(path.join(__dirname, '..', 'ui', 'app.js'), 'utf8');
  const fnStart = appSrc.indexOf('function createOverlayController(cfg) {');
  const fnEnd = appSrc.indexOf('\n// ============================================================================\n// 파일 / 결과 로딩', fnStart);
  const altEnd = appSrc.indexOf('\nfunction scrollCardIntoView', fnStart);
  const sliceEnd = fnEnd > fnStart ? fnEnd : (altEnd > fnStart ? altEnd : appSrc.indexOf('\nfunction ', fnStart + 40));
  assert.ok(fnStart >= 0 && sliceEnd > fnStart, 'createOverlayController definition must be located');

  // 중괄호 균형으로 createOverlayController 함수 본문을 정확히 추출
  let depth = 0;
  let endIdx = -1;
  for (let i = appSrc.indexOf('{', fnStart); i < appSrc.length; i += 1) {
    const ch = appSrc[i];
    if (ch === '{') depth += 1;
    else if (ch === '}') {
      depth -= 1;
      if (depth === 0) {
        endIdx = i + 1;
        break;
      }
    }
  }
  assert.ok(endIdx > fnStart);
  const controllerSrc = appSrc.slice(fnStart, endIdx);

  function makeClassList(initial = []) {
    const set = new Set(initial);
    return {
      add: (...cls) => cls.forEach((c) => set.add(c)),
      remove: (...cls) => cls.forEach((c) => set.delete(c)),
      toggle: (c, force) => {
        if (force === undefined) {
          if (set.has(c)) set.delete(c);
          else set.add(c);
        } else if (force) set.add(c);
        else set.delete(c);
      },
      contains: (c) => set.has(c),
    };
  }

  function makeNode(initialClasses = []) {
    return {
      classList: makeClassList(initialClasses),
      className: '',
      dataset: {},
      style: { setProperty: () => {} },
      textContent: '',
      children: [],
      appendChild(child) {
        this.children.push(child);
        if (child && typeof child.textContent === 'string') {
          this.textContent += child.textContent;
        }
      },
      replaceChildren(...nodes) {
        this.children = [];
        this.textContent = '';
        for (const node of nodes) {
          this.appendChild(node);
        }
      },
    };
  }

  const sandbox = {
    OVERLAY_LAYOUT_STORAGE_KEY: 'k1',
    OVERLAY_FULLSCREEN_LAYOUT_STORAGE_KEY: 'k2',
    OVERLAY_DISPLAY_MODES: ['translated', 'source', 'both'],
    loadSavedOverlayLayout: () => ({ scale: 1, bottomPct: null }),
    saveOverlayLayout: () => {},
    loadSavedOverlayMode: () => 'translated',
    saveOverlayMode: () => {},
    findActiveSegmentInList: (list, t) =>
      list.find((s) => t >= s.start_sec && t <= s.end_sec) || null,
    normalizeComparableSubtitleText: (s) => String(s || '').trim().toLowerCase(),
    hasMultipleSpeakers: () => false,
    formatOverlaySpeakerPrefix: () => '',
    speakerColorClass: () => '',
    document: {
      fullscreenElement: null,
      pictureInPictureElement: null,
      createElement: () => makeNode(),
      createTextNode: (txt) => ({ textContent: String(txt) }),
    },
    window: {},
    performance: { now: () => 0 },
  };

  vm.runInNewContext(`${controllerSrc}; this.createOverlayController = createOverlayController;`, sandbox);

  const segments = [
    { index: 1, start_sec: 0.0, end_sec: 3.0, source_text: 'Hello', translated_text: '안녕' },
    { index: 2, start_sec: 3.5, end_sec: 6.5, source_text: 'World', translated_text: '세상' },
  ];
  const videoEl = { currentTime: 1.2, paused: false, ended: false, textTracks: [] };
  const overlayEl = makeNode(['hidden']);
  const speakerEl = makeNode(['hidden']);
  const koEl = makeNode();
  const srcEl = makeNode(['hidden']);
  const enabledEl = { checked: false }; // 영상 자막 언체크 상태
  const activeHistory = [];

  const ctrl = sandbox.createOverlayController({
    videoEl,
    overlayEl,
    speakerEl,
    koEl,
    srcEl,
    enabledEl,
    modeStorageKey: 'test.mode',
    getSegments: () => segments,
    isVisible: () => true,
    onActiveSegment: (idx) => activeHistory.push(idx),
  });

  // 1) 영상 자막이 꺼져 있어도 1번 세그먼트가 활성 추적되어야 하고, 오버레이는 숨김 유지
  ctrl.sync();
  assert.equal(activeHistory.at(-1), 1);
  assert.equal(overlayEl.classList.contains('hidden'), true);

  // 2) 다음 세그먼트로 재생 시간이 이동하면 영상 자막이 꺼져 있어도 2번 세그먼트로 활성 이동(자동 스크롤 트리거)
  videoEl.currentTime = 4.2;
  ctrl.sync();
  assert.equal(activeHistory.at(-1), 2);
  assert.equal(overlayEl.classList.contains('hidden'), true);

  // 3) 영상 자막을 다시 체크하면 오버레이가 즉시 표시됨
  enabledEl.checked = true;
  ctrl.sync();
  assert.equal(overlayEl.classList.contains('hidden'), false);
  assert.equal(koEl.textContent, '세상');

  // 4) 영상 자막을 다시 언체크해도 오버레이만 숨겨지고 활성 세그먼트가 null로 리셋되지 않음
  enabledEl.checked = false;
  ctrl.sync();
  assert.equal(overlayEl.classList.contains('hidden'), true);
  assert.equal(activeHistory.at(-1), 2);
});

test('does not auto-resume while media is paused, and automatically resumes when playback starts if enabled', () => {
  const clock = makeFakeClock();
  const states = [];
  let resumeCount = 0;

  const ctrl = createAutoScrollController({
    resumeDelayMs: 5000,
    initialEnabled: true,
    initialMediaPaused: true,
    now: clock.now,
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    setInterval: clock.setInterval,
    clearInterval: clock.clearInterval,
    onStateChange: (snap) => states.push(snap),
    onResume: () => { resumeCount += 1; },
  });

  // 1) 일시정지 상태에서 수동 스크롤해도 5초 후 자동 복귀하지 않고 수동 대기 유지
  assert.equal(ctrl.notifyManualScroll(), true);
  assert.equal(ctrl.getSnapshot().paused, true);
  assert.equal(ctrl.getSnapshot().mediaPaused, true);
  assert.equal(ctrl.getSnapshot().remainingSec, 0);
  assert.equal(ctrl.canAutoScroll(), false);

  clock.advance(15000);
  assert.equal(ctrl.getSnapshot().paused, true);
  assert.equal(ctrl.canAutoScroll(), false);
  assert.equal(resumeCount, 0);

  // 2) 영상 재생이 시작되면 자동 스크롤 체크가 켜져 있으므로 즉시 자동 복귀
  ctrl.setMediaPaused(false);
  assert.equal(ctrl.getSnapshot().mediaPaused, false);
  assert.equal(ctrl.getSnapshot().paused, false);
  assert.equal(ctrl.canAutoScroll(), true);
  assert.equal(ctrl.getSnapshot().resumeNoticeVisible, true);
  assert.equal(resumeCount, 1);

  // 3) 재생 중 수동 스크롤 카운트다운 도중 다시 일시정지하면 카운트다운이 중단되어 스크롤 방해 없음
  assert.equal(ctrl.notifyManualScroll(), true);
  assert.equal(ctrl.getSnapshot().remainingSec, 5);
  clock.advance(2000);
  assert.equal(ctrl.getSnapshot().remainingSec, 3);
  ctrl.setMediaPaused(true);
  assert.equal(ctrl.getSnapshot().paused, true);
  assert.equal(ctrl.getSnapshot().mediaPaused, true);
  assert.equal(ctrl.getSnapshot().remainingSec, 0);

  clock.advance(10000);
  assert.equal(ctrl.getSnapshot().paused, true);
  assert.equal(resumeCount, 1);

  // 4) 자동 스크롤 체크가 꺼져 있을 때 재생을 시작해도 자동으로 이동하지 않음
  ctrl.setEnabled(false);
  ctrl.setMediaPaused(false);
  assert.equal(ctrl.canAutoScroll(), false);
  assert.equal(resumeCount, 1);
});
