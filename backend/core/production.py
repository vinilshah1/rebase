"""Settings shared by the production API, gateway and sequencer."""

import os
from pathlib import Path
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured


def https_hostname(value: str) -> str:
    origin = urlsplit(value)
    if (
        origin.scheme != "https"
        or not origin.hostname
        or origin.username is not None
        or origin.path
        or origin.query
        or origin.fragment
    ):
        raise ImproperlyConfigured("Expected an HTTPS origin")
    return origin.hostname


SECRET_KEY = os.environ["REBASE_SECRET_KEY"]
EDITING_SIGNING_KEY = os.environ["REBASE_EDITING_SIGNING_KEY"]
EDITING_SIGNING_KEY_FALLBACKS = [
    key for key in os.environ.get("REBASE_EDITING_SIGNING_KEY_FALLBACKS", "").split(",") if key
]
if len(EDITING_SIGNING_KEY) < 32 or EDITING_SIGNING_KEY == SECRET_KEY:
    raise ImproperlyConfigured("Editing identity signing requires a separate 32-character key")
DEBUG = False
PUBLIC_ORIGIN = os.environ["REBASE_PUBLIC_ORIGIN"]
TURNSTILE_HOSTNAME = https_hostname(PUBLIC_ORIGIN)
TURNSTILE_SECRET_KEY = os.environ.get("REBASE_TURNSTILE_SECRET_KEY", "")
ALLOWED_HOSTS = [TURNSTILE_HOSTNAME]
CSRF_TRUSTED_ORIGINS = [PUBLIC_ORIGIN]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "accounts",
    "documents",
    "editing",
    "sequencing",
    "channels",
    "sync",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{validator}"}
    for validator in (
        "UserAttributeSimilarityValidator",
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
    )
]
CSRF_FAILURE_VIEW = "accounts.views.csrf_failure"
ROOT_URLCONF = "core.production_urls"
ASGI_APPLICATION = "core.api.application"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]
STATIC_URL = "/static/"
STATIC_ROOT = Path(__file__).resolve().parent.parent / "staticfiles"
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
CSRF_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 7 * 24 * 60 * 60
SESSION_SAVE_EVERY_REQUEST = False
DATA_UPLOAD_MAX_MEMORY_SIZE = 16 * 1024

REST_FRAMEWORK = {"DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema"}
SPECTACULAR_SETTINGS = {
    "TITLE": "Rebase workspace API",
    "VERSION": "1.0.0",
    "DESCRIPTION": (
        "Use a Django session and send X-CSRFToken on writes. "
        "JSON request bodies are limited to 8 KiB. Account routes are documented in the README."
    ),
    "ENUM_NAME_OVERRIDES": {
        "GrantRole": "documents.models.GrantRole",
        "OwnerRole": ["owner"],
    },
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.hooks.postprocess_schema_enums",
        "documents.schema.require_workspace_request_objects",
    ],
}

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

VALKEY_URL = os.environ["REBASE_VALKEY_URL"]
CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    "signup_replay": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": VALKEY_URL,
        "KEY_PREFIX": "rebase:v2:signup",
        "OPTIONS": {"socket_connect_timeout": 2, "socket_timeout": 2},
    },
}

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            "hosts": [VALKEY_URL],
            "prefix": "rebase:v2",
            "capacity": 512,
            "expiry": 10,
        },
    }
}
