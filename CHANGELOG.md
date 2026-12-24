# Changelog

All notable changes to `tiktok-private-api` are documented in this file.

## [Unreleased]

### Added
- `ManagedReadUnavailableError` (`ServerError` subclass with `endpoint`, `retry_after`, `charged=False`) exported from `tiktokflow` and raised on HTTP `503` / `managed_read_unavailable` responses from managed-read endpoints (not billed).
- `WebUnavailableError` (`ServerError` subclass with `url`, `reason`, `retry_after`) exported from `tiktokflow` for TikTok web `Site Maintenance` HTML and empty HTTP `200` responses.
- `raise_on_block: bool = False` option and mutable property on `WebClient` and `AsyncWebClient` (plus `last_block_reason` diagnostics) to opt into raising `WebUnavailableError` on web blocks; `download_video` raises `WebUnavailableError` when blocked with no URL.
- Creation-source helpers and defaults in `tiktokflow.api.upload` (re-exported by `tiktokflow.api.async_endpoints` and `tiktokflow.android.upload`): `DEFAULT_PHOTO_SHOOT_WAY`, `DEFAULT_PHOTO_CONTENT_SOURCE`, `DEFAULT_PHOTO_RECORD_RESULT`, `build_tracking_events(...)`, and `apply_creation_source_overrides(...)`, plus audit notes in `docs/upload_camera_audit.md`.
- Optional `creation_source_overrides: dict[str, Any] | None = None` keyword argument on `UploadAPI.upload_video`, `UploadAPI.upload_photo`, `AsyncUploadAPI.upload_video`, and `AsyncUploadAPI.upload_photo`, validated eagerly and forwarded to `apply_creation_source_overrides(...)` for the `POST /aweme/v1/create/aweme/` payload (`None` preserves existing defaults verbatim; ImageX `x-context` remains at `DEFAULT_PHOTO_SHOOT_WAY`).
- `EnrollmentReport.attested` (`dtoken_sign_ok and ts_sign_ok`) for sync and async enrollment flows.
- `guard_omitted` diagnostics capture and logging in `RemoteSigner` and `AsyncRemoteSigner`.

### Notes
- Package version remains `0.8.5` in `pyproject.toml` and `tiktokflow/__init__.py` pending the next patch release tag.

## [0.8.5]

- EU VOD/ImageX host routing from `upload/authkey` and one-shot retry on stale STS `100029`.
- Photo-carousel payload parity on Android and iOS.
- Android `48.2.4` email registration flow (sync/async).
