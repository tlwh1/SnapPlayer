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
