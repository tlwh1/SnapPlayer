(function (root) {
  "use strict";

  const EXCLUDED_TAGS = new Set([
    "HTML",
    "HEAD",
    "BODY",
    "TITLE",
    "SCRIPT",
    "STYLE",
    "IFRAME",
    "OPTION",
    "OPTGROUP",
    "NOSCRIPT",
  ]);

  const VALID_PLACEMENTS = new Set(["top", "bottom", "left", "right"]);

  /**
   * 요소가 테마 커스텀 툴팁 대상인지 판별합니다.
   */
  function isTooltipEligible(node) {
    if (!node || node.nodeType !== 1) return false;
    const tag = String(node.tagName || "").toUpperCase();
    if (!tag || EXCLUDED_TAGS.has(tag)) return false;
    if (node.namespaceURI && node.namespaceURI.includes("svg") && tag === "TITLE") return false;
    if (node.getAttribute?.("data-native-title") === "true") return false;
    if (node.getAttribute?.("data-tooltip-disabled") === "true") return false;
    return true;
  }

  /**
   * 요소의 네이티브 title 속성을 data-tooltip으로 승격하고 title 속성을 제거해
   * 브라우저 기본 OS 툴팁이 표시되지 않도록 합니다.
   */
  function promoteElementTitle(node) {
    if (!isTooltipEligible(node)) return null;
    if (!node.hasAttribute?.("title")) {
      const existing = node.getAttribute?.("data-tooltip");
      return existing ? String(existing) : null;
    }
    const raw = String(node.getAttribute("title") || "");
    node.removeAttribute("title");
    const trimmed = raw.trim();
    if (trimmed) {
      node.setAttribute("data-tooltip", raw);
      return raw;
    }
    node.removeAttribute("data-tooltip");
    return null;
  }

  /**
   * 앵커 요소와 툴팁 크기·뷰포트 경계를 기준으로 최적 위치와 화살표 좌표를 계산합니다.
   * blockedRect가 전달되면 네이티브 자식 WebView2 등 가림 영역을 피하도록 우선 상단·좌우에 배치합니다.
   */
  function computeTooltipPosition({
    anchorRect,
    tooltipSize,
    viewport,
    placement = "top",
    gap = 9,
    margin = 8,
    blockedRect = null,
  }) {
    const vw = Math.max(120, Number(viewport?.width || 0));
    const vh = Math.max(120, Number(viewport?.height || 0));
    const tw = Math.max(16, Number(tooltipSize?.width || 0));
    const th = Math.max(16, Number(tooltipSize?.height || 0));

    const ax = Number(anchorRect?.left || 0);
    const ay = Number(anchorRect?.top || 0);
    const aw = Number(anchorRect?.width || 0);
    const ah = Number(anchorRect?.height || 0);
    const ar = ax + aw;
    const ab = ay + ah;
    const acx = ax + aw / 2;
    const acy = ay + ah / 2;

    const hasBlockedBelow = Boolean(
      blockedRect &&
      Number.isFinite(Number(blockedRect.top)) &&
      Number(blockedRect.height || 0) > 0 &&
      ab <= Number(blockedRect.top) + 8
    );

    const effMargin = hasBlockedBelow ? Math.min(margin, 4) : margin;
    const effGap = hasBlockedBelow ? Math.min(gap, 6) : gap;

    let chosen = VALID_PLACEMENTS.has(placement) ? placement : "top";

    const spaceTop = ay - effMargin;
    const spaceBottom = (hasBlockedBelow ? Number(blockedRect.top) - 2 : vh - effMargin) - ab;
    const spaceLeft = ax - effMargin;
    const spaceRight = vw - ar - effMargin;

    if (hasBlockedBelow) {
      if (spaceTop >= th + effGap) {
        chosen = "top";
      } else if (chosen !== "left" && chosen !== "right") {
        chosen = spaceLeft >= spaceRight ? "left" : "right";
      }
      if (chosen === "left" && spaceLeft < tw + effGap && spaceRight >= tw + effGap) {
        chosen = "right";
      } else if (chosen === "right" && spaceRight < tw + effGap && spaceLeft >= tw + effGap) {
        chosen = "left";
      }
      if ((chosen === "left" || chosen === "right") && spaceLeft < tw + effGap && spaceRight < tw + effGap) {
        chosen = "top";
      }
    } else {
      if (chosen === "top" && spaceTop < th + effGap && spaceBottom > spaceTop) {
        chosen = "bottom";
      } else if (chosen === "bottom" && spaceBottom < th + effGap && spaceTop > spaceBottom) {
        chosen = "top";
      } else if (chosen === "left" && spaceLeft < tw + effGap && spaceRight > spaceLeft) {
        chosen = "right";
      } else if (chosen === "right" && spaceRight < tw + effGap && spaceLeft > spaceRight) {
        chosen = "left";
      }
    }

    let left = 0;
    let top = 0;
    if (chosen === "top") {
      left = acx - tw / 2;
      top = ay - th - effGap;
    } else if (chosen === "bottom") {
      left = acx - tw / 2;
      top = ab + effGap;
    } else if (chosen === "left") {
      left = ax - tw - effGap;
      top = acy - th / 2;
    } else {
      left = ar + effGap;
      top = acy - th / 2;
    }

    const maxLeft = Math.max(effMargin, vw - tw - effMargin);
    const upperBoundY = hasBlockedBelow
      ? Math.max(effMargin, Number(blockedRect.top) - th - 2)
      : Math.max(effMargin, vh - th - effMargin);
    left = Math.max(effMargin, Math.min(maxLeft, left));
    top = Math.max(effMargin, Math.min(upperBoundY, top));

    const arrowMin = 10;
    const arrowMaxX = Math.max(arrowMin, tw - 10);
    const arrowMaxY = Math.max(arrowMin, th - 10);
    const arrowLeft = Math.max(arrowMin, Math.min(arrowMaxX, acx - left));
    const arrowTop = Math.max(arrowMin, Math.min(arrowMaxY, acy - top));

    return {
      left: Math.round(left),
      top: Math.round(top),
      placement: chosen,
      arrowLeft: Math.round(arrowLeft),
      arrowTop: Math.round(arrowTop),
    };
  }

  function getOccludedOverlayRect(doc) {
    const ws = doc?.getElementById?.("playerWorkspace");
    if (!ws?.classList?.contains?.("is-youtube-home")) return null;
    const stage = doc?.querySelector?.("#youtubeHomeView .youtube-home-stage");
    if (!stage || typeof stage.getBoundingClientRect !== "function") return null;
    const snapshot = stage.querySelector?.(".youtube-home-snapshot");
    if (snapshot && !snapshot.classList?.contains?.("hidden")) return null;
    const fallback = stage.querySelector?.(".youtube-home-fallback");
    if (fallback && !fallback.hidden) return null;
    const rect = stage.getBoundingClientRect();
    if (!rect || rect.width < 48 || rect.height < 48) return null;
    return rect;
  }

  /**
   * 앱 전체 툴팁 테마·표시·접근성·전체화면 포털 이동을 중앙 관리하는 매니저를 생성합니다.
   */
  function createTooltipManager(options = {}) {
    const doc = options.document || root.document;
    const win = options.window || root.window || root;
    const showDelayMs = Math.max(0, Number(options.showDelayMs ?? 280));
    const warmDelayMs = Math.max(0, Number(options.warmDelayMs ?? 60));
    const warmWindowMs = Math.max(0, Number(options.warmWindowMs ?? 650));

    let portalEl = null;
    let textEl = null;
    let arrowEl = null;
    let activeTarget = null;
    let showTimerId = null;
    let lastHiddenAt = 0;
    let isVisible = false;
    let observer = null;
    let destroyed = false;

    const tooltipId = "snapAppTooltip";

    function getPortalHost() {
      return doc.fullscreenElement || doc.webkitFullscreenElement || doc.body || doc.documentElement;
    }

    function ensurePortal() {
      if (portalEl && doc.contains?.(portalEl)) {
        const desiredHost = getPortalHost();
        if (desiredHost && portalEl.parentNode !== desiredHost) {
          desiredHost.appendChild(portalEl);
        }
        return portalEl;
      }
      if (!portalEl) {
        portalEl = doc.createElement("div");
        portalEl.id = tooltipId;
        portalEl.className = "app-tooltip";
        portalEl.setAttribute("role", "tooltip");
        portalEl.setAttribute("aria-hidden", "true");

        textEl = doc.createElement("span");
        textEl.className = "app-tooltip-text";

        arrowEl = doc.createElement("span");
        arrowEl.className = "app-tooltip-arrow";
        arrowEl.setAttribute("aria-hidden", "true");

        portalEl.appendChild(textEl);
        portalEl.appendChild(arrowEl);
      }
      const host = getPortalHost();
      if (host && portalEl.parentNode !== host) {
        host.appendChild(portalEl);
      }
      return portalEl;
    }

    function clearShowTimer() {
      if (showTimerId !== null) {
        win.clearTimeout(showTimerId);
        showTimerId = null;
      }
    }

    function clearDescribedBy(target) {
      if (!target || typeof target.getAttribute !== "function") return;
      const prev = String(target.getAttribute("aria-describedby") || "");
      if (!prev) return;
      const next = prev
        .split(/\s+/)
        .filter((id) => id && id !== tooltipId)
        .join(" ");
      if (next) target.setAttribute("aria-describedby", next);
      else target.removeAttribute("aria-describedby");
    }

    function attachDescribedBy(target) {
      if (!target || typeof target.getAttribute !== "function") return;
      const prev = String(target.getAttribute("aria-describedby") || "");
      const tokens = prev ? prev.split(/\s+/).filter(Boolean) : [];
      if (!tokens.includes(tooltipId)) {
        tokens.push(tooltipId);
        target.setAttribute("aria-describedby", tokens.join(" "));
      }
    }

    function resolveTargetText(target) {
      if (!isTooltipEligible(target)) return "";
      if (target.hasAttribute("title")) {
        promoteElementTitle(target);
      }
      return String(target.getAttribute("data-tooltip") || "").trim();
    }

    function findTooltipTarget(startNode) {
      let cur = startNode;
      while (cur && cur.nodeType === 1) {
        if (isTooltipEligible(cur) && (cur.hasAttribute("data-tooltip") || cur.hasAttribute("title"))) {
          return cur;
        }
        cur = cur.parentElement || cur.parentNode;
      }
      return null;
    }

    function positionPortal(target) {
      if (!portalEl || !target || !doc.contains?.(target)) return;
      const anchorRect = target.getBoundingClientRect();
      if (!anchorRect || (anchorRect.width === 0 && anchorRect.height === 0)) {
        hide(true);
        return;
      }
      const tooltipRect = portalEl.getBoundingClientRect();
      const vw = win.innerWidth || doc.documentElement?.clientWidth || 1280;
      const vh = win.innerHeight || doc.documentElement?.clientHeight || 720;
      const preferred = target.getAttribute("data-tooltip-placement") || "top";

      const pos = computeTooltipPosition({
        anchorRect,
        tooltipSize: {
          width: Math.max(tooltipRect.width, portalEl.offsetWidth || 0),
          height: Math.max(tooltipRect.height, portalEl.offsetHeight || 0),
        },
        viewport: { width: vw, height: vh },
        placement: preferred,
        blockedRect: getOccludedOverlayRect(doc),
      });

      portalEl.dataset.placement = pos.placement;
      portalEl.style.left = `${pos.left}px`;
      portalEl.style.top = `${pos.top}px`;
      if (arrowEl) {
        if (pos.placement === "top" || pos.placement === "bottom") {
          arrowEl.style.left = `${pos.arrowLeft}px`;
          arrowEl.style.top = "";
        } else {
          arrowEl.style.top = `${pos.arrowTop}px`;
          arrowEl.style.left = "";
        }
      }
    }

    function applyTone(target) {
      if (!portalEl) return;
      const explicitTone = String(target?.getAttribute?.("data-tooltip-tone") || "").trim();
      if (explicitTone) {
        portalEl.dataset.tone = explicitTone;
        return;
      }
      if (target?.classList?.contains?.("is-error")) {
        portalEl.dataset.tone = "error";
        return;
      }
      delete portalEl.dataset.tone;
    }

    function showNow(target) {
      if (destroyed || !target || !doc.contains?.(target)) return;
      const text = resolveTargetText(target);
      if (!text) {
        hide(true);
        return;
      }
      const elPortal = ensurePortal();
      if (activeTarget && activeTarget !== target) {
        clearDescribedBy(activeTarget);
      }
      activeTarget = target;
      textEl.textContent = text;
      applyTone(target);
      elPortal.setAttribute("aria-hidden", "false");
      elPortal.classList.add("is-measuring");
      positionPortal(target);
      elPortal.classList.remove("is-measuring");
      elPortal.classList.add("is-visible");
      attachDescribedBy(target);
      isVisible = true;
    }

    function show(target, { immediate = false } = {}) {
      if (destroyed) return;
      const resolved = findTooltipTarget(target);
      if (!resolved) {
        hide();
        return;
      }
      const text = resolveTargetText(resolved);
      if (!text) {
        hide();
        return;
      }
      clearShowTimer();
      const now = Date.now();
      const isWarm = isVisible || now - lastHiddenAt < warmWindowMs;
      const delay = immediate ? 0 : isWarm ? warmDelayMs : showDelayMs;
      if (delay <= 0) {
        showNow(resolved);
        return;
      }
      activeTarget = resolved;
      showTimerId = win.setTimeout(() => {
        showTimerId = null;
        if (activeTarget === resolved) {
          showNow(resolved);
        }
      }, delay);
    }

    function hide(immediate = false) {
      clearShowTimer();
      if (activeTarget) {
        clearDescribedBy(activeTarget);
      }
      activeTarget = null;
      if (isVisible) {
        lastHiddenAt = Date.now();
      }
      isVisible = false;
      if (portalEl) {
        portalEl.classList.remove("is-visible");
        portalEl.setAttribute("aria-hidden", "true");
        if (immediate) {
          portalEl.style.left = "-9999px";
          portalEl.style.top = "-9999px";
        }
      }
    }

    function scanAndPromote(rootNode) {
      if (!rootNode) return;
      if (isTooltipEligible(rootNode) && rootNode.hasAttribute?.("title")) {
        promoteElementTitle(rootNode);
      }
      if (typeof rootNode.querySelectorAll === "function") {
        const list = rootNode.querySelectorAll("[title]");
        for (let i = 0; i < list.length; i += 1) {
          promoteElementTitle(list[i]);
        }
      }
    }

    function refreshActiveIfNeeded(mutatedTarget) {
      if (!activeTarget) return;
      if (mutatedTarget && mutatedTarget !== activeTarget) return;
      const text = resolveTargetText(activeTarget);
      if (!text) {
        hide(true);
        return;
      }
      if (isVisible && textEl && portalEl) {
        textEl.textContent = text;
        applyTone(activeTarget);
        positionPortal(activeTarget);
      }
    }

    /**
     * CSS 변수 기반 툴팁 테마 토큰을 런타임에 일괄 변경할 수 있는 단일 진입점입니다.
     */
    function setThemeTokens(tokens = {}) {
      const rootStyle = doc.documentElement?.style;
      if (!rootStyle || !tokens || typeof tokens !== "object") return;
      for (const [key, val] of Object.entries(tokens)) {
        const cssVar = key.startsWith("--") ? key : `--tooltip-${key}`;
        if (val === null || val === undefined || val === "") {
          rootStyle.removeProperty(cssVar);
        } else {
          rootStyle.setProperty(cssVar, String(val));
        }
      }
    }

    function onPointerOver(e) {
      const target = findTooltipTarget(e.target);
      if (!target) return;
      if (activeTarget === target && (isVisible || showTimerId !== null)) return;
      show(target);
    }

    function onPointerOut(e) {
      if (!activeTarget) return;
      const rel = e.relatedTarget;
      if (rel && activeTarget.contains?.(rel)) return;
      const nextTarget = findTooltipTarget(rel);
      if (nextTarget && nextTarget === activeTarget) return;
      hide();
    }

    function onFocusIn(e) {
      const target = findTooltipTarget(e.target);
      if (!target) return;
      let isFocusVisible = false;
      try {
        isFocusVisible = Boolean(target.matches?.(":focus-visible"));
      } catch {
        isFocusVisible = false;
      }
      if (!isFocusVisible) return;
      show(target, { immediate: true });
    }

    function onFocusOut(e) {
      if (!activeTarget) return;
      if (e.relatedTarget && activeTarget.contains?.(e.relatedTarget)) return;
      hide();
    }

    function onDismiss() {
      if (activeTarget || isVisible || showTimerId !== null) {
        hide(true);
      }
    }

    function onKeyDown(e) {
      if (e.key === "Escape" || e.key === "Tab") {
        onDismiss();
      }
    }

    function onFullscreenOrResize() {
      if (portalEl) ensurePortal();
      if (isVisible && activeTarget) {
        positionPortal(activeTarget);
      }
    }

    function init() {
      scanAndPromote(doc.body || doc.documentElement);
      doc.addEventListener("pointerover", onPointerOver, true);
      doc.addEventListener("pointerout", onPointerOut, true);
      doc.addEventListener("focusin", onFocusIn, true);
      doc.addEventListener("focusout", onFocusOut, true);
      doc.addEventListener("pointerdown", onDismiss, true);
      doc.addEventListener("wheel", onDismiss, { capture: true, passive: true });
      doc.addEventListener("scroll", onDismiss, { capture: true, passive: true });
      doc.addEventListener("keydown", onKeyDown, true);
      doc.addEventListener("fullscreenchange", onFullscreenOrResize);
      doc.addEventListener("webkitfullscreenchange", onFullscreenOrResize);
      win.addEventListener?.("resize", onFullscreenOrResize, { passive: true });
      win.addEventListener?.("blur", onDismiss);

      if (typeof root.MutationObserver === "function") {
        observer = new root.MutationObserver((mutations) => {
          for (const m of mutations) {
            if (m.type === "attributes") {
              if (m.attributeName === "title") {
                promoteElementTitle(m.target);
              }
              refreshActiveIfNeeded(m.target);
            } else if (m.type === "childList") {
              for (const added of m.addedNodes || []) {
                if (added.nodeType === 1) scanAndPromote(added);
              }
              if (activeTarget && !doc.contains?.(activeTarget)) {
                hide(true);
              }
            }
          }
        });
        const observeRoot = doc.body || doc.documentElement;
        if (observeRoot) {
          observer.observe(observeRoot, {
            subtree: true,
            childList: true,
            attributes: true,
            attributeFilter: ["title", "data-tooltip", "data-tooltip-tone"],
          });
        }
      }
    }

    function destroy() {
      destroyed = true;
      hide(true);
      observer?.disconnect?.();
      observer = null;
      doc.removeEventListener("pointerover", onPointerOver, true);
      doc.removeEventListener("pointerout", onPointerOut, true);
      doc.removeEventListener("focusin", onFocusIn, true);
      doc.removeEventListener("focusout", onFocusOut, true);
      doc.removeEventListener("pointerdown", onDismiss, true);
      doc.removeEventListener("wheel", onDismiss, { capture: true });
      doc.removeEventListener("scroll", onDismiss, { capture: true });
      doc.removeEventListener("keydown", onKeyDown, true);
      doc.removeEventListener("fullscreenchange", onFullscreenOrResize);
      doc.removeEventListener("webkitfullscreenchange", onFullscreenOrResize);
      win.removeEventListener?.("resize", onFullscreenOrResize);
      win.removeEventListener?.("blur", onDismiss);
      portalEl?.remove?.();
      portalEl = null;
    }

    return {
      init,
      show,
      hide,
      refresh: () => refreshActiveIfNeeded(null),
      scanAndPromote,
      setThemeTokens,
      destroy,
    };
  }

  const api = {
    isTooltipEligible,
    promoteElementTitle,
    computeTooltipPosition,
    createTooltipManager,
  };

  root.SnapTooltipApi = api;

  if (
    typeof root.document !== "undefined" &&
    typeof root.document.addEventListener === "function" &&
    typeof root.MutationObserver === "function"
  ) {
    const manager = createTooltipManager({ document: root.document, window: root });
    root.SnapTooltip = manager;
    if (root.document.readyState === "loading") {
      root.document.addEventListener("DOMContentLoaded", () => manager.init(), { once: true });
    } else {
      manager.init();
    }
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(globalThis);
