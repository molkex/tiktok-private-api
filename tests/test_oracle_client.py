"""Unit tests for HybridOracleClient and OracleJobResult."""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from tiktokflow import TikTokAPI
from tiktokflow.api.comment import CommentAPI
from tiktokflow.api.social import SocialAPI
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

    def test_wait_polls_claimed_until_done_and_execute_returns_result(self) -> None:
        with HybridOracleClient("http://127.0.0.1:8920") as client:
            client._client = MagicMock()
            client._client.post.return_value = self._mock_resp(
                200, {"job_id": 7, "position": 1, "eta_seconds": 11.0}
            )
            client._client.get.side_effect = [
                self._mock_resp(200, {"job_id": 7, "status": "pending", "result": {}}),
                self._mock_resp(200, {"job_id": 7, "status": "claimed", "result": {}}),
                self._mock_resp(200, {"job_id": 7, "status": "executing", "result": {}}),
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


class TestSocialAPIOracleRouting(unittest.TestCase):
    def test_pure_http_when_oracle_not_configured(self) -> None:
        transport = MagicMock()
        transport.post.return_value = {"status_code": 0, "is_digg": 1}
        social = SocialAPI(transport)

        res = social.like("7053101596753825025")
        self.assertEqual(res["status_code"], 0)
        transport.post.assert_called_once()

        with self.assertRaises(InvalidRequest):
            social.like("7053101596753825025", via_oracle=True)

    def test_oracle_routing_auto_and_bypass(self) -> None:
        transport = MagicMock()
        transport.post.return_value = {"status_code": 0, "is_digg": 1}
        oracle = MagicMock()
        oracle.execute.return_value = OracleJobResult(
            job_id=99, status="done", result={"ok": True, "state": "liked"}
        )
        social = SocialAPI(transport, oracle=oracle, oracle_account="pixel4")

        res = social.like("7053101596753825025")
        self.assertEqual(res["via"], "hybrid_oracle")
        self.assertTrue(res["ok"])
        self.assertEqual(res["job_id"], 99)
        oracle.execute.assert_called_once_with(
            "pixel4", "like", "7053101596753825025", wait=True, timeout=60.0
        )
        transport.post.assert_not_called()

        # Bypass oracle back to pure HTTP
        http_res = social.like("7053101596753825025", via_oracle=False)
        self.assertEqual(http_res["is_digg"], 1)
        transport.post.assert_called_once()

        # Inviolable @cnn guard still runs BEFORE oracle routing
        with self.assertRaises(ValueError):
            social.follow("6971822573634978822", username="cnn")
        self.assertEqual(oracle.execute.call_count, 1)

        # Follow/unfollow resolve username cleanly for oracle
        social.follow("12345", username="@example_user")
        oracle.execute.assert_called_with(
            "pixel4", "follow", "example_user", wait=True, timeout=60.0
        )

    def test_tiktok_api_factory_wires_oracle(self) -> None:
        client = TikTokAPI(
            api_key="test_key",
            platform="ios",
            region="US",
            oracle="http://127.0.0.1:8920",
            oracle_api_key="ok_123",
            oracle_account="pixel4",
        )
        self.assertIsInstance(client.oracle, HybridOracleClient)
        self.assertIs(client.social._oracle, client.oracle)
        self.assertIs(client.comment._oracle, client.oracle)
        self.assertEqual(client.social._oracle_account, "pixel4")
        self.assertEqual(client.comment._oracle_account, "pixel4")
        client.oracle.close()
        client.close()


class TestCommentAPIOracleRouting(unittest.TestCase):
    def test_comment_publish_http_and_oracle_routing(self) -> None:
        transport = MagicMock()
        transport.post.return_value = {"status_code": 0}
        c_http = CommentAPI(transport)

        res = c_http.publish("7053101596753825025", "hello")
        self.assertEqual(res["status_code"], 0)
        transport.post.assert_called_once()

        with self.assertRaises(InvalidRequest):
            c_http.publish("7053101596753825025", "hello", via_oracle=True)

        oracle = MagicMock()
        oracle.execute.return_value = OracleJobResult(
            job_id=101, status="done", result={"ok": True, "state": "commented"}
        )
        c_oracle = CommentAPI(transport, oracle=oracle, oracle_account="pixel4")
        res_o = c_oracle.publish("7053101596753825025", "nice!")
        self.assertTrue(res_o["ok"])
        self.assertEqual(res_o["via"], "hybrid_oracle")
        self.assertEqual(res_o["job_id"], 101)
        oracle.execute.assert_called_once_with(
            "pixel4", "comment", "7053101596753825025|nice!", wait=True, timeout=60.0
        )

        c_oracle.publish("7053101596753825025", "bypass", via_oracle=False)
        self.assertEqual(transport.post.call_count, 2)


if __name__ == "__main__":
    unittest.main()
