"""Championships: which leagues you won this season, which past seasons you won, and whether you're in a final now.

- This season: the winners bracket's title game (Sleeper marks it p=1). If Sleeper hasn't recorded the result yet,
  it's decided from the playoff weeks' scores once those weeks are over (same rule as the Playoff tracker).
- Past seasons: each league links to last year's league (previous_league_id). For every finished season the
  champion's owner ids are saved once in the database (league_finals) — finished brackets never change, so each
  past season costs Sleeper calls only the first time anyone looks. That walk runs in the background; the app
  shows what's known and asks again until it's done.
- Titles count only when you owned the winning team (owner or co-owner), not a team you took over later.
"""
import asyncio
import json
import time
from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel

from routers.analysis import _bracket_fill, _bracket_resolver, _ET
from services.db import DB
from services.sleeper_client import (BASE_URL, _get, get_bracket, get_matchups, get_rosters, get_schedule,
                                     get_user_context)

router = APIRouter(prefix="/api")


class TitlesRequest(BaseModel):
    username: str


# ── storage for finished past seasons (database, or memory when running without one) ──
_mem_finals: dict = {}


async def _finals_get(ids: list) -> dict:
    if not ids:
        return {}
    if DB.pool is not None:
        rows = await DB.fetch("SELECT league_id, season, previous_league_id, champion_owners FROM league_finals WHERE league_id = ANY($1::text[])", ids)
        return {r["league_id"]: {**r, "champion_owners": json.loads(r["champion_owners"] or "[]")} for r in rows}
    return {i: _mem_finals[i] for i in ids if i in _mem_finals}


async def _finals_put(row: dict):
    if DB.pool is not None:
        await DB.execute("""INSERT INTO league_finals (league_id, season, previous_league_id, champion_owners, checked_at)
                            VALUES ($1, $2, $3, $4, $5) ON CONFLICT (league_id) DO NOTHING""",
                         row["league_id"], row["season"], row["previous_league_id"], json.dumps(row["champion_owners"]), int(time.time()))
    else:
        _mem_finals[row["league_id"]] = row


def _prev_id(lg: dict):
    p = str(lg.get("previous_league_id") or "")
    return p if p and p != "0" else None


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


def _owners(roster: dict) -> list:
    return [x for x in [roster.get("owner_id"), *(roster.get("co_owners") or [])] if x]


def _round_scores(bk, st, start, by_week):
    """{m: {roster_id: points}} for bracket games whose weeks are all finished (two-week rounds add up)."""
    rtype = int(st.get("playoff_round_type") or 0)
    rounds = max((g.get("r") or 0) for g in bk) if bk else 0
    out = {}
    for g in bk or []:
        rr = g.get("r") or 1
        if rtype == 2:
            wks = [start + (rr - 1) * 2, start + (rr - 1) * 2 + 1]
        elif rtype == 1 and rr == rounds:
            wks = [start + rr - 1, start + rr]
        else:
            wks = [start + rr - 1]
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


# ── past seasons: walk back through previous_league_id, saving each finished season once ──
_walks: dict = {}          # username → running task


async def _season_final(league_id: str):
    """Look one past league up on Sleeper: its season, its previous league, and its champion's owners."""
    try:
        lg = await _get(f"{BASE_URL}/league/{league_id}")
    except Exception:
        return None
    if not isinstance(lg, dict) or not lg.get("league_id"):
        return None
    row = {"league_id": league_id, "season": str(lg.get("season") or ""), "previous_league_id": _prev_id(lg), "champion_owners": []}
    if lg.get("status") != "complete":
        return {**row, "_unfinished": True}
    bk, rosters = await asyncio.gather(get_bracket(league_id, "winners"), get_rosters(league_id))
    g = _title_game(_bracket_fill(bk))
    if g and g.get("w") is not None:
        champ = next((r for r in rosters if r.get("roster_id") == g["w"]), None)
        row["champion_owners"] = _owners(champ) if champ else []
    return row


