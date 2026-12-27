import asyncio
import copy
import os
import uuid
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import AsyncMock, patch

from asgiref.testing import ApplicationCommunicator
from channels_redis.core import RedisChannelLayer
from django.conf import settings
from django.test import SimpleTestCase, override_settings
from redis.exceptions import ConnectionError

from .websocket import ConnectionLease, WebSocketBudgetMiddleware
from .workers import MAX_WEBSOCKET_BYTES, BoundedUvicornWorker


class WebSocketBudgetTests(SimpleTestCase):
    def setUp(self):
        self.lease = SimpleNamespace(acquire=AsyncMock(return_value=True), refresh=AsyncMock(return_value=True), release=AsyncMock())
        self.lease_patch = patch("Micu_market.websocket.ConnectionLease", return_value=self.lease)
        self.lease_patch.start()
        self.addCleanup(self.lease_patch.stop)
        self.received = []

    async def app(self, scope, receive, send):
        await receive()
        await send({"type": "websocket.accept"})
        while True:
            message = await receive()
            if message["type"] == "websocket.disconnect":
                return
            self.received.append(message)
            await send({"type": "websocket.send", "text": "ok"})

    async def connect(self, authenticated=True, app=None):
        communicator = ApplicationCommunicator(WebSocketBudgetMiddleware(app or self.app), {
            "type": "websocket", "user": SimpleNamespace(pk=42, is_authenticated=authenticated),
        })
        await communicator.send_input({"type": "websocket.connect"})
        return communicator

    async def test_anonymous_and_exhausted_budget_are_rejected_before_application(self):
        socket = await self.connect(authenticated=False)
        self.assertEqual(await socket.receive_output(), {"type": "websocket.close", "code": 4401})
        self.lease.acquire.assert_not_awaited()
        await socket.wait()
        self.lease.acquire.return_value = False
        socket = await self.connect()
        self.assertEqual(await socket.receive_output(), {"type": "websocket.close", "code": 4429})
        await socket.wait()
        self.lease.release.assert_awaited_once()

    async def test_disconnect_releases_capacity(self):
        socket = await self.connect()
        self.assertEqual((await socket.receive_output())["type"], "websocket.accept")
        await socket.send_input({"type": "websocket.disconnect", "code": 1000})
        await socket.wait()
        self.lease.release.assert_awaited_once()

    async def test_backend_outage_fails_closed(self):
        self.lease.acquire.side_effect = ConnectionError("isolated-test")
        socket = await self.connect()
        self.assertEqual(await socket.receive_output(), {"type": "websocket.close", "code": 1013})
        await socket.wait()
        self.lease.release.assert_awaited_once()

    async def test_application_exception_still_releases_capacity(self):
        async def broken(scope, receive, send):
            raise RuntimeError("application failure")
        socket = await self.connect(app=broken)
        with self.assertRaises(RuntimeError):
            await socket.wait()
        self.lease.release.assert_awaited_once()

    async def test_utf8_size_binary_and_frame_flood_are_bounded(self):
        for payload, code in (({"text": "a" * (MAX_WEBSOCKET_BYTES + 1)}, 1009),
                              ({"text": "🟢" * (MAX_WEBSOCKET_BYTES // 4 + 1)}, 1009),
                              ({"bytes": b"unexpected"}, 1003)):
            socket = await self.connect()
            await socket.receive_output()
            await socket.send_input({"type": "websocket.receive", **payload})
            self.assertEqual(await socket.receive_output(), {"type": "websocket.close", "code": code})
            await socket.wait()
        self.assertEqual(self.received, [])
        with patch("Micu_market.websocket.MAX_FRAMES_PER_WINDOW", 2):
            socket = await self.connect()
            await socket.receive_output()
            for _ in range(2):
                await socket.send_input({"type": "websocket.receive", "text": "invalid JSON"})
                await socket.receive_output()
            await socket.send_input({"type": "websocket.receive", "text": "invalid JSON"})
            self.assertEqual((await socket.receive_output())["code"], 4429)
            await socket.wait()

    async def test_idle_socket_closes_after_session_revocation(self):
        with patch("Micu_market.websocket.HEARTBEAT_SECONDS", .01), patch(
            "Micu_market.websocket.session_allowed", new=AsyncMock(return_value=False),
        ):
            socket = await self.connect()
            await socket.receive_output()
            self.assertEqual((await socket.receive_output())["code"], 4403)
            await socket.wait()
        self.lease.release.assert_awaited_once()

    async def test_expired_lease_and_failed_refresh_close_idle_socket(self):
        with patch("Micu_market.websocket.HEARTBEAT_SECONDS", .01):
            for failure in (False, ConnectionError("lost Redis"), RuntimeError("lost database")):
                self.lease.refresh.return_value = False
                self.lease.refresh.side_effect = failure if isinstance(failure, Exception) else None
                socket = await self.connect()
                await socket.receive_output()
                self.assertEqual((await socket.receive_output())["code"], 1013)
                await socket.wait()

    async def test_absolute_lifetime_closes_socket(self):
        with patch("Micu_market.websocket.HEARTBEAT_SECONDS", .01), patch("Micu_market.websocket.MAX_CONNECTION_SECONDS", 0):
            socket = await self.connect()
            await socket.receive_output()
            self.assertEqual((await socket.receive_output())["code"], 1013)
            await socket.wait()

    def test_worker_enforces_transport_limits_without_compression(self):
        config = BoundedUvicornWorker.CONFIG_KWARGS
        self.assertEqual(config["ws"], "websockets")
        self.assertEqual(config["ws_max_size"], 65536)
        self.assertEqual(config["ws_max_queue"], 4)
        self.assertFalse(config["ws_per_message_deflate"])


@skipUnless(os.getenv("WEBSOCKET_TEST_REDIS_URL"), "Requires an explicitly selected disposable Redis")
class RedisConnectionLeaseTests(SimpleTestCase):
    async def test_real_channel_layer_remains_usable_after_idle_blocking_read(self):
        from . import settings as base_settings

        config = copy.deepcopy(base_settings.CHANNEL_LAYERS["default"]["CONFIG"])
        config["hosts"][0]["address"] = os.environ["WEBSOCKET_TEST_REDIS_URL"]
        config["prefix"] = f"{base_settings.REDIS_NAMESPACE}:test:channel:{uuid.uuid4().hex}:"
        layer = RedisChannelLayer(**config)
        channel = await layer.new_channel()
        waiting = asyncio.create_task(layer.receive(channel))
        try:
            await asyncio.sleep(5.2)
            self.assertFalse(waiting.done(), "Idle receive must outlive the five-second blocking pop")
            await layer.send(channel, {"type": "test.event"})
            self.assertEqual(await asyncio.wait_for(waiting, 2), {"type": "test.event"})
        finally:
            waiting.cancel()
            await layer.flush()

    async def leases(self, users):
        namespace = f"{settings.REDIS_NAMESPACE}:test:ws:{uuid.uuid4().hex}"
        leases = []
        for user in users:
            lease = ConnectionLease(user)
            lease.keys = (f"{namespace}:global", f"{namespace}:user:{user}")
            leases.append(lease)
        return leases

    @override_settings(WEBSOCKET_CONNECTION_LIMIT=7, WEBSOCKET_USER_CONNECTION_LIMIT=3)
    async def test_concurrent_user_limit_and_capacity_recovery(self):
        with override_settings(CHANNELS_REDIS_URL=os.environ["WEBSOCKET_TEST_REDIS_URL"]):
            leases = await self.leases([1] * 40)
        try:
            results = await asyncio.gather(*(lease.acquire() for lease in leases))
            self.assertEqual(sum(results), 3)
            acquired = [lease for lease, allowed in zip(leases, results, strict=True) if allowed]
            self.assertTrue(await acquired[0].refresh())
            await acquired[0].release()
            replacement = leases[results.index(False)]
            self.assertTrue(await replacement.acquire())
        finally:
            await asyncio.gather(*(lease.release() for lease in leases))

    @override_settings(WEBSOCKET_CONNECTION_LIMIT=7, WEBSOCKET_USER_CONNECTION_LIMIT=3)
    async def test_concurrent_global_limit_and_abandoned_lease_expiry(self):
        with override_settings(CHANNELS_REDIS_URL=os.environ["WEBSOCKET_TEST_REDIS_URL"]):
            leases = await self.leases(range(40))
        try:
            with patch("Micu_market.websocket.LEASE_SECONDS", 1):
                results = await asyncio.gather(*(lease.acquire() for lease in leases))
            self.assertEqual(sum(results), 7)
            await asyncio.sleep(1.05)
            self.assertFalse(await leases[results.index(True)].refresh())
            self.assertTrue(await leases[results.index(False)].acquire())
        finally:
            await asyncio.gather(*(lease.release() for lease in leases))
