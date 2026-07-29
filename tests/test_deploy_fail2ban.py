"""What the fail2ban jail has to say to be more than decoration.

The jail shipped with a subtle failure: on Debian and Ubuntu, `jail.d/defaults-debian.conf`
sets `[DEFAULT] backend = systemd`, so a jail that does not override it ignores `logpath`
and reads the journal — which never contains Caddy's access log. Everything looks healthy
in `fail2ban-client status`; nothing is ever matched. These tests pin the config down to
the settings that make the difference between banning and pretending to.

The filter itself is checked against real log lines rather than by inspection, because
`fail2ban-regex` needs fail2ban installed and CI has only Python.
"""

from __future__ import annotations

import configparser
import json
import re
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
JAIL = DEPLOY / "fail2ban" / "jail.d" / "dosmotr.conf"
FILTER = DEPLOY / "fail2ban" / "filter.d" / "dosmotr.conf"
COMPOSE = Path(__file__).resolve().parents[1] / "docker-compose.yml"


@pytest.fixture(scope="module")
def jail() -> configparser.SectionProxy:
    parser = configparser.ConfigParser()
    parser.read(JAIL)
    return parser["dosmotr"]


def test_the_jail_reads_a_file_and_not_the_journal(jail: configparser.SectionProxy) -> None:
    # The whole bug in one assertion: inheriting the distro default silently disconnects
    # the jail from the log it names.
    assert jail.get("backend", "").strip() == "polling"


def test_the_jail_watches_the_log_caddy_actually_writes(jail: configparser.SectionProxy) -> None:
    logpath = jail["logpath"].strip()
    # Caddy writes to /var/log/caddy inside the container; compose binds ./logs there,
    # so the host path has to be the checkout's logs/ directory.
    assert logpath.endswith("/logs/access.log")
    assert ":/var/log/caddy" in COMPOSE.read_text()


def test_a_ban_is_worth_having(jail: configparser.SectionProxy) -> None:
    assert int(jail["maxretry"]) > 0
    assert int(jail["findtime"]) > 0
    assert int(jail["bantime"]) > 0


@pytest.fixture(scope="module")
def failregex() -> re.Pattern[str]:
    parser = configparser.ConfigParser()
    parser.read(FILTER)
    pattern = parser["Definition"]["failregex"].strip()
    # `<HOST>` is fail2ban's own token; substitute something that captures either family
    # so the rest of the expression can be exercised with plain `re`.
    return re.compile(pattern.replace("<HOST>", r"(?P<host>[0-9a-fA-F:.]+)"))


def caddy_line(status: int, remote_ip: str = "203.0.113.9") -> str:
    """A line shaped like the ones in logs/access.log.

    Compact separators on purpose: Caddy's json encoder emits no spaces, and the filter
    matches `"remote_ip":"…"` with none. A prettier fixture here would pass a regex that
    never fires against the real file.
    """
    return json.dumps(
        {
            "level": "info",
            "ts": 1785326902.19,
            "logger": "http.log.access",
            "msg": "handled request",
            "request": {"remote_ip": remote_ip, "method": "GET", "uri": "/v1/search"},
            "status": status,
        },
        separators=(",", ":"),
    )


@pytest.mark.parametrize("status", [403, 429])
def test_refusals_are_matched(failregex: re.Pattern[str], status: int) -> None:
    found = failregex.search(caddy_line(status))
    assert found and found.group("host") == "203.0.113.9"


@pytest.mark.parametrize("status", [200, 404, 500])
def test_everything_else_is_left_alone(failregex: re.Pattern[str], status: int) -> None:
    # 404 especially: scanners produce them constantly and they cost nothing to answer.
    # Banning on them would ban half the internet for typing a wrong URL.
    assert not failregex.search(caddy_line(status))


def test_an_ipv6_client_is_matched_too(failregex: re.Pattern[str]) -> None:
    # The host has a global v6 address, so a v6 remote_ip is a shape this will meet.
    found = failregex.search(caddy_line(403, remote_ip="2001:db8::1"))
    assert found and found.group("host") == "2001:db8::1"
