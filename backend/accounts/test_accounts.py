import json
import logging
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from typing import TYPE_CHECKING
from unittest.mock import Mock, patch
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import pytest
from django.apps import apps
from django.conf import settings
from django.db import OperationalError
from django.test import Client, override_settings
from django.utils import timezone

if not apps.is_installed("accounts"):
    pytest.skip("Requires the production PostgreSQL and Valkey settings", allow_module_level=True)

from django.contrib.sessions.models import Session  # noqa: E402

from . import throttle  # noqa: E402
from .models import User, Workspace  # noqa: E402

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)
PASSWORD = "correct-azure-sea-harbor"
AUTH = "/api/v1/auth/"
HOST = "rebase.test"


@pytest.fixture(autouse=True)
def account_settings() -> Iterator[None]:
    throttle._buckets.clear()  # pyright: ignore[reportPrivateUsage]
    with override_settings(
        ALLOWED_HOSTS=[HOST],
        TURNSTILE_HOSTNAME=HOST,
        TURNSTILE_SECRET_KEY="test-siteverify-secret",
        PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    ):
        yield


def browser(ip: str = "192.0.2.10") -> Client:
    return Client(enforce_csrf_checks=True, HTTP_HOST=HOST, REMOTE_ADDR=ip)


def token(client: Client) -> str:
    response = client.get(AUTH + "csrf", secure=True)
    assert response.status_code == 200
    assert response.cookies["csrftoken"]["secure"]
    assert "no-store" in response["Cache-Control"]
    return str(response.json()["csrfToken"])


def post(
    client: Client,
    route: str,
    data: dict[str, str],
    csrf: str,
    **headers: str,
) -> "_MonkeyPatchedWSGIResponse":
    return client.post(
        AUTH + route,
        data,
        content_type="application/json",
        secure=True,
        headers={"Origin": f"https://{HOST}", "X-CSRFToken": csrf, **headers},
    )


def signup_data(
    username: str = " Ａlice ",
    email: str = " ALICE@Example.test ",
    challenge: str | None = None,
) -> dict[str, str]:
    return {
        "username": username,
        "email": email,
        "password": PASSWORD,
        "turnstileToken": challenge or uuid4().hex,
    }


def siteverify(**values: object) -> Mock:
    connection = Mock()
    connection.getresponse.return_value.status = 200
    connection.getresponse.return_value.read.return_value = json.dumps(
        {"success": True, "hostname": HOST, "action": "signup"} | values
    ).encode()
    return connection


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.PBKDF2PasswordHasher"])
def test_signup_csrf_normalization_and_session() -> None:
    client = browser()
    data = signup_data()
    verification = siteverify()
    with patch("accounts.turnstile.HTTPSConnection", return_value=verification) as connection:
        response = post(client, "signup", data, token(client))
    assert response.status_code == 201
    connection.assert_called_once_with("challenges.cloudflare.com", timeout=3)
    args, kwargs = verification.request.call_args
    assert args == ("POST", "/turnstile/v0/siteverify")
    assert parse_qs(kwargs["body"]) == {
        "response": [data["turnstileToken"]],
        "remoteip": ["192.0.2.10"],
        "secret": ["test-siteverify-secret"],
    }
    body = response.json()
    user = User.objects.get(pk=UUID(body["id"]))
    assert body == {
        "id": str(user.pk),
        "username": "alice",
        "email": "alice@example.test",
        "workspaceId": str(Workspace.objects.get(owner=user).pk),
    }
    assert user.password.startswith("pbkdf2_sha256$")
    assert user.password != PASSWORD
    assert user.check_password(PASSWORD)
    cookie = response.cookies[settings.SESSION_COOKIE_NAME]
    assert cookie["secure"] and cookie["httponly"] and cookie["samesite"] == "Lax"
    assert "no-store" in response["Cache-Control"]
    assert client.get(AUTH + "me", secure=True).json() == body


@pytest.mark.parametrize("route", ["signup", "login", "logout"])
def test_mutations_require_csrf_and_same_origin(route: str) -> None:
    client = browser()
    csrf = token(client)
    with patch("accounts.views.verify_signup") as verifier:
        for headers in (
            {"Origin": f"https://{HOST}"},
            {"Origin": "https://foreign.test", "X-CSRFToken": csrf},
        ):
            response = client.post(
                AUTH + route,
                signup_data(),
                content_type="application/json",
                secure=True,
                headers=headers,
            )
            assert response.status_code == 403
            assert response.json()["code"] == "csrf_failed"
        verifier.assert_not_called()
    assert not User.objects.exists()


