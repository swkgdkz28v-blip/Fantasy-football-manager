"""Accounts and sign-in: passkeys (Face ID / Touch ID / device PIN), invite-only sign-up, recovery codes.

Flow
- Sign-up: POST /auth/register/options {invite, name} → passkey prompt → POST /auth/register/verify.
  The very first account uses the SETUP_CODE environment variable as its invite and becomes the admin.
  Everyone else needs an invite code an admin created (one use each).
- Sign-in: POST /auth/login/options → passkey prompt (the device offers its saved passkey) → /auth/login/verify.
- Lost device: POST /auth/recover {code} with one of the 10 one-time recovery codes shown at sign-up.
- A signed-in browser holds an HttpOnly session cookie (180 days, renewed as it's used).
Nothing about Sleeper accounts or passwords is stored; the account only remembers the Sleeper username.
"""
import hashlib
import json
import os
import secrets

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from services.db import DB, now

router = APIRouter(prefix="/auth", tags=["auth"])

COOKIE = "ffm_session"
SESSION_DAYS = 180
CHALLENGE_SECONDS = 300
RP_NAME = "Fantasy Manager"


def _h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _rp(request: Request):
    """Relying-party id (the site's host name) and the browser origin the passkey is bound to."""
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost").split(",")[0].strip()
    rp_id = os.getenv("RP_ID") or host.split(":")[0]
    if os.getenv("ORIGIN"):
        origin = os.getenv("ORIGIN")
    elif rp_id in ("localhost", "127.0.0.1"):
        origin = f"http://{host}"
    else:
        origin = f"https://{host}"
    return rp_id, origin


def _need_db():
    if not DB.enabled or DB.pool is None:
        raise HTTPException(status_code=503, detail="Accounts aren't available: the database isn't connected.")


async def _new_session(response: Response, user_id: int):
    token = secrets.token_urlsafe(32)
    t = now()
    await DB.execute("INSERT INTO sessions (token_hash, user_id, created_at, expires_at, last_seen) VALUES ($1, $2, $3, $4, $3)",
                     _h(token), user_id, t, t + SESSION_DAYS * 86400)
    await DB.execute("UPDATE users SET last_seen = $1 WHERE id = $2", t, user_id)
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, secure=True, samesite="lax", path="/")


# in-memory cache of recent session lookups so every API call isn't a database round trip
_session_cache: dict = {}


async def session_user(request: Request):
    """The signed-in user for this request (dict) or None."""
    token = request.cookies.get(COOKIE)
    if not token or DB.pool is None:
        return None
    th = _h(token)
    t = now()
    hit = _session_cache.get(th)
    if hit and hit[0] > t:
        return hit[1]
    row = await DB.fetchrow("""SELECT u.id, u.name, u.sleeper_username, u.is_admin, s.expires_at
                               FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = $1""", th)
    if not row or row["expires_at"] < t:
        _session_cache.pop(th, None)
        return None
    # slide the expiry forward at most once a day
    if row["expires_at"] - t < (SESSION_DAYS - 1) * 86400:
        await DB.execute("UPDATE sessions SET expires_at = $1, last_seen = $2 WHERE token_hash = $3", t + SESSION_DAYS * 86400, t, th)
        await DB.execute("UPDATE users SET last_seen = $1 WHERE id = $2", t, row["id"])
    user = {k: row[k] for k in ("id", "name", "sleeper_username", "is_admin")}
    if len(_session_cache) > 5000:
        _session_cache.clear()
    _session_cache[th] = (t + 60, user)
    return user


def _forget_cached(user_id: int):
    for k in [k for k, v in _session_cache.items() if v[1]["id"] == user_id]:
        _session_cache.pop(k, None)


async def _require_user(request: Request):
    _need_db()
    u = await session_user(request)
    if not u:
        raise HTTPException(status_code=401, detail="Sign in first.")
    return u


async def _save_challenge(challenge: bytes, kind: str, user_id=None, data=None) -> str:
    cid = secrets.token_urlsafe(16)
    t = now()
    await DB.execute("DELETE FROM auth_challenges WHERE expires_at < $1", t)
    await DB.execute("INSERT INTO auth_challenges (id, challenge, kind, user_id, data, expires_at) VALUES ($1, $2, $3, $4, $5, $6)",
                     cid, challenge, kind, user_id, json.dumps(data or {}), t + CHALLENGE_SECONDS)
    return cid


