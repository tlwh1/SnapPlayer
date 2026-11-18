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
