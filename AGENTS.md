# Repository Instructions

This repository publishes signed ScreenRig Android OTA APK releases and SHA-256 checksums via `.github/publish.py` and `.github/workflows/screenrig-ota.yml`.

## Local Verification Commands

Run the exact same checks executed by the `test` job in `.github/workflows/screenrig-ota.yml` from the repository root before pushing:

1. **Python syntax check**
   ```bash
   PYTHONPYCACHEPREFIX=/tmp/pycache python3 -m py_compile .github/publish.py .github/test_publish.py
   ```

2. **Publisher unit tests** (no Android SDK, signing keys, or `GH_TOKEN` required)
   ```bash
   python3 -B -m unittest discover -s .github -p 'test_*.py' -v
   ```

3. **Workflow linting** (requires `actionlint` v1.7.12)
   ```bash
   actionlint -ignore 'unexpected key "queue" for "concurrency" section' .github/workflows/screenrig-ota.yml
   ```
   If `actionlint` is not installed on your `PATH`, download v1.7.12 to `/tmp` (matching CI):
   ```bash
   ACTIONLINT_VERSION=1.7.12
   curl -fsSL "https://github.com/rhysd/actionlint/releases/download/v${ACTIONLINT_VERSION}/actionlint_${ACTIONLINT_VERSION}_linux_amd64.tar.gz" | tar -xz -C /tmp actionlint
   /tmp/actionlint -ignore 'unexpected key "queue" for "concurrency" section' .github/workflows/screenrig-ota.yml
   ```

## Guardrails

- Do not commit `__pycache__/` directories or `.pyc` files (this repository has no `.gitignore`; use `PYTHONPYCACHEPREFIX=/tmp/pycache` and `python3 -B`).
- Keep top-level workflow permissions in `.github/workflows/screenrig-ota.yml` set to `contents: read`, with `contents: write` scoped strictly to the `publish` job.
- Keep the `publish` job gated on `needs: test` and new `ota/v*` branch push creation (`github.event_name == 'push' && startsWith(github.ref, 'refs/heads/ota/v') && github.event.created && !github.event.deleted`), and preserve its isolated `screenrig-public-ota` concurrency queue.
