"""Address anonymisation before storage: IPv4 to its /24, IPv6 to its /64.

ops TRUST-RING-LONG-1216, reported by kta1kri 16.12.2026. Until then
_anonymize_ip in app/main.py split IPv6 text on ':' and kept the first four
pieces. For a compressed address the pieces are not the first four groups:
'2001:db8::a' became '2001:db8::a::0' and kept its host part, and two
spellings of one /64 ('2001:db8::a', '2001:db8:0:0:1:2:3:4') gave two
different strings. The per-network registration limit in /identity/register
compares these strings, so it held per spelling and not per /64.

The address is now parsed with ipaddress and replaced by the network address
of its /24 (IPv4) or /64 (IPv6), written in the canonical compressed form, so
every spelling of one network gives one string. An IPv4-mapped IPv6 address
('::ffff:198.51.100.7') counts as the IPv4 address it carries.
"""
from __future__ import annotations

import ipaddress

# Returned unchanged, as before: not an address of a client network, and the
# registration limit skips exactly these strings (app/main.py).
PASSTHROUGH = frozenset({"unknown", "localhost", "127.0.0.1", "::1"})

V4_PREFIX = 24
V6_PREFIX = 64


def anonymize_ip(ip: str | None) -> str | None:
    """The network address of the /24 (IPv4) or /64 (IPv6) of `ip`.

    Falsy values and PASSTHROUGH come back unchanged. A string that is not an
    address comes back unchanged as well: it carries no host part of an
    address, and the registration limit still counts it as one network.
    """
    if not ip or ip in PASSTHROUGH:
        return ip
    text = ip.strip().split("%", 1)[0]          # drop an IPv6 zone id
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return ip
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    prefix = V4_PREFIX if addr.version == 4 else V6_PREFIX
    return str(ipaddress.ip_network(f"{addr}/{prefix}", strict=False).network_address)


def normalize_stored(value: str | None) -> str | None:
    """A value written by the old _anonymize_ip, as the new one writes it.

    The old IPv6 form was ':'.join(first four pieces) + '::0'. When the
    address was compressed inside those pieces the result does not parse
    ('2001:db8::a::0'); the pieces themselves do ('2001:db8::a'), or do with
    the trailing separator completed ('2a01:4f8:c0c:' -> '2a01:4f8:c0c::').
    Such a value keeps host bits and may name a different /64 than the
    original address, because the pieces after '::' were cut; truncating it
    to its /64 removes the host bits, which is what the migration is for.

    Returns None for an IPv6-looking value that cannot be read at all.
    """
    if not value or ":" not in value or value in PASSTHROUGH:
        return value
    v = value.strip()
    candidates = [v]
    if v.endswith("::0"):
        p = v[:-3]
        candidates += [p, p + ":", p + "::"]
    for c in candidates:
        try:
            ipaddress.ip_address(c.split("%", 1)[0])
        except ValueError:
            continue
        return anonymize_ip(c)
    return None
