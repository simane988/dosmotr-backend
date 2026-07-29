# Host-side hardening

Everything in this directory is applied on the VDS, once, as root. It is kept in the
repository so it is reviewable and reproducible, but nothing here runs from CI or from
`docker compose` — these are host concerns and they outlive any single deploy.

Assumes the checkout is at `/opt/dosmotr-backend`. Adjust the paths below if not.

## Firewall

```bash
sudo sh deploy/firewall.sh          # SSH_PORT=2222 sh ... if ssh is not on 22
sudo apt-get install -y iptables-persistent
sudo netfilter-persistent save      # rules are gone on reboot otherwise
sudo systemctl restart fail2ban     # see below — the script flushes its jump
```

Leaves the host reachable on ssh, 80 and 443, and nothing else — including anything a
container might publish later. Read the script before running it: it sets the INPUT
policy to DROP, so a wrong `SSH_PORT` locks you out of your own box. Have the provider's
console open the first time.

Both address families are handled, and **the two halves are not copies of each other**.
With Docker's `enable_ipv6` off — the default, and what this deployment runs — Docker
does not NAT v6: `docker-proxy` binds `[::]:80` on the host and hands bytes to the
container itself. So a v6 request terminates at a host process and traverses INPUT,
while the v4 equivalent is forwarded and traverses DOCKER-USER. The consequences, both
of which the script encodes and `tests/test_deploy_firewall.py` pins:

- v6 opens 80/443 in INPUT; v4 deliberately does not.
- v6 INPUT jumps into DOCKER-USER by hand, because nothing else would ever reach it.
  That is what lets the jail name one chain and have bans work on both families.
- The v6 DOCKER-USER chain has no catch-all drop, unlike the v4 one: INPUT enters it
  before ssh is accepted, so a blanket drop there is a lockout.
- ICMPv6 is accepted. Neighbour discovery and path-MTU discovery *are* ICMPv6; dropping
  it strands the host rather than hardening it.

`netfilter-persistent save` writes both families, so there is nothing extra to do for v6.

Running the script after fail2ban is already up flushes DOCKER-USER, and fail2ban's jump
into it goes with it — bans then silently stop applying. Restart fail2ban afterwards, as
in the block above. `iptables -S DOCKER-USER` should show an `f2b-dosmotr` jump again.

## fail2ban

```bash
sudo apt-get install -y fail2ban
sudo cp deploy/fail2ban/filter.d/dosmotr.conf /etc/fail2ban/filter.d/
sudo cp deploy/fail2ban/jail.d/dosmotr.conf   /etc/fail2ban/jail.d/
sudo systemctl restart fail2ban
sudo fail2ban-client status dosmotr
```

It reads `logs/access.log`, the bind mount Caddy writes to, and bans clients that collect
60 refusals (403 or 429) in a minute. Caddy rotates that file itself.

The jail sets `backend = polling`, and that line is load-bearing. Debian and Ubuntu ship
`/etc/fail2ban/jail.d/defaults-debian.conf` with `[DEFAULT] backend = systemd`, which
every jail inherits unless it overrides it — and a jail on the systemd backend ignores
`logpath` and scans the journal, where Caddy's access log never appears. It starts
cleanly, reports a healthy status, and matches nothing, ever.

So check that it is reading the file, not merely that it is running:

```bash
fail2ban-client get dosmotr logpath          # must list the access.log, not "No file"
fail2ban-regex logs/access.log deploy/fail2ban/filter.d/dosmotr.conf
```

`fail2ban-client status dosmotr` is not that check: `0 total failed` is what both a
quiet hour and a disconnected jail look like.

Prove the ban path end to end without waiting for a real offender — the documentation
ranges below are safe to use and are unbanned again immediately:

```bash
sudo fail2ban-client set dosmotr banip 192.0.2.66
sudo fail2ban-client set dosmotr banip 2001:db8::1
sudo iptables  -S f2b-dosmotr | grep 192.0.2.66
sudo ip6tables -S f2b-dosmotr | grep 2001:db8::1
sudo fail2ban-client set dosmotr unbanip 192.0.2.66
sudo fail2ban-client set dosmotr unbanip 2001:db8::1
```

The jail bans into `DOCKER-USER`, not `INPUT`. This is not a detail: traffic to a
published container port is forwarded, never reaches `INPUT`, and a jail using the
default action would report bans that let every packet through. On IPv6 the same chain
is reached only because `firewall.sh` jumps INPUT into it — rename the chain in one
place and you have to rename it in the other.

Check that bans really land, rather than trusting the counter:

```bash
sudo iptables  -S DOCKER-USER | grep f2b-dosmotr
sudo ip6tables -S DOCKER-USER | grep f2b-dosmotr
```

## What this does not do

Nothing here survives a volumetric attack — that is upstream of the box, and the only
real answers are the provider's own scrubbing or a service in front. Both of these
measures are about not spending the machine on traffic that has already been identified
as junk.
