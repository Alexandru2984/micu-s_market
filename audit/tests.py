from allauth.account.models import EmailAddress
from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse

from categories.models import Category
from listings.admin import ListingAdmin
from listings.models import Listing

from .models import AuditEvent
from .utils import get_client_ip

User = get_user_model()


class ObservabilityTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(
            username="audit-user",
            email="audit@example.com",
            password="AuditPass123!",
        )
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True, primary=True)

    def test_request_id_header_is_returned(self):
        response = self.client.get(reverse("healthcheck"), HTTP_X_REQUEST_ID="test-request-id")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["X-Request-ID"], "test-request-id")

    def test_invalid_request_id_header_is_replaced(self):
        response = self.client.get(reverse("healthcheck"), HTTP_X_REQUEST_ID="bad id with spaces")

        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response["X-Request-ID"], "bad id with spaces")
        self.assertEqual(len(response["X-Request-ID"]), 32)

    def _login(self, **extra):
        return self.client.post(
            reverse("account_login"),
            {"login": "audit@example.com", "password": "AuditPass123!"},
            **extra,
        )

    def test_login_creates_audit_event(self):
        response = self._login(HTTP_X_REQUEST_ID="login-request")

        self.assertEqual(response.status_code, 302)
        event = AuditEvent.objects.get(event_type="auth.login")
        self.assertEqual(event.actor, self.user)
        self.assertEqual(event.request_id, "login-request")

    def test_failed_login_creates_audit_event_without_password(self):
        self.client.post(
            reverse("account_login"),
            {"login": "audit@example.com", "password": "wrong-password"},
        )

        event = AuditEvent.objects.get(event_type="auth.login_failed")
        self.assertIsNone(event.actor)
        self.assertNotIn("wrong-password", str(event.metadata))

    def test_logout_creates_audit_event(self):
        self.client.force_login(self.user)
        self.client.post(reverse("account_logout"))

        event = AuditEvent.objects.get(event_type="auth.logout")
        self.assertEqual(event.actor, self.user)

    def test_listing_admin_moderation_action_creates_audit_event(self):
        category = Category.objects.create(name="Audit", slug="audit", is_active=True)
        listing = Listing.objects.create(
            title="Audit listing",
            description="Test",
            price=10,
            owner=self.user,
            category=category,
            city="Iasi",
            status="inactive",
            needs_moderation_review=True,
            risk_score=80,
        )
        admin_user = User.objects.create_superuser(
            username="audit-admin",
            email="audit-admin@example.com",
            password="AdminPass123!",
        )
        request = RequestFactory().post("/admin/listings/listing/")
        request.user = admin_user
        request.request_id = "admin-action-request"

        ListingAdmin(Listing, AdminSite()).approve_moderation(request, Listing.objects.filter(pk=listing.pk))

        event = AuditEvent.objects.get(event_type="listing.moderation_approved")
        self.assertEqual(event.actor, admin_user)
        self.assertEqual(event.object_type, "Listing")
        self.assertEqual(event.object_id, str(listing.pk))
        self.assertEqual(event.request_id, "admin-action-request")

    @override_settings(TRUSTED_PROXY_CHAIN_CONFIGURED=False)
    def test_audit_log_ignores_forwarded_headers_without_trusted_proxy(self):
        response = self._login(
            REMOTE_ADDR="198.51.100.10",
            HTTP_X_FORWARDED_FOR="203.0.113.99",
            HTTP_X_REAL_IP="203.0.113.98",
        )

        self.assertEqual(response.status_code, 302)
        event = AuditEvent.objects.get(event_type="auth.login")
        self.assertEqual(str(event.ip_address), "198.51.100.10")

    @override_settings(TRUSTED_PROXY_CHAIN_CONFIGURED=True)
    def test_audit_log_uses_real_ip_with_trusted_proxy(self):
        response = self._login(
            REMOTE_ADDR="127.0.0.1",
            HTTP_X_REAL_IP="203.0.113.99",
        )

        self.assertEqual(response.status_code, 302)
        event = AuditEvent.objects.get(event_type="auth.login")
        self.assertEqual(str(event.ip_address), "203.0.113.99")

    @override_settings(TRUSTED_PROXY_CHAIN_CONFIGURED=True)
    def test_audit_log_never_trusts_spoofable_forwarded_for(self):
        """The left-most X-Forwarded-For entry is client controlled."""
        response = self._login(
            REMOTE_ADDR="127.0.0.1",
            HTTP_X_REAL_IP="203.0.113.99",
            HTTP_X_FORWARDED_FOR="6.6.6.6, 203.0.113.99",
        )

        self.assertEqual(response.status_code, 302)
        event = AuditEvent.objects.get(event_type="auth.login")
        self.assertEqual(str(event.ip_address), "203.0.113.99")

    def test_get_client_ip_drops_invalid_values(self):
        request = RequestFactory().get("/", REMOTE_ADDR="not-an-ip")
        self.assertIsNone(get_client_ip(request))
