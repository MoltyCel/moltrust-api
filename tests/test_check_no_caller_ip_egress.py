"""scripts/check_no_caller_ip_egress.py: finds an outgoing call with a caller's address
and is silent on the repository as it is (ops FIX-IP-DRITTANBIETER-1223)."""
import pathlib

import pytest
import yaml

from scripts import check_no_caller_ip_egress as check

ROOT = pathlib.Path(__file__).resolve().parent.parent

# The lookups as they stood in app/main.py at 3db00b6a, shortened.
OLD_LOOKUP = '''
async def _warm_geo_cache(raw_ip: str, prefix: str):
    """Background: enrich FULL ip."""
    async with httpx.AsyncClient(timeout=3.0) as client:
        r = await client.get(f"https://geo.example/lite/{raw_ip}", params={"token": token})
'''
OLD_URLLIB = '''
async def _enrich_ip(ip: str) -> dict:
    import urllib.request as _ur
    req = _ur.Request(f"{_base}/json/{_quote(ip, safe='')}?fields=org,country")
    with _ur.urlopen(req, timeout=2) as r:
        data = r.read()
'''


def lines(source):
    return [int(f.split(":")[1]) for f in check.findings_in(source, "app/x.py")
            if "outgoing call" in f]


def test_the_repository_is_clean():
    assert check.findings() == []


def test_the_old_lookups_are_findings():
    assert lines(OLD_LOOKUP) == [5]
    assert lines(OLD_URLLIB) == [4, 5]


@pytest.mark.parametrize("body", [
    'httpx.get("https://x.example", params={"q": _get_client_ip(request)})',
    'requests.post("https://x.example", json={"a": request.client.host})',
    'requests.get("https://x.example/" + request.headers.get("X-Real-IP"))',
    'requests.get("https://x.example/" + request.headers["x-forwarded-for"])',
    'peer = _get_client_ip(request)\n    url = f"https://x.example/{peer}"\n    urlopen(url)',
    's = requests.Session()\n    peer = request.client.host\n    s.get("https://x.example/" + peer)',
    'await self.http_client.post(URL, json={"who": client_ip})',
    'notify.send_telegram(f"new caller {_get_client_ip(request)}")',
])
def test_an_address_in_an_outgoing_call_is_a_finding(body):
    assert len(lines(f"async def f(request, client_ip):\n    {body}\n")) == 1


@pytest.mark.parametrize("body", [
    'httpx.get("https://x.example", params={"net": _anonymize_ip(_get_client_ip(request))})',
    'client_ip = _anonymize_ip(_get_client_ip(request))\n    httpx.get("https://x.example/" + client_ip)',
    'ip = _get_client_ip(request)\n    httpx.get("https://x.example/status")',
    'ip = _get_client_ip(request)\n    return CACHE.get(ip)',
    'ip = _get_client_ip(request)\n    return network_geo.lookup(ip)',
    'ip = _get_client_ip(request)\n    logger.warning("throttled")',
])
def test_a_network_a_local_lookup_or_an_unrelated_call_is_silent(body):
    assert lines(f"async def f(request):\n    {body}\n") == []


@pytest.mark.parametrize("host", ["ipinfo.io", "api.ipinfo.io", "ip-api.com", "ipapi.co", "api.db-ip.com"])
def test_a_lookup_service_in_code_is_a_finding(host):
    assert len(check.findings_in(f'BASE = "https://{host}/json"', "app/x.py")) == 1
    assert len(check.findings_in_script(f'curl -s "https://{host}/json"', "ops/x.sh")) == 1


@pytest.mark.parametrize("source", [
    '"""Until 2026 this asked ipinfo.io."""',
    "# not ip-api.com any more",
    'URL = "https://download.db-ip.com/free/{name}-{month}.mmdb.gz"',
    'URL = "https://notipinfo.io.example"',
])
def test_prose_and_the_download_are_silent(source):
    assert check.findings_in(source, "app/x.py") == []


def test_a_comment_in_a_script_is_silent():
    assert check.findings_in_script("# was ipinfo.io\n// ip-api.com\n", "ops/x.sh") == []


def test_exit_codes(tmp_path, capsys):
    assert check.main(["x", str(tmp_path)]) == 2
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text("x = 1\n")
    assert check.main(["x", str(tmp_path)]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "0"
    (tmp_path / "app" / "main.py").write_text(OLD_LOOKUP)
    assert check.main(["x", str(tmp_path)]) == 1
    assert capsys.readouterr().out.splitlines()[-1] == "1"


def test_the_invariant_runs_this_check():
    doc = yaml.safe_load((ROOT / "docs/invariants/c-no-caller-ip-egress.yaml").read_text(encoding="utf-8"))
    assert "scripts/check_no_caller_ip_egress.py" in doc["abfrage"]["wert"]
    assert doc["erwartung"] == {"operator": "eq", "wert": 0}
