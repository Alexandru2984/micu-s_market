import os
import subprocess
import tempfile
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase


class MFARollbackCompatibilityTests(SimpleTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name, body in {
            "sudo": 'exec "$@"', "systemctl": "exit 0", "curl": "exit 0",
        }.items():
            executable = self.bin / name
            executable.write_text("#!/usr/bin/env bash\n" + body + "\n")
            executable.chmod(0o700)
        self.previous = self.release("current", "1")
        (self.root / "current").symlink_to(self.previous)
        self.env = {**os.environ, "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
                    "DEPLOY_ROOT": str(self.root), "ROLLBACK_CONFIRM": "1"}

    def release(self, name, version):
        release = self.root / "releases" / name
        (release / "venv").mkdir(parents=True)
        (release / "manage.py").touch()
        (release / "scripts").mkdir()
        smoke = release / "scripts" / "smoke_check.sh"
        smoke.write_text("#!/usr/bin/env bash\nexit 0\n")
        smoke.chmod(0o700)
        if version is not None:
            (release / "deploy").mkdir()
            (release / "deploy" / "mfa-storage-version").write_text(version + "\n")
        return release

    def rollback(self, name):
        return subprocess.run(
            ["bash", str(settings.BASE_DIR / "scripts" / "rollback_release.sh"), name],
            env=self.env, capture_output=True, text=True, timeout=5,
        )

    def test_pre_encryption_and_unknown_formats_are_rejected_before_switching(self):
        for name, version in (("legacy", None), ("other", "2"), ("invalid", "not-a-version")):
            self.release(name, version)
            response = self.rollback(name)
            self.assertEqual(response.returncode, 2, response.stderr)
            self.assertIn("incompatible MFA storage", response.stderr)
            self.assertEqual((self.root / "current").resolve(), self.previous)

    def test_matching_storage_version_allows_existing_rollback_flow(self):
        target = self.release("compatible", "1")
        response = self.rollback("compatible")
        self.assertEqual(response.returncode, 0, response.stderr)
        self.assertEqual((self.root / "current").resolve(), target)

    def test_shared_guard_rejects_plaintext_release_for_automatic_rollback(self):
        old = self.release("legacy", None)
        helper = settings.BASE_DIR / "scripts" / "lib_mfa_storage.sh"
        response = subprocess.run(
            ["bash", "-c", 'source "$1"; mfa_storage_compatible "$2" "$3"', "test", str(helper), str(self.previous), str(old)],
            env=self.env, capture_output=True, text=True, timeout=5,
        )
        self.assertNotEqual(response.returncode, 0)
