"""Unit tests for HybridOracleClient and OracleJobResult."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock

from tiktokflow import AsyncHybridOracleClient, TikTokAPI
from tiktokflow.android.async_client import AsyncAndroidClient
from tiktokflow.api.async_endpoints import AsyncCommentAPI, AsyncEffectAPI, AsyncSocialAPI
from tiktokflow.api.comment import CommentAPI
from tiktokflow.api.social import SocialAPI
from tiktokflow.core import CONFIRM_TOKEN, HybridOracleClient, OracleJobResult
from tiktokflow.errors import AuthError, InvalidRequest
from tiktokflow.ios import AsyncIOSClient, IOSDevice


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

    def test_ios_node_convenience_methods(self) -> None:
        with HybridOracleClient("http://127.0.0.1:8920") as client:
            client.execute = MagicMock(
                return_value=OracleJobResult(job_id=5, status="done", result={"ok": True})
            )
            client.sync_node("acc1", country="PL", lang="ru", fast_reset=True)
            client.execute.assert_called_with(
                "acc1",
                "sync",
                json.dumps({"country": "PL", "lang": "ru", "fast_reset": True}, separators=(",", ":")),
                wait=True,
                timeout=60.0,
            )

            client.provision_proxy("acc1", country="pl", rotation=-1, package_id=83311, lang="ru")
            client.execute.assert_called_with(
                "acc1",
                "provision_proxy",
                json.dumps(
                    {"country": "pl", "rotation": -1, "package_id": 83311, "lang": "ru", "reuse_existing": True},
                    separators=(",", ":"),
                ),
                wait=True,
                timeout=90.0,
            )

            client.export_session("acc1", fast_reset=True)
            client.execute.assert_called_with("acc1", "fast_reset_export", "", wait=True, timeout=60.0)

            client.save_snapshot("acc1", "snap_v1")
            client.execute.assert_called_with("acc1", "save_snapshot", "snap_v1", wait=True, timeout=60.0)

            client.restore_snapshot("acc1")
            client.execute.assert_called_with("acc1", "restore_snapshot", "acc1", wait=True, timeout=60.0)

    def test_async_ios_client_oracle_and_from_session_env(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as tf:
            tf.write(
                "TIKTOK_IOS_DEVICE_ID='7683480882107516436'\n"
                "TIKTOK_IOS_INSTALL_ID='7683482012775565076'\n"
                "TIKTOK_IOS_SESSIONID='sess_async_1'\n"
            )
            env_path = tf.name
        try:
            oracle = MagicMock()
            client = AsyncIOSClient.from_session_env(
                env_path, signer=MagicMock(), oracle=oracle, oracle_account="ios_acc_1"
            )
            self.assertIs(client.oracle, oracle)
            self.assertEqual(client.oracle_account, "ios_acc_1")
            self.assertEqual(client.device.device_id, "7683480882107516436")
            self.assertTrue(client.is_authenticated)
        finally:
            os.unlink(env_path)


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


class TestAsyncHybridOracleClient(unittest.IsolatedAsyncioTestCase):
    def _mock_resp(self, status_code: int, payload: dict) -> MagicMock:
        r = MagicMock()
        r.status_code = status_code
        r.json.return_value = payload
        r.text = str(payload)
        return r

    async def test_async_oracle_health_enqueue_wait_execute(self) -> None:
        async with AsyncHybridOracleClient("http://127.0.0.1:8920/", api_key="secret_123") as client:
            client._client = MagicMock()
            client._client.aclose = AsyncMock()
            client._client.get = AsyncMock(
                side_effect=[
                    self._mock_resp(200, {"queue_depth": 0, "stats": {"done": 3}, "uptime": 5.0}),
                    self._mock_resp(200, {"job_id": 11, "status": "pending", "result": {}}),
                    self._mock_resp(200, {"job_id": 11, "status": "done", "result": {"ok": True, "state": "liked"}}),
                ]
            )
            client._client.post = AsyncMock(
                return_value=self._mock_resp(200, {"job_id": 11, "position": 1, "eta_seconds": 11.0})
            )

            h = await client.health()
            self.assertEqual(h["stats"]["done"], 3)

            res = await client.execute("pixel4", "like", "123456", wait=True, poll_interval=0.001)
            self.assertTrue(res.ok)
            self.assertEqual(res.job_id, 11)
            self.assertEqual(res.result["state"], "liked")

    async def test_async_clients_wire_oracle_and_effect_and_repost(self) -> None:
        from tiktokflow.android.device import Device

        sync_oracle = MagicMock()
        sync_oracle.execute.return_value = OracleJobResult(
            job_id=50, status="done", result={"ok": True}
        )
        async_oracle = MagicMock()
        async_oracle.execute = AsyncMock(
            return_value=OracleJobResult(job_id=51, status="done", result={"ok": True})
        )

        a_client = AsyncAndroidClient(
            Device(), signer=MagicMock(), oracle=async_oracle, oracle_account="pixel4",
        )
        self.assertIsInstance(a_client.effect, AsyncEffectAPI)
        res_f = await a_client.social.follow("12345", username="@target")
        self.assertTrue(res_f["ok"])
        self.assertEqual(res_f["job_id"], 51)
        async_oracle.execute.assert_awaited_once_with(
            "pixel4", "follow", "target", wait=True, timeout=60.0
        )

        res_c = await a_client.comment.publish("7053101596753825025", "hi")
        self.assertTrue(res_c["ok"])

        with self.assertRaises(ValueError):
            await a_client.social.follow("6971822573634978822")

        # Bypass oracle -> hits transport
        a_client.transport.post = AsyncMock(return_value={"status_code": 0})
        bypass_res = await a_client.social.like("7053101596753825025", via_oracle=False)
        self.assertEqual(bypass_res["status_code"], 0)
        await a_client.social.repost("7053101596753825025")
        await a_client.social.unrepost("7053101596753825025")
        await a_client.close()

        # Sync oracle wrapped via asyncio.to_thread on AsyncIOSClient
        ios_client = AsyncIOSClient(
            IOSDevice(), signer=MagicMock(), oracle=sync_oracle, oracle_account="ios_1",
        )
        self.assertIsInstance(ios_client.effect, AsyncEffectAPI)
        res_ios = await ios_client.social.like("7053101596753825025")
        self.assertEqual(res_ios["job_id"], 50)
        sync_oracle.execute.assert_called_once_with(
            "ios_1", "like", "7053101596753825025", wait=True, timeout=60.0
        )
        await ios_client.close()


if __name__ == "__main__":
    unittest.main()
