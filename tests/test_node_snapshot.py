from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from producer.node_snapshot import SnapshotError, copy_live_ledger, create_snapshot

NOW = datetime.datetime(2026, 12, 2, 15, 4, tzinfo=datetime.timezone.utc)

# Stands in for nano_node: records each invocation and behaves like the real
# CLI for the flags the snapshot source uses.
STUB_NODE = r"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "$STUB_CALLS"
data_path=""
for arg in "$@"; do
    case "$arg" in --data_path=*) data_path="${arg#--data_path=}" ;; esac
done
case "$1" in
    --snapshot)
        if [ "${STUB_SNAPSHOT_FAILS:-}" = 1 ]; then
            echo "Snapshot failed (copying returned false)" >&2
            exit 0
        fi
        cp "$data_path/data.ldb" "$data_path/snapshot.ldb"
        echo "Snapshot completed, This can be found at $data_path/snapshot.ldb"
        ;;
    --unchecked_clear|--peer_clear|--online_weight_clear)
        # The real CLI silently acts on one clear flag per invocation.
        [ "$#" -eq 2 ] && test -f "$data_path/data.ldb"
        ;;
    --debug_block_count) echo "Block count: 1234" ;;
    --debug_cemented_block_count) echo "Total cemented block count: 1200" ;;
    *) exit 64 ;;
