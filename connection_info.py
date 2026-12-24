"""Human-readable views of persistent connection records."""

from __future__ import annotations

import json
from datetime import datetime

from analytics import format_bytes

FILTERS = ["全部结果", "直连成功", "代理 / 网卡成功", "规则拒绝", "连接失败"]

METHOD_LABELS = {
    "observed": "实际连接IP（实测）",
    "literal": "目标IP直接填写",
    "estimated": "本机解析估算",
    "local": "本机地址",
    "private": "局域网地址",
    "reserved": "保留地址",
    "none": "未确定",
}
STATUS_LABELS = {
    "pending": "解析中",
    "local": "本机",
    "private": "局域网",
    "reserved": "保留地址",
    "unresolved": "未解析",
    "rejected": "未解析",
    "error": "未解析",
    "mixed": "多地区",
}


def category(row):
    outcome = row.get("outcome")
    if outcome == "established":
        return 0 if row.get("route_kind") == "direct" else 1
    if outcome == "rejected":
        return 2
    return 3


def reason_from_text(raw):
    raw = "" if raw is None else str(raw)
    low = raw.lower()
    if raw in ("已拒绝", "已建立"):
        return raw
    if "getaddrinfo" in low or "11001" in low or "11004" in low:
        return "域名解析失败"
    if "超时" in raw or "timed out" in low or "10060" in low:
        return "连接超时"
    if "10061" in low or "connection refused" in low:
        return "对端拒绝连接"
    if "10054" in low or "connection reset" in low:
        return "连接被重置"
    if "10051" in low or "10065" in low:
        return "网络或主机不可达"
    if "SOCKS5" in raw:
        return "SOCKS5 握手失败"
    if "CONNECT" in raw:
        return "代理隧道建立失败"
    if "网卡" in raw:
        return "网卡连接失败"
    if "未配置上游" in raw or "未配置" in raw:
        return "未配置代理"
    return raw or "未知错误"


def reason(row):
    outcome = row.get("outcome")
    if outcome == "established":
        return "已建立"
    if outcome == "rejected":
        return "已拒绝"
    return reason_from_text(row.get("error_text") or "")


def target_host_port(row):
    return str(row.get("target_host") or ""), str(row.get("target_port") or "")


def target_text(row):
    host, port = target_host_port(row)
    if ":" in host and not host.startswith("["):
        host = "[" + host + "]"
    return host + ":" + port


def target_region_text(row):
    status = row.get("geo_status") or "pending"
    label = row.get("geo_region_label") or STATUS_LABELS.get(status, "未解析")
    if status == "ok":
        return label + ("（估算）" if row.get("geo_method") == "estimated" else "（实测）")
    if status == "mixed":
        return label + ("（估算）" if row.get("geo_method") == "estimated" else "（实测）")
    return label


def exit_region_text(row):
    route = row.get("route_name") or "未知线路"
    label = row.get("exit_region_label") or "未探测"
    status = row.get("exit_status") or "unknown"
    if status == "none":
        return route + "·无出口"
    if status == "ok" and row.get("exit_probed_at"):
        try:
            stamp = datetime.fromtimestamp(int(row["exit_probed_at"]) / 1000.0).strftime("%H:%M")
        except (TypeError, ValueError, OSError):
            stamp = ""
        return route + "·" + label + ("（" + stamp + "探测）" if stamp else "（已探测）")
    if status == "failed":
        return route + "·探测失败"
    return route + "·" + ("未探测" if label == "探测失败" else label)


def summary(row):
    try:
        when = datetime.fromtimestamp(int(row["started_at"]) / 1000.0).strftime("%H:%M:%S")
    except (KeyError, TypeError, ValueError):
        when = ""
    return "%s   %s  →  %s   ·   %s   ·   %s" % (
        when,
        source_display(row),
        target_text(row),
        row.get("route_name") or "未知线路",
        reason(row),
    )


def _source_service_items(row):
    raw = row.get("source_services") or []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = []
    if not isinstance(raw, list):
        return []
    result = []
    for item in raw:
        if isinstance(item, dict) and item.get("name"):
            result.append(
                {
                    "name": str(item["name"]),
                    "display": str(item.get("display") or item["name"]),
                }
            )
        elif isinstance(item, str) and item:
            result.append({"name": item, "display": item})
    return result


def source_display(row):
    process = row.get("source_process") or "未识别"
    if process.casefold() != "svchost.exe":
        return process
    services = _source_service_items(row)
    if not services:
        return process
    if len(services) == 1:
        return "svchost·" + services[0]["name"]
    return services[0]["name"] + " 等%d项" % len(services)


