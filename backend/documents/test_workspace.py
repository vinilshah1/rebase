import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import TYPE_CHECKING, cast
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from django.apps import apps
from django.conf import settings
from django.db import IntegrityError, OperationalError, connections, transaction
from django.db.models import QuerySet
from django.test import Client
from redis import Redis

if not apps.is_installed("documents"):
    pytest.skip("Requires production PostgreSQL and Valkey settings", allow_module_level=True)

from accounts import throttle  # noqa: E402
from accounts.models import User, Workspace  # noqa: E402
from documents import views  # noqa: E402
from sequencing.models import SequencerWorker, ShardOwnership, ShardPlan  # noqa: E402
from sequencing.shards import shard_for  # noqa: E402

from .models import Document, DocumentPermission, Folder  # noqa: E402

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.django_db(transaction=True, serialized_rollback=True)
API = "/api/v1/"


@pytest.fixture(autouse=True)
def reset_limits() -> None:
    throttle._buckets.clear()  # pyright: ignore[reportPrivateUsage]


def account(username: str, *, active: bool = True) -> tuple[User, Workspace]:
    user = User.objects.create(
        username=username, email=f"{username}@example.test", is_active=active
    )
    return user, Workspace.objects.create(owner=user, name="Personal")


def browser(user: User | None = None) -> Client:
    client = Client(
        enforce_csrf_checks=True,
        HTTP_HOST=settings.TURNSTILE_HOSTNAME,
        REMOTE_ADDR="192.0.2.1",
    )
    if user is not None:
        client.force_login(user)
    client.get(API + "auth/csrf", secure=True)
    return client


def request(
    client: Client, method: str, route: str, data: dict[str, object] | None = None
) -> "_MonkeyPatchedWSGIResponse":
    csrf = client.cookies[settings.CSRF_COOKIE_NAME].value
    return client.generic(
        method,
        API + route,
        data=json.dumps(data) if data is not None else "",
        content_type="application/json",
        secure=True,
        headers={"Origin": settings.PUBLIC_ORIGIN, "X-CSRFToken": csrf},
    )


def make_document(workspace: Workspace, title: str = "Document") -> Document:
    document_id = uuid4()
    return Document.objects.create(
        id=document_id, workspace=workspace, shard_id=shard_for(document_id), title=title
    )


def test_seeded_shards_and_database_constraints() -> None:
    assert list(ShardOwnership.objects.order_by("shard_id").values_list("shard_id", flat=True)) == (
        list(range(64))
    )
    assert ShardOwnership.objects.filter(unowned_since__isnull=False).count() == 64
    assert ShardPlan.objects.get().generation == 0

    owner, workspace = account("alice")
    guest, foreign = account("bob")
    parent = Folder.objects.create(workspace=foreign, name="Other workspace")
    document = make_document(workspace)
    DocumentPermission.objects.create(document=document, user=guest, role="viewer")
    worker = SequencerWorker.objects.create()

    with pytest.raises(IntegrityError), transaction.atomic():
        Folder.objects.create(workspace=workspace, parent=parent, name="Invalid")

    with pytest.raises(IntegrityError), transaction.atomic():
        Document.objects.filter(pk=document.pk).update(folder=parent)

    with pytest.raises(IntegrityError), transaction.atomic():
        Document.objects.filter(pk=document.pk).update(shard_id=(document.shard_id + 1) % 64)

    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentPermission.objects.create(document=document, user=guest, role="editor")

    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentPermission.objects.create(document=document, user=owner, role="bad")

    with pytest.raises(IntegrityError), transaction.atomic():
        ShardOwnership.objects.filter(pk=0).update(owner=worker)

    with pytest.raises(IntegrityError), transaction.atomic():
        ShardOwnership.objects.create(shard_id=64)

    with pytest.raises(IntegrityError), transaction.atomic():
        ShardPlan.objects.create(id=2)


