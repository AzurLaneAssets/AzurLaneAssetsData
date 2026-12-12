"""Build the dorm3d bundle-prefix -> ship gid map.

The interactive dorm (dorm3d/drom3d/tianlangxing/nengdai) cue bundles are
named after the ship's *asset code name* (``dorm3d_aegir_telephone23``),
which appears in no config table. The mapping lives in the game's story
scripts (``gamecfg/story/dorm3d*.lua``): each one references both the
voice path (``event:/dorm/drom3d_aegir_hello14/...``) and the speaking
ship (``actorName = 49905``).

For every distinct prefix in the local hash lists we run one GitHub code
search for a story file that mentions it, fetch that file, and record the
``actorName`` gid. The result is cached to
``config_cache/dorm3d_prefix_map.json``.
"""
from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
import time
from pathlib import Path

REPO = "AzurLaneTools/AzurLaneLuaScripts"
OUT = Path("config_cache/dorm3d_prefix_map.json")

PREFIX_RE = re.compile(r"(?:dorm3d|drom3d|tianlangxing|tianlang|nengdai)_([A-Za-z0-9]+)")
VOICE_RE = re.compile(r"event:/dorm/([A-Za-z0-9_]+)")
ACTOR_RE = re.compile(r"actorName\s*=\s*(\d+)")


def gh_json(path: str) -> dict:
    r = subprocess.run(["gh", "api", path], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError(f"gh api {path}: {r.stderr.strip()[:200]}")
    return json.loads(r.stdout)


def fetch_blob(path: str) -> str:
    sha = gh_json(f"repos/{REPO}/contents/{path}")["sha"]
    blob = gh_json(f"repos/{REPO}/git/blobs/{sha}")
    return base64.b64decode(blob["content"]).decode("utf-8", "replace")


def main() -> int:
    map_path = OUT
    prefix_map: dict[str, int] = {}
    if map_path.is_file():
        prefix_map = json.loads(map_path.read_text(encoding="utf-8"))

    prefixes: set[str] = set()
    for hashfile in sorted(Path("state").glob("*/hashes-az.json")):
        rows = json.loads(hashfile.read_text(encoding="utf-8"))
        for path in rows:
            if "/" not in path:
                continue
            stem = path.split("/", 1)[1]
            m = PREFIX_RE.match(stem)
            if m and m.group(1) not in ("carwashing", "dorm3d"):
                prefixes.add(m.group(1).lower())
    if not prefixes:  # fall back to the checked-in snapshot
        csv = Path(".tmp/hashes-az.csv")
        if csv.is_file():
            for line in csv.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = line.strip().split(",")
                if len(parts) != 3 or not parts[0].startswith("cue/"):
                    continue
                stem = parts[0][4:]
                if stem.endswith(".b"):
                    stem = stem[:-2]
                m = PREFIX_RE.match(stem)
                if m and m.group(1) not in ("carwashing", "dorm3d"):
                    prefixes.add(m.group(1).lower())
    todo = sorted(p for p in prefixes if p not in prefix_map)
    print(f"prefixes: {len(prefixes)}, to resolve: {len(todo)}", flush=True)

    for i, prefix in enumerate(todo, 1):
        for token in (f"drom3d_{prefix}", f"dorm3d_{prefix}"):
            try:
                result = gh_json(f"search/code?q={token}+repo:{REPO}")
                items = result.get("items", [])
            except Exception as error:  # noqa: BLE001
                print(f"  search {prefix}: {error}", file=sys.stderr)
                time.sleep(5)
                continue
            # prefer CN story scripts that actually contain the speaker gid
            paths = [it["path"] for it in items
                     if it["path"].startswith("CN/gamecfg/story/")]
            paths += [it["path"] for it in items
                      if it["path"] not in paths]
            gid = None
            for path in paths[:4]:
                if "video" in Path(path).stem:
                    continue  # video scripts carry no actorName
                try:
                    text = fetch_blob(path)
                except Exception as error:  # noqa: BLE001
                    print(f"  fetch {path}: {error}", file=sys.stderr)
                    continue
                voices = VOICE_RE.findall(text)
                actors = ACTOR_RE.findall(text)
                for m in re.finditer(r"actorName\s*=\s*(\d+)", text):
                    window = text[m.start():m.start() + 2000]
                    if re.search(r"(?:dorm3d|drom3d)_[A-Za-z0-9]*" + re.escape(prefix), window, re.I):
                        gid = int(m.group(1))
                        break
                if gid is None and len(actors) == 1:
                    gid = int(actors[0])
                if gid is not None:
                    break
            if gid is not None:
                prefix_map[prefix] = gid
                print(f"  {prefix} -> {gid}")
                break
        time.sleep(2)  # code search rate limit

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(prefix_map, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"saved {len(prefix_map)} entries -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
