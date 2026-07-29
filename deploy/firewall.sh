#!/bin/sh
# Close the host down to ssh + http(s). Run once, as root, on the VDS:
#
#     sudo sh deploy/firewall.sh
#
# The reason this exists rather than a line of ufw in the README: Docker writes its own
# iptables rules and published ports bypass the INPUT chain entirely, so "I enabled ufw"
# is not true for anything a container publishes. Traffic destined for a container is
# FORWARDed, and the only chain Docker promises not to touch is DOCKER-USER.
#
# Nothing in this compose file publishes a port except Caddy, so today this changes
# little. It matters the day somebody adds `ports:` to catalog for debugging and forgets.
set -eu

SSH_PORT="${SSH_PORT:-22}"

need() {
    command -v "$1" >/dev/null 2>&1 || { echo "missing: $1" >&2; exit 1; }
}
need iptables

# --- the host itself ---------------------------------------------------------
iptables -P INPUT DROP
iptables -P FORWARD ACCEPT   # Docker manages this chain; DOCKER-USER below filters it
iptables -P OUTPUT ACCEPT

iptables -F INPUT
iptables -A INPUT -i lo -j ACCEPT
iptables -A INPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
iptables -A INPUT -p tcp --dport "$SSH_PORT" -m conntrack --ctstate NEW -j ACCEPT
iptables -A INPUT -p icmp -j ACCEPT
# Ports 80/443 are not here on purpose: they reach containers through FORWARD, not INPUT.

# --- traffic to containers ---------------------------------------------------
iptables -N DOCKER-USER 2>/dev/null || true
iptables -F DOCKER-USER
iptables -A DOCKER-USER -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
iptables -A DOCKER-USER -p tcp --dport 80 -j RETURN
iptables -A DOCKER-USER -p tcp --dport 443 -j RETURN
# Everything else that tries to reach a container from outside is dropped, whether or
# not somebody published it.
iptables -A DOCKER-USER -i "$(ip route show default | awk '{print $5; exit}')" -j DROP
iptables -A DOCKER-USER -j RETURN

echo "rules applied. they are NOT persistent — install iptables-persistent (Debian/Ubuntu):"
echo "  apt-get install -y iptables-persistent && netfilter-persistent save"
