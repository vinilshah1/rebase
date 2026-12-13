import json
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
from typing import cast
from urllib.parse import urlencode

from django.conf import settings
from django.core.cache import caches
from django.views.decorators.debug import sensitive_variables
from redis.exceptions import RedisError


class VerificationUnavailable(Exception):
    pass


@sensitive_variables("token", "secret")
def verify_signup(token: str, ip: str) -> bool:
    secret: str = settings.TURNSTILE_SECRET_KEY
    if not secret:
        raise VerificationUnavailable

    connection = HTTPSConnection("challenges.cloudflare.com", timeout=3)
    try:
        connection.request(
            "POST",
            "/turnstile/v0/siteverify",
            body=urlencode({"secret": secret, "response": token, "remoteip": ip}),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        response = connection.getresponse()
        if response.status != 200:
            raise VerificationUnavailable
        body = response.read(8193)
        if len(body) > 8192:
            raise VerificationUnavailable
        result = json.loads(body)
    except (HTTPException, OSError, ValueError, RecursionError):
        raise VerificationUnavailable from None
    finally:
        connection.close()

    if not isinstance(result, dict):
        raise VerificationUnavailable
    verification = cast(dict[str, object], result)
    success = verification.get("success")
    if type(success) is not bool:
        raise VerificationUnavailable
    errors = verification.get("error-codes", [])
    if not isinstance(errors, list):
        raise VerificationUnavailable
    error_codes = cast(list[object], errors)
    if not success and any(
        error in error_codes
        for error in ("missing-input-secret", "invalid-input-secret", "internal-error")
    ):
        raise VerificationUnavailable
    if (
        not success
        or verification.get("hostname") != settings.TURNSTILE_HOSTNAME
        or verification.get("action") != "signup"
    ):
        return False

    # Siteverify redemption can converge after concurrent successful responses.
    digest = sha256(token.encode("utf-8")).hexdigest()
    try:
        return caches["signup_replay"].add(digest, True, timeout=300)
    except (RedisError, OSError):
        raise VerificationUnavailable from None
