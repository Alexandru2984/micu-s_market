"""Authenticated MFA-secret encryption with a dedicated, ordered key ring."""

import logging

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, PermissionDenied

logger = logging.getLogger(__name__)
PREFIX = "mfa:v1:"
PURPOSE = b"micu-market:mfa:v1\x00"


class MFASecretError(PermissionDenied):
    def __init__(self):
        super().__init__("Verificarea de securitate este indisponibilă. Contactează administratorul.")


def keyring():
    keys = getattr(settings, "MFA_ENCRYPTION_KEYS", None)
    try:
        if not isinstance(keys, (list, tuple)) or not 1 <= len(keys) <= 5 or len(set(keys)) != len(keys):
            raise ValueError
        if settings.SECRET_KEY in keys or any(key in keys for key in settings.SECRET_KEY_FALLBACKS):
            raise ValueError
        return [Fernet(key) for key in keys]
    except (ValueError, TypeError, UnicodeError):
        raise ImproperlyConfigured(
            "MFA_ENCRYPTION_KEYS trebuie să conțină 1–5 chei Fernet distincte, separate de cheia Django."
        ) from None


def encrypt_secret(text):
    return PREFIX + keyring()[0].encrypt(PURPOSE + text.encode("utf-8")).decode("ascii")


def decrypt_secret(value):
    ciphers = keyring()
    try:
        if not isinstance(value, str) or not value.startswith(PREFIX):
            raise InvalidToken
        payload = MultiFernet(ciphers).decrypt(value[len(PREFIX):].encode("ascii"))
        if not payload.startswith(PURPOSE):
            raise InvalidToken
        return payload[len(PURPOSE):].decode("utf-8")
    except (InvalidToken, UnicodeError):
        logger.error("mfa_secret_unreadable")
        raise MFASecretError from None


def rewrap_secret(value):
    """Migration only: convert legacy plaintext or an older key, without downgrades."""
    if not isinstance(value, str) or not value:
        raise MFASecretError
    if value.startswith("mfa:"):
        text = decrypt_secret(value)
        try:
            # Validate even primary-key ciphertext, but avoid rewriting it.
            keyring()[0].decrypt(value[len(PREFIX):].encode("ascii"))
            return value
        except InvalidToken:
            return encrypt_secret(text)
    return encrypt_secret(value)
