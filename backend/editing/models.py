from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from django.db import models
from django.db.models import Q

from accounts.models import User
from documents.models import MAX_WIRE_INTEGER, Document


class EditingClient(models.Model):
    if TYPE_CHECKING:
        document_id: UUID
        user_id: UUID

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    document = models.ForeignKey(Document, on_delete=models.CASCADE)
    user = models.ForeignKey(User, on_delete=models.PROTECT)
    resume_secret_hash = models.BinaryField(max_length=32)
    last_submission_seq = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "editing_clients"
        indexes = [models.Index(fields=["document", "user"], name="editing_clients_doc_user")]
        constraints = [
            models.UniqueConstraint(
                fields=["document", "id"], name="editing_clients_document_id_unique"
            ),
            models.CheckConstraint(
                condition=Q(last_submission_seq__lte=MAX_WIRE_INTEGER),
                name="editing_client_safe_ordinal",
            ),
        ]


class DocumentBunch(models.Model):
    if TYPE_CHECKING:
        editing_client_id: UUID

    pk = models.CompositePrimaryKey("document_id", "bunch_id")
    document = models.ForeignKey(Document, on_delete=models.CASCADE)
    bunch_id = models.UUIDField()
    editing_client = models.ForeignKey(EditingClient, on_delete=models.RESTRICT)

    class Meta:
        db_table = "document_bunches"


class OperationKind(models.TextChoices):
    INSERT = "insert"
    DELETE = "delete"


class DocumentOperation(models.Model):
    if TYPE_CHECKING:
        editing_client_id: UUID

    # This row is also the durable receipt for the operation.
    pk = models.CompositePrimaryKey("document_id", "seq")
    document = models.ForeignKey(Document, on_delete=models.CASCADE)
    seq = models.PositiveBigIntegerField()
    editing_client = models.ForeignKey(EditingClient, on_delete=models.RESTRICT)
    op_id = models.UUIDField()
    submission_seq = models.PositiveBigIntegerField()
    op_type = models.CharField(max_length=6, choices=OperationKind)
    payload = models.JSONField()
    content_utf16 = models.BinaryField(null=True)
    committed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "document_operations"
        constraints = [
            models.UniqueConstraint(
                fields=["document", "editing_client", "op_id"], name="operations_unique_op_id"
            ),
            models.UniqueConstraint(
                fields=["document", "editing_client", "submission_seq"],
                name="operations_unique_client_ordinal",
            ),
            models.CheckConstraint(
                condition=Q(seq__range=(1, MAX_WIRE_INTEGER)),
                name="operation_safe_sequence",
            ),
            models.CheckConstraint(
                condition=Q(submission_seq__range=(1, MAX_WIRE_INTEGER)),
                name="operation_safe_ordinal",
            ),
            models.CheckConstraint(
                condition=(
                    Q(op_type=OperationKind.INSERT, content_utf16__isnull=False)
                    | Q(op_type=OperationKind.DELETE, content_utf16__isnull=True)
                ),
                name="operation_kind_content",
            ),
        ]


class DocumentSnapshot(models.Model):
    pk = models.CompositePrimaryKey("document_id", "seq")
    document = models.ForeignKey(Document, on_delete=models.CASCADE)
    seq = models.PositiveBigIntegerField()
    text_utf16 = models.BinaryField(blank=True)
    id_list_state = models.JSONField()
    format_version = models.PositiveSmallIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "document_snapshots"
        constraints = [
            models.CheckConstraint(
                condition=Q(seq__lte=MAX_WIRE_INTEGER), name="snapshot_safe_sequence"
            ),
            models.CheckConstraint(condition=Q(format_version=1), name="snapshot_format_version"),
        ]
