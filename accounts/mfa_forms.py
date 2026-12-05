from allauth.core import context
from allauth.mfa.totp.forms import ActivateTOTPForm
from allauth.mfa.totp.internal.auth import SECRET_SESSION_KEY, generate_totp_secret
from django import forms

from .mfa_crypto import decrypt_secret, encrypt_secret


class EncryptedActivateTOTPForm(ActivateTOTPForm):
    def __init__(self, *args, **kwargs):
        # Upstream's initializer persists the raw setup secret. Supply the same
        # form state while retaining its code validation and rate-limit logic.
        self.user = kwargs.pop("user")
        forms.Form.__init__(self, *args, **kwargs)
        session = context.request.session
        stored = session.get(SECRET_SESSION_KEY) if self.is_bound else None
        if stored:
            self.secret = decrypt_secret(stored)
        else:
            self.secret = generate_totp_secret()
            session[SECRET_SESSION_KEY] = encrypt_secret(self.secret)
