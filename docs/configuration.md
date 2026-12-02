# Configuration Reference

All environment variables, CLI flags, and Docker Compose options.

---

## Mirror: Environment Variables

The default OpenRAI mirror stream is baked into the published Docker image and stored in the repo root `PRODUCER_SIGNING_PUBKEY` file for local builds and `uvx --from .` usage. Most mirror and leech users do not need to set `PRODUCER_SIGNING_PUBKEY` unless they are following a different producer.

| Variable | Default | Required | Description |
|---|---|---|---|
| `PRODUCER_SIGNING_PUBKEY` | baked into image / repo | No | 32-byte Ed25519 public key (hex, 64 chars); override only to follow a different producer |
| `DATA_DIR` | `/data` | No | Directory for ledger data and state |
| `DHT_SALT` | `daily` | No | DHT mutable item salt namespace |
| `POLL_INTERVAL` | `600` | No | DHT poll interval in seconds (swarm mode only) |
| `SEED_PEERS` | `bandwidth-martyr.openrai.org:6881` in the public image | No | Comma-separated explicit P2P peers for initial connection |
| `LOG_LEVEL` | `INFO` | No | Python log level: `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `METRICS_ENABLED` | `true` | No | Strict boolean; unset/empty uses the default, `false` disables the local Prometheus endpoint |
| `METRICS_PORT` | `9109` | No | Local Prometheus endpoint port |
| `METRICS_BIND` | `127.0.0.1` | No | Local Prometheus bind address; do not expose without authentication |

---

## Mirror: CLI Flags

```bash
python -m mirror.watcher [flags]
```

| Flag | Env | Default | Description |
|---|---|---|---|
| `--producer-signing-pubkey` | `PRODUCER_SIGNING_PUBKEY` | baked into image / repo | Ed25519 public key hex |
| `--data-dir` | `DATA_DIR` | `/data` | Data directory |
| `--salt` | `DHT_SALT` | `daily` | DHT salt |
| `--poll-interval` | `POLL_INTERVAL` | `600` | Poll interval in seconds |
| `--log-level` | `LOG_LEVEL` | `INFO` | Log level |
| `--once` | — | `False` | Leech mode: download once then exit |
| `--download-timeout` | — | `1800` | Swarm-only inactivity timeout in seconds (`0`=never exit; ignored in `--once` mode) |

---

## Docker Compose Reference

```yaml
services:
  nano-mirror:
    image: ghcr.io/openrai/nano-snapshot-swarm/nano-p2p-mirror:latest
    environment:
      DATA_DIR: /data
      DHT_SALT: "${DHT_SALT:-daily}"
      POLL_INTERVAL: "${POLL_INTERVAL:-600}"
      SEED_PEERS: "${SEED_PEERS:-bandwidth-martyr.openrai.org:6881}"
      LOG_LEVEL: "${LOG_LEVEL:-INFO}"
    volumes:
      - ./nano-data:/data
    ports:
      - "${MIRROR_HOST_PORT:-6881}:6881/tcp"
      - "${MIRROR_HOST_PORT:-6881}:6881/udp"
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "python3", "-c", "import libtorrent; libtorrent.session({'enable_dht': False})"]
      interval: 60s
      timeout: 10s
      retries: 3
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"

```

Before starting this Compose service, create its bind-mounted data directory so
the non-root container (UID 1000) can write to it:

```bash
mkdir -p ./nano-data
chmod 0777 ./nano-data
docker compose up -d
```

### Override POLL_INTERVAL via CLI

```bash
docker compose run -e POLL_INTERVAL=60 nano-mirror
```

### Follow a Different Producer

Only set `PRODUCER_SIGNING_PUBKEY` if you want to follow a non-default snapshot stream:

```bash
docker run --rm \
  -e PRODUCER_SIGNING_PUBKEY=<other_producer_pubkey> \
  -v ./nano-data:/data \
  ghcr.io/openrai/nano-snapshot-swarm/nano-p2p-mirror:latest \
  --once
