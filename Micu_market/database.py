"""Bound PostgreSQL capacity and expose retryable pool exhaustion safely."""

import logging
import math
import os

from django.core.exceptions import ImproperlyConfigured
from django.http import JsonResponse
from django.shortcuts import render
from django.utils.deprecation import MiddlewareMixin
from psycopg_pool import PoolTimeout, TooManyRequests

logger = logging.getLogger("django.db.pool")


def database_pool_options(env=None):
    env = os.environ if env is None else env
    try:
        minimum = int(env.get("DB_POOL_MIN_SIZE", "1"))
        maximum = int(env.get("DB_POOL_MAX_SIZE", "4"))
        waiting = int(env.get("DB_POOL_MAX_WAITING", "16"))
        timeout = float(env.get("DB_POOL_TIMEOUT", "10"))
    except (TypeError, ValueError) as exc:
        raise ImproperlyConfigured("DB_POOL_* settings must contain valid numeric values.") from exc
    if minimum < 0 or maximum < 1 or minimum > maximum:
        raise ImproperlyConfigured("Require 0 <= DB_POOL_MIN_SIZE <= DB_POOL_MAX_SIZE, with a positive maximum.")
    if waiting < 1:
        raise ImproperlyConfigured("DB_POOL_MAX_WAITING must be positive; an unbounded queue is not allowed.")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ImproperlyConfigured("DB_POOL_TIMEOUT must be finite and positive.")
    return {"min_size": minimum, "max_size": maximum, "max_waiting": waiting, "timeout": timeout}


def database_pool_error_response(request, exception):
    pool_errors = (PoolTimeout, TooManyRequests)
    if not isinstance(exception, pool_errors) and not isinstance(exception.__cause__, pool_errors):
        return None
    logger.warning("database_pool_exhausted")
    if request.path.startswith("/api/"):
        response = JsonResponse({"detail": "Service temporarily busy. Retry shortly."}, status=503)
    else:
        # The anonymous template does not access sessions or query the exhausted DB.
        response = render(request, "pages/errors/503.html", status=503)
    response["Retry-After"] = "10"
    response["Cache-Control"] = "no-store"
    return response


def api_database_exception_handler(request, exception):
    response = database_pool_error_response(request, exception)
    if response is None:
        # Preserve normal error handling for failures unrelated to pool capacity.
        raise exception
    return response


class DatabasePoolMiddleware(MiddlewareMixin):
    def process_exception(self, request, exception):
        return database_pool_error_response(request, exception)
