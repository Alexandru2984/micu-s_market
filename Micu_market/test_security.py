"""Security regressions for trust boundaries shared by multiple applications."""

import importlib
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from categories.models import Category
from listings.models import Listing, ListingImage

User = get_user_model()


class PublicInputSecurityTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="Security", slug="security")
        self.listing = Listing.objects.create(
            title="Public listing", description="Test", price=100, category=self.category,
        )

    def test_non_finite_and_extreme_prices_do_not_crash_public_search(self):
        for path in (reverse("listings:list"), "/api/listings/", "/api/v1/listings"):
            for value in ("NaN", "sNaN", "Infinity", "-Infinity", "1e999999", "9" * 5000):
                with self.subTest(path=path, value=value[:20]):
                    response = self.client.get(path, {"min_price": value, "max_price": value})
                    self.assertEqual(response.status_code, 200)

    def test_non_ascii_and_extreme_category_ids_do_not_crash_api(self):
        for path in ("/api/listings/", "/api/v1/listings"):
            for category in ("²", "9" * 5000):
                with self.subTest(path=path, category=category[:20]):
                    response = self.client.get(path, {"category": category})
                    self.assertEqual(response.status_code, 200)

    def test_admin_login_cannot_authenticate_outside_allauth(self):
        staff = User.objects.create_user(username="staff", email="staff@example.invalid", is_staff=True)
        staff.set_password("Regression-only-long-passphrase")
        staff.save()
        response = self.client.post(
            reverse("admin:login"), {"username": staff.username, "password": "Regression-only-long-passphrase"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("account_login")))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_public_offline_fallback_contains_no_account_data(self):
        user = User.objects.create_user(username="private-offline-handle", email="private-offline@example.invalid")
        self.client.force_login(user)
        response = self.client.get(reverse("offline"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("public", response.headers["Cache-Control"])
        self.assertNotContains(response, user.username)
        self.assertNotContains(response, user.email)
        self.assertNotContains(response, "csrfmiddlewaretoken")

    def test_cookie_authenticated_api_writes_require_csrf(self):
        user = User.objects.create_user(username="csrf-user", email="csrf@example.invalid")
        client = Client(enforce_csrf_checks=True)
        client.force_login(user)
        for path, payload in (
            ("/api/listings/create/", {"title": "Forged listing", "description": "Test", "price": "100", "category": self.category.pk, "city": "Iasi"}),
            ("/api/v1/listings", {"title": "Forged listing", "description": "Test", "price": "100", "category_id": self.category.pk, "city": "Iasi"}),
            ("/api/v1/keys", {"name": "Forged key"}),
        ):
            with self.subTest(path=path):
                response = client.post(path, data=json.dumps(payload), content_type="application/json", HTTP_ORIGIN="https://attacker.invalid")
                self.assertIn(response.status_code, (401, 403))
        self.assertFalse(user.api_keys.exists())
        self.assertFalse(Listing.objects.filter(owner=user).exists())

    def test_legacy_api_rejects_malformed_bodies_and_non_integer_favorite_ids(self):
        user = User.objects.create_user(username="invalid-json-user")
        self.client.force_login(user)
        for value in (True, None, [], {}, 1.5, float("inf"), float("nan"), "NaN", -1, 2**63, "9" * 5000):
            with self.subTest(value=str(value)[:20]):
                response = self.client.post(reverse("api:favorite_toggle"), json.dumps({"listing_id": value}), content_type="application/json")
                self.assertEqual(response.status_code, 400)
        for path in (reverse("api:favorite_toggle"), reverse("api:listing_create")):
            for body in (b"9" * 5000, b"[]", b"null", b"true"):
                with self.subTest(path=path, body=body[:20]):
                    response = self.client.post(path, body, content_type="application/json")
                    self.assertEqual(response.status_code, 400)

    def test_image_decode_failure_never_stores_the_raw_upload(self):
        with tempfile.TemporaryDirectory() as directory, override_settings(MEDIA_ROOT=directory):
            with patch("Micu_market.images.PilImage.open", side_effect=OSError("decode failed")):
                with self.assertRaises(ValidationError):
                    ListingImage.objects.create(
                        listing=self.listing,
                        image=SimpleUploadedFile("unsafe.jpg", b"untrusted raw upload", content_type="image/jpeg"),
                    )
            self.assertFalse(ListingImage.objects.exists())
            self.assertFalse(any(path.is_file() for path in Path(directory).rglob("*")))

    def test_forged_form_counts_cannot_expand_the_image_upload_limit(self):
        from listings.forms import ListingImageFormSet

        formset = ListingImageFormSet({
            "form-TOTAL_FORMS": "10000", "form-INITIAL_FORMS": "0",
            "form-MIN_NUM_FORMS": "0", "form-MAX_NUM_FORMS": "10",
        }, queryset=ListingImage.objects.none())
        self.assertFalse(formset.is_valid())
        self.assertEqual(len(formset.forms), 10)
        self.assertTrue(formset.non_form_errors())

    def test_production_forces_secure_cookies_with_debug_environment(self):
        with patch.dict("os.environ", {"DJANGO_DEBUG": "1", "DJANGO_ALLOWED_HOSTS": "market.micutu.com"}):
            production = importlib.import_module("Micu_market.settings_production")
        self.assertFalse(production.DEBUG)
        self.assertTrue(getattr(production, "SESSION_COOKIE_SECURE", False))
        self.assertTrue(getattr(production, "CSRF_COOKIE_SECURE", False))

    @override_settings(ALLOWED_HOSTS=["market.micutu.com", "*"])
    def test_production_checks_reject_wildcard_among_allowed_hosts(self):
        from pages.checks import production_environment_checks
        with override_settings(DEBUG=False):
            ids = {error.id for error in production_environment_checks(None)}
        self.assertIn("micu.E002", ids)


class NotificationSocketSecurityTests(TransactionTestCase):
    def test_banned_user_stops_receiving_notification_events(self):
        from asgiref.sync import async_to_sync
        from asgiref.testing import ApplicationCommunicator
        from channels.db import database_sync_to_async
        from channels.layers import get_channel_layer

        from notifications.consumers import NotificationConsumer, user_group

        user = User.objects.create_user(username="notification-user")

        async def run():
            comm = ApplicationCommunicator(NotificationConsumer.as_asgi(), {"type": "websocket", "user": user})
            await comm.send_input({"type": "websocket.connect"})
            self.assertEqual((await comm.receive_output(timeout=5))["type"], "websocket.accept")
            await comm.receive_output(timeout=5)
            await database_sync_to_async(lambda: User.objects.filter(pk=user.pk).update(is_active=False))()
            await get_channel_layer().group_send(user_group(user.pk), {"type": "notif.update", "count": 99})
            event = await comm.receive_output(timeout=5)
            await comm.send_input({"type": "websocket.disconnect", "code": 1000})
            return event

        self.assertEqual(async_to_sync(run)(), {"type": "websocket.close", "code": 4403})
