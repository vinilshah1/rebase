"""Settings for the separately bound private administration listener."""

import os

from django.core.exceptions import ImproperlyConfigured

from .production import *  # noqa: F403
from .production import TURNSTILE_HOSTNAME, https_hostname

PRIVATE_ORIGIN = os.environ["REBASE_PRIVATE_ADMIN_ORIGIN"]
ADMIN_HOSTNAME = https_hostname(PRIVATE_ORIGIN)
if ADMIN_HOSTNAME == TURNSTILE_HOSTNAME:
    raise ImproperlyConfigured("Private administration requires a separate hostname")

ROOT_URLCONF = "core.private_admin_urls"  # pyright: ignore[reportConstantRedefinition]
ALLOWED_HOSTS = [ADMIN_HOSTNAME]  # pyright: ignore[reportConstantRedefinition]
CSRF_TRUSTED_ORIGINS = [PRIVATE_ORIGIN]  # pyright: ignore[reportConstantRedefinition]
SESSION_COOKIE_NAME = "rebase_admin_session"
CSRF_COOKIE_NAME = "rebase_admin_csrf"
