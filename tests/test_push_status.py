from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, "status-api")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from producer import push_status as push_status_module
from producer.push_status import canonical_push_payload, sign_push


@pytest.fixture
def key_pair():
    """Return a deterministic Ed25519 key pair for testing."""
    from nacl.signing import SigningKey

    seed = bytes.fromhex("e06d3183d14159228433ed599221b80bd0a5ce8352e4bdf0262f76786ef1c74d")
    signing_key = SigningKey(seed)
    verify_key = signing_key.verify_key
    return signing_key, verify_key


class TestSignPush:
    def test_sign_and_verify_roundtrip(self, key_pair):
        signing_key, verify_key = key_pair
        private_key_hex = signing_key._signing_key.hex()
        payload = {
            "sequence": 42,
            "info_hash": "ab" * 32,
            "info_hash_v1": "cd" * 20,
            "torrent_name": "nano-ledger-snapshot.7z",
            "piece_size": 33554432,
            "snapshot_size_bytes": 64320000000,
            "timestamp": "2026-04-23T00:00:00Z",
            "torrent_file_b64": "ZmFrZQ==",
            "archive_listing": "listing",
        }

        signature_hex = sign_push(private_key_hex, payload)
        signature = bytes.fromhex(signature_hex)

        verify_key.verify(canonical_push_payload(payload), signature)

        from app.main import canonical_push_payload as api_canonical_push_payload

        assert api_canonical_push_payload(payload) == canonical_push_payload(payload)

    def test_sign_rejects_wrong_key(self, key_pair):
        signing_key, _ = key_pair
        private_key_hex = signing_key._signing_key.hex()

        payload = {
            "sequence": 42,
            "info_hash": "ab" * 32,
            "torrent_name": "nano-ledger-snapshot.7z",
            "piece_size": 1,
            "snapshot_size_bytes": 1,
            "timestamp": "2026-04-23T00:00:00Z",
            "torrent_file_b64": "ZmFrZQ==",
        }
        signature_hex = sign_push(private_key_hex, payload)
        signature = bytes.fromhex(signature_hex)

        wrong_key = bytes.fromhex(
            "cdbc9284015e84c225f0e67b891606505a60cf1218b127ac1c1edb6444567e6b"
        )
        from nacl.exceptions import BadSignatureError
        from nacl.signing import VerifyKey

        verify_key = VerifyKey(wrong_key)
        with pytest.raises(BadSignatureError):
            verify_key.verify(canonical_push_payload(payload), signature)

    def test_different_sequence_produces_different_signature(self, key_pair):
        signing_key, _ = key_pair
        private_key_hex = signing_key._signing_key.hex()

        first = {"sequence": 1, "info_hash": "ab" * 32, "timestamp": "2026-04-23T00:00:00Z"}
        second = {**first, "sequence": 2}
        sig1 = sign_push(private_key_hex, first)
        sig2 = sign_push(private_key_hex, second)
        assert sig1 != sig2

    def test_different_info_hash_produces_different_signature(self, key_pair):
        signing_key, _ = key_pair
        private_key_hex = signing_key._signing_key.hex()

        first = {"sequence": 1, "info_hash": "ab" * 32, "timestamp": "2026-04-23T00:00:00Z"}
        second = {**first, "info_hash": "cd" * 32}
        sig1 = sign_push(private_key_hex, first)
        sig2 = sign_push(private_key_hex, second)
        assert sig1 != sig2


def seeder_stats(tmp_path: Path, info_hash: str = "ab" * 32) -> str:
    """Statistics of a seeder that last verified ``info_hash`` at a known time."""
    path = tmp_path / "seeder-stats.json"
    path.write_text(
        json.dumps({"torrent_info_hash": info_hash, "last_dht_publish": "2026-12-02T15:27:26+0100"})
    )
    return str(path)


def test_main_uses_verified_dht_sequence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_path = tmp_path / "publisher_state.json"
    state_path.write_text(
        json.dumps(
            {
                "last_seq": 12,
                "last_dht_seq": 1360,
                "last_info_hash": "ab" * 32,
            }
        )
    )
    captured: dict[str, object] = {}

    def fake_push_status(**kwargs: object) -> dict[str, bool]:
        captured.update(kwargs)
        return {"ok": True}

    monkeypatch.setenv("DHT_PRIVATE_KEY", "00" * 32)
    monkeypatch.setattr(push_status_module, "push_status", fake_push_status)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "push_status.py",
            "--status-api-url",
            "https://status.example",
            "--state-file",
            str(state_path),
            "--seeder-stats-file",
            seeder_stats(tmp_path),
            "--torrent-file",
            str(tmp_path / "snapshot.torrent"),
            "--snapshot-file",
            str(tmp_path / "snapshot.7z"),
        ],
    )

    assert push_status_module.main() == 0
    assert captured["sequence"] == 1360


