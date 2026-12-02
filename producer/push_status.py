from __future__ import annotations

import argparse
import base64
import datetime
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from nacl.signing import SigningKey

from shared.snapshot_name import SNAPSHOT_NAME

# How producer/seeder.py writes times in seeder-stats.json.
SEEDER_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S%z"


class PublicationStateError(Exception):
    pass


def _parse_private_key(hex_key: str) -> bytes:
    key_bytes = bytes.fromhex(hex_key)
    if len(key_bytes) == 64:
        return key_bytes[:32]
    if len(key_bytes) == 32:
        return key_bytes
    raise ValueError(f"Private key must be 32 or 64 bytes, got {len(key_bytes)}")


def canonical_push_payload(payload: dict) -> bytes:
    """Return the canonical JSON bytes signed by the Status API protocol."""
    unsigned = {
        key: value
        for key, value in payload.items()
        if key != "signature" and value is not None
    }
    return json.dumps(
        unsigned,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def sign_push(private_key_hex: str, payload: dict) -> str:
    seed = _parse_private_key(private_key_hex)
    signing_key = SigningKey(seed)
    signed = signing_key.sign(canonical_push_payload(payload))
    return signed.signature.hex()


def get_archive_listing(snapshot_path: str) -> str | None:
    if not snapshot_path.endswith(".7z"):
        return None
    try:
        p = Path(snapshot_path).resolve()
        result = subprocess.run(
            ["7z", "l", p.name],
            capture_output=True,
            text=True,
            timeout=30,
            cwd=p.parent,
        )
        if result.returncode != 0:
            return None
        lines = result.stdout.splitlines()
        for i, line in enumerate(lines):
            if line.startswith("--"):
                return "\n".join(lines[i:])
        return None
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None


def build_push_payload(
    private_key_hex: str,
    sequence: int,
    info_hash: str,
    torrent_name: str,
    piece_size: int,
    snapshot_file: str,
    torrent_file: str,
    timestamp: str,
    info_hash_v1: str | None = None,
    ledger: dict | None = None,
    download_url: str | None = None,
) -> dict:
    """Return the signed status envelope the Status API accepts at /api/push."""
    torrent_bytes = Path(torrent_file).read_bytes()
    torrent_b64 = base64.b64encode(torrent_bytes).decode("ascii")

    payload = {
        "sequence": sequence,
        "info_hash": info_hash,
        "torrent_name": torrent_name,
        "piece_size": piece_size,
        "snapshot_size_bytes": Path(snapshot_file).stat().st_size,
        "timestamp": timestamp,
        "torrent_file_b64": torrent_b64,
    }
    if info_hash_v1:
        payload["info_hash_v1"] = info_hash_v1
    if ledger:
        payload["ledger"] = ledger
    if download_url:
        payload["download_url"] = download_url

    listing = get_archive_listing(snapshot_file)
    if listing:
        payload["archive_listing"] = listing
    payload["signature"] = sign_push(private_key_hex, payload)
    return payload


def push_status(status_api_url: str, **payload_fields) -> dict:
    payload = build_push_payload(**payload_fields)
    req = urllib.request.Request(
        f"{status_api_url.rstrip('/')}/api/push",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_published_snapshot(state_file: str, meta_file: str, seeder_stats_file: str) -> dict:
    """Read the sequence, hashes, ledger summary and HTTPS address of the verified publication.

    The timestamp is when the seeder last verified its announce in the DHT, so
    a status republished on a timer shows a newer time only if the seeder has
    actually announced again.

    The sequence is the verified DHT mutable-item sequence. Mirrors make their
    update decisions from that exact signed value, so a separate local
    publication counter must never be shown to operators.
    """
    state_path = Path(state_file)
    if not state_path.exists():
        raise PublicationStateError(f"State file not found: {state_file}")
    state = json.loads(state_path.read_text())
    sequence = state.get("last_dht_seq")
    info_hash = state.get("last_info_hash", "")
    if not info_hash:
        raise PublicationStateError("No info hash in state file")
    if not isinstance(sequence, int) or sequence < 0:
        raise PublicationStateError("No verified DHT mutable-item sequence in state file")

    metadata = {}
    meta_path = Path(meta_file)
    if meta_path.exists():
        metadata = json.loads(meta_path.read_text())
        # The pipeline replaces the archive and this metadata, creates the
        # torrent and records its hash here, and only then has the seeder
        # verify it. Until that has happened the files describe a snapshot the
        # state file does not, and a status built from both would pair one
        # snapshot's hash with the other's size and download address.
        on_disk = metadata.get("torrent_info_hash")
        if on_disk != info_hash:
            raise PublicationStateError(
                "The seeder has not verified the snapshot on disk "
                f"({on_disk[:16] if on_disk else 'no torrent yet'}); "
                f"the published status stays on {info_hash[:16]}..."
            )
    stats_path = Path(seeder_stats_file)
    if not stats_path.exists():
        raise PublicationStateError(f"Seeder statistics not found: {seeder_stats_file}")
    stats = json.loads(stats_path.read_text())
    verified_at = stats.get("last_dht_publish")
    if stats.get("torrent_info_hash") != info_hash or not verified_at:
        raise PublicationStateError(
            f"The running seeder has not yet verified {info_hash[:16]}... in the DHT"
        )
    timestamp = (
        datetime.datetime.strptime(verified_at, SEEDER_TIME_FORMAT)
        .astimezone(datetime.timezone.utc)
        .isoformat()
    )
    return {
        "timestamp": timestamp,
        "sequence": sequence,
        "info_hash": info_hash,
        "info_hash_v1": metadata.get("torrent_info_hash_v1") or None,
        "ledger": metadata.get("ledger"),
        "download_url": metadata.get("download_url"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Push snapshot status to the status API")
    parser.add_argument("--status-api-url", required=True)
    parser.add_argument("--private-key", default=None)
    parser.add_argument("--state-file", default="publisher_state.json")
    parser.add_argument("--meta-file", default="snapshot-meta.json")
    parser.add_argument("--seeder-stats-file", default="seeder-stats.json")
    parser.add_argument("--torrent-file", required=True)
    parser.add_argument("--snapshot-file", required=True)
    parser.add_argument("--torrent-name", default=SNAPSHOT_NAME)
    parser.add_argument("--piece-size", type=int, default=32 * 1024 * 1024)
    args = parser.parse_args()

    private_key = args.private_key or os.environ.get("DHT_PRIVATE_KEY")
    if not private_key:
        print("ERROR: DHT_PRIVATE_KEY not set (env or --private-key)", file=sys.stderr)
        return 1

    try:
        published = load_published_snapshot(
            args.state_file, args.meta_file, args.seeder_stats_file
        )
    except PublicationStateError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1

    try:
        result = push_status(
            status_api_url=args.status_api_url,
            private_key_hex=private_key,
            torrent_name=args.torrent_name,
            piece_size=args.piece_size,
            snapshot_file=args.snapshot_file,
            torrent_file=args.torrent_file,
            **published,
        )
        print(json.dumps(result, indent=2))
        return 0
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        print(f"ERROR: HTTP {e.code}: {body}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
