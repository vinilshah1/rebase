from django.apps import AppConfig
from django.contrib.auth.signals import user_logged_in


class AccountsConfig(AppConfig):
    name = "accounts"

    def ready(self) -> None:
        from .session import set_absolute_expiry

        user_logged_in.connect(set_absolute_expiry, dispatch_uid="rebase.absolute_session_expiry")
