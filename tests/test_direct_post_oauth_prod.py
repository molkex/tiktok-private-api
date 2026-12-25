"""Offline production tests for OAuth Direct Post refresh/store/queue/CLI/MCP.

All network I/O is mocked with httpx.MockTransport. Tokens are placeholders.
"""
from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx

from tiktokflow import cli
from tiktokflow.api import (
    AsyncDirectPostAPI,
    DirectPostAPI,
    OAuthAccount,
    OAuthTokenStore,
    OAuthTokens,
    PostStatus,
    VideoPost,
    VideoTransferError,
)
from tiktokflow.api import direct_post_oauth as dpo
from tiktokflow.errors import (
    AuthError,
    InvalidRequest,
    RateLimitError,
    ServerError,
)
from tiktokflow.mcp_server import (
    direct_post_creator_info,
    direct_post_publish,
    direct_post_status,
)

CREATOR = {
    "creator_username": "creator",
    "creator_nickname": "Example",
    "privacy_level_options": ["SELF_ONLY"],
    "comment_disabled": False,
    "duet_disabled": True,
    "stitch_disabled": True,
    "max_video_post_duration_sec": 60,
}
INIT = {"publish_id": "job-1", "upload_url": "https://open-upload.tiktokapis.com/video/?id=123"}
POST = VideoPost(
    creator_username="creator",
    title="Example",
    privacy_level="SELF_ONLY",
    duration_sec=10,
    consent=True,
)
TOKENS_ENV_KEYS = (
    "TIKTOK_DIRECT_POST_ACCOUNTS_FILE",
    "TIKTOK_OAUTH_ACCOUNTS_FILE",
    "TIKTOK_ACCOUNTS_FILE",
    "TIKTOK_TOKEN_STORE",
    "TIKTOK_DIRECT_POST_ACCOUNT",
    "TIKTOK_ACCOUNT",
    "TIKTOK_CLIENT_KEY",
    "TIKTOK_OAUTH_CLIENT_KEY",
    "TIKTOK_CLIENT_SECRET",
    "TIKTOK_OAUTH_CLIENT_SECRET",
    "TIKTOK_ACCESS_TOKEN",
    "TIKTOK_OAUTH_ACCESS_TOKEN",
)


@contextmanager
def _clean_env(**values: str):
    clean = {key: "" for key in TOKENS_ENV_KEYS}
    clean.update(values)
    with patch.dict(os.environ, clean, clear=False):
        yield


def _account(
    account_id: str,
    access_token: str,
    *,
    username: str = "",
    refresh_token: str = "",
    expires_at: float = 0.0,
    refresh_expires_at: float = 0.0,
    open_id: str = "",
    scope: str = "video.publish",
) -> OAuthAccount:
    return OAuthAccount(
        account_id=account_id,
        access_token=access_token,
        username=username or account_id,
        refresh_token=refresh_token,
        expires_at=expires_at,
        refresh_expires_at=refresh_expires_at,
        open_id=open_id,
        scope=scope,
        updated_at=1.0,
    )


def _token_response(**overrides):
    body = {
        "access_token": "refreshed-access-placeholder",
        "expires_in": 3600,
        "refresh_token": "rotated-refresh-placeholder",
        "refresh_token_expires_in": 86400,
        "open_id": "open-1",
        "scope": "video.publish",
        "token_type": "Bearer",
    }
    body.update(overrides)
    return httpx.Response(200, json=body)


class _TransportRecorder:
    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        assert isinstance(response, httpx.Response)
        return response


class _FakeClock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    async def async_sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class _FakeAPI:
    def __init__(self, *, publish=None, statuses=None) -> None:
        self.publish_items = list(publish or [])
        self.status_items = list(statuses or [])
        self.publish_calls = 0
        self.status_calls = 0
        self.closed = False

    def publish_video(self, path, *, post):
        self.publish_calls += 1
        item = self.publish_items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def get_status(self, publish_id):
        self.status_calls += 1
        item = self.status_items.pop(0) if len(self.status_items) > 1 else self.status_items[0]
        if isinstance(item, Exception):
            raise item
        return item

    def close(self):
        self.closed = True


class _AsyncFakeAPI:
    def __init__(self, *, publish=None, statuses=None) -> None:
        self.publish_items = list(publish or [])
        self.status_items = list(statuses or [])
        self.publish_calls = 0
        self.status_calls = 0
        self.closed = False

    async def publish_video(self, path, *, post):
        self.publish_calls += 1
        item = self.publish_items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def get_status(self, publish_id):
        self.status_calls += 1
        item = self.status_items.pop(0) if len(self.status_items) > 1 else self.status_items[0]
        if isinstance(item, Exception):
            raise item
        return item

    async def aclose(self):
        self.closed = True


