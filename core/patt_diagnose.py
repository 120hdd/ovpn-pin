"""Isolated Cloudflare/Xray transport diagnostic. No production state is changed."""
import argparse
import concurrent.futures
from datetime import datetime, timezone
import hashlib
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parent.parent
DATA_ROOT = Path(os.environ.get("OVPN_DIAG_DATA_DIR", ROOT))
PROFILE_DIR = ROOT / "transport-profiles"
SETTINGS = DATA_ROOT / ".state" / "tunnel.json"
PATT_SETTINGS = DATA_ROOT / ".state" / "patt.json"
REPORT_DIR = DATA_ROOT / "runtime" / "diagnostics"
PATH = "/ovpn-patt-test"
VERSION = "26.7.28"
# Xray's -test accepts unknown cipher names without an error. Validate
# against the strong TLS 1.2 suites named by the Go TLS implementation used
# in the pinned Xray build before generating any profile config.
SUPPORTED_CIPHERS = frozenset({
    "TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256",
    "TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256",
    "TLS_ECDHE_ECDSA_WITH_AES_256_GCM_SHA384",
    "TLS_ECDHE_RSA_WITH_AES_256_GCM_SHA384",
    "TLS_ECDHE_ECDSA_WITH_CHACHA20_POLY1305_SHA256",
    "TLS_ECDHE_RSA_WITH_CHACHA20_POLY1305_SHA256",
})
_PROCESSES = set()
_PROCESS_LOCK = threading.Lock()


class DiagnosticError(Exception):
    def __init__(self, code, detail=""):
        self.code, self.detail = code, detail
        super().__init__(f"{code}: {detail}")


def load_profile(name, directory=PROFILE_DIR):
    if name not in ("vanilla", "patt-current"):
        raise DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", f"unknown profile {name}")
    try:
        profile = json.loads((Path(directory) / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", str(exc)) from exc
    if not isinstance(profile, dict) or profile.get("id") != name:
        raise DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "profile id mismatch")
    if set(profile) != {"id", "fingerprint", "cipherSuites", "finalMask", "notes"}:
        raise DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "unknown or missing profile key")
    if profile["fingerprint"] not in ("chrome", "unsafe") or not isinstance(profile["notes"], str):
        raise DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "invalid fingerprint or notes")
    suites = profile["cipherSuites"]
    if not isinstance(suites, list) or any(not isinstance(s, str) or s not in SUPPORTED_CIPHERS for s in suites):
        raise DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "unknown or unsupported TLS 1.2 cipher suite")
    mask = profile["finalMask"]
    if not isinstance(mask, dict) or set(mask) - {"tcp"}:
        raise DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "unsupported finalMask section")
    for item in mask.get("tcp", []):
        if not isinstance(item, dict) or item.get("type") != "fragment" or set(item) != {"type", "settings"}:
            raise DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "unsupported TCP mask")
        setting = item["settings"]
        if not isinstance(setting, dict) or set(setting) != {"packets", "lengths", "delays", "maxSplit"}:
            raise DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "unsupported fragment field")
        if setting["packets"] not in ("tlshello", "1-3"):
            raise DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "unsupported packets mode")
        for key in ("lengths", "delays"):
            if not isinstance(setting[key], list) or not setting[key] or any(not isinstance(v, str) or not re.fullmatch(r"[1-9][0-9]*(?:-[1-9][0-9]*)?|0", v) for v in setting[key]):
                raise DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", f"invalid {key}")
        if setting["packets"] == "tlshello" and any(v == "0" for v in setting["lengths"]):
            raise DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "zero-length TLS handshake fragment")
        if not isinstance(setting["maxSplit"], str) or not re.fullmatch(r"[1-9][0-9]*(?:-[1-9][0-9]*)?", setting["maxSplit"]):
            raise DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", "invalid maxSplit")
    return profile


