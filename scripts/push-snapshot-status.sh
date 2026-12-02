#!/usr/bin/env bash
# Publish the current snapshot's status: to a hosted Status API, as a static
# site, or both, according to which destinations are configured.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_DIR/scripts/runtime-config.sh"
OUTPUT_DIR="${OUTPUT_DIR:-$HOME/nano-snapshots}"
STATUS_API_URL="${STATUS_API_URL:-}"  # Use the direct Fly hostname unless Cloudflare permits POST /api/push
STATIC_SITE_DIR="${STATIC_SITE_DIR:-}"
STATIC_SITE_PUBLISH_COMMAND="${STATIC_SITE_PUBLISH_COMMAND:-}"

if [ -z "$STATUS_API_URL" ] && [ -z "$STATIC_SITE_DIR" ]; then
    echo "Neither STATUS_API_URL nor STATIC_SITE_DIR is set, skipping status publication"
    exit 0
fi

META_FILE="${OUTPUT_DIR}/snapshot-meta.json"
STATE_FILE="${PUBLISHER_STATE_FILE:-${REPO_DIR}/publisher_state.json}"
SNAPSHOT_FILE="${OUTPUT_DIR}/$(snapshot_name)"
TORRENT_FILE="${SNAPSHOT_FILE}.torrent"

cd "$REPO_DIR"
source .venv/bin/activate
if [ -z "${DHT_PRIVATE_KEY:-}" ] && [ -f "$HOME/.env" ]; then
    source "$HOME/.env"
fi
SNAPSHOT_ARGS=(
    --private-key "$DHT_PRIVATE_KEY"
    --state-file "$STATE_FILE"
    --meta-file "$META_FILE"
    --seeder-stats-file "${SEEDER_STATE_DIR:-$OUTPUT_DIR}/seeder-stats.json"
    --torrent-file "$TORRENT_FILE"
    --snapshot-file "$SNAPSHOT_FILE"
)

if [ -n "$STATUS_API_URL" ]; then
    python -m producer.push_status --status-api-url "$STATUS_API_URL" "${SNAPSHOT_ARGS[@]}"
fi

if [ -n "$STATIC_SITE_DIR" ]; then
    python -m producer.site_export --output-dir "$STATIC_SITE_DIR" "${SNAPSHOT_ARGS[@]}"
    if [ -n "$STATIC_SITE_PUBLISH_COMMAND" ]; then
        # The operator's own upload step, run with the exported directory as
        # its working directory.
        (cd "$STATIC_SITE_DIR" && bash -c "$STATIC_SITE_PUBLISH_COMMAND")
    fi
fi
