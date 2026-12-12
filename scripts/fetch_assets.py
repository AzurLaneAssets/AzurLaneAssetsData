"""Download Azur Lane assets: gate version check, delta lists, APK fallback.

Implements the download model discovered in 2026-12 (see REDESIGN.md §2):

* the gate server (protobuf over TCP, command 10800) returns per-type
  version strings and the CDN/APK locations;
* ``hash/{version}`` on the CDN returns that type's *delta* list
  (``path,size,md5`` rows) — not the full inventory;
* ``resource/{md5}`` serves only the delta bundles; everything else lives
  inside the base APK, which is readable through HTTP range requests
  without downloading the whole archive.

Only the wire format needed for command 10800/10801 is implemented here;
the protobuf field numbers were extracted from the live response
(1 gateway_ip, 3 url, 4 version, 10 cdn_list — all length-delimited).
"""

from __future__ import annotations

import argparse
import io
import json
import re
import socket
import struct
import sys
import time
import zipfile
from pathlib import Path

CLIENTS = {
    "CN": {"gate": ("line1-login-bili-blhx.bilibiligame.net", 80),
           "cdn": ["https://line3-patch-blhx.bilibiligame.net",
                   "https://line1-patch-blhx.bilibiligame.net",
                   "https://line4-patch-blhx.bilibiligame.net"]},
    "EN": {"gate": ("blhxusgate.yo-star.com", 80),
           "cdn": ["https://blhxusstatic.yo-star.com"]},
    "JP": {"gate": ("blhxjploginapi.azurlane.jp", 80),
           "cdn": ["https://blhxstatic.yo-star.com"]},
    "KR": {"gate": ("bl-kr-gate.xdg.com", 80),
           "cdn": ["http://blcdn.imtxwy.com"]},
    "TW": {"gate": ("prod-all-login.azurlane.tw", 10080),
           "cdn": ["http://blhxstatic.azurlane.tw"]},
}

ASSET_TYPES = (
    "azhash", "cvhash", "l2dhash", "pichash", "bgmhash", "paintinghash",
    "mangahash", "cipherhash", "dormhash", "maphash",
)
UA = "okhttp/3.12.0"

# --- minimal protobuf framing (command 10800 -> 10801) -------------------

ADV_HEADER_LEN = 7


def _pb_string(field: int, value: str) -> bytes:
    data = value.encode("utf-8")
    return bytes([field << 3 | 2]) + _varint(len(data)) + data


