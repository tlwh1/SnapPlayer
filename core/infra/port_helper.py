"""SnapPlayer 독립 실행용 고유 포트 확인 및 중복 실행 방지 유틸리티."""

from __future__ import annotations

import hashlib
import os
import shutil
import socket
import subprocess
import urllib.request
import webbrowser
from typing import Any, Optional
import json


APP_ID = "snapplayer"
DEFAULT_PORT = 4900
DEFAULT_RANGE_END = 4999
DEFAULT_HEALTH_PATH = "/api/health"


def derive_default_port_band(app_id: str) -> tuple[int, int]:
    """미등록 앱 ID에 대해 결정적 100-포트 대역(15000~29999)을 계산합니다."""
    digest = hashlib.sha256(app_id.encode("utf-8")).digest()
    slot = int.from_bytes(digest[:4], "big") % 150
    base = 15000 + slot * 100
    return base, base + 99


def load_app_port_spec(
    app_id: str = APP_ID,
    fallback_port: Optional[int] = None,
    fallback_range_end: Optional[int] = None,
) -> dict[str, Any]:
    """앱 ID별 기본 포트 대역 명세를 반환합니다."""
    if app_id in ("snapplayer", "substream-studio"):
        port = int(fallback_port if fallback_port is not None else DEFAULT_PORT)
        end = int(fallback_range_end if fallback_range_end is not None else max(port + 99, DEFAULT_RANGE_END))
        return {
            "name": "SnapPlayer",
            "port": port,
            "rangeEnd": end,
            "healthPath": DEFAULT_HEALTH_PATH,
        }

    if fallback_port is None:
        auto_start, auto_end = derive_default_port_band(app_id)
        eff_port = auto_start
        eff_end = fallback_range_end if fallback_range_end is not None else auto_end
    else:
        eff_port = fallback_port
        eff_end = fallback_range_end if fallback_range_end is not None else fallback_port + 99

    return {
        "name": app_id,
        "port": eff_port,
        "rangeEnd": eff_end,
        "healthPath": DEFAULT_HEALTH_PATH,
    }


def probe_app_health(
    port: int,
    *,
    host: str = "127.0.0.1",
    health_path: str = DEFAULT_HEALTH_PATH,
    timeout: float = 0.6,
) -> Optional[dict[str, Any]]:
    """지정 포트에서 실행 중인 서버의 헬스체크 JSON을 조회합니다."""
    url = f"http://{host}:{port}{health_path}"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if 200 <= resp.status < 300:
                raw = resp.read().decode("utf-8", errors="ignore")
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
    except Exception:
        return None
    return None


def is_port_free(port: int, host: str = "127.0.0.1") -> bool:
    """TCP 소켓 바인딩으로 해당 포트가 사용 가능한지 확인합니다."""
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                sock.bind((host, port))
                return True
            except OSError:
                return False

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.15)
        if probe.connect_ex((host, port)) == 0:
            return False

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def resolve_server_port(
    app_id: str = APP_ID,
    *,
    preferred_port: Optional[int] = None,
    host: str = "127.0.0.1",
    allow_multi: Optional[bool] = None,
) -> tuple[str, int]:
    """충돌 없는 실행 모드와 포트 번호를 결정합니다."""
    spec = load_app_port_spec(app_id, preferred_port)
    start_port = int(preferred_port or spec["port"])
    end_port = max(start_port, int(spec["rangeEnd"]))
    health_path = spec["healthPath"]

    if allow_multi is None:
        allow_multi = os.environ.get("ALLOW_MULTI_INSTANCE", "").strip() == "1"

    accepted_apps = {app_id}
    if app_id in ("snapplayer", "substream-studio"):
        accepted_apps.update({"snapplayer", "substream-studio"})

    first_free_port: Optional[int] = None
    probe_limit = min(start_port + 15, end_port)
    for port in range(start_port, probe_limit + 1):
        if is_port_free(port, host=host):
            if first_free_port is None:
                first_free_port = port
            if allow_multi:
                return ("bind", port)
            continue

        if not allow_multi:
            health = probe_app_health(port, host=host, health_path=health_path, timeout=0.35)
            if health and health.get("app") in accepted_apps:
                return ("already_running", port)

    if first_free_port is not None:
        return ("bind", first_free_port)

    for port in range(probe_limit + 1, end_port + 1):
        if is_port_free(port, host=host):
            return ("bind", port)

    raise RuntimeError(
        f"[{app_id}] 사용 가능한 포트를 찾지 못했습니다 (대역: {start_port}~{end_port})."
    )


def open_dashboard_url(url: str, *, prefer_chrome_app: bool = False) -> None:
    """기본 브라우저 또는 Chrome 앱 모드로 대시보드 URL을 엽니다."""
    if (
        os.environ.get("SNAPPLAYER_NO_BROWSER") == "1"
        or os.environ.get("WEB_JONKU_NO_BROWSER") == "1"
        or os.environ.get("SUBSTREAM_NO_BROWSER") == "1"
    ):
        return

    if prefer_chrome_app:
        chrome_candidates = [
            shutil.which("chrome"),
            shutil.which("chrome.exe"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        ]
        for candidate in chrome_candidates:
            if candidate and os.path.isfile(candidate):
                try:
                    subprocess.Popen([candidate, f"--app={url}"])
                    return
                except Exception:
                    pass

    try:
        webbrowser.open(url)
    except Exception:
        pass
