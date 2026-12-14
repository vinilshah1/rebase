"""Run local browser acceptance tests with a simulated Siteverify provider."""

import json
from urllib.parse import parse_qs

from accounts import turnstile
from core.local_preview import application
from django.conf import settings

__all__ = ["application"]

if (
    settings.TURNSTILE_HOSTNAME != "localhost"
    or not settings.DATABASES["default"]["NAME"].startswith("rebase_browser_")
):
    raise RuntimeError("Browser fixtures require localhost and a disposable rebase_browser_ database")


class FixtureSiteverify:
    def __init__(self, host: str, timeout: float) -> None:
        if host != "challenges.cloudflare.com":
            raise ValueError("Unexpected verification provider")
        self.token = ""

    def request(self, method: str, path: str, body: str, headers: dict[str, str]) -> None:
        if method != "POST" or path != "/turnstile/v0/siteverify":
            raise ValueError("Unexpected verification request")
        self.token = parse_qs(body)["response"][0]

    def getresponse(self):
        return self

    status = 200

    def read(self, size: int) -> bytes:
        return json.dumps({
            "success": self.token.startswith("browser-fixture-accepted-"),
            "hostname": "localhost",
            "action": "signup",
        }).encode("utf-8")[:size]

    def close(self) -> None:
        pass


turnstile.HTTPSConnection = FixtureSiteverify
