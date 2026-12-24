import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from history import HistoryStore

ROOT = Path(__file__).resolve().parents[1]
START = 1_767_000_000_000


def base(**overrides):
    row = {
        "started_at": START,
        "source_process": "chrome.exe",
        "source_pid": 1234,
        "source_ip": "127.0.0.1",
        "source_port": 51234,
        "target_host": "example.com",
        "target_port": 443,
        "matched_rule": "默认线路",
        "route_action": "直连",
        "route_name": "直连",
        "route_kind": "direct",
        "route_fingerprint": "direct",
        "outcome": "established",
        "error_text": "",
        "bytes_up": 0,
        "bytes_down": 0,
        "geo_status": "pending",
        "geo_method": "none",
        "geo_region_label": "解析中",
        "geo_country_code": "",
        "geo_region": "",
        "geo_city": "",
        "geo_db_version": "",
        "target_ips": [],
        "exit_status": "unknown",
        "exit_region_label": "未探测",
        "exit_ip": "",
        "exit_country_code": "",
        "exit_region": "",
        "exit_city": "",
        "exit_probed_at": None,
        "exit_provider": "",
    }
    row.update(overrides)
    return row


class HistoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.db = self.dir / "history.db"
        self.addCleanup(self.temp.cleanup)

    def test_records_survive_restart_and_clear_only_hides_detail(self):
        s = HistoryStore(self.db, session_id="s1")
        self.addCleanup(s.close)
        s.opened("a", base())
        s.finished("a", bytes_up=120, bytes_down=340, close_reason="连接结束")
        s.attempt(
            "b",
            base(
                started_at=START + 1000,
                target_host="down.example",
                outcome="failed",
                error_text="连接超时",
            ),
        )
        s.drain()
        self.assertEqual(s.count({}), 2)
        self.assertEqual(s.category_counts(), [1, 0, 0, 1])

        s.clear_display()
        s.drain()
        self.assertEqual(s.count({}), 0)
        self.assertEqual(s.count({"include_hidden": True}), 2)
        self.assertGreater(s.get_display_floor(), 0)
        self.assertEqual(s.category_counts(), [1, 0, 0, 1])
        self.assertEqual(s.query({"include_hidden": True})[0]["target_host"], "down.example")
        self.assertIn("display_cleared", [a["kind"] for a in s.audit_events()])
        s.close()

        again = HistoryStore(self.db)
        self.addCleanup(again.close)
        self.assertEqual(again.count({}), 0)
        self.assertEqual(again.count({"include_hidden": True}), 2)
        self.assertEqual(again.category_counts(), [1, 0, 0, 1])
        self.assertEqual(again.get_display_floor(), s.get_display_floor())
        again.close()

    def test_lifecycle_progress_finalize_and_geo_update(self):
        s = HistoryStore(self.db, session_id="s2")
        self.addCleanup(s.close)
        row = base(
            source_process="msedge.exe",
            target_host="api.example.org",
            route_action="上游",
            route_name="Aurora",
            route_kind="socks5",
            route_fingerprint="fp-aurora",
            exit_status="ok",
            exit_region_label="日本·东京",
            exit_country_code="JP",
            exit_probed_at=START - 5000,
            exit_provider="test-echo",
        )
        s.opened("c", row)
        s.progress("c", bytes_up=10, bytes_down=20)
        s.drain()
        active = s.query({"include_hidden": True})[0]
        self.assertEqual(active["state"], "active")
        self.assertEqual(active["bytes_up"], 10)
        self.assertEqual(active["bytes_down"], 20)

        s.finished("c", bytes_up=100, bytes_down=500, close_reason="对端关闭", connect_ms=42)
        s.update_geo(
            "c",
            target_ips=["203.0.113.4", "203.0.113.5"],
            geo_status="ok",
            geo_method="estimated",
            geo_country_code="US",
            geo_region="California",
            geo_city="San Francisco",
            geo_region_label="美国·加利福尼亚",
            geo_db_version="test-db",
        )
        s.attempt(
            "d",
            base(
                started_at=START + 2000,
                source_process="msedge.exe",
                target_host="api.example.org",
                target_port=443,
                matched_rule="#1 example.org",
                route_kind="http",
                route_name="Aurora",
                route_action="上游",
                route_fingerprint="fp-aurora",
                outcome="established",
                exit_status="ok",
                exit_region_label="日本·东京",
            ),
        )
        s.drain()

        done = s.query({"q": "API.EXAMPLE", "include_hidden": True}, limit=10)
        self.assertEqual(len(done), 2)
        self.assertTrue(all("example.org" in r["target_host"] for r in done))
        filtered = s.query({"source_process": "msedge.exe", "target_region": "美国·加利福尼亚"}, limit=10)
        self.assertEqual([r["event_key"] for r in filtered], ["c"])
        self.assertEqual(filtered[0]["state"], "completed")
        self.assertEqual(filtered[0]["bytes_up"], 100)
        self.assertEqual(filtered[0]["bytes_down"], 500)
        self.assertEqual(filtered[0]["target_ips"], ["203.0.113.4", "203.0.113.5"])
        self.assertEqual(filtered[0]["geo_region_label"], "美国·加利福尼亚")
        self.assertEqual(len(s.query({"category": 1}, limit=10)), 2)
        self.assertEqual(len(s.query({"exit_region": "日本·东京"}, limit=10)), 2)
        self.assertEqual(len(s.query({"route_name": "Aurora"}, limit=10)), 2)
        self.assertEqual(s.count({}), 2)

    def test_crash_keeps_committed_rows_and_marks_open_connections(self):
        script = textwrap.dedent(
            """
            import time
            from history import HistoryStore
            s = HistoryStore(r'''%s''', session_id='crash')
            s.opened('active-key', {
                'started_at': %d, 'source_process': 'curl.exe',
                'target_host': 'example.com', 'target_port': 443,
                'route_name': '直连', 'route_kind': 'direct', 'outcome': 'established'
            })
            s.progress('active-key', bytes_up=70, bytes_down=900)
            s.drain()
            print('READY', flush=True)
            time.sleep(30)
            """
            % (str(self.db), START)
        )
        p = subprocess.Popen(
            [sys.executable, "-c", script],
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        try:
            line = p.stdout.readline().strip()
            if line != "READY":
                self.fail("simulated process failed: " + p.stderr.read())
            p.kill()
            p.wait(timeout=10)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=10)
            p.stdout.close()
            p.stderr.close()
        s = HistoryStore(self.db)
        self.addCleanup(s.close)
        rows = s.query({"include_hidden": True})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["state"], "interrupted")
        self.assertEqual(rows[0]["bytes_up"], 70)
        self.assertEqual(rows[0]["bytes_down"], 900)
        self.assertTrue(rows[0]["close_reason"])
        self.assertTrue(rows[0]["ended_at"])
        s.close()

    def test_pagination_order_and_bounds(self):
        s = HistoryStore(self.db)
        self.addCleanup(s.close)
        for i in range(5):
            s.attempt(
                "k%d" % i,
                base(
                    started_at=START + i * 1000,
                    target_host="host%d.example" % i,
                    outcome="established",
                ),
            )
        s.drain()
        a = s.query({}, limit=2)
        b = s.query({}, limit=2, offset=2)
        self.assertEqual([r["target_host"] for r in a], ["host4.example", "host3.example"])
        self.assertEqual([r["target_host"] for r in b], ["host2.example", "host1.example"])
        self.assertEqual(s.count({"from_ms": START + 2000, "to_ms": START + 4000}), 2)
        self.assertEqual(s.count({"category": 0}), 5)
        s.close()


if __name__ == "__main__":
    unittest.main()
