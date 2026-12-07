const { test } = require('node:test');
const assert = require('node:assert/strict');
const audio = require('../ui/player-audio.js');

test('ordinary playback preserves the user preference and old mute links unlock', () => {
  const saved = { muted: false, volume: 0.6 };
  assert.deepEqual(audio.initialPreferences(audio.readLaunch('http://localhost/'), saved), saved);
  assert.equal(audio.initialPreferences(audio.readLaunch('http://localhost/'), { muted: true, volume: 0.4 }).muted, true);
  assert.deepEqual(audio.initialPreferences(audio.readLaunch('http://localhost/'), { muted: false, volume: 0 }), { muted: false, volume: 0.8 });
  const legacy = audio.readLaunch('http://localhost/?mute=1&other=value#player');
  assert.equal(legacy.cleanUrl, '/?other=value#player');
  assert.deepEqual(audio.initialPreferences(legacy, { muted: true, volume: 0 }), { muted: false, volume: 0.8 });
});

test('development mute is an initial preference and cannot lock either track', () => {
  const launch = audio.readLaunch('http://localhost/?dev=1&mute=1');
  assert.equal(launch.development, true);
  assert.equal(launch.cleanUrl, '/');
  const video = {
    ...audio.initialPreferences(launch, { muted: false, volume: 0.6 }),
    currentTime: 12, playbackRate: 1, paused: true,
  };
  const paired = { currentTime: 12, paused: true };
  assert.equal(video.muted, true);
  audio.syncPaired(video, paired);
  assert.equal(paired.muted, true);
  audio.toggle(video);
  for (let i = 0; i < 5; i++) audio.syncPaired(video, paired);
  assert.equal(video.muted, false);
  assert.equal(paired.muted, false);
  assert.equal(paired.volume, 0.6);
  // The native video control is also allowed to unmute.
  video.muted = true;
  video.muted = false;
  audio.syncPaired(video, paired);
  assert.equal(paired.muted, false);
});

test('pause and seek settle small clock offsets without repeated playback seeks', () => {
  const video = { muted: false, volume: 1, currentTime: 273.058, playbackRate: 1.25, paused: true };
  const paired = { currentTime: 273.247, paused: true };
  audio.syncPaired(video, paired, false, true);
  assert.equal(paired.currentTime, video.currentTime);
  assert.equal(paired.playbackRate, 1.25);
  paired.currentTime = 273.1;
  audio.syncPaired(video, paired);
  assert.equal(paired.currentTime, 273.1);
  video.volume = 0;
  audio.toggle(video);
  audio.syncPaired(video, paired);
  assert.equal(paired.volume, 0.8);
  assert.equal(paired.muted, false);
});

test('forcePlay triggers paired audio playback even before readyState reaches HAVE_CURRENT_DATA', () => {
  let playCalls = 0;
  const video = { muted: false, volume: 0.9, currentTime: 5, playbackRate: 1, paused: false, ended: false };
  const paired = {
    currentTime: 5,
    paused: true,
    readyState: 0,
    play() {
      playCalls += 1;
      this.paused = false;
      return Promise.resolve();
    },
  };
  audio.syncPaired(video, paired, true, false);
  assert.equal(playCalls, 1);
  assert.equal(paired.paused, false);
});

test('paired audio waits until video reaches HAVE_FUTURE_DATA to prevent double start', () => {
  let playCalls = 0;
  let pauseCalls = 0;
  const video = {
    muted: false,
    volume: 1,
    currentTime: 0,
    playbackRate: 1,
    paused: false,
    ended: false,
    readyState: 0,
  };
  const paired = {
    currentTime: 0,
    paused: false,
    readyState: 4,
    play() {
      playCalls += 1;
      this.paused = false;
      return Promise.resolve();
    },
    pause() {
      pauseCalls += 1;
      this.paused = true;
    },
  };
  audio.syncPaired(video, paired, true, false);
  assert.equal(playCalls, 0);
  assert.equal(pauseCalls, 1);
  assert.equal(paired.paused, true);

  video.readyState = 3;
  audio.syncPaired(video, paired, true, true);
  assert.equal(playCalls, 1);
  assert.equal(paired.paused, false);
});

