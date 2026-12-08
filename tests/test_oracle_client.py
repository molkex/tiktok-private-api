"""Unit tests for HybridOracleClient and OracleJobResult."""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from tiktokflow.core import CONFIRM_TOKEN, HybridOracleClient, OracleJobResult
from tiktokflow.errors import AuthError, InvalidRequest


class TestHybridOracleClient(unittest.TestCase):
    def _mock_resp(self, status_code: int, payload: dict) -> MagicMock:
        r = MagicMock()
        r.status_code = status_code
        r.json.return_value = payload
        r.text = str(payload)
        return r

    def test_health_and_enqueue_payload(self) -> None:
        client = HybridOracleClient("http://127.0.0.1:8920/", api_key="secret_123")
        client._client = MagicMock()
        client._client.get.return_value = self._mock_resp(
            200, {"queue_depth": 0, "stats": {"done": 2}, "uptime": 12.5}
        )
        client._client.post.return_value = self._mock_resp(
            200, {"job_id": 42, "position": 1, "eta_seconds": 11.0}
        )

        h = client.health()
        self.assertEqual(h["stats"]["done"], 2)

        q = client.enqueue("pixel4", "like", "7716862596887989526")
        self.assertEqual(q["job_id"], 42)
        sent = client._client.post.call_args.kwargs["json"]
        self.assertEqual(sent["account_uid"], "pixel4")
        self.assertEqual(sent["action"], "like")
        self.assertEqual(sent["target"], "7716862596887989526")
        self.assertEqual(sent["confirm"], CONFIRM_TOKEN)
        self.assertEqual(sent["auth"]["api_key"], "secret_123")
        client.close()

    def test_wait_polls_until_done_and_execute_returns_result(self) -> None:
        with HybridOracleClient("http://127.0.0.1:8920") as client:
            client._client = MagicMock()
            client._client.post.return_value = self._mock_resp(
                200, {"job_id": 7, "position": 1, "eta_seconds": 11.0}
            )
            client._client.get.side_effect = [
                self._mock_resp(200, {"job_id": 7, "status": "pending", "result": {}}),
                self._mock_resp(200, {"job_id": 7, "status": "done", "result": {"ok": True, "state": "liked"}}),
            ]
            res = client.execute("pixel4", "like", "123456", wait=True, poll_interval=0.01)
            self.assertIsInstance(res, OracleJobResult)
            self.assertTrue(res.ok)
            self.assertEqual(res.status, "done")
            self.assertEqual(res.result["state"], "liked")

    def test_error_mapping(self) -> None:
        client = HybridOracleClient("http://127.0.0.1:8920")
        client._client = MagicMock()
        client._client.post.return_value = self._mock_resp(403, {"detail": "Invalid API key"})
        with self.assertRaises(AuthError):
            client.enqueue("pixel4", "like", "123")

        client._client.get.return_value = self._mock_resp(404, {"detail": "Job not found"})
        with self.assertRaises(InvalidRequest):
            client.status(999)
        client.close()


if __name__ == "__main__":
    unittest.main()
