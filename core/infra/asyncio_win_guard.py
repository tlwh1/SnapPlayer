"""Windows ProactorEventLoop의 클라이언트 조기 연결 종료(WinError 10054) 노이즈 방지 가드.

HTML5 `<video>` / `<audio>`의 HTTP Range 탐색(Seek), SSE 구독 해제, 브라우저 탭 종료 시
클라이언트가 TCP 소켓을 즉시 RST로 닫으면 Python 3.12 Windows ProactorEventLoop의
`_ProactorBasePipeTransport._call_connection_lost`에서 `ConnectionResetError: [WinError 10054]`가
콜백 예외 핸들러로 전달될 수 있습니다.
이 모듈은 해당 무해한 전송 계층 콜백 예외만 debug 로그로 격리하고, 그 외 예외는
원래의 asyncio 예외 핸들러로 그대로 위임합니다.
"""

from __future__ import annotations

import asyncio
import errno
from typing import Any, Callable, Optional

from core.logger import get_logger

logger = get_logger("substream.infra.asyncio_guard")

_BENIGN_WINERRORS = {10054, 10053, 10038, 995}
_BENIGN_ERRNOS = {errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE, errno.ENOTCONN}


def is_benign_proactor_disconnect(context: dict[str, Any]) -> bool:
    """Windows Proactor 파이프 종료 콜백에서 발생한 정상 클라이언트 끊김 예외인지 판별합니다."""
    exc = context.get("exception")
    if exc is None:
        return False
    if not isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError)):
        return False

    winerr = getattr(exc, "winerror", None)
    err_no = getattr(exc, "errno", None)
    if winerr not in _BENIGN_WINERRORS and err_no not in _BENIGN_ERRNOS and not isinstance(
        exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)
    ):
        return False

    handle = context.get("handle")
    msg = str(context.get("message") or "")
    handle_str = f"{msg} {handle!r}"
    # Proactor transport의 connection_lost / shutdown 경로에서 발생한 경우에만 억제
    if "_Proactor" in handle_str or "_call_connection_lost" in handle_str or "connection_lost" in handle_str:
        return True
    return False


def install_proactor_connection_reset_filter(
    loop: Optional[asyncio.AbstractEventLoop] = None,
) -> bool:
    """실행 중인 이벤트 루프에 무해한 WinError 10054 전송 종료 콜백 필터를 설치합니다."""
    try:
        target_loop = loop or asyncio.get_running_loop()
    except RuntimeError:
        return False

    if getattr(target_loop, "_snapplayer_win_guard_installed", False):
        return False

    previous_handler: Optional[Callable[[asyncio.AbstractEventLoop, dict[str, Any]], Any]] = (
        target_loop.get_exception_handler()
    )

    def _filtered_exception_handler(
        active_loop: asyncio.AbstractEventLoop,
        context: dict[str, Any],
    ) -> None:
        if is_benign_proactor_disconnect(context):
            logger.debug("클라이언트 조기 연결 해제(무시됨): %s", context.get("exception"))
            return
        if previous_handler is not None:
            previous_handler(active_loop, context)
        else:
            active_loop.default_exception_handler(context)

    target_loop.set_exception_handler(_filtered_exception_handler)
    setattr(target_loop, "_snapplayer_win_guard_installed", True)
    return True
