from typing import cast
from uuid import UUID, uuid4

from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, OuterRef, Q, Subquery, Value
from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    OpenApiParameter,
    PolymorphicProxySerializer,
    extend_schema,  # pyright: ignore[reportUnknownVariableType]
)
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.models import User, normalize_identifier
from accounts.throttle import allow_attempt
from core.http import client_ip, rate_error
from sequencing.shards import shard_for

from .access import invalidate_on_commit, record_access_change
from .api import WorkspaceAPIView, invalid_request, signed_in
from .models import Document, DocumentPermission, Folder
from .serializers import (
    CanonicalUUIDField,
    DocumentCreateSerializer,
    DocumentPatchSerializer,
    ErrorSerializer,
    FolderCreateSerializer,
    FolderPatchSerializer,
    FolderSerializer,
    GrantListSerializer,
    GrantSerializer,
    GrantWriteSerializer,
    OwnedDocumentSerializer,
    SharedDocumentSerializer,
    SharedListSerializer,
    UserLookupSerializer,
    WorkspaceTreeSerializer,
)
from .tree import (
    MAX_NODES,
    check_folder_location,
    conflict,
    missing,
    require_room_for_node,
    scoped_document,
    scoped_folder,
    workspace_for,
)

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
PAGE_PARAMETERS = [
    OpenApiParameter("cursor", OpenApiTypes.UUID, description="UUID from the previous nextCursor."),
    OpenApiParameter(
        "limit",
        {"type": "integer", "minimum": 1, "maximum": MAX_PAGE_SIZE, "default": DEFAULT_PAGE_SIZE},
    ),
]
CSRF_HEADER = OpenApiParameter(
    "X-CSRFToken",
    str,
    location=OpenApiParameter.HEADER,
    required=True,
    description="Token from GET /api/v1/auth/csrf. Refresh it after login or signup.",
)
READ_ERRORS = {401: ErrorSerializer, 503: ErrorSerializer}
WRITE_ERRORS = {**READ_ERRORS, 400: ErrorSerializer, 403: ErrorSerializer}


def page_query(request: Request) -> tuple[UUID | None, int]:
    query = request.query_params
    if query.keys() - {"cursor", "limit"} or any(len(values) != 1 for _, values in query.lists()):
        raise invalid_request()
    size = query.get("limit", str(DEFAULT_PAGE_SIZE))
    if not size.isascii() or not size.isdecimal() or len(size) > 3:
        raise invalid_request()
    limit = int(size)
    if not 1 <= limit <= MAX_PAGE_SIZE:
        raise invalid_request()
    cursor = query.get("cursor")
    return (CanonicalUUIDField().to_internal_value(cursor) if cursor is not None else None), limit


class WorkspaceTree(WorkspaceAPIView):
    @extend_schema(
        responses={
            200: WorkspaceTreeSerializer,
            404: ErrorSerializer,
            409: ErrorSerializer,
            **READ_ERRORS,
        }
    )
    def get(self, request: Request) -> Response:
        workspace = workspace_for(signed_in(request))
        # One SELECT gives the folder and document lists the same MVCC snapshot.
        folders = Folder.objects.filter(workspace=workspace).values_list(
            "id", F("name"), F("parent_id"), Value(True)
        )
        documents = Document.objects.filter(workspace=workspace).values_list(
            "id", F("title"), F("folder_id"), Value(False)
        )
        nodes = list(folders.union(documents, all=True)[: MAX_NODES + 1])
        if len(nodes) > MAX_NODES:
            raise conflict()
        nodes.sort(key=lambda node: (not node[3], node[1].casefold(), node[0]))
        tree = {
            "workspaceId": workspace.pk,
            "folders": [
                {"id": node_id, "name": name, "parent_id": parent}
                for node_id, name, parent, is_folder in nodes
                if is_folder
            ],
            "documents": [
                {"id": node_id, "title": name, "folder_id": parent}
                for node_id, name, parent, is_folder in nodes
                if not is_folder
            ],
        }
        return Response(WorkspaceTreeSerializer(tree).data)


class FolderCollection(WorkspaceAPIView):
    @extend_schema(
        parameters=[CSRF_HEADER],
        request=FolderCreateSerializer,
        responses={
            201: FolderSerializer,
            404: ErrorSerializer,
            409: ErrorSerializer,
            **WRITE_ERRORS,
        },
    )
    def post(self, request: Request) -> Response:
        user = signed_in(request)
        data = FolderCreateSerializer.from_request(request).validated()
        with transaction.atomic():
            workspace = workspace_for(user, lock=True)
            require_room_for_node(workspace)
            parent = scoped_folder(workspace, data.get("parentId"))
            check_folder_location(workspace, parent)
            folder = Folder.objects.create(workspace=workspace, parent=parent, name=data["name"])
        return Response(FolderSerializer(folder).data, status=201)


