"""Per-user rolling creation quota shared by the web forms and both APIs."""

from datetime import timedelta

from django.conf import settings
from django.db.models import CharField
from django.db.models.functions import Cast
from django.utils import timezone

from audit.models import AuditEvent

from .models import Listing


def listing_creation_quota_exceeded(user):
    """Count distinct creations, including deleted listings, during the last hour.

    Existing listing rows cover the transition from releases without creation
    events. The union prevents a retained listing and its audit event counting
    twice. Creation events must be retained for at least the quota's one-hour
    window. Call inside the per-user creation transaction to prevent races.
    """
    limit = settings.LISTING_CREATE_PER_HOUR
    if limit <= 0:
        return False
    since = timezone.now() - timedelta(hours=1)
    existing = (
        Listing.objects.filter(owner=user, created_at__gte=since)
        .order_by()
        .annotate(quota_id=Cast("pk", CharField(max_length=80)))
        .values_list("quota_id", flat=True)
    )
    recorded = (
        AuditEvent.objects.filter(
            actor=user, event_type="listing.created", object_type="Listing", created_at__gte=since,
        )
        .exclude(object_id="")
        .order_by()
        .values_list("object_id", flat=True)
    )
    return existing.union(recorded).count() >= limit
