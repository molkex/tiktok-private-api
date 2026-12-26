"""Unit tests for W105-A registration IP/egress policy helpers (no live network)."""
from __future__ import annotations

import json
import os
import stat

import pytest

from tiktokflow.android.device import Device
from tiktokflow.core.network_policy import (
    EgressInfo,
    NoFreshProxyError,
    ProxyPool,
    align_device_to_egress,
    clear_egress_cache,
    egress_class,
    mask_ip,
    mask_proxy_url,
    probe_egress,
    proxy_fingerprint,
    validate_registration_profile,
)
from tiktokflow.ios.device import IOSDevice

PL_RESIDENTIAL = EgressInfo(
    ip="193.108.10.20", country_code="PL", region="Mazovia", city="Kotuń",
    isp="STIMO.NET SP. Z O.O.", org="STIMO.NET SP. Z O.O.", asn="AS202050 STIMO.NET",
    timezone="Europe/Warsaw", is_hosting=False, is_proxy_vpn=False, is_mobile=False, latency_ms=180,
)
PL_MOBILE = EgressInfo(
    ip="79.184.243.23", country_code="PL", region="Silesia", city="Katowice",
    isp="Orange Polska", org="Orange Polska Spolka Akcyjna", asn="AS5617 Orange Polska",
    timezone="Europe/Warsaw", is_mobile=True, latency_ms=210,
)
PL_DATACENTER = EgressInfo(
    ip="217.182.74.70", country_code="PL", region="Mazovia", city="Warsaw",
    isp="OVH SAS", org="OVH Sp. z o. o", asn="AS16276 OVH SAS",
    timezone="Europe/Warsaw", is_hosting=True, latency_ms=40,
)
GB_RESIDENTIAL = EgressInfo(
    ip="86.167.1.2", country_code="GB", region="England", city="Northampton",
    isp="BT Public Internet Service", org="British Telecommunications", asn="AS2856 British Telecommunications",
    timezone="Europe/London", latency_ms=90,
)


def _pl_ios() -> IOSDevice:
    dev = IOSDevice(region="PL", app_version="48.3.0")
    align_device_to_egress(dev, PL_RESIDENTIAL)
    return dev


class TestRedaction:
    def test_mask_proxy_url_hides_credentials(self) -> None:
        masked = mask_proxy_url("http://user_secret:pass_secret@pool.example:10000")
        assert masked == "http://***@pool.example:10000"
        assert "user_secret" not in masked and "pass_secret" not in masked

    def test_mask_proxy_url_without_auth(self) -> None:
        assert mask_proxy_url("socks5://1.2.3.4:1080") == "socks5://1.2.3.4:1080"
        assert mask_proxy_url("") == ""

    def test_mask_ip(self) -> None:
        assert mask_ip("79.184.243.23") == "79.184.x.x"
        assert mask_ip("2001:db8:abcd::1") == "2001:db8::x"
        assert mask_ip("") == ""

    def test_proxy_fingerprint_stable_and_not_reversible(self) -> None:
        url = "http://u:p@pool.example:10000"
        fp = proxy_fingerprint(url)
        assert fp == proxy_fingerprint(url)
        assert len(fp) == 12
        assert "pool.example" not in fp and "u:p" not in fp
        assert fp != proxy_fingerprint("http://u:p@pool.example:10001")


class TestEgressInfo:
    def test_classes(self) -> None:
        assert egress_class(PL_RESIDENTIAL) == "residential"
        assert egress_class(PL_MOBILE) == "mobile"
        assert egress_class(PL_DATACENTER) == "datacenter"
        assert egress_class(None) == "unknown"

    def test_datacenter_by_asn_without_hosting_flag(self) -> None:
        egress = EgressInfo(country_code="PL", asn="AS16276 OVH SAS", is_hosting=False)
        assert egress.egress_class == "datacenter"

    def test_vpn_needle(self) -> None:
        egress = EgressInfo(country_code="DE", org="NordVPN exit", isp="M247")
        assert egress.looks_vpn
        assert not PL_RESIDENTIAL.looks_vpn

    def test_ipv6_and_hash(self) -> None:
        egress = EgressInfo(ip="2001:db8::1", country_code="PL")
        assert egress.is_ipv6
        assert len(egress.ip_hash) == 12
        assert EgressInfo(country_code="PL").is_ipv6 is False

    def test_safe_dict_masks_ip(self) -> None:
        d = PL_MOBILE.safe_dict()
        assert d["ip"] == "79.184.x.x"
        assert "79.184.243.23" not in json.dumps(d)


