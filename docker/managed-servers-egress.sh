#!/usr/bin/env bash
# Egress policy for PAI-managed cloud servers (run as root on the Docker host, once after the network exists).
#
#   sudo docker/managed-servers-egress.sh apply   [--network pai-servers] [--backend-port P]
#   sudo docker/managed-servers-egress.sh remove  [--network pai-servers] [--backend-port P]
#   docker/managed-servers-egress.sh print        (show the rules, change nothing)
#
# A managed server runs a user's code. It may reach the public internet and the PAI backend (to connect), and
# nothing else: not other servers, not your LAN or cloud metadata (169.254.169.254), not other services on the host.
#   * DOCKER-USER (forwarded traffic): drop container -> container, container -> private / link-local / CGNAT ranges.
#   * INPUT (traffic to the host itself): accept only the backend port, drop the rest from the servers' subnet.
# Rules are inserted at the top, tagged with a comment so `remove` deletes exactly these and nothing else.
set -euo pipefail

ACTION="${1:-print}"; shift || true
NETWORK="pai-servers"
# The backend's published port: PAI_PORT from the environment, else from the repo's .env (sudo drops the environment), else 8000.
ENV_FILE="$(dirname "${BASH_SOURCE[0]}")/../.env"
BACKEND_PORT="${PAI_PORT:-}"
if [ -z "$BACKEND_PORT" ] && [ -r "$ENV_FILE" ]; then
  BACKEND_PORT="$(sed -nE "s/^PAI_PORT=[\"']?([0-9]+).*/\1/p" "$ENV_FILE" | tail -n 1)"
fi
BACKEND_PORT="${BACKEND_PORT:-8000}"
while [ $# -gt 0 ]; do
  case "$1" in
    --network) NETWORK="$2"; shift 2;;
    --backend-port) BACKEND_PORT="$2"; shift 2;;
    *) echo "unknown option: $1" >&2; exit 2;;
  esac
done
[[ "$BACKEND_PORT" =~ ^[0-9]{1,5}$ ]] || { echo "bad --backend-port" >&2; exit 2; }
case "$ACTION" in apply|remove|print) ;; *) echo "usage: $0 apply|remove|print [--network N] [--backend-port P]" >&2; exit 2;; esac
TAG="pai-managed-servers"
PRIVATE=(10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 100.64.0.0/10 127.0.0.0/8)

if [ "$ACTION" = "print" ] && [ -z "${PAI_EGRESS_SUBNET:-}" ]; then SUBNET="<subnet of $NETWORK>"
elif [ -n "${PAI_EGRESS_SUBNET:-}" ]; then SUBNET="$PAI_EGRESS_SUBNET"
else SUBNET="$(docker network inspect "$NETWORK" --format '{{(index .IPAM.Config 0).Subnet}}')"; fi
[ -n "$SUBNET" ] || { echo "cannot find the subnet of network $NETWORK" >&2; exit 1; }

rules() {   # chain|args...   (in the order they must end up, first = top)
  echo "DOCKER-USER|-s $SUBNET -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN"
  echo "DOCKER-USER|-s $SUBNET -d $SUBNET -j DROP"
  for r in "${PRIVATE[@]}"; do echo "DOCKER-USER|-s $SUBNET -d $r -j DROP"; done
  echo "INPUT|-s $SUBNET -p tcp --dport $BACKEND_PORT -j ACCEPT"
  echo "INPUT|-s $SUBNET -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT"
  echo "INPUT|-s $SUBNET -j DROP"
}

case "$ACTION" in
  print) rules | while IFS='|' read -r chain args; do echo "iptables -I $chain $args -m comment --comment $TAG"; done;;
  apply|remove)
    [ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
    # remove first so apply is idempotent
    rules | while IFS='|' read -r chain args; do
      while iptables -D $chain $args -m comment --comment "$TAG" 2>/dev/null; do :; done
    done
    if [ "$ACTION" = apply ]; then
      # -I puts each rule on top, so insert in reverse to keep the listed order
      rules | tac | while IFS='|' read -r chain args; do iptables -I $chain $args -m comment --comment "$TAG"; done
      echo "egress policy applied to $SUBNET (backend port $BACKEND_PORT)"
    else
      echo "egress policy removed"
    fi;;
  *) echo "usage: $0 apply|remove|print [--network N] [--backend-port P]" >&2; exit 2;;
esac
