import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import router as rt
from history import HistoryStore


class EchoHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self):
        body = b"hello route desk"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(store, timeout=4):
    deadline = time.time() + timeout
    while time.time() < deadline:
        store.drain(2)
        rows = store.query({"include_hidden": True})
        if rows and all(r["state"] != "active" for r in rows):
            return rows
        time.sleep(0.05)
    raise AssertionError("connection record was not finalized")


class RouterHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = HistoryStore(Path(self.tmp.name) / "history.db")
        self.addCleanup(self.store.close)
        self.origin = ThreadingHTTPServer(("127.0.0.1", 0), EchoHandler)
        self.origin_thread = threading.Thread(target=self.origin.serve_forever, daemon=True)
        self.origin_thread.start()
        self.addCleanup(self.origin.server_close)
        self.addCleanup(self.origin.shutdown)
        self.port = free_port()
        self.cfg = rt.defaults()
        self.cfg["listen"] = self.port
        self.cfg["profiles"] = []
        self.cfg["active"] = ""
        self.cfg["rules"] = []

    def start_router(self):
        router = rt.Router(self.cfg, history=self.store, exits=self.store.exit_snapshot)
        self.addCleanup(router.stop)
        return router

    def test_direct_http_records_lifecycle_bytes_peer_and_exit_snapshot(self):
        self.store.record_exit(
            "direct",
            "直连",
            "direct",
            ok=True,
            ip="8.8.8.8",
            country_code="US",
            region="California",
            city="Mountain View",
            region_label="美国·California",
            provider="fake",
            probed_at=1767000000000,
        )
        self.store.drain()
        router = self.start_router()
        origin_port = self.origin.server_address[1]
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        request = (
            "GET http://127.0.0.1:%d/hello HTTP/1.1\r\n"
            "Host: 127.0.0.1:%d\r\n"
            "Proxy-Connection: close\r\n"
            "Connection: close\r\n\r\n" % (origin_port, origin_port)
        ).encode()
        sock.sendall(request)
        response = b""
        while True:
            part = sock.recv(8192)
            if not part:
                break
            response += part
        sock.close()
        self.assertIn(b"200", response.split(b"\r\n", 1)[0])
        self.assertIn(b"hello route desk", response)
        rows = wait_for(self.store)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["state"], "completed")
        self.assertEqual(row["outcome"], "established")
        self.assertEqual(row["route_name"], "直连")
        self.assertEqual(row["route_kind"], "direct")
        self.assertEqual(row["route_fingerprint"], "direct")
        self.assertEqual(row["target_host"], "127.0.0.1")
        self.assertEqual(row["target_port"], origin_port)
        self.assertEqual(row["target_ips"], ["127.0.0.1"])
        self.assertEqual(row["geo_method"], "literal")
        self.assertTrue(row["source_process"])
        self.assertGreater(row["bytes_up"], 0)
        self.assertEqual(row["bytes_down"], len(response))
        self.assertTrue(row["ended_at"])
        self.assertIn("结束", row["close_reason"])
        self.assertEqual(row["exit_region_label"], "美国·California")
        self.assertEqual(row["exit_status"], "ok")
        self.assertEqual(row["exit_ip"], "8.8.8.8")
        self.assertEqual(row["exit_probed_at"], 1767000000000)

    def test_refused_target_is_recorded_as_failed_with_zero_bytes(self):
        router = self.start_router()
        closed = free_port()
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        sock.sendall(
            (
                "GET http://127.0.0.1:%d/ HTTP/1.1\r\n"
                "Host: 127.0.0.1:%d\r\nConnection: close\r\n\r\n" % (closed, closed)
            ).encode()
        )
        response = sock.recv(4096)
        sock.close()
        self.assertIn(b"502", response)
        rows = wait_for(self.store)
        row = rows[0]
        self.assertEqual(row["state"], "completed")
        self.assertEqual(row["outcome"], "failed")
        self.assertTrue(row["error_text"])
        self.assertEqual(row["bytes_up"], 0)
        self.assertEqual(row["bytes_down"], 0)
        self.assertEqual(row["target_port"], closed)
        self.assertEqual(row["route_name"], "直连")

    def test_rejected_request_records_reason_without_opening_route(self):
        self.cfg["rules"] = [rt.rule("域名", "example.com", "拒绝")]
        router = self.start_router()
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        sock.sendall(
            b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\nConnection: close\r\n\r\n"
        )
        response = sock.recv(4096)
        sock.close()
        self.assertIn(b"403", response)
        rows = wait_for(self.store)
        row = rows[0]
        self.assertEqual(row["outcome"], "rejected")
        self.assertEqual(row["state"], "completed")
        self.assertEqual(row["route_name"], "拒绝")
        self.assertEqual(row["route_kind"], "reject")
        self.assertIn("example.com", row["matched_rule"])
        self.assertEqual(row["exit_status"], "none")
        self.assertEqual(row["exit_region_label"], "无出口")
        self.assertEqual(row["geo_status"], "rejected")
        self.assertEqual(row["geo_region_label"], "未解析")


if __name__ == "__main__":
    unittest.main()
