const { test } = require("node:test");
const assert = require("node:assert/strict");
const {
  isTooltipEligible,
  promoteElementTitle,
  computeTooltipPosition,
  createTooltipManager,
} = require("../ui/modules/tooltip-manager.js");

function makeNode(tagName = "BUTTON", attrs = {}) {
  const attrMap = new Map(Object.entries(attrs));
  const classes = new Set();
  const children = [];
  const styleProps = new Map();
  const node = {
    nodeType: 1,
    tagName,
    namespaceURI: "http://www.w3.org/1999/xhtml",
    parentNode: null,
    parentElement: null,
    children,
    textContent: "",
    id: attrs.id || "",
    dataset: {},
    style: {
      left: "",
      top: "",
      setProperty(k, v) { styleProps.set(k, v); },
      removeProperty(k) { styleProps.delete(k); },
      getPropertyValue(k) { return styleProps.get(k) || ""; },
    },
    classList: {
      add(...names) { names.forEach((n) => classes.add(n)); },
      remove(...names) { names.forEach((n) => classes.delete(n)); },
      contains(n) { return classes.has(n); },
    },
    getAttribute(k) { return attrMap.has(k) ? attrMap.get(k) : null; },
    setAttribute(k, v) { attrMap.set(k, String(v)); },
    removeAttribute(k) { attrMap.delete(k); },
    hasAttribute(k) { return attrMap.has(k); },
    appendChild(child) {
      child.parentNode = node;
      child.parentElement = node;
      children.push(child);
      return child;
    },
    remove() {
      if (node.parentNode) {
        const idx = node.parentNode.children.indexOf(node);
        if (idx >= 0) node.parentNode.children.splice(idx, 1);
      }
      node.parentNode = null;
      node.parentElement = null;
    },
    contains(other) {
      if (other === node) return true;
      return children.some((c) => c.contains?.(other));
    },
    querySelectorAll(sel) {
      if (sel !== "[title]") return [];
      const res = [];
      const walk = (cur) => {
        for (const c of cur.children) {
          if (c.hasAttribute?.("title")) res.push(c);
          walk(c);
        }
      };
      walk(node);
      return res;
    },
    getBoundingClientRect() {
      return node._rect || { left: 200, top: 200, width: 80, height: 28 };
    },
    offsetWidth: 120,
    offsetHeight: 32,
  };
  return node;
}

test("isTooltipEligible excludes non-UI/native tags and opt-out elements", () => {
  assert.equal(isTooltipEligible(makeNode("BUTTON")), true);
  assert.equal(isTooltipEligible(makeNode("SPAN")), true);
  assert.equal(isTooltipEligible(makeNode("TITLE")), false);
  assert.equal(isTooltipEligible(makeNode("OPTION")), false);
  assert.equal(isTooltipEligible(makeNode("IFRAME")), false);
  assert.equal(isTooltipEligible(makeNode("BUTTON", { "data-native-title": "true" })), false);
  assert.equal(isTooltipEligible(makeNode("BUTTON", { "data-tooltip-disabled": "true" })), false);
});

test("promoteElementTitle moves title attribute to data-tooltip and removes native title", () => {
  const btn = makeNode("BUTTON", { title: "더빙 준비 완료" });
  const promoted = promoteElementTitle(btn);
  assert.equal(promoted, "더빙 준비 완료");
  assert.equal(btn.getAttribute("data-tooltip"), "더빙 준비 완료");
  assert.equal(btn.hasAttribute("title"), false);

  btn.setAttribute("title", "");
  assert.equal(promoteElementTitle(btn), null);
  assert.equal(btn.hasAttribute("data-tooltip"), false);
});

