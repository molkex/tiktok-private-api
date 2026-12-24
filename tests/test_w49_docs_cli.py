"""Tests for W48-D / W48-E release docs and offline `tiktokflow live-decode` CLI."""
from __future__ import annotations

import gzip
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tiktokflow import cli
from tiktokflow.core.crypto.protobuf import ProtoBuf

ROOT = Path(__file__).resolve().parents[1]


def _build_chat_push_frame(
    *,
    room_id: int = 7400000000000000001,
    user_id: int = 123456,
    unique_id: str = "tester",
    nickname: str = "Test User",
    text: str = "hello live",
    seq_id: int = 7,
    log_id: int = 99,
    compress: bool = True,
) -> bytes:
    common = ProtoBuf()
    common.put_varint(2, 1001)
    common.put_varint(3, room_id)

    user = ProtoBuf()
    user.put_varint(1, user_id)
    user.put_utf8(3, nickname)
    user.put_utf8(38, unique_id)

    chat = ProtoBuf()
    chat.put_bytes(1, common.to_buf())
    chat.put_bytes(2, user.to_buf())
    chat.put_utf8(3, text)

    msg = ProtoBuf()
    msg.put_utf8(1, "WebcastChatMessage")
    msg.put_bytes(2, chat.to_buf())
    msg.put_varint(3, 1001)

    resp = ProtoBuf()
    resp.put_bytes(1, msg.to_buf())
    resp.put_utf8(2, "cursor-1")
    resp.put_varint(9, 1)

    payload = resp.to_buf()
    headers: list[tuple[str, str]] = []
    if compress:
        payload = gzip.compress(payload)
        headers.append(("compress_type", "gzip"))

    frame = ProtoBuf()
    frame.put_varint(1, seq_id)
    frame.put_varint(2, log_id)
    for k, v in headers:
        kv = ProtoBuf()
        kv.put_utf8(1, k)
        kv.put_utf8(2, v)
        frame.put_bytes(5, kv.to_buf())
    frame.put_utf8(7, "msg")
    frame.put_bytes(8, payload)
    return frame.to_buf()


def _build_heartbeat_frame(seq_id: int = 1, log_id: int = 2) -> bytes:
    frame = ProtoBuf()
    frame.put_varint(1, seq_id)
    frame.put_varint(2, log_id)
    frame.put_utf8(7, "hb")
    frame.put_bytes(8, b"")
    return frame.to_buf()


class TestW49DocsCoverage(unittest.TestCase):
    EXPECTED_TOKENS = (
        "48.2.0",
        "16.7.16",
        "refresh_device_guard",
        "include_dsign=True",
        "/service/2/dsign/",
        "30413",
        "UploadAPI",
        "AsyncUploadAPI",
        "aid",
        "license_id",
        "build_android_lite_profile",
        "1340",
        "AsyncLiveStreamClient",
        "LiveEvent",
        "live_ws",
        "websockets",
        "PushFrame",
        "live-decode",
    )

    def test_docs_mention_new_features(self) -> None:
        for name in ("README.md", "SKILL.md", "llms.txt", "docs/ARCHITECTURE.md"):
            content = (ROOT / name).read_text(encoding="utf-8")
            for token in self.EXPECTED_TOKENS:
                with self.subTest(doc=name, token=token):
                    self.assertIn(token, content)

    def test_docs_avoid_deprecated_billing_terms(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("paid plans", readme)
        self.assertNotIn("Telegram Stars", readme)
        for name in ("SKILL.md", "llms.txt"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("Telegram Stars", text)
            self.assertNotIn("Stars or Crypto", text)


class TestLiveDecodeCLI(unittest.TestCase):
    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_live_decode_help_parses_offline(self) -> None:
        parser = cli._build_parser()
        args = parser.parse_args(["live-decode", "--hex", "--room-id", "42", "deadbeef"])
        self.assertEqual(args.command, "live-decode")
        self.assertTrue(args.is_hex)
        self.assertEqual(args.room_id, "42")
        self.assertEqual(args.source, "deadbeef")

        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as ctx:
            cli.main(["live-decode", "--help"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("PushFrame", out.getvalue())

    def test_live_decode_hex_gzipped_chat_frame(self) -> None:
        raw = _build_chat_push_frame(text="hi offline", compress=True)
        code, stdout, stderr = self._run_cli(["live-decode", "--hex", raw.hex()])
        self.assertEqual(code, 0, msg=stderr)
        data = json.loads(stdout)
        self.assertEqual(data["frame"]["seq_id"], 7)
        self.assertEqual(data["frame"]["log_id"], 99)
        self.assertEqual(data["frame"]["payload_type"], "msg")
        self.assertEqual(data["frame"]["headers"]["compress_type"], "gzip")
        self.assertEqual(data["response"]["cursor"], "cursor-1")
        self.assertTrue(data["response"]["need_ack"])
        self.assertEqual(data["response"]["message_count"], 1)
        self.assertEqual(len(data["events"]), 1)
        ev = data["events"][0]
        self.assertEqual(ev["event_type"], "chat")
        self.assertEqual(ev["unique_id"], "tester")
        self.assertEqual(ev["nickname"], "Test User")
        self.assertEqual(ev["text"], "hi offline")
        self.assertEqual(ev["room_id"], "7400000000000000001")

    def test_live_decode_binary_file_and_room_id_fallback(self) -> None:
        raw = _build_chat_push_frame(room_id=0, text="from file", compress=False)
        with tempfile.NamedTemporaryFile(suffix=".bin", delete=False) as tmp:
            tmp.write(raw)
            tmp_path = Path(tmp.name)
        try:
            code, stdout, stderr = self._run_cli(
                ["live-decode", str(tmp_path), "--room-id", "555"]
            )
        finally:
            tmp_path.unlink(missing_ok=True)
        self.assertEqual(code, 0, msg=stderr)
        data = json.loads(stdout)
        self.assertEqual(data["events"][0]["room_id"], "555")
        self.assertEqual(data["events"][0]["text"], "from file")

    def test_live_decode_stdin_binary_and_hex(self) -> None:
        raw = _build_heartbeat_frame(seq_id=3, log_id=4)
        fake_stdin = io.TextIOWrapper(io.BytesIO(raw))
        with patch("sys.stdin", fake_stdin):
            code, stdout, stderr = self._run_cli(["live-decode"])
        self.assertEqual(code, 0, msg=stderr)
        data = json.loads(stdout)
        self.assertEqual(data["frame"]["payload_type"], "hb")
        self.assertIsNone(data["response"])
        self.assertEqual(data["events"], [])

        hex_stdin = io.StringIO("0x" + raw.hex() + "\n")
        with patch("sys.stdin", hex_stdin):
            code, stdout, stderr = self._run_cli(["live-decode", "--hex", "-"])
        self.assertEqual(code, 0, msg=stderr)
        data = json.loads(stdout)
        self.assertEqual(data["frame"]["seq_id"], 3)
        self.assertEqual(data["events"], [])

    def test_live_decode_invalid_inputs_return_json_error(self) -> None:
        for argv in (
            ["live-decode", "--hex", "not-valid-hex"],
            ["live-decode", "--hex", "   "],
            ["live-decode", "/nonexistent/path/frame.bin"],
            ["live-decode", "--hex", "ff"],
        ):
            with self.subTest(argv=argv):
                code, _stdout, stderr = self._run_cli(argv)
                self.assertEqual(code, 1)
                err = json.loads(stderr)
                self.assertEqual(err["error"], "InvalidRequest")


if __name__ == "__main__":
    unittest.main()