class FolderDetail(WorkspaceAPIView):
    @extend_schema(
        parameters=[CSRF_HEADER],
        request=FolderPatchSerializer,
        responses={
            200: FolderSerializer,
            404: ErrorSerializer,
            409: ErrorSerializer,
            **WRITE_ERRORS,
        },
        description="Supply name, parentId, or both. A null parentId moves the folder to the root.",
    )
    def patch(self, request: Request, folder_id: UUID) -> Response:
        user = signed_in(request)
        body = FolderPatchSerializer.from_request(request)
        with transaction.atomic():
            workspace = workspace_for(user, lock=True)
            folder = scoped_folder(workspace, folder_id)
            assert folder is not None
            if "parentId" in body.initial_data:
                parent_id = cast(UUID | None, body.validated_field("parentId"))
                parent = scoped_folder(workspace, parent_id)
                check_folder_location(workspace, parent, folder)
                folder.parent = parent
            if "name" in body.initial_data:
                folder.name = cast(str, body.validated_field("name"))
            folder.save(update_fields=["name", "parent", "updated_at"])
        return Response(FolderSerializer(folder).data)

    @extend_schema(
        parameters=[CSRF_HEADER],
        responses={204: None, 404: ErrorSerializer, 409: ErrorSerializer, **WRITE_ERRORS},
    )
    def delete(self, request: Request, folder_id: UUID) -> Response:
        user = signed_in(request)
        with transaction.atomic():
            workspace = workspace_for(user, lock=True)
            folder = scoped_folder(workspace, folder_id)
            assert folder is not None
            if (
                Folder.objects.filter(parent=folder).exists()
                or Document.objects.filter(folder=folder).exists()
            ):
                raise conflict()
            folder.delete()
        return Response(status=204)


class DocumentCollection(WorkspaceAPIView):
    @extend_schema(
        parameters=[CSRF_HEADER],
        request=DocumentCreateSerializer,
        responses={
            201: OwnedDocumentSerializer,
            404: ErrorSerializer,
            409: ErrorSerializer,
            429: ErrorSerializer,
            **WRITE_ERRORS,
        },
    )
    def post(self, request: Request) -> Response | HttpResponse:
        user = signed_in(request)
        data = DocumentCreateSerializer.from_request(request).validated()
        if not allow_attempt("documents:create", client_ip(request), str(user.pk)):
            return rate_error()
        with transaction.atomic():
            workspace = workspace_for(user, lock=True)
            require_room_for_node(workspace)
            folder = scoped_folder(workspace, data.get("folderId"))
            document_id = uuid4()
            document = Document.objects.create(
                id=document_id,
                workspace=workspace,
                folder=folder,
                title=data["title"],
                shard_id=shard_for(document_id),
            )
        return Response(OwnedDocumentSerializer(document).data, status=201)


def readable_document(user: User, document_id: UUID) -> Response:
    grant = DocumentPermission.objects.filter(document_id=OuterRef("pk"), user=user)
    scope = (
        Document.objects.annotate(grant_role=Subquery(grant.values("role")))
        .filter(id=document_id)
        .filter(Q(workspace__owner=user) | Q(grant_role__isnull=False))
    )
    row = scope.values(
        "id",
        "title",
        "folder_id",
        "committed_seq",
        "access_version",
        "workspace__owner_id",
        "grant_role",
    ).first()
    if row is None:
        raise missing()
    if row["workspace__owner_id"] == user.pk:
        return Response(OwnedDocumentSerializer(row).data)
    return Response(SharedDocumentSerializer(dict(row, role=row["grant_role"])).data)


class DocumentDetail(WorkspaceAPIView):
    @extend_schema(
        responses={
            200: PolymorphicProxySerializer(
                component_name="DocumentDetail",
                serializers=[OwnedDocumentSerializer, SharedDocumentSerializer],
                resource_type_field_name=None,
            ),
            404: ErrorSerializer,
            **READ_ERRORS,
        },
    )
    def get(self, request: Request, document_id: UUID) -> Response:
        return readable_document(signed_in(request), document_id)

    @extend_schema(
        parameters=[CSRF_HEADER],
        request=DocumentPatchSerializer,
        responses={200: OwnedDocumentSerializer, 404: ErrorSerializer, **WRITE_ERRORS},
        description=(
            "Supply title, folderId, or both. A null folderId moves the document to the root."
        ),
    )
    def patch(self, request: Request, document_id: UUID) -> Response:
        user = signed_in(request)
        body = DocumentPatchSerializer.from_request(request)
        with transaction.atomic():
            workspace = workspace_for(user, lock=True)
            document = scoped_document(
                Document.objects.filter(workspace=workspace).select_for_update(), document_id
            )
            if "folderId" in body.initial_data:
                folder_id = cast(UUID | None, body.validated_field("folderId"))
                document.folder = scoped_folder(workspace, folder_id)
            if "title" in body.initial_data:
                document.title = cast(str, body.validated_field("title"))
            document.save(update_fields=["folder", "title", "updated_at"])
        return Response(OwnedDocumentSerializer(document).data)

    @extend_schema(
        parameters=[CSRF_HEADER],
        responses={204: None, 404: ErrorSerializer, **WRITE_ERRORS},
    )
    def delete(self, request: Request, document_id: UUID) -> Response:
        user = signed_in(request)
        with transaction.atomic():
            workspace = workspace_for(user, lock=True)
            document = scoped_document(
                Document.objects.filter(workspace=workspace).select_for_update(), document_id
            )
            document.delete()
            invalidate_on_commit(document_id)
        return Response(status=204)


