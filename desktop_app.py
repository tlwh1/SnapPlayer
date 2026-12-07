"""SnapPlayer 독립 데스크톱 앱 창(pywebview 프레임리스 + 무콘솔 백그라운드 서버) 런처."""

from __future__ import annotations

import base64
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections import deque
from pathlib import Path
from typing import Any, Callable, Optional

import webview

from config import DATA_DIR, load_settings
from console_launcher import (
    ConsoleOwnerLock,
    _consume_restart_sentinel,
    _read_owner_manifest,
    _request_restart,
    _terminate_old_launcher_console,
    _terminate_pid_tree,
    _write_json_atomic,
    _write_restart_sentinel,
)
from core.infra.code_revision import collect_code_revision, summarize_code_revision
from core.logger import ensure_utf8_stdio
from core.infra.managed_process import close_process_job, start_owned_process
from core.infra.port_helper import probe_app_health, resolve_server_port


BASE_DIR = Path(__file__).resolve().parent
APP_USER_MODEL_ID = "SnapPlayer.Desktop.App.1"
APP_ICON_PATH = BASE_DIR / "ui" / "app_icon.ico"
WEBVIEW_PROFILE_DIR = DATA_DIR / "webview_profile"
WINDOW_STATE_PATH = WEBVIEW_PROFILE_DIR / "window_state.json"
DEFAULT_WIN_WIDTH = 1360
DEFAULT_WIN_HEIGHT = 860
MIN_WINDOW_SIZE = (1000, 660)

_YT_BROWSER_HOME_URL = "https://www.youtube.com/"
_YT_BROWSER_SUBS_URL = "https://www.youtube.com/feed/subscriptions"
_YT_HOME_CONTROL_TAG = "snapplayer-yt-home-webview"
_YT_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YT_HOME_PLAYBACK_HOSTS = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com"})
_YT_AD_HOSTS = ("doubleclick.net", "googlesyndication.com", "googleadservices.com")
_YT_AD_BREAK_PATH = "/youtubei/v1/player/ad_break"
_YT_AD_BREAK_HOSTS = _YT_HOME_PLAYBACK_HOSTS | {"youtubei.googleapis.com"}
_YT_HOME_ALLOWED_SUFFIXES = (
    "youtube.com",
    "youtu.be",
    "google.com",
    "google.co.kr",
    "google.co.jp",
    "google.co.uk",
    "googleapis.com",
    "gstatic.com",
    "googleusercontent.com",
    "ggpht.com",
    "ytimg.com",
    "youtube-nocookie.com",
    "withyoutube.com",
)
_YT_HOME_VIDEO_HOSTS = frozenset({
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
})


def _extract_playable_youtube_url(raw_url: str) -> Optional[str]:
    """YouTube 재생 대상 URL(/watch?v=, /shorts/, /live/, youtu.be/)을 판별해 정규화합니다."""
    clean = str(raw_url or "").strip()
    if not clean:
        return None
    try:
        parsed = urllib.parse.urlparse(clean)
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    host = (parsed.hostname or "").lower().rstrip(".")
    if host not in _YT_HOME_VIDEO_HOSTS:
        return None

    path_parts = [part for part in (parsed.path or "").split("/") if part]
    query = urllib.parse.parse_qs(parsed.query or "")

    video_id = ""
    canonical_base = ""
    if host == "youtu.be":
        if path_parts and _YT_VIDEO_ID_RE.fullmatch(path_parts[0]):
            video_id = path_parts[0]
            canonical_base = f"https://www.youtube.com/watch?v={video_id}"
    elif path_parts and path_parts[0] == "watch":
        candidate = (query.get("v") or [""])[0].strip()
        if _YT_VIDEO_ID_RE.fullmatch(candidate):
            video_id = candidate
            canonical_base = f"https://www.youtube.com/watch?v={video_id}"
    elif len(path_parts) >= 2 and path_parts[0] in {"shorts", "live", "embed"}:
        if _YT_VIDEO_ID_RE.fullmatch(path_parts[1]):
            video_id = path_parts[1]
            kind = "shorts" if path_parts[0] == "shorts" else "watch"
            canonical_base = (
                f"https://www.youtube.com/shorts/{video_id}"
                if kind == "shorts"
                else f"https://www.youtube.com/watch?v={video_id}"
            )

    if not video_id or not canonical_base:
        return None

    time_val = (query.get("t") or query.get("start") or [""])[0].strip()
    if time_val:
        sep = "&" if "?" in canonical_base else "?"
        return f"{canonical_base}{sep}t={urllib.parse.quote(time_val, safe='')}"
    return canonical_base


def _youtube_handoff_video_id(url: urllib.parse.ParseResult) -> str:
    if url.path == "/watch":
        video_id = urllib.parse.parse_qs(url.query).get("v", [""])[0]
    else:
        match = re.fullmatch(r"/shorts/([A-Za-z0-9_-]{11})/?", url.path)
        video_id = match[1] if match else ""
    return video_id if _YT_VIDEO_ID_RE.fullmatch(video_id) else ""


def _is_allowed_youtube_browser_url(raw_url: str) -> bool:
    """내장 YouTube 홈 WebView 안에서 직접 이동을 허용할 도메인인지 검사합니다."""
    clean = str(raw_url or "").strip()
    if not clean or clean.lower() == "about:blank":
        return True
    try:
        parsed = urllib.parse.urlparse(clean)
    except ValueError:
        return False
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return False
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in _YT_HOME_ALLOWED_SUFFIXES)


