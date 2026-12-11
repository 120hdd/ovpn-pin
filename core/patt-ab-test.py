"""Offline checks for the gated PattN reference comparison."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))
import patt_ab as ab
import patt_diagnose as diag


class PattABTests(unittest.TestCase):
    def setUp(self):
        self.profile = ab.load_profile()
        self.identifier = "00000000-0000-0000-0000-000000000001"

    def reference_file(self, directory):
        q = {"security": "tls", "type": "ws", "host": "example.com", "path": "/reference",
             "sni": "example.com", "fp": self.profile["fp"], "cs": self.profile["cs"],
             "fm": json.dumps(self.profile["fm"]), "alpn": self.profile["alpn"]}
        uri = f"vless://{self.identifier}@188.114.97.6:443?{urlencode(q)}#test"
        path = Path(directory) / "configs.txt"
        path.write_text("\n".join([""] * 38 + [uri]) + "\n", encoding="utf-8")
        return path

    def test_current_reference_maps_without_changing_transport_values(self):
        with tempfile.TemporaryDirectory() as temp:
            node = ab.parse_reference(self.reference_file(temp), self.profile)
            config = ab.reference_config(node, self.profile, 19090)
            outbound = config["outbounds"][1]
            tls = outbound["streamSettings"]["tlsSettings"]
            self.assertEqual(outbound["settings"]["vnext"][0]["address"], "188.114.97.6")
            self.assertEqual(tls["fingerprint"], self.profile["fp"])
            self.assertEqual(tls["cipherSuites"], self.profile["cs"])
            self.assertEqual(tls["alpn"], [self.profile["alpn"]])
            self.assertEqual(outbound["streamSettings"]["finalmask"], self.profile["fm"])
            self.assertEqual(outbound["streamSettings"]["wsSettings"],
                             {"path": "/reference", "host": "example.com"})
            self.assertEqual(config["outbounds"][0]["protocol"], "blackhole")

    def test_both_binaries_validate_exact_profile_when_installed(self):
        if not ab.OFFICIAL.exists() or not ab.PATT.exists():
            self.skipTest("both diagnostic engines are not installed")
        with tempfile.TemporaryDirectory() as temp:
            node = ab.parse_reference(self.reference_file(temp), self.profile)
            path = Path(temp) / "xray.json"
            path.write_text(json.dumps(ab.reference_config(node, self.profile, 19090)))
            for binary in (ab.OFFICIAL, ab.PATT):
                diag.xray_test(binary, path, "patt-reference-current")

    def test_reset_is_not_mislabeled_as_websocket_http_failure(self):
        log = "websocket dial to port 54036: wsarecv: An existing connection was forcibly closed by the remote host"
        self.assertEqual(ab.classify_failure(OSError("reset"), log),
                         ("TLS_OR_WS_RESET", "outer_tls_or_websocket"))
        self.assertEqual(ab.classify_failure(OSError("bad handshake"), "HTTP/1.1 403"),
                         ("WS_UPGRADE_FAILED", "websocket"))

    def test_reference_failure_gates_off_endpoint_matrix(self):
        node = {"source_line": 39, "address": "188.114.97.6", "sni": "example.com",
                "host": "example.com", "path": "/reference", "uuid": self.identifier}
        failed = {"engine": "patt-xray", "result": "TLS_OR_WS_RESET", "failure_stage": "outer_tls_or_websocket",
                  "stages": ab.stages(), "actual_remote_ips": ["188.114.97.6"]}
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.object(ab, "parse_reference", return_value=node), \
                 mock.patch.object(ab, "engine_info", side_effect=lambda name, binary: {
                     "engine": name, "version": "test", "source_repository": "test",
                     "release": "test", "commit": "test", "sha256": "test"}), \
                 mock.patch.object(ab, "probe_reference", return_value=failed), \
                 mock.patch.object(ab.diag, "probe", side_effect=AssertionError("endpoint contacted")), \
                 mock.patch.object(ab.diag, "REPORT_DIR", Path(temp)):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(ab.main(["--edge", "104.16.10.10"]), 1)
            report = json.loads(next(Path(temp).glob("patt-ab-*.json")).read_text())
            self.assertEqual(report["endpoint"]["results"], [])
            self.assertIn("gated off", report["endpoint"]["skipped_reason"])
            self.assertNotIn(self.identifier, json.dumps(report))


if __name__ == "__main__":
    unittest.main()
