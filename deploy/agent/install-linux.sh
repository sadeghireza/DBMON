#!/usr/bin/env bash
# Install the DBMON agent on a Linux host inside the client network.
# The enrolment token is the only input. Everything else is a constant here.
set -euo pipefail

TOKEN="${1:-}"
SERVER_URL="${DBMON_AGENT_SERVER_URL:-https://dbmon.example.com}"
PIN="${DBMON_AGENT_PIN_SHA256:-}"
ACCOUNT="dbmon-agent"
HOME_DIR="/var/lib/dbmon-agent"
CONF_DIR="/etc/dbmon-agent"
TOKEN_FILE="${HOME_DIR}/agent.token"
UNIT="/etc/systemd/system/dbmon-agent.service"
PYTHON="${DBMON_PYTHON:-/opt/dbmon/venv/bin/python}"

if [[ -z "${TOKEN}" ]]; then
  echo "Usage: $0 <enrolment-token>" >&2
  echo "Create the token in the DBMON panel: Database support > Agents." >&2
  exit 2
fi
if [[ "${TOKEN}" != dbmon_pair_* ]]; then
  echo "Error: the token does not look like a DBMON enrolment token." >&2
  exit 2
fi
if [[ ! -x "${PYTHON}" ]]; then
  echo "Error: ${PYTHON} was not found. Install DBMON first." >&2
  exit 2
fi
if [[ "$(id -u)" -ne 0 ]]; then
  echo "Error: run this script as root." >&2
  exit 2
fi

if ! id "${ACCOUNT}" >/dev/null 2>&1; then
  useradd --system --create-home --home-dir "${HOME_DIR}" --shell /usr/sbin/nologin "${ACCOUNT}"
fi
install -d -m 0700 -o "${ACCOUNT}" -g "${ACCOUNT}" "${HOME_DIR}"
install -d -m 0750 -o root -g "${ACCOUNT}" "${CONF_DIR}"

umask 077
printf '%s\n' "${TOKEN}" > "${TOKEN_FILE}"
chown "${ACCOUNT}:${ACCOUNT}" "${TOKEN_FILE}"
chmod 0600 "${TOKEN_FILE}"

cat > "${CONF_DIR}/agent.env" <<EOF
DBMON_AGENT_SERVER_URL=${SERVER_URL}
DBMON_AGENT_TOKEN_FILE=${TOKEN_FILE}
DBMON_AGENT_PIN_SHA256=${PIN}
DBMON_AGENT_INTERVAL_SECONDS=60
DBMON_WORKDIR=${HOME_DIR}/work
DBMON_LOG_DIR=${HOME_DIR}/logs
EOF
chown root:"${ACCOUNT}" "${CONF_DIR}/agent.env"
chmod 0640 "${CONF_DIR}/agent.env"

cat > "${UNIT}" <<EOF
[Unit]
Description=DBMON backup agent (outbound HTTPS only)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${ACCOUNT}
Group=${ACCOUNT}
EnvironmentFile=${CONF_DIR}/agent.env
ExecStart=${PYTHON} -m app.cli agent run
Restart=always
RestartSec=30
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=${HOME_DIR}

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now dbmon-agent.service

echo "DBMON agent installed. It polls ${SERVER_URL} over outbound HTTPS only."
echo "The long-lived secret is in ${TOKEN_FILE} (mode 0600, owner ${ACCOUNT})."
echo "Check it with: systemctl status dbmon-agent.service"
