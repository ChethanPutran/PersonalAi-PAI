#!/usr/bin/env bash
# One-time setup of a fresh Debian or Ubuntu VM: Docker Engine + compose plugin, git, and 4 GB swap
# (the backend image build is memory hungry). Run with sudo:  sudo ./bootstrap-vm.sh
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "run with sudo" >&2; exit 1; }
. /etc/os-release
case "$ID" in debian|ubuntu) ;; *) echo "Only Debian/Ubuntu are handled here (found: $ID)" >&2; exit 1;; esac

apt-get update
apt-get install -y ca-certificates curl git openssl
install -m 0755 -d /etc/apt/keyrings
curl -fsSL "https://download.docker.com/linux/${ID}/gpg" -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${ID} ${VERSION_CODENAME} stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker

if ! swapon --show | grep -q .; then
  fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

if [ -n "${SUDO_USER:-}" ]; then usermod -aG docker "$SUDO_USER"; echo "Log out and back in so '$SUDO_USER' can run docker without sudo."; fi
docker --version && docker compose version
