"""IP / egress policy helpers for zero-device TikTok registrations.

The module answers three questions before a signup request is sent:

1. *What is the egress?* :func:`probe_egress` resolves the public IP, country,
   timezone, ASN/ISP and the ip-api ``hosting``/``proxy``/``mobile`` flags
   through an optional proxy (never logs credentials).
2. *Does the device profile agree with that egress?* :
   :func:`validate_registration_profile` returns a :class:`PolicyReport` with
   error/warning issues (datacenter/VPN egress, country/timezone/carrier/PNS
   drift, store vs network region mismatch, IPv6, latency).
3. *Which proxy should this account use?* :class:`ProxyPool` hands out a
   fresh proxy per account using a credential-free ledger (fingerprints and
   egress-IP hashes only), skips proxies already burned by another account or
   still in cooldown, and skips duplicate egress IPs.

See ``docs/REGISTRATION_IP_POLICY.md`` for the operational playbook.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit

from .region import resolve_region

_DEFAULT_TTL_S = 300.0
_EGRESS_CACHE: dict[str, tuple[float, "EgressInfo"]] = {}

IP_API_URL = (
    "http://ip-api.com/json/?fields=status,countryCode,regionName,city,isp,org,as,asname,"
    "proxy,hosting,mobile,query,timezone"
)
IPWHO_URL = "https://ipwho.is/"

# Known hosting / cloud / VPN ASNs and organisation needles. ip-api's own
# ``hosting``/``proxy`` flags are the primary signal; this list is a fallback
# for providers that geolocate as regular ISPs.
DATACENTER_ASNS: frozenset[str] = frozenset({
    "AS16276",  # OVH
    "AS24940",  # Hetzner
    "AS14061",  # DigitalOcean
    "AS16509",  # Amazon AWS
    "AS14618",  # Amazon AWS
    "AS15169",  # Google
    "AS396982",  # Google Cloud
    "AS8075",   # Microsoft Azure
    "AS63949",  # Akamai / Linode
    "AS20473",  # Vultr / Choopa
    "AS51167",  # Contabo
    "AS31898",  # Oracle Cloud
    "AS9009",   # M247
    "AS60068",  # Datacamp / CDN77
    "AS212238", # Datacamp
    "AS60781",  # LeaseWeb
    "AS136907", # Huawei Cloud
    "AS45102",  # Alibaba Cloud
    "AS132203", # Tencent Cloud
})
DATACENTER_ORG_NEEDLES: tuple[str, ...] = (
    "ovh", "hetzner", "digitalocean", "amazon", "aws", "google cloud", "microsoft",
    "azure", "linode", "vultr", "choopa", "contabo", "oracle cloud", "m247",
    "datacamp", "leaseweb", "selectel", "timeweb", "yandex cloud", "cloudflare",
)
# Free proxy / VPN exit needles (consumer VPN providers are rarely hosting).
VPN_ORG_NEEDLES: tuple[str, ...] = (
    "vpn", "nordvpn", "expressvpn", "surfshark", "cyberghost", "private internet access",
    "protonvpn", "mullvad", "ipvanish", "purevpn", "hidemyass",
)


def mask_ip(ip: str) -> str:
    """Mask the host part of an IPv4/IPv6 address for logs."""
    ip = (ip or "").strip()
    if not ip:
        return ""
    if ":" in ip:
        head = ip.split(":")[:2]
        return ":".join(head) + "::x"
    parts = ip.split(".")
    if len(parts) == 4:
        return f"{parts[0]}.{parts[1]}.x.x"
    return "x"


def mask_proxy_url(url: str) -> str:
    """Return ``scheme://***@host:port`` without credentials (safe for logs)."""
    raw = (url or "").strip()
    if not raw or "://" not in raw:
        return "***" if raw else ""
    parts = urlsplit(raw)
    host = parts.hostname or ""
    port = f":{parts.port}" if parts.port else ""
    auth = "***@" if parts.username or parts.password else ""
    return f"{parts.scheme}://{auth}{host}{port}"


