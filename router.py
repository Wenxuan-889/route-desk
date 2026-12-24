"""Loopback HTTP/CONNECT router. TLS is passed through unchanged."""

import ipaddress as ip
import json, os, re, socket, socketserver, ssl, threading, time, select
from urllib.parse import urlsplit
from pathlib import Path
import psutil
import routes
from uuid import uuid4
from egress import route_descriptor
from geoip import normalize_ip

MODES = ["智能分流", "科研模式", "开发模式", "全部上游", "全部直连"]
ACTIONS = ["直连", "上游", "拒绝"]
LABELS = ["域名", "软件", "IP / 网段", "端口"]
LOCAL = tuple(
    map(
        ip.ip_network,
        "127.0.0.0/8 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 ::1/128 fe80::/10 fc00::/7".split(),
    )
)
PAPERS = "nature.com sciencedirect.com springer.com ieee.org wiley.com acs.org webofscience.com clarivate.com".split()
DEV = "github.com githubassets.com githubusercontent.com npmjs.org pypi.org pythonhosted.org docker.io huggingface.co".split()


def rule(kind, value, action, enabled=True):
    return dict(kind=kind, value=value, action=action, enabled=enabled)


def defaults():
    rules = []
    for action, values in [
        (
            "上游",
            "openai.com chatgpt.com oaistatic.com oaiusercontent.com anthropic.com claude.ai google.com googleapis.com gstatic.com youtube.com github.com githubusercontent.com huggingface.co",
        ),
        (
            "直连",
            "cn baidu.com qq.com chaoxing.com bilibili.com deepseek.com aliyun.com tencent.com cnki.net",
        ),
    ]:
        rules.extend(rule("域名", v, action) for v in values.split())
    rules += [
        rule("软件", x, "直连")
        for x in ["Weixin.exe", "WeChat.exe", "QQ.exe", "BaiduNetdisk.exe"]
    ]
    return dict(
        listen=17891,
        profiles=[],
        active="",
        mode=MODES[0],
        fallback="直连",
        rules=rules,
        log=True,
    )


def save(path, data):
    path = Path(path)
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    os.replace(tmp, path)


def port(v):
    if not str(v).isascii() or not str(v).isdigit() or not 1 <= int(v) <= 65535:
        raise ValueError("端口应为 1–65535 的整数")
    return int(v)


