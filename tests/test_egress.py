import tempfile
import unittest
from pathlib import Path

from egress import (
    EgressService,
    extract_public_ip,
    probe_egress,
    route_descriptor,
    route_fingerprint,
)
from history import HistoryStore
from routes import profile


class EgressTests(unittest.TestCase):
    def test_extract_public_ip_accepts_plain_and_json_but_rejects_private(self):
        self.assertEqual(extract_public_ip("8.8.8.8\n"), "8.8.8.8")
        self.assertEqual(extract_public_ip('{"ip":"1.1.1.1"}'), "1.1.1.1")
        self.assertEqual(extract_public_ip("当前 IP：8.8.4.4  来自于：美国"), "8.8.4.4")
        self.assertIsNone(extract_public_ip("192.168.1.2"))
        self.assertIsNone(extract_public_ip("not an address"))
        self.assertEqual(extract_public_ip("2001:4860:4860::8888"), "2001:4860:4860::8888")

    def test_route_identity_changes_when_configuration_changes(self):
        a = profile("Aurora", "HTTP", 7890)
        b = profile("Aurora", "HTTP", 7891)
        c = dict(reversed(list(a.items())))
        self.assertEqual(route_fingerprint(a), route_fingerprint(c))
        self.assertNotEqual(route_fingerprint(a), route_fingerprint(b))
        self.assertEqual(route_fingerprint(None), "direct")
        descriptor = route_descriptor(a)
        self.assertEqual(descriptor["name"], "Aurora")
        self.assertEqual(descriptor["kind"], "http")
        self.assertEqual(descriptor["fingerprint"], route_fingerprint(a))

    def test_probe_falls_back_after_bad_or_failed_endpoint(self):
        providers = [
            ("one", "one.test", "/"),
            ("two", "two.test", "/"),
            ("three", "three.test", "/"),
        ]
        seen = []

        def fetch(host, path, timeout):
            seen.append(host)
            if host == "one.test":
                raise OSError("unreachable")
            if host == "two.test":
                return "not an ip"
            return "8.8.8.8\n"

        result = probe_egress(None, providers=providers, fetcher=fetch, timeout=0.1)
        self.assertTrue(result["ok"])
        self.assertEqual(result["ip"], "8.8.8.8")
        self.assertEqual(result["provider"], "three")
        self.assertEqual(result["country_code"], "US")
        self.assertIn("美国", result["region_label"])
        self.assertIn("geo_db_version", result)
        self.assertEqual(seen, ["one.test", "two.test", "three.test"])

    def test_probe_reports_failure_without_inventing_an_ip(self):
        def fetch(host, path, timeout):
            raise OSError("down")

        result = probe_egress(
            None,
            providers=[("one", "one.test", "/")],
            fetcher=fetch,
            timeout=0.1,
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["ip"], "")
        self.assertIn("down", result["error"])

    def test_service_caches_success_and_failure_against_route_fingerprint(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = HistoryStore(Path(tmp.name) / "history.db")
        self.addCleanup(store.close)
        up = profile("Aurora", "HTTP", 7890)
        fp = route_fingerprint(up)
        answer = {
            "ok": True,
            "ip": "8.8.8.8",
            "provider": "fake",
            "probed_at": 12345,
            "country_code": "US",
            "region": "California",
            "city": "Mountain View",
            "region_label": "美国·California",
            "error": "",
        }
        service = EgressService(
            store, prober=lambda route: dict(answer), interval_min=30, start=False
        )
        service.set_routes([up])
        result = service.probe(fp)
        self.assertTrue(result["ok"])
        self.assertEqual(service.next_due_ms(fp), 12345 + 30 * 60 * 1000)
        snap = store.exit_snapshot(fp)
        self.assertEqual(snap["exit_status"], "ok")
        self.assertEqual(snap["exit_ip"], "8.8.8.8")
        self.assertEqual(snap["exit_region_label"], "美国·California")
        self.assertEqual(snap["exit_probed_at"], 12345)

        def fail(route):
            return {
                "ok": False,
                "ip": "",
                "provider": "fake",
                "probed_at": 22345,
                "error": "no route",
            }

        service.prober = fail
        result = service.probe(fp)
        self.assertFalse(result["ok"])
        snap = store.exit_snapshot(fp)
        # A failed refresh does not erase the last successful snapshot.
        self.assertEqual(snap["exit_status"], "ok")
        self.assertEqual(snap["exit_ip"], "8.8.8.8")
        self.assertEqual(snap["exit_probed_at"], 12345)
        self.assertEqual(service.next_due_ms(fp), 22345 + 5 * 60 * 1000)
        new_fp = route_fingerprint(profile("Aurora", "HTTP", 7891))
        self.assertEqual(store.exit_snapshot(new_fp)["exit_status"], "unknown")


if __name__ == "__main__":
    unittest.main()