def proxy_fingerprint(url: str) -> str:
    """Stable non-reversible identifier for a proxy URL (includes username, never raw)."""
    return hashlib.sha256((url or "").strip().encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class EgressInfo:
    """Egress IP geolocation / reputation snapshot."""

    ip: str = ""
    country_code: str = ""
    region: str = ""
    city: str = ""
    isp: str = ""
    org: str = ""
    asn: str = ""
    timezone: str = ""
    is_hosting: bool = False
    is_proxy_vpn: bool = False
    is_mobile: bool = False
    latency_ms: int | None = None
    source: str = ""

    @property
    def country(self) -> str:
        return (self.country_code or "").upper()

    @property
    def masked_ip(self) -> str:
        return mask_ip(self.ip)

    @property
    def ip_hash(self) -> str:
        return hashlib.sha256((self.ip or "").encode("utf-8")).hexdigest()[:12] if self.ip else ""

    @property
    def asn_number(self) -> str:
        """Return the ``ASxxxx`` token from an ip-api ``as`` field (or empty)."""
        tok = (self.asn or "").strip().split(" ", 1)[0].upper()
        return tok if tok.startswith("AS") and tok[2:].isdigit() else ""

    @property
    def is_ipv6(self) -> bool:
        return ":" in (self.ip or "")

    @property
    def egress_class(self) -> str:
        """One of ``datacenter``, ``mobile``, ``residential``."""
        blob = " ".join((self.org, self.isp, self.asn)).lower()
        if self.is_hosting or self.is_proxy_vpn:
            return "datacenter"
        if self.asn_number in DATACENTER_ASNS or any(n in blob for n in DATACENTER_ORG_NEEDLES):
            return "datacenter"
        if self.is_mobile:
            return "mobile"
        return "residential"

    @property
    def looks_vpn(self) -> bool:
        blob = " ".join((self.org, self.isp, self.asn)).lower()
        return bool(self.is_proxy_vpn or any(n in blob for n in VPN_ORG_NEEDLES))

    def safe_dict(self) -> dict[str, Any]:
        """Redacted dict for logs/reports (masked IP, no proxy URL)."""
        return {
            "ip": self.masked_ip,
            "ip_hash": self.ip_hash,
            "country": self.country,
            "region": self.region,
            "city": self.city,
            "isp": self.isp,
            "org": self.org,
            "asn": self.asn,
            "asn_number": self.asn_number,
            "timezone": self.timezone,
            "egress_class": self.egress_class,
            "is_hosting": self.is_hosting,
            "is_proxy_vpn": self.is_proxy_vpn,
            "is_mobile": self.is_mobile,
            "is_ipv6": self.is_ipv6,
            "latency_ms": self.latency_ms,
            "source": self.source,
        }


def clear_egress_cache() -> None:
    """Clear the cached :func:`probe_egress` results."""
    _EGRESS_CACHE.clear()


def _parse_ip_api(data: dict[str, Any], latency_ms: int | None = None) -> EgressInfo | None:
    if data.get("status") != "success" or not data.get("countryCode"):
        return None
    return EgressInfo(
        ip=str(data.get("query") or ""),
        country_code=str(data.get("countryCode") or "").upper(),
        region=str(data.get("regionName") or ""),
        city=str(data.get("city") or ""),
        isp=str(data.get("isp") or ""),
        org=str(data.get("org") or ""),
        asn=str(data.get("as") or ""),
        timezone=str(data.get("timezone") or ""),
        is_hosting=bool(data.get("hosting")),
        is_proxy_vpn=bool(data.get("proxy")),
        is_mobile=bool(data.get("mobile")),
        latency_ms=latency_ms,
        source="ip-api",
    )


def _parse_ipwho(data: dict[str, Any], latency_ms: int | None = None) -> EgressInfo | None:
    if data.get("success") is not True or not data.get("country_code"):
        return None
    conn = data.get("connection") or {}
    tz = data.get("timezone") or {}
    asn_num = conn.get("asn") if isinstance(conn, dict) else ""
    return EgressInfo(
        ip=str(data.get("ip") or ""),
        country_code=str(data.get("country_code") or "").upper(),
        region=str(data.get("region") or ""),
        city=str(data.get("city") or ""),
        isp=str(conn.get("isp") or "") if isinstance(conn, dict) else "",
        org=str(conn.get("org") or "") if isinstance(conn, dict) else "",
        asn=f"AS{asn_num}" if asn_num else "",
        timezone=str(tz.get("id") or "") if isinstance(tz, dict) else str(tz or ""),
        latency_ms=latency_ms,
        source="ipwho.is",
    )


def _default_http_get(url: str, proxy: str | None, timeout: float) -> dict[str, Any]:
    import httpx

    with httpx.Client(proxy=proxy or None, timeout=timeout, follow_redirects=True) as client:
        resp = client.get(url)
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}


