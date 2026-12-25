"""How this repo's services log in to PostgreSQL (ops FIX-ASVS-DB-ZUGANG-1223).

On the server the database runs on the same host. PostgreSQL recognises a client
on the local socket by the operating system account it runs under (`peer`), so
no password is sent and none has to be read.

DB_HOST names another host. CI and local labs set it to `localhost`, where a
container asks for a password; it comes from MOLTSTACK_DB_PW.
"""
import os

SOCKET_DIR = "/var/run/postgresql"


def db_host() -> str:
    """Host for libpq, psql and asyncpg. A path means the socket in it."""
    return os.getenv("DB_HOST") or SOCKET_DIR


def db_login() -> dict:
    """Arguments for asyncpg.connect and asyncpg.create_pool."""
    host = db_host()
    # The empty string and not None: with None asyncpg looks for a password in
    # PGPASSWORD and ~/.pgpass and sends it if the server asks.
    password = "" if host.startswith("/") else os.getenv("MOLTSTACK_DB_PW")
    return {"host": host, "database": os.getenv("DB_NAME", "moltstack"),
            "user": "moltstack", "password": password}
