from typing import TYPE_CHECKING

from django.contrib import admin
from django.http import HttpRequest

from .models import User

if TYPE_CHECKING:
    AccountAdminBase = admin.ModelAdmin[User]
else:
    AccountAdminBase = admin.ModelAdmin


@admin.register(User)
class AccountAdmin(AccountAdminBase):
    fields = ("id", "username", "email", "is_active", "is_staff")
    readonly_fields = ("id", "username", "email", "is_staff")
    list_display = ("username", "email", "is_active", "is_staff")
    search_fields = ("username", "email")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: User | None = None) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: User | None = None) -> bool:
        if obj is not None and (obj.pk == request.user.pk or obj.is_staff or obj.is_superuser):
            return False
        return super().has_change_permission(request, obj)
