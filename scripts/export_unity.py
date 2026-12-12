"""v3 Unity asset exporter — routes every file to its named location.

Layout (per client), decided in REDESIGN.md v3:

    <CLIENT>/ship/<舰娘名>/<皮肤名>/
        painting.png painting-n.png faces/ icon.png qicon.png
        banner.png shipyard.png background.png
        chibi.png chibi.skel chibi.atlas
    <CLIENT>/equipment/<装备ID>.png
    <CLIENT>/scene/chapter|map|story|enemies/...
    manifest/<CLIENT>-<part>.jsonl   (one line per produced file)
    failures/<CLIENT>-<part>.jsonl   (one line per failed bundle)

The default skin's files sit directly in ``ship/<舰娘名>/``; every other
skin gets its own subdirectory. Names come from ``naming.py`` (the Lua
config tables of that client); a painting stem that resolves to no skin
lands in ``ship/_unmatched/<stem>/`` instead of being dropped, so the
manifest can be reconciled later.
"""

from __future__ import annotations

import argparse
import json
import sys
import warnings
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import UnityPy.config
from PIL import Image
from UnityPy import AssetsManager
from UnityPy.exceptions import UnityVersionFallbackWarning

UnityPy.config.FALLBACK_UNITY_VERSION = "2022.3.62f3"
warnings.simplefilter("ignore", UnityVersionFallbackWarning)
warnings.simplefilter("ignore", Image.DecompressionBombWarning)

# Bundle top directories that hold painting fragments (mesh reconstruction).
PAINTING_TOPS = {
    "painting", "paintings", "paintingsother", "buildpainting",
    "guildpainting", "metapainting", "shoppainting", "activitypainting",
    "feastpainting",
}
FACE_TOP = "paintingface"
CHIBI_TOP = "char"

# bundle top dir -> canonical file name inside the skin directory
SKIN_FILE_TOPS = {
    "squareicon": "icon.png",
    "qicon": "qicon.png",
    "herohrzicon": "banner.png",
    "shipyardicon": "shipyard.png",
    "bg": "background.png",
}

# Bundle top dirs exported wholesale under scene/<family>/
SCENE_TOPS = {"chapter", "map", "story", "enemies"}

# Everything else we deliberately do not extract (UI pages, furniture,
# effects, Live2D, spinepainting, commander, fonts, ...) is rejected by
# the shard definitions, so the exporter never even sees it.

WorkerContext = None  # populated by _init_worker


def _load_stem_index(client: str) -> dict[str, dict]:
    """painting stem -> {gid, skin, ship, skin_name} using this client's names."""
    import naming

    return naming.load_stem_index(client)


def _init_worker(client: str, out_root: str):
    global WorkerContext
    WorkerContext = {
        "client": client,
        "out_root": Path(out_root),
        "stems": _load_stem_index(client),
    }


def _stem_dirs(ctx: dict, stem: str) -> tuple[Path, dict | None]:
    """Resolve a painting stem to its skin directory + manifest entity."""
    import naming

    resolver = naming.StemResolver(ctx["client"], ctx["out_root"])
    resolver.stems = ctx["stems"]
    skin_dir, entry = resolver.dirs_for_stem(stem)
    if entry is not None:
        entry = {**entry, "stem": stem}
    return skin_dir, entry


def save_image(image, target: Path) -> Path | None:
    if image is None:
        return None
    try:
        width, height = image.size
    except Exception:
        return None
    if width <= 0 or height <= 0:
        return None
    if image.mode not in ("RGBA", "RGB"):
        image = image.convert("RGBA")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        image.save(target)
    except Exception:
        return None
    return target


def collect_objects(bundle_path: Path):
    textures: dict[int, object] = {}
    atlas_map: dict[object, object] = {}
    sprites: list[object] = []
    text_assets: list[tuple[str, bytes]] = []

    manager = AssetsManager(str(bundle_path))
    for obj in manager.objects:
        kind = obj.type.name
        try:
            if kind == "Texture2D":
                textures[obj.path_id] = obj.read()
            elif kind == "SpriteAtlas":
                data = obj.read()
                for key, entry in data.m_RenderDataMap or []:
                    atlas_map[key] = entry
            elif kind == "Sprite":
                sprites.append(obj.read())
            elif kind == "TextAsset":
                data = obj.read()
                raw = data.m_Script
                if isinstance(raw, str):
                    raw = raw.encode("utf-8", "surrogateescape")
                name = data.m_Name or ""
                if name.endswith((".skel", ".atlas")):
                    text_assets.append((name, raw))
                elif name.endswith(".json") and b"\x00" not in raw[:64]:
                    text_assets.append((name, raw))
        except Exception:
            continue

    return textures, atlas_map, sprites, text_assets


