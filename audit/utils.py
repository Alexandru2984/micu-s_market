import ipaddress
import logging

from django.conf import settings
from django.contrib.auth import get_user_model

from .models import AuditEvent

logger = logging.getLogger("audit")
User = get_user_model()


def _valid_ip(value):
    if not value:
        return None
    candidate = str(value).strip()
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def get_client_ip(request):
    """Return the client IP address for audit purposes.

    ``X-Forwarded-For`` is NOT used: its left-most entry is fully controlled
    by the client (Cloudflare and nginx only append to it), so it is trivially
    spoofable. When the proxy chain is trusted, nginx overwrites ``X-Real-IP``
    with the verified visitor address (after the Cloudflare real-IP module has
    run) and :class:`Micu_market.security.ClientIPMiddleware` copies it into
    ``REMOTE_ADDR``. Anything that isn't a syntactically valid IP is dropped.
    """
    if getattr(settings, "TRUSTED_PROXY_CHAIN_CONFIGURED", False):
        real_ip = _valid_ip(request.META.get("HTTP_X_REAL_IP"))
        if real_ip:
            return real_ip
    return _valid_ip(request.META.get("REMOTE_ADDR"))


def audit_log(event_type, request=None, actor=None, obj=None, metadata=None):
    request_user = getattr(request, "user", None) if request is not None else None
    if actor is None and request_user is not None and request_user.is_authenticated:
        actor = request_user

    object_type = ""
    object_id = ""
    if obj is not None:
        object_type = obj.__class__.__name__
        object_id = str(getattr(obj, "pk", ""))

    try:
        event = AuditEvent.objects.create(
            actor=actor if isinstance(actor, User) else None,
            event_type=event_type,
            object_type=object_type,
            object_id=object_id,
            request_id=getattr(request, "request_id", "") if request is not None else "",
            ip_address=get_client_ip(request) if request is not None else None,
            user_agent=request.META.get("HTTP_USER_AGENT", "")[:1000] if request is not None else "",
            metadata=metadata or {},
        )
        logger.info("audit_event", extra={"event_type": event_type, "audit_event_id": event.pk})
        return event
    except Exception:
        logger.exception("audit_event_failed", extra={"event_type": event_type})
        return None
