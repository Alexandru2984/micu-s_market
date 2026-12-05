"""Short-lived, session-bound evidence from allauth's verified MFA signals."""

import hashlib
import hmac
import json
import time

from allauth.mfa.models import Authenticator
from allauth.mfa.signals import authenticator_added, authenticator_removed, authenticator_reset, authenticator_used
from django.conf import settings
from django.dispatch import receiver

SESSION_KEY = "staff_mfa_proof"


def primary_fingerprint(user):
    factors = list(Authenticator.objects.filter(user_id=user.pk).exclude(
        type=Authenticator.Type.RECOVERY_CODES,
    ).order_by("pk").values("pk", "type", "data"))
    if not factors:
        return None
    return hashlib.sha256(json.dumps(factors, sort_keys=True).encode()).hexdigest()


def has_staff_mfa(request):
    proof = request.session.get(SESSION_KEY)
    if not isinstance(proof, dict) or proof.get("user") != str(request.user.pk):
        return False
    at = proof.get("at")
    if not isinstance(at, (int, float)) or not 0 <= time.time() - at <= settings.STAFF_MFA_MAX_AGE:
        return False
    fingerprint = primary_fingerprint(request.user)
    recorded = proof.get("primary")
    return bool(
        fingerprint and isinstance(recorded, str) and hmac.compare_digest(fingerprint, recorded)
        and Authenticator.objects.filter(user=request.user, pk=proof.get("factor")).exists()
    )


@receiver(authenticator_used, dispatch_uid="accounts.staff_mfa_used")
@receiver(authenticator_added, dispatch_uid="accounts.staff_mfa_added")
def record_mfa(sender, request, user, authenticator, signal, **kwargs):
    # Recovery-code generation is not proof of possession of an existing factor.
    if signal is authenticator_added and authenticator.type == Authenticator.Type.RECOVERY_CODES:
        return
    fingerprint = primary_fingerprint(user)
    if fingerprint:
        request.session[SESSION_KEY] = {
            "user": str(user.pk), "factor": authenticator.pk,
            "primary": fingerprint, "at": time.time(),
        }


@receiver(authenticator_removed, dispatch_uid="accounts.staff_mfa_removed")
@receiver(authenticator_reset, dispatch_uid="accounts.staff_mfa_reset")
def clear_mfa(sender, request, **kwargs):
    request.session.pop(SESSION_KEY, None)
