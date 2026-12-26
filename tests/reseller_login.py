"""Log in to the reseller portal in a test: password, and the code when it is asked for."""
import time

from app import totp

TOTP_KEY = "test-reseller-totp-key"


async def with_code(post, login, password):
    """The response of POST /reseller/login. post(path, body) sends the request.

    Sets the second factor up on the first call. It also clears the used codes
    and the login throttle of the test, so a test may log in more often than a
    person with one phone can.
    """
    from app import main as m
    from app import reseller
    body = {"login": login, "password": password}
    r = await post("/reseller/login", body)
    asked = r.json().get("detail") if r.status_code == 403 else None
    if asked not in ("second factor setup required", "second factor required"):
        return r
    from app import reseller_totp
    async with m.db_pool.acquire() as conn:
        ref = await conn.fetchval("SELECT payer_ref FROM reseller_accounts WHERE login = $1", login)
        if asked == "second factor setup required":
            enrolled = await post("/reseller/2fa/enroll", body)
            assert enrolled.status_code == 200, enrolled.text
        secret, _ = await reseller_totp._read_secret(conn, ref, reseller_totp._key())
        await totp.ensure_table(conn)
        await conn.execute("DELETE FROM admin_totp_used WHERE username = $1", reseller_totp.spender(ref))
    r = await post("/reseller/login", {**body, "code": totp.totp_at(secret, time.time())})
    reseller._LOGIN_HITS.clear()
    return r