def test_tree_order_scope_metadata_and_crud() -> None:
    owner, workspace = account("alice")
    _, foreign = account("bob")
    foreign_folder = Folder.objects.create(workspace=foreign, name="Private")
    client = browser(owner)
    z = request(client, "POST", "folders", {"name": " Zebra "}).json()
    a = request(client, "POST", "folders", {"name": "alpha"}).json()
    child = request(client, "POST", "folders", {"name": "alpha", "parentId": a["id"]}).json()
    created = request(client, "POST", "documents", {"title": " Markdown ", "folderId": a["id"]})
    assert created.status_code == 201
    document = created.json()
    assert document["title"] == "Markdown"
    persisted = Document.objects.get(pk=document["id"])
    assert persisted.shard_id == shard_for(UUID(document["id"]))
    assert persisted.workspace == workspace
    assert document["committedSeq"] == document["accessVersion"] == 0

    result = request(client, "GET", "workspace/tree").json()
    assert result["workspaceId"] == str(workspace.pk)
    assert [folder["id"] for folder in result["folders"]] == sorted([a["id"], child["id"]]) + [
        z["id"]
    ]
    assert result["documents"] == [{"id": document["id"], "title": "Markdown", "folderId": a["id"]}]
    assert "Private" not in str(result)
    assert request(client, "DELETE", f"folders/{a['id']}").status_code == 409
    assert (
        request(client, "PATCH", f"folders/{a['id']}", {"parentId": child["id"]}).status_code == 409
    )
    assert (
        request(
            client, "PATCH", f"folders/{a['id']}", {"parentId": str(foreign_folder.pk)}
        ).status_code
        == 404
    )
    assert (
        request(
            client, "PATCH", f"documents/{document['id']}", {"folderId": str(foreign_folder.pk)}
        ).status_code
        == 404
    )
    moved = request(
        client, "PATCH", f"documents/{document['id']}", {"folderId": None, "title": " Renamed "}
    )
    assert moved.status_code == 200
    assert moved.json()["folderId"] is None
    assert moved.json()["title"] == "Renamed"
    assert request(client, "DELETE", f"folders/{child['id']}").status_code == 204
    assert request(client, "DELETE", f"folders/{a['id']}").status_code == 204


def test_workspace_http_policy() -> None:
    owner, _ = account("alice")
    client = browser(owner)
    origin = settings.PUBLIC_ORIGIN
    token = client.cookies[settings.CSRF_COOKIE_NAME].value
    url = API + "folders"

    without_token = client.post(
        url, {"name": "Folder"}, "application/json", secure=True, headers={"Origin": origin}
    )
    wrong_origin = client.post(
        url,
        {"name": "Folder"},
        "application/json",
        secure=True,
        headers={"Origin": "https://foreign.example", "X-CSRFToken": token},
    )
    for response in (without_token, wrong_origin):
        assert response.status_code == 403
        assert response.json() == {"code": "csrf_failed", "message": "Request verification failed."}
        assert "no-store" in response["Cache-Control"]

    anonymous = browser()
    assert (
        anonymous.post(
            url, {}, "application/json", secure=True, headers={"Origin": origin}
        ).status_code
        == 403
    )
    unauthenticated = request(anonymous, "POST", "folders", {"name": "Folder"})
    assert unauthenticated.status_code == 401
    assert unauthenticated.json() == {"code": "unauthenticated", "message": "Sign-in required."}

    for method in ("HEAD", "OPTIONS"):
        response = request(client, method, "folders")
        assert response.status_code == 405
        assert response["Allow"] == "POST"
    response = client.get(
        API + "workspace/tree?format=html", secure=True, headers={"Accept": "text/html"}
    )
    assert response.status_code == 200
    assert response["Content-Type"] == "application/json"
    assert "no-store" in response["Cache-Control"]


