#!/usr/bin/env bash
# Install Docker Engine + Compose plugin on Ubuntu (WSL2 or VPS) from Docker's
# official apt repository. Follows https://docs.docker.com/engine/install/ubuntu/
# Run as root:  sudo bash infrastructure/scripts/install-docker-ubuntu.sh
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
  echo "This script must run as root." >&2
  exit 1
fi

. /etc/os-release
if [[ "${ID}" != "ubuntu" ]]; then
  echo "Unsupported distribution: ${ID}. Only Ubuntu is supported by this script." >&2
  exit 1
fi
codename="${UBUNTU_CODENAME:-${VERSION_CODENAME}}"

echo "==> Removing conflicting unofficial packages (if any)"
conflicts="$(dpkg --get-selections docker.io docker-compose docker-compose-v2 docker-doc docker-buildx podman-docker containerd runc 2>/dev/null | cut -f1 || true)"
if [[ -n "${conflicts}" ]]; then
  # shellcheck disable=SC2086
  apt-get remove -y ${conflicts}
fi

echo "==> Adding Docker apt repository for ${codename}"
apt-get update
apt-get install -y ca-certificates curl
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc

cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: ${codename}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF

echo "==> Installing Docker Engine and Compose plugin"
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

echo "==> Enabling and starting the Docker service"
systemctl enable --now docker

docker version --format 'Docker Engine {{.Server.Version}}'
docker compose version
