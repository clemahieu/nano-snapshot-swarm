from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

# The publisher tests replace the network session, so the optional native
# libtorrent module only needs to exist during module import.
sys.modules.setdefault("libtorrent", SimpleNamespace())

from mirror.libtorrent_session import AlertSnapshot  # noqa: E402
from producer import publish as publish_module  # noqa: E402
from shared.bep46 import build_dht_value, sign_mutable_item  # noqa: E402

PRIVATE_KEY = "e06d3183d14159228433ed599221b80bd0a5ce8352e4bdf0262f76786ef1c74d"


def _public_key() -> bytes:
    import nacl.signing

    return bytes(nacl.signing.SigningKey(bytes.fromhex(PRIVATE_KEY)).verify_key)


def _mutable_alert(
    info_hash: str,
    sequence: int,
    *,
    authoritative: bool = True,
) -> AlertSnapshot:
    public_key = _public_key()
    value = build_dht_value(info_hash)
    signature, _ = sign_mutable_item(PRIVATE_KEY, value, sequence, "daily")
    return AlertSnapshot(
        type_name="dht_mutable_item_alert",
        category=0,
        message="verified test item",
        extra={
            "key": public_key.hex(),
            "signature": signature.hex(),
            "seq": sequence,
            "salt": "daily",
            "item": value,
            "authoritative": authoritative,
        },
    )


def test_verified_snapshot_requires_the_signed_alert_signature() -> None:
    alert = _mutable_alert("ab" * 32, 55)
    assert publish_module._verified_snapshot_from_alert(alert, _public_key(), "daily") == (
        55,
        "ab" * 32,
    )


class FakeDHTSession:
    def __init__(self, **_: object) -> None:
        self.info_hash = "ab" * 32
        self.stopped = False

    def start(self) -> None:
        pass

    def stop(self) -> None:
        self.stopped = True

    def wait_for_dht_bootstrap(self, timeout: float) -> bool:
        return True

    def lookup_dht_mutable_item(
        self,
        _public_key: bytes,
        salt: str,
        timeout: float,
    ) -> list[AlertSnapshot]:
        return [_mutable_alert(self.info_hash, 55)]


def _record(sequence: int = 55) -> dict:
    from producer.dht_record import sign_record

    return sign_record(PRIVATE_KEY, "ab" * 32, "daily", sequence)


def _announced(sequence: int = 55) -> dict:
    return {"sequence": sequence, "observed_sequence": sequence - 1, "direct_acknowledgements": 7}


def test_publication_requires_verified_readback_and_persists_dht_sequence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(publish_module, "LibtorrentSession", FakeDHTSession)
    announced: list[dict] = []
    monkeypatch.setattr(
        publish_module, "announce_record", lambda record: announced.append(record) or _announced()
    )
    state_path = tmp_path / "publisher-state.json"

    result = publish_module.publish_to_dht(_record(), state_path=str(state_path))

    assert announced == [_record()]
    assert result["confirmed"] is True
    assert result["dht_seq"] == 55
    saved = json.loads(state_path.read_text())
    assert saved["last_dht_seq"] == 55
    assert saved["last_dht_info_hash"] == "ab" * 32


class NeverVerifiesSession(FakeDHTSession):
    def lookup_dht_mutable_item(
        self,
        _public_key: bytes,
        salt: str,
        timeout: float,
    ) -> list[AlertSnapshot]:
        return [_mutable_alert("cd" * 32, 55)]


def test_publication_does_not_persist_state_without_verified_readback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(publish_module, "LibtorrentSession", NeverVerifiesSession)
    monkeypatch.setattr(publish_module, "announce_record", lambda _record: _announced())
    monkeypatch.setattr(
        publish_module,
        "_wait_for_verified_snapshot",
        lambda *args, **kwargs: None,
    )
    state_path = tmp_path / "publisher-state.json"
    state_path.write_text(json.dumps({"last_seq": 7, "last_info_hash": "ef" * 32}))

    with pytest.raises(publish_module.PublishError):
        publish_module.publish_to_dht(_record(), state_path=str(state_path))

    assert json.loads(state_path.read_text()) == {
        "last_seq": 7,
        "last_info_hash": "ef" * 32,
    }


def test_publication_reports_a_helper_refusal_as_a_publish_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(publish_module, "LibtorrentSession", FakeDHTSession)

    def refuse(_record: dict) -> dict:
        raise RuntimeError("native DHT publisher failed: DHT already holds sequence 90")

    monkeypatch.setattr(publish_module, "announce_record", refuse)

    with pytest.raises(publish_module.PublishError, match="already holds sequence 90"):
        publish_module.publish_to_dht(_record(), state_path=str(tmp_path / "state.json"))


def test_dry_run_reports_the_record_without_touching_the_dht(tmp_path: Path) -> None:
    result = publish_module.publish_to_dht(
        _record(), state_path=str(tmp_path / "state.json"), dry_run=True
    )

    assert result == {"seq": 1, "dht_seq": 55, "info_hash_hex": "ab" * 32, "dry_run": True}


def test_seeder_announces_the_signed_record_and_reads_it_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from producer import seeder as seeder_module

    session = FakeDHTSession()
    session.info_hash = "ab" * 32
    announced: list[dict] = []
    monkeypatch.setattr(
        seeder_module, "announce_record", lambda record: announced.append(record) or _announced()
    )

    result = seeder_module._dht_publish(session, _record())

    assert announced == [_record()]
    assert result == {"sequence": 55, "direct_acknowledgements": 7}


def test_seeder_announce_is_unverified_until_the_same_sequence_reads_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from producer import seeder as seeder_module

    monkeypatch.setattr(seeder_module, "announce_record", lambda _record: _announced(56))
    monkeypatch.setattr(
        seeder_module, "_wait_for_verified_snapshot", lambda *_args, **_kwargs: (55, "ab" * 32)
    )

    with pytest.raises(RuntimeError, match="announced sequence 56, read back sequence 55"):
        seeder_module._dht_publish(FakeDHTSession(), _record(56))


def test_nothing_signs_on_the_dht_session_and_the_seeder_holds_no_key() -> None:
    seeder = Path("producer/seeder.py").read_text()
    helper = Path("producer/dht_put_helper.cpp").read_text()

    assert "private_key" not in Path("mirror/libtorrent_session.py").read_text()
    for source in (seeder, helper):
        assert "DHT_PRIVATE_KEY" not in source
        assert "secret_key" not in source
        assert "sign_mutable_item" not in source