def test_workspace_body_size_and_strict_patch() -> None:
    owner, workspace = account("alice")
    folder = Folder.objects.create(workspace=workspace, name="Nested")
    document = make_document(workspace)
    document.folder = folder
    document.save(update_fields=["folder"])
    client = browser(owner)
    route = f"documents/{document.pk}"
    headers = {
        "Origin": settings.PUBLIC_ORIGIN,
        "X-CSRFToken": client.cookies[settings.CSRF_COOKIE_NAME].value,
    }
    body = b'{"title":"Updated"}'.ljust(8192)
    accepted = client.patch(API + route, body, "application/json", secure=True, headers=headers)
    assert accepted.status_code == 200
    assert accepted.json()["folderId"] == str(folder.pk)
    assert accepted.json()["title"] == "Updated"

    for invalid, media_type in (
        (body + b" ", "application/json"),
        (b'{"title":1}', "application/json"),
        (b'{"title":"Trailing\\n"}', "application/json"),
        (b'{"title":"Updated"}', "text/plain"),
        (b'{"title":"Updated","extra":true}', "application/json"),
        (b"[]", "application/json"),
        (b"{}", "application/json"),
        (b'{"title":', "application/json"),
    ):
        response = client.patch(API + route, invalid, media_type, secure=True, headers=headers)
        assert response.status_code == 400
        assert response.json()["code"] == "invalid_request"

    missing_destination = str(uuid4())
    assert (
        request(client, "PATCH", route, {"title": 1, "folderId": missing_destination}).status_code
        == 404
    )
    assert (
        request(
            client, "PATCH", f"folders/{folder.pk}", {"name": 1, "parentId": missing_destination}
        ).status_code
        == 404
    )

    response = request(client, "PATCH", route, {"folderId": None})
    assert response.status_code == 200
    assert response.json()["folderId"] is None
    assert response.json()["title"] == "Updated"


@pytest.mark.parametrize("value", ["  ", "x\u0000", "x\u0085", "x\ud800", "x" * 201])
def test_invalid_metadata_rejected(value: str) -> None:
    owner, _ = account("alice")
    client = browser(owner)
    assert request(client, "POST", "folders", {"name": value}).status_code == 400
    assert request(client, "POST", "documents", {"title": value}).status_code == 400


def test_depth_cap_applies_to_the_entire_moved_subtree() -> None:
    owner, workspace = account("alice")
    client = browser(owner)
    current: Folder | None = None
    for depth in range(32):
        if depth == 31:
            assert current is not None
            response = request(
                client, "POST", "folders", {"name": "at limit", "parentId": str(current.pk)}
            )
            assert response.status_code == 201
            current = Folder.objects.get(pk=response.json()["id"])
        else:
            current = Folder.objects.create(workspace=workspace, parent=current, name=str(depth))
    assert current is not None
    too_deep = request(client, "POST", "folders", {"name": "too deep", "parentId": str(current.pk)})
    assert too_deep.status_code == 409
    destination = current.parent
    assert destination is not None
    branch = Folder.objects.create(workspace=workspace, name="Branch")
    Folder.objects.create(workspace=workspace, parent=branch, name="Child")
    assert (
        request(
            client, "PATCH", f"folders/{branch.pk}", {"parentId": str(destination.pk)}
        ).status_code
        == 409
    )
    branch.refresh_from_db()
    assert branch.parent_id is None


def test_workspace_cap_counts_folders_and_documents() -> None:
    owner, workspace = account("alice")
    Folder.objects.bulk_create(
        [Folder(workspace=workspace, name=f"Folder {index}") for index in range(4999)]
    )
    client = browser(owner)
    assert request(client, "POST", "documents", {"title": "Last node"}).status_code == 201
    assert request(client, "POST", "folders", {"name": "Too many"}).status_code == 409
    assert request(client, "POST", "documents", {"title": "Too many"}).status_code == 409
    tree = request(client, "GET", "workspace/tree").json()
    assert len(tree["folders"]) + len(tree["documents"]) == 5000