def load_settings(config_path=PATT_SETTINGS):
    try:
        tunnel = json.loads(SETTINGS.read_text(encoding="utf-8")) if SETTINGS.exists() else {}
        patt = json.loads(Path(config_path).read_text(encoding="utf-8")) if Path(config_path).exists() else {}
    except (OSError, ValueError) as exc:
        raise DiagnosticError("CONFIG_MISSING", str(exc)) from exc
    domain = patt.get("domain") or tunnel.get("domain")
    if not isinstance(domain, str) or not re.fullmatch(r"(?=.{1,253}$)[A-Za-z0-9.-]+", domain):
        raise DiagnosticError("CONFIG_MISSING", "valid Cloudflare domain required")
    identifier = patt.get("uuid")
    if identifier:
        try:
            identifier = str(uuid.UUID(identifier))
        except (ValueError, TypeError) as exc:
            raise DiagnosticError("CONFIG_MISSING", "invalid diagnostic UUID") from exc
    return domain, identifier


def edge_candidates():
    """Use the production scanner's candidate pool, without running its probe."""
    spec = importlib.util.spec_from_file_location("ovpn_proxy_edges", ROOT / "core" / "ovpn-proxy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.edge_candidates()


def xray_binary(path=None):
    return Path(path) if path else ROOT / "tunnel" / ("xray.exe" if os.name == "nt" else "xray")


def client_config(domain, edge, identifier, profile, port):
    try:
        address = ipaddress.ip_address(edge)
    except ValueError as exc:
        raise DiagnosticError("INVALID_TEST_PATH", f"invalid edge IP: {edge}") from exc
    if not isinstance(address, ipaddress.IPv4Address) or not address.is_global:
        raise DiagnosticError("INVALID_TEST_PATH", f"edge is not a public IPv4 address: {edge}")
    tls = {"serverName": domain, "alpn": profile.get("alpn", ["http/1.1"]),
           "fingerprint": profile["fingerprint"]}
    if profile["cipherSuites"]:
        tls["cipherSuites"] = ":".join(profile["cipherSuites"])
    stream = {"network": "ws", "security": "tls", "tlsSettings": tls,
              "wsSettings": {"path": PATH, "host": domain}}
    if profile["finalMask"]:
        stream["finalmask"] = profile["finalMask"]
    return {
        "log": {"loglevel": "info"},
        "inbounds": [{"tag": "local-test", "listen": "127.0.0.1", "port": port,
                      "protocol": "socks", "settings": {"udp": False}}],
        "outbounds": [
            {"tag": "blocked", "protocol": "blackhole"},
            {"tag": "cf-xray", "protocol": "vless",
             "settings": {"vnext": [{"address": str(address), "port": 443,
                                     "users": [{"id": identifier, "encryption": "none"}]}]},
             "streamSettings": stream}],
        "routing": {"domainStrategy": "AsIs", "rules": [
            {"type": "field", "inboundTag": ["local-test"], "ip": ["127.0.0.1"],
             "port": "18080,10005", "network": "tcp", "outboundTag": "cf-xray"}]}}


def validate_path(config, edge, domain, origin_ip=None):
    outbound = config["outbounds"][1]
    dial = outbound["settings"]["vnext"][0]
    stream = outbound["streamSettings"]
    actual = dial["address"]
    if actual != edge or dial["port"] != 443 or stream["tlsSettings"]["serverName"] != domain or stream["wsSettings"]["host"] != domain:
        raise DiagnosticError("INVALID_TEST_PATH", "destination/SNI/Host mismatch")
    if origin_ip and actual == origin_ip:
        raise DiagnosticError("INVALID_TEST_PATH", "Xray would dial Relay/origin directly")
    if any(x["protocol"] not in ("blackhole", "vless") for x in config["outbounds"]):
        raise DiagnosticError("INVALID_TEST_PATH", "unexpected client outbound")
    return actual


def xray_version(binary):
    try:
        result = subprocess.run([str(binary), "version"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DiagnosticError("XRAY_START_FAILED", str(exc)) from exc
    if result.returncode or not re.search(rf"^Xray {re.escape(VERSION)}\b", result.stdout):
        raise DiagnosticError("UNSUPPORTED_PROFILE_FEATURE", f"expected Xray {VERSION}; got {result.stdout.strip()[:100]}")
    return result.stdout.splitlines()[0]


def xray_test(binary, config_path, profile):
    try:
        result = subprocess.run([str(binary), "run", "-test", "-c", str(config_path)], capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DiagnosticError("XRAY_CONFIG_INVALID", str(exc)) from exc
    if result.returncode:
        code = "UNSUPPORTED_PROFILE_FEATURE" if profile in ("patt-current", "patt-reference-current") else "XRAY_CONFIG_INVALID"
        raise DiagnosticError(code, (result.stderr + result.stdout).strip()[-400:])


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def terminate_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
    with _PROCESS_LOCK:
        _PROCESSES.discard(process)


def stop_all():
    with _PROCESS_LOCK:
        active = list(_PROCESSES)
    for process in active:
        terminate_process(process)


def wait_listener(process, port, timeout):
    deadline = time.monotonic() + min(timeout, 3)
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise DiagnosticError("XRAY_START_FAILED", f"Xray exited {process.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise DiagnosticError("XRAY_START_FAILED", "local SOCKS listener never opened")


def socks_connect(port, target_port, timeout):
    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        sock.sendall(b"\x05\x01\x00")
        if sock.recv(2) != b"\x05\x00":
            raise DiagnosticError("TRANSPORT_FAILED", "SOCKS authentication failed")
        sock.sendall(b"\x05\x01\x00\x01\x7f\x00\x00\x01" + target_port.to_bytes(2, "big"))
        reply = sock.recv(10)
        if len(reply) < 2 or reply[1] != 0:
            raise DiagnosticError("TRANSPORT_FAILED", f"SOCKS connect response: {reply.hex()}")
        return sock
    except BaseException:
        sock.close()
        raise


def observed_destinations(pid):
    """Inspect the live Xray process's established TCP peers, never names."""
    try:
        if os.name == "nt":
            out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=3).stdout
            peers = []
            for line in out.splitlines():
                fields = line.split()
                if len(fields) >= 5 and fields[0] == "TCP" and fields[-1] == str(pid) and fields[3] == "ESTABLISHED":
                    peers.append(fields[2].rsplit(":", 1)[0].strip("[]"))
            return peers
        out = subprocess.run(["ss", "-ntp"], capture_output=True, text=True, timeout=3).stdout
        return [m.group(1).rsplit(":", 1)[0].strip("[]") for line in out.splitlines()
                if f"pid={pid}," in line for m in [re.search(r"\s(\S+:\d+)\s+users:", line)] if m]
    except (OSError, subprocess.SubprocessError):
        return []


def verify_destination(pid, edge):
    for _ in range(5):
        peers = observed_destinations(pid)
        public = []
        for peer in peers:
            try:
                if ipaddress.ip_address(peer).is_global:
                    public.append(peer)
            except ValueError:
                pass
        if public:
            if set(public) != {edge}:
                raise DiagnosticError("INVALID_TEST_PATH", f"Xray actual public peers: {public}")
            return public
        time.sleep(0.08)
    # Fast resets can close before a TCP-table snapshot. Absence of an
    # observation does not show that the client dialed the Relay directly.
    return []


def tcp_preflight(edge, timeout):
    start = time.monotonic()
    try:
        with socket.create_connection((edge, 443), timeout=timeout):
            pass
        return round((time.monotonic() - start) * 1000), None
    except socket.timeout:
        return None, "TCP_TIMEOUT"
    except ConnectionRefusedError:
        return None, "TCP_REFUSED"
    except ConnectionResetError:
        return None, "TCP_RESET"
    except OSError:
        return None, "TCP_TIMEOUT"


def classify_error(detail):
    lower = detail.lower()
    for code, terms in (
        ("TLS_CERTIFICATE_ERROR", ("certificate", "x509")),
        ("TLS_OR_WS_RESET", ("reset by peer", "connection reset", "forcibly closed by the remote host")),
        ("TLS_TIMEOUT", ("tls handshake timeout",)),
        ("TRANSPORT_TIMEOUT", ("timed out", "deadline exceeded")),
        ("CLOUDFLARE_HTTP_ERROR", ("403 forbidden", "421 misdirected", "502 bad gateway", "525", "526")),
        ("WS_UPGRADE_FAILED", ("bad handshake", "unexpected status code", "upgrade failed")),
        ("ORIGIN_UNREACHABLE", ("522", "523", "524", "520", "521")),
        ("BACKEND_UNREACHABLE", ("connection refused",)),
        ("HEALTH_CHECK_FAILED", ("http ",)),
    ):
        if any(term in lower for term in terms):
            return code
    return "UNKNOWN"


def probe(binary, domain, identifier, edge, profile, timeout, origin_ip=None, upload=False):
    start = time.monotonic()
    row = {"timestamp": datetime.now(timezone.utc).isoformat(), "cloudflare_ip": edge,
           "profile": profile["id"], "tcp": "UNKNOWN", "tls": "UNKNOWN",
           "transport": "UNKNOWN", "origin": "UNKNOWN", "relay": "UNKNOWN",
           "health": None, "failure_stage": None, "result": "UNKNOWN", "duration_ms": 0,
           "actual_remote_ips": [], "actual_remote_source": "unobserved"}
    if upload:
        row["upload"] = {"bytes_uploaded": None, "elapsed_seconds": None,
                         "average_mbps": None, "complete": False, "resets": 0, "stalls": 0}
    if origin_ip and edge == origin_ip:
        row.update(result="INVALID_TEST_PATH", failure_stage="path",
                   error="selected edge equals the known Relay/origin IP")
        return row
    tcp_ms, failure = tcp_preflight(edge, timeout)
    row["tcp"] = f"PASS {tcp_ms}ms" if not failure else failure
    if failure:
        row.update(result=failure, failure_stage="tcp", duration_ms=round((time.monotonic()-start)*1000))
        return row
    try:
        with tempfile.TemporaryDirectory(prefix="ovpn-patt-") as temp:
            port = free_port()
            config = client_config(domain, edge, identifier, profile, port)
            validate_path(config, edge, domain, origin_ip)
            config_path = Path(temp) / "xray.json"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            xray_test(binary, config_path, profile["id"])
            log_path = Path(temp) / "xray.log"
            with log_path.open("w+", encoding="utf-8") as log:
                process = subprocess.Popen([str(binary), "run", "-c", str(config_path)],
                                           stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
                with _PROCESS_LOCK:
                    _PROCESSES.add(process)
                try:
                    wait_listener(process, port, timeout)
                    with socks_connect(port, 10005 if upload else 18080, timeout) as sock:
                        if upload:
                            payload = b"patt-diagnostic-" * 4096
                            request = (f"POST /upload HTTP/1.1\r\nHost: localhost\r\nContent-Length: {len(payload)}\r\nConnection: close\r\n\r\n").encode() + payload
                        else:
                            request = b"GET /api/config HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
                        # Xray may defer the public dial until application data
                        # arrives. Keep headers incomplete while observing it.
                        headers, _, body = request.partition(b"\r\n\r\n")
                        sock.sendall(headers + b"\r\n")
                        row["actual_remote_ips"] = verify_destination(process.pid, edge)
                        if row["actual_remote_ips"]:
                            row["actual_remote_source"] = "os_tcp_table"
                        sent = time.monotonic()
                        sock.sendall(b"\r\n" + body)
                        response = b""
                        while len(response) < 16384:
                            chunk = sock.recv(4096)
                            if not chunk:
                                break
                            response += chunk
                    first = response.split(b"\r\n", 1)[0].decode("latin-1", "replace")
                    code = int(first.split()[1]) if re.match(r"HTTP/\d\.\d \d{3}", first) else None
                    row.update(tls="PASS", transport="PASS", health=f"HTTP {code}" if code else first)
                    if upload:
                        body = response.split(b"\r\n\r\n", 1)[-1]
                        report = json.loads(body)
                        if code != 200 or report.get("bytes_received") != len(payload) or report.get("sha256") != hashlib.sha256(payload).hexdigest():
                            raise DiagnosticError("HEALTH_CHECK_FAILED", "upload receiver did not confirm complete payload")
                        elapsed = time.monotonic() - sent
                        row["upload"] = {"bytes_uploaded": len(payload), "elapsed_seconds": round(elapsed, 3),
                                         "average_mbps": round(len(payload)*8/elapsed/1e6, 3),
                                         "complete": True, "resets": 0, "stalls": 0}
                    elif code != 401:
                        raise DiagnosticError("HEALTH_CHECK_FAILED", f"expected GOST API HTTP 401, got {first}")
                    if row["actual_remote_source"] != "os_tcp_table":
                        raise DiagnosticError("INVALID_TEST_PATH", "health reached GOST but Xray's public peer was not observed")
                    row.update(origin="PASS", relay="NOT_TESTED" if upload else "PASS", result="WORKING")
                except (OSError, ValueError, DiagnosticError) as exc:
                    if upload and isinstance(exc, ConnectionResetError):
                        row["upload"]["resets"] += 1
                    if upload and isinstance(exc, socket.timeout):
                        row["upload"]["stalls"] += 1
                    log.flush()
                    log_tail = log_path.read_text(encoding='utf-8', errors='replace')[-1500:]
                    if identifier:
                        log_tail = log_tail.replace(identifier, "<redacted>")
                    row["xray_log_tail"] = log_tail
                    if not row["actual_remote_ips"]:
                        logged_peers = sorted(set(re.findall(r"->(\d{1,3}(?:\.\d{1,3}){3}):443", log_tail)))
                        if logged_peers:
                            row["actual_remote_ips"] = logged_peers
                            row["actual_remote_source"] = "xray_dial_log"
                    detail = f"{exc} {log_tail}"
                    code = exc.code if isinstance(exc, DiagnosticError) else classify_error(detail)
                    if row["actual_remote_ips"] and set(row["actual_remote_ips"]) != {edge}:
                        code = "INVALID_TEST_PATH"
                    if code in ("WS_UPGRADE_FAILED", "CLOUDFLARE_HTTP_ERROR", "ORIGIN_UNREACHABLE"):
                        row["tls"] = "PASS"
                    row.update(result=code, failure_stage=("path" if code == "INVALID_TEST_PATH" else
                              "config" if code in ("XRAY_CONFIG_INVALID", "UNSUPPORTED_PROFILE_FEATURE") else
                              "transport" if row["tls"] == "UNKNOWN" else "health"), error=str(exc)[:300])
                finally:
                    terminate_process(process)
    except DiagnosticError as exc:
        row.update(result=exc.code, failure_stage="config", error=exc.detail)
    except OSError as exc:
        code = "TEMP_CLEANUP_FAILED" if row["result"] == "WORKING" else "XRAY_START_FAILED"
        row.update(result=code, failure_stage="cleanup" if code == "TEMP_CLEANUP_FAILED" else "process",
                   error=str(exc)[:300])
    if identifier and row.get("error"):
        row["error"] = row["error"].replace(identifier, "<redacted>")
    row["duration_ms"] = round((time.monotonic() - start) * 1000)
    return row


def scan(binary, domain, identifier, candidates, profiles, timeout, concurrency, max_success, origin_ip=None):
    results, working = [], []
    iterator = iter(candidates)
    def edge_task(edge):
        rows = []
        for profile in profiles:
            row = probe(binary, domain, identifier, edge, profile, timeout, origin_ip)
            rows.append(row)
            if row["result"] == "INVALID_TEST_PATH":
                break
        return edge, rows
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=concurrency)
    try:
        pending = {}
        def submit_next():
            try:
                edge = next(iterator)
            except StopIteration:
                return
            pending[pool.submit(edge_task, edge)] = edge
        for _ in range(concurrency):
            submit_next()
        while pending:
            done, _ = concurrent.futures.wait(pending, return_when=concurrent.futures.FIRST_COMPLETED)
            for future in done:
                pending.pop(future)
                edge, rows = future.result()
                results.extend(rows)
                if any(row["result"] == "WORKING" for row in rows):
                    working.append(edge)
                for row in rows:
                    print(f"{edge} {row['profile']}: {row['result']} ({row['duration_ms']}ms), TCP={row['tcp']}, TLS={row['tls']}, WS={row['transport']}, Relay={row['relay']}, health={row['health']}, actual_remote={','.join(row['actual_remote_ips']) or 'UNOBSERVED'}", flush=True)
                if len(working) < max_success:
                    submit_next()
    except BaseException:
        stop_all()
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    else:
        pool.shutdown(wait=True)
    return results, working[:max_success]


def conclusion(results, uploads=None):
    patt = [r for r in results if r["profile"] == "patt-current" and r["result"] == "WORKING"]
    vanilla = [r for r in results if r["profile"] == "vanilla" and r["result"] == "WORKING"]
    vanilla_edges = {r["cloudflare_ip"] for r in vanilla}
    differential = [r for r in patt if r["cloudflare_ip"] not in vanilla_edges]
    if differential:
        message = f"Patt reached GOST where vanilla failed on {len(differential)} tested edge(s); upload throttling remains unverified."
    elif patt and vanilla:
        message = "Both profiles reached GOST; connectivity alone does not establish a throttling fix."
    elif vanilla:
        message = "Vanilla reached GOST but Patt failed on the tested edges; this Patt profile is not a connectivity improvement here."
    elif any(r["tls"] == "PASS" and r["relay"] != "PASS" for r in results):
        message = "Cloudflare transport worked but diagnostic server routing or Relay health failed."
    else:
        message = "Patt did not restore the complete Cloudflare-to-Relay path on this network."
    if uploads is not None:
        if any(r.get("upload", {}).get("complete") for r in uploads):
            message += " A 64 KiB upload reached the receipt service; sustained throttling remains untested."
        elif uploads:
            message += " The tiny upload verification failed."
        else:
            message += " Upload was skipped because no Patt-working edge was found."
    return message


def save_report(report, directory=REPORT_DIR):
    Path(directory).mkdir(parents=True, exist_ok=True)
    path = Path(directory) / f"patt-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{os.getpid()}.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return path


def dry_run(domain, candidates, profiles, identifier, binary):
    print(f"Domain: {domain}\nCloudflare candidates: {', '.join(candidates)}")
    print("Topology: local SOCKS -> Xray TLS/WebSocket -> selected Cloudflare IP:443 -> "
          f"{domain}{PATH} -> nginx -> server Xray 127.0.0.1:10004 -> GOST API 127.0.0.1:18080")
    print("Local port: ephemeral 127.0.0.1 port chosen per attempt; server ports: 10004, 18080 (optional upload: 10005)")
    print("Profiles: " + ", ".join(p["id"] for p in profiles))
    print("Commands: xray version; xray run -test -c <temporary-config>; xray run -c <temporary-config>")
    for profile in profiles:
        config = client_config(domain, candidates[0], identifier or str(uuid.UUID(int=0)), profile, 19090)
        validate_path(config, candidates[0], domain)
        config["outbounds"][1]["settings"]["vnext"][0]["users"][0]["id"] = "<redacted>"
        print(f"Generated {profile['id']} Xray config (sample edge, sample local port):")
        print(json.dumps(config, indent=2))
    print(f"Xray binary: {binary}; dry-run opened no network connections and changed no server state.")


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "diagnose":
        argv = argv[1:]
    parser = argparse.ArgumentParser(prog="ovpn diagnose patt", description="Compare vanilla and Patt Xray TLS over Cloudflare; production tunnel stays untouched.")
    parser.add_argument("mode", nargs="?", default="patt", choices=["patt"])
    parser.add_argument("action", nargs="?", choices=["cleanup"], help="on the server, remove the persistent diagnostic endpoint")
    parser.add_argument("--dry-run", action="store_true", help="show topology and redacted configs without connections")
    parser.add_argument("--verify-upload", action="store_true", help="after scan, upload 64 KiB through at most two Patt-working edges")
    parser.add_argument("--max-success", type=int, default=4, help="stop scheduling after this many working edges (4)")
    parser.add_argument("--concurrency", type=int, default=10, help="maximum parallel edge probes (10)")
    parser.add_argument("--timeout", type=float, default=5, help="per-operation timeout in seconds (5)")
    parser.add_argument("--edge", action="append", help="test only this Cloudflare IPv4; repeatable")
    parser.add_argument("--config", type=Path, default=PATT_SETTINGS, help="diagnostic UUID config file (.state/patt.json)")
    parser.add_argument("--xray", type=Path, help="Xray binary path (default: tunnel/xray[.exe])")
    parser.add_argument("--origin-ip", help="known origin IP, used as an extra direct-path guard")
    parser.add_argument("--domain", help="server domain for `cleanup` (on the server only)")
    args = parser.parse_args(argv)
    if args.action == "cleanup":
        if os.name == "nt" or not args.domain:
            parser.error("cleanup runs on the Linux Relay host and requires --domain")
        script = ROOT / "tunnel" / "patt-server.sh"
        return subprocess.call(["bash", str(script), "cleanup", args.domain])
    if args.max_success < 1 or args.concurrency < 1 or args.timeout <= 0:
        parser.error("max-success, concurrency and timeout must be positive")
    if args.origin_ip:
        try:
            args.origin_ip = str(ipaddress.IPv4Address(args.origin_ip))
        except ipaddress.AddressValueError:
            parser.error("--origin-ip must be an IPv4 address")
    domain, identifier = load_settings(args.config)
    known_candidates = edge_candidates()
    candidates = list(dict.fromkeys(args.edge or known_candidates))
    if any(edge not in known_candidates for edge in candidates):
        raise DiagnosticError("INVALID_TEST_PATH", "--edge must be an address from the existing Cloudflare scanner pool")
    for edge in candidates:
        client_config(domain, edge, identifier or str(uuid.UUID(int=0)), load_profile("vanilla"), 19090)
    profiles = [load_profile(name) for name in ("vanilla", "patt-current")]
    binary = xray_binary(args.xray)
    if args.dry_run:
        dry_run(domain, candidates, profiles, identifier, binary)
        return 0
    if not identifier:
        raise DiagnosticError("CONFIG_MISSING", f"put server diagnostic UUID in {args.config}")
    version = xray_version(binary)
    print(f"{version}\nDomain: {domain}; candidates: {len(candidates)}; maximum working edges: {args.max_success}")
    results, working = scan(binary, domain, identifier, candidates, profiles, args.timeout,
                            args.concurrency, args.max_success, args.origin_ip)
    uploads = []
    if args.verify_upload:
        patt_working = [r["cloudflare_ip"] for r in sorted(results, key=lambda r: r["duration_ms"])
                        if r["profile"] == "patt-current" and r["result"] == "WORKING"]
        for edge in patt_working[:2]:
            row = probe(binary, domain, identifier, edge, profiles[1], args.timeout, args.origin_ip, upload=True)
            uploads.append(row)
            print(f"UPLOAD {edge}: {row['result']} {row.get('upload', '')}")
    report = {"domain": domain, "relay": "GOST API 127.0.0.1:18080 via diagnostic server Xray",
              "tested_profiles": [p["id"] for p in profiles], "xray_version": version,
              "results": results, "working_edges": working, "upload_verification": uploads,
              "conclusion": conclusion(results, uploads if args.verify_upload else None)}
    path = save_report(report)
    print(f"Conclusion: {report['conclusion']}\nReport: {path}")
    return 0 if working else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        stop_all()
        print("Interrupted; diagnostic Xray subprocesses stopped.", file=sys.stderr)
        raise SystemExit(130)
    except DiagnosticError as exc:
        stop_all()
        print(str(exc), file=sys.stderr)
        raise SystemExit(2)