def test_main_rejects_unverified_dht_sequence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_path = tmp_path / "publisher_state.json"
    state_path.write_text(json.dumps({"last_seq": 12, "last_info_hash": "ab" * 32}))
    monkeypatch.setenv("DHT_PRIVATE_KEY", "00" * 32)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "push_status.py",
            "--status-api-url",
            "https://status.example",
            "--state-file",
            str(state_path),
            "--torrent-file",
            str(tmp_path / "snapshot.torrent"),
            "--snapshot-file",
            str(tmp_path / "snapshot.7z"),
        ],
    )

    assert push_status_module.main() == 1
    assert "No verified DHT mutable-item sequence" in capsys.readouterr().err


def test_status_is_not_built_while_the_snapshot_on_disk_is_unverified(tmp_path: Path) -> None:
    state_path = tmp_path / "publisher_state.json"
    state_path.write_text(json.dumps({"last_dht_seq": 7, "last_info_hash": "ab" * 32}))
    meta_path = tmp_path / "snapshot-meta.json"

    stats = seeder_stats(tmp_path)

    # A new torrent the seeder has not verified, then a new archive whose
    # torrent has not been created yet.
    for metadata in ({"torrent_info_hash": "cd" * 32}, {"original_filename": "new.ldb.zst"}):
        meta_path.write_text(json.dumps(metadata))
        with pytest.raises(push_status_module.PublicationStateError, match="has not verified"):
            push_status_module.load_published_snapshot(str(state_path), str(meta_path), stats)

    meta_path.write_text(json.dumps({"torrent_info_hash": "ab" * 32}))
    published = push_status_module.load_published_snapshot(str(state_path), str(meta_path), stats)
    assert published["sequence"] == 7


def test_status_time_is_when_the_seeder_last_verified_its_announce(tmp_path: Path) -> None:
    state_path = tmp_path / "publisher_state.json"
    state_path.write_text(json.dumps({"last_dht_seq": 7, "last_info_hash": "ab" * 32}))
    absent_meta = str(tmp_path / "absent.json")

    published = push_status_module.load_published_snapshot(
        str(state_path), absent_meta, seeder_stats(tmp_path)
    )
    assert published["timestamp"] == "2026-12-02T14:27:26+00:00"

    # A seeder that is serving another torrent, or has not verified since it
    # started, has nothing to report for this snapshot.
    for stats in (
        {"torrent_info_hash": "cd" * 32, "last_dht_publish": "2026-12-02T15:27:26+0100"},
        {"torrent_info_hash": "ab" * 32, "last_dht_publish": None},
    ):
        (tmp_path / "seeder-stats.json").write_text(json.dumps(stats))
        with pytest.raises(push_status_module.PublicationStateError, match="not yet verified"):
            push_status_module.load_published_snapshot(
                str(state_path), absent_meta, str(tmp_path / "seeder-stats.json")
            )


def test_main_pushes_ledger_measurements_and_https_address_from_snapshot_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_path = tmp_path / "publisher_state.json"
    state_path.write_text(json.dumps({"last_dht_seq": 7, "last_info_hash": "ab" * 32}))
    ledger = {
        "block_count": 220211081,
        "cemented_block_count": 220211081,
        "size_bytes": 130354188288,
        "copied_at": "2026-12-02T03:04:05+00:00",
    }
    meta_path = tmp_path / "snapshot-meta.json"
    meta_path.write_text(
        json.dumps(
            {
                "torrent_info_hash": "ab" * 32,
                "ledger": ledger,
                "download_url": "https://download.example/a.7z",
            }
        )
    )
    captured: dict[str, object] = {}

    def fake_push_status(**kwargs: object) -> dict[str, bool]:
        captured.update(kwargs)
        return {"ok": True}

    monkeypatch.setenv("DHT_PRIVATE_KEY", "00" * 32)
    monkeypatch.setattr(push_status_module, "push_status", fake_push_status)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "push_status.py",
            "--status-api-url",
            "https://status.example",
            "--state-file",
            str(state_path),
            "--seeder-stats-file",
            seeder_stats(tmp_path),
            "--meta-file",
            str(meta_path),
            "--torrent-file",
            str(tmp_path / "snapshot.torrent"),
            "--snapshot-file",
            str(tmp_path / "snapshot.7z"),
        ],
    )

    assert push_status_module.main() == 0
    assert captured["ledger"] == ledger
    assert captured["download_url"] == "https://download.example/a.7z"
