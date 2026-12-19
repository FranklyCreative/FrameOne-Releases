"""Unit tests for .github/publish.py APK verification."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

PUBLISH_PATH = Path(__file__).resolve().parent.parent / ".github" / "publish.py"
SPEC = importlib.util.spec_from_file_location("publish", PUBLISH_PATH)
publish = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publish)

VALID_SIGNATURE = (
    "Signer #1 certificate DN: CN=ScreenRig\n"
    f"Signer #1 certificate SHA-256 digest: {publish.SIGNER}\n"
)

VALID_BADGING = (
    "package: name='com.frankonedigital.screenrig' versionCode='42' "
    "versionName='2.3.0' platformBuildVersionName='15' "
    "platformBuildVersionCode='35' compileSdkVersion='35' "
    "compileSdkVersionCodename='15'\n"
    "sdkVersion:'28'\n"
    "uses-permission: name='android.permission.INTERNET'\n"
    "uses-permission: name='android.permission.REQUEST_INSTALL_PACKAGES'\n"
    "native-code: 'arm64-v8a'\n"
)


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.apk = self.root / "ScreenRig-github-v2.3.0-arm64.apk"
        self.apk.write_bytes(b"fake-apk-bytes")
        sha = hashlib.sha256(self.apk.read_bytes()).hexdigest()
        self.checksum = self.root / f"{self.apk.name}.sha256"
        self.checksum.write_text(f"{sha}  {self.apk.name}\n")

        self.android_home = self.root / "android-sdk"
        self.runner_temp = self.root / "runner-temp"
        self.runner_temp.mkdir()
        (self.runner_temp / "screenrig-latest.json").write_text(json.dumps({
            "tag_name": "v2.2.0",
            "body": "Signed arm64-v8a ScreenRig Android update.\n\n- versionName: 2.2.0\n- versionCode: 41\n",
        }))

        self.env = {
            "ANDROID_HOME": str(self.android_home),
            "RUNNER_TEMP": str(self.runner_temp),
        }

    def tearDown(self):
        self.tmp.cleanup()

    def _add_build_tools(self, ver, binaries=("apksigner", "aapt2")):
        tools_dir = self.android_home / "build-tools" / ver
        tools_dir.mkdir(parents=True, exist_ok=True)
        for name in binaries:
            (tools_dir / name).write_text("#!/bin/sh\n")
        return tools_dir

    def test_verify_invokes_aapt2_from_highest_complete_build_tools(self):
        self._add_build_tools("33.0.2")
        expected_tools = self._add_build_tools("35.0.0")

        with mock.patch.dict(os.environ, self.env), \
             mock.patch.object(publish.subprocess, "check_output",
                               side_effect=[VALID_SIGNATURE, VALID_BADGING]) as run:
            publish.verify(self.apk, self.checksum, "v2.3.0", 42)

        self.assertEqual(run.call_args_list, [
            mock.call([expected_tools / "apksigner", "verify", "--print-certs", self.apk], text=True),
            mock.call([expected_tools / "aapt2", "dump", "badging", self.apk], text=True),
        ])

    def test_verify_skips_incomplete_newer_build_tools(self):
        fallback_tools = self._add_build_tools("34.0.0", ("apksigner", "aapt2"))
        self._add_build_tools("35.0.0", ("apksigner",))
        self._add_build_tools("36.0.0", ("aapt2",))

        with mock.patch.dict(os.environ, self.env), \
             mock.patch.object(publish.subprocess, "check_output",
                               side_effect=[VALID_SIGNATURE, VALID_BADGING]) as run:
            publish.verify(self.apk, self.checksum, "v2.3.0", 42)

        self.assertEqual(run.call_args_list[0].args[0][0], fallback_tools / "apksigner")
        self.assertEqual(run.call_args_list[1].args[0][0], fallback_tools / "aapt2")

    def test_verify_fails_when_no_valid_build_tools_exist(self):
        self._add_build_tools("35.0.0", ("apksigner",))

        with mock.patch.dict(os.environ, self.env):
            with self.assertRaises(SystemExit) as ctx:
                publish.verify(self.apk, self.checksum, "v2.3.0", 42)

        self.assertIn("aapt2", str(ctx.exception))

    def test_verify_fails_when_build_tools_directory_missing(self):
        with mock.patch.dict(os.environ, self.env):
            with self.assertRaises(SystemExit) as ctx:
                publish.verify(self.apk, self.checksum, "v2.3.0", 42)

        self.assertIn("aapt2", str(ctx.exception))

    def test_verify_rejects_debuggable_apk(self):
        self._add_build_tools("35.0.0")
        debug_badging = VALID_BADGING + "application-debuggable\n"

        with mock.patch.dict(os.environ, self.env), \
             mock.patch.object(publish.subprocess, "check_output",
                               side_effect=[VALID_SIGNATURE, debug_badging]):
            with self.assertRaises(SystemExit) as ctx:
                publish.verify(self.apk, self.checksum, "v2.3.0", 42)

        self.assertEqual(str(ctx.exception), "Package, version or build type mismatch")

    def test_verify_rejects_package_or_version_mismatch(self):
        self._add_build_tools("35.0.0")
        wrong_version = VALID_BADGING.replace("versionCode='42'", "versionCode='41'")

        with mock.patch.dict(os.environ, self.env), \
             mock.patch.object(publish.subprocess, "check_output",
                               side_effect=[VALID_SIGNATURE, wrong_version]):
            with self.assertRaises(SystemExit) as ctx:
                publish.verify(self.apk, self.checksum, "v2.3.0", 42)

        self.assertEqual(str(ctx.exception), "Package, version or build type mismatch")

    def test_verify_rejects_missing_arm64_abi(self):
        self._add_build_tools("35.0.0")
        wrong_abi = VALID_BADGING.replace("native-code: 'arm64-v8a'", "native-code: 'armeabi-v7a'")

        with mock.patch.dict(os.environ, self.env), \
             mock.patch.object(publish.subprocess, "check_output",
                               side_effect=[VALID_SIGNATURE, wrong_abi]):
            with self.assertRaises(SystemExit) as ctx:
                publish.verify(self.apk, self.checksum, "v2.3.0", 42)

        self.assertEqual(str(ctx.exception), "Expected the arm64 GitHub flavor")

    def test_verify_rejects_missing_install_permission(self):
        self._add_build_tools("35.0.0")
        no_perm = VALID_BADGING.replace(
            "uses-permission: name='android.permission.REQUEST_INSTALL_PACKAGES'\n", ""
        )

        with mock.patch.dict(os.environ, self.env), \
             mock.patch.object(publish.subprocess, "check_output",
                               side_effect=[VALID_SIGNATURE, no_perm]):
            with self.assertRaises(SystemExit) as ctx:
                publish.verify(self.apk, self.checksum, "v2.3.0", 42)

        self.assertEqual(str(ctx.exception), "Expected the arm64 GitHub flavor")

    def test_verify_rejects_unexpected_signer(self):
        self._add_build_tools("35.0.0")
        bad_signer = "Signer #1 certificate SHA-256 digest: " + ("0" * 64) + "\n"

        with mock.patch.dict(os.environ, self.env), \
             mock.patch.object(publish.subprocess, "check_output",
                               return_value=bad_signer):
            with self.assertRaises(SystemExit) as ctx:
                publish.verify(self.apk, self.checksum, "v2.3.0", 42)

        self.assertEqual(str(ctx.exception), "Unexpected signing certificate")


if __name__ == "__main__":
    unittest.main()
