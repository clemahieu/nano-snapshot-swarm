"""Write the status page as static files for a host that only serves files.

The export runs the Status API in-process, hands it the same signed push a
hosted instance would receive, and saves each public response at the path it
is served from. A static host given the output directory therefore publishes
exactly what the service would, with nothing listening on the producer.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path

from nacl.signing import SigningKey

from producer.push_status import (
    PublicationStateError,
    _parse_private_key,
    build_push_payload,
    load_published_snapshot,
)
from shared.snapshot_name import SNAPSHOT_NAME

STATUS_API_DIR = Path(__file__).resolve().parent.parent / "status-api"
INDEX_FILENAME = "index.html"
HEADERS_FILENAME = "_headers"
REDIRECTS_FILENAME = "_redirects"
FIXED_ROUTES = (
    "/api/status",
    "/api/status-fragment",
    "/api/latest.magnet",
    "/health",
    "/nano-snapshot-swarm.producer-signing-pubkey.txt",
)


def export_site(status_api, payload: dict, output_dir: Path) -> None:
    """Render every public route of ``status_api`` (the app.main module)."""
    from fastapi.testclient import TestClient

    with TestClient(status_api.app) as client:
        pushed = client.post("/api/push", json=payload)
        assert pushed.status_code == 200, pushed.text
        status = client.get("/api/status").json()

        pages = {route: route.lstrip("/") for route in FIXED_ROUTES}
        pages["/"] = INDEX_FILENAME
        pages[status["named_torrent_download_url"]] = status["named_torrent_download_url"].lstrip(
            "/"
        )
        header_rules = []
        for route, relative_path in pages.items():
            response = client.get(route)
            assert response.status_code == 200, (route, response.status_code)
            destination = output_dir / relative_path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(response.content)
            header_rules.append(f"{route}\n  Content-Type: {response.headers['content-type']}\n")

    # A static host picks a content type from the file extension, and routes
    # such as /api/status have none. Cloudflare and Netlify read this file.
    (output_dir / HEADERS_FILENAME).write_text("".join(header_rules))

    # The stable address of the current archive is a redirect, which a static
    # host takes from this file. It is rewritten or removed on every export so
    # it never outlives the archive it points to.
    redirects = output_dir / REDIRECTS_FILENAME
    if status.get("download_url"):
        redirects.write_text(f"{status_api.LATEST_ARCHIVE_ROUTE} {status['download_url']} 302\n")
    else:
        redirects.unlink(missing_ok=True)

    shutil.copytree(
        Path(status_api.__file__).parent / "static", output_dir / "static", dirs_exist_ok=True
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Export the status page as static files")
    parser.add_argument("--output-dir", required=True, type=Path)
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

    payload = build_push_payload(
        private_key_hex=private_key,
        torrent_name=args.torrent_name,
        piece_size=args.piece_size,
        snapshot_file=args.snapshot_file,
        torrent_file=args.torrent_file,
        **published,
    )

    # The Status API reads its key and storage location when it is imported.
    public_key = SigningKey(_parse_private_key(private_key)).verify_key.encode().hex()
    with tempfile.TemporaryDirectory() as data_dir:
        os.environ["PRODUCER_SIGNING_PUBKEY"] = public_key
        os.environ["DATA_DIR"] = data_dir
        sys.path.insert(0, str(STATUS_API_DIR))
        import app.main as status_api

        export_site(status_api, payload, args.output_dir)
    print(f"Exported status page for sequence {published['sequence']} to {args.output_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
