import os

# gunicorn.conf.py
bind = os.getenv("GUNICORN_BIND", "127.0.0.1:18082")
workers = 3
worker_class = "uvicorn_worker.UvicornWorker"  # ASGI worker (pachet uvicorn-worker; cel din uvicorn.workers e deprecat/incompatibil)
worker_connections = 1000
max_requests = 1000
max_requests_jitter = 100
preload_app = True
keepalive = 5
timeout = 120
graceful_timeout = 120
umask = 0o027
# Runtime control is owned by systemd; do not expose Gunicorn's optional Unix
# control socket inside the service state directory.
control_socket_disable = True


# preload_app imports Django once in the master and then forks the workers.
# Database connections and psycopg_pool pools (which own background threads)
# must never be shared across fork(): close them in the master before each
# fork and start every worker with a clean slate.
def _close_db_connections(drop_pools_only=False):
    try:
        from django.db import connections
    except Exception:
        return
    for conn in connections.all(initialized_only=True):
        if drop_pools_only:
            # Child process: the parent's pool threads don't exist here, so
            # just forget the inherited pool instead of trying to join it.
            pools = getattr(type(conn), "_connection_pools", None)
            if isinstance(pools, dict):
                pools.pop(conn.alias, None)
            conn.connection = None
            continue
        try:
            conn.close()
            close_pool = getattr(conn, "close_pool", None)
            if close_pool is not None:
                close_pool()
        except Exception:
            pass


def pre_fork(server, worker):
    _close_db_connections()


def post_fork(server, worker):
    _close_db_connections(drop_pools_only=True)
