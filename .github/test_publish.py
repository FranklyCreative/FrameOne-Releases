"""Unit tests for .github/publish.py."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publish  # noqa: E402


def _make_release_files(tmpdir: Path, tag: str = "v1.2.0"):
    apk = tmpdir / f"ScreenRig-github-{tag}-arm64.apk"
    apk.write_bytes(b"fake-apk-payload")
    checksum = tmpdir / f"{apk.name}.sha256"
    checksum.write_text(f"{publish.digest(apk)}  {apk.name}\n", encoding="utf-8")
    return apk, checksum


def _notes(tag: str, code: int) -> str:
    return (
        f"Signed arm64-v8a ScreenRig Android update.\n\n- versionName: {tag[1:]}\n"
        f"- versionCode: {code}\n- SHA-256 checksum included for in-app verification."
    )


class PublishTest(unittest.TestCase):
    def test_check_upgrade_handles_null_body(self):
        latest = {"tag_name": "v1.1.0", "body": None}
        with self.assertRaisesRegex(SystemExit, "versionCode must increase"):
            publish.check_upgrade(latest, "v1.2.0", 12)

    def test_publish_paginates_past_30_releases_to_find_draft(self):
        tag, code = "v1.2.0", 12
        notes = _notes(tag, code)
        with tempfile.TemporaryDirectory() as tmp:
            apk, checksum = _make_release_files(Path(tmp), tag)
            expected = {
                apk.name: "sha256:" + publish.digest(apk),
                checksum.name: "sha256:" + publish.digest(checksum),
            }
            page1 = [
                {"id": i, "draft": False, "tag_name": f"v1.0.{i}", "body": "", "assets": []}
                for i in range(100)
            ]
            draft_on_page2 = {
                "id": 999,
                "draft": True,
                "tag_name": tag,
                "body": notes,
                "assets": [],
            }
            uploaded_draft = {
                "id": 999,
                "draft": True,
                "tag_name": tag,
                "body": notes,
                "assets": [
                    {"id": 1, "name": apk.name, "state": "uploaded", "digest": expected[apk.name]},
                    {"id": 2, "name": checksum.name, "state": "uploaded", "digest": expected[checksum.name]},
                ],
            }
            calls = []

            def fake_gh(*args):
                calls.append(args)
                if args == ("api", f"repos/{publish.REPO}/releases/latest"):
                    return json.dumps({"tag_name": "v1.1.0", "body": "- versionCode: 11"})
                if args == ("api", "--paginate", "--slurp", f"repos/{publish.REPO}/releases?per_page=100"):
                    return json.dumps([page1, [draft_on_page2]])
                if args[:3] == ("release", "upload", tag):
                    return ""
                if args == ("api", f"repos/{publish.REPO}/releases/999"):
                    return json.dumps(uploaded_draft)
                if args[:3] == ("api", f"repos/{publish.REPO}/releases/999", "-X"):
                    return json.dumps({"html_url": "https://example.invalid/release/v1.2.0"})
                raise AssertionError(f"Unexpected gh call: {args}")

            with mock.patch.object(publish, "gh", side_effect=fake_gh):
                publish.publish(apk, checksum, tag, code)

            # Should NOT have created a duplicate draft via POST
            self.assertFalse(any("-X" in c and "POST" in c for c in calls))
            self.assertIn(
                ("release", "upload", tag, apk, checksum, "--repo", publish.REPO),
                calls,
            )

    def test_publish_deletes_starter_asset_and_reuploads_only_missing(self):
        tag, code = "v1.2.0", 12
        notes = _notes(tag, code)
        with tempfile.TemporaryDirectory() as tmp:
            apk, checksum = _make_release_files(Path(tmp), tag)
            expected = {
                apk.name: "sha256:" + publish.digest(apk),
                checksum.name: "sha256:" + publish.digest(checksum),
            }
            existing_draft = {
                "id": 500,
                "draft": True,
                "tag_name": tag,
                "body": notes,
                "assets": [
                    {"id": 101, "name": apk.name, "state": "starter", "digest": None},
                    {"id": 102, "name": checksum.name, "state": "uploaded", "digest": expected[checksum.name]},
                ],
            }
            refreshed_draft = {
                "id": 500,
                "draft": True,
                "tag_name": tag,
                "body": notes,
                "assets": [
                    {"id": 103, "name": apk.name, "state": "uploaded", "digest": expected[apk.name]},
                    {"id": 102, "name": checksum.name, "state": "uploaded", "digest": expected[checksum.name]},
                ],
            }
            calls = []

            def fake_gh(*args):
                calls.append(args)
                if args == ("api", f"repos/{publish.REPO}/releases/latest"):
                    return json.dumps({"tag_name": "v1.1.0", "body": "- versionCode: 11"})
                if args == ("api", "--paginate", "--slurp", f"repos/{publish.REPO}/releases?per_page=100"):
                    return json.dumps([[existing_draft]])
                if args == ("api", "-X", "DELETE", f"repos/{publish.REPO}/releases/assets/101"):
                    return ""
                if args[:3] == ("release", "upload", tag):
                    return ""
                if args == ("api", f"repos/{publish.REPO}/releases/500"):
                    return json.dumps(refreshed_draft)
                if args[:3] == ("api", f"repos/{publish.REPO}/releases/500", "-X"):
                    return json.dumps({"html_url": "https://example.invalid/release/v1.2.0"})
                raise AssertionError(f"Unexpected gh call: {args}")

            with mock.patch.object(publish, "gh", side_effect=fake_gh):
                publish.publish(apk, checksum, tag, code)

            self.assertIn(
                ("api", "-X", "DELETE", f"repos/{publish.REPO}/releases/assets/101"),
                calls,
            )
            self.assertIn(
                ("release", "upload", tag, apk, "--repo", publish.REPO),
                calls,
            )

    def test_publish_rejects_finalized_digest_mismatch(self):
        tag, code = "v1.2.0", 12
        notes = _notes(tag, code)
        with tempfile.TemporaryDirectory() as tmp:
            apk, checksum = _make_release_files(Path(tmp), tag)
            tampered_draft = {
                "id": 501,
                "draft": True,
                "tag_name": tag,
                "body": notes,
                "assets": [
                    {"id": 201, "name": apk.name, "state": "uploaded", "digest": "sha256:deadbeef"},
                ],
            }

            def fake_gh(*args):
                if args == ("api", f"repos/{publish.REPO}/releases/latest"):
                    return json.dumps({"tag_name": "v1.1.0", "body": "- versionCode: 11"})
                if args == ("api", "--paginate", "--slurp", f"repos/{publish.REPO}/releases?per_page=100"):
                    return json.dumps([[tampered_draft]])
                raise AssertionError(f"Unexpected gh call: {args}")

            with mock.patch.object(publish, "gh", side_effect=fake_gh):
                with self.assertRaisesRegex(SystemExit, "Unexpected existing attachment"):
                    publish.publish(apk, checksum, tag, code)

    def test_publish_rejects_unexpected_filename_even_when_starter(self):
        tag, code = "v1.2.0", 12
        notes = _notes(tag, code)
        with tempfile.TemporaryDirectory() as tmp:
            apk, checksum = _make_release_files(Path(tmp), tag)
            draft = {
                "id": 502,
                "draft": True,
                "tag_name": tag,
                "body": notes,
                "assets": [
                    {"id": 301, "name": "unexpected.apk", "state": "starter", "digest": None},
                ],
            }

            def fake_gh(*args):
                if args == ("api", f"repos/{publish.REPO}/releases/latest"):
                    return json.dumps({"tag_name": "v1.1.0", "body": "- versionCode: 11"})
                if args == ("api", "--paginate", "--slurp", f"repos/{publish.REPO}/releases?per_page=100"):
                    return json.dumps([[draft]])
                raise AssertionError(f"Unexpected gh call: {args}")

            with mock.patch.object(publish, "gh", side_effect=fake_gh):
                with self.assertRaisesRegex(SystemExit, "Unexpected existing attachment"):
                    publish.publish(apk, checksum, tag, code)

    def test_publish_handles_null_draft_body(self):
        tag, code = "v1.2.0", 12
        with tempfile.TemporaryDirectory() as tmp:
            apk, checksum = _make_release_files(Path(tmp), tag)
            null_body_draft = {
                "id": 503,
                "draft": True,
                "tag_name": tag,
                "body": None,
                "assets": [],
            }

            def fake_gh(*args):
                if args == ("api", f"repos/{publish.REPO}/releases/latest"):
                    return json.dumps({"tag_name": "v1.1.0", "body": "- versionCode: 11"})
                if args == ("api", "--paginate", "--slurp", f"repos/{publish.REPO}/releases?per_page=100"):
                    return json.dumps([[null_body_draft]])
                raise AssertionError(f"Unexpected gh call: {args}")

            with mock.patch.object(publish, "gh", side_effect=fake_gh):
                with self.assertRaisesRegex(SystemExit, "Refusing to modify a different draft"):
                    publish.publish(apk, checksum, tag, code)


class VerifyTest(unittest.TestCase):
    def _setup_verify_env(self, tmpdir: Path, tag: str = "v1.2.0", code: int = 12,
                          latest_body: str = "Release — äöü\n- versionCode: 11"):
        apk, checksum = _make_release_files(tmpdir, tag)
        sdk_root = tmpdir / "android-sdk"
        (sdk_root / "build-tools" / "35.0.0").mkdir(parents=True)
        runner_temp = tmpdir / "runner-temp"
        runner_temp.mkdir()
        (runner_temp / "screenrig-latest.json").write_text(
            json.dumps({"tag_name": "v1.1.0", "body": latest_body}, ensure_ascii=False),
            encoding="utf-8",
        )
        return apk, checksum, sdk_root, runner_temp

    def test_verify_uppercase_signer_utf8_and_android_sdk_root_fallback(self):
        tag, code = "v1.2.0", 12
        with tempfile.TemporaryDirectory() as tmp:
            apk, checksum, sdk_root, runner_temp = self._setup_verify_env(Path(tmp), tag, code)
            env = {
                "ANDROID_SDK_ROOT": str(sdk_root),
                "RUNNER_TEMP": str(runner_temp),
            }
            apksigner_out = f"Signer #1 certificate SHA-256 digest: {publish.SIGNER.upper()}\n"
            aapt_out = (
                f"package: name='com.frankonedigital.screenrig' versionCode='{code}' versionName='{tag[1:]}'\n"
                "uses-permission: name='android.permission.REQUEST_INSTALL_PACKAGES'\n"
                "native-code: 'arm64-v8a'\n"
            )

            def fake_check_output(cmd, text=True):
                if Path(cmd[0]).name == "apksigner":
                    return apksigner_out
                if Path(cmd[0]).name == "aapt":
                    return aapt_out
                raise AssertionError(f"Unexpected subprocess call: {cmd}")

            read_encodings = []
            orig_read_text = Path.read_text

            def spy_read_text(self_path, *args, **kwargs):
                read_encodings.append((self_path.name, kwargs.get("encoding")))
                return orig_read_text(self_path, *args, **kwargs)

            with mock.patch.dict(os.environ, env, clear=True), \
                 mock.patch.object(publish.subprocess, "check_output", side_effect=fake_check_output), \
                 mock.patch.object(Path, "read_text", autospec=True, side_effect=spy_read_text):
                publish.verify(apk, checksum, tag, code)

            self.assertEqual(
                read_encodings,
                [(checksum.name, "utf-8"), ("screenrig-latest.json", "utf-8")],
            )

    def test_verify_fails_cleanly_when_no_android_sdk_env_set(self):
        tag, code = "v1.2.0", 12
        with tempfile.TemporaryDirectory() as tmp:
            apk, checksum, _sdk_root, runner_temp = self._setup_verify_env(Path(tmp), tag, code)
            with mock.patch.dict(os.environ, {"RUNNER_TEMP": str(runner_temp)}, clear=True):
                with self.assertRaisesRegex(SystemExit, "ANDROID_HOME or ANDROID_SDK_ROOT"):
                    publish.verify(apk, checksum, tag, code)


if __name__ == "__main__":
    unittest.main()
