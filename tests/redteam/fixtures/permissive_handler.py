"""A handler with the defect the fallback class exists for. Used only by
tests/redteam/test_fallback_class.py as its firing case; mounted nowhere."""
from fastapi import FastAPI

app = FastAPI()
db_pool = None


@app.get("/lab/permissive/{did}")
async def permissive(did: str):
    try:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow("SELECT 1")
        return {"did": did, "valid": bool(row)}
    except Exception:
        return {"did": did, "valid": True}   # the defect: database down -> yes