def probe_egress(
    proxy: str | None = None,
    *,
    timeout: float = 5.0,
    use_cache: bool = True,
    ttl_s: float = _DEFAULT_TTL_S,
    http_get: Callable[[str, str | None, float], dict[str, Any]] | None = None,
    now: Callable[[], float] = time.monotonic,
) -> EgressInfo | None:
    """Resolve egress geo/reputation through *proxy* (or direct when ``None``).

    Returns ``None`` when both ip-api.com and ipwho.is fail. Results are cached
    per proxy fingerprint for ``ttl_s`` seconds.
    """
    key = proxy_fingerprint(proxy) if proxy else "direct"
    ts = now()
    if use_cache and key in _EGRESS_CACHE:
        cached_ts, cached = _EGRESS_CACHE[key]
        if ts - cached_ts < ttl_s:
            return cached

    getter = http_get or _default_http_get
    for url, parser in ((IP_API_URL, _parse_ip_api), (IPWHO_URL, _parse_ipwho)):
        started = time.monotonic()
        try:
            data = getter(url, proxy, timeout)
        except Exception:
            continue
        latency = int((time.monotonic() - started) * 1000)
        info = parser(data, latency)
        if info is not None and info.country_code:
            if use_cache:
                _EGRESS_CACHE[key] = (ts, info)
            return info
    return None


def egress_class(egress: EgressInfo | None) -> str:
    """Return ``datacenter`` / ``mobile`` / ``residential`` / ``unknown``."""
    return egress.egress_class if egress is not None else "unknown"


@dataclass(frozen=True)
class PolicyIssue:
    """Single pre-flight finding (``severity`` is ``error`` or ``warning``/``info``)."""

    severity: str
    code: str
    message: str


