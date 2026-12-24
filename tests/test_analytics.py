import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from analytics import (
    bucket_start_ms,
    build_trend,
    choose_bucket,
    flow_summary,
    rank_regions,
)
from history import HistoryStore

SEC = 1000
MIN = 60 * SEC
HOUR = 60 * MIN
DAY = 24 * HOUR


def local_ms(year, month, day, hour=0, minute=0):
    return int(datetime(year, month, day, hour, minute).timestamp() * 1000)


def rec(**overrides):
    row = {
        "started_at": local_ms(2026, 1, 1),
        "source_process": "chrome.exe",
        "target_host": "example.com",
        "target_port": 443,
        "route_name": "直连",
        "route_kind": "direct",
        "route_action": "直连",
        "outcome": "established",
        "bytes_up": 0,
        "bytes_down": 0,
        "geo_region_label": "美国·California",
        "exit_region_label": "中国·Beijing",
    }
    row.update(overrides)
    return row


class AnalyticsTests(unittest.TestCase):
    def test_bucket_choice_keeps_chart_readable(self):
        start = local_ms(2026, 1, 1)
        self.assertEqual(choose_bucket(start, start + HOUR), 300)
        self.assertEqual(choose_bucket(start, start + DAY), 3600)
        self.assertEqual(choose_bucket(start, start + 7 * DAY), 21600)
        self.assertEqual(choose_bucket(start, start + 30 * DAY), 86400)
        self.assertEqual(choose_bucket(start, start + 365 * DAY), 604800)
        self.assertEqual(bucket_start_ms(start + 6 * 60 * 1000 + 17, 300), start + 5 * 60 * 1000)

    def test_trend_fills_empty_buckets_and_separates_outcomes_and_bytes(self):
        start = local_ms(2026, 1, 1)
        rows = [
            {"started_at": start + 10 * SEC, "outcome": "established", "route_kind": "direct", "bytes_up": 100, "bytes_down": 200},
            {"started_at": start + 20 * SEC, "outcome": "failed", "route_kind": "direct", "bytes_up": 0, "bytes_down": 0},
            {"started_at": start + 70 * SEC, "outcome": "established", "route_kind": "http", "bytes_up": 5, "bytes_down": 6},
            {"started_at": start + 80 * SEC, "outcome": "rejected", "route_kind": "reject", "bytes_up": 0, "bytes_down": 0},
        ]
        points = build_trend(rows, start, start + 3 * MIN, 60)
        self.assertEqual(len(points), 3)
        self.assertEqual(points[0]["counts"], [1, 0, 0, 1])
        self.assertEqual(points[0]["bytes_up"], 100)
        self.assertEqual(points[0]["bytes_down"], 200)
        self.assertEqual(points[1]["counts"], [0, 1, 1, 0])
        self.assertEqual(points[1]["bytes_up"], 5)
        self.assertEqual(points[2]["counts"], [0, 0, 0, 0])
        self.assertEqual(points[2]["bytes_up"], 0)

    def _groups(self):
        return [
            {"source_process": "a.exe", "route_name": "R1", "exit_region_label": "日本·Tokyo", "geo_region_label": "美国·California", "outcome": "established", "route_kind": "http", "count": 3, "bytes_up": 100, "bytes_down": 200},
            {"source_process": "b.exe", "route_name": "R2", "exit_region_label": "美国·California", "geo_region_label": "美国·California", "outcome": "established", "route_kind": "direct", "count": 1, "bytes_up": 10, "bytes_down": 20},
            {"source_process": "a.exe", "route_name": "R1", "exit_region_label": "日本·Tokyo", "geo_region_label": "未解析", "outcome": "failed", "route_kind": "http", "count": 2, "bytes_up": 0, "bytes_down": 0},
        ]

    def test_flow_summary_top_nodes_other_and_metric_modes(self):
        count_flow = flow_summary(self._groups(), metric="count", top=1)
        self.assertEqual([n["value"] for n in count_flow["nodes"][0]], [5, 1])
        self.assertEqual(count_flow["nodes"][0][1]["label"], "其他")
        self.assertTrue(count_flow["nodes"][0][1].get("is_other"))
        self.assertEqual(sum(link["value"] for link in count_flow["links"]), 6)
        self.assertEqual(count_flow["total"], 6)

        byte_flow = flow_summary(self._groups(), metric="bytes", top=2)
        self.assertEqual(byte_flow["total"], 330)
        self.assertEqual(sum(link["value"] for link in byte_flow["links"]), 330)
        self.assertEqual([n["value"] for n in byte_flow["nodes"][0]], [300, 30])

    def test_region_rank_sorts_combines_other_and_bytes_only_established(self):
        groups = [
            {"label": "美国·California", "outcome": "established", "count": 3, "bytes_up": 100, "bytes_down": 200},
            {"label": "日本·Tokyo", "outcome": "established", "count": 1, "bytes_up": 10, "bytes_down": 20},
            {"label": "未解析", "outcome": "failed", "count": 2, "bytes_up": 0, "bytes_down": 0},
        ]
        ranked = rank_regions(groups, metric="bytes", top=1)
        self.assertEqual(ranked[0]["label"], "美国·California")
        self.assertEqual(ranked[0]["value"], 300)
        self.assertEqual(ranked[1]["label"], "其他")
        self.assertEqual(ranked[1]["value"], 30)
        self.assertTrue(ranked[1]["is_other"])
        count_ranked = rank_regions(groups, metric="count", top=1)
        self.assertEqual(count_ranked[0]["value"], 3)
        self.assertEqual(count_ranked[1]["value"], 3)

    def test_store_analytics_queries_ignore_display_floor_and_respect_range(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        s = HistoryStore(Path(tmp.name) / "history.db")
        self.addCleanup(s.close)
        start = local_ms(2026, 1, 1)
        s.attempt("a", rec(started_at=start, source_process="chrome.exe", outcome="established", bytes_up=7, bytes_down=3))
        s.attempt("b", rec(started_at=start + 2 * HOUR, source_process="curl.exe", outcome="failed"))
        s.drain()
        s.clear_display()
        s.drain()
        self.assertEqual(len(s.trend_rows()), 2)
        self.assertEqual(len(s.trend_rows({"from_ms": start, "to_ms": start + HOUR})), 1)
        groups = s.flow_groups({"from_ms": start, "to_ms": start + 3 * HOUR})
        self.assertEqual(sum(g["count"] for g in groups), 2)
        regions = s.region_groups()
        self.assertTrue(any(g["label"] == "美国·California" for g in regions))
        exit_regions = s.region_groups(field="exit")
        self.assertTrue(any(g["label"] == "中国·Beijing" for g in exit_regions))


if __name__ == "__main__":
    unittest.main()
