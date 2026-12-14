from typing import TypedDict
from uuid import UUID

from django.http import HttpResponse
from django.views.decorators.debug import sensitive_variables
from drf_spectacular.utils import extend_schema  # pyright: ignore[reportUnknownVariableType]
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.throttle import allow_attempt
from core.http import client_ip, rate_error
from documents.api import CSRF_HEADER, WorkspaceAPIView, signed_in
from documents.serializers import ErrorSerializer, RequestBody
from documents.tree import missing

from .identity import EditingAccessDenied, verify_identity
from .sessions import close_identity


class CloseInput(TypedDict):
    resumeSecret: str


class CloseEditingClientSerializer(RequestBody[CloseInput]):
    resumeSecret = serializers.CharField(
        min_length=1, max_length=1024, trim_whitespace=False, write_only=True
    )


class EditingClientClose(WorkspaceAPIView):
    @extend_schema(
        parameters=[CSRF_HEADER],
        request=CloseEditingClientSerializer,
        responses={
            204: None,
            400: ErrorSerializer,
            401: ErrorSerializer,
            403: ErrorSerializer,
            404: ErrorSerializer,
            409: ErrorSerializer,
            429: ErrorSerializer,
            503: ErrorSerializer,
        },
        description="Close the credential bound to this document and tab. Repeated close succeeds.",
    )
    @sensitive_variables("data")
    def post(self, request: Request, document_id: UUID, client_id: UUID) -> Response | HttpResponse:
        user = signed_in(request)
        if not allow_attempt("editing:close", client_ip(request), str(user.pk)):
            return rate_error()
        data = CloseEditingClientSerializer.from_request(request).validated()
        try:
            identity = verify_identity(document_id, user.pk, client_id, data["resumeSecret"])
            close_identity(identity)
        except EditingAccessDenied:
            raise missing() from None
        return Response(status=204)
