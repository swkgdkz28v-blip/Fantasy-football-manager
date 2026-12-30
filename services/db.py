"""Database access (Postgres on Railway via asyncpg).

Small on purpose: fetch/fetchrow/execute with $1-style parameters, rows come back as dicts.
Tables are created at startup (CREATE TABLE IF NOT EXISTS), so a fresh database needs no setup.
Times are stored as epoch seconds (BIGINT) and compared in Python, which keeps the SQL plain.
When DATABASE_URL isn't set (local runs), `DB.enabled` is False and sign-in is switched off.
"""
import os
import time

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS users (
        id BIGSERIAL PRIMARY KEY,
        name TEXT NOT NULL,
        sleeper_username TEXT,
        user_handle TEXT UNIQUE NOT NULL,
        is_admin BOOLEAN NOT NULL DEFAULT FALSE,
        created_at BIGINT NOT NULL,
        last_seen BIGINT
    )""",
    """CREATE TABLE IF NOT EXISTS credentials (
        id TEXT PRIMARY KEY,
        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        public_key BYTEA NOT NULL,
        sign_count BIGINT NOT NULL DEFAULT 0,
        transports TEXT,
        device TEXT,
        created_at BIGINT NOT NULL,
        last_used BIGINT
    )""",
    """CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY,
        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at BIGINT NOT NULL,
        expires_at BIGINT NOT NULL,
        last_seen BIGINT
    )""",
    """CREATE TABLE IF NOT EXISTS invites (
        code TEXT PRIMARY KEY,
        created_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
        note TEXT,
        created_at BIGINT NOT NULL,
        used_by BIGINT REFERENCES users(id) ON DELETE SET NULL,
        used_at BIGINT
    )""",
    """CREATE TABLE IF NOT EXISTS recovery_codes (
        code_hash TEXT PRIMARY KEY,
        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at BIGINT NOT NULL,
        used_at BIGINT
    )""",
    """CREATE TABLE IF NOT EXISTS auth_challenges (
        id TEXT PRIMARY KEY,
        challenge BYTEA NOT NULL,
        kind TEXT NOT NULL,
        user_id BIGINT,
        data TEXT,
        expires_at BIGINT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS user_data (
        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        key TEXT NOT NULL,
        value TEXT,
        updated_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, key)
    )""",
    """CREATE TABLE IF NOT EXISTS league_finals (
        league_id TEXT PRIMARY KEY,
        season TEXT,
        previous_league_id TEXT,
        champion_owners TEXT,
        checked_at BIGINT
    )""",
    "ALTER TABLE league_finals ADD COLUMN IF NOT EXISTS name TEXT",
    "ALTER TABLE league_finals ADD COLUMN IF NOT EXISTS avatar TEXT",
    "ALTER TABLE league_finals ADD COLUMN IF NOT EXISTS wins INT",
    "ALTER TABLE league_finals ADD COLUMN IF NOT EXISTS losses INT",
    "ALTER TABLE league_finals ADD COLUMN IF NOT EXISTS ties INT",
    "ALTER TABLE league_finals ADD COLUMN IF NOT EXISTS fpts DOUBLE PRECISION",
    "ALTER TABLE league_finals ADD COLUMN IF NOT EXISTS team_name TEXT",
    """CREATE TABLE IF NOT EXISTS jobs (
        name TEXT PRIMARY KEY,
        last_run BIGINT,
        note TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS user_data_updated_idx ON user_data(user_id, updated_at)",
    "CREATE INDEX IF NOT EXISTS credentials_user_idx ON credentials(user_id)",
    "CREATE INDEX IF NOT EXISTS sessions_user_idx ON sessions(user_id)",
]


def now() -> int:
    return int(time.time())


class _DB:
    def __init__(self):
        self.pool = None
        self.url = os.getenv("DATABASE_URL")

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    async def connect(self):
        if not self.enabled or self.pool is not None:
            return
        import asyncpg
        self.pool = await asyncpg.create_pool(self.url, min_size=1, max_size=8)
        async with self.pool.acquire() as con:
            for stmt in SCHEMA:
                await con.execute(stmt)

    async def close(self):
        if self.pool is not None:
            await self.pool.close()
            self.pool = None

    async def fetch(self, sql, *args) -> list:
        async with self.pool.acquire() as con:
            return [dict(r) for r in await con.fetch(sql, *args)]

    async def fetchrow(self, sql, *args):
        async with self.pool.acquire() as con:
            r = await con.fetchrow(sql, *args)
            return dict(r) if r is not None else None

    async def fetchval(self, sql, *args):
        async with self.pool.acquire() as con:
            return await con.fetchval(sql, *args)

    async def execute(self, sql, *args):
        async with self.pool.acquire() as con:
            return await con.execute(sql, *args)

    def transaction(self):
        """async with DB.transaction() as tx: await tx.fetchrow(...)  — one connection, all or nothing."""
        return _Tx(self.pool)


class _Tx:
    def __init__(self, pool):
        self.pool, self.con, self.tr = pool, None, None

    async def __aenter__(self):
        self.con = await self.pool.acquire()
        self.tr = self.con.transaction()
        await self.tr.start()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                await self.tr.commit()
            else:
                await self.tr.rollback()
        finally:
            await self.pool.release(self.con)

    async def fetchrow(self, sql, *args):
        r = await self.con.fetchrow(sql, *args)
        return dict(r) if r is not None else None

    async def fetchval(self, sql, *args):
        return await self.con.fetchval(sql, *args)

    async def execute(self, sql, *args):
        return await self.con.execute(sql, *args)


DB = _DB()