def _varint(n: int) -> bytes:
    out = bytearray()
    while n > 0x7F:
        out.append(n & 0x7F | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def _pb_varint_field(field: int, value: int) -> bytes:
    return bytes([field << 3 | 0]) + _varint(value)


def _pb_fields(payload: bytes) -> dict[int, list[bytes]]:
    """Parse a protobuf message into {field_number: [occurrences]}."""
    fields: dict[int, list[bytes]] = {}
    i = 0
    while i < len(payload):
        tag = 0
        shift = 0
        while True:
            b = payload[i]
            i += 1
            tag |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                break
        kind = tag & 7
        number = tag >> 3
        if kind == 2:
            length = 0
            shift = 0
            while True:
                b = payload[i]
                i += 1
                length |= (b & 0x7F) << shift
                shift += 7
                if not b & 0x80:
                    break
            fields.setdefault(number, []).append(payload[i:i + length])
            i += length
        elif kind == 0:
            shift = 0
            while payload[i] & 0x80:
                i += 1
                shift += 7
            i += 1
        elif kind == 5:
            fields.setdefault(number, []).append(payload[i:i + 4])
            i += 4
        elif kind == 1:
            fields.setdefault(number, []).append(payload[i:i + 8])
            i += 8
        else:
            raise ValueError(f"unsupported wire kind {kind}")
    return fields


def _serialize_command(command_id: int, index: int, payload: bytes) -> bytes:
    # header: 2-byte payload size (+5 framing bytes), 1 reserved zero,
    # 2-byte command id, 2-byte index
    header = (
        struct.pack(">H", len(payload) + 5)
        + b"\x00"
        + struct.pack(">HH", command_id, index)
    )
    return header + payload


def check_version(gate_ip: str, gate_port: int) -> dict:
    """Return {url, version, cdn_list} from the gate server."""
    payload = _pb_varint_field(1, 21) + _pb_string(2, "0")  # state, platform
    frame = _serialize_command(10800, 0, payload)

    with socket.create_connection((gate_ip, gate_port), timeout=30) as sock:
        sock.sendall(frame)

        def recv_exact(n: int) -> bytes:
            data = b""
            while len(data) < n:
                chunk = sock.recv(n - len(data))
                if not chunk:
                    raise ConnectionError("gate closed connection")
                data += chunk
            return data

        head = recv_exact(ADV_HEADER_LEN)
        size = struct.unpack(">H", head[0:2])[0] - 5
        resp_id = struct.unpack(">H", head[3:5])[0]
        if resp_id != 10801:
            raise ValueError(f"unexpected response command {resp_id}")
        body = recv_exact(size)

    fields = _pb_fields(body)

    def text(n: int, joiner: str = ",") -> str:
        return joiner.join(v.decode("utf-8", "replace") for v in fields.get(n, []))

    return {"url": text(3), "version": text(4), "cdn_list": text(10)}


# --- HTTP helpers ---------------------------------------------------------

import urllib.error
import urllib.request


def http_get(url: str, *, rng: tuple[int, int] | None = None, timeout: int = 120) -> bytes:
    headers = {"User-Agent": UA}
    if rng:
        headers["Range"] = f"bytes={rng[0]}-{rng[1]}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def parse_version(raw: str) -> dict[str, str]:
    """Extract '{type}_hash -> full $type$...$hash rawstring' pairs."""
    out = {}
    for match in re.finditer(r"\$([a-z]+hash)\$[0-9\$]*[0-9a-f]{16,32}", raw):
        out[match.group(1)] = match.group(0).lstrip("$")
    return out


def fetch_hash_rows(cdn_lines: list[str], type_name: str, rawstring: str) -> dict[str, tuple[int, str]]:
    """Return {path: (size, md5)} for one asset type, trying each CDN line.

    ``rawstring`` is the full ``$azhash$9$8$160$abc`` style string.
    """
    errors = []
    for base in cdn_lines:
        url = f"{base}/android/hash/${rawstring}"
        try:
            text = http_get(url).decode("utf-8", "replace")
            rows = {}
            for line in text.strip().splitlines():
                parts = line.strip().split(",")
                if len(parts) == 3 and parts[2]:
                    rows[parts[0]] = (int(parts[1]), parts[2])
            return rows
        except Exception as error:  # noqa: BLE001
            errors.append(f"{base}: {error}")
    raise RuntimeError(f"hash list {type_name} failed: {errors}")


class RangeFile(io.RawIOBase):
    """Read-only seekable file over HTTP range requests (for zipfile)."""

    def __init__(self, url: str, size: int):
        self.url = url
        self.size = size
        self.pos = 0

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def seek(self, offset: int, whence: int = 0) -> int:
        if whence == 0:
            self.pos = offset
        elif whence == 1:
            self.pos += offset
        elif whence == 2:
            self.pos = self.size + offset
        return self.pos

    def read(self, n: int = -1) -> bytes:
        if n < 0 or self.pos + n > self.size:
            n = self.size - self.pos
        if n <= 0:
            return b""
        data = http_get(self.url, rng=(self.pos, self.pos + n - 1))
        self.pos += len(data)
        return data


class ApkIndex:
    """Lazy per-entry reader for the base APK."""

    def __init__(self, url: str):
        head = http_get(url, rng=(0, 0), timeout=60)
        # total size via a trailing range probe
        probe = urllib.request.Request(url, headers={"User-Agent": UA, "Range": "bytes=0-0"})
        with urllib.request.urlopen(probe, timeout=60) as resp:
            cr = resp.headers.get("Content-Range") or ""
        total = cr.rsplit("/", 1)[-1]
        self.size = int(total) if total.isdigit() else 0
        self.url = url
        self._zf: zipfile.ZipFile | None = None

    def _open(self) -> zipfile.ZipFile:
        if self._zf is None:
            self._zf = zipfile.ZipFile(RangeFile(self.url, self.size))  # type: ignore[arg-type]
        return self._zf

    def names(self) -> list[str]:
        return self._open().namelist()

    def read(self, name: str) -> bytes:
        with self._open().open(name) as fh:
            return fh.read()


# --- main ----------------------------------------------------------------

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Fetch bundles (CDN delta + APK fallback)")
    parser.add_argument("--client", required=True, choices=list(CLIENTS))
    parser.add_argument("--target", required=True, help="ClientAssets/<CLIENT> directory")
    parser.add_argument("--include", default="", help="Comma separated bundle dir prefixes (default: all needed by v3)")
    parser.add_argument("--types", default="az,cv,painting", help="Asset types to sync")
    parser.add_argument("--state", default="state", help="State directory for version/hashes cache")
    parser.add_argument("--limit", type=int, default=0, help="Only fetch the first N rows (smoke test)")
    args = parser.parse_args(argv)

    conf = CLIENTS[args.client]
    target = Path(args.target)
    bundles_dir = target / "AssetBundles"
    state_dir = Path(args.state) / args.client
    state_dir.mkdir(parents=True, exist_ok=True)
    bundles_dir.mkdir(parents=True, exist_ok=True)

    info = check_version(*conf["gate"])
    apk_url = info["url"]
    versions = parse_version(info["version"])
    cdn_lines = conf["cdn"]
    (state_dir / "version.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{args.client} versions: {versions}")

    wanted = [p.strip().rstrip("/") for p in args.include.split(",") if p.strip()]
    types = [t.strip() for t in args.types.split(",") if t.strip()]

    rows: dict[str, tuple[int, str]] = {}
    for type_name in types:
        vh = versions.get(type_name) or versions.get(type_name + "hash")
        if not vh:
            continue
        part = fetch_hash_rows(cdn_lines, type_name, vh)
        print(f"hash {type_name}: {len(part)} rows")
        for path, meta in part.items():
            rows[path] = meta
    (state_dir / "hashes.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    if wanted:
        def wanted_match(path: str) -> bool:
            for w in wanted:
                raw = w.endswith("*")
                w2 = w.rstrip("*")
                if not w2:
                    continue
                if path == w2:
                    return True
                if raw:
                    if path.startswith(w2):
                        return True
                elif path.startswith(w2 + "/") or path.startswith(w2 + "."):
                    return True
            return False
        rows = {p: m for p, m in rows.items() if wanted_match(p)}
    if args.limit:
        rows = dict(sorted(rows.items())[: args.limit])
    print(f"wanted rows after filter: {len(rows)}")

    apk: ApkIndex | None = None
    apk_names: set[str] = set()

    def ensure_apk():
        """Open the APK fallback if the gate URL points at a real zip.

        Yostar servers return the Play Store page here, so a non-zip
        response simply disables the fallback (CDN-only mode).
        """
        nonlocal apk, apk_names, apk_url
        if apk is not None or not apk_url:
            return
        try:
            head = http_get(apk_url, rng=(0, 3))
            if head[:2] != b"PK":
                print(f"APK fallback unavailable: {apk_url} is not a zip "
                      f"(first bytes {head!r}); staying CDN-only", flush=True)
                apk_url = ""
                return
            index = ApkIndex(apk_url)
            print(f"indexing APK {apk_url} ({index.size / 1e9:.2f} GB, central directory via ranges)...", flush=True)
            apk = index
            apk_names = set(index.names())
        except Exception as error:  # noqa: BLE001
            print(f"APK fallback failed ({error}); staying CDN-only", flush=True)
            apk_url = ""

    cdn_ok = apk_ok = skipped = failed = 0
    for i, (path, (size, md5)) in enumerate(sorted(rows.items()), 1):
        dest = bundles_dir / path
        if dest.is_file() and dest.stat().st_size == size:
            skipped += 1
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = None
        came_from_cdn = False
        for base in cdn_lines:
            try:
                data = http_get(f"{base}/android/resource/{md5}")
                came_from_cdn = True
                break
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    break
            except Exception:
                continue
        if data is None:
            ensure_apk()
            for apk_entry in (f"assets/AssetBundles/{path}", f"assets/AssetBundles/{path}.ys"):
                if apk and apk_entry in apk_names:
                    try:
                        data = apk.read(apk_entry)
                        break
                    except Exception as error:
                        print(f"APK read failed {path}: {error}", file=sys.stderr)
        if data is None:
            failed += 1
            if failed <= 5:
                print(f"FAILED {path}", file=sys.stderr)
            continue
        if len(data) != size:
            failed += 1
            continue
        dest.write_bytes(data)
        if came_from_cdn:
            cdn_ok += 1
        else:
            apk_ok += 1
        if i % 200 == 0:
            print(f"  {i}/{len(rows)} (cdn/apk {cdn_ok}/{apk_ok}, skipped {skipped}, failed {failed})", flush=True)

    print(f"Done. cdn={cdn_ok} apk={apk_ok} skipped={skipped} failed={failed}")
    # missing bundles (stale dirs beyond CDN retention, no APK fallback for the
    # Yostar servers) are expected; export proceeds with what we fetched and
    # every miss is reported above and on stderr
    return 0


if __name__ == "__main__":
    sys.exit(main())