class TestProbeEgress:
    def setup_method(self) -> None:
        clear_egress_cache()

    def test_parses_ip_api_and_caches(self) -> None:
        calls: list[str] = []

        def http_get(url: str, proxy: str | None, timeout: float) -> dict:
            calls.append(url)
            assert proxy == "http://u:p@pool.example:10000"
            return {
                "status": "success", "query": "193.108.10.20", "countryCode": "PL",
                "regionName": "Mazovia", "city": "Kotuń", "isp": "STIMO.NET", "org": "STIMO.NET",
                "as": "AS202050 STIMO.NET", "proxy": False, "hosting": False, "mobile": False,
                "timezone": "Europe/Warsaw",
            }

        egress = probe_egress("http://u:p@pool.example:10000", http_get=http_get)
        assert egress is not None
        assert egress.country == "PL" and egress.egress_class == "residential"
        assert egress.asn_number == "AS202050"
        assert egress.latency_ms is not None
        # second call served from cache, no extra HTTP call
        again = probe_egress("http://u:p@pool.example:10000", http_get=http_get)
        assert again is egress
        assert len(calls) == 1

    def test_falls_back_to_ipwho(self) -> None:
        def http_get(url: str, proxy: str | None, timeout: float) -> dict:
            if "ip-api" in url:
                raise RuntimeError("blocked")
            return {
                "success": True, "ip": "79.184.243.23", "country_code": "PL", "region": "Silesia",
                "city": "Katowice", "connection": {"isp": "Orange", "org": "Orange", "asn": 5617},
                "timezone": {"id": "Europe/Warsaw"},
            }

        egress = probe_egress(None, http_get=http_get)
        assert egress is not None
        assert egress.source == "ipwho.is"
        assert egress.asn == "AS5617"

    def test_returns_none_when_all_fail(self) -> None:
        def http_get(url: str, proxy: str | None, timeout: float) -> dict:
            raise RuntimeError("down")

        assert probe_egress(None, http_get=http_get) is None


