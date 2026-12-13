"""ASGI middleware slot for request metrics; today it only passes every scope through."""

from starlette.types import ASGIApp, Receive, Scope, Send


class MetricsMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Bypass WebSocket
        if scope["type"] == "websocket":
            await self.app(scope, receive, send)
            return

        # Your HTTP metrics logic here
        # (keep existing code)
