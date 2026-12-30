"""Championships and the trophy case.

- This season (live, cheap): each league's title game in the winners bracket (Sleeper marks it p=1). If Sleeper
  hasn't recorded the result yet, it's decided from the playoff weeks' scores once those weeks are over.
  Gives the crown on cards and the IN FINAL tag.
- Past seasons (overnight only): at about 4 AM Eastern the server goes through every finished season of every
  league each account's Sleeper user was in (Sleeper lists a user's leagues by season, so leagues you've since
  left count too) and saves each season's champion once in league_finals. It runs in a slow lane (2 requests at
  a time, ~100 a minute) and never during a page load. Finished seasons never change, so each is looked up once.
- Reading past titles (league page shelf, Trophies tab) is database-only: no Sleeper calls.
- A title counts only when you owned or co-owned the winning team that season.
"""
import asyncio
import json
import time
from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from routers.analysis import _bracket_fill, _bracket_resolver, _ET
from services.db import DB
from services.sleeper_client import (get_bracket, get_league_users, get_leagues, get_matchups, get_rosters, get_schedule,
                                     get_user, get_user_context)

router = APIRouter(prefix="/api")

FIRST_SEASON = 2017          # Sleeper's first fantasy football season
JOB = "trophies"


class TitlesRequest(BaseModel):
    username: str


def _prev_id(lg: dict):
    p = str(lg.get("previous_league_id") or "")
    return p if p and p != "0" else None


def _owners(roster: dict) -> list:
    return [x for x in [roster.get("owner_id"), *(roster.get("co_owners") or [])] if x]


def _team_name(users: list, owner_ids: list):
    """The team's name in that league (Sleeper's team name, or the manager's display name when none is set)."""
    for oid in owner_ids or []:
        u = next((x for x in users or [] if x.get("user_id") == oid), None)
        if u:
            return ((u.get("metadata") or {}).get("team_name") or u.get("display_name") or "").strip() or None
    return None


def _record(roster: dict) -> dict:
    s = roster.get("settings") or {}
    pts = float(s.get("fpts") or 0) + float(s.get("fpts_decimal") or 0) / 100
    return {"wins": int(s.get("wins") or 0), "losses": int(s.get("losses") or 0), "ties": int(s.get("ties") or 0), "fpts": round(pts, 2)}


def _title_game(bk: list):
    """The championship game: Sleeper marks it p=1; older brackets may not, then it's the last round's first game."""
    if not bk:
        return None
    g = next((g for g in bk if g.get("p") == 1), None)
    if g:
        return g
    last = max((g.get("r") or 0) for g in bk)
    main = sorted([g for g in bk if (g.get("r") or 0) == last and not g.get("p")], key=lambda g: g.get("m") or 0)
    return main[0] if main else None


def _game_weeks(bk, st, start, g, rounds=None):
    """The NFL week(s) a bracket game is played in (two-week rounds, or a two-week final)."""
    rtype = int(st.get("playoff_round_type") or 0)
    rounds = rounds or (max((x.get("r") or 0) for x in bk) if bk else 0)
    rr = g.get("r") or 1
    if rtype == 2:
        return [start + (rr - 1) * 2, start + (rr - 1) * 2 + 1]
    if rtype == 1 and rr == rounds:
        return [start + rr - 1, start + rr]
    return [start + rr - 1]


def _round_scores(bk, st, start, by_week, rounds=None):
    """{m: {roster_id: points}} for bracket games whose weeks are all finished (two-week rounds add up)."""
    rounds = rounds or (max((g.get("r") or 0) for g in bk) if bk else 0)
    out = {}
    for g in bk or []:
        wks = _game_weeks(bk, st, start, g, rounds)
        if not all(w in by_week for w in wks):
            continue
        pts = {}
        for w in wks:
            for m in by_week[w] or []:
                pts[m.get("roster_id")] = pts.get(m.get("roster_id"), 0) + float(m.get("custom_points") or m.get("points") or 0)
        out[g.get("m")] = pts
    return out


