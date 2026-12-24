from collections import Counter
from math import ceil
import connection_info as info

DIMENSIONS = ["目标", "进程", "线路", "命中规则", "失败原因"]


def collapse(rows):
    groups = {}
    for r in rows:
        key = (r[1].casefold(), r[2].casefold(), *r[3:6])
        groups.setdefault(key, []).append(r)
    return list(groups.values())


def metrics(rows):
    counts = Counter(map(info.category, rows))
    times = sorted(r[6] for r in rows if info.category(r) < 2)
    attempts = len(times) + counts[3]
    rate = f"{100 * len(times) / attempts:.1f}%" if attempts else "—"
    def percentile(p):
        return times[ceil(len(times)*p)-1] if times else None
    return len(rows), len(times), counts[3], counts[2], rate, percentile(.5), percentile(.95)


def rank(rows, dimension, order):
    groups = {}
    for r in rows:
        if dimension == 4 and info.category(r) != 3:
            continue
        name = info.reason(r[5]) if dimension == 4 else r[[2,1,3,4][dimension]]
        if dimension < 2:
            name = name.casefold()
        groups.setdefault(name, []).append(r)
    results = [(name, metrics(group), group) for name, group in groups.items()]
    index = [0,2,6,3][order]
    return sorted(results, key=lambda item: (item[1][index] if item[1][index] is not None else -1, item[1][0]), reverse=True)
