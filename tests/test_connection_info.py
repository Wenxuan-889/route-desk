import unittest
from datetime import datetime

import connection_info as info


def row(**overrides):
    base = {
        "started_at": int(datetime(2026, 3, 1, 12, 0, 5).timestamp() * 1000),
        "source_process": "chrome.exe",
        "source_pid": 4321,
        "source_ip": "127.0.0.1",
        "source_port": 51000,
        "target_host": "github.com",
        "target_port": 443,
        "matched_rule": "#1 github.com",
        "route_action": "上游",
        "route_name": "Aurora",
        "route_kind": "http",
        "outcome": "established",
        "error_text": "",
        "close_reason": "连接结束",
        "bytes_up": 120,
        "bytes_down": 2048,
        "connect_ms": 45,
        "target_ips": ["140.82.112.4"],
        "geo_status": "ok",
        "geo_method": "estimated",
        "geo_country_code": "US",
        "geo_region": "California",
        "geo_city": "San Francisco",
        "geo_region_label": "美国·California",
        "geo_db_version": "DB-IP City Lite 2026-12-01",
        "exit_status": "ok",
        "exit_region_label": "日本·Tokyo",
        "exit_ip": "8.8.8.8",
        "exit_country_code": "JP",
        "exit_region": "Tokyo",
        "exit_city": "Tokyo",
        "exit_probed_at": int(datetime(2026, 3, 1, 14, 5).timestamp() * 1000),
        "exit_provider": "icanhazip.com",
    }
    base.update(overrides)
    return base


class ConnectionInfoTests(unittest.TestCase):
    def test_categories_and_reasons(self):
        self.assertEqual(info.category(row()), 1)
        self.assertEqual(info.category(row(route_kind="direct")), 0)
        self.assertEqual(info.category(row(outcome="rejected")), 2)
        self.assertEqual(info.category(row(outcome="failed", error_text="连接超时")), 3)
        self.assertEqual(info.reason(row()), "已建立")
        self.assertEqual(info.reason(row(outcome="failed", error_text="连接超时")), "连接超时")
        self.assertEqual(info.reason(row(outcome="failed", error_text="getaddrinfo 11001")), "域名解析失败")
        self.assertEqual(info.reason(row(outcome="rejected", error_text="")), "已拒绝")

    def test_region_text_distinguishes_target_certainty_and_exit_probe_time(self):
        self.assertEqual(info.target_region_text(row()), "美国·California（估算）")
        self.assertEqual(info.target_region_text(row(geo_method="observed")), "美国·California（实测）")
        self.assertEqual(info.target_region_text(row(geo_status="local", geo_region_label="本机")), "本机")
        self.assertEqual(info.target_region_text(row(geo_status="mixed", geo_region_label="多地区")), "多地区（估算）")
        self.assertEqual(info.exit_region_text(row()), "Aurora·日本·Tokyo（14:05探测）")
        failed = row(exit_status="failed", exit_region_label="探测失败")
        self.assertEqual(info.exit_region_text(failed), "Aurora·探测失败")
        self.assertEqual(info.exit_region_text(row(exit_status="unknown", exit_region_label="未探测")), "Aurora·未探测")
        self.assertEqual(
            info.exit_region_text(row(route_name="拒绝", route_kind="reject", exit_status="none", exit_region_label="无出口")),
            "拒绝·无出口",
        )

    def test_details_include_both_regions_and_bytes_without_full_url(self):
        text = info.details(row(target_host="github.com", target_port=443))
        for expected in (
            "目标地区", "美国·California（估算）", "线路出口地区", "Aurora·日本·Tokyo（14:05探测）",
            "上行", "120B", "下行", "2.0KB", "解析IP", "140.82.112.4", "地区依据",
        ):
            self.assertIn(expected, text)
        self.assertNotIn("https://github.com", text)
        self.assertNotIn("?q=", text)

    def test_seed_fields_are_derived_from_target_host_and_process(self):
        data = row(target_host="2001:db8::1", target_port=8443, source_process="curl.exe")
        self.assertEqual(info.target_host_port(data), ("2001:db8::1", "8443"))
        self.assertEqual(info.target_text(data), "[2001:db8::1]:8443")

    def test_svchost_shows_service_name_in_source_and_details(self):
        one = row(
            source_process="svchost.exe",
            source_pid=7752,
            source_services=[{"name": "CryptSvc", "display": "Cryptographic Services"}],
        )
        self.assertEqual(info.source_display(one), "svchost·CryptSvc")
        self.assertIn("svchost·CryptSvc", info.summary(one))
        text = info.details(one)
        self.assertIn("服务归属", text)
        self.assertIn("CryptSvc（Cryptographic Services）", text)
        self.assertIn("PID 7752", text)

        many = row(
            source_process="svchost.exe",
            source_pid=7752,
            source_services=[
                {"name": "CryptSvc", "display": "Cryptographic Services"},
                {"name": "Winmgmt", "display": "Windows Management Instrumentation"},
            ],
        )
        self.assertEqual(info.source_display(many), "CryptSvc 等2项")
        text = info.details(many)
        self.assertIn("CryptSvc", text)
        self.assertIn("Winmgmt", text)
        self.assertIn("承载2个服务", text)

        none = row(source_process="svchost.exe", source_pid=7752, source_services=[])
        self.assertEqual(info.source_display(none), "svchost.exe")
        self.assertIn("未定位到服务名", info.details(none))
        self.assertEqual(info.source_display(row(source_process="chrome.exe")), "chrome.exe")


if __name__ == "__main__":
    unittest.main()
