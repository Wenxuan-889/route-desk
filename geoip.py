"""Offline IP classification and asynchronous target-region enrichment."""

from __future__ import annotations

import ipaddress
import gzip
import os
import shutil
import socket
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

try:
    import maxminddb
except Exception:  # pragma: no cover - the app reports this as unavailable
    maxminddb = None


STATUS_LABELS = {
    "local": "本机",
    "private": "局域网",
    "reserved": "保留地址",
    "unresolved": "未解析",
    "rejected": "未解析",
    "error": "未解析",
    "pending": "解析中",
    "mixed": "多地区",
}

_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(x)
    for x in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "169.254.0.0/16",
        "fc00::/7",
        "fe80::/10",
    )
)


def resource_dir():
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent


def default_db_path():
    local = os.environ.get("LOCALAPPDATA")
    home = (Path(local) / "RouteDesk") if local else (Path.home() / ".routedesk")
    override = home / "geoip.mmdb"
    if override.exists():
        return override
    res = resource_dir() / "res"
    raw = res / "dbip-city-lite.mmdb"
    if raw.exists():
        return raw
    archive = res / "dbip-city-lite.mmdb.gz"
    if archive.exists():
        cache = home / "geoip-cache" / (
            "dbip-city-lite-%d.mmdb" % archive.stat().st_size
        )
        if cache.exists():
            return cache
        try:
            return extract_database(archive, cache)
        except Exception:
            pass
    return raw


def extract_database(archive, target):
    """Extract the bundled gzip archive atomically to a writable cache path."""
    archive, target = Path(archive), Path(target)
    if target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with gzip.open(archive, "rb") as source, open(temp, "wb") as destination:
            shutil.copyfileobj(source, destination, 1024 * 1024)
        os.replace(temp, target)
        return target
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _name(names, fallback=""):
    if not isinstance(names, dict):
        return fallback
    return names.get("zh-CN") or names.get("en") or fallback


def _addr(value):
    text = str(value or "").strip().strip("[]")
    text = text.split("%", 1)[0]
    addr = ipaddress.ip_address(text)
    mapped = getattr(addr, "ipv4_mapped", None)
    return mapped or addr


def normalize_ip(value):
    return str(_addr(value))


def classify_ip(value):
    """Return local/private/reserved/public without doing any network I/O."""
    try:
        addr = _addr(value)
    except ValueError:
        return "reserved"
    if addr.is_loopback:
        return "local"
    if addr.is_link_local or any(addr in net for net in _PRIVATE_NETWORKS):
        return "private"
    if not addr.is_global or addr.is_multicast or addr.is_unspecified:
        return "reserved"
    return "public"


class GeoLocator:
    """Reads a bundled DB-IP City Lite MMDB.  Failure is an unavailable state."""

    def __init__(self, path=None):
        self.path = Path(path) if path is not None else default_db_path()
        self.reader = None
        self._source = None
        self.available = False
        self.version = ""
        if maxminddb is None or not self.path.exists():
            return
        try:
            # maxminddb's C extension cannot open a path containing non-ASCII
            # characters.  A binary file object selects the bundled pure-Python
            # reader and avoids copying the 125MB database into an ASCII temp path.
            self._source = open(self.path, "rb")
            self.reader = maxminddb.open_database(self._source, maxminddb.MODE_AUTO)
            meta = self.reader.metadata()
            stamp = getattr(meta, "build_epoch", None)
            date = (
                datetime.fromtimestamp(int(stamp), tz=timezone.utc).strftime("%Y-%m-%d")
                if stamp
                else ""
            )
            self.version = "DB-IP City Lite" + (" " + date if date else "")
            self.available = True
        except Exception:
            self.reader = None
            if self._source is not None:
                try:
                    self._source.close()
                except Exception:
                    pass
                self._source = None
            self.available = False

    def lookup(self, value):
        if not self.available or self.reader is None:
            return None
        try:
            record = self.reader.get(normalize_ip(value))
        except Exception:
            return None
        if not record:
            return None
        country = record.get("country") or record.get("registered_country") or {}
        subdivisions = record.get("subdivisions") or []
        first_sub = subdivisions[0] if subdivisions else {}
        city = record.get("city") or {}
        code = (country.get("iso_code") or "").upper()
        country_name = _name(country.get("names"), code or "未知")
        region_name = _name(first_sub.get("names"))
        city_name = _name(city.get("names"))
        label = country_name + ("·" + region_name if region_name else "")
        return {
            "country_code": code,
            "country_name": country_name,
            "region": region_name,
            "city": city_name,
            "label": label,
        }

    def close(self):
        if self.reader is not None:
            try:
                self.reader.close()
            except Exception:
                pass
            self.reader = None
        if self._source is not None:
            try:
                self._source.close()
            except Exception:
                pass
            self._source = None
        self.available = False