test("computeTooltipPosition flips top->bottom near upper edge and clamps horizontally", () => {
  const topFlip = computeTooltipPosition({
    anchorRect: { left: 100, top: 10, width: 40, height: 24 },
    tooltipSize: { width: 120, height: 32 },
    viewport: { width: 800, height: 600 },
    placement: "top",
  });
  assert.equal(topFlip.placement, "bottom");
  assert.equal(topFlip.top, 10 + 24 + 9);

  const rightEdgeClamp = computeTooltipPosition({
    anchorRect: { left: 760, top: 200, width: 32, height: 24 },
    tooltipSize: { width: 160, height: 32 },
    viewport: { width: 800, height: 600 },
    placement: "top",
  });
  assert.equal(rightEdgeClamp.placement, "top");
  assert.equal(rightEdgeClamp.left, 800 - 160 - 8);
  assert.equal(rightEdgeClamp.arrowLeft, 760 + 16 - rightEdgeClamp.left);

  // When a native WebView2 overlay (blockedRect) sits below a top-bar button, avoid flipping downward into it
  const blockedTopKeep = computeTooltipPosition({
    anchorRect: { left: 260, top: 50, width: 35, height: 34 },
    tooltipSize: { width: 100, height: 28 },
    viewport: { width: 1000, height: 660 },
    placement: "top",
    blockedRect: { left: 24, top: 90, width: 952, height: 550 },
  });
  assert.equal(blockedTopKeep.placement, "top");
  assert.ok(blockedTopKeep.top + 28 <= 88);

  // Multi-line tall tooltip in top-bar falls back sideways (never downwards into blockedRect)
  const blockedSideFallback = computeTooltipPosition({
    anchorRect: { left: 890, top: 50, width: 32, height: 34 },
    tooltipSize: { width: 220, height: 48 },
    viewport: { width: 1000, height: 660 },
    placement: "top",
    blockedRect: { left: 24, top: 90, width: 952, height: 550 },
  });
  assert.equal(blockedSideFallback.placement, "left");
  assert.ok(blockedSideFallback.top + 48 <= 88);
});

test("createTooltipManager manages portal, tone, aria-describedby, fullscreen host, and setThemeTokens", () => {
  const docEl = makeNode("HTML");
  const body = makeNode("BODY");
  const stage = makeNode("DIV", { id: "stage" });
  const btn = makeNode("BUTTON", { title: "재생/일시정지", "data-tooltip-tone": "success" });
  btn._rect = { left: 300, top: 300, width: 40, height: 28 };
  stage.appendChild(btn);
  body.appendChild(stage);
  docEl.appendChild(body);

  const listeners = new Map();
  const fakeDoc = {
    documentElement: docEl,
    body,
    fullscreenElement: null,
    createElement: (tag) => makeNode(tag.toUpperCase()),
    contains: (node) => docEl.contains(node),
    addEventListener(type, fn) { listeners.set(type, fn); },
    removeEventListener(type) { listeners.delete(type); },
  };
  const fakeWin = {
    innerWidth: 1280,
    innerHeight: 720,
    setTimeout,
    clearTimeout,
    addEventListener() {},
    removeEventListener() {},
  };

  const mgr = createTooltipManager({ document: fakeDoc, window: fakeWin });
  mgr.init();

  assert.equal(btn.hasAttribute("title"), false);
  assert.equal(btn.getAttribute("data-tooltip"), "재생/일시정지");

  mgr.show(btn, { immediate: true });
  const portal = body.children.find((c) => c.id === "snapAppTooltip");
  assert.ok(portal, "tooltip portal must be mounted in body");
  assert.equal(portal.classList.contains("is-visible"), true);
  assert.equal(portal.dataset.tone, "success");
  assert.equal(portal.children[0].textContent, "재생/일시정지");
  assert.equal(btn.getAttribute("aria-describedby"), "snapAppTooltip");

  // 전체화면 진입 시 fullscreenElement 내부로 포털 이동
  fakeDoc.fullscreenElement = stage;
  listeners.get("fullscreenchange")?.();
  assert.equal(portal.parentNode, stage);

  // 중앙 테마 토큰 일괄 변경
  mgr.setThemeTokens({ bg: "#101828", radius: "10px" });
  assert.equal(docEl.style.getPropertyValue("--tooltip-bg"), "#101828");
  assert.equal(docEl.style.getPropertyValue("--tooltip-radius"), "10px");

  mgr.hide(true);
  assert.equal(portal.classList.contains("is-visible"), false);
  assert.equal(btn.getAttribute("aria-describedby"), null);

  mgr.destroy();
});
