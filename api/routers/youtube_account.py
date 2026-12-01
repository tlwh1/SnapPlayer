"""Optional read-only YouTube account connection for the local desktop app."""

from __future__ import annotations

import asyncio
import base64
import ctypes
import hashlib
import json
import logging
import os
import secrets
import sys
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from config import BASE_DIR, DATA_DIR
from core.service.youtube_subscription_feed import subscription_feed_service

router = APIRouter(prefix="/api/youtube-account")
SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
TOKEN_URL = "https://oauth2.googleapis.com/token"
TOKEN_PATH = DATA_DIR / "webview_profile" / "youtube-account.dpapi"
_lock = asyncio.Lock()
_pending: dict | None = None
_token: dict | None = None
_loaded = False
_message = ""
_pages: dict = {}


class OAuthCallbackAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        return not (isinstance(args, tuple) and len(args) == 5 and
                    str(args[2]).startswith("/api/youtube-account/callback"))


logging.getLogger("uvicorn.access").addFilter(OAuthCallbackAccessFilter())


def _client() -> dict | None:
    override = os.getenv("SNAPPLAYER_YOUTUBE_OAUTH_CLIENT_FILE")
    local_config = DATA_DIR / "youtube-oauth-client.json"
    bundled_config = BASE_DIR / "resources" / "youtube-oauth-client.json"
    path = local_config if local_config.is_file() else bundled_config
    if override:
        path = Path(override)
    try:
        config = json.loads(path.read_text(encoding="utf-8"))["installed"]
        if str(config["client_id"]).endswith(".apps.googleusercontent.com") and config["client_secret"]:
            return config
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _protect(data: bytes, decrypt: bool = False) -> bytes:
    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]

    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.addressof(buffer))
    result = Blob()
    crypt = ctypes.windll.crypt32
    operation = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise OSError("Windows credential protection failed")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(result.data))


def _load(config: dict | None) -> None:
    global _loaded, _token
    if _loaded or not config:
        return
    _loaded = True
    if sys.platform == "win32":
        try:
            saved = json.loads(_protect(TOKEN_PATH.read_bytes(), decrypt=True))
            if saved.get("client_id") == config["client_id"]:
                _token = saved
        except (OSError, ValueError, AttributeError):
            pass


def _save(token: dict | None) -> None:
    if sys.platform != "win32":
        return
    if token is None:
        TOKEN_PATH.unlink(missing_ok=True)
        return
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = TOKEN_PATH.with_suffix(".tmp")
    temporary.write_bytes(_protect(json.dumps(token).encode()))
    temporary.replace(TOKEN_PATH)


def _remember(data: dict, config: dict, previous: dict | None = None) -> None:
    global _token, _message
    _token = {
        "client_id": config["client_id"],
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or (previous or {}).get("refresh_token"),
        "expires_at": time.time() + int(data.get("expires_in", 3600)),
        "channel_name": data.get("channel_name") or (previous or {}).get("channel_name", ""),
    }
    try:
        _save(_token)
    except OSError:
        _message = "계정 연결을 디스크에 저장하지 못해 이번 실행에만 유지됩니다."


@router.get("/status")
async def status() -> dict:
    global _pending, _message
    config = _client()
    async with _lock:
        _load(config)
        if _pending and _pending["expires"] <= time.monotonic():
            _pending = None
            _message = "로그인 시간이 만료되었습니다. 다시 연결해 주세요."
        return {"configured": bool(config), "connected": bool(config and _token),
                "pending": bool(_pending), "message": _message,
                "channel_name": (_token or {}).get("channel_name", "") if config else ""}


