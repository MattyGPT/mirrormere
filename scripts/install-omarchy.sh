#!/usr/bin/env bash
set -euo pipefail

# Install Mirrormere desktop launcher & icon for Omarchy / XDG-compliant Linux desktops.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

XDG_DATA_HOME="${XDG_DATA_HOME:-${HOME}/.local/share}"
APPS_DIR="${XDG_DATA_HOME}/applications"
ICONS_DIR="${XDG_DATA_HOME}/icons/hicolor/scalable/apps"

EXEC_BIN="${MIRRORMERE_BIN:-${REPO_ROOT}/.venv/bin/mirrormere}"
if [[ ! -x "${EXEC_BIN}" ]]; then
    if command -v mirrormere >/dev/null 2>&1; then
        EXEC_BIN="$(command -v mirrormere)"
    fi
fi

mkdir -p "${APPS_DIR}" "${ICONS_DIR}"

install -m 0644 "${REPO_ROOT}/share/mirrormere.svg" "${ICONS_DIR}/mirrormere.svg"

sed \
    -e "s|@EXEC@|${EXEC_BIN} open|g" \
    -e "s|@ICON@|${ICONS_DIR}/mirrormere.svg|g" \
    "${REPO_ROOT}/share/mirrormere.desktop.in" > "${APPS_DIR}/mirrormere.desktop"
chmod 0644 "${APPS_DIR}/mirrormere.desktop"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${APPS_DIR}" >/dev/null 2>&1 || true
fi

echo "Installed Mirrormere launcher:"
echo "  Desktop entry: ${APPS_DIR}/mirrormere.desktop"
echo "  Icon:          ${ICONS_DIR}/mirrormere.svg"
echo "  Exec:          ${EXEC_BIN} open"
