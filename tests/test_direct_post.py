"""Direct Post wire contract. No access to TikTok, mobile identity or account data."""
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx

from tiktokflow import AuthError, InvalidRequest, RateLimitError, ServerError
from tiktokflow.api import AsyncDirectPostAPI, DirectPostAPI, VideoPost

CREATOR = {
    "creator_username": "creator", "creator_nickname": "Example",
    "privacy_level_options": ["SELF_ONLY", "MUTUAL_FOLLOW_FRIENDS"],
    "comment_disabled": False, "duet_disabled": True, "stitch_disabled": True,
    "max_video_post_duration_sec": 60,
}
POST = VideoPost(
    creator_username="creator", title="Example", privacy_level="SELF_ONLY",
    duration_sec=10, consent=True, allow_comment=True,
)
INIT = {"publish_id": "job-1", "upload_url": "https://open-upload.tiktokapis.com/video/?id=123"}


def ok(data):
    return httpx.Response(200, json={"data": data, "error": {"code": "ok"}})


class TestPost(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "sample.mp4"
        self.path.write_bytes(b"media")
        self.sent = []
        self.queue = []
        self.api = self.enterContext(DirectPostAPI("placeholder", transport=httpx.MockTransport(self.handle)))

    def handle(self, request):
        self.sent.append(request)
        response = self.queue.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def test_upload_and_check_completion(self):
        self.queue = [
            ok(CREATOR), ok(INIT), httpx.Response(201),
            ok({"status": "PROCESSING_UPLOAD"}),
            ok({"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [123]}),
        ]
        job = self.api.publish_video(self.path, post=POST)
        self.assertEqual(job, "job-1")
        self.assertFalse(self.api.get_status(job).published)
        status = self.api.get_status(job)
        self.assertTrue(status.published)
        self.assertEqual(status.public_post_ids, ("123",))
        info, init, put, poll, again = self.sent
        for request in (info, init, poll, again):
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.host, "open.tiktokapis.com")
            self.assertTrue(request.headers["authorization"].startswith("Bearer "))
        self.assertEqual(info.url.path, "/v2/post/publish/creator_info/query/")
        self.assertEqual(init.url.path, "/v2/post/publish/video/init/")
        self.assertEqual(poll.url.path, "/v2/post/publish/status/fetch/")
        self.assertEqual(json.loads(poll.content), {"publish_id": job})
        data = json.loads(init.content)
        self.assertEqual(data["source_info"], {
            "source": "FILE_UPLOAD", "video_size": 5, "chunk_size": 5, "total_chunk_count": 1,
        })
        options = data["post_info"]
        self.assertFalse(options["disable_comment"])
        self.assertTrue(options["disable_duet"])
        self.assertFalse(options["brand_content_toggle"])
        self.assertFalse(options["brand_organic_toggle"])
        self.assertEqual(options["privacy_level"], POST.privacy_level)
        self.assertEqual(put.method, "PUT")
        self.assertEqual(str(put.url), INIT["upload_url"])
        self.assertEqual(put.content, b"media")
        self.assertEqual(put.headers["content-range"], "bytes 0-4/5")
        self.assertEqual(put.headers["content-type"], "video/mp4")
        self.assertNotIn("authorization", put.headers)
        self.assertNotIn("cookie", put.headers)

    def test_last_chunk_includes_remainder(self):
        with patch("tiktokflow.api.direct_post._CHUNK_SIZE", 2):
            self.queue = [ok(CREATOR), ok(INIT), httpx.Response(206), httpx.Response(201)]
            self.api.publish_video(self.path, post=POST)
        self.assertEqual(json.loads(self.sent[1].content)["source_info"]["total_chunk_count"], 2)
        self.assertEqual([r.content for r in self.sent[2:]], [b"me", b"dia"])
        self.assertEqual(self.sent[-1].headers["content-range"], "bytes 2-4/5")

    def test_invalid_consent_metadata_or_file_prevents_network(self):
        for changes in ({"consent": False}, {"consent": "false"}, {"title": "🌳" * 1101},
                        {"duration_sec": float("nan")}, {"duration_sec": 601}, {"privacy_level": ""},
                        {"brand_content_toggle": True}, {"allow_comment": "yes"}):
            with self.subTest(changes=list(changes)), self.assertRaises(InvalidRequest):
                self.api.publish_video(self.path, post=replace(POST, **changes))
        self.path.write_bytes(b"")
        with self.assertRaises(InvalidRequest):
            self.api.publish_video(self.path, post=POST)
        self.assertFalse(self.sent)

    def test_bad_token_fails_before_header_encoding(self):
        for token in ("", "PRIVATE©", "PRIVATE\x00", "PRIVATE\n", "PRIVATE\x7f"):
            with self.assertRaises(AuthError) as failure:
                DirectPostAPI(token, transport=httpx.MockTransport(self.handle))
            self.assertNotIn("PRIVATE", repr(failure.exception))

    def test_permission_denial_retains_only_the_service_code(self):
        error = {"code": "scope_not_authorized", "message": "PRIVATE", "log_id": "PRIVATE"}
        self.queue = [httpx.Response(401, json={"error": error})]
        with self.assertRaises(AuthError) as failure:
            self.api.creator_info()
        self.assertEqual(failure.exception.http_status, 401)
        self.assertEqual(failure.exception.code, "scope_not_authorized")
        self.assertNotIn("PRIVATE", str(failure.exception))

    def test_creator_limits_checked_before_init(self):
        for changes in ({"privacy_level": "PUBLIC_TO_EVERYONE"}, {"duration_sec": 61},
                        {"creator_username": "other"}, {"allow_duet": True}):
            self.queue = [ok(CREATOR)]
            with self.subTest(changes=changes), self.assertRaises(InvalidRequest):
                self.api.publish_video(self.path, post=replace(POST, **changes))
        self.assertEqual(len(self.sent), 4)

    def test_denial_and_malformed_replies_stop_the_flow(self):
        for reply, error in (
            (httpx.Response(403), AuthError),
            (httpx.Response(429, headers={"Retry-After": "30"}), RateLimitError),
            (httpx.Response(307, headers={"Location": "https://example.org"}), InvalidRequest),
            (httpx.Response(200, json={"data": CREATOR}), ServerError),
            (httpx.Response(200, json={"error": {"code": "invalid_param", "message": "PRIVATE"}}), InvalidRequest),
            (httpx.ReadTimeout("PRIVATE"), ServerError),
        ):
            self.queue = [reply]
            with self.assertRaises(error) as failure:
                self.api.publish_video(self.path, post=POST)
            self.assertNotIn("PRIVATE", str(failure.exception))
            self.assertFalse(self.queue)
        self.assertEqual(len(self.sent), 6)

    def test_invalid_destinations_never_receive_media(self):
        for url in ("http://open-upload.tiktokapis.com/", "https://open-upload.tiktokapis.com.bad.test/",
                    "https://example.com@open-upload.tiktokapis.com/", "https://127.0.0.1/",
                    "https://xn--/", None):
            self.queue = [ok(CREATOR), ok({**INIT, "upload_url": url})]
            with self.subTest(url=url), self.assertRaises(ServerError):
                self.api.publish_video(self.path, post=POST)
        self.assertTrue(all(r.method == "POST" for r in self.sent))

    def test_transfer_failure_keeps_job_without_replay(self):
        for failure in (httpx.Response(206), httpx.ReadTimeout("PRIVATE"), httpx.Response(307)):
            self.queue = [ok(CREATOR), ok(INIT), failure]
            with self.assertRaises(ServerError) as exc:
                self.api.publish_video(self.path, post=POST)
            self.assertEqual(exc.exception.publish_id, "job-1")
            self.assertNotIn("PRIVATE", str(exc.exception))
        self.assertEqual(len(self.sent), 9)

    def test_private_post_can_finish_without_public_id(self):
        self.queue = [ok({"status": "PUBLISH_COMPLETE"}), ok({"status": "FAILED", "fail_reason": "video_pull_failed"})]
        status = self.api.get_status("job-1")
        self.assertTrue(status.published)
        self.assertFalse(status.public_post_ids)
        failure = self.api.get_status("job-2")
        self.assertFalse(failure.published)
        self.assertEqual(failure.fail_reason, "video_pull_failed")


class TestAsyncPost(unittest.IsolatedAsyncioTestCase):
    async def test_native_async_upload_and_status(self):
        responses = iter([ok(CREATOR), ok(INIT), httpx.Response(201), ok({"status": "PUBLISH_COMPLETE"})])
        methods = []

        async def handler(request):
            methods.append(request.method)
            return next(responses)

        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "sample.mov"
            video.write_bytes(b"example")
            async with AsyncDirectPostAPI("placeholder", transport=httpx.MockTransport(handler)) as api:
                job = await api.publish_video(video, post=POST)
                self.assertTrue((await api.get_status(job)).published)
        self.assertEqual(methods, ["POST", "POST", "PUT", "POST"])
