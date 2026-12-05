"""Transport limits used by the actual Gunicorn ASGI worker."""

from uvicorn_worker import UvicornWorker

MAX_WEBSOCKET_BYTES = 64 * 1024


class BoundedUvicornWorker(UvicornWorker):
    CONFIG_KWARGS = {
        **UvicornWorker.CONFIG_KWARGS,
        "ws": "websockets",
        "ws_max_size": MAX_WEBSOCKET_BYTES,
        "ws_max_queue": 4,
        "ws_per_message_deflate": False,
        "ws_ping_interval": 20,
        "ws_ping_timeout": 20,
    }