def decode_texture(tex):
    try:
        image = tex.image
    except Exception:
        return None
    if image is None:
        return None
    width, height = image.size
    if width <= 0 or height <= 0:
        return None
    return image


def slice_rect(image, rect, tex_w: int, tex_h: int):
    try:
        x, y = int(rect.x), int(rect.y)
        w, h = int(rect.width), int(rect.height)
    except Exception:
        return None
    if w <= 0 or h <= 0:
        return None
    if x < 0 or y < 0 or x + w > tex_w or y + h > tex_h:
        return None
    return image.crop((x, tex_h - y - h, x + w, tex_h - y))


def export_spine_chibi(bundle_path: Path, out_dir: Path, textures, text_assets) -> list[str]:
    """Write chibi skeleton files as chibi.skel / chibi.atlas / chibi.png."""
    written: list[str] = []
    out_dir.mkdir(parents=True, exist_ok=True)
    tex_path = None
    if len(textures) == 1:
        tex = next(iter(textures.values()))
        image = decode_texture(tex)
        if image is not None:
            tex_path = save_image(image, out_dir / "chibi.png")
    elif textures:
        # rare multi-texture chibi: keep original names next to the skeleton
        for tex in textures.values():
            image = decode_texture(tex)
            if image is None:
                continue
            tex_path = save_image(image, out_dir / f"{tex.m_Name}.png")
    if not tex_path:
        return written
    written.append(str(tex_path))
    for name, raw in text_assets:
        suffix = ".skel" if name.endswith(".skel") else ".atlas"
        target = out_dir / f"chibi{suffix}"
        try:
            target.write_bytes(raw)
            written.append(str(target))
        except Exception:
            pass
    return written


def _painting_kind(bundle_name: str) -> tuple[str, str, bool] | None:
    """Classify a painting-family bundle name.

    Returns (stem, variant, is_texture) where variant is '' or '-n', or
    None for prefab bundles (no texture inside). ``rw`` revision bundles
    are only used when the primary texture is absent, checked by caller.
    """
    name = bundle_name
    if not name.endswith("_tex"):
        return None  # prefab bundle: references only, no texture
    name = name[:-4]
    rw = False
    if name.endswith("_rw"):
        name = name[:-3]
        rw = True
    if name.endswith("_n"):
        return name[:-2], "-n", rw
    return name, "", rw


def process_painting(bundle_path: Path, rel: Path, textures, ctx) -> list[dict]:
    """Export a painting texture (with mesh unwrap when available)."""
    import naming

    kind = _painting_kind(bundle_path.stem)
    if kind is None or not textures:
        return []
    stem, variant, is_rw = kind
    if is_rw and bundle_path.with_name(f"{stem}{'_n' if variant else ''}_tex").is_file():
        return []  # primary texture bundle exists; skip the rw revision
    target_name = f"painting{variant}.png"
    skin_dir, entry = _stem_dirs(ctx, stem)

    try:
        from azlassets.extractor import restore_painting
    except Exception:
        restore_painting = None

    out: list[dict] = []
    tex_list = list(textures.values())
    for tex in tex_list:
        image = decode_texture(tex)
        if image is None:
            continue
        if restore_painting is not None:
            try:
                image = restore_painting(image, bundle_path, tex.m_Name, True)
            except Exception:
                pass
        name = target_name if len(tex_list) == 1 else f"{target_name[:-4]}-{naming.safe_name(tex.m_Name, 'x')}.png"
        result = save_image(image, skin_dir / name)
        if result:
            out.append(_entry(ctx, result, rel, "painting" + variant, entry))
    return out


def process_faces(bundle_path: Path, rel: Path, textures, ctx) -> list[dict]:
    """paintingface bundles -> faces/<name>.png."""
    stem = bundle_path.stem
    skin_dir, entry = _stem_dirs(ctx, stem)
    faces = skin_dir / "faces"
    out: list[dict] = []
    for tex in textures.values():
        image = decode_texture(tex)
        if image is None:
            continue
        result = save_image(image, faces / f"{tex.m_Name}.png")
        if result:
            out.append(_entry(ctx, result, rel, "face", entry))
    return out


def process_chibi(bundle_path: Path, rel: Path, textures, atlas_map, sprites, text_assets, ctx) -> list[dict]:
    stem = bundle_path.stem
    skin_dir, entry = _stem_dirs(ctx, stem)
    written = export_spine_chibi(bundle_path, skin_dir, textures, text_assets)
    return [_entry(ctx, Path(p), rel, "chibi", entry) for p in written]