def _is_youtube_ad_request(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").rstrip(".")
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    return (
        any(host == domain or host.endswith(f".{domain}") for domain in _YT_AD_HOSTS)
        or (host in _YT_HOME_PLAYBACK_HOSTS and (parsed.path.startswith("/pagead/") or parsed.path == "/api/stats/ads"))
        or (host in _YT_AD_BREAK_HOSTS and parsed.path == _YT_AD_BREAK_PATH)
    )


def _install_youtube_ad_request_filter(core: Any, enabled: Callable[[], bool] = lambda: True) -> None:
    from Microsoft.Web.WebView2.Core import CoreWebView2WebResourceContext as ResourceContext  # type: ignore
    from System.IO import MemoryStream  # type: ignore
    from System.Text import Encoding  # type: ignore

    empty_json_bytes = Encoding.UTF8.GetBytes("{}")
    ad_status_bytes = Encoding.UTF8.GetBytes("window.google_ad_status = 1;")

    def block_ad_request(_sender: Any, args: Any) -> None:
        uri = str(args.Request.Uri)
        if not enabled() or not _is_youtube_ad_request(uri):
            return
        path = urllib.parse.urlsplit(uri).path
        if path == _YT_AD_BREAK_PATH:
            # Keep the ad-break response decodable as JSON while returning no ad instructions.
            args.Response = core.Environment.CreateWebResourceResponse(
                MemoryStream(empty_json_bytes), 200, "OK",
                "Content-Type: application/json\r\nCache-Control: no-store",
            )
        elif path == "/instream/ad_status.js":
            args.Response = core.Environment.CreateWebResourceResponse(
                MemoryStream(ad_status_bytes), 200, "OK",
                "Content-Type: application/javascript\r\nCache-Control: no-store",
            )
        else:
            args.Response = core.Environment.CreateWebResourceResponse(None, 204, "No Content", "Cache-Control: no-store")

    patterns = []
    for host in _YT_AD_HOSTS:
        patterns.extend((f"*://{host}/*", f"*://*.{host}/*"))
    for host in sorted(_YT_HOME_PLAYBACK_HOSTS):
        patterns.extend((f"*://{host}/pagead/*", f"*://{host}/api/stats/ads*"))
    for host in sorted(_YT_AD_BREAK_HOSTS):
        patterns.append(f"*://{host}{_YT_AD_BREAK_PATH}*")
    try:
        from Microsoft.Web.WebView2.Core import CoreWebView2WebResourceRequestSourceKinds as SourceKinds  # type: ignore
    except ImportError:
        SourceKinds = None

    core.WebResourceRequested += block_ad_request
    for pattern in patterns:
        if SourceKinds is not None:
            try:
                core.AddWebResourceRequestedFilter(pattern, ResourceContext.All, SourceKinds.All)
                continue
            except Exception:
                SourceKinds = None
        core.AddWebResourceRequestedFilter(pattern, ResourceContext.All)


def _scale_dom_rect_to_client(payload: Any, client_w: int, client_h: int) -> Optional[tuple[int, int, int, int]]:
    """DOM CSS 좌표(getBoundingClientRect)를 WinForms 디바이스 픽셀 경계로 변환합니다."""
    if not isinstance(payload, dict) or client_w <= 0 or client_h <= 0:
        return None
    try:
        vw = float(payload.get("viewportWidth") or 0)
        vh = float(payload.get("viewportHeight") or 0)
        x = float(payload.get("x") or 0)
        y = float(payload.get("y") or 0)
        w = float(payload.get("width") or 0)
        h = float(payload.get("height") or 0)
    except (TypeError, ValueError):
        return None
    if vw <= 0 or vh <= 0 or w < 48 or h < 48:
        return None
    scale_x = client_w / vw
    scale_y = client_h / vh
    px = max(0, min(client_w, round(x * scale_x)))
    py = max(0, min(client_h, round(y * scale_y)))
    right = max(px, min(client_w, round((x + w) * scale_x)))
    bottom = max(py, min(client_h, round((y + h) * scale_y)))
    pw = right - px
    ph = bottom - py
    if pw < 48 or ph < 48:
        return None
    return (px, py, pw, ph)


_YT_HOME_INJECT_JS = r"""
(() => {
  if (window.__snapYoutubeHomeHooked) return;
  window.__snapYoutubeHomeHooked = true;

  function disableEmbeddedPasskeys() {
    try {
      const pkc = window.PublicKeyCredential;
      if (pkc) {
        try {
          Object.defineProperty(pkc, "isUserVerifyingPlatformAuthenticatorAvailable", {
            configurable: true,
            value: () => Promise.resolve(false),
          });
        } catch {
          try { pkc.isUserVerifyingPlatformAuthenticatorAvailable = () => Promise.resolve(false); } catch {}
        }
        try {
          Object.defineProperty(pkc, "isConditionalMediationAvailable", {
            configurable: true,
            value: () => Promise.resolve(false),
          });
        } catch {
          try { pkc.isConditionalMediationAvailable = () => Promise.resolve(false); } catch {}
        }
        if (typeof pkc.getClientCapabilities === "function") {
          try {
            Object.defineProperty(pkc, "getClientCapabilities", {
              configurable: true,
              value: () => Promise.resolve({}),
            });
          } catch {
            try { pkc.getClientCapabilities = () => Promise.resolve({}); } catch {}
          }
        }
      }
    } catch {}

    const rejectPasskey = () =>
      Promise.reject(new DOMException("Passkey is disabled in embedded browser.", "NotSupportedError"));

    try {
      const proto = window.CredentialsContainer?.prototype;
      const targets = [proto, navigator?.credentials].filter(Boolean);
      for (const target of targets) {
        if (typeof target.get === "function" && !target.get.__snapWrapped) {
          const origGet = target.get;
          const wrappedGet = function (options) {
            if (options && typeof options === "object" && "publicKey" in options && options.publicKey) {
              return rejectPasskey();
            }
            return origGet.apply(this, arguments);
          };
          wrappedGet.__snapWrapped = true;
          try {
            Object.defineProperty(target, "get", { configurable: true, writable: true, value: wrappedGet });
          } catch {
            try { target.get = wrappedGet; } catch {}
          }
        }
        if (typeof target.create === "function" && !target.create.__snapWrapped) {
          const origCreate = target.create;
          const wrappedCreate = function (options) {
            if (options && typeof options === "object" && "publicKey" in options && options.publicKey) {
              return rejectPasskey();
            }
            return origCreate.apply(this, arguments);
          };
          wrappedCreate.__snapWrapped = true;
          try {
            Object.defineProperty(target, "create", { configurable: true, writable: true, value: wrappedCreate });
          } catch {
            try { target.create = wrappedCreate; } catch {}
          }
        }
      }
    } catch {}
  }

  // 내장 WebView2의 Windows 보안(WebAuthn/Passkey) 팝업 오류 방지를 위해 즉시 적용
  disableEmbeddedPasskeys();

  function post(payload) {
    try {
      window.chrome?.webview?.postMessage?.(payload);
    } catch {}
  }

  if (["youtube.com", "www.youtube.com", "m.youtube.com"].includes(location.hostname)) {
    const resumeKey = "snapplayer.youtubeResume.v1";
    const filterAds = window.__snapYoutubeDisableAdFilter !== true;
    delete window.__snapYoutubeDisableAdFilter;
    let restoreTimer = 0;
    let pendingRestore = null;
    const watchId = () => location.pathname === "/watch" ? new URLSearchParams(location.search).get("v") : null;
    const shortsId = () => location.pathname.match(/^\/shorts\/([A-Za-z0-9_-]{11})\/?$/)?.[1];
    const playbackId = () => watchId() || shortsId();
    const isShowingAd = (player) => Boolean(
      player?.classList.contains("ad-showing") || player?.classList.contains("ad-interrupting")
    );

    const playerAdKeys = ["adPlacements", "playerAds", "adSlots"];
    const playerEnvelopeKeys = [
      "response", "playerResponse", "embeddedPlayerResponse", "playerConfig", "args", "player_response",
      "endpoint", "watchEndpoint", "unserializedPrefetchData",
    ];
    const contentDurations = new Map();
    const parseJson = JSON.parse;
    const stringifyJson = JSON.stringify;
    const containsAdFields = /adPlacements|playerAds|adSlots/;
    let onSabrPlayerResponse = null;

    // 광고 필드를 실제로 지웠는지 반환해, 변경이 없으면 재직렬화를 건너뜁니다.
    function prunePlayerAds(data, seen) {
      if (!data || typeof data !== "object" || seen.has(data)) return false;
      seen.add(data);
      let removed = false;
      if (Array.isArray(data)) {
        for (const item of data) removed = prunePlayerAds(item, seen) || removed;
        return removed;
      }
      const details = data.videoDetails;
      const seconds = Number(details?.lengthSeconds);
      const isPlayerData = /^[\w-]{11}$/.test(details?.videoId || "");
      if (isPlayerData && Number.isFinite(seconds) && seconds > 0 && !details.isLiveContent) {
        if (!contentDurations.has(details.videoId) && contentDurations.size >= 32) {
          contentDurations.delete(contentDurations.keys().next().value);
        }
        contentDurations.set(details.videoId, seconds);
      }
      if (onSabrPlayerResponse && data.playabilityStatus && typeof data.playabilityStatus === "object") {
        onSabrPlayerResponse(data, details?.videoId || "");
      }
      for (const key of playerAdKeys) {
        if (key in data) {
          delete data[key];
          removed = true;
        }
      }
      for (const key of playerEnvelopeKeys) {
        const value = data[key];
        if (typeof value === "string" && key === "player_response") {
          const filtered = removePlayerAdsFromText(value);
          if (filtered !== value) {
            data[key] = filtered;
            removed = true;
          }
        } else if (value && typeof value === "object") {
          removed = prunePlayerAds(value, seen) || removed;
        }
      }
      return removed;
    }

    function removePlayerAds(data) {
      prunePlayerAds(data, new WeakSet());
      return data;
    }

    function removePlayerAdsFromText(text) {
      // 광고 필드가 없는 재생 응답은 파싱·재직렬화 없이 원문을 그대로 넘겨 첫 재생을 늦추지 않습니다.
      // 본영상 길이는 광고가 실제로 보일 때 getPlayerResponse()에서 보충합니다.
      if (typeof text !== "string" || !containsAdFields.test(text)) return text;
      try {
        const prefix = text.match(/^\uFEFF?(?:\)\]\}',?[ \t]*(?:\r?\n)?)?/)[0];
        const data = parseJson(text.slice(prefix.length));
        return prunePlayerAds(data, new WeakSet()) ? prefix + stringifyJson(data) : text;
      } catch {
        return text;
      }
    }

    function isPlayerRequest(raw) {
      try {
        if (typeof raw !== "string" || (!raw.includes("/youtubei/") && !raw.includes("/watch") && !raw.includes("/playlist"))) {
          return false;
        }
        const url = new URL(raw, location.href);
        return url.protocol === "https:" && (/^\/youtubei\/v\d+\/(?:player|get_watch|resolve_url)$/.test(url.pathname)
          || url.pathname === "/watch" || url.pathname === "/playlist")
          && ["youtube.com", "www.youtube.com", "m.youtube.com", "youtubei.googleapis.com"].includes(url.hostname);
      } catch {
        return false;
      }
    }

    function filterPlayerBody(source, contentType, control) {
      let reader = null;
      const getReader = () => (reader ??= source.body.getReader());
      const decoder = new TextDecoder("utf-8", { ignoreBOM: true });
      const encoder = new TextEncoder();
      const boundaryMatch = /\bmultipart\/[^;]+;\s*boundary=(?:"([^"]+)"|([^;\s]+))/i.exec(contentType || "");
      const boundary = boundaryMatch ? (boundaryMatch[1] || boundaryMatch[2]) : "";
      const mpDelim = boundary ? `--${boundary}` : "";
      const structRe = /["{}[\],]/g;
      const stringRe = /["\\]/g;
      let pending = "";
      let mode = mpDelim ? "mp_preamble" : "prefix";
      let cursor = 0;
      let depth = 0;
      let quoted = false;
      let escaped = false;
      const rawChunks = [];
      const textChunks = [];

      function filterMultipartPart(partText) {
        if (!containsAdFields.test(partText)) return partText;
        const hdrMatch = /\r?\n\r?\n/.exec(partText);
        if (!hdrMatch) return removePlayerAdsFromText(partText);
        const hdrEnd = hdrMatch.index;
        const hdrSep = hdrMatch[0];
        const partHeaders = partText.slice(0, hdrEnd);
        const partBody = partText.slice(hdrEnd + hdrSep.length);
        const filteredBody = removePlayerAdsFromText(partBody);
        if (filteredBody === partBody) return partText;
        const nextHeaders = partHeaders.replace(
          /^(content-length\s*:\s*)\d+/im,
          (_, prefix) => prefix + encoder.encode(filteredBody).byteLength,
        );
        return nextHeaders + hdrSep + filteredBody;
      }

      function consumeMultipart(text, done) {
        pending += text;
        let output = "";
        while (pending.length) {
          if (mode === "tail") {
            output += pending;
            pending = "";
            break;
          }
          if (mode === "mp_preamble") {
            const idx = pending.indexOf(mpDelim);
            if (idx < 0) {
              if (done) {
                output += pending;
                pending = "";
              } else if (pending.length > mpDelim.length) {
                const safe = pending.length - mpDelim.length;
                output += pending.slice(0, safe);
                pending = pending.slice(safe);
              }
              break;
            }
            const afterIdx = idx + mpDelim.length;
            if (!done && afterIdx + 2 > pending.length) break;
            const after = pending.slice(afterIdx);
            if (after.startsWith("--")) {
              mode = "tail";
              output += pending;
              pending = "";
              break;
            }
            const nlMatch = /^\r?\n/.exec(after);
            const lineEnd = afterIdx + (nlMatch ? nlMatch[0].length : 0);
            output += pending.slice(0, lineEnd);
            pending = pending.slice(lineEnd);
            mode = "mp_part";
            continue;
          }
          // mode === "mp_part"
          const nextIdx = pending.indexOf(mpDelim);
          if (nextIdx < 0) {
            if (done) {
              output += filterMultipartPart(pending);
              pending = "";
              mode = "tail";
            }
            break;
          }
          const sepAndDelimEnd = nextIdx + mpDelim.length;
          if (!done && sepAndDelimEnd + 2 > pending.length) break;
          let bodyEnd = nextIdx;
          if (nextIdx >= 2 && pending[nextIdx - 2] === "\r" && pending[nextIdx - 1] === "\n") {
            bodyEnd = nextIdx - 2;
          } else if (nextIdx >= 1 && pending[nextIdx - 1] === "\n") {
            bodyEnd = nextIdx - 1;
          }
          output += filterMultipartPart(pending.slice(0, bodyEnd));
          const after = pending.slice(sepAndDelimEnd);
          if (after.startsWith("--")) {
            output += pending.slice(bodyEnd);
            pending = "";
            mode = "tail";
            break;
          }
          const nlMatch = /^\r?\n/.exec(after);
          const nextStart = sepAndDelimEnd + (nlMatch ? nlMatch[0].length : 0);
          output += pending.slice(bodyEnd, nextStart);
          pending = pending.slice(nextStart);
        }
        return output ? encoder.encode(output) : null;
      }

      function consume(rawChunk, done) {
        const text = rawChunk ? decoder.decode(rawChunk, { stream: !done }) : decoder.decode(undefined, { stream: false });
        if (mpDelim) return consumeMultipart(text, done);
        if (mode === "document") {
          if (rawChunk && rawChunk.byteLength) rawChunks.push(rawChunk);
          if (text) textChunks.push(text);
          if (!done) return null;
          const fullText = textChunks.join("");
          const filtered = containsAdFields.test(fullText) ? removePlayerAdsFromText(fullText) : fullText;
          if (filtered === fullText) return rawChunks;
          return encoder.encode(filtered);
        }

        pending += text;
        let output = "";
        if (mode === "prefix") {
          const start = pending.match(/^\uFEFF?(?:\)\]\}',?[ \t]*\r?\n)?\s*/)[0].length;
          if (!done && (start === pending.length || (pending[start] === ")" && !pending.includes("\n")))) {
            if (rawChunk && rawChunk.byteLength) rawChunks.push(rawChunk);
            return null;
          }
          if (pending[start] === "[") {
            mode = "array";
            rawChunks.length = 0;
            output = pending.slice(0, start + 1);
            pending = pending.slice(start + 1);
          } else {
            mode = "document";
            if (rawChunk && rawChunk.byteLength) rawChunks.push(rawChunk);
            textChunks.push(pending);
            pending = "";
            if (!done) return null;
            const fullText = textChunks.join("");
            const filtered = containsAdFields.test(fullText) ? removePlayerAdsFromText(fullText) : fullText;
            if (filtered === fullText) return rawChunks;
            return encoder.encode(filtered);
          }
        }
        if (mode === "tail") {
          output += pending;
          pending = "";
          return output ? encoder.encode(output) : null;
        }
        let itemStart = 0;
        while (cursor < pending.length) {
          if (quoted) {
            if (escaped) {
              escaped = false;
              cursor += 1;
              continue;
            }
            stringRe.lastIndex = cursor;
            const match = stringRe.exec(pending);
            if (!match) {
              cursor = pending.length;
              break;
            }
            if (match[0] === "\\") {
              escaped = true;
              cursor = match.index + 1;
            } else {
              quoted = false;
              cursor = match.index + 1;
            }
          } else {
            structRe.lastIndex = cursor;
            const match = structRe.exec(pending);
            if (!match) {
              cursor = pending.length;
              break;
            }
            const char = match[0];
            cursor = match.index + 1;
            if (char === '"') {
              quoted = true;
            } else if (depth === 0 && (char === "," || char === "]")) {
              const item = pending.slice(itemStart, match.index);
              output += (containsAdFields.test(item) ? removePlayerAdsFromText(item) : item) + char;
              itemStart = cursor;
              if (char === "]") {
                mode = "tail";
                output += pending.slice(itemStart);
                pending = "";
                return output ? encoder.encode(output) : null;
              }
            } else if (char === "{" || char === "[") {
              depth += 1;
            } else if (char === "}" || char === "]") {
              depth -= 1;
            }
          }
        }
        pending = pending.slice(itemStart);
        cursor -= itemStart;
        if (done && pending) {
          output += pending;
          pending = "";
        }
        return output ? encoder.encode(output) : null;
      }

      return new ReadableStream({
        async pull(controller) {
          if (control.bypassed) {
            controller.close();
            return;
          }
          control.started = true;
          const activeReader = getReader();
          while (true) {
            const { value, done } = await activeReader.read();
            const chunkOut = consume(value, done);
            if (Array.isArray(chunkOut)) {
              for (const raw of chunkOut) {
                if (raw && raw.byteLength) controller.enqueue(raw);
              }
            } else if (chunkOut && chunkOut.byteLength) {
              controller.enqueue(chunkOut);
            }
            if (done) controller.close();
            if (chunkOut || done) return;
          }
        },
        cancel(reason) {
          if (control.bypassed) return;
          return getReader().cancel(reason);
        },
      }, { highWaterMark: 0 });
    }

    const filteredResponses = new WeakSet();
    const responseProto = window.Response?.prototype;
    const readResponseJson = responseProto?.json;
    const readResponseText = responseProto?.text;
    const readResponseArrayBuffer = responseProto?.arrayBuffer;

    function filterPlayerResponse(response) {
      if (!response.body || !response.ok || response.status === 206) return response;
      const contentType = response.headers.get("content-type") || "";
      if (contentType && !/\b(?:json|javascript|text\/plain|multipart\/)\b/i.test(contentType)) return response;
      if (typeof ReadableStream !== "function") return response;
      const headers = new Headers(response.headers);
      for (const key of ["content-encoding", "content-length", "content-md5", "content-digest", "digest"]) {
        headers.delete(key);
      }
      const { status, statusText, url, type, redirected } = response;
      const control = { started: false, bypassed: false, cloned: false };
      function withMetadata(result, directSource) {
        filteredResponses.add(result);
        const origClone = result.clone.bind(result);
        const props = {
          url: { value: url },
          type: { value: type },
          redirected: { value: redirected },
          clone: {
            value: () => {
              control.cloned = true;
              return withMetadata(origClone(), null);
            },
          },
        };
        // .json()/.text() 직접 호출 시 스트림 재인코딩 없이 원본 응답을 한 번만 디코드합니다.
        if (directSource && typeof readResponseJson === "function" && typeof readResponseArrayBuffer === "function") {
          props.json = {
            configurable: true,
            value(...args) {
              if (!control.started && !control.cloned && !this.bodyUsed && !this.body?.locked) {
                control.bypassed = true;
                readResponseArrayBuffer.call(this).catch(() => {});
                return readResponseJson.apply(directSource, args).then((data) => removePlayerAds(data));
              }
              return readResponseJson.apply(this, args);
            },
          };
        }
        if (directSource && typeof readResponseText === "function" && typeof readResponseArrayBuffer === "function") {
          props.text = {
            configurable: true,
            value(...args) {
              if (!control.started && !control.cloned && !this.bodyUsed && !this.body?.locked) {
                control.bypassed = true;
                readResponseArrayBuffer.call(this).catch(() => {});
                return readResponseText.apply(directSource, args).then((text) => removePlayerAdsFromText(text));
              }
              return readResponseText.apply(this, args);
            },
          };
        }
        return Object.defineProperties(result, props);
      }
      // Resolve fetch at headers and release complete array/multipart entries before the response ends.
      const directSource = /\bmultipart\//i.test(contentType) ? null : response;
      return withMetadata(new Response(filterPlayerBody(response, contentType, control), { headers, status, statusText }), directSource);
    }

    function installPlayerAdFilter() {
      // Filter known player inputs so unrelated callers can keep using native JSON.parse.
      if (typeof readResponseJson === "function") {
        responseProto.json = function (...args) {
          const reading = readResponseJson.apply(this, args);
          if (filteredResponses.has(this)) return reading;
          return this.url && isPlayerRequest(this.url) ? reading.then((data) => removePlayerAds(data)) : reading;
        };
      }

      let initial = removePlayerAds(window.ytInitialPlayerResponse);
      if (Object.getOwnPropertyDescriptor(window, "ytInitialPlayerResponse")?.configurable !== false) {
        Object.defineProperty(window, "ytInitialPlayerResponse", {
          configurable: true,
          enumerable: true,
          get: () => initial,
          set: (value) => { initial = removePlayerAds(value); },
        });
      }

      const observedPlayers = new WeakSet();
      function filterPlayerConfig(player) {
        if (!player || typeof player !== "object" || observedPlayers.has(player)) return player;
        observedPlayers.add(player);
        let config = removePlayerAds(player.config);
        const descriptor = Object.getOwnPropertyDescriptor(player, "config");
        if (descriptor?.configurable !== false && !descriptor?.get && Object.isExtensible(player)) {
          Object.defineProperty(player, "config", {
            configurable: true,
            enumerable: true,
            get: () => config,
            set: (value) => { config = removePlayerAds(value); },
          });
        }
        return player;
      }
      let player = filterPlayerConfig(window.ytplayer);
      if (Object.getOwnPropertyDescriptor(window, "ytplayer")?.configurable !== false) {
        Object.defineProperty(window, "ytplayer", {
          configurable: true,
          enumerable: true,
          get: () => player,
          set: (value) => { player = filterPlayerConfig(value); },
        });
      } else {
        window.addEventListener("yt-navigate-finish", () => filterPlayerConfig(window.ytplayer));
      }

      const fetch = window.fetch;
      if (typeof fetch === "function") {
        const getRequestUrl = Object.getOwnPropertyDescriptor(window.Request?.prototype ?? {}, "url")?.get;
        const getUrlHref = Object.getOwnPropertyDescriptor(URL.prototype, "href").get;
        function getFetchUrl(input) {
          if (typeof input === "string") return input;
          // Use the browser's URL, including when an own property shadows it.
          try {
            return input instanceof URL ? getUrlHref.call(input) : getRequestUrl?.call(input);
          } catch { return undefined; }
        }
        window.fetch = function (...args) {
          const request = fetch.apply(this, args);
          return isPlayerRequest(getFetchUrl(args[0])) ? request.then(filterPlayerResponse) : request;
        };
      }

      const xhr = window.XMLHttpRequest?.prototype;
      if (!xhr) return;
      const open = xhr.open;
      const playerRequests = new WeakSet();
      xhr.open = function (...args) {
        const result = open.apply(this, args);
        if (isPlayerRequest(args[1])) playerRequests.add(this);
        else playerRequests.delete(this);
        return result;
      };
      // responseText를 여러 번 읽어도 같은 원문은 한 번만 필터링합니다.
      const filteredXhrText = new WeakMap();
      for (const property of ["response", "responseText"]) {
        const descriptor = Object.getOwnPropertyDescriptor(xhr, property);
        if (!descriptor?.get || !descriptor.configurable) continue;
        Object.defineProperty(xhr, property, {
          ...descriptor,
          get() {
            const value = descriptor.get.call(this);
            if (!playerRequests.has(this) || this.readyState !== 4) return value;
            if (typeof value === "string") {
              const cached = filteredXhrText.get(this);
              if (cached?.source === value) return cached.result;
              const result = removePlayerAdsFromText(value);
              filteredXhrText.set(this, { source: value, result });
              return result;
            }
            return this.responseType === "json" ? removePlayerAds(value) : value;
          },
        });
      }
    }

    function installSabrDelayRecovery() {
      try { window.google_ad_status = 1; } catch {}

      const sabrStrategies = [
        { name: "eafg", params: "eAFgAQ" },
        { name: "oaeb", params: "oAEBogYBLg" },
        { name: "8aub", params: "8AUB" },
        { name: "channel", clientScreen: "CHANNEL" },
      ];
      let sabrActiveStrategy = null;
      let sabrVideoId = "";
      let sabrAttemptIdx = 0;
      let sabrReloading = false;
      let sabrReloadTimer = 0;

      function resetSabrState(nextId = "") {
        sabrVideoId = nextId;
        sabrAttemptIdx = 0;
        sabrReloading = false;
        sabrActiveStrategy = null;
        clearTimeout(sabrReloadTimer);
        sabrReloadTimer = 0;
      }

      function isPremiumSession() {
        return window.ytInitialData?.topbar?.desktopTopbarRenderer?.logo?.topbarLogoRenderer?.iconImage?.iconType === "YOUTUBE_PREMIUM_LOGO"
          || document.getElementById?.("masthead")?.getAttribute?.("logo-type") === "YOUTUBE_PREMIUM_LOGO";
      }

      function parseWatchStartSeconds(playerResp, vid) {
        if (pendingRestore && pendingRestore.id === vid && Number.isFinite(pendingRestore.seconds)) {
          return pendingRestore.seconds;
        }
        const cfgStart = Number(playerResp?.playerConfig?.playbackStartConfig?.startSeconds);
        if (Number.isFinite(cfgStart) && cfgStart > 0) return cfgStart;
        const rawT = (new URLSearchParams(location.search).get("t") || "").trim();
        if (!rawT) return 0;
        if (/^\d+(?:\.\d+)?s?$/i.test(rawT)) return Math.max(0, Number.parseFloat(rawT) || 0);
        const hms = rawT.match(/^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?$/i);
        if (hms && (hms[1] || hms[2] || hms[3])) {
          return (Number(hms[1] || 0) * 3600) + (Number(hms[2] || 0) * 60) + Number(hms[3] || 0);
        }
        return 0;
      }

      function restorePlaylistPanelIfNeeded(player) {
        if (!location.search.includes("list=") || player?.getPlaylistId?.() !== null) return;
        const manager = document.querySelector?.("yt-playlist-manager");
        const data = manager?.getPlaylistData?.();
        if (!data) return;
        try {
          manager.setPlaylistData?.(data);
          manager.setPlayerPlaybackControlData?.({ playlistPanelRenderer: data });
        } catch {}
      }

      function triggerSabrRecovery({ forceUnplayable = false } = {}) {
        if (location.pathname !== "/watch" || isPremiumSession()) return;
        const player = document.getElementById("movie_player");
        if (!player || typeof player.loadVideoById !== "function") return;
        const resp = player.getPlayerResponse?.();
        const vid = resp?.videoDetails?.videoId || watchId() || "";
        if (!vid || resp?.videoDetails?.isLive || resp?.videoDetails?.isLiveContent || player.classList?.contains("ytp-live")) return;
        const status = resp?.playabilityStatus?.status;
        if (status === "LOGIN_REQUIRED" || status === "CONTENT_CHECK_REQUIRED"
          || resp?.playabilityStatus?.errorScreen?.playerErrorMessageRenderer?.playerCaptchaViewModel) {
          sabrAttemptIdx = sabrStrategies.length;
          sabrActiveStrategy = null;
          sabrReloading = false;
          clearTimeout(sabrReloadTimer);
          return;
        }
        if (vid !== sabrVideoId) resetSabrState(vid);
        if (sabrReloading || sabrAttemptIdx >= sabrStrategies.length) return;
        if (!forceUnplayable) {
          const stats = player.getStatsForNerds?.();
          const isBuffering = Boolean(player.getPlayerStateObject?.()?.isBuffering || player.getPlayerState?.() === 3);
          if (stats?.debug_info?.startsWith?.("SSAP, AD")) return;
          if (!isBuffering || stats?.buffer_health_seconds !== "0.00 s" || stats?.resolution !== "0x0") return;
        }
        const strategy = sabrStrategies[sabrAttemptIdx++];
        sabrReloading = true;
        sabrActiveStrategy = strategy;
        const start = parseWatchStartSeconds(resp, vid);
        try {
          player.loadVideoById(vid, start);
        } catch {
          sabrReloading = false;
          sabrActiveStrategy = null;
          return;
        }
        clearTimeout(sabrReloadTimer);
        sabrReloadTimer = setTimeout(() => {
          sabrReloading = false;
          sabrActiveStrategy = null;
          restorePlaylistPanelIfNeeded(document.getElementById("movie_player"));
        }, 2200);
      }

      onSabrPlayerResponse = (data, videoId) => {
        if (!sabrActiveStrategy || (videoId && videoId !== sabrVideoId)) return;
        const status = data.playabilityStatus?.status;
        if (status === "OK" && videoId === sabrVideoId) {
          sabrActiveStrategy = null;
          sabrReloading = false;
          clearTimeout(sabrReloadTimer);
          sabrReloadTimer = 0;
          setTimeout(() => restorePlaylistPanelIfNeeded(document.getElementById("movie_player")), 300);
        } else if (status === "LOGIN_REQUIRED" || status === "CONTENT_CHECK_REQUIRED") {
          sabrAttemptIdx = sabrStrategies.length;
          sabrActiveStrategy = null;
          sabrReloading = false;
          clearTimeout(sabrReloadTimer);
        } else if (status === "UNPLAYABLE" && !data.playabilityStatus?.errorScreen?.playerErrorMessageRenderer?.playerCaptchaViewModel) {
          sabrReloading = false;
          sabrActiveStrategy = null;
          clearTimeout(sabrReloadTimer);
          setTimeout(() => triggerSabrRecovery({ forceUnplayable: true }), 0);
        }
      };

      JSON.stringify = function (value) {
        if (sabrActiveStrategy && value && typeof value === "object"
          && value.context?.client?.clientName === "WEB" && value.videoId && value.playbackContext) {
          try {
            const client = { ...value.context.client };
            if (sabrActiveStrategy.clientScreen) client.clientScreen = sabrActiveStrategy.clientScreen;
            if (client.configInfo && "appInstallData" in client.configInfo) {
              client.configInfo = { ...client.configInfo };
              delete client.configInfo.appInstallData;
            }
            const clone = { ...value, context: { ...value.context, client } };
            if (sabrActiveStrategy.params) clone.params = sabrActiveStrategy.params;
            const cpc = value.playbackContext.contentPlaybackContext;
            if (cpc && typeof cpc.referer === "string") {
              clone.playbackContext = {
                ...value.playbackContext,
                contentPlaybackContext: { ...cpc, referer: cpc.referer.replace(/(?:#reloadxhr)?$/, "#reloadxhr") },
              };
            }
            const nextArgs = Array.from(arguments);
            nextArgs[0] = clone;
            return stringifyJson.apply(this, nextArgs);
          } catch {}
        }
        return stringifyJson.apply(this, arguments);
      };

      const origMapHas = window.Map?.prototype?.has;
      if (typeof origMapHas === "function") {
        window.Map.prototype.has = function (key) {
          if (key === "onSnackbarMessage") triggerSabrRecovery();
          return origMapHas.call(this, key);
        };
      }

      window.addEventListener("yt-navigate-finish", () => {
        const nextId = watchId() || "";
        if (nextId !== sabrVideoId) resetSabrState(nextId);
      });
    }

    if (filterAds) {
      installPlayerAdFilter();
      installSabrDelayRecovery();
    }

    function hideTheaterAmbientLight() {
      const style = document.createElement("style");
      style.textContent = `
        ytd-watch-flexy[theater] #cinematics,
        ytd-watch-flexy[theater] ytd-cinematic-container-renderer {
          visibility: hidden !important;
        }
      `;
      document.head.appendChild(style);
    }

    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", hideTheaterAmbientLight, { once: true });
    } else if (document.head) {
      hideTheaterAmbientLight();
    }

    function installAdDisplayFilter() {
      const style = document.createElement("style");
      style.textContent = `
        [data-snap-interruption-notice],
        .ytSnackbarContainerSnackbarContainer:has(snackbar-view-model[data-snap-interruption-notice]):not(:has(snackbar-view-model:not([data-snap-interruption-notice]))) {
          display: none !important;
        }
        /* Keep the ad layout rules inside the mounted YouTube app. */
        :is(ytd-app, ytm-app) :is(
          ytd-ad-slot-renderer, ytd-display-ad-renderer, ytd-in-feed-ad-layout-renderer,
          ytd-promoted-sparkles-web-renderer, ytd-promoted-video-renderer, ytd-reel-ad-renderer,
          ytd-action-companion-ad-renderer, ytd-companion-slot-renderer,
          #masthead-ad, #player-ads, .ytp-ad-overlay-container, .ytp-ad-image-overlay,
          .ytp-ad-text-overlay, .ytp-ad-player-overlay-layout__ad-info-container
        ) {
          display: none !important;
        }
        #movie_player:is(.ad-showing, .ad-interrupting) .html5-video-container video {
          visibility: hidden !important;
        }
        #movie_player:is(.ad-showing, .ad-interrupting)::after {
          content: "Ad hidden";
          position: absolute;
          inset: 50% auto auto 50%;
          transform: translate(-50%, -50%);
          background: #111;
          color: #fff;
          padding: 0.5em 0.8em;
          border-radius: 0.4em;
          font: 13px system-ui, sans-serif;
          pointer-events: none;
          z-index: 20;
        }
        #movie_player:is(.ad-showing, .ad-interrupting):lang(ko)::after { content: "광고 숨김"; }
        #movie_player:is(.ad-showing, .ad-interrupting):lang(ja)::after { content: "広告を非表示中"; }
      `;
      document.head.appendChild(style);

      const noticeSelector = "snackbar-view-model, .ytSnackbarContainerHost, tp-yt-paper-toast#toast";
      const interruptionNotice = /^(?:동영상\s*끊김\s*현상이\s*발생하나요|Experiencing interruptions)\s*[?？]/iu;
      function updatePlaybackNotice(notice) {
        notice.toggleAttribute("data-snap-interruption-notice", interruptionNotice.test(notice.textContent.trim()));
      }

      const hasLiveCollections = typeof document.getElementsByTagName === "function"
        && typeof document.getElementsByClassName === "function";
      if (hasLiveCollections) {
        const trackedNotices = new Set();
        function isNoticeElement(node) {
          if (!node || node.nodeType !== 1) return false;
          const upper = typeof node.tagName === "string" ? node.tagName.toUpperCase() : "";
          if (upper === "SNACKBAR-VIEW-MODEL") return true;
          if (upper === "TP-YT-PAPER-TOAST" && node.id === "toast") return true;
          return Boolean(node.classList?.contains?.("ytSnackbarContainerHost")
            && !node.getElementsByTagName?.("snackbar-view-model")?.length);
        }
        const noticeObserver = new MutationObserver(() => {
          for (const notice of trackedNotices) {
            if (notice.isConnected === false || !isNoticeElement(notice)) {
              trackedNotices.delete(notice);
              notice.removeAttribute?.("data-snap-interruption-notice");
            } else {
              updatePlaybackNotice(notice);
            }
          }
        });
        function trackNotice(notice) {
          if (!notice) return;
          updatePlaybackNotice(notice);
          if (trackedNotices.has(notice)) return;
          trackedNotices.add(notice);
          noticeObserver.observe(notice, { subtree: true, childList: true, characterData: true });
        }
        const liveSnackbars = document.getElementsByTagName("snackbar-view-model");
        const liveHosts = document.getElementsByClassName("ytSnackbarContainerHost");
        let noticeScanScheduled = false;
        function scanNotices() {
          noticeScanScheduled = false;
          for (const notice of trackedNotices) {
            if (notice.isConnected === false || !isNoticeElement(notice)) {
              trackedNotices.delete(notice);
              notice.removeAttribute?.("data-snap-interruption-notice");
            }
          }
          for (let i = 0; i < liveSnackbars.length; i += 1) trackNotice(liveSnackbars[i]);
          for (let i = 0; i < liveHosts.length; i += 1) {
            const host = liveHosts[i];
            if (!host.getElementsByTagName?.("snackbar-view-model")?.length) trackNotice(host);
          }
          const toast = document.getElementById("toast");
          if (toast && toast.tagName?.toUpperCase() === "TP-YT-PAPER-TOAST") trackNotice(toast);
        }
        // 문서 감시 콜백에서는 O(1) 길이 체크만 수행하고, 실제 알림 요소가 있을 때만 검사합니다.
        new MutationObserver(() => {
          if (!trackedNotices.size && !liveSnackbars.length && !liveHosts.length && !document.getElementById("toast")) return;
          if (typeof queueMicrotask === "function") {
            if (!noticeScanScheduled) {
              noticeScanScheduled = true;
              queueMicrotask(scanNotices);
            }
          } else {
            scanNotices();
          }
        }).observe(document, { subtree: true, childList: true });
        scanNotices();
      } else {
        new MutationObserver((changes) => {
          const seen = new Set();
          for (const { target, addedNodes } of changes) {
            const element = target?.nodeType === 1 ? target : target?.parentElement;
            const existing = typeof element?.closest === "function" ? element.closest(noticeSelector) : null;
            if (existing) seen.add(existing);
            for (const node of addedNodes) {
              if (node?.nodeType !== 1) continue;
              if (typeof node.matches === "function" && node.matches(noticeSelector)) seen.add(node);
              if (typeof node.querySelectorAll === "function") node.querySelectorAll(noticeSelector).forEach((n) => seen.add(n));
            }
          }
          for (const notice of seen) updatePlaybackNotice(notice);
        }).observe(document, { subtree: true, childList: true, characterData: true });
        document.querySelectorAll(noticeSelector).forEach(updatePlaybackNotice);
      }

      let watchedPlayer = null;
      let mutedAd = null;
      let acceleratedAd = null;
      let skipButton = null;
      let skipAttempts = 0;
      let skipRetry = 0;
      const skipSelector = ".ytp-ad-skip-button-modern, .ytp-ad-skip-button, .ytp-skip-ad-button";
      const buttonSelector = 'button, [role="button"]';
      const skipLabel = /^(?:skip(?:\s+ad(?:vertisement)?s?)?|(?:광고\s*)?건너\s*뛰기|(?:広告を)?スキップ|(?:omitir|saltar)(?:\s+anuncios?)?)$/iu;

      function findSkipButton() {
        return Array.from(watchedPlayer.querySelectorAll(`${buttonSelector}, ${skipSelector}`)).find((button) => {
          if (!button.matches(buttonSelector) && button.querySelector(buttonSelector)) return false;
          if (!button.closest(skipSelector) && ![button.getAttribute("aria-label"), button.title, button.textContent]
            .some((label) => skipLabel.test(label?.trim().replace(/\s+/g, " ") || ""))) return false;
          if (button.disabled || button.closest('[hidden], [aria-hidden="true"], [aria-disabled="true"]')
            || !button.getClientRects().length) return false;
          const css = getComputedStyle(button);
          return css.visibility === "visible" && css.pointerEvents !== "none";
        });
      }

      function resetSkip() {
        clearTimeout(skipRetry);
        skipRetry = 0;
        skipAttempts = 0;
        skipButton = null;
      }

      function advanceSeparateAd(video) {
        const duration = video?.duration;
        if (!Number.isFinite(duration) || duration <= 0 || duration > 120 || !video.readyState || video.paused || video.ended) return;
        const id = watchId();
        if (id && !contentDurations.has(id)) {
          removePlayerAds(watchedPlayer.getPlayerResponse?.());
        }
        const contentDuration = contentDurations.get(id);
        // A stitched stream may present the main video's timeline while an ad is active.
        if (!(duration + Math.max(2, contentDuration * 0.02) < contentDuration)) return;
        acceleratedAd ??= { video, duration, source: video.currentSrc, rate: video.playbackRate, sought: false };
        try {
          // Use the native media timeline only. Never seek the top-level YouTube player.
          const end = Math.max(0, duration - 0.03);
          const ranges = video.buffered;
          const last = (ranges?.length || 0) - 1;
          // Seeking into an unbuffered ad tail can trigger another media request and stall playback.
          if (!acceleratedAd.sought && !video.seeking && last >= 0 && ranges.start(last) <= end && ranges.end(last) >= end) {
            acceleratedAd.sought = true;
            video.currentTime = end;
          }
        } catch { /* The media may reject a seek while switching sources. */ }
        try {
          if (video.playbackRate < 16) video.playbackRate = 16;
        } catch { /* The media may limit playback speed. */ }
      }

      // 평상시에는 플레이어 class(ad-showing 전환)만 감시하고, 광고 중에만 하위 트리 전체를 감시합니다.
      // 본영상 재생 중 진행바 style·시간 텍스트가 매 프레임 바뀌어도 콜백이 돌지 않게 합니다.
      const adTreeOptions = {
        childList: true, subtree: true, characterData: true, attributes: true,
        attributeFilter: ["class", "role", "hidden", "disabled", "aria-label", "aria-hidden", "aria-disabled", "style", "title"],
      };
      const playerClassObserver = new MutationObserver(syncAd);
      const adTreeObserver = new MutationObserver(syncAd);
      let watchingAdTree = false;
      function watchAdTree(enabled) {
        if (enabled === watchingAdTree) return;
        watchingAdTree = enabled;
        if (enabled) adTreeObserver.observe(watchedPlayer, adTreeOptions);
        else adTreeObserver.disconnect();
      }

      function syncAd() {
        const ad = isShowingAd(watchedPlayer);
        watchAdTree(ad);
        const video = ad ? watchedPlayer.querySelector("video.html5-main-video") : null;
        if (acceleratedAd && (acceleratedAd.video !== video || acceleratedAd.duration !== video.duration
          || acceleratedAd.source !== video.currentSrc)) {
          acceleratedAd.video.playbackRate = acceleratedAd.rate;
          acceleratedAd = null;
        }
        if (mutedAd && mutedAd.video !== video) {
          mutedAd.video.muted = mutedAd.wasMuted;
          mutedAd = null;
        }
        if (video) {
          mutedAd ??= { video, wasMuted: video.muted };
          if (!video.muted) video.muted = true;
        }

        if (!ad) {
          if (skipButton) resetSkip();
          return;
        }
        if (skipRetry) return;
        const skip = findSkipButton();
        if (skip !== skipButton) {
          resetSkip();
          skipButton = skip;
        }
        if (!skip || skipAttempts >= 4) {
          advanceSeparateAd(video);
          return;
        }
        skipAttempts += 1;
        skipRetry = setTimeout(() => {
          skipRetry = 0;
          syncAd();
        }, 300);
        skip.click();
      }

      function watchPlayer() {
        const player = document.getElementById("movie_player");
        if (player !== watchedPlayer) {
          playerClassObserver.disconnect();
          adTreeObserver.disconnect();
          watchingAdTree = false;
          resetSkip();
          watchedPlayer = player;
          if (player) playerClassObserver.observe(player, { attributes: true, attributeFilter: ["class"] });
        }
        syncAd();
      }

      function onMediaEvent(event) {
        const type = event?.type;
        if ((type === "timeupdate" || type === "volumechange")
          && watchedPlayer && watchedPlayer.isConnected !== false
          && !isShowingAd(watchedPlayer) && !acceleratedAd && !mutedAd) {
          return;
        }
        watchPlayer();
      }

      window.addEventListener("yt-navigate-finish", watchPlayer);
      for (const event of ["loadedmetadata", "durationchange", "play", "volumechange", "timeupdate"]) {
        document.addEventListener(event, onMediaEvent, true);
      }
      watchPlayer();
    }

    if (filterAds) {
      if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", installAdDisplayFilter, { once: true });
      } else if (document.head) {
        installAdDisplayFilter();
      }
    }

    function activeMediaContext(id) {
      // Shorts mounts multiple players while swiping. The page URL and the player's
      // media identity must agree before any video can be paused, captured or sought.
      const player = shortsId()
        ? [...document.querySelectorAll("#shorts-player, ytd-shorts .html5-video-player")]
          .find((node) => node.getVideoData?.()?.video_id === id && node.getClientRects().length)
        : document.getElementById("movie_player");
      const data = player?.getVideoData?.();
      const video = player?.querySelector("video.html5-main-video");
      if (!id || data?.video_id !== id || data.isLive || data.isLiveContent
          || isShowingAd(player) || player?.classList.contains("ytp-live")
          || !video?.readyState || !Number.isFinite(video.duration) || video.duration <= 0) return null;
      return { player, video };
    }

    function currentVideo(id) {
      return activeMediaContext(id)?.video || null;
    }

    function readPlayerMediaPrefs(player) {
      const prefs = { captionsOn: false, captionTrack: null, audioTrack: null };
      if (!player) return prefs;
      try {
        const subBtn = player.querySelector?.(".ytp-subtitles-button");
        prefs.captionsOn = Boolean(
          player.isSubtitlesOn?.() || subBtn?.getAttribute?.("aria-pressed") === "true"
        );
      } catch {}
      try {
        const track = player.getOption?.("captions", "track");
        if (track && (track.languageCode || track.vssId || track.displayName || track.name)) {
          prefs.captionTrack = {
            languageCode: String(track.languageCode || ""),
            kind: String(track.kind || ""),
            name: String(track.displayName || track.name || ""),
          };
        }
      } catch {}
      try {
        const aTrack = player.getAudioTrack?.() || player.getOption?.("audio", "track");
        if (aTrack && (aTrack.id || aTrack.languageCode || aTrack.displayName || aTrack.name)) {
          const idStr = String(aTrack.id || "");
          const nameStr = String(aTrack.displayName || aTrack.name || "");
          prefs.audioTrack = {
            id: idStr,
            languageCode: String(aTrack.languageCode || ""),
            name: nameStr,
            isAutoDubbed: Boolean(aTrack.isAutoDubbed || /auto-?dub|자동\s*더빙/i.test(`${idStr} ${nameStr}`)),
          };
        }
      } catch {}
      return prefs;
    }

    function clearRestore() {
      clearTimeout(restoreTimer);
      pendingRestore = null;
      try { sessionStorage.removeItem(resumeKey); } catch {}
    }

    function finishRestore(target, result) {
      if (target !== pendingRestore) return;
      clearRestore();
      if (target.requestId) post({ type: "playback_restore", requestId: target.requestId, result });
    }

    function restorePlayback(target) {
      if (target !== pendingRestore) return;
      if (Date.now() > target.expires || playbackId() !== target.id) {
        finishRestore(target, "unavailable");
        return;
      }
      const video = currentVideo(target.id);
      if (!video) {
        restoreTimer = setTimeout(() => restorePlayback(target), 200);
        return;
      }
      const seconds = Math.min(target.seconds, Math.max(0, video.duration - 0.05));
      try {
        if (target.seekVideo !== video) {
          video.pause();
          target.seekVideo = video;
          if (Math.abs(video.currentTime - seconds) > 0.05) video.currentTime = seconds;
        }
        if (video.seeking || video.readyState < 2 || Math.abs(video.currentTime - seconds) > 0.25) {
          restoreTimer = setTimeout(() => restorePlayback(target), 200);
          return;
        }
        if (target.playing) {
          const playback = video.play();
          restoreTimer = setTimeout(() => finishRestore(target, "unavailable"), Math.max(0, target.expires - Date.now()));
          Promise.resolve(playback).then(
            () => finishRestore(target, currentVideo(target.id) === video && !video.paused ? "restored" : "unavailable"),
            () => finishRestore(target, "autoplayBlocked"),
          );
        } else {
          video.pause();
          finishRestore(target, "restored");
        }
      } catch {
        finishRestore(target, "unavailable");
      }
    }

    window.__snapYoutubePlayback = (action, target) => {
      if (action === "pause") {
        clearRestore();
        const id = playbackId();
        const activeVideo = id ? currentVideo(id) : null;
        const pausedActive = Boolean(activeVideo && !activeVideo.paused && !activeVideo.ended);
        document.querySelectorAll("video").forEach((video) => video.pause());
        return { pausedActive, id: pausedActive ? id : "" };
      }
      if (action === "resume") {
        const id = playbackId();
        if (!target?.id || id !== target.id) return false;
        const video = currentVideo(id);
        if (!video || video.ended) return false;
        try {
          video.play()?.catch?.(() => {});
        } catch {}
        return true;
      }
      if (action === "capture" || action === "inspect") {
        const id = playbackId();
        if (id !== target?.id) return null;
        const ctx = activeMediaContext(id);
        if (!ctx) {
          if (action === "inspect") {
            const player = shortsId()
              ? [...document.querySelectorAll("#shorts-player, ytd-shorts .html5-video-player")]
                .find((node) => node.getClientRects().length)
              : document.getElementById("movie_player");
            const data = player?.getVideoData?.();
            if (data?.isLive || data?.isLiveContent || player?.classList?.contains("ytp-live")) {
              return { id, unavailable: true, reason: "live" };
            }
            const reason = isShowingAd(player) ? "ad" : "loading";
            return { id, pending: true, reason };
          }
          return null;
        }
        const video = ctx.video;
        const prefs = readPlayerMediaPrefs(ctx.player);
        const result = { id, seconds: video.currentTime, playing: !video.paused && !video.ended, ...prefs };
        if (action === "inspect") {
          return { ...result, muted: video.muted, rate: video.playbackRate };
        }
        if (target.expectedSeconds !== undefined) {
          if (Math.abs(result.seconds - target.expectedSeconds) > 0.45 || result.playing !== target.playing) return null;
          result.muted = video.muted;
        }
        video.pause();
        return result;
      }
      if (action !== "restore") return false;
      clearRestore();
      target.expires = Date.now() + 20000;
      pendingRestore = target;
      if (playbackId() === target.id && (!target.shorts || shortsId() === target.id)) {
        restorePlayback(target);
      } else {
        try {
          sessionStorage.setItem(resumeKey, JSON.stringify(target));
          const address = target.shorts ? `/shorts/${target.id}?` : `/watch?v=${target.id}&`;
          restoreTimer = setTimeout(() => location.assign(`${address}t=${Math.floor(target.seconds)}s`), 0);
        } catch {
          finishRestore(target, "unavailable");
          return false;
        }
      }
      return true;
    };

    try {
      pendingRestore = JSON.parse(sessionStorage.getItem(resumeKey));
      if (pendingRestore) restorePlayback(pendingRestore);
    } catch { clearRestore(); }
  }

  let lastNavSent = 0;
  let lastNavKey = "";
  function sendNavState() {
    const now = Date.now();
    if (now - lastNavSent < 120) return;
    lastNavSent = now;
    const isYtHost = /(^|\.)youtube\.com$/i.test(location.hostname || "");
    const payload = {
      type: "nav_state",
      url: location.href,
      title: document.title || "",
    };
    if (isYtHost) {
      const avatarBtn = document.querySelector?.("button#avatar-btn, #avatar-btn, ytd-topbar-menu-button-renderer img#img");
      const hasSignInBtn = Boolean(document.querySelector?.('a[href*="accounts.google.com/ServiceLogin"], ytd-masthead a[href*="/signin"]'));
      if (avatarBtn && !hasSignInBtn) {
        payload.loggedIn = true;
      } else if (hasSignInBtn && !avatarBtn) {
        payload.loggedIn = false;
      }
    }
    const navKey = `${payload.url}\0${payload.title}\0${payload.loggedIn}`;
    if (navKey === lastNavKey) return;
    lastNavKey = navKey;
    post(payload);
  }

  window.addEventListener("yt-navigate-finish", () => setTimeout(sendNavState, 80));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && document.fullscreenElement) {
      document.exitFullscreen().catch(() => {});
    }
  }, true);
  window.addEventListener("popstate", () => setTimeout(sendNavState, 60));
  document.addEventListener("DOMContentLoaded", () => {
    setTimeout(sendNavState, 120);
    setTimeout(sendNavState, 900);
  });
  window.addEventListener("load", () => setTimeout(sendNavState, 150));
})();
"""


_YT_HOME_HANDOFF_JS = r"""
(() => {
  if (window.top !== window || location.protocol !== "https:"
      || !["youtube.com", "www.youtube.com", "m.youtube.com"].includes(location.hostname)
      || !window.chrome?.webview || window.__snapSetYoutubeHandoffControl) return;

  const button = document.createElement("button");
  button.type = "button";
  button.id = "snapplayer-youtube-handoff";
  button.className = "ytp-button";
  button.hidden = true;
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  for (const [key, value] of Object.entries({ width: 19, height: 19, viewBox: "0 0 20 20", "aria-hidden": "true" })) {
    svg.setAttribute(key, value);
  }
  for (const [tag, attrs] of [
    ["rect", { width: 20, height: 20, rx: 5, fill: "#3678ed" }],
    ["path", { d: "M7 4.5v8l7-4z", fill: "#fff" }],
    ["path", { d: "M6 15h8", stroke: "#fff", "stroke-linecap": "round", "stroke-width": 1.4 }],
  ]) {
    const shape = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, value] of Object.entries(attrs)) shape.setAttribute(key, value);
    svg.append(shape);
  }
  const label = document.createElement("span");
  button.append(svg, label);
  const spinner = document.createElement("span");
  spinner.setAttribute("aria-hidden", "true");
  Object.assign(spinner.style, {
    width: "13px", height: "13px", flex: "none", boxSizing: "border-box",
    border: "2px solid #8bbaff66", borderTopColor: "#c3dcff", borderRadius: "50%", display: "none",
  });
  const smallMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const animation = smallMotion ? null : spinner.animate(
    [{ transform: "rotate(0deg)" }, { transform: "rotate(360deg)" }],
    { duration: 900, iterations: Infinity },
  );
  animation?.pause();
  const status = document.createElement("div");
  status.id = "snapplayer-youtube-handoff-status";
  const message = document.createElement("div");
  message.setAttribute("role", "status");
  const stageLabel = document.createElement("strong");
  const detail = document.createElement("div");
  detail.style.color = "#d3e3ff";
  message.append(stageLabel, detail);
  const cancel = document.createElement("button");
  cancel.type = "button";
  status.append(spinner, message, cancel);
  const fullscreenSelector = ".ytp-fullscreen-button, button[data-tooltip-target-id='ytp-fullscreen-button']";
  let control = null;
  let player = null;
  let scheduled = false;

  // The watch page can enforce Trusted Types and block injected stylesheets.
  Object.assign(button.style, {
    width: "auto", minWidth: "42px", alignItems: "center", justifyContent: "center",
    gap: "6px", padding: "0 9px", color: "#fff", font: "600 13px system-ui, sans-serif",
    whiteSpace: "nowrap", verticalAlign: "top", borderRadius: "999px", border: "0", cursor: "pointer",
    transition: smallMotion
      ? "" : "background-color 140ms ease, box-shadow 140ms ease",
  });
  Object.assign(svg.style, { flex: "none", display: "block" });
  Object.assign(status.style, {
    position: "absolute", right: "12px", bottom: "62px", display: "none", zIndex: "110",
    maxWidth: "calc(100% - 24px)", alignItems: "center", gap: "10px",
    padding: "6px 8px 6px 12px", borderRadius: "10px", border: "1px solid #6398ef",
    background: "#151f36", color: "#edf4ff", boxShadow: "0 4px 16px #0008",
    font: "500 12px/1.35 system-ui, sans-serif", boxSizing: "border-box",
    overflowWrap: "anywhere", textAlign: "start",
  });
  Object.assign(cancel.style, {
    flex: "none", padding: "6px 10px", minHeight: "32px", borderRadius: "6px", cursor: "pointer",
    border: "1px solid #86a9e4", background: "#253d69", color: "#fff",
    font: "600 12px system-ui, sans-serif", whiteSpace: "nowrap",
  });
  let reportedWatchId = "";

  function shortsId() {
    return location.pathname.match(/^\/shorts\/([A-Za-z0-9_-]{11})\/?$/)?.[1];
  }

  function watchId() {
    return shortsId() || (location.pathname === "/watch" ? new URLSearchParams(location.search).get("v") : "");
  }

  function findShortsPlayer(id) {
    const visible = [...document.querySelectorAll("#shorts-player, ytd-shorts .html5-video-player")]
      .filter((node) => node.getClientRects().length);
    return visible.find((node) => node.getVideoData?.()?.video_id === id)
      || (visible.length === 1 && !visible[0].getVideoData?.()?.video_id ? visible[0] : null);
  }

  function updateAppearance() {
    const focus = button.matches(":focus-visible");
    const highlighted = focus || button.matches(":hover");
    const floating = button.classList.contains("is-fallback");
    button.style.backgroundColor = highlighted ? "#244475" : floating ? "#172945ed" : "#19376155";
    button.style.boxShadow = highlighted ? "inset 0 0 0 1px #76abff" : "inset 0 0 0 1px #5d99f67a";
    button.style.outline = focus ? "2px solid #a0c5ff" : "";
    button.style.outlineOffset = focus ? "-2px" : "";
  }

  function render() {
    const id = watchId();
    button.hidden = !/^[A-Za-z0-9_-]{11}$/.test(id || "");
    const current = control?.id === id;
    const busy = current && control.busy;
    const unavailable = !busy && (player?.classList.contains("ad-showing") || player?.classList.contains("ytp-live"));
    button.style.display = button.hidden || unavailable ? "none" : "inline-flex";
    const hadButtonFocus = document.activeElement === button;
    const hadCancelFocus = document.activeElement === cancel;
    button.style.visibility = busy || (!shortsId() && button.classList.contains("is-fallback") &&
      player?.classList.contains("ytp-autohide") && !hadButtonFocus && !hadCancelFocus) ? "hidden" : "";
    if (button.hidden) {
      status.style.display = "none";
      return;
    }
    const lang = document.documentElement.lang.split("-")[0];
    const fallback = { ko: "AI 자막으로 이어보기", ja: "AI字幕で続きを見る" };
    const text = (!control?.busy ? control?.label : "") || fallback[lang] || "Continue with AI subtitles";
    button.setAttribute("aria-label", text);
    button.title = text;
    if (label.textContent !== text) label.textContent = text;
    spinner.style.display = busy ? "block" : "none";
    status.style.display = busy && player ? "flex" : "none";
    if (busy && player) {
      if (status.parentElement !== player) player.append(status);
      if (stageLabel.textContent !== control.label) stageLabel.textContent = control.label;
      if (detail.textContent !== control.detail) detail.textContent = control.detail;
      if (cancel.textContent !== control.cancelLabel) cancel.textContent = control.cancelLabel;
      animation?.play();
      // 포커스를 취소 버튼으로 강제 이동하면 전환 직전 Space/Enter 키로 오작동 취소될 수 있으므로 기존 버튼 포커스만 해제합니다.
      if (hadButtonFocus) button.blur();
    } else {
      animation?.pause();
      if (hadCancelFocus) button.focus({ preventScroll: true });
    }
    updateAppearance();
  }

  const resize = new ResizeObserver(() => {
    label.style.display = shortsId() || (player?.clientWidth || 0) <= 900 ? "none" : "";
    if (shortsId() && button.classList.contains("is-fallback")) scheduleMount();
    updateAppearance();
  });

  const playerStateObserver = new MutationObserver(() => {
    render();
    if (!reportedWatchId) scheduleMount();
  });

  function mount() {
    scheduled = false;
    const short = shortsId();
    const nextPlayer = short ? findShortsPlayer(short)
      : watchId() && document.querySelector("#movie_player, .html5-video-player");
    if (!nextPlayer) {
      button.remove();
      status.remove();
      resize.disconnect();
      playerStateObserver.disconnect();
      player = null;
      reportedWatchId = "";
      return;
    }
    if (player !== nextPlayer) {
      resize.disconnect();
      playerStateObserver.disconnect();
      status.remove();
      player = nextPlayer;
      resize.observe(player);
      playerStateObserver.observe(player, { attributes: true, attributeFilter: ["class"] });
    }
    const fullscreen = !short && player.querySelector(fullscreenSelector);
    const reel = short && player.closest("ytd-reel-video-renderer");
    const shortsPage = short && player.closest("ytd-shorts");
    const rail = short && (reel?.querySelector("#actions-inner") || shortsPage?.querySelector("#actions-inner")
      || reel?.querySelector("#actions") || shortsPage?.querySelector("#actions"));
    const floating = !fullscreen && !rail;
    const frame = short ? player.getBoundingClientRect() : null;
    const dock = floating && frame && frame.right + 62 <= innerWidth && frame.top >= 0 && frame.top + 112 <= innerHeight;
    button.classList.toggle("is-fallback", floating);
    label.style.display = short || player.clientWidth <= 900 ? "none" : "";
    Object.assign(button.style, {
      position: dock ? "fixed" : floating ? "absolute" : short ? "relative" : "", zIndex: floating ? "60" : "",
      left: dock ? `${frame.right + 12}px` : "",
      right: floating && !dock ? "12px" : "", bottom: floating && !short ? "56px" : "",
      top: dock ? `${frame.top + 68}px` : floating && short ? "68px" : "",
      width: short ? "42px" : "auto", height: short ? "42px" : floating ? "36px" : "",
      margin: rail ? "0 auto 8px" : "",
    });
    if (fullscreen) {
      if (button.nextElementSibling !== fullscreen) fullscreen.before(button);
    } else if (rail) {
      if (button.parentElement !== rail) rail.prepend(button);
    } else if (dock) {
      if (button.parentElement !== document.body) document.body.append(button);
    } else if (button.parentElement !== player) {
      player.append(button);
    }
    render();
    const id = watchId();
    if (!button.hidden && button.isConnected && button.getBoundingClientRect().width > 0 && reportedWatchId !== id) {
      reportedWatchId = id;
      window.chrome.webview.postMessage({ type: "handoff_control", action: "mounted", id });
    }
  }

  function scheduleMount() {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(mount);
  }

  window.__snapSetYoutubeHandoffControl = (next) => {
    if (!next || (control && next.revision < control.revision)) return;
    control = next;
    if (next.confirmMount) reportedWatchId = "";
    render();
    scheduleMount();
  };
  let localActivateUntil = 0;
  function sendHandoffAction(event, action) {
    const id = watchId();
    if (!event.isTrusted || button.hidden || !id) return;
    if (action === "activate") {
      const now = Date.now();
      if (now < localActivateUntil) return;
      localActivateUntil = now + 900;
    } else if (action === "cancel") {
      localActivateUntil = 0;
    }
    event.stopPropagation();
    window.chrome.webview.postMessage({ type: "handoff_control", action, id });
  }
  button.addEventListener("click", (event) => {
    if (!control?.busy) sendHandoffAction(event, "activate");
  });
  cancel.addEventListener("click", (event) => {
    if (control?.id === watchId() && control?.busy) sendHandoffAction(event, "cancel");
  });
  button.addEventListener("focus", render);
  button.addEventListener("blur", render);
  button.addEventListener("pointerenter", updateAppearance);
  button.addEventListener("pointerleave", updateAppearance);
  document.addEventListener("yt-navigate-finish", scheduleMount);
  document.addEventListener("playing", (event) => {
    const id = watchId();
    const playing = event.target;
    const host = playing?.closest?.(".html5-video-player");
    if (id && playing.matches?.("video.html5-main-video") && host?.getVideoData?.()?.video_id === id &&
        !host.classList.contains("ad-showing")) {
      window.chrome.webview.postMessage({ type: "handoff_control", action: "playing", id });
    }
  }, true);
  window.addEventListener("scroll", () => {
    if (shortsId() && button.classList.contains("is-fallback")) scheduleMount();
  }, { capture: true, passive: true });
  document.addEventListener("loadedmetadata", () => {
    if (shortsId()) scheduleMount();
  }, true);
  new MutationObserver(() => {
    const id = watchId();
    if ((!id && button.isConnected)
        || (id && (!button.isConnected || id !== reportedWatchId || button.classList.contains("is-fallback")
        || (!shortsId() && !button.nextElementSibling?.matches(fullscreenSelector))))) scheduleMount();
  }).observe(document, { childList: true, subtree: true });

  scheduleMount();
  window.chrome.webview.postMessage({ type: "handoff_control", action: "ready" });
})();
"""
_YT_HOME_INJECT_JS += _YT_HOME_HANDOFF_JS


def _encode_png_data_url(raw_bytes: bytes) -> str:
    """PNG 바이트를 내장 웹뷰 일시 숨김용 무손실 Data URL로 직렬화합니다."""
    if not raw_bytes:
        return ""
    return "data:image/png;base64," + base64.b64encode(raw_bytes).decode("ascii")


def _sanitize_normal_bounds(bounds: Any) -> Optional[tuple[int, int, int, int]]:
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 4:
        return None
    if any(type(part) is not int for part in bounds):
        return None
    x, y, w, h = bounds
    if w < 640 or h < 420:
        return None
    return (x, y, w, h)


def _rect_bounds(rect: Any) -> tuple[int, int, int, int]:
    return int(rect.X), int(rect.Y), int(rect.Width), int(rect.Height)


def _fits_workarea(bounds: tuple[int, int, int, int], workarea: tuple[int, int, int, int]) -> bool:
    x, y, width, height = bounds
    left, top, area_width, area_height = workarea
    return left <= x and top <= y and x + width <= left + area_width and y + height <= top + area_height


def _centered_window_bounds(
    workarea: tuple[int, int, int, int], width: int, height: int
) -> tuple[int, int, int, int]:
    left, top, area_width, area_height = workarea
    width, height = min(width, area_width), min(height, area_height)
    return left + (area_width - width) // 2, top + (area_height - height) // 2, width, height


def load_window_state(state_path: Path = WINDOW_STATE_PATH) -> dict[str, Any]:
    """직전 실행의 창 최대화 여부 및 일반 크기 좌표를 로드합니다."""
    default_state: dict[str, Any] = {"maximized": False, "normal_bounds": None}
    try:
        if not state_path.is_file():
            return default_state
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return default_state
        return {
            "maximized": raw.get("maximized") is True,
            "normal_bounds": _sanitize_normal_bounds(raw.get("normal_bounds")),
        }
    except Exception:
        return default_state


def save_window_state(
    *,
    maximized: bool,
    normal_bounds: Any = None,
    state_path: Path = WINDOW_STATE_PATH,
) -> bool:
    """창 최대화 여부 및 일반 크기 좌표를 원자적으로 저장합니다."""
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        clean_bounds = _sanitize_normal_bounds(normal_bounds)
        payload = {
            "maximized": bool(maximized),
            "normal_bounds": list(clean_bounds) if clean_bounds is not None else None,
        }
        _write_json_atomic(state_path, payload)
        return True
    except Exception:
        return False


def _apply_dwm_win11_frame(hwnd: int, *, maximized: bool) -> None:
    """Windows 11 DWM 다크 프레임·둥근 모서리·미세 외곽 테두리를 상태에 맞게 적용합니다."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        import ctypes
        import ctypes.wintypes as wt

        dwm = ctypes.WinDLL("dwmapi", use_last_error=False)
        h = wt.HWND(hwnd)
        # 20: DWMWA_USE_IMMERSIVE_DARK_MODE (Windows 11 다크 섀도·애니메이션 연동)
        dark_val = ctypes.c_int(1)
        dwm.DwmSetWindowAttribute(h, 20, ctypes.byref(dark_val), ctypes.sizeof(dark_val))
        # 33: DWMWA_WINDOW_CORNER_PREFERENCE (최대화 시 직각=1, 일반 시 둥근 모서리=2)
        corner_val = ctypes.c_int(1 if maximized else 2)
        dwm.DwmSetWindowAttribute(h, 33, ctypes.byref(corner_val), ctypes.sizeof(corner_val))
        # 34: DWMWA_BORDER_COLOR (일반 창에는 절제된 1px 다크 보더 #2b3240, 최대화 시 제거)
        border_val = ctypes.c_uint(0xFFFFFFFE if maximized else 0x0040322B)
        dwm.DwmSetWindowAttribute(h, 34, ctypes.byref(border_val), ctypes.sizeof(border_val))
    except Exception:
        pass


def _is_pid_running(pid: int | None) -> bool:
    """대상 OS 프로세스가 아직 살아 있는지 확인합니다."""
    if not pid or int(pid) <= 0:
        return False
    target = int(pid)
    if sys.platform == "win32":
        try:
            import ctypes
            import ctypes.wintypes as wt

            kernel = ctypes.WinDLL("kernel32", use_last_error=False)
            kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
            kernel.OpenProcess.restype = wt.HANDLE
            kernel.CloseHandle.argtypes = [wt.HANDLE]
            kernel.CloseHandle.restype = wt.BOOL
            # SYNCHRONIZE (0x00100000) | PROCESS_QUERY_LIMITED_INFORMATION (0x1000)
            handle = kernel.OpenProcess(0x00101000, False, target)
            if not handle:
                return False
            try:
                import _winapi

                return _winapi.WaitForSingleObject(int(handle), 0) != 0
            finally:
                kernel.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(target, 0)
        return True
    except OSError:
        return False


def _wait_pid_exit(pid: int | None, timeout: float = 5.0) -> bool:
    if not _is_pid_running(pid):
        return True
    deadline = time.monotonic() + max(0.1, float(timeout))
    while time.monotonic() < deadline:
        if not _is_pid_running(pid):
            return True
        time.sleep(0.08)
    return not _is_pid_running(pid)


def _takeover_flag_path(state_root: Path, launcher_pid: int) -> Path:
    return state_root / f"desktop_takeover_{int(launcher_pid)}.flag"


def _reload_flag_path(state_root: Path, launcher_pid: int) -> Path:
    return state_root / f"desktop_reload_{launcher_pid}.flag"


def _code_revision() -> tuple[tuple, tuple, tuple]:
    """UI, 서버(api/core/config/server), 데스크톱 런처 파일 상태를 각각 수집합니다."""
    return collect_code_revision(BASE_DIR)


def _write_takeover_flag(state_root: Path, launcher_pid: int | None) -> None:
    if not launcher_pid or int(launcher_pid) <= 0 or int(launcher_pid) == os.getpid():
        return
    try:
        state_root.mkdir(parents=True, exist_ok=True)
        _takeover_flag_path(state_root, int(launcher_pid)).write_text("1", encoding="utf-8")
    except OSError:
        pass


def _consume_takeover_flag(state_root: Path, launcher_pid: int) -> bool:
    flag = _takeover_flag_path(state_root, int(launcher_pid))
    if not flag.is_file():
        return False
    try:
        flag.unlink(missing_ok=True)
    except OSError:
        pass
    return True


def ensure_app_icon(icon_path: Path = APP_ICON_PATH) -> Optional[Path]:
    """ui/logo.svg 디자인 기반의 다중 해상도 Windows 작업표시줄 아이콘(.ico)을 생성·보장합니다."""
    if icon_path.is_file() and icon_path.stat().st_size > 1024:
        return icon_path
    try:
        from PIL import Image, ImageDraw

        size = 512
        scale = size / 40.0
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))

        # #3b82f6 -> #06b6d4 대각 선형 그라데이션 배경
        grad = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        px = grad.load()
        c0 = (59, 130, 246)
        c1 = (6, 182, 212)
        denom = float(max(1, (size - 1) * 2))
        for y in range(size):
            for x in range(size):
                t = (x + y) / denom
                r = int(c0[0] + (c1[0] - c0[0]) * t)
                g = int(c0[1] + (c1[1] - c0[1]) * t)
                b = int(c0[2] + (c1[2] - c0[2]) * t)
                px[x, y] = (r, g, b, 255)

        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, size - 1, size - 1],
            radius=int(round(10 * scale)),
            fill=255,
        )
        img.paste(grad, (0, 0), mask)

        draw = ImageDraw.Draw(img)
        # 재생 삼각형 (M16 10.5 L26.5 17 L16 23.5 Z)
        draw.polygon(
            [
                (16 * scale, 10.5 * scale),
                (26.5 * scale, 17 * scale),
                (16 * scale, 23.5 * scale),
            ],
            fill=(255, 255, 255, 255),
        )
        # 상단 자막 바 (x=9.5, y=27.5, w=21, h=3, rx=1.5)
        draw.rounded_rectangle(
            [9.5 * scale, 27.5 * scale, 30.5 * scale, 30.5 * scale],
            radius=1.5 * scale,
            fill=(255, 255, 255, 255),
        )
        # 하단 자막 바 (x=13, y=32.5, w=14, h=2.4, opacity=0.65)
        draw.rounded_rectangle(
            [13 * scale, 32.5 * scale, 27 * scale, 34.9 * scale],
            radius=1.2 * scale,
            fill=(255, 255, 255, int(255 * 0.65)),
        )

        icon_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(
            icon_path,
            format="ICO",
            sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)],
        )
        return icon_path
    except Exception:
        return icon_path if icon_path.is_file() else None


def _set_windows_app_user_model_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.WinDLL("shell32", use_last_error=False).SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass

_RESIZE_HIT_TEST = {
    "left": 10,
    "right": 11,
    "top": 12,
    "top-left": 13,
    "top-right": 14,
    "bottom": 15,
    "bottom-left": 16,
    "bottom-right": 17,
}

_LOADING_HTML = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 100%; height: 100%;
    background: #0b0d12; color: #f3f5f8;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    overflow: hidden; user-select: none;
  }
  .frame {
    width: 100%; height: 100%;
    border: 1px solid rgba(255,255,255,0.08);
    display: flex; flex-direction: column;
  }
  .bar {
    height: 44px; padding: 0 14px;
    display: flex; align-items: center; justify-content: space-between;
    border-bottom: 1px solid rgba(255,255,255,0.06);
    background: #10131a;
    cursor: default;
  }
  .brand { display: flex; align-items: center; gap: 10px; font-weight: 700; font-size: 14px; }
  .close-btn {
    width: 30px; height: 26px; border: 0; border-radius: 6px;
    background: transparent; color: #9ea7b3; font-size: 14px; cursor: pointer;
  }
  .close-btn:hover { background: #e5484d; color: #fff; }
  .center {
    flex: 1; display: flex; flex-direction: column;
    align-items: center; justify-content: center; gap: 14px;
  }
  .spinner {
    width: 30px; height: 30px; border-radius: 50%;
    border: 2.5px solid rgba(59,124,240,0.25);
    border-top-color: #3b7cf0;
    animation: spin 0.8s linear infinite;
  }
  .msg { font-size: 14px; color: #c7d0dd; }
  .sub { font-size: 12px; color: #7e8896; }
  @keyframes spin { to { transform: rotate(360deg); } }
</style>
</head>
<body>
  <div class="frame">
    <div class="bar" onmousedown="if(event.target===this||event.target.closest('.brand')){window.pywebview&&window.pywebview.api.start_drag();}">
      <div class="brand">
        <svg width="22" height="22" viewBox="0 0 40 40" xmlns="http://www.w3.org/2000/svg">
          <rect width="40" height="40" rx="10" fill="#3b7cf0"/>
          <path d="M16 10.5L26.5 17L16 23.5V10.5Z" fill="#ffffff"/>
          <rect x="9.5" y="27.5" width="21" height="3" rx="1.5" fill="#ffffff"/>
          <rect x="13" y="32.5" width="14" height="2.4" rx="1.2" fill="#ffffff" fill-opacity="0.65"/>
        </svg>
        <span>SnapPlayer</span>
      </div>
      <button class="close-btn" type="button" onclick="window.pywebview&&window.pywebview.api.request_app_close()" title="닫기">✕</button>
    </div>
    <div class="center">
      <div class="spinner"></div>
      <div id="loadingMsg" class="msg">SnapPlayer 엔진을 준비하고 있습니다…</div>
      <div id="loadingSub" class="sub">로컬 서버 및 GPU 환경 확인 중</div>
    </div>
  </div>
</body>
</html>
"""


def _resolve_python_for_server() -> str:
    """pythonw에서 실행 중이어도 서버 프로세스는 인코딩/시그널이 안정적인 python.exe로 기동합니다."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        candidate = exe.with_name("python.exe")
        if candidate.is_file():
            return str(candidate)
    return str(exe)


def _compute_drag_restore_bounds(
    cursor_pos: tuple[int, int],
    workarea: tuple[int, int, int, int],
    normal_bounds: Optional[tuple[int, int, int, int]],
) -> tuple[int, int, int, int]:
    """최대화 상태에서 드래그 시 커서 비율을 유지해 복원할 창 좌표를 계산합니다."""
    wa_x, wa_y, wa_w, wa_h = workarea
    cx, cy = cursor_pos
    nb = _sanitize_normal_bounds(normal_bounds)
    norm_w = min(wa_w, nb[2]) if nb else min(wa_w, max(MIN_WINDOW_SIZE[0], round(wa_w * 0.8)))
    norm_h = min(wa_h, nb[3]) if nb else min(wa_h, max(MIN_WINDOW_SIZE[1], round(wa_h * 0.8)))
    ratio_x = max(0.0, min(1.0, (cx - wa_x) / max(1, wa_w)))
    ratio_y = max(0.0, min(1.0, (cy - wa_y) / max(1, wa_h)))
    raw_x = cx - round(norm_w * ratio_x)
    raw_y = cy - round(norm_h * ratio_y)
    new_x = max(wa_x, min(wa_x + wa_w - norm_w, raw_x))
    new_y = max(wa_y, min(wa_y + wa_h - norm_h, raw_y))
    return (int(new_x), int(new_y), int(norm_w), int(norm_h))


def _build_clipboard_fallback_bitmap(Drawing: Any, width: int = 122, height: int = 69) -> Any:
    """원격 썸네일이 없거나 꺼져 있을 때 빈 회색 상자 대신 깔끔한 YouTube 재생 배지 비트맵을 생성합니다."""
    bmp = Drawing.Bitmap(width, height)
    gfx = Drawing.Graphics.FromImage(bmp)
    try:
        gfx.SmoothingMode = Drawing.Drawing2D.SmoothingMode.AntiAlias
        gfx.Clear(Drawing.Color.FromArgb(26, 29, 38))
        border_pen = Drawing.Pen(Drawing.Color.FromArgb(52, 58, 74), 1.0)
        gfx.DrawRectangle(border_pen, 0, 0, width - 1, height - 1)
        border_pen.Dispose()

        badge_w, badge_h = 44, 30
        bx = (width - badge_w) // 2
        by = (height - badge_h) // 2
        radius = 8
        path = Drawing.Drawing2D.GraphicsPath()
        d = radius * 2
        path.AddArc(bx, by, d, d, 180, 90)
        path.AddArc(bx + badge_w - d, by, d, d, 270, 90)
        path.AddArc(bx + badge_w - d, by + badge_h - d, d, d, 0, 90)
        path.AddArc(bx, by + badge_h - d, d, d, 90, 90)
        path.CloseFigure()
        red_brush = Drawing.SolidBrush(Drawing.Color.FromArgb(230, 33, 23))
        gfx.FillPath(red_brush, path)
        red_brush.Dispose()
        path.Dispose()

        tri = [
            Drawing.Point(bx + 17, by + 9),
            Drawing.Point(bx + 17, by + badge_h - 9),
            Drawing.Point(bx + badge_w - 13, by + badge_h // 2),
        ]
        white_brush = Drawing.SolidBrush(Drawing.Color.White)
        gfx.FillPolygon(white_brush, tri)
        white_brush.Dispose()
    finally:
        gfx.Dispose()
    return bmp


_CLIPBOARD_THUMB_CACHE: dict[str, bytes] = {}
_CLIPBOARD_THUMB_HTTP: Any = None


def _fetch_youtube_thumbnail_bytes(video_id: str, timeout: float = 1.4) -> Optional[bytes]:
    """연결 재사용(keep-alive) + 인메모리 캐시로 mqdefault/hqdefault 썸네일을 초고속으로 조회합니다."""
    global _CLIPBOARD_THUMB_HTTP
    vid = str(video_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
        return None
    cached = _CLIPBOARD_THUMB_CACHE.get(vid)
    if cached:
        return cached
    try:
        import httpx  # type: ignore

        if _CLIPBOARD_THUMB_HTTP is None or _CLIPBOARD_THUMB_HTTP.is_closed:
            _CLIPBOARD_THUMB_HTTP = httpx.Client(
                timeout=httpx.Timeout(timeout, connect=0.8),
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0"},
            )
        for variant in ("mqdefault.jpg", "hqdefault.jpg"):
            try:
                resp = _CLIPBOARD_THUMB_HTTP.get(f"https://i.ytimg.com/vi/{vid}/{variant}")
                if resp.status_code == 200 and len(resp.content) > 512:
                    if len(_CLIPBOARD_THUMB_CACHE) >= 32:
                        _CLIPBOARD_THUMB_CACHE.pop(next(iter(_CLIPBOARD_THUMB_CACHE)))
                    _CLIPBOARD_THUMB_CACHE[vid] = resp.content
                    return resp.content
            except Exception:
                continue
    except Exception:
        pass
    for variant in ("mqdefault.jpg", "hqdefault.jpg"):
        url = f"https://i.ytimg.com/vi/{vid}/{variant}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
                if data and len(data) > 512:
                    if len(_CLIPBOARD_THUMB_CACHE) >= 32:
                        _CLIPBOARD_THUMB_CACHE.pop(next(iter(_CLIPBOARD_THUMB_CACHE)))
                    _CLIPBOARD_THUMB_CACHE[vid] = data
                    return data
        except Exception:
            continue
    return None


class DesktopAppSession:
    """데스크톱 창 수명주기와 백그라운드 서버 프로세스·단계별 안전 종료를 통합 관리합니다."""

    def __init__(
        self,
        *,
        restart: bool = True,
        preferred_port: Optional[int] = None,
        window_state_path: Optional[Path] = None,
    ) -> None:
        self.restart = restart
        self.preferred_port = preferred_port
        self.settings = load_settings()
        self.host = self.settings.substream_host
        self.port = int(preferred_port or self.settings.substream_port)
        self.token = secrets.token_urlsafe(32)
        self.state_root = DATA_DIR / "tmp"
        self.state_root.mkdir(parents=True, exist_ok=True)
        self.owner_lock = ConsoleOwnerLock(self.state_root / "console_owner.lock")
        self.owner_path = self.state_root / "console_owner.json"
        self.state_dir_obj: Optional[tempfile.TemporaryDirectory[str]] = None
        self.server_proc: Any = None
        self.server_pid: Optional[int] = None
        self.window: Optional[webview.Window] = None
        self.allow_destroy = False
        self._closing_lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._loaded_code = _code_revision()
        self._reload_server_failed = False
        self._skip_next_loaded_focus = False
        self._closing_started = False
        self.window_state_path = Path(window_state_path) if window_state_path else WINDOW_STATE_PATH
        self._reload_window_state()
        self._state_saved_on_close = False
        self._split_save_ok = True
        self._yt_home_lock = threading.Lock()
        self._yt_home_ctrl: Any = None
        self._yt_home_core: Any = None
        self._yt_home_initializing = False
        self._yt_home_ready = False
        self._yt_home_recovering = False
        self._yt_home_resize_hooked = False
        self._yt_home_ad_filter_enabled = True
        self._yt_home_script_id: Optional[str] = None
        self._yt_home_visible = False
        self._yt_home_return_preparing = False
        self._yt_home_pending_rect: Optional[dict[str, Any]] = None
        self._yt_home_pending_url: Optional[str] = None
        self._yt_home_pending_playback: Optional[dict[str, Any]] = None
        self._yt_home_cancelled_restores: deque[str] = deque(maxlen=16)
        self._yt_home_fullscreen_restore: Optional[tuple[Any, tuple[int, int, int, int]]] = None
        self._yt_home_capture_seq = 0
        self._yt_home_pushed_revision: int = -1
        self._yt_home_state: dict[str, Any] = {
            "revision": 0,
            "supported": sys.platform == "win32",
            "ready": False,
            "visible": False,
            "url": _YT_BROWSER_HOME_URL,
            "title": "YouTube",
            "canGoBack": False,
            "canGoForward": False,
            "loggedIn": False,
            "adFilterEnabled": None,
            "error": "",
            "errorCode": "",
        }

    def _reload_window_state(self) -> None:
        saved_window_state = load_window_state(self.window_state_path)
        self._normal_bounds: Optional[tuple[int, int, int, int]] = saved_window_state.get("normal_bounds")
        self._manual_maximized = bool(saved_window_state.get("maximized", False))
        self._window_transition = None

    def _run_on_ui_thread(self, fn: Any) -> Any:
        native = getattr(self.window, "native", None) if self.window else None
        if native is None:
            return None
        try:
            if getattr(native, "InvokeRequired", False):
                import System  # type: ignore

                result_box: list[Any] = []
                done = threading.Event()

                def _invoke() -> None:
                    try:
                        result_box.append(fn(native))
                    finally:
                        done.set()

                native.Invoke(System.Action(_invoke))
                done.wait(timeout=2.0)
                return result_box[0] if result_box else None
            return fn(native)
        except Exception:
            return None

    def _restore_normal_window(self, native: Any) -> tuple[Any, bool]:
        """저장된 WinForms 좌표를 현재 모니터 작업영역에 맞춰 복원합니다."""
        import System.Drawing as Drawing  # type: ignore
        import System.Windows.Forms as WinForms  # type: ignore

        def _prepare(workarea: Any, bounds: tuple[int, int, int, int]) -> tuple[float, int, int]:
            # 이전 모니터의 DPI나 최소 크기가 새 모니터 선택에 영향을 주지 않도록 먼저 배치합니다.
            native.MinimumSize = Drawing.Size(1, 1)
            native.SetBounds(*bounds)
            scale = max(1, int(getattr(native, "DeviceDpi", 96)) / 96)
            min_w = min(int(workarea.Width), round(MIN_WINDOW_SIZE[0] * scale))
            min_h = min(int(workarea.Height), round(MIN_WINDOW_SIZE[1] * scale))
            native.MinimumSize = Drawing.Size(min_w, min_h)
            return scale, min_w, min_h

        native.StartPosition = WinForms.FormStartPosition.Manual
        bounds = _sanitize_normal_bounds(self._normal_bounds)
        if bounds is not None:
            for screen in WinForms.Screen.AllScreens:
                wa = screen.WorkingArea
                if not _fits_workarea(bounds, _rect_bounds(wa)):
                    continue
                _, _, width, height = bounds
                _, min_w, min_h = _prepare(wa, bounds)
                if width >= min_w and height >= min_h:
                    native.SetBounds(*bounds)
                    native.MaximizedBounds = wa
                    return wa, True
                break

        wa = WinForms.Screen.PrimaryScreen.WorkingArea
        area = _rect_bounds(wa)
        scale, _, _ = _prepare(wa, _centered_window_bounds(area, DEFAULT_WIN_WIDTH, DEFAULT_WIN_HEIGHT))
        bounds = _centered_window_bounds(
            area, round(DEFAULT_WIN_WIDTH * scale), round(DEFAULT_WIN_HEIGHT * scale)
        )
        native.SetBounds(*bounds)
        native.MaximizedBounds = wa
        self._normal_bounds = bounds
        return wa, False

    def _apply_win32_window_polish(self) -> None:
        """Windows 프레임리스 창에 아이콘·둥근 모서리·작업영역 기준 최대화 보정을 적용합니다."""
        if sys.platform != "win32":
            return

        icon_path = ensure_app_icon()

        def _apply(native: Any) -> None:
            import ctypes
            import ctypes.wintypes as wt

            hwnd = native.Handle.ToInt32()
            # 작업표시줄 및 Alt+Tab 아이콘 명시적 적용 (WinForms + Win32 WM_SETICON)
            if icon_path and icon_path.is_file():
                try:
                    import System.Drawing as Drawing  # type: ignore

                    native.ShowIcon = True
                    native.Icon = Drawing.Icon(str(icon_path))
                except Exception:
                    pass
                try:
                    user32 = ctypes.WinDLL("user32", use_last_error=False)
                    user32.LoadImageW.argtypes = [
                        wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT,
                    ]
                    user32.LoadImageW.restype = wt.HANDLE
                    hicon_big = user32.LoadImageW(None, str(icon_path), 1, 48, 48, 0x0010)
                    hicon_sm = user32.LoadImageW(None, str(icon_path), 1, 16, 16, 0x0010)
                    if hicon_big:
                        user32.SendMessageW(wt.HWND(hwnd), 0x0080, 1, hicon_big)  # ICON_BIG
                    if hicon_sm:
                        user32.SendMessageW(wt.HWND(hwnd), 0x0080, 0, hicon_sm)  # ICON_SMALL
                except Exception:
                    pass

            try:
                wa, restored = self._restore_normal_window(native)
                self._manual_maximized = self._manual_maximized and restored
                if self._manual_maximized:
                    native.SetBounds(*_rect_bounds(wa))
            except Exception:
                pass
            _apply_dwm_win11_frame(hwnd, maximized=self._manual_maximized)

        self._run_on_ui_thread(_apply)

    def _find_main_webview_control(self, native: Any) -> Any:
        """자식 YouTube 홈 웹뷰를 제외한 메인 앱 WebView2 컨트롤을 반환합니다."""
        controls = getattr(native, "Controls", None)
        if controls is None:
            return None
        for i in range(controls.Count):
            ctrl = controls[i]
            if str(getattr(ctrl, "Tag", "") or "") == _YT_HOME_CONTROL_TAG:
                continue
            if getattr(ctrl, "CoreWebView2", None) is not None or hasattr(ctrl, "Reload"):
                return ctrl
        return None

    def _focus_webview(self) -> None:
        def _focus(native: Any) -> None:
            try:
                native.Activate()
                if self._yt_home_fullscreen_restore is not None and self._yt_home_ctrl is not None:
                    self._yt_home_ctrl.BringToFront()
                    self._yt_home_ctrl.Focus()
                    return
                # 부모 Form이 아닌 메인 앱 WebView2 컨트롤만 앞으로/포커스(자식 YouTube 홈 웹뷰 제외)
                ctrl = self._find_main_webview_control(native)
                if ctrl is not None:
                    ctrl.Visible = True
                    ctrl.BringToFront()
                    ctrl.Focus()
                    yt_ctrl = self._yt_home_ctrl
                    if yt_ctrl is not None and self._yt_home_visible:
                        yt_ctrl.BringToFront()
            except Exception:
                pass

        self._run_on_ui_thread(_focus)
        if self.window is not None and self._yt_home_fullscreen_restore is None:
            try:
                self.window.evaluate_js("window.focus();")
            except Exception:
                pass

    def _attach_webview_recovery_guard(self, target_url: str) -> None:
        """WebView2 렌더러 프로세스 예기치 종료 시 검은 화면 방지를 위해 자동 복구합니다."""
        if sys.platform != "win32":
            return

        def _hook(native: Any) -> None:
            try:
                ctrl = self._find_main_webview_control(native)
                if ctrl is None:
                    return
                core = getattr(ctrl, "CoreWebView2", None)
                if core is None:
                    return

                def _on_process_failed(_sender: Any, _args: Any) -> None:
                    if self.allow_destroy or self._closing_started:
                        return
                    try:
                        ctrl.Reload()
                    except Exception:
                        try:
                            self.window.load_url(target_url)
                        except Exception:
                            pass

                core.ProcessFailed += _on_process_failed
                ctrl.Visible = True
                ctrl.BringToFront()
            except Exception:
                pass

        self._run_on_ui_thread(_hook)

    def _update_youtube_home_state_locked(self, **changes: Any) -> None:
        if any(self._yt_home_state.get(name) != value for name, value in changes.items()):
            self._yt_home_state.update(changes)
            self._yt_home_state["revision"] += 1

    def _push_youtube_home_event(self, callback: str, payload: dict[str, Any]) -> None:
        window = self.window
        if window is None or self.allow_destroy or self._closing_started:
            return
        js = f"window.{callback}?.({json.dumps(payload, ensure_ascii=False)});"

        def send() -> None:
            try:
                window.evaluate_js(js)
            except Exception:
                pass

        threading.Thread(target=send, daemon=True, name="yt-home-event").start()

    def _push_youtube_home_state(self) -> None:
        with self._yt_home_lock:
            rev = int(self._yt_home_state["revision"])
            if rev == self._yt_home_pushed_revision:
                return
            self._yt_home_pushed_revision = rev
            snapshot = dict(self._yt_home_state)
        self._push_youtube_home_event("__snapUpdateYoutubeHomeState", snapshot)

    def _apply_youtube_home_bounds(self, native: Any, *, docked_bounds: Optional[tuple[int, int, int, int]] = None) -> None:
        """WinForms UI 스레드에서 자식 YouTube WebView2 좌표와 표시 여부를 갱신합니다."""
        ctrl = self._yt_home_ctrl
        if ctrl is None:
            return
        with self._yt_home_lock:
            visible = bool(self._yt_home_visible)
            pending_rect = dict(self._yt_home_pending_rect) if self._yt_home_pending_rect else None
        fullscreen = self._yt_home_fullscreen_restore is not None
        if (self._yt_home_return_preparing and not visible and not fullscreen
                and self._yt_home_ready and not self._closing_started and not self.allow_destroy):
            client = native.ClientSize
            width, height = max(1, int(client.Width)), max(1, int(client.Height))
            # Keep WebView2 rendering behind the main view so it can replace its last presented frame.
            ctrl.SendToBack()
            ctrl.SetBounds(0, 0, width, height)
            ctrl.Visible = True
            return
        if (not visible and not fullscreen) or not self._yt_home_ready or self._closing_started or self.allow_destroy:
            ctrl.Visible = False
            return
        client = getattr(native, "ClientSize", None)
        bounds = docked_bounds
        if client is not None:
            width, height = int(client.Width), int(client.Height)
            if fullscreen:
                bounds = (0, 0, width, height)
            elif bounds is None and pending_rect is not None:
                bounds = _scale_dom_rect_to_client(pending_rect, width, height)
        if bounds is None:
            ctrl.Visible = False
            return
        px, py, pw, ph = bounds
        ctrl.SetBounds(px, py, pw, ph)
        ctrl.Visible = True
        ctrl.BringToFront()

    def _set_youtube_home_fullscreen(self, native: Any, enabled: bool) -> bool:
        """Match the host window and its child WebView2 to YouTube's HTML fullscreen state."""
        restore = self._yt_home_fullscreen_restore
        if enabled == (restore is not None):
            return enabled
        if enabled:
            ctrl = self._yt_home_ctrl
            with self._yt_home_lock:
                visible = self._yt_home_visible
            if (ctrl is None or not visible or self._closing_started or self.allow_destroy
                    or native.is_fullscreen or self._window_transition is not None):
                return False
            self.persist_window_state()
            self._yt_home_fullscreen_restore = (native.WindowState, _rect_bounds(ctrl.Bounds))
            try:
                # pywebview's WinForms toggle uses Screen.Bounds, including the taskbar area.
                native.toggle_fullscreen()
            finally:
                if not native.is_fullscreen:
                    self._yt_home_fullscreen_restore = None
            self._apply_youtube_home_bounds(native)
            if self._yt_home_fullscreen_restore is not None:
                ctrl.Focus()
            return self._yt_home_fullscreen_restore is not None

        previous_state, docked_bounds = restore
        self._yt_home_fullscreen_restore = None
        if native.is_fullscreen:
            native.toggle_fullscreen()
        if str(previous_state) == "Maximized":
            native.WindowState = previous_state
        _apply_dwm_win11_frame(native.Handle.ToInt64(), maximized=self._manual_maximized or str(previous_state) == "Maximized")
        self._apply_youtube_home_bounds(native, docked_bounds=docked_bounds)
        return False

    def _exit_youtube_home_fullscreen(self, native: Any) -> None:
        if self._yt_home_fullscreen_restore is None:
            return
        self._set_youtube_home_fullscreen(native, False)
        core = self._yt_home_core
        if core is not None and core.ContainsFullScreenElement:
            core.ExecuteScriptAsync("if (document.fullscreenElement) document.exitFullscreen().catch(() => {});")

    def _reset_youtube_home_browser(self, native: Any, code: str, detail: str) -> None:
        self._set_youtube_home_fullscreen(native, False)
        ctrl = self._yt_home_ctrl
        self._yt_home_ctrl = None
        self._yt_home_core = None
        self._yt_home_ready = False
        self._yt_home_initializing = False
        self._yt_home_recovering = False
        self._yt_home_ad_filter_enabled = True
        self._yt_home_script_id = None
        with self._yt_home_lock:
            playback = self._yt_home_pending_playback
            self._yt_home_pending_playback = None
            if playback:
                self._yt_home_pending_url = None
            self._update_youtube_home_state_locked(ready=False, errorCode=code, error=detail, adFilterEnabled=None)
        if ctrl is not None:
            try:
                native.Controls.Remove(ctrl)
                ctrl.Dispose()
            except Exception:
                pass
        if playback and playback.get("requestId"):
            self._push_youtube_home_event("__snapYoutubeRestoreResult", {
                "requestId": playback["requestId"], "result": "unavailable",
            })
        self._push_youtube_home_state()

    def _recover_youtube_home_browser(self, native: Any, ctrl: Any, kind: str) -> None:
        if ctrl is not self._yt_home_ctrl or self._closing_started or self.allow_destroy:
            return
        if kind == "RenderProcessExited" and self._yt_home_ready and not self._yt_home_recovering:
            self._set_youtube_home_fullscreen(native, False)
            self._yt_home_recovering = True
            self._yt_home_ready = False
            with self._yt_home_lock:
                self._update_youtube_home_state_locked(ready=False)
            self._apply_youtube_home_bounds(native)
            self._push_youtube_home_state()
            try:
                self._yt_home_core.Reload()
                return
            except Exception:
                pass
        self._reset_youtube_home_browser(native, "webview_process_failed", kind)

    def _ensure_youtube_home_browser(self, native: Any) -> None:
        """메인 WebView2와 동일한 UserDataFolder 환경을 공유하는 자식 YouTube WebView2를 초기화합니다."""
        if sys.platform != "win32":
            return
        if self._yt_home_ctrl is not None or self._yt_home_initializing:
            return
        main_ctrl = self._find_main_webview_control(native)
        main_core = getattr(main_ctrl, "CoreWebView2", None) if main_ctrl is not None else None
        if main_core is None:
            with self._yt_home_lock:
                self._update_youtube_home_state_locked(
                    ready=False, errorCode="main_webview_not_ready", error="메인 WebView2 환경이 아직 준비되지 않았습니다.",
                )
            return

        self._yt_home_initializing = True
        try:
            import System.Drawing as Drawing  # type: ignore
            import System.Windows.Forms as WinForms  # type: ignore
            from Microsoft.Web.WebView2.WinForms import WebView2  # type: ignore
            from System import Action, Uri  # type: ignore

            ctrl = WebView2()
            ctrl.Tag = _YT_HOME_CONTROL_TAG
            ctrl.Dock = getattr(WinForms.DockStyle, "None")
            ctrl.Visible = False
            ctrl.DefaultBackgroundColor = Drawing.Color.FromArgb(255, 11, 13, 18)
            native.Controls.Add(ctrl)
            self._yt_home_ctrl = ctrl

            def _refresh_nav_flags(core: Any) -> None:
                if ctrl is not self._yt_home_ctrl:
                    return
                with self._yt_home_lock:
                    src = str(getattr(core, "Source", "") or self._yt_home_state.get("url") or _YT_BROWSER_HOME_URL)
                    title = str(getattr(core, "DocumentTitle", "") or self._yt_home_state.get("title") or "YouTube")
                    self._update_youtube_home_state_locked(
                        url=src if src != "about:blank" else self._yt_home_state["url"], title=title,
                        canGoBack=bool(getattr(core, "CanGoBack", False)), canGoForward=bool(getattr(core, "CanGoForward", False)),
                    )
                self._push_youtube_home_state()

            def _on_ready(_sender: Any, args: Any) -> None:
                if ctrl is not self._yt_home_ctrl:
                    return
                if not getattr(args, "IsSuccess", False):
                    err = str(getattr(args, "InitializationException", "") or "WebView2 초기화 실패")
                    native.BeginInvoke(Action(lambda: self._reset_youtube_home_browser(native, "webview_init_failed", err)))
                    return
                core = ctrl.CoreWebView2
                self._yt_home_core = core
                settings = core.Settings
                settings.IsScriptEnabled = True
                settings.IsWebMessageEnabled = True
                settings.AreDefaultScriptDialogsEnabled = True
                settings.IsStatusBarEnabled = False
                settings.AreDevToolsEnabled = False
                settings.IsSwipeNavigationEnabled = True
                settings.IsBuiltInErrorPageEnabled = True
                for opt_name in ("IsPasswordAutosaveEnabled", "IsGeneralAutofillEnabled"):
                    try:
                        setattr(settings, opt_name, True)
                    except Exception:
                        pass
                try:
                    _install_youtube_ad_request_filter(core, lambda: self._yt_home_ad_filter_enabled)
                except Exception as exc:
                    # Older WebView2 runtimes can still apply the page's ad display filter.
                    print(f"[SnapPlayer] YouTube ad request filter unavailable: {exc}", file=sys.stderr)

                def _on_new_window(_s: Any, nw_args: Any) -> None:
                    uri = str(nw_args.get_Uri() or "")
                    nw_args.set_Handled(True)
                    if _is_allowed_youtube_browser_url(uri):
                        try:
                            core.Navigate(uri)
                        except Exception:
                            pass
                    elif uri.startswith(("https://", "http://")):
                        self._open_external_url(uri)

                def _on_history_changed(_s: Any, _h_args: Any) -> None:
                    _refresh_nav_flags(core)

                def _on_title_changed(_s: Any, _t_args: Any) -> None:
                    _refresh_nav_flags(core)

                def _on_fullscreen_changed(_s: Any, _args: Any) -> None:
                    if ctrl is not self._yt_home_ctrl:
                        return
                    enabled = bool(core.ContainsFullScreenElement)
                    if enabled and not self._set_youtube_home_fullscreen(native, True):
                        core.ExecuteScriptAsync("document.exitFullscreen().catch(() => {});")
                    elif not enabled:
                        self._set_youtube_home_fullscreen(native, False)

                def _on_process_failed(_s: Any, args: Any) -> None:
                    kind = str(getattr(args, "ProcessFailedKind", ""))
                    if kind in {"RenderProcessExited", "BrowserProcessExited"}:
                        native.BeginInvoke(Action(lambda: self._recover_youtube_home_browser(native, ctrl, kind)))

                core.NewWindowRequested += _on_new_window
                core.HistoryChanged += _on_history_changed
                core.DocumentTitleChanged += _on_title_changed
                core.ContainsFullScreenElementChanged += _on_fullscreen_changed
                core.ProcessFailed += _on_process_failed

                def _open_initial_page(_native: Any) -> None:
                    if ctrl is not self._yt_home_ctrl or self._closing_started or self.allow_destroy or ctrl.IsDisposed:
                        return
                    self._yt_home_initializing = False
                    with self._yt_home_lock:
                        self._yt_home_ready = True
                        self._update_youtube_home_state_locked(
                            ready=True, errorCode="", error="",
                            adFilterEnabled=self._yt_home_ad_filter_enabled if self._yt_home_script_id else None,
                        )
                        target = self._yt_home_pending_url or self._yt_home_state["url"]
                        self._yt_home_pending_url = None
                    self._apply_youtube_home_bounds(native)
                    try:
                        core.Navigate(target)
                    except Exception:
                        try:
                            ctrl.Source = Uri(target)
                        except Exception:
                            pass
                    self._push_youtube_home_state()

                try:
                    registration = core.AddScriptToExecuteOnDocumentCreatedAsync(_YT_HOME_INJECT_JS)
                    def _script_registered() -> None:
                        if registration.IsFaulted:
                            print(f"[SnapPlayer] YouTube document script unavailable: {registration.Exception}", file=sys.stderr)

                        def _registered(native_window: Any) -> None:
                            if ctrl is not self._yt_home_ctrl:
                                return
                            if not registration.IsFaulted and not registration.IsCanceled:
                                self._yt_home_script_id = str(registration.Result)
                            _open_initial_page(native_window)

                        self._run_on_ui_thread(_registered)

                    registration.GetAwaiter().OnCompleted(Action(_script_registered))
                except Exception as exc:
                    print(f"[SnapPlayer] YouTube document script unavailable: {exc}", file=sys.stderr)
                    _open_initial_page(native)

            def _on_nav_starting(_sender: Any, nav_args: Any) -> None:
                uri = str(nav_args.get_Uri() or "")
                if not _is_allowed_youtube_browser_url(uri):
                    nav_args.set_Cancel(True)
                    if uri.startswith(("https://", "http://")):
                        self._open_external_url(uri)

            def _on_nav_completed(_sender: Any, _nav_args: Any) -> None:
                if ctrl is not self._yt_home_ctrl:
                    return
                core = getattr(ctrl, "CoreWebView2", None)
                if core is not None:
                    if self._yt_home_recovering:
                        if not getattr(_nav_args, "IsSuccess", False):
                            native.BeginInvoke(Action(lambda: self._recover_youtube_home_browser(native, ctrl, "ReloadFailed")))
                            return
                        self._yt_home_recovering = False
                        self._yt_home_ready = True
                        with self._yt_home_lock:
                            self._update_youtube_home_state_locked(ready=True, errorCode="", error="")
                        self._apply_youtube_home_bounds(native)
                    _refresh_nav_flags(core)
                    completed = urllib.parse.urlparse(str(getattr(core, "Source", "") or ""))
                    with self._yt_home_lock:
                        playback = self._yt_home_pending_playback
                        if (not playback or _youtube_handoff_video_id(completed) != playback["id"]
                                or (playback.get("shorts") and not completed.path.startswith("/shorts/"))):
                            return
                        self._yt_home_pending_playback = None
                    if getattr(_nav_args, "IsSuccess", False):
                        core.ExecuteScriptAsync(f'window.__snapYoutubePlayback?.("restore", {json.dumps(playback)})')
                    elif playback.get("requestId"):
                        self._push_youtube_home_event("__snapYoutubeRestoreResult", {
                            "requestId": playback["requestId"], "result": "unavailable",
                        })

            def _on_web_message(_sender: Any, msg_args: Any) -> None:
                if ctrl is not self._yt_home_ctrl:
                    return
                try:
                    raw = msg_args.get_WebMessageAsJson()
                    data = json.loads(raw) if raw else None
                    if isinstance(data, str):
                        data = json.loads(data)
                except Exception:
                    return
                if not isinstance(data, dict):
                    return
                msg_type = str(data.get("type") or "")
                if msg_type == "nav_state":
                    core = getattr(ctrl, "CoreWebView2", None)
                    if core is None:
                        return
                    with self._yt_home_lock:
                        url_val = str(getattr(core, "Source", "") or "")
                        if url_val != data.get("url"):
                            return
                        self._update_youtube_home_state_locked(
                            loggedIn=bool(data.get("loggedIn", self._yt_home_state["loggedIn"])),
                        )
                    _refresh_nav_flags(core)
                elif msg_type == "handoff_control":
                    core = getattr(ctrl, "CoreWebView2", None)
                    source = str(getattr(core, "Source", "") or "")
                    try:
                        sender = urllib.parse.urlparse(str(msg_args.Source))
                        current = urllib.parse.urlparse(source)
                    except (AttributeError, ValueError):
                        return
                    if (sender.scheme != "https" or current.scheme != "https"
                            or sender.hostname != current.hostname or sender.hostname not in _YT_HOME_PLAYBACK_HOSTS):
                        return
                    action = data.get("action")
                    if action == "ready":
                        self._push_youtube_home_event("__snapYoutubeHandoffEvent", {"action": "ready"})
                    elif action in ("activate", "mounted", "cancel", "playing"):
                        video_id = _youtube_handoff_video_id(current)
                        if video_id and video_id == data.get("id"):
                            _refresh_nav_flags(core)
                            self._push_youtube_home_event("__snapYoutubeHandoffEvent", {
                                "action": action, "id": video_id, "browser": self.get_youtube_home_state(),
                            })
                elif msg_type == "playback_restore":
                    try:
                        host = urllib.parse.urlparse(str(msg_args.Source)).hostname
                    except (AttributeError, ValueError):
                        return
                    request_id = str(data.get("requestId") or "")
                    result = data.get("result")
                    if (host in _YT_HOME_PLAYBACK_HOSTS and re.fullmatch(r"[\w-]{1,80}", request_id)
                            and result in ("restored", "unavailable", "autoplayBlocked")):
                        self._push_youtube_home_event("__snapYoutubeRestoreResult", {"requestId": request_id, "result": result})

            ctrl.CoreWebView2InitializationCompleted += _on_ready
            ctrl.NavigationStarting += _on_nav_starting
            ctrl.NavigationCompleted += _on_nav_completed
            ctrl.WebMessageReceived += _on_web_message

            def _on_client_size_changed(_s: Any, _args: Any) -> None:
                if self._yt_home_fullscreen_restore is not None:
                    self._apply_youtube_home_bounds(native)

            if not self._yt_home_resize_hooked:
                native.ClientSizeChanged += _on_client_size_changed
                self._yt_home_resize_hooked = True
            ctrl.EnsureCoreWebView2Async(main_core.Environment)
        except Exception as exc:
            self._reset_youtube_home_browser(native, "webview_create_failed", str(exc) or "WebView2 생성 실패")

    def _capture_and_hide_youtube_home(self, capture_seq: int) -> bool:
        """드롭다운·모달 열림 시 현재 YouTube 프레임을 캡처해 화면에 남긴 뒤 자식 WebView2를 숨깁니다."""
        ctrl = self._yt_home_ctrl
        core = self._yt_home_core
        if ctrl is None or core is None or not self._yt_home_ready or not getattr(ctrl, "Visible", False):
            return False
        try:
            import System.IO as IO  # type: ignore
            from Microsoft.Web.WebView2.Core import CoreWebView2CapturePreviewImageFormat  # type: ignore
            from System import Action  # type: ignore
            from System.Threading.Tasks import Task  # type: ignore
        except Exception:
            return False

        ms = IO.MemoryStream()
        done_gate = threading.Event()
        gate_lock = threading.Lock()

        def _finish_hide(data_url: str) -> None:
            with self._yt_home_lock:
                still_hiding = capture_seq == self._yt_home_capture_seq and not self._yt_home_visible
            if not still_hiding:
                return
            if data_url and self.window is not None and not self.allow_destroy and not self._closing_started:
                try:
                    self.window.evaluate_js(f"window.__snapSetYoutubeHomeSnapshot?.({json.dumps(data_url)});")
                    time.sleep(0.025)
                except Exception:
                    pass
            with self._yt_home_lock:
                still_hiding = capture_seq == self._yt_home_capture_seq and not self._yt_home_visible
            if not still_hiding:
                return

            def _apply_hide(_n: Any) -> None:
                with self._yt_home_lock:
                    if capture_seq != self._yt_home_capture_seq or self._yt_home_visible:
                        return
                if self._yt_home_ctrl is not None:
                    self._yt_home_ctrl.Visible = False

            self._run_on_ui_thread(_apply_hide)

        def _failsafe() -> None:
            with gate_lock:
                if done_gate.is_set():
                    return
                done_gate.set()
            _finish_hide("")

        timer = threading.Timer(0.14, _failsafe)
        timer.daemon = True
        timer.start()

        def _on_captured(task: Any) -> None:
            timer.cancel()
            try:
                is_ok = not getattr(task, "IsFaulted", False) and not getattr(task, "IsCanceled", False)
                raw_bytes = bytes(ms.ToArray()) if is_ok else b""
            except Exception:
                raw_bytes = b""
            finally:
                try:
                    ms.Dispose()
                except Exception:
                    pass
            with gate_lock:
                if done_gate.is_set():
                    return
                done_gate.set()
            data_url = _encode_png_data_url(raw_bytes)
            threading.Thread(
                target=_finish_hide,
                args=(data_url,),
                daemon=True,
                name="yt-home-snapshot-hide",
            ).start()

        try:
            task = core.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, ms)
            task.ContinueWith(Action[Task](_on_captured))
            return True
        except Exception:
            timer.cancel()
            try:
                ms.Dispose()
            except Exception:
                pass
            return False

    def sync_youtube_home_browser(self, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """내장 YouTube 홈 WebView2의 표시 여부·도킹 좌표·대상 URL을 동기화합니다."""
        if sys.platform != "win32":
            return {"supported": False, "ready": False, "visible": False}
        data = payload if isinstance(payload, dict) else {}
        visible = bool(data.get("visible"))
        preserve_snapshot = bool(data.get("preserveSnapshot"))
        exit_fullscreen = bool(data.get("exitFullscreen")) or preserve_snapshot or self._closing_started
        nav_url = str(data.get("navigateUrl") or "").strip()
        if nav_url and not _is_allowed_youtube_browser_url(nav_url):
            nav_url = ""

        with self._yt_home_lock:
            became_visible = visible and not self._yt_home_visible
            self._yt_home_capture_seq += 1
            capture_seq = self._yt_home_capture_seq
            self._yt_home_visible = visible
            self._update_youtube_home_state_locked(visible=visible)
            if visible and all(k in data for k in ("x", "y", "width", "height", "viewportWidth", "viewportHeight")):
                self._yt_home_pending_rect = {
                    "x": data.get("x"),
                    "y": data.get("y"),
                    "width": data.get("width"),
                    "height": data.get("height"),
                    "viewportWidth": data.get("viewportWidth"),
                    "viewportHeight": data.get("viewportHeight"),
                }
            elif not visible:
                self._yt_home_pending_rect = None
            if nav_url:
                self._yt_home_pending_url = nav_url

        def _apply(native: Any) -> None:
            if visible:
                self._yt_home_return_preparing = False
            if not visible and exit_fullscreen:
                self._exit_youtube_home_fullscreen(native)
            if (visible and self._yt_home_ctrl is None and not self._yt_home_initializing
                    and (became_visible or not self.get_youtube_home_state()["errorCode"])):
                self._ensure_youtube_home_browser(native)
            if not visible and preserve_snapshot and not self._closing_started and not self.allow_destroy:
                if self._capture_and_hide_youtube_home(capture_seq):
                    return
            self._apply_youtube_home_bounds(native)
            if visible and self._yt_home_ready and self._yt_home_core is not None:
                with self._yt_home_lock:
                    target = self._yt_home_pending_url
                    self._yt_home_pending_url = None
                if target:
                    try:
                        self._yt_home_core.Navigate(target)
                    except Exception:
                        pass

        self._run_on_ui_thread(_apply)
        return self.get_youtube_home_state()

    def _toggle_youtube_home_ad_filter(self) -> None:
        core = self._yt_home_core
        previous_id = self._yt_home_script_id
        if core is None or not self._yt_home_ready or not previous_id:
            return
        if self._closing_started or self.allow_destroy or self._yt_home_pending_playback:
            return
        source = str(core.Source or "")
        if urllib.parse.urlsplit(source).hostname not in _YT_HOME_PLAYBACK_HOSTS:
            return

        from System import Action  # type: ignore

        enabled = not self._yt_home_ad_filter_enabled
        script = _YT_HOME_INJECT_JS if enabled else "window.__snapYoutubeDisableAdFilter = true;\n" + _YT_HOME_INJECT_JS
        try:
            registration = core.AddScriptToExecuteOnDocumentCreatedAsync(script)
        except Exception as exc:
            print(f"[SnapPlayer] YouTube ad filter switch unavailable: {exc}", file=sys.stderr)
            return
        self._yt_home_script_id = None

        def _apply(_native: Any) -> None:
            if core is not self._yt_home_core or self._closing_started or self.allow_destroy:
                return
            self._yt_home_script_id = previous_id
            if registration.IsFaulted or registration.IsCanceled:
                return
            replacement_id = str(registration.Result)
            try:
                if str(core.Source or "") != source or not self._yt_home_ready:
                    core.RemoveScriptToExecuteOnDocumentCreated(replacement_id)
                    return
                core.RemoveScriptToExecuteOnDocumentCreated(previous_id)
            except Exception as exc:
                try:
                    core.RemoveScriptToExecuteOnDocumentCreated(replacement_id)
                except Exception:
                    pass
                print(f"[SnapPlayer] YouTube ad filter switch unavailable: {exc}", file=sys.stderr)
                return
            self._yt_home_script_id = replacement_id
            self._yt_home_ad_filter_enabled = enabled
            with self._yt_home_lock:
                self._update_youtube_home_state_locked(adFilterEnabled=enabled)
            self._push_youtube_home_state()
            try:
                core.Reload()
            except Exception:
                core.Navigate(source)

        registration.GetAwaiter().OnCompleted(Action(lambda: self._run_on_ui_thread(_apply)))

    def _open_external_url(self, url: str) -> bool:
        """외부 HTTP(S) URL을 탐색기가 아닌 OS 기본 웹 브라우저로 엽니다."""
        clean_url = str(url or "").strip()
        try:
            parsed = urllib.parse.urlparse(clean_url)
        except ValueError:
            return False
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            return False

        def _launch(_native: Any = None) -> bool:
            if sys.platform == "win32":
                try:
                    from System.Diagnostics import Process, ProcessStartInfo  # type: ignore

                    psi = ProcessStartInfo(clean_url)
                    psi.UseShellExecute = True
                    psi.Verb = "open"
                    Process.Start(psi)
                    return True
                except Exception:
                    pass
                try:
                    import ctypes

                    rc = int(ctypes.windll.shell32.ShellExecuteW(None, "open", clean_url, None, None, 1))
                    if rc > 32:
                        return True
                except Exception:
                    pass
            try:
                return bool(webbrowser.open(clean_url, new=2))
            except Exception:
                return False

        if sys.platform == "win32" and getattr(self.window, "native", None) is not None:
            return bool(self._run_on_ui_thread(_launch))
        return _launch()

    def youtube_home_command(self, action: str, url: str = "") -> dict[str, Any]:
        """내장 YouTube 홈 WebView2의 뒤로/앞으로/새로고침/이동 명령을 실행합니다."""
        act = str(action or "").strip().lower()
        target_url = str(url or "").strip()

        if act == "open_external":
            with self._yt_home_lock:
                state_url = str(self._yt_home_state.get("url") or "").strip()
            if target_url and target_url.lower() != "about:blank" and _is_allowed_youtube_browser_url(target_url):
                ext_url = target_url
            elif state_url and state_url.lower() != "about:blank" and _is_allowed_youtube_browser_url(state_url):
                ext_url = state_url
            else:
                ext_url = _YT_BROWSER_HOME_URL
            self._open_external_url(ext_url)
            return self.get_youtube_home_state()

        if act == "toggle_ad_filter":
            self._run_on_ui_thread(lambda _native: self._toggle_youtube_home_ad_filter())
            return self.get_youtube_home_state()

        def _exec(native: Any) -> None:
            if self._yt_home_ctrl is None and not self._yt_home_initializing:
                self._ensure_youtube_home_browser(native)
            core = self._yt_home_core
            if core is None or not self._yt_home_ready:
                if act == "home":
                    with self._yt_home_lock:
                        self._yt_home_pending_url = _YT_BROWSER_HOME_URL
                elif act == "subscriptions":
                    with self._yt_home_lock:
                        self._yt_home_pending_url = _YT_BROWSER_SUBS_URL
                elif act == "navigate" and _is_allowed_youtube_browser_url(target_url):
                    with self._yt_home_lock:
                        self._yt_home_pending_url = target_url
                return
            try:
                if act == "back" and getattr(core, "CanGoBack", False):
                    core.GoBack()
                elif act == "forward" and getattr(core, "CanGoForward", False):
                    core.GoForward()
                elif act == "reload":
                    core.Reload()
                elif act == "home":
                    core.Navigate(_YT_BROWSER_HOME_URL)
                elif act == "subscriptions":
                    core.Navigate(_YT_BROWSER_SUBS_URL)
                elif act == "navigate" and target_url and _is_allowed_youtube_browser_url(target_url):
                    core.Navigate(target_url)
            except Exception:
                pass

        self._run_on_ui_thread(_exec)
        return self.get_youtube_home_state()

    def get_youtube_home_state(self) -> dict[str, Any]:
        with self._yt_home_lock:
            return dict(self._yt_home_state)

    def sync_youtube_handoff_control(self, control: dict[str, Any]) -> None:
        if not isinstance(control, dict):
            return
        video_id = str(control.get("id") or "")
        label = str(control.get("label") or "")[:120]
        if video_id and (not _YT_VIDEO_ID_RE.fullmatch(video_id) or not label):
            return
        revision = control.get("revision")
        if type(revision) is not int or not 0 < revision < 2**53:
            return
        payload = {
            "id": video_id, "label": label, "busy": control.get("busy") is True, "revision": revision,
            "confirmMount": control.get("confirmMount") is True,
            "detail": str(control.get("detail") or "")[:160],
            "cancelLabel": str(control.get("cancelLabel") or "Cancel")[:48],
        }

        def apply(_native: Any) -> None:
            core = self._yt_home_core
            if core is None:
                return
            try:
                core.ExecuteScriptAsync(f"window.__snapSetYoutubeHandoffControl?.({json.dumps(payload)});")
            except Exception:
                pass

        self._run_on_ui_thread(apply)

    def youtube_home_playback(self, action: str, playback: Optional[dict[str, Any]] = None) -> Any:
        """Execute the playback command on the child WebView2, then read its JSON result off the UI thread."""
        if action not in {"pause", "capture", "inspect", "restore", "resume"}:
            return None
        data = playback if isinstance(playback, dict) else {}
        request_id = data.get("requestId")
        if request_id is not None:
            if not isinstance(request_id, str) or not re.fullmatch(r"[\w-]{1,80}", request_id):
                return None
        target = None
        if action != "pause":
            video_id = str(data.get("id") or "")
            if not _YT_VIDEO_ID_RE.fullmatch(video_id):
                return None
            target = {"id": video_id}
        if action == "capture" and "expectedSeconds" in data:
            expected = data["expectedSeconds"]
            if (type(expected) not in (float, int) or not math.isfinite(expected)
                    or not 0 <= expected <= 864000 or type(data.get("playing")) is not bool):
                return None
            target.update(expectedSeconds=expected, playing=data["playing"])
        if action == "restore":
            seconds = data.get("seconds")
            if type(seconds) not in (int, float):
                return None
            if not 0 <= seconds <= 864000 or not math.isfinite(seconds):
                return None
            target.update(seconds=seconds, playing=data.get("playing") is True)
            if data.get("shorts") is True:
                target["shorts"] = True
            if request_id is not None:
                target["requestId"] = request_id

        def execute(_native: Any) -> Any:
            core = self._yt_home_core
            if action == "pause":
                with self._yt_home_lock:
                    if request_id is not None:
                        self._yt_home_cancelled_restores.append(request_id)
                    if self._yt_home_pending_playback:
                        self._yt_home_pending_playback = None
                        self._yt_home_pending_url = None
                if self._yt_home_return_preparing:
                    self._yt_home_return_preparing = False
                    self._apply_youtube_home_bounds(_native)
            if action == "restore" and target is not None:
                if request_id in self._yt_home_cancelled_restores:
                    return False
                if request_id is not None and not self._yt_home_visible:
                    self._yt_home_return_preparing = True
                    self._apply_youtube_home_bounds(_native)
                source = str(getattr(core, "Source", "") or "")
                if not self._yt_home_ready or urllib.parse.urlparse(source).hostname not in _YT_HOME_PLAYBACK_HOSTS:
                    address = f"/shorts/{target['id']}?" if target.get("shorts") else f"/watch?v={target['id']}&"
                    next_url = f"https://www.youtube.com{address}t={int(target['seconds'])}s"
                    with self._yt_home_lock:
                        self._yt_home_pending_playback = target
                        if not self._yt_home_ready or core is None:
                            self._yt_home_pending_url = next_url
                    if self._yt_home_ready and core is not None:
                        core.Navigate(next_url)
                    elif self._yt_home_ctrl is None and not self._yt_home_initializing:
                        self._ensure_youtube_home_browser(_native)
                    return True
            if core is None:
                return None
            script = f"window.__snapYoutubePlayback?.({json.dumps(action)}, {json.dumps(target)})"
            return core.ExecuteScriptAsync(script)

        task = self._run_on_ui_thread(execute)
        if isinstance(task, bool):
            return task
        try:
            if task is not None and task.Wait(3000):
                return json.loads(str(task.Result))
        except Exception:
            pass
        return None

    def _watch_takeover_or_server_exit(self) -> None:
        """새 인스턴스 인계 신호 또는 서버 외부 종료 감지 시 현재 창을 안전하게 자동 닫습니다."""
        self_pid = os.getpid()
        reload_flag = _reload_flag_path(self.state_root, self_pid)
        reload_requested = False
        while not self.allow_destroy and not self._closing_started:
            if _consume_takeover_flag(self.state_root, self_pid):
                self.execute_graceful_shutdown()
                return
            if reload_flag.is_file():
                try:
                    reload_flag.unlink()
                    reload_requested = True
                except OSError:
                    pass
            if reload_requested and self.window is not None:
                with self._refresh_lock:
                    if not self._closing_started:
                        try:
                            reload_requested = not self._apply_development_reload()
                        except Exception:
                            reload_requested = True
            proc = self.server_proc
            if proc is not None and proc.poll() is not None and not self._reload_server_failed:
                self.cleanup_owner_resources()
                self.allow_destroy = True
                if self.window is not None:
                    try:
                        self.window.destroy()
                    except Exception:
                        pass
                return
            time.sleep(0.75 if reload_requested else 0.12)

    def _apply_development_reload(self) -> bool:
        """Return False while the player should defer an in-place update."""
        window = self.window
        if window is None:
            return False
        updated = _code_revision()
        ui_changed = updated[0] != self._loaded_code[0]
        needs_server = updated[1] != self._loaded_code[1] or self._reload_server_failed
        needs_launcher = updated[2] != self._loaded_code[2]
        prev_pid = self.server_pid
        prev_summary = summarize_code_revision(self._loaded_code)
        next_summary = summarize_code_revision(updated)
        if needs_server and self.server_proc is None and not self._reload_server_failed:
            window.evaluate_js('window.__snapDevReloadNotice?.("서버 코드 적용은 --restart로 다시 실행해 주세요.", { isError: true })')
            return True
        if window.evaluate_js(f"window.__snapPrepareDevReload?.({str(needs_server).lower()})") is not True:
            return False
        try:
            if needs_server:
                previous = self.server_proc
                if previous is not None:
                    if previous.poll() is None:
                        shutdown = self._api_post_shutdown(development=True)
                        if not shutdown:
                            raise RuntimeError("서버 안전 종료 요청 실패")
                        if shutdown.get("deferred"):
                            window.evaluate_js('window.__snapDeferDevReload?.()')
                            return False
                        window.evaluate_js('window.__snapDevReloadNotice?.("기존 창에서 서버를 다시 시작합니다.")')
                        previous.wait(timeout=12.0)
                    if hasattr(previous, "close"):
                        previous.close()
                self.server_proc = None
                if self.state_dir_obj is not None:
                    self.state_dir_obj.cleanup()
                    self.state_dir_obj = None
                self._spawn_owned_server(self.port)
                self._reload_server_failed = False
            self._loaded_code = (updated[0], updated[1], self._loaded_code[2])
            self._skip_next_loaded_focus = True
            if needs_launcher:
                notice = "화면을 초기화했습니다. 창 실행 코드 변경은 --restart가 필요합니다."
            elif needs_server and ui_changed:
                notice = "서버 재시작과 화면 새로고침으로 최신 코드를 적용했습니다."
            elif needs_server:
                notice = "서버를 재시작해 백엔드 최신 코드를 적용했습니다."
            elif ui_changed:
                notice = "화면 코드를 새로 불러와 UI 변경을 적용했습니다."
            else:
                notice = "변경된 파일이 없어 현재 화면만 초기화했습니다."
            reload_payload = {
                "message": notice,
                "uiChanged": bool(ui_changed),
                "serverChanged": bool(needs_server),
                "launcherChanged": bool(needs_launcher),
                "prevPid": prev_pid,
                "nextPid": self.server_pid,
                "prevUiRev": prev_summary["ui_rev"],
                "nextUiRev": next_summary["ui_rev"],
                "prevServerRev": prev_summary["server_rev"],
                "nextServerRev": next_summary["server_rev"],
                "refreshedAt": time.time(),
            }
            window.evaluate_js(
                f"try {{ sessionStorage.setItem('snapplayer.devReload', {json.dumps(json.dumps(reload_payload, ensure_ascii=False), ensure_ascii=False)}); }} "
                "finally { location.reload(); }"
            )
        except Exception:
            if needs_server:
                self._reload_server_failed = True
            try:
                window.evaluate_js('window.__snapCancelDevReload?.("코드를 적용하지 못했습니다. 다시 실행해 주세요.")')
            except Exception:
                pass
        return True

    def _send_win32_nclbutton(self, hit_code: int, *, restore_maximized: bool = False) -> None:
        if sys.platform != "win32":
            return

        def _send(native: Any) -> None:
            import ctypes
            import ctypes.wintypes as wt
            import System.Windows.Forms as WinForms  # type: ignore

            hwnd = native.Handle.ToInt32()
            user32 = ctypes.WinDLL("user32", use_last_error=False)
            pt = wt.POINT()
            user32.GetCursorPos(ctypes.byref(pt))

            if restore_maximized and (self._manual_maximized or str(getattr(native, "WindowState", "Normal")) == "Maximized"):
                wa = WinForms.Screen.FromPoint(WinForms.Cursor.Position).WorkingArea
                if str(getattr(native, "WindowState", "Normal")) == "Maximized":
                    self._normal_bounds = _sanitize_normal_bounds(_rect_bounds(native.RestoreBounds)) or self._normal_bounds
                    native.WindowState = WinForms.FormWindowState.Normal
                restored = _compute_drag_restore_bounds(
                    (int(pt.x), int(pt.y)),
                    _rect_bounds(wa),
                    self._normal_bounds,
                )
                self._manual_maximized = False
                self._normal_bounds = restored
                _apply_dwm_win11_frame(hwnd, maximized=False)
                native.SetBounds(*restored)
                user32.GetCursorPos(ctypes.byref(pt))

            lparam = ((int(pt.y) & 0xFFFF) << 16) | (int(pt.x) & 0xFFFF)
            user32.ReleaseCapture()
            user32.SendMessageW(wt.HWND(hwnd), 0x00A1, hit_code, lparam)  # WM_NCLBUTTONDOWN

        self._run_on_ui_thread(_send)

    def _is_native_fullscreen(self) -> bool:
        if self.window is None:
            return False
        native = getattr(self.window, "native", None)
        return bool(getattr(native, "is_fullscreen", False))

    def _is_native_maximized(self) -> bool:
        if self.window is None:
            return False
        if self._manual_maximized:
            return True
        native = getattr(self.window, "native", None)
        if native is None:
            return False
        try:
            return str(native.WindowState) == "Maximized"
        except Exception:
            return False

    def persist_window_state(self) -> bool:
        """현재 창의 최대화 여부 및 일반 크기 좌표를 디스크에 기록합니다."""
        maximized = bool(self._manual_maximized)
        normal_bounds = self._normal_bounds
        if sys.platform == "win32" and self.window is not None:
            def _capture(native: Any) -> tuple[bool, Optional[tuple[int, int, int, int]]]:
                if getattr(native, "is_fullscreen", False) or self._window_transition is not None:
                    return (bool(self._manual_maximized), self._normal_bounds)
                ws = str(getattr(native, "WindowState", "Normal"))
                if self._manual_maximized:
                    return (True, self._normal_bounds)
                rect = native.Bounds if ws == "Normal" else native.RestoreBounds
                return (ws == "Maximized", _sanitize_normal_bounds(_rect_bounds(rect)) or self._normal_bounds)

            captured = self._run_on_ui_thread(_capture)
            if not isinstance(captured, tuple) or len(captured) != 2:
                return False
            maximized, normal_bounds = bool(captured[0]), captured[1]
            self._normal_bounds = normal_bounds

        return save_window_state(
            maximized=maximized,
            normal_bounds=normal_bounds,
            state_path=self.window_state_path,
        )

    def _animate_window_bounds(self, native: Any, target: tuple[int, int, int, int], finish: Any) -> None:
        import ctypes
        import System.Windows.Forms as WinForms  # type: ignore

        # ANIMATIONINFO: the Windows minimize/restore animation preference.
        animation_info = (ctypes.c_uint * 2)(8, 0)
        enabled = ctypes.windll.user32.SystemParametersInfoW(0x0048, 8, ctypes.byref(animation_info), 0)
        start = _rect_bounds(native.Bounds)
        if not enabled or not animation_info[1] or start == target:
            native.SetBounds(*target)
            finish()
            return

        timer = WinForms.Timer()
        timer.Interval = 15
        started = time.monotonic()

        def _tick(_sender: Any, _event: Any) -> None:
            progress = min(1.0, (time.monotonic() - started) / 0.16)
            eased = 1 - (1 - progress) ** 3
            if not native.IsDisposed:
                native.SetBounds(*(round(a + (b - a) * eased) for a, b in zip(start, target)))
            if progress >= 1 or native.IsDisposed:
                timer.Stop()
                timer.Dispose()
                self._window_transition = None
                if not native.IsDisposed:
                    finish()

        timer.Tick += _tick
        self._window_transition = timer
        timer.Start()

    def _toggle_workarea_maximize(self) -> bool:
        """프레임리스 창에서 작업표시줄을 가리지 않는 작업영역 기준 최대화/복원을 수행합니다."""
        if self.window is None:
            return False

        if sys.platform != "win32":
            if self._is_native_maximized():
                self.window.restore()
                self._manual_maximized = False
            else:
                self.window.maximize()
                self._manual_maximized = True
            self.persist_window_state()
            return self._manual_maximized

        def _toggle(native: Any) -> bool:
            import System.Windows.Forms as WinForms  # type: ignore

            if getattr(native, "is_fullscreen", False):
                return True
            if self._window_transition is not None:
                return self._manual_maximized

            wa = WinForms.Screen.FromControl(native).WorkingArea
            if not self._manual_maximized and str(native.WindowState) != "Maximized":
                loc = native.Location
                size = native.Size
                self._normal_bounds = _sanitize_normal_bounds((int(loc.X), int(loc.Y), int(size.Width), int(size.Height))) or self._normal_bounds
                self._manual_maximized = True
                _apply_dwm_win11_frame(native.Handle.ToInt32(), maximized=True)
                self._animate_window_bounds(native, _rect_bounds(wa), lambda: None)
                return True

            if str(native.WindowState) == "Maximized":
                self._normal_bounds = _sanitize_normal_bounds(_rect_bounds(native.RestoreBounds)) or self._normal_bounds
                native.WindowState = WinForms.FormWindowState.Normal
            self._manual_maximized = False
            _apply_dwm_win11_frame(native.Handle.ToInt32(), maximized=False)
            bounds = _sanitize_normal_bounds(self._normal_bounds)
            if bounds is not None and _fits_workarea(bounds, _rect_bounds(wa)):
                self._animate_window_bounds(native, bounds, lambda: self._restore_normal_window(native))
            else:
                self._restore_normal_window(native)
            return False

        res = self._run_on_ui_thread(_toggle)
        self.persist_window_state()
        return bool(res)

    def _start_or_takeover_server(self) -> str:
        """단일 서버 소유권을 확보하고 무콘솔(Job 연동)로 server.py를 시작합니다."""
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            if self.owner_lock.acquire():
                mode, port = resolve_server_port(
                    "snapplayer", host=self.host, preferred_port=self.port,
                )
                if mode == "already_running":
                    owner = _read_owner_manifest(self.owner_path, port)
                    health = probe_app_health(port, host=self.host, timeout=0.35)
                    old_server_pid = (health or {}).get("pid") or (owner or {}).get("server_pid")
                    old_launcher_pid = (owner or {}).get("launcher_pid")
                    self.owner_lock.release()
                    if not self.restart:
                        self.port = port
                        return f"http://{self.host}:{port}/?desktop=1"
                    _write_takeover_flag(self.state_root, old_launcher_pid)
                    requested = bool(owner and owner.get("token") and _request_restart(self.host, port, owner["token"]))
                    if not requested:
                        _write_restart_sentinel(self.state_root, old_launcher_pid)
                        _terminate_pid_tree(old_server_pid)
                    if old_launcher_pid and int(old_launcher_pid) != os.getpid():
                        if not _wait_pid_exit(old_launcher_pid, timeout=4.5):
                            _terminate_pid_tree(old_launcher_pid)
                    time.sleep(0.18)
                    continue
                self.port = port
                return self._spawn_owned_server(port)

            mode, port = resolve_server_port(
                "snapplayer", host=self.host, preferred_port=self.port,
            )
            owner = _read_owner_manifest(self.owner_path, port) or _read_owner_manifest(self.owner_path)
            health = probe_app_health(port, host=self.host, timeout=0.35)
            old_server_pid = (health or {}).get("pid") or (owner or {}).get("server_pid")
            old_launcher_pid = (owner or {}).get("launcher_pid")
            if self.restart and old_launcher_pid and int(old_launcher_pid) != os.getpid():
                _write_takeover_flag(self.state_root, old_launcher_pid)
                requested = bool(owner and owner.get("token") and _request_restart(self.host, port, owner["token"]))
                if not requested:
                    _write_restart_sentinel(self.state_root, old_launcher_pid)
                    _terminate_pid_tree(old_server_pid)
                    _terminate_old_launcher_console(old_launcher_pid)
                if not _wait_pid_exit(old_launcher_pid, timeout=4.5):
                    _terminate_pid_tree(old_launcher_pid)
                time.sleep(0.18)
                continue
            if mode == "already_running" and not self.restart:
                self.port = port
                return f"http://{self.host}:{port}/?desktop=1"
            time.sleep(0.25)

        raise RuntimeError("기존 SnapPlayer 인스턴스 정리에 실패해 새 서버를 시작하지 못했습니다.")

    def _spawn_owned_server(self, port: int) -> str:
        self.state_dir_obj = tempfile.TemporaryDirectory(prefix="desktop_", dir=self.state_root)
        state_file = Path(self.state_dir_obj.name) / "server.json"
        launcher_pid = os.getpid()
        owner = {
            "launcher_pid": launcher_pid,
            "server_pid": None,
            "port": port,
            "url": f"http://{self.host}:{port}",
            "token": self.token,
            "desktop_reload": True,
            "launcher_rev": summarize_code_revision(self._loaded_code).get("launcher_rev", ""),
        }
        _write_json_atomic(self.owner_path, owner)

        child_env = os.environ.copy()
        child_env["SNAPPLAYER_HOST"] = self.host
        child_env["SNAPPLAYER_PORT"] = str(port)
        child_env["SNAPPLAYER_LAUNCHER_STATE"] = str(state_file)
        child_env["SNAPPLAYER_RESTART_TOKEN"] = self.token
        child_env["SNAPPLAYER_DESKTOP_MODE"] = "1"
        child_env["SUBSTREAM_HOST"] = self.host
        child_env["SUBSTREAM_PORT"] = str(port)
        child_env["SUBSTREAM_LAUNCHER_STATE"] = str(state_file)
        child_env["SUBSTREAM_RESTART_TOKEN"] = self.token
        child_env["SNAPPLAYER_NO_BROWSER"] = "1"
        child_env["WEB_JONKU_NO_BROWSER"] = "1"

        python_exe = _resolve_python_for_server()
        self.server_proc = start_owned_process(
            [python_exe, "-u", str(BASE_DIR / "server.py")],
            cwd=BASE_DIR,
            env=child_env,
        )

        # 헬스체크 대기 (최대 20초)
        wait_deadline = time.monotonic() + 20.0
        while time.monotonic() < wait_deadline:
            if self.allow_destroy or self._closing_started:
                break
            if self.server_proc.poll() is not None:
                if _consume_restart_sentinel(self.state_root, launcher_pid):
                    break
                raise RuntimeError("SnapPlayer 로컬 서버가 예기치 않게 종료되었습니다.")
            if state_file.is_file():
                try:
                    info = json.loads(state_file.read_text(encoding="utf-8"))
                    health = probe_app_health(int(info["port"]), host=self.host, timeout=0.2)
                    if health and health.get("pid") == info.get("pid"):
                        self.server_pid = int(info["pid"])
                        self.port = int(info["port"])
                        owner["server_pid"] = self.server_pid
                        owner["port"] = self.port
                        owner["url"] = str(info["url"])
                        _write_json_atomic(self.owner_path, owner)
                        return f"http://{self.host}:{self.port}/?desktop=1"
                except (OSError, ValueError, KeyError):
                    pass
            time.sleep(0.08)

        raise RuntimeError("SnapPlayer 서버 응답 대기 시간이 초과되었습니다.")

    def _push_shutdown_ui(self, payload: dict[str, Any]) -> None:
        if self.window is None:
            return
        try:
            encoded = json.dumps(payload, ensure_ascii=False)
            self.window.evaluate_js(
                f"window.__snapDesktopUpdateShutdown && window.__snapDesktopUpdateShutdown({encoded});"
            )
        except Exception:
            pass

    def _api_post_shutdown(self, *, development: bool = False) -> Optional[dict[str, Any]]:
        query = "?development=true" if development else ""
        req = urllib.request.Request(
            f"http://{self.host}:{self.port}/api/admin/shutdown{query}",
            data=b"{}",
            headers={"Content-Type": "application/json", "X-Substream-Restart-Token": self.token},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None

    def _api_get_shutdown_status(self) -> Optional[dict[str, Any]]:
        req = urllib.request.Request(
            f"http://{self.host}:{self.port}/api/admin/shutdown/status",
            headers={"X-Substream-Restart-Token": self.token},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=0.8) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None

    def execute_graceful_shutdown(self, *, split_saved: bool = True) -> None:
        """서버 안전 종료 단계를 UI 오버레이에 실시간 표시한 뒤 창과 프로세스를 정리합니다."""
        with self._closing_lock:
            if self._closing_started:
                return
            self._closing_started = True
        self.sync_youtube_home_browser({"visible": False})

        environment_step = {
            "id": "environment",
            "label": "환경 저장",
            "status": "running",
            "detail": "창 위치·크기와 가로 분할 비율을 저장하는 중…",
        }
        initial_steps = [
            {"id": "saving", "label": "재생 세션 · 작업 상태 저장", "status": "pending", "detail": ""},
            {"id": "stopping_workers", "label": "실행 중인 AI · FFmpeg 작업 정리", "status": "pending", "detail": ""},
            {"id": "releasing_models", "label": "AI 모델 메모리 · 스트림 해제", "status": "pending", "detail": ""},
            {"id": "closing_server", "label": "로컬 서버 안전 종료", "status": "pending", "detail": ""},
        ]

        def publish(payload: dict[str, Any]) -> None:
            self._push_shutdown_ui({**payload, "steps": [environment_step, *payload.get("steps", [])]})

        publish({"active": True, "done": False, "phase": "environment", "steps": initial_steps})
        self._state_saved_on_close = self.persist_window_state()
        environment_saved = self._state_saved_on_close and split_saved and self._split_save_ok
        environment_step["status"] = "done" if environment_saved else "error"
        environment_step["detail"] = "창 위치·크기와 가로 분할 비율 저장 완료" if environment_saved else "일부 창 환경을 저장하지 못했습니다."
        initial_steps[0].update(status="running", detail="서버에 안전 종료 요청 중…")
        publish({"active": True, "done": False, "phase": "saving", "steps": initial_steps})

        if self.server_proc is not None and self.server_proc.poll() is None:
            started_resp = self._api_post_shutdown()
            if started_resp and started_resp.get("steps"):
                publish(started_resp)

            latest_steps = (started_resp or {}).get("steps") or initial_steps
            deadline = time.monotonic() + 5.5
            while time.monotonic() < deadline:
                if self.server_proc.poll() is not None:
                    break
                status = self._api_get_shutdown_status()
                if status and status.get("steps"):
                    latest_steps = status["steps"]
                    publish(status)
                time.sleep(0.09)

            proc_exited = self.server_proc.poll() is not None
            if not proc_exited:
                # 제한 시간 내 미종료 시 Job Object로 하위 AI·FFmpeg 트리 일괄 정리
                for step in latest_steps:
                    if step["status"] != "done":
                        step["status"] = "done"
                        if step["id"] == "closing_server":
                            step["detail"] = "잔여 프로세스 강제 정리 완료"
                publish({"active": True, "done": True, "phase": "done", "steps": latest_steps})
                close_process_job()
            else:
                for step in latest_steps:
                    step["status"] = "done"
                    if step["id"] == "closing_server":
                        pid_str = f"PID {self.server_pid}" if self.server_pid else "로컬 서버"
                        step["detail"] = f"{pid_str} 안전 종료 확인 완료"
                publish({"active": True, "done": True, "phase": "done", "steps": latest_steps})
        else:
            for step in initial_steps:
                step["status"] = "done"
                step["detail"] = "완료"
            publish({"active": True, "done": True, "phase": "done", "steps": initial_steps})

        time.sleep(0.32 if environment_saved else 1.1)
        self.cleanup_owner_resources()
        self.allow_destroy = True
        if self.window is not None:
            try:
                self.window.destroy()
            except Exception:
                pass

    def cleanup_owner_resources(self) -> None:
        if not self._state_saved_on_close:
            self.persist_window_state()
            self._state_saved_on_close = True
        close_process_job()
        proc = self.server_proc
        self.server_proc = None
        if proc is not None:
            try:
                proc.wait(timeout=2.0)
            except Exception:
                pass
            if hasattr(proc, "close"):
                try:
                    proc.close()
                except Exception:
                    pass
        current_owner = _read_owner_manifest(self.owner_path, self.port)
        if current_owner and current_owner.get("launcher_pid") == os.getpid():
            self.owner_path.unlink(missing_ok=True)
        self.owner_lock.release()
        if self.state_dir_obj is not None:
            try:
                self.state_dir_obj.cleanup()
            except Exception:
                pass
            self.state_dir_obj = None


class WindowBridge:
    """프론트엔드 JavaScript에서 네이티브 데스크톱 창과 종료 흐름을 제어하는 브릿지."""

    def __init__(self, session: DesktopAppSession) -> None:
        self._session = session

    def open_export_folder(self, file_path: str) -> bool:
        if sys.platform != "win32" or not isinstance(file_path, str):
            return False
        try:
            path = Path(file_path)
            if not path.is_absolute() or path.suffix.lower() not in {".smi", ".srt", ".mp4", ".mkv"}:
                return False
            path = path.resolve(strict=True)
            if not path.is_file():
                return False
            os.startfile(str(path.parent), "explore")
            return True
        except (OSError, ValueError):
            return False

    def get_window_state(self) -> dict[str, Any]:
        return {
            "desktop": True,
            "maximized": self._session._is_native_maximized(),
            "fullscreen": self._session._is_native_fullscreen(),
            "server_pid": self._session.server_pid,
            "port": self._session.port,
        }

    def get_player_split(self) -> dict[str, Any]:
        path = self._session.window_state_path.with_name("player_layout.json")
        try:
            percent = json.loads(path.read_text(encoding="utf-8"))["transcript_width_percent"]
            if percent is None or type(percent) in (int, float) and 0 < percent <= 100:
                return {"saved": True, "percent": percent}
        except (OSError, TypeError, ValueError, KeyError):
            pass
        return {"saved": False}

    def save_player_split(self, percent: Optional[float]) -> bool:
        if percent is not None and not (type(percent) in (int, float) and 0 < percent <= 100):
            return False
        path = self._session.window_state_path.with_name("player_layout.json")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _write_json_atomic(path, {"transcript_width_percent": percent})
            self._session._split_save_ok = True
        except OSError:
            self._session._split_save_ok = False
        return self._session._split_save_ok

    def start_drag(self) -> dict[str, Any]:
        if self._session._is_native_fullscreen():
            return {"started": False, "maximized": False}
        self._session._send_win32_nclbutton(2, restore_maximized=True)  # HTCAPTION
        return {"started": True, "maximized": self._session._is_native_maximized()}

    def start_resize(self, edge: str) -> None:
        hit = _RESIZE_HIT_TEST.get(str(edge or "").strip().lower())
        if hit and not self._session._is_native_fullscreen() and not self._session._is_native_maximized():
            self._session._send_win32_nclbutton(hit)

    def minimize(self) -> None:
        if self._session.window is not None:
            self._session.window.minimize()

    def toggle_maximize(self) -> dict[str, Any]:
        maximized = self._session._toggle_workarea_maximize()
        return {"maximized": maximized}

    def set_fullscreen(self, enabled: bool) -> dict[str, Any]:
        if self._session.window is None:
            return {"fullscreen": False}
        target = bool(enabled)
        current = self._session._is_native_fullscreen()
        if self._session._yt_home_fullscreen_restore is not None:
            return {"fullscreen": current}
        if target != current:
            if target:
                self._session.persist_window_state()
            self._session.window.toggle_fullscreen()
            time.sleep(0.03)
        return {"fullscreen": self._session._is_native_fullscreen()}

    def toggle_fullscreen(self) -> dict[str, Any]:
        return self.set_fullscreen(not self._session._is_native_fullscreen())

    def update_clipboard_notice(self, notice: Optional[dict[str, Any]]) -> None:
        if sys.platform != "win32":
            return

        def update(native: Any) -> None:
            import ctypes
            import System.Drawing as Drawing  # type: ignore
            import System.Windows.Forms as Forms  # type: ignore

            form = getattr(self, "_clipboard_notice", None)
            if not notice:
                self._clipboard_notice_active_token = None
                if form is not None:
                    self._notice_timer.Stop()
                    form.Hide()
                return

            def show_notice() -> None:
                if form.Visible or getattr(self, "_clipboard_notice_active_token", None) != token:
                    return
                area = Forms.Screen.FromControl(native).WorkingArea
                form.Location = Drawing.Point(area.Right - form.Width - 16, area.Bottom - form.Height - 16)
                hwnd = ctypes.c_void_p(form.Handle.ToInt64())
                user32 = ctypes.windll.user32
                user32.SetWindowLongW(hwnd, -20, user32.GetWindowLongW(hwnd, -20) | 0x08000000)
                form.Show()
                _apply_dwm_win11_frame(form.Handle.ToInt64(), maximized=False)
                self._notice_timer.Interval = 8000
                self._notice_timer.Start()

            if form is None or form.IsDisposed:
                form = Forms.Form()
                form.FormBorderStyle = getattr(Forms.FormBorderStyle, "None")
                form.StartPosition = Forms.FormStartPosition.Manual
                form.ShowInTaskbar = False
                form.TopMost = True
                form.BackColor = Drawing.Color.FromArgb(23, 25, 31)
                form.ClientSize = Drawing.Size(418, 146)

                timer = Forms.Timer()
                timer.Interval = 8000
                self._notice_timer = timer

                def hide_notice() -> None:
                    timer.Stop()
                    self._clipboard_notice_hidden_token = str(form.Tag)
                    self._clipboard_notice_active_token = None
                    form.Hide()

                def expire(_sender: Any, _event: Any) -> None:
                    if form.Bounds.Contains(Forms.Cursor.Position):
                        timer.Interval = 900
                        return
                    hide_notice()

                timer.Tick += expire

                def label(x: int, y: int, w: int, h: int, size: float, bold: bool = False) -> Any:
                    item = Forms.Label()
                    item.SetBounds(x, y, w, h)
                    item.ForeColor = Drawing.Color.WhiteSmoke
                    item.Font = Drawing.Font("Segoe UI", size, Drawing.FontStyle.Bold if bold else Drawing.FontStyle.Regular)
                    item.AutoEllipsis = True
                    form.Controls.Add(item)
                    return item

                heading = label(150, 12, 226, 22, 9.0, True)
                heading.Text = "SnapPlayer  ·  복사한 영상"
                heading.ForeColor = Drawing.Color.FromArgb(165, 197, 255)
                self._notice_title = label(150, 35, 253, 40, 10.0, True)
                self._notice_status = label(150, 75, 253, 23, 8.5)
                self._notice_status.ForeColor = Drawing.Color.FromArgb(179, 188, 208)

                def action(name: str) -> None:
                    self._clipboard_notice_action = {"token": str(form.Tag), "name": name}
                    timer.Stop()
                    form.Hide()
                    if name == "play":
                        if native.WindowState == Forms.FormWindowState.Minimized:
                            native.WindowState = Forms.FormWindowState.Normal
                        native.Activate()

                for x, y, width, caption, name in [
                    (244, 104, 74, "무시", "cancel"),
                    (327, 104, 76, "재생", "play"),
                    (378, 8, 26, "×", "hide"),
                ]:
                    button = Forms.Button()
                    button.Text = caption
                    button.SetBounds(x, y, width, 28 if name == "hide" else 30)
                    button.FlatStyle = Forms.FlatStyle.Flat
                    button.FlatAppearance.BorderSize = 0
                    button.ForeColor = Drawing.Color.WhiteSmoke
                    button.BackColor = Drawing.Color.FromArgb(41, 45, 56)
                    if name == "play":
                        button.BackColor = Drawing.Color.FromArgb(49, 104, 208)
                        self._notice_play = button
                    if name == "hide":
                        button.AccessibleName = "알림만 닫기"
                        button.Click += lambda _sender, _event: hide_notice()
                    else:
                        button.Click += lambda _sender, _event, name=name: action(name)
                    form.Controls.Add(button)
                self._clipboard_notice = form

            token = str(notice.get("token", ""))[:64]
            clicked = getattr(self, "_clipboard_notice_clicked", None)
            waiting = notice.get("waiting") is True
            if token == getattr(self, "_clipboard_notice_hidden_token", None):
                return
            if not token or (clicked == (token, "cancel")) or (clicked == (token, "play") and not waiting):
                return
            pending = getattr(self, "_clipboard_notice_action", None)
            if pending and pending["token"] == token:
                return
            self._clipboard_notice_active_token = token
            self._notice_play.Enabled = not waiting
            self._notice_title.Text = str(notice.get("title", ""))[:160]
            self._notice_status.Text = str(notice.get("status", ""))[:120]
            if str(form.Tag) != token:
                self._notice_timer.Stop()
                form.Hide()
                previous = getattr(self, "_notice_thumbnail", None)
                if previous is not None:
                    previous.CancelAsync()
                    image = previous.Image
                    previous.Image = None
                    previous.Dispose()
                    if image is not None:
                        image.Dispose()
                picture = Forms.PictureBox()
                picture.SetBounds(14, 16, 122, 69)
                picture.BackColor = Drawing.Color.FromArgb(26, 29, 38)
                picture.SizeMode = Forms.PictureBoxSizeMode.Zoom
                picture.InitialImage = None
                picture.ErrorImage = None
                form.Controls.Add(picture)
                self._notice_thumbnail = picture
                form.Tag = token
                self._notice_ready_token = None
                video_id = str(notice.get("videoId", ""))
                allow_remote = bool(notice.get("remotePrepare", True))

                def _apply_bitmap_and_show(img_bytes: Optional[bytes]) -> None:
                    if form.IsDisposed or picture.IsDisposed or str(form.Tag) != token:
                        return
                    if token == getattr(self, "_clipboard_notice_hidden_token", None):
                        return
                    if getattr(self, "_clipboard_notice_active_token", None) != token:
                        return
                    bmp = None
                    if img_bytes:
                        try:
                            import System.IO as IO  # type: ignore

                            ms = IO.MemoryStream(img_bytes)
                            try:
                                loaded_img = Drawing.Image.FromStream(ms)
                                try:
                                    bmp = Drawing.Bitmap(loaded_img)
                                finally:
                                    loaded_img.Dispose()
                            finally:
                                ms.Dispose()
                        except Exception:
                            bmp = None
                    if bmp is None:
                        bmp = _build_clipboard_fallback_bitmap(Drawing)
                    old_img = picture.Image
                    picture.Image = bmp
                    if old_img is not None:
                        old_img.Dispose()
                    self._notice_ready_token = token
                    show_notice()

                if allow_remote and re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
                    cached_bytes = _CLIPBOARD_THUMB_CACHE.get(video_id)
                    if cached_bytes:
                        _apply_bitmap_and_show(cached_bytes)
                    else:
                        def _load_and_show_thumb(tok: str = token, vid: str = video_id) -> None:
                            img_bytes = _fetch_youtube_thumbnail_bytes(vid, timeout=1.4)
                            self._session._run_on_ui_thread(lambda _n: _apply_bitmap_and_show(img_bytes))

                        threading.Thread(
                            target=_load_and_show_thumb,
                            daemon=True,
                            name=f"clipboard-thumb-{video_id[:6]}",
                        ).start()
                else:
                    _apply_bitmap_and_show(None)
            elif not form.Visible and getattr(self, "_notice_ready_token", None) == token:
                show_notice()

        self._session._run_on_ui_thread(update)

    def take_clipboard_notice_action(self) -> Optional[dict[str, str]]:
        def take(_native: Any) -> Optional[dict[str, str]]:
            action = getattr(self, "_clipboard_notice_action", None)
            self._clipboard_notice_action = None
            if action:
                self._clipboard_notice_clicked = (action["token"], action["name"])
            return action

        return self._session._run_on_ui_thread(take)

    def read_clipboard(self) -> dict[str, Any]:
        """브라우저 권한 팝업 없이 네이티브 OS 클립보드 텍스트를 직접 읽습니다."""
        if sys.platform == "win32":
            def _win_read(_native: Any) -> Optional[str]:
                try:
                    import System.Windows.Forms as WinForms  # type: ignore

                    if WinForms.Clipboard.ContainsText():
                        return str(WinForms.Clipboard.GetText() or "")
                    return ""
                except Exception:
                    return None

            res = self._session._run_on_ui_thread(_win_read)
            if res is not None:
                return {"ok": True, "text": str(res).strip()}
        try:
            from api.routers.system import _read_clipboard_text

            return {"ok": True, "text": str(_read_clipboard_text() or "").strip()}
        except Exception:
            return {"ok": False, "text": ""}

    def sync_youtube_home_browser(self, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        return self._session.sync_youtube_home_browser(payload)

    def youtube_home_command(self, action: str, url: str = "") -> dict[str, Any]:
        return self._session.youtube_home_command(action, url)

    def get_youtube_home_state(self) -> dict[str, Any]:
        return self._session.get_youtube_home_state()

    def youtube_home_playback(self, action: str, playback: Optional[dict[str, Any]] = None) -> Any:
        return self._session.youtube_home_playback(action, playback)

    def sync_youtube_handoff_control(self, control: dict[str, Any]) -> None:
        self._session.sync_youtube_handoff_control(control)

    def request_app_close(self, split_saved: bool = True) -> dict[str, Any]:
        def close() -> None:
            with self._session._refresh_lock:
                self._session.execute_graceful_shutdown(split_saved=split_saved)

        threading.Thread(
            target=close,
            daemon=True,
            name="desktop-close-runner",
        ).start()
        return {"closing": True}


def _compute_primary_workarea_rect() -> Optional[tuple[int, int, int, int]]:
    """WinForms 이외의 백엔드에서 사용하는 화면 기준 초기 좌표입니다."""
    if sys.platform == "win32":
        # webview.screens initializes and caches WinForms screen data before pywebview
        # applies DPI awareness. Windows placement is computed in before_show instead.
        return None
    try:
        screens = webview.screens
        if not screens:
            return None
        scr = screens[0]
        return (int(scr.x), int(scr.y), int(scr.width), int(scr.height))
    except Exception:
        return None


def _compute_initial_centered_origin(win_width: int, win_height: int) -> tuple[Optional[int], Optional[int]]:
    """창 생성 첫 프레임부터 작업표시줄을 제외한 주 모니터 정중앙에 배치되도록 초기 논리 좌표를 계산합니다."""
    rect = _compute_primary_workarea_rect()
    if rect is None:
        return (None, None)
    wa_x, wa_y, wa_w, wa_h = rect
    return (
        wa_x + max(0, (wa_w - win_width) // 2),
        wa_y + max(0, (wa_h - win_height) // 2),
    )


def _launcher_changed_for_refresh(owner: dict[str, Any], *, host: str = "127.0.0.1") -> bool:
    """실행 중인 런처와 디스크의 desktop_app.py 리비전이 다르면 인플레이스 새로고침 대신 안전 인계 재시작합니다."""
    disk_rev = summarize_code_revision(_code_revision()).get("launcher_rev", "")
    owner_rev = str(owner.get("launcher_rev") or "").strip()
    if owner_rev:
        return bool(disk_rev and owner_rev != disk_rev)
    port = owner.get("port")
    if not port:
        return False
    try:
        req = urllib.request.Request(f"http://{host}:{int(port)}/api/system/status")
        with urllib.request.urlopen(req, timeout=0.45) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        rt = payload.get("runtime") if isinstance(payload, dict) else None
        if isinstance(rt, dict):
            if "launcher_restart_needed" in rt:
                return bool(rt.get("launcher_restart_needed"))
            boot_rev = str(rt.get("launcher_rev") or "").strip()
            if boot_rev and disk_rev:
                return boot_rev != disk_rev
    except (OSError, ValueError, urllib.error.URLError):
        pass
    return False


def run_desktop_app(*, restart: bool = True, preferred_port: Optional[int] = None, refresh: bool = False) -> int:
    _set_windows_app_user_model_id()
    session = DesktopAppSession(restart=restart, preferred_port=preferred_port)
    if refresh:
        owner = _read_owner_manifest(session.owner_path, preferred_port)
        pid = (owner or {}).get("launcher_pid")
        if owner and owner.get("desktop_reload") and pid and _is_pid_running(pid):
            if not _launcher_changed_for_refresh(owner, host=session.host):
                try:
                    _reload_flag_path(session.state_root, int(pid)).touch()
                    return 0
                except OSError:
                    return 1
    icon_path = ensure_app_icon()
    WEBVIEW_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    bridge = WindowBridge(session)

    # 창을 열기 전에 기존 창·서버 인계 및 새 서버 준비를 완료해
    # WebView2 UserDataFolder 경합 및 _LOADING_HTML->load_url 전환 검은 화면을 원천 방지
    target_url = session._start_or_takeover_server()

    session._reload_window_state()
    win_width, win_height = DEFAULT_WIN_WIDTH, DEFAULT_WIN_HEIGHT
    init_x, init_y = _compute_initial_centered_origin(win_width, win_height)

    window = webview.create_window(
        "SnapPlayer — 실시간 AI 자막 플레이어",
        url=target_url,
        js_api=bridge,
        width=win_width,
        height=win_height,
        x=init_x,
        y=init_y,
        min_size=MIN_WINDOW_SIZE,
        resizable=True,
        frameless=True,
        easy_drag=False,
        background_color="#0b0d12",
        text_select=False,
    )
    session.window = window

    def _on_closing() -> bool:
        if session.allow_destroy:
            return True
        bridge.request_app_close()
        return False

    def _on_before_show() -> None:
        session._apply_win32_window_polish()

    def _on_loaded() -> None:
        session._attach_webview_recovery_guard(target_url)
        if session._skip_next_loaded_focus:
            session._skip_next_loaded_focus = False
        else:
            session._focus_webview()

    window.events.closing += _on_closing
    placement_event = getattr(window.events, "before_show", window.events.shown)
    placement_event += _on_before_show
    window.events.loaded += _on_loaded

    def _bootstrap_worker() -> None:
        threading.Thread(
            target=session._watch_takeover_or_server_exit,
            daemon=True,
            name="desktop-takeover-watcher",
        ).start()

    try:
        # 데스크톱 WebView2에서 사용자 제스처 없이도 WebAudio(더빙/보컬 필터)가 suspended로 잠기지 않게 허용
        os.environ.setdefault(
            "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
            "--autoplay-policy=no-user-gesture-required",
        )
        webview.start(
            _bootstrap_worker,
            gui="edgechromium" if sys.platform == "win32" else None,
            debug=False,
            private_mode=False,
            storage_path=str(WEBVIEW_PROFILE_DIR),
            icon=str(icon_path) if icon_path else None,
        )
    finally:
        session.cleanup_owner_resources()
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    ensure_utf8_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="SnapPlayer 독립 데스크톱 앱")
    parser.add_argument("--restart", dest="restart", action="store_true", help="기존 서버를 안전 재시작 후 앱 창 실행")
    parser.add_argument("--no-restart", dest="restart", action="store_false", help="이미 실행 중이면 재시작 없이 연결")
    parser.add_argument("--refresh", action="store_true", help="실행 중인 데스크톱 창에 변경 코드 적용 요청")
    parser.add_argument("--port", type=int, default=None, help="우선 사용할 로컬 포트")
    parser.set_defaults(restart=True)
    args = parser.parse_args(raw_argv)
    force_mode = "--restart" in raw_argv or "--no-restart" in raw_argv
    return run_desktop_app(restart=args.restart, preferred_port=args.port, refresh=args.refresh and not force_mode)


if __name__ == "__main__":
    raise SystemExit(main())
