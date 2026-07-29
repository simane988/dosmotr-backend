"""What `deploy/firewall.sh` has to keep true for both address families.

These are not tests of iptables — nothing here has root, and applying rules in CI would
be a fine way to lose the runner. They are tests of the *shape* of the script, and they
exist because of a specific failure: the first version filtered IPv4 only, so a host
with a global v6 address was closed on one family and untouched on the other, and
nothing said so. Anything asserted here is something that was wrong once, or that would
strand the box if it were.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
SCRIPT = DEPLOY / "firewall.sh"
JAIL = DEPLOY / "fail2ban" / "jail.d" / "dosmotr.conf"


@pytest.fixture(scope="module")
def script() -> str:
    return SCRIPT.read_text()


def rules(script: str, command: str) -> list[str]:
    """The argument lines for one of the two binaries, comments stripped."""
    return [
        line.strip()
        for line in script.splitlines()
        if line.strip().startswith(f"{command} ")
    ]


@pytest.mark.skipif(shutil.which("sh") is None, reason="no /bin/sh to parse with")
def test_the_script_parses(script: str) -> None:
    # A syntax error here is only discovered as a half-applied ruleset on the VDS,
    # which is the worst possible place to discover it.
    subprocess.run(["sh", "-n", str(SCRIPT)], check=True)


@pytest.mark.parametrize("command", ["iptables", "ip6tables"])
def test_input_is_default_deny(script: str, command: str) -> None:
    assert f"{command} -P INPUT DROP" in script


@pytest.mark.parametrize("command", ["iptables", "ip6tables"])
def test_ssh_survives(script: str, command: str) -> None:
    # Whatever else this script does, it must not be able to lock the operator out of
    # the port they are running it from.
    assert any(
        '--dport "$SSH_PORT"' in rule and "ACCEPT" in rule for rule in rules(script, command)
    )


@pytest.mark.parametrize("command", ["iptables", "ip6tables"])
def test_established_traffic_is_let_back_in(script: str, command: str) -> None:
    assert any(
        "ESTABLISHED,RELATED" in rule and "ACCEPT" in rule for rule in rules(script, command)
    )


def test_icmpv6_is_not_dropped(script: str) -> None:
    # Neighbour discovery and path-MTU discovery *are* ICMPv6. A v6 host that drops it
    # is not hardened, it is stranded — and the symptom is intermittent enough that
    # nobody looks at the firewall for a day.
    assert any(
        "-p ipv6-icmp" in rule and "ACCEPT" in rule for rule in rules(script, "ip6tables")
    )


def test_v6_opens_the_published_ports_in_input(script: str) -> None:
    """The asymmetry that started all this.

    With Docker's v6 NAT off, `docker-proxy` takes the packet on the host, so a v6
    request to 80/443 traverses INPUT and never FORWARD. If v6 INPUT is a copy of the
    v4 one — which pointedly does *not* open these — the site is unreachable over v6.
    """
    v6_input = [rule for rule in rules(script, "ip6tables") if "-A INPUT" in rule]
    for port in ("80", "443"):
        assert any(f"--dport {port}" in rule and "ACCEPT" in rule for rule in v6_input), port


def test_v4_does_not_open_the_published_ports_in_input(script: str) -> None:
    """The mirror image, and the reason the two halves cannot simply be shared.

    On v4 those ports are reached by forwarding, so opening them in INPUT would widen
    the host itself for nothing.
    """
    v4_input = [rule for rule in rules(script, "iptables") if "-A INPUT" in rule]
    assert not [rule for rule in v4_input if "--dport 80" in rule or "--dport 443" in rule]


def test_v6_input_reaches_the_ban_chain(script: str) -> None:
    # Nothing forwards on v6, so without this jump fail2ban writes bans into a chain no
    # packet ever traverses — the same silent no-op the jail comment warns about on v4.
    assert "ip6tables -A INPUT -j DOCKER-USER" in script


def test_the_ban_chain_is_entered_before_the_ports_it_protects(script: str) -> None:
    v6 = rules(script, "ip6tables")
    jump = next(i for i, rule in enumerate(v6) if "-A INPUT -j DOCKER-USER" in rule)
    opens = [i for i, rule in enumerate(v6) if "-A INPUT" in rule and "--dport" in rule]
    assert opens and jump < min(opens)


def test_the_v6_ban_chain_has_no_catch_all_drop(script: str) -> None:
    # The v4 chain ends in a blanket drop, and copying that here would be a lockout:
    # v6 INPUT jumps into this chain *before* it accepts ssh.
    chain = [rule for rule in rules(script, "ip6tables") if "-A DOCKER-USER" in rule]
    assert chain
    assert not [rule for rule in chain if rule.endswith("-j DROP")]


def test_the_v4_ban_chain_still_drops_what_nobody_published(script: str) -> None:
    chain = [rule for rule in rules(script, "iptables") if "-A DOCKER-USER" in rule]
    assert any(rule.endswith("-j DROP") for rule in chain)


def test_fail2ban_writes_to_the_chain_the_script_prepares() -> None:
    """A cross-file invariant: rename the chain in one place and bans stop landing."""
    banned_to = re.search(r"chain=([A-Za-z0-9_-]+)", JAIL.read_text())
    assert banned_to, "the jail no longer names a chain"
    chain = banned_to.group(1)

    script = SCRIPT.read_text()
    assert f"iptables -N {chain}" in script
    assert f"ip6tables -N {chain}" in script
    assert f"ip6tables -A INPUT -j {chain}" in script
