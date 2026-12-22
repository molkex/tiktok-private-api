"""Regression tests: public-sdk follow payloads match the genuine 48.2.4 app."""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs as _parse_qs

from tiktokflow.api.async_endpoints import AsyncSocialAPI
from tiktokflow.api.social import SocialAPI


def parse_qs(qs: str):
    return _parse_qs(qs, keep_blank_values=True)


class SocialFollowPayloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_follow_sends_form_body_like_app(self):
        transport = MagicMock()
        transport.post = AsyncMock(return_value={"status_code": 0, "follow_status": 1})
        res = await AsyncSocialAPI(transport).follow(
            "6807548938834101254", sec_user_id="MS4wLjABAAAAsec"
        )
        self.assertEqual(res["status_code"], 0)
        args, kw = transport.post.call_args
        self.assertEqual(args[0], "/aweme/v1/commit/follow/user/")
        self.assertNotIn("params", kw)
        self.assertTrue(kw["full_sign"])
        self.assertEqual(
            kw["headers"]["Content-Type"],
            "application/x-www-form-urlencoded; charset=UTF-8",
        )
        q = parse_qs(kw["data"].decode())
        self.assertEqual(q["user_id"], ["6807548938834101254"])
        self.assertEqual(q["sec_user_id"], ["MS4wLjABAAAAsec"])
        self.assertEqual(q["type"], ["1"])
        self.assertEqual(q["channel_id"], ["3"])
        self.assertEqual(q["from"], ["19"])
        self.assertEqual(q["from_pre"], ["0"])
        self.assertEqual(q["is_network_available"], ["true"])
        self.assertEqual(q["previous_page"], [""])
        self.assertTrue(q["action_time"][0].isdigit())

    async def test_async_unfollow_uses_action_zero_and_sec_uid(self):
        transport = MagicMock()
        transport.post = AsyncMock(return_value={"status_code": 0})
        await AsyncSocialAPI(transport).unfollow("42", sec_user_id="sec42")
        _, kw = transport.post.call_args
        q = parse_qs(kw["data"].decode())
        self.assertEqual(q["type"], ["0"])
        self.assertEqual(q["sec_user_id"], ["sec42"])
        self.assertEqual(q["from_pre"], ["0"])

    async def test_sync_follow_defaults_match_genuine_app(self):
        transport = MagicMock()
        transport.post.return_value = {"status_code": 0, "follow_status": 1}
        res = SocialAPI(transport).follow("7", sec_user_id="sec7")
        self.assertEqual(res["status_code"], 0)
        args, kw = transport.post.call_args
        self.assertEqual(args[0], "/aweme/v1/commit/follow/user/")
        q = parse_qs(kw["data"].decode())
        self.assertEqual(q["from_pre"], ["0"])
        self.assertEqual(q["sec_user_id"], ["sec7"])
        self.assertEqual(q["type"], ["1"])
        self.assertTrue(kw["write"])
        self.assertTrue(kw["full_sign"])
        self.assertEqual(
            kw["headers"]["Content-Type"],
            "application/x-www-form-urlencoded; charset=UTF-8",
        )


if __name__ == "__main__":
    unittest.main()
