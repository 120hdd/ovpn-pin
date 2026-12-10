#!/usr/bin/env python3
"""Small, gated PattN-engine A/B diagnostic. Never changes production routing."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen
import uuid

import patt_diagnose as diag

ROOT = Path(__file__).resolve().parent.parent
PROFILE = ROOT / "transport-profiles" / "patt-reference-current.json"
OFFICIAL = ROOT / "tunnel" / "xray.exe"
PATT = ROOT / "tunnel" / "patt-xray.exe"
BASELINE = ROOT / "runtime" / "diagnostics" / "patt-20260926T184844Z-37600.json"
REFERENCE_LINE = 39
REFERENCE_TARGET = "cp.cloudflare.com"
PATT_BINARY_SHA256 = "2134ebcc714b7da77df6da5c0eeabc732c1c9fdedf6e8620805594128c2a3b0f"
EDGE_CHOICES = ("104.24.60.60", "104.16.10.10")
STAGE_NAMES = (
    "TCP_CONNECT_STARTED", "TCP_CONNECT_OK", "TCP_TIMEOUT", "TCP_RESET",
    "TLS_CLIENTHELLO_SENT", "TLS_SERVER_RESPONSE_SEEN", "TLS_HANDSHAKE_OK", "TLS_ALERT", "TLS_RESET", "TLS_TIMEOUT",
    "WS_REQUEST_SENT", "WS_UPGRADE_OK", "WS_HTTP_STATUS", "WS_TIMEOUT",
    "HEALTH_REQUEST_SENT", "HEALTH_HTTP_STATUS",
)


def stages():
    return {name: "UNKNOWN" for name in STAGE_NAMES}


def sha256_file(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def engine_info(name, binary):
    if not binary.is_file():
        raise diag.DiagnosticError("XRAY_START_FAILED", f"missing {name}: {binary}")
    digest = sha256_file(binary)
    if name == "patt-xray" and digest != PATT_BINARY_SHA256:
        raise diag.DiagnosticError("XRAY_START_FAILED", "PattN binary SHA-256 mismatch")
    run = subprocess.run([str(binary), "version"], capture_output=True, text=True, timeout=8)
    version = run.stdout.splitlines()[0] if run.returncode == 0 and run.stdout else ""
    expected = "Xray 26.9.13 " if name == "patt-xray" else "Xray 26.7.28 "
    if not version.startswith(expected):
        raise diag.DiagnosticError("XRAY_START_FAILED", f"{name} version mismatch: {version[:100]}")
    return {"engine": name, "binary": str(binary), "version": version, "sha256": digest,
            "source_repository": "patterniha/Xray-core" if name == "patt-xray" else "XTLS/Xray-core",
            "release": "v26.9.13" if name == "patt-xray" else "v26.7.28",
            "commit": "67191ffced1a148c9220967abd0554c7e8f859c6" if name == "patt-xray" else "5ca6f4b7d4dc20a881d4330e498892697627ec0c"}


def load_profile():
    profile = json.loads(PROFILE.read_text(encoding="utf-8"))
    if profile["id"] != "patt-reference-current" or profile["fp"] != "unsafe":
        raise diag.DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "reference profile identity mismatch")
    if not isinstance(profile["cs"], str) or len(profile["cs"].split(":")) != 13:
        raise diag.DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "expected exact 13-suite reference profile")
    if profile["fm"]["tcp"][0]["settings"]["lengths"] != ["0", "104", "1"]:
        raise diag.DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "reference finalMask mismatch")
    if profile["alpn"] != "http/1.1":
        raise diag.DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "reference ALPN mismatch")
    return profile


def parse_reference(source_file, profile):
    if source_file:
        lines = source_file.read_text(encoding="utf-8").splitlines()
    else:
        url = f"https://raw.githubusercontent.com/patterniha/Free-Configs/{profile['source_commit']}/configs.txt"
        with urlopen(url, timeout=20) as response:
            lines = response.read().decode("utf-8").splitlines()
    raw = lines[REFERENCE_LINE - 1]
    uri = urlsplit(raw)
    query = {key: values[0] for key, values in parse_qs(uri.query).items()}
    if uri.scheme != "vless" or query.get("security") != "tls" or query.get("type") != "ws":
        raise diag.DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "reference line is no longer VLESS/TLS/WS")
    if (query.get("fp"), query.get("cs"), json.loads(query.get("fm", "{}")), query.get("alpn")) != (
        profile["fp"], profile["cs"], profile["fm"], profile["alpn"]
    ):
        raise diag.DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "public reference entry does not match frozen profile")
    address = str(ipaddress.IPv4Address(uri.hostname))
    if ipaddress.IPv4Address(address) not in ipaddress.IPv4Network("188.114.96.0/20") or uri.port != 443:
        raise diag.DiagnosticError("INVALID_TEST_PATH", "reference entry is not the expected Cloudflare edge")
    identifier = str(uuid.UUID(uri.username))
    return {"source_line": REFERENCE_LINE, "address": address, "port": 443,
            "sni": query["sni"], "host": query["host"], "path": query["path"],
            "uuid": identifier, "protocol": "vless", "transport": "ws"}


def normalized_profile(profile):
    return {"id": profile["id"], "fingerprint": profile["fp"],
            "cipherSuites": profile["cs"].split(":"), "finalMask": profile["fm"],
            "alpn": [profile["alpn"]]}


def reference_config(node, profile, port):
    tls = {"serverName": node["sni"], "alpn": [profile["alpn"]],
           "fingerprint": profile["fp"], "cipherSuites": profile["cs"]}
    return {"log": {"loglevel": "debug"},
            "inbounds": [{"tag": "local-test", "listen": "127.0.0.1", "port": port,
                         "protocol": "socks", "settings": {"udp": False}}],
            "outbounds": [{"tag": "blocked", "protocol": "blackhole"},
                          {"tag": "reference", "protocol": "vless",
                           "settings": {"vnext": [{"address": node["address"], "port": 443,
                                                   "users": [{"id": node["uuid"], "encryption": "none"}]}]},
                           "streamSettings": {"network": "ws", "security": "tls", "tlsSettings": tls,
                                              "wsSettings": {"path": node["path"], "host": node["host"]},
                                              "finalmask": profile["fm"]}}],
            "routing": {"domainStrategy": "AsIs", "rules": [
                {"type": "field", "inboundTag": ["local-test"],
                 "domain": ["full:cp.cloudflare.com"], "port": "443", "network": "tcp",
                 "outboundTag": "reference"}]}}


def socks_domain(port, host, timeout):
    def receive_exact(sock, count):
        data = b""
        while len(data) < count:
            chunk = sock.recv(count - len(data))
            if not chunk:
                raise OSError("SOCKS reply ended early")
            data += chunk
        return data

    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        sock.sendall(b"\x05\x01\x00")
        if receive_exact(sock, 2) != b"\x05\x00":
            raise OSError("SOCKS greeting rejected")
        hostname = host.encode("ascii")
        sock.sendall(b"\x05\x01\x00\x03" + bytes([len(hostname)]) + hostname + (443).to_bytes(2, "big"))
        response = receive_exact(sock, 4)
        if response[1] != 0:
            raise OSError(f"SOCKS connect rejected: {response[:2].hex()}")
        address_bytes = {1: 4, 4: 16}.get(response[3])
        if response[3] == 3:
            address_bytes = receive_exact(sock, 1)[0]
        if address_bytes is None:
            raise OSError("SOCKS returned unknown address type")
        receive_exact(sock, address_bytes + 2)
        return sock
    except BaseException:
        sock.close()
        raise


def classify_failure(error, log):
    detail = f"{error} {log}".lower()
    if "certificate" in detail or "x509" in detail:
        return "TLS_CERTIFICATE_ERROR", "tls"
    if ("bad handshake" in detail or "unexpected status code" in detail
            or re.search(r"\bhttp/1\.[01] (?:403|404|421|502|525|526)\b", detail)):
        return "WS_UPGRADE_FAILED", "websocket"
    if "tls: " in detail or "alert" in detail:
        return "TLS_ALERT", "tls"
    if "forcibly closed" in detail or "reset by peer" in detail or "connection reset" in detail:
        return "TLS_OR_WS_RESET", "outer_tls_or_websocket"
    if "timed out" in detail or "deadline exceeded" in detail:
        return "TLS_OR_WS_TIMEOUT", "outer_tls_or_websocket"
    return "REFERENCE_FAILED", "unknown"


def probe_reference(binary, engine, node, profile, timeout):
    started = time.monotonic()
    stage = stages()
    stage["TCP_CONNECT_STARTED"] = "YES"
    row = {"engine": engine, "result": "UNKNOWN", "failure_stage": None,
           "stages": stage, "actual_remote_ips": [], "actual_remote_source": "unobserved"}
    try:
        with socket.create_connection((node["address"], 443), timeout=timeout):
            stage["TCP_CONNECT_OK"] = "YES"
    except socket.timeout:
        row.update(result="TCP_TIMEOUT", failure_stage="tcp")
        stage["TCP_TIMEOUT"] = "YES"
        row["duration_ms"] = round((time.monotonic() - started) * 1000)
        return row
    except ConnectionResetError:
        row.update(result="TCP_RESET", failure_stage="tcp")
        stage["TCP_RESET"] = "YES"
        row["duration_ms"] = round((time.monotonic() - started) * 1000)
        return row
    except OSError as exc:
        row.update(result="TCP_FAILED", failure_stage="tcp", error=str(exc)[:200])
        row["duration_ms"] = round((time.monotonic() - started) * 1000)
        return row

    with tempfile.TemporaryDirectory(prefix="ovpn-patt-reference-") as temp:
        config_path = Path(temp) / "xray.json"
        port = diag.free_port()
        config = reference_config(node, profile, port)
        assert config["outbounds"][1]["settings"]["vnext"][0]["address"] == node["address"]
        assert config["outbounds"][1]["streamSettings"]["tlsSettings"]["serverName"] == node["sni"]
        config_path.write_text(json.dumps(config), encoding="utf-8")
        try:
            diag.xray_test(binary, config_path, profile["id"])
        except diag.DiagnosticError as exc:
            row.update(result=exc.code, failure_stage="config", error=exc.detail)
            row["duration_ms"] = round((time.monotonic() - started) * 1000)
            return row
        log_path = Path(temp) / "xray.log"
        with log_path.open("w+", encoding="utf-8") as log:
            process = subprocess.Popen([str(binary), "run", "-c", str(config_path)],
                                       stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            observed = set()
            watch_stop = threading.Event()

            def watch_peer():
                while not watch_stop.is_set():
                    for peer in diag.observed_destinations(process.pid):
                        try:
                            if ipaddress.ip_address(peer).is_global:
                                observed.add(peer)
                        except ValueError:
                            pass
                    watch_stop.wait(0.05)

            watcher = threading.Thread(target=watch_peer, daemon=True)
            watcher.start()
            try:
                diag.wait_listener(process, port, timeout)
                with socks_domain(port, REFERENCE_TARGET, timeout) as raw:
                    context = ssl.create_default_context()
                    with context.wrap_socket(raw, server_hostname=REFERENCE_TARGET) as secure:
                        stage["TLS_CLIENTHELLO_SENT"] = "YES"
                        stage["TLS_SERVER_RESPONSE_SEEN"] = "YES"
                        stage["TLS_HANDSHAKE_OK"] = "YES"
                        stage["WS_REQUEST_SENT"] = "YES"
                        stage["WS_UPGRADE_OK"] = "YES"
                        secure.settimeout(timeout)
                        secure.sendall(b"GET / HTTP/1.1\r\nHost: cp.cloudflare.com\r\nConnection: keep-alive\r\n\r\n")
                        stage["HEALTH_REQUEST_SENT"] = "YES"
                        response = secure.recv(2048)
                        status = response.split(b"\r\n", 1)[0].decode("ascii", "replace")
                        match = re.match(r"HTTP/1\.[01] (\d{3})", status)
                        stage["HEALTH_HTTP_STATUS"] = match.group(1) if match else "UNKNOWN"
                        if not match or int(match.group(1)) >= 400:
                            raise OSError(f"connectivity endpoint returned {status[:80]}")
                        # Keep the tunnel open while the OS TCP table is sampled.
                        time.sleep(0.35)
                row.update(result="PASS", http_status=status)
            except (OSError, ValueError, diag.DiagnosticError, ssl.SSLError) as exc:
                log.flush()
                log_tail = log_path.read_text(encoding="utf-8", errors="replace")[-1800:]
                log_tail = log_tail.replace(node["uuid"], "<redacted>").replace(node["path"], "<redacted-path>")
                code, failure_stage = classify_failure(exc, log_tail)
                row.update(result=code, failure_stage=failure_stage, error=str(exc)[:200], xray_log_tail=log_tail)
                if code == "TLS_ALERT":
                    stage["TLS_ALERT"] = "YES"
                elif code == "TLS_OR_WS_RESET":
                    stage["TLS_RESET"] = "POSSIBLE"
                elif code == "TLS_OR_WS_TIMEOUT":
                    stage["TLS_TIMEOUT"] = "POSSIBLE"
            finally:
                watch_stop.set()
                watcher.join(timeout=2)
                diag.terminate_process(process)
            if observed:
                row["actual_remote_ips"] = sorted(observed)
                row["actual_remote_source"] = "os_tcp_table"
            elif row.get("xray_log_tail"):
                peers = set(re.findall(r"->(\d{1,3}(?:\.\d{1,3}){3}):443", row["xray_log_tail"]))
                row["actual_remote_ips"] = sorted(peers)
                if peers:
                    row["actual_remote_source"] = "xray_dial_log"
            if row["actual_remote_ips"] and set(row["actual_remote_ips"]) != {node["address"]}:
                row.update(result="INVALID_TEST_PATH", failure_stage="path")
            if row["result"] == "PASS" and row["actual_remote_source"] != "os_tcp_table":
                row.update(result="INVALID_TEST_PATH", failure_stage="path",
                           error="HTTP passed but OS public peer was not observed")
    row["duration_ms"] = round((time.monotonic() - started) * 1000)
    return row


def endpoint_stages(row):
    stage = stages()
    stage["TCP_CONNECT_STARTED"] = "YES"
    if row["tcp"].startswith("PASS"):
        stage["TCP_CONNECT_OK"] = "YES"
    elif row["tcp"] in ("TCP_TIMEOUT", "TCP_RESET"):
        stage[row["tcp"]] = "YES"
    if row["result"] == "WORKING":
        for name in ("TLS_CLIENTHELLO_SENT", "TLS_SERVER_RESPONSE_SEEN", "TLS_HANDSHAKE_OK",
                     "WS_REQUEST_SENT", "WS_UPGRADE_OK", "HEALTH_REQUEST_SENT"):
            stage[name] = "YES"
        stage["HEALTH_HTTP_STATUS"] = "401"
    elif row["result"] in ("TLS_RESET", "TLS_OR_WS_RESET"):
        stage["TLS_RESET"] = "POSSIBLE"
        row["failure_stage"] = "outer_tls_or_websocket"
        row["result"] = "TLS_OR_WS_RESET"
    elif row["result"] in ("TRANSPORT_TIMEOUT", "TLS_TIMEOUT"):
        stage["TLS_TIMEOUT"] = "POSSIBLE"
        stage["WS_TIMEOUT"] = "POSSIBLE"
        row["failure_stage"] = "outer_tls_or_websocket"
    elif row["result"] == "WS_UPGRADE_FAILED":
        stage["TLS_HANDSHAKE_OK"] = "YES"
        stage["WS_REQUEST_SENT"] = "YES"
        stage["WS_UPGRADE_OK"] = "NO"
    row["stages"] = stage
    return row


def previous_baseline():
    if not BASELINE.exists():
        return {"label": "official-xray baseline", "report": str(BASELINE), "available": False}
    prior = json.loads(BASELINE.read_text(encoding="utf-8"))
    counts = Counter((r["profile"], r["result"]) for r in prior["results"])
    return {"label": "official-xray baseline", "report": str(BASELINE), "available": True,
            "edges": len({r["cloudflare_ip"] for r in prior["results"]}),
            "working_edges": len(prior["working_edges"]),
            "outcomes": [{"profile": key[0], "result": key[1], "count": value} for key, value in sorted(counts.items())]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference-file", type=Path, help="pinned Free-Configs configs.txt (download if omitted)")
    parser.add_argument("--timeout", type=float, default=6)
    parser.add_argument("--edge", action="append", help="at most three Cloudflare IPs for our endpoint")
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("timeout must be positive")
    edges = args.edge or list(EDGE_CHOICES)
    if len(edges) > 3 or len(set(edges)) != len(edges):
        parser.error("use one to three distinct edges")
    for edge in edges:
        address = ipaddress.IPv4Address(edge)
        if not address.is_global:
            parser.error("edges must be public IPv4 addresses")
    profile = load_profile()
    node = parse_reference(args.reference_file, profile)
    allowed_edges = set(diag.edge_candidates()) | {node["address"]}
    if any(edge not in allowed_edges for edge in edges):
        parser.error("endpoint edges must be in the existing Cloudflare scanner pool or the reference Cloudflare edge")
    engines = {"official-xray": OFFICIAL, "patt-xray": PATT}
    metadata = {name: engine_info(name, binary) for name, binary in engines.items()}
    for item in metadata.values():
        print(f"engine={item['engine']} version={item['version']} source={item['source_repository']} "
              f"release={item['release']} commit={item['commit']} sha256={item['sha256']}", flush=True)
    report = {"timestamp": datetime.now(timezone.utc).isoformat(),
              "profile": profile, "pattn_release": "7.25.2-P28",
              "pattn_release_commit": "ed090c08c0377d36fa64cae7e9421cb5a67af0dd",
              "engines": list(metadata.values()), "previous_result": previous_baseline(),
              "reference": {"source_line": node["source_line"], "cloudflare_ip": node["address"],
                            "sni": node["sni"], "transport": "vless+ws+tls", "target": "https://cp.cloudflare.com/",
                            "results": []},
              "endpoint": {"domain": "abol-ton.online", "path": diag.PATH,
                           "edges": edges, "results": [], "skipped_reason": None},
              "decision": None}
    print("REFERENCE PATTERNIHA CONFIG", flush=True)
    for name in ("patt-xray", "official-xray"):
        row = probe_reference(engines[name], name, node, profile, args.timeout)
        report["reference"]["results"].append(row)
        print(f"  {name}: {row['result']} stage={row['failure_stage']} "
              f"remote={','.join(row['actual_remote_ips']) or 'UNOBSERVED'} "
              f"HTTP={row['stages']['HEALTH_HTTP_STATUS']}", flush=True)
    patt_reference = next(r for r in report["reference"]["results"] if r["engine"] == "patt-xray")
    if patt_reference["result"] != "PASS":
        report["endpoint"]["skipped_reason"] = "reference Patt config failed; endpoint matrix gated off"
        report["decision"] = "RESULT A: No evidence that current Patt works on this client network; do not integrate into production."
    else:
        domain, identifier = diag.load_settings()
        if domain != "abol-ton.online" or not identifier:
            raise diag.DiagnosticError("CONFIG_MISSING", "diagnostic endpoint UUID/domain missing")
        profiles = [("vanilla", diag.load_profile("vanilla")),
                    ("Patt", normalized_profile(profile))]
        print("OUR DIAGNOSTIC ENDPOINT", flush=True)
        for edge in edges:
            print(f"Edge {edge}:", flush=True)
            for name in ("official-xray", "patt-xray"):
                for label, selected in profiles:
                    row = diag.probe(engines[name], domain, identifier, edge, selected, args.timeout)
                    row = endpoint_stages(row)
                    row["engine"] = name
                    row["profile_label"] = label
                    report["endpoint"]["results"].append(row)
                    print(f"  {name} {label}: {row['result']} "
                          f"remote={','.join(row['actual_remote_ips']) or 'UNOBSERVED'} "
                          f"health={row['health']}", flush=True)
        results = report["endpoint"]["results"]
        official_patt = any(r["result"] == "WORKING" and r["engine"] == "official-xray" and r["profile_label"] == "Patt" for r in results)
        fork_patt = any(r["result"] == "WORKING" and r["engine"] == "patt-xray" and r["profile_label"] == "Patt" for r in results)
        if fork_patt and official_patt:
            report["decision"] = "RESULT D/E: Both engines work with the exact profile; verify provider exit and upload separately."
        elif fork_patt:
            report["decision"] = "RESULT C/E: Patt core works where official Xray did not; isolate the engine difference, then verify provider exit and upload."
        else:
            report["decision"] = "RESULT B: Reference Patt works but our endpoint does not; investigate our domain/endpoint/Cloudflare path."
    output = diag.REPORT_DIR / f"patt-ab-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{__import__('os').getpid()}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Conclusion: {report['decision']}\nReport: {output}")
    return 0 if patt_reference["result"] == "PASS" else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (diag.DiagnosticError, OSError, ValueError) as exc:
        diag.stop_all()
        print(str(exc), file=sys.stderr)
        raise SystemExit(2)
    except KeyboardInterrupt:
        diag.stop_all()
        print("Interrupted; diagnostic processes stopped.", file=sys.stderr)
        raise SystemExit(130)