def process_skin_file(bundle_path: Path, rel: Path, textures, atlas_map, sprites, ctx) -> list[dict]:
    """squareicon/qicon/herohrzicon/shipyardicon/bg -> one canonical file."""
    import naming

    top = rel.parts[0]
    canonical = SKIN_FILE_TOPS[top]
    stem = bundle_path.stem
    skin_dir, entry = _stem_dirs(ctx, stem)
    out: list[dict] = []

    target = skin_dir / canonical
    if atlas_map and sprites and textures:
        # sprite atlas: export the largest sprite (icons ship as one slice)
        best = None
        best_area = -1
        for sprite in sprites:
            sprite_entry = atlas_map.get(getattr(sprite, "m_RenderDataKey", None))
            if sprite_entry is None:
                continue
            tex = textures.get(getattr(sprite_entry.texture, "m_PathID", None)) or (
                next(iter(textures.values())) if len(textures) == 1 else None)
            if tex is None:
                continue
            image = decode_texture(tex)
            if image is None:
                continue
            crop = slice_rect(image, sprite_entry.textureRect, *image.size)
            if crop is None:
                continue
            area = crop.size[0] * crop.size[1]
            if area > best_area:
                best, best_area = crop, area
        if best is not None:
            result = save_image(best, target)
            if result:
                return [_entry(ctx, result, rel, canonical, entry)]
    if len(textures) == 1:
        image = decode_texture(next(iter(textures.values())))
        result = save_image(image, target)
        if result:
            return [_entry(ctx, result, rel, canonical, entry)]
    # multiple textures: keep them in a stem folder to avoid clobbering
    slot = skin_dir / f"{canonical[:-4]}-{naming.safe_name(stem, 'x')}"
    for tex in textures.values():
        image = decode_texture(tex)
        if image is None:
            continue
        result = save_image(image, slot / f"{tex.m_Name}.png")
        if result:
            out.append(_entry(ctx, result, rel, canonical, entry))
    return out


def process_equipment(bundle_path: Path, rel: Path, textures, ctx) -> list[dict]:
    """equips bundles -> equipment/<ID>.png (flat, art identical across stars)."""
    stem = bundle_path.stem
    out_dir = ctx["out_root"] / "equipment"
    out: list[dict] = []
    if len(textures) == 1:
        image = decode_texture(next(iter(textures.values())))
        result = save_image(image, out_dir / f"{stem}.png")
        if result:
            out.append(_entry(ctx, result, rel, "equipment", {"equip": stem}))
    else:
        for tex in textures.values():
            image = decode_texture(tex)
            if image is None:
                continue
            result = save_image(image, out_dir / f"{stem}_{tex.m_Name}.png")
            if result:
                out.append(_entry(ctx, result, rel, "equipment", {"equip": stem}))
    return out


def process_scene(bundle_path: Path, rel: Path, textures, atlas_map, sprites, ctx) -> list[dict]:
    """chapter/map/story/enemies -> scene/<top>/<stem>/… (sliced when possible)."""
    top = rel.parts[0]
    slot = ctx["out_root"] / "scene" / top / bundle_path.stem
    out: list[dict] = []
    if atlas_map and sprites and textures:
        for sprite in sprites:
            sprite_entry = atlas_map.get(getattr(sprite, "m_RenderDataKey", None))
            if sprite_entry is None:
                continue
            tex = textures.get(getattr(sprite_entry.texture, "m_PathID", None)) or (
                next(iter(textures.values())) if len(textures) == 1 else None)
            if tex is None:
                continue
            image = decode_texture(tex)
            if image is None:
                continue
            crop = slice_rect(image, sprite_entry.textureRect, *image.size)
            if crop is None:
                continue
            name = sprite.m_Name or "sprite"
            result = save_image(crop, slot / f"{name}.png")
            if result:
                out.append(_entry(ctx, result, rel, "scene", None))
        if out:
            return out
    for tex in textures.values():
        image = decode_texture(tex)
        if image is None:
            continue
        name = tex.m_Name or "tex"
        result = save_image(image, slot / f"{name}.png")
        if result:
            out.append(_entry(ctx, result, rel, "scene", None))
    return out


def _entry(ctx, produced: Path, bundle_rel: Path, kind: str, entity: dict | None) -> dict:
    line = {
        "out": produced.relative_to(ctx["out_root"].parent).as_posix(),
        "bundle": f"{ctx['client']}/{bundle_rel.as_posix()}",
        "kind": kind,
    }
    if entity:
        line["entity"] = entity
    return line


