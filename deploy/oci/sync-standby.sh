#!/usr/bin/env bash
# ==============================================================================
# Safe incremental sync of Mirrormere catalog.db + WebP proxies to OCI Standby.
# NEVER syncs original photo folders ($HOME/photos).
# Safe to run while Mirrormere is live (uses SQLite online `.backup` snapshot
# in a private 0700 mktemp dir and atomic stop/swap on OCI without live chown).
# ==============================================================================
set -euo pipefail

SSH_KEY="${MIRRORMERE_OCI_SSH_KEY:-$HOME/.ssh/id_ed25519}"
REMOTE_HOST="${MIRRORMERE_OCI_HOST:?Set MIRRORMERE_OCI_HOST=ubuntu@<oci-ip>}"
REMOTE_DIR="${MIRRORMERE_OCI_DIR:-/opt/mirrormere-edge}"
DATA_DIR="${MIRRORMERE_DATA_DIR:-$HOME/.local/share/mirrormere}"
CACHE_DIR="${MIRRORMERE_CACHE_DIR:-$HOME/.cache/mirrormere}"

# Strictly validate remote host & directory against SSH/rsync option injection
if [[ ! "${REMOTE_HOST}" =~ ^[A-Za-z0-9._-]+(@[A-Za-z0-9._:-]+)?$ ]] \
   || [[ "${REMOTE_HOST}" == -* ]] \
   || [[ "${REMOTE_HOST}" == *@- ]]; then
  echo "ERROR: Invalid MIRRORMERE_OCI_HOST value: ${REMOTE_HOST}" >&2
  exit 1
fi
if [[ "${REMOTE_HOST}" == *@* ]]; then
  host_part="${REMOTE_HOST#*@}"
  if [[ -z "${host_part}" || "${host_part}" == -* ]]; then
    echo "ERROR: Invalid hostname in MIRRORMERE_OCI_HOST: ${REMOTE_HOST}" >&2
    exit 1
  fi
fi
if [[ ! "${REMOTE_DIR}" =~ ^/[A-Za-z0-9._/-]+$ ]] \
   || [[ "${REMOTE_DIR}" == "/" ]] \
   || [[ "${REMOTE_DIR}" == *".."* ]]; then
  echo "ERROR: Invalid MIRRORMERE_OCI_DIR path: ${REMOTE_DIR}" >&2
  exit 1
fi
REMOTE_DIR="${REMOTE_DIR%/}"

if [[ "${SSH_KEY}" == -* ]]; then
  echo "ERROR: Invalid MIRRORMERE_OCI_SSH_KEY path: ${SSH_KEY}" >&2
  exit 1
fi

SNAP_DIR="$(mktemp -d)"
chmod 700 "${SNAP_DIR}"
trap 'rm -rf "${SNAP_DIR}"' EXIT
SNAP_PATH="${SNAP_DIR}/catalog.db"

SSH_OPTS=(-i "${SSH_KEY}" -o StrictHostKeyChecking=accept-new -o BatchMode=yes)

echo "==> [1/4] Creating private online SQLite snapshot of catalog.db..."
sqlite3 "${DATA_DIR}/catalog.db" ".timeout 15000" ".backup '${SNAP_PATH}'"
# Convert standalone snapshot to DELETE journal mode (compatible with /data:ro mount on OCI)
# and verify snapshot integrity before uploading.
sqlite3 "${SNAP_PATH}" "PRAGMA journal_mode=DELETE;" >/dev/null
INTEGRITY="$(sqlite3 "${SNAP_PATH}" "PRAGMA integrity_check;")"
if [[ "${INTEGRITY}" != "ok" ]]; then
  echo "ERROR: Snapshot integrity_check failed: ${INTEGRITY}" >&2
  exit 1
fi
chmod 644 "${SNAP_PATH}"

echo "==> [2/4] Staging catalog.db.new, GeoNames reference, and edited variants (no live chown or --inplace)..."
ssh "${SSH_OPTS[@]}" -- "${REMOTE_HOST}" \
  "mkdir -p '${REMOTE_DIR}/data' '${REMOTE_DIR}/cache' '${REMOTE_DIR}/shares'"

rsync -az --fuzzy --chmod=Fu=rw,Fg=r,Fo=r -e "ssh ${SSH_OPTS[*]}" -- \
  "${SNAP_PATH}" "${REMOTE_HOST}:${REMOTE_DIR}/data/catalog.db.new"

for subdir in reference variants; do
  if [[ -d "${DATA_DIR}/${subdir}" ]]; then
    rsync -az --delete --chmod=Du=rwx,Dg=rx,Do=rx,Fu=rw,Fg=r,Fo=r -e "ssh ${SSH_OPTS[*]}" -- \
      "${DATA_DIR}/${subdir}/" "${REMOTE_HOST}:${REMOTE_DIR}/data/${subdir}/"
  fi
done

echo "==> [3/4] Incrementally syncing WebP proxies (--delete), faces, crops, video sprites/keyframes, masks, and share bundles..."
for csub in proxies video_proxies faces face_crops video_sprites video_keyframes masks map_tiles; do
  if [[ -d "${CACHE_DIR}/${csub}" ]]; then
    rsync -az --delete --chmod=Du=rwx,Dg=rx,Do=rx,Fu=rw,Fg=r,Fo=r -e "ssh ${SSH_OPTS[*]}" -- \
      "${CACHE_DIR}/${csub}/" "${REMOTE_HOST}:${REMOTE_DIR}/cache/${csub}/"
  fi
done

if [[ -d "${DATA_DIR}/shares" ]]; then
  rsync -az --delete \
    --exclude='.auth.json' \
    --exclude='.pending_revocations.json' \
    --exclude='.slugs.lock' \
    --exclude='.pending_revocations.lock' \
    --chmod=Du=rwx,Dg=rx,Do=rx,Fu=rw,Fg=r,Fo=r \
    -e "ssh ${SSH_OPTS[*]}" -- \
    "${DATA_DIR}/shares/" "${REMOTE_HOST}:${REMOTE_DIR}/shares/"

  # Sync restricted per-bundle .auth.json files separately with 0640 (never world-readable)
  rsync -az --delete \
    --include='*/' \
    --include='.auth.json' \
    --exclude='*' \
    --chmod=Fu=rw,Fg=r,Fo= \
    -e "ssh ${SSH_OPTS[*]}" -- \
    "${DATA_DIR}/shares/" "${REMOTE_HOST}:${REMOTE_DIR}/shares/"
fi

echo "==> [4/4] Atomically swapping catalog.db and removing stale -wal/-shm..."
ssh "${SSH_OPTS[@]}" -- "${REMOTE_HOST}" \
  "set -euo pipefail; docker stop mirrormere-standby >/dev/null 2>&1 || true; mv -f '${REMOTE_DIR}/data/catalog.db.new' '${REMOTE_DIR}/data/catalog.db' && rm -f '${REMOTE_DIR}/data/catalog.db-wal' '${REMOTE_DIR}/data/catalog.db-shm'; docker start mirrormere-standby >/dev/null 2>&1 || true"

echo "==> Standby replica sync complete!"
