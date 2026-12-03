#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
[[ $EUID == 0 ]] || { printf '%s\n' 'Run with sudo bash.' >&2; exit 1; }
deployer_source=${1:?Pass the path to deploy.py}
runtime_root=${2:-/home/fradmin/formreader-product}
[[ -f $deployer_source && -f $runtime_root/compose.yaml && -f $runtime_root/compose.ftp.yaml && -f $runtime_root/.env ]] || {
  printf '%s\n' 'Installer source or existing product runtime is missing.' >&2
  exit 1
}
command -v docker >/dev/null
docker compose version >/dev/null
missing=()
for package in python3 git ca-certificates; do
  if ! dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -q 'install ok installed'; then missing+=("$package"); fi
done
if (( ${#missing[@]} )); then
  apt-get update
  apt-get install -y "${missing[@]}"
fi
if systemctl cat formreader-update.timer >/dev/null 2>&1; then
  systemctl stop formreader-update.timer
  systemctl stop formreader-update.service
fi
install -d -m 755 /usr/local/lib/formreader-cicd
install -d -m 700 /etc/formreader-cicd /var/lib/formreader-cicd /var/cache/formreader-cicd
install -m 755 "$deployer_source" /usr/local/lib/formreader-cicd/deploy.py
python3 - "$runtime_root" <<'PY'
import json, pathlib, sys
config = {
    'repository': 'sungjinKang-engineer/FormLeader',
    'branch': 'main',
    'deploy_root': str(pathlib.Path(sys.argv[1]).resolve()),
    'project': 'formreader-product',
    'health_url': 'http://127.0.0.1:8088/api/ready',
    'vpn_interface': 'formreader-ocr',
    'vpn_network': '192.168.5.0/24',
}
path = pathlib.Path('/etc/formreader-cicd/config.json')
path.write_text(json.dumps(config, indent=2) + '\n')
path.chmod(0o600)
PY
python3 /usr/local/lib/formreader-cicd/deploy.py check
cat > /etc/systemd/system/formreader-update.service <<'EOF'
[Unit]
Description=Deploy verified DocSquare main builds
Wants=network-online.target openvpn-client@formreader-ocr.service
After=network-online.target docker.service openvpn-client@formreader-ocr.service
Requires=docker.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /usr/local/lib/formreader-cicd/deploy.py update
TimeoutStartSec=15min
UMask=0077
Environment=GIT_TERMINAL_PROMPT=0
EOF
cat > /etc/systemd/system/formreader-update.timer <<'EOF'
[Unit]
Description=Check for a successful DocSquare main build every minute

[Timer]
OnBootSec=30s
OnUnitInactiveSec=60s
AccuracySec=5s
Unit=formreader-update.service

[Install]
WantedBy=timers.target
EOF
chmod 644 /etc/systemd/system/formreader-update.service /etc/systemd/system/formreader-update.timer
systemctl daemon-reload
printf '\n%s\n' 'Checking the current VPN endpoints and attempting the latest verified build...'
python3 /usr/local/lib/formreader-cicd/deploy.py update --retry
systemctl enable --now formreader-update.timer
systemctl start --no-block formreader-update.service
python3 /usr/local/lib/formreader-cicd/deploy.py status
printf '\n%s\n' \
  'Automatic deployment checks are enabled. No GitHub password, token or incoming port is required.' \
  'If CI is still building, the timer will deploy its package when it is published.' \
  'Logs: sudo journalctl -u formreader-update.service -n 50 --no-pager' \
  'Version: sudo python3 /usr/local/lib/formreader-cicd/deploy.py status' \
  'Stop: sudo systemctl disable --now formreader-update.timer'
