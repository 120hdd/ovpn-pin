"""Offline tests for the isolated Patt diagnostic."""
import json
import io
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import patt_diagnose as d
import patt_server as server


class PattDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.vanilla = d.load_profile("vanilla")
        self.patt = d.load_profile("patt-current")
        self.uuid = "00000000-0000-0000-0000-000000000001"

    def test_profile_loading_and_invalid_rejection(self):
        self.assertEqual(self.patt["fingerprint"], "unsafe")
        self.assertEqual(len(self.patt["finalMask"]["tcp"]), 2)
        with tempfile.TemporaryDirectory() as temp:
            profile = dict(self.patt)
            profile["finalMask"] = {"unsupported": True}
            (Path(temp) / "patt-current.json").write_text(json.dumps(profile))
            with self.assertRaisesRegex(d.DiagnosticError, "UNSUPPORTED_PROFILE_FEATURE"):
                d.load_profile("patt-current", temp)
            profile = dict(self.patt)
            profile["cipherSuites"] = ["TLS_FAKE"]
            (Path(temp) / "patt-current.json").write_text(json.dumps(profile))
            with self.assertRaisesRegex(d.DiagnosticError, "UNSUPPORTED_PROFILE_FEATURE"):
                d.load_profile("patt-current", temp)

    def test_diagnostic_config_works_without_production_tunnel_state(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "patt.json"
            config.write_text(json.dumps({"domain": "example.com", "uuid": self.uuid}))
            with mock.patch.object(d, "SETTINGS", Path(temp) / "missing-tunnel.json"):
                self.assertEqual(d.load_settings(config), ("example.com", self.uuid))

    def test_client_config_keeps_edge_sni_host_and_blocks_direct(self):
        config = d.client_config("example.com", "104.16.10.10", self.uuid, self.patt, 19090)
        outbound = config["outbounds"][1]
        self.assertEqual(outbound["settings"]["vnext"][0]["address"], "104.16.10.10")
        self.assertEqual(outbound["streamSettings"]["tlsSettings"]["serverName"], "example.com")
        self.assertEqual(outbound["streamSettings"]["wsSettings"]["host"], "example.com")
        self.assertEqual(outbound["streamSettings"]["wsSettings"]["path"], d.PATH)
        self.assertEqual(config["outbounds"][0]["protocol"], "blackhole")
        d.validate_path(config, "104.16.10.10", "example.com", "203.0.113.10")
        with self.assertRaisesRegex(d.DiagnosticError, "INVALID_TEST_PATH"):
            d.validate_path(config, "104.16.10.10", "example.com", "104.16.10.10")
        with self.assertRaisesRegex(d.DiagnosticError, "INVALID_TEST_PATH"):
            d.client_config("example.com", "127.0.0.1", self.uuid, self.patt, 19090)

    def test_server_only_routes_to_local_gost_or_upload_receipt(self):
        config = server.server_config(self.uuid, "example.com")
        self.assertEqual(config["outbounds"][0]["protocol"], "blackhole")
        self.assertEqual(config["outbounds"][1]["settings"]["redirect"], "127.0.0.1:18080")
        self.assertEqual(config["outbounds"][2]["settings"]["redirect"], "127.0.0.1:10005")

    def test_configs_validate_with_pinned_xray_if_installed(self):
        binary = d.xray_binary()
        if not binary.exists():
            self.skipTest("pinned Xray binary is not installed")
        d.xray_version(binary)
        with tempfile.TemporaryDirectory() as temp:
            for profile in (self.vanilla, self.patt):
                config = d.client_config("example.com", "104.16.10.10", self.uuid, profile, 19090)
                path = Path(temp) / f"{profile['id']}.json"
                path.write_text(json.dumps(config))
                d.xray_test(binary, path, profile["id"])
            path = Path(temp) / "server.json"
            path.write_text(json.dumps(server.server_config(self.uuid, "example.com")))
            d.xray_test(binary, path, "server")

    def test_local_vless_websocket_reaches_gost_api(self):
        """Exercise the server's loopback routing without Cloudflare or an ISP."""
        binary = d.xray_binary()
        if not binary.exists():
            self.skipTest("pinned Xray binary is not installed")
        listeners = []
        try:
            for port in (10004, 10005, 18080):
                listener = socket.socket()
                listener.bind(("127.0.0.1", port))
                listeners.append(listener)
        except OSError:
            self.skipTest("local diagnostic ports are in use")
        finally:
            for listener in listeners:
                listener.close()
        class FakeGost(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(401 if self.path == "/api/config" else 404)
                self.send_header("Content-Length", "0")
                self.end_headers()
            def log_message(self, *args):
                pass
        api = ThreadingHTTPServer(("127.0.0.1", 18080), FakeGost)
        receipt = ThreadingHTTPServer(("127.0.0.1", 10005), server.Receipt)
        thread = threading.Thread(target=api.serve_forever, daemon=True)
        thread.start()
        threading.Thread(target=receipt.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp)
                server_path = path / "server.json"
                server_path.write_text(json.dumps(server.server_config(self.uuid, "example.com")))
                client = d.client_config("example.com", "104.16.10.10", self.uuid, self.vanilla, d.free_port())
                remote = client["outbounds"][1]
                remote["settings"]["vnext"][0]["address"] = "127.0.0.1"
                remote["settings"]["vnext"][0]["port"] = 10004
                remote["streamSettings"]["security"] = "none"
                remote["streamSettings"].pop("tlsSettings")
                client_path = path / "client.json"
                client_path.write_text(json.dumps(client))
                d.xray_test(binary, server_path, "server")
                d.xray_test(binary, client_path, "vanilla")
                with (path / "server.log").open("w+") as server_log, (path / "client.log").open("w+") as client_log:
                    server_process = subprocess.Popen([str(binary), "run", "-c", str(server_path)], stdout=server_log, stderr=subprocess.STDOUT)
                    try:
                        d.wait_listener(server_process, 10004, 3)
                        client_process = subprocess.Popen([str(binary), "run", "-c", str(client_path)], stdout=client_log, stderr=subprocess.STDOUT)
                        try:
                            port = client["inbounds"][0]["port"]
                            d.wait_listener(client_process, port, 3)
                            with d.socks_connect(port, 18080, 3) as sock:
                                self.assertIn("127.0.0.1", d.observed_destinations(client_process.pid))
                                sock.sendall(b"GET /api/config HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
                                self.assertRegex(sock.recv(1024), rb"HTTP/1\.[01] 401")
                            payload = b"local-upload-test" * 32
                            with d.socks_connect(port, 10005, 3) as sock:
                                sock.sendall((f"POST /upload HTTP/1.1\r\nHost: localhost\r\nContent-Length: {len(payload)}\r\nConnection: close\r\n\r\n").encode() + payload)
                                response = b""
                                while True:
                                    chunk = sock.recv(4096)
                                    if not chunk:
                                        break
                                    response += chunk
                                self.assertIn(b"200 OK", response)
                                self.assertEqual(json.loads(response.split(b"\r\n\r\n", 1)[1])["bytes_received"], len(payload))
                        finally:
                            d.terminate_process(client_process)
                    finally:
                        d.terminate_process(server_process)
        finally:
            api.shutdown()
            api.server_close()
            receipt.shutdown()
            receipt.server_close()

    def test_early_stop_and_profile_order(self):
        calls = []
        def fake_probe(binary, domain, identifier, edge, profile, timeout, origin_ip):
            calls.append((edge, profile["id"]))
            return {"cloudflare_ip": edge, "profile": profile["id"], "result": "WORKING",
                    "duration_ms": 1, "tcp": "PASS", "tls": "PASS", "transport": "PASS",
                    "relay": "PASS", "health": "HTTP 401", "actual_remote_ips": [edge]}
        with mock.patch.object(d, "probe", side_effect=fake_probe):
            results, working = d.scan(None, "example.com", self.uuid,
                                      ["104.16.10.10", "104.17.10.10", "104.18.10.10"],
                                      [self.vanilla, self.patt], 1, 1, 2)
        self.assertEqual(working, ["104.16.10.10", "104.17.10.10"])
        self.assertEqual([name for _, name in calls], ["vanilla", "patt-current"] * 2)
        self.assertEqual(len(results), 4)

    def test_timeout_and_error_classification(self):
        with mock.patch.object(d.socket, "create_connection", side_effect=socket.timeout):
            self.assertEqual(d.tcp_preflight("104.16.10.10", 0.1)[1], "TCP_TIMEOUT")
        self.assertEqual(d.classify_error("x509: certificate signed by unknown authority"), "TLS_CERTIFICATE_ERROR")
        self.assertEqual(d.classify_error("websocket: bad handshake"), "WS_UPGRADE_FAILED")
        self.assertEqual(d.classify_error("wsarecv: An existing connection was forcibly closed by the remote host"),
                         "TLS_OR_WS_RESET")
        self.assertEqual(d.classify_error("operation timed out"), "TRANSPORT_TIMEOUT")

    def test_unobserved_failed_peer_is_not_called_direct_and_wrong_peer_is(self):
        with mock.patch.object(d, "observed_destinations", return_value=[]):
            with mock.patch.object(d.time, "sleep"):
                self.assertEqual(d.verify_destination(123, "104.16.10.10"), [])
        with mock.patch.object(d, "observed_destinations", return_value=["1.1.1.1"]):
            with self.assertRaisesRegex(d.DiagnosticError, "INVALID_TEST_PATH"):
                d.verify_destination(123, "104.16.10.10")

    def test_dry_run_redacts_uuid_and_does_not_open_network(self):
        output = io.StringIO()
        with mock.patch.object(d.socket, "create_connection", side_effect=AssertionError("network used")):
            with mock.patch.object(d.subprocess, "run", side_effect=AssertionError("process started")):
                with redirect_stdout(output):
                    d.dry_run("example.com", ["104.16.10.10"], [self.vanilla, self.patt], self.uuid, "xray")
        self.assertIn("<redacted>", output.getvalue())
        self.assertNotIn(self.uuid, output.getvalue())

    def test_known_origin_is_rejected_before_tcp_preflight(self):
        with mock.patch.object(d, "tcp_preflight", side_effect=AssertionError("direct dial")):
            row = d.probe(None, "example.com", self.uuid, "104.16.10.10",
                          self.patt, 1, origin_ip="104.16.10.10")
        self.assertEqual(row["result"], "INVALID_TEST_PATH")

    def test_report_has_no_uuid_or_credentials(self):
        report = {"domain": "example.com", "relay": "GOST API", "results": [], "working_edges": [],
                  "tested_profiles": ["vanilla", "patt-current"], "conclusion": "test"}
        with tempfile.TemporaryDirectory() as temp:
            path = d.save_report(report, temp)
            self.assertEqual(json.loads(path.read_text()), report)
            self.assertNotIn(self.uuid, path.read_text())

    def test_subprocess_cleanup(self):
        process = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(30)"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with d._PROCESS_LOCK:
            d._PROCESSES.add(process)
        d.stop_all()
        self.assertIsNotNone(process.poll())
        self.assertNotIn(process, d._PROCESSES)


if __name__ == "__main__":
    unittest.main()
