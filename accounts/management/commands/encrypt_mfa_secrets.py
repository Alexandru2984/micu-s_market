import base64
import binascii
import copy

from allauth.mfa.models import Authenticator
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connections, transaction

from accounts.mfa_crypto import MFASecretError, decrypt_secret, keyring, rewrap_secret


def encrypted_data(authenticator):
    data = copy.deepcopy(authenticator.data)
    if not isinstance(data, dict):
        raise MFASecretError
    if authenticator.type == Authenticator.Type.TOTP:
        data["secret"] = rewrap_secret(data.get("secret"))
        try:
            if not base64.b32decode(decrypt_secret(data["secret"]), casefold=True):
                raise ValueError
        except (binascii.Error, ValueError):
            raise MFASecretError from None
    else:
        if "seed" not in data and "migrated_codes" not in data:
            raise MFASecretError
        if "seed" in data:
            data["seed"] = rewrap_secret(data["seed"])
            try:
                decrypt_secret(data["seed"]).encode("ascii")
            except UnicodeError:
                raise MFASecretError from None
        if data.get("migrated_codes") is not None:
            if not isinstance(data["migrated_codes"], list):
                raise MFASecretError
            data["migrated_codes"] = [rewrap_secret(code) for code in data["migrated_codes"]]
        elif "seed" not in data:
            raise MFASecretError
    return data


class Command(BaseCommand):
    help = "Verify/encrypt/rotate stored TOTP and recovery secrets. Dry run unless --apply is given."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--apply", action="store_true", help="Commit all updates atomically.")
        mode.add_argument("--check", action="store_true", help="Fail if any field needs encryption/rotation.")
        parser.add_argument("--database", default="default", choices=tuple(connections))

    def handle(self, *args, **options):
        keyring()
        database = options["database"]
        scanned = changed = 0
        try:
            with transaction.atomic(using=database):
                rows = Authenticator.objects.using(database).filter(
                    type__in=[Authenticator.Type.TOTP, Authenticator.Type.RECOVERY_CODES],
                ).order_by("pk")
                if options["apply"]:
                    rows = rows.select_for_update()
                for authenticator in rows.iterator(chunk_size=100):
                    scanned += 1
                    data = encrypted_data(authenticator)
                    if data != authenticator.data:
                        changed += 1
                        if options["apply"]:
                            authenticator.data = data
                            authenticator.save(using=database, update_fields=["data"])
        except (MFASecretError, DatabaseError):
            raise CommandError(
                "MFA verification failed; no updates committed. Check key custody and authenticator integrity."
            ) from None
        self.stdout.write(f"scanned={scanned} requires_update={changed} committed={changed if options['apply'] else 0}")
        if options["check"] and changed:
            raise CommandError("MFA secrets require encryption or rotation; no updates committed.")
