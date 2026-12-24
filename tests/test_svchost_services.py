import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

import psutil

import win_services
from history import DB_VERSION, HistoryStore


def real_svchost():
    for proc in psutil.process_iter(["name", "pid"]):
        if (proc.info.get("name") or "").lower() != "svchost.exe":
            continue
        items = win_services.services_for_pid(proc.info["pid"])
        if items:
            return proc.info["pid"], items
    return None


@unittest.skipUnless(sys.platform == "win32", "Windows service enumeration")
class SvchostServiceTests(unittest.TestCase):
    def test_windows_enumeration_finds_hosted_services(self):
        found = real_svchost()
        self.assertIsNotNone(found)
        pid, items = found
        self.assertTrue(all(item.get("name") for item in items))
        self.assertTrue(any(item.get("display") for item in items))

    def test_history_resolves_services_for_new_svchost_connection(self):
        found = real_svchost()
        if not found:
            self.skipTest("no svchost service host on this machine")
        pid, expected = found
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = HistoryStore(Path(temp.name) / "history.db")
        self.addCleanup(store.close)
        store.attempt(
            "svc",
            {
                "started_at": 1767000000000,
                "source_process": "svchost.exe",
                "source_pid": pid,
                "source_port": 58132,
                "target_host": "example.com",
                "target_port": 80,
                "route_name": "直连",
                "route_kind": "direct",
                "outcome": "established",
            },
        )
        store.drain()
        row = store.query({"include_hidden": True})[0]
        self.assertEqual([x["name"] for x in row["source_services"]], [x["name"] for x in expected])
        self.assertTrue(row["source_services"][0]["display"])

    def test_version_one_database_migrates_and_keeps_old_rows(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "history.db"
        old = HistoryStore(path)
        old.attempt(
            "old",
            {
                "started_at": 1767000000000,
                "source_process": "chrome.exe",
                "target_host": "example.com",
                "target_port": 443,
                "route_name": "直连",
                "route_kind": "direct",
                "outcome": "established",
            },
        )
        old.drain()
        old.close()
        con = sqlite3.connect(path)
        con.execute("ALTER TABLE connections DROP COLUMN source_services")
        con.execute("PRAGMA user_version=1")
        con.commit()
        con.close()
        migrated = HistoryStore(path)
        self.addCleanup(migrated.close)
        self.assertGreaterEqual(DB_VERSION, 2)
        con = sqlite3.connect(path)
        columns = [row[1] for row in con.execute("PRAGMA table_info(connections)")]
        version = con.execute("PRAGMA user_version").fetchone()[0]
        con.close()
        self.assertIn("source_services", columns)
        self.assertEqual(version, DB_VERSION)
        row = migrated.query({"include_hidden": True})[0]
        self.assertEqual(row["source_services"], [])
        migrated.attempt(
            "new",
            {
                "started_at": 1767000001000,
                "source_process": "svchost.exe",
                "source_pid": 1,
                "source_services": [{"name": "CryptSvc", "display": "Cryptographic Services"}],
                "target_host": "example.com",
                "target_port": 80,
                "route_name": "直连",
                "route_kind": "direct",
                "outcome": "established",
            },
        )
        migrated.drain()
        row = migrated.query({"include_hidden": True, "q": "CryptSvc"})[0]
        self.assertEqual(row["event_key"], "new")
        self.assertEqual(row["source_services"][0]["name"], "CryptSvc")


if __name__ == "__main__":
    unittest.main()