class TestValidateRegistrationProfile:
    def test_good_pl_residential(self) -> None:
        dev = _pl_ios()
        report = validate_registration_profile(dev, egress=PL_RESIDENTIAL)
        assert report.ok, report.errors
        assert report.egress is PL_RESIDENTIAL
        assert report.region == "PL"

    def test_good_pl_android(self) -> None:
        dev = Device(region="PL", app_version="48.2.4")
        report = validate_registration_profile(dev, egress=PL_MOBILE)
        assert report.ok, report.errors
        assert "egress_not_mobile" not in report.codes()  # mobile allowed by default

    def test_datacenter_egress_is_error(self) -> None:
        report = validate_registration_profile(_pl_ios(), egress=PL_DATACENTER)
        assert not report.ok
        assert "egress_datacenter" in report.codes("error")
        # opt-in allows it (e.g. CI smoke tests, never registrations)
        allowed = validate_registration_profile(_pl_ios(), egress=PL_DATACENTER, allow_datacenter=True)
        assert allowed.ok, allowed.errors

    def test_country_mismatch(self) -> None:
        report = validate_registration_profile(_pl_ios(), egress=GB_RESIDENTIAL)
        assert "egress_country_mismatch" in report.codes("error")
        assert "timezone_vs_egress_mismatch" in report.codes("warning")

    def test_vpn_flag(self) -> None:
        vpn = EgressInfo(country_code="PL", org="NordVPN", isp="M247", is_proxy_vpn=False)
        report = validate_registration_profile(_pl_ios(), egress=vpn, allow_datacenter=True)
        assert "egress_vpn_flag" in report.codes("error")
        # M247 alone is already a datacenter ASN; allow_vpn only clears the VPN flag
        report2 = validate_registration_profile(_pl_ios(), egress=vpn, allow_datacenter=True, allow_vpn=True)
        assert "egress_vpn_flag" not in report2.codes()

    def test_proxy_vpn_flag(self) -> None:
        flagged = EgressInfo(country_code="PL", ip="1.2.3.4", is_proxy_vpn=True)
        report = validate_registration_profile(_pl_ios(), egress=flagged)
        assert {"egress_datacenter", "egress_vpn_flag"} <= set(report.codes("error"))

    def test_stale_network_fields(self) -> None:
        dev = _pl_ios()
        dev.sys_region = "US"
        dev.residence = "US"
        dev.current_region = "US"
        dev.op_region = "US"
        report = validate_registration_profile(dev, egress=PL_RESIDENTIAL)
        codes = set(report.codes("error"))
        assert {"sys_region_mismatch", "residence_mismatch", "current_region_mismatch", "op_region_mismatch"} <= codes

    def test_store_region_mismatch(self) -> None:
        dev = _pl_ios()
        dev.store_country_code = "GB"
        report = validate_registration_profile(dev, egress=PL_RESIDENTIAL)
        assert "store_region_mismatch" in report.codes("error")

    def test_mcc_and_pns_mismatch(self) -> None:
        dev = _pl_ios()
        dev.mcc_mnc = "310260"
        dev.pns_region = "6252001"
        report = validate_registration_profile(dev, egress=PL_RESIDENTIAL)
        codes = set(report.codes("error"))
        assert "mcc_region_mismatch" in codes
        assert "pns_region_mismatch" in codes

    def test_unset_network_region_warns(self) -> None:
        dev = IOSDevice(region="PL", app_version="48.3.0")
        report = validate_registration_profile(dev, egress=PL_RESIDENTIAL)
        assert report.ok
        assert "network_region_unset" in report.codes("warning")

    def test_ipv6_and_latency_warnings(self) -> None:
        egress = EgressInfo(ip="2001:db8::1", country_code="PL", latency_ms=900)
        report = validate_registration_profile(_pl_ios(), egress=egress, max_latency_ms=500)
        assert report.ok
        assert {"egress_ipv6", "egress_latency_high"} <= set(report.codes("warning"))

    def test_require_mobile(self) -> None:
        report = validate_registration_profile(_pl_ios(), egress=PL_RESIDENTIAL, require_mobile=True)
        assert "egress_not_mobile" in report.codes("error")

    def test_unverified_egress_warns(self) -> None:
        def http_get(url: str, proxy: str | None, timeout: float) -> dict:
            raise RuntimeError("down")

        report = validate_registration_profile(_pl_ios(), http_get=http_get)
        assert report.ok
        assert report.egress is None
        assert "egress_unverified" in report.codes("warning")

    def test_probes_proxy_when_no_egress(self) -> None:
        def http_get(url: str, proxy: str | None, timeout: float) -> dict:
            assert proxy == "http://u:p@pool.example:10000"
            return {"status": "success", "query": "217.182.74.70", "countryCode": "PL",
                    "isp": "OVH SAS", "org": "OVH", "as": "AS16276 OVH SAS",
                    "hosting": True, "proxy": False, "mobile": False, "timezone": "Europe/Warsaw"}

        report = validate_registration_profile(_pl_ios(), "http://u:p@pool.example:10000", http_get=http_get)
        assert "egress_datacenter" in report.codes("error")

    def test_missing_region(self) -> None:
        dev = Device(region="US", app_version="48.2.4")
        dev.region = ""
        report = validate_registration_profile(dev, egress=PL_RESIDENTIAL)
        assert "missing_region" in report.codes("error")


