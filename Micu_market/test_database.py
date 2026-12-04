"""Database capacity and failure behavior against the disposable PostgreSQL backend."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.core.cache import cache
from django.db import OperationalError, close_old_connections
from django.test import Client, RequestFactory, SimpleTestCase, TransactionTestCase
from psycopg_pool import PoolTimeout, TooManyRequests


class DatabasePoolHTTPTests(SimpleTestCase):
    def test_pool_exhaustion_returns_retryable_responses_without_another_query(self):
        targets = (
            ("/", "listings.views.Listing.objects.filter"),
            ("/api/listings/", "api.views.filter_listing_queryset"),
            ("/api/v1/listings", "api.v1.filter_listing_queryset"),
        )
        for path, target in targets:
            for error_type in (PoolTimeout, TooManyRequests):
                for wrapped in (False, True):
                    native = error_type("private connection detail")
                    exception = OperationalError("private connection detail") if wrapped else native
                    if wrapped:
                        exception.__cause__ = native
                    with self.subTest(path=path, error=error_type.__name__, wrapped=wrapped), patch(target, side_effect=exception):
                        response = self.client.get(path)
                        self.assertEqual(response.status_code, 503)
                        self.assertEqual(response.headers["Retry-After"], "10")
                        self.assertEqual(response.headers["Cache-Control"], "no-store")
                        self.assertNotContains(response, "private connection detail", status_code=503)
                        self.assertNotContains(response, "csrfmiddlewaretoken", status_code=503)

    def test_other_database_errors_are_not_mislabeled_as_capacity_exhaustion(self):
        from .database import database_pool_error_response

        request = RequestFactory().get("/")
        self.assertIsNone(database_pool_error_response(request, OperationalError("unrelated failure")))


class DatabasePoolConfigurationTests(SimpleTestCase):
    def test_unbounded_or_invalid_pool_configuration_is_rejected(self):
        from django.core.exceptions import ImproperlyConfigured

        from .database import database_pool_options

        invalid = (
            {"DB_POOL_MAX_WAITING": "0"}, {"DB_POOL_MAX_WAITING": "-1"},
            {"DB_POOL_MAX_SIZE": "0"}, {"DB_POOL_MAX_SIZE": "-4"},
            {"DB_POOL_MIN_SIZE": "-1"}, {"DB_POOL_MIN_SIZE": "5", "DB_POOL_MAX_SIZE": "4"},
            {"DB_POOL_TIMEOUT": "0"}, {"DB_POOL_TIMEOUT": "-1"},
            {"DB_POOL_TIMEOUT": "nan"}, {"DB_POOL_TIMEOUT": "inf"},
            {"DB_POOL_TIMEOUT": "private-value"}, {"DB_POOL_MAX_SIZE": "private-value"},
        )
        for env in invalid:
            with self.subTest(env=env), self.assertRaises(ImproperlyConfigured) as error:
                database_pool_options(env)
            self.assertNotIn("private-value", str(error.exception))


class DatabasePoolIntegrationTests(TransactionTestCase):
    def _pool(self, env):
        from django.db import connection
        from psycopg_pool import ConnectionPool

        from .database import database_pool_options

        config = connection.settings_dict
        kwargs = {
            "dbname": config["NAME"], "user": config["USER"], "password": config["PASSWORD"],
            "host": config["HOST"], "port": config["PORT"],
        }
        return ConnectionPool(kwargs=kwargs, **database_pool_options(env), open=False)

    def test_pressure_cannot_exceed_connection_or_waiter_limits(self):
        start = Barrier(8)
        with self._pool({"DB_POOL_MIN_SIZE": "2", "DB_POOL_MAX_SIZE": "2", "DB_POOL_MAX_WAITING": "2", "DB_POOL_TIMEOUT": "5"}) as pool:
            pool.wait(timeout=5)

            def query(_):
                start.wait(timeout=5)
                try:
                    with pool.connection() as conn:
                        conn.execute("SELECT pg_sleep(0.1)")
                        return conn.info.backend_pid
                except TooManyRequests:
                    return None

            with ThreadPoolExecutor(max_workers=8) as executor:
                pids = list(executor.map(query, range(8)))
            self.assertTrue(any(pid is not None for pid in pids))
            self.assertIn(None, pids)
            self.assertLessEqual(len({pid for pid in pids if pid is not None}), 2)
            self.assertLessEqual(pool.get_stats()["pool_size"], 2)
            self.assertEqual(pool.get_stats()["requests_waiting"], 0)

    def test_waiting_for_a_held_connection_has_a_finite_deadline(self):
        with self._pool({"DB_POOL_MIN_SIZE": "1", "DB_POOL_MAX_SIZE": "1", "DB_POOL_MAX_WAITING": "1"}) as pool:
            pool.wait(timeout=5)
            with pool.connection(), self.assertRaises(PoolTimeout):
                pool.getconn(timeout=0.05)


class HealthConcurrencyTests(TransactionTestCase):
    def test_overlapping_health_checks_do_not_overwrite_each_others_probe(self):
        cache.clear()
        probes_written = Barrier(2)
        original_set = cache.set

        def interleaved_set(key, value, timeout):
            result = original_set(key, value, timeout)
            probes_written.wait(timeout=5)
            return result

        def check(_):
            close_old_connections()
            try:
                return Client().get("/healthz").status_code
            finally:
                close_old_connections()

        with patch("pages.views.cache") as probe_cache:
            probe_cache.set.side_effect = interleaved_set
            probe_cache.get.side_effect = cache.get
            probe_cache.delete.side_effect = cache.delete
            with ThreadPoolExecutor(max_workers=2) as executor:
                statuses = list(executor.map(check, range(2)))
        self.assertEqual(statuses, [200, 200])
