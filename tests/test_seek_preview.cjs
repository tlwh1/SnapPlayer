const test = require("node:test");
const assert = require("node:assert/strict");

const { createController } = require("../ui/modules/seek-preview.js");

function makeHarness({ isYouTube = false, imageCtor = null, fetchImpl = null } = {}) {
  const state = {
    liveStoryboard: null,
    liveStoryboardPollTimer: null,
    liveStoryboardToken: 0,
    liveVideoPath: "sample.mp4",
    liveDurationSec: 120,
  };
  const ctrl = createController({
    state,
    el: (id) => (id === "liveVideo" ? { duration: 120 } : null),
    isYouTubeUrl: () => isYouTube,
    imageCtor,
    fetchImpl,
  });
  return { state, ctrl };
}

test("resolveSeekStoryboardTile computes sprite coordinates and clamps portrait frame height to 132px", () => {
  const { state, ctrl } = makeHarness();
  const landscape = ctrl.setLiveStoryboardSpec(
    {
      frame_width: 160,
      frame_height: 90,
      sheets: [
        {
          url: "/sb0.jpg",
          start_sec: 0,
          end_sec: 100,
          cols: 5,
          rows: 2,
          count: 10,
        },
      ],
    },
    "sample.mp4",
  );
  assert.ok(landscape);
  // t=55 -> localRatio=0.55 -> frameIdx=5 -> col=0, row=1
  const tile = ctrl.resolveSeekStoryboardTile(55);
  assert.equal(tile.ready, true);
  assert.equal(tile.cardW, 176);
  assert.equal(tile.cardH, 99);
  assert.equal(tile.bgSize, "880px auto");
  assert.equal(tile.bgPos, "-0px -99px");

  // 세로 영상(9:16)은 카드 높이를 132px 이하로 제한하고 너비를 비율 축소
  ctrl.setLiveStoryboardSpec(
    {
      frame_width: 90,
      frame_height: 160,
      sheets: [{ url: "/portrait.jpg", start_sec: 0, end_sec: 60, cols: 4, rows: 1, count: 4 }],
    },
    "portrait.mp4",
  );
  state.liveVideoPath = "portrait.mp4";
  const portraitTile = ctrl.resolveSeekStoryboardTile(30);
  assert.equal(portraitTile.ready, true);
  assert.equal(portraitTile.cardH, 132);
  assert.ok(portraitTile.cardW >= 76 && portraitTile.cardW < 100);
});

test("setupLiveStoryboardForMedia invalidates stale requests and clears pending poll timers on media switch", async () => {
  const fetchUrls = [];
  const fakeImages = [];
  class FakeImage {
    constructor() {
      this.onload = null;
      this.onerror = null;
      this._src = "";
      fakeImages.push(this);
    }
    set src(val) {
      this._src = val;
    }
  }
  const { state, ctrl } = makeHarness({
    imageCtor: FakeImage,
    fetchImpl: async (url) => {
      fetchUrls.push(url);
      return { ok: true, json: async () => ({ status: "generating" }) };
    },
  });

  state.liveVideoPath = "first.mp4";
  ctrl.setupLiveStoryboardForMedia("first.mp4", null);
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(fetchUrls.length, 1);
  assert.ok(state.liveStoryboardPollTimer !== null);

  state.liveVideoPath = "second.mp4";
  ctrl.setupLiveStoryboardForMedia("second.mp4", {
    storyboard: {
      frame_width: 160,
      frame_height: 90,
      sheets: [{ url: "/second.jpg", start_sec: 0, end_sec: 30, cols: 3, rows: 1, count: 3 }],
    },
  });
  assert.equal(state.liveStoryboardPollTimer, null);
  assert.equal(state.liveStoryboardToken, 2);

  let loadedFired = 0;
  const pendingTile = ctrl.resolveSeekStoryboardTile(10, () => {
    loadedFired += 1;
  });
  assert.deepEqual(pendingTile, { ready: false });
  assert.equal(fakeImages.length, 1);
  fakeImages[0].onload();
  assert.equal(loadedFired, 1);
  const readyTile = ctrl.resolveSeekStoryboardTile(10);
  assert.equal(readyTile.ready, true);
});
