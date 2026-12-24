"""Public egress-IP probing for each configured route.

An IP echo request is made through the route itself.  The returned public IP is
located with the same offline DB-IP database as target regions.  Results are
route-level snapshots with a probe time, never a claim about every connection.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import ssl
import threading
import time
from urllib.parse import urlsplit

from geoip import GeoLocator, classify_ip

DEFAULT_PROVIDERS = (
    ("checkip.amazonaws.com", "checkip.amazonaws.com", "/"),
    ("icanhazip.com", "icanhazip.com", "/"),
    ("ifconfig.me", "ifconfig.me", "/ip"),
    ("ipinfo.io", "ipinfo.io", "/ip"),
)

KIND_MAP = {"HTTP": "http", "SOCKS5": "socks5", "网卡 / VPN": "adapter"}


def _ms():
    return int(time.time() * 1000)


def route_fingerprint(up):
    if up is None:
        return "direct"
    canonical = json.dumps(up, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:16]


def route_descriptor(up):
    if up is None:
        return {"name": "直连", "kind": "direct", "fingerprint": "direct", "up": None}
    return {
        "name": up.get("name", ""),
        "kind": KIND_MAP.get(up.get("kind"), "http"),
        "fingerprint": route_fingerprint(up),
        "up": dict(up),
    }


def extract_public_ip(text):
    if not text:
        return None
    raw = text.strip()
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                raw = str(obj.get("ip") or obj.get("origin") or "").split(",")[0].strip()
                if raw and _is_public(raw):
                    return str(ipaddress.ip_address(raw))
        except (ValueError, TypeError):
            pass
    for match in re.findall(r"[0-9A-Fa-f:.]+", text):
        candidate = match.strip(".,;:")
        try:
            address = ipaddress.ip_address(candidate)
        except ValueError:
            continue
        if classify_ip(str(address)) == "public":
            return str(address)
    return None


def _is_public(value):
    try:
        return classify_ip(value) == "public"
    except Exception:
        return False


def _decode_chunked(body):
    out = bytearray()
    rest = body
    while rest:
        line, sep, rest = rest.partition(b"\r\n")
        if not sep:
            break
        try:
            size = int(line.split(b";", 1)[0].strip(), 16)
        except ValueError:
            break
        if size == 0:
            break
        out.extend(rest[:size])
        rest = rest[size + 2 :]
    return bytes(out)


def _fetch_via_route(up, host, path, timeout):
    import router as rt

    sock = rt.open_route(host, 443, up, tunnel=True)
    try:
        sock.settimeout(timeout)
        context = ssl.create_default_context()
        with context.wrap_socket(sock, server_hostname=host) as tls:
            sock = None
            tls.settimeout(timeout)
            request = (
                f"GET {path or '/'} HTTP/1.1\r\n"
                f"Host: {host}\r\n"
                "User-Agent: RouteDesk/3.0\r\n"
                "Accept: text/plain\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            tls.sendall(request)
            data = bytearray()
            while len(data) < 16384:
                try:
                    part = tls.recv(4096)
                except (TimeoutError, OSError):
                    break
                if not part:
                    break
                data.extend(part)
                if b"\r\n\r\n" in data:
                    head, _, body = bytes(data).partition(b"\r\n\r\n")
                    if extract_public_ip(body.decode("utf-8", "replace")):
                        break
        raw = bytes(data)
        head, sep, body = raw.partition(b"\r\n\r\n")
        if not sep:
            raise OSError("公网IP回显服务响应不完整")
        lines = head.split(b"\r\n")
        try:
            status = int(lines[0].split(b" ")[1])
        except (IndexError, ValueError):
            raise OSError("公网IP回显服务响应无效")
        if status != 200:
            raise OSError("公网IP回显服务返回HTTP%s" % status)
        if b"transfer-encoding: chunked" in head.lower():
            body = _decode_chunked(body)
        return body.decode("utf-8", "replace")
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def probe_egress(
    up,
    providers=DEFAULT_PROVIDERS,
    fetcher=None,
    locator=None,
    timeout=6.0,
    now=None,
):
    """Return a success/failure dict.  The caller must not assume success."""
    owns_locator = locator is None
    loc = locator if locator is not None else GeoLocator()
    at = int(now if now is not None else _ms())
    errors = []
    for name, host, path in providers:
        try:
            if fetcher is None:
                text = _fetch_via_route(up, host, path, timeout)
            else:
                text = fetcher(host, path, timeout)
        except Exception as exc:
            errors.append("%s: %s" % (name, str(exc)[:100]))
            continue
        ip = extract_public_ip(text)
        if not ip:
            errors.append("%s: 未返回公网IP" % name)
            continue
        geo = loc.lookup(ip) if getattr(loc, "available", False) else None
        result = {
            "ok": True,
            "ip": ip,
            "provider": name,
            "probed_at": at,
            "country_code": geo["country_code"] if geo else "",
            "region": geo["region"] if geo else "",
            "city": geo["city"] if geo else "",
            "region_label": geo["label"] if geo else "未知",
            "geo_db_version": getattr(loc, "version", ""),
            "error": "",
        }
        if owns_locator:
            loc.close()
        return result
    result = {
        "ok": False,
        "ip": "",
        "provider": "",
        "probed_at": at,
        "country_code": "",
        "region": "",
        "city": "",
        "region_label": "",
        "geo_db_version": getattr(loc, "version", ""),
        "error": "；".join(errors)[:500] or "没有可用的公网IP回显服务",
    }
    if owns_locator:
        loc.close()
    return result


class EgressService:
    """Background route-exit probes with per-route interval and failure backoff."""

    def __init__(
        self,
        store,
        locator=None,
        prober=None,
        interval_min=30,
        on_change=None,
        start=True,
    ):
        self.store = store
        self._owns_locator = locator is None and prober is None
        self.locator = (
            locator
            if locator is not None
            else (GeoLocator() if prober is None else None)
        )
        self.prober = prober or (
            lambda up: probe_egress(up, locator=self.locator)
        )
        self.on_change = on_change
        self.interval_min = max(10, min(1440, int(interval_min or 30)))
        self.enabled = True
        self._routes = {}
        self._due = {}
        self._fails = {}
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        if start:
            self.start()

    @property
    def interval_ms(self):
        return int(self.interval_min) * 60_000

    def set_routes(self, profiles):
        now = _ms()
        with self._lock:
            fresh = {}
            direct = route_descriptor(None)
            fresh[direct["fingerprint"]] = direct
            for up in profiles or []:
                desc = route_descriptor(up)
                fresh[desc["fingerprint"]] = desc
            for fp in list(self._routes):
                if fp not in fresh:
                    self._routes.pop(fp, None)
                    self._due.pop(fp, None)
                    self._fails.pop(fp, None)
            for fp, desc in fresh.items():
                if fp not in self._routes:
                    self._due[fp] = now
                self._routes[fp] = desc
        self._wake.set()

    def set_interval(self, minutes):
        with self._lock:
            self.interval_min = max(10, min(1440, int(minutes)))
        self.refresh_now()

    def set_enabled(self, enabled):
        with self._lock:
            self.enabled = bool(enabled)
            if enabled:
                now = _ms()
                for fp in self._routes:
                    self._due[fp] = now
        self._wake.set()

    def refresh_now(self, fingerprint=None):
        now = _ms()
        with self._lock:
            for fp in list(self._routes):
                if fingerprint is None or fp == fingerprint:
                    self._due[fp] = now
        self._wake.set()

    def next_due_ms(self, fingerprint):
        with self._lock:
            return self._due.get(fingerprint)

    def probe(self, fingerprint):
        with self._lock:
            desc = self._routes.get(fingerprint)
        if desc is None:
            return None
        try:
            result = self.prober(desc["up"])
        except Exception as exc:
            result = {
                "ok": False,
                "ip": "",
                "provider": "",
                "probed_at": _ms(),
                "error": str(exc)[:300],
            }
        at = int(result.get("probed_at") or _ms())
        ok = bool(result.get("ok"))
        self.store.record_exit(
            fingerprint,
            desc["name"],
            desc["kind"],
            ok=ok,
            ip=result.get("ip", ""),
            country_code=result.get("country_code", ""),
            region=result.get("region", ""),
            city=result.get("city", ""),
            region_label=result.get("region_label", ""),
            provider=result.get("provider", ""),
            error=result.get("error", ""),
            probed_at=at,
        )
        with self._lock:
            fails = 0 if ok else min(3, self._fails.get(fingerprint, 0) + 1)
            self._fails[fingerprint] = fails
            if ok:
                delay = self.interval_ms
            else:
                delay = min(self.interval_ms, 5 * 60_000 * (2 ** (fails - 1)))
            self._due[fingerprint] = at + delay
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass
        return result

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="RouteDesk-EgressProbe", daemon=True
        )
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(3.0)
            self._thread = None
        if self._owns_locator and self.locator is not None:
            self.locator.close()
            self._owns_locator = False

    def _loop(self):
        while not self._stop.is_set():
            now = _ms()
            due = []
            next_at = None
            with self._lock:
                if self.enabled:
                    for fp in self._routes:
                        when = self._due.get(fp, now)
                        if when <= now:
                            due.append(fp)
                        elif next_at is None or when < next_at:
                            next_at = when
            for fp in due:
                if self._stop.is_set():
                    break
                self.probe(fp)
            if due:
                continue
            timeout = 2.0 if next_at is None else max(0.1, min(5.0, (next_at - _ms()) / 1000.0))
            self._wake.wait(timeout)
            self._wake.clear()
