"""Offline checks for PEP 561 typing marker and GitHub Actions CI workflow."""
from __future__ import annotations

import unittest
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None

ROOT = Path(__file__).resolve().parents[1]
PY_TYPED = ROOT / "tiktokflow" / "py.typed"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def _collect_run_commands(workflow: dict[object, object]) -> list[str]:
    jobs = workflow.get("jobs")
    if not isinstance(jobs, dict):
        return []
    commands: list[str] = []
    for job in jobs.values():
        if not isinstance(job, dict):
            continue
        steps = job.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            if isinstance(step, dict) and isinstance(step.get("run"), str):
                commands.append(step["run"])
    return commands


class TestPackagingAndCI(unittest.TestCase):
    def test_py_typed_marker_exists_and_is_empty(self) -> None:
        self.assertTrue(PY_TYPED.is_file(), f"Missing PEP 561 marker: {PY_TYPED}")
        self.assertEqual(PY_TYPED.read_bytes(), b"")

    def test_ci_workflow_exists_and_has_required_checks(self) -> None:
        self.assertTrue(CI_WORKFLOW.is_file(), f"Missing CI workflow: {CI_WORKFLOW}")
        raw = CI_WORKFLOW.read_text(encoding="utf-8")

        for version in ("3.11", "3.12", "3.13"):
            with self.subTest(python_version=version):
                self.assertIn(version, raw)

        self.assertIn("ubuntu-latest", raw)
        self.assertIn("ruff check tiktokflow tests examples", raw)
        self.assertIn("pytest -q", raw)
        self.assertIn("python -m build", raw)
        self.assertIn("tiktokflow/py.typed", raw)

        if yaml is not None:
            parsed = yaml.safe_load(raw)
            self.assertIsInstance(parsed, dict)
            # YAML 1.1 loads unquoted `on:` as boolean True.
            triggers = parsed.get("on", parsed.get(True))
            self.assertIsInstance(triggers, dict)
            self.assertIn("push", triggers)
            self.assertIn("main", triggers["push"]["branches"])
            self.assertIn("pull_request", triggers)

            jobs = parsed.get("jobs")
            self.assertIsInstance(jobs, dict)
            self.assertTrue(jobs)
            for job_name, job in jobs.items():
                with self.subTest(job=job_name):
                    self.assertEqual(job.get("runs-on"), "ubuntu-latest")

            test_job = jobs["test"]
            matrix_versions = test_job["strategy"]["matrix"]["python-version"]
            self.assertEqual(matrix_versions, ["3.11", "3.12", "3.13"])

            commands = "\n".join(_collect_run_commands(parsed))
            self.assertIn("ruff check tiktokflow tests examples", commands)
            self.assertIn("pytest -q", commands)
            self.assertIn("python -m build", commands)
            self.assertIn("tiktokflow/py.typed", commands)


if __name__ == "__main__":
    unittest.main()
