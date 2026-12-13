"""Publish a shard to HuggingFace in as few commits as possible.

The free HF tier allows 128 commits per hour. An earlier version uploaded the
asset folder, the index and the state separately, and the state file loop used
one commit per file, which burned the quota instantly. This script stages
everything and issues batched ``create_commit`` calls instead.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import time
from pathlib import Path

from huggingface_hub import (CommitOperationAdd, CommitOperationDelete,
                             HfApi, hf_hub_download)

BATCH_SIZE = 1500

# The hub only routes a file through LFS when either its size crosses the large
# file threshold or a matching pattern exists in the repo's ``.gitattributes``.
# The default dataset template covers images and audio but not Spine binaries,
# so a plain ``create_commit`` of a ``.skel`` file is sent as a raw git blob and
# the push is rejected with "contains binary files, please use xet". Declaring
# the glob once fixes every shard that ships skeletons.
LFS_RULES = [
    "*.skel filter=lfs diff=lfs merge=lfs -text",
    "*.bundle filter=lfs diff=lfs merge=lfs -text",
    "*.dat filter=lfs diff=lfs merge=lfs -text",
]


def ensure_lfs_rules(api: HfApi, repo_id: str) -> None:
    """Make sure ``.gitattributes`` declares the globs our shards rely on."""
    try:
        local = hf_hub_download(repo_id, ".gitattributes", repo_type="dataset")
        with open(local, "r", encoding="utf-8") as handle:
            current = handle.read()
    except Exception:  # noqa: BLE001 - file may simply not exist yet
        current = ""

    lines = current.splitlines()
    missing = [rule for rule in LFS_RULES if rule not in lines]
    if not missing:
        return

    merged = "\n".join(missing) + "\n" + current
    staging = Path("gitattributes.tmp")
    staging.write_text(merged, encoding="utf-8", newline="\n")
    commit_with_retry(api, repo_id, [
        CommitOperationAdd(path_or_fileobj=str(staging), path_in_repo=".gitattributes")
    ], "Declare LFS rules for binary asset types")
    staging.unlink(missing_ok=True)
    print(f"gitattributes: added {len(missing)} rule(s)")


def commit_with_retry(api: HfApi, repo_id: str, operations: list,
                      commit_message: str, attempts: int = 12):
    """create_commit with backoff for races between parallel shard jobs.

    Ten shard jobs commit to the same dataset branch concurrently; HF's
    optimistic concurrency rejects interleaved revisions with a generic
    BadRequest, and the free-tier quota (128 commits/hour) can throttle
    bursts for up to a full window, so tolerate roughly an hour of waits.
    """
    import random
    for attempt in range(1, attempts + 1):
        try:
            return api.create_commit(
                repo_id=repo_id,
                repo_type="dataset",
                operations=operations,
                commit_message=commit_message,
            )
        except Exception as error:  # noqa: BLE001
            if attempt == attempts:
                raise
            wait = min(120 * attempt, 600) + random.uniform(0, 30)
            print(f"commit rejected ({type(error).__name__}: {str(error)[:120]}), "
                  f"retry {attempt}/{attempts - 1} in {wait:.0f}s", flush=True)
            time.sleep(wait)


def list_existing(api: HfApi, repo_id: str, prefix: str) -> set[str]:
    """Return the set of files already present under ``prefix``.

    ``list_repo_tree`` returns a generator, so the iteration has to sit inside
    the try block: a missing directory only raises once it is consumed.
    """
    existing: set[str] = set()
    try:
        for item in api.list_repo_tree(
            repo_id, path_in_repo=prefix, repo_type="dataset", recursive=True
        ):
            if getattr(item, "size", None) is not None:
                existing.add(item.path)
    except Exception:  # noqa: BLE001
        return existing
    return existing


def gather(root: Path, prefix: str, skip_assetbundles: bool = False,
           existing: set[str] | None = None, only: set[str] | None = None):
    """Collect upload operations for every file under ``root``.

    ``only`` restricts the upload to exact repo paths (manifest-first mode:
    each shard publishes exactly the files its manifest lists).
    """
    operations = []
    if not root.exists():
        return operations
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if skip_assetbundles and rel.startswith("AssetBundles/"):
            continue
        if only is not None and rel not in only:
            continue
        target = f"{prefix}/{rel}" if prefix else rel
        if existing is not None and target in existing:
            continue
        operations.append(
            CommitOperationAdd(
                path_or_fileobj=str(path),
                path_in_repo=target,
            )
        )
    return operations


def manifest_paths(manifest_files: list[Path]) -> set[str]:
    """Union of ``out`` paths plus the manifest/failure files themselves."""
    out: set[str] = set()
    for manifest in manifest_files:
        out.add(manifest.as_posix())
        failures = Path(str(manifest).replace("manifest", "failures"))
        if failures.is_file():
            out.add(failures.as_posix())
        if not manifest.is_file():
            continue
        for line in manifest.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            out_path = entry.get("out")
            if out_path:
                out.add(out_path.replace("\\", "/"))
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-id", default="w3cww/AzurLaneData")
    parser.add_argument("--assets-dir", default="", help="导出目录（整目录上传模式）")
    parser.add_argument("--assets-path", default="", help="仓库内目标目录")
    parser.add_argument("--manifest", action="append", default=[],
                        help="manifest jsonl（manifest-first 模式，可重复）")
    parser.add_argument("--dataset-dir", default="",
                        help="manifest-first 模式的数据集根目录（默认 dataset/）")
    parser.add_argument("--entity-dir", default="",
                        help="entity 索引目录（整目录上传）")
    parser.add_argument("--entity-path", default="entity",
                        help="entity 索引在仓库内的路径")
    parser.add_argument("--index-file", default="", help="单个索引 JSON 文件")
    parser.add_argument("--index-path", default="", help="索引在仓库内的路径")
    parser.add_argument("--state-dir", default="", help="ClientAssets/<CLIENT> 目录")
    parser.add_argument("--state-path", default="", help="state 在仓库内的路径")
    parser.add_argument("--delete", action="append", default=[],
                        help="删除旧版路径/通配（可重复，如 index/ entity/*.json）")
    parser.add_argument("--message", default="Update assets")
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="只上传 HF 上尚不存在的文件，增量运行时可大幅减少提交量",
    )
    parser.add_argument("--token", default=os.environ.get("HF_TOKEN"))
    args = parser.parse_args()

    if not args.token:
        print("HF_TOKEN not set")
        return 1

    api = HfApi(token=args.token or None)
    api.create_repo(args.repo_id, repo_type="dataset", exist_ok=True)
    ensure_lfs_rules(api, args.repo_id)

    operations = []

    if args.delete:
        # legacy layout removal: expand globs against the repo tree, then
        # delete every matching path in one commit (portable across
        # huggingface_hub versions)
        victims: list[str] = []
        for pattern in args.delete:
            prefix = pattern.split("*")[0].split("?")[0]
            try:
                # list() forces consumption inside the try: a missing path
                # raises only when the generator is first iterated
                found = list(api.list_repo_tree(args.repo_id, repo_type="dataset",
                                                path_in_repo=prefix, recursive=True))
            except Exception as error:  # noqa: BLE001
                # path may already be gone (404) or unreachable; skip it
                print(f"skip pattern {pattern}: {error}", flush=True)
                continue
            for item in found:
                if getattr(item, "size", None) is None:
                    continue  # folders are removed implicitly with their files
                if fnmatch.fnmatch(item.path, pattern) or item.path == pattern:
                    victims.append(item.path)
        if victims:
            for i in range(0, len(victims), 2000):
                commit_with_retry(api, args.repo_id,
                                  [CommitOperationDelete(p) for p in victims[i:i + 2000]],
                                  "Remove legacy layout")
            print(f"deleted {len(victims)} legacy path(s): {victims[:10]}...", flush=True)
        else:
            print("no legacy paths matched")

    if args.manifest:
        dataset_root = Path(args.dataset_dir or "dataset")
        only = manifest_paths([Path(p) for p in args.manifest])
        print(f"manifest-first: {len(only)} files listed")
        operations += gather(dataset_root, "", existing=None, only=only)

    if args.assets_dir and args.assets_path:
        prefix = args.assets_path.rstrip("/")
        existing = list_existing(api, args.repo_id, prefix) if args.skip_existing else None
        if existing:
            print(f"remote already holds {len(existing)} files under {prefix}")
        asset_ops = gather(Path(args.assets_dir), prefix, existing=existing)
        print(f"assets: {len(asset_ops)} new files -> {args.assets_path}")
        operations += asset_ops

    if args.entity_dir:
        prefix = args.entity_path.rstrip("/")
        operations += gather(Path(args.entity_dir), prefix)
        print(f"entity: -> {args.entity_path}")

    if args.index_file and args.index_path:
        index_path = Path(args.index_file)
        if index_path.is_file():
            operations.append(
                CommitOperationAdd(
                    path_or_fileobj=str(index_path),
                    path_in_repo=args.index_path,
                )
            )
            print(f"index: {args.index_path}")

    if args.state_dir and args.state_path:
        state_ops = gather(
            Path(args.state_dir), args.state_path.rstrip("/"), skip_assetbundles=True
        )
        print(f"state: {len(state_ops)} files -> {args.state_path}")
        operations += state_ops

    if not operations:
        print("nothing to publish")
        return 0

    total = len(operations)
    batches = (total + BATCH_SIZE - 1) // BATCH_SIZE
    for index in range(batches):
        batch = operations[index * BATCH_SIZE : (index + 1) * BATCH_SIZE]
        message = args.message if batches == 1 else f"{args.message} [{index + 1}/{batches}]"
        commit_with_retry(api, args.repo_id, batch, message)
        print(f"committed batch {index + 1}/{batches} ({len(batch)} files)", flush=True)

    print(f"published {total} files in {batches} commit(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
