"""Only listeners reachable from outside count as open ports (ops SEC-1025-SRV)."""
import importlib.util
import pathlib
import subprocess
import sys

import pytest

_spec = importlib.util.spec_from_file_location(
    "public_ports",
    pathlib.Path(__file__).resolve().parent.parent / "scripts" / "public_ports.py")
pp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pp)

# `ss -tlnH` on api.moltrust.ch, 25.10.2026 16:14Z, process column dropped.
LIVE_20261025 = """\
LISTEN 0 511 127.0.0.1:6379 0.0.0.0:*
LISTEN 0 4096 127.0.0.1:8282 0.0.0.0:*
LISTEN 0 4096 127.0.0.1:33087 0.0.0.0:*
LISTEN 0 511 127.0.0.1:3006 0.0.0.0:*
LISTEN 0 511 127.0.0.1:3003 0.0.0.0:*
LISTEN 0 4096 127.0.0.53%lo:53 0.0.0.0:*
LISTEN 0 4096 127.0.0.1:9050 0.0.0.0:*
LISTEN 0 4096 0.0.0.0:22 0.0.0.0:*
LISTEN 0 511 0.0.0.0:80 0.0.0.0:*
LISTEN 0 511 0.0.0.0:443 0.0.0.0:*
LISTEN 0 200 127.0.0.1:5432 0.0.0.0:*
LISTEN 0 50 127.0.0.1:9740 0.0.0.0:*
LISTEN 0 4096 127.0.0.54:53 0.0.0.0:*
LISTEN 0 4096 127.0.0.1:8168 0.0.0.0:*
LISTEN 0 2048 127.0.0.1:8004 0.0.0.0:*
LISTEN 0 2048 127.0.0.1:8002 0.0.0.0:*
LISTEN 0 2048 127.0.0.1:8001 0.0.0.0:*
LISTEN 0 2048 127.0.0.1:8000 0.0.0.0:*
LISTEN 0 200 [::1]:5432 [::]:*
LISTEN 0 511 [::1]:6379 [::]:*
LISTEN 0 4096 [::]:22 [::]:*
LISTEN 0 511 [::]:80 [::]:*
LISTEN 0 511 [::]:443 [::]:*
""".splitlines()


def test_the_live_host_exposes_only_ssh_and_web():
    # Silence test: normal operation must not report 3006 or any other
    # loopback-only service.
    assert pp.public_ports(LIVE_20261025) == [22, 80, 443]


def test_a_loopback_listener_is_not_open():
    assert pp.public_ports(["LISTEN 0 511 127.0.0.1:3006 0.0.0.0:*"]) == []
    assert pp.public_ports(["LISTEN 0 511 [::1]:3006 [::]:*"]) == []
    assert pp.public_ports(["LISTEN 0 4096 127.0.0.53%lo:53 0.0.0.0:*"]) == []


def test_a_wildcard_or_public_listener_is_open():
    assert pp.public_ports(["LISTEN 0 511 0.0.0.0:3006 0.0.0.0:*"]) == [3006]
    assert pp.public_ports(["LISTEN 0 511 [::]:3006 [::]:*"]) == [3006]
    assert pp.public_ports(["LISTEN 0 511 *:3006 *:*"]) == [3006]
    assert pp.public_ports(["LISTEN 0 511 46.225.175.218:3006 0.0.0.0:*"]) == [3006]


def test_a_port_open_on_any_address_counts_once():
    lines = ["LISTEN 0 511 127.0.0.1:8168 0.0.0.0:*",
             "LISTEN 0 511 0.0.0.0:8168 0.0.0.0:*",
             "LISTEN 0 511 [::]:8168 [::]:*"]
    assert pp.public_ports(lines) == [8168]


def test_header_and_non_listen_lines_are_ignored():
    lines = ["State Recv-Q Send-Q Local Address:Port Peer Address:Port Process",
             "ESTAB 0 0 46.225.175.218:443 1.2.3.4:5555", ""]
    assert pp.public_ports(lines) == []


# The three listeners from ops PORT-1108 (`ss -tln` on api.moltrust.ch,
# 08.11.2026), full ss lines so the %tailscale0 suffix is parsed as on the host.
TAILNET_20261108 = [
    "LISTEN 0 4096 100.110.191.8:4000 0.0.0.0:*",
    "LISTEN 0 4096 100.110.191.8%tailscale0:34173 0.0.0.0:*",
    "LISTEN 0 4096 [fd7a:115c:a1e0::1e39:bf09]%tailscale0:36318 [::]:*",
]


def test_tailnet_listeners_are_not_open():
    for line in TAILNET_20261108:
        assert pp.public_ports([line]) == [], line


def test_the_live_host_with_tailnet_listeners_still_exposes_only_ssh_and_web():
    assert pp.public_ports(LIVE_20261025 + TAILNET_20261108) == [22, 80, 443]


