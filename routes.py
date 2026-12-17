"""Named egress routes. Never change adapter configuration or the Windows route table."""

import ctypes as ct
import ipaddress
import socket
import struct
import psutil
import re

KINDS = ["HTTP", "SOCKS5", "网卡 / VPN"]
RESERVED = ["上游", "直连", "拒绝", "未配置", "跟随默认"]


def profile(name, kind, endpoint):
    name = name.strip()
    if not name or len(name) > 32 or name in RESERVED or not name.isprintable():
        raise ValueError("名称需为 1–32 个字符，不能使用保留名称")
    if kind not in KINDS:
        raise ValueError("不支持的线路协议")
    if kind == KINDS[2]:
        if (
            not isinstance(endpoint, str)
            or not endpoint.strip()
            or not endpoint.isprintable()
        ):
            raise ValueError("请选择网卡")
        return dict(name=name, kind=kind, adapter=endpoint)
    if (
        not str(endpoint).isascii()
        or not str(endpoint).isdigit()
        or not 1 <= int(endpoint) <= 65535
    ):
        raise ValueError("端口应为 1–65535")
    return dict(name=name, kind=kind, port=int(endpoint))


def normalize(c):
    if "profiles" not in c:
        rows = [profile("本机代理", "HTTP", c["upstream"])]
        sel = rows[0]["name"]
    else:
        rows = [
            profile(
                x["name"],
                x["kind"],
                x.get("adapter") if x["kind"] == KINDS[2] else x.get("port"),
            )
            for x in c["profiles"]
        ]
        sel = c.get("active", "")
    if len(rows) > 64:
        raise ValueError("最多保存 64 条线路")
    names = [r["name"] for r in rows]
    if len(names) != len(set(x.casefold() for x in names)):
        raise ValueError("线路名称已存在")
    if any(x.get("port") == int(c["listen"]) for x in rows):
        raise ValueError("代理端口不能与本机入口相同")
    if (rows and sel not in names) or (not rows and sel):
        raise ValueError("默认线路不存在")
    return rows, sel


def selected(c, action="上游"):
    if action == "直连":
        return None
    name = c["active"] if action == "上游" else action
    for r in c["profiles"]:
        if r["name"] == name:
            return r
    raise OSError("未配置上游，请添加线路")


def display(r):
    if not r:
        return "未配置"
    return r["adapter"] if "adapter" in r else "127.0.0.1:" + str(r["port"])


def interfaces():
    return {
        k: v.isup
        for k, v in psutil.net_if_stats().items()
        if not k.lower().startswith("loopback")
    }


def index(alias):
    if not interfaces().get(alias):
        raise OSError("网卡未连接或名称已更改")
    luid = ct.c_ulonglong()
    idx = ct.c_ulong()
    api = ct.windll.iphlpapi
    if (
        api.ConvertInterfaceAliasToLuid(ct.c_wchar_p(alias), ct.byref(luid))
        or api.ConvertInterfaceLuidToIndex(ct.byref(luid), ct.byref(idx))
        or not idx.value
    ):
        raise OSError("无法定位所选网卡")
    return idx.value


def via_adapter(h, p, alias):
    idx = index(alias)
    addrs = socket.getaddrinfo(h, p, 0, socket.SOCK_STREAM)
    mine = psutil.net_if_addrs().get(alias, [])
    last = OSError("目标与所选网卡的 IP 版本不匹配")
    for family, kind, proto, _, address in addrs:
        if not any(a.family == family for a in mine):
            continue
        s = socket.socket(family, kind, proto)
        try:
            # Windows IP_UNICAST_IF is network order; IPV6_UNICAST_IF is host order.
            if family == socket.AF_INET:
                s.setsockopt(socket.IPPROTO_IP, 31, struct.pack("!I", idx))
            else:
                s.setsockopt(socket.IPPROTO_IPV6, 31, struct.pack("=I", idx))
            s.settimeout(8)
            s.connect(address)
            if s.getsockname()[0].split("%")[0] not in {
                a.address.split("%")[0] for a in mine if a.family == family
            }:
                raise OSError("连接的源地址与所选网卡不符")
            return s
        except OSError as e:
            last = e
            s.close()
    raise last


def take(s, size):
    data = bytearray()
    while len(data) < size:
        part = s.recv(size - len(data))
        if not part:
            raise OSError("SOCKS5 响应不完整")
        data.extend(part)
    return bytes(data)


def socks(s, h, p):
    s.sendall(b"\x05\x01\x00")
    if take(s, 2) != b"\x05\x00":
        raise OSError("需要支持免认证的 SOCKS5 代理")
    try:
        addr = ipaddress.ip_address(h)
        target = (b"\x01" if addr.version == 4 else b"\x04") + addr.packed
    except ValueError:
        name = h.encode("idna")
        target = b"\x03" + bytes([len(name)]) + name
    s.sendall(b"\x05\x01\x00" + target + struct.pack("!H", p))
    ver, code, res, typ = take(s, 4)
    if ver != 5 or code or res or typ not in (1, 3, 4):
        raise OSError(f"SOCKS5 请求失败，响应码 {code}")
    size = take(s, 1)[0] if typ == 3 else (4 if typ == 1 else 16)
    take(s, size + 2)


def kind(r):
    if isinstance(r, dict):
        return r["kind"]
    return "HTTP" if r else "直连"


def status(r):
    if not r:
        return "未配置"
    if "adapter" in r:
        return "网卡在线" if interfaces().get(r["adapter"]) else "网卡离线"
    try:
        with socket.create_connection(("127.0.0.1", r["port"]), timeout=0.12):
            return "端口可达"
    except OSError:
        return "端口离线"


