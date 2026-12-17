"""Human-readable views of connection events. Keep the original diagnostic text."""

FILTERS = ["全部结果", "直连成功", "代理 / 网卡成功", "规则拒绝", "连接失败"]


def category(row):
    result = row[5]
    if result == "已建立":
        return 0 if row[3] == "直连" else 1
    return 2 if result == "已拒绝" else 3


def reason(raw):
    low = raw.lower()
    if raw in ("已拒绝", "已建立"):
        return raw
    if "getaddrinfo" in low or "11001" in low or "11004" in low:
        return "域名解析失败"
    if "超时" in raw or "timed out" in low or "10060" in raw:
        return "连接超时"
    if "10061" in raw or "connection refused" in low:
        return "对端拒绝连接"
    if "10054" in raw or "connection reset" in low:
        return "连接被重置"
    if "10051" in raw or "10065" in raw:
        return "网络或主机不可达"
    if "SOCKS5" in raw:
        return "SOCKS5 握手失败"
    if "CONNECT" in raw:
        return "代理隧道建立失败"
    if "网卡" in raw:
        return "网卡连接失败"
    if "未配置上游" in raw:
        return "未配置代理"
    return raw or "未知错误"


def summary(row):
    when, app, target, route, rule, raw, ms = row
    return f"{when}   {app}  →  {target}   ·   {route}   ·   {reason(raw)}"


def details(row):
    when, app, target, route, rule, raw, ms = row
    text = (
        f"时间    {when}     ·     耗时 {ms} ms\n程序    {app}\n目标    {target}\n"
        f"线路    {route}\n规则    {rule}\n结果    {reason(raw)}"
    )
    if category(row) == 3:
        text += "\n原始错误    " + (raw or "无错误信息")
        if reason(raw) == "域名解析失败":
            text += (
                "\n\n本次未能把域名解析成 IP 地址。请核对域名和当前网络的 DNS 解析。"
            )
        elif reason(raw) == "连接超时":
            text += "\n\n连接未在限定时间内建立。可以在「线路诊断」中比较直连与代理。"
    return text


def visible(records, failures, index, query):
    pool = failures if index == 4 else records
    q = query.strip().casefold()
    return [
        r
        for r in pool
        if (not index or category(r) == index - 1)
        and (not q or q in (" ".join(map(str, r)) + " " + reason(r[5])).casefold())
    ]