class TestAlignDeviceToEgress:
    def test_ios_align_sets_network_region_keeps_store(self) -> None:
        dev = IOSDevice(region="PL", store_country_code="PL", app_version="48.3.0")
        dev.sys_region = dev.residence = dev.current_region = "US"
        code = align_device_to_egress(dev, PL_RESIDENTIAL)
        assert code == "PL"
        assert (dev.residence, dev.current_region, dev.sys_region) == ("PL", "PL", "PL")
        from tiktokflow.core.region import resolve_region

        assert dev.pns_region == resolve_region("PL").pns_region
        assert dev.timezone_name == "Europe/Warsaw"
        assert dev.store_country_code == "PL"
        assert validate_registration_profile(dev, egress=PL_RESIDENTIAL).ok

    def test_ios_update_store(self) -> None:
        dev = IOSDevice(region="GB", app_version="48.3.0")
        align_device_to_egress(dev, PL_RESIDENTIAL, update_store=True)
        assert dev.store_country_code == "PL"

    def test_android_align(self) -> None:
        dev = Device(region="GB", app_version="48.2.4")
        align_device_to_egress(dev, "pl")
        assert dev.store_country_code == "GB"  # untouched without update_store=True
        assert "store_region_mismatch" in validate_registration_profile(dev, egress=PL_RESIDENTIAL).codes()
        align_device_to_egress(dev, "pl", update_store=True)
        assert dev.region == "PL"
        assert dev.store_country_code == "PL"
        assert dev.timezone_name == "Europe/Warsaw"
        assert isinstance(dev.timezone_offset, int) and dev.timezone_offset == 3600
        assert isinstance(dev.mcc_mnc, str) and dev.mcc_mnc.startswith("260")
        assert validate_registration_profile(dev, egress=PL_RESIDENTIAL).ok

    def test_android_region_without_carrier_profile_uses_region_mcc(self) -> None:
        # PL is not in CARRIER_PROFILES: must use the PL region profile, not a random foreign carrier
        for _ in range(10):
            dev = Device(region="PL", app_version="48.2.4")
            assert dev.mcc_mnc.startswith("260"), dev.mcc_mnc
            assert dev.carrier in {"Orange", "Play", "T-Mobile.pl", "Plus"}
            assert dev.timezone_name == "Europe/Warsaw"

    def test_sync_carrier_from_isp(self) -> None:
        dev = Device(region="PL", app_version="48.2.4")
        align_device_to_egress(dev, PL_MOBILE, sync_carrier=True)
        assert dev.carrier == "Orange"
        assert dev.mcc_mnc == "26003"


