from typing import Any
from unicodedata import normalize
from uuid import uuid4

from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models


def normalize_identifier(value: str) -> str:
    return normalize("NFKC", value).strip().casefold()


class AccountManager(UserManager["User"]):
    @classmethod
    def normalize_email(cls, email: str | None) -> str:
        return normalize_identifier(email or "")

    def get_by_natural_key(self, username: str | None) -> "User":
        return super().get_by_natural_key(normalize_identifier(username or ""))


class User(AbstractUser):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    email = models.EmailField(unique=True)
    REQUIRED_FIELDS = ["email"]
    objects = AccountManager()

    @classmethod
    def normalize_username(cls, username: str) -> str:
        return normalize_identifier(username)

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.username = self.normalize_username(self.username)
        self.email = AccountManager.normalize_email(self.email)
        super().save(*args, **kwargs)


class Workspace(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.OneToOneField(User, on_delete=models.PROTECT, related_name="workspace")
    name = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
