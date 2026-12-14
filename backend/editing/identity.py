"""Editing identities are signed for one document, user and browser tab."""

import re
from dataclasses import dataclass, field
from datetime import timedelta
from hashlib import sha256
from secrets import token_hex
from uuid import UUID, uuid4

from django.conf import settings
from django.core.signing import BadSignature, TimestampSigner
from django.views.decorators.debug import sensitive_variables

from accounts.throttle import allow_attempt
from documents.models import Document

from .permissions import document_role

IDENTITY_LIFETIME = timedelta(days=7)
CREDENTIAL_PATTERN = re.compile(r"[!-~]{1,1024}")


class EditingAccessDenied(Exception):
    """The document or editing identity is unavailable to this user."""


class IdentityRateLimited(Exception):
    """Editing identities are issued at a bounded rate."""


@dataclass(frozen=True)
class IssuedIdentity:
    client_id: UUID
    credential: str = field(repr=False)


@dataclass(frozen=True)
class VerifiedIdentity:
    document_id: UUID
    user_id: UUID
    client_id: UUID
    credential_hash: bytes = field(repr=False)


def _signer() -> TimestampSigner:
    return TimestampSigner(
        key=settings.EDITING_SIGNING_KEY,
        fallback_keys=settings.EDITING_SIGNING_KEY_FALLBACKS,
        salt="rebase.editing-identity.v2",
    )


def issue_identity(document_id: UUID, user_id: UUID, ip: str) -> IssuedIdentity | None:
    """Issue a tab credential on authorized hello, or no identity for a viewer."""
    document = Document.objects.filter(pk=document_id).first()
    if document is None or document.quarantined_at is not None:
        raise EditingAccessDenied()
    role = document_role(document, user_id)
    if role is None:
        raise EditingAccessDenied()
    if role == "viewer":
        return None
    if not allow_attempt("editing:issue", ip, str(user_id)):
        raise IdentityRateLimited()
    client_id = uuid4()
    credential = _signer().sign_object(
        {
            "documentId": str(document_id),
            "userId": str(user_id),
            "clientId": str(client_id),
            "nonce": token_hex(32),
        }
    )
    return IssuedIdentity(client_id, credential)


@sensitive_variables("credential", "payload")
def verify_identity(
    document_id: UUID, user_id: UUID, client_id: UUID, credential: str
) -> VerifiedIdentity:
    if not CREDENTIAL_PATTERN.fullmatch(credential):
        raise EditingAccessDenied()
    try:
        payload = _signer().unsign_object(credential, max_age=IDENTITY_LIFETIME)
    except (BadSignature, ValueError, TypeError, OverflowError):
        raise EditingAccessDenied() from None
    if (
        not isinstance(payload, dict)
        or payload.keys() != {"documentId", "userId", "clientId", "nonce"}
        or payload["documentId"] != str(document_id)
        or payload["userId"] != str(user_id)
        or payload["clientId"] != str(client_id)
        or not isinstance(payload["nonce"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", payload["nonce"])
    ):
        raise EditingAccessDenied()
    return VerifiedIdentity(
        document_id, user_id, client_id, sha256(credential.encode("ascii")).digest()
    )
