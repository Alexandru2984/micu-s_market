"""Shared, expiring WebSocket leases and bounded incoming traffic."""

import asyncio
import contextlib
import logging
import time
import uuid

from channels.db import database_sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from redis.asyncio import Redis
from redis.exceptions import RedisError

from .security import websocket_session_is_valid
from .workers import MAX_WEBSOCKET_BYTES

logger = logging.getLogger(__name__)
LEASE_SECONDS = 90
HEARTBEAT_SECONDS = 30
MAX_CONNECTION_SECONDS = 3600
FRAME_WINDOW_SECONDS = 10
MAX_FRAMES_PER_WINDOW = 120

# Redis TIME keeps admission and refresh independent of worker clock skew.
# No read/modify/write race: both global and user budgets change atomically.
ACQUIRE = """
local now = redis.call('TIME')
now = tonumber(now[1]) + tonumber(now[2]) / 1000000
for i = 1, 2 do redis.call('ZREMRANGEBYSCORE', KEYS[i], '-inf', now) end
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[3]) or
   redis.call('ZCARD', KEYS[2]) >= tonumber(ARGV[4]) then return 0 end
for i = 1, 2 do
    redis.call('ZADD', KEYS[i], now + tonumber(ARGV[2]), ARGV[1])
    redis.call('EXPIRE', KEYS[i], ARGV[2])
end
return 1
"""
REFRESH = """
local now = redis.call('TIME')
now = tonumber(now[1]) + tonumber(now[2]) / 1000000
for i = 1, 2 do
    local expires = redis.call('ZSCORE', KEYS[i], ARGV[1])
    if not expires or tonumber(expires) <= now then return 0 end
end
for i = 1, 2 do
    redis.call('ZADD', KEYS[i], now + tonumber(ARGV[2]), ARGV[1])
    redis.call('EXPIRE', KEYS[i], ARGV[2])
end
return 1
"""
RELEASE = """
for i = 1, 2 do redis.call('ZREM', KEYS[i], ARGV[1]) end
return 1
"""


class ConnectionLease:
    def __init__(self, user_id):
        self.client = Redis.from_url(settings.CHANNELS_REDIS_URL, socket_connect_timeout=1, socket_timeout=1)
        self.keys = (
            f"{settings.REDIS_NAMESPACE}:ws:connections",
            f"{settings.REDIS_NAMESPACE}:ws:user:{user_id}",
        )
        self.token = uuid.uuid4().hex

    async def acquire(self):
        return bool(await self.client.eval(
            ACQUIRE, 2, *self.keys, self.token, LEASE_SECONDS,
            settings.WEBSOCKET_CONNECTION_LIMIT, settings.WEBSOCKET_USER_CONNECTION_LIMIT,
        ))

    async def refresh(self):
        return bool(await self.client.eval(REFRESH, 2, *self.keys, self.token, LEASE_SECONDS))

    async def release(self):
        try:
            await self.client.eval(RELEASE, 2, *self.keys, self.token)
        finally:
            await self.client.aclose()


@database_sync_to_async
def session_allowed(scope):
    return (
        get_user_model().objects.filter(pk=scope["user"].pk, is_active=True).exists()
        and websocket_session_is_valid(scope)
    )


class WebSocketBudgetMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        user = scope.get("user")
        if not user or not user.is_authenticated:
            await send({"type": "websocket.close", "code": 4401})
            return
        lease = ConnectionLease(user.pk)
        closed = asyncio.Event()
        close_code = 1000
        monitor = None

        async def close(code):
            nonlocal close_code
            if not closed.is_set():
                close_code = code
                closed.set()
                await send({"type": "websocket.close", "code": code})

        async def guarded_send(message):
            if message["type"] == "websocket.close":
                await close(message.get("code", 1000))
            elif not closed.is_set():
                await send(message)

        frames = 0
        window_start = time.monotonic()

        async def guarded_receive():
            nonlocal frames, window_start
            if closed.is_set():
                return {"type": "websocket.disconnect", "code": close_code}
            incoming = asyncio.create_task(receive())
            stopping = asyncio.create_task(closed.wait())
            try:
                await asyncio.wait({incoming, stopping}, return_when=asyncio.FIRST_COMPLETED)
                if closed.is_set():
                    return {"type": "websocket.disconnect", "code": close_code}
                message = incoming.result()
            finally:
                for task in (incoming, stopping):
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
            if message["type"] == "websocket.disconnect":
                closed.set()
            elif message["type"] == "websocket.receive":
                now = time.monotonic()
                if now - window_start >= FRAME_WINDOW_SECONDS:
                    window_start, frames = now, 0
                frames += 1
                text = message.get("text")
                if frames > MAX_FRAMES_PER_WINDOW:
                    await close(4429)
                elif text is None:
                    await close(1003)
                elif len(text) > MAX_WEBSOCKET_BYTES or len(text.encode("utf-8")) > MAX_WEBSOCKET_BYTES:
                    await close(1009)
                if closed.is_set():
                    return {"type": "websocket.disconnect", "code": close_code}
            return message

        async def watch():
            started = time.monotonic()
            while not closed.is_set():
                await asyncio.sleep(HEARTBEAT_SECONDS)
                try:
                    if time.monotonic() - started >= MAX_CONNECTION_SECONDS or not await lease.refresh():
                        await close(1013)
                        return
                    if not await session_allowed(scope):
                        await close(4403)
                        return
                except Exception as error:
                    logger.warning("websocket_budget_unavailable reason=%s", type(error).__name__)
                    await close(1013)
                    return

        try:
            if not await lease.acquire():
                await close(4429)
                return
            monitor = asyncio.create_task(watch())
            await self.app(scope, guarded_receive, guarded_send)
        except (RedisError, OSError) as error:
            logger.warning("websocket_budget_unavailable reason=%s", type(error).__name__)
            await close(1013)
        finally:
            if monitor:
                monitor.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await monitor
            try:
                await lease.release()
            except (RedisError, OSError):
                # The finite lease also recovers capacity after a crashed worker.
                logger.warning("websocket_budget_release_failed")
