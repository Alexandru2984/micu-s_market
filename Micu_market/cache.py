"""Redis cache backend with one connection pool per process."""

from django.core.cache.backends.redis import RedisCache
from django.utils.functional import cached_property

_clients = {}


class SharedPoolRedisCache(RedisCache):
    """Reuse Redis connections across requests.

    Under ASGI Django builds a new cache object for every request context, and
    the stock backend gives each one a private pool. Every request then opened a
    connection that no later request could use. redis-py pools are safe to share
    between threads, and they reset themselves after a fork.
    """

    @cached_property
    def _cache(self):
        key = (tuple(self._servers), repr(sorted(self._options.items())))
        client = _clients.get(key)
        if client is None:
            client = self._class(self._servers, **self._options)
            # Build the pool before other threads can see the client.
            client._get_connection_pool(write=True)
            client = _clients.setdefault(key, client)
        return client
