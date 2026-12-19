# AGENTS.md

Instructions for contributors and coding agents working in `FrameOne-Releases`.

## Local verification commands

Run these exact checks before opening or updating a pull request (they match `.github/workflows/ci.yml`):

```bash
# 1. Check Python syntax for all scripts and tests under .github/
python3 -m py_compile .github/*.py

# 2. Run the publish.py unit test suite (standard library only; no Android SDK or GitHub token required)
python3 -m unittest discover -s .github -p 'test_*.py' -v

# 3. Validate all GitHub Actions workflows under .github/workflows/
actionlint -ignore 'unexpected key "queue" for "concurrency" section'
```

> Note: `python3 -m py_compile` writes bytecode into `.github/__pycache__/`; remove `.github/__pycache__/` before committing if untracked files appear.
>
> Note: The `-ignore` pattern passed to `actionlint` suppresses only the known `actionlint` v1.7.12 false positive for GitHub Actions' `concurrency.queue` key in `.github/workflows/screenrig-ota.yml`.

## Repository guardrails

- Keep `.github/workflows/ci.yml` strictly read-only (`permissions: contents: read`).
- Keep `.github/workflows/screenrig-ota.yml` isolated on `ota/v*` branch pushes with its `screenrig-public-ota` concurrency queue; do not broaden its triggers or permissions for PR checks.
- Unit tests in `.github/test_publish.py` must mock external tools (`apksigner`, `aapt`, `gh`), environment variables, and filesystem inputs so tests run offline without secrets or SDKs.
