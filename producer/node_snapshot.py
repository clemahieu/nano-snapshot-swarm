"""Build a snapshot archive from the ledger of a nano_node running on this host.

Two commands, meant for two different users:

``copy`` runs as the node's user, with no network. ``nano_node --snapshot``
opens the live LMDB environment read-only and writes a compacted,
transaction-consistent copy beside it while the daemon keeps running; the copy
is then moved into a handoff directory.

``archive`` runs as the pipeline's user. It claims the copy from the handoff
directory and cleans and compresses it with zstd, which a reader can
decompress while it downloads. It never opens the node's data directory, so
the pipeline needs no access to it.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ARCHIVE_NAME_FORMAT = "Nano_64_%Y_%m_%d_%H.ldb.zst"
# Measured on a 130 GB ledger. Long-distance matching does most of the work:
# without it level 3 leaves 73% of the size, with it 48%. Level 9 reaches 47%,
# the size of the 7z archive this replaces, in about a quarter of an hour;
# level 12 saves one more point for half as much time again. A window larger
# than 2^27 would make every reader pass --long itself.
ZSTD_OPTIONS = ("-9", "--long=27")
LEDGER_FILENAME = "data.ldb"
NODE_SNAPSHOT_FILENAME = "snapshot.ldb"
SCRATCH_DIRNAME = "ledger"
SOURCE_META_FILENAME = "source-meta.json"
NODE_LOCAL_TABLE_CLEAR_FLAGS = ("--unchecked_clear", "--peer_clear", "--online_weight_clear")


class SnapshotError(Exception):
    pass


def log(message: str) -> None:
    timestamp = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    print(f"[{timestamp}] {message}", file=sys.stderr, flush=True)


def run(command: list[str], cwd: Path | None = None) -> str:
    result = subprocess.run(command, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise SnapshotError(
            f"{command[0]} {command[1]} exited {result.returncode}: {result.stderr.strip()}"
        )
    return result.stdout


def trailing_count(output: str, label: str) -> int:
    match = re.search(rf"^{re.escape(label)}: (\d+)\s*$", output, re.MULTILINE)
    if match is None:
        raise SnapshotError(f"nano_node did not report {label!r}; got {output.strip()!r}")
    return int(match.group(1))


def copy_live_ledger(node_bin: str, data_path: Path, handoff_dir: Path) -> Path | None:
    """Leave a compacted copy of the live ledger in the handoff directory.

    nano_node always writes the copy next to the live ledger, so the handoff
    directory has to share that filesystem, and that mount, for the move to be
    a rename.
    Returns None when the previous copy has not been claimed yet.
    """
    handoff = handoff_dir / LEDGER_FILENAME
    if handoff.exists():
        log(f"{handoff} has not been claimed by the pipeline; not replacing it")
        return None

    live_size = (data_path / LEDGER_FILENAME).stat().st_size
    free = shutil.disk_usage(data_path).free
    if free < live_size:
        raise SnapshotError(
            f"copying the ledger may need {live_size} bytes but {data_path} has {free} free"
        )

    node_copy = data_path / NODE_SNAPSHOT_FILENAME
    node_copy.unlink(missing_ok=True)
    log(f"Copying live ledger in {data_path}")
    # nano_node reports a failed copy on stderr with exit status 0, so the
    # completion line is the only success signal.
    output = run([node_bin, "--snapshot", f"--data_path={data_path}"])
    if "Snapshot completed" not in output or not node_copy.is_file():
        node_copy.unlink(missing_ok=True)
        raise SnapshotError(f"nano_node --snapshot did not complete: {output.strip()!r}")

    # The pipeline's user clears tables in this file, so it gets the handoff
    # directory's group and group write before it becomes visible there.
    os.chown(node_copy, -1, handoff_dir.stat().st_gid)
    os.chmod(node_copy, 0o660)
    os.replace(node_copy, handoff)
    log(f"Ledger copy ready at {handoff}")
    return handoff


def create_snapshot(
    node_bin: str,
    handoff_dir: Path,
    work_dir: Path,
    threads: int,
    now: datetime.datetime,
) -> Path:
    archive = work_dir / now.strftime(ARCHIVE_NAME_FORMAT)
    partial = archive.with_name(archive.name + ".partial")
    # The copy is claimed and worked on inside the handoff directory: a
    # sandboxed unit sees each of its writable paths as a separate mount, and
    # a rename does not cross from one to another.
    scratch = handoff_dir / SCRATCH_DIRNAME
    scratch_arg = f"--data_path={scratch}"

    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True)
    try:
        ledger = scratch / LEDGER_FILENAME
        os.replace(handoff_dir / LEDGER_FILENAME, ledger)
        # Read before anything writes to the copy: the file was last written
        # when nano_node finished copying it, which dates the ledger state.
        copied_at = datetime.datetime.fromtimestamp(
            ledger.stat().st_mtime, datetime.timezone.utc
        ).isoformat(timespec="seconds")

        # These tables describe this node's view of the network, not the
        # ledger. They are cleared here and not while copying: the same flags
        # given together with --snapshot would clear the live database. Each flag
        # is its own invocation because nano_node acts on just one of them
        # when they are combined without a copy.
        for clear_flag in NODE_LOCAL_TABLE_CLEAR_FLAGS:
            run([node_bin, clear_flag, scratch_arg])

        block_count = trailing_count(
            run([node_bin, "--debug_block_count", scratch_arg]), "Block count"
        )
        cemented_block_count = trailing_count(
            run([node_bin, "--debug_cemented_block_count", scratch_arg]),
            "Total cemented block count",
        )
        ledger_size_bytes = ledger.stat().st_size
        log(
            f"Compressing {ledger_size_bytes} byte ledger of {block_count} blocks "
            f"({cemented_block_count} cemented) to {archive.name}"
        )
        partial.unlink(missing_ok=True)
        # Written through stdout: given an output path, zstd finishes by giving
        # the archive the ledger's owner, a system call the pipeline's sandbox
        # kills it for.
        with partial.open("wb") as compressed:
            zstd = subprocess.run(
                ["zstd", *ZSTD_OPTIONS, f"-T{threads}", "-q", "-c", str(ledger)],
                stdout=compressed,
                stderr=subprocess.PIPE,
                text=True,
            )
        if zstd.returncode != 0:
            raise SnapshotError(f"zstd exited {zstd.returncode}: {zstd.stderr.strip()}")
        os.replace(partial, archive)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    # Only a producer holding the ledger can know these; the pipeline carries
    # them into snapshot-meta.json for the archive named here.
    source_meta = {
        "original_filename": archive.name,
        "ledger": {
            "block_count": block_count,
            "cemented_block_count": cemented_block_count,
            "size_bytes": ledger_size_bytes,
            "copied_at": copied_at,
        },
    }
    (work_dir / SOURCE_META_FILENAME).write_text(json.dumps(source_meta, indent=2) + "\n")
    return archive


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--node-bin", default=os.environ.get("NANO_NODE_BIN", "nano_node"))
    parser.add_argument(
        "--handoff-dir",
        type=Path,
        default=os.environ.get("NANO_LEDGER_HANDOFF_DIR"),
        help="Directory the ledger copy is handed over in (env NANO_LEDGER_HANDOFF_DIR)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    copy = commands.add_parser("copy", help="Copy the live ledger into the handoff directory")
    copy.add_argument(
        "--data-path",
        type=Path,
        default=os.environ.get("NANO_DATA_PATH"),
        help="nano_node data directory holding data.ldb (env NANO_DATA_PATH)",
    )
    archive = commands.add_parser(
        "archive", help="Build the archive from the handed-over copy; prints its path"
    )
    archive.add_argument("--work-dir", required=True, type=Path)
    archive.add_argument(
        "--threads",
        type=int,
        default=int(os.environ.get("NANO_SNAPSHOT_THREADS", os.cpu_count() or 1)),
    )
    args = parser.parse_args()
    if args.handoff_dir is None:
        parser.error("NANO_LEDGER_HANDOFF_DIR or --handoff-dir is required")

    try:
        if args.command == "copy":
            if args.data_path is None:
                parser.error("NANO_DATA_PATH or --data-path is required")
            copy_live_ledger(args.node_bin, args.data_path, args.handoff_dir)
        else:
            print(
                create_snapshot(
                    node_bin=args.node_bin,
                    handoff_dir=args.handoff_dir,
                    work_dir=args.work_dir,
                    threads=args.threads,
                    now=datetime.datetime.now(datetime.timezone.utc),
                )
            )
    except SnapshotError as error:
        log(f"ERROR: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
