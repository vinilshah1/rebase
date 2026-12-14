import json
from collections.abc import Callable
from functools import wraps
from ipaddress import ip_address
from typing import Any, Protocol, cast

from django.db import InterfaceError, OperationalError
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_variables

ApiView = Callable[..., HttpResponse]


class BodyStream(Protocol):
    def read(self, size: int, /) -> bytes: ...


class ApiError(Exception):
    def __init__(self, code: str, message: str, status: int) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def error(code: str, message: str, status: int) -> JsonResponse:
    return JsonResponse({"code": code, "message": message}, status=status)


def unavailable() -> JsonResponse:
    return error("temporarily_unavailable", "Try again later.", 503)


def unauthorized() -> JsonResponse:
    return error("unauthenticated", "Sign-in required.", 401)


def rate_error() -> JsonResponse:
    response = error("rate_limited", "Too many attempts. Try again later.", 429)
    response["Retry-After"] = "12"
    return response


def endpoint(*methods: str) -> Callable[[ApiView], ApiView]:
    def decorate(view: ApiView) -> ApiView:
        @never_cache
        @wraps(view)
        def wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            if request.method not in methods:
                response = error("method_not_allowed", "Method not allowed.", 405)
                response["Allow"] = ", ".join(methods)
                return response
            try:
                return view(request, *args, **kwargs)
            except ApiError as exc:
                return error(exc.code, str(exc), exc.status)
            except (OperationalError, InterfaceError):
                return unavailable()

        return wrapped

    return decorate


@sensitive_variables("body", "data")
def json_object(request: HttpRequest) -> dict[str, object] | None:
    if request.content_type != "application/json":
        return None
    return read_json_object(request)


@sensitive_variables("body", "data")
def read_json_object(stream: BodyStream) -> dict[str, object] | None:
    try:
        body = stream.read(8193)
        if len(body) > 8192:
            return None
        data = json.loads(body.decode("utf-8"))
        if isinstance(data, dict):
            return cast(dict[str, object], data)
    except (OSError, ValueError, RecursionError):
        pass
    return None


def client_ip(request: HttpRequest) -> str:
    # Uvicorn sets this from the peer or its explicitly trusted proxy.
    try:
        return str(ip_address(request.META.get("REMOTE_ADDR", "")))
    except ValueError:
        return "unknown"
