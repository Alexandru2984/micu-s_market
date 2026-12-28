import os
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from unittest import skipUnless

from django.core.cache import CacheHandler
from django.test import SimpleTestCase

REDIS_URL = os.getenv("WEBSOCKET_TEST_REDIS_URL", "")


def handler(location):
    return CacheHandler({"default": {
        "BACKEND": "Micu_market.cache.SharedPoolRedisCache",
        "LOCATION": location,
        "KEY_PREFIX": "test-shared-pool",
    }})


class SharedPoolRedisCacheTests(SimpleTestCase):
    def test_every_request_context_uses_the_same_pool(self):
        caches = handler("redis://127.0.0.1:1/0")
        first = copy_context().run(lambda: caches["default"])
        second = copy_context().run(lambda: caches["default"])

        self.assertIsNot(first, second)
        self.assertIs(
            first._cache._get_connection_pool(write=True),
            second._cache._get_connection_pool(write=False),
        )

    def test_different_servers_do_not_share_a_pool(self):
        one = handler("redis://127.0.0.1:1/0")["default"]
        other = handler("redis://127.0.0.1:1/1")["default"]

        self.assertIsNot(one._cache, other._cache)

    @skipUnless(REDIS_URL, "needs a disposable Redis")
    def test_connections_are_reused_and_survive_a_server_side_close(self):
        caches = handler(REDIS_URL)

        def request(number):
            def work():
                cache = caches["default"]
                cache.set(f"k{number}", number, 30)
                return cache.get(f"k{number}") == number
            return copy_context().run(work)

        with ThreadPoolExecutor(8) as executor:
            self.assertTrue(all(executor.map(request, range(200))))

        client = caches["default"]._cache.get_client(write=True)
        pool = client.connection_pool
        self.addCleanup(pool.disconnect)
        self.assertLessEqual(len(pool._available_connections), 8)

        client.client_kill_filter(_type="normal", skipme=False)
        self.assertTrue(request(1000))