@pytest.mark.parametrize(
    "values",
    [
        {"success": False, "error-codes": ["invalid-input-response"]},
        {"success": False, "error-codes": ["timeout-or-duplicate"]},
        {"hostname": "foreign.test"},
        {"action": "login"},
    ],
)
def test_invalid_turnstile_does_not_create_account(values: dict[str, object]) -> None:
    client = browser()
    with patch("accounts.turnstile.HTTPSConnection", return_value=siteverify(**values)):
        response = post(client, "signup", signup_data(), token(client))
    assert response.status_code == 400
    assert not User.objects.exists()
    assert not Workspace.objects.exists()


def test_missing_turnstile_and_password_validation() -> None:
    client = browser()
    csrf = token(client)
    missing = signup_data()
    del missing["turnstileToken"]
    with patch("accounts.turnstile.HTTPSConnection") as verifier:
        assert post(client, "signup", missing, csrf).status_code == 400
        data = signup_data() | {"password": "password"}
        assert post(client, "signup", data, csrf).status_code == 400
        verifier.assert_not_called()
    assert not User.objects.exists()


def test_verification_outage_and_secret_free_errors(caplog: pytest.LogCaptureFixture) -> None:
    client = browser()
    data = signup_data()
    verification = siteverify()
    verification.getresponse.side_effect = TimeoutError("test-siteverify-secret")
    with (
        caplog.at_level(logging.INFO),
        patch("accounts.turnstile.HTTPSConnection", return_value=verification),
    ):
        response = post(client, "signup", data, token(client))
    assert response.status_code == 503
    body = response.content.decode()
    assert body == '{"code": "temporarily_unavailable", "message": "Try again later."}'
    for value in (*data.values(), "test-siteverify-secret"):
        assert value not in body + caplog.text
    assert not User.objects.exists()


def test_workspace_failure_rolls_back_signup() -> None:
    client = browser()
    with (
        patch("accounts.turnstile.HTTPSConnection", return_value=siteverify()),
        patch.object(Workspace.objects, "create", side_effect=OperationalError("injected failure")),
    ):
        assert post(client, "signup", signup_data(), token(client)).status_code == 503
    assert not User.objects.exists()
    assert not Workspace.objects.exists()


@pytest.mark.parametrize("collision", ["username", "email", "challenge"])
def test_concurrent_signup_creates_one_user_and_workspace(collision: str) -> None:
    first = signup_data("Alice", "alice@example.test")
    second = signup_data("Bob", "bob@example.test")
    second[{"challenge": "turnstileToken"}.get(collision, collision)] = {
        "username": " ＡLICE ",
        "email": " ALICE@Example.test ",
        "challenge": first["turnstileToken"],
    }[collision]
    both_verifying = Barrier(2, timeout=10)

    def connect(*args: object, **kwargs: object) -> Mock:
        both_verifying.wait()
        return siteverify()

    def signup(index: int, data: dict[str, str]) -> int:
        client = browser(f"192.0.2.{index}")
        return post(client, "signup", data, token(client)).status_code

    with (
        patch("accounts.turnstile.HTTPSConnection", side_effect=connect),
        ThreadPoolExecutor(2) as pool,
    ):
        a = pool.submit(signup, 1, first)
        b = pool.submit(signup, 2, second)
        statuses = {a.result(timeout=15), b.result(timeout=15)}
    assert statuses == {201, 400 if collision == "challenge" else 409}
    assert User.objects.count() == Workspace.objects.count() == 1


def test_rate_limits_count_failed_challenges_and_ignore_forwarded_headers() -> None:
    client = browser()
    csrf = token(client)
    verification = siteverify(success=False, **{"error-codes": ["invalid-input-response"]})
    with patch("accounts.turnstile.HTTPSConnection", return_value=verification) as request:
        for i in range(6):
            response = post(
                client,
                "signup",
                signup_data(f"user{i}", f"user{i}@example.test"),
                csrf,
                **{"X-Forwarded-For": f"203.0.113.{i}", "CF-Connecting-IP": f"203.0.113.{i}"},
            )
            assert response.status_code == (400 if i < 5 else 429)
            if i == 5:
                assert response["Retry-After"] == "12"
        assert request.call_count == 5
    assert not User.objects.exists()


