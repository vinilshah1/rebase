import json
import logging
from uuid import UUID

from django.conf import settings
from django.db import transaction
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

from .models import MAX_WIRE_INTEGER, Document
from .tree import conflict

logger = logging.getLogger(__name__)
ACCESS_PREFIX = "rebase:v2:access:"


def _publish_access_hint(document_id: UUID) -> None:
    try:
        with Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
            settings.VALKEY_URL,
            socket_connect_timeout=0.25,
            socket_timeout=0.25,
            retry=Retry(NoBackoff(), 0),
        ) as client:
            client.publish(  # pyright: ignore[reportUnknownMemberType]
                f"{ACCESS_PREFIX}{document_id}", json.dumps({"documentId": str(document_id)})
            )
    except (RedisError, OSError, ValueError):
        logger.warning("Document access hint could not be sent")


def invalidate_on_commit(document_id: UUID) -> None:
    transaction.on_commit(lambda: _publish_access_hint(document_id))


def record_access_change(document: Document) -> None:
    if document.access_version >= MAX_WIRE_INTEGER:
        raise conflict()
    document.access_version += 1
    document.save(update_fields=["access_version"])
    invalidate_on_commit(document.pk)
