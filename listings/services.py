"""Transactional listing creation for all public write surfaces."""

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction

from audit.utils import audit_log

from . import limits
from .moderation import apply_listing_risk_review


class ListingCreationQuotaExceeded(Exception):
    pass


class ListingCreationUnavailable(Exception):
    pass


@transaction.atomic
def create_listing_for_user(form, user, *, request, channel):
    # PostgreSQL's weaker row lock still serializes creations for this account,
    # while allowing unrelated writes that merely reference the user's ID.
    owner = get_user_model().objects.select_for_update(no_key=True).get(pk=user.pk)
    if not owner.is_active:
        raise PermissionDenied
    if limits.listing_creation_quota_exceeded(owner):
        raise ListingCreationQuotaExceeded

    listing = form.save(commit=False)
    listing.owner = owner
    listing.save()
    apply_listing_risk_review(listing, owner, request=request)
    event = audit_log(
        "listing.created", request=request, actor=owner, obj=listing, metadata={"channel": channel},
    )
    if event is None:
        # A successful creation without its durable quota record would allow
        # publish/delete loops to bypass the rolling limit.
        raise ListingCreationUnavailable
    return listing