async def _week_over(season, week) -> bool:
    """Every NFL game of the week is final (schedule says complete, or the last game day has passed)."""
    games = await get_schedule(season, week)
    if not games:
        return False
    if all((g.get("status") or "").lower() == "complete" for g in games):
        return True
    today = datetime.now(_ET).date().isoformat()
    return max(str(g.get("date") or "")[:10] for g in games) < today


_season_cache: dict = {}      # username → (expires, result)


async def _this_season(username: str):
    """Cached 10 minutes per user (crowns + Trophies share it)."""
    k = username.strip().lower()
    hit = _season_cache.get(k)
    if hit and hit[0] > time.time():
        return hit[1]
    res = await _this_season_calc(username)
    if len(_season_cache) > 500:
        _season_cache.clear()
    _season_cache[k] = (time.time() + 600, res)
    return res


async def _this_season_calc(username: str):
    """[(league, my roster or None, champion? True/False/None, live 'final'|None)] for this season's leagues."""
    user, nfl_state, season, current_week, leagues, _players = await get_user_context(username, warm=False)
    me_id = user["user_id"]
    week_over = await _week_over(season, current_week)

    async def one(lg):
        lid = lg["league_id"]
        st = lg.get("settings") or {}
        start = int(st.get("playoff_week_start") or 0)
        if not start or (current_week < start and lg.get("status") != "complete"):
            return lg, None, None, None          # playoffs haven't started: nothing to fetch
        bk, rosters = await asyncio.gather(get_bracket(lid, "winners"), get_rosters(lid))
        my = next((r for r in rosters if me_id in _owners(r)), None)
        if not bk or not my:
            return lg, my, None, None
        me = my.get("roster_id")
        bk = _bracket_fill(bk)
        g = _title_game(bk)
        if not g:
            return lg, my, None, None
        scores = {}
        if g.get("w") is None:
            # Sleeper hasn't recorded the final yet. Only if I could be in it, fetch just the title game's week(s),
            # and only once they're over — earlier rounds are already recorded by the time the final is played.
            R0 = _bracket_resolver(bk)
            if not (R0["could_be"](g.get("t1"), g.get("t1_from"), me) or R0["could_be"](g.get("t2"), g.get("t2_from"), me)):
                return lg, my, False, None
            last = current_week if week_over else current_week - 1
            weeks = [w for w in _game_weeks(bk, st, start, g) if w <= last]
            if weeks and len(weeks) == len(_game_weeks(bk, st, start, g)):
                mus = await asyncio.gather(*[get_matchups(lid, w) for w in weeks])
                scores = _round_scores([g], st, start, dict(zip(weeks, mus)), rounds=max((x.get("r") or 0) for x in bk))
        R = _bracket_resolver(bk, scores)
        winner, _ = R["outcome"](g.get("m"))
        if winner is not None:
            return lg, my, winner == me, None
        a, b = R["teams"](g)
        return lg, my, False, ("final" if me in (a, b) else None)

    return user, season, await asyncio.gather(*[one(lg) for lg in leagues])


# ── saved seasons ─────────────────────────────────────────────────────────────
async def _finals_get(ids: list) -> dict:
    if not ids or DB.pool is None:
        return {}
    rows = await DB.fetch("SELECT * FROM league_finals WHERE league_id = ANY($1::text[])", ids)
    return {r["league_id"]: {**r, "champion_owners": json.loads(r["champion_owners"] or "[]")} for r in rows}


async def _history(leagues: list) -> dict:
    """{current league_id: [(season, champion owner ids)]}, following previous_league_id through saved seasons."""
    out = {}
    chains = {lg["league_id"]: _prev_id(lg) for lg in leagues}
    seen: dict = {}
    for _depth in range(15):
        ids = [p for p in chains.values() if p and p not in seen]
        if ids:
            seen.update(await _finals_get(ids))
        nxt = {}
        for cur, p in chains.items():
            row = seen.get(p) if p else None
            if not row:
                continue
            out.setdefault(cur, []).append((row["season"], row["champion_owners"]))
            if row.get("previous_league_id"):
                nxt[cur] = row["previous_league_id"]
        chains = nxt
        if not chains:
            break
    return out