def test_rate_limit_normalized_login_across_addresses() -> None:
    for i in range(6):
        client = browser(f"192.0.2.{i + 1}")
        data = {"username": "Ａlice " if i % 2 else "alice", "password": PASSWORD}
        response = post(client, "login", data, token(client))
        assert response.status_code == (401 if i < 5 else 429)


def test_session_rotation_absolute_expiry_logout_and_password_change() -> None:
    client = browser()
    name: str = settings.SESSION_COOKIE_NAME
    with patch("accounts.turnstile.HTTPSConnection", return_value=siteverify()):
        response = post(client, "signup", signup_data(), token(client))
    assert response.status_code == 201
    signup_key = client.cookies[name].value
    credentials = {"username": "ALICE", "password": PASSWORD}
    csrf = token(client)
    response = post(client, "login", credentials, csrf)
    assert response.status_code == 200
    login_key = client.cookies[name].value
    assert login_key != signup_key
    assert not Session.objects.filter(session_key=signup_key).exists()
    assert post(client, "logout", {}, csrf).status_code == 403
    persisted = Session.objects.get(session_key=login_key)
    now = timezone.now()
    assert now + timedelta(days=6, hours=23) < persisted.expire_date <= now + timedelta(days=7)
    assert client.get(AUTH + "me", secure=True).status_code == 200
    persisted.refresh_from_db()
    expiry = persisted.expire_date
    assert client.get(AUTH + "me", secure=True).status_code == 200
    persisted.refresh_from_db()
    assert persisted.expire_date == expiry

    user = User.objects.get(username="alice")
    user.set_password("new-orange-sound-of-the-ocean")
    user.save(update_fields=["password"])
    assert client.get(AUTH + "me", secure=True).status_code == 401
    assert post(client, "login", credentials, token(client)).status_code == 401
    credentials["password"] = "new-orange-sound-of-the-ocean"
    assert post(client, "login", credentials, token(client)).status_code == 200

    expired_key = client.cookies[name].value
    Session.objects.filter(session_key=expired_key).update(expire_date=timezone.now())
    assert client.get(AUTH + "me", secure=True).status_code == 401
    assert post(client, "login", credentials, token(client)).status_code == 200
    logout_key = client.cookies[name].value
    assert post(client, "logout", {}, token(client)).status_code == 204
    assert not Session.objects.filter(session_key=logout_key).exists()
    assert client.get(AUTH + "me", secure=True).status_code == 401


def test_disabled_account_cannot_use_existing_session_or_sign_in() -> None:
    client = browser()
    with patch("accounts.turnstile.HTTPSConnection", return_value=siteverify()):
        assert post(client, "signup", signup_data(), token(client)).status_code == 201
    User.objects.filter(username="alice").update(is_active=False)
    assert client.get(AUTH + "me", secure=True).status_code == 401
    csrf = token(client)
    disabled = post(client, "login", {"username": "alice", "password": PASSWORD}, csrf)
    missing = post(client, "login", {"username": "nobody", "password": PASSWORD}, csrf)
    assert disabled.status_code == missing.status_code == 401
    assert disabled.json() == missing.json()


def test_private_admin_permissions() -> None:
    client = browser()
    target = User.objects.create_user("ordinary", "ordinary@example.test", PASSWORD)
    staff = User.objects.create_superuser("admin", "admin@example.test", PASSWORD)
    client.force_login(staff)
    assert client.get("/admin/", secure=True).status_code == 404
    with override_settings(ROOT_URLCONF="core.private_admin_urls", ALLOWED_HOSTS=["admin.test"]):
        assert client.get("/admin/", secure=True).status_code == 400

        admin_client = Client(enforce_csrf_checks=True, HTTP_HOST="admin.test")
        assert admin_client.get("/admin/", secure=True).status_code == 302
        assert admin_client.get("/admin/login/", secure=True).status_code == 200
        admin_client.force_login(target)
        assert admin_client.get("/admin/", secure=True).status_code == 302
        admin_client.force_login(staff)
        assert admin_client.get("/admin/", secure=True).status_code == 200
        url = f"/admin/accounts/user/{target.pk}/change/"
        form = admin_client.get(url, secure=True)
        assert form.status_code == 200
        csrf = admin_client.cookies[settings.CSRF_COOKIE_NAME].value
        response = admin_client.post(
            url,
            {"_save": "Save"},
            secure=True,
            HTTP_ORIGIN="https://admin.test",
            HTTP_X_CSRFTOKEN=csrf,
        )
        assert response.status_code == 302
        target.refresh_from_db()
        assert not target.is_active
