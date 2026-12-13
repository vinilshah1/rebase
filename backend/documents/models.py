from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from django.conf import settings
from django.db import models
from django.db.models import Q

from accounts.models import Workspace
from sequencing.models import ShardOwnership

MAX_WIRE_INTEGER = 9_007_199_254_740_991


class Folder(models.Model):
    if TYPE_CHECKING:
        parent_id: UUID | None
        workspace_id: UUID

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    workspace = models.ForeignKey(Workspace, on_delete=models.PROTECT)
    parent = models.ForeignKey("self", on_delete=models.RESTRICT, null=True)
    name = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "folders"
        indexes = [models.Index(fields=["workspace", "parent"], name="folders_workspace_parent")]
        constraints = [
            models.UniqueConstraint(fields=["workspace", "id"], name="folders_workspace_id"),
            models.CheckConstraint(condition=~Q(name=""), name="folder_name_nonempty"),
        ]


class Document(models.Model):
    if TYPE_CHECKING:
        folder_id: UUID | None
        workspace_id: UUID
        shard_id: int

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    workspace = models.ForeignKey(Workspace, on_delete=models.PROTECT)
    folder = models.ForeignKey(Folder, on_delete=models.RESTRICT, null=True)
    title = models.CharField(max_length=200)
    shard = models.ForeignKey(ShardOwnership, on_delete=models.PROTECT)
    committed_seq = models.PositiveBigIntegerField(default=0)
    quarantined_at = models.DateTimeField(null=True)
    access_version = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "documents"
        indexes = [models.Index(fields=["workspace", "folder"], name="documents_workspace_folder")]
        constraints = [
            models.CheckConstraint(condition=~Q(title=""), name="document_title_nonempty"),
            models.CheckConstraint(
                condition=Q(committed_seq__lte=MAX_WIRE_INTEGER),
                name="document_wire_committed_seq",
            ),
            models.CheckConstraint(
                condition=Q(access_version__lte=MAX_WIRE_INTEGER),
                name="document_wire_access_version",
            ),
        ]


class GrantRole(models.TextChoices):
    EDITOR = "editor"
    VIEWER = "viewer"


class DocumentPermission(models.Model):
    if TYPE_CHECKING:
        document_id: UUID
        user_id: UUID

    pk = models.CompositePrimaryKey("document_id", "user_id")
    document = models.ForeignKey(Document, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    role = models.CharField(max_length=6, choices=GrantRole)

    class Meta:
        db_table = "document_permissions"
        indexes = [
            models.Index(fields=["user", "document"], name="document_permissions_user_doc"),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(role__in=GrantRole.values), name="grant_valid_role"),
        ]
