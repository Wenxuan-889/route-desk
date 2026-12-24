"""Pure chart aggregation helpers.  Queries live in history.HistoryStore."""

from __future__ import annotations

from datetime import datetime, timedelta

BUCKETS = (300, 900, 3600, 21600, 86400, 604800)
MAX_BARS = 90


def category_index(outcome, route_kind):
    if outcome == "established":
        return 0 if route_kind == "direct" else 1
    if outcome == "rejected":
        return 2
    return 3


def choose_bucket(from_ms, to_ms):
    duration = max(1, int(to_ms) - int(from_ms))
    for seconds in BUCKETS:
        if duration <= seconds * 1000 * MAX_BARS:
            return seconds
    return BUCKETS[-1]


def bucket_start_ms(ts_ms, bucket_seconds):
    dt = datetime.fromtimestamp(int(ts_ms) / 1000.0)
    if bucket_seconds >= 86400:
        base = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        if bucket_seconds == 604800:
            base = base - timedelta(days=base.weekday())
        return int(base.timestamp() * 1000)
    midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    in_day = dt.hour * 3600 + dt.minute * 60 + dt.second
    base = midnight + timedelta(seconds=(in_day // int(bucket_seconds)) * int(bucket_seconds))
    return int(base.timestamp() * 1000)


def build_trend(rows, from_ms, to_ms, bucket_seconds):
    if to_ms <= from_ms:
        return []
    first = bucket_start_ms(from_ms, bucket_seconds)
    points, index = [], {}
    cursor = first
    guard = 0
    while cursor < to_ms and guard < 5000:
        index[cursor] = len(points)
        points.append(
            {
                "start": cursor,
                "counts": [0, 0, 0, 0],
                "bytes_up": 0,
                "bytes_down": 0,
            }
        )
        cursor = bucket_start_ms(cursor + bucket_seconds * 1000 + 1, bucket_seconds)
        guard += 1
    for row in rows or []:
        key = bucket_start_ms(row["started_at"], bucket_seconds)
        point = points[index[key]] if key in index else None
        if point is None:
            continue
        point["counts"][category_index(row.get("outcome"), row.get("route_kind"))] += 1
        point["bytes_up"] += int(row.get("bytes_up") or 0)
        point["bytes_down"] += int(row.get("bytes_down") or 0)
    for point in points:
        point["total"] = sum(point["counts"])
    return points


def _weight(group, metric):
    if metric == "bytes":
        if group.get("outcome") != "established":
            return 0
        return int(group.get("bytes_up") or 0) + int(group.get("bytes_down") or 0)
    return int(group.get("count") or 0)


def _node_list(totals, top, kind):
    ordered = sorted(totals.items(), key=lambda item: (-item[1], str(item[0])))
    kept = ordered[: max(0, int(top))]
    rest = ordered[max(0, int(top)) :]
    nodes = []
    for raw, value in kept:
        if kind == "app":
            nodes.append(
                {"key": raw, "label": raw, "value": value, "is_other": False}
            )
        elif kind == "exit":
            route, exit_region = raw
            key = route + "\u001f" + exit_region
            label = route + " · " + exit_region
            nodes.append(
                {
                    "key": key,
                    "label": label,
                    "value": value,
                    "is_other": False,
                    "route": route,
                    "exit_region": exit_region,
                }
            )
        else:
            nodes.append(
                {
                    "key": raw,
                    "label": raw,
                    "value": value,
                    "is_other": False,
                    "region": raw,
                }
            )
    if rest:
        nodes.append(
            {
                "key": None,
                "label": "其他",
                "value": sum(value for _, value in rest),
                "is_other": True,
            }
        )
    return nodes, {raw for raw, _ in kept}


def flow_summary(groups, metric="count", top=6):
    """Collapse grouped rows into three columns: app -> route/exit -> target."""
    metric = "bytes" if metric == "bytes" else "count"
    apps, exits, targets = {}, {}, {}
    entries = []
    for group in groups or []:
        weight = _weight(group, metric)
        if weight <= 0:
            continue
        app = group.get("source_process") or "未识别"
        route = group.get("route_name") or "未知线路"
        exit_region = group.get("exit_region_label") or "未探测"
        target = group.get("geo_region_label") or "未解析"
        apps[app] = apps.get(app, 0) + weight
        exits[(route, exit_region)] = exits.get((route, exit_region), 0) + weight
        targets[target] = targets.get(target, 0) + weight
        entries.append((app, (route, exit_region), target, weight))
    app_nodes, keep_apps = _node_list(apps, top, "app")
    exit_nodes, keep_exits = _node_list(exits, top, "exit")
    target_nodes, keep_targets = _node_list(targets, top, "target")
    links = {}
    for app, exit_raw, target, weight in entries:
        app_key = app if app in keep_apps else None
        exit_key = (
            exit_raw[0] + "\u001f" + exit_raw[1] if exit_raw in keep_exits else None
        )
        target_key = target if target in keep_targets else None
        key = (app_key, exit_key, target_key)
        links[key] = links.get(key, 0) + weight
    link_list = [
        {"source": key[0], "middle": key[1], "target": key[2], "value": value}
        for key, value in links.items()
    ]
    return {
        "nodes": [app_nodes, exit_nodes, target_nodes],
        "links": link_list,
        "total": sum(apps.values()),
        "metric": metric,
    }


def rank_regions(groups, metric="count", top=8):
    metric = "bytes" if metric == "bytes" else "count"
    totals = {}
    for group in groups or []:
        weight = _weight(group, metric)
        if weight <= 0:
            continue
        label = group.get("label") or "未解析"
        totals[label] = totals.get(label, 0) + weight
    ordered = sorted(totals.items(), key=lambda item: (-item[1], item[0]))
    kept = ordered[: max(0, int(top))]
    rest = ordered[max(0, int(top)) :]
    result = [
        {"label": label, "value": value, "raw": label, "is_other": False}
        for label, value in kept
    ]
    if rest:
        result.append(
            {
                "label": "其他",
                "value": sum(value for _, value in rest),
                "raw": None,
                "is_other": True,
            }
        )
    return result


def success_rate(totals):
    established = int(totals.get("direct_ok", 0)) + int(totals.get("route_ok", 0))
    attempts = established + int(totals.get("failed", 0))
    return (100.0 * established / attempts) if attempts else None


def format_bytes(value):
    size = float(int(value or 0))
    units = ["B", "KB", "MB", "GB", "TB"]
    for unit in units[:-1]:
        if size < 1024:
            if unit == "B":
                return "%d%s" % (int(size), unit)
            return (("%.1f%s" if size < 10 else "%.0f%s") % (size, unit))
        size /= 1024.0
    return (("%.1f%s" if size < 10 else "%.0f%s") % (size, units[-1]))
