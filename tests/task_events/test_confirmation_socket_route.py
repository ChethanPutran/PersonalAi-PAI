"""The approval prompt reaches the app over `WS /tasks/{session_id}/stream`.

The Flutter ConfirmationService once opened `WS /tasks/stream?session_id=...`, which is not a WebSocket route:
the socket was closed at once, so a paused task waited for an approval the user never saw.
"""

from fastapi.routing import APIRoute, APIWebSocketRoute

from pai.api.routes import tasks

# The router's own routes: newer FastAPI keeps an included router as one opaque entry in `app.routes`, so the
# app is no longer walked. The app mounts this router under /api/v1 (checked by the server route tests).
PREFIX = "/api/v1"


def test_the_session_websocket_exists_where_the_app_connects():
    paths = {PREFIX + r.path for r in tasks.router.routes if isinstance(r, APIWebSocketRoute)}
    assert "/api/v1/tasks/{session_id}/stream" in paths


def test_tasks_stream_is_not_a_websocket_route():
    # `/tasks/stream` only matches GET /tasks/{task_id} (task_id="stream"); the SSE feed is /tasks/events.
    routes = tasks.router.routes
    assert "/tasks/stream" not in {r.path for r in routes if isinstance(r, APIWebSocketRoute)}
    assert any(isinstance(r, APIRoute) and r.path == "/tasks/events" for r in routes)
