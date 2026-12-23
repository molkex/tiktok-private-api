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

    def test_readme_documents_managed_reads_and_doctor(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for token in (
            "user_profile",
            "comments",
            "iter_comments",
            "data_routes",
            "2,500 units/mo",
        ):
            with self.subTest(token=token):
                self.assertIn(token, readme)
        self.assertNotIn("paid plans", readme)

    def test_status_documents_managed_reads_costs_and_doctor(self) -> None:
        status = (ROOT / "STATUS.md").read_text(encoding="utf-8")
        for token in (
            f"v{tiktokflow.__version__}",
            "user_profile",
            "iter_comments",
            "data_routes",
            "2,500 units/mo",
        ):
            with self.subTest(token=token):
                self.assertIn(token, status)
        self.assertNotIn("paid plans", status)


if __name__ == "__main__":
    unittest.main()

