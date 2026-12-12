"""Unit tests for pure-HTTP iOS device_register and IOSClient.enroll()."""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from tiktokflow.api.enrollment import EnrollmentReport
from tiktokflow.ios import IOSClient, IOSDevice, register_device, register_device_async


class TestIOSDeviceRegister(unittest.TestCase):
    def _mock_resp(self, payload: dict) -> MagicMock:
        r = MagicMock()
        r.status_code = 200
        r.json.return_value = payload
        r.text = str(payload)
        r.headers = MagicMock()
        r.headers.get_list.return_value = ["ttreq=ttreq_ios_1; Path=/"]
        return r

    def test_register_device_populates_ids_and_uses_iphone_platform(self) -> None:
        import json

        signer = MagicMock()
        signer.ttencrypt.return_value = b"encrypted_blob"
        signer.sign.return_value = ({"x-argus": "argus_ios", "x-gorgon": "gorgon_ios"}, 1700000000)

        http_client = MagicMock()
        http_client.post.return_value = self._mock_resp({
            "device_id_str": "7711223344556677889",
            "install_id_str": "7711223344556677890",
            "device_token": "dtok_ios",
            "mssdk": {"dynamic_seed": "seed_ios_1", "token": "tok_ios_1"},
        })
        http_client.post.return_value.headers.get_list.return_value = [
            "ttreq=ttreq_ios_1; Path=/",
            "odin_tt=odin_ios_1; Path=/; HttpOnly",
        ]

        dev = IOSDevice(region="US", language="en")
        out = register_device(dev, signer=signer, client=http_client)

        self.assertEqual(out.device_id, "7711223344556677889")
        self.assertEqual(out.install_id, "7711223344556677890")
        self.assertEqual(out.device_token, "dtok_ios")
        self.assertEqual(out.ttreq, "ttreq_ios_1")
        self.assertEqual(out.odin_tt, "odin_ios_1")
        self.assertEqual(out.mssdk.dynamic_seed, "seed_ios_1")
        self.assertEqual(out.mssdk.token, "tok_ios_1")

        signer.ttencrypt.assert_called_once()
        raw_payload = json.loads(signer.ttencrypt.call_args.args[0].decode("utf-8"))
        self.assertEqual(raw_payload["magic_tag"], "ss_app_log")
        self.assertNotIn("_gen_ts", raw_payload)
        self.assertEqual(raw_payload["header"]["sdk_version"], 272)

        post_url = http_client.post.call_args.args[0]
        post_headers = http_client.post.call_args.kwargs["headers"]
        self.assertIn("tt_data=a", post_url)
        self.assertIn("cronet_version=", post_url)
        self.assertIn("use_store_region_cookie=1", post_url)
        self.assertEqual(post_headers["sdk-version"], "2")
        self.assertIn("carrierregion=US;", post_headers["x-tt-app-init-region"])

        self.assertEqual(signer.sign.call_args.kwargs["device_platform"], "iphone")
        self.assertEqual(signer.sign.call_args.kwargs["device_brand"], "Apple")

    def test_ios_client_enroll_mints_device_then_runs_enrollment(self) -> None:
        signer = MagicMock()
        signer.sign.return_value = ({"x-argus": "a"}, 1700000000)
        dev = IOSDevice(region="US", language="en")
        dev.device_id = ""
        dev.install_id = ""

        client = IOSClient(dev, signer=signer)
        fake_report = EnrollmentReport(device_id="7711223344556677889", seed_ok=True, token_ok=True, ri_report_ok=True)

        with patch("tiktokflow.ios.register.register_device") as reg_mock, \
                patch("tiktokflow.api.enrollment.Enrollment.run", return_value=fake_report) as run_mock:
            def _populate(d, **_kw):
                d.device_id = "7711223344556677889"
                d.install_id = "7711223344556677890"
                return d
            reg_mock.side_effect = _populate

            report = client.enroll(include_dc=False)

        self.assertTrue(report.ready)
        reg_mock.assert_called_once()
        run_mock.assert_called_once_with(include_dc=False, include_did_cert=False)
        client.close()


class TestIOSDeviceRegisterAsync(unittest.IsolatedAsyncioTestCase):
    async def test_register_device_async(self) -> None:
        signer = MagicMock()
        signer.ttencrypt = AsyncMock(return_value=b"encrypted_async")
        signer.sign = AsyncMock(return_value=({"x-argus": "argus_async"}, 1700000000))

        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "device_id_str": "7722334455667788990",
            "install_id_str": "7722334455667788991",
            "device_token": "dtok_async",
        }
        resp.headers = MagicMock()
        resp.headers.get_list.return_value = []

        http_client = MagicMock()
        http_client.post = AsyncMock(return_value=resp)

        dev = IOSDevice(region="PL", language="pl")
        out = await register_device_async(dev, signer=signer, client=http_client)
        self.assertEqual(out.device_id, "7722334455667788990")
        self.assertEqual(out.install_id, "7722334455667788991")
        self.assertEqual(out.device_token, "dtok_async")


if __name__ == "__main__":
    unittest.main()
