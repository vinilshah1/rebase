from unicodedata import category
from uuid import UUID, uuid4

from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, OuterRef, Q, Subquery, Value
from django.http import HttpRequest, HttpResponse, JsonResponse

from accounts.models import User, normalize_identifier
from accounts.throttle import allow_attempt
from core.http import ApiError, client_ip, endpoint, json_object, rate_error
from sequencing.shards import shard_for

from .access import invalidate_on_commit, record_access_change
from .models import Document, DocumentPermission, Folder, GrantRole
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


def invalid() -> ApiError:
    return ApiError("invalid_request", "Check the request details.", 400)


def signed_in(request: HttpRequest) -> User:
    user = request.user
    if not isinstance(user, User) or not user.is_active:
        raise ApiError("unauthenticated", "Sign-in required.", 401)
    return user


def body(
    request: HttpRequest, *, required: set[str], optional: set[str] | None = None
) -> dict[str, object]:
    data = json_object(request)
    if not data or not required <= data.keys() <= required | (optional or set()):
        raise invalid()
    return data


def label(value: object) -> str:
    if not isinstance(value, str) or any(category(char) in {"Cc", "Cs"} for char in value):
        raise invalid()
    name = value.strip()
    if not 1 <= len(name) <= 200:
        raise invalid()
    return name


def identifier(value: object) -> UUID | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) != 36:
        raise invalid()
    try:
        result = UUID(value)
    except ValueError:
        raise invalid() from None
    if str(result) != value:
        raise invalid()
    return result


def uuid_json(value: UUID | None) -> str | None:
    return str(value) if value is not None else None


def page_query(request: HttpRequest) -> tuple[UUID | None, int]:
    if request.GET.keys() - {"cursor", "limit"} or any(
        len(values) != 1 for _, values in request.GET.lists()
    ):
        raise invalid()
    size = request.GET.get("limit", str(DEFAULT_PAGE_SIZE))
    if not size.isascii() or not size.isdecimal() or len(size) > 3:
        raise invalid()
    limit = int(size)
    if not 1 <= limit <= MAX_PAGE_SIZE:
        raise invalid()
    return identifier(request.GET.get("cursor")), limit


def folder_json(folder: Folder) -> dict[str, object]:
    return {"id": str(folder.pk), "name": folder.name, "parentId": uuid_json(folder.parent_id)}


def document_json(document: Document, role: str) -> dict[str, object]:
    result: dict[str, object] = {
        "id": str(document.pk),
        "title": document.title,
        "role": role,
        "committedSeq": document.committed_seq,
        "accessVersion": document.access_version,
    }
    if role == "owner":
        result["folderId"] = uuid_json(document.folder_id)
    return result


@endpoint("GET")
def tree(request: HttpRequest) -> JsonResponse:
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
    return JsonResponse(
        {
            "workspaceId": str(workspace.pk),
            "folders": [
                {"id": str(node_id), "name": name, "parentId": uuid_json(parent)}
                for node_id, name, parent, is_folder in nodes
                if is_folder
            ],
            "documents": [
                {"id": str(node_id), "title": name, "folderId": uuid_json(parent)}
                for node_id, name, parent, is_folder in nodes
                if not is_folder
            ],
        }
    )


@endpoint("POST")
def create_folder(request: HttpRequest) -> JsonResponse:
    user = signed_in(request)
    data = body(request, required={"name"}, optional={"parentId"})
    name, parent_id = label(data["name"]), identifier(data.get("parentId"))
    with transaction.atomic():
        workspace = workspace_for(user, lock=True)
        require_room_for_node(workspace)
        parent = scoped_folder(workspace, parent_id)
        check_folder_location(workspace, parent)
        folder = Folder.objects.create(workspace=workspace, parent=parent, name=name)
    return JsonResponse(folder_json(folder), status=201)


@endpoint("PATCH", "DELETE")
def folder_detail(request: HttpRequest, folder_id: UUID) -> HttpResponse:
    user = signed_in(request)
    data = (
        body(request, required=set(), optional={"name", "parentId"})
        if request.method == "PATCH"
        else {}
    )
    with transaction.atomic():
        workspace = workspace_for(user, lock=True)
        folder = scoped_folder(workspace, folder_id)
        assert folder is not None
        if request.method == "DELETE":
            if (
                Folder.objects.filter(parent=folder).exists()
                or Document.objects.filter(folder=folder).exists()
            ):
                raise conflict()
            folder.delete()
            return HttpResponse(status=204)
        if "parentId" in data:
            parent = scoped_folder(workspace, identifier(data["parentId"]))
            check_folder_location(workspace, parent, folder)
            folder.parent = parent
        if "name" in data:
            folder.name = label(data["name"])
        folder.save(update_fields=["name", "parent", "updated_at"])
    return JsonResponse(folder_json(folder))


@endpoint("POST")
def create_document(request: HttpRequest) -> JsonResponse:
    user = signed_in(request)
    data = body(request, required={"title"}, optional={"folderId"})
    title, folder_id = label(data["title"]), identifier(data.get("folderId"))
    if not allow_attempt("documents:create", client_ip(request), str(user.pk)):
        return rate_error()
    with transaction.atomic():
        workspace = workspace_for(user, lock=True)
        require_room_for_node(workspace)
        folder = scoped_folder(workspace, folder_id)
        document_id = uuid4()
        document = Document.objects.create(
            id=document_id,
            workspace=workspace,
            folder=folder,
            title=title,
            shard_id=shard_for(document_id),
        )
    return JsonResponse(document_json(document, "owner"), status=201)


