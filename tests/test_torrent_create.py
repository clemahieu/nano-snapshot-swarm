import sys
from types import SimpleNamespace

import pytest


class FakeCreateTorrent:
    def __init__(self, _storage, piece_size: int) -> None:
        self.url_seeds: list[str] = []

    def add_tracker(self, _url: str) -> None:
        pass

    def set_comment(self, _comment: str) -> None:
        pass

    def add_url_seed(self, url: str) -> None:
        self.url_seeds.append(url)

    def generate(self) -> dict:
        return {b"info": {}, b"url-list": list(self.url_seeds)}


@pytest.fixture
def generated(monkeypatch) -> list[dict]:
    entries: list[dict] = []

    def bencode(entry: dict) -> bytes:
        entries.append(entry)
        return b"torrent"

    hashes = SimpleNamespace(v1="11" * 20, v2="22" * 32)
    monkeypatch.setitem(
        sys.modules,
        "libtorrent",
        SimpleNamespace(
            file_storage=lambda: object(),
            add_files=lambda _storage, _path: None,
            create_torrent=FakeCreateTorrent,
            set_piece_hashes=lambda _torrent, _directory: None,
            bencode=bencode,
            torrent_info=lambda _data: SimpleNamespace(info_hashes=lambda: hashes),
        ),
    )
    return entries


def test_web_seed_is_listed_in_the_torrent(tmp_path, generated: list[dict]) -> None:
    from producer.torrent_create import create_torrent

    archive = tmp_path / "nano-ledger-snapshot.7z"
    archive.write_bytes(b"archive")

    create_torrent(str(archive), web_seed="https://download.example/Nano_64_2026_12_02_00.7z")

    assert generated[0][b"url-list"] == ["https://download.example/Nano_64_2026_12_02_00.7z"]


def test_torrent_has_no_web_seed_unless_one_is_given(tmp_path, generated: list[dict]) -> None:
    from producer.torrent_create import create_torrent

    archive = tmp_path / "nano-ledger-snapshot.7z"
    archive.write_bytes(b"archive")

    create_torrent(str(archive))

    assert generated[0][b"url-list"] == []