class TestProxyPool:
    PROXY_A = "http://userA:passA@pool.example:10000"
    PROXY_B = "http://userB:passB@pool.example:10000"
    PROXY_C = "http://userC:passC@pool.example:10000"

    def _getter(self, mapping: dict[str, dict]):
        def http_get(url: str, proxy: str | None, timeout: float) -> dict:
            return mapping[proxy]
        return http_get

    def _payload(self, ip: str, cc: str = "PL", hosting: bool = False, mobile: bool = False) -> dict:
        return {"status": "success", "query": ip, "countryCode": cc, "isp": "Orange", "org": "Orange",
                "as": "AS5617 Orange", "hosting": hosting, "proxy": False, "mobile": mobile,
                "timezone": "Europe/Warsaw"}

    def test_one_account_per_proxy_and_ledger_has_no_secrets(self, tmp_path) -> None:
        ledger = tmp_path / "ledger.json"
        mapping = {self.PROXY_A: self._payload("79.184.243.23"), self.PROXY_B: self._payload("79.184.243.24")}
        pool = ProxyPool([self.PROXY_A, self.PROXY_B], ledger_path=ledger, http_get=self._getter(mapping))
        lease = pool.lease("acc-1", country="PL")
        assert lease.proxy == self.PROXY_A
        assert lease.egress is not None and lease.egress.country == "PL"
        assert "passA" not in repr(lease)
        # second account skips the burned proxy and gets B
        lease2 = pool.lease("acc-2", country="PL")
        assert lease2.proxy == self.PROXY_B
        with pytest.raises(NoFreshProxyError):
            pool.lease("acc-3", country="PL")
        raw = ledger.read_text()
        assert "passA" not in raw and "userA" not in raw and "pool.example" not in raw
        # credential-free ledger: fingerprints + egress-ip hashes only
        data = json.loads(raw)
        entries = data["proxies"].values()
        assert {tuple(e["accounts"]) for e in entries} == {("acc-1",), ("acc-2",)}
        assert all(len(e["ip_hash"]) == 12 for e in entries)
        assert stat.S_IMODE(os.stat(ledger).st_mode) == 0o600

    def test_duplicate_egress_ip_is_skipped(self) -> None:
        # two logins exit through the same residential IP (like proxy.market 9704379/9704415)
        mapping = {self.PROXY_A: self._payload("85.221.10.20"), self.PROXY_B: self._payload("85.221.10.20")}
        pool = ProxyPool([self.PROXY_A, self.PROXY_B], http_get=self._getter(mapping))
        pool.lease("acc-1", country="PL")
        with pytest.raises(NoFreshProxyError):
            pool.lease("acc-2", country="PL")

    def test_country_and_datacenter_filter(self) -> None:
        mapping = {
            self.PROXY_A: self._payload("86.167.1.2", cc="GB"),
            self.PROXY_B: self._payload("217.182.1.1", cc="PL", hosting=True),
            self.PROXY_C: self._payload("193.108.10.20", cc="PL"),
        }
        pool = ProxyPool([self.PROXY_A, self.PROXY_B, self.PROXY_C], http_get=self._getter(mapping))
        lease = pool.lease("acc-1", country="PL")
        assert lease.proxy == self.PROXY_C
        assert lease.egress.egress_class == "residential"

    def test_cooldown(self) -> None:
        now = [1000.0]
        mapping = {self.PROXY_A: self._payload("79.184.243.23")}
        pool = ProxyPool([self.PROXY_A], max_accounts_per_proxy=2, cooldown_s=600.0,
                         clock=lambda: now[0], http_get=self._getter(mapping))
        pool.lease("acc-1")
        with pytest.raises(NoFreshProxyError):
            pool.lease("acc-2")
        now[0] += 601.0
        assert pool.lease("acc-2").proxy == self.PROXY_A

    def test_records_new_egress_ip_when_login_rotates_egress(self) -> None:
        # same login keeps working if the exit IP changed (sticky pool rotated)
        mapping = {self.PROXY_A: self._payload("79.184.243.23"), self.PROXY_B: self._payload("79.184.243.24")}
        pool = ProxyPool([self.PROXY_A, self.PROXY_B], http_get=self._getter(mapping))
        pool.lease("acc-1")
        mapping[self.PROXY_A] = self._payload("79.184.243.24")
        # A is burned for new accounts, B now exits on .24 which no other account used -> allowed
        lease = pool.lease("acc-2")
        assert lease.proxy == self.PROXY_B
        assert lease.egress.ip_hash == EgressInfo(ip="79.184.243.24").ip_hash

    def test_probe_failure_rejected_for_geo_leads(self) -> None:
        def http_get(url: str, proxy: str | None, timeout: float) -> dict:
            raise RuntimeError("down")

        pool = ProxyPool([self.PROXY_A], http_get=http_get)
        with pytest.raises(NoFreshProxyError):
            pool.lease("acc-1", country="PL")
        # without probe requirements an unverified proxy is still usable (explicit opt-out)
        pool2 = ProxyPool([self.PROXY_A], http_get=http_get)
        lease = pool2.lease("acc-1", probe=False)
        assert lease.proxy == self.PROXY_A and lease.egress is None

    def test_requires_account_key(self) -> None:
        pool = ProxyPool([self.PROXY_A], http_get=self._getter({}))
        with pytest.raises(ValueError):
            pool.lease("")
