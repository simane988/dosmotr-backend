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
```

Leaves the host reachable on ssh, 80 and 443, and nothing else — including anything a
container might publish later. Read the script before running it: it sets the INPUT
policy to DROP, so a wrong `SSH_PORT` locks you out of your own box. Have the provider's
console open the first time.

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

Check the filter against real traffic before trusting it:

```bash
fail2ban-regex logs/access.log deploy/fail2ban/filter.d/dosmotr.conf
```

The jail bans into `DOCKER-USER`, not `INPUT`. This is not a detail: traffic to a
published container port is forwarded, never reaches `INPUT`, and a jail using the
default action would report bans that let every packet through.

## What this does not do

Nothing here survives a volumetric attack — that is upstream of the box, and the only
real answers are the provider's own scrubbing or a service in front. Both of these
measures are about not spending the machine on traffic that has already been identified
as junk.
