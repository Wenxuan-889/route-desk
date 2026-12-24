"""History settings, verified SQLite snapshots, retention and restore."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from history import DB_VERSION, now_ms as _now_ms

BACKUP_FORMAT = "routedesk-history-backup"
MANIFEST_VERSION = 1

DEFAULT_SETTINGS = {
    "backup_enabled": True,
    "backup_interval_min": 60,
    "backup_first_time": "00:00",
    "backup_dir": "",
    "backup_keep": 0,
    "detail_retention_days": 0,
    "log": True,
    "egress_enabled": True,
    "egress_interval_min": 30,
}


class BackupError(RuntimeError):
    pass


def default_home():
    local = os.environ.get("LOCALAPPDATA")
    return (Path(local) / "RouteDesk") if local else (Path.home() / ".routedesk")


def _bool_setting(data, key, default):
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise ValueError("%s 应为开关值" % key)
    return value


def _int_setting(data, key, default, low, high, label):
    try:
        value = int(data.get(key, default))
    except (TypeError, ValueError):
        raise ValueError("%s应为整数" % label)
    if not low <= value <= high:
        raise ValueError("%s应在 %s 至 %s 之间" % (label, low, high))
    return value


def normalize_settings(data):
    if not isinstance(data, dict):
        raise ValueError("数据设置格式无效")
    result = dict(DEFAULT_SETTINGS)
    result["backup_enabled"] = _bool_setting(data, "backup_enabled", True)
    result["backup_interval_min"] = _int_setting(
        data, "backup_interval_min", 60, 15, 10080, "备份间隔"
    )
    result["backup_keep"] = _int_setting(data, "backup_keep", 0, 0, 100000, "保留份数")
    result["detail_retention_days"] = _int_setting(
        data, "detail_retention_days", 0, 0, 36500, "明细保留天数"
    )
    result["log"] = _bool_setting(data, "log", True)
    result["egress_enabled"] = _bool_setting(data, "egress_enabled", True)
    result["egress_interval_min"] = _int_setting(
        data, "egress_interval_min", 30, 10, 1440, "出口探测间隔"
    )
    first = str(data.get("backup_first_time", "00:00")).strip()
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", first):
        raise ValueError("首次备份时刻应使用 HH:MM 格式")
    result["backup_first_time"] = first
    directory = data.get("backup_dir", "")
    if directory is None:
        directory = ""
    if not isinstance(directory, str) or "\x00" in directory:
        raise ValueError("备份目录无效")
    result["backup_dir"] = directory.strip()
    return result


def load_settings(path):
    path = Path(path)
    if not path.exists():
        return dict(DEFAULT_SETTINGS)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError("无法读取数据设置：%s" % exc)
    return normalize_settings(data)


def save_settings(path, data):
    path = Path(path)
    value = normalize_settings(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return value


def resolve_backup_dir(settings, home=None):
    raw = str((settings or {}).get("backup_dir") or "").strip()
    if raw:
        return Path(os.path.expandvars(os.path.expanduser(raw))).resolve()
    root = Path(home) if home is not None else default_home()
    return (root / "backups").resolve()


def next_backup_ms(now_ms_value, settings):
    """Next schedule time from today's HH:MM anchor; future validity is clock based."""
    now_value = int(now_ms_value)
    local_dt = datetime.fromtimestamp(now_value / 1000.0)
    hour, minute = (int(x) for x in str(settings.get("backup_first_time", "00:00")).split(":"))
    anchor = local_dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
    anchor_ms = int(anchor.timestamp() * 1000)
    if anchor_ms >= now_value:
        return anchor_ms
    interval = int(settings.get("backup_interval_min", 60)) * 60_000
    steps = (now_value - anchor_ms) // interval + 1
    return anchor_ms + steps * interval


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _db_counts(path, integrity=True):
    con = sqlite3.connect(str(path), timeout=5.0)
    try:
        if integrity:
            result = con.execute("PRAGMA integrity_check").fetchone()
            if not result or str(result[0]).lower() != "ok":
                raise BackupError("SQLite完整性检查失败")
        version = int(con.execute("PRAGMA user_version").fetchone()[0])
        counts = {}
        for table in ("connections", "audit_log", "route_exits"):
            try:
                counts[table] = int(con.execute("SELECT COUNT(*) FROM " + table).fetchone()[0])
            except sqlite3.Error:
                counts[table] = 0
        return version, counts
    finally:
        con.close()


