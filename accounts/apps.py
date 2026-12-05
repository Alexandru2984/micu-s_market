from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'accounts'

    def ready(self):
        from . import mfa  # noqa: F401
        from .mfa_crypto import keyring

        keyring()  # Fail startup before serving MFA with missing/invalid keys.
