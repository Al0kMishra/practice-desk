#!/usr/bin/env bash
# One-time preparation of a fresh Ubuntu 24.04 VM (Oracle Cloud Always Free, Ampere A1 or AMD Micro).
# Run as the default user:  sudo bash deploy/oracle/setup-vm.sh
# Safe to re-run: every step checks before it changes anything.
#   1. installs Docker Engine and the Compose plugin from Ubuntu's archive
#   2. opens TCP 80/443 and UDP 443 in the VM's own firewall (Oracle's Ubuntu images reject
#      everything except SSH by default, in addition to the cloud Security List)
#   3. on VMs with less than 3 GB of RAM, adds a 2 GB swap file so OCR peaks cannot OOM the VM
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo" >&2; exit 1; }
TARGET_USER="${SUDO_USER:-ubuntu}"

echo "== 1/3 Docker"
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io docker-compose-v2 git
fi
systemctl enable --now docker
id -nG "$TARGET_USER" | grep -qw docker || usermod -aG docker "$TARGET_USER"
docker --version; docker compose version

echo "== 2/3 Host firewall"
open_port() {  # proto port
  if ! iptables -C INPUT -p "$1" --dport "$2" -m state --state NEW -j ACCEPT 2>/dev/null; then
    pos=$(iptables -L INPUT --line-numbers -n | awk '$2=="REJECT"{print $1; exit}')
    if [ -n "$pos" ]; then iptables -I INPUT "$pos" -p "$1" --dport "$2" -m state --state NEW -j ACCEPT
    else iptables -A INPUT -p "$1" --dport "$2" -m state --state NEW -j ACCEPT; fi
  fi
  # Persist without dumping Docker's own chains: add the same rule to the saved rule file,
  # just before its first INPUT REJECT line.
  local f=/etc/iptables/rules.v4 rule="-A INPUT -p $1 -m state --state NEW -m $1 --dport $2 -j ACCEPT"
  if [ -f "$f" ] && ! grep -qF -- "$rule" "$f"; then
    if grep -q '^-A INPUT .*-j REJECT' "$f"; then
      awk -v r="$rule" '!done && /^-A INPUT .*-j REJECT/{print r; done=1} {print}' "$f" > "$f.new" && mv "$f.new" "$f"
    else
      sed -i "/^COMMIT/i $rule" "$f"
    fi
  fi
}
open_port tcp 80; open_port tcp 443; open_port udp 443
iptables -L INPUT -n --line-numbers | head -12

echo "== 3/3 Memory"
mem_mb=$(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo)
if [ "$mem_mb" -lt 3000 ] && ! swapon --show | grep -q /swapfile; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  echo "added 2 GB swap (RAM is ${mem_mb} MB): set WORKER_CONCURRENCY=1 and APP_MEM_LIMIT=900m in .env"
else
  echo "RAM ${mem_mb} MB: no swap needed"
fi

echo
echo "Done. Log out and back in (so '$TARGET_USER' can use docker), then follow docs/DEPLOYMENT.md step 6."
