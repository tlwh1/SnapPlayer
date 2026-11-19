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