def readable_document(user: User, document_id: UUID) -> JsonResponse:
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
    role = "owner" if row["workspace__owner_id"] == user.pk else row["grant_role"]
    result = {
        "id": str(row["id"]),
        "title": row["title"],
        "committedSeq": row["committed_seq"],
        "accessVersion": row["access_version"],
        "role": role,
    }
    if role == "owner":
        result["folderId"] = uuid_json(row["folder_id"])
    return JsonResponse(result)


@endpoint("GET", "PATCH", "DELETE")
def document_detail(request: HttpRequest, document_id: UUID) -> HttpResponse:
    user = signed_in(request)
    if request.method == "GET":
        return readable_document(user, document_id)
    data = (
        body(request, required=set(), optional={"title", "folderId"})
        if request.method == "PATCH"
        else {}
    )
    with transaction.atomic():
        workspace = workspace_for(user, lock=True)
        document = scoped_document(
            Document.objects.filter(workspace=workspace).select_for_update(), document_id
        )
        if request.method == "DELETE":
            document.delete()
            invalidate_on_commit(document_id)
            return HttpResponse(status=204)
        if "folderId" in data:
            document.folder = scoped_folder(workspace, identifier(data["folderId"]))
        if "title" in data:
            document.title = label(data["title"])
        document.save(update_fields=["folder", "title", "updated_at"])
    return JsonResponse(document_json(document, "owner"))


@endpoint("GET")
def shared_documents(request: HttpRequest) -> JsonResponse:
    user = signed_in(request)
    cursor, limit = page_query(request)
    grants = DocumentPermission.objects.filter(user=user)
    if cursor is not None:
        grants = grants.filter(document_id__gt=cursor)
    page = list(
        grants.select_related("document__workspace__owner").order_by("document_id")[: limit + 1]
    )
    return JsonResponse(
        {
            "items": [
                {
                    "id": str(grant.document_id),
                    "title": grant.document.title,
                    "role": grant.role,
                    "ownerUsername": grant.document.workspace.owner.username,
                }
                for grant in page[:limit]
            ],
            "nextCursor": str(page[limit - 1].document_id) if len(page) > limit else None,
        }
    )


@endpoint("GET")
def permissions(request: HttpRequest, document_id: UUID) -> JsonResponse:
    user = signed_in(request)
    cursor, limit = page_query(request)
    document = scoped_document(Document.objects.filter(workspace__owner=user), document_id)
    grants = DocumentPermission.objects.filter(document=document)
    if cursor is not None:
        grants = grants.filter(user_id__gt=cursor)
    page = list(grants.select_related("user").order_by("user_id")[: limit + 1])
    return JsonResponse(
        {
            "items": [
                {"userId": str(grant.user_id), "username": grant.user.username, "role": grant.role}
                for grant in page[:limit]
            ],
            "nextCursor": str(page[limit - 1].user_id) if len(page) > limit else None,
        }
    )


@endpoint("PUT", "DELETE")
def permission_detail(request: HttpRequest, document_id: UUID, user_id: UUID) -> HttpResponse:
    user = signed_in(request)
    role = body(request, required={"role"})["role"] if request.method == "PUT" else None
    if request.method == "PUT" and role not in GrantRole.values:
        raise invalid()
    with transaction.atomic():
        document = scoped_document(
            Document.objects.filter(workspace__owner=user).select_for_update(of=("self",)),
            document_id,
        )
        grants = DocumentPermission.objects.filter(document=document, user_id=user_id)
        if request.method == "DELETE":
            if grants.delete()[0]:
                record_access_change(document)
            return HttpResponse(status=204)

        if user_id == user.pk:
            raise conflict()
        grantee = User.objects.filter(id=user_id, is_active=True).first()
        if grantee is None:
            raise missing()
        grant = grants.first()
        if grant is None:
            DocumentPermission.objects.create(document=document, user=grantee, role=role)
            record_access_change(document)
            return JsonResponse({"userId": str(user_id), "role": role}, status=201)
        if grant.role != role:
            grant.role = str(role)
            grant.save(update_fields=["role"])
            record_access_change(document)
    return JsonResponse({"userId": str(user_id), "role": role})


@endpoint("GET")
def lookup_user(request: HttpRequest) -> JsonResponse:
    user = signed_in(request)
    if not allow_attempt("users:lookup", client_ip(request), str(user.pk)):
        return rate_error()
    names = request.GET.getlist("username")
    if set(request.GET) != {"username"} or len(names) != 1 or len(names[0]) > 512:
        raise invalid()
    username = normalize_identifier(names[0])
    if not username or len(username) > 150:
        raise invalid()
    try:
        UnicodeUsernameValidator()(username)
    except ValidationError:
        raise invalid() from None
    match = User.objects.filter(username=username, is_active=True).first()
    if match is None:
        raise missing()
    return JsonResponse({"id": str(match.pk), "username": match.username})
