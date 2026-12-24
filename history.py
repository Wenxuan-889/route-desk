"""Persistent history, audit and route-exit snapshots for RouteDesk.

The Router runs on worker threads, so it never writes SQLite directly: it submits
small immutable commands to one writer thread.  Readers use their own short-lived
connections.  WAL lets charts and backups read a consistent database while new
connections are still being recorded.
"""

from __future__ import annotations

import json
import queue
import sqlite3
import threading
import time
import uuid
from pathlib import Path

DB_VERSION = 2

DEFAULTS = {
    "source_process": "未识别",
    "source_pid": None,
    "source_services": [],
    "source_ip": "",
    "source_port": None,
    "matched_rule": "",
    "route_action": "直连",
    "route_name": "直连",
    "route_kind": "direct",
    "route_fingerprint": "direct",
    "outcome": "established",
    "error_text": "",
    "close_reason": "",
    "bytes_up": 0,
    "bytes_down": 0,
    "target_ips": [],
    "geo_country_code": "",
    "geo_region": "",
    "geo_city": "",
    "geo_method": "none",
    "geo_status": "pending",
    "geo_region_label": "解析中",
    "geo_db_version": "",
    "exit_ip": "",
    "exit_country_code": "",
    "exit_region": "",
    "exit_city": "",
    "exit_region_label": "未探测",
    "exit_probed_at": None,
    "exit_status": "unknown",
    "exit_provider": "",
    "ended_at": None,
    "connect_ms": None,
}