def verify_backup(backup_path):
    path = Path(backup_path)
    manifest_path = Path(str(path) + ".json")
    if not path.is_file():
        raise BackupError("备份文件不存在")
    if not manifest_path.is_file():
        raise BackupError("备份清单不存在")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupError("备份清单无法读取：%s" % exc)
    if manifest.get("format") != BACKUP_FORMAT:
        raise BackupError("不是RouteDesk历史备份")
    if manifest.get("filename") != path.name:
        raise BackupError("备份文件名与清单不一致")
    if path.stat().st_size != int(manifest.get("size_bytes", -1)):
        raise BackupError("备份文件大小与清单不一致")
    if _sha256(path) != manifest.get("sha256"):
        raise BackupError("备份文件哈希不一致，文件可能已损坏")
    try:
        version, counts = _db_counts(path, integrity=True)
    except sqlite3.Error as exc:
        raise BackupError("备份数据库无法读取：%s" % exc)
    if version > DB_VERSION:
        raise BackupError("备份来自更新版本，当前程序无法恢复")
    if version != int(manifest.get("schema_version", -1)):
        raise BackupError("备份数据库版本与清单不一致")
    for key, table in (
        ("event_count", "connections"),
        ("audit_count", "audit_log"),
        ("route_exit_count", "route_exits"),
    ):
        if int(manifest.get(key, -1)) != counts[table]:
            raise BackupError("备份记录条数与清单不一致")
    manifest["verified"] = True
    manifest["path"] = str(path)
    manifest["manifest_path"] = str(manifest_path)
    return manifest


def list_backups(backup_dir, verify=False):
    directory = Path(backup_dir)
    if not directory.is_dir():
        return []
    result = []
    for path in directory.glob("*.rdbak"):
        manifest_path = Path(str(path) + ".json")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest.get("format") != BACKUP_FORMAT:
                continue
        except (OSError, ValueError):
            continue
        item = dict(manifest)
        item["path"] = str(path)
        item["manifest_path"] = str(manifest_path)
        if verify:
            try:
                item = verify_backup(path)
            except BackupError:
                continue
        else:
            item["verified"] = None
        result.append(item)
    result.sort(key=lambda x: (int(x.get("created_at", 0)), x.get("filename", "")), reverse=True)
    return result


def prune_backups(backup_dir, keep):
    if int(keep) <= 0:
        return []
    valid = list_backups(backup_dir, verify=True)
    removed = []
    for item in valid[int(keep) :]:
        path = Path(item["path"])
        manifest_path = Path(item["manifest_path"])
        try:
            if path.is_file():
                path.unlink()
            if manifest_path.is_file():
                manifest_path.unlink()
            removed.append(str(path))
        except OSError:
            pass
    return removed


def create_backup(history_path, backup_dir, now_ms=None, keep=0, app_version="3.0"):
    source = Path(history_path)
    directory = Path(backup_dir)
    if not source.is_file():
        raise BackupError("历史数据库不存在")
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BackupError("无法创建备份目录：%s" % exc)
    if not directory.is_dir():
        raise BackupError("备份路径不是目录")
    stamp_ms = int(now_ms if now_ms is not None else _now_ms())
    stamp = datetime.fromtimestamp(stamp_ms / 1000.0).strftime("%Y%m%d-%H%M%S")
    final = directory / ("routedesk-history-%s.rdbak" % stamp)
    suffix = 1
    while final.exists() or Path(str(final) + ".json").exists():
        final = directory / ("routedesk-history-%s-%d.rdbak" % (stamp, suffix))
        suffix += 1
    temp = directory / (".routedesk-snapshot-%s.tmp" % uuid.uuid4().hex)
    manifest_tmp = directory / (".routedesk-manifest-%s.tmp" % uuid.uuid4().hex)
    final_manifest = Path(str(final) + ".json")
    try:
        source_con = sqlite3.connect(str(source), timeout=5.0)
        dest_con = sqlite3.connect(str(temp), isolation_level=None)
        try:
            source_con.backup(dest_con)
            dest_con.execute("PRAGMA journal_mode=DELETE")
        finally:
            dest_con.close()
            source_con.close()
        version, counts = _db_counts(temp, integrity=True)
        manifest = {
            "format": BACKUP_FORMAT,
            "manifest_version": MANIFEST_VERSION,
            "filename": final.name,
            "created_at": stamp_ms,
            "app_version": str(app_version),
            "schema_version": version,
            "event_count": counts["connections"],
            "audit_count": counts["audit_log"],
            "route_exit_count": counts["route_exits"],
            "size_bytes": temp.stat().st_size,
            "sha256": _sha256(temp),
        }
        os.replace(temp, final)
        manifest_tmp.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(manifest_tmp, final_manifest)
    except Exception as exc:
        for leftover in (temp, manifest_tmp):
            try:
                if leftover.exists():
                    leftover.unlink()
            except OSError:
                pass
        if isinstance(exc, BackupError):
            raise
        raise BackupError("生成备份失败：%s" % exc)
    pruned = prune_backups(directory, keep) if int(keep or 0) > 0 else []
    result = dict(manifest)
    result.update(
        {
            "path": str(final),
            "manifest_path": str(final_manifest),
            "verified": True,
            "pruned": pruned,
        }
    )
    return result


