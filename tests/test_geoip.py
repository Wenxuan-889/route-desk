import tempfile
import unittest
from pathlib import Path

from geoip import GeoEnricher, GeoLocator, extract_database, locate_ips
from history import HistoryStore

START = 1_767_000_000_000


def base(**overrides):
    row = {
        "started_at": START,
        "source_process": "chrome.exe",
        "target_host": "8.8.8.8",
        "target_port": 443,
        "route_action": "直连",
        "route_name": "直连",
        "route_kind": "direct",
        "route_fingerprint": "direct",
        "outcome": "established",
        "target_ips": [],
        "geo_status": "pending",
        "geo_method": "observed",
        "geo_region_label": "解析中",
    }
    row.update(overrides)
    return row


class GeoipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.locator = GeoLocator()

    def test_loopback_private_and_reserved_need_no_external_lookup(self):
        for addr, status, label in [
            ("127.0.0.1", "local", "本机"),
            ("10.0.0.8", "private", "局域网"),
            ("192.168.1.5", "private", "局域网"),
            ("203.0.113.7", "reserved", "保留地址"),
            ("::1", "local", "本机"),
            ("fe80::1", "private", "局域网"),
        ]:
            with self.subTest(addr=addr):
                got = locate_ips([addr], method="estimated", locator=self.locator)
                self.assertEqual(got["geo_status"], status)
                self.assertEqual(got["geo_region_label"], label)
                self.assertEqual(got["target_ips"], [addr])

    def test_public_ip_gets_offline_country_and_region(self):
        got = locate_ips(["8.8.8.8"], method="observed", locator=self.locator)
        self.assertEqual(got["geo_status"], "ok")
        self.assertEqual(got["geo_country_code"], "US")
        self.assertIn("美国", got["geo_region_label"])
        self.assertEqual(got["geo_method"], "observed")
        self.assertTrue(got["geo_db_version"].startswith("DB-IP"))
        self.assertIn("Mountain View", got["geo_city"])

    def test_public_ips_in_different_countries_are_mixed(self):
        got = locate_ips(["8.8.8.8", "1.1.1.1"], method="estimated", locator=self.locator)
        self.assertEqual(got["geo_status"], "mixed")
        self.assertEqual(got["geo_region_label"], "多地区")
        self.assertEqual(got["geo_country_code"], "")
        self.assertEqual(got["target_ips"], ["8.8.8.8", "1.1.1.1"])

    def test_missing_database_is_reported_not_guessed(self):
        loc = GeoLocator(Path(tempfile.gettempdir()) / "definitely-missing-route-desk.mmdb")
        self.assertFalse(loc.available)
        got = locate_ips(["8.8.8.8"], method="estimated", locator=loc)
        self.assertEqual(got["geo_status"], "unresolved")
        self.assertEqual(got["geo_region_label"], "未解析")

    def test_bundled_gzip_archive_extracts_to_working_database(self):
        archive = Path(__file__).resolve().parents[1] / "res" / "dbip-city-lite.mmdb.gz"
        self.assertTrue(archive.exists())
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        target = extract_database(archive, Path(tmp.name) / "geoip.mmdb")
        self.assertEqual(target.stat().st_size, 125263009)
        loc = GeoLocator(target)
        self.addCleanup(loc.close)
        self.assertTrue(loc.available)
        self.assertEqual(loc.lookup("8.8.8.8")["country_code"], "US")

    def test_enricher_resolves_pending_actual_ip_without_dns(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        s = HistoryStore(Path(tmp.name) / "history.db")
        self.addCleanup(s.close)
        if True:
            s.opened(
                "actual",
                base(target_host="example.com", target_ips=["8.8.8.8"], geo_method="observed"),
            )
            s.finished("actual", bytes_up=1, bytes_down=2, close_reason="end")
            s.opened(
                "estimated",
                base(
                    target_host="cdn.example.test",
                    target_ips=[],
                    route_kind="http",
                    route_name="Aurora",
                    geo_method="estimated",
                ),
            )
            s.finished("estimated", bytes_up=3, bytes_down=4, close_reason="end")
            s.drain()
            calls = []

            def resolver(host):
                calls.append(host)
                return ["8.8.4.4"]

            enricher = GeoEnricher(s, locator=self.locator, resolver=resolver)
            self.assertGreaterEqual(enricher.process_pending(), 2)
            s.drain()
            rows = {r["event_key"]: r for r in s.query({"include_hidden": True})}
            self.assertEqual(rows["actual"]["geo_status"], "ok")
            self.assertEqual(rows["actual"]["geo_country_code"], "US")
            self.assertEqual(rows["actual"]["geo_method"], "observed")
            self.assertEqual(rows["actual"]["target_ips"], ["8.8.8.8"])
            self.assertEqual(rows["estimated"]["geo_status"], "ok")
            self.assertEqual(rows["estimated"]["geo_method"], "estimated")
            self.assertEqual(rows["estimated"]["target_ips"], ["8.8.4.4"])
            self.assertEqual(calls, ["cdn.example.test"])

    def test_enricher_marks_unresolved_when_dns_fails(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        s = HistoryStore(Path(tmp.name) / "history.db")
        self.addCleanup(s.close)
        if True:
            s.opened(
                "bad",
                base(
                    target_host="missing.example.test",
                    target_ips=[],
                    geo_method="estimated",
                ),
            )
            s.finished("bad", close_reason="end")
            s.drain()
            enricher = GeoEnricher(
                s, locator=self.locator, resolver=lambda host: (_ for _ in ()).throw(OSError("dns"))
            )
            enricher.process_pending()
            s.drain()
            row = s.query({"include_hidden": True})[0]
            self.assertEqual(row["geo_status"], "unresolved")
            self.assertEqual(row["geo_region_label"], "未解析")


if __name__ == "__main__":
    unittest.main()
