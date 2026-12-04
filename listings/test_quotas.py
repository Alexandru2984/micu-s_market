"""Exercise the shared creation quota across HTTP surfaces and concurrent requests."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import close_old_connections
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from categories.models import Category

from . import limits
from .models import Listing

User = get_user_model()


@override_settings(LISTING_CREATE_PER_HOUR=2)
class ListingQuotaTests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username="quota-seller", email="quota@example.invalid")
        self.other = User.objects.create_user(username="other-seller", email="other@example.invalid")
        self.category = Category.objects.create(name="Quota category", slug="quota-category")
        self.client.force_login(self.user)

    def _post(self, surface, *, client=None, title="Quota listing"):
        client = client or self.client
        payload = {
            "title": title, "description": "A normal listing", "price": "120",
            "category": self.category.pk, "city": "Iasi", "condition": "good",
        }
        if surface == "web":
            return client.post(reverse("listings:create"), payload)
        if surface == "legacy_api":
            return client.post(reverse("api:listing_create"), json.dumps(payload), content_type="application/json")
        payload["category_id"] = payload.pop("category")
        return client.post("/api/v1/listings", json.dumps(payload), content_type="application/json")

    def test_quota_is_shared_across_all_three_surfaces(self):
        self.assertEqual(self._post("web").status_code, 302)
        self.assertEqual(self._post("legacy_api").status_code, 201)
        self.assertEqual(self._post("api_v1").status_code, 429)
        self.assertEqual(self._post("web").status_code, 429)
        self.assertEqual(Listing.objects.filter(owner=self.user).count(), 2)
        self.assertEqual(AuditEvent.objects.filter(actor=self.user, event_type="listing.created").count(), 2)

    @override_settings(LISTING_CREATE_PER_HOUR=1)
    def test_deleting_a_listing_does_not_restore_the_creation_allowance(self):
        self.assertEqual(self._post("web").status_code, 302)
        Listing.objects.filter(owner=self.user).delete()
        self.assertEqual(self._post("legacy_api").status_code, 429)
        self.assertFalse(Listing.objects.filter(owner=self.user).exists())

    def test_moderated_creations_count_toward_the_same_limit(self):
        self.assertEqual(self._post("api_v1", title="whatsapp telegram avans").status_code, 201)
        listing = Listing.objects.get(owner=self.user)
        self.assertEqual(listing.status, "inactive")
        self.assertEqual(self._post("legacy_api").status_code, 201)
        self.assertEqual(self._post("web").status_code, 429)

    def test_failed_validation_does_not_consume_quota(self):
        self.assertEqual(self._post("legacy_api", title="").status_code, 400)
        self.assertEqual(self._post("web").status_code, 302)
        self.assertEqual(self._post("api_v1").status_code, 201)

    def test_expired_creations_and_other_accounts_do_not_consume_quota(self):
        self.assertEqual(self._post("web").status_code, 302)
        cutoff = timezone.now() - timedelta(hours=2)
        Listing.objects.filter(owner=self.user).update(created_at=cutoff)
        AuditEvent.objects.filter(actor=self.user, event_type="listing.created").update(created_at=cutoff)
        Listing.objects.create(owner=self.other, category=self.category, title="Other listing", description="Test", price=100)
        self.assertEqual(self._post("legacy_api").status_code, 201)
        self.assertEqual(self._post("api_v1").status_code, 201)

    def test_preexisting_rows_and_logged_deletions_are_counted_without_duplicates(self):
        Listing.objects.create(owner=self.user, category=self.category, title="Legacy row", description="Test", price=100)
        self.assertEqual(self._post("web").status_code, 302)
        Listing.objects.filter(owner=self.user, title="Quota listing").delete()
        self.assertEqual(self._post("api_v1").status_code, 429)

    def test_missing_creation_record_rolls_back_the_listing_and_allows_retry(self):
        for surface in ("web", "legacy_api", "api_v1"):
            with self.subTest(surface=surface), patch("listings.services.audit_log", return_value=None):
                self.assertEqual(self._post(surface).status_code, 503)
                self.assertFalse(Listing.objects.filter(owner=self.user).exists())
                self.assertFalse(AuditEvent.objects.filter(actor=self.user, event_type="listing.created").exists())
        self.assertEqual(self._post("web").status_code, 302)

    @override_settings(LISTING_CREATE_PER_HOUR=1)
    def test_rotating_bearer_keys_cannot_bypass_the_account_quota(self):
        from api.models import ApiKey

        _, first = ApiKey.generate(self.user)
        _, second = ApiKey.generate(self.user)
        payload = {
            "title": "Bearer listing", "description": "Normal listing", "price": "120",
            "category_id": self.category.pk, "city": "Iasi",
        }
        client = Client()
        for key, expected in ((first, 201), (second, 429)):
            response = client.post("/api/v1/listings", json.dumps(payload), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {key}")
            self.assertEqual(response.status_code, expected)
        self.assertEqual(Listing.objects.filter(owner=self.user).count(), 1)

    @override_settings(LISTING_CREATE_PER_HOUR=1)
    def test_parallel_web_and_api_creation_cannot_both_claim_the_last_slot(self):
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(self.user)
        start = Barrier(2)
        first_read = Event()
        second_read = Event()
        original = limits.listing_creation_quota_exceeded

        def widen_race(user):
            result = original(user)
            if not result:
                if first_read.is_set():
                    second_read.set()
                else:
                    first_read.set()
                    second_read.wait(timeout=0.3)
            return result

        def post(index):
            close_old_connections()
            try:
                start.wait(timeout=5)
                return self._post(("web", "api_v1")[index], client=clients[index], title=f"Parallel {index}").status_code
            finally:
                close_old_connections()

        with (
            patch("listings.limits.listing_creation_quota_exceeded", side_effect=widen_race),
            patch("listings.views.listing_creation_quota_exceeded", side_effect=widen_race, create=True),
            patch("api.v1.listing_creation_quota_exceeded", side_effect=widen_race, create=True),
        ):
            with ThreadPoolExecutor(max_workers=2) as executor:
                statuses = list(executor.map(post, range(2)))
        self.assertEqual(sum(status in (201, 302) for status in statuses), 1, statuses)
        self.assertIn(429, statuses)
        self.assertEqual(Listing.objects.filter(owner=self.user).count(), 1)
