from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from mirror.libtorrent_session import AlertSnapshot, LibtorrentSession
from producer.dht_put import announce_record
from shared.bep46 import parse_dht_value, verify_mutable_item
from shared.nano_identity import compute_bep46_target_id

STATE_FILE = "publisher_state.json"
DEFAULT_SALT = "daily"
DHT_BOOTSTRAP_TIMEOUT = 120
DHT_VERIFY_TIMEOUT = 120

logger = logging.getLogger("producer.publish")


def load_state(state_path: str = STATE_FILE) -> dict:
    p = Path(state_path)
    if p.exists():
        with open(p) as f:
            return json.load(f)
    return {"last_seq": 0, "last_info_hash": ""}


def save_state(state: dict, state_path: str = STATE_FILE) -> None:
    with open(state_path, "w") as f:
        json.dump(state, f, indent=2)


class PublishError(Exception):
    pass


def _raw_dht_value(item: object) -> bytes | None:
    if isinstance(item, (bytes, bytearray)):
        return bytes(item)
    if isinstance(item, str):
        return item.encode("latin-1")
    if isinstance(item, dict):
        value = item.get("value") or item.get(b"value")
        return _raw_dht_value(value)
    return None


def _verified_snapshot_from_alert(
    alert: AlertSnapshot,
    expected_public_key: bytes,
    salt: str,
) -> tuple[int, str] | None:
    returned_key_hex = alert.extra.get("key")
    signature_hex = alert.extra.get("signature")
    sequence = alert.extra.get("seq", 0)
    value = _raw_dht_value(alert.extra.get("item"))
    if not isinstance(returned_key_hex, str) or not isinstance(signature_hex, str):
        return None
    if value is None:
        return None
    try:
        returned_key = bytes.fromhex(returned_key_hex)
        signature = bytes.fromhex(signature_hex)
    except ValueError:
        return None
    if returned_key != expected_public_key:
        return None
    if not verify_mutable_item(returned_key, value, int(sequence), signature, salt):
        return None
    try:
        info_hash = parse_dht_value(value)[b"info_hash"].hex()
    except (KeyError, TypeError, ValueError):
        return None
    return int(sequence), info_hash


def _select_verified_snapshot(
    alerts: list[AlertSnapshot],
    expected_public_key: bytes,
    expected_info_hash: str,
    salt: str,
) -> tuple[int, str] | None:
    verified = [
        result
        for alert in alerts
        if (result := _verified_snapshot_from_alert(alert, expected_public_key, salt))
        is not None
    ]
    if not verified:
        return None

    highest_sequence = max(sequence for sequence, _ in verified)
    highest_hashes = {info_hash for sequence, info_hash in verified if sequence == highest_sequence}
    if len(highest_hashes) != 1:
        logger.warning(
            "Conflicting signed DHT mutable-item candidates at sequence=%s; rejecting lookup",
            highest_sequence,
        )
        return None

    info_hash = highest_hashes.pop()
    if info_hash != expected_info_hash:
        logger.warning(
            "Highest verified DHT mutable-item candidate does not match the requested "
            "torrent: sequence=%s, info_hash=%s...",
            highest_sequence,
            info_hash[:16],
        )
        return None
    return highest_sequence, info_hash


def _wait_for_verified_snapshot(
    session: LibtorrentSession,
    public_key: bytes,
    expected_info_hash: str,
    salt: str,
    timeout: float,
) -> tuple[int, str] | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        remaining = max(1.0, deadline - time.time())
        alerts = session.lookup_dht_mutable_item(
            public_key,
            salt,
            timeout=min(15.0, remaining),
        )
        if alerts is None:
            continue
        verified = _select_verified_snapshot(
            alerts,
            public_key,
            expected_info_hash,
            salt,
        )
        if verified is not None:
            return verified
        time.sleep(1)
    return None


def publish_to_dht(record: dict, state_path: str = STATE_FILE, dry_run: bool = False) -> dict:
    """Announce a signed record from a short-lived session and read it back."""
    state = load_state(state_path)
    seq = state.get("last_seq", 0) + 1
    public_key = bytes.fromhex(record["public_key"])
    info_hash_hex = record["info_hash"]
    target_id = compute_bep46_target_id(public_key, record["salt"])

    print(f"Verification using PRODUCER_SIGNING_PUBKEY: {record['public_key']}")
    print(f"DHT mutable-item target ID (SHA-1): {target_id.hex()[:16]}...")
    print(
        "Publishing snapshot: "
        f"DHT sequence={record['sequence']}, info_hash={info_hash_hex[:16]}..., "
        f"salt='{record['salt']}'"
    )

    if dry_run:
        print("DRY RUN — not publishing to DHT")
        return {
            "seq": seq,
            "dht_seq": record["sequence"],
            "info_hash_hex": info_hash_hex,
            "dry_run": True,
        }

    dht_session = LibtorrentSession(
        data_dir=str(Path(state_path).resolve().parent),
        listen_port=6883,
        load_dht_state=False,
    )
    dht_session.start()
    try:
        print("Waiting for DHT to bootstrap...")
        if not dht_session.wait_for_dht_bootstrap(timeout=DHT_BOOTSTRAP_TIMEOUT):
            raise PublishError("DHT bootstrap did not complete")

        print("Announcing and verifying DHT mutable item...")
        try:
            announced = announce_record(record)
        except RuntimeError as error:
            raise PublishError(str(error)) from error
        print(
            "DHT mutable-item announce completed: "
            f"sequence={announced['sequence']}, "
            f"direct acknowledgements={announced['direct_acknowledgements']}"
        )
        verified = _wait_for_verified_snapshot(
            dht_session,
            public_key,
            info_hash_hex,
            record["salt"],
            timeout=DHT_VERIFY_TIMEOUT,
        )
        if verified is None or verified[0] != record["sequence"]:
            raise PublishError(
                "DHT publication was not verified by reading back the exact signed snapshot"
            )
        state["last_seq"] = seq
        state["last_info_hash"] = info_hash_hex
        state["last_dht_seq"] = record["sequence"]
        state["last_dht_info_hash"] = info_hash_hex
        save_state(state, state_path)
        print(
            "DHT mutable item verified: "
            f"sequence={record['sequence']}, info_hash={info_hash_hex[:16]}..."
        )
        return {
            "seq": seq,
            "dht_seq": record["sequence"],
            "info_hash_hex": info_hash_hex,
            "confirmed": True,
            "direct_acknowledgements": announced["direct_acknowledgements"],
        }
    finally:
        dht_session.stop()
