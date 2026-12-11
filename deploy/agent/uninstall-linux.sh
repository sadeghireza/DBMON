#!/usr/bin/env bash
# Remove the DBMON agent: the unit, the secret, the config and the folder.
set -euo pipefail

UNIT="/etc/systemd/system/dbmon-agent.service"
CONF_DIR="/etc/dbmon-agent"
HOME_DIR="/var/lib/dbmon-agent"
ACCOUNT="dbmon-agent"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Error: run this script as root." >&2
  exit 2
fi

systemctl disable --now dbmon-agent.service 2>/dev/null || true
rm -f "${UNIT}"
systemctl daemon-reload
rm -rf "${CONF_DIR}" "${HOME_DIR}"
if id "${ACCOUNT}" >/dev/null 2>&1; then
  userdel "${ACCOUNT}" 2>/dev/null || true
fi

echo "DBMON agent removed. Revoke it in the panel too, so its old secret is refused."
