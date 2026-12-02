from __future__ import annotations

import json
from pathlib import Path

import pytest

from producer import dht_put

RECORD = {
    "public_key": "12" * 32,
    "salt": "daily",
    "sequence": 1361,
    "info_hash": "ab" * 32,
    "signature": "34" * 64,
}


def _helper(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stdout: dict) -> dict[str, object]:
    helper = tmp_path / "nano-dht-put"
    helper.write_text("#!/bin/sh\n")
    helper.chmod(0o700)
    monkeypatch.setenv("DHT_PUT_HELPER", str(helper))

    class Result:
        returncode = 0
        stderr = ""

    Result.stdout = json.dumps(stdout)
    captured: dict[str, object] = {"helper": str(helper)}

    def fake_run(arguments: list[str], **kwargs: object) -> Result:
        captured["arguments"] = arguments
        captured.update(kwargs)
        return Result()

    monkeypatch.setattr(dht_put.subprocess, "run", fake_run)
    return captured


def test_native_publisher_is_given_the_finished_record_and_no_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured = _helper(
        monkeypatch,
        tmp_path,
        {"sequence": 1361, "observed_sequence": 1361, "direct_acknowledgements": 7},
    )

    result = dht_put.announce_record(RECORD)

    assert captured["arguments"] == [
        captured["helper"],
        "--public-key", "12" * 32,
        "--salt", "daily",
        "--sequence", "1361",
        "--info-hash", "ab" * 32,
        "--signature", "34" * 64,
    ]
    assert result == {
        "sequence": 1361,
        "observed_sequence": 1361,
        "direct_acknowledgements": 7,
    }


def test_native_publisher_rejects_a_sequence_other_than_the_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _helper(
        monkeypatch,
        tmp_path,
        {"sequence": 1362, "observed_sequence": 1360, "direct_acknowledgements": 7},
    )

    with pytest.raises(RuntimeError, match="not the record's 1361"):
        dht_put.announce_record(RECORD)
