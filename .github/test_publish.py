import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

GITHUB_DIR = Path(__file__).resolve().parent
if str(GITHUB_DIR) not in sys.path:
    sys.path.insert(0, str(GITHUB_DIR))

import publish

LATEST_RELEASE = {
    "tag_name": "v2.1.0",
    "body": "Signed arm64-v8a ScreenRig Android update.\n\n- versionName: 2.1.0\n- versionCode: 6\n",
    "draft": False,
}


def valid_signature(signer=publish.SIGNER):
    return f"Signer #1 certificate SHA-256 digest: {signer}\n"


def valid_manifest(
    package="com.frankonedigital.screenrig",
    version_code=7,
    version_name="2.1.1",
    debuggable=False,
    abi="arm64-v8a",
    permission="android.permission.REQUEST_INSTALL_PACKAGES",
):
    lines = [
        f"package: name='{package}' versionCode='{version_code}' versionName='{version_name}'",
        "sdkVersion:'31'",
    ]
    if debuggable:
        lines.append("application-debuggable")
    if permission:
        lines.append(f"uses-permission: name='{permission}'")
    if abi:
        lines.append(f"native-code: '{abi}'")
    return "\n".join(lines) + "\n"


def expected_notes(tag, code):
    return (
        f"Signed arm64-v8a ScreenRig Android update.\n\n- versionName: {tag[1:]}\n"
        f"- versionCode: {code}\n- SHA-256 checksum included for in-app verification."
    )


class PublishHelpersTest(unittest.TestCase):
    def test_require_passes_on_truthy_and_exits_on_falsy(self):
        self.assertIsNone(publish.require(True, "should not fail"))
        with self.assertRaises(SystemExit) as ctx:
            publish.require(False, "boom")
        self.assertEqual(ctx.exception.code, "boom")

    def test_version_parses_valid_tags_and_rejects_invalid_ones(self):
        self.assertEqual(publish.version("v2.1.10"), (2, 1, 10))
        self.assertEqual(publish.version("v0.0.1"), (0, 0, 1))
        for bad in ("2.1.0", "v2.1", "v2.1.0-rc1", "v2.1.a", ""):
            with self.subTest(bad=bad), self.assertRaises(SystemExit) as ctx:
                publish.version(bad)
            self.assertEqual(ctx.exception.code, "Expected vX.Y.Z")

    def test_check_upgrade_accepts_strictly_newer_tag_and_code(self):
        publish.check_upgrade(LATEST_RELEASE, "v2.1.1", 7)
        publish.check_upgrade(LATEST_RELEASE, "v2.2.0", 7)
        publish.check_upgrade(LATEST_RELEASE, "v3.0.0", 10)

    def test_check_upgrade_rejects_non_increasing_code_or_tag_or_missing_metadata(self):
        cases = [
            (dict(LATEST_RELEASE, body="no version code here"), "v2.1.1", 7, "versionCode must increase"),
            (LATEST_RELEASE, "v2.1.1", 6, "versionCode must increase"),
            (LATEST_RELEASE, "v2.1.1", 5, "versionCode must increase"),
            (LATEST_RELEASE, "v2.1.0", 7, "Release tag must increase"),
            (LATEST_RELEASE, "v2.0.9", 7, "Release tag must increase"),
            (LATEST_RELEASE, "2.1.1", 7, "Expected vX.Y.Z"),
        ]
        for latest, tag, code, message in cases:
            with self.subTest(tag=tag, code=code, message=message), self.assertRaises(SystemExit) as ctx:
                publish.check_upgrade(latest, tag, code)
            self.assertEqual(ctx.exception.code, message)

    def test_digest_returns_sha256_hex(self):
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "sample.apk"
            payload = b"screenrig-apk-bytes"
            sample.write_bytes(payload)
            self.assertEqual(publish.digest(sample), hashlib.sha256(payload).hexdigest())


class VerifyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.apk = self.root / "ScreenRig-github-v2.1.1-arm64.apk"
        self.apk.write_bytes(b"signed-apk-content")
        self.checksum = self.root / f"{self.apk.name}.sha256"
        self.checksum.write_text(f"{publish.digest(self.apk)}  {self.apk.name}\n")

        self.android_home = self.root / "android-sdk"
        build_tools = self.android_home / "build-tools"
        for name in ("35.0.0", "36.1.0", "36.10.0", "not-a-version"):
            (build_tools / name).mkdir(parents=True)

        self.runner_temp = self.root / "runner-temp"
        self.runner_temp.mkdir()
        (self.runner_temp / "screenrig-latest.json").write_text(json.dumps(LATEST_RELEASE))

        self.env = {
            "ANDROID_HOME": str(self.android_home),
            "RUNNER_TEMP": str(self.runner_temp),
        }

    def test_verify_succeeds_and_uses_highest_build_tools_version(self):
        calls = []

        def fake_check_output(cmd, text=True):
            calls.append((cmd, text))
            if cmd[0].name == "apksigner":
                return valid_signature()
            if cmd[0].name == "aapt":
                return valid_manifest()
            raise AssertionError(f"Unexpected command: {cmd}")

        stdout = io.StringIO()
        with patch.dict(os.environ, self.env), \
                patch("subprocess.check_output", side_effect=fake_check_output), \
                patch("sys.stdout", stdout):
            publish.verify(self.apk, self.checksum, "v2.1.1", 7)

        expected_tools = self.android_home / "build-tools" / "36.10.0"
        self.assertEqual(
            calls,
            [
                ([expected_tools / "apksigner", "verify", "--print-certs", self.apk], True),
                ([expected_tools / "aapt", "dump", "badging", self.apk], True),
            ],
        )
        self.assertIn(
            f"Verified {self.apk.name}, versionCode 7, SHA-256 {publish.digest(self.apk)}",
            stdout.getvalue(),
        )

    def test_verify_rejects_checksum_mismatch(self):
        self.checksum.write_text(f"{'0' * 64}  {self.apk.name}\n")
        with patch.dict(os.environ, self.env), self.assertRaises(SystemExit) as ctx:
            publish.verify(self.apk, self.checksum, "v2.1.1", 7)
        self.assertEqual(ctx.exception.code, "Checksum mismatch")

    def test_verify_rejects_unexpected_signing_certificate(self):
        bad_outputs = [
            "",
            valid_signature("a" * 64),
            valid_signature() + valid_signature("b" * 64),
        ]
        for sig_output in bad_outputs:
            with self.subTest(sig_output=sig_output), \
                    patch.dict(os.environ, self.env), \
                    patch("subprocess.check_output", return_value=sig_output), \
                    self.assertRaises(SystemExit) as ctx:
                publish.verify(self.apk, self.checksum, "v2.1.1", 7)
            self.assertEqual(ctx.exception.code, "Unexpected signing certificate")

    def test_verify_rejects_bad_package_version_or_debuggable_build(self):
        bad_manifests = [
            valid_manifest(package="com.example.other"),
            valid_manifest(version_code=8),
            valid_manifest(version_name="2.1.2"),
            valid_manifest(debuggable=True),
        ]
        for manifest in bad_manifests:
            with self.subTest(manifest=manifest), \
                    patch.dict(os.environ, self.env), \
                    patch("subprocess.check_output", side_effect=[valid_signature(), manifest]), \
                    self.assertRaises(SystemExit) as ctx:
                publish.verify(self.apk, self.checksum, "v2.1.1", 7)
            self.assertEqual(ctx.exception.code, "Package, version or build type mismatch")

    def test_verify_rejects_wrong_flavor_abi_or_permission(self):
        bad_manifests = [
            valid_manifest(abi="armeabi-v7a"),
            valid_manifest(abi=None),
            valid_manifest(permission=None),
        ]
        for manifest in bad_manifests:
            with self.subTest(manifest=manifest), \
                    patch.dict(os.environ, self.env), \
                    patch("subprocess.check_output", side_effect=[valid_signature(), manifest]), \
                    self.assertRaises(SystemExit) as ctx:
                publish.verify(self.apk, self.checksum, "v2.1.1", 7)
            self.assertEqual(ctx.exception.code, "Expected the arm64 GitHub flavor")

    def test_verify_rejects_non_increasing_upgrade(self):
        with patch.dict(os.environ, self.env), \
                patch("subprocess.check_output", side_effect=[valid_signature(), valid_manifest(version_code=6)]), \
                self.assertRaises(SystemExit) as ctx:
            publish.verify(self.apk, self.checksum, "v2.1.1", 6)
        self.assertEqual(ctx.exception.code, "versionCode must increase")


class PublishTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.apk = self.root / "ScreenRig-github-v2.1.1-arm64.apk"
        self.apk.write_bytes(b"signed-apk-content")
        self.checksum = self.root / f"{self.apk.name}.sha256"
        self.checksum.write_text(f"{publish.digest(self.apk)}  {self.apk.name}\n")
        self.apk_asset = {"name": self.apk.name, "digest": "sha256:" + publish.digest(self.apk)}
        self.sum_asset = {"name": self.checksum.name, "digest": "sha256:" + publish.digest(self.checksum)}

    def test_gh_wrapper_invokes_subprocess(self):
        with patch("subprocess.check_output", return_value="ok\n") as run:
            self.assertEqual(publish.gh("api", "repos/x/y"), "ok\n")
        run.assert_called_once_with(["gh", "api", "repos/x/y"], text=True)

    def test_publish_creates_new_draft_uploads_assets_and_publishes(self):
        tag, code = "v2.1.1", 7
        notes = expected_notes(tag, code)
        calls = []

        def fake_gh(*args):
            calls.append(args)
            if args == ("api", f"repos/{publish.REPO}/releases/latest"):
                return json.dumps(LATEST_RELEASE)
            if args == ("api", f"repos/{publish.REPO}/releases"):
                return json.dumps([LATEST_RELEASE])
            if args[:4] == ("api", f"repos/{publish.REPO}/releases", "-X", "POST"):
                return json.dumps({"id": 42, "draft": True, "tag_name": tag, "body": notes, "assets": []})
            if args[:3] == ("release", "upload", tag):
                return ""
            if args == ("api", f"repos/{publish.REPO}/releases/42"):
                return json.dumps({
                    "id": 42,
                    "draft": True,
                    "tag_name": tag,
                    "body": notes,
                    "assets": [self.apk_asset, self.sum_asset],
                })
            if args[:4] == ("api", f"repos/{publish.REPO}/releases/42", "-X", "PATCH"):
                return json.dumps({"html_url": f"https://github.com/{publish.REPO}/releases/tag/{tag}"})
            raise AssertionError(f"Unexpected gh call: {args}")

        stdout = io.StringIO()
        with patch.object(publish, "gh", side_effect=fake_gh), patch("sys.stdout", stdout):
            publish.publish(self.apk, self.checksum, tag, code)

        self.assertIn(("release", "upload", tag, self.apk, self.checksum, "--repo", publish.REPO), calls)
        self.assertEqual(
            stdout.getvalue().strip(),
            f"https://github.com/{publish.REPO}/releases/tag/{tag}",
        )

    def test_publish_resumes_existing_draft_with_crlf_notes_and_uploads_only_missing_asset(self):
        tag, code = "v2.1.1", 7
        notes_crlf = expected_notes(tag, code).replace("\n", "\r\n")
        calls = []

        def fake_gh(*args):
            calls.append(args)
            if args == ("api", f"repos/{publish.REPO}/releases/latest"):
                return json.dumps(LATEST_RELEASE)
            if args == ("api", f"repos/{publish.REPO}/releases"):
                return json.dumps([{
                    "id": 99,
                    "draft": True,
                    "tag_name": tag,
                    "body": notes_crlf,
                    "assets": [self.apk_asset],
                }])
            if args[:3] == ("release", "upload", tag):
                return ""
            if args == ("api", f"repos/{publish.REPO}/releases/99"):
                return json.dumps({
                    "id": 99,
                    "draft": True,
                    "tag_name": tag,
                    "body": notes_crlf,
                    "assets": [self.apk_asset, self.sum_asset],
                })
            if args[:4] == ("api", f"repos/{publish.REPO}/releases/99", "-X", "PATCH"):
                return json.dumps({"html_url": f"https://github.com/{publish.REPO}/releases/tag/{tag}"})
            raise AssertionError(f"Unexpected gh call: {args}")

        with patch.object(publish, "gh", side_effect=fake_gh), patch("sys.stdout", io.StringIO()):
            publish.publish(self.apk, self.checksum, tag, code)

        self.assertIn(("release", "upload", tag, self.checksum, "--repo", publish.REPO), calls)
        self.assertFalse(any("-X" in c and "POST" in c for c in calls))

    def test_publish_skips_upload_when_existing_draft_already_has_both_verified_assets(self):
        tag, code = "v2.1.1", 7
        notes = expected_notes(tag, code)
        calls = []

        def fake_gh(*args):
            calls.append(args)
            if args == ("api", f"repos/{publish.REPO}/releases/latest"):
                return json.dumps(LATEST_RELEASE)
            if args == ("api", f"repos/{publish.REPO}/releases"):
                return json.dumps([{
                    "id": 77,
                    "draft": True,
                    "tag_name": tag,
                    "body": notes,
                    "assets": [self.apk_asset, self.sum_asset],
                }])
            if args == ("api", f"repos/{publish.REPO}/releases/77"):
                return json.dumps({
                    "id": 77,
                    "draft": True,
                    "tag_name": tag,
                    "body": notes,
                    "assets": [self.apk_asset, self.sum_asset],
                })
            if args[:4] == ("api", f"repos/{publish.REPO}/releases/77", "-X", "PATCH"):
                return json.dumps({"html_url": f"https://github.com/{publish.REPO}/releases/tag/{tag}"})
            raise AssertionError(f"Unexpected gh call: {args}")

        with patch.object(publish, "gh", side_effect=fake_gh), patch("sys.stdout", io.StringIO()):
            publish.publish(self.apk, self.checksum, tag, code)

        self.assertFalse(any(c[:2] == ("release", "upload") for c in calls))

    def test_publish_rejects_mismatched_existing_draft_body(self):
        tag, code = "v2.1.1", 7
        responses = [
            json.dumps(LATEST_RELEASE),
            json.dumps([{"id": 10, "draft": True, "tag_name": tag, "body": "custom draft", "assets": []}]),
        ]
        with patch.object(publish, "gh", side_effect=responses), self.assertRaises(SystemExit) as ctx:
            publish.publish(self.apk, self.checksum, tag, code)
        self.assertEqual(ctx.exception.code, "Refusing to modify a different draft")

    def test_publish_rejects_unexpected_existing_attachment(self):
        tag, code = "v2.1.1", 7
        notes = expected_notes(tag, code)
        bad_assets = [
            [{"name": "stray.txt", "digest": "sha256:" + "0" * 64}],
            [{"name": self.apk.name, "digest": "sha256:" + "0" * 64}],
        ]
        for assets in bad_assets:
            responses = [
                json.dumps(LATEST_RELEASE),
                json.dumps([{"id": 11, "draft": True, "tag_name": tag, "body": notes, "assets": assets}]),
            ]
            with self.subTest(assets=assets), \
                    patch.object(publish, "gh", side_effect=responses), \
                    self.assertRaises(SystemExit) as ctx:
                publish.publish(self.apk, self.checksum, tag, code)
            self.assertEqual(ctx.exception.code, "Unexpected existing attachment")

    def test_publish_rejects_post_upload_asset_mismatch(self):
        tag, code = "v2.1.1", 7
        notes = expected_notes(tag, code)
        responses = [
            json.dumps(LATEST_RELEASE),
            json.dumps([]),
            json.dumps({"id": 12, "draft": True, "tag_name": tag, "body": notes, "assets": []}),
            "",
            json.dumps({"id": 12, "draft": True, "tag_name": tag, "body": notes, "assets": [self.apk_asset]}),
        ]
        with patch.object(publish, "gh", side_effect=responses), self.assertRaises(SystemExit) as ctx:
            publish.publish(self.apk, self.checksum, tag, code)
        self.assertEqual(ctx.exception.code, "Draft assets did not match verified files")


class MainEntrypointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.orig_cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.orig_cwd)

        self.apk = self.root / "ScreenRig-github-v2.1.1-arm64.apk"
        self.checksum = self.root / f"{self.apk.name}.sha256"
        self.script = str(GITHUB_DIR / "publish.py")

    def _run_main(self, env, argv=("publish.py", "verify")):
        with patch.dict(os.environ, env, clear=False), patch.object(sys, "argv", list(argv)):
            runpy.run_path(self.script, run_name="__main__")

    def test_main_rejects_invalid_ref_or_repository(self):
        cases = [
            {"GITHUB_REF_NAME": "main", "GITHUB_REPOSITORY": publish.REPO},
            {"GITHUB_REF_NAME": "ota/v2.1.1-7", "GITHUB_REPOSITORY": publish.REPO},
            {"GITHUB_REF_NAME": "ota/v2.1.1-7-12345.1", "GITHUB_REPOSITORY": "other/repo"},
        ]
        for env in cases:
            with self.subTest(env=env), self.assertRaises(SystemExit) as ctx:
                self._run_main(env)
            self.assertEqual(ctx.exception.code, "Wrong delivery ref or repository")

    def test_main_rejects_missing_or_symlinked_release_files(self):
        env = {"GITHUB_REF_NAME": "ota/v2.1.1-7-12345.1", "GITHUB_REPOSITORY": publish.REPO}
        with self.assertRaises(SystemExit) as ctx:
            self._run_main(env)
        self.assertEqual(ctx.exception.code, "Missing release files")

        real_apk = self.root / "real.apk"
        real_apk.write_bytes(b"apk")
        self.apk.symlink_to(real_apk)
        self.checksum.write_text("dummy")
        with self.assertRaises(SystemExit) as ctx:
            self._run_main(env)
        self.assertEqual(ctx.exception.code, "Missing release files")

    def test_main_dispatches_verify_for_valid_delivery_ref(self):
        self.apk.write_bytes(b"signed-apk-content")
        self.checksum.write_text(f"{publish.digest(self.apk)}  {self.apk.name}\n")

        android_home = self.root / "sdk"
        (android_home / "build-tools" / "36.0.0").mkdir(parents=True)
        runner_temp = self.root / "temp"
        runner_temp.mkdir()
        (runner_temp / "screenrig-latest.json").write_text(json.dumps(LATEST_RELEASE))

        env = {
            "GITHUB_REF_NAME": "ota/v2.1.1-7-12345.1",
            "GITHUB_REPOSITORY": publish.REPO,
            "ANDROID_HOME": str(android_home),
            "RUNNER_TEMP": str(runner_temp),
        }
        stdout = io.StringIO()
        with patch("subprocess.check_output", side_effect=[valid_signature(), valid_manifest()]), \
                patch("sys.stdout", stdout):
            self._run_main(env, argv=("publish.py", "verify"))
        self.assertIn(f"Verified {self.apk.name}, versionCode 7", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
