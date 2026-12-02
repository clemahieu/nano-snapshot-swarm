# Producer Guide

Notes for running the authority side: generating keys, publishing snapshots, and scheduling.

---

## Prerequisites

- `aria2c` — resumable upstream archive download
- `jq` — authoritative aria2 JSON-RPC progress monitoring
- `7z` — archive inspection for the status push and optional validation fixtures
- `zstd` — compresses the archive when it is built from a local node (`SNAPSHOT_SOURCE=nano-node`)
- Python 3.12+
- `uv` — [Astral uv](https://github.com/astral-sh/uv) package manager

The snapshot pipeline listens for aria2 JSON-RPC status on loopback port `6800`
while an upstream archive is downloading. Set `ARIA2_RPC_PORT` in `~/.env` only
if another local process already uses that port; the listener is never exposed
outside the producer host.

```bash
# Install uv (macOS/Linux)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Create and activate a virtual environment
uv venv .venv --python 3.12
source .venv/bin/activate

# Install the project dependencies
uv sync --extra dev
```

---

## Generating an Ed25519 Key Pair

The producer needs an Ed25519 key pair. The **private key** (hex) is used to sign DHT mutable items. The **public key** (hex) is what mirrors use as `PRODUCER_SIGNING_PUBKEY`.

Important: the DHT signer uses standard Ed25519 derivation. A Nano account uses
Nano's Ed25519-Blake2b derivation. Reusing one 32-byte secret does not make the
two public keys numerically equal.

### Option A: Reuse a 32-byte secret you already control

If you already have a 32-byte secret, you can reuse it as `DHT_PRIVATE_KEY`. The helper below derives the corresponding DHT public key that mirrors must follow:

```bash
cd /opt/nano-snapshot-swarm
uv pip install nano_lib_py
.venv/bin/python3 -c "
import getpass
from nacl.signing import SigningKey

secret = getpass.getpass('Enter 32-byte secret key hex: ').strip()
sk = SigningKey(bytes.fromhex(secret))
print(f'DHT_PRIVATE_KEY: {secret}')
print(f'PRODUCER_SIGNING_PUBKEY: {sk.verify_key.encode().hex()}')
"
```

If that same secret also controls a Nano account, treat that as an operational convenience only. The mirror follows the DHT public key, not your Nano account address.

### Option B: Generate a fresh random key

```bash
cd /opt/nano-snapshot-swarm
.venv/bin/python3 -c "
from nacl.signing import SigningKey
sk = SigningKey.generate()
print(f'Private key (DHT_PRIVATE_KEY): {sk.encode().hex()}')
print(f'Public key  (PRODUCER_SIGNING_PUBKEY):  {sk.verify_key.encode().hex()}')
"
```

The command prints a 64-character private key and a 64-character public key:
```
Private key (DHT_PRIVATE_KEY): <64 hex characters>
Public key  (PRODUCER_SIGNING_PUBKEY): <64 hex characters>
```

**Store the private key securely.** Never commit it, never log it, never share it. The public key is safe to share.

---

## Credentials

The private key lives on the producer server only. Mirror operators need only the public key.

On the server, credentials are stored in `/home/openrai/.env` (mode 600, owned by `openrai`):

```
DHT_PRIVATE_KEY=<your_64_char_hex_private_key>
# The seeder logs PRODUCER_SIGNING_PUBKEY from the signed record at startup. Copy that 64-character value into mirrors or a Status API for this producer; do not set it here.
OUTPUT_DIR=/opt/nano-snapshots
```

This file is read by the systemd service via `EnvironmentFile=-/home/openrai/.env` and by `scripts/daily-snapshot.sh` when run manually.

Only the pipeline and the status push use the key. The seeder announces a
record the pipeline has already signed and never reads `DHT_PRIVATE_KEY`, so
it can run as a separate user whose environment does not contain it.

---

## Running the Snapshot Pipeline

### Automated (systemd timer)

The production pipeline runs automatically via systemd. See [Scheduling with systemd](#scheduling-with-systemd) below.

### Manual ad-hoc run

```bash
cd /opt/nano-snapshot-swarm
source .venv/bin/activate
if [ -z "$DHT_PRIVATE_KEY" ] && [ -f /home/openrai/.env ]; then
    source /home/openrai/.env
fi

./scripts/daily-snapshot.sh
```

### Building the archive from a local node

By default the pipeline re-publishes the archive named by
`UPSTREAM_SNAPSHOT_INDEX_URL`. A producer that runs its own `nano_node` can
build the archive from that node's ledger instead. The node keeps running.

The work is split between two users so that neither network-facing process
can reach the other's files:

| Step | Runs as | Unit |
|---|---|---|
| Copy the live ledger into a handoff directory | the node's user, with no network | `nano-ledger-copy.service` (system unit) |
| Clean, validate, compress and publish the copy | the pipeline's user | `nano-snapshot.service` (user unit) |

`nano_node --snapshot` writes a compacted copy of the live ledger; the copy
unit moves it into the handoff directory. On its next run the pipeline claims
it there, clears the unchecked, peer and online-weight tables, reads its block
counts, and compresses it with zstd to
`Nano_64_<year>_<month>_<day>_<hour>.ldb.zst`. The archive is the ledger file
itself and not a 7z container, so a reader can decompress it while it
downloads. Its name inside the torrent is `nano-ledger-snapshot.ldb.zst`,
where an upstream archive is `nano-ledger-snapshot.7z`. Publication then
proceeds exactly as for a downloaded archive. With no copy waiting, the pipeline exits without
doing anything, so the snapshot cadence is the copy timer's. The exception is
a run that failed after it had built its archive, for example because the
upload did not go through: the next run finds that archive and finishes
publishing it.

Set up the handoff directory with a group shared by the two users and no one
else, beside the node's data directory so that one writable path in the copy
unit covers both:

```bash
sudo groupadd nano-ledger-handoff
sudo usermod -aG nano-ledger-handoff nanocurrency
sudo usermod -aG nano-ledger-handoff openrai
sudo install -d -o nanocurrency -g nano-ledger-handoff -m 2770 /var/nanocurrency/snapshot-handoff
```

Edit the user, repository path and directories in
`systemd/nano-ledger-copy.service`, then install it and its timer as system
units:

```bash
sudo cp systemd/nano-ledger-copy.service systemd/nano-ledger-copy.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now nano-ledger-copy.timer
```

In the pipeline user's `~/.env`:

```
SNAPSHOT_SOURCE=nano-node
NANO_LEDGER_HANDOFF_DIR=/var/nanocurrency/snapshot-handoff
```

The copy needs free space for one more ledger; the archive step needs free
space for the copy's size again plus `SNAPSHOT_DISK_SAFETY_BYTES`. `nano_node`
and `zstd` must be on the pipeline user's `PATH`; set `NANO_NODE_BIN` to use
another binary.

### Placeholder producer test mode

Before launch, the complete producer-to-mirror update path can be tested without
downloading the full upstream archive. Add this temporary setting to
`/home/openrai/.env`:

```
USE_PLACEHOLDER_SNAPSHOT=true
```

Then trigger one normal user service run:

```bash
systemctl --user start nano-snapshot.service
journalctl --user -u nano-snapshot -f
```

The pipeline creates a fresh timestamped `nano-ledger-snapshot-*.7z` payload of
exactly 128 MiB, links it to the canonical `nano-ledger-snapshot.7z` name, and
continues through torrent creation, verified signed DHT publication, seeder reload, and
status push. The payload is intentionally not a valid 7z archive; this mode
tests transfer, mutation, recheck, and seeding behavior.

Remove the setting, or change it to `USE_PLACEHOLDER_SNAPSHOT=false`, immediately
after testing so the hourly timer returns to downloading real snapshots.

For the mirror acceptance test, run one mirror container in swarm mode with a
short `POLL_INTERVAL`. Confirm that it finishes the first placeholder download
and remains seeding. Trigger another producer service run, then verify without
restarting the mirror that its logs show the higher DHT sequence, changed info
hash, replacement, metadata recheck, resumed piece requests, and return to
seeding. Also verify that the mirror process uptime is continuous and that
`mirror_state.json` and `snapshot-meta.json` contain the new hash. A completed
download alone does not prove peer-sourced bytes; inspect peer/source counters
when recording P2P evidence.

### Individual steps (advanced)

```bash
# Create and publish a torrent for an existing .7z snapshot
source /home/openrai/.env
python -m producer.cli publish \
  --private-key "$DHT_PRIVATE_KEY" \
  --snapshot-file /opt/nano-snapshots/nano-ledger-snapshot.7z \
  --output-dir /opt/nano-snapshots
```

The `.torrent` contains BitTorrent metadata. The command also signs the raw-v2
DHT pointer, writes it as `dht-record.<salt>.json`, and announces it through
`DHT_PUT_HELPER`. With `--no-announce` it stops after signing and leaves the
announce to the seeder, which is what the pipeline does. See [Torrent and Magnet Format](torrent-format.md)
for the hybrid hashes, DHT value, and magnet contract.

Expected publish output:
```
Verification using PRODUCER_SIGNING_PUBKEY: <64-char hex>
DHT mutable-item target ID (SHA-1): <short target>...
Publishing snapshot: DHT sequence=N, info_hash=<short hash>..., salt='daily'
Waiting for DHT to bootstrap...
DHT mutable-item announce completed: sequence=N, direct acknowledgements=N
DHT mutable item verified: sequence=N, info_hash=<short hash>...
```

---

## Salt Convention

Use `--salt daily` (default) for the main stream or `--salt weekly` for a separate stream. Mirrors must use the matching `--salt` / `DHT_SALT` to discover your items.

Example for a separate stream:

```bash
python -m producer.cli publish \
  --private-key "$DHT_PRIVATE_KEY" \
  --snapshot-file /opt/nano-snapshots/nano-ledger-snapshot.7z \
  --salt weekly
```

And on a mirror following that separate stream:
```bash
docker run --rm -e PRODUCER_SIGNING_PUBKEY=<pubkey> -e DHT_SALT=weekly ghcr.io/openrai/nano-snapshot-swarm/nano-p2p-mirror:latest --once
```

For the default OpenRAI stream, the published mirror image already has the current producer public key baked in, so mirror and leech users do not need to set `PRODUCER_SIGNING_PUBKEY`.

---

## Scheduling with systemd

Snapshots run automatically via a **user-level** systemd timer on the producer server.

**Unit files:** Symlinked from `systemd/` in this repo to `~/.config/systemd/user/`.

**Schedule:** Hourly, with up to 5 minutes of random jitter and `Persistent=true` (catches up if the server was offline).

**Credentials:** The service reads `/home/openrai/.env` (EnvironmentFile), so keys are never in the unit file itself.

The pipeline checks that the filesystem containing `OUTPUT_DIR` can hold the
remaining incoming archive plus `SNAPSHOT_DISK_SAFETY_BYTES` before it starts a
download. Retained archives are hard-linked within that same filesystem, so
retention does not allocate a second archive-sized copy during rotation.

After pulling a release that changes Python dependencies, run `uv sync --extra dev`
from the repository before restarting a service. `scripts/nano-snapshot-restart.sh`
does this automatically.

**Pipeline steps:** The timer invokes `/opt/nano-snapshot-swarm/scripts/daily-snapshot.sh`, which retrieves the latest upstream `.7z` archive, validates it, writes local publisher metadata, and publishes the `info_hash` to DHT. The upstream URL is not distributed to mirrors or embedded in the torrent. Set `SNAPSHOT_RETENTION_COUNT=N` to retain and seed the last `N` prior canonical archive-plus-torrent pairs; the default `0` keeps only the current snapshot.

```bash
# Check timer status
systemctl --user status nano-snapshot.timer
systemctl --user list-timers nano-snapshot

# View live logs
journalctl --user -u nano-snapshot -f

# Manual trigger (e.g., after server downtime)
systemctl --user start nano-snapshot.service

# The pipeline log is also written to:
# /opt/nano-snapshots/nano-snapshot.log
```

The pipeline unit allows 12 hours to start and finish. Its stop timeout is five
minutes. Do not stop it during an archive download unless you intend to resume
that download later.

### Seeder recovery watchdog

Symlink `systemd/nano-seed-recovery-watchdog.service` and `.timer` into
`~/.config/systemd/user/`, then enable the timer:

```bash
systemctl --user daemon-reload
systemctl --user enable --now nano-seed-recovery-watchdog.timer
```

Every five minutes it checks the seeder's persisted state. Fresh
`checking_files` is normal and never triggers a restart. A sustained unhealthy
or stale state restarts the active seeder only after disk space is above the
configured threshold; once `seeder_ready=true`, it triggers the status push.

---

## Static Status Page

A producer can publish the status page without running the Status API. Set a
directory, and optionally the command that uploads it:

```
STATIC_SITE_DIR=/home/openrai/nano-snapshot-site
STATIC_SITE_PUBLISH_COMMAND='npx wrangler@4 pages deploy . --project-name=my-snapshots'
```

After each publication, and hourly from `nano-status-push.timer`, the producer
writes the page, `/api/status`, `/api/latest.magnet`, the `.torrent` and the
signing public key into that directory at the paths the Status API serves them
from, then runs the command inside it. Any host that serves files from the
site root works. A `_headers` file records each route's content type, which
Cloudflare and Netlify apply; without it a host has no type for extensionless
routes such as `/api/status`. The export needs the `dev` dependency extra
(`uv sync --extra dev`), which carries the Status API's libraries.

`STATUS_API_URL` and `STATIC_SITE_DIR` are independent; set either or both.

The time the page shows is when the seeder last verified its announce in the
DHT, read from `seeder-stats.json`, not when the status was published. The
hourly job therefore moves it forward only while the seeder keeps announcing,
and it publishes nothing while the files on disk belong to a snapshot the
seeder has not verified yet.

### HTTPS copy of the archive

A torrent client is the wrong tool for someone who wants one command in a
provisioning script. To also offer the archive over HTTPS, give the pipeline a
command that uploads it and the address it is then served under:

```bash
ARCHIVE_UPLOAD_COMMAND=/usr/local/lib/nano-swarm/upload-archive.sh
ARCHIVE_URL_BASE=https://download.example.org
```

The command is run for each new archive, before the torrent is created, with
the archive's path and its dated file name as arguments.
It must leave the file at `ARCHIVE_URL_BASE/<file name>`; pruning older
uploads is the command's own business. Once it succeeds, the address is listed
in the `.torrent` as a web seed, so clients fetch from it beside the swarm,
and recorded as `download_url` in `snapshot-meta.json`. If the upload fails the
run fails and nothing is published: the swarm, the status page and the HTTPS
address stay on the previous snapshot until a later run succeeds.

The status page then offers one address that never changes, `/latest`,
which redirects to the current archive:

```bash
# an upstream 7z archive
wget -O snapshot.7z https://<your status page>/latest

# a node-built zstd archive, decompressed as it arrives with nothing else on disk
wget -qO- https://<your status page>/latest | zstd -d > data.ldb
```

The Status API answers it itself. The static export writes it to a
`_redirects` file, which Cloudflare and Netlify apply.

### Operating the page under your own name

The page describes the OpenRai deployment unless told otherwise. These settings
apply to a hosted Status API and to the static export alike:

| Variable | Effect |
|---|---|
| `SITE_URL` | Public address of the page. Used for the social-preview tags and the `aria2c` example, and removes OpenRai's sponsor section. |
| `OPERATOR_NAME`, `OPERATOR_URL` | Who the page says operates the snapshot feed. |

When the producer's signing key is not the one built into the published mirror
image, the Docker, Podman and Compose examples on the page set
`PRODUCER_SIGNING_PUBKEY` to this producer's key, so a copied command follows
this feed.

---

## Status API Deployment

The **Status API** is a lightweight Fly.io service that makes your snapshot stream discoverable without requiring users to run the Mirror client. It receives signed pushes from the Producer and serves JSON metadata, `.torrent` files, and an SSR dashboard.

### Architecture

```
Producer ──HTTPS signed push──► Fly.io: nano-snapshot-hub
                                     ├── GET /api/status   (JSON)
                                     ├── GET /api/torrent  (latest redirect)
                                     ├── GET /api/torrents/{v2}/{name}.torrent
                                     ├── GET /api/latest.magnet
                                     ├── GET /             (SSR dashboard)
                                     └── /data volume      (persistent)
```

### Deploy the Status API

See the full runbook at `status-api/deploy/fly.io/README.md`. Quick start:

```bash
cd status-api

# One-time setup
fly apps create nano-snapshot-hub
fly volumes create status_data --size 1 --region sjc --app nano-snapshot-hub

# Deploy
fly deploy
```

The `fly.toml` and `Dockerfile` live directly in `status-api/` (the service root). The checked-in config already embeds the OpenRAI `PRODUCER_SIGNING_PUBKEY`, so no env vars are needed at runtime.

### Producer Configuration

Add `STATUS_API_URL` to the producer's `~/.env`:

```bash
STATUS_API_URL=https://nano-snapshot-hub.fly.dev
```

The `daily-snapshot.sh` pipeline will then push after every DHT publish. Push failures are non-fatal. The public dashboard is available at `https://nano-snapshots.openrai.org`; use the direct Fly hostname for producer pushes unless Cloudflare explicitly permits `POST /api/push`.

You can also push manually or via systemd:

```bash
# Immediate manual push
./scripts/push-snapshot-status.sh

# Or via the dedicated systemd timer
systemctl --user start nano-status-push.service
systemctl --user enable nano-status-push.timer
```

### Cloudflare Caching (Recommended)

Place Cloudflare in front of the Fly app to cache immutable `.torrent` files at the edge. Keep the dashboard and live status routes bypassed so a reload cannot combine responses from different snapshot sequences. See `status-api/deploy/fly.io/README.md` §5 for exact DNS and cache-rule settings.

Fly.io charges and included allowances can change. Review the current Fly.io
pricing before creating the app or increasing capacity.

---

## Security

- **Never commit `DHT_PRIVATE_KEY`** to git. Use environment variables or a secrets manager.
- The private key controls your snapshot stream. If compromised, rotate to a new key and update your `PRODUCER_SIGNING_PUBKEY` in all mirrors.
- Logs contain your DHT public key and DHT target ID but **never** the private key.

---

## Sequence Number

The pipeline signs the DHT mutable item when it creates a torrent and writes
it to `dht-record.<salt>.json` beside the torrent: public key, salt, sequence, info
hash and signature. Each salt is its own stream with its own file. That file
is also the counter. Each new record takes the
sequence after the one it replaces, starting at 1. The seeder announces the
record unchanged, reads it back, and re-announces it every 30 minutes, since
DHT nodes drop an item that is not refreshed.

This is the sole public sequence: it is shown by the Status API/dashboard and
compared by mirrors. `publisher_state.json` also contains a local revision
counter for producer bookkeeping, but it is not exposed to operators and must
not be manually edited. A publication is not pushed to the dashboard until the
exact DHT value has been verified and the seeder reports the matching torrent
as loaded.

Mirrors ignore a sequence that is not above the last one they accepted, so the
counter must never go back. If the record file is lost, the next run would
start again at 1. The announce helper refuses a record when the DHT already
holds a higher sequence, and the seeder reports that in `dht_last_error`.
Restore the counter by signing once with an explicit sequence above the last
published one (the dashboard and every mirror's `mirror_state.json` show it):

```
python -m producer.cli publish --no-announce --sequence <last + 1> \
  --snapshot-file "$OUTPUT_DIR/nano-ledger-snapshot.7z"
```

Producer read-back requires libtorrent's authoritative mutable-item response.
The first signed response from a DHT lookup may be an older network view, so it
must not be used to confirm a new publication.

The daily pipeline reloads an active `nano-seed.service` to load the canonical
torrent. `ExecReload` sends `SIGHUP` to the running seeder, so it keeps its DHT
session and retained swarms while reloading the canonical torrent. If the
seeder is stopped, the pipeline starts it. An unchanged upstream snapshot does
not interrupt the seeder or force a DHT publication: its 30-minute republish
loop maintains the mutable item and the hourly status-push timer keeps the
dashboard current. The normal pipeline creates the torrent and the signed
record first and leaves the only DHT put to that long-lived seeder. The seeder updates
`publisher_state.json` only after authoritative verification, so the dashboard
cannot be advanced by a separate short-lived publisher race.

`seeder-stats.json` also exposes `dht_direct_acknowledgements`,
`dht_publish_attempt`, `dht_last_error`, and `seeder_ready`. The acknowledgement
count describes direct responses only; `dht_verified` and the matching hash are
the readiness conditions.
