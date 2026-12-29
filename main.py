import asyncio
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pathlib import Path
import os
import re

from routers.analysis import router as analysis_router
from routers.auth import router as auth_router, session_user
from routers.sync import router as sync_router
from routers.titles import router as titles_router, trophy_loop
from services.db import DB

# Version is set once, in frontend/index.html (<meta name="app-version">)
_m = re.search(r'name="app-version" content="([^"]+)"', (Path(__file__).parent / "frontend" / "index.html").read_text())
APP_VERSION = _m.group(1) if _m else "dev"

app = FastAPI(title="Fantasy Football Manager", version=APP_VERSION)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(analysis_router)
app.include_router(auth_router)
app.include_router(sync_router)
app.include_router(titles_router)


@app.on_event("startup")
async def _startup():
    if DB.enabled:
        await DB.connect()
        app.state.trophy_task = asyncio.create_task(trophy_loop())   # past-season champions, nightly at ~4 AM ET
    else:
        print("WARNING: DATABASE_URL not set — accounts are off and the API is open (local/dev mode).")


@app.on_event("shutdown")
async def _shutdown():
    await DB.close()


# Everything under /api needs a signed-in account (when the database is connected).
# /auth (sign-in itself), /health, the page and its static files stay open.
@app.middleware("http")
async def require_sign_in(request: Request, call_next):
    if DB.enabled and request.url.path.startswith("/api/"):
        try:
            user = await session_user(request)
        except Exception:
            user = None
        if not user:
            return JSONResponse({"detail": "Sign in first."}, status_code=401)
        request.state.user = user
    return await call_next(request)

@app.get("/health")
async def health():
    return {"status": "ok", "version": APP_VERSION}

FRONTEND = Path(__file__).parent / "frontend"

# CSS, JS, icons and manifest live in frontend/ and are served under /static/...
app.mount("/static", StaticFiles(directory=FRONTEND), name="static")

@app.get("/", response_class=HTMLResponse)
async def serve_frontend():
    # no-cache so a new deploy is picked up right away; the files it loads carry a ?v= version tag
    return HTMLResponse(content=(FRONTEND / "index.html").read_text(),
                        headers={"Cache-Control": "no-cache"})
