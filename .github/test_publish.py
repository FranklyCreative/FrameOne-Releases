import contextlib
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

import publish  # noqa: E402

LATEST = {
    "tag_name": "v2.1.0",
    "body": (
        "Signed arm64-v8a ScreenRig Android update.\n\n"
        "- versionName: 2.1.0\n"
        "- versionCode: 6\n"
        "- SHA-256 checksum included for in-app verification."
    ),
}


def valid_signature(signer=publish.SIGNER):
    return (
        f"Signer #1 certificate SHA-256 digest: {signer}\n"
        f"Source Stamp Signer certificate SHA-256 digest: {signer}\n"
    )


def valid_manifest(
    package="com.frankonedigital.screenrig",
    code=7,
    name="2.1.1",
    debuggable=False,
    arm64=True,
    request_install=True,
):
    lines = [
        f"package: name='{package}' versionCode='{code}' versionName='{name}'",
        "sdkVersion:'26'",
    ]
    if debuggable:
        lines.append("application-debuggable")
    if request_install:
        lines.append(
            "uses-permission: name='android.permission.REQUEST_INSTALL_PACKAGES'"
        )
    if arm64:
        lines.append("native-code: 'arm64-v8a'")
    return "\n".join(lines) + "\n"


def expected_notes(tag="v2.1.1", code=7):
    return (
        f"Signed arm64-v8a ScreenRig Android update.\n\n"
        f"- versionName: {tag[1:]}\n"
        f"- versionCode: {code}\n"
        f"- SHA-256 checksum included for in-app verification."
    )


class PublishHelpersTest(unittest.TestCase):
    def test_require_passes_when_truthy_and_exits_when_falsy(self):
        publish.require(True, "should not fail")
        publish.require("non-empty", "should not fail")
        with self.assertRaises(SystemExit) as ctx:
            publish.require(False, "boom")
        self.assertEqual(ctx.exception.code, "boom")

    def test_version_parses_semver_and_rejects_invalid_strings(self):
        self.assertEqual(publish.version("v0.0.1"), (0, 0, 1))
        self.assertEqual(publish.version("v2.10.3"), (2, 10, 3))
        self.assertGreater(publish.version("v2.10.0"), publish.version("v2.9.9"))

        for invalid in ("2.1.0", "v2.1", "v2.1.0.1", "v2.1.0-beta", "v2.a.0", ""):
            with self.subTest(invalid=invalid):
                with self.assertRaises(SystemExit) as ctx:
                    publish.version(invalid)
                self.assertEqual(ctx.exception.code, "Expected vX.Y.Z")

    def test_check_upgrade_accepts_strictly_newer_version_and_code(self):
        publish.check_upgrade(LATEST, "v2.1.1", 7)
        publish.check_upgrade(
            {"tag_name": "v2.9.0", "body": "- versionCode: 9\r\n"},
            "v2.10.0",
            10,
        )

    def test_check_upgrade_rejects_missing_or_non_increasing_metadata(self):
        cases = [
            ({"tag_name": "v2.1.0", "body": "no code here"}, "v2.1.1", 7, "versionCode must increase"),
            (LATEST, "v2.1.1", 6, "versionCode must increase"),
            (LATEST, "v2.1.1", 5, "versionCode must increase"),
            (LATEST, "v2.1.0", 7, "Release tag must increase"),
            (LATEST, "v2.0.9", 7, "Release tag must increase"),
            (LATEST, "2.1.1", 7, "Expected vX.Y.Z"),
        ]
        for latest, tag, code, message in cases:
            with self.subTest(tag=tag, code=code, message=message):
                with self.assertRaises(SystemExit) as ctx:
                    publish.check_upgrade(latest, tag, code)
                self.assertEqual(ctx.exception.code, message)

    def test_digest_matches_sha256_of_file_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "sample.apk"
            payload = b"screenrig-apk-payload"
            sample.write_bytes(payload)
            self.assertEqual(
                publish.digest(sample),
                hashlib.sha256(payload).hexdigest(),
            )

    def test_gh_invokes_subprocess_with_gh_prefix(self):
        with patch("subprocess.check_output", return_value="{}") as run:
            self.assertEqual(publish.gh("api", "repos/owner/repo"), "{}")
        run.assert_called_once_with(["gh", "api", "repos/owner/repo"], text=True)


class VerifyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

        self.tag = "v2.1.1"
        self.code = 7
        self.apk = self.root / f"ScreenRig-github-{self.tag}-arm64.apk"
        self.apk.write_bytes(b"signed-apk-content")
        self.checksum = self.root / f"{self.apk.name}.sha256"
        self.checksum.write_text(f"{publish.digest(self.apk)}  {self.apk.name}\n")

        self.android_home = self.root / "android-sdk"
        for name in ("9.0.0", "36.1.0", "37.0.0", "37.0.0-rc1", "preview"):
            (self.android_home / "build-tools" / name).mkdir(parents=True)

        self.runner_temp = self.root / "runner-temp"
        self.runner_temp.mkdir()
        (self.runner_temp / "screenrig-latest.json").write_text(json.dumps(LATEST))

        self.env = {
            "ANDROID_HOME": str(self.android_home),
            "RUNNER_TEMP": str(self.runner_temp),
        }

    def test_verify_succeeds_and_uses_highest_build_tools_version(self):
        expected_tools = self.android_home / "build-tools" / "37.0.0"
        stdout = io.StringIO()
        with (
            patch.dict(os.environ, self.env),
            patch(
                "subprocess.check_output",
                side_effect=[valid_signature(), valid_manifest(code=self.code, name="2.1.1")],
            ) as run,
            contextlib.redirect_stdout(stdout),
        ):
            publish.verify(self.apk, self.checksum, self.tag, self.code)

        self.assertEqual(
            run.call_args_list[0].args[0],
            [expected_tools / "apksigner", "verify", "--print-certs", self.apk],
        )
        self.assertEqual(
            run.call_args_list[1].args[0],
            [expected_tools / "aapt", "dump", "badging", self.apk],
        )
        self.assertIn(
            f"Verified {self.apk.name}, versionCode {self.code}, SHA-256 {publish.digest(self.apk)}",
            stdout.getvalue(),
        )

    def test_verify_rejects_checksum_mismatch(self):
        self.checksum.write_text(f"{'0' * 64}  {self.apk.name}\n")
        with patch.dict(os.environ, self.env), patch("subprocess.check_output") as run:
            with self.assertRaises(SystemExit) as ctx:
                publish.verify(self.apk, self.checksum, self.tag, self.code)
        self.assertEqual(ctx.exception.code, "Checksum mismatch")
        run.assert_not_called()

    def test_verify_rejects_unexpected_signing_certificates(self):
        other_cert = "a" * 64
        bad_signatures = [
            "No certificate lines here\n",
            valid_signature(other_cert),
            valid_signature(publish.SIGNER.upper()),
            valid_signature(publish.SIGNER) + f"Signer #2 certificate SHA-256 digest: {other_cert}\n",
        ]
        for sig_output in bad_signatures:
            with self.subTest(sig_output=sig_output):
                with (
                    patch.dict(os.environ, self.env),
                    patch("subprocess.check_output", return_value=sig_output),
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        publish.verify(self.apk, self.checksum, self.tag, self.code)
                self.assertEqual(ctx.exception.code, "Unexpected signing certificate")

    def test_verify_rejects_invalid_manifest_package_version_or_build_type(self):
        bad_manifests = [
            valid_manifest(package="com.example.wrong", code=self.code, name="2.1.1"),
            valid_manifest(code=99, name="2.1.1"),
            valid_manifest(code=self.code, name="2.1.0"),
            valid_manifest(code=self.code, name="2.1.1", debuggable=True),
        ]
        for manifest in bad_manifests:
            with self.subTest(manifest=manifest):
                with (
                    patch.dict(os.environ, self.env),
                    patch("subprocess.check_output", side_effect=[valid_signature(), manifest]),
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        publish.verify(self.apk, self.checksum, self.tag, self.code)
                self.assertEqual(
                    ctx.exception.code, "Package, version or build type mismatch"
                )

    def test_verify_rejects_non_arm64_or_missing_install_permission(self):
        for manifest in (
            valid_manifest(code=self.code, name="2.1.1", arm64=False),
            valid_manifest(code=self.code, name="2.1.1", request_install=False),
        ):
            with self.subTest(manifest=manifest):
                with (
                    patch.dict(os.environ, self.env),
                    patch("subprocess.check_output", side_effect=[valid_signature(), manifest]),
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        publish.verify(self.apk, self.checksum, self.tag, self.code)
                self.assertEqual(ctx.exception.code, "Expected the arm64 GitHub flavor")

    def test_verify_rejects_stale_version_against_latest_metadata(self):
        (self.runner_temp / "screenrig-latest.json").write_text(
            json.dumps({"tag_name": "v2.1.1", "body": "- versionCode: 7\n"})
        )
        with (
            patch.dict(os.environ, self.env),
            patch(
                "subprocess.check_output",
                side_effect=[valid_signature(), valid_manifest(code=self.code, name="2.1.1")],
            ),
        ):
            with self.assertRaises(SystemExit) as ctx:
                publish.verify(self.apk, self.checksum, self.tag, self.code)
        self.assertEqual(ctx.exception.code, "versionCode must increase")


class PublishReleaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

        self.tag = "v2.1.1"
        self.code = 7
        self.apk = self.root / f"ScreenRig-github-{self.tag}-arm64.apk"
        self.apk.write_bytes(b"signed-apk-content")
        self.checksum = self.root / f"{self.apk.name}.sha256"
        self.checksum.write_text(f"{publish.digest(self.apk)}  {self.apk.name}\n")

        self.apk_asset = {"name": self.apk.name, "digest": "sha256:" + publish.digest(self.apk)}
        self.checksum_asset = {
            "name": self.checksum.name,
            "digest": "sha256:" + publish.digest(self.checksum),
        }
        self.notes = expected_notes(self.tag, self.code)

    def test_publish_creates_draft_uploads_both_files_and_publishes(self):
        created_draft = {
            "id": 42,
            "draft": True,
            "tag_name": self.tag,
            "body": self.notes,
            "assets": [],
        }
        uploaded_draft = dict(created_draft, assets=[self.apk_asset, self.checksum_asset])
        published = {"html_url": f"https://github.com/{publish.REPO}/releases/tag/{self.tag}"}

        stdout = io.StringIO()
        with (
            patch(
                "publish.gh",
                side_effect=[
                    json.dumps(LATEST),
                    json.dumps([]),
                    json.dumps(created_draft),
                    "",
                    json.dumps(uploaded_draft),
                    json.dumps(published),
                ],
            ) as gh_mock,
            contextlib.redirect_stdout(stdout),
        ):
            publish.publish(self.apk, self.checksum, self.tag, self.code)

        self.assertEqual(stdout.getvalue().strip(), published["html_url"])
        calls = [call.args for call in gh_mock.call_args_list]
        self.assertEqual(calls[0], ("api", f"repos/{publish.REPO}/releases/latest"))
        self.assertEqual(calls[1], ("api", f"repos/{publish.REPO}/releases"))
        self.assertEqual(calls[2][:4], ("api", f"repos/{publish.REPO}/releases", "-X", "POST"))
        self.assertEqual(
            calls[3],
            ("release", "upload", self.tag, self.apk, self.checksum, "--repo", publish.REPO),
        )
        self.assertEqual(calls[4], ("api", f"repos/{publish.REPO}/releases/42"))
        self.assertEqual(
            calls[5],
            (
                "api",
                f"repos/{publish.REPO}/releases/42",
                "-X",
                "PATCH",
                "-F",
                "draft=false",
                "-F",
                "prerelease=false",
                "-f",
                "make_latest=true",
            ),
        )

    def test_publish_reuses_matching_draft_and_uploads_only_missing_asset(self):
        existing_draft = {
            "id": 99,
            "draft": True,
            "tag_name": self.tag,
            "body": self.notes.replace("\n", "\r\n"),
            "assets": [self.apk_asset],
        }
        completed_draft = dict(existing_draft, assets=[self.apk_asset, self.checksum_asset])
        published = {"html_url": f"https://github.com/{publish.REPO}/releases/tag/{self.tag}"}

        with (
            patch(
                "publish.gh",
                side_effect=[
                    json.dumps(LATEST),
                    json.dumps([existing_draft]),
                    "",
                    json.dumps(completed_draft),
                    json.dumps(published),
                ],
            ) as gh_mock,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            publish.publish(self.apk, self.checksum, self.tag, self.code)

        calls = [call.args for call in gh_mock.call_args_list]
        self.assertEqual(
            calls[2],
            ("release", "upload", self.tag, self.checksum, "--repo", publish.REPO),
        )

    def test_publish_skips_upload_when_existing_draft_has_all_verified_assets(self):
        existing_draft = {
            "id": 100,
            "draft": True,
            "tag_name": self.tag,
            "body": self.notes,
            "assets": [self.apk_asset, self.checksum_asset],
        }
        published = {"html_url": f"https://github.com/{publish.REPO}/releases/tag/{self.tag}"}

        with (
            patch(
                "publish.gh",
                side_effect=[
                    json.dumps(LATEST),
                    json.dumps([existing_draft]),
                    json.dumps(existing_draft),
                    json.dumps(published),
                ],
            ) as gh_mock,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            publish.publish(self.apk, self.checksum, self.tag, self.code)

        self.assertFalse(
            any(call.args[:2] == ("release", "upload") for call in gh_mock.call_args_list)
        )

    def test_publish_rejects_non_increasing_live_release(self):
        with patch("publish.gh", return_value=json.dumps({"tag_name": "v2.1.1", "body": "- versionCode: 7"})):
            with self.assertRaises(SystemExit) as ctx:
                publish.publish(self.apk, self.checksum, self.tag, self.code)
        self.assertEqual(ctx.exception.code, "versionCode must increase")

    def test_publish_refuses_to_modify_draft_with_different_body(self):
        other_draft = {
            "id": 42,
            "draft": True,
            "tag_name": self.tag,
            "body": "Manually written draft notes",
            "assets": [],
        }
        with patch("publish.gh", side_effect=[json.dumps(LATEST), json.dumps([other_draft])]):
            with self.assertRaises(SystemExit) as ctx:
                publish.publish(self.apk, self.checksum, self.tag, self.code)
        self.assertEqual(ctx.exception.code, "Refusing to modify a different draft")

    def test_publish_rejects_unexpected_existing_attachment_or_digest(self):
        bad_assets = [
            [{"name": "extra.bin", "digest": "sha256:" + "f" * 64}],
            [{"name": self.apk.name, "digest": "sha256:" + "0" * 64}],
        ]
        for assets in bad_assets:
            with self.subTest(assets=assets):
                draft = {
                    "id": 42,
                    "draft": True,
                    "tag_name": self.tag,
                    "body": self.notes,
                    "assets": assets,
                }
                with patch("publish.gh", side_effect=[json.dumps(LATEST), json.dumps([draft])]):
                    with self.assertRaises(SystemExit) as ctx:
                        publish.publish(self.apk, self.checksum, self.tag, self.code)
                self.assertEqual(ctx.exception.code, "Unexpected existing attachment")

    def test_publish_rejects_mismatched_assets_or_non_draft_after_upload(self):
        created_draft = {
            "id": 42,
            "draft": True,
            "tag_name": self.tag,
            "body": self.notes,
            "assets": [],
        }
        bad_reloads = [
            dict(created_draft, assets=[self.apk_asset]),
            dict(created_draft, draft=False, assets=[self.apk_asset, self.checksum_asset]),
        ]
        for reloaded in bad_reloads:
            with self.subTest(reloaded=reloaded):
                with patch(
                    "publish.gh",
                    side_effect=[
                        json.dumps(LATEST),
                        json.dumps([]),
                        json.dumps(created_draft),
                        "",
                        json.dumps(reloaded),
                    ],
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        publish.publish(self.apk, self.checksum, self.tag, self.code)
                self.assertEqual(
                    ctx.exception.code, "Draft assets did not match verified files"
                )


class MainEntrypointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.script = GITHUB_DIR / "publish.py"
        self.tag = "v2.1.1"
        self.code = 7
        self.ref = f"ota/{self.tag}-{self.code}-12345.1"

    def _run_main(self, action, env, cwd=None):
        previous_cwd = os.getcwd()
        os.chdir(cwd or self.root)
        try:
            with (
                patch.dict(os.environ, env, clear=False),
                patch.object(sys, "argv", [str(self.script), action]),
            ):
                runpy.run_path(str(self.script), run_name="__main__")
        finally:
            os.chdir(previous_cwd)

    def test_main_rejects_wrong_ref_or_repository(self):
        cases = [
            ("main", publish.REPO),
            ("ota/v2.1.1", publish.REPO),
            ("ota/v2.1.1-7-12345", publish.REPO),
            (self.ref, "OtherOrg/FrameOne-Releases"),
        ]
        for ref_name, repo in cases:
            with self.subTest(ref_name=ref_name, repo=repo):
                with self.assertRaises(SystemExit) as ctx:
                    self._run_main(
                        "verify",
                        {"GITHUB_REF_NAME": ref_name, "GITHUB_REPOSITORY": repo},
                    )
                self.assertEqual(ctx.exception.code, "Wrong delivery ref or repository")

    def test_main_rejects_missing_or_symlinked_release_files(self):
        env = {"GITHUB_REF_NAME": self.ref, "GITHUB_REPOSITORY": publish.REPO}
        apk = self.root / f"ScreenRig-github-{self.tag}-arm64.apk"
        checksum = self.root / f"{apk.name}.sha256"

        # Neither file exists.
        with self.assertRaises(SystemExit) as ctx:
            self._run_main("verify", env)
        self.assertEqual(ctx.exception.code, "Missing release files")

        # Only APK exists.
        apk.write_bytes(b"apk")
        with self.assertRaises(SystemExit) as ctx:
            self._run_main("verify", env)
        self.assertEqual(ctx.exception.code, "Missing release files")

        # Symlinked checksum file must be rejected.
        real_checksum = self.root / "real.sha256"
        real_checksum.write_text("dummy")
        checksum.symlink_to(real_checksum)
        with self.assertRaises(SystemExit) as ctx:
            self._run_main("verify", env)
        self.assertEqual(ctx.exception.code, "Missing release files")

    def test_main_dispatches_verify_and_publish_for_valid_inputs(self):
        apk = self.root / f"ScreenRig-github-{self.tag}-arm64.apk"
        apk.write_bytes(b"signed-apk-content")
        checksum = self.root / f"{apk.name}.sha256"
        checksum.write_text(f"{publish.digest(apk)}  {apk.name}\n")

        android_home = self.root / "sdk"
        (android_home / "build-tools" / "37.0.0").mkdir(parents=True)
        runner_temp = self.root / "temp"
        runner_temp.mkdir()
        (runner_temp / "screenrig-latest.json").write_text(json.dumps(LATEST))

        env = {
            "GITHUB_REF_NAME": self.ref,
            "GITHUB_REPOSITORY": publish.REPO,
            "ANDROID_HOME": str(android_home),
            "RUNNER_TEMP": str(runner_temp),
        }

        stdout = io.StringIO()
        with (
            patch(
                "subprocess.check_output",
                side_effect=[valid_signature(), valid_manifest(code=self.code, name="2.1.1")],
            ),
            contextlib.redirect_stdout(stdout),
        ):
            self._run_main("verify", env)
        self.assertIn(f"Verified {apk.name}", stdout.getvalue())

        apk_asset = {"name": apk.name, "digest": "sha256:" + publish.digest(apk)}
        checksum_asset = {"name": checksum.name, "digest": "sha256:" + publish.digest(checksum)}
        draft = {
            "id": 7,
            "draft": True,
            "tag_name": self.tag,
            "body": expected_notes(self.tag, self.code),
            "assets": [apk_asset, checksum_asset],
        }
        published = {"html_url": f"https://github.com/{publish.REPO}/releases/tag/{self.tag}"}

        stdout = io.StringIO()
        with (
            patch(
                "subprocess.check_output",
                side_effect=[
                    json.dumps(LATEST),
                    json.dumps([draft]),
                    json.dumps(draft),
                    json.dumps(published),
                ],
            ),
            contextlib.redirect_stdout(stdout),
        ):
            self._run_main("publish", env)
        self.assertEqual(stdout.getvalue().strip(), published["html_url"])

        with self.assertRaises(KeyError):
            self._run_main("unknown", env)


if __name__ == "__main__":
    unittest.main()
