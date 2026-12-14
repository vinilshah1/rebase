"""DRF policy for the workspace endpoints and their existing v1 contract."""

from collections.abc import Mapping
from typing import Any

from django.db import InterfaceError, OperationalError
from django.http import HttpRequest
from django.http.response import HttpResponseBase
from django.utils.cache import add_never_cache_headers
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from drf_spectacular.utils import OpenApiParameter
from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import ParseError, UnsupportedMediaType, ValidationError
from rest_framework.parsers import BaseParser
from rest_framework.permissions import BasePermission
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from core.http import ApiError, BodyStream, error, read_json_object

CSRF_HEADER = OpenApiParameter(
    "X-CSRFToken",
    str,
    location=OpenApiParameter.HEADER,
    required=True,
    description="Token from GET /api/v1/auth/csrf. Refresh it after login or signup.",
)


def invalid_request() -> ApiError:
    return ApiError("invalid_request", "Check the request details.", 400)


def signed_in(request: Request) -> User:
    user = request.user
    if not isinstance(user, User) or not user.is_active:
        raise ApiError("unauthenticated", "Sign-in required.", 401)
    return user


class ActiveSessionRequired(BasePermission):
    def has_permission(self, request: Request, view: APIView) -> bool:
        signed_in(request)
        return True


class BoundedJSONParser(BaseParser):
    media_type = "application/json"

    def parse(
        self,
        stream: BodyStream,
        media_type: str | None = None,
        parser_context: Mapping[str, Any] | None = None,
    ) -> dict[str, object]:
        parsed = read_json_object(stream)
        if parsed is None:
            raise invalid_request()
        return parsed


class WorkspaceAPIView(APIView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [ActiveSessionRequired]
    parser_classes = [BoundedJSONParser]
    renderer_classes = [JSONRenderer]
    http_method_names = ["get", "post", "put", "patch", "delete"]

    @property
    def default_response_headers(self) -> dict[str, str]:
        # v1 sends Allow only with a method error and has one response representation.
        return {}

    @method_decorator(csrf_protect)
    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        # Run Django's CSRF check even for anonymous requests, before method and session checks.
        if request.method not in self.allowed_methods:
            response = error("method_not_allowed", "Method not allowed.", 405)
            response["Allow"] = ", ".join(self.allowed_methods)
        else:
            response = super().dispatch(request, *args, **kwargs)
        add_never_cache_headers(response)
        return response

    def perform_content_negotiation(
        self, request: Request, force: bool = False
    ) -> tuple[JSONRenderer, str]:
        # v1 always sends JSON, regardless of Accept or the format query parameter.
        return JSONRenderer(), JSONRenderer.media_type

    def handle_exception(self, exc: Exception) -> Response:
        if isinstance(exc, (ParseError, UnsupportedMediaType, ValidationError)):
            exc = invalid_request()
        if isinstance(exc, (OperationalError, InterfaceError)):
            exc = ApiError("temporarily_unavailable", "Try again later.", 503)
        if isinstance(exc, ApiError):
            return Response({"code": exc.code, "message": str(exc)}, status=exc.status)
        return super().handle_exception(exc)
