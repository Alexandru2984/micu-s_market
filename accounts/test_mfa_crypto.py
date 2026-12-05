import json
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from io import StringIO
from threading import Event
from unittest.mock import patch

from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from allauth.mfa.totp.internal.auth import TOTP, format_hotp_value, generate_totp_secret, hotp_value
from cryptography.fernet import Fernet
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.core.management import CommandError, call_command
from django.db import DatabaseError, close_old_connections
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from .adapters import StaffMFAAdapter
from .mfa_crypto import PREFIX, MFASecretError, decrypt_secret, encrypt_secret, keyring


class MFAEncryptionTests(SimpleTestCase):
    def setUp(self):
        self.active = Fernet.generate_key().decode()
        self.old = Fernet.generate_key().decode()
        self.settings_override = override_settings(MFA_ENCRYPTION_KEYS=[self.active])
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)

    def test_round_trip_is_randomized_and_separate_from_plaintext(self):
        secret = generate_totp_secret()
        first, second = encrypt_secret(secret), encrypt_secret(secret)
        self.assertNotEqual(first, second)
        self.assertNotIn(secret, first)
        self.assertTrue(first.startswith(PREFIX))
        self.assertEqual(decrypt_secret(first), secret)

    def test_bad_key_plaintext_tampering_and_wrong_domain_fail_closed(self):
        secret = generate_totp_secret()
        ciphertext = encrypt_secret(secret)
        wrong_domain = PREFIX + Fernet(self.active).encrypt(b"another application").decode()
        for value in (secret, "mfa:v2:unknown", ciphertext[:-5], wrong_domain, None, "mfa:v1:🟢"):
            with self.subTest(value_type=type(value).__name__), self.assertLogs("accounts.mfa_crypto", level="ERROR") as logs:
                with self.assertRaises(MFASecretError):
                    decrypt_secret(value)
            self.assertNotIn(secret, str(logs.output))
            self.assertNotIn(self.active, str(logs.output))
            self.assertNotIn(str(value), str(logs.output))
        with override_settings(MFA_ENCRYPTION_KEYS=[self.old]), self.assertRaises(MFASecretError):
            decrypt_secret(ciphertext)

    def test_invalid_key_configuration_and_key_reuse_never_echo_values(self):
        for keys in ([], "not-a-list", ["private-bad-key"], [None], ["🟢"], [self.active] * 2, [self.active] * 6):
            with self.subTest(keys_type=type(keys).__name__), override_settings(MFA_ENCRYPTION_KEYS=keys):
                with self.assertRaises(ImproperlyConfigured) as error:
                    keyring()
                self.assertNotIn("private-bad-key", str(error.exception))
        with override_settings(SECRET_KEY=self.active), self.assertRaises(ImproperlyConfigured):
            keyring()
        with override_settings(SECRET_KEY_FALLBACKS=[self.active]), self.assertRaises(ImproperlyConfigured):
            keyring()

    def test_missing_keys_block_application_startup(self):
        with override_settings(MFA_ENCRYPTION_KEYS=[]), self.assertRaises(ImproperlyConfigured):
            apps.get_app_config("accounts").ready()

    def test_old_keys_only_decrypt_and_django_rotation_does_not_change_mfa_keys(self):
        with override_settings(MFA_ENCRYPTION_KEYS=[self.old]):
            original = encrypt_secret("old factor")
        with override_settings(MFA_ENCRYPTION_KEYS=[self.active, self.old], SECRET_KEY="unrelated-new-django-key"):
            self.assertEqual(decrypt_secret(original), "old factor")
            current = encrypt_secret("current factor")
        with override_settings(MFA_ENCRYPTION_KEYS=[self.active]):
            self.assertEqual(decrypt_secret(current), "current factor")
            with self.assertRaises(MFASecretError):
                decrypt_secret(original)


class MFASecretStorageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(
            username="crypto-staff", email="crypto-staff@example.invalid", password="Isolated-long-passphrase!", is_staff=True,
        )
        EmailAddress.objects.create(user=self.user, email=self.user.email, verified=True, primary=True)
        self.secret = generate_totp_secret()
        self.client.force_login(self.user)

    def code(self):
        return format_hotp_value(hotp_value(self.secret, int(time.time()) // 30))

    def test_totp_and_recovery_seed_are_encrypted_and_still_authenticate(self):
        factor = TOTP.activate(self.user, self.secret).instance
        recovery = RecoveryCodes.activate(self.user)
        data = Authenticator.objects.get(pk=factor.pk).data
        self.assertNotIn(self.secret, json.dumps(data))
        self.assertEqual(decrypt_secret(data["secret"]), self.secret)
        seed = decrypt_secret(recovery.instance.data["seed"])
        self.assertNotIn(seed, json.dumps(recovery.instance.data))
        self.assertTrue(TOTP(factor).validate_code(self.code()))
        code = recovery.get_unused_codes()[0]
        self.assertTrue(recovery.validate_code(code))
        self.assertFalse(recovery.validate_code(code))

    def test_setup_secret_is_encrypted_in_persisted_session_and_survives_invalid_code(self):
        self.client.post(reverse("account_reauthenticate"), {"password": "Isolated-long-passphrase!"})
        response = self.client.get(reverse("mfa_activate_totp"))
        self.assertEqual(response.status_code, 200)
        plaintext = response.context["form"].secret
        stored = self.client.session["mfa.totp.secret"]
        self.assertEqual(decrypt_secret(stored), plaintext)
        persisted = Session.objects.get(session_key=self.client.session.session_key).get_decoded()
        self.assertNotIn(plaintext, json.dumps(persisted))
        response = self.client.post(reverse("mfa_activate_totp"), {"code": "wrong"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].secret, plaintext)
        self.assertEqual(self.client.session["mfa.totp.secret"], stored)
        self.assertFalse(Authenticator.objects.filter(user=self.user).exists())
        self.assertIn("no-store", response.headers["Cache-Control"])

    def test_corrupt_setup_secret_returns_generic_denial_without_exposure(self):
        self.client.post(reverse("account_reauthenticate"), {"password": "Isolated-long-passphrase!"})
        session = self.client.session
        session["mfa.totp.secret"] = "mfa:v1:private-corrupted-value"
        session.save()
        response = self.client.post(reverse("mfa_activate_totp"), {"code": "123456"})
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, "private-corrupted-value", status_code=403)
        self.assertFalse(Authenticator.objects.filter(user=self.user).exists())

    def test_enrollment_verification_keeps_upstream_rate_limit(self):
        self.client.post(reverse("account_reauthenticate"), {"password": "Isolated-long-passphrase!"})
        self.client.get(reverse("mfa_activate_totp"))
        with patch("allauth.mfa.totp.forms.check_rate_limit", side_effect=StaffMFAAdapter().validation_error("incorrect_code")) as limit:
            response = self.client.post(reverse("mfa_activate_totp"), {"code": "123456"})
        self.assertEqual(response.status_code, 200)
        limit.assert_called_once()
        self.assertFalse(Authenticator.objects.filter(user=self.user).exists())

    def test_wrong_key_returns_generic_denial_for_actual_staff_challenge(self):
        TOTP.activate(self.user, self.secret)
        with override_settings(MFA_ENCRYPTION_KEYS=[Fernet.generate_key().decode()]):
            response = self.client.post(reverse("mfa_reauthenticate"), {"code": self.code()})
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(response, self.secret, status_code=403)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)

    def test_rotation_revokes_staff_proof_but_preserves_recovery_authentication(self):
        TOTP.activate(self.user, self.secret)
        recovery = RecoveryCodes.activate(self.user)
        recovery_code = recovery.get_unused_codes()[0]
        self.assertEqual(self.client.post(reverse("mfa_reauthenticate"), {"code": self.code()}).status_code, 302)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)
        with override_settings(MFA_ENCRYPTION_KEYS=[Fernet.generate_key().decode(), *settings.MFA_ENCRYPTION_KEYS]):
            call_command("encrypt_mfa_secrets", "--apply", stdout=StringIO())
            self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)
            response = self.client.post(reverse("mfa_reauthenticate"), {"code": recovery_code})
            self.assertEqual(response.status_code, 302)
            self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)

    def test_noop_conversion_preserves_current_staff_proof(self):
        TOTP.activate(self.user, self.secret)
        self.client.post(reverse("mfa_reauthenticate"), {"code": self.code()})
        call_command("encrypt_mfa_secrets", "--apply", stdout=StringIO())
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)


class MFASecretMigrationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(username="legacy-mfa")
        self.secret = generate_totp_secret()
        self.factor = Authenticator.objects.create(user=self.user, type=Authenticator.Type.TOTP, data={"secret": self.secret})
        self.recovery = Authenticator.objects.create(
            user=self.user, type=Authenticator.Type.RECOVERY_CODES,
            data={"seed": "ab" * 40, "used_mask": 5, "viewed_at": 1234},
        )

    def run_command(self, *args):
        output = StringIO()
        call_command("encrypt_mfa_secrets", *args, stdout=output, stderr=output)
        self.assertNotIn(self.secret, output.getvalue())
        self.assertNotIn("ab" * 40, output.getvalue())
        return output.getvalue()

    def test_default_dry_run_and_check_do_not_write(self):
        self.assertIn("requires_update=2 committed=0", self.run_command())
        self.factor.refresh_from_db()
        self.assertEqual(self.factor.data["secret"], self.secret)
        with self.assertRaises(CommandError):
            self.run_command("--check")
        self.factor.refresh_from_db()
        self.assertEqual(self.factor.data["secret"], self.secret)

    def test_apply_preserves_totp_recovery_codes_masks_metadata_and_is_idempotent(self):
        # Generate the expected legacy codes independently using the upstream
        # wrapper with a test-only identity decryptor, before conversion.
        with patch("allauth.mfa.recovery_codes.internal.auth.decrypt", side_effect=lambda value: value):
            before = RecoveryCodes(self.recovery).get_unused_codes()
        self.assertIn("committed=2", self.run_command("--apply"))
        self.factor.refresh_from_db()
        self.recovery.refresh_from_db()
        self.assertEqual(decrypt_secret(self.factor.data["secret"]), self.secret)
        self.assertEqual(self.recovery.data["used_mask"], 5)
        self.assertEqual(self.recovery.data["viewed_at"], 1234)
        self.assertEqual(RecoveryCodes(self.recovery).get_unused_codes(), before)
        self.assertTrue(TOTP(self.factor).validate_code(format_hotp_value(hotp_value(self.secret, int(time.time()) // 30))))
        self.assertIn("committed=0", self.run_command("--apply"))
        self.assertIn("requires_update=0", self.run_command("--check"))

    def test_legacy_migrated_recovery_codes_remain_single_use(self):
        self.recovery.data = {"migrated_codes": ["12345678", "23456789"]}
        self.recovery.save()
        self.run_command("--apply")
        self.recovery.refresh_from_db()
        self.assertNotIn("12345678", json.dumps(self.recovery.data))
        wrapper = RecoveryCodes(self.recovery)
        self.assertTrue(wrapper.validate_code("12345678"))
        self.assertFalse(wrapper.validate_code("12345678"))
        self.assertEqual(wrapper.get_unused_codes(), ["23456789"])

    def test_rotation_preserves_codes_after_retiring_old_key(self):
        old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
        with override_settings(MFA_ENCRYPTION_KEYS=[old]):
            self.run_command("--apply")
            self.recovery.refresh_from_db()
            before = RecoveryCodes(self.recovery).get_unused_codes()
        with override_settings(MFA_ENCRYPTION_KEYS=[new, old]):
            self.assertIn("committed=2", self.run_command("--apply"))
        with override_settings(MFA_ENCRYPTION_KEYS=[new]):
            self.factor.refresh_from_db()
            self.recovery.refresh_from_db()
            self.assertEqual(decrypt_secret(self.factor.data["secret"]), self.secret)
            self.assertEqual(RecoveryCodes(self.recovery).get_unused_codes(), before)
            self.assertIn("requires_update=0", self.run_command("--check"))

    def test_corrupt_ciphertext_rolls_back_earlier_row_updates_without_leaking(self):
        self.recovery.data["seed"] = "mfa:v1:private-corrupt-ciphertext"
        self.recovery.save()
        with self.assertRaises(CommandError) as error:
            self.run_command("--apply")
        self.assertNotIn("private-corrupt-ciphertext", str(error.exception))
        self.factor.refresh_from_db()
        self.assertEqual(self.factor.data["secret"], self.secret)

    def test_database_failure_rolls_back_and_output_omits_driver_details(self):
        original_save = Authenticator.save

        def save(instance, *args, **kwargs):
            if instance.pk == self.recovery.pk:
                raise DatabaseError("private-driver-data")
            return original_save(instance, *args, **kwargs)

        with patch.object(Authenticator, "save", save), self.assertRaises(CommandError) as error:
            self.run_command("--apply")
        self.assertNotIn("private-driver-data", str(error.exception))
        self.factor.refresh_from_db()
        self.assertEqual(self.factor.data["secret"], self.secret)

    def test_bad_schema_aborts_all_updates(self):
        for data in ([], {}, {"migrated_codes": "unexpected"}, {"seed": None}, {"migrated_codes": [None]}):
            self.recovery.data = data
            self.recovery.save()
            with self.subTest(data_type=type(data).__name__), self.assertRaises(CommandError):
                self.run_command("--apply")
            self.factor.refresh_from_db()
            self.assertEqual(self.factor.data["secret"], self.secret)

    def test_invalid_totp_material_is_detected_before_committing(self):
        self.factor.data = {"secret": "not a base32 secret"}
        self.factor.save()
        with self.assertRaises(CommandError):
            self.run_command("--apply")
        self.recovery.refresh_from_db()
        self.assertEqual(self.recovery.data["seed"], "ab" * 40)


class MFASecretMigrationConcurrencyTests(TransactionTestCase):
    def test_rotation_cannot_restore_an_already_consumed_recovery_code(self):
        from .management.commands.encrypt_mfa_secrets import encrypted_data

        user = get_user_model().objects.create_user(username="concurrent-mfa")
        recovery = RecoveryCodes.activate(user)
        code = recovery.get_unused_codes()[0]
        locked, proceed, consuming = Event(), Event(), Event()

        def pause_under_lock(authenticator):
            data = encrypted_data(authenticator)
            locked.set()
            if not proceed.wait(5):
                raise RuntimeError("Test coordination timeout")
            return data

        def migrate():
            close_old_connections()
            try:
                call_command("encrypt_mfa_secrets", "--apply", stdout=StringIO())
            finally:
                close_old_connections()

        def consume():
            close_old_connections()
            try:
                consuming.set()
                return RecoveryCodes(recovery.instance).validate_code(code)
            finally:
                close_old_connections()

        with override_settings(MFA_ENCRYPTION_KEYS=[Fernet.generate_key().decode(), *settings.MFA_ENCRYPTION_KEYS]), patch(
            "accounts.management.commands.encrypt_mfa_secrets.encrypted_data", side_effect=pause_under_lock,
        ), ThreadPoolExecutor(max_workers=2) as executor:
            migration = executor.submit(migrate)
            try:
                self.assertTrue(locked.wait(5))
                validation = executor.submit(consume)
                self.assertTrue(consuming.wait(5))
                with self.assertRaises(TimeoutError):
                    validation.result(timeout=.2)
            finally:
                proceed.set()
            migration.result(timeout=5)
            self.assertTrue(validation.result(timeout=5))
            recovery.instance.refresh_from_db()
            self.assertFalse(RecoveryCodes(recovery.instance).validate_code(code))
