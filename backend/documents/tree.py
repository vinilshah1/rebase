from collections import defaultdict
from uuid import UUID

from django.db.models import QuerySet

from accounts.models import User, Workspace
from core.http import ApiError

from .models import Document, Folder

MAX_DEPTH = 32
MAX_NODES = 5000


def missing() -> ApiError:
    return ApiError("not_found", "Resource not found.", 404)


def conflict() -> ApiError:
    return ApiError("conflict", "The requested workspace change is unavailable.", 409)


def workspace_for(user: User, *, lock: bool = False) -> Workspace:
    workspaces = Workspace.objects.filter(owner=user)
    if lock:
        workspaces = workspaces.select_for_update()
    workspace = workspaces.first()
    if workspace is None:
        raise missing()
    return workspace


def scoped_folder(workspace: Workspace, folder_id: UUID | None) -> Folder | None:
    if folder_id is None:
        return None
    folder = Folder.objects.filter(id=folder_id, workspace=workspace).first()
    if folder is None:
        raise missing()
    return folder


def scoped_document(documents: QuerySet[Document], document_id: UUID) -> Document:
    document = documents.filter(id=document_id).first()
    if document is None:
        raise missing()
    return document


def require_room_for_node(workspace: Workspace) -> None:
    if (
        Folder.objects.filter(workspace=workspace).count()
        + Document.objects.filter(workspace=workspace).count()
        >= MAX_NODES
    ):
        raise conflict()


def check_folder_location(
    workspace: Workspace, destination: Folder | None, moved: Folder | None = None
) -> None:
    parents = dict(Folder.objects.filter(workspace=workspace).values_list("id", "parent_id"))
    moved_id = moved.pk if moved else None
    cursor = destination.pk if destination else None
    depth = 0
    while cursor is not None:
        depth += 1
        if cursor == moved_id or depth >= MAX_DEPTH:
            raise conflict()
        cursor = parents[cursor]

    if moved_id is None:
        return
    children: dict[UUID, list[UUID]] = defaultdict(list)
    for child, parent in parents.items():
        if parent is not None:
            children[parent].append(child)
    pending = [(moved_id, depth + 1)]
    while pending:
        folder_id, level = pending.pop()
        if level > MAX_DEPTH:
            raise conflict()
        pending.extend((child, level + 1) for child in children[folder_id])
