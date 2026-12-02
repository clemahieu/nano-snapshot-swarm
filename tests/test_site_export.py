from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "status-api"))

import app.main as status_api
from nacl.signing import SigningKey

from producer.push_status import sign_push
from producer.site_export import export_site

SEED_HEX = "e06d3183d14159228433ed599221b80bd0a5ce8352e4bdf0262f76786ef1c74d"
PUBLIC_KEY_HEX = SigningKey(bytes.fromhex(SEED_HEX)).verify_key.encode().hex()
INFO_HASH = "ab" * 32
TORRENT_BYTES = b"fake-torrent-data"
NAMED_TORRENT = f"api/torrents/{INFO_HASH}/nano-ledger-snapshot.7z.torrent"


@pytest.fixture
def exported(tmp_path, monkeypatch) -> Path:
    data_dir = tmp_path / "status-api-data"
    monkeypatch.setattr(status_api, "DATA_DIR", data_dir)
    monkeypatch.setattr(status_api, "STATUS_FILE", data_dir / "status.json")
    monkeypatch.setattr(status_api, "TORRENT_FILE", data_dir / "torrent.bin")
    monkeypatch.setattr(status_api, "TORRENTS_DIR", data_dir / "torrents")
    monkeypatch.setattr(status_api, "PRODUCER_SIGNING_PUBKEY", PUBLIC_KEY_HEX)
    monkeypatch.setattr(status_api, "_current_status", None)
    monkeypatch.setattr(status_api, "_torrent_bytes", b"")
    payload = {
        "sequence": 42,
        "info_hash": INFO_HASH,
        "info_hash_v1": "cd" * 20,
        "torrent_name": "nano-ledger-snapshot.7z",
        "piece_size": 33554432,
        "snapshot_size_bytes": 64320000000,
        "timestamp": "2026-12-02T00:00:00+00:00",
        "torrent_file_b64": base64.b64encode(TORRENT_BYTES).decode("ascii"),
        "ledger": {
            "block_count": 220211081,
            "cemented_block_count": 220211081,
            "size_bytes": 130354188288,
        },
    }
    payload["signature"] = sign_push(SEED_HEX, payload)
    site = tmp_path / "site"
    export_site(status_api, payload, site)
    return site


def test_every_url_the_page_uses_exists_as_a_file(exported: Path) -> None:
    for relative_path in (
        "index.html",
        "api/status",
        "api/status-fragment",
        "api/latest.magnet",
        "health",
        "nano-snapshot-swarm.producer-signing-pubkey.txt",
        "static/xno-symbol.svg",
        NAMED_TORRENT,
    ):
        assert (exported / relative_path).is_file(), relative_path


def test_exported_page_shows_the_pushed_snapshot_and_links_the_torrent_file(
    exported: Path,
) -> None:
    index = (exported / "index.html").read_text()

    assert "<dt>DHT sequence</dt><dd>42</dd>" in index
    assert "<dt>Blocks</dt><dd>220,211,081</dd>" in index
    assert f'href="/{NAMED_TORRENT}"' in index
    assert (exported / NAMED_TORRENT).read_bytes() == TORRENT_BYTES


def test_exported_machine_readable_files_match_the_service(exported: Path) -> None:
    status = json.loads((exported / "api/status").read_text())

    assert status["sequence"] == 42
    assert status["producer_signing_pubkey"] == PUBLIC_KEY_HEX
    assert (exported / "api/latest.magnet").read_text() == status["magnet"]
    assert (
        exported / "nano-snapshot-swarm.producer-signing-pubkey.txt"
    ).read_text().strip() == PUBLIC_KEY_HEX


def test_exported_headers_file_carries_the_service_content_types(exported: Path) -> None:
    rules = (exported / "_headers").read_text()

    assert "/api/status\n  Content-Type: application/json\n" in rules
    assert "/health\n  Content-Type: application/json\n" in rules
    assert f"/{NAMED_TORRENT}\n  Content-Type: application/x-bittorrent\n" in rules


def test_command_exports_from_producer_state_files(tmp_path: Path) -> None:
    state = tmp_path / "publisher_state.json"
    state.write_text(json.dumps({"last_dht_seq": 9, "last_info_hash": INFO_HASH}))
    snapshot = tmp_path / "nano-ledger-snapshot.7z"
    snapshot.write_bytes(b"not an archive")
    torrent = tmp_path / "nano-ledger-snapshot.7z.torrent"
    torrent.write_bytes(TORRENT_BYTES)
    site = tmp_path / "site"

    subprocess.run(
        [
            sys.executable,
            "-m",
            "producer.site_export",
            "--output-dir",
            str(site),
            "--state-file",
            str(state),
            "--meta-file",
            str(tmp_path / "absent.json"),
            "--torrent-file",
            str(torrent),
            "--snapshot-file",
            str(snapshot),
        ],
        check=True,
        env={**os.environ, "DHT_PRIVATE_KEY": SEED_HEX},
    )

    status = json.loads((site / "api/status").read_text())
    assert status["sequence"] == 9
    assert status["producer_signing_pubkey"] == PUBLIC_KEY_HEX
