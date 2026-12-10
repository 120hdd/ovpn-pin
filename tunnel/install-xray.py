#!/usr/bin/env python3
"""Install the pinned official Xray sidecar, independently of GOST."""
import argparse
import hashlib
import io
import os
from pathlib import Path
import platform
import stat
import tempfile
import urllib.request
import zipfile

VERSION = "26.7.28"
ARCHIVES = {
    ("Windows", "AMD64"): ("Xray-windows-64.zip", "c7172078fca4711bcd92a4774dcd1822544579c58816197575c47533317fd8d1"),
    ("Linux", "x86_64"): ("Xray-linux-64.zip", "8195d909f1109b8f3d99eefe401a3c451d7bf4af71f24d3815420f77e5dd2a40"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, help="binary destination (default: tunnel/xray[.exe])")
    args = parser.parse_args()
    system = platform.system()
    machine = platform.machine()
    archive, expected = ARCHIVES.get((system, machine), (None, None))
    if not archive:
        parser.error(f"no pinned Xray archive for {system}/{machine}")
    dest = args.dest or Path(__file__).resolve().parent / ("xray.exe" if system == "Windows" else "xray")
    if dest.exists():
        print(f"Already present: {dest}; use the diagnostic's version check to verify it")
        return
    url = f"https://github.com/XTLS/Xray-core/releases/download/v{VERSION}/{archive}"
    req = urllib.request.Request(url, headers={"User-Agent": "ovpn-pin diagnostic installer"})
    with urllib.request.urlopen(req, timeout=60) as response:
        payload = response.read()
    actual = hashlib.sha256(payload).hexdigest()
    if actual != expected:
        raise SystemExit(f"Xray archive SHA-256 mismatch: {actual}")
    with zipfile.ZipFile(io.BytesIO(payload)) as bundle:
        name = "xray.exe" if system == "Windows" else "xray"
        matching = [item for item in bundle.namelist() if Path(item).name.lower() == name]
        if len(matching) != 1:
            raise SystemExit(f"expected one {name} in verified archive")
        binary = bundle.read(matching[0])
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
        tmp.write(binary)
        staged = Path(tmp.name)
    try:
        if system != "Windows":
            staged.chmod(staged.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        os.replace(staged, dest)
    finally:
        staged.unlink(missing_ok=True)
    print(f"Installed verified Xray v{VERSION}: {dest}")


if __name__ == "__main__":
    main()
