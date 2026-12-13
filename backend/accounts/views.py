import json
from collections.abc import Callable
from functools import wraps
from ipaddress import ip_address
from typing import cast

from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import ValidationError
from django.db import IntegrityError, InterfaceError, OperationalError, transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.utils.cache import add_never_cache_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_variables

from .models import User, Workspace, normalize_identifier
from .throttle import allow_attempt
from .turnstile import VerificationUnavailable, verify_signup

AccountView = Callable[[HttpRequest], HttpResponse]


def error(code: str, message: str, status: int) -> JsonResponse:
    return JsonResponse({"code": code, "message": message}, status=status)


def unavailable() -> JsonResponse:
    return error("temporarily_unavailable", "Try again later.", 503)


def unauthorized() -> JsonResponse:
    return error("unauthenticated", "Sign-in required.", 401)


def csrf_failure(request: HttpRequest, reason: str = "") -> HttpResponse:
    if request.path.startswith("/api/v1/"):
        response = error("csrf_failed", "Request verification failed.", 403)
        add_never_cache_headers(response)
        return response
    from django.views.csrf import csrf_failure as default_failure

    return default_failure(request, reason=reason)


def endpoint(method: str) -> Callable[[AccountView], AccountView]:
    def decorate(view: AccountView) -> AccountView:
        @never_cache
        @wraps(view)
        def wrapped(request: HttpRequest) -> HttpResponse:
            if request.method != method:
                response = error("method_not_allowed", "Method not allowed.", 405)
                response["Allow"] = method
                return response
            try:
                return view(request)
            except (OperationalError, InterfaceError):
                return unavailable()

        return wrapped

    return decorate


@sensitive_variables("body", "data", "body_fields", "value")
def payload(request: HttpRequest, fields: set[str]) -> dict[str, str] | None:
    if request.content_type != "application/json":
        return None
    try:
        body = request.read(8193)
        if len(body) > 8192:
            return None
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            return None
        body_fields = cast(dict[str, object], data)
        if set(body_fields) != fields:
            return None
        for value in body_fields.values():
            if not isinstance(value, str) or not value or len(value) > 2048:
                return None
            value.encode("utf-8")
    except (OSError, ValueError, RecursionError):
        return None
    return cast(dict[str, str], body_fields)


def client_ip(request: HttpRequest) -> str:
    # Uvicorn sets this from the peer or its explicitly trusted proxy.
    try:
        return str(ip_address(request.META.get("REMOTE_ADDR", "")))
    except ValueError:
        return "unknown"


def rate_error() -> JsonResponse:
    response = error("rate_limited", "Too many attempts. Try again later.", 429)
    response["Retry-After"] = "12"
    return response


def account_response(user: User, workspace: Workspace, status: int = 200) -> JsonResponse:
    return JsonResponse(
        {
            "id": str(user.pk),
            "username": user.username,
            "email": user.email,
            "workspaceId": str(workspace.pk),
        },
        status=status,
    )


def establish_session(request: HttpRequest, user: User) -> None:
    old_key = request.session.session_key
    login(request, user)
    if old_key is not None and request.session.session_key == old_key:
        request.session.cycle_key()


@endpoint("GET")
def csrf(request: HttpRequest) -> JsonResponse:
    return JsonResponse({"csrfToken": get_token(request)})


@endpoint("POST")
@sensitive_variables("data")
def signup(request: HttpRequest) -> JsonResponse:
    data = payload(request, {"username", "email", "password", "turnstileToken"})
    ip = client_ip(request)
    username = normalize_identifier(data["username"]) if data else ""
    email = normalize_identifier(data["email"]) if data else ""
    if not allow_attempt("signup", ip, username, email):
        return rate_error()
    if data is None or len(data["password"]) > 128:
        return error("invalid_signup", "Check the registration details and challenge.", 400)
    user = User(username=username, email=email)
    try:
        user.full_clean(exclude={"password"}, validate_unique=False, validate_constraints=False)
        validate_password(data["password"], user)
    except ValidationError:
        return error("invalid_signup", "Check the registration details and challenge.", 400)

    try:
        if not verify_signup(data["turnstileToken"], ip):
            return error("invalid_signup", "Check the registration details and challenge.", 400)
    except VerificationUnavailable:
        return unavailable()

    user.set_password(data["password"])
    try:
        with transaction.atomic():
            user.save(force_insert=True)
            workspace = Workspace.objects.create(owner=user, name="Personal")
    except IntegrityError:
        return error("signup_conflict", "Registration could not be completed.", 409)
    establish_session(request, user)
    return account_response(user, workspace, 201)


@endpoint("POST")
@sensitive_variables("data")
def sign_in(request: HttpRequest) -> JsonResponse:
    data = payload(request, {"username", "password"})
    username = normalize_identifier(data["username"]) if data else ""
    if not allow_attempt("login", client_ip(request), username):
        return rate_error()
    if data is None or len(username) > 150 or len(data["password"]) > 128:
        return error("invalid_login", "Check the sign-in details.", 400)
    try:
        UnicodeUsernameValidator()(username)
    except ValidationError:
        return error("invalid_login", "Check the sign-in details.", 400)
    user = authenticate(request, username=username, password=data["password"])
    if not isinstance(user, User) or not user.is_active:
        return error("invalid_credentials", "Sign-in failed.", 401)
    workspace = Workspace.objects.filter(owner=user).first()
    if workspace is None:
        return error("invalid_credentials", "Sign-in failed.", 401)
    establish_session(request, user)
    return account_response(user, workspace)


@endpoint("POST")
def sign_out(request: HttpRequest) -> HttpResponse:
    logout(request)
    return HttpResponse(status=204)


@endpoint("GET")
def me(request: HttpRequest) -> JsonResponse:
    user = request.user
    if not isinstance(user, User) or not user.is_active:
        return unauthorized()
    workspace = Workspace.objects.filter(owner=user).first()
    if workspace is None:
        return unauthorized()
    return account_response(user, workspace)
