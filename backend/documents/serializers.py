from typing import NotRequired, Self, TypedDict, cast
from unicodedata import category
from uuid import UUID

from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.utils.serializer_helpers import ReturnDict

from .api import invalid_request
from .models import GrantRole


class LabelField(serializers.CharField):
    def __init__(self, *, required: bool = True) -> None:
        super().__init__(  # pyright: ignore[reportUnknownMemberType]
            required=required, min_length=1, max_length=200
        )

    def to_internal_value(self, data: object) -> str:
        if not isinstance(data, str) or any(category(char) in {"Cc", "Cs"} for char in data):
            raise invalid_request()
        return super().to_internal_value(data)


class CanonicalUUIDField(serializers.UUIDField):
    def to_internal_value(self, data: object) -> UUID:
        if not isinstance(data, str) or len(data) != 36:
            raise invalid_request()
        value = super().to_internal_value(data)
        if str(value) != data:
            raise invalid_request()
        return value


class RequestBody[T](serializers.Serializer[object]):
    @classmethod
    def from_request(cls, request: Request) -> Self:
        data = request.data
        serializer = cls(data=data)
        if not isinstance(data, dict) or not data or data.keys() - serializer.fields.keys():
            raise invalid_request()
        return serializer

    def validated(self) -> T:
        self.is_valid(raise_exception=True)
        return cast(T, self.validated_data)

    def validated_field(self, name: str) -> object:
        # PATCH resolves the destination before validating the new label.
        return self.fields[name].run_validation(self.initial_data[name])


class FolderCreateInput(TypedDict):
    name: str
    parentId: NotRequired[UUID | None]


class DocumentCreateInput(TypedDict):
    title: str
    folderId: NotRequired[UUID | None]


class GrantInput(TypedDict):
    role: str


class FolderCreateSerializer(RequestBody[FolderCreateInput]):
    name = LabelField()
    parentId = CanonicalUUIDField(required=False, allow_null=True)


class FolderPatchSerializer(RequestBody[object]):
    name = LabelField(required=False)
    parentId = CanonicalUUIDField(required=False, allow_null=True)


class DocumentCreateSerializer(RequestBody[DocumentCreateInput]):
    title = LabelField()
    folderId = CanonicalUUIDField(required=False, allow_null=True)


class DocumentPatchSerializer(RequestBody[object]):
    title = LabelField(required=False)
    folderId = CanonicalUUIDField(required=False, allow_null=True)


class GrantWriteSerializer(RequestBody[GrantInput]):
    role = serializers.ChoiceField(choices=GrantRole.choices)


class ResponseSerializer(serializers.Serializer[object]):
    @property
    def data(self) -> ReturnDict[str, object]:
        return super().data  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


class ErrorSerializer(ResponseSerializer):
    code = serializers.CharField()
    message = serializers.CharField()


class FolderSerializer(ResponseSerializer):
    id = serializers.UUIDField()
    name = serializers.CharField()
    parentId = serializers.UUIDField(source="parent_id", allow_null=True)


class TreeDocumentSerializer(ResponseSerializer):
    id = serializers.UUIDField()
    title = serializers.CharField()
    folderId = serializers.UUIDField(source="folder_id", allow_null=True)


class WorkspaceTreeSerializer(ResponseSerializer):
    workspaceId = serializers.UUIDField()
    folders = FolderSerializer(many=True)
    documents = TreeDocumentSerializer(many=True)


class DocumentMetadataSerializer(ResponseSerializer):
    id = serializers.UUIDField()
    title = serializers.CharField()
    committedSeq = serializers.IntegerField(source="committed_seq")
    accessVersion = serializers.IntegerField(source="access_version")


class SharedDocumentSerializer(DocumentMetadataSerializer):
    role = serializers.ChoiceField(choices=GrantRole.choices)


class OwnedDocumentSerializer(DocumentMetadataSerializer):
    role = serializers.ChoiceField(choices=["owner"], read_only=True, default="owner")
    folderId = serializers.UUIDField(source="folder_id", allow_null=True)


class SharedListItemSerializer(ResponseSerializer):
    id = serializers.UUIDField(source="document_id")
    title = serializers.CharField(source="document.title")
    role = serializers.ChoiceField(choices=GrantRole.choices)
    ownerUsername = serializers.CharField(source="document.workspace.owner.username")


class SharedListSerializer(ResponseSerializer):
    items = SharedListItemSerializer(many=True)
    nextCursor = serializers.UUIDField(allow_null=True)


class GrantSerializer(ResponseSerializer):
    userId = serializers.UUIDField(source="user_id")
    role = serializers.ChoiceField(choices=GrantRole.choices)


class GrantListItemSerializer(GrantSerializer):
    username = serializers.CharField(source="user.username")


class GrantListSerializer(ResponseSerializer):
    items = GrantListItemSerializer(many=True)
    nextCursor = serializers.UUIDField(allow_null=True)


class UserLookupSerializer(ResponseSerializer):
    id = serializers.UUIDField()
    username = serializers.CharField()
