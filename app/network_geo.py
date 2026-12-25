"""Network operator and country of a caller's network, from local files
(ops FIX-IP-DRITTANBIETER-1223).

Until 24.12.2026 the request log asked api.ipinfo.io, and ip-api.com when that
failed, with the full address of the caller. Both answers now come from local
copies of two DB-IP databases: "IP to ASN Lite" for the operator and "IP to
Country Lite" for the country, which app/geo_lang.py reads as well.
scripts/geo_db_refresh.py replaces the files once a month.

IP geolocation by DB-IP (https://db-ip.com), licensed CC BY 4.0. A public page
that shows these values links back to DB-IP.

lookup() returns None when a file is missing or unreadable. That is not the
same as (None, None), which says that both files were read and neither knows the
network. Only the second may be stored as a result.
"""
from __future__ import annotations

import ipaddress
import logging
import threading

from app import geo_lang

logger = logging.getLogger(__name__)

ASN_PATH = geo_lang.DB_PATH.with_name("dbip-asn-lite.mmdb")

_lock = threading.Lock()
_reader = None
_mtime = None


def _open_asn():
    """The current ASN reader, reopened when the file changed; None without a file."""
    global _reader, _mtime
    try:
        mtime = ASN_PATH.stat().st_mtime
    except OSError:
        return None
    with _lock:
        if _reader is None or mtime != _mtime:
            import maxminddb
            # As in geo_lang: the old reader is left to the garbage collector,
            # a lookup on another thread may still hold it.
            _reader = maxminddb.open_database(str(ASN_PATH))
            _mtime = mtime
        return _reader


def lookup(network: str | None) -> tuple[str | None, str | None] | None:
    """(operator, English country name) of a network address, or None when a
    file could not be read. Asks nobody."""
    try:
        ipaddress.ip_address(network or "")
    except ValueError:
        return None
    try:
        asn_db, country_db = _open_asn(), geo_lang._open()
        if asn_db is None or country_db is None:
            return None
        asn = asn_db.get(network) or {}
        country = (country_db.get(network) or {}).get("country") or {}
    except Exception as e:  # noqa: BLE001 - a broken file must not cost the log entry
        logger.warning("network_geo: lookup failed: %s", type(e).__name__)
        return None
    org = asn.get("autonomous_system_organization")
    if not org and asn.get("autonomous_system_number"):
        org = f"AS{asn['autonomous_system_number']}"
    name = (country.get("names") or {}).get("en") or country.get("iso_code")
    return (org or "")[:200] or None, (name or "")[:100] or None
