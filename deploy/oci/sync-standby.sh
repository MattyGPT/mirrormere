#!/usr/bin/env bash
# ==============================================================================
# Safe incremental sync of Mirrormere catalog.db + WebP proxies to OCI Standby.
# NEVER syncs original photo folders ($HOME/photos).
# Safe to run while Mirrormere is live (uses SQLite online `.backup` snapshot).
# ==============================================================================
set -euo pipefail

SSH_KEY="${MIRRORMERE_OCI_SSH_KEY:-$HOME/.ssh/id_ed25519}"
REMOTE_HOST="${MIRRORMERE_OCI_HOST:?Set MIRRORMERE_OCI_HOST=ubuntu@<oci-ip>}"
REMOTE_DIR="${MIRRORMERE_OCI_DIR:-/opt/mirrormere-edge}"
DATA_DIR="${MIRRORMERE_DATA_DIR:-$HOME/.local/share/mirrormere}"
CACHE_DIR="${MIRRORMERE_CACHE_DIR:-$HOME/.cache/mirrormere}"
SNAP_PATH="/tmp/mirrormere-standby-catalog.db"

SSH_OPTS=(-i "${SSH_KEY}" -o StrictHostKeyChecking=accept-new -o BatchMode=yes)

echo "==> [1/3] Creating safe online SQLite snapshot of catalog.db..."
rm -f "${SNAP_PATH}"
sqlite3 "${DATA_DIR}/catalog.db" ".timeout 15000" ".backup '${SNAP_PATH}'"
trap 'rm -f "${SNAP_PATH}"' EXIT

echo "==> [2/3] Syncing catalog snapshot, GeoNames reference, and edited variants..."
ssh "${SSH_OPTS[@]}" "${REMOTE_HOST}" "sudo chown -R ubuntu:ubuntu '${REMOTE_DIR}/data' '${REMOTE_DIR}/cache'"

rsync -az --inplace -e "ssh ${SSH_OPTS[*]}" \
  "${SNAP_PATH}" "${REMOTE_HOST}:${REMOTE_DIR}/data/catalog.db"

for subdir in reference variants; do
  if [[ -d "${DATA_DIR}/${subdir}" ]]; then
    rsync -az --delete -e "ssh ${SSH_OPTS[*]}" \
      "${DATA_DIR}/${subdir}/" "${REMOTE_HOST}:${REMOTE_DIR}/data/${subdir}/"
  fi
done

echo "==> [3/3] Incrementally syncing pre-rendered WebP proxies, faces, video sprites, and share bundles (zero originals!)..."
for csub in proxies faces video_sprites map_tiles; do
  if [[ -d "${CACHE_DIR}/${csub}" ]]; then
    rsync -az -e "ssh ${SSH_OPTS[*]}" \
      "${CACHE_DIR}/${csub}/" "${REMOTE_HOST}:${REMOTE_DIR}/cache/${csub}/"
  fi
done

if [[ -d "${DATA_DIR}/shares" ]]; then
  ssh "${SSH_OPTS[@]}" "${REMOTE_HOST}" "mkdir -p '${REMOTE_DIR}/shares'"
  rsync -az --delete --chmod=Du=rwx,Dg=rx,Do=rx,Fu=rw,Fg=r,Fo=r -e "ssh ${SSH_OPTS[*]}" \
    "${DATA_DIR}/shares/" "${REMOTE_HOST}:${REMOTE_DIR}/shares/"
fi

ssh "${SSH_OPTS[@]}" "${REMOTE_HOST}" "sudo chown -R 10004:10004 '${REMOTE_DIR}/data' '${REMOTE_DIR}/cache' && docker restart mirrormere-standby >/dev/null 2>&1 || true"
echo "==> Standby replica sync complete!"
