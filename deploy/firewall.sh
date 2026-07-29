#!/bin/sh
# Close the host down to ssh + http(s), on both address families. Run once, as root,
# on the VDS:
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
#
# IPv6 is not a copy of the IPv4 half, because Docker does not treat it as one. With
# `enable_ipv6` off — the default, and what this deployment runs — Docker does not NAT
# v6 at all: `docker-proxy` binds `[::]:80` on the host and shovels bytes into the
# container itself. A v6 packet therefore terminates at a host process and traverses
# INPUT, never FORWARD, so v6 has to open 80/443 in INPUT where v4 must not. Leaving
# both families "the same" is exactly how a host ends up filtered on v4 and wide open
# on v6.
#
# After running this, restart fail2ban. It inserts its jump into DOCKER-USER when it
# starts, and the flush below removes it:
#
#     systemctl restart fail2ban
set -eu

SSH_PORT="${SSH_PORT:-22}"

need() {
    command -v "$1" >/dev/null 2>&1 || { echo "missing: $1" >&2; exit 1; }
}
need iptables
need ip6tables

WAN="$(ip route show default | awk '{print $5; exit}')"
[ -n "$WAN" ] || { echo "cannot determine the default interface" >&2; exit 1; }

# ============================ IPv4 ============================================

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
iptables -A DOCKER-USER -i "$WAN" -j DROP
iptables -A DOCKER-USER -j RETURN

# ============================ IPv6 ============================================

ip6tables -P INPUT DROP
# Unlike v4 this is DROP, not ACCEPT: Docker is not managing v6 forwarding here, so
# there is nothing legitimate to forward. Turning `enable_ipv6` on later should be a
# deliberate act that comes back to this file, not something that quietly starts
# routing the moment it is switched on.
ip6tables -P FORWARD DROP
ip6tables -P OUTPUT ACCEPT

ip6tables -F INPUT
ip6tables -A INPUT -i lo -j ACCEPT
ip6tables -A INPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
# ICMPv6 is load-bearing in a way ICMP is not: neighbour discovery *is* ICMPv6, and so
# is path-MTU discovery. Dropping it does not harden a v6 host, it strands it — usually
# as an intermittent "large responses hang" that takes a day to trace back to here.
ip6tables -A INPUT -p ipv6-icmp -j ACCEPT
# Bans land here. fail2ban is configured with chain=DOCKER-USER, and this jump is what
# makes that one line cover both families: on v6 the chain is not reached any other way,
# because the traffic never gets forwarded. The chain ends in RETURN, so anything not
# banned carries on to the rules below.
ip6tables -A INPUT -j DOCKER-USER
ip6tables -A INPUT -p tcp --dport "$SSH_PORT" -m conntrack --ctstate NEW -j ACCEPT
# Present here and absent from the v4 INPUT block for the reason in the header: with
# Docker's v6 NAT off, these arrive at docker-proxy on the host.
ip6tables -A INPUT -p tcp --dport 80 -j ACCEPT
ip6tables -A INPUT -p tcp --dport 443 -j ACCEPT

# --- ban chain ---------------------------------------------------------------
# Deliberately not a mirror of the v4 chain: no blanket `-i $WAN -j DROP` here, because
# INPUT jumps into this chain *before* it accepts ssh. A catch-all drop would lock the
# box out of its own management port over v6. Filtering v6 is INPUT's job above; this
# chain exists so fail2ban has one name to write to on both families.
ip6tables -N DOCKER-USER 2>/dev/null || true
ip6tables -F DOCKER-USER
ip6tables -A DOCKER-USER -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
ip6tables -A DOCKER-USER -j RETURN

echo "rules applied to both families. they are NOT persistent — install"
echo "iptables-persistent (Debian/Ubuntu), which saves v4 and v6 alike:"
echo "  apt-get install -y iptables-persistent && netfilter-persistent save"
echo "then, because the flush above dropped fail2ban's jump:"
echo "  systemctl restart fail2ban"
