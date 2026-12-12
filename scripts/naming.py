"""Resolve human-readable names for every asset family, per client.

Sources (all local, fetched by ``fetch_configs.py`` plus Fernando's JSON
already mirrored in ``entity/``):

* ``config_cache/<CLIENT>/ship_data_statistics.lua`` — ship group names,
  keyed by the config id (e.g. ``20101``); ``gid`` field maps to the
  group id used everywhere else.
* ``config_cache/<CLIENT>/ship_skin_template.lua`` — skin names and the
  ``painting`` stem that links skins to extracted assets.
* ``config_cache/<CLIENT>/equip_data_statistics.lua`` — equipment names.
* ``entity/bgm.json`` — BGM titles (mirrored from Fernando2603/AzurLane).
* Voice tracks need no table: cue track names are already the English
  event keys (``battle``, ``feeling1`` …).
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from lua_tables import parse_file

CLIENTS = ("EN", "CN", "JP", "KR", "TW")
CACHE = Path("config_cache")
ENTITY = Path("entity")

# 目录名/文件名里不能出现的东西（Windows 保留字符 + 控制字符）
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(name: str, fallback: str) -> str:
    """Sanitize a translated name for use as a directory name."""
    cleaned = _UNSAFE.sub("", name).strip().strip(".").strip()
    if not cleaned:
        return fallback
    return cleaned


@lru_cache(maxsize=None)
def ships(client: str) -> dict[str, dict]:
    """ship_data_statistics records keyed by config id (string)."""
    return parse_file(CACHE / client / "ship_data_statistics.lua")


@lru_cache(maxsize=None)
def skins(client: str) -> dict[str, dict]:
    """ship_skin_template records (main table + UR sublists) keyed by skin id."""
    out: dict[str, dict] = {}
    main = parse_file(CACHE / client / "ship_skin_template.lua")
    out.update(main)
    for extra in sorted(CACHE.glob(f"{client}/ship_skin_template_*.lua")):
        out.update(parse_file(extra))
    return out


@lru_cache(maxsize=None)
def equips(client: str) -> dict[str, dict]:
    """equip_data_statistics records keyed by equipment id (string)."""
    return parse_file(CACHE / client / "equip_data_statistics.lua")


def ship_names(client: str) -> dict[str, str]:
    """gid -> translated ship group name (default variant's name)."""
    out: dict[str, str] = {}
    for key, rec in ships(client).items():
        if not key.isdigit():
            continue
        gid = int(key) // 10  # cid = gid*10 + variant index
        name = rec.get("name")
        if isinstance(name, str) and name:
            out.setdefault(str(gid), name)
    return out


_NAMECODE_RE = re.compile(r"\{namecode[:.](\d+)\}", re.IGNORECASE)


def load_stem_index(client: str) -> dict[str, dict]:
    """painting stem -> {gid, skin, ship, skin_name} using this client's names."""
    names = ship_names(client)
    index: dict[str, dict] = {}
    for skin_key, info in skin_index(client).items():
        stem = info["painting"]
        entry = {
            "gid": info["gid"],
            "skin": int(skin_key),
            "ship": safe_name(names.get(str(info["gid"]), ""), ""),
            "skin_name": safe_name(info["name"], ""),
        }
        # keep the lowest skin id per stem (the canonical variant)
        prev = index.get(stem)
        if prev is None or entry["skin"] < prev["skin"]:
            index[stem] = entry
    return index


class StemResolver:
    """Resolve painting stems (and skin ids) to v3 skin directories."""

    def __init__(self, client: str, out_root):
        self.client = client
        self.out_root = Path(out_root)
        self.stems = load_stem_index(client)

    def entry_for_skin(self, skin_id: int) -> dict | None:
        """Manifest entity for a skin id, honouring the canonical variant."""
        for entry in self.stems.values():
            if entry["skin"] == skin_id:
                return entry
        # fall back: skin id may be a non-canonical variant of a known gid
        gid = skin_id // 10
        for entry in self.stems.values():
            if entry["gid"] == gid:
                return {**entry, "skin": skin_id,
                        "skin_name": entry["skin_name"] if skin_id != gid * 10 else ""}
        return None

    def dirs_for_skin(self, skin_id: int) -> tuple[Path, dict | None]:
        entry = self.entry_for_skin(skin_id)
        if entry is None:
            return self.out_root / "ship" / "_unmatched" / str(skin_id), None
        ship = entry["ship"] or str(entry["gid"])
        skin_dir = self.out_root / "ship" / ship
        if entry["skin"] != entry["gid"] * 10 and entry["skin_name"]:
            skin_dir = skin_dir / entry["skin_name"]
        return skin_dir, entry

    def dirs_for_gid(self, gid: int) -> tuple[Path, dict | None]:
        """Default-skin directory for a ship group id (voice bundles use gids)."""
        for entry in self.stems.values():
            if entry["gid"] == gid:
                ship = entry["ship"] or str(gid)
                return self.out_root / "ship" / ship, entry
        return self.out_root / "ship" / "_unmatched" / str(gid), None

    def dirs_for_stem(self, stem: str) -> tuple[Path, dict | None]:
        entry = self.stems.get(stem) or self.stems.get(
            stem[:-2] if stem.endswith("_n") else stem)
        if entry is None:
            return self.out_root / "ship" / "_unmatched" / stem, None
        ship = entry["ship"] or str(entry["gid"])
        skin_dir = self.out_root / "ship" / ship
        if entry["skin"] != entry["gid"] * 10 and entry["skin_name"]:
            skin_dir = skin_dir / entry["skin_name"]
        return skin_dir, entry


def skin_index(client: str) -> dict[str, dict]:
    """skin id -> {gid, name, painting} for every usable skin."""
    names = ship_names(client)
    out: dict[str, dict] = {}
    for key, rec in skins(client).items():
        if not key.isdigit():
            continue
        gid = rec.get("ship_group")
        if not isinstance(gid, int):
            gid = int(key) // 10
        name = rec.get("name")
        painting = rec.get("painting")
        if not (isinstance(name, str) and name
                and isinstance(painting, str) and painting):
            continue
        if _NAMECODE_RE.fullmatch(name.strip()):
            # default skins reference the ship's own name via placeholder
            name = names.get(str(gid), "")
            if not name:
                continue
        out[key] = {"gid": gid, "name": name, "painting": painting}
    return out


def equipment_names(client: str) -> dict[str, str]:
    """equipment id -> translated name."""
    out: dict[str, str] = {}
    for key, rec in equips(client).items():
        if not key.isdigit():
            continue
        name = rec.get("name")
        if isinstance(name, str) and name:
            out[key] = name
    return out


def bgm_titles() -> dict[str, str]:
    """bgm bank stem -> title (from Fernando's mirrored bgm.json)."""
    path = ENTITY / "bgm.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {k: v.get("title") or k for k, v in data.items()}


def multilang_table(builder) -> dict[str, dict[str, str]]:
    """Run a per-client builder and merge into {key: {CLIENT: name}}."""
    merged: dict[str, dict[str, str]] = {}
    for client in CLIENTS:
        for key, name in builder(client).items():
            merged.setdefault(key, {})[client] = name
    return merged
