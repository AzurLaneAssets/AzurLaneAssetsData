"""Build Fernando2603-style entity indexes from configs + export manifests.

Inputs (per client):
* ``config_cache/<CLIENT>/*.lua``   — game tables via :mod:`naming`;
* ``<dataset>/manifest/<CLIENT>-AssetBundles.jsonl`` — art export manifest;
* ``<dataset>/manifest/<CLIENT>-audio.jsonl``        — audio export manifest.

Outputs (``entity/<CLIENT>/``), all entity-keyed flat JSON with direct
HuggingFace links, mirroring the Fernando2603/AzurLane repo layout:

* ``ship.json``       — array of ship records (gid, cid, names, type, ...);
* ``ship_skin.json``  — dict by gid: ``{gid, name, skins: {skin_id: {...}}}``
  with ``painting``/``painting_n``/``banner``/``chibi``/``qicon``/
  ``shipyard``/``background`` links plus ``voicelines`` (event -> link);
* ``equipment.json``  — dict by equipment id with ``icon`` link;
* ``bgm.json``        — dict by track: ``{"link": url}``;
* ``sfx.json``        — dict by sfx stem: ``{"link": url}``;
* ``voiceline.json``  — dict by skin id: ``{event: link}``.

Records with no exported asset still appear, with ``null`` links, exactly
like the reference repo. Art resources are exported once per painting
stem; every skin sharing that stem points at the same files, which is how
the reference repo does it too.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import naming  # noqa: E402

CLIENTS = ("EN", "CN", "JP", "KR", "TW")
REPO = "w3cww/AzurLaneData"
HF_BASE = f"https://huggingface.co/datasets/{REPO}/resolve/main"

SHIP_TYPE_NAMES = {
    1: "Aircraft Carrier", 2: "Light Cruiser", 3: "Heavy Cruiser",
    4: "Light Armor", 5: "Destroyer", 6: "Heavy Armor", 7: "Submarine",
    8: "Aviation Cruisers", 9: "Battlecruiser", 10: "Battleship",
    11: "Light Carrier", 12: "Repair Ship", 13: "Missile Destroyer",
    14: "Missile Cruiser", 15: "Missile Battleship", 17: "Submarine Carrier",
    18: "Large cruiser",
}
NATIONALITY_NAMES = {
    1: "Eagle Union", 2: "Royal Navy", 3: "Sakura Empire", 4: "Iron Blood",
    5: "Dragon Empery", 6: "Sardegna Empire", 7: "Northern Parliament",
    8: "Iris Liberte", 96: "Vichya Dominion", 97: "Iron Blood", 98: "NEV",
    101: "Union Pacific", 102: "Ultramarine",
}

# manifest kind -> ship_skin resource key
FILE_KINDS = {
    "icon.png": "icon",
    "qicon.png": "qicon",
    "banner.png": "banner",
    "shipyard.png": "shipyard",
    "background.png": "background",
}


def link(path: str | None) -> str | None:
    if not path:
        return None
    return HF_BASE + "/" + urllib.parse.quote(str(path).replace("\\", "/"), safe="/")


def read_manifest(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def rel_out(entry: dict) -> str:
    """Manifest ``out`` field relative to the dataset root."""
    out = entry["out"].replace("\\", "/")
    return out[3:] if out[:3] in ("CN/", "EN/", "JP/", "KR/", "TW/") else out


class AssetMap:
    """painting stem -> exported resources, built from the art manifest."""

    def __init__(self) -> None:
        self.stems: dict[str, dict] = defaultdict(dict)
        self.equip_icons: dict[str, str] = {}
        self.voicelines: dict[int, dict[str, str]] = defaultdict(dict)
        self.dorm3d: dict[int, dict[str, str]] = defaultdict(dict)

    def add_art(self, entry: dict) -> None:
        entity = entry.get("entity") or {}
        rel = rel_out(entry)
        kind = entry.get("kind", "")
        stem = entity.get("stem")
        if kind in ("painting", "painting-n") and stem:
            key = "painting_n" if kind == "painting-n" else "painting"
            self.stems[stem].setdefault(key, rel)
        elif kind == "chibi" and stem:
            self.stems[stem].setdefault("chibi", rel)
        elif kind == "face" and stem:
            self.stems[stem].setdefault("faces", []).append(rel)
        elif kind in FILE_KINDS and stem:
            self.stems[stem].setdefault(FILE_KINDS[kind], rel)
        elif kind == "equipment":
            self.equip_icons.setdefault(str(entity.get("equip") or ""), rel)

    def add_audio(self, entry: dict) -> None:
        entity = entry.get("entity") or {}
        rel = rel_out(entry)
        kind = entry.get("kind", "")
        skin = entity.get("skin")
        event = entity.get("event")
        if kind == "voiceline" and skin and event:
            self.voicelines[skin].setdefault(event, rel)
        elif kind == "dorm3d" and skin and event:
            self.dorm3d[skin].setdefault(event, rel)


def build_ship_json(client: str) -> list[dict]:
    """Fernando-style flat array of ship records."""
    ships = naming.ships(client)
    groups: dict[int, list[dict]] = defaultdict(list)
    for key, rec in ships.items():
        if key.isdigit():
            groups[int(key) // 10].append(rec)

    out = []
    for gid in sorted(groups):
        base = groups[gid][0]
        name = naming.ship_names(client).get(str(gid), "")
        out.append({
            "gid": gid,
            "cid": int(base.get("id", 0)),
            "name": name,
            "codename": name,
            "nationality": NATIONALITY_NAMES.get(base.get("nationality"),
                                                 base.get("nationality")),
            "type": SHIP_TYPE_NAMES.get(base.get("type"), base.get("type")),
            "rarity": base.get("rarity"),
            "stars": base.get("star"),
            "armor": base.get("armor"),
        })
    return out


def build_ship_skin_json(client: str, art: AssetMap) -> dict:
    """Dict by gid with per-skin resources and voicelines."""
    skin_index = naming.skin_index(client)

    # stem -> every skin id whose painting field is that stem
    stem_skins: dict[str, list[str]] = defaultdict(list)
    for skin_key, entry in skin_index.items():
        stem_skins[entry["painting"]].append(skin_key)

    out = {}
    by_gid: dict[int, list[str]] = defaultdict(list)
    for skin_key, entry in skin_index.items():
        by_gid[entry["gid"]].append(skin_key)

    for gid in sorted(by_gid):
        ship = naming.ship_names(client).get(str(gid), "")
        skin_out = {}
        for skin_key in sorted(by_gid[gid]):
            entry = skin_index[skin_key]
            stem = entry["painting"]
            res = art.stems.get(stem) or art.stems.get(stem[:-2] if stem.endswith("_n") else stem) or {}
            faces = res.get("faces") or []
            skin_out[skin_key] = {
                "id": int(skin_key),
                "gid": gid,
                "name": entry["name"],
                "type": "Default" if int(skin_key) == gid * 10 else "Skin",
                "painting": link(res.get("painting")),
                "painting_n": link(res.get("painting_n")),
                "chibi": link(res.get("chibi")),
                "banner": link(res.get("banner")),
                "icon": link(res.get("icon")),
                "qicon": link(res.get("qicon")),
                "shipyard": link(res.get("shipyard")),
                "background": link(res.get("background")),
                "faces": [link(f) for f in faces] or None,
                "voicelines": {event: link(path) for event, path
                               in sorted(art.voicelines.get(int(skin_key), {}).items())} or None,
                "dorm3d": {event: link(path) for event, path
                           in sorted(art.dorm3d.get(int(skin_key), {}).items())} or None,
            }
        out[str(gid)] = {"gid": gid, "name": ship, "skins": skin_out}
    return out


def build_equipment_json(client: str, art: AssetMap) -> dict:
    equips = naming.equips(client)
    out = {}
    for key, rec in equips.items():
        if not key.isdigit():
            continue
        out[key] = {
            "id": int(key),
            "name": rec.get("name"),
            "type": rec.get("type"),
            "rarity": rec.get("rarity"),
            "icon": link(art.equip_icons.get(key)),
        }
    # icons exported from bundles without a config record (special items)
    for key in sorted(art.equip_icons):
        if key not in out:
            try:
                eid = int(key)
            except ValueError:
                continue
            out[key] = {"id": eid, "name": None, "type": None,
                        "rarity": None, "icon": link(art.equip_icons[key])}
    return out


def build_audio_json(manifest_entries: list[dict], kind: str,
                     key_field: str, title_of=None) -> dict:
    """``{key: {"link": url}}`` for bgm / sfx."""
    out = {}
    for entry in manifest_entries:
        entity = entry.get("entity") or {}
        key = entity.get(key_field)
        if entry.get("kind") != kind or not key:
            continue
        record = {"link": link(rel_out(entry))}
        if title_of:
            title = title_of.get(str(key))
            if title:
                record["title"] = title
        out.setdefault(str(key), record)
    return out


def build_voiceline_json(client: str, art: AssetMap) -> dict:
    """``{skin_id: {event: link}}`` with dorm3d voices included."""
    out = {}
    for skin_id in sorted({**art.voicelines, **art.dorm3d}):
        events = dict(art.voicelines.get(skin_id, {}))
        events.update(art.dorm3d.get(skin_id, {}))
        out[str(skin_id)] = {event: link(path)
                             for event, path in sorted(events.items())}
    return out


def build_for_client(client: str, dataset: Path, out_dir: Path) -> None:
    art = AssetMap()
    for entry in read_manifest(dataset / "manifest" / f"{client}-AssetBundles.jsonl"):
        art.add_art(entry)
    audio_entries = read_manifest(dataset / "manifest" / f"{client}-audio.jsonl")
    for entry in audio_entries:
        art.add_audio(entry)

    dest = out_dir / client
    dest.mkdir(parents=True, exist_ok=True)
    outputs = {
        "ship.json": build_ship_json(client),
        "ship_skin.json": build_ship_skin_json(client, art),
        "equipment.json": build_equipment_json(client, art),
        "bgm.json": build_audio_json(audio_entries, "bgm", "track",
                                     naming.bgm_titles()),
        "sfx.json": build_audio_json(audio_entries, "sound-effect", "track"),
        "voiceline.json": build_voiceline_json(client, art),
    }
    for fname, payload in outputs.items():
        (dest / fname).write_text(
            json.dumps(payload, ensure_ascii=False, indent=1) + "\n",
            encoding="utf-8")
        print(f"{client}/{fname}: {len(payload)} records")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", default="dataset")
    parser.add_argument("--output", default="entity")
    parser.add_argument("--clients", default=",".join(CLIENTS))
    args = parser.parse_args()

    dataset = Path(args.dataset)
    out_dir = Path(args.output)
    for client in args.clients.split(","):
        client = client.strip().upper()
        build_for_client(client, dataset, out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
