"""Release consistency checks: package version and user-facing docs."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

import tiktokflow

ROOT = Path(__file__).resolve().parents[1]


class TestReleaseMetadata(unittest.TestCase):
    def test_package_version_matches_pyproject(self) -> None:
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        match = re.search(r'^version = "([^"]+)"$', pyproject, re.MULTILINE)
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.group(1), tiktokflow.__version__)
        self.assertRegex(tiktokflow.__version__, r"^\d+\.\d+\.\d+$")
        self.assertEqual(tiktokflow.__version__, "0.9.14")

    def test_readme_documents_managed_reads_and_doctor(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for token in (
            "user_profile",
            "comments",
            "iter_comments",
            "data_routes",
            "2,500 units/mo",
            "managed-profile",
            "managed-comments",
            "managed_profile",
            "managed_comments",
            "managed-video-detail",
            "managed-transcript",
            "managed_video_detail",
            "managed_transcript",
            "video_detail",
            "transcript",
            "WebVTT",
            "creator-posts @nasa",
            "5 units",
        ):
            with self.subTest(token=token):
                self.assertIn(token, readme)
        self.assertNotIn("paid plans", readme)
        self.assertNotIn("Telegram Stars", readme)

    def test_status_documents_managed_reads_costs_and_doctor(self) -> None:
        status = (ROOT / "STATUS.md").read_text(encoding="utf-8")
        for token in (
            f"v{tiktokflow.__version__}",
            "user_profile",
            "iter_comments",
            "data_routes",
            "2,500 units/mo",
            "managed-profile",
            "managed-comments",
            "managed_profile",
            "managed_comments",
            "managed-video-detail",
            "managed-transcript",
            "managed_video_detail",
            "managed_transcript",
            "video_detail",
            "transcript",
            "WebVTT",
            "26 tools",
            "direct-post-creator-info",
            "direct-post-status",
            "direct-post-publish",
            "direct_post_creator_info",
            "direct_post_status",
            "direct_post_publish",
            "direct_post_publish.py",
            "0%-fee direct USDT",
            "creator-posts @nasa",
            "5 units",
        ):
            with self.subTest(token=token):
                self.assertIn(token, status)
        self.assertNotIn("paid plans", status)
        self.assertNotIn("Telegram Stars", status)

    def test_agent_docs_list_managed_cli_and_mcp(self) -> None:
        for name in ("SKILL.md", "llms.txt"):
            text = (ROOT / name).read_text(encoding="utf-8")
            for token in (
                "managed-profile",
                "managed-comments",
                "managed_profile",
                "managed_comments",
                "managed-video-detail",
                "managed-transcript",
                "managed_video_detail",
                "managed_transcript",
                "creator-posts @nasa",
            ):
                with self.subTest(doc=name, token=token):
                    self.assertIn(token, text)
            with self.subTest(doc=name, token="no Telegram Stars"):
                self.assertNotIn("Telegram Stars", text)
                self.assertNotIn("Stars or Crypto", text)


if __name__ == "__main__":
    unittest.main()