@dataclass
class PolicyReport:
    """Result of :func:`validate_registration_profile`."""

    issues: list[PolicyIssue] = field(default_factory=list)
    egress: EgressInfo | None = None
    region: str = ""

    @property
    def errors(self) -> list[PolicyIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[PolicyIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def ok(self) -> bool:
        return not self.errors

    def codes(self, severity: str | None = None) -> list[str]:
        return [i.code for i in self.issues if severity is None or i.severity == severity]

    def safe_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "region": self.region,
            "egress": self.egress.safe_dict() if self.egress is not None else None,
            "errors": [{"code": i.code, "message": i.message} for i in self.errors],
            "warnings": [{"code": i.code, "message": i.message} for i in self.warnings],
        }


def _device_attr(device: Any, name: str, default: Any = "") -> Any:
    return getattr(device, name, default)


def validate_registration_profile(
    device: Any,
    proxy: str | None = None,
    *,
    egress: EgressInfo | None = None,
    expected_country: str | None = None,
    allow_datacenter: bool = False,
    allow_vpn: bool = False,
    allow_ipv6: bool = False,
    require_mobile: bool = False,
    max_latency_ms: int | None = None,
    probe_timeout: float = 5.0,
    http_get: Callable[[str, str | None, float], dict[str, Any]] | None = None,
) -> PolicyReport:
    """Validate that a registration device profile matches its egress IP and itself.

    Pass ``egress=`` to skip the live probe (offline/unit tests); otherwise the
    proxy (or direct connection) is probed once via :func:`probe_egress`.
    """
    issues: list[PolicyIssue] = []

    def add(sev: str, code: str, msg: str) -> None:
        issues.append(PolicyIssue(sev, code, msg))

    region = ((expected_country or _device_attr(device, "region") or "") or "").strip().upper()
    store = str(_device_attr(device, "store_country_code") or "").strip().upper()
    if not region:
        add("error", "missing_region", "device.region is empty; set it to the proxy egress country before signup")

    probe = egress if egress is not None else probe_egress(proxy, timeout=probe_timeout, http_get=http_get)
    if probe is None:
        add("warning", "egress_unverified", "could not resolve egress IP geo through the proxy; geo consistency not verified")
    else:
        ec = probe.country
        if region and ec and ec != region:
            add("error", "egress_country_mismatch", f"egress IP country is {ec} but device.region is {region}")
        cls = probe.egress_class
        if cls == "datacenter" and not allow_datacenter:
            add("error", "egress_datacenter",
                f"egress {probe.masked_ip} looks like datacenter/hosting ({probe.asn or probe.org or probe.isp}); "
                "use residential/mobile for registrations")
        if probe.looks_vpn and not allow_vpn:
            add("error", "egress_vpn_flag", f"egress {probe.masked_ip} is flagged as proxy/VPN ({probe.asn or probe.org})")
        if require_mobile and cls != "mobile":
            add("error", "egress_not_mobile", f"egress {probe.masked_ip} is classified as {cls}, expected mobile")
        if probe.is_ipv6 and not allow_ipv6:
            add("warning", "egress_ipv6", "egress is IPv6; mobile carrier IPv4 is the safer default")
        if max_latency_ms and probe.latency_ms and probe.latency_ms > max_latency_ms:
            add("warning", "egress_latency_high", f"egress latency {probe.latency_ms} ms exceeds {max_latency_ms} ms")

        dev_tz = str(_device_attr(device, "timezone_name") or "").strip()
        if probe.timezone and dev_tz and probe.timezone != dev_tz:
            add("warning", "timezone_vs_egress_mismatch",
                f"device timezone {dev_tz} differs from egress timezone {probe.timezone}")

    if store and region and store != region:
        add("error", "store_region_mismatch",
            f"store_country_code={store} differs from device.region={region}; a store/account created for "
            "another country should not be registered on this egress")

    # Network-session geo fields must follow the egress country, not a stale store.
    if hasattr(device, "residence") and region and not str(_device_attr(device, "residence") or "").strip():
        add("warning", "network_region_unset",
            "iOS device has no residence/current_region/sys_region; call align_device_to_egress(device, egress)")
    for attr in ("sys_region", "residence", "current_region", "op_region"):
        val = str(_device_attr(device, attr) or "").strip().upper()
        if val and region and val != region:
            add("error", f"{attr}_mismatch", f"device.{attr}={val} does not match device.region={region}")

    if region:
        prof = resolve_region(region)
        pns = str(_device_attr(device, "pns_region") or "").strip()
        if pns and prof.pns_region and pns != prof.pns_region:
            add("error", "pns_region_mismatch", f"device.pns_region={pns} does not match {prof.pns_region} for {region}")

        mcc_mnc = str(_device_attr(device, "mcc_mnc") or "").strip()
        if mcc_mnc and prof.mcc_mnc and mcc_mnc[:3] != prof.mcc_mnc[:3]:
            add("error", "mcc_region_mismatch",
                f"device.mcc_mnc={mcc_mnc} (MCC {mcc_mnc[:3]}) belongs to another country than {region} "
                f"(expected MCC {prof.mcc_mnc[:3]})")

        carrier_region = str(_device_attr(device, "carrier_region") or "").strip().upper()
        if carrier_region and carrier_region != region:
            add("warning", "carrier_region_mismatch",
                f"device.carrier_region={carrier_region} differs from egress region {region}")

        lang = str(_device_attr(device, "language") or "").strip().lower()
        if lang and prof.language and lang != prof.language.lower() and region != "US":
            add("info", "language_differs_from_region_default",
                f"device.language={lang} differs from region default {prof.language!r} (allowed, not an error)")

    # Android 48.x register-wire compatibility: non-empty rom_version or a
    # non-maliva store-idc cookie makes /device_register answer empty {}.
    # register_device() normalizes both on the request and restores after.
    from .registration_profile import register_wire_issues

    for issue in register_wire_issues(device):
        add("info" if issue.severity == "warning" else issue.severity, issue.code, issue.message)

    return PolicyReport(issues=issues, egress=probe, region=region)


def align_device_to_egress(
    device: Any,
    egress_or_country: EgressInfo | str,
    *,
    update_store: bool = False,
    sync_carrier: bool = False,
) -> str:
    """Align device geo fields with the egress country; returns the ISO code.

    Uses ``IOSDevice.set_network_region`` when available (residence /
    current_region / sys_region / pns_region). ``store_country_code`` is only
    overwritten with ``update_store=True`` — changing the store country of an
    existing account is a different operation from changing network egress.
    """
    if isinstance(egress_or_country, EgressInfo):
        code = egress_or_country.country
        egress = egress_or_country
    else:
        code = (egress_or_country or "").strip().upper()
        egress = None
    if not code:
        return ""
    prof = resolve_region(code)
    if update_store and hasattr(device, "store_country_code"):
        device.store_country_code = code
    if hasattr(device, "set_network_region"):
        device.set_network_region(code)
    elif hasattr(device, "region"):
        device.region = code
    if hasattr(device, "timezone_name"):
        device.timezone_name = prof.tz_name
    if hasattr(device, "timezone_offset"):
        cur = getattr(device, "timezone_offset", None)
        device.timezone_offset = int(prof.tz_offset) if isinstance(cur, int) else prof.tz_offset
    if hasattr(device, "carrier") or hasattr(device, "mcc_mnc"):
        carrier, mcc_mnc = prof.carrier, prof.mcc_mnc
        if sync_carrier and egress is not None:
            from .geo import match_carrier_from_isp

            carrier, mcc_mnc = match_carrier_from_isp(code, f"{egress.isp} {egress.org} {egress.asn}", prof)
        if hasattr(device, "carrier"):
            device.carrier = carrier
        if hasattr(device, "mcc_mnc"):
            device.mcc_mnc = mcc_mnc
    if hasattr(device, "carrier_region"):
        device.carrier_region = prof.code
    if hasattr(device, "locale") and prof.locale:
        device.locale = prof.locale
    if hasattr(device, "language") and prof.language and not getattr(device, "language", ""):
        device.language = prof.language
    return code


class NoFreshProxyError(RuntimeError):
    """Raised by :meth:`ProxyPool.lease` when no unused proxy is available."""


@dataclass
class ProxyLease:
    """One proxy assigned to one registration attempt."""

    account_key: str
    proxy: str = field(repr=False)
    fingerprint: str
    egress: EgressInfo | None = None

    def safe_dict(self) -> dict[str, Any]:
        return {
            "account_key": self.account_key,
            "proxy": mask_proxy_url(self.proxy),
            "proxy_fingerprint": self.fingerprint,
            "egress": self.egress.safe_dict() if self.egress is not None else None,
        }


class ProxyPool:
    """Per-account proxy allocator with a credential-free freshness ledger.

    The ledger stores only proxy fingerprints (sha256 prefix), egress-IP hashes
    (``EgressInfo.ip_hash``), account keys and timestamps — never proxy URLs.
    A proxy is refused when:

    * another account already used its fingerprint (``max_accounts_per_proxy``),
    * it was used less than ``cooldown_s`` ago by a different account,
    * its live egress IP hash is already recorded for another account
      (catches pool gateways that expose the same exit IP under two logins),
    * its egress country does not match ``country=`` or it is datacenter/VPN.
    """

    def __init__(
        self,
        proxies: Iterable[str],
        *,
        max_accounts_per_proxy: int = 1,
        cooldown_s: float = 0.0,
        ledger_path: str | os.PathLike[str] | None = None,
        clock: Callable[[], float] = time.time,
        http_get: Callable[[str, str | None, float], dict[str, Any]] | None = None,
    ) -> None:
        self.proxies: list[str] = [p.strip() for p in proxies if p and p.strip()]
        if max_accounts_per_proxy < 1:
            raise ValueError("max_accounts_per_proxy must be >= 1")
        self.max_accounts_per_proxy = int(max_accounts_per_proxy)
        self.cooldown_s = float(cooldown_s)
        self.ledger_path = Path(ledger_path) if ledger_path else None
        self._clock = clock
        self._http_get = http_get
        self._ledger: dict[str, Any] = self._load_ledger()

    # -- ledger ---------------------------------------------------------
    def _load_ledger(self) -> dict[str, Any]:
        if self.ledger_path is None or not self.ledger_path.exists():
            return {"proxies": {}}
        try:
            data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"proxies": {}}
        if not isinstance(data, dict) or not isinstance(data.get("proxies"), dict):
            return {"proxies": {}}
        return data

    def _save_ledger(self) -> None:
        if self.ledger_path is None:
            return
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.ledger_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(self._ledger, fh, ensure_ascii=False, indent=1)

    def _entries(self) -> dict[str, dict[str, Any]]:
        return self._ledger.setdefault("proxies", {})

    def _ip_owner_conflict(self, ip_hash: str, account_key: str) -> bool:
        """True when this egress IP already carries ``max_accounts_per_proxy`` other accounts."""
        if not ip_hash:
            return False
        others: set[str] = set()
        for entry in self._entries().values():
            if entry.get("ip_hash") != ip_hash:
                continue
            others.update(a for a in entry.get("accounts", []) if a != account_key)
        return len(others) >= self.max_accounts_per_proxy

    def _eligible(self, fp: str, account_key: str, now: float) -> bool:
        entry = self._entries().get(fp)
        if not entry:
            return True
        others = {a for a in entry.get("accounts", []) if a != account_key}
        if not others:
            return True
        if len(others) >= self.max_accounts_per_proxy:
            return False
        last = float(entry.get("last_used_at") or 0.0)
        return now - last >= self.cooldown_s

    def lease(
        self,
        account_key: str,
        *,
        country: str | None = None,
        probe: bool = True,
        allow_datacenter: bool = False,
        allow_vpn: bool = False,
        require_mobile: bool = False,
        probe_timeout: float = 5.0,
        record: bool = True,
    ) -> ProxyLease:
        """Return a fresh proxy for *account_key* or raise :class:`NoFreshProxyError`."""
        if not account_key:
            raise ValueError("account_key is required")
        want = (country or "").strip().upper()
        now = self._clock()
        rejected: list[str] = []
        for url in self.proxies:
            fp = proxy_fingerprint(url)
            if not self._eligible(fp, account_key, now):
                rejected.append(f"{fp}:used")
                continue
            egress = None
            if probe:
                egress = probe_egress(url, timeout=probe_timeout, use_cache=False, http_get=self._http_get)
                if egress is None:
                    if want or require_mobile or not allow_datacenter or not allow_vpn:
                        rejected.append(f"{fp}:probe_failed")
                        continue
                else:
                    if want and egress.country != want:
                        rejected.append(f"{fp}:country={egress.country}")
                        continue
                    if egress.egress_class == "datacenter" and not allow_datacenter:
                        rejected.append(f"{fp}:datacenter")
                        continue
                    if egress.looks_vpn and not allow_vpn:
                        rejected.append(f"{fp}:vpn")
                        continue
                    if require_mobile and egress.egress_class != "mobile":
                        rejected.append(f"{fp}:not_mobile")
                        continue
                    if self._ip_owner_conflict(egress.ip_hash, account_key):
                        rejected.append(f"{fp}:ip_reused")
                        continue
            lease_obj = ProxyLease(account_key=account_key, proxy=url, fingerprint=fp, egress=egress)
            if record:
                entry = self._entries().setdefault(fp, {"accounts": [], "last_used_at": 0.0})
                if account_key not in entry["accounts"]:
                    entry["accounts"].append(account_key)
                entry["last_used_at"] = now
                entry["country"] = egress.country if egress is not None else want
                entry["egress_class"] = egress.egress_class if egress is not None else ""
                if egress is not None and egress.ip_hash:
                    entry["ip_hash"] = egress.ip_hash
                self._save_ledger()
            return lease_obj
        raise NoFreshProxyError(
            f"no fresh proxy for account {account_key!r} (country={want or '*'}, "
            f"max_accounts={self.max_accounts_per_proxy}, cooldown_s={self.cooldown_s}); rejected={rejected}"
        )


__all__ = [
    "DATACENTER_ASNS",
    "DATACENTER_ORG_NEEDLES",
    "EgressInfo",
    "NoFreshProxyError",
    "PolicyIssue",
    "PolicyReport",
    "ProxyLease",
    "ProxyPool",
    "align_device_to_egress",
    "clear_egress_cache",
    "egress_class",
    "mask_ip",
    "mask_proxy_url",
    "probe_egress",
    "proxy_fingerprint",
    "validate_registration_profile",
]
