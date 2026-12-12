"""Fetch Lua config tables for all five servers via gh CLI (blob API).

Bypasses the machine's broken git/schannel TLS; gh's transport works.
Only the tables v3 actually needs — commander tables dropped.
"""
from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path

REPO = "AzurLaneTools/AzurLaneLuaScripts"
CLIENTS = ("EN", "CN", "JP", "KR", "TW")
FILES = (
    "sharecfgdata/ship_data_statistics.lua",
    "sharecfgdata/ship_skin_template.lua",
    "sharecfgdata/equip_data_statistics.lua",
    "sharecfgdata/equip_data_template.lua",
    "sharecfg/skill_data_template.lua",
)
# UR/研究舰的皮肤在 20 个分表里（主表只有一部分）
SKIN_SUBLIST = tuple(
    f"sharecfg/ship_skin_template_sublist/ship_skin_template_{i}.lua"
    for i in range(1, 21)
)


def gh_json(path: str) -> dict:
    r = subprocess.run(["gh", "api", f"repos/{REPO}/contents/{path}"],
                       capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError(f"gh api {path}: {r.stderr.strip()[:200]}")
    return json.loads(r.stdout)


def main() -> int:
    for client in CLIENTS:
        outdir = Path("config_cache") / client
        outdir.mkdir(parents=True, exist_ok=True)
        for rel in FILES + SKIN_SUBLIST:
            dest = outdir / Path(rel).name
            if dest.is_file() and dest.stat().st_size > 1000:
                print(f"{client}/{Path(rel).name}: cached")
                continue
            meta = gh_json(f"{client}/{rel}")
            sha = meta["sha"]
            r = subprocess.run(["gh", "api", f"repos/{REPO}/git/blobs/{sha}"],
                               capture_output=True, text=True, encoding="utf-8")
            blob = json.loads(r.stdout)
            data = base64.b64decode(blob["content"])
            dest.write_bytes(data)
            print(f"{client}/{Path(rel).name}: {len(data)} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