async def _take_challenge(cid: str, kind: str):
    row = await DB.fetchrow("DELETE FROM auth_challenges WHERE id = $1 RETURNING challenge, kind, user_id, data, expires_at", cid or "")
    if not row or row["kind"] != kind or row["expires_at"] < now():
        raise HTTPException(status_code=400, detail="That sign-in attempt expired. Try again.")
    row["data"] = json.loads(row["data"] or "{}")
    return row


def _recovery_codes(n=10):
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return ["-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3)) for _ in range(n)]


def _norm_code(c: str) -> str:
    return "".join(ch for ch in (c or "").upper() if ch.isalnum())


async def _store_recovery(tx, user_id: int) -> list:
    codes = _recovery_codes()
    t = now()
    await tx.execute("DELETE FROM recovery_codes WHERE user_id = $1", user_id)
    for c in codes:
        await tx.execute("INSERT INTO recovery_codes (code_hash, user_id, created_at) VALUES ($1, $2, $3)", _h(_norm_code(c)), user_id, t)
    return codes


def _device_name(request: Request) -> str:
    ua = request.headers.get("user-agent", "")
    for k, v in (("iPad", "iPad"), ("iPhone", "iPhone"), ("Macintosh", "Mac"), ("Android", "Android"), ("Windows", "Windows")):
        if k in ua:
            return v
    return "Device"


# ── status ────────────────────────────────────────────────────────────────────
@router.get("/status")
async def status(request: Request):
    if not DB.enabled:
        return {"accounts": False, "signed_in": True, "user": None}
    _need_db()
    u = await session_user(request)
    has_admin = await DB.fetchval("SELECT EXISTS (SELECT 1 FROM users WHERE is_admin)")
    out = {"accounts": True, "signed_in": bool(u), "user": u and {k: u[k] for k in ("name", "sleeper_username", "is_admin")},
           "setup_needed": not has_admin}
    if u:
        out["passkeys"] = await DB.fetchval("SELECT COUNT(*) FROM credentials WHERE user_id = $1", u["id"])
        out["recovery_left"] = await DB.fetchval("SELECT COUNT(*) FROM recovery_codes WHERE user_id = $1 AND used_at IS NULL", u["id"])
    return out


# ── sign-up ───────────────────────────────────────────────────────────────────
class RegisterStart(BaseModel):
    invite: str
    name: str


@router.post("/register/options")
async def register_options(body: RegisterStart, request: Request):
    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers.structs import AuthenticatorSelectionCriteria, ResidentKeyRequirement, UserVerificationRequirement
    _need_db()
    name = (body.name or "").strip()[:40]
    if not name:
        raise HTTPException(status_code=400, detail="Enter your name.")
    code = (body.invite or "").strip()
    setup_code = os.getenv("SETUP_CODE", "")
    has_admin = await DB.fetchval("SELECT EXISTS (SELECT 1 FROM users WHERE is_admin)")
    as_admin = False
    if setup_code and not has_admin and secrets.compare_digest(_norm_code(code), _norm_code(setup_code)):
        as_admin = True
    else:
        inv = await DB.fetchrow("SELECT code, used_by FROM invites WHERE code = $1", _norm_code(code))
        if not inv or inv["used_by"] is not None:
            raise HTTPException(status_code=400, detail="That invite code isn't valid or was already used.")
    rp_id, _ = _rp(request)
    handle = secrets.token_bytes(32)
    opts = generate_registration_options(
        rp_id=rp_id, rp_name=RP_NAME, user_name=name, user_id=handle, user_display_name=name,
        authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.REQUIRED,
                                                               user_verification=UserVerificationRequirement.PREFERRED))
    cid = await _save_challenge(opts.challenge, "register", data={"invite": _norm_code(code), "name": name, "admin": as_admin, "handle": handle.hex()})
    return {"challenge_id": cid, "options": json.loads(options_to_json(opts))}


class Finish(BaseModel):
    challenge_id: str
    credential: dict