class TestOAuthRefresh(unittest.TestCase):
    def test_refresh_success_builds_form_and_computes_expiry(self) -> None:
        recorder = _TransportRecorder([_token_response()])
        tokens = dpo.refresh_oauth_token(
            "old-refresh-placeholder",
            client_key="client-key-placeholder",
            client_secret="client-secret-placeholder",
            transport=httpx.MockTransport(recorder.handler),
            now=1000.0,
        )
        self.assertEqual(tokens.access_token, "refreshed-access-placeholder")
        self.assertEqual(tokens.refresh_token, "rotated-refresh-placeholder")
        self.assertEqual(tokens.expires_at, 4600.0)
        self.assertEqual(tokens.refresh_expires_at, 87400.0)
        self.assertEqual(tokens.open_id, "open-1")
        self.assertEqual(tokens.scope, "video.publish")
        self.assertEqual(len(recorder.requests), 1)
        request = recorder.requests[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url), dpo.OAUTH_TOKEN_URL)
        self.assertIn("application/x-www-form-urlencoded", request.headers["content-type"])
        self.assertEqual(request.headers["cache-control"], "no-store")
        form = parse_qs(request.content.decode("utf-8"))
        self.assertEqual(form["grant_type"], ["refresh_token"])
        self.assertEqual(form["client_key"], ["client-key-placeholder"])
        self.assertEqual(form["client_secret"], ["client-secret-placeholder"])
        self.assertEqual(form["refresh_token"], ["old-refresh-placeholder"])
        # Secret values never appear in repr/public output.
        self.assertNotIn("refreshed-access-placeholder", repr(tokens))
        self.assertNotIn("rotated-refresh-placeholder", repr(tokens))
        public = tokens.to_public_dict(now=1000.0)
        self.assertNotIn("refreshed-access-placeholder", json.dumps(public))
        self.assertNotIn("rotated-refresh-placeholder", json.dumps(public))
        self.assertEqual(public["access_token"], "***" + "refreshed-access-placeholder"[-4:])
        self.assertTrue(public["has_refresh_token"])

    def test_refresh_keeps_previous_refresh_token_when_not_rotated(self) -> None:
        body = {
            "access_token": "only-access-placeholder",
            "expires_in": 60,
        }
        recorder = _TransportRecorder([httpx.Response(200, json=body)])
        tokens = dpo.refresh_oauth_token(
            "kept-refresh-placeholder",
            client_key="key",
            client_secret="secret",
            transport=httpx.MockTransport(recorder.handler),
            now=50.0,
        )
        self.assertEqual(tokens.refresh_token, "kept-refresh-placeholder")
        self.assertEqual(tokens.expires_at, 110.0)
        self.assertEqual(tokens.refresh_expires_at, 0.0)

    def test_refresh_errors_are_mapped_without_leaking_secrets(self) -> None:
        cases = [
            (httpx.Response(401, json={"error": "invalid_grant", "error_description": "PRIVATE"}), AuthError),
            (httpx.Response(400, json={"error": {"code": "invalid_request"}}), AuthError),
            (httpx.Response(429, headers={"Retry-After": "7"}, json={"error": "rate_limited"}), RateLimitError),
            (httpx.Response(500), ServerError),
            (httpx.Response(302, headers={"Location": "https://example.org"}), InvalidRequest),
            (httpx.Response(200, text="not-json"), ServerError),
            (httpx.Response(200, json={"expires_in": 10}), ServerError),
            (httpx.ReadTimeout("PRIVATE"), ServerError),
        ]
        for response, expected in cases:
            with self.subTest(response=response):
                recorder = _TransportRecorder([response])
                with self.assertRaises(expected) as failure:
                    dpo.refresh_oauth_token(
                        "refresh-placeholder",
                        client_key="client-key-placeholder",
                        client_secret="client-secret-placeholder",
                        transport=httpx.MockTransport(recorder.handler),
                    )
                self.assertNotIn("PRIVATE", str(failure.exception))
                self.assertNotIn("refresh-placeholder", str(failure.exception))
                if expected is AuthError and response.status_code == 401:
                    self.assertEqual(failure.exception.code, "invalid_grant")
                    self.assertEqual(failure.exception.http_status, 401)
                if expected is RateLimitError:
                    self.assertEqual(failure.exception.retry_after, 7.0)

    def test_invalid_refresh_inputs_fail_before_network(self) -> None:
        recorder = _TransportRecorder([])
        transport = httpx.MockTransport(recorder.handler)
        for kwargs in (
            {"client_key": "", "client_secret": "secret", "refresh_token": "refresh"},
            {"client_key": "key", "client_secret": "", "refresh_token": "refresh"},
            {"client_key": "key", "client_secret": "secret", "refresh_token": ""},
            {"client_key": "key", "client_secret": "secret", "refresh_token": "bad token"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(AuthError):
                dpo.refresh_oauth_token(transport=transport, **kwargs)
        self.assertEqual(recorder.requests, [])


class TestOAuthRefreshAsync(unittest.IsolatedAsyncioTestCase):
    async def test_async_refresh_success_and_error(self) -> None:
        recorder = _TransportRecorder([_token_response(), httpx.Response(401, json={"error": "invalid_grant"})])
        tokens = await dpo.async_refresh_oauth_token(
            "old-refresh-placeholder",
            client_key="key",
            client_secret="secret",
            transport=httpx.MockTransport(recorder.handler),
            now=100.0,
        )
        self.assertEqual(tokens.access_token, "refreshed-access-placeholder")
        self.assertEqual(tokens.expires_at, 3700.0)
        with self.assertRaises(AuthError) as failure:
            await dpo.async_refresh_oauth_token(
                "old-refresh-placeholder",
                client_key="key",
                client_secret="secret",
                transport=httpx.MockTransport(recorder.handler),
                now=100.0,
            )
        self.assertEqual(failure.exception.code, "invalid_grant")


class TestTokenStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "nested" / "accounts.json"
        self.store = OAuthTokenStore(self.path)

    def test_save_load_roundtrip_sets_mode_600_and_masks_secrets(self) -> None:
        a1 = _account("acc1", "alice-access-token-placeholder", username="Alice", refresh_token="alice-refresh-placeholder")
        a2 = _account("acc2", "bob-access-token-placeholder", username="bob")
        self.store.save_account(a1)
        self.store.save_account(a2, now=123.0)
        mode = stat.S_IMODE(self.path.stat().st_mode)
        self.assertEqual(mode, 0o600)
        reloaded = OAuthTokenStore(self.path).load()
        self.assertEqual(sorted(reloaded), ["acc1", "acc2"])
        self.assertEqual(reloaded["acc1"].access_token, a1.access_token)
        self.assertEqual(reloaded["acc2"].updated_at, 123.0)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

        self.assertNotIn("alice-access-token-placeholder", repr(a1))
        self.assertNotIn("alice-refresh-placeholder", repr(a1))
        public = reloaded["acc1"].to_public_dict()
        self.assertNotIn("alice-access-token-placeholder", json.dumps(public))
        self.assertNotIn("alice-refresh-placeholder", json.dumps(public))
        self.assertEqual(public["access_token"], "***" + "alice-access-token-placeholder"[-4:])
        self.assertTrue(public["has_refresh_token"])
        self.assertEqual(dpo.mask_token("short"), "***")
        self.assertEqual(dpo.mask_token(""), "")
        summary = self.store.summary()
        dumped = json.dumps(summary)
        self.assertNotIn("alice-access-token-placeholder", dumped)
        self.assertNotIn("bob-access-token-placeholder", dumped)
        self.assertEqual([item["account_id"] for item in summary], ["acc1", "acc2"])

    def test_load_rejects_group_or_world_readable_file_and_save_repairs_mode(self) -> None:
        self.store.save_account(_account("acc1", "access-token-placeholder"))
        os.chmod(self.path, 0o644)
        with self.assertRaises(InvalidRequest):
            OAuthTokenStore(self.path).load()
        # Explicit save atomically replaces with a fresh 0600 file.
        self.store.save(self.store_accounts_after_insecure())
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(sorted(OAuthTokenStore(self.path).load()), ["acc1"])

    def store_accounts_after_insecure(self) -> dict[str, OAuthAccount]:
        # Reading the insecure file should not be needed to repair it.
        return {"acc1": _account("acc1", "access-token-placeholder")}

    def test_corrupt_or_invalid_store_is_rejected_without_echoing_content(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text('{"accounts": {"a": "PRIVATE-SECRET"', encoding="utf-8")
        os.chmod(self.path, 0o600)
        with self.assertRaises(InvalidRequest) as failure:
            self.store.load()
        self.assertNotIn("PRIVATE-SECRET", str(failure.exception))

        self.path.write_text(json.dumps({"accounts": {"a": {"access_token": "bad token"}}}), encoding="utf-8")
        os.chmod(self.path, 0o600)
        with self.assertRaises(InvalidRequest):
            self.store.load()

        self.path.write_text(json.dumps({"version": 1}), encoding="utf-8")
        os.chmod(self.path, 0o600)
        with self.assertRaises(InvalidRequest):
            self.store.load()

    def test_select_by_id_username_open_id_and_errors(self) -> None:
        self.store.save({
            "acc1": _account("acc1", "alice-token-placeholder", username="Alice", open_id="open-a"),
            "acc2": _account("acc2", "bob-token-placeholder", username="shared", open_id="open-b"),
            "acc3": _account("acc3", "carol-token-placeholder", username="@Shared"),
        })
        self.assertEqual(self.store.select("acc1").account_id, "acc1")
        self.assertEqual(self.store.select("@alice").account_id, "acc1")
        self.assertEqual(self.store.select("open-b").account_id, "acc2")
        with self.assertRaises(InvalidRequest):
            self.store.select("@shared")
        with self.assertRaises(InvalidRequest):
            self.store.select("missing")
        with self.assertRaises(InvalidRequest):
            self.store.select("")
        empty = OAuthTokenStore(Path(self.tmp.name) / "empty.json")
        with self.assertRaises(InvalidRequest):
            empty.select("")
        empty.save({"only": _account("only", "only-token-placeholder")})
        self.assertEqual(empty.select("").account_id, "only")

    def test_update_tokens_remove_and_missing_path(self) -> None:
        self.store.save_account(_account("acc1", "old-access-placeholder", refresh_token="old-refresh-placeholder"))
        updated = self.store.update_tokens(
            "acc1",
            OAuthTokens(
                access_token="new-access-placeholder",
                refresh_token="new-refresh-placeholder",
                expires_at=5000.0,
                refresh_expires_at=9000.0,
                open_id="open-new",
                scope="video.publish",
            ),
            now=4000.0,
        )
        self.assertEqual(updated.access_token, "new-access-placeholder")
        self.assertEqual(updated.updated_at, 4000.0)
        loaded = OAuthTokenStore(self.path).load()["acc1"]
        self.assertEqual(loaded.access_token, "new-access-placeholder")
        self.assertEqual(loaded.refresh_token, "new-refresh-placeholder")
        self.assertTrue(self.store.remove("acc1"))
        self.assertFalse(self.store.remove("acc1"))
        self.assertEqual(self.store.load(), {})
        with self.assertRaises(InvalidRequest):
            self.store.update_tokens("missing", OAuthTokens(access_token="placeholder-access"))
        with self.assertRaises(InvalidRequest):
            OAuthTokenStore("")
        with self.assertRaises(InvalidRequest):
            OAuthTokenStore(self.tmp.name)


class TestCredentialResolution(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "accounts.json"
        self.store = OAuthTokenStore(self.path)

    def test_legacy_env_and_access_token_file(self) -> None:
        token_file = self.dir / "oauth.txt"
        token_file.write_text(" file-token-placeholder \n", encoding="utf-8")
        with _clean_env(TIKTOK_ACCESS_TOKEN="env-token-placeholder"):
            creds = dpo.resolve_direct_post_credentials()
            self.assertEqual(creds.access_token, "env-token-placeholder")
            self.assertEqual(creds.source, "$TIKTOK_ACCESS_TOKEN")
            creds_file = dpo.resolve_direct_post_credentials(access_token_file=str(token_file))
            self.assertEqual(creds_file.access_token, "file-token-placeholder")
            self.assertEqual(creds_file.source, "--access-token-file")
        with _clean_env():
            with self.assertRaises(AuthError) as failure:
                dpo.resolve_direct_post_credentials()
            self.assertEqual(failure.exception.http_status, 401)
            self.assertNotIn("Missing", str(failure.exception).replace("Missing", ""))
            bad = self.dir / "bad.txt"
            bad.write_text("bad token", encoding="utf-8")
            with self.assertRaises(AuthError):
                dpo.resolve_direct_post_credentials(access_token_file=str(bad))

    def test_account_store_selection_by_arg_and_env_without_refresh(self) -> None:
        self.store.save({
            "alice": _account("alice", "alice-access-placeholder", username="Alice", expires_at=time.time() + 3600),
            "bob": _account("bob", "bob-access-placeholder", username="Bob", expires_at=time.time() + 3600),
        })

        def fail_handler(request):
            raise AssertionError("network must not be used for a fresh token")

        with _clean_env():
            creds = dpo.resolve_direct_post_credentials(
                accounts_file=str(self.path),
                account="@Alice",
                transport=httpx.MockTransport(fail_handler),
            )
            self.assertEqual(creds.access_token, "alice-access-placeholder")
            self.assertEqual(creds.account_id, "alice")
            self.assertEqual(creds.username, "Alice")
            self.assertEqual(creds.source, "account-store")
            self.assertFalse(creds.refreshed)
            self.assertNotIn("alice-access-placeholder", repr(creds))
            self.assertIn("***", repr(creds))

        with _clean_env(
            TIKTOK_DIRECT_POST_ACCOUNTS_FILE=str(self.path),
            TIKTOK_DIRECT_POST_ACCOUNT="bob",
        ):
            creds = dpo.resolve_direct_post_credentials()
            self.assertEqual(creds.access_token, "bob-access-placeholder")
            self.assertEqual(dpo.resolve_direct_post_token(), "bob-access-placeholder")

        with _clean_env():
            with self.assertRaises(InvalidRequest):
                dpo.resolve_direct_post_credentials(account="alice")

    def test_expired_token_refreshes_and_persists_rotation(self) -> None:
        old_token = "expired-access-placeholder"
        self.store.save_account(_account(
            "alice",
            old_token,
            username="Alice",
            refresh_token="stored-refresh-placeholder",
            expires_at=100.0,
            refresh_expires_at=5000.0,
        ))
        recorder = _TransportRecorder([_token_response()])
        with _clean_env(
            TIKTOK_CLIENT_KEY="client-key-placeholder",
            TIKTOK_CLIENT_SECRET="client-secret-placeholder",
        ):
            creds = dpo.resolve_direct_post_credentials(
                accounts_file=str(self.path),
                account="alice",
                now=1000.0,
                transport=httpx.MockTransport(recorder.handler),
            )
        self.assertEqual(creds.access_token, "refreshed-access-placeholder")
        self.assertTrue(creds.refreshed)
        self.assertEqual(creds.expires_at, 4600.0)
        self.assertEqual(creds.account_id, "alice")
        self.assertEqual(len(recorder.requests), 1)
        form = parse_qs(recorder.requests[0].content.decode("utf-8"))
        self.assertEqual(form["refresh_token"], ["stored-refresh-placeholder"])
        persisted = OAuthTokenStore(self.path).load()["alice"]
        self.assertEqual(persisted.access_token, "refreshed-access-placeholder")
        self.assertEqual(persisted.refresh_token, "rotated-refresh-placeholder")
        self.assertEqual(persisted.expires_at, 4600.0)
        self.assertEqual(persisted.updated_at, 1000.0)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertNotIn("refreshed-access-placeholder", repr(creds))

    def test_force_refresh_refreshes_non_expired_account(self) -> None:
        self.store.save_account(_account(
            "alice",
            "fresh-access-placeholder",
            refresh_token="stored-refresh-placeholder",
            expires_at=10_000.0,
            refresh_expires_at=20_000.0,
        ))
        recorder = _TransportRecorder([_token_response()])
        with _clean_env():
            creds = dpo.resolve_direct_post_credentials(
                accounts_file=str(self.path),
                account="alice",
                client_key="client-key-placeholder",
                client_secret="client-secret-placeholder",
                now=1000.0,
                force_refresh=True,
                transport=httpx.MockTransport(recorder.handler),
            )
        self.assertTrue(creds.refreshed)
        self.assertEqual(creds.access_token, "refreshed-access-placeholder")

    def test_refresh_failures_fail_closed(self) -> None:
        # Expired without refresh token.
        self.store.save_account(_account("a", "expired-placeholder", expires_at=1.0))
        with _clean_env():
            with self.assertRaises(AuthError) as failure:
                dpo.resolve_direct_post_credentials(
                    accounts_file=str(self.path), account="a", now=100.0,
                )
            self.assertEqual(failure.exception.http_status, 401)
            self.assertNotIn("expired-placeholder", str(failure.exception))

        # Expired with refresh token but missing client credentials.
        self.store.save_account(_account(
            "b", "expired-placeholder-b", refresh_token="refresh-placeholder-b", expires_at=1.0,
        ))
        with _clean_env():
            with self.assertRaises(AuthError):
                dpo.resolve_direct_post_credentials(
                    accounts_file=str(self.path), account="b", now=100.0,
                )

        # Refresh token itself expired.
        self.store.save_account(_account(
            "c",
            "expired-placeholder-c",
            refresh_token="refresh-placeholder-c",
            expires_at=1.0,
            refresh_expires_at=50.0,
        ))
        with _clean_env(TIKTOK_CLIENT_KEY="key", TIKTOK_CLIENT_SECRET="secret"):
            with self.assertRaises(AuthError):
                dpo.resolve_direct_post_credentials(
                    accounts_file=str(self.path), account="c", now=100.0,
                )

        # Refresh endpoint rejects.
        self.store.save_account(_account(
            "d",
            "expired-placeholder-d",
            refresh_token="refresh-placeholder-d",
            expires_at=1.0,
            refresh_expires_at=5000.0,
        ))
        recorder = _TransportRecorder([httpx.Response(401, json={"error": "invalid_grant"})])
        with _clean_env(TIKTOK_CLIENT_KEY="key", TIKTOK_CLIENT_SECRET="secret"):
            with self.assertRaises(AuthError):
                dpo.resolve_direct_post_credentials(
                    accounts_file=str(self.path),
                    account="d",
                    now=100.0,
                    transport=httpx.MockTransport(recorder.handler),
                )
        # Store was not mutated by a failed refresh.
        self.assertEqual(OAuthTokenStore(self.path).load()["d"].access_token, "expired-placeholder-d")


class TestRetryAndPoll(unittest.TestCase):
    def test_publish_retries_rate_limit_and_server_errors_with_backoff(self) -> None:
        api = _FakeAPI(publish=[
            RateLimitError("limited", retry_after=2),
            ServerError("temporary"),
            "job-ok",
        ])
        sleeps: list[float] = []
        result = dpo.publish_video_with_retry(
            api, "clip.mp4", post=POST, max_attempts=3, backoff=1.0, sleep=sleeps.append,
        )
        self.assertEqual(result.publish_id, "job-ok")
        self.assertEqual(result.attempts, 3)
        self.assertFalse(result.transfer_unconfirmed)
        self.assertEqual(api.publish_calls, 3)
        self.assertEqual(sleeps, [2.0, 2.0])

    def test_transfer_error_is_not_retried_and_keeps_publish_id(self) -> None:
        api = _FakeAPI(publish=[VideoTransferError("job-existing")])
        result = dpo.publish_video_with_retry(
            api, "clip.mp4", post=POST, max_attempts=5, sleep=lambda _s: None,
        )
        self.assertEqual(result.publish_id, "job-existing")
        self.assertEqual(result.attempts, 1)
        self.assertTrue(result.transfer_unconfirmed)
        self.assertEqual(api.publish_calls, 1)

    def test_non_retriable_and_exhausted_errors_propagate(self) -> None:
        for error in (AuthError("denied", http_status=401), InvalidRequest("bad")):
            api = _FakeAPI(publish=[error])
            with self.subTest(error=type(error).__name__), self.assertRaises(type(error)):
                dpo.publish_video_with_retry(api, "clip.mp4", post=POST, max_attempts=3, sleep=lambda _s: None)
            self.assertEqual(api.publish_calls, 1)
        limited = RateLimitError("limited", retry_after=1)
        api = _FakeAPI(publish=[limited, RateLimitError("again", retry_after=1)])
        sleeps: list[float] = []
        with self.assertRaises(RateLimitError):
            dpo.publish_video_with_retry(
                api, "clip.mp4", post=POST, max_attempts=2, sleep=sleeps.append,
            )
        self.assertEqual(api.publish_calls, 2)
        self.assertEqual(sleeps, [1.0])
        api = _FakeAPI()
        with self.assertRaises(InvalidRequest):
            dpo.publish_video_with_retry(api, "clip.mp4", post=POST, max_attempts=0)
        self.assertEqual(api.publish_calls, 0)

    def test_poll_retries_rate_limit_and_server_error_until_complete(self) -> None:
        clock = _FakeClock()
        api = _FakeAPI(statuses=[
            PostStatus("PROCESSING_UPLOAD"),
            RateLimitError("limited", retry_after=3),
            ServerError("temporary"),
            PostStatus("PUBLISH_COMPLETE", ("123",)),
        ])
        result = dpo.poll_publish_status(
            api,
            "job-1",
            interval=1.0,
            timeout=100.0,
            max_polls=10,
            sleep=clock.sleep,
            clock=clock,
        )
        self.assertTrue(result.published)
        self.assertFalse(result.failed)
        self.assertFalse(result.timed_out)
        self.assertEqual(result.polls, 4)
        self.assertEqual(result.rate_limit_waits, 1)
        self.assertEqual(result.status.public_post_ids, ("123",))
        self.assertEqual(clock.sleeps, [1.0, 3.0, 1.0])
        self.assertEqual(result.to_dict()["public_post_ids"], ["123"])

    def test_poll_timeout_failed_and_auth_error(self) -> None:
        clock = _FakeClock()
        api = _FakeAPI(statuses=[PostStatus("PROCESSING_UPLOAD")])
        timeout = dpo.poll_publish_status(
            api, "job-1", interval=1.0, timeout=2.0, max_polls=0,
            sleep=clock.sleep, clock=clock,
        )
        self.assertTrue(timeout.timed_out)
        self.assertFalse(timeout.published)
        self.assertEqual(timeout.polls, 2)

        failed = dpo.poll_publish_status(
            _FakeAPI(statuses=[PostStatus("FAILED", fail_reason="bad_video")]),
            "job-2",
            interval=1.0,
            timeout=10.0,
            sleep=lambda _s: None,
            clock=_FakeClock(),
        )
        self.assertTrue(failed.failed)
        self.assertEqual(failed.status.fail_reason, "bad_video")

        api = _FakeAPI(statuses=[AuthError("denied", http_status=401)])
        with self.assertRaises(AuthError):
            dpo.poll_publish_status(api, "job-3", interval=0.0, timeout=1.0, sleep=lambda _s: None)

    def test_publish_and_confirm_polls_existing_job_without_resubmit(self) -> None:
        clock = _FakeClock()
        api = _FakeAPI(
            publish=[VideoTransferError("job-transfer")],
            statuses=[PostStatus("PROCESSING_UPLOAD"), PostStatus("PUBLISH_COMPLETE", ("77",))],
        )
        outcome = dpo.publish_and_confirm(
            api,
            "clip.mp4",
            post=POST,
            poll_interval=1.0,
            poll_timeout=10.0,
            sleep=clock.sleep,
            clock=clock,
        )
        self.assertEqual(outcome.publish_id, "job-transfer")
        self.assertTrue(outcome.transfer_unconfirmed)
        self.assertTrue(outcome.published)
        self.assertEqual(api.publish_calls, 1)
        self.assertEqual(api.status_calls, 2)
        self.assertEqual(outcome.to_dict()["publish_id"], "job-transfer")


class TestRetryAndPollAsync(unittest.IsolatedAsyncioTestCase):
    async def test_async_publish_retry_and_poll(self) -> None:
        clock = _FakeClock()
        api = _AsyncFakeAPI(
            publish=[RateLimitError("limited", retry_after=2), "job-async"],
            statuses=[
                PostStatus("PROCESSING_UPLOAD"),
                RateLimitError("limited", retry_after=1),
                PostStatus("PUBLISH_COMPLETE", ("88",)),
            ],
        )
        outcome = await dpo.async_publish_and_confirm(
            api,
            "clip.mp4",
            post=POST,
            max_attempts=3,
            backoff=1.0,
            poll_interval=0.5,
            poll_timeout=10.0,
            sleep=clock.async_sleep,
            clock=clock,
        )
        self.assertEqual(outcome.publish_id, "job-async")
        self.assertEqual(outcome.attempts, 2)
        self.assertTrue(outcome.published)
        self.assertEqual(api.publish_calls, 2)
        self.assertEqual(api.status_calls, 3)
        self.assertEqual(clock.sleeps, [2.0, 0.5, 1.0])

    async def test_async_transfer_error_no_resubmit_and_auth_propagates(self) -> None:
        clock = _FakeClock()
        api = _AsyncFakeAPI(
            publish=[VideoTransferError("job-x")],
            statuses=[PostStatus("PUBLISH_COMPLETE")],
        )
        outcome = await dpo.async_publish_and_confirm(
            api,
            "clip.mp4",
            post=POST,
            sleep=clock.async_sleep,
            clock=clock,
        )
        self.assertTrue(outcome.transfer_unconfirmed)
        self.assertTrue(outcome.published)
        self.assertEqual(api.publish_calls, 1)

        bad = _AsyncFakeAPI(publish=[AuthError("denied", http_status=401)])
        with self.assertRaises(AuthError):
            await dpo.async_publish_video_with_retry(bad, "clip.mp4", post=POST)
        self.assertEqual(bad.publish_calls, 1)

    async def test_async_refresh_and_real_async_direct_post_mock_transport(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/oauth/token/"):
                return _token_response()
            body = request.content.decode("utf-8")
            if request.url.path.endswith("creator_info/query/"):
                return httpx.Response(200, json={"data": CREATOR, "error": {"code": "ok"}})
            if request.url.path.endswith("video/init/"):
                return httpx.Response(200, json={"data": INIT, "error": {"code": "ok"}})
            if request.method == "PUT":
                return httpx.Response(201)
            if request.url.path.endswith("status/fetch/"):
                return httpx.Response(200, json={
                    "data": {"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [555]},
                    "error": {"code": "ok"},
                })
            raise AssertionError(f"unexpected request {request.method} {request.url} {body[:20]}")

        transport = httpx.MockTransport(handler)
        tokens = await dpo.async_refresh_oauth_token(
            "refresh-placeholder", client_key="key", client_secret="secret",
            transport=transport, now=10.0,
        )
        with tempfile.TemporaryDirectory() as td:
            video = Path(td) / "clip.mp4"
            video.write_bytes(b"media")
            async with AsyncDirectPostAPI(
                tokens.access_token, transport=httpx.MockTransport(handler),
            ) as api:
                outcome = await dpo.async_publish_and_confirm(
                    api, video, post=POST, sleep=_FakeClock().async_sleep, clock=_FakeClock(),
                )
        self.assertTrue(outcome.published)
        self.assertEqual(outcome.poll.status.public_post_ids, ("555",))


class TestQueues(unittest.IsolatedAsyncioTestCase):
    def test_sync_multi_account_queue_and_close(self) -> None:
        apis = {
            "acc1": _FakeAPI(
                publish=[RateLimitError("limited", retry_after=0), "job-1"],
                statuses=[PostStatus("PUBLISH_COMPLETE", ("1",))],
            ),
            "acc2": _FakeAPI(
                publish=[VideoTransferError("job-2")],
                statuses=[PostStatus("PUBLISH_COMPLETE", ("2",))],
            ),
        }
        requested: list[str] = []

        def factory(account_id: str) -> _FakeAPI:
            requested.append(account_id)
            return apis[account_id]

        queue = dpo.DirectPostQueue(
            factory,
            max_attempts=2,
            backoff=0.0,
            poll_interval=0.0,
            poll_timeout=10.0,
            sleep=lambda _s: None,
            clock=_FakeClock(),
        )
        j1 = queue.enqueue("acc1", "a.mp4", post=POST, poll=True, job_id="j1")
        j2 = queue.enqueue("acc2", "b.mp4", post=POST, poll=True, job_id="j2")
        results = queue.run_all()
        self.assertEqual([job.job_id for job in results], ["j1", "j2"])
        self.assertEqual(j1.state, "published")
        self.assertEqual(j2.state, "published")
        self.assertEqual(j1.outcome.attempts, 2)
        self.assertTrue(j2.outcome.transfer_unconfirmed)
        self.assertEqual(apis["acc1"].publish_calls, 2)
        self.assertEqual(apis["acc2"].publish_calls, 1)
        self.assertEqual(requested, ["acc1", "acc2"])
        self.assertTrue(apis["acc1"].closed)
        self.assertTrue(apis["acc2"].closed)
        with self.assertRaises(InvalidRequest):
            queue.enqueue("acc1", "c.mp4", post=POST, job_id="j1")
        with self.assertRaises(InvalidRequest):
            queue.enqueue("", "c.mp4", post=POST)
        self.assertEqual(j1.to_dict()["state"], "published")

    def test_sync_queue_isolates_failures_and_never_resubmits_failed_job(self) -> None:
        apis = {
            "bad": _FakeAPI(publish=[AuthError("denied", http_status=401)]),
            "good": _FakeAPI(publish=["job-good"], statuses=[PostStatus("PUBLISH_COMPLETE")]),
        }
        queue = dpo.DirectPostQueue(
            lambda account_id: apis[account_id],
            backoff=0.0,
            sleep=lambda _s: None,
            clock=_FakeClock(),
        )
        bad = queue.enqueue("bad", "a.mp4", post=POST, poll=True, job_id="bad")
        good = queue.enqueue("good", "b.mp4", post=POST, poll=True, job_id="good")
        queue.run_all()
        self.assertEqual(bad.state, "failed")
        self.assertEqual(bad.error_type, "AuthError")
        self.assertEqual(good.state, "published")

        # Failed job that already has a publish_id is only polled on retry.
        first = _FakeAPI(publish=[VideoTransferError("job-existing")], statuses=[PostStatus("PROCESSING_UPLOAD")])
        poller = _FakeAPI(statuses=[PostStatus("PUBLISH_COMPLETE", ("9",))])
        fakes = iter([first, poller])
        q2 = dpo.DirectPostQueue(
            lambda _account: next(fakes),
            poll_timeout=10.0,
            sleep=lambda _s: None,
            clock=_FakeClock(),
        )
        job = q2.enqueue("acc", "c.mp4", post=POST, poll=False)
        q2.run_job(job)
        self.assertEqual(job.outcome.publish_id, "job-existing")
        self.assertTrue(job.outcome.transfer_unconfirmed)
        job.state = "failed"
        q2.run_job(job)
        self.assertEqual(poller.publish_calls, 0)
        self.assertEqual(poller.status_calls, 1)
        self.assertEqual(job.state, "published")
        self.assertEqual(job.outcome.publish_id, "job-existing")

    async def test_async_queue(self) -> None:
        apis = {
            "acc1": _AsyncFakeAPI(
                publish=[RateLimitError("limited", retry_after=0), "job-a"],
                statuses=[PostStatus("PUBLISH_COMPLETE", ("11",))],
            ),
            "acc2": _AsyncFakeAPI(publish=[AuthError("denied", http_status=401)]),
        }
        clock = _FakeClock()
        queue = dpo.AsyncDirectPostQueue(
            lambda account_id: apis[account_id],
            backoff=0.0,
            poll_interval=0.0,
            poll_timeout=10.0,
            sleep=clock.async_sleep,
            clock=clock,
        )
        ok = queue.enqueue("acc1", "a.mp4", post=POST, poll=True, job_id="ok")
        bad = queue.enqueue("acc2", "b.mp4", post=POST, poll=True, job_id="bad")
        await queue.run_all()
        self.assertEqual(ok.state, "published")
        self.assertEqual(bad.state, "failed")
        self.assertEqual(bad.error_type, "AuthError")
        self.assertTrue(apis["acc1"].closed)
        self.assertTrue(apis["acc2"].closed)


def _ok(data):
    return httpx.Response(200, json={"data": data, "error": {"code": "ok"}})


class _CliHarness:
    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []
        self.tokens: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        assert isinstance(response, httpx.Response)
        return response

    def factory(self, token: str, *, timeout: float = 60) -> DirectPostAPI:
        self.tokens.append(token)
        return DirectPostAPI(token, timeout=timeout, transport=httpx.MockTransport(self.handler))

    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with patch("sys.stdout", out), patch("sys.stderr", err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


class TestCliMcpAccounts(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "accounts.json"
        self.store = OAuthTokenStore(self.path)
        self.alice_token = "alice-access-token-placeholder-1234"
        self.bob_token = "bob-access-token-placeholder-5678"
        self.store.save({
            "alice": _account(
                "alice", self.alice_token, username="Alice", expires_at=time.time() + 3600,
            ),
            "bob": _account(
                "bob", self.bob_token, username="Bob", expires_at=time.time() + 3600,
            ),
        })

    def test_parser_supports_account_flags_and_accounts_command(self) -> None:
        parser = cli._build_parser()
        info = parser.parse_args([
            "direct-post-creator-info", "--account", "alice", "--accounts-file", str(self.path),
        ])
        self.assertEqual(info.account, "alice")
        self.assertEqual(info.accounts_file, str(self.path))
        accounts = parser.parse_args(["direct-post-accounts", "--accounts-file", str(self.path)])
        self.assertEqual(accounts.command, "direct-post-accounts")
        self.assertEqual(accounts.accounts_file, str(self.path))

        code, out, err = _run_cli(["direct-post-accounts", "--accounts-file", str(self.path)])
        self.assertEqual(code, 0, msg=err)
        data = json.loads(out)
        self.assertEqual([item["account_id"] for item in data["accounts"]], ["alice", "bob"])
        self.assertNotIn(self.alice_token, out)
        self.assertNotIn(self.bob_token, out)
        self.assertIn("***", out)

    def test_cli_selects_account_token_without_logging_secrets(self) -> None:
        harness = _CliHarness([_ok(CREATOR)])
        with _clean_env(), patch.object(cli, "DirectPostAPI", harness.factory):
            code, out, err = _run_cli([
                "direct-post-creator-info",
                "--accounts-file", str(self.path),
                "--account", "alice",
            ])
        self.assertEqual(code, 0, msg=err)
        self.assertEqual(json.loads(out), CREATOR)
        self.assertEqual(harness.tokens, [self.alice_token])
        self.assertEqual(harness.paths(), ["/v2/post/publish/creator_info/query/"])
        self.assertNotIn(self.alice_token, out)
        self.assertNotIn(self.alice_token, err)

        # Env-based account selection works with @username too.
        harness2 = _CliHarness([_ok(CREATOR)])
        with _clean_env(
            TIKTOK_DIRECT_POST_ACCOUNTS_FILE=str(self.path),
            TIKTOK_DIRECT_POST_ACCOUNT="@Bob",
        ), patch.object(cli, "DirectPostAPI", harness2.factory):
            code, out, err = _run_cli(["direct-post-creator-info"])
        self.assertEqual(code, 0, msg=err)
        self.assertEqual(harness2.tokens, [self.bob_token])
        self.assertNotIn(self.bob_token, out + err)

    def test_cli_account_store_publish_and_status(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            video = Path(td) / "clip.mp4"
            video.write_bytes(b"media")
            harness = _CliHarness([_ok(CREATOR), _ok(CREATOR), _ok(INIT), httpx.Response(201)])
            with _clean_env(), patch.object(cli, "DirectPostAPI", harness.factory):
                code, out, err = _run_cli([
                    "direct-post-publish",
                    str(video),
                    "--title", "Account caption",
                    "--privacy", "SELF_ONLY",
                    "--duration-sec", "5",
                    "--consent",
                    "--accounts-file", str(self.path),
                    "--account", "alice",
                ])
            self.assertEqual(code, 0, msg=err)
            self.assertEqual(harness.tokens, [self.alice_token])
            data = json.loads(out)
            self.assertEqual(data["publish_id"], "job-1")
            self.assertNotIn(self.alice_token, out + err)

        harness2 = _CliHarness([
            _ok({"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [123]}),
        ])
        with _clean_env(), patch.object(cli, "DirectPostAPI", harness2.factory):
            code, out, err = _run_cli([
                "direct-post-status", "job-9",
                "--accounts-file", str(self.path),
                "--account", "bob",
            ])
        self.assertEqual(code, 0, msg=err)
        self.assertEqual(harness2.tokens, [self.bob_token])
        self.assertTrue(json.loads(out)["published"])
        self.assertNotIn(self.bob_token, out + err)

    def test_cli_expired_account_auto_refreshes_and_persists(self) -> None:
        self.store.save_account(_account(
            "charlie",
            "charlie-expired-placeholder",
            username="Charlie",
            refresh_token="charlie-refresh-placeholder",
            expires_at=1.0,
            refresh_expires_at=time.time() + 86400,
        ))
        refreshed_token = "refreshed-access-token-placeholder-9999"
        rotated_refresh = "rotated-refresh-token-placeholder-0000"
        fake_tokens = OAuthTokens(
            access_token=refreshed_token,
            refresh_token=rotated_refresh,
            expires_at=time.time() + 3600,
            refresh_expires_at=time.time() + 86400,
            open_id="open-charlie",
            scope="video.publish",
        )
        calls: list[dict] = []

        def fake_refresh(refresh_token, **kwargs):
            calls.append({"refresh_token": refresh_token, **kwargs})
            return fake_tokens

        harness = _CliHarness([_ok(CREATOR)])
        with _clean_env(
            TIKTOK_CLIENT_KEY="client-key-placeholder",
            TIKTOK_CLIENT_SECRET="client-secret-placeholder",
        ), patch.object(dpo, "refresh_oauth_token", fake_refresh), \
                patch.object(cli, "DirectPostAPI", harness.factory):
            code, out, err = _run_cli([
                "direct-post-creator-info",
                "--accounts-file", str(self.path),
                "--account", "charlie",
            ])
        self.assertEqual(code, 0, msg=err)
        self.assertEqual(harness.tokens, [refreshed_token])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["refresh_token"], "charlie-refresh-placeholder")
        self.assertEqual(calls[0]["client_key"], "client-key-placeholder")
        self.assertEqual(calls[0]["client_secret"], "client-secret-placeholder")
        persisted = OAuthTokenStore(self.path).load()["charlie"]
        self.assertEqual(persisted.access_token, refreshed_token)
        self.assertEqual(persisted.refresh_token, rotated_refresh)
        for secret in (refreshed_token, rotated_refresh, "charlie-refresh-placeholder", "client-secret-placeholder"):
            self.assertNotIn(secret, out + err)

    def test_mcp_selects_account_and_masks_errors(self) -> None:
        harness = _CliHarness([
            _ok(CREATOR),
            _ok({"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [321]}),
        ])
        with _clean_env(), patch.object(cli, "DirectPostAPI", harness.factory):
            info = direct_post_creator_info(accounts_file=str(self.path), account="alice")
            status = direct_post_status("job-1", accounts_file=str(self.path), account="bob")
        self.assertEqual(info, CREATOR)
        self.assertTrue(status["published"])
        self.assertEqual(harness.tokens, [self.alice_token, self.bob_token])
        self.assertNotIn(self.alice_token, json.dumps(info))
        self.assertNotIn(self.bob_token, json.dumps(status))

        with _clean_env(), patch.object(cli, "DirectPostAPI", harness.factory):
            err = direct_post_creator_info(accounts_file=str(self.path), account="missing")
        self.assertEqual(err["error"], "InvalidRequest")
        self.assertNotIn(self.alice_token, json.dumps(err))
        self.assertNotIn(self.bob_token, json.dumps(err))

        with tempfile.TemporaryDirectory() as td:
            video = Path(td) / "clip.mp4"
            video.write_bytes(b"media")
            publish_harness = _CliHarness([_ok(CREATOR), _ok(CREATOR), _ok(INIT), httpx.Response(201)])
            with _clean_env(), patch.object(cli, "DirectPostAPI", publish_harness.factory):
                published = direct_post_publish(
                    str(video),
                    "MCP account caption",
                    "SELF_ONLY",
                    5,
                    consent=True,
                    accounts_file=str(self.path),
                    account="alice",
                )
        self.assertEqual(published["publish_id"], "job-1")
        self.assertEqual(publish_harness.tokens, [self.alice_token])
        self.assertNotIn(self.alice_token, json.dumps(published))


if __name__ == "__main__":
    unittest.main()