def hostnorm(v):
    v = v.strip().rstrip(".").lower()
    try:
        return str(ip.ip_address(v))
    except ValueError:
        pass
    v = v.encode("idna").decode()
    if (
        not v
        or len(v) > 253
        or not all(
            re.fullmatch(r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?", s)
            for s in v.split(".")
        )
    ):
        raise ValueError("请输入域名，不含协议、路径和端口")
    return v


def validate(r, names=()):
    k, v, a, e = r["kind"], r["value"].strip(), r["action"], r["enabled"]
    if (
        k not in LABELS
        or a not in [*ACTIONS, *names]
        or not isinstance(e, bool)
        or not v
    ):
        raise ValueError("规则不完整")
    if k == "域名":
        wild = v.startswith("*.")
        v = ("*." if wild else "") + hostnorm(v[2:] if wild else v)
    elif k == "软件":
        if not v.lower().endswith(".exe") or re.search(r'[/\\:*?"<>|]', v):
            raise ValueError("请填写进程名，例如 Codex.exe")
    elif k == "IP / 网段":
        v = str(ip.ip_network(v, strict=False))
    else:
        pts = list(map(port, v.split("-")))
        if len(pts) > 2 or pts[0] > pts[-1]:
            raise ValueError("端口示例 443 或 8000-8080")
        v = "-".join(map(str, pts))
    return rule(k, v, a, e)


def check(c):
    profiles, active = routes.normalize(c)
    if (
        c["mode"] not in MODES
        or c["fallback"] not in ACTIONS[:2]
        or not isinstance(c["log"], bool)
    ):
        raise ValueError("配置无效")
    port(c["listen"])
    if len(c["rules"]) > 5000:
        raise ValueError("规则上限为 5000 条")
    return dict(
        listen=int(c["listen"]),
        profiles=profiles,
        active=active,
        mode=c["mode"],
        fallback=c["fallback"],
        log=c["log"],
        rules=[validate(r, [x["name"] for x in profiles]) for r in c["rules"]],
    )


def suffix(h, v):
    return h.endswith(v[1:]) if v.startswith("*.") else (h == v or h.endswith("." + v))


def match(c, h, p, app=""):
    h = hostnorm(h)
    p = port(p)
    try:
        addr = ip.ip_address(h)
        if getattr(addr, "ipv4_mapped", None):
            addr = addr.ipv4_mapped
    except ValueError:
        addr = None
    if (
        h.endswith((".localhost", ".local"))
        or (not addr and "." not in h)
        or (addr and any(addr in net for net in LOCAL))
    ):
        return "直连", "本机 / 内网保护"
    m = c["mode"]
    if m in MODES[3:]:
        return m[2:], m
    for i, r in enumerate(c["rules"], 1):
        if not r["enabled"]:
            continue
        k, v = r["kind"], r["value"]
        if k == "域名":
            hit = suffix(h, v)
        elif k == "软件":
            hit = app.casefold() == v.casefold()
        elif k == "IP / 网段":
            hit = addr and addr in ip.ip_network(v)
        else:
            a = v.split("-")
            hit = int(a[0]) <= p <= int(a[-1])
        if hit:
            return r["action"], f"#{i} {v}"
    if m == "科研模式" and any(suffix(h, x) for x in PAPERS):
        return "直连", "期刊 / 机构授权"
    if m == "开发模式" and any(suffix(h, x) for x in DEV):
        return "上游", "开发资源"
    return c["fallback"], "默认线路"


def process(peer, listen, upstream_ports=()):
    try:
        conns = psutil.net_connections("tcp4")
        owners = {
            x.pid
            for x in conns
            if x.status == "LISTEN" and x.laddr.port in upstream_ports
        }
        for x in conns:
            if (
                x.raddr
                and x.laddr == peer
                and x.raddr == ("127.0.0.1", listen)
                and x.pid
            ):
                return psutil.Process(x.pid).name(), x.pid in owners, x.pid
    except (OSError, psutil.Error):
        pass
    return "未识别", False, None


def authority(h, p):
    return f"[{h}]:{p}" if ":" in h else f"{h}:{p}"


def readhead(s):
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        part = s.recv(8192)
        if not part:
            raise EOFError("连接已关闭")
        buf.extend(part)
        if len(buf) > 65536:
            raise ValueError("请求头超限")
    head, _, body = buf.partition(b"\r\n\r\n")
    return head.decode("latin1"), body


def open_route(h, p, up, tunnel=True):
    if routes.kind(up) == routes.KINDS[2]:
        return routes.via_adapter(h, p, up["adapter"])
    remote_port = up["port"] if isinstance(up, dict) else up
    s = socket.create_connection(
        ("127.0.0.1", remote_port) if up else (h, p), timeout=12
    )
    try:
        if routes.kind(up) == "SOCKS5":
            routes.socks(s, h, p)
        elif up and tunnel:
            dest = authority(h, p)
            s.sendall(f"CONNECT {dest} HTTP/1.1\r\nHost: {dest}\r\n\r\n".encode())
            head, extra = readhead(s)
            status = head.split("\r\n")[0].split()
            if len(status) < 2 or status[1] != "200" or extra:
                raise OSError("上游 CONNECT 失败 " + str(status[1:2]))
        return s
    except Exception:
        s.close()
        raise


def parse(head):
    first, *fields = head.split("\r\n")
    method, url, version = first.split(" ")
    if not re.fullmatch("[A-Z]+", method) or version not in ["HTTP/1.1", "HTTP/1.0"]:
        raise ValueError("无效请求")
    tun = method == "CONNECT"
    u = urlsplit("//" + url if tun else url)
    if (
        (not tun and u.scheme != "http")
        or not u.hostname
        or u.username is not None
        or u.fragment
        or (tun and (u.path or u.query))
    ):
        raise ValueError("请使用 HTTP 代理协议")
    h = hostnorm(u.hostname)
    p = port(u.port if u.port is not None else (443 if tun else 80))
    headers = []
    keys = []
    for line in fields:
        name, sep, value = line.partition(":")
        if not sep or not re.fullmatch(r"[!#$%&'*+\-.^_|~a-zA-Z0-9]+", name):
            raise ValueError("请求头无效")
        key = name.lower()
        keys.append(key)
        if key not in (
            "host",
            "proxy-connection",
            "proxy-authorization",
            "connection",
            "keep-alive",
        ):
            headers.append(line)
    if keys.count("content-length") > 1 or (
        "content-length" in keys and "transfer-encoding" in keys
    ):
        raise ValueError("请求长度冲突")
    rel = (u.path or "/") + ("?" + u.query if u.query else "")
    return tun, h, p, method, version, rel, headers


def pump(a, b, on_progress=None):
    a.settimeout(90)
    b.settimeout(90)
    reads = [a, b]
    sent_ab = 0
    sent_ba = 0
    last_progress = time.monotonic()
    while reads:
        ready, _, _ = select.select(reads, [], [], 1800)
        if not ready:
            break
        for s in ready:
            o = b if s is a else a
            chunk = s.recv(65536)
            if chunk:
                o.sendall(chunk)
                if s is a:
                    sent_ab += len(chunk)
                else:
                    sent_ba += len(chunk)
                now = time.monotonic()
                if on_progress is not None and now - last_progress >= 5.0:
                    last_progress = now
                    on_progress(sent_ab, sent_ba)
            else:
                if s is b:
                    return sent_ab, sent_ba
                reads.remove(s)
                o.shutdown(socket.SHUT_WR)
    return sent_ab, sent_ba


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        server = self.server
        c = server.c
        s = self.request
        s.settimeout(12)
        with server.lock:
            server.clients.add(s)
        opened = False
        app = "未识别"
        source_pid = None
        h = ""
        p = 0
        tun = False
        planned_action = "未选定"
        why = ""
        start = time.monotonic()
        started_ms = int(time.time() * 1000)
        event_key = uuid4().hex
        history = server.history
        route_name = "未选定"
        route_kind = "unknown"
        route_fp = ""
        exit_defaults = {
            "exit_ip": "",
            "exit_country_code": "",
            "exit_region": "",
            "exit_city": "",
            "exit_region_label": "未探测",
            "exit_probed_at": None,
            "exit_status": "unknown",
            "exit_provider": "",
        }

        def report_legacy(result):
            callback = server.events
            if callback and h:
                callback(
                    (
                        time.strftime("%H:%M:%S", time.localtime(started_ms / 1000.0)),
                        app,
                        authority(h, p),
                        route_name if route_name != "未选定" else planned_action,
                        why,
                        result,
                        round(1000 * (time.monotonic() - start)),
                    )
                )

        def base_record(outcome):
            rec = {
                "started_at": started_ms,
                "source_process": app,
                "source_pid": source_pid,
                "source_ip": self.client_address[0],
                "source_port": self.client_address[1],
                "target_host": h,
                "target_port": p,
                "matched_rule": why,
                "route_action": planned_action,
                "route_name": route_name,
                "route_kind": route_kind,
                "route_fingerprint": route_fp,
                "outcome": outcome,
                "error_text": "",
                "close_reason": "",
                "bytes_up": 0,
                "bytes_down": 0,
                "target_ips": [],
                "geo_country_code": "",
                "geo_region": "",
                "geo_city": "",
                "geo_method": "none",
                "geo_status": "pending",
                "geo_region_label": "解析中",
                "geo_db_version": "",
            }
            if route_fp not in ("", "reject"):
                try:
                    snapshot = server.exits(route_fp) or {}
                except Exception:
                    snapshot = {}
                for key, default in exit_defaults.items():
                    rec[key] = snapshot.get(key, default)
                rec["exit_status"] = rec.get("exit_status") or "unknown"
                rec["exit_region_label"] = rec.get("exit_region_label") or "未探测"
            else:
                rec.update(exit_defaults)
            return rec

        def record_attempt(error):
            if not h or history is None:
                return
            outcome = "rejected" if planned_action == "拒绝" else "failed"
            rec = base_record(outcome)
            rec["ended_at"] = int(time.time() * 1000)
            rec["connect_ms"] = round(1000 * (time.monotonic() - start))
            if outcome == "rejected":
                rec.update(
                    error_text="",
                    geo_status="rejected",
                    geo_region_label="未解析",
                    geo_method="none",
                    target_ips=[],
                    exit_status="none",
                    exit_region_label="无出口",
                )
            else:
                rec.update(
                    error_text=error[:512],
                    geo_status="unresolved",
                    geo_region_label="未解析",
                )
                try:
                    rec["target_ips"] = [normalize_ip(h)]
                    rec["geo_method"] = "literal"
                except ValueError:
                    rec["geo_method"] = "none"
            history.attempt(event_key, rec)

        try:
            head, body = readhead(s)
            tun, h, p, method, version, rel, headers = parse(head)
            if p == c["listen"] and h in ("127.0.0.1", "localhost", "::1"):
                raise ValueError("代理循环")
            app, owner, source_pid = process(
                self.client_address, c["listen"], {x.get("port") for x in c["profiles"]}
            )
            planned_action, why = ("直连", "上游进程保护") if owner else match(c, h, p, app)
            if planned_action == "拒绝":
                route_name, route_kind, route_fp = "拒绝", "reject", "reject"
                record_attempt("")
                report_legacy("已拒绝")
                try:
                    s.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                except OSError:
                    pass
                return
            try:
                up = routes.selected(c, planned_action)
            except Exception:
                route_name = (
                    "未配置"
                    if planned_action == "上游"
                    else (planned_action or "未配置")
                )
                route_kind, route_fp = "unknown", ""
                raise
            descriptor = route_descriptor(up)
            route_name = descriptor["name"]
            route_kind = descriptor["kind"]
            route_fp = descriptor["fingerprint"]
            with open_route(h, p, up, tun) as dst:
                rec = base_record("established")
                rec["connect_ms"] = round(1000 * (time.monotonic() - start))
                try:
                    literal = normalize_ip(h)
                except ValueError:
                    literal = None
                if literal is not None:
                    rec.update(
                        target_ips=[literal],
                        geo_method="literal",
                        geo_status="pending",
                        geo_region_label="解析中",
                    )
                elif route_kind in ("direct", "adapter"):
                    try:
                        peer = normalize_ip(dst.getpeername()[0])
                        rec.update(
                            target_ips=[peer],
                            geo_method="observed",
                            geo_status="pending",
                            geo_region_label="解析中",
                        )
                    except Exception:
                        rec.update(
                            geo_method="estimated",
                            geo_status="pending",
                            geo_region_label="解析中",
                        )
                else:
                    rec.update(
                        geo_method="estimated",
                        geo_status="pending",
                        geo_region_label="解析中",
                    )
                if tun:
                    s.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    request_bytes = b""
                else:
                    host = authority(h, p)
                    if p == 80:
                        host = host[:-3]
                    target = (
                        "http://" + host if routes.kind(up) == "HTTP" else ""
                    ) + rel
                    request = [
                        f"{method} {target} {version}",
                        f"Host: {host}",
                        *headers,
                        "Connection: close",
                        "",
                        "",
                    ]
                    request_bytes = "\r\n".join(request).encode("latin1")
                if history is not None:
                    history.opened(event_key, rec)
                opened = True
                report_legacy("已建立")
                upload = 0
                download = 0
                close_reason = "连接结束"

                def progressed(more_up, down):
                    if history is not None:
                        history.progress(event_key, upload + more_up, down)

                try:
                    if request_bytes:
                        dst.sendall(request_bytes)
                        upload += len(request_bytes)
                    if body:
                        dst.sendall(body)
                        upload += len(body)
                    more_up, download = pump(s, dst, progressed)
                    upload += more_up
                except Exception as exc:
                    close_reason = "传输中断：" + (str(exc)[:200] or exc.__class__.__name__)
                finally:
                    if history is not None:
                        history.finished(
                            event_key,
                            bytes_up=upload,
                            bytes_down=download,
                            close_reason=close_reason,
                        )
        except Exception as ex:
            if not opened and h:
                error = "超时" if isinstance(ex, TimeoutError) else str(ex)[:512]
                record_attempt(error)
                report_legacy(error)
                try:
                    s.sendall(
                        b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
                    )
                except OSError:
                    pass
        finally:
            with server.lock:
                server.clients.discard(s)


class Router(socketserver.ThreadingTCPServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, c, events=None, history=None, exits=None):
        self.c = c
        self.events = events
        self.history = history
        self.exits = exits or (lambda fingerprint: None)
        self.lock = threading.Lock()
        self.clients = set()
        self.pool = threading.BoundedSemaphore(256)
        super().__init__(("127.0.0.1", c["listen"]), Handler)
        threading.Thread(target=self.serve_forever, args=(0.1,), daemon=True).start()

    def process_request(self, r, a):
        if not self.pool.acquire(False):
            self.shutdown_request(r)
            return
        super().process_request(r, a)

    def process_request_thread(self, r, a):
        try:
            super().process_request_thread(r, a)
        finally:
            self.pool.release()

    def stop(self):
        self.shutdown()
        self.server_close()
        with self.lock:
            clients = list(self.clients)
        for s in clients:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass
        # Handler threads finalize byte counts after their sockets close.  Give
        # them a brief chance to enqueue the final events before the store closes.
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            with self.lock:
                if not self.clients:
                    break
            time.sleep(0.02)


def probe(h, up):
    h = hostnorm(h)
    start = time.monotonic()
    try:
        with (
            open_route(h, 443, up) as s,
            ssl.create_default_context().wrap_socket(s, server_hostname=h) as tls,
        ):
            tls.sendall(
                f"HEAD / HTTP/1.1\r\nHost: {h}\r\nConnection: close\r\n\r\n".encode()
            )
            reply = tls.recv(1024).decode("latin1").split()
            if len(reply) < 2 or not reply[0].startswith("HTTP/"):
                raise OSError("未收到有效 HTTP 响应")
            return f"{round((time.monotonic() - start) * 1000)} ms  ·  HTTP {reply[1]}"
    except TimeoutError:
        return "超时"
    except Exception as e:
        return "失败 · " + str(e)[:90]
