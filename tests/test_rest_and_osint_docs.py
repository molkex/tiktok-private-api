"""Offline content checks for docs/REST_QUICKSTART.md and docs/OSINT_ENDPOINT_MAP.md.

These are documentation contract tests: required endpoints, costs, error codes,
no-Python (n8n/curl/JS) coverage, OSINT category coverage, relative-link
resolution, no real-looking secret tokens, and capability-matrix consistency.
No network is used.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

from tiktokflow.core.capabilities import CapabilityMatrix

ROOT = Path(__file__).resolve().parents[1]
REST_PATH = ROOT / "docs" / "REST_QUICKSTART.md"
OSINT_PATH = ROOT / "docs" / "OSINT_ENDPOINT_MAP.md"

# Real keys look like sk_live_<long token>. Placeholders in the docs use dots or
# unicode ellipsis and must not match.
REAL_KEY_RE = re.compile(r"sk_live_[A-Za-z0-9]{12,}")
REAL_KEY_DASH_RE = re.compile(r"sk-[A-Za-z0-9_-]{20,}")
TELEGRAM_TOKEN_RE = re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b")
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class TestRestQuickstartDocs(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = _read(REST_PATH)
        cls.lines = cls.text.splitlines()

    def test_document_exists_and_has_expected_sections(self) -> None:
        self.assertGreater(len(self.text), 5000)
        for heading in (
            "## 1. Quickstart",
            "## 2. Base URL, auth, and key handling",
            "## 3. Endpoint reference",
            "## 4. curl examples",
            "## 5. JavaScript (Node.js",
            "## 6. n8n HTTP Request node setup",
            "## 7. Errors, rate limits, retries, and pagination",
            "## 8. Plans, quota, and cost math",
            "## 9. Related docs and security notes",
        ):
            with self.subTest(heading=heading):
                self.assertIn(heading, self.text)
        self.assertIn("https://sign.54-38-243-162.nip.io", self.text)
        self.assertIn("@tiktok_private_api_bot", self.text)

    def test_auth_and_endpoint_contract(self) -> None:
        for token in (
            "Authorization: Bearer <key>",
            "Authorization: Bearer $TIKTOK_KEY",
            "X-API-Key",
            "`POST /v1/sign`",
            "`GET /v1/auth/check`",
            "`GET /pricing`",
            "`GET /openapi.json`",
            "`GET /v1/data/creator_posts`",
            "`GET /v1/data/user_profile`",
            "`GET /v1/data/comments`",
            "`GET /v1/data/video_detail`",
            "`GET /v1/data/transcript`",
        ):
            with self.subTest(token=token):
                self.assertIn(token, self.text)
        # Parameter names and limits that clients must send.
        for param in ("sec_user_id", "max_cursor", "count` 1–50", "username", "aweme_id", "cursor", "`lang`"):
            with self.subTest(param=param):
                self.assertIn(param, self.text)
        # Free + paid availability and success-only charging.
        self.assertIn("Free + paid", self.text)
        self.assertIn("charged **only after a successful `200` read**", self.text)
        self.assertIn("valid empty transcript", self.text.lower())
        self.assertNotIn("paid plans only", self.text.lower())

    def test_costs_and_plan_values(self) -> None:
        rows: dict[str, list[str]] = {}
        for line in self.lines:
            if line.startswith("| `GET /v1/data/"):
                rows.setdefault(line.split("|")[1].strip(), []).append(line)
        for endpoint, expected in (
            ("user_profile", "**1**"),
            ("video_detail", "**1**"),
            ("transcript", "**1**"),
            ("creator_posts", "**2 / page**"),
            ("comments", "**2 / page**"),
        ):
            with self.subTest(endpoint=endpoint):
                self.assertTrue(any(expected in line for line in rows[f"`GET /v1/data/{endpoint}`"]))
        for token in (
            "**1** per call", "1,250", "2,500", "100,000", "500,000",
            "2,500,000", "$19/mo", "$49/mo", "$149/mo", "$0.19", "$0.10",
            "$0.06", "25,000", "$0.40", "100 req/s", "6,000", "1,000",
            '"video_detail_cost": 1', '"transcript_cost": 1', '"social_write_cost": 5',
        ):
            with self.subTest(token=token):
                self.assertIn(token, self.text)
        # No stale three-route claim: all five managed data routes are listed together.
        self.assertNotIn("only three", self.text.lower())
        for endpoint in ("creator_posts", "user_profile", "comments", "video_detail", "transcript"):
            self.assertGreaterEqual(self.text.count(f"/v1/data/{endpoint}"), 2)

    def test_live_verified_examples_are_documented(self) -> None:
        for token in (
            "7665075736742530317", "7722257662485875999",
            "25000", "3600000", "22 cues", "920 chars", "1611 chars",
            "eng-US", "webvtt", "empty transcript", "cost 1",
            "### 3.10 Live-verified examples",
        ):
            with self.subTest(token=token):
                self.assertIn(token, self.text)
        # All three live examples are GET calls with the documented aweme_id.
        for aweme_id in ("7665075736742530317", "7722257662485875999"):
            self.assertRegex(self.text, rf"/v1/data/(?:video_detail|transcript).*?{aweme_id}|{aweme_id}")

    def test_n8n_curl_js_paths_need_no_python(self) -> None:
        for token in (
            "no Python required", "No Python here", "n8n", "HTTP Request",
            "Header Auth", "Send Query Parameters", "Never Error", "**IF** node",
            "**Wait** node", "curl -sS", "fetch(", "JavaScript", "Node.js",
            "Authorization: Bearer", "Content-Type: application/json",
        ):
            with self.subTest(token=token):
                self.assertIn(token, self.text)
        # n8n must cover both GET managed reads and POST /v1/sign body setup.
        self.assertIn("### 6.2 Managed reads (GET)", self.text)
        self.assertIn("### 6.3 `POST /v1/sign` in n8n", self.text)
        self.assertIn("Send Body", self.text)
        # JS fetch must include method/headers and error handling.
        self.assertIn("await fetch(", self.text)
        self.assertIn("res.ok", self.text)

    def test_errors_quota_headers_and_retry_semantics(self) -> None:
        for token in (
            "400", "401", "402", "403", "422", "429", "503",
            "quota_exceeded", "managed_read_unavailable", "Retry-After",
            "X-Plan", "X-Quota-Limit", "X-Quota-Remaining", "X-Quota-Reset",
            "unlimited", "X-Quota-*", "backoff", "jitter",
            "has_more", "max_cursor",
        ):
            with self.subTest(token=token):
                self.assertIn(token, self.text)
        # 402 is not retried in a loop; 429/503 are retried with bounded backoff.
        self.assertRegex(self.text, r"402.*(?:do not loop|Stop|upgrade)")
        self.assertIn("The current sign server does not guarantee a `Retry-After` header", self.text)

    def test_rest_doc_has_no_real_looking_secrets(self) -> None:
        for pattern in (REAL_KEY_RE, REAL_KEY_DASH_RE, TELEGRAM_TOKEN_RE):
            with self.subTest(pattern=pattern.pattern):
                self.assertIsNone(pattern.search(self.text))
        self.assertIn("sk_live_...", self.text)


class TestOsintEndpointMap(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = _read(OSINT_PATH)
        cls.lines = cls.text.splitlines()

    def test_document_exists_and_covers_required_categories(self) -> None:
        self.assertGreater(len(self.text), 20000)
        for token in (
            "## 1. Availability legend",
            "## 2. Capability matrix",
            "## 3. Managed REST endpoints",
            "## 4. Profile and identity",
            "## 5. Posts, feeds, and timelines",
            "## 6. Video detail, statistics, and download",
            "## 7. Comments",
            "## 8. Transcripts and captions",
            "## 9. Search and discovery",
            "## 10. Hashtags",
            "## 11. Music and sounds",
            "## 12. Downloader and media",
            "## 13. Followers and following",
            "## 14. Live streams and viewers",
            "## 15. Creator and utility extras",
            "## 16. CLI and MCP map",
            "## 18. What is NOT exposed / dead ends",
        ):
            with self.subTest(token=token):
                self.assertIn(token, self.text)
        for legend in ("ZD", "LI", "WEB", "MANAGED", "DEAD", "NOT EXPOSED"):
            with self.subTest(legend=legend):
                self.assertIn(legend, self.text)

    def test_required_needs_are_mapped_to_real_sdk_endpoints(self) -> None:
        for token in (
            "profile_other", "resolve_username", "user_profile",
            "creator_posts", "iter_public_posts", "my_posts",
            "video.detail", "multi_detail", "video.stats", "video_detail",
            "comment.list", "comment.replies", "iter_list", "comments",
            "video.transcript", "WebVTT", "webvtt", "transcript",
            "search.general", "search.videos", "search.users", "hashtag_search",
            "hashtag_detail", "hashtag_videos", "hashtag_info",
            "music.detail", "music.videos", "music_info",
            "follower_list", "following_list", "iter_followers", "iter_following",
            "live.recommend", "live.check_alive", "live.room_audience",
            "video.download", "download_video", "extract_video_download_url",
            "WebClient", "AsyncWebClient", "video_detail_web",
            "tiktokflow/core/capabilities.py", "cli.py", "mcp_server.py",
            "cli", "MCP",
        ):
            with self.subTest(token=token):
                self.assertIn(token, self.text)

    def test_managed_rest_routes_are_included_with_costs(self) -> None:
        for endpoint in ("user_profile", "creator_posts", "comments", "video_detail", "transcript"):
            with self.subTest(endpoint=endpoint):
                self.assertIn(f"`GET /v1/data/{endpoint}`", self.text)
        for token in ("**1 unit**", "**2 units/page**", "Free and paid", "valid empty transcript"):
            with self.subTest(token=token):
                self.assertIn(token, self.text)
        self.assertIn("exactly these five `/v1/data/*` routes", self.text)
        # Managed routes that do not exist must be called out as absent.
        self.assertRegex(self.text, r"no managed routes for followers, search, hashtags")

    def test_live_viewers_limitations_and_downloader_are_factual(self) -> None:
        # Room audience exists but is not a full viewer identity list.
        row = next(line for line in self.lines if "`tt.live.room_audience(" in line)
        self.assertIn("/webcast/user/ranklist/", row)
        self.assertIn("not** a documented complete real-time viewer identity list", row)
        self.assertIn("room_audience", self.text)
        self.assertRegex(self.text, r"What is NOT exposed for live:.*viewer identity list")
        self.assertIn("No live methods in `WebClient`", self.text)
        # Downloader: real SDK/web download, no managed media URLs, no DRM bypass.
        self.assertIn("tt.video.download(aweme_id, dest=None)", self.text)
        self.assertIn("WebClient.download_video", self.text)
        self.assertIn("does not return `play_addr`/`download_addr`", self.text)
        self.assertIn("No DRM bypass", self.text)
        # Followers/following: no SDK hard cap claimed; no managed route.
        self.assertIn("does **not** impose an extra hard page-size cap", self.text)
        self.assertIn("No managed followers/following route exists", self.text)
        self.assertIn("login-gated paging", self.text)

    def test_not_exposed_and_dead_ends_are_documented(self) -> None:
        for token in (
            "NOT EXPOSED", "DEAD", "digg_list", "pure-HTTP", "silently dropped",
            "Speech-to-text", "Photo / carousel", "Audio / music file download",
            "Managed media download", "no managed live route", "No managed music endpoint",
            "No managed hashtag endpoint", "no managed replies route",
        ):
            with self.subTest(token=token):
                self.assertIn(token, self.text)

    def test_capability_matrix_matches_sdk_and_is_labelled_honestly(self) -> None:
        # Cross-check the documented rows against the actual SDK matrix.
        expected = {
            ("android", "feed"): "pure_http",
            ("ios", "profile"): "pure_http",
            ("android", "publish_video"): "device_bridge",
            ("ios", "publish_video"): "pure_http",
            ("android", "publish_photo"): "device_bridge",
            ("ios", "publish_photo"): "pure_http",
            ("android", "follow"): "device_bridge",
            ("ios", "follow"): "device_bridge",
            ("android", "like"): "device_bridge",
            ("android", "comment"): "device_bridge",
            ("android", "collect"): "device_bridge",
            ("android", "unfollow"): "pure_http",
            ("ios", "unfollow"): "pure_http",
            ("web_desktop", "unfollow"): "browser_runtime",
            ("web_desktop", "profile_edit"): "browser_runtime",
            ("web_ios", "profile_edit"): "unsupported",
            ("android", "upload_storage"): "pure_http",
            ("web_desktop", "upload_storage"): "browser_runtime",
            ("android", "register_device"): "pure_http",
            ("web_desktop", "register_device"): "unsupported",
        }
        for (platform, action), mode in expected.items():
            with self.subTest(platform=platform, action=action):
                self.assertEqual(CapabilityMatrix.get(platform, action).value, mode)
        row = next(line for line in self.lines if line.startswith("| `publish_video`, `publish_photo`"))
        self.assertIn("| `device_bridge` | `pure_http` | `browser_runtime` | `unsupported` |", row)
        follow_row = next(line for line in self.lines if line.startswith("| `follow`, `like`, `comment`, `collect`"))
        self.assertIn("| `device_bridge` | `device_bridge` | `browser_runtime` | `browser_runtime` |", follow_row)
        self.assertIn("Capability ids:", self.text)
        # The honest caveat about matrix vs live STATUS must stay.
        self.assertIn("not a promise that every write is persisted", self.text)
        self.assertIn("live STATUS testing still does not show reliable zero-device publishing", self.text)

    def test_osint_doc_has_no_real_looking_secrets(self) -> None:
        for pattern in (REAL_KEY_RE, REAL_KEY_DASH_RE, TELEGRAM_TOKEN_RE):
            with self.subTest(pattern=pattern.pattern):
                self.assertIsNone(pattern.search(self.text))


class TestDocsCrossLinks(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.docs = {
            REST_PATH: _read(REST_PATH),
            OSINT_PATH: _read(OSINT_PATH),
            ROOT / "docs" / "HIGH_VOLUME_GUIDE.md": _read(ROOT / "docs" / "HIGH_VOLUME_GUIDE.md"),
        }

    def test_relative_markdown_links_resolve(self) -> None:
        for path, text in self.docs.items():
            for raw_target in LINK_RE.findall(text):
                target = raw_target.strip().strip("<>")
                if not target or target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                file_part = target.split("#", 1)[0]
                if not file_part:
                    continue
                resolved = (path.parent / file_part).resolve()
                with self.subTest(doc=path.name, target=target):
                    self.assertTrue(resolved.is_file(), f"broken relative link {target!r} in {path.name}")
                    self.assertTrue(str(resolved).startswith(str(ROOT.resolve())), f"link escapes repo: {target}")

    def test_docs_cross_reference_each_other(self) -> None:
        rest = self.docs[REST_PATH]
        osint = self.docs[OSINT_PATH]
        guide = self.docs[ROOT / "docs" / "HIGH_VOLUME_GUIDE.md"]
        self.assertIn("OSINT_ENDPOINT_MAP.md", rest)
        self.assertIn("HIGH_VOLUME_GUIDE.md", rest)
        self.assertIn("REST_QUICKSTART.md", osint)
        self.assertIn("HIGH_VOLUME_GUIDE.md", osint)
        self.assertIn("REST_QUICKSTART.md", guide)
        self.assertIn("OSINT_ENDPOINT_MAP.md", guide)
        self.assertIn("../README.md", rest)
        self.assertIn("../STATUS.md", rest)

    def test_no_real_key_tokens_in_related_docs(self) -> None:
        for path, text in self.docs.items():
            with self.subTest(doc=path.name):
                self.assertIsNone(REAL_KEY_RE.search(text))
                self.assertIsNone(REAL_KEY_DASH_RE.search(text))
                self.assertIsNone(TELEGRAM_TOKEN_RE.search(text))


if __name__ == "__main__":
    unittest.main()