def _empty_result(ips, method, locator, status, label):
    return {
        "target_ips": list(dict.fromkeys(ips)),
        "geo_country_code": "",
        "geo_region": "",
        "geo_city": "",
        "geo_method": method,
        "geo_status": status,
        "geo_region_label": label,
        "geo_db_version": locator.version if locator is not None else "",
    }


def locate_ips(ips, method="estimated", locator=None):
    """Map already resolved target IPs to an offline region summary.

    The caller owns DNS resolution.  Non-public addresses never touch the geo
    database.  A list containing public IPs in several countries is marked mixed
    instead of picking one misleading city.
    """
    clean = []
    for raw in ips or []:
        try:
            value = normalize_ip(raw)
        except ValueError:
            continue
        if value not in clean:
            clean.append(value)
    method = method if method in ("observed", "estimated", "literal") else "estimated"
    if not clean:
        return _empty_result([], method, locator, "unresolved", STATUS_LABELS["unresolved"])

    kinds = {value: classify_ip(value) for value in clean}
    nonpublic = [value for value in clean if kinds[value] != "public"]
    public = [value for value in clean if kinds[value] == "public"]
    found = []
    if public and locator is not None and locator.available:
        for value in public:
            item = locator.lookup(value)
            if item:
                found.append(item)

    if found:
        codes = {item["country_code"] for item in found if item["country_code"]}
        if len(codes) > 1:
            result = _empty_result(clean, method, locator, "mixed", STATUS_LABELS["mixed"])
            return result
        first = found[0]
        regions = {item["region"] for item in found if item.get("region")}
        if len(regions) > 1:
            label = first["country_name"]
        else:
            label = first["label"]
        return {
            "target_ips": clean,
            "geo_country_code": first["country_code"],
            "geo_region": first["region"],
            "geo_city": first["city"],
            "geo_method": method,
            "geo_status": "ok",
            "geo_region_label": label,
            "geo_db_version": locator.version,
        }

    if nonpublic:
        order = {"local": 0, "private": 1, "reserved": 2}
        status = min((kinds[v] for v in nonpublic), key=lambda k: order.get(k, 9))
        result = _empty_result(clean, status, locator, status, STATUS_LABELS[status])
        return result

    return _empty_result(clean, method, locator, "unresolved", STATUS_LABELS["unresolved"])


def resolve_host(host):
    """Return distinct literal/A/AAAA addresses using the local system resolver."""
    text = str(host or "").strip().strip("[]")
    try:
        return [normalize_ip(text)]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(text, None, 0, socket.SOCK_STREAM)
    except OSError:
        return []
    result = []
    for info in infos:
        try:
            value = normalize_ip(info[4][0])
        except (ValueError, IndexError):
            continue
        if value not in result:
            result.append(value)
    return result


class GeoEnricher:
    """Background worker that fills geo_status='pending' rows; never blocks routing."""

    def __init__(self, store, locator=None, resolver=None):
        self.store = store
        self.locator = locator if locator is not None else GeoLocator()
        self.resolver = resolver or resolve_host
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="RouteDesk-GeoEnricher", daemon=True
        )
        self._thread.start()

    def wake(self):
        self._wake.set()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(3.0)
            self._thread = None

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.process_pending()
            except Exception:
                pass
            self._wake.wait(0.4)
            self._wake.clear()

    def _enrich(self, row):
        method = row.get("geo_method") or "estimated"
        ips = list(row.get("target_ips") or [])
        if not ips:
            try:
                ips = self.resolver(row.get("target_host") or "")
            except Exception:
                ips = []
        if not ips:
            return _empty_result([], method, self.locator, "unresolved", "未解析")
        return locate_ips(ips, method=method, locator=self.locator)

    def process_pending(self, limit=50):
        rows = self.store.pending_geo(limit)
        done = 0
        for row in rows:
            fields = self._enrich(row)
            self.store.update_geo(row["event_key"], **fields)
            done += 1
        return done


def rejected_geo(locator=None):
    return _empty_result([], "none", locator, "rejected", "未解析")
