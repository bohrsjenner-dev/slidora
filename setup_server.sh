#!/bin/bash
# SLIDORA on an Ubuntu server: starts at boot and restarts itself if it stops.
#   bash setup_server.sh                    -> http://SERVER-IP
#   bash setup_server.sh your-domain.com    -> https://your-domain.com (domain must already point to the server)
set -e
cd "$(dirname "$(readlink -f "$0")")"
DIR="$PWD"; RUNAS="${SUDO_USER:-$USER}"; DOMAIN="$1"
sudo apt-get update
sudo apt-get install -y ffmpeg python3-venv python3-pip fonts-dejavu fonts-noto-cjk
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
if [ -n "$DOMAIN" ]; then HOST=127.0.0.1; PORT=5055; else HOST=0.0.0.0; PORT=80; fi
sudo tee /etc/systemd/system/slidora.service >/dev/null <<UNIT
[Unit]
Description=SLIDORA
After=network-online.target
Wants=network-online.target

[Service]
User=$RUNAS
WorkingDirectory=$DIR
Environment=HOST=$HOST PORT=$PORT SLIDORA_NO_BROWSER=1
ExecStart=$DIR/venv/bin/python app.py
Restart=always
RestartSec=5
AmbientCapabilities=CAP_NET_BIND_SERVICE

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable slidora
sudo systemctl restart slidora
if [ -n "$DOMAIN" ]; then
  sudo apt-get install -y caddy
  printf '%s {\n    reverse_proxy 127.0.0.1:5055\n}\n' "$DOMAIN" | sudo tee /etc/caddy/Caddyfile >/dev/null
  sudo systemctl restart caddy
fi
# Oracle Cloud images block web ports in their own firewall
if sudo iptables -L INPUT -n 2>/dev/null | grep -q REJECT; then
  for p in 80 443; do sudo iptables -I INPUT -p tcp --dport $p -j ACCEPT; done
  sudo netfilter-persistent save || true
fi
sleep 4
echo
echo "SLIDORA is running. Admin password:"
cat data/ADMIN_PASSWORD.txt 2>/dev/null || echo "(already changed from the admin panel)"