@router.post("/connect")
async def connect(request: Request) -> dict:
    global _pending, _message
    config = _client()
    port = request.url.port
    if not config or not port or request.url.scheme != "http":
        raise HTTPException(503, "Google 데스크톱 OAuth 설정이 필요합니다.")
    async with _lock:
        _load(config)
        if _token:
            raise HTTPException(409, "기존 연결을 먼저 해제해 주세요.")
        verifier = secrets.token_urlsafe(48)
        redirect = f"http://127.0.0.1:{port}/api/youtube-account/callback"
        _pending = {"state": secrets.token_urlsafe(32), "verifier": verifier, "redirect": redirect,
                    "expires": time.monotonic() + 300, "client_id": config["client_id"]}
        _message = ""
        url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
            "client_id": config["client_id"], "redirect_uri": redirect,
            "response_type": "code", "scope": SCOPE, "access_type": "offline",
            "prompt": "select_account consent", "state": _pending["state"],
            "code_challenge_method": "S256",
            "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="),
        })
    if not await asyncio.to_thread(webbrowser.open, url):
        async with _lock:
            if _pending and _pending["verifier"] == verifier:
                _pending = None
        raise HTTPException(503, "기본 브라우저를 열지 못했습니다.")
    return {"pending": True}


def _callback_page(message: str) -> HTMLResponse:
    return HTMLResponse(
        '<!doctype html><html lang="ko"><meta charset="utf-8"><title>SnapPlayer</title>'
        f"<h1>{message}</h1><p>이 탭을 닫고 SnapPlayer로 돌아가세요.</p></html>",
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.get("/callback")
async def callback(state: str = "", code: str = "", error: str = "") -> HTMLResponse:
    global _pending, _message
    config = _client()
    async with _lock:
        pending = _pending
        if not config or not pending or pending["client_id"] != config["client_id"] or (
            pending["expires"] <= time.monotonic() or not secrets.compare_digest(pending["state"], state)
        ):
            return _callback_page("연결 요청이 만료되었거나 올바르지 않습니다.")
        _pending = None
        if error or not code:
            _message = "계정 연결을 취소했습니다."
            return _callback_page(_message)
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.post(TOKEN_URL, data={
                    "client_id": config["client_id"], "client_secret": config["client_secret"],
                    "code": code, "code_verifier": pending["verifier"], "redirect_uri": pending["redirect"],
                    "grant_type": "authorization_code",
                })
                response.raise_for_status()
                data = response.json()
                try:
                    identity = await client.get("https://www.googleapis.com/youtube/v3/channels", params={
                        "part": "snippet", "mine": "true",
                    }, headers={"Authorization": "Bearer " + data["access_token"]}, timeout=4)
                    if identity.is_success:
                        channels = identity.json().get("items") or []
                        if channels:
                            data["channel_name"] = channels[0].get("snippet", {}).get("title", "")
                except (httpx.HTTPError, ValueError):
                    pass
                _remember(data, config)
        except (httpx.HTTPError, ValueError, KeyError):
            _message = "YouTube 계정을 연결하지 못했습니다. 앱에서 다시 시도해 주세요."
            return _callback_page(_message)
        _pages.clear()
        subscription_feed_service.clear_cache()
        return _callback_page("YouTube 계정을 연결했습니다.")


@router.post("/disconnect")
async def disconnect() -> dict:
    global _token, _pending, _message
    async with _lock:
        _load(_client())
        token = (_token or {}).get("refresh_token") or (_token or {}).get("access_token")
        try:
            _save(None)
        except OSError as exc:
            raise HTTPException(500, "저장된 연결 정보를 지우지 못했습니다.") from exc
        _token = _pending = None
        _pages.clear()
        subscription_feed_service.clear_cache()
        _message = ""
        revoked = True
        if token:
            try:
                async with httpx.AsyncClient(timeout=4) as client:
                    result = await client.post("https://oauth2.googleapis.com/revoke", data={"token": token})
                    revoked = result.is_success
            except httpx.HTTPError:
                revoked = False
        return {"connected": False, "revoked": revoked}


class SubscriptionFeedRequest(BaseModel):
    """구독 채널 일괄 피드 조회 요청 스키마."""

    channel_ids: list[str] = Field(default_factory=list, max_length=50)
    refresh: bool = False
    preferred_lang: str = Field(default="", max_length=16)


def _clear_expired_token() -> None:
    """인증 만료 시 메모리·디스크 토큰과 구독 캐시를 정리한다."""
    global _token
    _token = None
    _pages.clear()
    subscription_feed_service.clear_cache()
    try:
        _save(None)
    except OSError:
        pass


async def _ensure_access_token(client: httpx.AsyncClient, config: dict) -> str:
    """유효한 OAuth 액세스 토큰을 보장하고 필요 시 refresh_token으로 갱신한다."""
    assert _token is not None
    if _token["expires_at"] <= time.time() + 60:
        if not _token.get("refresh_token"):
            raise HTTPException(401, "연결이 만료되었습니다. 다시 연결해 주세요.")
        result = await client.post(TOKEN_URL, data={
            "client_id": config["client_id"], "client_secret": config["client_secret"],
            "refresh_token": _token["refresh_token"], "grant_type": "refresh_token",
        })
        if result.status_code == 400 and result.json().get("error") == "invalid_grant":
            raise HTTPException(401, "연결이 만료되었습니다. 다시 연결해 주세요.")
        result.raise_for_status()
        _remember(result.json(), config, _token)
    return _token["access_token"]


@router.get("/subscriptions")
async def subscriptions(cursor: str = Query("", max_length=256), refresh: bool = False) -> dict:
    global _token, _message
    config = _client()
    async with _lock:
        _load(config)
        if not config or not _token:
            raise HTTPException(401, "YouTube 계정을 연결해 주세요.")
        cached = _pages.get(cursor)
        if cached and time.monotonic() - cached[0] < (60 if refresh else 3600):
            return cached[1]
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                access_token = await _ensure_access_token(client, config)
                response = await client.get("https://www.googleapis.com/youtube/v3/subscriptions", params={
                    "part": "snippet", "mine": "true", "maxResults": 50, "order": "alphabetical",
                    **({"pageToken": cursor} if cursor else {}),
                }, headers={"Authorization": "Bearer " + access_token})
                if response.status_code == 401:
                    raise HTTPException(401, "YouTube 연결 권한이 만료되었습니다.")
                response.raise_for_status()
                payload = response.json()
        except HTTPException:
            _clear_expired_token()
            raise
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise HTTPException(502, "구독 목록을 불러오지 못했습니다. 잠시 뒤 다시 시도해 주세요.") from exc
        channels = []
        for item in payload.get("items", []):
            snippet = item.get("snippet", {})
            channel_id = snippet.get("resourceId", {}).get("channelId")
            if channel_id:
                channels.append({"key": "channel/" + channel_id, "name": snippet.get("title") or channel_id,
                                 "avatar": snippet.get("thumbnails", {}).get("default", {}).get("url", "")})
        if refresh and not cursor:
            _pages.clear()
        result = {"channels": channels, "cursor": payload.get("nextPageToken", "")}
        if len(_pages) >= 32:
            _pages.pop(next(iter(_pages)))
        _pages[cursor] = (time.monotonic(), result)
        return result


@router.post("/subscription-feed")
async def subscription_feed(req: SubscriptionFeedRequest) -> dict:
    """여러 구독 채널의 최신 업로드를 1회 요청으로 일괄 조회한다."""
    config = _client()
    async with _lock:
        _load(config)
        if not config or not _token:
            raise HTTPException(401, "YouTube 계정을 연결해 주세요.")
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                access_token = await _ensure_access_token(client, config)
        except HTTPException:
            _clear_expired_token()
            raise
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise HTTPException(502, "구독 영상을 불러오지 못했습니다. 잠시 뒤 다시 시도해 주세요.") from exc

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            return await subscription_feed_service.fetch_feed(
                client,
                req.channel_ids,
                access_token=access_token,
                refresh=req.refresh,
                preferred_lang=req.preferred_lang,
            )
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, "구독 영상을 불러오지 못했습니다. 잠시 뒤 다시 시도해 주세요.") from exc