async def _walk(leagues: list):
    """Fill league_finals for every past season of these leagues (up to 15 seasons back)."""
    frontier = [p for p in (_prev_id(lg) for lg in leagues) if p]
    seen = set()
    for _depth in range(15):
        frontier = [f for f in frontier if f not in seen]
        if not frontier:
            return
        seen.update(frontier)
        known = await _finals_get(frontier)
        todo = [f for f in frontier if f not in known]
        fetched = await asyncio.gather(*[_season_final(f) for f in todo])
        nxt = [k["previous_league_id"] for k in known.values() if k.get("previous_league_id")]
        for row in fetched:
            if not row:
                continue
            if not row.pop("_unfinished", False):
                await _finals_put(row)
            if row.get("previous_league_id"):
                nxt.append(row["previous_league_id"])
        frontier = nxt


async def _history(leagues: list) -> tuple[dict, bool]:
    """{current league_id: [(season, champion owner ids)]} from what's saved, and whether anything is missing."""
    out, missing = {}, False
    chains = {lg["league_id"]: _prev_id(lg) for lg in leagues}
    rows_cache: dict = {}
    for _depth in range(15):
        ids = [p for p in chains.values() if p and p not in rows_cache]
        if not ids:
            break
        rows_cache.update(await _finals_get(ids))
        nxt = {}
        for cur, p in chains.items():
            if not p:
                continue
            row = rows_cache.get(p)
            if not row:
                missing = True
                continue
            out.setdefault(cur, []).append((row["season"], row["champion_owners"]))
            if row.get("previous_league_id"):
                nxt[cur] = row["previous_league_id"]
        chains = nxt
    return out, missing


@router.post("/analysis/titles")
async def get_titles(req: TitlesRequest):
    """Per league: champion this season? · in the title game right now? · every season you won."""
    user, nfl_state, season, current_week, leagues, _players = await get_user_context(req.username, warm=False)
    me_id = user["user_id"]
    week_over = await _week_over(season, current_week)

    async def this_season(lg):
        lid = lg["league_id"]
        st = lg.get("settings") or {}
        start = int(st.get("playoff_week_start") or 0)
        if not start or current_week < start and lg.get("status") != "complete":
            return lid, None, None
        bk, rosters = await asyncio.gather(get_bracket(lid, "winners"), get_rosters(lid))
        if not bk:
            return lid, None, None
        my = next((r for r in rosters if me_id in _owners(r)), None)
        me = my and my.get("roster_id")
        bk = _bracket_fill(bk)
        g = _title_game(bk)
        if not g or me is None:
            return lid, None, None
        scores = {}
        if g.get("w") is None:
            last = current_week if week_over else current_week - 1
            weeks = [w for w in range(start, min(last, 18) + 1)]
            mus = await asyncio.gather(*[get_matchups(lid, w) for w in weeks])
            scores = _round_scores(bk, st, start, dict(zip(weeks, mus)))
        R = _bracket_resolver(bk, scores)
        winner, _loser = R["outcome"](g.get("m"))
        if winner is not None:
            return lid, winner == me, None
        a, b = R["teams"](g)
        return lid, False, ("final" if me in (a, b) else None)

    now_rows, (hist, missing) = await asyncio.gather(asyncio.gather(*[this_season(lg) for lg in leagues]), _history(leagues))
    pending = False
    if missing:
        t = _walks.get(req.username.lower())
        if not t or t.done():
            _walks[req.username.lower()] = asyncio.create_task(_walk(leagues))
        pending = True

    out = {}
    names = {lg["league_id"]: lg.get("name") for lg in leagues}
    for lid, champ, live in now_rows:
        seasons = sorted({s for s, owners in hist.get(lid, []) if me_id in owners}, reverse=True)
        if champ:
            seasons = [season] + [s for s in seasons if s != season]
        if champ or live or seasons:
            out[lid] = {"league": names.get(lid), "champion": bool(champ), "live": live, "titles": seasons}
    return {"season": season, "leagues": out, "pending": pending}
