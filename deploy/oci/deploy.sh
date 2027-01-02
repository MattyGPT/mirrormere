#!/usr/bin/env bash
# ==============================================================================
# Deploy Mirrormere Hybrid OCI Edge Stack (mirrormere.app) to OCI ARM64 VPS
# Usage:
#   ./deploy/oci/deploy.sh              # sync code + build + start with tunnel
#   ./deploy/oci/deploy.sh --no-tunnel  # sync code + build loopback-only (127.0.0.1:8096)
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

SSH_KEY="${MIRRORMERE_OCI_SSH_KEY:-$HOME/.ssh/id_ed25519}"
REMOTE_HOST="${MIRRORMERE_OCI_HOST:?Set MIRRORMERE_OCI_HOST=ubuntu@<oci-ip>}"
REMOTE_DIR="${MIRRORMERE_OCI_DIR:-/opt/mirrormere-edge}"
PROFILE_FLAG="--profile tunnel"

if [[ "${1:-}" == "--no-tunnel" ]]; then
  PROFILE_FLAG=""
fi

SSH_OPTS=(-i "${SSH_KEY}" -o StrictHostKeyChecking=accept-new)

echo "==> Preparing remote directory ${REMOTE_HOST}:${REMOTE_DIR}..."
ssh "${SSH_OPTS[@]}" "${REMOTE_HOST}" "sudo mkdir -p '${REMOTE_DIR}/src' '${REMOTE_DIR}/data' '${REMOTE_DIR}/cache' '${REMOTE_DIR}/shares' && sudo chown ubuntu:ubuntu '${REMOTE_DIR}' && sudo chown -R ubuntu:ubuntu '${REMOTE_DIR}/src' && sudo chown -R ubuntu:10004 '${REMOTE_DIR}/data' '${REMOTE_DIR}/cache' '${REMOTE_DIR}/shares' && sudo chmod 2755 '${REMOTE_DIR}/data' '${REMOTE_DIR}/cache' '${REMOTE_DIR}/shares'"

echo "==> Syncing backend, built frontend/dist, migrations, and OCI deploy config..."
rsync -az --delete -e "ssh ${SSH_OPTS[*]}" \
  --include '/backend/' \
  --include '/backend/mirrormere/***' \
  --include '/frontend/' \
  --include '/frontend/dist/***' \
  --include '/db/' \
  --include '/db/***' \
  --include '/docs/' \
  --include '/docs/screenshots/' \
  --include '/docs/screenshots/***' \
  --include '/share/' \
  --include '/share/mirrormere.svg' \
  --include '/deploy/' \
  --include '/deploy/oci/' \
  --include '/deploy/oci/Dockerfile.standby' \
  --include '/deploy/oci/compose.yml' \
  --include '/deploy/oci/nginx.conf.template' \
  --include '/deploy/oci/.env.example' \
  --exclude '*' \
  --exclude '__pycache__/' \
  --exclude '*.pyc' \
  "${PROJECT_ROOT}/" "${REMOTE_HOST}:${REMOTE_DIR}/src/"

echo "==> Building & starting Mirrormere OCI Edge stack..."
ssh "${SSH_OPTS[@]}" "${REMOTE_HOST}" bash -s <<EOF
set -euo pipefail
cd "${REMOTE_DIR}/src"
if [[ ! -f "${REMOTE_DIR}/.env" ]]; then
  echo "NOTE: ${REMOTE_DIR}/.env not found yet — copying .env.example (fill MIRRORMERE_TUNNEL_TOKEN!)."
  cp deploy/oci/.env.example "${REMOTE_DIR}/.env"
  chmod 600 "${REMOTE_DIR}/.env"
fi
docker compose -f deploy/oci/compose.yml --env-file "${REMOTE_DIR}/.env" ${PROFILE_FLAG} up -d --build
docker compose -f deploy/oci/compose.yml --env-file "${REMOTE_DIR}/.env" restart mirrormere-edge
docker compose -f deploy/oci/compose.yml --env-file "${REMOTE_DIR}/.env" ps
EOF

echo "==> Done! Verify http://127.0.0.1:8096/edge-healthz on OCI or https://mirrormere.app/api/healthz."