@router.post("/analysis/titles")
async def get_titles(req: TitlesRequest):
    """Per league this season: champion? · in the title game now? · plus past seasons won (saved overnight)."""
    user, season, rows = await _this_season(req.username)
    me_id = user["user_id"]
    hist = await _history([lg for lg, *_ in rows]) if DB.pool is not None else {}
    out = {}
    for lg, _my, champ, live in rows:
        lid = lg["league_id"]
        seasons = sorted({s for s, owners in hist.get(lid, []) if me_id in owners}, reverse=True)
        if champ:
            seasons = [season] + [s for s in seasons if s != season]
        if champ or live or seasons:
            out[lid] = {"league": lg.get("name"), "champion": bool(champ), "live": live, "titles": seasons}
    return {"season": season, "leagues": out, "pending": False}


@router.post("/analysis/trophies")
async def get_trophies(req: TitlesRequest):
    """Every championship you've won on Sleeper, newest first, with that season's record."""
    user, season, rows = await _this_season(req.username)
    me_id = user["user_id"]
    trophies = {}
    if DB.pool is not None:
        saved = await DB.fetch("SELECT * FROM league_finals WHERE champion_owners LIKE $1", f'%"{me_id}"%')
        for r in saved:
            if me_id in json.loads(r["champion_owners"] or "[]"):
                trophies[r["league_id"]] = {"league_id": r["league_id"], "season": r["season"], "league": r.get("name") or "League",
                                            "avatar": r.get("avatar"), "wins": r.get("wins"), "losses": r.get("losses"),
                                            "ties": r.get("ties"), "fpts": r.get("fpts"), "team": r.get("team_name"), "current": False}
    champs = [(lg, my) for lg, my, champ, _live in rows if champ and my]
    users = await asyncio.gather(*[get_league_users(lg["league_id"]) for lg, _ in champs])
    for (lg, my), us in zip(champs, users):
        trophies[lg["league_id"]] = {"league_id": lg["league_id"], "season": season, "league": lg.get("name"),
                                     "avatar": lg.get("avatar"), **_record(my), "team": _team_name(us, _owners(my)), "current": True}
    job = await DB.fetchrow("SELECT last_run, note FROM jobs WHERE name = $1", JOB) if DB.pool is not None else None
    items = sorted(trophies.values(), key=lambda t: (str(t["season"]), t["league"] or ""), reverse=True)
    by_season = {}
    for t in items:
        by_season[t["season"]] = by_season.get(t["season"], 0) + 1
    return {"trophies": items, "total": len(items), "by_season": by_season,
            "last_run": job and job["last_run"], "history_ready": bool(job and job["last_run"]), "next_run_hour": 4,
            "job": _progress, "incomplete": sum(1 for t in items if not t["current"] and t["wins"] is None)}


# ── overnight job ─────────────────────────────────────────────────────────────
class _SlowLane:
    """At most 2 Sleeper requests at a time and ~100 a minute, so the overnight job never crowds anyone out."""
    def __init__(self, at_once=2, gap=0.6):
        self.sem = asyncio.Semaphore(at_once)
        self.gap = gap
        self.lock = asyncio.Lock()
        self.last = 0.0

    async def run(self, coro_fn, *args):
        async with self.sem:
            async with self.lock:
                wait = self.last + self.gap - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                self.last = time.monotonic()
            return await coro_fn(*args)


async def _save_final(lg: dict, slow: _SlowLane):
    lid = lg["league_id"]
    bk = await slow.run(get_bracket, lid, "winners")
    rosters = await slow.run(get_rosters, lid)
    users = await slow.run(get_league_users, lid)
    g = _title_game(_bracket_fill(bk))
    champ = next((r for r in rosters if g and g.get("w") is not None and r.get("roster_id") == g["w"]), None)
    rec = _record(champ) if champ else {"wins": None, "losses": None, "ties": None, "fpts": None}
    team = _team_name(users, _owners(champ)) if champ else None
    await DB.execute("""INSERT INTO league_finals (league_id, season, previous_league_id, champion_owners, checked_at, name, avatar, wins, losses, ties, fpts, team_name)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                        ON CONFLICT (league_id) DO UPDATE SET season = EXCLUDED.season, previous_league_id = EXCLUDED.previous_league_id,
                          champion_owners = EXCLUDED.champion_owners, checked_at = EXCLUDED.checked_at, name = EXCLUDED.name,
                          avatar = EXCLUDED.avatar, wins = EXCLUDED.wins, losses = EXCLUDED.losses, ties = EXCLUDED.ties, fpts = EXCLUDED.fpts,
                          team_name = EXCLUDED.team_name""",
                     lid, str(lg.get("season") or ""), _prev_id(lg), json.dumps(_owners(champ) if champ else []), int(time.time()),
                     lg.get("name"), lg.get("avatar"), rec["wins"], rec["losses"], rec["ties"], rec["fpts"], team)


