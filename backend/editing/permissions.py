from typing import Literal
from uuid import UUID

from accounts.models import User, Workspace
from documents.models import Document, DocumentPermission

type DocumentRole = Literal["owner", "editor", "viewer"]


def document_role(document: Document, user_id: UUID) -> DocumentRole | None:
    if not User.objects.filter(pk=user_id, is_active=True).exists():
        return None
    if Workspace.objects.filter(pk=document.workspace_id, owner_id=user_id).exists():
        return "owner"
    role = (
        DocumentPermission.objects.filter(document=document, user_id=user_id)
        .values_list("role", flat=True)
        .first()
    )
    if role == "editor" or role == "viewer":
        return role
    return None
