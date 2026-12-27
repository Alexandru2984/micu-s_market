# settings_production.py
from .database import database_pool_options
from .settings import *

SENTRY_DSN = os.getenv('SENTRY_DSN', '')
if SENTRY_DSN:
    import sentry_sdk

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        send_default_pii=False,
        traces_sample_rate=float(os.getenv('SENTRY_TRACES_SAMPLE_RATE', '0.05')),
        profiles_sample_rate=float(os.getenv('SENTRY_PROFILES_SAMPLE_RATE', '0.0')),
        environment=os.getenv('SENTRY_ENVIRONMENT', 'production'),
        release=os.getenv('SENTRY_RELEASE', ''),
    )

def _required_csv_env(name):
    value = os.getenv(name, "")
    values = [item.strip() for item in value.split(",") if item.strip()]
    if not values:
        raise RuntimeError(f"{name} trebuie setat explicit pentru producție.")
    return values


# Security settings for production
DEBUG = False
# Set these after importing the base module, regardless of DJANGO_DEBUG.
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
ALLOWED_HOSTS = _required_csv_env('DJANGO_ALLOWED_HOSTS')

# HTTPS settings
SECURE_SSL_REDIRECT = True
if os.getenv('DJANGO_USE_X_FORWARDED_PROTO', 'False') == 'True':
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True

# Static files cu WhiteNoise
MIDDLEWARE = [*MIDDLEWARE[:1], 'whitenoise.middleware.WhiteNoiseMiddleware', *MIDDLEWARE[1:]]

MEDIA_STORAGE_BACKEND = os.getenv('MEDIA_STORAGE_BACKEND', 'filesystem')
STORAGES = {
    'staticfiles': {
        'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage',
    },
}

if MEDIA_STORAGE_BACKEND == 's3':
    AWS_STORAGE_BUCKET_NAME = os.getenv('AWS_STORAGE_BUCKET_NAME')
    AWS_S3_REGION_NAME = os.getenv('AWS_S3_REGION_NAME', '')
    AWS_S3_ENDPOINT_URL = os.getenv('AWS_S3_ENDPOINT_URL', '')
    AWS_ACCESS_KEY_ID = os.getenv('AWS_ACCESS_KEY_ID')
    AWS_SECRET_ACCESS_KEY = os.getenv('AWS_SECRET_ACCESS_KEY')
    AWS_S3_CUSTOM_DOMAIN = os.getenv('AWS_S3_CUSTOM_DOMAIN', '')
    AWS_S3_OBJECT_PARAMETERS = {
        'CacheControl': os.getenv('AWS_S3_CACHE_CONTROL', 'max-age=86400'),
    }
    AWS_DEFAULT_ACL = os.getenv('AWS_DEFAULT_ACL', None)
    AWS_QUERYSTRING_AUTH = os.getenv('AWS_QUERYSTRING_AUTH', 'False') == 'True'
    AWS_S3_FILE_OVERWRITE = False

    STORAGES['default'] = {
        'BACKEND': 'storages.backends.s3.S3Storage',
    }
    if AWS_S3_CUSTOM_DOMAIN:
        MEDIA_URL = f"https://{AWS_S3_CUSTOM_DOMAIN}/"
else:
    STORAGES['default'] = {
        'BACKEND': 'django.core.files.storage.FileSystemStorage',
    }

# Database production (din environment variables)
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.getenv('DB_NAME'),
        'USER': os.getenv('DB_USER'),
        'PASSWORD': os.getenv('DB_PASS'),
        'HOST': os.getenv('DB_HOST', 'localhost'),
        'PORT': os.getenv('DB_PORT', '5432'),
        # Server-side connection pool (psycopg_pool). Under ASGI the ORM runs
        # in threadpool threads; persistent per-thread connections (CONN_MAX_AGE)
        # leak one idle connection per thread and exhaust Postgres, which is
        # shared with the other apps on this VPS. The pool caps connections per
        # process and reuses them across threads.
        'CONN_MAX_AGE': 0,
        'CONN_HEALTH_CHECKS': True,
        'OPTIONS': {
            'pool': database_pool_options(),
        },
    }
}

REDIS_URL = os.getenv('REDIS_URL', 'redis://127.0.0.1:6379/1')
CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.redis.RedisCache',
        'LOCATION': REDIS_URL,
        # Redis is shared between applications; its ACL only lets this one
        # touch keys under this namespace.
        'KEY_PREFIX': REDIS_NAMESPACE,
    }
}
RATELIMIT_USE_CACHE = os.getenv('RATELIMIT_USE_CACHE', 'default')
HOMEPAGE_CACHE_SECONDS = int(os.getenv('HOMEPAGE_CACHE_SECONDS', '300'))

# Logging
LOG_DIR = os.getenv('DJANGO_LOG_DIR', '/var/log/micu_market')
LOG_FILE = os.path.join(LOG_DIR, 'django.log')
LOG_TO_FILE = os.getenv('DJANGO_LOG_TO_FILE', 'False') == 'True'
LOG_LEVEL = os.getenv('DJANGO_LOG_LEVEL', 'INFO')
LOG_HANDLER = {
    'level': LOG_LEVEL,
    'class': 'logging.FileHandler',
    'filename': LOG_FILE,
    'formatter': 'production',
    'filters': ['request_id'],
} if LOG_TO_FILE else {
    'level': LOG_LEVEL,
    'class': 'logging.StreamHandler',
    'formatter': 'production',
    'filters': ['request_id'],
}

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'filters': {
        'request_id': {
            '()': 'Micu_market.observability.RequestIdFilter',
        },
    },
    'formatters': {
        'production': {
            'format': '%(asctime)s %(levelname)s [%(request_id)s] %(name)s %(message)s',
        },
    },
    'handlers': {
        'default': LOG_HANDLER,
    },
    'loggers': {
        'django': {
            'handlers': ['default'],
            'level': LOG_LEVEL,
            'propagate': True,
        },
        'audit': {
            'handlers': ['default'],
            'level': 'INFO',
            'propagate': False,
        },
    },
}