```

---

## Producer: Environment Variables

| Variable | Default | Required | Description |
|---|---|---|---|
| `OUTPUT_DIR` | `.` for `producer.cli`; `~/nano-snapshots` for the pipeline and seeder | No | Output directory for the archive, `.torrent`, and metadata files |
| `DHT_PRIVATE_KEY` | — | **Yes** for the pipeline and status push; unused by the seeder | Ed25519 private key (hex, 64 chars) |
| `DHT_SALT` | `daily` | No | DHT salt namespace |
| `SNAPSHOT_RETENTION_COUNT` | `0` | No | Non-negative count of prior archive-plus-torrent pairs to retain and seed; `0` retains only the current snapshot |
| `SNAPSHOT_DISK_SAFETY_BYTES` | `5368709120` | No | Free-space reserve required in addition to the remaining upstream download before the pipeline starts aria2c |
| `SNAPSHOT_UNKNOWN_SIZE_RESERVE_BYTES` | `75161927680` | No | Conservative incoming-size reservation when upstream does not provide `Content-Length` |
| `SNAPSHOT_SOURCE` | `upstream` | No | `upstream` downloads the archive named by `UPSTREAM_SNAPSHOT_INDEX_URL`; `nano-node` builds it from the ledger copy that `nano-ledger-copy.service` leaves in `NANO_LEDGER_HANDOFF_DIR` |
| `NANO_LEDGER_HANDOFF_DIR` | — | With `SNAPSHOT_SOURCE=nano-node` | Directory where the node's user leaves the ledger copy and the pipeline claims it; shares a filesystem with the node's data directory and `OUTPUT_DIR` |
| `NANO_NODE_BIN` | `nano_node` | No | Node binary used to clean and validate the copy |
| `NANO_SNAPSHOT_THREADS` | CPU count | No | Threads for compression |
| `USE_PLACEHOLDER_SNAPSHOT` | `false` | No | Strict boolean; unset/empty uses `false`, `true` replaces the upstream download with a fresh timestamped 128 MiB test payload while retaining the normal publication path |
| `STATUS_API_URL` | _(empty)_ | No | URL used by the producer to push snapshot metadata (use `https://nano-snapshot-hub.fly.dev` unless Cloudflare permits `/api/push`; public dashboard: `https://nano-snapshots.openrai.org`) |
| `STATIC_SITE_DIR` | _(empty)_ | No | Directory the producer writes the status page into as static files after each publication and on the hourly status timer |
| `STATIC_SITE_PUBLISH_COMMAND` | _(empty)_ | No | Shell command run inside `STATIC_SITE_DIR` after each export, for example an upload to a static host |
| `ARCHIVE_UPLOAD_COMMAND` | _(empty)_ | No | Shell command run with the new archive's path and file name as arguments, to upload it to an HTTPS host. A failed upload fails the run, and the previous snapshot stays published |
| `ARCHIVE_URL_BASE` | _(empty)_ | With `ARCHIVE_UPLOAD_COMMAND` | Address the uploaded archives are served under. `ARCHIVE_URL_BASE/<file name>` is listed in the torrent as a web seed and recorded as `download_url` in `snapshot-meta.json` |
| `PUBLISHER_STATE_FILE` | `publisher_state.json` in the checkout | No | Where the seeder records the verified DHT publication and the pipeline and status push read it. Set it when the checkout is read-only or the seeder runs as another user |
| `SEEDER_STATE_DIR` | `OUTPUT_DIR` | No | Where the seeder writes `seeder-stats.json`, its DHT routing state and resume data. Set it to give the seeder's user read-only access to `OUTPUT_DIR` |
| `PRODUCER_SYSTEMD_SCOPE` | `user` | No | `user` or `system`: which systemd manager holds `nano-seed.service` and `nano-status-push.service` when the pipeline and the watchdog reload or start them |
| `METRICS_ENABLED` | `true` | No | Strict boolean; unset/empty uses the default, `false` disables the local Prometheus endpoint |
| `METRICS_PORT` | `9108` | No | Local Prometheus endpoint port |
| `METRICS_BIND` | `127.0.0.1` | No | Local Prometheus bind address; do not expose without authentication |
| `PRODUCER_RECOVERY_MIN_FREE_BYTES` | `5368709120` | No | Minimum free bytes before the seeder recovery watchdog may restart an unhealthy seeder |
| `PRODUCER_RECOVERY_UNHEALTHY_SECONDS` | `900` | No | Continuous unhealthy duration before the watchdog restarts an active seeder |
| `PRODUCER_RECOVERY_STALE_STATS_SECONDS` | `600` | No | Maximum age of `seeder-stats.json`; fresh `checking_files` remains healthy |
| `PRODUCER_RECOVERY_RESTART_COOLDOWN_SECONDS` | `3600` | No | Minimum interval between automatic seeder recovery restarts |

---

## Producer: CLI Flags

```bash
python -m producer.cli publish [flags]
python -m producer.cli validation-fixture create [flags]
python -m producer.cli validation-fixture publish [flags]
```

#### `publish`

