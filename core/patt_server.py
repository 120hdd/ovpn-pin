#!/usr/bin/env python3
"""Server-only Xray config generator and tiny optional upload receipt endpoint."""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
import uuid

PATH = "/ovpn-patt-test"


def server_config(identifier, domain):
    uuid.UUID(identifier)
    if not domain or any(c in domain for c in ' /\\\r\n'):
        raise ValueError("invalid domain")
    def local_out(tag, port):
        return {"tag": tag, "protocol": "freedom", "settings": {
            "redirect": f"127.0.0.1:{port}",
            "finalRules": [{"action": "allow", "network": "tcp", "ip": ["127.0.0.1"], "port": str(port)}]}}
    return {
        "log": {"loglevel": "info"},
        "inbounds": [{"tag": "patt-server", "listen": "127.0.0.1", "port": 10004,
                      "protocol": "vless", "settings": {"clients": [{"id": identifier}], "decryption": "none"},
                      "streamSettings": {"network": "ws", "security": "none",
                                         "wsSettings": {"path": PATH, "host": domain}}}],
        "outbounds": [{"tag": "blocked", "protocol": "blackhole"},
                      local_out("gost-health", 18080), local_out("upload-receipt", 10005)],
        "routing": {"domainStrategy": "AsIs", "rules": [
            {"type": "field", "inboundTag": ["patt-server"], "ip": ["127.0.0.1"],
             "port": "18080", "network": "tcp", "outboundTag": "gost-health"},
            {"type": "field", "inboundTag": ["patt-server"], "ip": ["127.0.0.1"],
             "port": "10005", "network": "tcp", "outboundTag": "upload-receipt"}]}}


class Receipt(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/upload":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            length = -1
        if not 0 <= length <= 262144:
            self.send_error(413)
            return
        remaining = length
        digest = hashlib.sha256()
        while remaining:
            chunk = self.rfile.read(min(remaining, 8192))
            if not chunk:
                self.send_error(400)
                return
            digest.update(chunk)
            remaining -= len(chunk)
        body = json.dumps({"bytes_received": length, "sha256": digest.hexdigest()}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        print(format % args, file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    render = sub.add_parser("render", help="print isolated server Xray config")
    render.add_argument("--uuid", required=True)
    render.add_argument("--domain", required=True)
    sub.add_parser("upload", help="listen on 127.0.0.1:10005 for tiny upload receipts")
    args = parser.parse_args(argv)
    if args.command == "render":
        print(json.dumps(server_config(args.uuid, args.domain), indent=2))
    else:
        ThreadingHTTPServer(("127.0.0.1", 10005), Receipt).serve_forever()


if __name__ == "__main__":
    main()
