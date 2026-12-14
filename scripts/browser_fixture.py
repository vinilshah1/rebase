"""Run local browser acceptance tests with a simulated Siteverify provider."""

import json
import os
import sys
from pathlib import Path
from urllib.parse import parse_qs
from uuid import uuid4

from accounts import turnstile
from core.local_preview import application
from django.conf import settings
from django.db import transaction
from django.test import Client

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


def create_accounts(destination: Path) -> None:
    from accounts.models import User, Workspace

    accounts = {}
    with transaction.atomic():
        for role in ("formatting", "owner", "editor", "recovery"):
            username = f"{role}-{uuid4().hex[:10]}"
            user = User.objects.create_user(username=username, email=f"{username}@example.test")
            Workspace.objects.create(owner=user, name="Personal")
            client = Client()
            client.force_login(user)
            cookie = client.cookies[settings.SESSION_COOKIE_NAME]
            accounts[role] = {"username": username, "name": cookie.key, "value": cookie.value}
        with os.fdopen(os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
            json.dump(accounts, out)


if __name__ == "__main__":
    create_accounts(Path(sys.argv[1]))
