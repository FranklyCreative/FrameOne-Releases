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
    apk_digest = digest(apk)
    checksum_bytes = checksum.read_bytes()
    checksum_digest = hashlib.sha256(checksum_bytes).hexdigest()
    require(checksum_bytes.decode().strip() == f"{apk_digest}  {apk.name}", "Checksum mismatch")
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
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a", encoding="utf-8") as handle:
            handle.write(f"apk_sha256={apk_digest}\nchecksum_sha256={checksum_digest}\n")
    print(f"Verified {apk.name}, versionCode {code}, SHA-256 {apk_digest}")


def gh(*args):
    return subprocess.check_output(["gh", *args], text=True)


def publish(apk, checksum, tag, code):
    apk_digest = digest(apk)
    checksum_digest = digest(checksum)
    expected_apk = os.environ.get("EXPECTED_APK_SHA256", "")
    expected_checksum = os.environ.get("EXPECTED_CHECKSUM_SHA256", "")
    require(re.fullmatch(r"[0-9a-f]{64}", expected_apk) and apk_digest == expected_apk,
            "APK digest does not match verified output")
    require(re.fullmatch(r"[0-9a-f]{64}", expected_checksum) and checksum_digest == expected_checksum,
            "Checksum digest does not match verified output")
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
    expected = {apk.name: "sha256:" + apk_digest, checksum.name: "sha256:" + checksum_digest}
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


if __name__ == "__main__":
    match = re.fullmatch(r"ota/(v\d+\.\d+\.\d+)-(\d+)-\d+\.\d+", os.environ["GITHUB_REF_NAME"])
    require(match and os.environ["GITHUB_REPOSITORY"] == REPO, "Wrong delivery ref or repository")
    tag, code = match[1], int(match[2])
    apk = Path(f"ScreenRig-github-{tag}-arm64.apk")
    checksum = Path(f"{apk}.sha256")
    require(all(p.is_file() and not p.is_symlink() for p in [apk, checksum]), "Missing release files")
    {"verify": verify, "publish": publish}[sys.argv[1]](apk, checksum, tag, code)