GEO_FIELDS = (
    "target_ips",
    "geo_country_code",
    "geo_region",
    "geo_city",
    "geo_method",
    "geo_status",
    "geo_region_label",
    "geo_db_version",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS connections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_key TEXT NOT NULL UNIQUE,
    session_id TEXT NOT NULL,
    state TEXT NOT NULL,
    started_at INTEGER NOT NULL,
    ended_at INTEGER,
    connect_ms INTEGER,
    source_process TEXT NOT NULL DEFAULT '未识别',
    source_pid INTEGER,
    source_services TEXT NOT NULL DEFAULT '[]',
    source_ip TEXT NOT NULL DEFAULT '',
    source_port INTEGER,
    target_host TEXT NOT NULL,
    target_port INTEGER NOT NULL,
    matched_rule TEXT NOT NULL DEFAULT '',
    route_action TEXT NOT NULL DEFAULT '',
    route_name TEXT NOT NULL DEFAULT '',
    route_kind TEXT NOT NULL DEFAULT '',
    route_fingerprint TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL,
    error_text TEXT NOT NULL DEFAULT '',
    close_reason TEXT NOT NULL DEFAULT '',
    bytes_up INTEGER NOT NULL DEFAULT 0,
    bytes_down INTEGER NOT NULL DEFAULT 0,
    target_ips TEXT NOT NULL DEFAULT '[]',
    geo_country_code TEXT NOT NULL DEFAULT '',
    geo_region TEXT NOT NULL DEFAULT '',
    geo_city TEXT NOT NULL DEFAULT '',
    geo_method TEXT NOT NULL DEFAULT 'none',
    geo_status TEXT NOT NULL DEFAULT 'pending',
    geo_region_label TEXT NOT NULL DEFAULT '未解析',
    geo_db_version TEXT NOT NULL DEFAULT '',
    exit_ip TEXT NOT NULL DEFAULT '',
    exit_country_code TEXT NOT NULL DEFAULT '',
    exit_region TEXT NOT NULL DEFAULT '',
    exit_city TEXT NOT NULL DEFAULT '',
    exit_region_label TEXT NOT NULL DEFAULT '未探测',
    exit_probed_at INTEGER,
    exit_status TEXT NOT NULL DEFAULT 'unknown',
    exit_provider TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_connections_started
    ON connections(started_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_connections_outcome
    ON connections(outcome, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_connections_route
    ON connections(route_name, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_connections_app
    ON connections(source_process, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_connections_geo
    ON connections(geo_region_label, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_connections_exit
    ON connections(exit_region_label, started_at DESC);

CREATE TABLE IF NOT EXISTS route_exits (
    fingerprint TEXT PRIMARY KEY,
    route_name TEXT NOT NULL DEFAULT '',
    route_kind TEXT NOT NULL DEFAULT '',
    exit_status TEXT NOT NULL DEFAULT 'unknown',
    exit_ip TEXT NOT NULL DEFAULT '',
    exit_country_code TEXT NOT NULL DEFAULT '',
    exit_region TEXT NOT NULL DEFAULT '',
    exit_city TEXT NOT NULL DEFAULT '',
    exit_region_label TEXT NOT NULL DEFAULT '',
    exit_probed_at INTEGER,
    exit_provider TEXT NOT NULL DEFAULT '',
    error_text TEXT NOT NULL DEFAULT '',
    updated_at INTEGER,
    last_ok_ip TEXT NOT NULL DEFAULT '',
    last_ok_country_code TEXT NOT NULL DEFAULT '',
    last_ok_region TEXT NOT NULL DEFAULT '',
    last_ok_city TEXT NOT NULL DEFAULT '',
    last_ok_region_label TEXT NOT NULL DEFAULT '',
    last_ok_at INTEGER,
    last_ok_provider TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(at DESC, id DESC);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

CONNECTION_COLUMNS = (
    "event_key",
    "session_id",
    "state",
    "started_at",
    "ended_at",
    "connect_ms",
    "source_process",
    "source_pid",
    "source_services",
    "source_ip",
    "source_port",
    "target_host",
    "target_port",
    "matched_rule",
    "route_action",
    "route_name",
    "route_kind",
    "route_fingerprint",
    "outcome",
    "error_text",
    "close_reason",
    "bytes_up",
    "bytes_down",
    "target_ips",
    "geo_country_code",
    "geo_region",
    "geo_city",
    "geo_method",
    "geo_status",
    "geo_region_label",
    "geo_db_version",
    "exit_ip",
    "exit_country_code",
    "exit_region",
    "exit_city",
    "exit_region_label",
    "exit_probed_at",
    "exit_status",
    "exit_provider",
)

EXIT_COLUMNS = (
    "fingerprint",
    "route_name",
    "route_kind",
    "exit_status",
    "exit_ip",
    "exit_country_code",
    "exit_region",
    "exit_city",
    "exit_region_label",
    "exit_probed_at",
    "exit_provider",
    "error_text",
    "updated_at",
    "last_ok_ip",
    "last_ok_country_code",
    "last_ok_region",
    "last_ok_city",
    "last_ok_region_label",
    "last_ok_at",
    "last_ok_provider",
)

DEFAULT_EXIT = {
    "exit_status": "unknown",
    "exit_region_label": "未探测",
    "exit_ip": "",
    "exit_country_code": "",
    "exit_region": "",
    "exit_city": "",
    "exit_probed_at": None,
    "exit_provider": "",
}


def now_ms():
    return int(time.time() * 1000)


def _json_list(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


def _safe_text(value):
    return "" if value is None else str(value)


def _escape_like(text):
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class HistoryStore:
    """Owns one writer thread and exposes thread-safe reads and enqueue-only writes."""

    def __init__(self, path, session_id=None, on_change=None):
        self.path = Path(path)
        self.session_id = session_id or uuid.uuid4().hex
        self.on_change = on_change
        self.last_error = ""
        self._queue = queue.Queue()
        self._exit_lock = threading.Lock()
        self._exit_rows = {}
        self._exit_cache = {}
        self._closed = False
        self._close_lock = threading.Lock()
        self._initialize()
        self._thread = threading.Thread(
            target=self._writer_loop, name="RouteDesk-HistoryWriter", daemon=True
        )
        self._thread.start()

    # ---------- setup and writer ----------

    def _connect(self, writer=False):
        con = sqlite3.connect(str(self.path), timeout=5.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=5000")
        if writer:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=FULL")
            con.execute("PRAGMA foreign_keys=ON")
        return con

    def _initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = self._connect(writer=True)
        try:
            version = con.execute("PRAGMA user_version").fetchone()[0]
            if version > DB_VERSION:
                raise RuntimeError("历史数据库来自更新版本的 RouteDesk，无法打开")
            if version == 0:
                con.executescript(SCHEMA)
                con.execute("PRAGMA user_version=%d" % DB_VERSION)
            elif version < DB_VERSION:
                self._migrate(con, version)
            con.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES('display_floor_id', '0')"
            )
            now = now_ms()
            con.execute(
                "UPDATE connections SET state='interrupted', "
                "ended_at=COALESCE(ended_at, ?), "
                "close_reason=CASE WHEN close_reason='' "
                "THEN '程序上次异常退出，连接未正常结束' ELSE close_reason END "
                "WHERE state='active'",
                (now,),
            )
            con.commit()
            for row in con.execute("SELECT * FROM route_exits"):
                self._remember_exit_row(dict(row), persist=False)
        finally:
            con.close()

    @staticmethod
    def _migrate(con, version):
        if version < 2:
            columns = {
                row[1] for row in con.execute("PRAGMA table_info(connections)")
            }
            if "source_services" not in columns:
                con.execute(
                    "ALTER TABLE connections ADD COLUMN "
                    "source_services TEXT NOT NULL DEFAULT '[]'"
                )
        if version < DB_VERSION:
            con.execute("PRAGMA user_version=%d" % DB_VERSION)

    def _record_row(self, event_key, session_id, state, record):
        row = dict(DEFAULTS)
        row.update(record or {})
        row["event_key"] = str(event_key)
        row["session_id"] = session_id or self.session_id
        row["state"] = state
        if not row.get("started_at"):
            row["started_at"] = now_ms()
        row["target_host"] = _safe_text(row.get("target_host"))
        row["target_port"] = int(row.get("target_port") or 0)
        if row.get("target_ips") is not None and not isinstance(
            row.get("target_ips"), str
        ):
            row["target_ips"] = json.dumps(
                _json_list(row["target_ips"]), ensure_ascii=False
            )
        services = row.get("source_services")
        if isinstance(services, str):
            try:
                services = json.loads(services)
            except ValueError:
                services = []
        if not isinstance(services, list):
            services = []
        clean = []
        for item in services:
            if isinstance(item, dict) and item.get("name"):
                clean.append(
                    {
                        "name": str(item["name"]),
                        "display": str(item.get("display") or item["name"]),
                    }
                )
            elif isinstance(item, str) and item:
                clean.append({"name": item, "display": item})
        if (
            not clean
            and str(row.get("source_process") or "").casefold() == "svchost.exe"
            and row.get("source_pid")
        ):
            try:
                import win_services

                clean = win_services.services_for_pid(row["source_pid"])
            except Exception:
                clean = []
        row["source_services"] = json.dumps(clean, ensure_ascii=False)
        return tuple(row.get(col) for col in CONNECTION_COLUMNS)

    def _submit(self, command, *args):
        if self._closed:
            return False
        self._queue.put((command, args))
        return True

    def _writer_loop(self):
        con = self._connect(writer=True)
        dirty = False
        try:
            while True:
                command, args = self._queue.get()
                if command == "_drain":
                    if dirty:
                        con.commit()
                        dirty = False
                    args[0].set()
                    self._notify()
                    continue
                if command == "_stop":
                    if dirty:
                        con.commit()
                    break
                try:
                    self._apply(con, command, args)
                    dirty = True
                except Exception as exc:
                    con.rollback()
                    dirty = False
                    self.last_error = str(exc)[:500]
                if self._queue.empty():
                    if dirty:
                        con.commit()
                        dirty = False
                    self._notify()
        finally:
            try:
                con.close()
            except Exception:
                pass

    def _notify(self):
        callback = self.on_change
        if callback:
            try:
                callback()
            except Exception:
                pass

    def _apply(self, con, command, args):
        if command == "opened":
            values = self._record_row(*args[:3], args[3])
            # opened() always records an established, live connection.
            mutable = list(values)
            mutable[CONNECTION_COLUMNS.index("outcome")] = "established"
            mutable[CONNECTION_COLUMNS.index("ended_at")] = None
            mutable[CONNECTION_COLUMNS.index("close_reason")] = ""
            self._insert_connection(con, tuple(mutable))
        elif command == "attempt":
            values = self._record_row(*args[:3], args[3])
            self._insert_connection(con, values)
        elif command == "progress":
            event_key, up, down = args
            con.execute(
                "UPDATE connections SET bytes_up=?, bytes_down=? "
                "WHERE event_key=? AND state='active'",
                (max(0, int(up)), max(0, int(down)), event_key),
            )
        elif command == "finished":
            event_key, up, down, close_reason, connect_ms, ended_at = args
            con.execute(
                "UPDATE connections SET state='completed', bytes_up=?, bytes_down=?, "
                "close_reason=?, connect_ms=COALESCE(?, connect_ms), "
                "ended_at=COALESCE(?, ended_at) WHERE event_key=? AND state='active'",
                (
                    max(0, int(up)),
                    max(0, int(down)),
                    _safe_text(close_reason)[:512],
                    connect_ms,
                    ended_at,
                    event_key,
                ),
            )
        elif command == "geo":
            event_key, fields = args
            allowed = [k for k in fields if k in GEO_FIELDS]
            if not allowed:
                return
            vals = []
            for key in allowed:
                val = fields[key]
                if key == "target_ips":
                    val = json.dumps(_json_list(val), ensure_ascii=False)
                vals.append(val)
            vals.append(event_key)
            con.execute(
                "UPDATE connections SET "
                + ", ".join("%s=?" % k for k in allowed)
                + " WHERE event_key=?",
                vals,
            )
        elif command == "exit":
            row = args[0]
            cols = EXIT_COLUMNS
            updates = ", ".join("%s=excluded.%s" % (k, k) for k in cols[1:])
            con.execute(
                "INSERT INTO route_exits("
                + ",".join(cols)
                + ") VALUES("
                + ",".join("?" for _ in cols)
                + ") ON CONFLICT(fingerprint) DO UPDATE SET "
                + updates,
                tuple(row.get(k) for k in cols),
            )
        elif command == "clear":
            floor = con.execute(
                "SELECT COALESCE(MAX(id), 0) FROM connections"
            ).fetchone()[0]
            con.execute(
                "INSERT INTO meta(key,value) VALUES('display_floor_id',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(floor),),
            )
            self._audit(con, "display_cleared", {"floor": floor})
        elif command == "audit":
            kind, detail = args
            self._audit(con, kind, detail)
        elif command == "set_meta":
            key, value = args
            con.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(key), str(value)),
            )
        else:
            raise ValueError("unknown history command: %s" % command)

    @staticmethod
    def _insert_connection(con, values):
        con.execute(
            "INSERT INTO connections("
            + ",".join(CONNECTION_COLUMNS)
            + ") VALUES("
            + ",".join("?" for _ in CONNECTION_COLUMNS)
            + ")",
            values,
        )

    @staticmethod
    def _audit(con, kind, detail):
        con.execute(
            "INSERT INTO audit_log(at, kind, detail) VALUES(?,?,?)",
            (now_ms(), str(kind), json.dumps(detail or {}, ensure_ascii=False)),
        )

    # ---------- write API used by Router / workers / UI ----------

    def opened(self, event_key, record):
        return self._submit("opened", str(event_key), self.session_id, "active", record)

    def attempt(self, event_key, record):
        rec = dict(record or {})
        rec.setdefault("ended_at", rec.get("started_at") or now_ms())
        rec.setdefault("close_reason", "")
        return self._submit(
            "attempt", str(event_key), self.session_id, "completed", rec
        )

    def progress(self, event_key, bytes_up, bytes_down):
        return self._submit(
            "progress", str(event_key), max(0, int(bytes_up)), max(0, int(bytes_down))
        )

    def finished(
        self,
        event_key,
        bytes_up=0,
        bytes_down=0,
        close_reason="",
        connect_ms=None,
        ended_at=None,
    ):
        return self._submit(
            "finished",
            str(event_key),
            max(0, int(bytes_up)),
            max(0, int(bytes_down)),
            close_reason,
            connect_ms,
            ended_at or now_ms(),
        )

    def update_geo(self, event_key, **fields):
        return self._submit("geo", str(event_key), fields)

    def audit(self, kind, **detail):
        return self._submit("audit", str(kind), detail)

    def set_meta(self, key, value):
        return self._submit("set_meta", str(key), str(value))

    def clear_display(self):
        return self._submit("clear")

    def _remember_exit_row(self, row, persist=False):
        """Update the in-memory exit cache; caller holds _exit_lock."""
        fp = row.get("fingerprint", "")
        if not fp:
            return
        self._exit_rows[fp] = dict(row)
        if row.get("last_ok_at"):
            self._exit_cache[fp] = {
                "exit_status": "ok",
                "exit_ip": row.get("last_ok_ip", ""),
                "exit_country_code": row.get("last_ok_country_code", ""),
                "exit_region": row.get("last_ok_region", ""),
                "exit_city": row.get("last_ok_city", ""),
                "exit_region_label": row.get("last_ok_region_label", ""),
                "exit_probed_at": row.get("last_ok_at"),
                "exit_provider": row.get("last_ok_provider", ""),
            }
        elif row.get("exit_status") == "failed":
            self._exit_cache[fp] = dict(
                DEFAULT_EXIT,
                exit_status="failed",
                exit_region_label="探测失败",
            )

    def record_exit(
        self,
        fingerprint,
        route_name,
        route_kind,
        *,
        ok,
        ip="",
        country_code="",
        region="",
        city="",
        region_label="",
        provider="",
        error="",
        probed_at=None,
    ):
        fp = str(fingerprint or "direct")
        at = int(probed_at or now_ms())
        with self._exit_lock:
            row = dict(self._exit_rows.get(fp, {}))
            row.update(
                fingerprint=fp,
                route_name=route_name or row.get("route_name", ""),
                route_kind=route_kind or row.get("route_kind", ""),
                updated_at=now_ms(),
            )
            if ok:
                row.update(
                    exit_status="ok",
                    exit_ip=str(ip or ""),
                    exit_country_code=str(country_code or ""),
                    exit_region=str(region or ""),
                    exit_city=str(city or ""),
                    exit_region_label=str(region_label or country_code or "未知"),
                    exit_probed_at=at,
                    exit_provider=str(provider or ""),
                    error_text="",
                    last_ok_ip=str(ip or ""),
                    last_ok_country_code=str(country_code or ""),
                    last_ok_region=str(region or ""),
                    last_ok_city=str(city or ""),
                    last_ok_region_label=str(region_label or country_code or "未知"),
                    last_ok_at=at,
                    last_ok_provider=str(provider or ""),
                )
            else:
                row.update(exit_status="failed", error_text=str(error or "出口探测失败")[:300])
            full = {key: row.get(key, "") for key in EXIT_COLUMNS}
            for key in EXIT_COLUMNS:
                if full[key] is None and key not in (
                    "exit_probed_at",
                    "updated_at",
                    "last_ok_at",
                ):
                    full[key] = ""
            self._remember_exit_row(full, persist=True)
        self._submit("exit", full)
        return dict(self._exit_cache.get(fp, DEFAULT_EXIT))

    def exit_snapshot(self, fingerprint):
        with self._exit_lock:
            return dict(self._exit_cache.get(str(fingerprint or ""), DEFAULT_EXIT))

    # ---------- reads ----------

    def _read_con(self):
        con = sqlite3.connect(str(self.path), timeout=5.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=5000")
        return con

    def _floor(self, con):
        row = con.execute(
            "SELECT value FROM meta WHERE key='display_floor_id'"
        ).fetchone()
        try:
            return int(row[0]) if row else 0
        except (TypeError, ValueError):
            return 0

    def _where(self, filters, ignore_floor=False):
        filters = filters or {}
        where, params = [], []
        if not ignore_floor and not filters.get("include_hidden"):
            where.append("c.id > ?")
            params.append(self._floor_cached())
        if filters.get("from_ms") is not None:
            where.append("c.started_at >= ?")
            params.append(int(filters["from_ms"]))
        if filters.get("to_ms") is not None:
            where.append("c.started_at < ?")
            params.append(int(filters["to_ms"]))
        cat = filters.get("category")
        if cat not in (None, "", "all"):
            cat = int(cat)
            if cat == 0:
                where.append("c.outcome='established' AND c.route_kind='direct'")
            elif cat == 1:
                where.append("c.outcome='established' AND c.route_kind<>'direct'")
            elif cat == 2:
                where.append("c.outcome='rejected'")
            elif cat == 3:
                where.append("c.outcome='failed'")
        for key, col in (
            ("source_process", "c.source_process"),
            ("route_name", "c.route_name"),
            ("target_region", "c.geo_region_label"),
            ("exit_region", "c.exit_region_label"),
            ("state", "c.state"),
        ):
            val = filters.get(key)
            if val not in (None, ""):
                where.append("%s=?" % col)
                params.append(str(val))
        q = _safe_text(filters.get("q")).strip()
        if q:
            needle = "%" + _escape_like(q) + "%"
            fields = (
                "c.target_host",
                "c.source_process",
                "c.source_services",
                "c.matched_rule",
                "c.error_text",
                "c.route_name",
                "c.geo_region_label",
                "c.geo_region",
                "c.geo_city",
                "c.exit_region_label",
                "c.exit_region",
                "c.exit_city",
            )
            where.append(
                "("
                + " OR ".join("%s LIKE ? ESCAPE '\\'" % col for col in fields)
                + ")"
            )
            params.extend([needle] * len(fields))
        return (" WHERE " + " AND ".join(where)) if where else "", params

    def _floor_cached(self):
        # Reading the tiny meta row is cheap and avoids stale caches after another
        # thread asks for clear_display().  No UI-thread writes happen here.
        con = self._read_con()
        try:
            return self._floor(con)
        finally:
            con.close()

    def query(self, filters=None, limit=500, offset=0):
        sql_where, params = self._where(filters)
        sql = (
            "SELECT c.* FROM connections c"
            + sql_where
            + " ORDER BY c.started_at DESC, c.id DESC"
        )
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params = [*params, int(limit), max(0, int(offset))]
        con = self._read_con()
        try:
            rows = []
            for r in con.execute(sql, params):
                d = dict(r)
                d["target_ips"] = _json_list(d.get("target_ips"))
                d["source_services"] = _json_list(d.get("source_services"))
                rows.append(d)
            return rows
        finally:
            con.close()

    def count(self, filters=None):
        sql_where, params = self._where(filters)
        con = self._read_con()
        try:
            return con.execute(
                "SELECT COUNT(*) FROM connections c" + sql_where, params
            ).fetchone()[0]
        finally:
            con.close()

    def totals(self, filters=None):
        """Aggregate counts and bytes regardless of the display floor."""
        f = dict(filters or {})
        f.pop("include_hidden", None)
        sql_where, params = self._where(f, ignore_floor=True)
        con = self._read_con()
        try:
            row = con.execute(
                "SELECT COUNT(*) AS total, "
                "COALESCE(SUM(CASE WHEN c.outcome='established' AND c.route_kind='direct' THEN 1 ELSE 0 END),0) AS direct_ok, "
                "COALESCE(SUM(CASE WHEN c.outcome='established' AND c.route_kind<>'direct' THEN 1 ELSE 0 END),0) AS route_ok, "
                "COALESCE(SUM(CASE WHEN c.outcome='rejected' THEN 1 ELSE 0 END),0) AS rejected, "
                "COALESCE(SUM(CASE WHEN c.outcome='failed' THEN 1 ELSE 0 END),0) AS failed, "
                "COALESCE(SUM(c.bytes_up),0) AS bytes_up, "
                "COALESCE(SUM(c.bytes_down),0) AS bytes_down "
                "FROM connections c" + sql_where,
                params,
            ).fetchone()
            d = dict(row)
            d["categories"] = [
                int(d["direct_ok"]),
                int(d["route_ok"]),
                int(d["rejected"]),
                int(d["failed"]),
            ]
            return d
        finally:
            con.close()

    def category_counts(self, filters=None):
        return self.totals(filters)["categories"]

    def trend_rows(self, filters=None):
        sql_where, params = self._where(filters, ignore_floor=True)
        con = self._read_con()
        try:
            rows = con.execute(
                "SELECT c.started_at, c.outcome, c.route_kind, c.bytes_up, c.bytes_down "
                "FROM connections c"
                + sql_where
                + " ORDER BY c.started_at",
                params,
            )
            return [dict(row) for row in rows]
        finally:
            con.close()

    def flow_groups(self, filters=None):
        sql_where, params = self._where(filters, ignore_floor=True)
        con = self._read_con()
        try:
            rows = con.execute(
                "SELECT c.source_process, c.route_name, c.exit_region_label, "
                "c.geo_region_label, c.outcome, c.route_kind, COUNT(*) AS count, "
                "COALESCE(SUM(c.bytes_up),0) AS bytes_up, "
                "COALESCE(SUM(c.bytes_down),0) AS bytes_down "
                "FROM connections c"
                + sql_where
                + " GROUP BY c.source_process, c.route_name, c.exit_region_label, "
                "c.geo_region_label, c.outcome, c.route_kind",
                params,
            )
            return [dict(row) for row in rows]
        finally:
            con.close()

    def region_groups(self, filters=None, field="target"):
        column = "c.exit_region_label" if field == "exit" else "c.geo_region_label"
        sql_where, params = self._where(filters, ignore_floor=True)
        con = self._read_con()
        try:
            rows = con.execute(
                "SELECT "
                + column
                + " AS label, c.outcome, c.route_kind, COUNT(*) AS count, "
                "COALESCE(SUM(c.bytes_up),0) AS bytes_up, "
                "COALESCE(SUM(c.bytes_down),0) AS bytes_down "
                "FROM connections c"
                + sql_where
                + " GROUP BY "
                + column
                + ", c.outcome, c.route_kind",
                params,
            )
            return [dict(row) for row in rows]
        finally:
            con.close()

    def time_bounds(self, filters=None):
        sql_where, params = self._where(filters, ignore_floor=True)
        con = self._read_con()
        try:
            row = con.execute(
                "SELECT MIN(c.started_at), MAX(c.started_at) FROM connections c"
                + sql_where,
                params,
            ).fetchone()
            return (row[0], row[1]) if row else (None, None)
        finally:
            con.close()

    def filter_options(self, limit=200):
        con = self._read_con()
        try:
            result = {}
            for key, column in (
                ("source_process", "source_process"),
                ("route_name", "route_name"),
                ("target_region", "geo_region_label"),
                ("exit_region", "exit_region_label"),
            ):
                rows = con.execute(
                    "SELECT DISTINCT "
                    + column
                    + " FROM connections WHERE "
                    + column
                    + " IS NOT NULL AND "
                    + column
                    + "<>'' ORDER BY "
                    + column
                    + " LIMIT ?",
                    (int(limit),),
                )
                result[key] = [row[0] for row in rows]
            return result
        finally:
            con.close()

    def pending_geo(self, limit=50):
        """Rows awaiting target-region enrichment, newest first."""
        con = self._read_con()
        try:
            rows = con.execute(
                "SELECT event_key, target_host, target_ips, geo_method, route_kind "
                "FROM connections WHERE geo_status='pending' "
                "ORDER BY id DESC LIMIT ?",
                (int(limit),),
            )
            result = []
            for row in rows:
                d = dict(row)
                d["target_ips"] = _json_list(d.get("target_ips"))
                result.append(d)
            return result
        finally:
            con.close()

    def get_display_floor(self):
        con = self._read_con()
        try:
            return self._floor(con)
        finally:
            con.close()

    def audit_events(self, kind=None, limit=200):
        con = self._read_con()
        try:
            if kind:
                rows = con.execute(
                    "SELECT * FROM audit_log WHERE kind=? ORDER BY id DESC LIMIT ?",
                    (kind, int(limit)),
                )
            else:
                rows = con.execute(
                    "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (int(limit),)
                )
            result = []
            for r in rows:
                d = dict(r)
                try:
                    d["detail"] = json.loads(d.get("detail") or "{}")
                except ValueError:
                    d["detail"] = {}
                result.append(d)
            return result
        finally:
            con.close()

    def get_route_exits(self):
        with self._exit_lock:
            return [dict(r) for r in self._exit_rows.values()]

    def get_meta(self, key, default=None):
        con = self._read_con()
        try:
            row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row[0] if row else default
        finally:
            con.close()

    def pending_count(self):
        return self._queue.qsize()

    def drain(self, timeout=10.0):
        event = threading.Event()
        self._queue.put(("_drain", (event,)))
        if not event.wait(timeout):
            raise TimeoutError("等待历史记录写入超时")

    def close(self, timeout=10.0):
        with self._close_lock:
            if self._closed:
                return
            try:
                self.drain(timeout)
            finally:
                self._closed = True
                self._queue.put(("_stop", ()))
                self._thread.join(timeout)