def test_document_role_matrix_and_access_version() -> None:
    owner, workspace = account("owner")
    editor, _ = account("editor")
    viewer, _ = account("viewer")
    stranger, _ = account("stranger")
    disabled, _ = account("disabled", active=False)
    document = make_document(workspace)
    folder = Folder.objects.create(workspace=workspace, name="Hidden location")
    Document.objects.filter(pk=document.pk).update(folder=folder)
    detail = f"documents/{document.pk}"
    client = browser(owner)
    assert request(browser(), "GET", detail).status_code == 401
    hidden = request(browser(stranger), "GET", detail)
    absent = request(browser(stranger), "GET", f"documents/{uuid4()}")
    assert hidden.status_code == absent.status_code == 404
    assert hidden.json() == absent.json()
    with patch("documents.access._publish_access_hint") as invalidate:
        for grantee, role in ((editor, "editor"), (viewer, "viewer")):
            target = f"{detail}/permissions/{grantee.pk}"
            assert request(client, "PUT", target, {"role": role}).status_code == 201
            grant_client = browser(grantee)
            metadata = request(grant_client, "GET", detail).json()
            assert metadata["role"] == role
            assert "folderId" not in metadata and "workspaceId" not in metadata
            assert request(grant_client, "PATCH", detail, {"title": "Denied"}).status_code == 404
            assert request(grant_client, "DELETE", detail).status_code == 404
            assert request(grant_client, "GET", f"{detail}/permissions").status_code == 404
            assert request(grant_client, "PUT", target, {"role": "editor"}).status_code == 404
            assert request(grant_client, "DELETE", target).status_code == 404
        assert invalidate.call_count == 2
        assert (
            request(
                client, "PUT", f"{detail}/permissions/{owner.pk}", {"role": "viewer"}
            ).status_code
            == 409
        )
        assert (
            request(
                client, "PUT", f"{detail}/permissions/{disabled.pk}", {"role": "viewer"}
            ).status_code
            == 404
        )
        target = f"{detail}/permissions/{editor.pk}"
        assert request(client, "PUT", target, {"role": "editor"}).status_code == 200
        assert invalidate.call_count == 2
        assert request(client, "PUT", target, {"role": "viewer"}).status_code == 200
        assert request(client, "DELETE", target).status_code == 204
        assert request(client, "DELETE", target).status_code == 204
        assert invalidate.call_count == 4
        metadata = request(client, "GET", detail).json()
        assert metadata["accessVersion"] == 4
        assert metadata["folderId"] == str(folder.pk)
        assert request(browser(editor), "GET", detail).status_code == 404


def test_shared_and_permission_pagination_and_exact_lookup() -> None:
    owner, workspace = account("owner")
    guest, _ = account("bob")
    third, _ = account("bobby")
    account("blocked", active=False)
    documents = [make_document(workspace, name) for name in ["Z", "A", "B"]]
    for document in documents:
        DocumentPermission.objects.create(document=document, user=guest, role="viewer")
    original = documents[0]
    DocumentPermission.objects.create(document=original, user=third, role="editor")

    guest_browser = browser(guest)
    first = request(guest_browser, "GET", "documents/shared?limit=2").json()
    assert len(first["items"]) == 2 and first["nextCursor"]
    second = request(
        guest_browser, "GET", f"documents/shared?limit=2&cursor={first['nextCursor']}"
    ).json()
    assert [item["id"] for item in first["items"] + second["items"]] == sorted(
        str(document.pk) for document in documents
    )
    assert second["nextCursor"] is None
    assert set(first["items"][0]) == {"id", "title", "role", "ownerUsername"}
    assert first["items"][0]["ownerUsername"] == "owner"
    assert request(guest_browser, "GET", "documents/shared?limit=101").status_code == 400

    own_browser = browser(owner)
    url = f"documents/{original.pk}/permissions?limit=1"
    first_grant = request(own_browser, "GET", url).json()
    second_grant = request(own_browser, "GET", f"{url}&cursor={first_grant['nextCursor']}").json()
    ids = [item["userId"] for item in first_grant["items"] + second_grant["items"]]
    assert ids == sorted([str(guest.pk), str(third.pk)])
    assert request(own_browser, "GET", "users/lookup?username=BOB").json() == {
        "id": str(guest.pk),
        "username": "bob",
    }
    assert request(own_browser, "GET", "users/lookup?username=bo").status_code == 404
    assert request(own_browser, "GET", "users/lookup?username=blocked").status_code == 404
    for _ in range(2):
        assert request(own_browser, "GET", "users/lookup?username=missing").status_code == 404
    assert request(own_browser, "GET", "users/lookup?username=bob").status_code == 429


