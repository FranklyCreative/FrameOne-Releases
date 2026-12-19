"""Only accept signed, strictly newer ScreenRig APKs on temporary OTA refs."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

REPO = "FranklyCreative/FrameOne-Releases"
SIGNER = "98ee7414a8d49d67e0885ccc1e91667af358b2b48a002fb00c9c5f3263e3b511"


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def version(value):
    require(re.fullmatch(r"v\d+\.\d+\.\d+", value), "Expected vX.Y.Z")
    return tuple(map(int, value[1:].split(".")))


def check_upgrade(latest, tag, code):
    previous = re.search(r"(?m)^- versionCode: (\d+)\s*$", latest["body"])
    require(previous and code > int(previous[1]), "versionCode must increase")
    require(version(tag) > version(latest["tag_name"]), "Release tag must increase")


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def verify(apk, checksum, tag, code):
    require(checksum.read_text().strip() == f"{digest(apk)}  {apk.name}", "Checksum mismatch")
    sdk = Path(os.environ["ANDROID_HOME"]) / "build-tools"
    tools = max((p for p in sdk.iterdir() if re.fullmatch(r"\d+\.\d+\.\d+", p.name)),
                key=lambda p: version("v" + p.name))
    signature = subprocess.check_output(
        [tools / "apksigner", "verify", "--print-certs", apk], text=True)
    signers = re.findall(r"certificate SHA-256 digest: ([a-fA-F0-9]{64})", signature)
    require(set(signers) == {SIGNER}, "Unexpected signing certificate")
    manifest = subprocess.check_output([tools / "aapt", "dump", "badging", apk], text=True)
    expected = f"package: name='com.frankonedigital.screenrig' versionCode='{code}' versionName='{tag[1:]}'"
    require(manifest.startswith(expected) and "application-debuggable" not in manifest,
            "Package, version or build type mismatch")
    require("native-code: 'arm64-v8a'" in manifest and
            "uses-permission: name='android.permission.REQUEST_INSTALL_PACKAGES'" in manifest,
            "Expected the arm64 GitHub flavor")
    # The preceding step uses GitHub's API quota without passing a token to the
    # package inspection tools. Publish checks the live version again before writing.
    latest = Path(os.environ["RUNNER_TEMP"]) / "screenrig-latest.json"
    check_upgrade(json.loads(latest.read_text()), tag, code)
    print(f"Verified {apk.name}, versionCode {code}, SHA-256 {digest(apk)}")


def gh(*args):
    return subprocess.check_output(["gh", *args], text=True)


def publish(apk, checksum, tag, code):
    check_upgrade(json.loads(gh("api", f"repos/{REPO}/releases/latest")), tag, code)
    notes = (f"Signed arm64-v8a ScreenRig Android update.\n\n- versionName: {tag[1:]}\n"
             f"- versionCode: {code}\n- SHA-256 checksum included for in-app verification.")
    files = [apk, checksum]
    endpoint = f"repos/{REPO}/releases"
    draft = next((r for r in json.loads(gh("api", endpoint))
                  if r["draft"] and r["tag_name"] == tag), None)
    if not draft:
        draft = json.loads(gh("api", endpoint, "-X", "POST", "-f", f"tag_name={tag}",
                              "-f", "target_commitish=main", "-f", f"name=ScreenRig {tag}",
                              "-f", f"body={notes}", "-F", "draft=true"))
    require(draft["draft"] and draft["body"].replace("\r\n", "\n") == notes,
            "Refusing to modify a different draft")
    url = f'{endpoint}/{draft["id"]}'
    expected = {f.name: "sha256:" + digest(f) for f in files}
    for asset in draft["assets"]:
        require(expected.get(asset["name"]) == asset["digest"], "Unexpected existing attachment")
    missing = [f for f in files if not any(a["name"] == f.name for a in draft["assets"])]
    if missing:
        gh("release", "upload", tag, *missing, "--repo", REPO)
    draft = json.loads(gh("api", url))
    require(draft["draft"] and {a["name"]: a["digest"] for a in draft["assets"]} == expected,
            "Draft assets did not match verified files")
    release = json.loads(gh("api", url, "-X", "PATCH", "-F", "draft=false",
                            "-F", "prerelease=false", "-f", "make_latest=true"))
    print(release["html_url"])


DELIVERY_REF_RE = re.compile(r"ota/(v\d+\.\d+\.\d+)-(\d+)-\d+\.\d+")


def parse_delivery_ref(ref):
    match = DELIVERY_REF_RE.fullmatch(ref)
    require(match, "Wrong delivery ref")
    return match[1], int(match[2])


def resolve_delivery_files(delivery_dir, tag):
    require(delivery_dir and "\x00" not in delivery_dir, "Missing delivery directory")
    raw_dir = Path(delivery_dir)
    require(".." not in raw_dir.parts, "Path traversal rejected")
    require(raw_dir.exists() and raw_dir.is_dir() and not raw_dir.is_symlink(),
            "Invalid delivery directory")
    base = raw_dir.resolve(strict=True)
    apk_name = f"ScreenRig-github-{tag}-arm64.apk"
    checksum_name = f"{apk_name}.sha256"
    files = []
    for name in (apk_name, checksum_name):
        candidate = base / name
        require(not candidate.is_symlink() and candidate.is_file(), "Missing release files")
        resolved = candidate.resolve(strict=True)
        require(resolved.parent == base, "Path traversal rejected")
        files.append(resolved)
    return files[0], files[1]


if __name__ == "__main__":
    require(len(sys.argv) in (3, 4) and sys.argv[1] in ("verify", "publish"),
            "Usage: publish.py <verify|publish> <delivery_dir> [delivery_branch]")
    require(os.environ.get("GITHUB_REPOSITORY") == REPO, "Wrong delivery ref or repository")
    delivery_ref = sys.argv[3] if len(sys.argv) == 4 else os.environ.get("DELIVERY_BRANCH", "")
    tag, code = parse_delivery_ref(delivery_ref)
    apk, checksum = resolve_delivery_files(sys.argv[2], tag)
    {"verify": verify, "publish": publish}[sys.argv[1]](apk, checksum, tag, code)
