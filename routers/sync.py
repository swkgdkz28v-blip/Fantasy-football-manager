"""Per-account saved data, so every device shows the same marks, notes, favorites and settings.

The app keeps its saved data as small named values (Ignore marks per screen and week, Claimed marks,
league notes, favorites, filters...). Each device sends the values it changed and asks for anything changed
since it last looked. Each value carries the time it was changed; the newer change wins.
"""
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from routers.auth import _require_user
from services.db import DB

router = APIRouter(prefix="/auth/sync", tags=["sync"])

MAX_VALUE = 256 * 1024
MAX_ITEMS = 500


def _ms() -> int:
    import time
    return int(time.time() * 1000)


@router.get("")
async def pull(request: Request, since: int = 0):
    u = await _require_user(request)
    now = _ms()
    rows = await DB.fetch("SELECT key, value, updated_at FROM user_data WHERE user_id = $1 AND updated_at > $2 ORDER BY updated_at",
                          u["id"], int(since or 0))
    # 'now' minus a little, so a write landing during this read is still picked up next time
    return {"now": now - 5000, "items": rows}


class Item(BaseModel):
    key: str
    value: str | None = None
    updated_at: int


class Push(BaseModel):
    items: list[Item]


@router.post("")
async def push(body: Push, request: Request):
    u = await _require_user(request)
    if len(body.items) > MAX_ITEMS:
        raise HTTPException(status_code=413, detail="Too many changes at once.")
    now = _ms()
    saved = 0
    for it in body.items:
        if not it.key or len(it.key) > 200 or (it.value is not None and len(it.value) > MAX_VALUE):
            continue
        ts = min(int(it.updated_at), now + 60000)      # a device clock far ahead can't lock a value forever
        r = await DB.execute("""INSERT INTO user_data (user_id, key, value, updated_at) VALUES ($1, $2, $3, $4)
                                ON CONFLICT (user_id, key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at
                                WHERE user_data.updated_at < EXCLUDED.updated_at""", u["id"], it.key, it.value, ts)
        saved += r.endswith("1")
    return {"ok": True, "saved": saved}