def system_proxies(settings, listen):
    if not settings.get("ProxyEnable"):
        return []
    result = []
    for item in (settings.get("ProxyServer") or "").split(";"):
        m = re.fullmatch(
            r"(?:(?:http|https)=)?(?:http://)?(?:localhost|127\.0\.0\.1):(\d{1,5})/?",
            item.strip(),
            re.I,
        )
        if (
            m
            and int(m[1]) != listen
            and 0 < int(m[1]) <= 65535
            and int(m[1]) not in result
        ):
            result.append(int(m[1]))
    return result


def candidates(settings, listen):
    ports = system_proxies(settings, listen)
    found = {}
    for conn in psutil.net_connections("tcp4"):
        if (
            conn.status != "LISTEN"
            or conn.laddr.ip not in ["127.0.0.1", "0.0.0.0"]
            or conn.laddr.port == listen
        ):
            continue
        try:
            if conn.pid:
                exe = psutil.Process(conn.pid).name()
                if conn.laddr.port in ports or family(exe)[0] != FAMILIES[-1][0]:
                    found[conn.laddr.port] = exe
        except psutil.Error:
            pass
    for p in ports:
        found.setdefault(p, "系统代理")
    return [
        (p, found[p], p in ports)
        for p in sorted(found, key=lambda v: (v not in ports, found[v].lower(), v))
    ]


def initial(settings, listen, legacy=None):
    ports = system_proxies(settings, listen)
    if legacy is None and not ports:
        return []
    p = legacy if legacy is not None else ports[0]
    name = "本机代理"
    try:
        for n, app, sys in candidates(settings, listen):
            if n == p:
                name = app.removesuffix(".exe") or name
                break
    except (psutil.Error, OSError):
        pass
    if name in RESERVED or not name.isprintable():
        name = "本机代理"
    return [profile(name[:32], "HTTP", p)]


# Hints only. No brand-specific port assumptions, process launches or traffic probes.
FAMILIES = [
    ("Hiddify / FlClash", ("hiddify", "flclash"), "代理"),
    ("Clash / Mihomo / Clash Verge", ("clash", "mihomo", "verge"), "代理"),
    ("v2rayN / V2Ray / Xray", ("v2ray", "xray"), "代理"),
    (
        "sing-box / NekoRay / Throne",
        ("sing-box", "singbox", "nekoray", "nekobox", "throne"),
        "代理",
    ),
    ("Shadowsocks / SSR", ("shadowsocks", "ss-local", "ssr-local"), "代理"),
    ("Steam++ / Watt Toolkit", ("steam++", "watt toolkit", "watttoolkit"), "通用"),
    ("SSTap / Netch", ("sstap", "netch.exe"), "通用"),
    ("Outline / Lantern", ("outline", "lantern.exe"), "通用"),
    ("Aurora / 极光", ("aurora", "极光"), "通用"),
    ("快连 / LetsVPN", ("letsvpn", "letsvpnapp", "快连"), "通用"),
    (
        "WireGuard / Tailscale / ZeroTier",
        ("wireguard", "tailscale", "zerotier"),
        "网卡",
    ),
    (
        "OpenVPN / EasyConnect / FortiClient",
        ("openvpn", "easyconnect", "forticlient", "fortivpn"),
        "网卡",
    ),
    ("Cloudflare WARP / 1.1.1.1", ("cloudflare", "warp-svc", "warp-cli"), "网卡"),
    (
        "NordVPN / ExpressVPN / Proton VPN",
        ("nordvpn", "expressvpn", "protonvpn", "proton vpn"),
        "网卡",
    ),
    ("网易 UU", ("uu.exe", "uuaccelerator", "uubooster", "网易uu", "uuhelper"), "游戏"),
    (
        "迅游 / 雷神 / 奇游",
        ("xunyou", "leigod", "qiyou", "迅游", "雷神", "奇游"),
        "游戏",
    ),
    (
        "腾讯加速器 / 迅游国际 / ExitLag",
        ("qgametray", "txaccelerator", "exitlag", "腾讯加速器"),
        "游戏",
    ),
    (
        "Surfshark / Mullvad / Windscribe",
        ("surfshark", "mullvad", "windscribe"),
        "网卡",
    ),
    (
        "Cisco Secure Client / GlobalProtect",
        ("vpnui.exe", "vpnagent.exe", "pangpa.exe", "pangps.exe", "globalprotect"),
        "网卡",
    ),
    ("Windows 内置 VPN / 校园 VPN", (), "网卡"),
    (
        "AK / 斧牛 / 海豚",
        ("akaccelerator", "ak加速器", "funaccelerator", "斧牛", "haitun", "海豚加速"),
        "游戏",
    ),
    (
        "biubiu / 嘀嗒 / 鲜牛",
        ("biubiu", "didaaccelerator", "xianniu", "嘀嗒加速", "鲜牛"),
        "游戏",
    ),
    ("GearUP / Mudfish / NoPing", ("gearup", "mudfish", "noping"), "游戏"),
    ("其他客户端", (), "通用"),
]


def family(proc):
    for name, tags, category in FAMILIES:
        if any(
            proc.lower() == t if t.endswith(".exe") else t in proc.lower() for t in tags
        ):
            return name, category
    return FAMILIES[-1][0], "通用"


def running():
    found = {}
    for p in psutil.process_iter(["name"]):
        exe = p.info["name"] or ""
        title, kind = family(exe)
        if title != FAMILIES[-1][0]:
            found[title] = kind
    return found