test('adjustVolume steps cleanly, clamps 0..1, and unmutes on positive delta', () => {
  const video = { muted: false, volume: 0.65 };
  assert.deepEqual(audio.adjustVolume(video, 0.05), { volume: 0.7, muted: false, percent: 70 });
  assert.deepEqual(audio.adjustVolume(video, 0.5), { volume: 1, muted: false, percent: 100 });
  assert.deepEqual(audio.adjustVolume(video, -0.95), { volume: 0.05, muted: false, percent: 5 });
  assert.deepEqual(audio.adjustVolume(video, -0.05), { volume: 0, muted: true, percent: 0 });
  assert.deepEqual(audio.adjustVolume(video, -0.05), { volume: 0, muted: true, percent: 0 });
  assert.deepEqual(audio.adjustVolume(video, 0.05), { volume: 0.05, muted: false, percent: 5 });
});

function createMockEventVideo(initialPaused = false) {
  const listeners = new Map();
  let playCalls = 0;
  return {
    paused: initialPaused,
    ended: false,
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    emit(type) {
      for (const fn of listeners.get(type) || []) fn();
    },
    play() {
      playCalls += 1;
      this.paused = false;
      this.emit('play');
      return Promise.resolve();
    },
    getPlayCalls() {
      return playCalls;
    },
  };
}

test('bindPipPlaybackGuard restores playback when browser auto-pauses on PiP exit (X close or post-leave)', () => {
  let now = 1000;
  const scheduled = [];
  let restoredCalls = 0;
  const video = createMockEventVideo(false);
  const guard = audio.bindPipPlaybackGuard(video, {
    nowFn: () => now,
    scheduleFn: (fn, ms) => scheduled.push({ fn, ms }),
    onExitRestored: () => {
      restoredCalls += 1;
    },
  });

  // 1) PiP 창 X 닫기: pause 직후 50ms 내 leavepictureinpicture 발생 -> 자동 재생 복원
  video.emit('enterpictureinpicture');
  now += 500;
  video.paused = true;
  video.emit('pause');
  now += 50;
  video.emit('leavepictureinpicture');
  assert.equal(video.paused, false);
  assert.equal(video.getPlayCalls(), 1);
  assert.ok(restoredCalls >= 1);

  // 2) leavepictureinpicture 직후 지연 pause 발생 시에도 guard 가 자동 복원
  now += 20;
  video.paused = true;
  video.emit('pause');
  while (scheduled.length) {
    const job = scheduled.shift();
    job.fn();
  }
  assert.equal(video.paused, false);
  assert.ok(video.getPlayCalls() >= 2);
});

test('bindPipPlaybackGuard preserves intentional pause made inside PiP before exit', () => {
  let now = 2000;
  const video = createMockEventVideo(false);
  audio.bindPipPlaybackGuard(video, {
    nowFn: () => now,
    scheduleFn: () => {},
  });

  // PiP 내부에서 사용자가 직접 일시정지 후 2초 뒤 PiP 종료 -> 일시정지 유지
  video.emit('enterpictureinpicture');
  now += 300;
  video.paused = true;
  video.emit('pause');
  now += 2000;
  video.emit('leavepictureinpicture');
  assert.equal(video.paused, true);
  assert.equal(video.getPlayCalls(), 0);
});

test('syncPaired pauses paired audio unconditionally before seeking when video is paused', () => {
  const order = [];
  const video = { muted: false, volume: 1, currentTime: 12.5, playbackRate: 1, paused: true, ended: false, readyState: 4 };
  const paired = {
    paused: true,
    _time: 10.0,
    get currentTime() { return this._time; },
    set currentTime(val) { order.push(`seek:${val}`); this._time = val; },
    pause() { order.push('pause'); this.paused = true; },
    play() { order.push('play'); this.paused = false; return Promise.resolve(); },
  };
  audio.syncPaired(video, paired, false, true);
  assert.equal(order[0], 'pause');
  assert.equal(order[1], 'seek:12.5');
});
