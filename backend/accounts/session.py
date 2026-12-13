from datetime import timedelta

from django.http import HttpRequest
from django.utils import timezone


def set_absolute_expiry(request: HttpRequest | None, **kwargs: object) -> None:
    if request is not None:
        request.session.set_expiry(timezone.now() + timedelta(days=7))