def test_tailnet_ranges_and_interface_count_as_internal():
    assert pp.public_ports(["LISTEN 0 511 100.64.0.1:3006 0.0.0.0:*"]) == []
    assert pp.public_ports(["LISTEN 0 511 100.127.255.254:3006 0.0.0.0:*"]) == []
    assert pp.public_ports(["LISTEN 0 511 [fd7a:115c:a1e0::1]:3006 [::]:*"]) == []
    assert pp.public_ports(["LISTEN 0 511 127.8.9.10:3006 0.0.0.0:*"]) == []
    # Bound to the tailnet device only, whatever the address column says.
    assert pp.public_ports(["LISTEN 0 511 0.0.0.0%tailscale0:3006 0.0.0.0:*"]) == []
    assert pp.public_ports(["LISTEN 0 511 *%tailscale0:3006 *:*"]) == []
    # Older ss puts the scope inside the brackets.
    assert pp.public_ports(["LISTEN 0 511 [fd7a:115c:a1e0::1%tailscale0]:3006 [::]:*"]) == []


def test_addresses_next_to_the_tailnet_ranges_are_open():
    # Just outside 100.64.0.0/10 and fd7a:115c:a1e0::/48.
    assert pp.public_ports(["LISTEN 0 511 100.128.0.1:3006 0.0.0.0:*"]) == [3006]
    assert pp.public_ports(["LISTEN 0 511 100.63.255.255:3006 0.0.0.0:*"]) == [3006]
    assert pp.public_ports(["LISTEN 0 511 [fd7a:115c:a1e1::1]:3006 [::]:*"]) == [3006]
    # Any other interface does not make a public address internal.
    assert pp.public_ports(["LISTEN 0 511 0.0.0.0%eth0:3006 0.0.0.0:*"]) == [3006]
    assert pp.public_ports(["LISTEN 0 511 [2a01:4f8::1]%eth0:3006 [::]:*"]) == [3006]


# ── --loopback: services that talk plain HTTP on this host (ops FIX-ASVS-11) ──

INTERNAL = [8000, 3003, 3006]


def _cli(lines, *args):
    proc = subprocess.run([sys.executable, "-I", pp.__file__, *args],
                          input="\n".join(lines) + "\n", capture_output=True, text=True)
    return proc.returncode, proc.stdout.splitlines()


def test_the_live_host_keeps_the_internal_services_on_loopback():
    # Silence test.
    assert pp.beyond_loopback(LIVE_20261025 + TAILNET_20261108, INTERNAL) == ([], [])
    assert _cli(LIVE_20261025, "--loopback", "8000", "3003", "3006") == (0, ["0"])


@pytest.mark.parametrize("local", [
    "0.0.0.0:8000", "*:8000", "[::]:8000", "46.225.175.218:8000",
    # Internal for public_ports, not loopback: plain HTTP would leave the host.
    "100.110.191.8:8000", "0.0.0.0%tailscale0:8000", "[fd7a:115c:a1e0::1]%tailscale0:8000",
])
def test_an_internal_service_outside_loopback_is_found(local):
    # Next to the loopback listener, not instead of it.
    lines = LIVE_20261025 + [f"LISTEN 0 2048 {local} 0.0.0.0:*"]
    assert pp.beyond_loopback(lines, INTERNAL) == ([local], [])
    assert _cli(lines, "--loopback", "8000", "3003", "3006") == (
        0, [f"listens outside loopback: {local}", "1"])


def test_ipv6_loopback_is_loopback_and_other_ports_are_not_judged():
    lines = ["LISTEN 0 2048 [::1]:8000 [::]:*", "LISTEN 0 511 0.0.0.0:443 0.0.0.0:*"]
    assert pp.beyond_loopback(lines, [8000]) == ([], [])


def test_a_port_without_listener_is_unreadable_not_fine():
    lines = [line for line in LIVE_20261025 if ":3003 " not in line]
    code, out = _cli(lines, "--loopback", "8000", "3003", "3006")
    assert code == 2 and out == ["UNREADABLE: nothing listens on 3003"]
    # An empty ss output is the same case.
    assert _cli([], "--loopback", "8000")[1] == ["UNREADABLE: nothing listens on 8000"]
    assert _cli(LIVE_20261025, "--loopback")[0] == 2


def test_a_finding_is_not_hidden_by_a_silent_port():
    lines = ["LISTEN 0 2048 0.0.0.0:8000 0.0.0.0:*"]
    assert _cli(lines, "--loopback", "8000", "3003") == (
        0, ["listens outside loopback: 0.0.0.0:8000", "1"])


def test_without_arguments_the_output_is_unchanged():
    assert _cli(LIVE_20261025) == (0, ["22", "80", "443"])


def test_the_gateway_calls_molcheck_on_loopback():
    from app.molcheck import MOLCHECK_UPSTREAM
    assert MOLCHECK_UPSTREAM == "http://127.0.0.1:3006"