esac
"""


@pytest.fixture
def node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    node_bin = tmp_path / "nano_node"
    node_bin.write_text(STUB_NODE)
    node_bin.chmod(0o755)
    data_path = tmp_path / "Nano"
    data_path.mkdir()
    (data_path / "data.ldb").write_bytes(os.urandom(4096))
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    handoff_dir = tmp_path / "handoff"
    handoff_dir.mkdir()
    calls = tmp_path / "calls"
    monkeypatch.setenv("STUB_CALLS", str(calls))
    return {
        "bin": node_bin,
        "data": data_path,
        "work": work_dir,
        "handoff": handoff_dir,
        "calls": calls,
    }


def copy(node: dict[str, Path]) -> Path | None:
    return copy_live_ledger(str(node["bin"]), node["data"], node["handoff"])


def snapshot(node: dict[str, Path]) -> Path:
    """Run both halves the way the two units do, one after the other."""
    copy(node)
    return create_snapshot(
        node_bin=str(node["bin"]),
        handoff_dir=node["handoff"],
        work_dir=node["work"],
        threads=2,
        now=NOW,
    )


def test_archive_decompresses_from_a_pipe_to_the_ledger_copy(node) -> None:
    live = (node["data"] / "data.ldb").read_bytes()

    archive = snapshot(node)

    assert archive == node["work"] / "Nano_64_2026_12_02_15.ldb.zst"
    streamed = subprocess.run(
        ["zstd", "-d", "-c"], input=archive.read_bytes(), check=True, capture_output=True
    )
    assert streamed.stdout == live


def test_zstd_is_not_asked_to_create_the_archive_itself(node, tmp_path, monkeypatch) -> None:
    # zstd copies the input's owner onto a file it creates; the pipeline's
    # sandbox kills it for that call, so the archive arrives through stdout.
    shim_dir = tmp_path / "shim"
    shim_dir.mkdir()
    shim = shim_dir / "zstd"
    shim.write_text(
        f'#!/bin/sh\necho "$*" >> "{tmp_path}/zstd-args"\nexec {shutil.which("zstd")} "$@"\n'
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim_dir}{os.pathsep}{os.environ['PATH']}")

    snapshot(node)

    assert "-o" not in (tmp_path / "zstd-args").read_text().split()


def test_only_the_archive_and_its_measurements_are_left_behind(node) -> None:
    snapshot(node)

    assert sorted(path.name for path in node["work"].iterdir()) == [
        "Nano_64_2026_12_02_15.ldb.zst",
        "source-meta.json",
    ]
    assert [path.name for path in node["data"].iterdir()] == ["data.ldb"]
    assert list(node["handoff"].iterdir()) == []


def test_ledger_measurements_are_recorded_against_the_archive_name(node) -> None:
    copy(node)
    # The copy is dated by when nano_node finished writing it, not by when the
    # pipeline got round to archiving it.
    os.utime(node["handoff"] / "data.ldb", (1796180645, 1796180645))

    archive = create_snapshot(
        node_bin=str(node["bin"]),
        handoff_dir=node["handoff"],
        work_dir=node["work"],
        threads=2,
        now=NOW,
    )

    assert json.loads((node["work"] / "source-meta.json").read_text()) == {
        "original_filename": archive.name,
        "ledger": {
            "block_count": 1234,
            "cemented_block_count": 1200,
            "size_bytes": 4096,
            "copied_at": "2026-12-02T03:04:05+00:00",
        },
    }


def test_pipeline_metadata_takes_ledger_measurements_only_for_the_matching_archive() -> None:
    script = Path("scripts/daily-snapshot.sh").read_text()

    assert '"${WORK_DIR}/source-meta.json" "$ARCHIVE_URL" <<\'PY\'' in script
    assert 'if source_meta.get("original_filename") == sys.argv[2]:' in script
    assert 'metadata["ledger"] = source_meta["ledger"]' in script


def test_live_data_directory_is_only_ever_opened_by_the_plain_snapshot_copy(node) -> None:
    snapshot(node)

    live_arg = f"--data_path={node['data']}"
    live_calls = [
        call for call in node["calls"].read_text().splitlines() if live_arg in call.split()
    ]
    assert live_calls == [f"--snapshot {live_arg}"]


def test_each_node_local_table_is_cleared_on_the_copy_by_its_own_invocation(node) -> None:
    snapshot(node)

    copy_arg = f"--data_path={node['handoff'] / 'ledger'}"
    calls = node["calls"].read_text().splitlines()
    for flag in ("--unchecked_clear", "--peer_clear", "--online_weight_clear"):
        assert f"{flag} {copy_arg}" in calls


def test_failed_node_copy_reported_with_exit_status_zero_is_an_error(node, monkeypatch) -> None:
    monkeypatch.setenv("STUB_SNAPSHOT_FAILS", "1")

    with pytest.raises(SnapshotError, match="did not complete"):
        copy(node)

    assert list(node["handoff"].iterdir()) == []


def test_handed_over_copy_is_writable_by_the_handoff_directory_group(node) -> None:
    handoff = copy(node)

    assert handoff == node["handoff"] / "data.ldb"
    assert handoff.stat().st_mode & 0o777 == 0o660
    assert handoff.stat().st_gid == node["handoff"].stat().st_gid


def test_unclaimed_copy_is_not_replaced(node) -> None:
    first = copy(node)
    first_inode = first.stat().st_ino

    assert copy(node) is None

    assert first.stat().st_ino == first_inode
    assert node["calls"].read_text().count("--snapshot") == 1


def test_archiving_never_names_the_live_data_directory(node) -> None:
    copy(node)
    node["calls"].write_text("")

    create_snapshot(
        node_bin=str(node["bin"]),
        handoff_dir=node["handoff"],
        work_dir=node["work"],
        threads=2,
        now=NOW,
    )

    assert str(node["data"]) not in node["calls"].read_text()


def test_daily_pipeline_builds_from_the_local_node_when_selected() -> None:
    script = Path("scripts/daily-snapshot.sh").read_text()

    source_start = script.index('elif [[ "$SNAPSHOT_SOURCE" == nano-node ]]; then')
    source = script[source_start : script.index("\nelse\n", source_start)]

    assert 'SNAPSHOT_SOURCE="${SNAPSHOT_SOURCE:-upstream}"' in script
    assert "check-snapshot-disk-budget.sh" in source
    assert "python3 -m producer.node_snapshot" in source
    assert "NANO_DATA_PATH" not in script
    assert "curl" not in source


def test_daily_pipeline_does_nothing_with_neither_a_ledger_copy_nor_a_built_archive() -> None:
    script = Path("scripts/daily-snapshot.sh").read_text()

    waiting_start = script.index('if [ -z "$TARGET_FILE" ]; then')
    waiting = script[waiting_start : script.index("\n        fi\n", waiting_start)]

    assert "exit 0" in waiting
    assert "systemctl" not in waiting


def test_ledger_copy_unit_has_no_network_and_is_not_the_pipeline_user_unit() -> None:
    unit = Path("systemd/nano-ledger-copy.service").read_text()

    assert "PrivateNetwork=yes" in unit
    assert "IPAddressDeny=any" in unit
    assert "NoNewPrivileges=yes" in unit
    assert "ExecStart=/usr/bin/python3 -m producer.node_snapshot copy" in unit
    assert "%h" not in unit


def test_ledger_copy_unit_can_rename_the_copy_into_the_handoff_directory() -> None:
    unit = Path("systemd/nano-ledger-copy.service").read_text()
    settings = dict(
        line.removeprefix("Environment=").split("=", 1)
        for line in unit.splitlines()
        if line.startswith(("Environment=NANO_", "ReadWritePaths="))
    )

    # A rename fails between two writable paths, so one has to hold both ends.
    (writable,) = settings["ReadWritePaths"].split()
    assert Path(settings["NANO_DATA_PATH"]).is_relative_to(writable)
    assert Path(settings["NANO_LEDGER_HANDOFF_DIR"]).is_relative_to(writable)


def test_claimed_copy_never_leaves_the_handoff_directory(node, monkeypatch) -> None:
    renames: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def recording_replace(source, destination):
        renames.append((Path(source), Path(destination)))
        real_replace(source, destination)

    monkeypatch.setattr(os, "replace", recording_replace)

    snapshot(node)

    # The pipeline's unit sees the handoff and work directories as separate
    # mounts; a rename has to stay inside one of them.
    assert renames
    for source, destination in renames:
        roots = [
            next(root for root in ("data", "handoff", "work") if path.is_relative_to(node[root]))
            for path in (source, destination)
        ]
        assert roots[0] == roots[1] or set(roots) == {"data", "handoff"}