def process_bundle(job):
    """Route one bundle by its top directory. Returns manifest lines."""
    bundle_str, asset_root_str = job
    bundle_path = Path(bundle_str)
    asset_root = Path(asset_root_str)
    ctx = WorkerContext
    local_failures: list[dict] = []
    try:
        rel = bundle_path.relative_to(asset_root)
    except ValueError:
        return [], local_failures
    top = rel.parts[0] if rel.parts else ""

    try:
        textures, atlas_map, sprites, text_assets = collect_objects(bundle_path)
    except Exception as error:
        local_failures.append({"bundle": f"{ctx['client']}/{rel.as_posix()}", "error": repr(error)[:300]})
        return [], local_failures

    try:
        lines: list[dict] = []
        if top in PAINTING_TOPS:
            lines = process_painting(bundle_path, rel, textures, ctx)
        elif top == FACE_TOP and textures:
            lines = process_faces(bundle_path, rel, textures, ctx)
        elif top == CHIBI_TOP:
            lines = process_chibi(bundle_path, rel, textures, atlas_map, sprites, text_assets, ctx)
        elif top in SKIN_FILE_TOPS:
            lines = process_skin_file(bundle_path, rel, textures, atlas_map, sprites, ctx)
        elif top == "equips" and textures:
            lines = process_equipment(bundle_path, rel, textures, ctx)
        else:
            # scene families plus anything unlisted: generic texture dump
            lines = process_scene(bundle_path, rel, textures, atlas_map, sprites, ctx)
        return lines, local_failures
    except Exception as error:
        local_failures.append({"bundle": f"{ctx['client']}/{rel.as_posix()}", "error": repr(error)[:300]})
        return [], local_failures


def iter_bundles(asset_root: Path, include: list[str] | None):
    for path in sorted(asset_root.rglob("*")):
        if not path.is_file():
            continue
        if include:
            try:
                rel = path.relative_to(asset_root).as_posix()
            except ValueError:
                continue
            if not any(rel.startswith(prefix) for prefix in include):
                continue
        yield path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Export Azur Lane assets (v3 layout)")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    parser.add_argument("--source", required=True, help="AssetBundles directory for one client")
    parser.add_argument("--output", required=True, help="Dataset root (the <CLIENT> dir lives here)")
    parser.add_argument("--client", required=True, choices=["EN", "CN", "JP", "KR", "TW"])
    parser.add_argument("--include", default="", help="Comma separated bundle dir prefixes")
    parser.add_argument("--workers", type=int, default=0)
    args = parser.parse_args(argv)

    asset_root = Path(args.source)
    out_root = Path(args.output) / args.client
    out_root.mkdir(parents=True, exist_ok=True)
    manifest_dir = Path(args.output) / "manifest"
    manifest_dir.mkdir(parents=True, exist_ok=True)
    failures_dir = Path(args.output) / "failures"
    failures_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = manifest_dir / f"{args.client}-{Path(asset_root).name}.jsonl"
    failures_path = failures_dir / f"{args.client}-{Path(asset_root).name}.jsonl"

    include = [item.strip().rstrip("*") for item in args.include.split(",") if item.strip()] or None
    bundles = list(iter_bundles(asset_root, include))
    if not bundles:
        print("No bundles matched the filter.", flush=True)
        return 1

    workers = args.workers or min(8, max(2, (len(bundles) + 63) // 64))
    print(f"Exporting {len(bundles)} bundles with {workers} workers -> {out_root}", flush=True)

    jobs = [(str(p), str(asset_root)) for p in bundles]
    total = 0
    failed = 0
    done = 0
    manifest_file = manifest_path.open("a", encoding="utf-8")
    failures_file = failures_path.open("a", encoding="utf-8")
    try:
        if workers <= 1:
            # sequential mode: same sandboxed machines cannot spawn pipes
            _init_worker(args.client, str(out_root))
            results = (process_bundle(job) for job in jobs)
        else:
            with ProcessPoolExecutor(
                max_workers=workers,
                initializer=_init_worker,
                initargs=(args.client, str(out_root)),
            ) as pool:
                results = (f.result() for f in as_completed(
                    {pool.submit(process_bundle, job): job[0] for job in jobs}))
        for result in results:
            done += 1
            try:
                lines, worker_failures = result
                for failure in worker_failures:
                    failures_file.write(json.dumps(failure, ensure_ascii=False) + "\n")
                failed += len(worker_failures)
            except Exception as error:
                failed += 1
                failures_file.write(json.dumps(
                    {"bundle": "?", "error": repr(error)[:300]},
                    ensure_ascii=False) + "\n")
                lines = []
            for line in lines:
                manifest_file.write(json.dumps(line, ensure_ascii=False) + "\n")
            total += len(lines)
            if done % 200 == 0 or done == len(jobs):
                print(f"  progress {done}/{len(jobs)} bundles, {total} files, {failed} failed", flush=True)
    finally:
        manifest_file.close()
        failures_file.close()

    print(f"Done. {total} files -> {manifest_path} ({failed} failed).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