@router.post("/register/verify")
async def register_verify(body: Finish, request: Request, response: Response):
    from webauthn import verify_registration_response
    from webauthn.helpers import bytes_to_base64url
    _need_db()
    ch = await _take_challenge(body.challenge_id, "register")
    rp_id, origin = _rp(request)
    try:
        v = verify_registration_response(credential=body.credential, expected_challenge=ch["challenge"], expected_rp_id=rp_id, expected_origin=origin)
    except Exception as ex:
        raise HTTPException(status_code=400, detail=f"Couldn't verify the passkey: {ex}")
    d, t = ch["data"], now()
    cred_id = bytes_to_base64url(v.credential_id)
    transports = ",".join((body.credential.get("response") or {}).get("transports") or [])
    async with DB.transaction() as tx:
        if d["admin"]:
            if await tx.fetchval("SELECT EXISTS (SELECT 1 FROM users WHERE is_admin)"):
                raise HTTPException(status_code=400, detail="The admin account already exists.")
        else:
            used = await tx.fetchrow("UPDATE invites SET used_at = $1 WHERE code = $2 AND used_by IS NULL RETURNING code", t, d["invite"])
            if not used:
                raise HTTPException(status_code=400, detail="That invite code was just used.")
        uid = await tx.fetchval("INSERT INTO users (name, user_handle, is_admin, created_at, last_seen) VALUES ($1, $2, $3, $4, $4) RETURNING id",
                                d["name"], d["handle"], bool(d["admin"]), t)
        if not d["admin"]:
            await tx.execute("UPDATE invites SET used_by = $1 WHERE code = $2", uid, d["invite"])
        await tx.execute("INSERT INTO credentials (id, user_id, public_key, sign_count, transports, device, created_at) VALUES ($1, $2, $3, $4, $5, $6, $7)",
                         cred_id, uid, v.credential_public_key, v.sign_count, transports, _device_name(request), t)
        codes = await _store_recovery(tx, uid)
    await _new_session(response, uid)
    return {"ok": True, "recovery_codes": codes, "admin": bool(d["admin"])}


# ── sign-in ───────────────────────────────────────────────────────────────────
@router.post("/login/options")
async def login_options(request: Request):
    from webauthn import generate_authentication_options, options_to_json
    from webauthn.helpers.structs import UserVerificationRequirement
    _need_db()
    rp_id, _ = _rp(request)
    opts = generate_authentication_options(rp_id=rp_id, user_verification=UserVerificationRequirement.PREFERRED)
    cid = await _save_challenge(opts.challenge, "login")
    return {"challenge_id": cid, "options": json.loads(options_to_json(opts))}


@router.post("/login/verify")
async def login_verify(body: Finish, request: Request, response: Response):
    from webauthn import verify_authentication_response
    _need_db()
    ch = await _take_challenge(body.challenge_id, "login")
    cred_id = body.credential.get("rawId") or body.credential.get("id") or ""
    row = await DB.fetchrow("SELECT id, user_id, public_key, sign_count FROM credentials WHERE id = $1", cred_id)
    if not row:
        raise HTTPException(status_code=400, detail="This passkey isn't registered here. Create an account or use a recovery code.")
    rp_id, origin = _rp(request)
    try:
        v = verify_authentication_response(credential=body.credential, expected_challenge=ch["challenge"], expected_rp_id=rp_id,
                                           expected_origin=origin, credential_public_key=bytes(row["public_key"]),
                                           credential_current_sign_count=row["sign_count"])
    except Exception as ex:
        raise HTTPException(status_code=400, detail=f"Couldn't verify the passkey: {ex}")
    await DB.execute("UPDATE credentials SET sign_count = $1, last_used = $2 WHERE id = $3", v.new_sign_count, now(), row["id"])
    await _new_session(response, row["user_id"])
    return {"ok": True}


class Recover(BaseModel):
    code: str


@router.post("/recover")
async def recover(body: Recover, request: Request, response: Response):
    _need_db()
    row = await DB.fetchrow("UPDATE recovery_codes SET used_at = $1 WHERE code_hash = $2 AND used_at IS NULL RETURNING user_id",
                            now(), _h(_norm_code(body.code)))
    if not row:
        raise HTTPException(status_code=400, detail="That recovery code isn't valid or was already used.")
    await _new_session(response, row["user_id"])
    return {"ok": True}


# ── add a passkey on another device (signed in) ───────────────────────────────
@router.post("/passkeys/options")
async def passkey_options(request: Request):
    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers import base64url_to_bytes
    from webauthn.helpers.structs import AuthenticatorSelectionCriteria, ResidentKeyRequirement, UserVerificationRequirement, PublicKeyCredentialDescriptor
    u = await _require_user(request)
    rp_id, _ = _rp(request)
    urow = await DB.fetchrow("SELECT user_handle FROM users WHERE id = $1", u["id"])
    creds = await DB.fetch("SELECT id FROM credentials WHERE user_id = $1", u["id"])
    opts = generate_registration_options(
        rp_id=rp_id, rp_name=RP_NAME, user_name=u["name"], user_id=bytes.fromhex(urow["user_handle"]), user_display_name=u["name"],
        exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(c["id"])) for c in creds],
        authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.REQUIRED,
                                                               user_verification=UserVerificationRequirement.PREFERRED))
    cid = await _save_challenge(opts.challenge, "add", user_id=u["id"])
    return {"challenge_id": cid, "options": json.loads(options_to_json(opts))}


