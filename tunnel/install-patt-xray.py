#!/usr/bin/env python3
"""Install the exact Patterniha Xray binary bundled by PattN 7.25.2-P28."""
import argparse
import hashlib
import io
from pathlib import Path
import platform
import subprocess
import tempfile
import urllib.request
import zipfile

SOURCE_REPOSITORY = "patterniha/Xray-core"
RELEASE = "v26.9.13"
COMMIT = "67191ffced1a148c9220967abd0554c7e8f859c6"
ASSET_URL = "https://github.com/patterniha/Xray-core/releases/download/v26.9.13/Xray-windows-64.zip"
ASSET_SHA256 = "b628b8a56c830efeaedc32aa9902061eb4abdf41a90008686001934b61ac5024"
BINARY_SHA256 = "2134ebcc714b7da77df6da5c0eeabc732c1c9fdedf6e8620805594128c2a3b0f"
PATTN_RELEASE = "7.25.2-P28"
PATTN_ARCHIVE_SHA256 = "24b1a845748822a5c01e7c3abb711dc4d84c1581f956cd4b84c3c86ecfba1f3b"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def install(dest):
    if (platform.system(), platform.machine().upper()) != ("Windows", "AMD64"):
        raise SystemExit("The pinned PattN binary is for Windows x64")
    if dest.exists():
        actual = sha256(dest.read_bytes())
        if actual != BINARY_SHA256:
            raise SystemExit(f"existing Patt Xray binary hash mismatch: {actual}")
    else:
        request = urllib.request.Request(ASSET_URL, headers={"User-Agent": "ovpn-pin Patt diagnostic"})
        with urllib.request.urlopen(request, timeout=90) as response:
            archive = response.read()
        if sha256(archive) != ASSET_SHA256:
            raise SystemExit("Patt Xray release archive SHA-256 mismatch")
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            binary = bundle.read("xray.exe")
        if sha256(binary) != BINARY_SHA256:
            raise SystemExit("Patt Xray binary SHA-256 mismatch")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as staged:
            staged.write(binary)
            staged_path = Path(staged.name)
        staged_path.replace(dest)
    version = subprocess.run([str(dest), "version"], capture_output=True, text=True, timeout=8)
    if version.returncode or not version.stdout.startswith("Xray 26.9.13 "):
        raise SystemExit("Patt Xray version check failed")
    print(f"engine=patt-xray version={version.stdout.splitlines()[0]}")
    print(f"source={SOURCE_REPOSITORY} release={RELEASE} commit={COMMIT}")
    print(f"binary_sha256={BINARY_SHA256} pattn_release={PATTN_RELEASE}")
    return dest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, default=Path(__file__).with_name("patt-xray.exe"))
    args = parser.parse_args()
    install(args.dest)


if __name__ == "__main__":
    main()
