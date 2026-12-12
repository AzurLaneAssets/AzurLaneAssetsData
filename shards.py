"""v3 shard definitions: which bundles each CI job fetches and exports.

The download model (REDESIGN.md §2) merges three hash types per client:

* ``az``       — chibi/icons/equipment/scene/cue delta bundles
* ``painting`` — painting textures + prefabs
* ``cv``       — per-skin voice bundles (``cue/cv-*.b``)

Every shard exports into the same v3 tree (``<dataset>/<CLIENT>/``) and
writes its own manifest fragment, so shards only bound disk usage and
job duration. Art families run once per server (五服全量); the painting
textures are split alphabetically because one shard would exceed the
runner disk limit.

Per-client sizes (CN snapshot): painting 8.3 GB, char 0.9 GB,
paintingface 0.76 GB, bg 0.56 GB, icons ~0.2 GB, scene 0.28 GB,
cue(az) 0.87 GB, cv 3.89 GB.
"""

from __future__ import annotations

CLIENTS = ["EN", "CN", "JP", "KR", "TW"]


def _letter_prefixes(a: str, b: str) -> list[str]:
    """Raw-path prefixes for a first-letter range of painting stems.

    The trailing ``*`` marks boundary-free prefix matching in
    fetch_assets.py (stems like ``adaerbote`` contain no separator).
    """
    return [f"painting/{chr(c)}*" for c in range(ord(a), ord(b) + 1)]


def _cv_prefixes(lo: int, hi: int) -> list[str]:
    """Raw-path prefixes for cue/cv-<gid> bundles with gid in [lo, hi)."""
    return [f"cue/cv-{d}*" for d in range(lo // 10000, hi // 10000)]


# (shard name, include prefixes, hash types)
# Prefixes are passed to fetch_assets.py --include and export_unity.py
# --include verbatim; audio shards are consumed by export_audio.py instead.
SHIP_SHARDS: list[tuple[str, list[str], list[str]]] = [
    ("ship-painting-a", _letter_prefixes("a", "k"), ["painting"]),   # ~4 GB
    ("ship-painting-b", _letter_prefixes("l", "z"), ["painting"]),   # ~4 GB
    ("ship-files", ["squareicon", "qicon", "herohrzicon", "shipyardicon",
                    "bg", "paintingface"], ["az"]),
    ("ship-char", ["char"], ["az"]),
    ("ship-equip-scene", ["equips", "chapter", "map", "story", "enemies"], ["az"]),
]

AUDIO_SHARDS: list[tuple[str, list[str], list[str]]] = [
    ("audio-main", ["cue/bgm-*", "cue/sfx_*", "cue/dorm3d_*", "cue/drom3d_*",
                    "cue/tianlangxing*", "cue/tianlang*", "cue/nengdai*"], ["az"]),
    ("audio-cv-a", _cv_prefixes(10000, 40000), ["cv"]),   # gids 1xxxx-3xxxx
    ("audio-cv-b", _cv_prefixes(40000, 100000), ["cv"]),  # gids 4xxxx-9xxxx
]


def build_shards() -> list[dict]:
    """Return every shard with its client, include prefixes and hash types."""
    shards: list[dict] = []
    for client in CLIENTS:
        for name, dirs, types in SHIP_SHARDS:
            shards.append({"shard": name, "client": client,
                           "dirs": dirs, "types": types, "kind": "unity"})
        for name, dirs, types in AUDIO_SHARDS:
            shards.append({"shard": name, "client": client,
                           "dirs": dirs, "types": types, "kind": "audio"})
    return shards


ALL_SHARDS = build_shards()
