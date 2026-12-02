"""The signed DHT pointer the pipeline hands to the seeder.

The pipeline holds the signing key and signs one record per snapshot. The
seeder announces that record as it stands, so the process that faces the
swarm never holds the key. The record file is also the sequence counter: each
new record takes the sequence after the one it replaces. A key has one
sequence per salt, so each salt has its own file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from shared.bep46 import build_dht_value, sign_mutable_item, verify_mutable_item

FIRST_SEQUENCE = 1


class RecordError(Exception):
    pass


def record_path(directory: Path, salt: str) -> Path:
    if not salt or os.sep in salt or salt.startswith("."):
        raise RecordError(f"salt cannot name a record file: {salt!r}")
    return directory / f"dht-record.{salt}.json"


def load_record(path: Path) -> dict | None:
    """Return the record at ``path`` if its signature is valid, None if absent."""
    if not path.exists():
        return None
    try:
        record = json.loads(path.read_text())
        public_key = bytes.fromhex(record["public_key"])
        signature = bytes.fromhex(record["signature"])
        value = build_dht_value(record["info_hash"])
        sequence = record["sequence"]
        salt = record["salt"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise RecordError(f"{path} is not a DHT record: {error}") from error
    if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < FIRST_SEQUENCE:
        raise RecordError(f"{path} has an invalid sequence: {sequence!r}")
    if not isinstance(salt, str) or not salt:
        raise RecordError(f"{path} has an invalid salt: {salt!r}")
    if not verify_mutable_item(public_key, value, sequence, signature, salt):
        raise RecordError(f"{path} does not carry a valid signature")
    return record


def next_sequence(path: Path) -> int:
    previous = load_record(path)
    return FIRST_SEQUENCE if previous is None else previous["sequence"] + 1


def sign_record(private_key_hex: str, info_hash_hex: str, salt: str, sequence: int) -> dict:
    signature, public_key = sign_mutable_item(
        private_key_hex, build_dht_value(info_hash_hex), sequence, salt
    )
    return {
        "public_key": public_key.hex(),
        "salt": salt,
        "sequence": sequence,
        "info_hash": info_hash_hex,
        "signature": signature.hex(),
    }


def write_record(path: Path, record: dict) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(record, indent=2) + "\n")
    os.replace(temporary, path)
