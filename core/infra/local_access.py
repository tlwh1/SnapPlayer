"""로컬 파일시스템 및 모델 관리 API를 동일 컴퓨터 루프백 접근으로만 제한하는 미들웨어."""

from ipaddress import ip_address
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


def _loopback(host: str) -> bool:
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


class LocalAccessMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        try:
            host = urlsplit("http://" + request.headers.get("host", "")).hostname or ""
            local_host = host.lower() == "localhost" or _loopback(host)
            local_client = request.client is not None and _loopback(request.client.host)
            origin = request.headers.get("origin")
            same_origin = not origin or origin.lower().rstrip("/") == str(request.base_url).lower().rstrip("/")
        except ValueError:
            local_host = local_client = same_origin = False
        if not (local_host and local_client and same_origin):
            response = JSONResponse({"detail": "이 앱은 같은 컴퓨터의 앱 화면에서만 접근할 수 있습니다."}, status_code=403)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
