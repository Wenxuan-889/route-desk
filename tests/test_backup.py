import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from backup import (
    BackupError,
    BackupService,
    DEFAULT_SETTINGS,
    create_backup,
    list_backups,
    load_settings,
    next_backup_ms,
    normalize_settings,
    resolve_backup_dir,
    restore_backup,
    save_settings,
    verify_backup,
)
from history import HistoryStore

START = 1_767_000_000_000


def local_ms(year, month, day, hour=0, minute=0):
    return int(datetime(year, month, day, hour, minute).timestamp() * 1000)


def row(host="example.com", started_at=START):
    return {
        "started_at": started_at,
        "source_process": "chrome.exe",
        "target_host": host,
        "target_port": 443,
        "route_name": "直连",
        "route_kind": "direct",
        "outcome": "established",
    }


class BackupTests(unittest.TestCase):
    def test_settings_defaults_validation_and_atomic_roundtrip(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        settings = load_settings(home / "history.json")
        self.assertTrue(settings["backup_enabled"])
        self.assertEqual(settings["backup_interval_min"], 60)
        self.assertEqual(settings["backup_first_time"], "00:00")
        self.assertEqual(settings["backup_keep"], 0)
        self.assertEqual(settings["detail_retention_days"], 0)
        self.assertEqual(settings["egress_interval_min"], 30)
        self.assertEqual(resolve_backup_dir(settings, home), home / "backups")
        settings["backup_interval_min"] = 120
        settings["backup_dir"] = str(home / "other")
        save_settings(home / "history.json", settings)
        again = load_settings(home / "history.json")
        self.assertEqual(again["backup_interval_min"], 120)
        self.assertEqual(again["backup_dir"], str(home / "other"))
        with self.assertRaises(ValueError):
            normalize_settings({"backup_interval_min": 1})
        with self.assertRaises(ValueError):
            normalize_settings({"backup_first_time": "25:99"})
        with self.assertRaises(ValueError):
            normalize_settings({"egress_interval_min": 1})

    def test_next_backup_honours_first_time_and_interval(self):
        settings = dict(DEFAULT_SETTINGS)
        self.assertEqual(next_backup_ms(local_ms(2026, 2, 1, 10, 20), settings), local_ms(2026, 2, 1, 11))
        self.assertEqual(next_backup_ms(local_ms(2026, 2, 1, 9, 0), settings), local_ms(2026, 2, 1, 10))
        settings["backup_first_time"] = "11:00"
        self.assertEqual(next_backup_ms(local_ms(2026, 2, 1, 9), settings), local_ms(2026, 2, 1, 11))
        self.assertEqual(next_backup_ms(local_ms(2026, 2, 1, 12, 10), settings), local_ms(2026, 2, 1, 13))
        settings["backup_interval_min"] = 90
        self.assertEqual(next_backup_ms(local_ms(2026, 2, 1, 12, 10), settings), local_ms(2026, 2, 1, 12, 30))

    def test_backup_snapshot_verifies_and_restore_rolls_back_newer_rows(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        db = root / "history.db"
        backups = root / "backups"
        s = HistoryStore(db)
        self.addCleanup(s.close)
        s.attempt("a", row("first.example"))
        s.attempt("b", row("second.example", START + 1000))
        s.drain()
        made = create_backup(db, backups, now_ms=local_ms(2026, 3, 1, 10), app_version="test")
        self.assertTrue(Path(made["path"]).exists())
        self.assertTrue(Path(made["manifest_path"]).exists())
        self.assertEqual(made["event_count"], 2)
        verify_backup(made["path"])
        listed = list_backups(backups, verify=True)
        self.assertEqual(len(listed), 1)
        self.assertTrue(listed[0]["verified"])
        s.close()

        s = HistoryStore(db)
        self.addCleanup(s.close)
        s.attempt("c", row("third.example", START + 2000))
        s.drain()
        self.assertEqual(s.count({"include_hidden": True}), 3)
        s.close()
        restored = restore_backup(made["path"], db, backup_dir=backups)
        self.assertEqual(restored["manifest"]["event_count"], 2)
        self.assertTrue(Path(restored["safety_backup"]).exists())
        check = HistoryStore(db)
        self.addCleanup(check.close)
        self.assertEqual(check.count({"include_hidden": True}), 2)
        self.assertEqual({r["target_host"] for r in check.query({"include_hidden": True})}, {"first.example", "second.example"})
        verify_backup(restored["safety_backup"])

    def test_corrupted_backup_is_rejected_and_original_database_untouched(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        db = root / "history.db"
        backups = root / "backups"
        s = HistoryStore(db)
        self.addCleanup(s.close)
        s.attempt("a", row())
        s.drain()
        s.close()
        good = create_backup(db, backups, now_ms=local_ms(2026, 3, 1, 10))
        before = db.read_bytes()
        bad = Path(good["path"])
        data = bytearray(bad.read_bytes())
        data[len(data) // 2] ^= 0xFF
        bad.write_bytes(bytes(data))
        with self.assertRaises(BackupError):
            verify_backup(str(bad))
        with self.assertRaises(BackupError):
            restore_backup(str(bad), db, backup_dir=backups)
        self.assertEqual(db.read_bytes(), before)
        self.assertFalse((root / "pre-restore").exists())

    def test_retention_keeps_newest_and_never_removes_foreign_files(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        db = root / "history.db"
        backups = root / "backups"
        s = HistoryStore(db)
        self.addCleanup(s.close)
        s.attempt("a", row())
        s.drain()
        s.close()
        backups.mkdir()
        stranger = backups / "mine.txt"
        stranger.write_text("keep", encoding="utf-8")
        names = []
        for minute in (0, 1, 2):
            made = create_backup(
                db, backups, now_ms=local_ms(2026, 3, 1, 10, minute), keep=2
            )
            names.append(Path(made["path"]).name)
        remaining = [b["path"] for b in list_backups(backups, verify=True)]
        self.assertEqual(len(remaining), 2)
        self.assertFalse((backups / names[0]).exists())
        self.assertFalse((backups / (names[0] + ".json")).exists())
        self.assertTrue((backups / names[2]).exists())
        self.assertEqual(stranger.read_text(encoding="utf-8"), "keep")

    def test_service_runs_once_for_missed_schedule_and_skips_unchanged_data(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        store = HistoryStore(root / "history.db")
        self.addCleanup(store.close)
        store.attempt("a", row())
        store.drain()
        settings = normalize_settings(
            {"backup_dir": str(root / "backups"), "backup_interval_min": 60, "backup_first_time": "00:00"}
        )
        service = BackupService(store, settings, start=False)
        now = local_ms(2026, 3, 1, 10, 30)
        service.next_at = now - 3 * 60 * 60 * 1000
        before = len(list(list_backups(root / "backups")))
        changed = service.tick(now)
        self.assertTrue(changed)
        self.assertEqual(len(list(list_backups(root / "backups"))), before + 1)
        self.assertGreater(service.next_at, now)
        self.assertTrue(Path(service.last_result["path"]).exists())
        # Next due time with the same data must not create another snapshot.
        service.next_at = now - 1000
        again = service.tick(now)
        self.assertFalse(again)
        self.assertEqual(len(list(list_backups(root / "backups"))), before + 1)
        self.assertGreater(service.next_at, now)

    def test_service_records_failure_and_keeps_going(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        store = HistoryStore(root / "history.db")
        self.addCleanup(store.close)
        store.attempt("a", row())
        store.drain()
        bogus = root / "history.db.bak"
        settings = normalize_settings({"backup_dir": str(bogus), "backup_interval_min": 60})
        # A directory path that cannot be created because a file occupies it.
        bogus.write_text("not a dir", encoding="utf-8")
        service = BackupService(store, settings, start=False)
        result = service.run_now(local_ms(2026, 3, 1, 10, 30))
        self.assertIsNotNone(result)
        self.assertFalse(service.last_ok)
        store.drain()
        self.assertTrue(any(a["kind"] == "backup_failed" for a in store.audit_events()))
        # Restoring the service to a working path should work after a failure.
        settings["backup_dir"] = str(root / "backups")
        service.reschedule(settings)
        result = service.run_now(local_ms(2026, 3, 1, 10, 31))
        self.assertTrue(service.last_ok)
        self.assertFalse(service.last_result["ok"] is False)


if __name__ == "__main__":
    unittest.main()