def service_attribution(row):
    process = row.get("source_process") or ""
    if process.casefold() != "svchost.exe":
        return ""
    pid = row.get("source_pid")
    pid_text = str(pid) if pid is not None else "未知"
    services = _source_service_items(row)
    if not services:
        return (
            "该连接的TCP套接字由svchost.exe（PID %s）持有；未定位到服务名"
            "（可能是升级前记录、服务已退出或权限不足）。" % pid_text
        )
    names = "；".join(
        "%s（%s）" % (item["name"], item["display"])
        if item["display"] and item["display"] != item["name"]
        else item["name"]
        for item in services
    )
    text = "该连接的TCP套接字由svchost.exe（PID %s）持有；承载的Windows服务：%s。" % (
        pid_text,
        names,
    )
    if len(services) == 1:
        text += "该PID目前只承载这1个服务。"
    else:
        text += "该PID同时承载%d个服务，仅凭这条连接无法确定是哪一个服务。" % len(
            services
        )
    return text


def details(row):
    try:
        when = datetime.fromtimestamp(int(row["started_at"]) / 1000.0).strftime("%Y-%m-%d %H:%M:%S")
    except (KeyError, TypeError, ValueError):
        when = str(row.get("started_at") or "")
    ms = row.get("connect_ms")
    pid = row.get("source_pid")
    source = "%s（PID %s）" % (
        source_display(row),
        pid if pid is not None else "未识别",
    )
    lines = [
        "时间    %s    ·    建立耗时 %s ms" % (when, ms if ms is not None else "—"),
        "来源    %s    ·    本机 %s:%s" % (
            source,
            row.get("source_ip") or "—",
            row.get("source_port") if row.get("source_port") is not None else "—",
        ),
        "目标    %s" % target_text(row),
        "目标地区    %s" % target_region_text(row),
        "解析IP    %s    ·    国家或地区：%s    ·    行政区：%s    ·    城市：%s" % (
            "、".join(row.get("target_ips") or []) or "未解析",
            row.get("geo_country_code") or "—",
            row.get("geo_region") or "—",
            row.get("geo_city") or "—",
        ),
        "地区依据    %s    ·    地区库：%s" % (
            METHOD_LABELS.get(row.get("geo_method") or "none", row.get("geo_method") or "未确定"),
            row.get("geo_db_version") or "—",
        ),
        "地区数据    IP Geolocation by DB-IP（https://db-ip.com）",
        "线路出口地区    %s" % exit_region_text(row),
        "出口明细    线路：%s（%s）    ·    IP：%s    ·    国家或地区：%s    ·    行政区：%s    ·    城市：%s" % (
            row.get("route_name") or "未知线路",
            row.get("route_kind") or "未知",
            row.get("exit_ip") or "未探测",
            row.get("exit_country_code") or "—",
            row.get("exit_region") or "—",
            row.get("exit_city") or "—",
        ),
        "探测信息    回显服务：%s    ·    时间：%s    ·    结果：%s" % (
            row.get("exit_provider") or "—",
            (
                datetime.fromtimestamp(int(row["exit_probed_at"]) / 1000.0).strftime("%Y-%m-%d %H:%M:%S")
                if row.get("exit_probed_at")
                else "—"
            ),
            row.get("exit_status") or "unknown",
        ),
        "分流    %s    ·    动作：%s    ·    线路：%s（%s）" % (
            row.get("matched_rule") or "—",
            row.get("route_action") or "—",
            row.get("route_name") or "—",
            row.get("route_kind") or "—",
        ),
        "结果    %s    ·    状态：%s" % (reason(row), row.get("state") or "—"),
        "流量    上行 %s    ·    下行 %s    ·    断开原因：%s" % (
            format_bytes(row.get("bytes_up", 0)),
            format_bytes(row.get("bytes_down", 0)),
            row.get("close_reason") or "—",
        ),
    ]
    attribution = service_attribution(row)
    if attribution:
        lines.insert(2, "服务归属    " + attribution)
    if category(row) == 3:
        raw = row.get("error_text") or "无错误信息"
        lines.append("原始错误    " + raw)
        label = reason(row)
        if label == "域名解析失败":
            lines.append("\n本次未能把域名解析成 IP 地址。请核对域名和当前网络的 DNS 解析。")
        elif label == "连接超时":
            lines.append("\n连接未在限定时间内建立。可以在「线路诊断」中比较直连与代理。")
    return "\n".join(lines)


def visible(records, failures, index, query):
    """Compatibility helper for older callers; the app now filters in SQL."""
    q = (query or "").strip().casefold()
    rows = []
    for row in records or []:
        if index and category(row) != index - 1:
            continue
        text = " ".join(str(v) for v in row.values()).casefold() + " " + reason(row).casefold()
        if not q or q in text:
            rows.append(row)
    return rows
