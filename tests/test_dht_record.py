from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.modules.setdefault("libtorrent", SimpleNamespace())

from producer import cli  # noqa: E402
from producer.dht_record import (  # noqa: E402
    RecordError,
    load_record,
    next_sequence,
    record_path,
    sign_record,
    write_record,
)
from shared.bep46 import build_dht_value, verify_mutable_item  # noqa: E402

PRIVATE_KEY = "e06d3183d14159228433ed599221b80bd0a5ce8352e4bdf0262f76786ef1c74d"
INFO_HASH = "ab" * 32


def test_signed_record_verifies_as_a_bep44_mutable_item() -> None:
    record = sign_record(PRIVATE_KEY, INFO_HASH, "daily", 7)

    assert verify_mutable_item(
        bytes.fromhex(record["public_key"]),
        build_dht_value(INFO_HASH),
        7,
        bytes.fromhex(record["signature"]),
        "daily",
    )
    assert "private" not in json.dumps(record)
    assert PRIVATE_KEY not in json.dumps(record)


def test_sequence_starts_at_one_then_follows_the_record_on_disk(tmp_path: Path) -> None:
    path = record_path(tmp_path, "daily")

    assert next_sequence(path) == 1

    write_record(path, sign_record(PRIVATE_KEY, INFO_HASH, "daily", 41))

    assert next_sequence(path) == 42
    assert load_record(path)["info_hash"] == INFO_HASH


@pytest.mark.parametrize(
    "change",
    [
        {"sequence": 99},
        {"info_hash": "cd" * 32},
        {"salt": "weekly"},
        {"sequence": 0},
        {"sequence": "41"},
    ],
)
def test_altered_record_is_refused_rather_than_counted_from(tmp_path: Path, change: dict) -> None:
    path = record_path(tmp_path, "daily")
    write_record(path, {**sign_record(PRIVATE_KEY, INFO_HASH, "daily", 41), **change})

    with pytest.raises(RecordError):
        next_sequence(path)


def test_each_salt_has_its_own_record_and_so_its_own_sequence(tmp_path: Path) -> None:
    write_record(record_path(tmp_path, "daily"), sign_record(PRIVATE_KEY, INFO_HASH, "daily", 41))

    assert next_sequence(record_path(tmp_path, "daily")) == 42
    assert next_sequence(record_path(tmp_path, "weekly")) == 1


@pytest.mark.parametrize("salt", ["", "../daily", ".hidden"])
def test_salt_that_cannot_name_a_file_is_refused(tmp_path: Path, salt: str) -> None:
    with pytest.raises(RecordError):
        record_path(tmp_path, salt)


def _publish(tmp_path: Path, monkeypatch, info_hash: str, sequence: int | None = None) -> dict:
    snapshot = tmp_path / cli.CANONICAL_SNAPSHOT_NAME
    snapshot.write_bytes(b"archive")
    monkeypatch.setattr(
        cli,
        "create_torrent",
        lambda **_: (str(snapshot) + ".torrent", SimpleNamespace(v1="cd" * 20, v2=info_hash)),
    )
    cli.cmd_publish(
        argparse.Namespace(
            private_key=PRIVATE_KEY,
            snapshot_file=str(snapshot),
            output_dir=None,
            original_filename="Nano_64_2026_12_02_00.7z",
            piece_size=1 << 20,
            state_file=str(tmp_path / "unused.json"),
            dry_run=False,
            no_announce=True,
            web_seed=None,
            sequence=sequence,
            salt="daily",
        )
    )
    return load_record(record_path(tmp_path, "daily"))


def test_publish_signs_a_record_for_each_new_torrent(tmp_path: Path, monkeypatch) -> None:
    first = _publish(tmp_path, monkeypatch, "ab" * 32)
    second = _publish(tmp_path, monkeypatch, "ef" * 32)

    assert (first["sequence"], first["info_hash"]) == (1, "ab" * 32)
    assert (second["sequence"], second["info_hash"]) == (2, "ef" * 32)


def test_publish_takes_an_operator_sequence_when_the_record_was_lost(
    tmp_path: Path, monkeypatch
) -> None:
    recovered = _publish(tmp_path, monkeypatch, "ab" * 32, sequence=500)
    following = _publish(tmp_path, monkeypatch, "ef" * 32)

    assert recovered["sequence"] == 500
    assert following["sequence"] == 501
