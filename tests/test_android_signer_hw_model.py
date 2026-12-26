"""X-Argus f23.1 model string: Android uses Build.MODEL, iOS its hardware id."""
from types import SimpleNamespace

from tiktokflow.transport.base import _signer_hw_model


def test_android_uses_device_type_not_soc_codename():
    dev = SimpleNamespace(
        device_type="SM-A546B",
        hardware_info=SimpleNamespace(hw_model="a54x"),
    )
    assert _signer_hw_model(dev) == "SM-A546B"


def test_ios_keeps_hardware_identifier():
    dev = SimpleNamespace(
        device_platform="iphone",
        device_type="iPhone 15 Pro",
        hardware_info=SimpleNamespace(hw_model="D111AP"),
    )
    assert _signer_hw_model(dev) == "D111AP"