@router.post("/passkeys/verify")
async def passkey_verify(body: Finish, request: Request):
    from webauthn import verify_registration_response
    from webauthn.helpers import bytes_to_base64url
    u = await _require_user(request)
    ch = await _take_challenge(body.challenge_id, "add")
    if ch["user_id"] != u["id"]:
        raise HTTPException(status_code=400, detail="That attempt belongs to another account.")
    rp_id, origin = _rp(request)
    try:
        v = verify_registration_response(credential=body.credential, expected_challenge=ch["challenge"], expected_rp_id=rp_id, expected_origin=origin)
    except Exception as ex:
        raise HTTPException(status_code=400, detail=f"Couldn't verify the passkey: {ex}")
    transports = ",".join((body.credential.get("response") or {}).get("transports") or [])
    await DB.execute("INSERT INTO credentials (id, user_id, public_key, sign_count, transports, device, created_at) VALUES ($1, $2, $3, $4, $5, $6, $7) ON CONFLICT (id) DO NOTHING",
                     bytes_to_base64url(v.credential_id), u["id"], v.credential_public_key, v.sign_count, transports, _device_name(request), now())
    return {"ok": True}


@router.post("/recovery/new")
async def new_recovery(request: Request):
    u = await _require_user(request)
    async with DB.transaction() as tx:
        codes = await _store_recovery(tx, u["id"])
    return {"recovery_codes": codes}


@router.post("/logout")
async def logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE)
    if token and DB.pool is not None:
        await DB.execute("DELETE FROM sessions WHERE token_hash = $1", _h(token))
        _session_cache.pop(_h(token), None)
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


class MeUpdate(BaseModel):
    name: str | None = None
    sleeper_username: str | None = None


@router.post("/me")
async def update_me(body: MeUpdate, request: Request):
    u = await _require_user(request)
    if body.name is not None and body.name.strip():
        await DB.execute("UPDATE users SET name = $1 WHERE id = $2", body.name.strip()[:40], u["id"])
    if body.sleeper_username is not None:
        await DB.execute("UPDATE users SET sleeper_username = $1 WHERE id = $2", body.sleeper_username.strip()[:40] or None, u["id"])
    _forget_cached(u["id"])
    return {"ok": True}


# ── invites (admin) ───────────────────────────────────────────────────────────
class InviteNew(BaseModel):
    note: str | None = None


@router.get("/invites")
async def list_invites(request: Request):
    u = await _require_user(request)
    if not u["is_admin"]:
        raise HTTPException(status_code=403, detail="Only the admin can manage invites.")
    rows = await DB.fetch("""SELECT i.code, i.note, i.created_at, i.used_at, x.name AS used_by_name
                             FROM invites i LEFT JOIN users x ON x.id = i.used_by ORDER BY i.created_at DESC LIMIT 100""")
    users = await DB.fetchval("SELECT COUNT(*) FROM users")
    return {"invites": [{**r, "code": _pretty(r["code"])} for r in rows], "users": users}


def _pretty(c: str) -> str:
    return "-".join(c[i:i + 4] for i in range(0, len(c), 4))


@router.post("/invites")
async def create_invite(body: InviteNew, request: Request):
    u = await _require_user(request)
    if not u["is_admin"]:
        raise HTTPException(status_code=403, detail="Only the admin can manage invites.")
    code = _norm_code("".join(_recovery_codes(1)))
    await DB.execute("INSERT INTO invites (code, created_by, note, created_at) VALUES ($1, $2, $3, $4)", code, u["id"], (body.note or "").strip()[:60] or None, now())
    return {"code": _pretty(code)}


@router.post("/invites/delete")
async def delete_invite(body: Recover, request: Request):
    u = await _require_user(request)
    if not u["is_admin"]:
        raise HTTPException(status_code=403, detail="Only the admin can manage invites.")
    await DB.execute("DELETE FROM invites WHERE code = $1 AND used_by IS NULL", _norm_code(body.code))
    return {"ok": True}
