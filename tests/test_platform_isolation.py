"""AST & import tests enforcing clean isolation across ios/, android/, and web/."""
from __future__ import annotations

import ast
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "tiktokflow"


def _resolve_import_targets(py_file: Path) -> set[str]:
    """Return dotted top-level/subpackage import targets (e.g. 'tiktokflow.android') from AST."""
    rel = py_file.relative_to(ROOT)
    pkg_parts = ("tiktokflow", *rel.parts[:-1])
    if py_file.name != "__init__.py":
        # Relative import level=1 refers to the containing package (pkg_parts).
        pass

    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                targets.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                if node.module:
                    targets.add(node.module)
            else:
                up = node.level - 1
                base = pkg_parts[: len(pkg_parts) - up] if up < len(pkg_parts) else ()
                mod = f"{'.'.join(base)}.{node.module}" if (base and node.module) else (
                    node.module or ".".join(base)
                )
                targets.add(mod)
                for alias in node.names:
                    if alias.name != "*":
                        targets.add(f"{mod}.{alias.name}" if mod else alias.name)
    return targets


def _has_prefix(targets: set[str], prefix: str) -> list[str]:
    return sorted(t for t in targets if t == prefix or t.startswith(prefix + "."))


class TestPlatformIsolation(unittest.TestCase):
    def test_ios_layer_never_imports_android_or_web(self) -> None:
        ios_files = sorted((ROOT / "ios").glob("*.py"))
        self.assertTrue(ios_files)
        for path in ios_files:
            targets = _resolve_import_targets(path)
            self.assertEqual(_has_prefix(targets, "tiktokflow.android"), [], f"{path} imports android")
            self.assertEqual(_has_prefix(targets, "tiktokflow.web"), [], f"{path} imports web")

    def test_web_layer_never_imports_ios_or_android(self) -> None:
        web_files = sorted((ROOT / "web").glob("*.py"))
        self.assertTrue(web_files)
        for path in web_files:
            targets = _resolve_import_targets(path)
            self.assertEqual(_has_prefix(targets, "tiktokflow.ios"), [], f"{path} imports ios")
            self.assertEqual(_has_prefix(targets, "tiktokflow.android"), [], f"{path} imports android")

    def test_android_core_files_never_import_ios_or_web(self) -> None:
        android_core = [
            ROOT / "android" / name
            for name in (
                "device.py",
                "transport.py",
                "async_transport.py",
                "client.py",
                "async_client.py",
                "register.py",
                "fleet.py",
            )
        ]
        for path in android_core:
            self.assertTrue(path.exists(), f"Missing {path}")
            targets = _resolve_import_targets(path)
            self.assertEqual(_has_prefix(targets, "tiktokflow.ios"), [], f"{path} imports ios")
            self.assertEqual(_has_prefix(targets, "tiktokflow.web"), [], f"{path} imports web")

    def test_shared_transport_and_api_layers_are_os_agnostic(self) -> None:
        shared_files = sorted((ROOT / "transport").glob("*.py")) + sorted((ROOT / "api").glob("*.py"))
        self.assertTrue(shared_files)
        for path in shared_files:
            targets = _resolve_import_targets(path)
            self.assertEqual(_has_prefix(targets, "tiktokflow.android"), [], f"{path} imports android")
            self.assertEqual(_has_prefix(targets, "tiktokflow.ios"), [], f"{path} imports ios")

    def test_canonical_and_backward_compatible_imports(self) -> None:
        from tiktokflow.api import AsyncFeedAPI, FeedAPI, PassportAPI, UploadAPI
        from tiktokflow.android import (
            AndroidClient,
            AndroidTransport,
            Device,
            FeedAPI as LegacyFeedAPI,
            RemoteSigner as LegacyRemoteSigner,
            UploadAPI as LegacyUploadAPI,
        )
        from tiktokflow.android.transport import _merge_headers, _parse_aweme_envelope
        from tiktokflow.android.upload import _build_text, _chunking
        from tiktokflow.core.constants import API_BASE, DEVICE_REGISTER_URL, TIKTOK_AID
        from tiktokflow.core.ratelimit import RateLimiter
        from tiktokflow.ios import AsyncIOSClient, AsyncIOSTransport, IOSClient, IOSDevice, IOSTransport
        from tiktokflow.transport import AsyncMobileTransport, AsyncRemoteSigner, MobileTransport, RemoteSigner
        from tiktokflow.web import WebClient
        from tiktokflow.web.scraper import _extract_universal, _web_item_to_aweme

        self.assertIs(FeedAPI, LegacyFeedAPI)
        self.assertIs(UploadAPI, LegacyUploadAPI)
        self.assertIs(RemoteSigner, LegacyRemoteSigner)
        self.assertTrue(issubclass(IOSTransport, MobileTransport))
        self.assertTrue(issubclass(AndroidTransport, MobileTransport))
        self.assertTrue(all([
            AsyncFeedAPI, PassportAPI, AndroidClient, Device, _merge_headers,
            _parse_aweme_envelope, _build_text, _chunking, API_BASE,
            DEVICE_REGISTER_URL, TIKTOK_AID, RateLimiter, AsyncIOSClient,
            AsyncIOSTransport, IOSClient, IOSDevice, AsyncMobileTransport,
            AsyncRemoteSigner, WebClient, _extract_universal, _web_item_to_aweme,
        ]))

    def test_runtime_import_ios_loads_no_android_or_web(self) -> None:
        code = (
            "import json, sys; "
            "from tiktokflow.ios import IOSDevice, IOSTransport, IOSClient, AsyncIOSClient; "
            "mods = sorted(m for m in sys.modules if m.startswith('tiktokflow.')); "
            "print(json.dumps({"
            "'android': [m for m in mods if m.startswith('tiktokflow.android')], "
            "'web': [m for m in mods if m.startswith('tiktokflow.web')]"
            "}))"
        )
        repo_root = Path(__file__).resolve().parents[1]
        out = subprocess.check_output([sys.executable, "-c", code], cwd=str(repo_root), text=True)
        loaded = json.loads(out)
        self.assertEqual(loaded["android"], [])
        self.assertEqual(loaded["web"], [])

    def test_ios_device_auto_syncs_build_number_for_version(self) -> None:
        from tiktokflow import WebClient as LazyWebClient
        from tiktokflow.ios.device import IOSDevice
        from tiktokflow.web import WebClient

        self.assertIs(LazyWebClient, WebClient)

        dev = IOSDevice(
            region="UA",
            store_idc="alisg",
            app_version="48.0.0",
            device_type="iPhone9,4",
            os_version="15.8.8",
        )
        self.assertEqual(dev.version_code, "48.0.0")
        self.assertEqual(dev.build_number, "480032")
        self.assertEqual(dev.manifest_version_code, "480032")
        self.assertIn("TikTok 48.0.0 rv:480032", dev.user_agent)


if __name__ == "__main__":
    unittest.main()
