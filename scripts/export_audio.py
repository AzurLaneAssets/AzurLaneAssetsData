"""Extract audio from ``cue/`` bundles into the v3 layout.

Those bundles are not Unity assets at all. Each one is a CRI **ACB** (Atom Cue
Bank): a single ``@UTF`` table with an embedded ``AFS2``/AWB section holding
HCA-compressed wave data. UnityPy finds nothing inside them, which is why the
old AudioClip-based exporter always produced zero files.

``vgmstream-cli`` reads ACB directly, reports ``stream count`` and gives every
stream a name, so one bundle can expand into hundreds of tracks. It picks the
container by file extension, and the game names these files ``*.b``, so each
bundle is exposed through a temporary ``*.acb`` alias first.

Decoded PCM is piped through ffmpeg into Ogg Vorbis to keep the dataset small.

v3 routing by cue family (see REDESIGN.md §1):

* ``cv-<skinid>[-<event>]``   -> ``ship/<舰娘名>[/<皮肤名>]/voicelines/``
* ``bgm-<track>``             -> ``audio/bgm/<track>/``
* ``sfx_<描述>``              -> ``audio/sound-effect/<原名>/``
* ``dorm3d_/drom3d_<角色>_…`` -> the character's skin dir (``dorm3d/`` subdir)
  when the role token resolves to a painting stem, else sound-effect
* anything else (ss-, story-, …) -> ``audio/sound-effect/<原名>/``

Every exported file is appended to ``manifest/<CLIENT>-audio.jsonl``;
unresolved bundles land under ``ship/_unmatched/`` — never dropped silently.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

VGMSTREAM = os.environ.get("VGMSTREAM_CLI", "vgmstream-cli")
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import naming  # noqa: E402

_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_DIAGNOSED = False

DORM_PREFIXES = ("dorm3d_", "drom3d_")
ROLE_SPEECH_PREFIXES = ("tianlangxing_", "tianlang_", "nengdai_")


def safe_name(name: str, fallback: str) -> str:
    """Turn a stream name into a portable file stem."""
    cleaned = _UNSAFE.sub("_", name).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        cleaned = fallback
    return cleaned[:80]


def preflight() -> bool:
    """Make sure both external tools actually run, not just exist."""
    for tool in (VGMSTREAM, FFMPEG):
        if not shutil.which(tool) and not Path(tool).is_file():
            print(f"ERROR: {tool} is not available on PATH")
            return False
    result = subprocess.run([VGMSTREAM], capture_output=True, text=True, errors="replace", timeout=60)
    if "vgmstream" not in (result.stdout + result.stderr).lower():
        print("ERROR: vgmstream-cli did not run properly")
        print(result.stdout[:600])
        print(result.stderr[:600])
        return False
    return True


def diagnose(probe_path: Path) -> None:
    """Print the first vgmstream failure verbatim so CI shows the real reason."""
    global _DIAGNOSED
    if _DIAGNOSED:
        return
    _DIAGNOSED = True
    result = subprocess.run(
        [VGMSTREAM, "-m", str(probe_path)], capture_output=True, text=True, errors="replace"
    )
    print(f"DIAGNOSTIC vgmstream on {probe_path.name}: rc={result.returncode}")
    print("  stdout:", result.stdout.strip()[:400])
    print("  stderr:", result.stderr.strip()[:400])


def probe(probe_path: Path) -> tuple[int, str]:
    """Return ``(stream_count, first stream name)`` for one bundle."""
    try:
        result = subprocess.run(
            [VGMSTREAM, "-m", str(probe_path)],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=120,
        )
    except Exception:  # noqa: BLE001
        return 0, ""
    if result.returncode != 0 and not result.stdout.strip():
        diagnose(probe_path)
        return 0, ""

    count = 1
    name = ""
    for line in result.stdout.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if key == "stream count":
            try:
                count = max(1, int(value))
            except ValueError:
                count = 1
        elif key == "stream name":
            name = value
    return count, name


class Router:
    """Decide where each cue family lands in the v3 tree."""

    def __init__(self, client: str, out_root: Path):
        self.client = client
        self.out_root = out_root
        self.resolver = naming.StemResolver(client, out_root)
        # dorm3d bundles use asset code names absent from config tables;
        # fetch_dorm3d_map.py builds prefix -> ship gid from story scripts
        self.dorm_gids: dict[str, int] = {}
        dorm_map = Path(__file__).resolve().parent.parent / "config_cache" / "dorm3d_prefix_map.json"
        if dorm_map.is_file():
            self.dorm_gids = json.loads(dorm_map.read_text(encoding="utf-8"))

    def route(self, stem: str) -> tuple[Path, str, dict | None, str]:
        """bundle stem -> (target_dir, kind, entity, default file stem)."""
        if stem.startswith("cv-"):
            rest = stem[3:]
            gid_part = rest.split("-", 1)[0]
            event = rest.split("-", 1)[1] if "-" in rest else ""
            try:
                gid = int(gid_part)
            except ValueError:
                gid = None
            if gid is None:
                return (self.out_root / "ship" / "_unmatched" / safe_name(stem, stem),
                        "voiceline", None, safe_name(stem, stem))
            ship_dir, entry = self.resolver.dirs_for_gid(gid)
            entity = self._entity(entry, event)
            if entity is not None:
                entity["skin"] = gid * 10  # voices hang off the default skin
                entity["skin_name"] = ""
            return ship_dir / "voicelines", "voiceline", entity, (safe_name(event, stem) if event else stem)

        if stem.startswith("bgm-"):
            track = safe_name(stem[4:], stem)
            return self.out_root / "audio" / "bgm" / track, "bgm", {"track": track}, track

        role = self._role(stem)
        if role is not None:
            skin_dir, entry = None, None
            if role in self.resolver.stems:
                skin_dir, entry = self.resolver.dirs_for_stem(role)
            elif role.lower() in self.dorm_gids:
                skin_dir, entry = self.resolver.dirs_for_gid(self.dorm_gids[role.lower()])
            if entry is not None:
                interaction = stem
                for prefix in DORM_PREFIXES + ROLE_SPEECH_PREFIXES:
                    if stem.startswith(prefix):
                        parts = stem[len(prefix):].split("_", 1)
                        interaction = parts[1] if len(parts) > 1 else parts[0]
                        break
                return (skin_dir / "dorm3d", "dorm3d",
                        self._entity(entry, safe_name(interaction, stem)),
                        safe_name(interaction, stem))

        track = safe_name(stem, stem)
        return (self.out_root / "audio" / "sound-effect" / track,
                "sound-effect", {"track": track}, track)

    @staticmethod
    def _entity(entry: dict | None, event: str) -> dict | None:
        if entry is None:
            return None
        return {
            "gid": entry["gid"],
            "skin": entry["skin"],
            "ship": entry["ship"],
            "skin_name": entry["skin_name"],
            "event": event,
        }

    def _role(self, stem: str) -> str | None:
        """Leading character token of dorm/speech bundles, if it resolves."""
        for prefix in DORM_PREFIXES + ROLE_SPEECH_PREFIXES:
            if stem.startswith(prefix):
                rest = stem[len(prefix):]
                role = rest.split("_", 1)[0]
                return role or None
        return None


def decode_stream(
    probe_path: Path, index: int, staging: Path, target_dir: Path,
    file_stem: str, prefer_stream: bool = False,
) -> Path | None:
    """Decode one stream to ogg. Returns the written path or None."""
    wav = staging / f"{index}.wav"
    result = subprocess.run(
        [VGMSTREAM, "-s", str(index), "-o", str(wav), str(probe_path)],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=300,
    )
    if not wav.is_file() or wav.stat().st_size <= 44:
        return None

    stream_name = ""
    for line in result.stdout.splitlines():
        if line.lower().startswith("stream name:"):
            stream_name = line.split(":", 1)[1].strip()
            break

    if prefer_stream and stream_name:
        stem = safe_name(stream_name, f"stream{index:03d}")
        target = target_dir / f"{stem}.ogg"
        if target.exists():
            target = target_dir / f"{stem}-{index:03d}.ogg"
    else:
        stem = safe_name(file_stem, f"stream{index:03d}")
        target = target_dir / f"{stem}.ogg"
        if target.exists():
            suffix = safe_name(stream_name, f"stream{index:03d}")
            target = target_dir / f"{stem}__{suffix}-{index:03d}.ogg"

    converted = subprocess.run(
        [FFMPEG, "-v", "error", "-y", "-i", str(wav), "-c:a", "libvorbis", "-q:a", "4", str(target)],
        capture_output=True,
        text=True,
        errors="replace",
    )
    wav.unlink(missing_ok=True)
    if converted.returncode != 0 or not target.is_file():
        return None
    return target


def export_bundle(
    bundle: Path,
    probe_path: Path,
    rel_dir: Path,
    kind: str,
    entity: dict | None,
    count: int,
    threads: int,
    default_stem: str,
    staging_root: Path,
) -> list[Path]:
    """Export every stream of one bundle in parallel; return written paths."""
    written: list[Path] = []
    rel_dir.mkdir(parents=True, exist_ok=True)
    # staging inside the workspace: sandboxed machines deny mkdtemp/temp writes
    staging = staging_root / f"{os.getpid()}-{bundle.stem[:40]}"
    staging.mkdir(parents=True, exist_ok=True)
    try:
        with ThreadPoolExecutor(max_workers=threads) as pool:
            futures = [
                pool.submit(decode_stream, probe_path, index, staging, rel_dir,
                            default_stem if count == 1 else f"{default_stem}-{index:02d}",
                            count > 1)
                for index in range(1, count + 1)
            ]
            for future in futures:
                try:
                    path = future.result()
                except Exception:  # noqa: BLE001
                    path = None
                if path:
                    written.append(path)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    if not written:
        try:
            rel_dir.rmdir()
        except OSError:
            pass
    return written


def expose(bundles: list[Path], _scratch: Path | None = None) -> list[tuple[Path, Path]]:
    """Pair every bundle with an ``*.acb`` alias vgmstream will accept.

    The alias is created next to the bundle itself: sandboxes may deny
    symlinks and copies into system temp dirs, while the workspace tree is
    always writable. Aliases are removed in :func:`cleanup`.
    """
    pairs: list[tuple[Path, Path]] = []
    for bundle in bundles:
        alias = bundle.with_suffix(".acb")
        if alias.exists():
            alias = bundle.with_name(bundle.stem + "__alias.acb")
        if not alias.exists():
            try:
                os.symlink(bundle.resolve(), alias)
            except OSError:
                try:
                    shutil.copy2(bundle, alias)
                except OSError:
                    continue  # cannot alias; skip this bundle
        pairs.append((bundle, alias))
    return pairs


def cleanup(pairs: list[tuple[Path, Path]]) -> None:
    for _bundle, alias in pairs:
        try:
            alias.unlink()
        except OSError:
            pass


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Export cue audio (v3 layout)")
    parser.add_argument("--source", required=True, help="AssetBundles directory")
    parser.add_argument("--output", required=True, help="dataset root (the <CLIENT> dir lives here)")
    parser.add_argument("--client", required=True, choices=["EN", "CN", "JP", "KR", "TW"])
    parser.add_argument("--workers", type=int, default=8, help="bundles processed in parallel")
    parser.add_argument("--stream-threads", type=int, default=4, help="streams per bundle in parallel")
    args = parser.parse_args(argv)

    if not preflight():
        return 2

    source = Path(args.source)
    dataset_root = Path(args.output)
    out_root = dataset_root / args.client
    manifest_dir = dataset_root / "manifest"
    manifest_dir.mkdir(parents=True, exist_ok=True)

    cue_root = source / "cue"
    if cue_root.is_dir():
        bundles = sorted(cue_root.iterdir())
    else:
        bundles = sorted(p for p in source.rglob("*") if p.is_file() and "cue" in p.parts)
    # only real cue banks; also purge aliases left over from crashed runs
    bundles = [p for p in bundles if p.is_file() and not p.suffix.endswith(".acb")]
    for stale in (cue_root.glob("*.acb") if cue_root.is_dir() else []):
        stale.unlink(missing_ok=True)
    if not bundles:
        print("no cue bundles to export")
        return 1

    router = Router(args.client, out_root)

    staging_root = dataset_root / ".audio-staging"
    staging_root.mkdir(parents=True, exist_ok=True)
    total_written: list[Path] = []
    manifest_out: list = []
    pairs = expose(bundles)
    try:
        pairs = expose(bundles)

        plan: list[tuple[Path, Path, int]] = []
        with ThreadPoolExecutor(max_workers=16) as pool:
            counts = list(pool.map(lambda pair: probe(pair[1]), pairs))
        for (bundle, alias), (count, _first) in zip(pairs, counts):
            if count > 0:
                plan.append((bundle, alias, count))

        unreadable = len(bundles) - len(plan)
        if unreadable:
            print(f"WARN: {unreadable} bundles were not recognised by vgmstream", flush=True)

        total_streams = sum(count for _, _, count in plan)
        print(f"{total_streams} streams across {len(plan)} bundles", flush=True)

        jobs = []
        for bundle, alias, count in plan:
            stem = bundle.stem
            rel_dir, kind, entity, default_stem = router.route(stem)
            jobs.append((bundle, alias, rel_dir, kind, entity, count, default_stem))

        done = 0
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futures = [
                pool.submit(
                    export_bundle, bundle, alias, rel_dir, kind, entity, count,
                    args.stream_threads, default_stem, staging_root,
                )
                for bundle, alias, rel_dir, kind, entity, count, default_stem in jobs
            ]
            for (bundle, _alias, rel_dir, kind, entity, _count, _stem), future in zip(jobs, futures):
                done += 1
                try:
                    paths = future.result()
                except Exception:  # noqa: BLE001
                    paths = []
                total_written.extend(paths)
                for path in paths:
                    manifest_out.append({
                        "out": path.relative_to(dataset_root).as_posix(),
                        "bundle": f"{args.client}/{bundle.relative_to(source).as_posix()}",
                        "kind": kind,
                        "entity": entity,
                    })
                if done % 100 == 0 or done == len(futures):
                    print(f"  progress {done}/{len(jobs)} bundles, {len(total_written)} tracks", flush=True)
    finally:
        cleanup(pairs)
        shutil.rmtree(staging_root, ignore_errors=True)

    manifest_path = manifest_dir / f"{args.client}-audio.jsonl"
    with manifest_path.open("w", encoding="utf-8") as fh:
        for line in manifest_out:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    print(f"exported {len(total_written)} audio tracks; manifest -> {manifest_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