| Flag | Description |
|---|---|
| `--snapshot-file` | Path to the canonical archive (defaults to the one in `OUTPUT_DIR`): `nano-ledger-snapshot.7z`, or `nano-ledger-snapshot.ldb.zst` with `SNAPSHOT_SOURCE=nano-node` |
| `--output-dir` | Output directory for auto-detecting the snapshot file |
| `--private-key` | Ed25519 private key hex (overrides `DHT_PRIVATE_KEY`) |
| `--piece-size` | Torrent piece size in bytes (default: 32 MiB) |
| `--original-filename` | Original snapshot filename stored in torrent metadata |
| `--state-file` | Path to publisher state file (default: `publisher_state.json`) |
| `--dry-run` | Create torrent metadata but don't publish to DHT |
| `--web-seed` | HTTPS address of the same archive, listed in the `.torrent` for clients to use beside the swarm |
| `--no-announce` | Create the torrent and the signed DHT record; leave announcing to the seeder |
| `--sequence` | Sign this DHT sequence instead of the one after the existing record (recovery) |
| `--salt` | DHT salt (overrides `DHT_SALT`) |

#### `push-status`

Push snapshot metadata and `.torrent` file to the status API after publishing.

| Flag | Description |
|---|---|
| `--status-api-url` | Status API base URL (overrides `STATUS_API_URL`) |
| `--private-key` | Ed25519 private key hex (overrides `DHT_PRIVATE_KEY`) |
| `--state-file` | Path to publisher state file (default: `publisher_state.json`) |
| `--meta-file` | Path to snapshot metadata file (default: `snapshot-meta.json`) |
| `--torrent-file` | Path to `.torrent` file |
| `--snapshot-file` | Path to the snapshot archive |
| `--torrent-name` | Torrent name/filename (default: the canonical archive name for `SNAPSHOT_SOURCE`) |
| `--piece-size` | Torrent piece size in bytes (default: 32 MiB) |

#### `validation-fixture create`

| Flag | Description |
|---|---|
| `--output-dir` | Output directory for validation fixture files |
| `--archive-name` | Validation archive filename |
| `--size` | Uncompressed random source size (e.g. `1g`) |
| `--force` | Overwrite existing files |
| `--keep-source` | Keep the uncompressed source file after archive creation |

#### `validation-fixture publish`

| Flag | Description |
|---|---|
| `--output-dir` | Directory containing the validation archive |
| `--archive-name` | Validation archive filename |
| `--private-key` | Ed25519 private key hex (overrides `DHT_PRIVATE_KEY`) |
| `--piece-size` | Torrent piece size in bytes (default: 32 MiB) |
| `--state-file` | Path to validation publisher state file |
| `--dry-run` | Create torrent metadata but don't publish to DHT |
| `--salt` | Validation DHT salt (default: `validation`) |

---

## mirror_state.json

Persisted in `DATA_DIR` by both swarm and leech mode.

```json
{
  "last_seq": 42,
  "last_info_hash": "abcd1234...",
  "current_torrent_name": "nano-ledger-snapshot.7z",
  "phase": "seeding",
  "last_error": ""
}
```

Mirrors use `last_seq` and `last_info_hash` to determine if a newly discovered item is newer than what they already have.

### Validation Fixture Workflow

Create a 1 GiB synthetic validation artifact:

```bash
python -m producer.cli validation-fixture create --output-dir ./validation --size 1g
```

Publish it under a separate DHT namespace:

```bash
python -m producer.cli validation-fixture publish \
  --output-dir ./validation \
  --private-key "$DHT_PRIVATE_KEY" \
  --salt validation
```

---

## publisher_state.json

Persisted by the producer in the output directory.

```json
{
  "last_seq": 42,
  "last_dht_seq": 1360,
  "last_info_hash": "abcd1234...",
  "last_dht_info_hash": "abcd1234..."
}
```

`last_dht_seq` is the verified DHT mutable-item sequence. It is the one public
sequence: the Status API/dashboard and mirrors both use it. `last_seq` is
producer-local bookkeeping for distinct torrent revisions; it is not exposed to
operators. Do not edit this file manually.

---

## DHT Internals

| Setting | Value | Description |
|---|---|---|
| Bootstrap nodes | `router.bittorrent.com:6881`, `router.utorrent.com:6881`, `dht.transmissionbt.com:6881` | Public DHT bootstrap nodes |
| Direct-publisher bootstrap wait | 120s | Maximum wait for libtorrent's bootstrap alert |
| Direct-publisher put/read-back waits | 120s each | Maximum waits for one DHT put alert and signed read-back |
| Direct-publisher retries | 3 attempts | Retried only when no put completion alert arrives; retry delay is 5s |
| Mirror startup delay | 30s | Delay before the first DHT discovery in either mode |
| Default DHT port | 6881 | TCP and UDP |

See [Torrent and Magnet Format](torrent-format.md) for the canonical torrent,
magnet, DHT pointer, and public download-route contract.
