#!/usr/bin/env bash
set -euo pipefail

# Install Mirrormere desktop launcher, icon, and systemd --user services for Omarchy / Linux desktops.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

INSTALL_SYSTEMD=1
ENABLE_SYSTEMD=0

for arg in "$@"; do
    case "${arg}" in
        --systemd)
            INSTALL_SYSTEMD=1
            ENABLE_SYSTEMD=1
            ;;
        --no-systemd)
            INSTALL_SYSTEMD=0
            ENABLE_SYSTEMD=0
            ;;
        -h|--help)
            echo "Usage: $(basename "$0") [--systemd | --no-systemd]"
            echo "  (default)     Install desktop launcher, icon, and systemd --user unit files"
            echo "  --systemd     Also enable and start mirrormere-api & mirrormere-worker via systemd --user"
            echo "  --no-systemd  Install only the desktop launcher and icon"
            exit 0
            ;;
        *)
            echo "Unknown option: ${arg}" >&2
            exit 2
            ;;
    esac
done

XDG_DATA_HOME="${XDG_DATA_HOME:-${HOME}/.local/share}"
XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-${HOME}/.config}"
APPS_DIR="${XDG_DATA_HOME}/applications"
ICONS_DIR="${XDG_DATA_HOME}/icons/hicolor/scalable/apps"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME}/systemd/user"

EXEC_BIN="${MIRRORMERE_BIN:-${REPO_ROOT}/.venv/bin/mirrormere}"
if [[ ! -x "${EXEC_BIN}" ]]; then
    if command -v mirrormere >/dev/null 2>&1; then
        EXEC_BIN="$(command -v mirrormere)"
    fi
fi

EXEC_BIN_ESCAPED="${EXEC_BIN//&/\\&}"

mkdir -p "${APPS_DIR}" "${ICONS_DIR}"

install -m 0644 "${REPO_ROOT}/share/mirrormere.svg" "${ICONS_DIR}/mirrormere.svg"

sed \
    -e "s|@EXEC@|${EXEC_BIN_ESCAPED} open|g" \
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

if [[ "${INSTALL_SYSTEMD}" -eq 1 ]]; then
    mkdir -p "${SYSTEMD_USER_DIR}"
    for unit in mirrormere-api.service mirrormere-worker.service; do
        sed \
            -e "s|%h/.local/bin/mirrormere|${EXEC_BIN_ESCAPED}|g" \
            "${REPO_ROOT}/share/systemd/${unit}" > "${SYSTEMD_USER_DIR}/${unit}"
        chmod 0644 "${SYSTEMD_USER_DIR}/${unit}"
    done

    echo "Installed systemd user services:"
    echo "  API unit:      ${SYSTEMD_USER_DIR}/mirrormere-api.service"
    echo "  Worker unit:   ${SYSTEMD_USER_DIR}/mirrormere-worker.service"

    if command -v systemctl >/dev/null 2>&1; then
        systemctl --user daemon-reload || true
        if [[ "${ENABLE_SYSTEMD}" -eq 1 ]]; then
            systemctl --user enable --now mirrormere-api.service mirrormere-worker.service
            echo "Enabled and started mirrormere-api.service & mirrormere-worker.service."
        else
            echo "Run to enable always-on background services:"
            echo "  systemctl --user enable --now mirrormere-api.service mirrormere-worker.service"
        fi
    fi
fi
