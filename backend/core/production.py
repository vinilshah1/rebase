"""Settings shared by the production API, gateway and sequencer."""

import os
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

SECRET_KEY = os.environ["REBASE_SECRET_KEY"]
DEBUG = False
PUBLIC_ORIGIN = os.environ["REBASE_PUBLIC_ORIGIN"]
origin = urlsplit(PUBLIC_ORIGIN)
if (
    origin.scheme != "https"
    or not origin.hostname
    or origin.username is not None
    or origin.path
    or origin.query
    or origin.fragment
):
    raise ImproperlyConfigured("REBASE_PUBLIC_ORIGIN must be an HTTPS origin")
ALLOWED_HOSTS = [origin.hostname]
CSRF_TRUSTED_ORIGINS = [PUBLIC_ORIGIN]

INSTALLED_APPS = ["channels", "sync"]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "core.production_urls"
ASGI_APPLICATION = "core.api.application"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
TIME_ZONE = "UTC"
USE_TZ = True

SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 31_536_000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = True

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["REBASE_DB_NAME"],
        "USER": os.environ["REBASE_DB_USER"],
        "PASSWORD": os.environ["REBASE_DB_PASSWORD"],
        "HOST": os.environ["REBASE_DB_HOST"],
        "PORT": os.environ.get("REBASE_DB_PORT", "5432"),
        "OPTIONS": {
            "options": (
                "-c transaction_timeout=5000 -c statement_timeout=2000 "
                "-c lock_timeout=500 -c idle_in_transaction_session_timeout=3000"
            ),
            "connect_timeout": 3,
            "keepalives_idle": 10,
            "keepalives_interval": 5,
            "keepalives_count": 3,
        },
    },
}

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            "hosts": [os.environ["REBASE_VALKEY_URL"]],
            "prefix": "rebase:v2",
            "capacity": 512,
            "expiry": 10,
        },
    }
}