def restore_backup(backup_path, history_path, backup_dir=None):
    """Restore only while the application has closed its HistoryStore connections."""
    backup = Path(backup_path)
    history = Path(history_path)
    manifest = verify_backup(backup)
    if backup_dir is not None:
        safety_dir = Path(backup_dir) / "pre-restore"
    else:
        safety_dir = history.parent / "pre-restore"
    history.parent.mkdir(parents=True, exist_ok=True)
    safety = None
    if history.exists():
        try:
            safety = create_backup(
                history,
                safety_dir,
                now_ms=_now_ms(),
                keep=0,
                app_version=manifest.get("app_version", "3.0"),
            )
        except BackupError as exc:
            raise BackupError("恢复前无法保存当前历史：%s" % exc)
    restore_tmp = history.with_name(history.name + "." + uuid.uuid4().hex + ".restore")
    rollback = history.with_name(history.name + "." + uuid.uuid4().hex + ".rollback")
    rollback_ready = False
    try:
        shutil.copy2(backup, restore_tmp)
        _check_against_manifest(restore_tmp, manifest)
        if history.exists():
            shutil.copy2(history, rollback)
            rollback_ready = True
        # A WAL that belongs to the old database must never be paired with the
        # restored file.  Keep it in the pre-restore directory rather than
        # deleting it outright.
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(history) + suffix)
            if sidecar.exists():
                safety_dir.mkdir(parents=True, exist_ok=True)
                target = safety_dir / (
                    history.name + suffix + ".pre-restore-" + uuid.uuid4().hex[:8]
                )
                os.replace(sidecar, target)
        os.replace(restore_tmp, history)
        _check_against_manifest(history, manifest)
    except Exception as exc:
        if restore_tmp.exists():
            try:
                restore_tmp.unlink()
            except OSError:
                pass
        if rollback_ready and history.exists():
            try:
                os.replace(rollback, history)
                rollback_ready = False
            except OSError:
                pass
        if isinstance(exc, BackupError):
            raise
        raise BackupError("恢复历史备份失败：%s" % exc)
    finally:
        if rollback_ready and rollback.exists():
            try:
                rollback.unlink()
            except OSError:
                pass
    return {
        "manifest": manifest,
        "safety_backup": safety["path"] if safety else None,
        "restored": str(history),
    }


def _check_against_manifest(path, manifest):
    try:
        version, counts = _db_counts(path, integrity=True)
    except sqlite3.Error as exc:
        raise BackupError("恢复后的数据库无法读取：%s" % exc)
    if version != int(manifest.get("schema_version", -1)):
        raise BackupError("恢复后的数据库版本不符合清单")
    if counts["connections"] != int(manifest.get("event_count", -1)):
        raise BackupError("恢复后的连接条数不符合清单")
    if counts["audit_log"] != int(manifest.get("audit_count", -1)):
        raise BackupError("恢复后的审计条数不符合清单")


