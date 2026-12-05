import time

from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from allauth.mfa.totp.internal.auth import TOTP, format_hotp_value, generate_totp_secret, hotp_value
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TransactionTestCase
from django.urls import reverse

from .mfa import SESSION_KEY
from .mfa_crypto import decrypt_secret


class StaffMFATests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.password = "Staff-regression-long-passphrase!"
        self.user = get_user_model().objects.create_user(
            username="staff-mfa", email="staff-mfa@example.invalid", password=self.password, is_staff=True,
        )
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True, primary=True)
        self.client.force_login(self.user)

    def enroll(self):
        self.secret = generate_totp_secret()
        self.factor = TOTP.activate(self.user, self.secret).instance

    def code(self, secret=None):
        return format_hotp_value(hotp_value(secret or self.secret, int(time.time()) // 30))

    def challenge(self, client=None):
        return (client or self.client).post(reverse("mfa_reauthenticate"), {"code": self.code()})

    def test_existing_password_session_must_enroll_before_admin_and_staff_dashboard(self):
        for path in (reverse("admin:index"), "/dashboard/dashboard_home", "/dashboard/verify_listings"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response.url.startswith(reverse("mfa_activate_totp") + "?"))
            self.assertIn("no-store", response.headers["Cache-Control"])

    def test_enrollment_alone_and_password_reauthentication_do_not_grant_admin(self):
        self.enroll()
        response = self.client.post(reverse("account_reauthenticate"), {"password": self.password})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertTrue(self.client.get(reverse("admin:index")).url.startswith(reverse("mfa_reauthenticate")))

    def test_actual_totp_challenge_allows_admin_and_staff_dashboard(self):
        self.enroll()
        self.assertEqual(self.challenge().status_code, 302)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)
        self.assertEqual(self.client.get("/dashboard/dashboard_home").status_code, 200)
        proof = self.client.session[SESSION_KEY]
        self.assertNotIn(self.secret, str(proof))

    def test_full_allauth_login_keeps_mfa_evidence_after_session_rotation(self):
        self.enroll()
        self.client.logout()
        response = self.client.post(reverse("account_login"), {"login": self.user.email, "password": self.password})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("mfa_authenticate")))
        self.assertNotIn("_auth_user_id", self.client.session)
        response = self.client.post(reverse("mfa_authenticate"), {"code": self.code()})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)

    def test_invalid_and_replayed_codes_do_not_grant_new_session_access(self):
        self.enroll()
        self.assertEqual(self.client.post(reverse("mfa_reauthenticate"), {"code": "wrong"}).status_code, 200)
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertEqual(self.challenge().status_code, 302)
        other = Client()
        other.force_login(self.user)
        self.assertEqual(self.challenge(other).status_code, 200)
        self.assertNotIn(SESSION_KEY, other.session)

    def test_expired_future_and_other_user_proofs_are_rejected(self):
        self.enroll()
        self.challenge()
        original = self.client.session[SESSION_KEY].copy()
        for changes in ({"at": time.time() - 1801}, {"at": time.time() + 60}, {"user": "other"}, {"at": float("nan")}):
            session = self.client.session
            session[SESSION_KEY] = original | changes
            session.save()
            self.assertTrue(self.client.get(reverse("admin:index")).url.startswith(reverse("mfa_reauthenticate")))

    def test_factor_removed_or_replaced_revokes_existing_proof(self):
        self.enroll()
        self.challenge()
        self.factor.data = {"secret": generate_totp_secret()}
        self.factor.save()
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)
        self.factor.delete()
        self.assertTrue(self.client.get(reverse("admin:index")).url.startswith(reverse("mfa_activate_totp")))

    def test_password_only_session_cannot_view_download_or_regenerate_recovery_codes(self):
        self.enroll()
        for name in ("mfa_view_recovery_codes", "mfa_download_recovery_codes", "mfa_generate_recovery_codes", "mfa_deactivate_totp"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response.url.startswith(reverse("mfa_reauthenticate")))

    def test_unsafe_admin_request_is_rejected_without_replay(self):
        response = self.client.post(reverse("admin:auth_user_add"), {"username": "injected-admin"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(get_user_model().objects.filter(username="injected-admin").exists())
        self.assertNotIn("account_reauthentication_state", self.client.session)

    def test_staff_cannot_remove_last_primary_factor(self):
        self.enroll()
        self.challenge()
        self.client.post(reverse("mfa_deactivate_totp"))
        self.assertTrue(Authenticator.objects.filter(pk=self.factor.pk).exists())

    def test_unverified_staff_cannot_use_legacy_session(self):
        EmailAddress.objects.filter(user=self.user).update(verified=False)
        self.assertTrue(self.client.get(reverse("admin:index")).url.startswith(reverse("account_email")))

    def test_staff_enrollment_requires_password_then_confirmed_totp(self):
        url = reverse("mfa_activate_totp")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.client.post(reverse("account_reauthenticate"), {"password": self.password})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        secret = decrypt_secret(self.client.session["mfa.totp.secret"])
        response = self.client.post(url, {"code": self.code(secret)})
        self.assertEqual(response.status_code, 302)
        self.assertIn(SESSION_KEY, self.client.session)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)
        self.assertContains(self.client.get(reverse("mfa_view_recovery_codes")), "mfa-recovery-codes")

    def test_recovery_code_can_step_up_once(self):
        self.enroll()
        recovery = RecoveryCodes.activate(self.user)
        code = recovery.get_unused_codes()[0]
        response = self.client.post(reverse("mfa_reauthenticate"), {"code": code})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)
        other = Client()
        other.force_login(self.user)
        self.assertEqual(other.post(reverse("mfa_reauthenticate"), {"code": code}).status_code, 200)

    def test_nonstaff_seller_dashboard_and_public_market_remain_available(self):
        self.assertEqual(self.client.get(reverse("dashboard:seller_insights")).status_code, 200)
        self.assertEqual(self.client.get(reverse("listings:home")).status_code, 200)
        self.user.is_staff = False
        self.user.save()
        self.assertEqual(self.client.get(reverse("mfa_index")).status_code, 200)
