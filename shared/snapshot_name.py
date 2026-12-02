"""The archive's file name inside the torrent.

The name is part of the torrent, so it stays the same from one snapshot to the
next: a mirror then finds the previous archive under the new torrent's name
and reuses the pieces that still match. It differs between the two sources
because it says what the file is. An upstream archive is a 7z file; an archive
built from the local node is the ledger compressed with zstd, which can be
decompressed while it downloads.
"""

from __future__ import annotations

import os

UPSTREAM_SNAPSHOT_NAME = "nano-ledger-snapshot.7z"
NODE_SNAPSHOT_NAME = "nano-ledger-snapshot.ldb.zst"
SNAPSHOT_NAMES = (UPSTREAM_SNAPSHOT_NAME, NODE_SNAPSHOT_NAME)


def snapshot_name(source: str) -> str:
    return NODE_SNAPSHOT_NAME if source == "nano-node" else UPSTREAM_SNAPSHOT_NAME


SNAPSHOT_NAME = snapshot_name(os.environ.get("SNAPSHOT_SOURCE", "upstream"))