class BackupService:
    """Owns periodic snapshots inside the running app, including tray-only use."""

    def __init__(
        self,
        store,
        settings,
        app_version="3.0",
        start=True,
        on_change=None,
    ):
        self.store = store
        self.settings = normalize_settings(settings)
        self.app_version = str(app_version)
        self.on_change = on_change
        self.backup_dir = resolve_backup_dir(self.settings, self.store.path.parent)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self.busy = False
        self.last_error = ""
        self.last_ok = None
        self.last_result = None
        self.next_at = None
        self._arm(_now_ms())
        self._maybe_catch_up_on_start()
        if start:
            self.start()

    def _arm(self, now):
        if self.settings.get("backup_enabled"):
            self.next_at = next_backup_ms(now, self.settings)
        else:
            self.next_at = None

    def _maybe_catch_up_on_start(self):
        if not self.settings.get("backup_enabled"):
            return
        last_at = self.store.get_meta("last_backup_at")
        if not last_at:
            return
        try:
            last_at = int(last_at)
        except (TypeError, ValueError):
            return
        last_sig = self.store.get_meta("backup_signature")
        if _now_ms() - last_at >= int(self.settings["backup_interval_min"]) * 60_000:
            if self._current_signature() != last_sig:
                self.next_at = _now_ms()

    def reschedule(self, settings):
        with self._lock:
            self.settings = normalize_settings(settings)
            self.backup_dir = resolve_backup_dir(self.settings, self.store.path.parent)
            self._arm(_now_ms())
        self._wake.set()

    def _current_signature(self):
        con = self.store._read_con()
        try:
            conn_row = con.execute(
                "SELECT COUNT(*), COALESCE(MAX(id),0), "
                "COALESCE(SUM(bytes_up),0), COALESCE(SUM(bytes_down),0), "
                "COALESCE(MAX(state),'') FROM connections"
            ).fetchone()
            audit_row = con.execute(
                "SELECT COUNT(*), COALESCE(MAX(id),0) FROM audit_log "
                "WHERE kind NOT IN ('backup_succeeded','backup_failed','backup_pruned')"
            ).fetchone()
            exits_row = con.execute(
                "SELECT COUNT(*), COALESCE(MAX(updated_at),0) FROM route_exits"
            ).fetchone()
            floor_row = con.execute(
                "SELECT value FROM meta WHERE key='display_floor_id'"
            ).fetchone()
            return json.dumps(
                [
                    list(conn_row),
                    list(audit_row),
                    list(exits_row),
                    floor_row[0] if floor_row else "0",
                ],
                separators=(",", ":"),
            )
        finally:
            con.close()

    def run_now(self, now_ms=None):
        at = int(now_ms if now_ms is not None else _now_ms())
        with self._lock:
            signature = self._current_signature()
            try:
                made = create_backup(
                    self.store.path,
                    self.backup_dir,
                    now_ms=at,
                    keep=self.settings.get("backup_keep", 0),
                    app_version=self.app_version,
                )
                self.last_ok = True
                self.last_error = ""
                result = {"ok": True}
                result.update(made)
                self.store.set_meta("last_backup_at", str(at))
                self.store.set_meta("backup_signature", signature)
                self.store.audit(
                    "backup_succeeded",
                    path=made["path"],
                    sha256=made["sha256"],
                    events=made["event_count"],
                )
            except Exception as exc:
                self.last_ok = False
                self.last_error = str(exc)
                result = {"ok": False, "error": self.last_error, "at": at}
                self.store.audit("backup_failed", error=self.last_error)
            self.last_result = result
            try:
                self.store.drain(5.0)
            except Exception:
                pass
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass
        return result

    def tick(self, now_ms=None):
        at = int(now_ms if now_ms is not None else _now_ms())
        with self._lock:
            if not self.settings.get("backup_enabled") or self.next_at is None:
                return False
            if at < self.next_at:
                return False
            ran = False
            last_at = self.store.get_meta("last_backup_at")
            last_sig = self.store.get_meta("backup_signature")
            signature = self._current_signature()
            if not last_at or last_sig != signature:
                self.run_now(now_ms=at)
                ran = True
            interval = int(self.settings["backup_interval_min"]) * 60_000
            steps = max(1, (at - self.next_at) // interval + 1)
            self.next_at = self.next_at + steps * interval
            return ran

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="RouteDesk-BackupService", daemon=True
        )
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(3.0)
            self._thread = None

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as exc:
                self.last_error = str(exc)[:500]
            with self._lock:
                target = self.next_at
            if target is None:
                wait = 10.0
            else:
                wait = max(0.2, min(30.0, (target - _now_ms()) / 1000.0))
            self._wake.wait(wait)
            self._wake.clear()
