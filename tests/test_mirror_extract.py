from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

LEDGER = b"ledger bytes " * 4096


def extract(archive: Path) -> None:
    sys.modules.setdefault("libtorrent", SimpleNamespace())
    from mirror.watcher import MirrorWatcher

    MirrorWatcher._extract_and_cleanup(None, archive)


def test_zstd_archive_is_decompressed_to_the_node_ledger_filename(tmp_path: Path) -> None:
    source = tmp_path / "source.ldb"
    source.write_bytes(LEDGER)
    archive = tmp_path / "nano-ledger-snapshot.ldb.zst"
    subprocess.run(["zstd", "-q", "-o", str(archive), str(source)], check=True)
    source.unlink()

    extract(archive)

    assert (tmp_path / "data.ldb").read_bytes() == LEDGER
    assert not archive.exists()


def test_7z_archive_is_extracted_to_the_node_ledger_filename(tmp_path: Path) -> None:
    packed = tmp_path / "packed"
    packed.mkdir()
    (packed / "data.ldb").write_bytes(LEDGER)
    archive = tmp_path / "nano-ledger-snapshot.7z"
    subprocess.run(
        ["7z", "a", "-t7z", str(archive), "data.ldb"], cwd=packed, check=True, capture_output=True
    )

    extract(archive)

    assert (tmp_path / "data.ldb").read_bytes() == LEDGER
    assert not archive.exists()


def test_damaged_zstd_archive_stops_the_mirror_and_keeps_the_archive(tmp_path: Path) -> None:
    archive = tmp_path / "nano-ledger-snapshot.ldb.zst"
    archive.write_bytes(b"not zstd")

    with pytest.raises(SystemExit):
        extract(archive)

    assert archive.exists()