def test_delete_rollback_and_real_postcommit_access_hint() -> None:
    owner, workspace = account("owner")
    guest, _ = account("guest")
    document = make_document(workspace)
    other_document = make_document(workspace)
    DocumentPermission.objects.create(document=document, user=guest, role="viewer")
    DocumentPermission.objects.create(document=other_document, user=guest, role="viewer")
    document_id = document.pk
    detail = f"documents/{document_id}"
    client = browser(owner)
    schedule = views.invalidate_on_commit

    def schedule_then_fail(doc_id: UUID) -> None:
        schedule(doc_id)
        raise OperationalError("injected")

    with (
        patch("documents.views.invalidate_on_commit", side_effect=schedule_then_fail),
        patch("documents.access._publish_access_hint") as publish,
    ):
        assert request(client, "DELETE", detail).status_code == 503
        publish.assert_not_called()
    assert Document.objects.filter(pk=document_id).exists()
    assert DocumentPermission.objects.filter(document_id=document_id).exists()

    with Redis.from_url(settings.VALKEY_URL) as redis:  # pyright: ignore[reportUnknownMemberType]
        with redis.pubsub() as subscription:  # pyright: ignore[reportUnknownMemberType]
            subscription.subscribe(f"rebase:v2:access:{document_id}")
            subscribed = cast(dict[str, object] | None, subscription.get_message(timeout=2))
            assert subscribed is not None and subscribed["type"] == "subscribe"
            assert request(client, "DELETE", detail).status_code == 204
            hint = cast(dict[str, object] | None, subscription.get_message(timeout=2))
            assert hint is not None and isinstance(hint["data"], bytes)
            assert json.loads(hint["data"]) == {"documentId": str(document_id)}
    assert not Document.objects.filter(pk=document_id).exists()
    assert not DocumentPermission.objects.filter(document_id=document_id).exists()
    assert DocumentPermission.objects.filter(document=other_document).exists()
    assert request(browser(guest), "GET", detail).status_code == 404
    assert request(client, "DELETE", detail).status_code == 404


def test_concurrent_move_and_folder_delete_preserve_scope_and_integrity() -> None:
    owner, workspace = account("owner")
    document = make_document(workspace)
    destination = Folder.objects.create(workspace=workspace, name="Destination")
    both_starting = Barrier(2, timeout=5)
    workspace_for = views.workspace_for

    def sync_workspace(user: User, *, lock: bool) -> Workspace:
        both_starting.wait()
        return workspace_for(user, lock=lock)

    def move() -> int:
        try:
            return request(
                browser(owner),
                "PATCH",
                f"documents/{document.pk}",
                {"folderId": str(destination.pk)},
            ).status_code
        finally:
            connections.close_all()

    def remove_folder() -> int:
        try:
            return request(browser(owner), "DELETE", f"folders/{destination.pk}").status_code
        finally:
            connections.close_all()

    with patch("documents.views.workspace_for", side_effect=sync_workspace):
        with ThreadPoolExecutor(2) as pool:
            moved, removed = pool.submit(move), pool.submit(remove_folder)
            result = moved.result(timeout=10), removed.result(timeout=10)
    document.refresh_from_db()
    if result == (200, 409):
        assert document.folder_id == destination.pk
    else:
        assert result == (404, 204)
        assert document.folder_id is None


def test_concurrent_grant_and_document_delete_share_the_document_lock() -> None:
    owner, workspace = account("owner")
    guest, _ = account("guest")
    document_id = make_document(workspace).pk
    detail = f"documents/{document_id}"
    both_starting = Barrier(2, timeout=5)
    scoped_document = views.scoped_document

    def sync_document(documents: QuerySet[Document], doc_id: UUID) -> Document:
        both_starting.wait()
        return scoped_document(documents, doc_id)

    def operation(method: str, url: str, data: dict[str, object] | None = None) -> int:
        try:
            return request(browser(owner), method, url, data).status_code
        finally:
            connections.close_all()

    with (
        patch("documents.views.scoped_document", side_effect=sync_document),
        ThreadPoolExecutor(2) as pool,
    ):
        grant = pool.submit(
            operation, "PUT", f"{detail}/permissions/{guest.pk}", {"role": "editor"}
        )
        delete = pool.submit(operation, "DELETE", detail)
        assert delete.result(timeout=10) == 204
        assert grant.result(timeout=10) in {201, 404}
    assert not Document.objects.filter(pk=document_id).exists()
    assert not DocumentPermission.objects.filter(document_id=document_id).exists()
