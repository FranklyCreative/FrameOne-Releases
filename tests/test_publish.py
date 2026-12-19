"""Unit tests for .github/publish.py."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

PUBLISH_PATH = Path(__file__).resolve().parent.parent / ".github" / "publish.py"
SPEC = importlib.util.spec_from_file_location("publish", PUBLISH_PATH)
publish = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publish)


def sha256_digest(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


class PublishTestBase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        tmp = Path(self.tmpdir.name)
        self.tag = "v1.2.3"
        self.code = 42
        self.apk = tmp / f"ScreenRig-github-{self.tag}-arm64.apk"
        self.checksum = tmp / f"{self.apk.name}.sha256"
        self.apk_bytes = b"fake-signed-apk-bytes"
        self.apk.write_bytes(self.apk_bytes)
        apk_hash = hashlib.sha256(self.apk_bytes).hexdigest()
        self.checksum_bytes = f"{apk_hash}  {self.apk.name}\n".encode()
        self.checksum.write_bytes(self.checksum_bytes)
        self.expected_notes = (
            f"Signed arm64-v8a ScreenRig Android update.\n\n"
            f"- versionName: {self.tag[1:]}\n"
            f"- versionCode: {self.code}\n"
            f"- SHA-256 checksum included for in-app verification."
        )
        self.latest_release = {
            "tag_name": "v1.2.2",
            "body": "Signed arm64-v8a ScreenRig Android update.\n\n- versionName: 1.2.2\n- versionCode: 41\n",
        }


class NullReleaseNotesTests(PublishTestBase):
    def test_check_upgrade_handles_null_body(self):
        with self.assertRaises(SystemExit) as ctx:
            publish.check_upgrade({"tag_name": "v1.0.0", "body": None}, "v1.1.0", 2)
        self.assertEqual(str(ctx.exception), "versionCode must increase")

    def test_check_upgrade_handles_missing_body_key(self):
        with self.assertRaises(SystemExit) as ctx:
            publish.check_upgrade({"tag_name": "v1.0.0"}, "v1.1.0", 2)
        self.assertEqual(str(ctx.exception), "versionCode must increase")

    def test_publish_handles_null_draft_body(self):
        endpoint = f"repos/{publish.REPO}/releases"
        draft = {
            "id": 99,
            "draft": True,
            "tag_name": self.tag,
            "body": None,
            "assets": [],
        }

        def fake_gh(*args):
            if args == ("api", f"{endpoint}/latest"):
                return json.dumps(self.latest_release)
            if args == ("api", f"{endpoint}?per_page=100&page=1"):
                return json.dumps([draft])
            raise AssertionError(f"Unexpected gh call: {args}")

        with mock.patch.object(publish, "gh", side_effect=fake_gh):
            with self.assertRaises(SystemExit) as ctx:
                publish.publish(self.apk, self.checksum, self.tag, self.code)
        self.assertEqual(str(ctx.exception), "Refusing to modify a different draft")


class PaginationTests(PublishTestBase):
    def test_finds_existing_draft_on_second_page(self):
        endpoint = f"repos/{publish.REPO}/releases"
        page1 = [
            {"id": i, "draft": False, "tag_name": f"v1.0.{i}", "body": ""}
            for i in range(100)
        ]
        draft_on_page2 = {
            "id": 500,
            "draft": True,
            "tag_name": self.tag,
            "body": self.expected_notes,
            "assets": [],
        }
        uploaded_assets = [
            {
                "id": 1001,
                "name": self.apk.name,
                "state": "uploaded",
                "digest": sha256_digest(self.apk_bytes),
            },
            {
                "id": 1002,
                "name": self.checksum.name,
                "state": "uploaded",
                "digest": sha256_digest(self.checksum_bytes),
            },
        ]
        calls = []

        def fake_gh(*args):
            calls.append(args)
            if args == ("api", f"{endpoint}/latest"):
                return json.dumps(self.latest_release)
            if args == ("api", f"{endpoint}?per_page=100&page=1"):
                return json.dumps(page1)
            if args == ("api", f"{endpoint}?per_page=100&page=2"):
                return json.dumps([draft_on_page2])
            if args[:3] == ("release", "upload", self.tag):
                return ""
            if args == ("api", f"{endpoint}/500"):
                return json.dumps({**draft_on_page2, "assets": uploaded_assets})
            if args[:4] == ("api", f"{endpoint}/500", "-X", "PATCH"):
                return json.dumps({"html_url": "https://example.invalid/release/500"})
            raise AssertionError(f"Unexpected gh call: {args}")

        with mock.patch.object(publish, "gh", side_effect=fake_gh):
            publish.publish(self.apk, self.checksum, self.tag, self.code)

        self.assertIn(("api", f"{endpoint}?per_page=100&page=1"), calls)
        self.assertIn(("api", f"{endpoint}?per_page=100&page=2"), calls)
        # Should reuse existing draft instead of POSTing a new one.
        self.assertFalse(any(c[:4] == ("api", endpoint, "-X", "POST") for c in calls))

    def test_creates_draft_after_scanning_multiple_pages(self):
        endpoint = f"repos/{publish.REPO}/releases"
        page1 = [
            {"id": i, "draft": False, "tag_name": f"v1.0.{i}", "body": ""}
            for i in range(100)
        ]
        page2 = [
            {"id": 200, "draft": False, "tag_name": "v1.1.0", "body": ""}
        ]
        created_draft = {
            "id": 600,
            "draft": True,
            "tag_name": self.tag,
            "body": self.expected_notes,
            "assets": [],
        }
        uploaded_assets = [
            {
                "id": 2001,
                "name": self.apk.name,
                "state": "uploaded",
                "digest": sha256_digest(self.apk_bytes),
            },
            {
                "id": 2002,
                "name": self.checksum.name,
                "state": "uploaded",
                "digest": sha256_digest(self.checksum_bytes),
            },
        ]
        calls = []

        def fake_gh(*args):
            calls.append(args)
            if args == ("api", f"{endpoint}/latest"):
                return json.dumps(self.latest_release)
            if args == ("api", f"{endpoint}?per_page=100&page=1"):
                return json.dumps(page1)
            if args == ("api", f"{endpoint}?per_page=100&page=2"):
                return json.dumps(page2)
            if args[:4] == ("api", endpoint, "-X", "POST"):
                return json.dumps(created_draft)
            if args[:3] == ("release", "upload", self.tag):
                return ""
            if args == ("api", f"{endpoint}/600"):
                return json.dumps({**created_draft, "assets": uploaded_assets})
            if args[:4] == ("api", f"{endpoint}/600", "-X", "PATCH"):
                return json.dumps({"html_url": "https://example.invalid/release/600"})
            raise AssertionError(f"Unexpected gh call: {args}")

        with mock.patch.object(publish, "gh", side_effect=fake_gh):
            publish.publish(self.apk, self.checksum, self.tag, self.code)

        self.assertIn(("api", f"{endpoint}?per_page=100&page=1"), calls)
        self.assertIn(("api", f"{endpoint}?per_page=100&page=2"), calls)
        self.assertTrue(any(c[:4] == ("api", endpoint, "-X", "POST") for c in calls))

    def test_stops_paginating_when_draft_found_on_first_page(self):
        endpoint = f"repos/{publish.REPO}/releases"
        draft = {
            "id": 700,
            "draft": True,
            "tag_name": self.tag,
            "body": self.expected_notes,
            "assets": [
                {
                    "id": 3001,
                    "name": self.apk.name,
                    "state": "uploaded",
                    "digest": sha256_digest(self.apk_bytes),
                },
                {
                    "id": 3002,
                    "name": self.checksum.name,
                    "state": "uploaded",
                    "digest": sha256_digest(self.checksum_bytes),
                },
            ],
        }
        page1 = [draft] + [
            {"id": i, "draft": False, "tag_name": f"v1.0.{i}", "body": ""}
            for i in range(99)
        ]
        calls = []

        def fake_gh(*args):
            calls.append(args)
            if args == ("api", f"{endpoint}/latest"):
                return json.dumps(self.latest_release)
            if args == ("api", f"{endpoint}?per_page=100&page=1"):
                return json.dumps(page1)
            if args == ("api", f"{endpoint}/700"):
                return json.dumps(draft)
            if args[:4] == ("api", f"{endpoint}/700", "-X", "PATCH"):
                return json.dumps({"html_url": "https://example.invalid/release/700"})
            raise AssertionError(f"Unexpected gh call: {args}")

        with mock.patch.object(publish, "gh", side_effect=fake_gh):
            publish.publish(self.apk, self.checksum, self.tag, self.code)

        self.assertIn(("api", f"{endpoint}?per_page=100&page=1"), calls)
        self.assertNotIn(("api", f"{endpoint}?per_page=100&page=2"), calls)


class AssetRetryCleanupTests(PublishTestBase):
    def test_deletes_starter_asset_and_reuploads(self):
        endpoint = f"repos/{publish.REPO}/releases"
        draft = {
            "id": 800,
            "draft": True,
            "tag_name": self.tag,
            "body": self.expected_notes,
            "assets": [
                {
                    "id": 4001,
                    "name": self.apk.name,
                    "state": "starter",
                    "digest": None,
                },
                {
                    "id": 4002,
                    "name": self.checksum.name,
                    "state": "uploaded",
                    "digest": sha256_digest(self.checksum_bytes),
                },
            ],
        }
        final_assets = [
            {
                "id": 4003,
                "name": self.apk.name,
                "state": "uploaded",
                "digest": sha256_digest(self.apk_bytes),
            },
            {
                "id": 4002,
                "name": self.checksum.name,
                "state": "uploaded",
                "digest": sha256_digest(self.checksum_bytes),
            },
        ]
        calls = []

        def fake_gh(*args):
            calls.append(args)
            if args == ("api", f"{endpoint}/latest"):
                return json.dumps(self.latest_release)
            if args == ("api", f"{endpoint}?per_page=100&page=1"):
                return json.dumps([draft])
            if args == ("api", f"{endpoint}/assets/4001", "-X", "DELETE"):
                return ""
            if args == ("release", "upload", self.tag, self.apk, "--repo", publish.REPO):
                return ""
            if args == ("api", f"{endpoint}/800"):
                return json.dumps({**draft, "assets": final_assets})
            if args[:4] == ("api", f"{endpoint}/800", "-X", "PATCH"):
                return json.dumps({"html_url": "https://example.invalid/release/800"})
            raise AssertionError(f"Unexpected gh call: {args}")

        with mock.patch.object(publish, "gh", side_effect=fake_gh):
            publish.publish(self.apk, self.checksum, self.tag, self.code)

        delete_idx = calls.index(("api", f"{endpoint}/assets/4001", "-X", "DELETE"))
        upload_idx = calls.index(("release", "upload", self.tag, self.apk, "--repo", publish.REPO))
        self.assertLess(delete_idx, upload_idx)

    def test_deletes_mismatched_matching_name_and_orphan_starter_assets(self):
        endpoint = f"repos/{publish.REPO}/releases"
        draft = {
            "id": 801,
            "draft": True,
            "tag_name": self.tag,
            "body": self.expected_notes,
            "assets": [
                {
                    "id": 5001,
                    "name": self.apk.name,
                    "state": "uploaded",
                    "digest": "sha256:stale-wrong-digest",
                },
                {
                    "id": 5002,
                    "name": "unnamed-partial-upload",
                    "state": "starter",
                    "digest": None,
                },
            ],
        }
        final_assets = [
            {
                "id": 5003,
                "name": self.apk.name,
                "state": "uploaded",
                "digest": sha256_digest(self.apk_bytes),
            },
            {
                "id": 5004,
                "name": self.checksum.name,
                "state": "uploaded",
                "digest": sha256_digest(self.checksum_bytes),
            },
        ]
        calls = []

        def fake_gh(*args):
            calls.append(args)
            if args == ("api", f"{endpoint}/latest"):
                return json.dumps(self.latest_release)
            if args == ("api", f"{endpoint}?per_page=100&page=1"):
                return json.dumps([draft])
            if args in {
                ("api", f"{endpoint}/assets/5001", "-X", "DELETE"),
                ("api", f"{endpoint}/assets/5002", "-X", "DELETE"),
            }:
                return ""
            if args == ("release", "upload", self.tag, self.apk, self.checksum, "--repo", publish.REPO):
                return ""
            if args == ("api", f"{endpoint}/801"):
                return json.dumps({**draft, "assets": final_assets})
            if args[:4] == ("api", f"{endpoint}/801", "-X", "PATCH"):
                return json.dumps({"html_url": "https://example.invalid/release/801"})
            raise AssertionError(f"Unexpected gh call: {args}")

        with mock.patch.object(publish, "gh", side_effect=fake_gh):
            publish.publish(self.apk, self.checksum, self.tag, self.code)

        self.assertIn(("api", f"{endpoint}/assets/5001", "-X", "DELETE"), calls)
        self.assertIn(("api", f"{endpoint}/assets/5002", "-X", "DELETE"), calls)
        self.assertIn(
            ("release", "upload", self.tag, self.apk, self.checksum, "--repo", publish.REPO),
            calls,
        )

    def test_aborts_on_unexpected_non_starter_attachment(self):
        endpoint = f"repos/{publish.REPO}/releases"
        draft = {
            "id": 802,
            "draft": True,
            "tag_name": self.tag,
            "body": self.expected_notes,
            "assets": [
                {
                    "id": 6001,
                    "name": "unrelated.zip",
                    "state": "uploaded",
                    "digest": "sha256:deadbeef",
                },
            ],
        }

        def fake_gh(*args):
            if args == ("api", f"{endpoint}/latest"):
                return json.dumps(self.latest_release)
            if args == ("api", f"{endpoint}?per_page=100&page=1"):
                return json.dumps([draft])
            raise AssertionError(f"Unexpected gh call: {args}")

        with mock.patch.object(publish, "gh", side_effect=fake_gh):
            with self.assertRaises(SystemExit) as ctx:
                publish.publish(self.apk, self.checksum, self.tag, self.code)
        self.assertEqual(str(ctx.exception), "Unexpected existing attachment")


if __name__ == "__main__":
    unittest.main()
