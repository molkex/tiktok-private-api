# Release Readiness Check (`0.8.6` pre-tag, version stays `0.8.5`)

Date: 2026-12-24  
Branch: `t3/verify-sdk-release-build` (base commit `b9e1042`)  
Mode: strictly offline (no live HTTP requests, no PyPI publish, no version bump in `pyproject.toml`).

## Summary

- **Packaging / Build:** PASS (`sdist` + `wheel` built offline via `uv build --offline --python /Users/maksimtkachuk/tiktok/private-core/.venv/bin/python --out-dir /tmp/w43_sdk_dist`; `hatchling 1.33.0` resolved from local `uv` cache).
- **Archive Contents & Exports:** PASS (`README.md`, `CHANGELOG.md`, `LICENSE`, `pyproject.toml`, `SKILL.md`, `llms.txt`, and `tiktokflow/core/media_meta.py` verified inside the artifacts; zero `__pycache__`/`.pyc`/`.env`/secret hits).
- **Tests:** PASS (`687 passed, 1 warning, 838 subtests passed in 5.91s`).
- **Static Checks:** PASS on critical rules (`ruff` `E9,F63,F7,F82` across repo and `B023` on `tiktokflow/`); `mypy` not installed.

## Build & Artifacts

| Artifact | Size | Entries |
|---|---:|---:|
| `/tmp/w43_sdk_dist/tiktok_private_api-0.8.5.tar.gz` | 264K | 102 |
| `/tmp/w43_sdk_dist/tiktok_private_api-0.8.5-py3-none-any.whl` | 294K | 99 |

- `pyproject.toml` and `tiktokflow/__init__.py` both remain at version `0.8.5`.
- Note: `python -m build` in `private-core/.venv` did not have `hatchling` installed directly in that venv, so the offline build used `uv build --offline` with the cached `hatchling 1.33.0` wheel.
- Wheel `METADATA` (`Metadata-Version: 2.5`) contains `Description-Content-Type: text/markdown`, rendered `README.md` (including `tiktokflow.core.media_meta` docs), core deps (`httpx>=0.27`, `curl-cffi>=0.7`), and extras (`captcha`, `captcha-fast`, `mcp`).
- Wheel `entry_points.txt` exposes `tiktokflow = tiktokflow.cli:main` and `tiktokflow-mcp = tiktokflow.mcp_server:main`.
- Verified presence in `sdist`: `README.md`, `CHANGELOG.md`, `LICENSE`, `pyproject.toml`, `SKILL.md`, `llms.txt`, `PKG-INFO`, `tiktokflow/core/media_meta.py`.
- Verified presence in `wheel`: `tiktokflow/__init__.py`, `tiktokflow/cli.py`, `tiktokflow/mcp_server.py`, `tiktokflow/core/media_meta.py`, `dist-info/{METADATA,WHEEL,entry_points.txt,licenses/LICENSE,RECORD}`.

## Smoke Import & Export Verification (from extracted wheel)

- `tiktokflow.__version__ == "0.8.5"`
- `tiktokflow.__all__`: 0 missing attributes
- `tiktokflow.core.__all__`: 0 missing attributes
- `tiktokflow.core.media_meta.__all__`: all 6 helpers present; `align_jpeg_exif` and `strip_jpeg_exif` re-exported from `tiktokflow.core`
- Pure-Python `media_meta` fallback verified with `PIL` / `PIL.Image` blocked in `sys.modules` (`strip_jpeg_exif` removes `APP1`/EXIF; `align_jpeg_exif` removes `APP1`/EXIF and `COM` and matches `prepare_photo_bytes(..., align_exif=True)`)
- `ManagedReadUnavailableError`, `WebUnavailableError`, `RemoteSigner`/`AsyncRemoteSigner` (`all_creator_posts`, `full_profile_with_posts`), `cli.main`, and `mcp_server.main` all verified
- `tiktokflow.ios`, `tiktokflow.android`, `tiktokflow.web`, `tiktokflow.api`, `tiktokflow.api.upload`, `tiktokflow.api.async_endpoints`, and `tiktokflow.transport.signer` all import cleanly from the extracted wheel

## Quality Checks

- **Tests:** `/Users/maksimtkachuk/tiktok/private-core/.venv/bin/python -m pytest -q` → `687 passed, 1 warning, 838 subtests passed in 5.91s` (single expected `UserWarning` from quota-low test in `tests/test_creator_posts_helpers.py`).
- **Ruff (`ruff 0.16.4`):**
  - `ruff check --select E9,F63,F7,F82 .` → `All checks passed!`
  - `ruff check --select E9,F63,F7,F82,B023 tiktokflow` → `All checks passed!`
  - Full `ruff check .` (no `[tool.ruff]` config in `pyproject.toml`): 442 style/default findings across repo (top categories: 71 `F401`, 68 `BLE001`, 47 `UP037`, 42 `I001`, 31 `RUF059`, 28 `UP035`; 6 minor style notices in `tiktokflow/core/media_meta.py`). No functional defects found.
- **Secret scan on `sdist` + `wheel`:** 0 hits for `sk_live_` tokens (16+ chars), private keys, AWS keys, GitHub tokens, or Telegram bot tokens.

## Non-Blocking Notes

- `hatchling` auto-includes root `.gitignore` (128 bytes of ignore patterns, no secrets) in the `sdist` tarball despite `only-include`.
- Legacy `private-core/ops/release/check_public.py` still uses a pre-Adaptive-Magic `public_manifest.txt` (reporting false-positive manifest/path warnings for `api/`, `web/`, `CHANGELOG.md`, etc.) and flags `ttnet_version = "4.2.243.30-tiktok"` in `tiktokflow/ios/register.py:191` as an IPv4 literal.
- `mypy` is not installed in this environment.