async def fill_user(username: str, slow: _SlowLane, current_season: int) -> int:
    """Save every finished season of every league this Sleeper user was in. Returns how many seasons were added."""
    user = await slow.run(get_user, username)
    uid = user.get("user_id")
    if not uid:
        return 0
    added = 0
    for yr in range(current_season, FIRST_SEASON - 1, -1):
        _progress["season"] = yr
        leagues = await slow.run(get_leagues, uid, str(yr))
        done = [lg for lg in leagues if lg.get("status") == "complete"]
        if not done:
            continue
        known = await DB.fetch("""SELECT league_id FROM league_finals WHERE league_id = ANY($1::text[]) AND name IS NOT NULL
                                  AND (team_name IS NOT NULL OR champion_owners IS NULL OR champion_owners = '[]')""",
                               [lg["league_id"] for lg in done])
        have = {r["league_id"] for r in known}
        for lg in done:
            if lg["league_id"] in have:
                continue
            try:
                await _save_final(lg, slow)
                added += 1
                _progress["added"] += 1
            except Exception as ex:
                print(f"trophies: {lg.get('league_id')} skipped: {ex}")
    return added


_progress = {"running": False, "started": None, "accounts": 0, "account": 0, "season": None, "added": 0, "finished": None, "note": None}


async def run_trophy_job():
    if DB.pool is None or _progress["running"]:
        return
    _progress.update(running=True, started=int(time.time()), account=0, season=None, added=0, finished=None, note=None)
    try:
        await _run_trophy_job()
    finally:
        _progress.update(running=False, finished=int(time.time()))


async def _run_trophy_job():
    slow = _SlowLane()
    names = [r["sleeper_username"] for r in await DB.fetch("SELECT DISTINCT sleeper_username FROM users WHERE sleeper_username IS NOT NULL")]
    season = int(datetime.now(_ET).year if datetime.now(_ET).month >= 8 else datetime.now(_ET).year - 1)
    total, started = 0, time.time()
    _progress["accounts"] = len(names)
    for i, n in enumerate(names, 1):
        _progress["account"] = i
        try:
            total += await fill_user(n, slow, season)
        except Exception as ex:
            print(f"trophies: {n} failed: {ex}")
    note = f"{len(names)} accounts, {total} seasons added in {int(time.time() - started)}s"
    await DB.execute("INSERT INTO jobs (name, last_run, note) VALUES ($1, $2, $3) ON CONFLICT (name) DO UPDATE SET last_run = EXCLUDED.last_run, note = EXCLUDED.note",
                     JOB, int(time.time()), note)
    _progress["note"] = note
    print(f"trophies: {note}")


async def trophy_loop():
    """Runs the job every day at about 4 AM Eastern."""
    while True:
        now = datetime.now(_ET)
        nxt = now.replace(hour=4, minute=0, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        await asyncio.sleep((nxt - now).total_seconds())
        try:
            await run_trophy_job()
        except Exception as ex:
            print(f"trophies: job failed: {ex}")


_manual = {"task": None}


@router.post("/admin/trophies/run")
async def run_now(request: Request):
    """Admin only: start the overnight job now (still in the slow lane)."""
    u = getattr(request.state, "user", None)
    if not u or not u.get("is_admin"):
        raise HTTPException(status_code=403, detail="Admin only.")
    if _progress["running"]:
        return {"started": False, "job": _progress}
    _manual["task"] = asyncio.create_task(run_trophy_job())
    await asyncio.sleep(0)
    return {"started": True, "job": _progress}


@router.get("/admin/trophies/status")
async def job_status(request: Request):
    return {"job": _progress}