class SharedDocuments(WorkspaceAPIView):
    @extend_schema(
        parameters=PAGE_PARAMETERS,
        responses={200: SharedListSerializer, 400: ErrorSerializer, **READ_ERRORS},
    )
    def get(self, request: Request) -> Response:
        user = signed_in(request)
        cursor, limit = page_query(request)
        grants = DocumentPermission.objects.filter(user=user)
        if cursor is not None:
            grants = grants.filter(document_id__gt=cursor)
        page = list(
            grants.select_related("document__workspace__owner").order_by("document_id")[: limit + 1]
        )
        return Response(
            SharedListSerializer(
                {
                    "items": page[:limit],
                    "nextCursor": page[limit - 1].document_id if len(page) > limit else None,
                }
            ).data
        )


class PermissionList(WorkspaceAPIView):
    @extend_schema(
        parameters=PAGE_PARAMETERS,
        responses={
            200: GrantListSerializer,
            400: ErrorSerializer,
            404: ErrorSerializer,
            **READ_ERRORS,
        },
    )
    def get(self, request: Request, document_id: UUID) -> Response:
        user = signed_in(request)
        cursor, limit = page_query(request)
        document = scoped_document(Document.objects.filter(workspace__owner=user), document_id)
        grants = DocumentPermission.objects.filter(document=document)
        if cursor is not None:
            grants = grants.filter(user_id__gt=cursor)
        page = list(grants.select_related("user").order_by("user_id")[: limit + 1])
        return Response(
            GrantListSerializer(
                {
                    "items": page[:limit],
                    "nextCursor": page[limit - 1].user_id if len(page) > limit else None,
                }
            ).data
        )


class PermissionDetail(WorkspaceAPIView):
    @extend_schema(
        parameters=[CSRF_HEADER],
        request=GrantWriteSerializer,
        responses={
            200: GrantSerializer,
            201: GrantSerializer,
            404: ErrorSerializer,
            409: ErrorSerializer,
            **WRITE_ERRORS,
        },
    )
    def put(self, request: Request, document_id: UUID, user_id: UUID) -> Response:
        user = signed_in(request)
        role = GrantWriteSerializer.from_request(request).validated()["role"]
        with transaction.atomic():
            document = scoped_document(
                Document.objects.filter(workspace__owner=user).select_for_update(of=("self",)),
                document_id,
            )
            if user_id == user.pk:
                raise conflict()
            grantee = User.objects.filter(id=user_id, is_active=True).first()
            if grantee is None:
                raise missing()
            grant = DocumentPermission.objects.filter(document=document, user_id=user_id).first()
            if grant is None:
                grant = DocumentPermission.objects.create(
                    document=document, user=grantee, role=role
                )
                record_access_change(document)
                return Response(GrantSerializer(grant).data, status=201)
            if grant.role != role:
                grant.role = role
                grant.save(update_fields=["role"])
                record_access_change(document)
        return Response(GrantSerializer(grant).data)

    @extend_schema(
        parameters=[CSRF_HEADER],
        responses={204: None, 404: ErrorSerializer, **WRITE_ERRORS},
    )
    def delete(self, request: Request, document_id: UUID, user_id: UUID) -> Response:
        user = signed_in(request)
        with transaction.atomic():
            document = scoped_document(
                Document.objects.filter(workspace__owner=user).select_for_update(of=("self",)),
                document_id,
            )
            if DocumentPermission.objects.filter(document=document, user_id=user_id).delete()[0]:
                record_access_change(document)
        return Response(status=204)


class UserLookup(WorkspaceAPIView):
    @extend_schema(
        parameters=[
            OpenApiParameter("username", str, required=True, description="Exact username.")
        ],
        responses={
            200: UserLookupSerializer,
            400: ErrorSerializer,
            404: ErrorSerializer,
            429: ErrorSerializer,
            **READ_ERRORS,
        },
    )
    def get(self, request: Request) -> Response | HttpResponse:
        user = signed_in(request)
        if not allow_attempt("users:lookup", client_ip(request), str(user.pk)):
            return rate_error()
        query = request.query_params
        names = query.getlist("username")
        if set(query) != {"username"} or len(names) != 1 or len(names[0]) > 512:
            raise invalid_request()
        username = normalize_identifier(names[0])
        if not username or len(username) > 150:
            raise invalid_request()
        try:
            UnicodeUsernameValidator()(username)
        except ValidationError:
            raise invalid_request() from None
        match = User.objects.filter(username=username, is_active=True).first()
        if match is None:
            raise missing()
        return Response(UserLookupSerializer(match).data)
