"""Audit trail for authentication events.

Authentication is handled by django-allauth, so instead of auditing inside a
view we listen to Django's auth signals. This covers password logins, logins
completed after an MFA challenge, logins after email confirmation and logouts.
"""

from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

from .utils import audit_log


@receiver(user_logged_in, dispatch_uid="audit_user_logged_in")
def audit_user_logged_in(sender, request, user, **kwargs):
    audit_log("auth.login", request=request, actor=user)


@receiver(user_logged_out, dispatch_uid="audit_user_logged_out")
def audit_user_logged_out(sender, request, user, **kwargs):
    audit_log("auth.logout", request=request, actor=user)


@receiver(user_login_failed, dispatch_uid="audit_user_login_failed")
def audit_user_login_failed(sender, credentials, request=None, **kwargs):
    # Never store the password; keep only a truncated login identifier.
    identifier = ""
    for key in ("email", "username", "login"):
        value = credentials.get(key) if isinstance(credentials, dict) else None
        if value:
            identifier = str(value)[:150]
            break
    audit_log(
        "auth.login_failed",
        request=request,
        actor=None,
        metadata={"login": identifier} if identifier else None,
    )
