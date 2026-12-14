"""Compare immutable receipt identity and normalized operation content."""

from copy import deepcopy
from dataclasses import dataclass
from uuid import UUID

from django.db.models import Q

from sync.protocol import Operation, ProtocolError, decode_operation, operation_storage

from .models import DocumentOperation, EditingClient


@dataclass(frozen=True)
class PreparedOperation:
    wire: Operation
    kind: str
    metadata: dict[str, object]
    content: bytes | None

    @classmethod
    def prepare(cls, value: object) -> "PreparedOperation | None":
        try:
            wire = deepcopy(decode_operation(value))
            kind, metadata, content = operation_storage(wire)
        except ProtocolError:
            return None
        return cls(wire, kind, metadata, content)


@dataclass(frozen=True)
class ReceiptHead:
    op_id: UUID
    submission_seq: int
    operation: object


def find_receipt(client: EditingClient, op_id: UUID, ordinal: int) -> DocumentOperation | None:
    return DocumentOperation.objects.filter(
        Q(op_id=op_id) | Q(submission_seq=ordinal),
        document_id=client.document_id,
        editing_client=client,
    ).first()


def matches_receipt(
    receipt: DocumentOperation, op_id: UUID, ordinal: int, operation: PreparedOperation
) -> bool:
    return (
        receipt.op_id == op_id
        and receipt.submission_seq == ordinal
        and receipt.op_type == operation.kind
        and receipt.payload == operation.metadata
        and receipt.content_utf16 == operation.content
    )
