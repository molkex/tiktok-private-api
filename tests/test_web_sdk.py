"""Unit tests for Stage 3 Web SDK: WebDeviceContext, RemoteWebSigner, and WebClient APIs."""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from tiktokflow.core.session import SessionBundle
from tiktokflow.profiles import (
    WebDeviceContext,
    WebGPUInfo,
    WebMSSDKState,
    WebNavigatorInfo,
    build_web_device,
)
from tiktokflow.web import RemoteWebSigner, WebClient, WebSignature


class _DummyWebSigner:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def sign(
        self,
        url: str,
        *,
        body: str = "",
        user_agent: str = "",
        timestamp: int | None = None,
        canvas_value: int = 0,
    ) -> WebSignature:
        self.calls.append(
            {
                "url": url,
                "body": body,
                "user_agent": user_agent,
                "timestamp": timestamp,
                "canvas_value": canvas_value,
            }
        )
        sep = "&" if "?" in url else "?"
        return WebSignature(
            signed_url=f"{url}{sep}X-Bogus=DFSzsVu001&X-Gnarly=gnarly_tok_001",
            x_bogus="DFSzsVu001",
            x_gnarly="gnarly_tok_001",
            ms_token="ms_from_signer",
        )


class TestWebSDK(unittest.TestCase):
    def test_build_web_device_all_variants_and_roundtrip(self) -> None:
        for variant, expected_touch in (("desktop", 0), ("mobile_ios", 5), ("mobile_android", 5)):
            ctx = build_web_device(variant)
            self.assertIsInstance(ctx, WebDeviceContext)
            self.assertIsInstance(ctx.gpu, WebGPUInfo)
            self.assertIsInstance(ctx.navigator, WebNavigatorInfo)
            self.assertIsInstance(ctx.mssdk, WebMSSDKState)
            self.assertEqual(ctx.variant, variant)
            self.assertEqual(ctx.aid, "1459")
            self.assertEqual(ctx.navigator.max_touch_points, expected_touch)
            self.assertTrue(ctx.mssdk.verify_fp.startswith("verify_"))
            self.assertEqual(len(ctx.device_id), 19)

            restored = WebDeviceContext.from_dict(ctx.to_dict())
            self.assertEqual(restored.to_dict(), ctx.to_dict())

    def test_remote_web_signer_payload_and_response(self) -> None:
        signer = RemoteWebSigner("https://web-api.tikapis.com", "tikapis_secret")
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {
            "signed_url": "https://www.tiktok.com/api/commit/item/digg/?aid=1459&X-Bogus=XB1&X-Gnarly=XG1",
            "x_bogus": "XB1",
            "x_gnarly": "XG1",
        }
        signer._client = MagicMock()
        signer._client.post.return_value = fake_resp

        sig = signer.sign(
            "https://www.tiktok.com/api/commit/item/digg/?aid=1459",
            body="",
            user_agent="Mozilla/5.0",
            timestamp=1796764000,
            canvas_value=123456789,
        )
        self.assertEqual(sig.x_bogus, "XB1")
        self.assertEqual(sig.x_gnarly, "XG1")
        self.assertIn("X-Gnarly=XG1", sig.signed_url)
        sent_json = signer._client.post.call_args.kwargs["json"]
        self.assertEqual(sent_json["timestamp"], 1796764000)
        self.assertEqual(sent_json["canvas_value"], 123456789)
        signer.close()

    def test_web_client_lifecycle_and_signed_interactions(self) -> None:
        session = SessionBundle(cookies={"sessionid": "sess_abc", "sid_tt": "sid_xyz"})
        signer = _DummyWebSigner()
        wc = WebClient(variant="desktop", region="DE", session=session, web_signer=signer)

        recorded: list[tuple[str, str, dict[str, str] | None, object]] = []

        def _fake_send(method: str, url: str, *, headers=None, data=None):
            recorded.append((method, url, headers, data))
            if url == "https://www.tiktok.com/login":
                wc._harvest_web_cookies(
                    {"set-cookie": "tt_csrf_token=csrf_from_hdr; Path=/; HttpOnly"}
                )
                html = (
                    '<script>window.__INIT__ = {"nonce":"nonce_12345678",'
                    '"encryptedWebId":"enc_web_999","deviceId":"7412345678901234567"};</script>'
                )
                return 200, {}, html
            if "mssdk-va.tiktok.com/web/report" in url:
                wc._harvest_web_cookies({"set-cookie": "msToken=ms_cookie_fresh; Path=/"})
                return 200, {}, '{"status_code":0,"message":"ok"}'
            if "passport/web/store_region" in url:
                return 200, {}, '{"message":"success","data":{"region":"de"}}'
            if "get_qrcode" in url:
                return 200, {}, '{"message":"success","data":{"token":"qr_tok_1","qrcode_index_url":"https://tiktok.com/qr"}}'
            if "check_qrconnect" in url:
                return 200, {}, '{"message":"success","data":{"status":"confirmed"}}'
            return 200, {}, '{"status_code":0,"ok":true}'

        wc._send_raw = _fake_send  # type: ignore[method-assign]

        reg = wc.device_register()
        self.assertEqual(reg["mssdk"]["nonce"], "nonce_12345678")
        self.assertEqual(reg["mssdk"]["encrypted_webid"], "enc_web_999")
        self.assertEqual(reg["mssdk"]["csrf_token"], "csrf_from_hdr")
        self.assertEqual(reg["device_id"], "7412345678901234567")

        rep = wc.ri_report()
        self.assertEqual(rep["status_code"], 0)
        self.assertEqual(wc.device_context.mssdk.ms_token, "ms_cookie_fresh")
        self.assertEqual(wc.session.cookies["msToken"], "ms_cookie_fresh")

        sr = wc.store_region()
        self.assertEqual(sr["message"], "success")
        qr = wc.qr_get()
        self.assertEqual(qr["data"]["token"], "qr_tok_1")
        qr_st = wc.qr_check("qr_tok_1")
        self.assertEqual(qr_st["data"]["status"], "confirmed")

        self.assertTrue(wc.user_self()["ok"])
        self.assertTrue(wc.like_video("7300000000000000001")["ok"])
        self.assertTrue(wc.follow_user("12345", "sec_123")["ok"])
        self.assertTrue(wc.publish_comment("7300000000000000001", "nice clip")["ok"])

        self.assertEqual(len(signer.calls), 4)
        self.assertTrue(all(c["canvas_value"] == wc.device_context.canvas for c in signer.calls))
        signed_urls = [url for _m, url, _h, _d in recorded[-4:]]
        self.assertTrue(all("X-Bogus=DFSzsVu001" in u and "X-Gnarly=gnarly_tok_001" in u for u in signed_urls))
        self.assertEqual(wc.device_context.mssdk.ms_token, "ms_from_signer")
        wc.close()


if __name__ == "__main__":
    unittest.main()
