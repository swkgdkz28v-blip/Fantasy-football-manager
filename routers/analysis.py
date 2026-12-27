from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional
import asyncio
import json
import math
import zlib
from datetime import datetime, timezone, timedelta
try:
    from zoneinfo import ZoneInfo
    _ET = ZoneInfo("America/New_York")
except Exception:          # pragma: no cover
    _ET = timezone.utc
from services.sleeper_client import *

router = APIRouter(prefix="/api", tags=["analysis"])

SLOT_ELIGIBILITY = {
    "QB": ["QB"], "RB": ["RB"], "WR": ["WR"], "TE": ["TE"],
    "K": ["K"], "DEF": ["DEF"],
    "FLEX": ["RB", "WR", "TE"],
    "SUPER_FLEX": ["QB", "RB", "WR", "TE"],
    "REC_FLEX": ["WR", "TE"],
    "WRRB_FLEX": ["WR", "RB"],
    "DL": ["DL"], "LB": ["LB"], "DB": ["DB"],
    "IDP_FLEX": ["DL", "LB", "DB"],
}

ALL_POS = ("QB", "RB", "WR", "TE", "K", "DEF", "DL", "LB", "DB")
ALL_POS_SET = set(ALL_POS)
IDP_POS = ("DL", "LB", "DB")


_pos_memo = {"db": None, "m": {}}

def positions_of(item) -> set:
    """Every fantasy position a player (or a pool row with an 'id') can fill — multi-eligible IDPs
    such as DL/LB count for both. Falls back to the row's own position. Remembered per player
    (until the players list is re-downloaded) because lineup and waiver math asks millions of times."""
    if not item:
        return set()
    db = players_cache.get("players") or {}       # single-threaded event loop: no lock needed for a read
    if _pos_memo["db"] is not db:
        _pos_memo["db"], _pos_memo["m"] = db, {}
    iid = item.get("id")
    key = (iid, item.get("position")) if iid is not None else (None, item.get("position"), tuple(item.get("fantasy_positions") or ()))
    hit = _pos_memo["m"].get(key)
    if hit is not None:
        return hit
    p = db.get(str(item.get("id"))) if item.get("id") is not None else None
    fps = (p or {}).get("fantasy_positions") or item.get("fantasy_positions") or []
    out = set(fps)
    if item.get("position"):
        out.add(item["position"])
    out = frozenset(out)
    _pos_memo["m"][key] = out
    return out


_slot_sets = {}

def eligible_for(item, slot) -> bool:
    ss = _slot_sets.get(slot)
    if ss is None:
        ss = _slot_sets[slot] = frozenset(SLOT_ELIGIBILITY.get(slot, [slot]))
    return not positions_of(item).isdisjoint(ss)


def league_positions(league) -> set:
    """Positions this league actually starts (union of what its lineup slots accept)."""
    out = set()
    for sl in league.get("roster_positions") or []:
        if sl not in ("BN", "IR", "TAXI"):
            out |= set(SLOT_ELIGIBILITY.get(sl, [sl]))
    return out

NFL_TEAMS = {"ARI","ATL","BAL","BUF","CAR","CHI","CIN","CLE","DAL","DEN","DET","GB","HOU","IND","JAX","KC","LV","LAC","LAR",
             "MIA","MIN","NE","NO","NYG","NYJ","PHI","PIT","SEA","SF","TB","TEN","WAS"}

async def bye_teams_for(season: str, week: int) -> set:
    """NFL teams on bye this week = teams with no game in Sleeper's schedule feed.
    Falls back to an empty set (so nothing is wrongly flagged) if the feed is unavailable."""
    games = await get_schedule(season, week)
    if not games:
        return set()
    playing = {t for g in games for t in (g.get("home"), g.get("away")) if t}
    return NFL_TEAMS - playing

def is_on_bye(p: dict, byes: set, week: int) -> bool:
    """Schedule-derived byes first; the player DB's bye_week as a fallback when the feed is down."""
    if byes:
        return (p.get("team") or "") in byes
    bw = p.get("bye_week")
    try:
        return bool(bw) and int(bw) == week
    except (TypeError, ValueError):
        return False

def round_weight(r: int) -> float:
    return {1: 10, 2: 5, 3: 2, 4: 1}.get(r, 0.5)

def player_name(p: dict) -> str:
    return f"{p.get('first_name', '')} {p.get('last_name', '')}".strip()

def enrich_player(pid: str, players_db: dict, proj_map: dict, is_starter: bool) -> dict:
    p = players_db.get(str(pid))
    if not p:
        return None
    return {
        "id": str(pid),
        "name": player_name(p),
        "position": p.get("position", "UNK"),
        "team": p.get("team", "FA"),
        "age": p.get("age"),
        "years_exp": p.get("years_exp"),
        "injury_status": p.get("injury_status"),
        "pts": proj_map.get(str(pid), 0),
        "is_starter": is_starter,
    }

# ── REQUEST MODELS ────────────────────────────────────────────────────────────

class UserRequest(BaseModel):
    username: str
    week: Optional[int] = None

class UserLeagueRequest(BaseModel):
    username: str
    league_name: str
    week: Optional[int] = None

class WeekRequest(BaseModel):
    username: str
    week: int

class UserPlayerRequest(BaseModel):
    username: str
    player_name: str
    week: Optional[int] = None

# ── HEALTH ────────────────────────────────────────────────────────────────────

@router.get("/health")
async def health():
    return {"status": "ok"}

# ── ALERTS ────────────────────────────────────────────────────────────────────

@router.post("/alerts/injured-starters")
async def get_injured_starters(req: UserRequest):
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    week = req.week or current_week
    user_id = user["user_id"]
    results = []

    for league in leagues:
        rosters, matchups, league_users = await asyncio.gather(
            get_rosters(league["league_id"]),
            get_matchups(league["league_id"], week),
            get_league_users(league["league_id"])
        )
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        _mu = next((u for u in league_users if u["user_id"] == user_id), None)
        my_team_name = (_mu or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")
        my_matchup = next((m for m in matchups if m["roster_id"] == my_roster["roster_id"]), None)
        starters = my_matchup.get("starters", []) if my_matchup else my_roster.get("starters", [])

        injured = []
        for pid in starters:
            p = players_db.get(str(pid))
            if not p:
                continue
            status = (p.get("injury_status") or "").lower()
            if status in ["out", "ir", "pup", "sus", "na", "doubtful"]:
                injured.append({"id": pid, "name": player_name(p), "position": p.get("position"), "team": p.get("team"), "status": p.get("injury_status")})

        if injured:
            results.append({"league_id": league["league_id"], "league": league["name"], "team": my_team_name, "injured": injured})

    return {"results": results}

@router.post("/alerts/questionable-starters")
async def get_questionable_starters(req: UserRequest):
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    week = req.week or current_week
    user_id = user["user_id"]
    results = []

    for league in leagues:
        rosters, matchups, league_users = await asyncio.gather(
            get_rosters(league["league_id"]),
            get_matchups(league["league_id"], week),
            get_league_users(league["league_id"])
        )
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        _mu = next((u for u in league_users if u["user_id"] == user_id), None)
        my_team_name = (_mu or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")
        my_matchup = next((m for m in matchups if m["roster_id"] == my_roster["roster_id"]), None)
        starters = my_matchup.get("starters", []) if my_matchup else my_roster.get("starters", [])

        questionable = []
        for pid in starters:
            p = players_db.get(str(pid))
            if not p:
                continue
            status = (p.get("injury_status") or "").lower()
            if status == "questionable":            # doubtful is reported with OUT / IR starters
                questionable.append({"id": pid, "name": player_name(p), "position": p.get("position"), "team": p.get("team"), "status": p.get("injury_status")})

        if questionable:
            results.append({"league_id": league["league_id"], "league": league["name"], "team": my_team_name, "questionable": questionable})

    return {"results": results}

@router.post("/alerts/starters-on-bye")
async def get_starters_on_bye(req: UserRequest):
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    week = req.week or current_week
    user_id = user["user_id"]
    byes = await bye_teams_for(season, week)
    results = []

    for league in leagues:
        rosters, matchups, league_users = await asyncio.gather(
            get_rosters(league["league_id"]),
            get_matchups(league["league_id"], week),
            get_league_users(league["league_id"])
        )
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        _mu = next((u for u in league_users if u["user_id"] == user_id), None)
        my_team_name = (_mu or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")
        my_matchup = next((m for m in matchups if m["roster_id"] == my_roster["roster_id"]), None)
        starters = my_matchup.get("starters", []) if my_matchup else my_roster.get("starters", [])

        on_bye = []
        for pid in starters:
            p = players_db.get(str(pid))
            if not p or not pid or str(pid) == "0":
                continue
            if is_on_bye(p, byes, week):
                on_bye.append({"id": pid, "name": player_name(p), "position": p.get("position"), "team": p.get("team")})

        if on_bye:
            results.append({"league_id": league["league_id"], "league": league["name"], "team": my_team_name, "on_bye": on_bye})

    return {"week": week, "bye_teams": sorted(byes), "results": results}

@router.post("/alerts/open-starter-spots")
async def get_open_starter_spots(req: UserRequest):
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    week = req.week or current_week
    user_id = user["user_id"]
    results = []

    for league in leagues:
        rosters, matchups, league_users = await asyncio.gather(
            get_rosters(league["league_id"]),
            get_matchups(league["league_id"], week),
            get_league_users(league["league_id"])
        )
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        _mu = next((u for u in league_users if u["user_id"] == user_id), None)
        my_team_name = (_mu or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")
        my_matchup = next((m for m in matchups if m["roster_id"] == my_roster["roster_id"]), None)
        starters = my_matchup.get("starters", []) if my_matchup else my_roster.get("starters", [])
        open_spots = [i for i, pid in enumerate(starters) if not pid or pid == "0"]
        if open_spots:
            results.append({"league_id": league["league_id"], "league": league["name"], "team": my_team_name, "open_slots": len(open_spots)})

    return {"results": results}

@router.post("/alerts/zero-projection-starters")
async def get_zero_projection_starters(req: UserRequest):
    """Starters projected for 0 points who have not played yet (bye, injured, no team, or no projection)."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    week = req.week or current_week
    user_id = user["user_id"]

    proj_array, stats_array = await asyncio.gather(get_projections(season, week), get_stats(season, week))
    stats_map = build_stats_map(stats_array)
    has_played = lambda pid: stats_map.get(str(pid), {}).get("gp", 0) >= 1

    byes = await bye_teams_for(season, week)
    results = []
    for league in leagues:
        if league.get("status") == "complete":
            continue
        ss = league.get("scoring_settings") or {}
        proj_map = build_proj_map(proj_array, ss)
        starter_slots = [x for x in league.get("roster_positions", []) if x not in ("BN", "IR", "TAXI")]

        rosters, league_users, matchups = await asyncio.gather(
            get_rosters(league["league_id"]), get_league_users(league["league_id"]), get_matchups(league["league_id"], week)
        )
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        my_user = next((u for u in league_users if u["user_id"] == user_id), None)
        my_team_name = (my_user or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")
        my_matchup = next((m for m in matchups if m["roster_id"] == my_roster["roster_id"]), None)
        starters = [str(x) for x in ((my_matchup or my_roster).get("starters") or [])]

        flagged = []
        for i, pid in enumerate(starters):
            if not pid or pid == "0":
                continue
            if has_played(pid):
                continue
            if proj_map.get(pid, 0) > 0:
                continue
            p = players_db.get(pid) or {}
            inj = (p.get("injury_status") or "").upper()
            team = p.get("team")
            if is_on_bye(p, byes, week):
                reason = f"On bye (week {week})"
            elif inj in ("OUT", "IR", "PUP", "SUS", "NA"):
                reason = f"Injury: {inj}"
            elif not team or team == "FA":
                reason = "No NFL team"
            elif inj:
                reason = f"No projection · {inj}"
            else:
                reason = "No projection"
            flagged.append({
                "slot": starter_slots[i] if i < len(starter_slots) else "?",
                "id": pid, "name": player_name(p) or pid, "position": p.get("position", "UNK"),
                "team": team or "FA", "status": reason, "injury_status": p.get("injury_status"),
            })
        if flagged:
            results.append({"league_id": league["league_id"], "league": league["name"], "team": my_team_name, "zero_starters": flagged})

    return {"week": week, "results": results}

@router.post("/alerts/superflex-non-qb")
async def get_superflex_non_qb(req: UserRequest):
    """Leagues where a non-QB is starting in a SUPER_FLEX slot. For each: the player, the best QB you could
    put there instead (bench first, then free agents) with projections, so you can tell a mistake from a
    deliberate start (QB on bye/injured, no QB available)."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    week = req.week or current_week
    user_id = user["user_id"]
    proj_array, stats_array = await asyncio.gather(get_projections(season, week), get_stats(season, week))
    stats_map = build_stats_map(stats_array)
    played = lambda pid: (stats_map.get(str(pid), {}).get("gp") or 0) >= 1
    byes = await bye_teams_for(season, week)
    sf_leagues = [lg for lg in leagues if "SUPER_FLEX" in (lg.get("roster_positions") or []) and lg.get("status") != "complete"]
    fetched = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"]),
                                                    get_matchups(lg["league_id"], week)) for lg in sf_leagues])
    qb_ids = [pid for pid, p in players_db.items() if "QB" in (p.get("fantasy_positions") or [p.get("position")]) and p.get("team")]

    def usable(pid, p):
        inj = (p.get("injury_status") or "").lower()
        return not is_on_bye(p, byes, week) and inj not in ("out", "ir", "pup", "sus", "na", "doubtful") and not played(pid)

    def info(pid, proj_map):
        p = players_db.get(pid) or {}
        inj = (p.get("injury_status") or "")
        note = f"BYE" if is_on_bye(p, byes, week) else inj.upper() if inj else ""
        return {"id": pid, "name": player_name(p) or pid, "position": p.get("position") or "", "team": p.get("team") or "FA",
                "proj": round(proj_map.get(pid, 0), 1), "note": note, "played": played(pid)}

    results, clean = [], []
    for order, (lg, (rosters, league_users, matchups)) in enumerate(zip(sf_leagues, fetched)):
        my = next((r for r in rosters if r.get("owner_id") == user_id), None)
        if not my:
            continue
        proj_map = build_proj_map(proj_array, lg.get("scoring_settings") or {})
        slots = [x for x in lg.get("roster_positions", []) if x not in ("BN", "IR", "TAXI")]
        mm = next((m for m in matchups or [] if m["roster_id"] == my["roster_id"]), None)
        starters = [str(x) for x in ((mm or my).get("starters") or [])]
        name = _team_name(my, league_users, user.get("display_name", ""))
        flagged = []
        for i, pid in enumerate(starters):
            if i >= len(slots) or slots[i] != "SUPER_FLEX" or not pid or pid == "0":
                continue
            p = players_db.get(pid) or {}
            if "QB" in (p.get("fantasy_positions") or [p.get("position")]):
                continue
            flagged.append(info(pid, proj_map))
        if not flagged:
            clean.append({"league": lg["name"], "team": name})
            continue
        start_set = set(starters)
        reserve = set(str(x) for x in (my.get("reserve") or [])) | set(str(x) for x in (my.get("taxi") or []))
        bench_qbs = sorted([info(pid, proj_map) for pid in (str(x) for x in my.get("players") or [])
                            if pid not in start_set and pid not in reserve
                            and "QB" in ((players_db.get(pid) or {}).get("fantasy_positions") or [(players_db.get(pid) or {}).get("position")])],
                           key=lambda x: -x["proj"])
        best_bench = next((q for q in bench_qbs if usable(q["id"], players_db.get(q["id"]) or {})), None)
        rostered = {str(x) for r in rosters for x in (r.get("players") or [])}
        fa = sorted([info(pid, proj_map) for pid in qb_ids if pid not in rostered and usable(pid, players_db.get(pid) or {})
                     and proj_map.get(pid, 0) > 0], key=lambda x: -x["proj"])[:2]
        items = []
        for f in flagged:
            alt = best_bench or (fa[0] if fa else None)
            gain = round(alt["proj"] - f["proj"], 1) if alt else None
            if f["played"]:
                verdict, level = "Already played — locked", "info"
            elif best_bench and gain is not None and gain > 0:
                verdict, level = f"Swap in {best_bench['name']} (+{gain})", "fix"
            elif best_bench:
                verdict, level = f"Bench QB {best_bench['name']} projects {'the same' if gain == 0 else 'less'} — likely intentional", "ok"
            elif fa and gain is not None and gain > 0:
                verdict, level = f"No usable QB on bench — free agent {fa[0]['name']} (+{gain})", "fix"
            else:
                verdict, level = "No usable QB on bench or waivers", "ok"
            items.append({**f, "verdict": verdict, "level": level, "gain": gain})
        results.append({"order": order, "league_id": lg["league_id"], "league": lg["name"], "team": name, "flagged": items,
                        "bench_qbs": bench_qbs[:3], "fa_qbs": fa,
                        "fix": any(x["level"] == "fix" for x in items)})
    return {"week": week,
            "summary": {"superflex_leagues": len(results) + len(clean), "flagged": len(results),
                        "fixable": sum(1 for r in results if r["fix"]), "clean": len(clean)},
            "results": results, "clean": clean,
            "note": "Only leagues with a SUPER_FLEX slot are checked. 'Usable' QB = not on bye, not OUT/IR/Doubtful and hasn't played yet. "
                    "Bench excludes IR and taxi."}

# ── WEEK ANALYSIS ─────────────────────────────────────────────────────────────

@router.post("/analysis/week")
async def get_week_analysis(req: WeekRequest):
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week

    proj_array, stats_array = await asyncio.gather(
        get_projections(season, week),
        get_stats(season, week)
    )
    stats_map = build_stats_map(stats_array)
    results = []

    for league in leagues:
        ss = league.get("scoring_settings") or {}
        proj_map = build_proj_map(proj_array, ss)

        rosters, league_users, matchups = await asyncio.gather(
            get_rosters(league["league_id"]),
            get_league_users(league["league_id"]),
            get_matchups(league["league_id"], week)
        )

        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        my_matchup = next((m for m in matchups if m["roster_id"] == my_roster["roster_id"]), None)
        if not my_matchup:
            continue
        opp_matchup = next((m for m in matchups if m["matchup_id"] == my_matchup["matchup_id"] and m["roster_id"] != my_roster["roster_id"]), None)

        my_pts = my_matchup.get("points", 0)
        opp_pts = opp_matchup.get("points", 0) if opp_matchup else 0
        player_pts = my_matchup.get("players_points") or {}
        opp_player_pts = opp_matchup.get("players_points") or {} if opp_matchup else {}

        roster_lookup = {r["roster_id"]: r for r in rosters}
        user_lookup = {u["user_id"]: u for u in league_users}
        opp_roster = roster_lookup.get(opp_matchup["roster_id"]) if opp_matchup else None
        opp_user = user_lookup.get(opp_roster["owner_id"]) if opp_roster else None
        opp_name = (opp_user or {}).get("metadata", {}).get("team_name") or (opp_user or {}).get("display_name", "Opponent")

        def enrich_starters(starters, pts_map):
            result = []
            for pid in starters:
                if not pid or pid == "0":
                    continue
                p = players_db.get(str(pid))
                if not p:
                    continue
                actual = pts_map.get(str(pid), 0)
                st = stats_map.get(str(pid)) or {}
                result.append({
                    "id": pid,
                    "name": player_name(p),
                    "position": p.get("position"),
                    "team": p.get("team"),
                    "pts": actual,
                    "pass_yd": st.get("pass_yd", 0),
                    "pass_td": st.get("pass_td", 0),
                    "rush_yd": st.get("rush_yd", 0),
                    "rush_td": st.get("rush_td", 0),
                    "rec": st.get("rec", 0),
                    "rec_yd": st.get("rec_yd", 0),
                    "rec_td": st.get("rec_td", 0),
                })
            return sorted(result, key=lambda x: -x["pts"])

        my_starters = enrich_starters(my_matchup.get("starters", []), player_pts)
        opp_starters = enrich_starters(opp_matchup.get("starters", []), opp_player_pts) if opp_matchup else []

        # Optimal lineup
        roster_positions = league.get("roster_positions", [])
        starter_slots = [s for s in roster_positions if s not in ("BN", "IR", "TAXI")]
        taxi_ids = set(my_roster.get("taxi") or [])
        all_players = []
        for pid in (my_roster.get("players") or []):
            if str(pid) in taxi_ids:
                continue
            p = players_db.get(str(pid))
            if not p:
                continue
            pts = player_pts.get(str(pid), proj_map.get(str(pid), 0))
            all_players.append({
                "id": str(pid),
                "name": player_name(p),
                "position": p.get("position", "UNK"),
                "team": p.get("team", ""),
                "pts": pts,
            })
        all_players.sort(key=lambda x: -x.get("pts", 0))

        slots_sorted = sorted(starter_slots, key=lambda s: len(SLOT_ELIGIBILITY.get(s, [s])))
        assigned = set()
        optimal = []
        for slot in slots_sorted:
            eligible = SLOT_ELIGIBILITY.get(slot, [slot])
            best = next((p for p in all_players if eligible_for(p, slot) and p["id"] not in assigned), None)
            if best:
                assigned.add(best["id"])
                optimal.append({"slot": slot, "player": best})

        optimal_pts = round(sum(o["player"]["pts"] for o in optimal), 2)
        gain = round(optimal_pts - my_pts, 2)

        _mu = user_lookup.get(user_id)
        my_team_name = (_mu or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")
        results.append({
            "league": league["name"],
            "team": my_team_name,
            "won": my_pts > opp_pts,
            "tied": my_pts == opp_pts,
            "my_pts": my_pts,
            "opp_pts": opp_pts,
            "opp_name": opp_name,
            "my_starters": my_starters,
            "opp_starters": opp_starters,
            "optimal_pts": optimal_pts,
            "optimal_gain": gain,
            "optimal": optimal,
        })

    return {"week": week, "results": results}

# ── WEEK RECORD ───────────────────────────────────────────────────────────────

async def _none():
    return {}


# ── GAME STATE (shared by Week Record, Closest Games, There's A Chance) ──────

def _clock_for_week(clock, week):
    """ESPN's scoreboard only describes the week it's currently showing. On Mon/Tue it can still show last
    week's finals, so ignore it unless its week matches the week being looked at."""
    if not clock:
        return {}
    w = clock.get("_week")
    if w is not None and int(w) != int(week):
        return {}
    return {k: v for k, v in clock.items() if not k.startswith("_")}


def _game_state_fn(week, week_completed, schedule, clock, stats_map, players_db):
    """Returns state(pid, team, actual) → 'final' | 'live' | 'pre' for one player's NFL game.
    Order of trust: completed week → ESPN clock for this week → Sleeper schedule status → kickoff not reached
    yet (always pre) → the player's own points/stats or a teammate's stats on game day (schedule lag) → pre."""
    clock = _clock_for_week(clock, week)
    now = datetime.now(_ET)
    today = now.date().isoformat()
    team_status, team_date = {}, {}
    for g in schedule or []:
        for t in (g.get("home"), g.get("away")):
            if t:
                team_status[t] = (g.get("status") or "").lower()
                team_date[t] = str(g.get("date") or "")[:10]
    teams_played = {(players_db.get(pid) or {}).get("team") for pid, st in stats_map.items() if (st.get("gp") or 0) >= 1}
    teams_played.discard(None)

    def kicked_off(team):
        c = clock.get(team) or {}
        k = c.get("kickoff")
        if k:
            try:
                return datetime.fromisoformat(k.replace("Z", "+00:00")) <= now
            except Exception:
                pass
        d = team_date.get(team)
        return None if not d else d <= today

    def state(pid, team, actual=0.0):
        if week_completed:
            return "final"
        c = clock.get(team)
        if c:
            if c.get("state") == "post":
                return "final"
            if c.get("state") == "in":
                return "live"
        st = team_status.get(team)
        if st in ("complete", "final", "post_game"):
            return "final"
        if st in ("in_game", "in_progress", "live", "halftime"):
            return "live"
        if c and c.get("state") == "pre":
            return "pre"                       # ESPN says this week's game hasn't started
        if kicked_off(team) is False:
            return "pre"                       # game day hasn't arrived — ignore stray stats
        if team_status and team not in team_status:
            return "pre"                       # on bye
        played = (stats_map.get(pid, {}).get("gp") or 0) >= 1 or bool(actual)
        if played or team in teams_played:
            return "live"                      # game day, schedule feed lagging but stats are coming in
        return "pre"
    return state, clock


def _rec(roster):
    """'9-5' (or '9-5-1') from a Sleeper roster's season record."""
    st = (roster or {}).get("settings") or {}
    w, l, t = st.get("wins", 0), st.get("losses", 0), st.get("ties", 0)
    return f"{w}-{l}" + (f"-{t}" if t else "")


@router.post("/analysis/week-record")
async def get_week_record(req: WeekRequest):
    """Projected record (pre-game projections, frozen) plus a live 'expected' record where players who
    have finished use actual points, in-progress players use banked + un-played share of projection,
    and players yet to play use their projection."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week
    week_completed = week < current_week
    FULL_GAME_SNAPS = 64.0

    proj_array, stats_array, schedule, clock = await asyncio.gather(
        get_projections(season, week), get_stats(season, week), get_schedule(season, week),
        get_game_clock() if week >= current_week else _none()
    )
    stats_map = build_stats_map(stats_array)
    _state, clock = _game_state_fn(week, week_completed, schedule, clock, stats_map, players_db)
    have_schedule = bool(schedule)

    def game_state(pid, p, actual):
        return _state(pid, p.get("team"), actual)

    def progress(pid, p):
        """Share of the player's game already played (0..1): the live game clock when available,
        otherwise team offensive snaps; None if neither is known."""
        c = (clock or {}).get(p.get("team"))
        if c and c.get("state") == "in":
            return c["played"]
        snaps = (stats_map.get(pid) or {}).get("tm_off_snp") or 0
        if not snaps:
            for q, qs in stats_map.items():
                if (players_db.get(q) or {}).get("team") == p.get("team") and (qs.get("tm_off_snp") or 0) > 0:
                    snaps = qs["tm_off_snp"]; break
        return min(max(snaps / FULL_GAME_SNAPS, 0.05), 0.97) if snaps else None

    results = []
    for league in leagues:
        ss = league.get("scoring_settings") or {}
        proj_map = build_proj_map(proj_array, ss)

        rosters, league_users, matchups = await asyncio.gather(
            get_rosters(league["league_id"]), get_league_users(league["league_id"]), get_matchups(league["league_id"], week)
        )
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        my_matchup = next((m for m in matchups if m["roster_id"] == my_roster["roster_id"]), None)
        if not my_matchup or my_matchup.get("matchup_id") is None:
            continue
        opp_matchup = next((m for m in matchups if m.get("matchup_id") == my_matchup["matchup_id"] and m["roster_id"] != my_roster["roster_id"]), None)
        if not opp_matchup:
            continue
        # which kind of game: regular season, playoff (winners bracket) or consolation (anything else in the playoff weeks)
        lst = league.get("settings") or {}
        pws = int(lst.get("playoff_week_start") or 0)
        bracket = "regular"
        if pws and week >= pws:
            rtype = int(lst.get("playoff_round_type") or 0)
            rnd = (week - pws) // 2 + 1 if rtype == 2 else week - pws + 1
            wb = await get_bracket(league["league_id"], "winners")
            mine = my_roster["roster_id"]
            rounds_w = max((m.get("r") or 0) for m in wb) if wb else 0
            in_w = any(m.get("r") == min(rnd, rounds_w) and mine in (m.get("t1"), m.get("t2")) for m in wb or [])
            bracket = "playoff" if in_w else "consolation"

        user_lookup = {u["user_id"]: u for u in league_users}
        roster_lookup = {r["roster_id"]: r for r in rosters}
        opp_roster = roster_lookup.get(opp_matchup["roster_id"])
        opp_user = user_lookup.get(opp_roster["owner_id"]) if opp_roster else None
        opp_name = (opp_user or {}).get("metadata", {}).get("team_name") or (opp_user or {}).get("display_name", "Opponent")

        def side(m):
            """Per starter: projection (frozen) and the value used for 'expected now':
            final → actual points · live → actual so far + projection × share of game left · pre → projection."""
            pts_map = m.get("players_points") or {}
            proj_total = exp_total = 0.0
            pre = live = final = 0
            rows = []
            slots = [x for x in league.get("roster_positions", []) if x not in ("BN", "IR", "TAXI")]
            for si, pid in enumerate(m.get("starters") or []):
                pid = str(pid)
                if not pid or pid == "0":
                    continue
                p = players_db.get(pid) or {}
                proj = float(proj_map.get(pid, 0) or 0)
                actual = float(pts_map.get(pid, 0) or 0)
                state = game_state(pid, p, actual)
                if state == "final":
                    used, left = actual, 0.0; final += 1
                elif state == "live":
                    frac = progress(pid, p)
                    if frac is None:
                        # game clock unknown: assume he finishes near his projection, never above it by more than
                        # half of it — keeps a player who has already beaten his projection from being inflated
                        left = min(max(proj - actual, 0.0), proj * 0.5)
                    else:
                        left = max(proj * (1 - frac), 0.0)
                    used = actual + left; live += 1
                else:
                    used, left = proj, proj; pre += 1
                proj_total += proj; exp_total += used
                rows.append({"id": pid, "slot": slots[si] if si < len(slots) else "", "name": player_name(p) or pid,
                             "position": p.get("position"), "team": p.get("team"), "injury_status": p.get("injury_status"),
                             "state": state, "proj": round(proj, 1), "actual": round(actual, 2), "used": round(used, 1)})
            return {"proj": round(proj_total, 2), "exp": round(exp_total, 2), "banked": round(sum(r["actual"] for r in rows), 2),
                    "pre": pre, "live": live, "final": final, "players": rows}

        me, opp = side(my_matchup), side(opp_matchup)
        my_exp, opp_exp = me["exp"], opp["exp"]

        proj_win = me["proj"] > opp["proj"]
        proj_diff = me["proj"] - opp["proj"]
        win_prob = round(1 / (1 + math.exp(-proj_diff / 8)) * 100)

        all_final = (me["pre"] + me["live"] + opp["pre"] + opp["live"]) == 0
        exp_diff = my_exp - opp_exp
        exp_win = my_exp > opp_exp
        exp_prob = (100 if exp_diff > 0 else 0 if exp_diff < 0 else 50) if all_final else round(1 / (1 + math.exp(-exp_diff / 8)) * 100)
        status = ("FINAL" if all_final else "LIVE" if (me["live"] + opp["live"]) > 0 or (me["final"] + opp["final"]) > 0 else "PREGAME")

        actual_won = actual_tied = surprise = None
        my_actual = opp_actual = None
        if all_final:
            my_actual, opp_actual = my_exp, opp_exp
            actual_won = my_actual > opp_actual
            actual_tied = my_actual == opp_actual
            if (proj_win != actual_won) and abs(proj_diff) > 5:
                surprise = "upset_win" if actual_won else "upset_loss"

        _mu = user_lookup.get(user_id)
        my_team_name = (_mu or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")
        results.append({
            "league": league["name"], "league_id": league["league_id"], "avatar": league.get("avatar"),
            "my_avatar": (_mu or {}).get("avatar"), "opp_avatar": (opp_user or {}).get("avatar"),
            "team": my_team_name, "opp_name": opp_name,
            "my_proj": me["proj"], "opp_proj": opp["proj"], "proj_win": proj_win, "win_prob": win_prob,
            "my_exp": my_exp, "opp_exp": opp_exp, "exp_win": exp_win, "exp_prob": exp_prob,
            "flipped": (round(me["proj"], 1) != round(opp["proj"], 1)) and (round(my_exp, 1) != round(opp_exp, 1)) and proj_win != exp_win,
            "my_live": me["banked"], "opp_live": opp["banked"],
            "my_players": me["players"], "opp_players": opp["players"],
            "status": status, "my_left": me["pre"] + me["live"], "opp_left": opp["pre"] + opp["live"],
            "my_actual": my_actual, "opp_actual": opp_actual, "actual_won": actual_won, "actual_tied": actual_tied,
            "surprise": surprise, "bracket": bracket,
            "my_record": _rec(my_roster), "opp_record": _rec(opp_roster),
        })

    proj_w = sum(1 for r in results if r["proj_win"]); exp_w = sum(1 for r in results if r["exp_win"])
    finals = [r for r in results if r["status"] == "FINAL"]
    return {
        "week": week, "week_completed": week_completed, "have_schedule": have_schedule,
        "summary": {
            "leagues": len(results),
            "projected": f"{proj_w}-{len(results) - proj_w}",
            "expected": f"{exp_w}-{len(results) - exp_w}",
            "final": f"{sum(1 for r in finals if r['actual_won'])}-{sum(1 for r in finals if not r['actual_won'] and not r['actual_tied'])}",
            "finals": len(finals), "live": sum(1 for r in results if r["status"] == "LIVE"),
            "flipped_up": sum(1 for r in results if r["flipped"] and r["exp_win"]),
            "flipped_down": sum(1 for r in results if r["flipped"] and not r["exp_win"]),
            "playoff": sum(1 for r in results if r["bracket"] == "playoff"),
            "consolation": sum(1 for r in results if r["bracket"] == "consolation"),
            "regular": sum(1 for r in results if r["bracket"] == "regular"),
        },
        "results": results,
    }

# ── THERE'S A CHANCE ──────────────────────────────────────────────────────────

@router.post("/analysis/theres-a-chance")
async def get_theres_a_chance(req: UserRequest):
    """Live matchup read with a real win probability.
    Each starter is pre-game (full projection ± his season std dev), in progress (banked points +
    the un-played share of his projection), or final (actual points only). Game state comes from
    Sleeper's schedule feed; progress of a live game is estimated from team offensive snaps."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    weeks_completed = max(0, min(week - 1, current_week - 1))
    FULL_GAME_SNAPS = 64.0
    SKIP_BELOW = 3.0      # win % below which a losing league is pushed to the "ignore" list

    proj_array, stats_array, schedule, weekly_by_player = await asyncio.gather(
        get_projections(season, week), get_stats(season, week), get_schedule(season, week),
        _weekly_stats_by_player(season, weeks_completed),
    )
    chance_clock = await get_game_clock() if week >= current_week else {}
    stats_map = build_stats_map(stats_array)
    _cstate, chance_clock = _game_state_fn(week, week < current_week, schedule, chance_clock, stats_map, players_db)

    team_status = {}
    for g in schedule:
        for t in (g.get("home"), g.get("away")):
            if t:
                team_status[t] = (g.get("status") or "").lower()
    have_schedule = bool(team_status)
    teams_played = {(players_db.get(pid) or {}).get("team") for pid, st in stats_map.items() if (st.get("gp") or 0) >= 1}

    def game_state(pid, p):
        return _cstate(pid, p.get("team"))

    def game_progress(pid, p):
        """0..1 share of a live game already played: live game clock, else team offensive snaps (0.5 if unknown)."""
        c = (chance_clock or {}).get(p.get("team"))
        if c and c.get("state") == "in":
            return c["played"]
        st = stats_map.get(pid) or {}
        snaps = st.get("tm_off_snp") or st.get("tm_def_snp") or 0
        if not snaps:
            # borrow any teammate's team-snap count
            for q, qs in stats_map.items():
                if (players_db.get(q) or {}).get("team") == p.get("team") and (qs.get("tm_off_snp") or 0) > 0:
                    snaps = qs["tm_off_snp"]; break
        return min(max(snaps / FULL_GAME_SNAPS, 0.05), 0.97) if snaps else None

    results, skipped, finished = [], [], []
    for league in leagues:
        if league.get("status") == "complete":
            continue
        ss = league.get("scoring_settings") or {}
        proj_map = build_proj_map(proj_array, ss)

        rosters, league_users, matchups = await asyncio.gather(
            get_rosters(league["league_id"]), get_league_users(league["league_id"]), get_matchups(league["league_id"], week)
        )
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        my_matchup = next((m for m in matchups if m["roster_id"] == my_roster["roster_id"]), None)
        if not my_matchup or my_matchup.get("matchup_id") is None:
            continue
        opp_matchup = next((m for m in matchups if m.get("matchup_id") == my_matchup["matchup_id"] and m["roster_id"] != my_roster["roster_id"]), None)
        if not opp_matchup:
            continue

        user_lookup = {u["user_id"]: u for u in league_users}
        roster_lookup = {r["roster_id"]: r for r in rosters}
        opp_roster = roster_lookup.get(opp_matchup["roster_id"])
        opp_user = user_lookup.get(opp_roster["owner_id"]) if opp_roster else None
        opp_name = (opp_user or {}).get("metadata", {}).get("team_name") or (opp_user or {}).get("display_name", "Opponent")
        _mu = user_lookup.get(user_id)
        my_team_name = (_mu or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")

        def side(matchup):
            pts_map = matchup.get("players_points") or {}
            banked, exp_rem, var, pre, live, done = 0.0, 0.0, 0.0, [], [], 0
            for pid in (matchup.get("starters") or []):
                pid = str(pid)
                if not pid or pid == "0":
                    continue
                p = players_db.get(pid) or {}
                actual = float(pts_map.get(pid, 0) or 0)
                proj = proj_map.get(pid, 0)
                avg, sd, gp, _ = _season_line(weekly_by_player.get(pid), ss)
                sd = sd if (sd is not None and gp >= 2) else max(0.45 * proj, 2.0)
                state = game_state(pid, p)
                row = {"id": pid, "name": player_name(p), "position": p.get("position", "UNK"), "team": p.get("team", ""),
                       "proj_pts": round(proj, 1), "actual": round(actual, 2), "state": state}
                if state == "final":
                    banked += actual; done += 1
                elif state == "pre":
                    exp_rem += proj; var += sd ** 2; pre.append(row)
                else:
                    frac = game_progress(pid, p)
                    # clock unknown: assume he finishes near his projection (never adds more than half of it)
                    rem = min(max(proj - actual, 0.0), proj * 0.5) if frac is None else max(proj * (1 - frac), 0.0)
                    left_share = 0.5 if frac is None else (1 - frac)
                    banked += actual; exp_rem += rem; var += (sd * left_share ** 0.5) ** 2
                    row.update({"progress": round(frac * 100) if frac is not None else None, "remaining_proj": round(rem, 1)})
                    live.append(row)
            return {"banked": round(banked, 2), "exp_remaining": round(exp_rem, 1), "expected": round(banked + exp_rem, 1),
                    "sd": round(var ** 0.5, 1), "pre": pre, "live": live, "done": done}

        me, opp = side(my_matchup), side(opp_matchup)
        my_live_pts = float(my_matchup.get("points") or 0)
        opp_live_pts = float(opp_matchup.get("points") or 0)
        # Sleeper's matchup.points is authoritative for banked totals; use it when it has data
        if my_live_pts > 0 or opp_live_pts > 0:
            me["expected"] = round(my_live_pts + me["exp_remaining"], 1); me["banked"] = round(my_live_pts, 2)
            opp["expected"] = round(opp_live_pts + opp["exp_remaining"], 1); opp["banked"] = round(opp_live_pts, 2)

        diff = me["expected"] - opp["expected"]
        tot_sd = (me["sd"] ** 2 + opp["sd"] ** 2) ** 0.5
        all_done = not me["pre"] and not me["live"] and not opp["pre"] and not opp["live"]
        if all_done or tot_sd < 1e-6:
            win_prob = 100.0 if diff > 0 else 0.0 if diff < 0 else 50.0
        else:
            win_prob = round(100 * 0.5 * (1 + math.erf(diff / (tot_sd * math.sqrt(2)))), 1)

        if all_done:
            status = "WON" if diff > 0 else "LOST" if diff < 0 else "TIED"
        elif win_prob >= 95:   status = "LOCKED IN"
        elif win_prob >= 70:   status = "WINNING"
        elif win_prob >= 45:   status = "COIN FLIP"
        elif win_prob >= 25:   status = "THERE'S A CHANCE"
        elif win_prob >= 8:    status = "LONG SHOT"
        else:                  status = "ELIMINATED"

        # what has to happen: points per remaining player needed to pull even
        my_left = len(me["pre"]) + len(me["live"]); opp_left = len(opp["pre"]) + len(opp["live"])
        need = None
        if diff < 0 and my_left > 0:
            need = round((opp["expected"] - me["banked"]) / my_left, 1)

        entry = {
            "league": league["name"], "team": my_team_name, "opp_name": opp_name,
            "status": status, "win_prob": win_prob,
            "my_live": me["banked"], "opp_live": opp["banked"],
            "my_exp": me["expected"], "opp_exp": opp["expected"],
            "my_remaining_proj": me["exp_remaining"], "opp_remaining_proj": opp["exp_remaining"],
            "my_sd": me["sd"], "opp_sd": opp["sd"],
            "my_remaining": me["pre"], "opp_remaining": opp["pre"],
            "my_in_progress": me["live"], "opp_in_progress": opp["live"],
            "my_left": my_left, "opp_left": opp_left,
            "lead": round(me["banked"] - opp["banked"], 2), "exp_margin": round(diff, 1),
            "need_per_player": need,
            # legacy keys some views/digest still read
            "my_max": me["expected"], "opp_max": opp["expected"],
        }
        if all_done:
            finished.append(entry)
        elif status == "ELIMINATED" and win_prob < SKIP_BELOW:
            skipped.append(entry)
        else:
            results.append(entry)

    # Closest games first — that's where attention goes
    results.sort(key=lambda r: abs(r["win_prob"] - 50))
    skipped.sort(key=lambda r: -r["win_prob"])
    finished.sort(key=lambda r: (r["status"] != "WON", r["league"]))
    return {
        "week": week, "have_schedule": have_schedule,
        "summary": {
            "in_play": len(results), "finished": len(finished), "ignored": len(skipped),
            "won": sum(1 for r in finished if r["status"] == "WON"), "lost": sum(1 for r in finished if r["status"] == "LOST"),
            "favored": sum(1 for r in results if r["win_prob"] >= 50), "underdog": sum(1 for r in results if r["win_prob"] < 50),
            "expected_wins": round(sum(r["win_prob"] for r in results) / 100 + sum(1 for r in finished if r["status"] == "WON"), 1),
        },
        "results": results, "skipped": skipped, "finished": finished,
        "note": "Win % = chance your final beats theirs: banked points + remaining projection per player, with each player's "
                "season std dev as uncertainty. In-progress players keep the un-played share of their projection "
                "(estimated from team snaps). Leagues under 3% are listed as ignorable; finished matchups are at the bottom.",
    }


# ── SHARED LINEUP HELPER ──────────────────────────────────────────────────────

def _assign_max_weight(W):
    """
    Max-weight assignment of rows -> columns (len(rows) <= len(cols)).
    Hungarian algorithm (O(n^2 m)). Returns col index for each row.
    """
    n = len(W)
    if n == 0:
        return []
    m = len(W[0])
    INF = float("inf")
    C = [[-w for w in row] for row in W]            # minimize negated weights
    u = [0.0] * (n + 1); v = [0.0] * (m + 1)
    p = [0] * (m + 1); way = [0] * (m + 1)
    for i in range(1, n + 1):
        p[0] = i; j0 = 0
        minv = [INF] * (m + 1); used = [False] * (m + 1)
        while True:
            used[j0] = True
            i0 = p[j0]; delta = INF; j1 = 0
            for j in range(1, m + 1):
                if used[j]:
                    continue
                cur = C[i0 - 1][j - 1] - u[i0] - v[j]
                if cur < minv[j]:
                    minv[j] = cur; way[j] = j0
                if minv[j] < delta:
                    delta = minv[j]; j1 = j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta; v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]; p[j0] = p[j1]; j0 = j1
            if j0 == 0:
                break
    out = [-1] * n
    for j in range(1, m + 1):
        if p[j]:
            out[p[j] - 1] = j - 1
    return out


def compute_lineup(starter_slots, starters_ordered, pool, has_played, key="pts"):
    """
    starter_slots:    ordered slot names from league.roster_positions (BN/IR/TAXI removed)
    starters_ordered: matchup.starters — parallel to starter_slots (Sleeper's real slot order)
    pool:             all non-taxi rostered players, each with id/position/<key>
    has_played:       fn(pid) -> bool

    Rules:
      - A starter whose game is over is LOCKED into its slot.
      - A bench player whose game is over cannot be started.
      - Open slots are filled by an exact max-weight assignment, so QB/SUPER_FLEX
        and FLEX interactions are solved globally (a QB may move QB<->SF, etc.).
      - Ties break toward leaving a player in the slot they already occupy.
    Returns ordered list of {slot, current, optimal, locked}.
    """
    n = len(starter_slots)
    by_id = {p["id"]: p for p in pool}
    current = []
    for i in range(n):
        sid = str(starters_ordered[i]) if i < len(starters_ordered) else ""
        current.append(by_id.get(sid) if sid and sid != "0" else None)

    result = [None] * n
    locked_ids = set()
    for i in range(n):
        cur = current[i]
        if cur and has_played(cur["id"]):
            result[i] = {"slot": starter_slots[i], "current": cur, "optimal": cur, "locked": True}
            locked_ids.add(cur["id"])

    open_idx = [i for i in range(n) if result[i] is None]
    cands = [p for p in pool if p["id"] not in locked_ids and not has_played(p["id"])]

    if open_idx:
        NEG = -1e12
        k = len(cands)
        pad = len(open_idx)                       # one "leave empty" column per open slot
        W = []
        for i in open_idx:
            elig = SLOT_ELIGIBILITY.get(starter_slots[i], [starter_slots[i]])
            row = []
            for c in cands:
                if eligible_for(c, starter_slots[i]):
                    w = float(c.get(key, 0) or 0) * 10000.0
                    if current[i] and current[i]["id"] == c["id"]:
                        w += 1.0                  # stay-in-place tiebreak
                    row.append(w)
                else:
                    row.append(NEG)
            row.extend([0.0] * pad)
            W.append(row)
        assign = _assign_max_weight(W)
        for r, i in enumerate(open_idx):
            c = assign[r]
            pick = cands[c] if 0 <= c < k and W[r][c] > NEG / 2 else None
            result[i] = {"slot": starter_slots[i], "current": current[i], "optimal": pick, "locked": False}

    return result


def lineup_moves(lineup):
    """
    Turn a compute_lineup result into human moves:
      start: bench -> slot        bench: slot -> bench        move: slot -> slot
    Returns (moves, swaps) where swaps is the per-slot diff [{slot, out, in}].
    """
    cur_slot = {}; opt_slot = {}
    for s in lineup:
        if s["current"]:
            cur_slot[s["current"]["id"]] = s
        if s["optimal"]:
            opt_slot[s["optimal"]["id"]] = s
    moves = []
    for pid, s in opt_slot.items():
        if pid not in cur_slot:
            moves.append({"type": "start", "player": s["optimal"], "to_slot": s["slot"]})
        elif cur_slot[pid]["slot"] != s["slot"] or cur_slot[pid] is not s:
            if cur_slot[pid] is not s:
                moves.append({"type": "move", "player": s["optimal"], "from_slot": cur_slot[pid]["slot"], "to_slot": s["slot"]})
    for pid, s in cur_slot.items():
        if pid not in opt_slot and not s["locked"]:
            moves.append({"type": "bench", "player": s["current"], "from_slot": s["slot"]})
    order = {"start": 0, "move": 1, "bench": 2}
    moves.sort(key=lambda m: (order[m["type"]], -(m["player"].get("pts") or 0)))
    swaps = [{"slot": s["slot"], "out": s["current"], "in": s["optimal"]} for s in lineup
             if not s["locked"] and (s["optimal"] or {}).get("id") != (s["current"] or {}).get("id")]
    return moves, swaps

# ── OPTIMAL LINEUP ────────────────────────────────────────────────────────────


# ── SEASON STATS HELPERS (shared by Optimal Lineup + Upgrade Recs) ────────────

_wsbp_cache: dict = {}

async def _weekly_stats_by_player(season, weeks_completed):
    """{player_id: [weekly raw-stat dicts for weeks the player actually played (gp>=1)]}
    Kept for 5 minutes and shared by every screen, so per-player season lines can be remembered too."""
    import time as _t
    key = (season, weeks_completed)
    hit = _wsbp_cache.get(key)
    if hit and _t.monotonic() - hit[0] < 300:
        return hit[1]
    by_player = await _weekly_stats_by_player_fresh(season, weeks_completed)
    _wsbp_cache.clear()
    _wsbp_cache[key] = (_t.monotonic(), by_player)
    return by_player

async def _weekly_stats_by_player_fresh(season, weeks_completed):
    by_player = {}
    if weeks_completed <= 0:
        return by_player
    for week_data in await asyncio.gather(*[get_stats(season, w) for w in range(1, weeks_completed + 1)]):
        for pid, st in build_stats_map(week_data).items():
            if (st.get("gp") or 0) >= 1:
                by_player.setdefault(pid, []).append(st)
    return by_player


_line_memo: dict = {}
_sk_memo: dict = {}

def _skey(ss):
    hit = _sk_memo.get(id(ss))
    if hit is not None and hit[0] is ss:
        return hit[1]
    if len(_sk_memo) > 2000:
        _sk_memo.clear()
    k = scoring_key(ss)
    _sk_memo[id(ss)] = (ss, k)
    return k

def _season_line(weekly, ss):
    """Score each played week with the league's scoring_settings (remembered per player list + scoring).
    Returns (avg_per_game, std_dev, games_played, [weekly points]).
    std_dev is sample standard deviation (None with fewer than 2 games)."""
    if not weekly:
        return 0.0, None, 0, []
    key = (id(weekly), _skey(ss))
    hit = _line_memo.get(key)
    if hit is not None and hit[0] is weekly:
        return hit[1]
    if len(_line_memo) > 300000:
        _line_memo.clear()
    res = _season_line_calc(weekly, ss)
    _line_memo[key] = (weekly, res)
    return res

def _season_line_calc(weekly, ss):
    pts = [round(sum(ss.get(k, 0) * v for k, v in st.items() if isinstance(v, (int, float))), 2) for st in weekly]
    gp = len(pts)
    avg = sum(pts) / gp
    sd = (sum((x - avg) ** 2 for x in pts) / (gp - 1)) ** 0.5 if gp >= 2 else None
    return round(avg, 1), (round(sd, 1) if sd is not None else None), gp, pts

@router.post("/analysis/optimal-lineup")
async def get_optimal_lineup(req: UserRequest):
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week

    weeks_completed = max(0, min(week - 1, current_week - 1))

    proj_array, stats_array = await asyncio.gather(get_projections(season, week), get_stats(season, week))
    stats_map = build_stats_map(stats_array)
    has_played = lambda pid: stats_map.get(str(pid), {}).get("gp", 0) >= 1

    weekly_by_player = await _weekly_stats_by_player(season, weeks_completed)

    results, optimal_leagues = [], []

    for league in leagues:
        ss = league.get("scoring_settings") or {}
        proj_map = build_proj_map(proj_array, ss)
        starter_slots = [s for s in league.get("roster_positions", []) if s not in ("BN", "IR", "TAXI")]


        rosters, league_users, matchups = await asyncio.gather(
            get_rosters(league["league_id"]), get_league_users(league["league_id"]), get_matchups(league["league_id"], week)
        )
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        my_user = next((u for u in league_users if u["user_id"] == user_id), None)
        my_team_name = (my_user or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")

        my_matchup = next((m for m in matchups if m["roster_id"] == my_roster["roster_id"]), None)
        starters_ordered = (my_matchup or my_roster).get("starters") or []
        actual_pts = (my_matchup or {}).get("players_points") or {}
        starter_set = set(str(s) for s in starters_ordered)
        taxi_ids = set(str(t) for t in (my_roster.get("taxi") or []))

        pool = []
        for pid in (my_roster.get("players") or []):
            pid = str(pid)
            if pid in taxi_ids:
                continue
            p = players_db.get(pid)
            if not p:
                continue
            played = has_played(pid)
            proj = round(proj_map.get(pid, 0), 1)
            avg, sd, gp, _ = _season_line(weekly_by_player.get(pid), ss)
            # Ranking uses the week projection (actual points once a player has played);
            # season average / games played are informational only.
            pts = actual_pts.get(pid, 0) if played else proj
            pool.append({
                "id": pid, "name": player_name(p), "position": p.get("position", "UNK"), "team": p.get("team", "FA"),
                "pts": pts, "proj": proj, "avg": avg, "std": sd, "gp": gp,
                "has_played": played, "injury_status": p.get("injury_status"), "is_starter": pid in starter_set,
            })

        lineup = compute_lineup(starter_slots, starters_ordered, pool, has_played, key="pts")

        current_pts = round(sum((s["current"] or {}).get("pts", 0) for s in lineup), 2)
        optimal_pts = round(sum((s["optimal"] or {}).get("pts", 0) for s in lineup), 2)
        gain = round(optimal_pts - current_pts, 2)

        moves, swaps = lineup_moves(lineup)
        used = {s["optimal"]["id"] for s in lineup if s["optimal"]}
        bench = [p for p in pool if p["id"] not in used]

        # ── Taxi players and free agents who out-project the optimal roster lineup ──
        FA_MIN_GAIN = 1.5
        lg_pos = league_positions(league)
        rostered = {str(x) for r in rosters for x in (r.get("players") or [])}
        def ext(pid, pp, source):
            return {"id": pid, "name": player_name(pp), "position": pp.get("position"), "team": pp.get("team"),
                    "pts": round(proj_map.get(pid, 0), 1), "injury_status": pp.get("injury_status"), "source": source}
        ok = lambda pid, pp: (pp.get("position") in lg_pos and pp.get("team")
                              and proj_map.get(pid, 0) >= 3 and not has_played(pid)
                              and (pp.get("injury_status") or "").upper() not in ("OUT", "IR", "PUP", "SUS"))
        taxi_pool = [ext(pid, pp, "taxi") for pid in taxi_ids if (pp := players_db.get(pid)) and ok(pid, pp)]
        fa_only = [ext(pid, pp, "FA") for pid in proj_map if proj_map[pid] >= 3 and pid not in rostered
                   and (pp := players_db.get(pid)) and ok(pid, pp)]
        # taxi first (already yours — just promote), then FAs; within each, best projection first
        fa_pool = sorted(taxi_pool, key=lambda x: -x["pts"]) + sorted(fa_only, key=lambda x: -x["pts"])
        fa_upgrades, used_fa = [], set()
        # weakest optimal slots first so the best FA replaces the worst starter he is eligible for
        for sl in sorted(lineup, key=lambda x: (x["optimal"] or {}).get("pts", 0)):
            if sl["locked"]:
                continue
            cur = sl["optimal"]; cur_pts = (cur or {}).get("pts", 0)
            elig = SLOT_ELIGIBILITY.get(sl["slot"], [sl["slot"]])
            cands = [f for f in fa_pool if f["pts"] >= cur_pts + FA_MIN_GAIN and f["id"] not in used_fa and eligible_for(f, sl["slot"])]
            best = max(cands, key=lambda f: (f["pts"], f["source"] == "taxi")) if cands else None
            if best:
                used_fa.add(best["id"])
                fa_upgrades.append({"slot": sl["slot"], "current": cur, "fa": best, "gain": round(best["pts"] - cur_pts, 1)})
        fa_upgrades.sort(key=lambda x: -x["gain"])
        fa_gain = round(sum(x["gain"] for x in fa_upgrades), 1)

        if (gain < 0.5 or not moves) and not fa_upgrades:
            optimal_leagues.append({"league_id": league["league_id"], "league": league["name"], "team": my_team_name, "pts": current_pts})
        else:
            results.append({"league_id": league["league_id"], "avatar": league.get("avatar"),
                "league": league["name"], "team": my_team_name,
                "optimal_pts": optimal_pts, "current_pts": current_pts, "gain": gain,
                "lineup": [{"slot": s["slot"], "player": s["optimal"], "locked": s["locked"]} for s in lineup],
                "moves": moves, "swaps": swaps, "bench": bench,
                "locked_count": sum(1 for s in lineup if s["locked"]),
                "fa_upgrades": fa_upgrades, "fa_gain": fa_gain,
                "taxi_upgrades": sum(1 for u in fa_upgrades if u["fa"]["source"] == "taxi"),
                "lineup_only": not moves or gain < 0.5,
            })

    return {"week": week, "weeks_completed": weeks_completed, "results": results, "optimal_leagues": optimal_leagues,
            "summary": {"leagues": len(results) + len(optimal_leagues), "need_lineup_changes": sum(1 for r in results if not r["lineup_only"]),
                        "have_fa_upgrades": sum(1 for r in results if r["fa_upgrades"]), "already_optimal": len(optimal_leagues),
                        "lineup_gain": round(sum(r["gain"] for r in results if not r["lineup_only"]), 1)}}

# ── MY POSITION NEEDS ─────────────────────────────────────────────────────────

@router.post("/analysis/position-needs")
async def get_position_needs(req: UserRequest):
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]

    needs_by_pos = {pos: [] for pos in ALL_POS}

    for league in leagues:
        roster_positions = league.get("roster_positions", [])
        dedicated_slots = {p: 0 for p in ALL_POS}
        flex_slots_list = []
        for slot in roster_positions:
            if slot in ("BN", "IR", "TAXI"):
                continue
            elig = SLOT_ELIGIBILITY.get(slot, [slot])
            if len(elig) == 1 and elig[0] in dedicated_slots:
                dedicated_slots[elig[0]] += 1
            else:
                flex_slots_list.append({"slot_type": slot, "eligible": elig})

        flex_slots_by_type = {}
        for fs in flex_slots_list:
            ft = fs["slot_type"]
            if ft not in flex_slots_by_type:
                flex_slots_by_type[ft] = {"count": 0, "eligible": fs["eligible"]}
            flex_slots_by_type[ft]["count"] += 1

        sf_count = flex_slots_by_type.get("SUPER_FLEX", {}).get("count", 0)
        qb_demand = dedicated_slots["QB"] + sf_count

        rosters, league_users = await asyncio.gather(
            get_rosters(league["league_id"]),
            get_league_users(league["league_id"])
        )
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue

        user_lookup = {u["user_id"]: u for u in league_users}
        my_user = user_lookup.get(user_id)
        my_team_name = (my_user or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")

        taxi_ids = set(my_roster.get("taxi") or [])
        players_by_pos = {pos: [] for pos in ALL_POS}
        for pid in my_roster.get("players", []):
            if str(pid) in taxi_ids:
                continue
            p = players_db.get(str(pid))
            if not p or p.get("position") not in ALL_POS:
                continue
            players_by_pos[p["position"]].append({"id": pid, "name": player_name(p), "team": p.get("team", "")})

        for pos in ALL_POS:
            dedicated = dedicated_slots[pos]
            pos_flex_slots = sum(1 for fs in flex_slots_list if pos in fs["eligible"])
            is_flex_eligible = pos_flex_slots > 0

            if dedicated == 0 and not is_flex_eligible:
                continue

            owned = len(players_by_pos[pos])

            # Flex demand is SHARED: each flex slot contributes 1/len(eligible) to every eligible position,
            # except SUPER_FLEX which is treated as a QB slot (QB is the dominant SF play).
            flex_share = 0.0
            for fs in flex_slots_list:
                if pos not in fs["eligible"]:
                    continue
                if fs["slot_type"] == "SUPER_FLEX":
                    flex_share += 1.0 if pos == "QB" else 0.0
                else:
                    flex_share += 1.0 / len(fs["eligible"])
            flex_need = int(flex_share + 0.5)          # round half up

            if pos == "QB":
                min_needed = dedicated + flex_need + 2   # QB depth matters more (bye/injury in SF)
            elif pos in ("RB", "WR", "TE", "DL", "LB", "DB"):
                min_needed = dedicated + flex_need + 1
            else:
                min_needed = dedicated

            if owned >= min_needed:
                continue

            if owned == 0 and dedicated > 0:
                grade = "Empty"
            elif owned < dedicated:
                grade = "Underfilled"
            elif owned < dedicated + flex_need:
                grade = "Flex Short"
            elif owned < min_needed:
                grade = "No Depth"
            else:
                grade = "Thin"

            format_notes = []
            if pos == "QB" and sf_count:
                format_notes.append(f"+{sf_count} Super Flex")
            if pos == "QB" and dedicated_slots["QB"] >= 2:
                format_notes.append("2QB league")
            flex_types = [f"{v['count']}× {ft}" if v['count'] > 1 else ft
                         for ft, v in flex_slots_by_type.items() if pos in v["eligible"]]
            if flex_types:
                format_notes.append(", ".join(flex_types))

            needs_by_pos[pos].append({
                "league": league["name"],
                "team": my_team_name,
                "owned": owned,
                "needed": dedicated,
                "flex_need": flex_need,
                "min_needed": min_needed,
                "grade": grade,
                "players": players_by_pos[pos],
                "format_notes": format_notes,
            })

    return {"needs_by_pos": {k: v for k, v in needs_by_pos.items() if v}}

# ── UPGRADE RECOMMENDATIONS ───────────────────────────────────────────────────

# ── MATCHUP STRENGTH (defense vs position) ────────────────────────────────────

async def _dvp_samples(season, weeks_completed, players_db):
    """Every played game this season as (position, defense_faced, week, raw_stats).
    The opponent comes from the stats entry when Sleeper includes it, otherwise from that week's schedule."""
    weeks = list(range(1, weeks_completed + 1))
    if not weeks:
        return []
    stats_weeks, sched_weeks = await asyncio.gather(
        asyncio.gather(*[get_stats(season, w) for w in weeks]),
        asyncio.gather(*[get_schedule(season, w) for w in weeks]))
    out = []
    for w, entries, games in zip(weeks, stats_weeks, sched_weeks):
        opp_of = {}
        for g in games or []:
            h, a = g.get("home"), g.get("away")
            if h and a:
                opp_of[h], opp_of[a] = a, h
        for en in entries or []:
            st = en.get("stats") or {}
            if (st.get("gp") or 0) < 1:
                continue
            p = players_db.get(str(en.get("player_id"))) or {}
            pos = p.get("position")
            if pos not in ALL_POS_SET:
                continue
            team = en.get("team") or p.get("team")
            opp = en.get("opponent") or opp_of.get(team)
            if opp:
                out.append((pos, opp, w, st))
    return out


def _dvp_multipliers(samples, ss, shrink_games=3.0):
    """{position: {defense: {'mult', 'rank', 'n', 'tier'}}} using this league's scoring.
    mult = fantasy points the defense allows to that position per game ÷ the average defense,
    shrunk toward 1.0 when the defense has few games. rank 1 = easiest matchup.
    tier: 'good' = 8 easiest, 'bad' = 8 hardest at that position."""
    allowed = {}                       # (pos, def) -> {week: pts}
    for pos, opp, w, st in samples:
        pts = sum(ss.get(k, 0) * v for k, v in st.items() if isinstance(v, (int, float)))
        d = allowed.setdefault((pos, opp), {})
        d[w] = d.get(w, 0.0) + pts
    by_pos = {}
    for (pos, opp), wk in allowed.items():
        by_pos.setdefault(pos, {})[opp] = (sum(wk.values()) / len(wk), len(wk))
    out = {}
    for pos, defs in by_pos.items():
        if len(defs) < 8:
            continue
        avg = sum(v[0] for v in defs.values()) / len(defs)
        if avg <= 0:
            continue
        rows = {}
        for d, (pg, n) in defs.items():
            raw = pg / avg
            rows[d] = {"mult": round(1 + (raw - 1) * n / (n + shrink_games), 2), "n": n}
        order = sorted(rows, key=lambda d: -rows[d]["mult"])
        for i, d in enumerate(order):
            rows[d]["rank"] = i + 1
            rows[d]["tier"] = "good" if i < 8 else "bad" if i >= len(order) - 8 else None
        out[pos] = rows
    return out


@router.post("/analysis/upgrade-recommendations")
async def get_upgrade_recommendations(req: UserRequest):
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    weeks_completed = max(0, min(week - 1, current_week - 1))

    proj_array, stats_array = await asyncio.gather(get_projections(season, week), get_stats(season, week))
    stats_map = build_stats_map(stats_array)
    has_played = lambda pid: stats_map.get(str(pid), {}).get("gp", 0) >= 1

    weekly_by_player, dvp_samples, this_week = await asyncio.gather(
        _weekly_stats_by_player(season, weeks_completed),
        _dvp_samples(season, weeks_completed, players_db),
        get_schedule(season, week))
    opp_now = {}
    for g in this_week or []:
        h, a = g.get("home"), g.get("away")
        if h and a:
            opp_now[h], opp_now[a] = a, h
    dvp_cache = {}                     # many leagues share scoring settings — compute once per scoring

    results = []
    for league in leagues:
        ss = league.get("scoring_settings") or {}
        proj_map = build_proj_map(proj_array, ss)
        starter_slots = [s for s in league.get("roster_positions", []) if s not in ("BN", "IR", "TAXI")]
        skey = json.dumps(ss, sort_keys=True)
        if skey not in dvp_cache:
            dvp_cache[skey] = _dvp_multipliers(dvp_samples, ss)
        dvp = dvp_cache[skey]

        def matchup(p):
            opp = opp_now.get(p.get("team") or "")
            m = (dvp.get(p.get("position")) or {}).get(opp) if opp else None
            return opp, (m["mult"] if m else 1.0), (m["rank"] if m else None), (m["tier"] if m else None)

        def score(pid):
            """Returns (week_proj, season_avg_per_game, std_dev, floor, games_played).
            floor = the LOWER of projection and season average — recommendations are
            conservative. Players with 0 games played fall back to projection."""
            wk = proj_map.get(pid, 0)
            avg, sd, gp, _ = _season_line(weekly_by_player.get(pid), ss)
            floor = min(wk, avg) if gp > 0 else wk
            return round(wk, 1), avg, sd, round(floor, 1), gp

        rosters, league_users, matchups = await asyncio.gather(
            get_rosters(league["league_id"]), get_league_users(league["league_id"]), get_matchups(league["league_id"], week)
        )
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        my_user = next((u for u in league_users if u["user_id"] == user_id), None)
        my_team_name = (my_user or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")

        my_matchup = next((m for m in matchups if m["roster_id"] == my_roster["roster_id"]), None)
        starters_ordered = (my_matchup or my_roster).get("starters") or []
        starter_set = set(str(s) for s in starters_ordered)
        taxi_ids = set(str(t) for t in (my_roster.get("taxi") or []))

        pool = []
        for pid in (my_roster.get("players") or []):
            pid = str(pid)
            if pid in taxi_ids:
                continue
            p = players_db.get(pid)
            if not p:
                continue
            wk, avg, sd, floor, gp = score(pid)
            opp, mult, mrank, mtier = matchup(p)
            adj = round(floor * mult, 1)        # ranking value: conservative floor × matchup multiplier
            pool.append({
                "id": pid, "name": player_name(p), "position": p.get("position", "UNK"), "team": p.get("team", ""),
                "week_pts": wk, "ytd_avg": avg, "std": sd, "gp": gp, "floor": floor,
                "mult": mult, "matchup_rank": mrank, "matchup": mtier, "vs": opp,
                "blended": adj, "pts": adj,
                "has_played": has_played(pid), "is_starter": pid in starter_set,
            })

        lineup = compute_lineup(starter_slots, starters_ordered, pool, has_played, key="blended")
        current_pts = round(sum((s["current"] or {}).get("blended", 0) for s in lineup), 1)
        optimal_pts = round(sum((s["optimal"] or {}).get("blended", 0) for s in lineup), 1)
        moves, swaps = lineup_moves(lineup)
        used = {s["optimal"]["id"] for s in lineup if s["optimal"]}

        results.append({
            "league": league["name"], "team": my_team_name,
            "optimal_pts": optimal_pts, "current_pts": current_pts, "gain": round(optimal_pts - current_pts, 1),
            "moves": moves, "swaps": swaps,
            "lineup": [{"slot": s["slot"], "player": s["optimal"], "locked": s["locked"]} for s in lineup],
            "locked_count": sum(1 for s in lineup if s["locked"]),
            "bench": [p for p in pool if p["id"] not in used][:8],
        })

    return {"week": week, "weeks_completed": weeks_completed, "results": results,
            "matchups_available": any(dvp_cache.values())}

# ── LEAGUE EVALUATION (shared by Overview + Tier Records) ─────────────────────

def _tier_of(c):
    if c > 4.0: return "Juggernaut", "#00e5a0", "👑"
    if c > 3.0: return "Contender", "#5c9eff", "🏆"
    if c > 2.0: return "Fringe", "#ffb347", "⚡"
    return "Rebuild", "#ff5c5c", "🔨"


def _evaluate_league(league, my_roster, rosters, traded_picks, players_db, proj_map, season, current_week):
    """Scores one league for the user. Returns a dict with both the blended composite
    (record included, used by Overview) and a roster-only composite (used by Tier Records)."""
    num_rounds = league.get("settings", {}).get("draft_rounds", 4)
    playoff_spots = league.get("settings", {}).get("playoff_teams", 6)
    playoff_week_start = league.get("settings", {}).get("playoff_week_start", 15)
    regular_season_weeks = max(1, playoff_week_start - 1)

    st = my_roster.get("settings") or {}
    wins, losses, ties = st.get("wins", 0), st.get("losses", 0), st.get("ties", 0)
    games_played = wins + losses + ties
    win_pct = (wins + 0.5 * ties) / games_played if games_played > 0 else 0
    fpts = st.get("fpts", 0) + st.get("fpts_decimal", 0) / 100.0
    fpa = st.get("fpts_against", 0) + st.get("fpts_against_decimal", 0) / 100.0

    def rk(r):
        rs = r.get("settings") or {}
        return (-rs.get("wins", 0), -(rs.get("fpts", 0) + rs.get("fpts_decimal", 0) / 100.0))
    sorted_rosters = sorted(rosters, key=rk)
    rank = next((i + 1 for i, r in enumerate(sorted_rosters) if r["roster_id"] == my_roster["roster_id"]), len(rosters))
    rank_pct = rank / len(rosters)
    in_playoffs = rank <= playoff_spots
    line_roster = sorted_rosters[playoff_spots - 1] if len(sorted_rosters) >= playoff_spots else sorted_rosters[-1]
    playoff_line_wins = (line_roster.get("settings") or {}).get("wins", 0)
    total_games_played = sum((r.get("settings") or {}).get("wins", 0) + (r.get("settings") or {}).get("losses", 0) for r in rosters)
    season_started = total_games_played > 0 or current_week > 1

    starter_ids = set(str(pid) for pid in (my_roster.get("starters") or []))
    taxi_ids = set(str(pid) for pid in (my_roster.get("taxi") or []))
    my_starters = [{"id": str(pid), "position": (players_db.get(str(pid)) or {}).get("position", ""),
                    "age": (players_db.get(str(pid)) or {}).get("age"), "pts": proj_map.get(str(pid), 0)}
                   for pid in (my_roster.get("players") or []) if str(pid) in starter_ids]
    my_bench = [{"pts": proj_map.get(str(pid), 0)} for pid in (my_roster.get("players") or [])
                if str(pid) not in starter_ids and str(pid) not in taxi_ids]

    league_avg = sum(sum(proj_map.get(str(pid), 0) for pid in (r.get("starters") or [])) for r in rosters) / len(rosters) if rosters else 0
    my_starter_pts = sum(p["pts"] for p in my_starters)
    pts_vs_avg = my_starter_pts / league_avg if league_avg > 0 else 1
    roster_score = 5 if pts_vs_avg >= 1.15 else 4 if pts_vs_avg >= 1.05 else 3 if pts_vs_avg >= 0.95 else 2 if pts_vs_avg >= 0.85 else 1

    starter_ages = [p["age"] for p in my_starters if p.get("age")]
    avg_age = sum(starter_ages) / len(starter_ages) if starter_ages else 26
    age_score = 5 if 25 <= avg_age <= 28 else 4 if avg_age <= 30 else 3 if avg_age >= 23 else 2

    next_season = str(int(season) + 1)
    picks_next = [p for p in traded_picks if p.get("season") == next_season]
    t_map = {f"{p['round']}-{p['roster_id']}": p["owner_id"] for p in picks_next}
    baseline_cap = sum(round_weight(r) for r in range(1, num_rounds + 1))
    my_cap, missing_rounds = 0, []
    for rnd in range(1, num_rounds + 1):
        owned_count = sum(1 for r in rosters if t_map.get(f"{rnd}-{r['roster_id']}", r["roster_id"]) == my_roster["roster_id"])
        if t_map.get(f"{rnd}-{my_roster['roster_id']}", my_roster["roster_id"]) != my_roster["roster_id"]:
            missing_rounds.append(rnd)
        my_cap += owned_count * round_weight(rnd)
    cap_ratio = my_cap / baseline_cap if baseline_cap > 0 else 1
    draft_score = 5 if cap_ratio >= 1.8 else 4 if cap_ratio >= 1.4 else 3 if cap_ratio >= 0.9 else 2 if cap_ratio >= 0.5 else 1
    if 1 in missing_rounds:
        draft_score = min(draft_score, 2)
    if 1 in missing_rounds and 2 in missing_rounds:
        draft_score = 1

    depth_count = sum(1 for p in my_bench if p["pts"] >= 5)
    depth_score = 5 if depth_count >= 6 else 4 if depth_count >= 4 else 3 if depth_count >= 2 else 2 if depth_count >= 1 else 1

    record_score = 3
    if season_started and games_played > 0:
        wp_score = 5 if win_pct >= 0.70 else 4 if win_pct >= 0.55 else 3 if win_pct >= 0.45 else 2 if win_pct >= 0.30 else 1
        rank_score = 5 if rank_pct <= 0.20 else 4 if rank_pct <= 0.40 else 3 if rank_pct <= 0.60 else 2 if rank_pct <= 0.80 else 1
        sp = games_played / regular_season_weeks
        record_score = max(1, min(5, round(wp_score * (1 - sp * 0.4) + rank_score * (sp * 0.4 + 0.3))))

    roster_composite = roster_score * 0.75 + draft_score * 0.15 + age_score * 0.05 + depth_score * 0.05
    if season_started and games_played > 0:
        sp = min(games_played / regular_season_weeks, 1)
        rec_w = 0.20 * sp
        composite = roster_score * (0.75 - rec_w * 0.5) + record_score * rec_w + draft_score * (0.15 - rec_w * 0.3) + age_score * 0.05 + depth_score * 0.05
    else:
        composite = roster_composite

    tier, tier_color, tier_icon = _tier_of(composite)
    roster_tier, roster_tier_color, roster_tier_icon = _tier_of(roster_composite)

    if composite > 4.0 or (composite > 3.0 and record_score >= 4):
        strategy, strat_color, strat_icon = "Win Now", "#00e5a0", "🔥"
        strat_actions = ["Trade depth and picks for proven starters", "Target aging veterans who want to win now", "Prioritize win-now FAs over upside fliers", "Don't hoard picks — use them as currency"]
    elif composite > 3.0 and record_score < 3:
        strategy, strat_color, strat_icon = "Sell High", "#5c9eff", "📈"
        strat_actions = ["Your roster is stronger than your record — trade from hidden strength", "Other teams undervalue you right now — capitalize", "Sell players at peak value before the market corrects", "Look to acquire assets from teams overrating their hot start"]
    elif composite <= 2.0:
        strategy, strat_color, strat_icon = "Full Rebuild", "#ff5c5c", "🔨"
        strat_actions = ["Sell aging veterans (28+) for picks or young players", "Acquire as many first round picks as possible", "Target youth with high upside on waivers", "Don't trade future picks for win-now pieces"]
    elif composite > 2.0 and record_score >= 4:
        strategy, strat_color, strat_icon = "Trust the Process", "#ff8c42", "⏳"
        strat_actions = ["Your record is outpacing your roster — be cautious", "Don't overpay to win now on a middling roster", "Sell high on players performing above projection", "Build depth while momentum is with you"]
    else:
        strategy, strat_color, strat_icon = "Patience", "#ffb347", "🎯"
        strat_actions = ["Identify your 1-2 weakest positions and target specific upgrades", "Avoid trading multiple picks for one player", "Stay active on waivers — consistency beats big swings", "Monitor contenders for buy-low opportunities after losses"]

    return {
        "wins": wins, "losses": losses, "ties": ties, "games_played": games_played, "win_pct": round(win_pct, 3),
        "fpts": round(fpts, 2), "fpa": round(fpa, 2),
        "rank": rank, "total_teams": len(rosters), "in_playoffs": in_playoffs, "playoff_spots": playoff_spots,
        "playoff_line_wins": playoff_line_wins, "regular_season_weeks": regular_season_weeks,
        "season_started": season_started,
        "scores": {"Roster": roster_score, "Draft": draft_score, "Age": age_score, "Depth": depth_score, "Record": record_score},
        "composite": round(composite, 2), "tier": tier, "tier_color": tier_color, "tier_icon": tier_icon,
        "roster_composite": round(roster_composite, 2), "roster_tier": roster_tier,
        "roster_tier_color": roster_tier_color, "roster_tier_icon": roster_tier_icon,
        "strategy": strategy, "strat_color": strat_color, "strat_icon": strat_icon, "strat_actions": strat_actions,
        "avg_age": round(avg_age, 1), "starter_pts": round(my_starter_pts, 1), "pts_vs_avg": round(pts_vs_avg, 3),
        "missing_rounds": missing_rounds, "cap_ratio": round(cap_ratio, 2),
    }


async def _records_as_of(league, rosters, as_of_week):
    """Rebuilds every roster's record / points for / points against from Sleeper's matchup history,
    counting regular-season weeks 1 .. as_of_week-1 (i.e. standings entering as_of_week).
    Returns copies of the rosters with their 'settings' replaced — the cached rosters are never touched."""
    reg_end = int((league.get("settings") or {}).get("playoff_week_start") or 15) - 1
    weeks = [w for w in range(1, as_of_week) if w <= reg_end]
    tallies = {r["roster_id"]: {"wins": 0, "losses": 0, "ties": 0, "fpts": 0.0, "fpa": 0.0} for r in rosters}
    for wk_m in await asyncio.gather(*[get_matchups(league["league_id"], w) for w in weeks]):
        if not wk_m or all((m.get("points") or 0) == 0 for m in wk_m):
            continue   # week not played (or no data)
        pairs = {}
        for m in wk_m:
            if m.get("matchup_id") is not None:
                pairs.setdefault(m["matchup_id"], []).append(m)
        for pair in pairs.values():
            if len(pair) != 2:
                continue
            a, b = pair
            pa, pb = float(a.get("points") or 0), float(b.get("points") or 0)
            for me, opp, mp, op in ((a, b, pa, pb), (b, a, pb, pa)):
                t = tallies.get(me["roster_id"])
                if t is None:
                    continue
                t["fpts"] += mp; t["fpa"] += op
                t["wins" if mp > op else "losses" if mp < op else "ties"] += 1
    out = []
    for r in rosters:
        t = tallies[r["roster_id"]]
        st = dict(r.get("settings") or {})
        st.update({"wins": t["wins"], "losses": t["losses"], "ties": t["ties"],
                   "fpts": int(t["fpts"]), "fpts_decimal": round((t["fpts"] % 1) * 100),
                   "fpts_against": int(t["fpa"]), "fpts_against_decimal": round((t["fpa"] % 1) * 100)})
        out.append({**r, "settings": st})
    return out


async def _evaluate_all(req_username, week_override=None, as_of=False):
    """Fetches + evaluates every league. Returns (user, season, current_week, [(league, my_team_name, eval)]).
    as_of=True: when a past week is requested, records/standings are rebuilt as of that week
    (roster strength still uses today's rosters — Sleeper keeps no roster history)."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req_username)
    user_id = user["user_id"]
    week = week_override or current_week
    rebuild = as_of and week < current_week
    proj_array = await get_projections(season, week)
    out = []
    for league in leagues:
        proj_map = build_proj_map(proj_array, league.get("scoring_settings") or {})
        rosters, league_users, traded_picks = await asyncio.gather(
            get_rosters(league["league_id"]), get_league_users(league["league_id"]), get_traded_picks(league["league_id"])
        )
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        if rebuild:
            rosters = await _records_as_of(league, rosters, week)
            my_roster = next(r for r in rosters if r["owner_id"] == user_id)
        my_user = next((u for u in league_users if u["user_id"] == user_id), None)
        my_team_name = (my_user or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")
        ev = _evaluate_league(league, my_roster, rosters, traded_picks, players_db, proj_map, season,
                              week if rebuild else current_week)
        ev["league_id"] = league["league_id"]
        out.append((league, my_team_name, ev))
    return user, season, current_week, out


# ── OVERVIEW (Contender + Strategy) ───────────────────────────────────────────

@router.post("/analysis/overview")
async def get_overview(req: UserRequest):
    user, season, current_week, evals = await _evaluate_all(req.username, req.week)
    results = []
    for league, my_team_name, ev in evals:
        results.append({
            "league": league["name"], "team": my_team_name,
            "record": f"{ev['wins']}-{ev['losses']}" + (f"-{ev['ties']}" if ev["ties"] else ""),
            "rank": ev["rank"], "total_teams": ev["total_teams"], "in_playoffs": ev["in_playoffs"],
            "composite": ev["composite"], "tier": ev["tier"], "tier_color": ev["tier_color"], "tier_icon": ev["tier_icon"],
            "strategy": ev["strategy"], "strat_color": ev["strat_color"], "strat_icon": ev["strat_icon"],
            "strat_actions": ev["strat_actions"], "scores": ev["scores"],
            "avg_age": ev["avg_age"], "starter_pts": ev["starter_pts"], "pts_vs_avg": ev["pts_vs_avg"],
        })
    results.sort(key=lambda r: {"Win Now": 0, "Sell High": 1, "Patience": 2, "Trust the Process": 3, "Full Rebuild": 4}.get(r["strategy"], 9))
    return {"results": results}


# ── TIER RECORDS (are my tiers earning their record?) ─────────────────────────

PYTH_EXP = 2.37   # Pythagorean exponent tuned for fantasy scoring variance

def _tier_record_verdict(ev):
    """
    Compares the ROSTER tier (record excluded) against the actual record and
    returns a status + forward recommendation.
    """
    tier = ev["roster_tier"]
    gp, wins, ties = ev["games_played"], ev["wins"], ev["ties"]
    wp = ev["win_pct"]
    rsw = ev["regular_season_weeks"]
    games_left = max(0, rsw - gp)
    progress = gp / rsw if rsw else 0

    exp_wp = None; exp_wins = None; luck = None
    if ev["fpts"] > 0 and ev["fpa"] > 0 and gp > 0:
        exp_wp = ev["fpts"] ** PYTH_EXP / (ev["fpts"] ** PYTH_EXP + ev["fpa"] ** PYTH_EXP)
        exp_wins = round(exp_wp * gp, 1)
        luck = round(wins + 0.5 * ties - exp_wins, 1)

    games_back = 0 if ev["in_playoffs"] else max(0, ev["playoff_line_wins"] - wins)
    reachable = games_back == 0 or games_back < games_left   # tied on games needs a tiebreak; equal = need a miracle

    A = {}  # status -> (color, headline, actions)
    A["PRESEASON"]    = ("#8b91a8", "No games played yet — nothing to judge.", [])
    A["ON TRACK"]     = ("#00e5a0", "Roster tier and record agree. Stay the course.",
                         ["Keep the lineup tight — no reason to churn", "Buy low from contenders coming off 2–3 straight losses", "Don't overpay for marginal upgrades"])
    A["HOLD — UNLUCKY"] = ("#ffb347", "Elite roster, losing record, but points say you should be winning. It's early — do not blow it up.",
                         ["Hold every core piece; the record will regress toward your points", "Use the perception dip: buy one more starter from a panicking rival", "Audit lineup decisions — was it luck or bench points?"])
    A["RETOOL"]       = ("#ff8c42", "Roster says contender, record says no, and it's no longer early. Move 1–2 pieces while their value holds — keep the core.",
                         ["Sell your oldest high-value starter (28+) for a younger starter + pick", "Fix the single weakest lineup slot via trade, not waivers", "Set a hard deadline: if still under .500 in 2 weeks, go to fire sale"])
    A["LAST CALL"]    = ("#ff5c5c", "Late season, under .500, playoffs still mathematically reachable. Decide this week: all-in or sell.",
                         ["Within 1 game of the line: buy one difference-maker for picks", "More than 1 game back: start the fire sale now, before other sellers flood the market", "Stop spending FAAB on rentals"])
    A["FIRE SALE"]    = ("#ff5c5c", "Strong roster, losing record, and the playoffs are out of reach. Convert value into futures before it decays.",
                         ["Sell every starter 27+ with real trade value for 1st-round picks or players ≤24", "Move RBs first — RB value decays fastest", "Target the next-year 1sts of teams sitting 2nd–4th: they think they're contending", "Don't spend FAAB on win-now pickups; stash youth"])
    A["OVERACHIEVING"]= ("#5c9eff", "Middling roster with a winning record. Enjoy it, but sell into it — don't buy.",
                         ["Sell any player scoring well above projection", "Don't trade picks to 'push' — the roster doesn't support it", "Bank the wins; use them as leverage in trade talks"])
    A["PIVOT TO REBUILD"] = ("#ff5c5c", "Middling roster, losing record, playoffs gone. This is the moment to commit to a rebuild.",
                         ["Sell all vets 27+ for picks", "Accumulate next-year 1sts and 2nds", "Prioritize youth on waivers over any win-now pickup"])
    A["ON SCHEDULE"]  = ("#8b91a8", "Rebuilding and losing — that's the plan. Keep accumulating.",
                         ["Keep selling vets on hot streaks", "Target rookies and 2nd-year players on waivers", "Don't get tempted into win-now trades"])
    A["AHEAD OF SCHEDULE"] = ("#5c9eff", "Rebuilding roster with a winning record. Don't abandon the plan for a hot start — sell into it.",
                         ["Sell the vets driving the wins while their value is inflated", "Don't trade future picks to chase a fluke season", "If still winning at midseason, re-evaluate — but stay disciplined"])

    if gp == 0:
        status = "PRESEASON"
    elif tier in ("Juggernaut", "Contender"):
        if wp >= 0.5:
            status = "ON TRACK"
        elif not reachable:
            status = "FIRE SALE"
        elif progress < 0.4 and luck is not None and luck <= -0.75:
            status = "HOLD — UNLUCKY"
        elif progress < 0.6:
            status = "RETOOL"
        else:
            status = "LAST CALL"
    elif tier == "Fringe":
        if wp >= 0.5:
            status = "OVERACHIEVING"
        elif not reachable:
            status = "PIVOT TO REBUILD"
        else:
            status = "RETOOL"
    else:  # Rebuild
        status = "ON SCHEDULE" if wp < 0.5 else "AHEAD OF SCHEDULE"

    color, headline, actions = A[status]
    flagged = status in ("FIRE SALE", "RETOOL", "LAST CALL", "HOLD — UNLUCKY", "PIVOT TO REBUILD")
    return {
        "status": status, "status_color": color, "headline": headline, "actions": actions, "flagged": flagged,
        "exp_win_pct": round(exp_wp, 3) if exp_wp is not None else None,
        "exp_wins": exp_wins, "luck": luck,
        "games_left": games_left, "games_back": games_back, "reachable": reachable, "progress": round(progress, 2),
    }


@router.post("/analysis/tier-records")
async def get_tier_records(req: UserRequest):
    user, season, current_week, evals = await _evaluate_all(req.username, req.week)
    results = []
    for league, my_team_name, ev in evals:
        v = _tier_record_verdict(ev)
        results.append({
            "league": league["name"], "team": my_team_name,
            "record": f"{ev['wins']}-{ev['losses']}" + (f"-{ev['ties']}" if ev["ties"] else ""),
            "wins": ev["wins"], "losses": ev["losses"], "ties": ev["ties"], "games_played": ev["games_played"], "win_pct": ev["win_pct"],
            "fpts": ev["fpts"], "fpa": ev["fpa"],
            "rank": ev["rank"], "total_teams": ev["total_teams"], "in_playoffs": ev["in_playoffs"], "playoff_spots": ev["playoff_spots"],
            "tier": ev["roster_tier"], "tier_color": ev["roster_tier_color"], "tier_icon": ev["roster_tier_icon"],
            "roster_composite": ev["roster_composite"], "blended_tier": ev["tier"],
            "scores": ev["scores"], "avg_age": ev["avg_age"], "pts_vs_avg": ev["pts_vs_avg"],
            **v,
        })

    tier_order = {"Juggernaut": 0, "Contender": 1, "Fringe": 2, "Rebuild": 3}
    results.sort(key=lambda r: (tier_order.get(r["tier"], 9), r["win_pct"], -r["roster_composite"]))

    by_tier = {}
    for r in results:
        t = by_tier.setdefault(r["tier"], {"tier": r["tier"], "color": r["tier_color"], "icon": r["tier_icon"],
                                          "leagues": 0, "wins": 0, "losses": 0, "ties": 0, "flagged": 0, "under_500": 0})
        t["leagues"] += 1; t["wins"] += r["wins"]; t["losses"] += r["losses"]; t["ties"] += r["ties"]
        t["flagged"] += 1 if r["flagged"] else 0
        t["under_500"] += 1 if r["games_played"] > 0 and r["win_pct"] < 0.5 else 0
    for t in by_tier.values():
        g = t["wins"] + t["losses"] + t["ties"]
        t["win_pct"] = round((t["wins"] + 0.5 * t["ties"]) / g, 3) if g else None

    summary = {
        "leagues": len(results),
        "flagged": sum(1 for r in results if r["flagged"]),
        "fire_sale": sum(1 for r in results if r["status"] in ("FIRE SALE", "PIVOT TO REBUILD")),
        "on_track": sum(1 for r in results if r["status"] in ("ON TRACK", "ON SCHEDULE")),
        "overachieving": sum(1 for r in results if r["status"] in ("OVERACHIEVING", "AHEAD OF SCHEDULE")),
        "by_tier": [by_tier[t] for t in ("Juggernaut", "Contender", "Fringe", "Rebuild") if t in by_tier],
    }
    return {"week": current_week, "summary": summary, "results": results}


# ── TEAM DEEP DIVE (one league, one team, everything) ─────────────────────────

def _grade(ratio):
    return "A" if ratio >= 1.15 else "B" if ratio >= 1.05 else "C" if ratio >= 0.95 else "D" if ratio >= 0.85 else "F"

def _win_prob(diff):
    return round(1 / (1 + 2.71828 ** (-diff / 8)) * 100)


@router.post("/analysis/team-deep-dive")
async def get_team_deep_dive(req: UserLeagueRequest):
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    q = (req.league_name or "").strip().lower()
    if not q:
        raise HTTPException(status_code=400, detail="League name is required for a deep dive")

    league = next((l for l in leagues if l["name"].strip().lower() == q), None) \
          or next((l for l in leagues if q in l["name"].lower()), None)
    if not league:
        raise HTTPException(status_code=404, detail=f'No league matching "{req.league_name}". Your leagues: ' + ", ".join(l["name"] for l in leagues))

    ss = league.get("scoring_settings") or {}
    roster_positions = league.get("roster_positions", [])
    starter_slots = [x for x in roster_positions if x not in ("BN", "IR", "TAXI")]
    playoff_week_start = league.get("settings", {}).get("playoff_week_start", 15)
    reg_end = playoff_week_start - 1
    num_rounds = league.get("settings", {}).get("draft_rounds", 4)
    is_dynasty = league.get("settings", {}).get("type", 0) == 2
    scoring_type = "PPR" if ss.get("rec", 0) >= 1 else "Half PPR" if ss.get("rec", 0) >= 0.5 else "Standard"
    weeks_done = max(0, min(week, current_week) - 1)

    # ── fetch everything for this league in parallel ──
    past_weeks = list(range(1, weeks_done + 1))
    future_weeks = list(range(week, reg_end + 1))
    fetches = [get_rosters(league["league_id"]), get_league_users(league["league_id"]), get_traded_picks(league["league_id"]),
               get_projections(season, week), get_stats(season, week)]
    fetches += [get_matchups(league["league_id"], w) for w in past_weeks + future_weeks]
    fetches += [get_stats(season, w) for w in past_weeks]
    res = await asyncio.gather(*fetches)
    rosters, league_users, traded_picks, proj_array, stats_array = res[:5]
    mu = res[5:5 + len(past_weeks) + len(future_weeks)]
    past_matchups = dict(zip(past_weeks, mu[:len(past_weeks)]))
    future_matchups = dict(zip(future_weeks, mu[len(past_weeks):]))
    past_stats = dict(zip(past_weeks, res[5 + len(mu):]))

    my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
    if not my_roster:
        raise HTTPException(status_code=404, detail=f"You don't have a team in {league['name']}")
    user_lookup = {u["user_id"]: u for u in league_users}
    roster_lookup = {r["roster_id"]: r for r in rosters}
    def team_name_of(roster):
        u = user_lookup.get((roster or {}).get("owner_id"))
        return (u or {}).get("metadata", {}).get("team_name") or (u or {}).get("display_name") or f"Roster {(roster or {}).get('roster_id')}"
    my_team_name = team_name_of(my_roster)

    proj_map = build_proj_map(proj_array, ss)
    stats_map = build_stats_map(stats_array)
    has_played = lambda pid: stats_map.get(str(pid), {}).get("gp", 0) >= 1

    # ── evaluation + verdict (same engine as Overview / Tier Records) ──
    ev = _evaluate_league(league, my_roster, rosters, traded_picks, players_db, proj_map, season, current_week)
    verdict = _tier_record_verdict(ev)

    # ── YTD per player (league scoring) ──
    ytd = {}
    for w, arr in past_stats.items():
        for pid, st in build_stats_map(arr).items():
            acc = ytd.setdefault(pid, {"pts": 0.0, "gp": 0})
            acc["pts"] += sum(ss.get(k, 0) * v for k, v in st.items() if isinstance(v, (int, float)))
            acc["gp"] += 1 if st.get("gp", 0) >= 1 else 0

    # ── roster ──
    my_matchup = next((m for m in (future_matchups.get(week) or past_matchups.get(week) or []) if m["roster_id"] == my_roster["roster_id"]), None)
    starters_ordered = [str(x) for x in ((my_matchup or my_roster).get("starters") or [])]
    starter_set = set(starters_ordered)
    taxi_ids = set(str(x) for x in (my_roster.get("taxi") or []))
    reserve_ids = set(str(x) for x in (my_roster.get("reserve") or []))
    slot_of = {}
    for i, pid in enumerate(starters_ordered):
        if pid and pid != "0" and i < len(starter_slots):
            slot_of[pid] = starter_slots[i]

    roster = []
    for pid in (my_roster.get("players") or []):
        pid = str(pid)
        p = players_db.get(pid)
        if not p:
            continue
        y = ytd.get(pid, {"pts": 0.0, "gp": 0})
        roster.append({
            "id": pid, "name": player_name(p), "position": p.get("position", "UNK"), "team": p.get("team") or "FA",
            "age": p.get("age"), "years_exp": p.get("years_exp"), "injury_status": p.get("injury_status"),
            "bye_week": p.get("bye_week"), "proj": proj_map.get(pid, 0),
            "ytd_pts": round(y["pts"], 1), "ytd_gp": y["gp"], "ytd_avg": round(y["pts"] / y["gp"], 1) if y["gp"] else 0,
            "role": "taxi" if pid in taxi_ids else "ir" if pid in reserve_ids else "starter" if pid in starter_set else "bench",
            "slot": slot_of.get(pid), "has_played": has_played(pid),
        })
    roster.sort(key=lambda x: (-(x["role"] == "starter"), x["position"], -x["proj"]))

    # ── position groups vs league ──
    POS = list(ALL_POS)
    lg_pos_avg = {}
    for pos in POS:
        vals = []
        for r in rosters:
            pts = [proj_map.get(str(x), 0) for x in (r.get("starters") or []) if (players_db.get(str(x)) or {}).get("position") == pos]
            if pts:
                vals.append(sum(pts) / len(pts))
        lg_pos_avg[pos] = sum(vals) / len(vals) if vals else 0
    position_groups = []
    for pos in POS:
        mine = [x for x in roster if x["position"] == pos and x["role"] != "taxi"]
        if not mine and lg_pos_avg[pos] == 0:
            continue
        st = [x for x in mine if x["role"] == "starter"]
        my_avg = sum(x["proj"] for x in st) / len(st) if st else 0
        ratio = my_avg / lg_pos_avg[pos] if lg_pos_avg[pos] > 0 else (1 if st else 0)
        dedicated = sum(1 for x in starter_slots if x == pos)
        flex_el = sum(1 for x in starter_slots if x != pos and pos in SLOT_ELIGIBILITY.get(x, []))
        startable_depth = sum(1 for x in mine if x["role"] == "bench" and x["proj"] >= lg_pos_avg[pos] * 0.8)
        starter_quality = sum(1 for x in mine if x["role"] in ("starter", "bench") and lg_pos_avg[pos] > 0 and x["proj"] >= lg_pos_avg[pos] * 0.9)
        position_groups.append({
            "position": pos, "grade": _grade(ratio) if st else ("F" if dedicated else "—"),
            "my_avg": round(my_avg, 1), "league_avg": round(lg_pos_avg[pos], 1), "ratio": round(ratio, 2),
            "count": len(mine), "starters": len(st), "dedicated_slots": dedicated, "flex_slots": flex_el,
            "startable_depth": startable_depth, "starter_quality": starter_quality,
            "surplus": starter_quality > dedicated + 1,
            "need": (ratio < 0.9 and dedicated > 0) or (dedicated > 0 and not st),
            "players": mine,
        })

    # ── this week's lineup ──
    pool = [{"id": x["id"], "name": x["name"], "position": x["position"], "team": x["team"], "pts": x["proj"],
             "injury_status": x["injury_status"], "is_starter": x["role"] == "starter"} for x in roster if x["role"] in ("starter", "bench")]
    lineup = compute_lineup(starter_slots, starters_ordered, pool, has_played, key="pts")
    moves, _ = lineup_moves(lineup)
    cur_pts = round(sum((x["current"] or {}).get("pts", 0) for x in lineup), 1)
    opt_pts = round(sum((x["optimal"] or {}).get("pts", 0) for x in lineup), 1)
    zero_starters = [x for x in roster if x["role"] == "starter" and x["proj"] <= 0 and not x["has_played"]]
    injured_starters = [x for x in roster if x["role"] == "starter" and (x["injury_status"] or "").lower() in ("out", "ir", "pup", "sus", "doubtful")]

    # ── season log with hindsight efficiency ──
    log = []
    for w in past_weeks:
        ms = past_matchups.get(w) or []
        m = next((x for x in ms if x["roster_id"] == my_roster["roster_id"]), None)
        if not m:
            continue
        opp = next((x for x in ms if x.get("matchup_id") == m.get("matchup_id") and x["roster_id"] != m["roster_id"]), None)
        pp = m.get("players_points") or {}
        wk_pool = [{"id": str(pid), "position": (players_db.get(str(pid)) or {}).get("position", "UNK"), "pts": pp.get(str(pid), 0)}
                   for pid in (m.get("players") or [])]
        st_ordered = [str(x) for x in (m.get("starters") or [])]
        hind = compute_lineup(starter_slots, st_ordered, wk_pool, lambda pid: False, key="pts")
        optimal = round(sum((x["optimal"] or {}).get("pts", 0) for x in hind), 2)
        mine = round(m.get("points", 0) or 0, 2)
        oppp = round(opp.get("points", 0) or 0, 2) if opp else None
        if mine == 0 and (oppp or 0) == 0:
            continue                       # week not scored (data missing) — don't count it
        tied = oppp is not None and mine == oppp
        won = None if (oppp is None or tied) else (mine > oppp)
        log.append({
            "week": w, "my_pts": mine, "opp_pts": oppp, "opp_name": team_name_of(roster_lookup.get((opp or {}).get("roster_id"))),
            "won": won, "tied": tied, "optimal_pts": optimal,
            "left_on_bench": round(max(0, optimal - mine), 2),
            "efficiency": round(mine / optimal * 100, 1) if optimal > 0 else 100.0,
            "cost_the_game": bool(won is False and oppp is not None and optimal > oppp),
        })
    total_left = round(sum(x["left_on_bench"] for x in log), 1)
    games_cost = sum(1 for x in log if x["cost_the_game"])
    avg_eff = round(sum(x["efficiency"] for x in log) / len(log), 1) if log else None

    # ── remaining schedule ──
    strength = {r["roster_id"]: sum(proj_map.get(str(x), 0) for x in (r.get("starters") or [])) for r in rosters}
    my_strength = sum(proj_map.get(x, 0) for x in starters_ordered if x and x != "0") or strength.get(my_roster["roster_id"], 0)
    schedule = []
    for w in future_weeks:
        ms = future_matchups.get(w) or []
        m = next((x for x in ms if x["roster_id"] == my_roster["roster_id"]), None)
        if not m:
            continue
        opp = next((x for x in ms if x.get("matchup_id") == m.get("matchup_id") and x["roster_id"] != m["roster_id"]), None)
        if not opp:
            continue
        opp_r = roster_lookup.get(opp["roster_id"]) or {}
        os_ = opp_r.get("settings") or {}
        opp_str = strength.get(opp["roster_id"], 0)
        schedule.append({
            "week": w, "opp_name": team_name_of(opp_r), "opp_record": f"{os_.get('wins', 0)}-{os_.get('losses', 0)}",
            "my_proj": round(my_strength, 1), "opp_proj": round(opp_str, 1),
            "win_prob": _win_prob(my_strength - opp_str), "is_current": w == week,
        })
    exp_remaining_wins = round(sum(x["win_prob"] for x in schedule) / 100, 1)
    proj_final_wins = round(ev["wins"] + exp_remaining_wins, 1)
    proj_final_losses = round(ev["losses"] + len(schedule) - exp_remaining_wins, 1)
    sched_strength = round(sum(x["opp_proj"] for x in schedule) / len(schedule), 1) if schedule else None
    lg_avg_strength = round(sum(strength.values()) / len(strength), 1) if strength else None

    # ── draft capital (next season) ──
    next_season = str(int(season) + 1)
    t_map = {f"{p['round']}-{p['roster_id']}": p["owner_id"] for p in traded_picks if p.get("season") == next_season}
    picks = []
    for rnd in range(1, num_rounds + 1):
        for r in rosters:
            owner = t_map.get(f"{rnd}-{r['roster_id']}", r["roster_id"])
            if owner == my_roster["roster_id"]:
                picks.append({"round": rnd, "original_owner": team_name_of(r), "own": r["roster_id"] == my_roster["roster_id"]})
    traded_away = [{"round": rnd, "to": team_name_of(roster_lookup.get(t_map[f"{rnd}-{my_roster['roster_id']}"]))}
                   for rnd in range(1, num_rounds + 1)
                   if t_map.get(f"{rnd}-{my_roster['roster_id']}", my_roster["roster_id"]) != my_roster["roster_id"]]

    # ── trade assets ──
    def is_vet(x):
        a = x.get("age") or 0
        return a >= 26 if x["position"] == "RB" else a >= 27
    sell_candidates = sorted(
        [x for x in roster if x["role"] in ("starter", "bench") and is_vet(x) and x["proj"] >= lg_pos_avg.get(x["position"], 0) * 0.9 and x["proj"] > 0],
        key=lambda x: -x["proj"])[:6]
    young_core = sorted(
        [x for x in roster if (x.get("age") or 99) <= 25 and x["proj"] >= lg_pos_avg.get(x["position"], 0) * 0.9 and x["proj"] > 0],
        key=lambda x: -x["proj"])[:6]
    needs = [g["position"] for g in position_groups if g["need"]]
    surplus = [g["position"] for g in position_groups if g["surplus"]]

    # ── deep-dive verdict text: reuse tier verdict + specifics ──
    specifics = []
    if verdict["status"] in ("FIRE SALE", "PIVOT TO REBUILD") and sell_candidates:
        specifics.append("Sell first: " + ", ".join(f"{x['name']} ({x['position']}, {x['age']})" for x in sell_candidates[:3]))
    if verdict["status"] in ("RETOOL", "LAST CALL") and needs:
        specifics.append("Fix via trade: " + ", ".join(needs) + (f" — pay with {', '.join(surplus)} depth" if surplus else ""))
    if verdict["status"] == "HOLD — UNLUCKY" and total_left >= 10:
        specifics.append(f"{total_left} pts left on the bench this season — some of the 'bad luck' is lineup management")
    if games_cost:
        specifics.append(f"Lineup decisions cost {games_cost} game{'s' if games_cost != 1 else ''} this season")
    if zero_starters:
        specifics.append("Zero-point starters this week: " + ", ".join(x["name"] for x in zero_starters))
    if traded_away and 1 in [t["round"] for t in traded_away]:
        specifics.append(f"You do not own your {next_season} 1st — a full tank has less payoff")

    return {
        "league": {"name": league["name"], "id": league["league_id"], "format": f"{'Dynasty' if is_dynasty else 'Redraft'} · {scoring_type} · {len(rosters)} teams",
                   "starter_slots": starter_slots, "playoff_spots": ev["playoff_spots"], "regular_season_weeks": reg_end},
        "team": my_team_name, "week": week, "season": season,
        "record": f"{ev['wins']}-{ev['losses']}" + (f"-{ev['ties']}" if ev["ties"] else ""), "win_pct": ev["win_pct"],
        "rank": ev["rank"], "total_teams": ev["total_teams"], "in_playoffs": ev["in_playoffs"],
        "fpts": ev["fpts"], "fpa": ev["fpa"], "avg_age": ev["avg_age"], "pts_vs_avg": ev["pts_vs_avg"],
        "tier": ev["roster_tier"], "tier_color": ev["roster_tier_color"], "tier_icon": ev["roster_tier_icon"],
        "blended_tier": ev["tier"], "roster_composite": ev["roster_composite"], "composite": ev["composite"],
        "scores": ev["scores"], "strategy": ev["strategy"], "strat_color": ev["strat_color"], "strat_icon": ev["strat_icon"],
        "verdict": verdict, "specifics": specifics,
        "position_groups": position_groups, "needs": needs, "surplus": surplus,
        "lineup": {"current_pts": cur_pts, "optimal_pts": opt_pts, "gain": round(opt_pts - cur_pts, 1), "moves": moves,
                   "slots": [{"slot": x["slot"], "player": x["optimal"], "locked": x["locked"]} for x in lineup],
                   "zero_starters": zero_starters, "injured_starters": injured_starters},
        "season_log": log, "total_left_on_bench": total_left, "games_cost_by_lineup": games_cost, "avg_efficiency": avg_eff,
        "schedule": schedule, "exp_remaining_wins": exp_remaining_wins, "proj_final": f"{proj_final_wins}-{proj_final_losses}",
        "schedule_strength": sched_strength, "league_avg_strength": lg_avg_strength,
        "draft": {"season": next_season, "picks": picks, "traded_away": traded_away, "rounds": num_rounds},
        "sell_candidates": sell_candidates, "young_core": young_core,
        "roster": roster,
    }


# ── SEASON FORECAST ───────────────────────────────────────────────────────────

@router.post("/analysis/season-forecast")
async def get_season_forecast(req: UserRequest):
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    baseline_week = current_week if current_week > 0 else 1

    proj_array = await get_projections(season, baseline_week)
    results = []

    for league in leagues:
        ss = league.get("scoring_settings") or {}
        proj_map = build_proj_map(proj_array, ss)
        playoff_week_start = league.get("settings", {}).get("playoff_week_start", 15)
        regular_season_end = playoff_week_start - 1
        playoff_spots = league.get("settings", {}).get("playoff_teams", 6)

        rosters, league_users = await asyncio.gather(
            get_rosters(league["league_id"]),
            get_league_users(league["league_id"])
        )

        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue

        user_lookup = {u["user_id"]: u for u in league_users}

        def proj_score(roster):
            return sum(proj_map.get(str(pid), 0) for pid in (roster.get("starters") or []))

        my_proj = proj_score(my_roster)
        wins = my_roster.get("settings", {}).get("wins", 0)
        losses = my_roster.get("settings", {}).get("losses", 0)
        games_played = wins + losses
        weeks_remaining = max(0, regular_season_end - (current_week - 1))

        # Build proj scores for all teams
        all_proj_scores = [(r["roster_id"], proj_score(r)) for r in rosters]
        other_scores = [s for rid, s in all_proj_scores if rid != my_roster["roster_id"]]

        # Simulate remaining weeks — rotate through opponents
        proj_wins = wins
        proj_losses = losses
        import random
        random.seed(my_roster["roster_id"])  # deterministic per roster
        opponents = other_scores * ((weeks_remaining // max(len(other_scores), 1)) + 2)
        random.shuffle(opponents)
        for i in range(weeks_remaining):
            opp_score = opponents[i % len(opponents)] if opponents else my_proj
            if my_proj > opp_score:
                proj_wins += 1
            else:
                proj_losses += 1

        _mu = user_lookup.get(user_id)
        my_team_name = (_mu or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")
        results.append({
            "league": league["name"],
            "team": my_team_name,
            "current_record": f"{wins}-{losses}",
            "projected_record": f"{proj_wins}-{proj_losses}",
            "proj_wins": proj_wins,
            "proj_losses": proj_losses,
            "my_proj_score": round(my_proj, 1),
            "weeks_remaining": weeks_remaining,
            "in_playoffs": wins <= playoff_spots,
        })

    return {"results": results}

# ── DRAFT DATA ────────────────────────────────────────────────────────────────

async def _safe_draft(d):
    try:
        return await get_draft(d["draft_id"])
    except Exception:
        return None


@router.post("/analysis/draft-picks")
async def get_draft_picks_report(req: UserRequest):   # (named so it doesn't hide sleeper_client.get_draft_picks)
    """Every rookie-draft pick you hold for the next three drafts, in every league: your own picks you still have
    plus picks you acquired, and a list of your own picks you've traded away."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    fetched = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"]),
                                                    get_traded_picks(lg["league_id"]), get_drafts(lg["league_id"])) for lg in leagues])
    # Upcoming drafts whose order is set: fetch the full draft to read slot → roster
    upcoming = {}
    for lg, (_, _, _, drafts) in zip(leagues, fetched):
        for d in drafts or []:
            if d.get("status") in ("pre_draft", "drafting", "paused") and d.get("type") != "auction":
                upcoming[(lg["league_id"], str(d.get("season")))] = d
    details = await asyncio.gather(*[_safe_draft(d) for d in upcoming.values()])
    for k, det in zip(list(upcoming), details):
        if det:
            upcoming[k] = {**upcoming[k], **det}
    results = []
    for lg, (rosters, league_users, traded_picks, _drafts) in zip(leagues, fetched):
        my = next((r for r in rosters if r.get("owner_id") == user_id), None)
        if not my:
            continue
        me = my["roster_id"]
        rounds = int((lg.get("settings") or {}).get("draft_rounds") or 4)
        lg_season = int(lg.get("season") or season)
        # before/during this league-year's draft, that draft is still ahead; otherwise next year's is the first
        first = lg_season if lg.get("status") in ("pre_draft", "drafting") else lg_season + 1
        years = [str(first + i) for i in range(3)]          # Sleeper tracks three future drafts
        tname = {r["roster_id"]: _team_name(r, league_users, f"Team {r['roster_id']}") for r in rosters}
        owner_of = {}
        for tp in traded_picks or []:
            if str(tp.get("season")) in years:
                owner_of[(str(tp["season"]), tp.get("round"), tp.get("roster_id"))] = tp.get("owner_id")
        # draft slot of each original roster, for years whose draft order is set
        slot_of = {}
        for yr in years:
            d = upcoming.get((lg["league_id"], yr))
            if not d:
                continue
            sm = {}
            for sl, rid in (d.get("slot_to_roster_id") or {}).items():
                if rid is not None:
                    sm[int(rid)] = int(sl)
            if not sm:
                by_user = {r.get("owner_id"): r["roster_id"] for r in rosters}
                for uid, sl in (d.get("draft_order") or {}).items():
                    if uid in by_user:
                        sm[by_user[uid]] = int(sl)
            if sm:
                ds = d.get("settings") or {}
                slot_of[yr] = (sm, int(ds.get("teams") or len(rosters)), d.get("type") or "linear", int(ds.get("reversal_round") or 0))

        def pick_no(yr, rnd, orig):
            """'1.01' style label: round . pick-in-round (snake / 3rd-round-reversal aware)."""
            if yr not in slot_of or orig not in slot_of[yr][0]:
                return None, None
            sm, teams, typ, rev = slot_of[yr]
            slot = sm[orig]
            flip = (typ == "snake" and rnd % 2 == 0)
            if rev and rnd >= rev:
                flip = not flip
            pos = teams + 1 - slot if flip else slot
            return f"{rnd}.{pos:02d}", (rnd - 1) * teams + pos

        held, traded_away = [], []
        for yr in years:
            for rnd in range(1, rounds + 1):
                for r in rosters:
                    orig = r["roster_id"]
                    owner = owner_of.get((yr, rnd, orig), orig)
                    label, overall = pick_no(yr, rnd, orig)
                    if owner == me:
                        held.append({"season": yr, "round": rnd, "own": orig == me, "pick": label, "overall": overall,
                                     "original_owner": "Own" if orig == me else tname.get(orig, f"Team {orig}")})
                    elif orig == me:
                        traded_away.append({"season": yr, "round": rnd, "pick": label, "overall": overall,
                                            "to": tname.get(owner, f"Team {owner}")})
        held.sort(key=lambda x: (x["season"], x["round"], x["overall"] or 999, not x["own"]))
        traded_away.sort(key=lambda x: (x["season"], x["round"], x["overall"] or 999))
        results.append({"league": lg["name"], "team": tname.get(me, user.get("display_name", "")),
                        "seasons": years, "rounds": rounds, "order_set": sorted(slot_of), "upcoming_picks": held, "traded_away": traded_away,
                        "firsts": sum(1 for x in held if x["round"] == 1),
                        "acquired": sum(1 for x in held if not x["own"])})
    return {"results": results,
            "summary": {"picks": sum(len(r["upcoming_picks"]) for r in results),
                        "firsts": sum(r["firsts"] for r in results),
                        "acquired": sum(r["acquired"] for r in results),
                        "traded_away": sum(len(r["traded_away"]) for r in results),
                        "leagues": len(results)},
            "note": "Next three rookie drafts per league (what Sleeper tracks). Own = your original pick you still hold. Pick numbers (1.01) appear once a draft's order is set."}

@router.post("/analysis/draft-dates")
async def get_draft_dates(req: UserRequest):
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    results = []

    for league in leagues:
        drafts = await get_drafts(league["league_id"])
        for d in drafts:
            results.append({
                "league": league["name"],
                "draft_id": d.get("draft_id"),
                "status": d.get("status"),
                "type": d.get("type"),
                "start_time": d.get("start_time"),
                "season": d.get("season"),
            })

    return {"results": results}

@router.post("/analysis/live-draft")
async def get_live_draft(req: UserRequest):
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    results = []

    for league in leagues:
        drafts = await get_drafts(league["league_id"])
        in_progress = [d for d in drafts if d.get("status") in ("drafting", "paused")]
        if not in_progress:
            continue

        rosters, league_users = await asyncio.gather(
            get_rosters(league["league_id"]),
            get_league_users(league["league_id"])
        )
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)

        for draft in in_progress:
            picks, draft_detail, traded = await asyncio.gather(
                get_draft_picks(draft["draft_id"]),
                get_draft(draft["draft_id"]),
                get_draft_traded_picks(draft["draft_id"])
            )

            num_teams = draft_detail.get("settings", {}).get("teams", len(rosters))
            slot_to_roster = draft_detail.get("slot_to_roster_id") or {}
            roster_to_user = {r["roster_id"]: r["owner_id"] for r in rosters}
            user_lookup = {u["user_id"]: u for u in league_users}

            traded_map = {f"{p['round']}-{p['roster_id']}": p["owner_id"] for p in traded if p.get("season") == draft_detail.get("season")}
            is_snake = draft_detail.get("type") == "snake"

            def get_pick_owner(pick_num):
                round_idx = (pick_num - 1) // num_teams
                rnd = round_idx + 1
                pos = ((pick_num - 1) % num_teams) + 1
                slot = (num_teams - pos + 1) if (is_snake and round_idx % 2 == 1) else pos
                orig_roster = slot_to_roster.get(str(slot)) or slot_to_roster.get(slot)
                if orig_roster:
                    key = f"{rnd}-{orig_roster}"
                    current = traded_map.get(key, orig_roster)
                    uid = roster_to_user.get(current)
                    return user_lookup.get(uid, {}).get("display_name", f"Roster {current}")
                return "Unknown"

            picks_made = len(picks)
            current_pick = picks_made + 1
            my_next_picks = []
            for pick_num in range(current_pick, num_teams * draft_detail.get("settings", {}).get("rounds", 4) + 1):
                owner = get_pick_owner(pick_num)
                uid = next((u["user_id"] for u in league_users if u.get("display_name") == owner), None)
                if uid == user_id:
                    my_next_picks.append(pick_num)
                    if len(my_next_picks) >= 3:
                        break

            recent = picks[-5:] if picks else []
            for p in recent:
                pid = p.get("player_id")
                pl = players_db.get(str(pid)) if pid else None
                p["player_name"] = player_name(pl) if pl else str(pid)
                p["position"] = (pl or {}).get("position", "")

            _mu = user_lookup.get(user_id)
            results.append({
                "league": league["name"],
                "team": (_mu or {}).get("metadata", {}).get("team_name") or user.get("display_name", ""),
                "draft_id": draft["draft_id"],
                "status": draft.get("status"),
                "current_pick": current_pick,
                "picks_on_clock": get_pick_owner(current_pick),
                "my_next_picks": my_next_picks,
                "recent_picks": list(reversed(recent)),
            })

    return {"results": results}

# ── STARTER UPGRADES ──────────────────────────────────────────────────────────

@router.post("/analysis/starter-upgrades")
async def get_starter_upgrades(req: UserRequest):
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    MIN_GAIN = 1.5
    RELEVANT = ALL_POS_SET

    proj_array, stats_array = await asyncio.gather(get_projections(season, week), get_stats(season, week))
    stats_map = build_stats_map(stats_array)
    has_played = lambda pid: stats_map.get(str(pid), {}).get("gp", 0) >= 1

    results = []
    for league in leagues:
        ss = league.get("scoring_settings") or {}
        proj_map = build_proj_map(proj_array, ss)
        starter_slots = [s for s in league.get("roster_positions", []) if s not in ("BN", "IR", "TAXI")]

        rosters, league_users, matchups = await asyncio.gather(
            get_rosters(league["league_id"]), get_league_users(league["league_id"]), get_matchups(league["league_id"], week)
        )
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        my_user = next((u for u in league_users if u["user_id"] == user_id), None)
        my_team_name = (my_user or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")

        my_matchup = next((m for m in matchups if m["roster_id"] == my_roster["roster_id"]), None)
        starters_ordered = [str(s) for s in ((my_matchup or my_roster).get("starters") or [])]
        starter_set = set(starters_ordered)
        taxi_ids = set(str(t) for t in (my_roster.get("taxi") or []))
        rostered = {str(pid) for r in rosters for pid in (r.get("players") or [])}

        def enrich(pid, is_fa=False):
            p = players_db.get(str(pid))
            if not p or p.get("position") not in RELEVANT:
                return None
            return {"id": str(pid), "name": player_name(p), "position": p["position"], "team": p.get("team", "FA"),
                    "pts": proj_map.get(str(pid), 0), "injury_status": p.get("injury_status"), "is_fa": is_fa}

        # Unplayed bench players only (played bench can't be started)
        bench = [e for pid in (my_roster.get("players") or [])
                 if str(pid) not in starter_set and str(pid) not in taxi_ids and not has_played(pid)
                 if (e := enrich(pid))]

        # Unplayed FAs with a meaningful projection
        fas = sorted(
            [e for pid, p in players_db.items()
             if pid not in rostered and p.get("position") in RELEVANT and p.get("position") in league_positions(league)
             and proj_map.get(pid, 0) >= 3 and not has_played(pid)
             if (e := enrich(pid, is_fa=True))],
            key=lambda x: -x["pts"]
        )[:150]

        # Roster pool = current starters + unplayed bench (played starters lock inside compute_lineup)
        roster_pool = [e for pid in starters_ordered if pid and pid != "0" if (e := enrich(pid))] + bench
        lineup = compute_lineup(starter_slots, starters_ordered, roster_pool, has_played, key="pts")
        moves, _ = lineup_moves(lineup)
        locked = sum(1 for x in lineup if x["locked"])

        moved_ids = {m["player"]["id"] for m in moves if m["type"] == "move"}
        upgrades = []
        for x in lineup:
            if x["locked"]:
                continue
            cur, opt = x["current"], x["optimal"]
            elig = SLOT_ELIGIBILITY.get(x["slot"], [x["slot"]])
            base_pts = max((cur or {}).get("pts", 0), (opt or {}).get("pts", 0))
            floor = base_pts + MIN_GAIN
            roster_up = [opt] if opt and (cur is None or opt["id"] != cur["id"]) else []
            # An independent bench<->starter swap must clear MIN_GAIN; coupled slot moves always show
            if roster_up and cur and opt["id"] not in moved_ids and cur["id"] not in moved_ids \
                    and (opt["pts"] - cur["pts"]) < MIN_GAIN:
                roster_up = []
                base_pts = cur["pts"]; floor = base_pts + MIN_GAIN
            fa_ups = [f for f in fas if eligible_for(f, x["slot"]) and f["pts"] > floor][:2]
            zero_proj = cur is not None and (cur.get("pts") or 0) <= 0
            if roster_up or fa_ups or (zero_proj and cur):
                upgrades.append({
                    "slot": x["slot"], "current_starter": cur, "zero_projection": zero_proj,
                    "bench_upgrades": roster_up, "fa_upgrades": fa_ups,
                })

        results.append({
            "league": league["name"], "team": my_team_name, "upgrades": upgrades, "moves": moves,
            "starter_count": len(starters_ordered), "locked_count": locked, "optimal": len(upgrades) == 0,
        })

    results.sort(key=lambda r: -len(r["upgrades"]))
    return {"week": week, "results": results}

# ── BENCH VS FA ───────────────────────────────────────────────────────────────

@router.post("/analysis/bench-vs-fa")
async def get_bench_vs_fa(req: UserRequest):
    """Bench players a free agent clearly beats. IR-slot and taxi players are ignored. A bench player who is on bye
    or injured is judged on his season average per game (not this week's 0), and an injured player who can go on
    IR is suggested for IR instead of being dropped. Free agents on bye or OUT/IR are not suggested."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    weeks_completed = max(0, min(week - 1, current_week - 1))
    MIN_GAIN = 2.0
    OUT = ("OUT", "IR", "PUP", "SUS", "NA", "DOUBTFUL")

    proj_array, byes, weekly_by_player = await asyncio.gather(
        get_projections(season, week), bye_teams_for(season, week), _weekly_stats_by_player(season, weeks_completed))
    results = []

    for league in leagues:
        ss = league.get("scoring_settings") or {}
        proj_map = build_proj_map(proj_array, ss)
        lg_pos = league_positions(league)

        rosters, league_users, matchups = await asyncio.gather(
            get_rosters(league["league_id"]), get_league_users(league["league_id"]), get_matchups(league["league_id"], week))
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        my_team_name = _team_name(my_roster, league_users, user.get("display_name", ""))

        my_matchup = next((m for m in matchups if m["roster_id"] == my_roster["roster_id"]), None)
        starter_ids = {str(pid) for pid in ((my_matchup or my_roster).get("starters") or [])}
        taxi_ids = {str(pid) for pid in (my_roster.get("taxi") or [])}
        ir_ids = {str(pid) for pid in (my_roster.get("reserve") or [])}
        rostered_ids = {str(pid) for r in rosters for pid in (r.get("players") or [])}

        settings = league.get("settings") or {}
        ir_allowed = _ir_allowed(settings)
        ir_slots = max(int(settings.get("reserve_slots") or 0), sum(1 for x in (league.get("roster_positions") or []) if x == "IR"))
        ir_open = max(ir_slots - len(ir_ids), 0)

        def season_avg(pid):
            avg, sd, gp, _ = _season_line(weekly_by_player.get(pid), ss)
            return (avg, gp)

        my_bench, ir_moves = [], []
        for pid in (str(x) for x in (my_roster.get("players") or [])):
            if pid in starter_ids or pid in taxi_ids or pid in ir_ids:
                continue                                    # IR slot / taxi don't use a bench spot
            p = players_db.get(pid)
            if not p or p.get("position") not in lg_pos:
                continue
            inj = (p.get("injury_status") or "").upper()
            on_bye = is_on_bye(p, byes, week)
            proj = round(proj_map.get(pid, 0), 1)
            avg, gp = season_avg(pid)
            status = "bye" if on_bye else ("injured" if inj in OUT else "active")
            row = {"id": pid, "name": player_name(p), "position": p.get("position"), "team": p.get("team", ""),
                   "pts": proj, "avg": avg, "gp": gp, "injury_status": p.get("injury_status"), "status": status}
            if status == "active":
                row["compare_pts"], row["basis"] = proj, "this week"
            elif gp >= 1:
                row["compare_pts"], row["basis"] = avg, "season avg"
            else:
                continue                                    # no games yet and not playing — no fair comparison
            if status == "injured" and inj in ir_allowed and ir_slots > 0:
                ir_moves.append({**row, "ir_open": ir_open > 0})
                continue                                    # stash on IR rather than drop
            my_bench.append(row)

        # Free agents worth adding: playing this week, not OUT/IR, meaningful projection
        fa_by_pos = {}
        for pid, p in players_db.items():
            pos = p.get("position", "")
            if pid in rostered_ids or pos not in lg_pos or not p.get("team"):
                continue
            if is_on_bye(p, byes, week) or (p.get("injury_status") or "").upper() in OUT:
                continue
            pts = proj_map.get(pid, 0)
            if pts < 3:
                continue
            fa_by_pos.setdefault(pos, []).append({"id": pid, "name": player_name(p), "position": pos, "team": p.get("team", ""),
                                                  "pts": round(pts, 1), "injury_status": p.get("injury_status")})
        for pos in fa_by_pos:
            fa_by_pos[pos].sort(key=lambda x: -x["pts"])

        drops, used_fas = [], set()
        for bench_p in sorted(my_bench, key=lambda x: x["compare_pts"]):   # weakest first
            best_fa = next((fa for fa in (fa_by_pos.get(bench_p["position"]) or [])
                            if fa["id"] not in used_fas and fa["pts"] > bench_p["compare_pts"] + MIN_GAIN), None)
            if not best_fa:
                continue
            used_fas.add(best_fa["id"])
            drops.append({"drop": bench_p, "add": best_fa, "gain": round(best_fa["pts"] - bench_p["compare_pts"], 1)})
        drops.sort(key=lambda x: -x["gain"])

        results.append({
            "league": league["name"], "team": my_team_name,
            "drops": drops, "ir_moves": ir_moves, "bench": my_bench,
            "ir_slots": ir_slots, "ir_open": ir_open,
            "optimal": not drops and not ir_moves,
        })

    # results stay in your Sleeper league order
    return {"week": week, "results": results,
            "summary": {"leagues": len(results), "with_drops": sum(1 for r in results if r["drops"]),
                        "drops": sum(len(r["drops"]) for r in results), "ir_moves": sum(len(r["ir_moves"]) for r in results)},
            "note": "IR-slot and taxi players are skipped. Bench players on bye or injured are compared on their season average "
                    "per game instead of this week's 0. Injured players the league allows on IR are listed under Move to IR, "
                    "not as drops. Free agents on bye or OUT/IR are not suggested."}


# ── WEEK REVIEW ───────────────────────────────────────────────────────────────

@router.post("/analysis/week-review")
async def get_week_review(req: WeekRequest):
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week
    next_week = week + 1
    UNDER_PCT, UNDER_MIN_PROJ, UNDER_MIN_DIFF = 0.60, 8.0, 5.0

    proj_array, next_proj_array, stats_array = await asyncio.gather(
        get_projections(season, week), get_projections(season, next_week), get_stats(season, week)
    )
    stats_map = build_stats_map(stats_array)
    never_played = lambda pid: False          # hindsight: everyone is fair game
    week_done = week < current_week

    results = []
    for league in leagues:
        if league.get("status") == "complete":
            continue
        ss = league.get("scoring_settings") or {}
        proj_map = build_proj_map(proj_array, ss)
        next_proj_map = build_proj_map(next_proj_array, ss)
        next_byes = await bye_teams_for(season, next_week)
        starter_slots = [s for s in league.get("roster_positions", []) if s not in ("BN", "IR", "TAXI")]

        rosters, league_users, matchups, next_matchups = await asyncio.gather(
            get_rosters(league["league_id"]), get_league_users(league["league_id"]),
            get_matchups(league["league_id"], week), get_matchups(league["league_id"], next_week),
        )
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        my_matchup = next((m for m in matchups if m["roster_id"] == my_roster["roster_id"]), None)
        if not my_matchup:
            continue
        opp_matchup = next((m for m in matchups if m["matchup_id"] == my_matchup["matchup_id"]
                            and m["roster_id"] != my_roster["roster_id"]), None)

        user_lookup = {u["user_id"]: u for u in league_users}
        roster_lookup = {r["roster_id"]: r for r in rosters}
        my_user = user_lookup.get(user_id)
        my_team_name = (my_user or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")
        opp_user = user_lookup.get((roster_lookup.get(opp_matchup["roster_id"]) or {}).get("owner_id")) if opp_matchup else None
        opp_name = (opp_user or {}).get("metadata", {}).get("team_name") or (opp_user or {}).get("display_name", "Opponent")

        actual = my_matchup.get("players_points") or {}
        starters_ordered = [str(s) for s in (my_matchup.get("starters") or [])]
        starter_set = set(starters_ordered)
        taxi_ids = set(str(t) for t in (my_roster.get("taxi") or []))

        # ── Pool with actual + projected for the reviewed week ──
        pool = []
        for pid in (my_roster.get("players") or []):
            pid = str(pid)
            if pid in taxi_ids:
                continue
            p = players_db.get(pid)
            if not p:
                continue
            pool.append({
                "id": pid, "name": player_name(p), "position": p.get("position", "UNK"), "team": p.get("team", "FA"),
                "pts": round(actual.get(pid, 0), 2), "proj": proj_map.get(pid, 0),
                "played": stats_map.get(pid, {}).get("gp", 0) >= 1,
                "is_starter": pid in starter_set, "injury_status": p.get("injury_status"),
            })
        by_id = {p["id"]: p for p in pool}

        my_pts = round(my_matchup.get("points", 0), 2)
        opp_pts = round(opp_matchup.get("points", 0), 2) if opp_matchup else None
        won = (my_pts > opp_pts) if opp_pts is not None else None

        # ── Hindsight optimal ──
        hind = compute_lineup(starter_slots, starters_ordered, pool, never_played, key="pts")
        optimal_pts = round(sum((s["optimal"] or {}).get("pts", 0) for s in hind), 2)
        starter_pts = round(sum((s["current"] or {}).get("pts", 0) for s in hind), 2)
        left_on_bench = round(optimal_pts - starter_pts, 2)
        efficiency = round(starter_pts / optimal_pts * 100, 1) if optimal_pts > 0 else 100.0
        grade = "A" if efficiency >= 97 else "B" if efficiency >= 90 else "C" if efficiency >= 80 else "D" if efficiency >= 70 else "F"
        missed_moves, missed = lineup_moves(hind)
        cost_the_game = bool(won is False and opp_pts is not None and optimal_pts > opp_pts)

        # ── Under / over achievers among starters ──
        under, over = [], []
        for pid in starters_ordered:
            p = by_id.get(pid)
            if not p or not p["played"]:
                continue
            diff = round(p["pts"] - p["proj"], 1)
            if p["proj"] >= UNDER_MIN_PROJ and (p["pts"] < p["proj"] * UNDER_PCT or diff <= -UNDER_MIN_DIFF):
                under.append({**p, "diff": diff})
            elif diff >= UNDER_MIN_DIFF:
                over.append({**p, "diff": diff})
        under.sort(key=lambda x: x["diff"]); over.sort(key=lambda x: -x["diff"])

        # ── Next week recs ──
        nxt_matchup = next((m for m in next_matchups if m["roster_id"] == my_roster["roster_id"]), None)
        nxt_starters = [str(s) for s in ((nxt_matchup or my_roster).get("starters") or [])]
        nxt_set = set(nxt_starters)
        nxt_pool = []
        for p in pool:
            pl = players_db.get(p["id"]) or {}
            nxt_pool.append({**p, "pts": next_proj_map.get(p["id"], 0), "is_starter": p["id"] in nxt_set,
                             "on_bye": is_on_bye(pl, next_byes, next_week)})
        nxt = compute_lineup(starter_slots, nxt_starters, nxt_pool, never_played, key="pts")
        next_moves, next_swaps = lineup_moves(nxt)
        next_cur = round(sum((s["current"] or {}).get("pts", 0) for s in nxt), 1)
        next_opt = round(sum((s["optimal"] or {}).get("pts", 0) for s in nxt), 1)
        next_flags = [p for p in nxt_pool if p["is_starter"] and (p["on_bye"] or
                      (p.get("injury_status") or "").lower() in ("out", "ir", "pup", "sus", "doubtful"))]
        under_ids = {u["id"] for u in under}
        still_starting_under = [p for p in nxt_pool if p["is_starter"] and p["id"] in under_ids]

        results.append({
            "league": league["name"], "team": my_team_name, "opp_name": opp_name,
            "won": won, "my_pts": my_pts, "opp_pts": opp_pts,
            "optimal_pts": optimal_pts, "starter_pts": starter_pts, "left_on_bench": left_on_bench,
            "efficiency": efficiency, "grade": grade, "cost_the_game": cost_the_game,
            "missed_swaps": missed, "missed_moves": missed_moves, "underachievers": under, "overachievers": over[:3],
            "next_week": next_week, "next_swaps": next_swaps, "next_moves": next_moves, "next_current_pts": next_cur,
            "next_optimal_pts": next_opt, "next_flags": next_flags, "still_starting_under": still_starting_under,
        })

    grade_order = {"F": 0, "D": 1, "C": 2, "B": 3, "A": 4}
    results.sort(key=lambda r: (grade_order.get(r["grade"], 9), -r["left_on_bench"]))
    summary = {
        "wins": sum(1 for r in results if r["won"] is True),
        "losses": sum(1 for r in results if r["won"] is False),
        "total_left_on_bench": round(sum(r["left_on_bench"] for r in results), 1),
        "cost_games": sum(1 for r in results if r["cost_the_game"]),
        "avg_efficiency": round(sum(r["efficiency"] for r in results) / len(results), 1) if results else 0,
        "grades": {g: sum(1 for r in results if r["grade"] == g) for g in "ABCDF"},
    }
    return {"week": week, "week_done": week_done, "summary": summary, "results": results}


# ── WAIVER WATCH ──────────────────────────────────────────────────────────────

def _recent_avg(weekly_pts, n=2):
    tail = weekly_pts[-n:]
    return round(sum(tail) / len(tail), 1) if tail else 0.0


@router.post("/analysis/waiver-watch")
async def get_waiver_watch(req: UserRequest):
    """Free agents whose production (season avg or last-2-week avg, league-scored) beats the
    weakest starter they could replace. Trend-based, so it catches risers projections lag on."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    weeks_completed = max(0, min(week - 1, current_week - 1))
    RELEVANT = ALL_POS_SET
    MIN_GAIN = 1.0

    proj_array, stats_array, weekly_by_player, trending_add, trending_drop = await asyncio.gather(
        get_projections(season, week), get_stats(season, week),
        _weekly_stats_by_player(season, weeks_completed),
        get_trending("add", 24, 100), get_trending("drop", 24, 100),
    )
    stats_map = build_stats_map(stats_array)
    has_played = lambda pid: stats_map.get(str(pid), {}).get("gp", 0) >= 1
    trend_add = {str(t.get("player_id")): t.get("count", 0) for t in trending_add}
    trend_drop = {str(t.get("player_id")): t.get("count", 0) for t in trending_drop}

    # Candidate FA universe: relevant position, on an NFL team, and has either a projection or a played game
    proj_ids = {str(e.get("player_id")) for e in proj_array if e.get("player_id")}
    candidates = [pid for pid, p in players_db.items()
                  if p.get("position") in RELEVANT and p.get("team") and (pid in weekly_by_player or pid in proj_ids)]

    results, all_hits = [], []
    for league in leagues:
        ss = league.get("scoring_settings") or {}
        proj_map = build_proj_map(proj_array, ss)
        starter_slots = [x for x in league.get("roster_positions", []) if x not in ("BN", "IR", "TAXI")]
        rosters, league_users, matchups = await asyncio.gather(
            get_rosters(league["league_id"]), get_league_users(league["league_id"]), get_matchups(league["league_id"], week)
        )
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        my_user = next((u for u in league_users if u["user_id"] == user_id), None)
        my_team_name = (my_user or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")
        my_matchup = next((m for m in matchups if m["roster_id"] == my_roster["roster_id"]), None)
        starters_ordered = [str(x) for x in ((my_matchup or my_roster).get("starters") or [])]
        rostered = {str(pid) for r in rosters for pid in (r.get("players") or [])}
        taxi_ids = {str(t) for t in (my_roster.get("taxi") or [])}
        ir_ids = {str(t) for t in (my_roster.get("reserve") or [])}

        def line(pid):
            p = players_db.get(pid) or {}
            avg, sd, gp, wk_pts = _season_line(weekly_by_player.get(pid), ss)
            proj = round(proj_map.get(pid, 0), 1)
            recent = _recent_avg(wk_pts)
            floor = min(proj, avg) if gp > 0 else proj
            return {"id": pid, "name": player_name(p), "position": p.get("position", "UNK"), "team": p.get("team", "FA"),
                    "injury_status": p.get("injury_status"), "proj": proj, "avg": avg, "std": sd, "gp": gp,
                    "recent": recent, "floor": round(floor, 1)}

        # Current starters by slot → weakest starter each FA position could replace
        slot_starters = []
        for i, slot in enumerate(starter_slots):
            pid = starters_ordered[i] if i < len(starters_ordered) else "0"
            slot_starters.append((slot, line(pid) if pid and pid != "0" and pid in players_db else None))

        def weakest_for(fa_row):
            opts = [(st["floor"] if st else -1.0, slot, st) for slot, st in slot_starters if eligible_for(fa_row, slot)]
            if not opts:
                return None
            return min(opts, key=lambda t: t[0])

        bench = [line(str(pid)) for pid in (my_roster.get("players") or [])
                 if str(pid) not in set(starters_ordered) and str(pid) not in taxi_ids and str(pid) not in ir_ids]
        bench = [b for b in bench if b["name"]]

        hits = []
        for pid in candidates:
            if pid in rostered:
                continue
            fa = line(pid)
            if fa["gp"] < 1 or fa["proj"] <= 0 or has_played(pid):
                continue
            if (fa["injury_status"] or "").lower() in ("out", "ir", "pup", "sus"):
                continue
            w = weakest_for(fa)
            if w is None:
                continue
            weakest_val, slot, st = w
            production = max(fa["avg"], fa["recent"])
            gain = round(production - max(weakest_val, 0), 1)
            if gain < MIN_GAIN:
                continue
            same_pos_bench = [b for b in bench if b["position"] == fa["position"]]
            drop_pool = same_pos_bench or bench
            drop = min(drop_pool, key=lambda b: (b["floor"], b["avg"])) if drop_pool else None
            trend = "rising" if fa["gp"] >= 3 and fa["recent"] >= fa["avg"] * 1.25 else \
                    "fading" if fa["gp"] >= 3 and fa["recent"] <= fa["avg"] * 0.75 else "steady"
            hits.append({
                **fa, "production": round(production, 1), "gain": gain, "trend": trend,
                "replaces": {"slot": slot, "name": st["name"] if st else None, "floor": round(weakest_val, 1) if st else 0},
                "drop_candidate": {"name": drop["name"], "position": drop["position"], "floor": drop["floor"], "avg": drop["avg"], "gp": drop["gp"]} if drop else None,
                "trending_adds": trend_add.get(pid, 0), "trending_drops": trend_drop.get(pid, 0),
                "under_radar": trend_add.get(pid, 0) == 0,
            })
        hits.sort(key=lambda h: -h["gain"])
        top = hits[:6]
        for h in top:
            all_hits.append({**h, "league": league["name"], "team": my_team_name})
        results.append({
            "league": league["name"], "team": my_team_name, "candidates": top, "total_candidates": len(hits),
            "best_gain": top[0]["gain"] if top else 0,
        })

    results.sort(key=lambda r: -r["best_gain"])
    all_hits.sort(key=lambda h: -h["gain"])
    return {
        "week": week, "weeks_completed": weeks_completed,
        "summary": {
            "leagues": len(results),
            "leagues_with_pickups": sum(1 for r in results if r["candidates"]),
            "total_candidates": sum(r["total_candidates"] for r in results),
            "under_radar": sum(1 for h in all_hits if h["under_radar"]),
            "top": all_hits[:5],
        },
        "results": results,
        "note": "Production = max(season avg, last-2-week avg), league-scored. Gain is vs the weakest starter the player is eligible to replace (using that starter's floor = min(projection, avg)). Players already played, injured OUT, or with no games are excluded.",
    }


# ── WAIVERS: top available, last waiver results, next waiver run ─────────────
# Sleeper's public API can't see claims you've put in that haven't run yet (they're private),
# so the app tracks "Claimed" marks on the device and this endpoint reports how claims came out once they run.

def _waiver_next_run(st, waiver_txs, now):
    """Next waiver run for a league: from when its claims actually processed (observed), else from settings.
    Settings reading: waiver_day_of_week counts from Monday = 0, weekly runs at ~00:00 Pacific; daily leagues run nightly."""
    from zoneinfo import ZoneInfo
    pt = ZoneInfo("America/Los_Angeles")
    daily = bool(st.get("daily_waivers"))
    step = timedelta(days=1 if daily else 7)
    stamps = sorted(t["status_updated"] for t in waiver_txs if t.get("status_updated"))
    if stamps:
        last = datetime.fromtimestamp(stamps[-1] / 1000, tz=timezone.utc)
        nxt = last
        while nxt <= now:
            nxt += step
        return nxt, last, "observed", daily
    local = now.astimezone(pt)
    hour = 0
    if daily:
        nxt = local.replace(hour=hour, minute=0, second=0, microsecond=0)
        if nxt <= local:
            nxt += timedelta(days=1)
        return nxt.astimezone(timezone.utc), None, "settings", daily
    wd = st.get("waiver_day_of_week")
    if not isinstance(wd, int) or not 0 <= wd <= 6:
        return None, None, "unknown", daily
    nxt = local.replace(hour=hour, minute=0, second=0, microsecond=0) + timedelta(days=(wd - local.weekday()) % 7)
    if nxt <= local:
        nxt += timedelta(days=7)
    return nxt.astimezone(timezone.utc), None, "settings", daily


@router.post("/analysis/waivers")
async def get_waivers(req: UserRequest):
    """Per league, in Sleeper's order: the next waiver run, FAAB left or priority, how your last claims
    came out, and the best available players (league-scored) with who they'd replace."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    weeks_completed = max(0, min(week - 1, current_week - 1))
    now = datetime.now(timezone.utc)
    MIN_GAIN, TOP_N = 1.0, 5

    proj_array, weekly_by_player, trending_add = await asyncio.gather(
        get_projections(season, week), _weekly_stats_by_player(season, weeks_completed), get_trending("add", 24, 100))
    trend_add = {str(t.get("player_id")): t.get("count", 0) for t in trending_add}
    # Waivers ranks on this week's projection, so only players projected for something are worth scoring
    # league by league (skips thousands of zero-projection players per league)
    projected = set()                      # projected above zero in at least one of your leagues' scoring
    for lg in leagues:
        pm = build_proj_map(proj_array, lg.get("scoring_settings") or {})   # remembered per scoring
        projected.update(pid for pid, v in pm.items() if round(v, 1) > 0)
    candidates = [pid for pid, p in players_db.items()          # players-list order keeps ties ranked as before
                  if pid in projected and p.get("position") in ALL_POS_SET and p.get("team")]
    tx_weeks = sorted({w for w in (week, week - 1) if w >= 1})

    async def one(order, league):
        lid = league["league_id"]
        st = league.get("settings") or {}
        ss = league.get("scoring_settings") or {}
        rosters, league_users, matchups, *txw = await asyncio.gather(
            get_rosters(lid), get_league_users(lid), get_matchups(lid, week), *[get_transactions(lid, w) for w in tx_weeks])
        my = next((r for r in rosters if r.get("owner_id") == user_id), None)
        if not my:
            return None
        rid = my["roster_id"]
        me_u = next((u for u in league_users if u["user_id"] == user_id), None)
        tname = (me_u or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")
        txs = [t for lst in txw for t in (lst or [])]
        wtx = [t for t in txs if t.get("type") == "waiver" and t.get("status") in ("complete", "failed")]

        # schedule + standing in line
        nxt, last, basis, daily = _waiver_next_run(st, wtx, now)
        faab = st.get("waiver_type") == 2
        ms = my.get("settings") or {}
        waiver = {"type": "FAAB" if faab else "Priority", "daily": daily, "basis": basis,
                  "next_run": nxt.isoformat() if nxt else None, "last_run": last.isoformat() if last else None,
                  "faab_left": (st.get("waiver_budget") or 0) - (ms.get("waiver_budget_used") or 0) if faab else None,
                  "faab_budget": st.get("waiver_budget") if faab else None,
                  "priority": ms.get("waiver_position"), "teams": len(rosters), "clear_days": st.get("waiver_clear_days")}

        # my claims that have run (this week + last), newest first
        pname = lambda pid: player_name(players_db.get(str(pid)) or {}) or str(pid)
        results = []
        for t in sorted(wtx, key=lambda t: -(t.get("status_updated") or 0)):
            if rid not in (t.get("roster_ids") or []) and t.get("creator") != user_id:
                continue
            adds = [str(p) for p, r in (t.get("adds") or {}).items() if r == rid] or [str(p) for p in (t.get("adds") or {})]
            drops = [str(p) for p, r in (t.get("drops") or {}).items() if r == rid]
            results.append({"status": t.get("status"), "at": t.get("status_updated"),
                            "adds": [{"id": p, "name": pname(p), "position": (players_db.get(p) or {}).get("position")} for p in adds],
                            "drops": [{"id": p, "name": pname(p)} for p in drops],
                            "bid": (t.get("settings") or {}).get("waiver_bid"), "note": (t.get("metadata") or {}).get("notes")})

        # who's on waivers: dropped within the league's clear days
        clear_ms = (st.get("waiver_clear_days") or 0) * 86400000
        dropped_at = {}
        for t in txs:
            if t.get("status") == "complete":
                for p in (t.get("drops") or {}):
                    dropped_at[str(p)] = max(dropped_at.get(str(p), 0), t.get("status_updated") or 0)
        on_waivers = {p for p, ts in dropped_at.items() if clear_ms and now.timestamp() * 1000 - ts < clear_ms}

        # best available, league-scored
        proj_map = build_proj_map(proj_array, ss)
        starter_slots = [x for x in league.get("roster_positions", []) if x not in ("BN", "IR", "TAXI")]
        mm = next((m for m in matchups if m.get("roster_id") == rid), None)
        starters = [str(x) for x in ((mm or my).get("starters") or [])]
        rostered = {str(p) for r in rosters for p in (r.get("players") or [])}
        held = {str(p) for p in (my.get("taxi") or []) + (my.get("reserve") or [])}
        positions = league_positions(league)

        def line(pid):
            pl = players_db.get(pid) or {}
            avg, sd, gp, wk = _season_line(weekly_by_player.get(pid), ss)
            proj = round(proj_map.get(pid, 0), 1)
            recent = _recent_avg(wk)
            return {"id": pid, "name": player_name(pl), "position": pl.get("position", "UNK"), "team": pl.get("team") or "FA",
                    "injury_status": pl.get("injury_status"), "proj": proj, "avg": avg, "recent": recent, "gp": gp,
                    "value": proj}   # this week's projection, league-scored
        slot_starters = [(slot, line(starters[i]) if i < len(starters) and starters[i] not in ("0", "") and starters[i] in players_db else None)
                         for i, slot in enumerate(starter_slots)]
        bench = [line(str(p)) for p in (my.get("players") or []) if str(p) not in starters and str(p) not in held]
        bench = [b for b in bench if b["name"]]

        avail = []
        weakest = {}                      # best slot to replace, per set of positions a player can fill
        for pid in candidates:
            if pid in rostered or round(proj_map.get(pid, 0), 1) <= 0:
                continue
            pl0 = players_db.get(pid) or {}
            if pl0.get("position") not in positions or (pl0.get("injury_status") or "").lower() in ("out", "ir", "pup", "sus"):
                continue
            fa = line(pid)
            pk = positions_of(fa)
            if pk not in weakest:
                opts = [((s["proj"] if s else -1.0), slot, s) for slot, s in slot_starters if eligible_for(fa, slot)]
                weakest[pk] = min(opts, key=lambda t: t[0]) if opts else None
            w = weakest[pk]
            gain = round(fa["value"] - max(w[0], 0), 1) if w else 0.0
            pool = [b for b in bench if b["position"] == fa["position"]] or bench
            drop = min(pool, key=lambda b: (b["proj"], b["avg"])) if pool else None
            avail.append({**fa, "gain": gain, "upgrade": gain >= MIN_GAIN,
                          "replaces": {"slot": w[1], "name": w[2]["name"] if w and w[2] else None} if w else None,
                          "drop": {"name": drop["name"], "position": drop["position"], "value": drop["proj"]} if drop else None,
                          "on_waivers": pid in on_waivers, "trending": trend_add.get(pid, 0)})
        avail.sort(key=lambda a: (-a["upgrade"], -a["gain"] if a["upgrade"] else -a["value"]))
        top = avail[:TOP_N]
        return {"order": order, "league_id": lid, "league": league["name"], "team": tname, "waiver": waiver,
                "results": results[:6], "available": top, "upgrades": sum(1 for a in avail if a["upgrade"])}

    rows = [r for r in await asyncio.gather(*[one(i, lg) for i, lg in enumerate(leagues)]) if r]
    rows.sort(key=lambda r: r["order"])
    allres = [x for r in rows for x in r["results"]]
    soon = sorted([r for r in rows if r["waiver"]["next_run"]], key=lambda r: r["waiver"]["next_run"])
    return {
        "week": week, "now": now.isoformat(),
        "summary": {"leagues": len(rows), "with_upgrades": sum(1 for r in rows if r["upgrades"]),
                    "won": sum(1 for x in allres if x["status"] == "complete"), "failed": sum(1 for x in allres if x["status"] == "failed"),
                    "next_run": soon[0]["waiver"]["next_run"] if soon else None, "next_league": soon[0]["league"] if soon else None},
        "results": rows,
        "note": "Ranked on this week's projection (league-scored). "
                "Upgrade = projects 1+ pt more than the lowest-projected starter he could replace. Claims you've put in can't be read from Sleeper until waivers run; "
                "mark them Claimed here. Next run comes from when this league's claims last processed, or its settings if none have.",
    }


# ── RECENT DROPS: players other teams cut that you could still grab ──────────
@router.post("/analysis/recent-drops")
async def get_recent_drops(req: UserRequest):
    """Every league, newest first: players other teams dropped in the last 7 days who are still unrostered,
    with flags — 🌱 young (≤24), ⭐ real value (Sleeper rank, league-scored production or projection),
    🔥 trending adds, 🎯 fits a need (you're thin at his position) — plus waiver status and the next run."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    weeks_completed = max(0, min(week - 1, current_week - 1))
    now = datetime.now(timezone.utc)
    now_ms = now.timestamp() * 1000
    DAYS = 7
    cutoff = now_ms - DAYS * 86400000
    # kept tight: notable should be rare, and it's dynasty — veterans past MAX_AGE never count
    YOUNG, RANK_STAR, PTS_STAR, PTS_STAR_QB, RANK_YOUNG, MAX_AGE = 24, 75, 14.0, 20.0, 150, 27

    proj_array, weekly_by_player, trending_add = await asyncio.gather(
        get_projections(season, week), _weekly_stats_by_player(season, weeks_completed), get_trending("add", 24, 100))
    trend_add = {str(t.get("player_id")): t.get("count", 0) for t in trending_add}
    tx_weeks = sorted({w for w in (week, week - 1, week - 2) if w >= 1})

    async def one(order, league):
        lid = league["league_id"]
        st = league.get("settings") or {}
        ss = league.get("scoring_settings") or {}
        rosters, league_users, *txw = await asyncio.gather(get_rosters(lid), get_league_users(lid), *[get_transactions(lid, w) for w in tx_weeks])
        my = next((r for r in rosters if r.get("owner_id") == user_id), None)
        if not my:
            return None
        rid = my["roster_id"]
        me_u = next((u for u in league_users if u["user_id"] == user_id), None)
        tname = {r["roster_id"]: _team_name(r, league_users, f"Team {r['roster_id']}") for r in rosters}
        txs = [t for lst in txw for t in (lst or []) if t.get("status") == "complete"]
        wtx = [t for lst in txw for t in (lst or []) if t.get("type") == "waiver" and t.get("status") in ("complete", "failed")]
        nxt, _, basis, daily = _waiver_next_run(st, wtx, now)
        rostered = {str(p) for r in rosters for p in (r.get("players") or [])}
        positions = league_positions(league)
        proj_map = build_proj_map(proj_array, ss)
        clear_ms = (st.get("waiver_clear_days") or 0) * 86400000

        # how thin am I: players I have at a position vs starting slots that only he could fill
        slots = [x for x in league.get("roster_positions", []) if x not in ("BN", "IR", "TAXI")]
        held = {str(p) for p in (my.get("taxi") or []) + (my.get("reserve") or [])}
        have = {}
        for p in my.get("players") or []:
            if str(p) in held:
                continue
            pos = (players_db.get(str(p)) or {}).get("position")
            have[pos] = have.get(pos, 0) + 1
        need_pos = {pos for pos in positions if have.get(pos, 0) < slots.count(pos) + 1}

        latest = {}                       # newest drop per player
        for t in txs:
            ts = t.get("status_updated") or 0
            if ts < cutoff:
                continue
            for p, r in (t.get("drops") or {}).items():
                p = str(p)
                if r == rid or p in rostered:
                    continue
                if p not in latest or ts > latest[p][0]:
                    latest[p] = (ts, r, t.get("type"))
        drops = []
        for p, (ts, r, ttype) in latest.items():
            pl = players_db.get(p) or {}
            pos = pl.get("position")
            if pos not in positions or not pl.get("team"):      # skip anyone not on an NFL team
                continue
            avg, sd, gp, wk = _season_line(weekly_by_player.get(p), ss)
            proj = round(proj_map.get(p, 0), 1)
            rank = pl.get("search_rank") or 9999999
            age = pl.get("age")
            flags = []
            if age and age <= YOUNG:
                flags.append("young")
            bar = PTS_STAR_QB if pos == "QB" else PTS_STAR        # QBs score more, so a higher bar
            if rank <= RANK_STAR or avg >= bar or proj >= bar:
                flags.append("value")
            if trend_add.get(p, 0) > 0:
                flags.append("trending")
            if pos in need_pos:
                flags.append("need")
            on_w = bool(clear_ms) and now_ms - ts < clear_ms
            drops.append({"id": p, "name": player_name(pl) or p, "position": pos, "team": pl.get("team") or "FA", "age": age,
                          "years_exp": pl.get("years_exp"), "injury_status": pl.get("injury_status"),
                          "rank": rank if rank < 9999999 else None, "avg": avg, "gp": gp, "proj": proj, "trending": trend_add.get(p, 0),
                          "flags": flags,
                          "notable": pos not in ("K", "DEF") and (age or 99) <= MAX_AGE
                                     and ("value" in flags or ("young" in flags and rank <= RANK_YOUNG)),
                          "dropped_by": tname.get(r, f"Team {r}"), "dropped_at": ts, "via": ttype,
                          "on_waivers": on_w, "clears": nxt.isoformat() if (on_w and nxt) else None})
        drops.sort(key=lambda d: (-d["notable"], -len(d["flags"]), d["rank"] or 9999999))
        return {"order": order, "league_id": lid, "league": league["name"], "team": (me_u or {}).get("metadata", {}).get("team_name") or "",
                "next_run": nxt.isoformat() if nxt else None, "basis": basis, "daily": daily,
                "drops": drops, "notable": sum(1 for d in drops if d["notable"])}

    rows = [r for r in await asyncio.gather(*[one(i, lg) for i, lg in enumerate(leagues)]) if r]
    rows.sort(key=lambda r: r["order"])
    alld = [d for r in rows for d in r["drops"]]
    return {"week": week, "days": DAYS, "results": rows,
            "summary": {"drops": len(alld), "notable": sum(1 for d in alld if d["notable"]), "on_waivers": sum(1 for d in alld if d["on_waivers"]),
                        "leagues": sum(1 for r in rows if r["notable"])},
            "note": f"Drops by other teams in the last {DAYS} days, players on an NFL team that nobody has picked back up. 🌱 age {YOUNG} or under · "
                    f"⭐ Sleeper rank top {RANK_STAR} or {PTS_STAR:g}+ pts a game / projected ({PTS_STAR_QB:g}+ for QBs, league scoring) · 🔥 trending adds on Sleeper · "
                    f"🎯 you're thin at his position. Notable = age {MAX_AGE} or under and ⭐, or 🌱 inside Sleeper's top {RANK_YOUNG} (kickers and defenses never count)."}


# ── PLAYOFF ODDS ──────────────────────────────────────────────────────────────

def _byes_for(spots):
    """Teams that skip round 1 in a standard single-elimination bracket of `spots` teams."""
    if spots <= 1:
        return 0
    n = 1
    while n < spots:
        n *= 2
    return n - spots


def _simulate_league(team_ids, strength, schedule, base_wins, base_pf, playoff_spots, sims, seed, condition=None):
    """Monte Carlo the rest of the regular season.
    strength: {rid: (mu, sd)}; schedule: [[(a, b), ...] per remaining week]; base_wins/base_pf: current totals.
    condition: optional (week_idx, winner_rid, loser_rid) to force one result.
    Returns {rid: {playoff, bye, wins_hist, exp_wins}}."""
    import random
    rng = random.Random(seed)
    byes = _byes_for(playoff_spots)
    tally = {rid: {"playoff": 0, "bye": 0, "wins_sum": 0.0, "hist": {}} for rid in team_ids}
    for _ in range(sims):
        wins = dict(base_wins)
        pf = dict(base_pf)
        for wi, week_games in enumerate(schedule):
            for a, b in week_games:
                mu_a, sd_a = strength[a]; mu_b, sd_b = strength[b]
                sa = rng.gauss(mu_a, sd_a); sb = rng.gauss(mu_b, sd_b)
                pf[a] += sa; pf[b] += sb
                if condition and condition[0] == wi and {a, b} == {condition[1], condition[2]}:
                    winner = condition[1]
                else:
                    winner = a if sa >= sb else b
                wins[winner] = wins.get(winner, 0) + 1
        order = sorted(team_ids, key=lambda r: (-wins.get(r, 0), -pf.get(r, 0)))
        for rank, rid in enumerate(order, start=1):
            t = tally[rid]
            w = wins.get(rid, 0)
            t["wins_sum"] += w
            t["hist"][w] = t["hist"].get(w, 0) + 1
            if rank <= playoff_spots:
                t["playoff"] += 1
            if rank <= byes:
                t["bye"] += 1
    out = {}
    for rid, t in tally.items():
        out[rid] = {
            "playoff_pct": round(100 * t["playoff"] / sims, 1),
            "bye_pct": round(100 * t["bye"] / sims, 1),
            "exp_wins": round(t["wins_sum"] / sims, 1),
            "wins_hist": {int(k): round(100 * v / sims, 1) for k, v in sorted(t["hist"].items())},
        }
    return out


def _clinch_math(me, team_ids, wins, spots, games_left, name_of, in_spot=None):
    """Clinched / eliminated / magic number / elimination number for one team, from wins alone.
    Every team is assumed to have `games_left` games (weeks left, doubled with a league-median game), and a tie
    in wins is assumed to go against you — so a ✅ or ❌ is never wrong, it can only show up a little late.
    Magic number: your wins + losses by the chaser (the team whose best case decides your spot) needed to clinch.
    Elimination number: your losses + wins by the team you have to catch needed to knock you out."""
    others = [r for r in team_ids if r != me]
    if spots >= len(team_ids):
        return {"code": "clinched"}
    if not others:
        return None
    my_w = wins[me]
    # Clinch: fewer than `spots` other teams can reach your current win total
    best = sorted(others, key=lambda r: -(wins[r] + games_left))
    chaser = best[spots - 1]                     # the spots-th best possible finish among the others
    if wins[chaser] + games_left < my_w:
        return {"code": "clinched"}
    # Eliminated: at least `spots` other teams already have more wins than you can reach
    now = sorted(others, key=lambda r: -wins[r])
    target = now[spots - 1]                      # the team holding the last spot you'd need to pass
    if wins[target] > my_w + games_left:
        return {"code": "eliminated"}
    fmt = lambda x: int(x) if float(x).is_integer() else x
    if in_spot is None:
        in_spot = 1 + sum(1 for r in others if wins[r] > my_w) <= spots
    if in_spot:
        return {"code": "magic", "number": fmt(wins[chaser] + games_left + 1 - my_w), "vs": name_of(chaser), "games_left": games_left}
    return {"code": "elim", "number": fmt(my_w + games_left - wins[target] + 1), "vs": name_of(target), "games_left": games_left}


def _expected_points(starters, pts_map, proj_map, state_fn, players_db, stats_map, clock):
    """Most recent projection for one lineup, same rules as Week Record: finished players count their actual
    points, players in a game count points so far + projection × share of the game left, the rest their projection.
    Returns (expected, actual_so_far, players_live, players_to_play)."""
    exp = act = 0.0
    live = pre = 0
    for pid in starters or []:
        pid = str(pid)
        if not pid or pid == "0":
            continue
        p = players_db.get(pid) or {}
        proj = float(proj_map.get(pid, 0) or 0)
        actual = float(pts_map.get(pid, 0) or 0)
        st = state_fn(pid, p.get("team"), actual)
        act += actual
        if st == "final":
            exp += actual
        elif st == "live":
            live += 1
            c = (clock or {}).get(p.get("team"))
            frac = c.get("played") if c and c.get("state") == "in" else None
            if frac is None:
                snaps = (stats_map.get(pid) or {}).get("tm_off_snp") or 0
                frac = min(max(snaps / 64.0, 0.05), 0.97) if snaps else None
            left = min(max(proj - actual, 0.0), proj * 0.5) if frac is None else max(proj * (1 - frac), 0.0)
            exp += actual + left
        else:
            pre += 1
            exp += proj
    return round(exp, 2), round(act, 2), live, pre


@router.post("/analysis/playoff-odds")
async def get_playoff_odds(req: UserRequest, only_league_id: Optional[str] = None):
    """Monte Carlo playoff odds per league using each team's actual scoring mean ± sd and the real remaining schedule.
    only_league_id limits the run to one league (used by League Export)."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    SIMS = 1500
    proj_array, stats_array, nfl_sched, clock = await asyncio.gather(
        get_projections(season, week), get_stats(season, week), get_schedule(season, week),
        get_game_clock() if week >= current_week else _none())
    stats_map = build_stats_map(stats_array)
    state_fn, clock = _game_state_fn(week, week < current_week, nfl_sched, clock, stats_map, players_db)

    results = []
    for league in leagues:
        if only_league_id and league["league_id"] != only_league_id:
            continue
        ss = league.get("scoring_settings") or {}
        proj_map = build_proj_map(proj_array, ss)
        settings = league.get("settings", {})
        playoff_spots = settings.get("playoff_teams", 6)
        regular_season_end = max(1, settings.get("playoff_week_start", 15) - 1)
        if week > regular_season_end:
            continue

        rosters, league_users = await asyncio.gather(get_rosters(league["league_id"]), get_league_users(league["league_id"]))
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster or len(rosters) < 2:
            continue
        user_lookup = {u["user_id"]: u for u in league_users}
        team_name = lambda r: (user_lookup.get(r.get("owner_id")) or {}).get("metadata", {}).get("team_name") \
            or (user_lookup.get(r.get("owner_id")) or {}).get("display_name") or f"Team {r['roster_id']}"
        my_team_name = team_name(my_roster)
        team_ids = [r["roster_id"] for r in rosters]

        past_weeks = list(range(1, week))
        future_weeks = list(range(week, regular_season_end + 1))
        past, future = await asyncio.gather(
            asyncio.gather(*[get_matchups(league["league_id"], w) for w in past_weeks]),
            asyncio.gather(*[get_matchups(league["league_id"], w) for w in future_weeks]),
        )

        # Actual weekly scores per team (completed weeks with real points)
        scores = {rid: [] for rid in team_ids}
        for wk_m in past:
            if not wk_m or all((m.get("points") or 0) == 0 for m in wk_m):
                continue
            for m in wk_m:
                if m.get("roster_id") in scores:
                    scores[m["roster_id"]].append(float(m.get("points") or 0))

        # Projected starter totals as the prior
        proj_total = {r["roster_id"]: sum(proj_map.get(str(pid), 0) for pid in (r.get("starters") or []) if pid and pid != "0") for r in rosters}
        all_scores = [x for v in scores.values() for x in v]
        league_mu = sum(all_scores) / len(all_scores) if all_scores else (sum(proj_total.values()) / len(proj_total) or 100)
        if len(all_scores) >= 4:
            league_sd = (sum((x - league_mu) ** 2 for x in all_scores) / (len(all_scores) - 1)) ** 0.5
        else:
            league_sd = league_mu * 0.2

        strength = {}
        for rid in team_ids:
            sc = scores[rid]; n = len(sc)
            prior = proj_total.get(rid) or league_mu
            if n == 0:
                mu, sd = prior, league_sd
            else:
                act_mu = sum(sc) / n
                w = min(n / 4.0, 1.0)                       # trust actuals fully after 4 games
                mu = w * act_mu + (1 - w) * prior
                sd = (sum((x - act_mu) ** 2 for x in sc) / (n - 1)) ** 0.5 if n >= 3 else league_sd
                sd = max(sd, league_sd * 0.5)
            strength[rid] = (mu, sd)

        # Remaining schedule from real matchup ids (skip weeks Sleeper hasn't scheduled yet)
        schedule = []
        for wk_m in future:
            pairs = {}
            for m in wk_m or []:
                if m.get("matchup_id") is not None:
                    pairs.setdefault(m["matchup_id"], []).append(m["roster_id"])
            games = [(a[0], a[1]) for a in pairs.values() if len(a) == 2]
            if games:
                schedule.append(games)

        st_of = lambda r: r.get("settings") or {}
        base_wins = {r["roster_id"]: st_of(r).get("wins", 0) + 0.5 * st_of(r).get("ties", 0) for r in rosters}
        base_pf = {r["roster_id"]: st_of(r).get("fpts", 0) + st_of(r).get("fpts_decimal", 0) / 100.0 for r in rosters}

        seed = zlib.crc32(str(league["league_id"]).encode()) % 100000   # stable per league, any id format
        sim = _simulate_league(team_ids, strength, schedule, base_wins, base_pf, playoff_spots, SIMS, seed)
        me = sim[my_roster["roster_id"]]

        # Swing of the next game: odds if I win it vs if I lose it
        next_game, swing = None, None
        if schedule:
            opp = next((b if a == my_roster["roster_id"] else a for a, b in schedule[0] if my_roster["roster_id"] in (a, b)), None)
            if opp is not None:
                opp_r = next(r for r in rosters if r["roster_id"] == opp)
                if_win = _simulate_league(team_ids, strength, schedule, base_wins, base_pf, playoff_spots, 600, seed + 1,
                                          condition=(0, my_roster["roster_id"], opp))[my_roster["roster_id"]]["playoff_pct"]
                if_loss = _simulate_league(team_ids, strength, schedule, base_wins, base_pf, playoff_spots, 600, seed + 2,
                                           condition=(0, opp, my_roster["roster_id"]))[my_roster["roster_id"]]["playoff_pct"]
                mu_me, sd_me = strength[my_roster["roster_id"]]; mu_o, sd_o = strength[opp]
                next_game = {"week": future_weeks[0], "opp_name": team_name(opp_r), "my_mu": round(mu_me, 1), "opp_mu": round(mu_o, 1),
                             "win_prob": round(100 * 0.5 * (1 + math.erf((mu_me - mu_o) / (((sd_me ** 2 + sd_o ** 2) ** 0.5) * math.sqrt(2)))), 1),
                             "playoff_if_win": if_win, "playoff_if_loss": if_loss, "swing": round(if_win - if_loss, 1)}
                swing = next_game["swing"]

        pct = me["playoff_pct"]
        if pct >= 99.5:
            status, color, advice = "CLINCHED", "#00e5a0", "Locked in. Rest starters only if the seed is settled; otherwise play for the bye and points-for tiebreakers."
        elif pct >= 85:
            status, color, advice = "SAFE", "#00e5a0", "Bank FAAB and picks — spend only on upgrades that matter in the playoffs (bye weeks 15–17, matchups)."
        elif pct >= 60:
            status, color, advice = "LIKELY", "#5c9eff", "On track. Fix lineup leaks and make the small waiver upgrades; no need to overpay."
        elif pct >= 35:
            status, color, advice = "BUBBLE", "#ffb347", "Every game swings this. Spend FAAB here first and start the higher-ceiling players when you're the underdog."
        elif pct >= 10:
            status, color, advice = "LONG SHOT", "#ff8c42", "Need help. Chase upside on waivers; if the next game is lost, shift this league to rebuild mode."
        elif pct > 0.5:
            status, color, advice = "FADING", "#ff5c5c", "Mathematically alive only. Stop spending FAAB; move vets for picks before the deadline."
        else:
            status, color, advice = "ELIMINATED", "#ff5c5c", "Out of it. Full pivot: sell every aging asset, play the young guys, maximize next year's draft."

        standings = sorted(team_ids, key=lambda r: (-base_wins[r], -base_pf[r]))
        rank_now = standings.index(my_roster["roster_id"]) + 1
        line_wins = base_wins[standings[min(playoff_spots, len(standings)) - 1]]          # last team in
        first_out_wins = base_wins[standings[playoff_spots]] if playoff_spots < len(standings) else None
        clinch = _clinch_math(my_roster["roster_id"], team_ids, base_wins, playoff_spots,
                              (regular_season_end - week + 1) * (2 if settings.get("league_average_match") else 1),
                              lambda rid: team_name(next(x for x in rosters if x["roster_id"] == rid)), rank_now <= playoff_spots)
        others = sorted([(sim[r]["playoff_pct"], team_name(next(x for x in rosters if x["roster_id"] == r)), base_wins[r]) for r in team_ids], key=lambda t: -t[0])

        # This week's matchup on the most recent projection (actual points for finished players, live-updated
        # for players in a game), then the standings if every game this week ends that way → projected seed.
        this_week = None
        wk_m = future[0] if future and future_weeks and future_weeks[0] == week and week == current_week else None
        # Sleeper adds a finished week to the standings on Tuesday; if that has already happened, don't add it twice
        _st = st_of(my_roster)
        recorded = (_st.get("wins", 0) + _st.get("losses", 0) + _st.get("ties", 0)) / (2 if settings.get("league_average_match") else 1)
        already_counted = recorded >= week
        mine_m = next((m for m in wk_m or [] if m.get("roster_id") == my_roster["roster_id"]), None)
        if mine_m and mine_m.get("matchup_id") is not None:
            exp = {}
            info = {}
            for m in wk_m:
                if m.get("roster_id") in base_wins:
                    e_, a_, lv, pr = _expected_points(m.get("starters"), m.get("players_points") or {}, proj_map,
                                                      state_fn, players_db, stats_map, clock)
                    exp[m["roster_id"]] = e_; info[m["roster_id"]] = (a_, lv, pr)
            w2, pf2 = dict(base_wins), dict(base_pf)
            pairs = {}
            for m in wk_m:
                if m.get("matchup_id") is not None and m.get("roster_id") in exp:
                    pairs.setdefault(m["matchup_id"], []).append(m["roster_id"])
            for ids in pairs.values():
                if len(ids) != 2 or already_counted:
                    continue
                a, b = ids
                if exp[a] > exp[b]: w2[a] += 1
                elif exp[b] > exp[a]: w2[b] += 1
                else: w2[a] += 0.5; w2[b] += 0.5
            if settings.get("league_average_match") and exp and not already_counted:
                vals = sorted(exp.values()); n = len(vals)
                med = (vals[(n - 1) // 2] + vals[n // 2]) / 2
                for rid, v in exp.items():
                    w2[rid] += 1 if v > med else 0.5 if v == med else 0
            for rid, v in exp.items():
                pf2[rid] += 0 if already_counted else v
            proj_standings = sorted(team_ids, key=lambda r: (-w2[r], -pf2[r]))
            me_id = my_roster["roster_id"]
            opp_id = next((x for x in pairs.get(mine_m["matchup_id"], []) if x != me_id), None)
            if opp_id is not None:
                my_e, op_e = exp.get(me_id, 0), exp.get(opp_id, 0)
                a_me, lv_me, pr_me = info.get(me_id, (0, 0, 0)); a_op, lv_op, pr_op = info.get(opp_id, (0, 0, 0))
                started = bool(a_me or a_op or lv_me or lv_op)
                done = not (lv_me or pr_me or lv_op or pr_op)
                st_me = st_of(my_roster)
                add = 0 if already_counted else 1
                wins_p = st_me.get("wins", 0) + add * (1 if my_e > op_e else 0)
                losses_p = st_me.get("losses", 0) + add * (1 if my_e < op_e else 0)
                ties_p = st_me.get("ties", 0) + add * (1 if my_e == op_e else 0)
                if settings.get("league_average_match") and not already_counted:
                    if w2[me_id] - base_wins[me_id] - (1 if my_e > op_e else 0.5 if my_e == op_e else 0) >= 1: wins_p += 1
                    else: losses_p += 1
                proj_rank = proj_standings.index(me_id) + 1
                this_week = {
                    "week": week, "opp": team_name(next(x for x in rosters if x["roster_id"] == opp_id)),
                    "my_exp": my_e, "opp_exp": op_e, "my_actual": a_me, "opp_actual": a_op,
                    "result": "W" if my_e > op_e else "L" if my_e < op_e else "T",
                    "status": "final" if done or already_counted else "live" if started else "pre",
                    "my_left": {"live": lv_me, "pre": pr_me}, "opp_left": {"live": lv_op, "pre": pr_op},
                    "proj_record": f"{wins_p}-{losses_p}" + (f"-{ties_p}" if ties_p else ""),
                    "proj_rank": proj_rank, "rank_change": rank_now - proj_rank,
                    "proj_in": proj_rank <= playoff_spots,
                }

        results.append({
            "league_id": league["league_id"], "league": league["name"], "team": my_team_name,
            "games_played": st_of(my_roster).get("wins", 0) + st_of(my_roster).get("losses", 0) + st_of(my_roster).get("ties", 0),
            "record": f"{st_of(my_roster).get('wins', 0)}-{st_of(my_roster).get('losses', 0)}" + (f"-{st_of(my_roster)['ties']}" if st_of(my_roster).get("ties") else ""),
            "rank": rank_now, "total_teams": len(team_ids), "playoff_spots": playoff_spots, "byes": _byes_for(playoff_spots),
            "my_wins": base_wins[my_roster["roster_id"]], "my_pf": round(base_pf[my_roster["roster_id"]], 1),
            "line_wins": line_wins, "first_out_wins": first_out_wins,
            "games_left": len(schedule), "games_sampled": len(scores[my_roster["roster_id"]]),
            "my_mu": round(strength[my_roster["roster_id"]][0], 1), "my_sd": round(strength[my_roster["roster_id"]][1], 1),
            "league_mu": round(league_mu, 1),
            "playoff_pct": pct, "bye_pct": me["bye_pct"], "exp_wins": me["exp_wins"], "wins_hist": me["wins_hist"],
            "status": status, "color": color, "advice": advice, "clinch": clinch,
            "next_game": next_game, "this_week": this_week,
            "league_table": [{"team": n, "wins": w, "playoff_pct": p} for p, n, w in others],
        })

    order = {lg["name"]: i for i, lg in enumerate(leagues)}
    results.sort(key=lambda r: order.get(r["league"], 10**6))
    return {
        "week": week, "sims": SIMS, "season": season, "username": req.username,
        "summary": {
            "leagues": len(results),
            "clinched_or_safe": sum(1 for r in results if r["playoff_pct"] >= 85),
            "bubble": sum(1 for r in results if 10 <= r["playoff_pct"] < 85),
            "out": sum(1 for r in results if r["playoff_pct"] < 10),
            "avg_playoff_pct": round(sum(r["playoff_pct"] for r in results) / len(results), 1) if results else 0,
            "biggest_swing": max(results, key=lambda r: (r["next_game"] or {}).get("swing", -1))["league"] if any(r["next_game"] for r in results) else None,
        },
        "results": results,
        "note": f"{SIMS} simulations per league. Each team scores ~Normal(mean, sd) from its actual weekly points (blended with projections until 4 games), on the real remaining schedule. Ties broken by points-for.",
    }


# ── WEEKLY DIGEST ─────────────────────────────────────────────────────────────

LEVEL_RANK = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "INFO": 3}

@router.post("/analysis/weekly-digest")
async def get_weekly_digest(req: UserRequest):
    """One Sunday-morning checklist: runs alerts, optimal lineup, waiver watch, playoff odds and
    the live matchup read, then ranks every league by urgency."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    week = req.week or current_week
    r = UserRequest(username=req.username, week=week)

    async def safe(name, coro):
        try:
            return name, await coro, None
        except Exception as ex:  # one broken feature must not kill the digest
            return name, None, f"{type(ex).__name__}: {ex}"

    parts = await asyncio.gather(
        safe("injured", get_injured_starters(r)),
        safe("questionable", get_questionable_starters(r)),
        safe("bye", get_starters_on_bye(r)),
        safe("open", get_open_starter_spots(r)),
        safe("zero", get_zero_projection_starters(r)),
        safe("sfqb", get_superflex_non_qb(r)),
        safe("optimal", get_optimal_lineup(r)),
        safe("waiver", get_waiver_watch(r)),
        safe("odds", get_playoff_odds(r)),
        safe("chance", get_theres_a_chance(r)),
    )
    data = {name: d for name, d, _ in parts}
    errors = [f"{name}: {err}" for name, _, err in parts if err]

    by_league = {}
    def L(name, team=None):
        if name not in by_league:
            by_league[name] = {"league": name, "team": team or "", "items": []}
        if team and not by_league[name]["team"]:
            by_league[name]["team"] = team
        return by_league[name]
    def add(league, team, level, kind, text, detail=None):
        L(league, team)["items"].append({"level": level, "type": kind, "text": text, "detail": detail})

    for x in (data.get("open") or {}).get("results", []):
        add(x["league"], x.get("team"), "CRITICAL", "open_slot", f"{x['open_slots']} empty starter slot{'s' if x['open_slots'] != 1 else ''}")
    for x in (data.get("injured") or {}).get("results", []):
        names = ", ".join(f"{p['name']} ({p['status']})" for p in x["injured"])
        add(x["league"], x.get("team"), "CRITICAL", "injured", f"{len(x['injured'])} OUT/IR/Doubtful starter{'s' if len(x['injured']) != 1 else ''}", names)
    for x in (data.get("bye") or {}).get("results", []):
        names = ", ".join(p["name"] for p in x["on_bye"])
        add(x["league"], x.get("team"), "CRITICAL", "bye", f"{len(x['on_bye'])} starter{'s' if len(x['on_bye']) != 1 else ''} on bye", names)
    for x in (data.get("zero") or {}).get("results", []):
        # skip bye / OUT-IR cases already counted above
        zs = [z for z in x["zero_starters"] if not (z.get("status") or "").lower().startswith("on bye")
              and not ((z.get("injury_status") or "").lower() in ("out", "ir", "pup", "sus", "na"))]
        if zs:
            add(x["league"], x.get("team"), "HIGH", "zero_proj", f"{len(zs)} starter{'s' if len(zs) != 1 else ''} projected for 0", ", ".join(f"{z['name']} — {z.get('status', '')}" for z in zs))
    for x in (data.get("sfqb") or {}).get("results", []):
        fx = [f for f in x["flagged"] if f["level"] != "info"]
        if fx:
            add(x["league"], x.get("team"), "HIGH" if x["fix"] else "INFO", "superflex",
                f"Non-QB in Superflex: {', '.join(f['name'] for f in fx)}", "; ".join(f["verdict"] for f in fx))
    for x in (data.get("questionable") or {}).get("results", []):
        add(x["league"], x.get("team"), "MEDIUM", "questionable", f"{len(x['questionable'])} questionable starter{'s' if len(x['questionable']) != 1 else ''}", ", ".join(p["name"] for p in x["questionable"]))
    for x in (data.get("optimal") or {}).get("results", []):
        lvl = "HIGH" if x["gain"] >= 5 else "MEDIUM"
        mv = "; ".join(f"{m['type'].upper()} {m['player']['name']}" + (f" → {m['to_slot']}" if m.get("to_slot") else "") for m in x["moves"][:4])
        add(x["league"], x.get("team"), lvl, "lineup", f"Lineup leaves {x['gain']} pts on the bench ({len(x['moves'])} move{'s' if len(x['moves']) != 1 else ''})", mv)
    for x in (data.get("waiver") or {}).get("results", []):
        if x["candidates"]:
            top = x["candidates"][0]
            lvl = "HIGH" if top["gain"] >= 5 else "MEDIUM"
            others = ", ".join(c["name"] for c in x["candidates"][1:3])
            add(x["league"], x.get("team"), lvl, "waiver",
                f"Waiver: {top['name']} ({top['position']}) +{top['gain']} over {top['replaces'].get('name') or 'empty slot'}",
                (f"Drop {top['drop_candidate']['name']}. " if top.get("drop_candidate") else "") + (f"Also: {others}" if others else ""))
    odds_by_league = {x["league"]: x for x in (data.get("odds") or {}).get("results", [])}
    for name, x in odds_by_league.items():
        ng = x.get("next_game") or {}
        if ng and ng.get("swing", 0) >= 20:
            add(name, x.get("team"), "HIGH", "must_win", f"Must-win vs {ng['opp_name']}: playoff odds {ng['playoff_if_win']}% if win, {ng['playoff_if_loss']}% if loss", f"Win prob {ng['win_prob']}%")
        add(name, x.get("team"), "INFO", "odds", f"{x['status']} — {x['playoff_pct']}% playoffs, {x['record']} (#{x['rank']}/{x['total_teams']})", x["advice"])
    for x in (data.get("chance") or {}).get("results", []):
        if x["status"] in ("COIN FLIP", "THERE'S A CHANCE", "LONG SHOT"):
            add(x["league"], x.get("team"), "INFO", "live", f"Live: {x['status']} ({x['win_prob']}%) — {x['my_live']} vs {x['opp_live']} ({x['my_left']} / {x['opp_left']} players left)")

    # Make sure every league appears, even with nothing to do
    for lg in leagues:
        L(lg["name"])
    for name, x in odds_by_league.items():
        L(name, x.get("team"))

    out = []
    for lg in by_league.values():
        lg["items"].sort(key=lambda i: LEVEL_RANK[i["level"]])
        actionable = [i for i in lg["items"] if i["level"] != "INFO"]
        lg["urgency"] = actionable[0]["level"] if actionable else "CLEAN"
        lg["action_count"] = len(actionable)
        o = odds_by_league.get(lg["league"])
        lg["playoff_pct"] = o["playoff_pct"] if o else None
        lg["record"] = o["record"] if o else None
        out.append(lg)
    # Keep Sleeper's league order (stable across runs) — with ~100 leagues, re-sorting by urgency
    # makes the list jump around week to week. Items inside a league are still ordered by level.
    order = {lg["name"]: i for i, lg in enumerate(leagues)}
    out.sort(key=lambda lg: order.get(lg["league"], 10**6))

    return {
        "week": week,
        "summary": {
            "leagues": len(out),
            "critical": sum(1 for lg in out if lg["urgency"] == "CRITICAL"),
            "high": sum(1 for lg in out if lg["urgency"] == "HIGH"),
            "medium": sum(1 for lg in out if lg["urgency"] == "MEDIUM"),
            "clean": sum(1 for lg in out if lg["urgency"] == "CLEAN"),
            "total_actions": sum(lg["action_count"] for lg in out),
        },
        "leagues": out,
        "errors": errors,
    }


# ── ROOTING GUIDE (FOR / AGAINST COUNTS) ──────────────────────────────────────

@router.post("/analysis/rooting-guide")
async def get_rooting_guide(req: UserRequest):
    """How many times each player starts FOR the user vs AGAINST the user (opponents' starters)
    across every league this week. Players still to play are listed first, then those already played."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    TOP = 50

    stats_array, schedule = await asyncio.gather(get_stats(season, week), get_schedule(season, week))
    stats_map = build_stats_map(stats_array)
    byes = (NFL_TEAMS - {t for g in schedule for t in (g.get("home"), g.get("away")) if t}) if schedule else set()
    # A team has played if any of its players has gp >= 1 this week (fallback when the schedule feed is down)
    teams_played = {(players_db.get(pid) or {}).get("team") for pid, st in stats_map.items() if (st.get("gp") or 0) >= 1}
    teams_played.discard(None)

    # Live game status per NFL team from Sleeper's schedule feed
    team_status = {}
    for g in schedule:
        st = (g.get("status") or "").lower()
        for t in (g.get("home"), g.get("away")):
            if t:
                team_status[t] = st
    have_schedule = bool(team_status)

    def game_state(pid, p):
        """'pre' | 'live' | 'final'"""
        team = p.get("team")
        st = team_status.get(team)
        if st in ("complete", "final", "post_game"):
            return "final"
        if st in ("in_game", "in_progress", "live", "halftime"):
            return "live"
        if st in ("pre_game", "scheduled"):
            return "pre"
        # No schedule info: fall back to whether anyone on the team has a game played
        if (stats_map.get(pid, {}).get("gp") or 0) >= 1 or team in teams_played:
            return "final" if have_schedule else "live"   # without the feed we can't tell live from final
        return "pre"

    tally = {}  # pid -> {"for": n, "against": n, "for_leagues": [], "against_leagues": []}
    def bump(pid, side, league_name):
        t = tally.setdefault(pid, {"for": 0, "against": 0, "for_leagues": [], "against_leagues": []})
        t[side] += 1
        t[side + "_leagues"].append(league_name)

    leagues_counted, no_matchup = 0, []
    all_rosters = await asyncio.gather(*[get_rosters(lg["league_id"]) for lg in leagues])
    all_matchups = await asyncio.gather(*[get_matchups(lg["league_id"], week) for lg in leagues])
    for league, rosters, matchups in zip(leagues, all_rosters, all_matchups):
        my_roster = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my_roster:
            continue
        my_m = next((m for m in matchups if m["roster_id"] == my_roster["roster_id"]), None)
        if not my_m or my_m.get("matchup_id") is None:
            no_matchup.append(league["name"])
            continue
        opp_m = next((m for m in matchups if m.get("matchup_id") == my_m["matchup_id"] and m["roster_id"] != my_roster["roster_id"]), None)
        leagues_counted += 1
        for pid in (my_m.get("starters") or []):
            if pid and str(pid) != "0":
                bump(str(pid), "for", league["name"])
        for pid in ((opp_m or {}).get("starters") or []):
            if pid and str(pid) != "0":
                bump(str(pid), "against", league["name"])

    rows = []
    for pid, t in tally.items():
        p = players_db.get(pid)
        if not p:
            continue
        net = t["for"] - t["against"]
        rows.append({
            "id": pid, "name": player_name(p), "position": p.get("position", "UNK"), "team": p.get("team") or "FA",
            "for": t["for"], "against": t["against"], "net": net, "total": t["for"] + t["against"],
            "state": game_state(pid, p),
            "played": game_state(pid, p) != "pre",
            "bye": is_on_bye(p, byes, week),
            "injury_status": p.get("injury_status"),
            "for_leagues": t["for_leagues"], "against_leagues": t["against_leagues"],
        })

    key = lambda r: (-abs(r["net"]), -r["total"], r["name"])
    remaining = sorted([r for r in rows if r["state"] == "pre" and not r["bye"]], key=key)
    live = sorted([r for r in rows if r["state"] == "live"], key=key)
    done = sorted([r for r in rows if r["state"] == "final"], key=key)
    on_bye = sorted([r for r in rows if r["bye"] and r["state"] == "pre"], key=key)

    # Game-level rollup for the games still to come: which NFL teams carry the most rooting interest
    by_team = {}
    for r in remaining + live:
        g = by_team.setdefault(r["team"], {"team": r["team"], "for": 0, "against": 0, "players": 0, "state": r["state"]})
        g["for"] += r["for"]; g["against"] += r["against"]; g["players"] += 1
    games = sorted(by_team.values(), key=lambda g: (0 if g["state"] == "live" else 1, -(g["for"] + g["against"])))
    for g in games:
        g["net"] = g["for"] - g["against"]

    return {
        "week": week,
        "summary": {
            "leagues": leagues_counted, "no_matchup": no_matchup,
            "players_remaining": len(remaining), "players_live": len(live), "players_played": len(done), "players_on_bye": len(on_bye),
            "have_schedule": have_schedule,
            "unique_players": len(rows),
            "biggest_for": remaining[0] if remaining and remaining[0]["net"] > 0 else next((r for r in remaining if r["net"] > 0), None),
            "biggest_against": next((r for r in remaining if r["net"] < 0), None),
        },
        "remaining": remaining[:TOP], "remaining_total": len(remaining),
        "live": live[:TOP], "live_total": len(live),
        "played": done[:TOP], "played_total": len(done),
        "on_bye": on_bye[:TOP],
        "teams_remaining": games,
        "note": "Counts starters only (your lineup = FOR, opponent's lineup = AGAINST). Net = FOR − AGAINST; sorted by |net|. "
                "Game state comes from Sleeper's live schedule feed (pre-game / in progress / final).",
    }


# ── SEASON RECORDS (record / PF / PA / max PF per league) ─────────────────────

def _fpts(st, key):
    return round((st.get(key) or 0) + (st.get(key + "_decimal") or 0) / 100.0, 2)


@router.post("/analysis/season-records")
async def get_season_records(req: UserRequest):
    """One row per league: the user's team name, record, season points for, points against and
    max points for (Sleeper's 'ppts' = points with a perfect lineup every week)."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]

    all_rosters, all_users = await asyncio.gather(
        asyncio.gather(*[get_rosters(lg["league_id"]) for lg in leagues]),
        asyncio.gather(*[get_league_users(lg["league_id"]) for lg in leagues]),
    )
    rows = []
    for league, rosters, league_users in zip(leagues, all_rosters, all_users):
        my = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my:
            continue
        st = my.get("settings") or {}
        mu = next((u for u in league_users if u["user_id"] == user_id), None)
        team = (mu or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")
        w, l, t = st.get("wins", 0), st.get("losses", 0), st.get("ties", 0)
        gp = w + l + t
        pf, pa, maxpf = _fpts(st, "fpts"), _fpts(st, "fpts_against"), _fpts(st, "ppts")
        # rank in league by wins then PF (Sleeper's default standings)
        order = sorted(rosters, key=lambda r: (-(r.get("settings") or {}).get("wins", 0), -_fpts(r.get("settings") or {}, "fpts")))
        rank = next((i + 1 for i, r in enumerate(order) if r["roster_id"] == my["roster_id"]), None)
        rows.append({
            "league": league["name"], "team": team,
            "record": f"{w}-{l}" + (f"-{t}" if t else ""), "wins": w, "losses": l, "ties": t,
            "win_pct": round((w + 0.5 * t) / gp, 3) if gp else 0.0,
            "pf": pf, "pa": pa, "max_pf": maxpf,
            "pf_per_game": round(pf / gp, 1) if gp else 0.0,
            "pa_per_game": round(pa / gp, 1) if gp else 0.0,
            "diff": round(pf - pa, 2),
            "efficiency": round(100 * pf / maxpf, 1) if maxpf else None,
            "left_on_bench": round(maxpf - pf, 2) if maxpf else None,
            "rank": rank, "total_teams": len(rosters),
        })

    n = len(rows)
    tot_w = sum(r["wins"] for r in rows); tot_l = sum(r["losses"] for r in rows); tot_t = sum(r["ties"] for r in rows)
    effs = [r["efficiency"] for r in rows if r["efficiency"] is not None]
    return {
        "season": season, "week": current_week,
        "summary": {
            "leagues": n, "record": f"{tot_w}-{tot_l}" + (f"-{tot_t}" if tot_t else ""),
            "win_pct": round((tot_w + 0.5 * tot_t) / max(tot_w + tot_l + tot_t, 1), 3),
            "pf": round(sum(r["pf"] for r in rows), 1), "pa": round(sum(r["pa"] for r in rows), 1),
            "max_pf": round(sum(r["max_pf"] for r in rows), 1),
            "avg_efficiency": round(sum(effs) / len(effs), 1) if effs else None,
            "best_eff": max(rows, key=lambda r: r["efficiency"] or 0)["league"] if effs else None,
            "worst_eff": min(rows, key=lambda r: r["efficiency"] if r["efficiency"] is not None else 999)["league"] if effs else None,
        },
        "results": rows,
        "note": "Max PF is Sleeper's potential points (best possible lineup each week). Efficiency = PF ÷ Max PF. Rows are in your Sleeper league order.",
    }


# ── IR-ELIGIBLE PLAYERS NOT ON IR ─────────────────────────────────────────────

def _ir_allowed(settings: dict) -> set:
    """Injury statuses a league lets you keep in its IR slot (Sleeper default: IR and PUP only)."""
    allowed = {"IR", "PUP"}
    if settings.get("reserve_allow_out"):      allowed.add("OUT")
    if settings.get("reserve_allow_doubtful"): allowed.add("DOUBTFUL")
    if settings.get("reserve_allow_sus"):      allowed.add("SUS")
    if settings.get("reserve_allow_na"):       allowed.add("NA")
    if settings.get("reserve_allow_cov"):      allowed.add("COV")
    return allowed


@router.post("/alerts/ir-eligible")
async def get_ir_eligible(req: UserRequest):
    """Rostered players (starters or bench; taxi ignored) whose injury status qualifies for the league's
    IR slot but who are not in the reserve (IR) slot. Respects each league's reserve_allow_* settings."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    results = []

    all_rosters, all_users = await asyncio.gather(
        asyncio.gather(*[get_rosters(lg["league_id"]) for lg in leagues]),
        asyncio.gather(*[get_league_users(lg["league_id"]) for lg in leagues]),
    )
    for league, rosters, league_users in zip(leagues, all_rosters, all_users):
        my = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my:
            continue
        settings = league.get("settings") or {}
        ir_slots = max(int(settings.get("reserve_slots") or 0), sum(1 for x in (league.get("roster_positions") or []) if x == "IR"))
        allowed = _ir_allowed(settings)

        reserve = {str(x) for x in (my.get("reserve") or [])}
        starters = {str(x) for x in (my.get("starters") or [])}
        taxi = {str(x) for x in (my.get("taxi") or [])}
        mu = next((u for u in league_users if u["user_id"] == user_id), None)
        team = (mu or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")

        flagged, not_eligible = [], []
        for pid in (my.get("players") or []):
            pid = str(pid)
            if pid in reserve or pid in taxi:
                continue  # already on IR, or taxi (taxi players aren't costing a roster spot)
            p = players_db.get(pid)
            if not p:
                continue
            st = (p.get("injury_status") or "").upper()
            if st not in ("OUT", "IR", "PUP", "SUS", "NA", "COV", "DOUBTFUL"):
                continue
            if st == "DOUBTFUL" and "DOUBTFUL" not in allowed:
                continue  # doubtful is only interesting when the league allows it on IR
            row = {"id": pid, "name": player_name(p), "position": p.get("position"), "team": p.get("team") or "FA",
                   "status": st, "role": "starter" if pid in starters else "bench",
                   "injury": p.get("injury_body_part") or p.get("injury_notes") or None}
            (flagged if st in allowed else not_eligible).append(row)

        if not flagged and not not_eligible:
            continue
        open_ir = max(ir_slots - len(reserve), 0)
        results.append({
            "league": league["name"], "team": team,
            "ir_slots": ir_slots, "ir_used": len(reserve), "ir_open": open_ir,
            "allowed_statuses": sorted(allowed),
            "eligible": sorted(flagged, key=lambda r: (r["role"] != "starter", r["name"])),
            "not_eligible": sorted(not_eligible, key=lambda r: (r["role"] != "starter", r["name"])),
            "action": ("No IR slot in this league — drop or hold." if ir_slots == 0
                       else f"Move {min(len(flagged), open_ir)} to IR now ({open_ir} open)." if flagged and open_ir > 0
                       else "IR is full — swap someone out or drop." if flagged
                       else "Out this week but not IR-eligible here."),
        })

    n_elig = sum(len(r["eligible"]) for r in results)
    return {
        "results": results,
        "summary": {
            "leagues": len(results),
            "eligible_players": n_elig,
            "can_move_now": sum(min(len(r["eligible"]), r["ir_open"]) for r in results),
            "ir_full": sum(1 for r in results if r["eligible"] and r["ir_slots"] > 0 and r["ir_open"] == 0),
            "no_ir_slot": sum(1 for r in results if r["eligible"] and r["ir_slots"] == 0),
            "not_eligible_players": sum(len(r["not_eligible"]) for r in results),
        },
        "note": "Eligibility uses each league's IR rules (Sleeper default: IR and PUP only; some leagues also allow OUT, SUS, NA, COV or Doubtful). "
                "'Not eligible' lists OUT/other players the league won't let you stash, so you can decide to hold or drop.",
    }


# ── POWER RANKINGS (all my teams, best → worst) ──────────────────────────────

@router.post("/analysis/power-rankings")
async def get_power_rankings(req: UserRequest):
    """Every league's team ordered by how it is performing: a blend of record (win %, with a
    points-based adjustment so 'lucky' records don't over-rank) and roster rating (Juggernaut → Rebuild)."""
    user, season, current_week, evals = await _evaluate_all(req.username, req.week, as_of=True)
    as_of_week = min(req.week or current_week, current_week)
    rows = []
    for league, team, ev in evals:
        gp = ev["games_played"]
        # Record component: win% blended toward points-based expected win% early in the season
        pyth = ev.get("pyth_win_pct")
        if pyth is None and ev["fpts"] > 0 and ev["fpa"] > 0:
            pyth = ev["fpts"] ** 2.37 / (ev["fpts"] ** 2.37 + ev["fpa"] ** 2.37)
        rec_pct = ev["win_pct"] if gp else 0.5
        if pyth is not None and gp:
            w = min(gp / 6.0, 1.0)             # trust the raw record fully after ~6 games
            rec_pct = w * ev["win_pct"] + (1 - w) * (0.5 * ev["win_pct"] + 0.5 * pyth)
        record_score = 100 * rec_pct
        roster_score = 100 * (ev["roster_composite"] - 1) / 4      # composite runs 1..5 → 0..100
        standing_score = 100 * (1 - (ev["rank"] - 1) / max(ev["total_teams"] - 1, 1))
        if gp == 0:
            score = roster_score
        else:
            score = 0.5 * record_score + 0.35 * roster_score + 0.15 * standing_score
        rows.append({
            "league_id": league["league_id"], "league": league["name"], "team": team,
            "record": f"{ev['wins']}-{ev['losses']}" + (f"-{ev['ties']}" if ev["ties"] else ""),
            "win_pct": round(ev["win_pct"], 3), "games_played": gp,
            "rank": ev["rank"], "total_teams": ev["total_teams"], "in_playoffs": ev["in_playoffs"],
            "tier": ev["roster_tier"], "tier_color": ev["roster_tier_color"], "tier_icon": ev["roster_tier_icon"],
            "roster_composite": ev["roster_composite"], "blended_tier": ev["tier"],
            "pf": round(ev["fpts"], 1), "pa": round(ev["fpa"], 1), "pts_vs_avg": ev["pts_vs_avg"],
            "score": round(score, 1), "record_score": round(record_score, 1), "roster_score": round(roster_score, 1),
            "standing_score": round(standing_score, 1),
        })
    rows.sort(key=lambda r: (-r["score"], -r["win_pct"], -r["roster_composite"], r["league"]))
    for i, r in enumerate(rows, start=1):
        r["power_rank"] = i
    n = len(rows)
    tiers = {}
    for r in rows:
        tiers[r["tier"]] = tiers.get(r["tier"], 0) + 1
    return {
        "week": current_week, "as_of_week": as_of_week, "records_through": as_of_week - 1,
        "username": req.username.lower(), "season": season,
        "summary": {
            "leagues": n,
            "top": rows[0] if rows else None, "bottom": rows[-1] if rows else None,
            "avg_score": round(sum(r["score"] for r in rows) / n, 1) if n else 0,
            "tiers": tiers,
            "above_500": sum(1 for r in rows if r["win_pct"] > 0.5),
            "in_playoff_spot": sum(1 for r in rows if r["in_playoffs"]),
        },
        "results": rows,
        "note": "Score = 50% record (win %, nudged toward points-based expectation early in the year) + 35% roster rating "
                "(Juggernaut → Rebuild composite) + 15% league standing. Before week 1 it is roster rating only.",
    }


# ── PLAYER LOOKUP (where do I own him, starting or benched?) ─────────────────

@router.post("/analysis/player-lookup")
async def get_player_lookup(req: UserPlayerRequest):
    """Find a player by name and list every league where the user rosters him, with his role this
    week (starter slot / bench / IR / taxi), plus leagues where this week's opponent starts him."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    q = " ".join((req.player_name or "").lower().split())
    if not q:
        raise HTTPException(status_code=400, detail="Enter a player name.")

    # Match: exact full name first, then substring on full/last name; prefer active players on a team
    POS = ALL_POS_SET
    def nm(p): return player_name(p).lower()
    exact = [(pid, p) for pid, p in players_db.items() if p.get("position") in POS and nm(p) == q]
    cands = exact or [(pid, p) for pid, p in players_db.items() if p.get("position") in POS and (q in nm(p) or q == (p.get("last_name") or "").lower())]
    cands.sort(key=lambda t: (not t[1].get("team"), (t[1].get("status") or "") != "Active", nm(t[1])))
    if not cands:
        raise HTTPException(status_code=404, detail=f"No player matching '{req.player_name}'.")
    active = [c for c in cands if c[1].get("team")] or cands
    if len(active) > 1 and not exact:
        return {"ambiguous": True, "query": req.player_name,
                "matches": [{"id": pid, "name": player_name(p), "position": p.get("position"), "team": p.get("team") or "FA"} for pid, p in active[:12]],
                "note": "Several players match — type the full name."}
    pid, p = active[0]
    player = {"id": pid, "name": player_name(p), "position": p.get("position"), "team": p.get("team") or "FA",
              "injury_status": p.get("injury_status"), "age": p.get("age"), "years_exp": p.get("years_exp")}

    all_rosters, all_users, all_matchups = await asyncio.gather(
        asyncio.gather(*[get_rosters(lg["league_id"]) for lg in leagues]),
        asyncio.gather(*[get_league_users(lg["league_id"]) for lg in leagues]),
        asyncio.gather(*[get_matchups(lg["league_id"], week) for lg in leagues]),
    )
    owned, against, elsewhere, available = [], [], [], []
    for league, rosters, league_users, matchups in zip(leagues, all_rosters, all_users, all_matchups):
        my = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my:
            continue
        users = {u["user_id"]: u for u in league_users}
        tname = lambda r: (users.get(r.get("owner_id")) or {}).get("metadata", {}).get("team_name") or (users.get(r.get("owner_id")) or {}).get("display_name") or f"Team {r['roster_id']}"
        holder = next((r for r in rosters if pid in {str(x) for x in (r.get("players") or [])}), None)
        my_m = next((m for m in matchups if m["roster_id"] == my["roster_id"]), None)
        if holder is None:
            available.append({"league": league["name"], "team": tname(my)})
            continue
        if holder["roster_id"] == my["roster_id"]:
            starters = [str(x) for x in ((my_m or my).get("starters") or [])]
            slots = [x for x in league.get("roster_positions", []) if x not in ("BN", "IR", "TAXI")]
            if pid in {str(x) for x in (my.get("reserve") or [])}:
                role, slot = "IR", None
            elif pid in {str(x) for x in (my.get("taxi") or [])}:
                role, slot = "TAXI", None
            elif pid in starters:
                i = starters.index(pid); role, slot = "STARTER", (slots[i] if i < len(slots) else "?")
            else:
                role, slot = "BENCH", None
            owned.append({"league": league["name"], "team": tname(my), "role": role, "slot": slot,
                          "pts": float(((my_m or {}).get("players_points") or {}).get(pid, 0) or 0)})
        else:
            opp_m = next((m for m in matchups if my_m and m.get("matchup_id") == my_m.get("matchup_id") and m["roster_id"] != my["roster_id"]), None)
            is_opp = bool(opp_m and opp_m["roster_id"] == holder["roster_id"])
            starts = pid in {str(x) for x in ((opp_m or holder).get("starters") or [])}
            row = {"league": league["name"], "team": tname(my), "owner": tname(holder), "starting": starts}
            (against if is_opp else elsewhere).append(row)

    role_order = {"STARTER": 0, "BENCH": 1, "TAXI": 2, "IR": 3}
    owned.sort(key=lambda r: (role_order[r["role"]], r["league"]))
    return {
        "week": week, "player": player,
        "summary": {"leagues": len(leagues), "owned": len(owned),
                    "starting": sum(1 for r in owned if r["role"] == "STARTER"),
                    "bench": sum(1 for r in owned if r["role"] == "BENCH"),
                    "taxi": sum(1 for r in owned if r["role"] == "TAXI"),
                    "ir": sum(1 for r in owned if r["role"] == "IR"),
                    "against": len(against), "available": len(available), "elsewhere": len(elsewhere)},
        "owned": owned, "against": against, "available": available, "elsewhere": elsewhere,
    }


# ── TRADE FINDER (acquire a specific player) ──────────────────────────────────

def _age_mult(pos, age, superflex):
    """Dynasty age curve per position. Returns a multiplier on per-game production."""
    a = age or 27
    if pos == "RB":
        m = 1.15 if a <= 24 else 1.0 if a <= 26 else 0.85 if a == 27 else 0.7 if a == 28 else 0.55 if a == 29 else 0.4
    elif pos == "WR":
        m = 1.15 if a <= 24 else 1.0 if a <= 28 else 0.9 if a == 29 else 0.8 if a == 30 else 0.65 if a == 31 else 0.5
    elif pos == "TE":
        m = 1.1 if a <= 25 else 1.0 if a <= 29 else 0.85 if a == 30 else 0.7
    elif pos == "QB":
        m = 1.1 if a <= 26 else 1.0 if a <= 32 else 0.85 if a <= 35 else 0.65
        if superflex:
            m *= 1.3
    elif pos in ("DL", "LB", "DB"):
        m = 1.05 if a <= 25 else 1.0 if a <= 28 else 0.85 if a <= 30 else 0.65
    else:
        m = 0.3   # K / DEF carry little dynasty value
    return m


def _dyn_value(ppg, pos, age, superflex):
    """Dynasty trade value: production × age curve, convexed so studs > two average players."""
    base = max(ppg, 0) * _age_mult(pos, age, superflex)
    return round(base ** 1.3, 1)


def _owned_picks(roster_id, rosters, traded_picks, season, draft_rounds, seasons_ahead=2):
    """Future picks a roster holds: its own unless traded away, plus any acquired."""
    picks = []
    for yr in range(1, seasons_ahead + 1):
        yr_s = str(int(season) + yr)
        for rnd in range(1, draft_rounds + 1):
            for r in rosters:
                orig = r["roster_id"]
                owner = orig
                for tp in traded_picks:
                    if str(tp.get("season")) == yr_s and tp.get("round") == rnd and tp.get("roster_id") == orig:
                        owner = tp.get("owner_id")
                if owner == roster_id:
                    picks.append({"season": yr_s, "round": rnd, "original_roster": orig, "years_out": yr})
    return picks


@router.post("/analysis/trade-finder")
async def get_trade_finder(req: UserPlayerRequest):
    """For every league where another manager owns the named player, build two trade offers from the
    user's assets (players + future picks, up to 4-for-1) that the other side would plausibly accept:
    value parity with a premium, aimed at their roster needs and their contender/rebuild posture."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    weeks_completed = max(0, min(week - 1, current_week - 1))
    PROTECT = 3
    MAX_ASSETS = 4

    q = " ".join((req.player_name or "").lower().split())
    if not q:
        raise HTTPException(status_code=400, detail="Enter a player name.")
    POS = ALL_POS_SET
    nm = lambda p: player_name(p).lower()
    exact = [(pid, p) for pid, p in players_db.items() if p.get("position") in POS and nm(p) == q]
    cands = exact or [(pid, p) for pid, p in players_db.items() if p.get("position") in POS and (q in nm(p) or q == (p.get("last_name") or "").lower())]
    cands.sort(key=lambda t: (not t[1].get("team"), (t[1].get("status") or "") != "Active", nm(t[1])))
    if not cands:
        raise HTTPException(status_code=404, detail=f"No player matching '{req.player_name}'.")
    active = [c for c in cands if c[1].get("team")] or cands
    if len(active) > 1 and not exact:
        return {"ambiguous": True, "query": req.player_name,
                "matches": [{"id": pid, "name": player_name(p), "position": p.get("position"), "team": p.get("team") or "FA"} for pid, p in active[:12]]}
    tpid, tp = active[0]
    target = {"id": tpid, "name": player_name(tp), "position": tp.get("position"), "team": tp.get("team") or "FA",
              "age": tp.get("age"), "injury_status": tp.get("injury_status")}

    proj_array, weekly_by_player = await asyncio.gather(get_projections(season, week), _weekly_stats_by_player(season, weeks_completed))
    all_rosters, all_users, all_traded = await asyncio.gather(
        asyncio.gather(*[get_rosters(lg["league_id"]) for lg in leagues]),
        asyncio.gather(*[get_league_users(lg["league_id"]) for lg in leagues]),
        asyncio.gather(*[get_traded_picks(lg["league_id"]) for lg in leagues]),
    )

    results, no_offer, free_agent, mine = [], [], [], []
    for league, rosters, league_users, traded in zip(leagues, all_rosters, all_users, all_traded):
        my = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my:
            continue
        users = {u["user_id"]: u for u in league_users}
        tname = lambda r: (users.get(r.get("owner_id")) or {}).get("metadata", {}).get("team_name") or (users.get(r.get("owner_id")) or {}).get("display_name") or f"Team {r['roster_id']}"
        holder = next((r for r in rosters if tpid in {str(x) for x in (r.get("players") or [])}), None)
        if holder is None:
            free_agent.append({"league": league["name"], "team": tname(my)}); continue
        if holder["roster_id"] == my["roster_id"]:
            mine.append({"league": league["name"], "team": tname(my)}); continue

        ss = league.get("scoring_settings") or {}
        proj_map = build_proj_map(proj_array, ss)
        slots = [x for x in league.get("roster_positions", []) if x not in ("BN", "IR", "TAXI")]
        superflex = "SUPER_FLEX" in slots
        draft_rounds = int((league.get("settings") or {}).get("draft_rounds") or 4)

        def ppg(pid):
            avg, sd, gp, _ = _season_line(weekly_by_player.get(pid), ss)
            proj = proj_map.get(pid, 0)
            return 0.5 * proj + 0.5 * avg if gp >= 2 else proj
        def pl(pid):
            p = players_db.get(pid)
            if not p or p.get("position") not in POS:
                return None
            v = _dyn_value(ppg(pid), p["position"], p.get("age"), superflex)
            return {"type": "player", "id": pid, "name": player_name(p), "position": p["position"], "team": p.get("team") or "FA",
                    "age": p.get("age"), "ppg": round(ppg(pid), 1), "value": v, "injury_status": p.get("injury_status")}

        # League-wide value distribution → pick values + position baselines
        all_vals = sorted([x["value"] for r in rosters for pid in (r.get("players") or []) if (x := pl(str(pid)))], reverse=True)
        def pct(pq):
            if not all_vals: return 0
            return all_vals[min(int(len(all_vals) * (1 - pq)), len(all_vals) - 1)]
        pick_val = {1: pct(0.80), 2: pct(0.55), 3: pct(0.35), 4: pct(0.20)}
        def pick_value(pk):
            base = pick_val.get(pk["round"], pct(0.1))
            return round(base * (0.85 ** (pk["years_out"] - 1)), 1)

        # Their side: tier, needs, their lineup value at each position
        their_ev = _evaluate_league(league, holder, rosters, traded, players_db, proj_map, season, current_week)
        their_players = [x for pid in (holder.get("players") or []) if (x := pl(str(pid)))]
        their_players.sort(key=lambda x: -x["value"])
        tgt = next((x for x in their_players if x["id"] == tpid), None) or pl(tpid)
        target_value = tgt["value"]
        their_top3 = {x["id"] for x in their_players[:3]}
        # position needs: how many startable they have vs how many they need to start
        def pos_demand(pos):
            ded = sum(1 for sl in slots if sl == pos)
            flex = sum(1 / len(SLOT_ELIGIBILITY[sl]) for sl in slots if sl in SLOT_ELIGIBILITY and len(SLOT_ELIGIBILITY[sl]) > 1 and pos in SLOT_ELIGIBILITY[sl] and sl != "SUPER_FLEX")
            if pos == "QB" and superflex: flex += 1.0
            return ded + int(flex + 0.5)
        lg_pos_vals = {}
        for r in rosters:
            for pid in (r.get("players") or []):
                x = pl(str(pid))
                if x: lg_pos_vals.setdefault(x["position"], []).append(x["value"])
        def startable_cut(pos):  # value of the Nth best at that position league-wide, N = teams × demand
            vals = sorted(lg_pos_vals.get(pos, []), reverse=True)
            n = max(len(rosters) * max(pos_demand(pos), 1) - 1, 0)
            return vals[min(n, len(vals) - 1)] if vals else 0
        def need_of(roster_players, pos, exclude=set()):
            have = sum(1 for x in roster_players if x["position"] == pos and x["id"] not in exclude and x["value"] >= startable_cut(pos))
            return pos_demand(pos) - have      # >0 short, <0 surplus
        tf_pos = [x for x in ("QB", "RB", "WR", "TE") + IDP_POS if x in league_positions(league)]
        their_need = {pos: need_of(their_players, pos, exclude={tpid}) for pos in tf_pos}
        rebuild = their_ev["roster_tier"] in ("Rebuild", "Fringe")
        contender = their_ev["roster_tier"] in ("Juggernaut", "Contender")

        # My side: assets
        my_players = [x for pid in (my.get("players") or []) if (x := pl(str(pid))) and x["position"] in tf_pos]
        my_players.sort(key=lambda x: -x["value"])
        protected = {x["id"] for x in my_players[:PROTECT]}
        tgt_v_for_pool = (next((x for x in their_players if x["id"] == tpid), None) or pl(tpid))["value"]
        # candidates closest in value to the target (so cheap targets get cheap offers), not just my best players
        tradeable = sorted([x for x in my_players if x["id"] not in protected and (x["injury_status"] or "").upper() not in ("IR", "PUP", "OUT")],
                           key=lambda x: abs(x["value"] - tgt_v_for_pool))[:14]
        my_picks = [{"type": "pick", "id": f"pick-{pk['season']}-{pk['round']}-{pk['original_roster']}",
                     "name": f"{pk['season']} Round {pk['round']}" + ("" if pk["original_roster"] == my["roster_id"] else f" (via {tname(next(r for r in rosters if r['roster_id'] == pk['original_roster']))})"),
                     "round": pk["round"], "season": pk["season"], "years_out": pk["years_out"], "value": pick_value(pk)}
                    for pk in _owned_picks(my["roster_id"], rosters, traded, season, min(draft_rounds, 4))]
        my_picks.sort(key=lambda x: -x["value"])
        my_picks = my_picks[:6]
        my_need_after = lambda sent_ids: {pos: need_of(my_players, pos, exclude=sent_ids) for pos in tf_pos}
        my_need_before = my_need_after(set())

        premium = 1.05 + (0.10 if tpid in their_top3 else 0) - (0.03 if their_need.get(target["position"], 0) < 0 else 0)
        lo, hi = target_value * premium, target_value * premium * 1.18

        from itertools import combinations
        assets = [a for a in tradeable if a["value"] >= 1.0] + my_picks   # no zero-value throw-ins
        offers = []
        for k in range(1, MAX_ASSETS + 1):
            for combo in combinations(assets, k):
                sv = sum(a["value"] for a in combo)
                if sv < lo * 0.97 or sv > hi * 1.05:
                    continue
                players_sent = [a for a in combo if a["type"] == "player"]
                picks_sent = [a for a in combo if a["type"] == "pick"]
                # quality rule: no quantity-for-quality dumps — best piece ≥ 45% of target (picks-only exempt for rebuilders)
                best_piece = max(a["value"] for a in combo)
                if players_sent and best_piece < 0.45 * target_value:
                    continue
                if not players_sent and not rebuild and k > 2:
                    continue
                # my lineup rule: don't drop below demand at any position (target joins my roster)
                sent_ids = {a["id"] for a in players_sent}
                after = my_need_after(sent_ids)
                after[target["position"]] = after.get(target["position"], 0) - (1 if tgt["value"] >= startable_cut(target["position"]) else 0)
                # the trade must not make any position shortage worse than it already is
                if any(after[pos] > max(my_need_before[pos], 0) for pos in after):
                    continue
                # fit score
                fit = 0.0
                for a in players_sent:
                    n = their_need.get(a["position"], 0)
                    fit += 1.0 if n > 0 else -0.6 if n < -1 else 0.1
                    if contender and a["value"] >= startable_cut(a["position"]): fit += 0.4
                    if rebuild and (a["age"] or 30) <= 25: fit += 0.4
                    if rebuild and (a["age"] or 0) >= 28: fit -= 0.5
                for a in picks_sent:
                    fit += (0.9 if rebuild else 0.2 if contender else 0.5) * (1.2 if a["round"] == 1 else 0.8)
                parity = sv / target_value
                over = max(parity - premium, 0)
                score = fit - 1.5 * over - 0.25 * (k - 1) + (0.3 if lo <= sv <= hi else 0)
                offers.append({"assets": list(combo), "send_value": round(sv, 1), "ratio": round(parity, 2), "fit": round(fit, 2),
                               "score": round(score, 2), "has_pick": bool(picks_sent), "n": k})
        if not offers:
            no_offer.append({"league": league["name"], "team": tname(my), "owner": tname(holder), "target_value": target_value,
                             "reason": "can't reach value without touching your protected top 3" if tradeable or my_picks else "no tradeable assets"})
            continue
        offers.sort(key=lambda o: -o["score"])
        o1 = offers[0]
        # second offer: a different shape — include a pick if the first didn't (or vice-versa), else next-best distinct set
        ids1 = {a["id"] for a in o1["assets"]}
        distinct = [o for o in offers if not ids1 <= {a["id"] for a in o["assets"]} and not {a["id"] for a in o["assets"]} <= ids1]
        alt = [o for o in distinct if o["has_pick"] != o1["has_pick"]] or distinct
        o2 = alt[0] if alt else None
        def why(o):
            bits = []
            needs = [a["position"] for a in o["assets"] if a["type"] == "player" and their_need.get(a["position"], 0) > 0]
            if needs: bits.append(f"fills their {'/'.join(sorted(set(needs)))} need")
            if any(a["type"] == "pick" for a in o["assets"]): bits.append("picks suit a rebuilder" if rebuild else "pick sweetener")
            bits.append(f"{int(round(o['ratio'] * 100))}% of his value")
            return " · ".join(bits)
        def grade(o):
            return "A" if o["score"] >= 2.0 else "B" if o["score"] >= 1.0 else "C" if o["score"] >= 0.3 else "D"
        fmt = lambda o: o and {**o, "why": why(o), "grade": grade(o)}
        results.append({
            "league": league["name"], "team": tname(my), "owner": tname(holder),
            "owner_tier": their_ev["roster_tier"], "owner_tier_color": their_ev["roster_tier_color"], "owner_record": f"{their_ev['wins']}-{their_ev['losses']}",
            "target_value": target_value, "target_ppg": tgt["ppg"], "target_is_their_top3": tpid in their_top3,
            "their_need_at_pos": their_need.get(target["position"], 0), "superflex": superflex,
            "premium": round(premium, 2), "ask_range": [round(lo, 1), round(hi, 1)],
            "offers": [fmt(o1)] + ([fmt(o2)] if o2 else []),
            "protected": [x["name"] for x in my_players[:PROTECT]],
            "feasibility": o1["score"],
        })

    results.sort(key=lambda r: -r["feasibility"])
    return {
        "week": week, "player": target,
        "summary": {"leagues": len(leagues), "offers_built": len(results), "no_offer": len(no_offer), "free_agent": len(free_agent), "already_mine": len(mine),
                    "a_grade": sum(1 for r in results if r["offers"][0]["grade"] == "A")},
        "results": results, "no_offer": no_offer, "free_agent": free_agent, "mine": mine,
        "note": "Values = league-scored per-game production × a dynasty age curve (QBs boosted in superflex), convexed so stars outweigh depth. "
                "Picks are priced off that league's player value distribution (1st ≈ 80th percentile player, discounted 15%/yr out). "
                "Offers send 105–120%+ of his value (more if he's their top-3), favor positions they're short at, respect your top-3 protect list, "
                "never leave you short at a position, and cap at 4-for-1.",
    }


# ── HAIL MARY (games still in doubt + what it takes) ──────────────────────────

@router.post("/analysis/hail-mary")
async def get_hail_mary(req: UserRequest):
    """Only matchups that are genuinely still in doubt (10–90% win probability, players left to play).
    For each: points you need from your remaining players, scaled per player by projection, and what
    the opponent's remaining players must be held under."""
    LOW, HIGH = 10.0, 90.0
    base = await get_theres_a_chance(req)
    results, ignored_win, ignored_loss = [], [], []

    for r in base["results"]:
        if r["my_left"] + r["opp_left"] == 0:
            continue
        if r["win_prob"] > HIGH:
            ignored_win.append({"league": r["league"], "win_prob": r["win_prob"]}); continue
        if r["win_prob"] < LOW:
            ignored_loss.append({"league": r["league"], "win_prob": r["win_prob"]}); continue

        my_need = round(max(r["opp_exp"] - r["my_live"], 0), 1)       # to pass their expected final
        their_need = round(max(r["my_exp"] - r["opp_live"], 0), 1)    # what they need to pass yours
        my_rem, opp_rem = r["my_remaining_proj"], r["opp_remaining_proj"]

        def per_player(rows_pre, rows_live, total_needed, total_proj):
            scale = (total_needed / total_proj) if total_proj > 0 else None
            out = []
            for p in rows_live + rows_pre:
                proj = p.get("remaining_proj", p.get("proj_pts", 0)) or 0
                out.append({**p, "rem_proj": round(proj, 1),
                            "needs": round(proj * scale, 1) if scale is not None else None})
            return sorted(out, key=lambda x: -x["rem_proj"])

        mine = per_player(r["my_remaining"], r["my_in_progress"], my_need, my_rem)
        theirs = per_player(r["opp_remaining"], r["opp_in_progress"], their_need, opp_rem)

        if r["my_left"] == 0:
            situation, headline = "SWEAT IT OUT", f"You're done at {r['my_live']}. Their {r['opp_left']} remaining must score under {round(r['my_live'] - r['opp_live'], 1)} (projected {opp_rem})."
        elif r["opp_left"] == 0:
            situation, headline = "YOUR MOVE", f"They're done at {r['opp_live']}. You need {round(max(r['opp_live'] - r['my_live'], 0) + 0.01, 1)} from {r['my_left']} player{'s' if r['my_left'] != 1 else ''} (projected {my_rem})."
        elif r["my_live"] >= r["opp_live"] and r["win_prob"] >= 50:
            situation, headline = "HOLD ON", f"Ahead {r['my_live']}–{r['opp_live']}. Their {r['opp_left']} need {their_need} (projected {opp_rem}) to pass your expected {r['my_exp']}."
        elif my_need > my_rem * 1.15:
            situation, headline = "HAIL MARY", f"Need {my_need} from {r['my_left']} player{'s' if r['my_left'] != 1 else ''} — {int(round(100 * my_need / my_rem)) if my_rem else '∞'}% of their projection."
        else:
            situation, headline = "IN REACH", f"Need {my_need} from {r['my_left']} player{'s' if r['my_left'] != 1 else ''}, projected {my_rem}."

        pace = round(100 * my_need / my_rem) if my_rem > 0 and r["my_left"] > 0 else None
        results.append({
            "league": r["league"], "team": r["team"], "opp_name": r["opp_name"],
            "win_prob": r["win_prob"], "situation": situation, "headline": headline,
            "my_live": r["my_live"], "opp_live": r["opp_live"], "my_exp": r["my_exp"], "opp_exp": r["opp_exp"],
            "my_left": r["my_left"], "opp_left": r["opp_left"],
            "my_need": my_need, "my_remaining_proj": my_rem, "pace_pct": pace,
            "their_need": their_need, "opp_remaining_proj": opp_rem,
            "hold_under": round(r["my_live"] - r["opp_live"], 1) if r["my_left"] == 0 else None,
            "my_players": mine, "their_players": theirs,
        })

    results.sort(key=lambda x: abs(x["win_prob"] - 50))

    return {
        "week": base["week"], "have_schedule": base["have_schedule"],
        "summary": {
            "in_doubt": len(results),
            "favored": sum(1 for x in results if x["win_prob"] >= 50),
            "underdog": sum(1 for x in results if x["win_prob"] < 50),
            "ignored_locked": len(ignored_win), "ignored_lost": len(ignored_loss) + len(base.get("skipped", [])),
            "finished": len(base.get("finished", [])),
            "swing_wins": round(sum(x["win_prob"] for x in results) / 100, 1),
        },
        "results": results,
        "note": f"Shows only matchups between {int(LOW)}% and {int(HIGH)}% win probability with players still to play. "
                "'Needs' scales each remaining player's projection to the total required — the share he has to deliver.",
    }


# ── K / DEF LEAGUES ───────────────────────────────────────────────────────────

@router.post("/analysis/k-def-leagues")
async def get_k_def_leagues(req: UserRequest):
    """Every league whose starting lineup has a K or team DEF slot, with who is in each slot this week
    and a flag when that slot is empty, on bye, injured or projected for 0."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week

    proj_array, byes = await asyncio.gather(get_projections(season, week), bye_teams_for(season, week))
    targets = []
    for lg in leagues:
        slots = [x for x in (lg.get("roster_positions") or []) if x not in ("BN", "IR", "TAXI")]
        if "K" in slots or "DEF" in slots:
            targets.append((lg, slots))
    neither = [lg["name"] for lg in leagues if all(lg is not t[0] for t in targets)]

    fetched = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"]),
                                                    get_matchups(lg["league_id"], week)) for lg, _ in targets])
    results = []
    for (lg, slots), (rosters, league_users, matchups) in zip(targets, fetched):
        my = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my:
            continue
        mu = next((u for u in league_users if u["user_id"] == user_id), None)
        team = (mu or {}).get("metadata", {}).get("team_name") or user.get("display_name", "")
        proj_map = build_proj_map(proj_array, lg.get("scoring_settings") or {})
        my_m = next((m for m in matchups if m["roster_id"] == my["roster_id"]), None)
        starters = [str(x) for x in ((my_m or my).get("starters") or [])]
        roster_ids = {str(x) for x in (my.get("players") or [])}

        rows = []
        for i, sl in enumerate(slots):
            if sl not in ("K", "DEF"):
                continue
            pid = starters[i] if i < len(starters) else "0"
            p = players_db.get(pid) if pid and pid != "0" else None
            issue = None
            if not p:
                issue = "EMPTY"
            elif is_on_bye(p, byes, week):
                issue = "BYE"
            elif (p.get("injury_status") or "").upper() in ("OUT", "IR", "SUS"):
                issue = (p.get("injury_status") or "").upper()
            elif proj_map.get(pid, 0) <= 0:
                issue = "0 PROJ"
            # best rostered backup at that position not already starting
            backups = sorted([b for b in roster_ids if b not in starters and (players_db.get(b) or {}).get("position") == sl],
                             key=lambda b: -proj_map.get(b, 0))
            bk = backups[0] if backups else None
            rows.append({
                "slot": sl, "id": pid if p else None, "name": player_name(p) if p else None,
                "team": (p or {}).get("team"), "proj": round(proj_map.get(pid, 0), 1) if p else 0, "issue": issue,
                "backup": {"name": player_name(players_db[bk]), "team": players_db[bk].get("team"),
                           "proj": round(proj_map.get(bk, 0), 1)} if bk else None,
                "rostered_at_pos": sum(1 for b in roster_ids if (players_db.get(b) or {}).get("position") == sl),
            })
        results.append({
            "league": lg["name"], "team": team,
            "k_slots": slots.count("K"), "def_slots": slots.count("DEF"),
            "slots": rows, "issues": sum(1 for r in rows if r["issue"]),
        })

    return {
        "week": week,
        "summary": {
            "leagues": len(leagues), "with_k_or_def": len(results),
            "with_k": sum(1 for r in results if r["k_slots"]), "with_def": sum(1 for r in results if r["def_slots"]),
            "with_both": sum(1 for r in results if r["k_slots"] and r["def_slots"]),
            "neither": len(neither), "issues": sum(r["issues"] for r in results),
        },
        "results": results, "neither": neither,
    }


# ── ILLEGAL IR (on IR but no longer eligible) ─────────────────────────────────

@router.post("/alerts/ir-ineligible")
async def get_ir_ineligible(req: UserRequest):
    """Players sitting in a league's IR slot whose current status no longer qualifies under that league's
    IR rules (e.g. activated, now Questionable, or OUT in a league that only allows IR/PUP). Sleeper blocks
    adds, drops and trades until they are moved out, so each league gets a fix: activate if there's a free
    roster spot, otherwise who to drop, plus any IR-eligible player who could take the slot."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week

    proj_array = await get_projections(season, week)
    all_rosters, all_users = await asyncio.gather(
        asyncio.gather(*[get_rosters(lg["league_id"]) for lg in leagues]),
        asyncio.gather(*[get_league_users(lg["league_id"]) for lg in leagues]),
    )
    results, checked, with_ir = [], 0, 0
    for league, rosters, league_users in zip(leagues, all_rosters, all_users):
        my = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my:
            continue
        checked += 1
        reserve = [str(x) for x in (my.get("reserve") or [])]
        if not reserve:
            continue
        with_ir += 1
        settings = league.get("settings") or {}
        allowed = _ir_allowed(settings)
        proj_map = build_proj_map(proj_array, league.get("scoring_settings") or {})

        bad = []
        for pid in reserve:
            p = players_db.get(pid) or {}
            st = (p.get("injury_status") or "").upper()
            if st in allowed:
                continue
            if not st:
                why = "Healthy — no injury designation"
            elif st in ("OUT", "DOUBTFUL", "SUS", "NA", "COV"):
                why = f"{st.title() if st not in ('NA', 'COV', 'SUS') else st} — this league's IR only allows {', '.join(sorted(allowed))}"
            else:
                why = f"{st.title()} — not IR-eligible"
            bad.append({"id": pid, "name": player_name(p) or pid, "position": p.get("position"), "team": p.get("team") or "FA",
                        "status": st or "HEALTHY", "why": why, "proj": round(proj_map.get(pid, 0), 1)})
        if not bad:
            continue

        # Roster room: active roster = everything except IR and taxi; max = every non-IR/TAXI lineup+bench slot
        positions = league.get("roster_positions") or []
        max_active = sum(1 for x in positions if x not in ("IR", "TAXI"))
        taxi = {str(x) for x in (my.get("taxi") or [])}
        active = [str(x) for x in (my.get("players") or []) if str(x) not in set(reserve) and str(x) not in taxi]
        open_spots = max_active - len(active)
        starters = {str(x) for x in (my.get("starters") or [])}
        # weakest active non-starters as drop candidates
        drop_pool = sorted([pid for pid in active if pid not in starters and players_db.get(pid)],
                           key=lambda pid: proj_map.get(pid, 0))
        drops = [{"name": player_name(players_db[pid]), "position": players_db[pid].get("position"),
                  "proj": round(proj_map.get(pid, 0), 1)} for pid in drop_pool[:max(len(bad) - max(open_spots, 0), 0)]]
        # IR-eligible players on the active roster who could take the freed slot
        swap_in = [{"name": player_name(players_db[pid]), "position": players_db[pid].get("position"),
                    "status": (players_db[pid].get("injury_status") or "").upper()}
                   for pid in active if (players_db.get(pid) or {}).get("injury_status", "") and
                   (players_db[pid].get("injury_status") or "").upper() in allowed]

        n = len(bad)
        if open_spots >= n:
            fix = f"Activate {'him' if n == 1 else 'them'} — {open_spots} open roster spot{'s' if open_spots != 1 else ''}."
        elif open_spots > 0:
            fix = f"Activate {open_spots}, then drop {n - open_spots} to make room."
        else:
            fix = f"Roster is full — drop {n} to activate {'him' if n == 1 else 'them'}, or drop {'him' if n == 1 else 'them'}."
        mu = next((u for u in league_users if u["user_id"] == user_id), None)
        results.append({
            "league": league["name"],
            "team": (mu or {}).get("metadata", {}).get("team_name") or user.get("display_name", ""),
            "ineligible": bad, "allowed_statuses": sorted(allowed),
            "ir_used": len(reserve), "open_spots": max(open_spots, 0), "fix": fix,
            "drop_candidates": drops, "swap_in": swap_in,
        })

    return {
        "week": week,
        "summary": {"leagues_checked": checked, "leagues_with_ir": with_ir, "leagues_flagged": len(results),
                    "players": sum(len(r["ineligible"]) for r in results),
                    "need_drop": sum(1 for r in results if r["drop_candidates"])},
        "results": results,
        "note": "Sleeper locks adds, drops and trades in a league while an ineligible player sits in IR. "
                "Eligibility uses each league's own IR settings.",
    }


# ── SHARED: my team name ──────────────────────────────────────────────────────

def _team_name(roster, league_users, fallback=""):
    u = next((x for x in league_users if x.get("user_id") == (roster or {}).get("owner_id")), None)
    return (u or {}).get("metadata", {}).get("team_name") or (u or {}).get("display_name") or fallback


# ── EXPOSURE REPORT ───────────────────────────────────────────────────────────

@router.post("/analysis/exposure")
async def get_exposure(req: UserRequest):
    """How concentrated your portfolio is: most-owned players, how many of your lineups each one starts in,
    what share of your projected starting points rides on him, and NFL-team concentration among starters."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    proj_array, byes = await asyncio.gather(get_projections(season, week), bye_teams_for(season, week))
    fetched = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_matchups(lg["league_id"], week)) for lg in leagues])

    agg, team_starts, n_leagues, total_start_slots, total_proj = {}, {}, 0, 0, 0.0
    for lg, (rosters, matchups) in zip(leagues, fetched):
        my = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my:
            continue
        n_leagues += 1
        proj_map = build_proj_map(proj_array, lg.get("scoring_settings") or {})
        my_m = next((m for m in matchups if m["roster_id"] == my["roster_id"]), None)
        starters = [str(x) for x in ((my_m or my).get("starters") or []) if x and str(x) != "0"]
        lg_total = sum(proj_map.get(pid, 0) for pid in starters) or 1.0
        total_start_slots += len(starters); total_proj += lg_total
        for pid in (str(x) for x in (my.get("players") or [])):
            p = players_db.get(pid)
            if not p:
                continue
            a = agg.setdefault(pid, {"id": pid, "name": player_name(p), "position": p.get("position"), "team": p.get("team") or "FA",
                                     "age": p.get("age"), "injury_status": p.get("injury_status"),
                                     "owned": 0, "starting": 0, "proj_share_sum": 0.0, "proj_pts": 0.0, "leagues": []})
            a["owned"] += 1
            on = pid in starters
            if on:
                a["starting"] += 1
                a["proj_share_sum"] += proj_map.get(pid, 0) / lg_total
                a["proj_pts"] += proj_map.get(pid, 0)
                t = p.get("team") or "FA"
                team_starts[t] = team_starts.get(t, 0) + 1
            a["leagues"].append({"league": lg["name"], "starting": on})

    players = []
    for a in agg.values():
        a["own_pct"] = round(100 * a["owned"] / max(n_leagues, 1), 1)
        a["start_pct"] = round(100 * a["starting"] / max(n_leagues, 1), 1)
        a["portfolio_share"] = round(100 * a["proj_pts"] / max(total_proj, 1e-9), 2)   # % of ALL your projected starting pts
        a["avg_lineup_share"] = round(100 * a["proj_share_sum"] / max(a["starting"], 1), 1)  # % of a lineup when he starts
        a["on_bye"] = (a["team"] in byes)
        a.pop("proj_share_sum"); a["proj_pts"] = round(a["proj_pts"], 1)
        players.append(a)
    players.sort(key=lambda x: (-x["owned"], -x["starting"], x["name"]))
    by_risk = sorted(players, key=lambda x: -x["portfolio_share"])
    teams = sorted([{"team": t, "starts": n, "pct": round(100 * n / max(total_start_slots, 1), 1), "on_bye": t in byes}
                    for t, n in team_starts.items() if t != "FA"], key=lambda x: -x["starts"])
    pos_mix = {}
    for a in players:
        if a["starting"]:
            pos_mix[a["position"]] = pos_mix.get(a["position"], 0) + a["starting"]
    return {
        "week": week,
        "summary": {"leagues": n_leagues, "unique_players": len(players), "start_slots": total_start_slots,
                    "top5_share": round(sum(x["portfolio_share"] for x in by_risk[:5]), 1),
                    "top_team": teams[0] if teams else None,
                    "injured_exposure": round(sum(x["portfolio_share"] for x in players if (x["injury_status"] or "").upper() in ("OUT", "IR", "DOUBTFUL", "QUESTIONABLE")), 1)},
        "most_owned": players[:40], "biggest_risk": by_risk[:15], "teams": teams[:12], "position_mix": pos_mix,
        "note": "Portfolio share = this player's projected points ÷ your projected starting points across every league this week.",
    }


# ── BYE WEEK PLANNER ──────────────────────────────────────────────────────────

@router.post("/analysis/bye-planner")
async def get_bye_planner(req: UserRequest):
    """Looks ahead through the rest of the regular season and flags weeks where byes (plus long-term injuries)
    leave a league unable to fill its starting lineup."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    start = max(req.week or current_week, 1)
    last = 17
    weeks = list(range(start, last + 1))
    bye_list = await asyncio.gather(*[bye_teams_for(season, w) for w in weeks])
    byes_by_week = dict(zip(weeks, bye_list))
    fetched = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"])) for lg in leagues])

    LONG_OUT = ("IR", "PUP", "SUS", "NA")
    results, alerts_by_week = [], {}
    for lg, (rosters, league_users) in zip(leagues, fetched):
        my = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my:
            continue
        slots = [x for x in (lg.get("roster_positions") or []) if x not in ("BN", "IR", "TAXI")]
        reg_end = int((lg.get("settings") or {}).get("playoff_week_start") or 15) - 1
        exclude = {str(x) for x in (my.get("reserve") or [])} | {str(x) for x in (my.get("taxi") or [])}
        base_pool = []
        for pid in (str(x) for x in (my.get("players") or [])):
            p = players_db.get(pid)
            if not p or pid in exclude or not p.get("team"):
                continue
            st = (p.get("injury_status") or "").upper()
            if st in LONG_OUT:
                continue
            base_pool.append({"id": pid, "name": player_name(p), "position": p.get("position"), "team": p.get("team"),
                              "out_now": st == "OUT", "is_starter": pid in {str(x) for x in (my.get("starters") or [])}})
        starters_now = [x for x in base_pool if x["is_starter"]]
        bad_weeks = []
        for w in weeks:
            byes = byes_by_week.get(w) or set()
            if not byes:
                continue
            pool = [dict(x, pts=1.0) for x in base_pool if x["team"] not in byes and not (x["out_now"] and w == start)]
            lineup = compute_lineup(slots, [], pool, lambda pid: False, key="pts")
            empty = [sl["slot"] for sl in lineup if not sl["optimal"]]
            starters_on_bye = [x["name"] for x in starters_now if x["team"] in byes]
            if empty or len(starters_on_bye) >= 3:
                row = {"week": w, "empty_slots": empty, "starters_on_bye": starters_on_bye,
                       "bye_teams": sorted(byes), "severity": "CAN'T FILL" if empty else "THIN"}
                bad_weeks.append(row)
                if empty:
                    alerts_by_week[w] = alerts_by_week.get(w, 0) + 1
        if bad_weeks:
            results.append({"league": lg["name"], "team": _team_name(my, league_users, user.get("display_name", "")),
                            "weeks": bad_weeks, "cant_fill": sum(1 for b in bad_weeks if b["empty_slots"]),
                            "first_problem": bad_weeks[0]["week"]})
    results.sort(key=lambda r: (-r["cant_fill"], r["first_problem"], r["league"]))
    return {
        "from_week": start,
        "summary": {"leagues": sum(1 for lg, (ro, _) in zip(leagues, fetched) if any(r["owner_id"] == user_id for r in ro)),
                    "leagues_with_holes": sum(1 for r in results if r["cant_fill"]),
                    "leagues_thin": sum(1 for r in results if not r["cant_fill"]),
                    "worst_week": max(alerts_by_week, key=alerts_by_week.get) if alerts_by_week else None,
                    "by_week": [{"week": w, "leagues": alerts_by_week.get(w, 0), "bye_teams": sorted(byes_by_week.get(w) or [])} for w in weeks if byes_by_week.get(w)]},
        "results": results,
        "note": "CAN'T FILL = no legal player for a slot that week. THIN = 3+ of your current starters are on bye. "
                "Players on IR/PUP/SUS, taxi and with no NFL team are excluded; OUT players only for this week.",
    }


# ── ROSTER AGE PROFILE ────────────────────────────────────────────────────────

CLIFF = {"RB": 27, "WR": 30, "TE": 31, "QB": 35, "DL": 30, "LB": 30, "DB": 30}


def _core_age(league, my_roster, players_db, proj_map):
    """Age of the best projected lineup ('core') and its contention window.
    Returns dict(core, pool, core_age, window, past_cliff, next_year, in_two, share_aging) or None."""
    slots = [x for x in (league.get("roster_positions") or []) if x not in ("BN", "IR", "TAXI")]
    pool = []
    for pid in (str(x) for x in (my_roster.get("players") or [])):
        p = players_db.get(pid)
        if p and p.get("age") and p.get("position") in CLIFF:
            pool.append({"id": pid, "name": player_name(p), "position": p["position"], "team": p.get("team") or "FA",
                         "age": int(p["age"]), "pts": proj_map.get(pid, 0)})
    core = [sl["optimal"] for sl in compute_lineup(slots, [], pool, lambda pid: False, key="pts") if sl["optimal"]]
    if not core:
        return None
    core_age = round(sum(x["age"] for x in core) / len(core), 1)
    past_cliff = [x for x in core if x["age"] >= CLIFF[x["position"]]]
    next_year = [x for x in core if x["age"] == CLIFF[x["position"]] - 1]
    in_two = [x for x in core if x["age"] == CLIFF[x["position"]] - 2]
    share_aging = sum(x["pts"] for x in past_cliff + next_year) / max(sum(x["pts"] for x in core), 1e-9)
    window = ("Closing" if share_aging >= 0.40 else "Win now" if core_age >= 27.5
              else "Rising" if core_age <= 25.0 else "Open")
    return {"core": core, "pool": pool, "core_age": core_age, "window": window, "past_cliff": past_cliff,
            "next_year": next_year, "in_two": in_two, "share_aging": share_aging}

@router.post("/analysis/age-profile")
async def get_age_profile(req: UserRequest):
    """Starter age by league, the players about to hit their position's age cliff, and a contention window."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    proj_array = await get_projections(season, current_week)
    fetched = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"])) for lg in leagues])

    results = []
    for lg, (rosters, league_users) in zip(leagues, fetched):
        my = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my:
            continue
        proj_map = build_proj_map(proj_array, lg.get("scoring_settings") or {})
        # "core" = best possible lineup by projection, so age reflects who actually drives the team
        ca = _core_age(lg, my, players_db, proj_map)
        if not ca:
            continue
        core, pool, core_age, window = ca["core"], ca["pool"], ca["core_age"], ca["window"]
        past_cliff, next_year, in_two, share_aging = ca["past_cliff"], ca["next_year"], ca["in_two"], ca["share_aging"]
        def avg(xs): return round(sum(xs) / len(xs), 1) if xs else None
        by_pos = {}
        for x in core:
            by_pos.setdefault(x["position"], []).append(x["age"])
        young = [x for x in pool if x["age"] <= 24]
        st = my.get("settings") or {}
        w, l, t = st.get("wins", 0), st.get("losses", 0), st.get("ties", 0)
        results.append({
            "league": lg["name"], "team": _team_name(my, league_users, user.get("display_name", "")),
            "record": f"{w}-{l}" + (f"-{t}" if t else ""), "win_pct": round((w + 0.5 * t) / (w + l + t), 3) if (w + l + t) else None,
            "core_age": core_age, "roster_age": avg([x["age"] for x in pool]),
            "pos_age": {k: avg(v) for k, v in by_pos.items()},
            "past_cliff": [{k: x[k] for k in ("name", "position", "age")} for x in sorted(past_cliff, key=lambda x: -x["age"])],
            "cliff_next_year": [{k: x[k] for k in ("name", "position", "age")} for x in next_year],
            "cliff_in_two": [{k: x[k] for k in ("name", "position", "age")} for x in in_two],
            "aging_points_pct": round(100 * share_aging), "young_assets": len(young),
            "window": window,
        })
    results.sort(key=lambda r: -(r["core_age"] or 0))
    n = len(results)
    return {
        "summary": {"leagues": n, "avg_core_age": round(sum(r["core_age"] for r in results) / n, 1) if n else None,
                    "closing": sum(1 for r in results if r["window"] == "Closing"),
                    "win_now": sum(1 for r in results if r["window"] == "Win now"),
                    "open": sum(1 for r in results if r["window"] == "Open"),
                    "rising": sum(1 for r in results if r["window"] == "Rising"),
                    "cliff_next_year": sum(len(r["cliff_next_year"]) for r in results)},
        "cliffs": CLIFF, "results": results,
        "note": "Core = your best projected lineup. Age cliffs: RB 27, WR 30, TE 31, QB 35, IDP 30. "
                "Closing = 40%+ of core points from players at or one year from their cliff.",
    }


# ── ROOKIE DRAFT BOARD ────────────────────────────────────────────────────────

@router.post("/analysis/rookie-board")
async def get_rookie_board(req: UserRequest):
    """Next rookie draft per league: the picks you hold, where they'll likely land (from current standings),
    and the positions your roster needs most for the future."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    proj_array = await get_projections(season, current_week)
    fetched = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"]),
                                                    get_traded_picks(lg["league_id"])) for lg in leagues])
    results, total_picks, firsts = [], 0, 0
    for lg, (rosters, league_users, traded) in zip(leagues, fetched):
        my = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my:
            continue
        settings = lg.get("settings") or {}
        rounds = int(settings.get("draft_rounds") or 4)
        n = len(rosters)
        draft_season = str(int(season) + 1)
        held = [pk for pk in _owned_picks(my["roster_id"], rosters, traded, season, rounds, seasons_ahead=1) if pk["season"] == draft_season]
        # projected slot: worst record picks first (wins asc, then points for asc)
        def fp(r): st = r.get("settings") or {}; return (st.get("wins", 0) + 0.5 * st.get("ties", 0), (st.get("fpts", 0) or 0) + (st.get("fpts_decimal", 0) or 0) / 100)
        order = sorted(rosters, key=fp)
        slot_of = {r["roster_id"]: i + 1 for i, r in enumerate(order)}
        users_by_roster = {r["roster_id"]: _team_name(r, league_users, f"Team {r['roster_id']}") for r in rosters}
        picks = []
        for pk in sorted(held, key=lambda x: (x["round"], slot_of.get(x["original_roster"], 99))):
            sl = slot_of.get(pk["original_roster"], (n + 1) // 2)
            picks.append({"round": pk["round"], "slot": sl, "label": f"{pk['round']}.{sl:02d}",
                          "overall": (pk["round"] - 1) * n + sl,
                          "via": None if pk["original_roster"] == my["roster_id"] else users_by_roster.get(pk["original_roster"]),
                          "tier": "Early" if sl <= n / 3 else "Mid" if sl <= 2 * n / 3 else "Late"})
        total_picks += len(picks); firsts += sum(1 for x in picks if x["round"] == 1)

        # future needs: per position, demand vs young startable players and aging starters
        proj_map = build_proj_map(proj_array, lg.get("scoring_settings") or {})
        slots = [x for x in (lg.get("roster_positions") or []) if x not in ("BN", "IR", "TAXI")]
        superflex = "SUPER_FLEX" in slots
        te_prem = float((lg.get("scoring_settings") or {}).get("bonus_rec_te") or 0) > 0
        needs = []
        for pos in [x for x in ("QB", "RB", "WR", "TE") if x in league_positions(lg)]:
            demand = sum(1 for x in slots if x == pos) + sum(0.5 for x in slots if x != pos and pos in SLOT_ELIGIBILITY.get(x, []) and len(SLOT_ELIGIBILITY.get(x, [])) > 1)
            useful = [players_db[pid] for pid in (str(x) for x in (my.get("players") or [])) if (players_db.get(pid) or {}).get("position") == pos]
            young = sum(1 for p in useful if (p.get("age") or 99) <= 25)
            aging = sum(1 for p in useful if (p.get("age") or 0) >= CLIFF.get(pos, 30) - 1)
            score = demand * 1.5 - young + 0.75 * aging - 0.25 * max(len(useful) - demand - 1, 0)
            if pos == "QB" and superflex: score += 1.0
            if pos == "TE" and te_prem: score += 0.5
            needs.append({"position": pos, "score": round(score, 2), "young": young, "aging": aging, "rostered": len(useful)})
        needs.sort(key=lambda x: -x["score"])
        targets = [x["position"] for x in needs[:2]]
        results.append({
            "league": lg["name"], "team": users_by_roster.get(my["roster_id"]), "draft_season": draft_season,
            "teams": n, "rounds": rounds, "picks": picks, "first_pick": picks[0]["label"] if picks else None,
            "needs": needs, "targets": targets, "superflex": superflex, "te_premium": te_prem,
            "my_projected_slot": slot_of.get(my["roster_id"]),
        })
    results.sort(key=lambda r: (r["picks"][0]["overall"] if r["picks"] else 999, r["league"]))
    return {
        "summary": {"leagues": len(results), "total_picks": total_picks, "firsts": firsts,
                    "no_picks": sum(1 for r in results if not r["picks"]),
                    "early_firsts": sum(1 for r in results for x in r["picks"] if x["round"] == 1 and x["tier"] == "Early")},
        "results": results,
        "note": "Draft slots are projected from current standings (worst record picks first; ties by points for) and "
                "will move as the season finishes. Targets weigh lineup demand, young players you already have, "
                "starters near their age cliff, superflex and TE premium.",
    }


# ── LEAGUE SHEET (lineup format / record / projection / needs) ────────────────

SLOT_ABBR = {"SUPER_FLEX": "SF", "REC_FLEX": "W/T", "WRRB_FLEX": "W/R", "IDP_FLEX": "IDP"}

def _roster_needs(slots, players, players_db):
    """Positions where the roster is short of starters + depth. Same rules as My Position Needs:
    flex demand is shared across eligible positions, SUPER_FLEX counts toward QB, +1 depth (+2 at QB)."""
    counts = {}
    for p in players:
        for pos in (p.get("fantasy_positions") or [p.get("position")]):
            counts[pos] = counts.get(pos, 0) + 1
    needs = []
    for pos in [x for x in ALL_POS if any(x in SLOT_ELIGIBILITY.get(sl, [sl]) for sl in slots)]:
        dedicated = sum(1 for sl in slots if sl == pos)
        share = 0.0
        for sl in slots:
            el = SLOT_ELIGIBILITY.get(sl, [sl])
            if sl == pos or pos not in el or len(el) == 1:
                continue
            share += (1.0 if pos == "QB" else 0.0) if sl == "SUPER_FLEX" else 1.0 / len(el)
        flex_need = int(share + 0.5)
        depth = 2 if pos == "QB" and "SUPER_FLEX" in slots else 1 if pos in ("QB", "RB", "WR", "TE", "DL", "LB", "DB") else 0
        need_n = dedicated + flex_need + depth
        have = counts.get(pos, 0)
        if have < need_n:
            needs.append({"position": pos, "have": have, "need": need_n, "short": need_n - have,
                          "critical": have < dedicated + flex_need})
    needs.sort(key=lambda x: (not x["critical"], -x["short"]))
    return needs


@router.post("/analysis/league-sheet")
async def get_league_sheet(req: UserRequest):
    """One row per league: starting lineup format, record, this week's projection, and roster needs."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    proj_array = await get_projections(season, week)
    fetched = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"]),
                                                    get_matchups(lg["league_id"], week)) for lg in leagues])
    rows = []
    for order, (lg, (rosters, league_users, matchups)) in enumerate(zip(leagues, fetched)):
        my = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my:
            continue
        slots = [x for x in (lg.get("roster_positions") or []) if x not in ("BN", "IR", "TAXI")]
        proj_map = build_proj_map(proj_array, lg.get("scoring_settings") or {})
        my_m = next((m for m in matchups if m["roster_id"] == my["roster_id"]), None)
        opp_m = next((m for m in matchups if my_m and m.get("matchup_id") is not None
                      and m.get("matchup_id") == my_m.get("matchup_id") and m["roster_id"] != my["roster_id"]), None)
        def total(m):
            return round(sum(proj_map.get(str(x), 0) for x in ((m or {}).get("starters") or []) if x and str(x) != "0"), 1)
        my_proj = total(my_m or my)
        opp_proj = total(opp_m) if opp_m else None
        st = my.get("settings") or {}
        w, l, t = st.get("wins", 0), st.get("losses", 0), st.get("ties", 0)
        gp = w + l + t
        excl = {str(x) for x in (my.get("reserve") or [])} | {str(x) for x in (my.get("taxi") or [])}
        active = [players_db[pid] for pid in (str(x) for x in (my.get("players") or []))
                  if pid not in excl and pid in players_db and players_db[pid].get("team")]
        rows.append({
            "order": order, "league": lg["name"], "team": _team_name(my, league_users, user.get("display_name", "")),
            "lineup": "/".join(SLOT_ABBR.get(x, x) for x in slots), "starters": len(slots),
            "record": f"{w}-{l}" + (f"-{t}" if t else ""), "win_pct": round((w + 0.5 * t) / gp, 3) if gp else 0.0,
            "proj": my_proj, "opp_proj": opp_proj,
            "proj_win": (my_proj > opp_proj) if opp_proj is not None else None,
            "needs": _roster_needs(slots, active, players_db),
        })
    return {
        "week": week,
        "summary": {"leagues": len(rows),
                    "with_needs": sum(1 for r in rows if r["needs"]),
                    "critical": sum(1 for r in rows if any(n["critical"] for n in r["needs"])),
                    "proj_wins": sum(1 for r in rows if r["proj_win"]),
                    "proj_losses": sum(1 for r in rows if r["proj_win"] is False),
                    "total_proj": round(sum(r["proj"] for r in rows), 1)},
        "results": rows,
        "note": "Needs = positions with fewer active players (not IR/taxi) than starters + flex share + depth. "
                "Red = can't even fill your starters there.",
    }


# ── APP SHELL HELPERS (used by the UI on startup) ─────────────────────────────

@router.get("/state")
async def get_state():
    """Current NFL season and week, so the UI can default its week picker."""
    st = await get_nfl_state()
    return {"season": st.get("season"), "week": st.get("week") or 1, "season_type": st.get("season_type")}


@router.post("/me")
async def get_me(req: UserRequest):
    """Validates a username and returns display name, avatar and league count for the header."""
    try:
        user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username, warm=False)
    except Exception:
        raise HTTPException(status_code=404, detail=f"Sleeper user '{req.username}' not found.")
    if not user or not user.get("user_id"):
        raise HTTPException(status_code=404, detail=f"Sleeper user '{req.username}' not found.")
    return {"username": req.username, "display_name": user.get("display_name") or req.username,
            "avatar": user.get("avatar"), "leagues": len(leagues), "season": season, "week": current_week}


@router.post("/schedule")
async def get_week_schedule(req: UserRequest):
    """NFL games for a week as {team: {opp, home, status}}; teams missing from the map are on bye."""
    st = await get_nfl_state()
    season = st.get("season")
    week = req.week or st.get("week") or 1
    games = await get_schedule(season, week)
    out = {}
    for g in games:
        h, a = g.get("home"), g.get("away")
        if h and a:
            out[h] = {"opp": a, "home": True, "status": g.get("status")}
            out[a] = {"opp": h, "home": False, "status": g.get("status")}
    return {"season": season, "week": week, "teams": out, "has_schedule": bool(out)}


# ── TRADE DEADLINES ───────────────────────────────────────────────────────────

@router.post("/analysis/trade-deadlines")
async def get_trade_deadlines(req: UserRequest):
    """Every league's trade deadline, soonest first. Sleeper closes trading as soon as the final NFL game
    of the deadline week finishes; a deadline of 99 (or anything outside weeks 1–18) means no deadline."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    fetched, proj_array = await asyncio.gather(
        asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"])) for lg in leagues]),
        get_projections(season, current_week))

    raw = {lg["league_id"]: (lg.get("settings") or {}).get("trade_deadline") for lg in leagues}
    weeks_needed = sorted({int(w) for w in raw.values() if isinstance(w, (int, float)) and 1 <= int(w) <= 18})
    scheds = dict(zip(weeks_needed, await asyncio.gather(*[get_schedule(season, w) for w in weeks_needed])))

    def closes(w):
        games = scheds.get(w) or []
        dates = sorted(g.get("date") for g in games if g.get("date"))
        done = bool(games) and all((g.get("status") or "").lower() in ("complete", "final", "post_game") for g in games)
        return (dates[-1] if dates else None), done

    open_, none_, passed = [], [], []
    for lg, (rosters, league_users) in zip(leagues, fetched):
        my = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my:
            continue
        st = my.get("settings") or {}
        w_, l_, t_ = st.get("wins", 0), st.get("losses", 0), st.get("ties", 0)
        order = sorted(rosters, key=lambda r: (-(r.get("settings") or {}).get("wins", 0),
                                               -((r.get("settings") or {}).get("fpts", 0) or 0)))
        rank = next((i + 1 for i, r in enumerate(order) if r["roster_id"] == my["roster_id"]), None)
        playoff_teams = int((lg.get("settings") or {}).get("playoff_teams") or 6)
        row = {"league_id": lg["league_id"], "league": lg["name"], "team": _team_name(my, league_users, user.get("display_name", "")),
               "record": f"{w_}-{l_}" + (f"-{t_}" if t_ else ""), "win_pct": round((w_ + 0.5 * t_) / (w_ + l_ + t_), 3) if (w_ + l_ + t_) else None,
               "rank": rank, "teams": len(rosters), "in_playoff_spot": bool(rank and rank <= playoff_teams)}
        ca = _core_age(lg, my, players_db, build_proj_map(proj_array, lg.get("scoring_settings") or {}))
        row.update({"core_age": ca["core_age"] if ca else None, "window": ca["window"] if ca else None})
        dl = raw[lg["league_id"]]
        if not isinstance(dl, (int, float)) or not 1 <= int(dl) <= 18:
            none_.append({**row, "status": "NO DEADLINE", "deadline_week": None}); continue
        dl = int(dl)
        last_date, week_done = closes(dl)
        if dl < current_week or (dl == current_week and week_done):
            passed.append({**row, "status": "PASSED", "deadline_week": dl, "closes_after": last_date})
        else:
            open_.append({**row, "status": "THIS WEEK" if dl == current_week else "OPEN", "deadline_week": dl,
                          "weeks_left": dl - current_week, "closes_after": last_date})

    open_.sort(key=lambda r: (r["deadline_week"], r["league"].lower()))
    passed.sort(key=lambda r: (-r["deadline_week"], r["league"].lower()))
    none_.sort(key=lambda r: r["league"].lower())
    groups = []
    for r in open_:
        if not groups or groups[-1]["deadline_week"] != r["deadline_week"]:
            groups.append({"deadline_week": r["deadline_week"], "closes_after": r["closes_after"],
                           "weeks_left": r["weeks_left"], "leagues": []})
        groups[-1]["leagues"].append(r)
    return {
        "current_week": current_week, "season": season,
        "summary": {"leagues": len(open_) + len(none_) + len(passed), "open": len(open_),
                    "this_week": sum(1 for r in open_ if r["status"] == "THIS WEEK"),
                    "no_deadline": len(none_), "passed": len(passed),
                    "next": groups[0] if groups else None},
        "groups": groups, "no_deadline": none_, "passed": passed,
        "note": "Sleeper closes trading as soon as the final NFL game of the deadline week finishes. "
                "Dates come from the NFL schedule (date of that week's last game).",
    }


# ── PLAYOFF PICTURE (in a spot by seed, then everyone else by odds) ───────────

@router.post("/analysis/playoff-picture")
async def get_playoff_picture(req: UserRequest):
    """Every league split into: currently holding a playoff spot (ordered by seed, then cushion over the
    first team out) and currently out (ordered by playoff odds). Uses the Playoff Odds simulation."""
    base = await get_playoff_odds(req)
    inside, outside = [], []
    for r in base["results"]:
        row = {k: r[k] for k in ("league_id", "league", "team", "record", "rank", "total_teams", "playoff_spots", "byes",
                                 "playoff_pct", "bye_pct", "exp_wins", "status", "color", "games_left", "my_pf", "games_played")}
        ng = r.get("next_game") or {}
        row["next"] = {"opp": ng.get("opp_name"), "win_prob": ng.get("win_prob"), "swing": ng.get("swing")} if ng else None
        row["clinch"] = r.get("clinch")
        row["this_week"] = r.get("this_week")
        if r["rank"] <= r["playoff_spots"]:
            row["seed"] = r["rank"]
            row["has_bye"] = r["rank"] <= r["byes"]
            row["cushion"] = None if r["first_out_wins"] is None else round(r["my_wins"] - r["first_out_wins"], 1)
            inside.append(row)
        else:
            row["games_back"] = round(r["line_wins"] - r["my_wins"], 1)
            outside.append(row)
    inside.sort(key=lambda x: (x["seed"], -(x["cushion"] if x["cushion"] is not None else 99), -x["playoff_pct"]))
    outside.sort(key=lambda x: (-x["playoff_pct"], x["games_back"], x["league"]))
    n = len(inside) + len(outside)
    return {
        "week": base["week"], "sims": base["sims"], "season": base.get("season"), "username": req.username,
        "summary": {"leagues": n, "in": len(inside), "out": len(outside),
                    "byes": sum(1 for x in inside if x["has_bye"]),
                    "shaky": sum(1 for x in inside if x["playoff_pct"] < 60),
                    "live_out": sum(1 for x in outside if x["playoff_pct"] >= 10),
                    "dead": sum(1 for x in outside if x["playoff_pct"] < 10),
                    "exp_playoff_teams": round(sum(x["playoff_pct"] for x in inside + outside) / 100, 1),
                    "clinched": sum(1 for x in inside + outside if (x.get("clinch") or {}).get("code") == "clinched"),
                    "eliminated": sum(1 for x in inside + outside if (x.get("clinch") or {}).get("code") == "eliminated")},
        "inside": inside, "outside": outside,
        "note": "In a spot = current seed by wins, then points for. Cushion = wins ahead of the first team out. "
                "Odds come from the Playoff Odds simulation. Leagues past their regular season aren't listed. "
                "✅/❌ and magic/elimination numbers go by wins only and assume you lose any tie in wins (points for can't be predicted). "
                "This week = the latest projection (actual points for finished players, live-updated for games in progress); "
                "'if it holds' re-seeds the league as if every game this week ends that way.",
    }


# ── PLAYOFF CALENDAR (season end, playoff start, where I stand) ───────────────

ROUND_NAMES = {1: "Final", 2: "Semifinal", 3: "Quarterfinal", 4: "Round of 16"}

def _bracket_status(bracket, roster_id):
    """Where a roster stands in a Sleeper bracket: None if not in it, else dict(alive, round, place, eliminated_round)."""
    mine = [m for m in bracket if roster_id in (m.get("t1"), m.get("t2"))]
    if not mine:
        return None
    rounds = max((m.get("r") or 0) for m in bracket) or 1
    lost = [m for m in mine if m.get("l") == roster_id and not m.get("p")]
    placed = next((m for m in mine if m.get("p") and m.get("w") is not None), None)   # placement game decided
    last = max(mine, key=lambda m: m.get("r") or 0)
    out = {"round": last.get("r"), "rounds": rounds, "alive": not lost, "eliminated_round": lost[0].get("r") if lost else None, "place": None}
    # won my latest game but Sleeper hasn't put me into the next round's row yet → I'm in the next round
    if not lost and last.get("w") == roster_id and not last.get("p") and (last.get("r") or 0) < rounds:
        out["round"] = (last.get("r") or 0) + 1
    if placed:
        out["place"] = placed["p"] if placed["w"] == roster_id else placed["p"] + 1
        out["alive"] = False
    elif any(m.get("p") for m in mine) and not lost:
        out["alive"] = placed is None and any(m.get("p") == 1 for m in mine)   # in the final, undecided
    out["round_name"] = ROUND_NAMES.get(rounds - (out["round"] or 1) + 1, f"Round {out['round']}")
    return out


@router.post("/analysis/playoff-calendar")
async def get_playoff_calendar(req: UserRequest):
    """Per league: last regular-season week, playoff start, championship week (with dates), and whether / where the
    user's team stands — current seed or games back before the playoffs, bracket position once they start."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    fetched = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"]),
                                                    get_bracket(lg["league_id"], "winners"), get_bracket(lg["league_id"], "losers"))
                                     for lg in leagues])
    weeks_needed = set()
    for lg in leagues:
        st = lg.get("settings") or {}
        pws = int(st.get("playoff_week_start") or 15)
        weeks_needed |= {pws - 1, pws}
    weeks_needed = sorted(w for w in weeks_needed if 1 <= w <= 18)
    scheds = dict(zip(weeks_needed, await asyncio.gather(*[get_schedule(season, w) for w in weeks_needed])))
    def dates(w):
        ds = sorted(g.get("date") for g in (scheds.get(w) or []) if g.get("date"))
        return (ds[0], ds[-1]) if ds else (None, None)

    rows = []
    for lg, (rosters, league_users, wb, lb) in zip(leagues, fetched):
        my = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my:
            continue
        st = lg.get("settings") or {}
        pws = int(st.get("playoff_week_start") or 15)
        reg_end = pws - 1
        spots = int(st.get("playoff_teams") or 6)
        rtype = int(st.get("playoff_round_type") or 0)      # 0 one week/round, 1 two-week final, 2 two weeks/round
        rounds = max((m.get("r") or 0) for m in wb) if wb else max(1, math.ceil(math.log2(max(spots, 2))))
        weeks_long = rounds * 2 if rtype == 2 else rounds + (1 if rtype == 1 else 0)
        final_week = pws + weeks_long - 1
        byes = _byes_for(spots)
        def sk(r):
            x = r.get("settings") or {}
            return (-(x.get("wins", 0) + 0.5 * x.get("ties", 0)), -((x.get("fpts", 0) or 0) + (x.get("fpts_decimal", 0) or 0) / 100))
        standings = sorted(rosters, key=sk)
        seed = standings.index(my) + 1
        mst = my.get("settings") or {}
        wins = mst.get("wins", 0) + 0.5 * mst.get("ties", 0)
        wins_of = lambda i: (standings[i].get("settings") or {}).get("wins", 0) + 0.5 * (standings[i].get("settings") or {}).get("ties", 0)
        record = f"{mst.get('wins', 0)}-{mst.get('losses', 0)}" + (f"-{mst['ties']}" if mst.get("ties") else "")

        if lg.get("status") == "complete" or current_week > final_week:
            phase = "COMPLETE"
        elif current_week >= pws:
            phase = "PLAYOFFS"
        elif current_week == reg_end:
            phase = "FINAL WEEK"
        else:
            phase = "REGULAR SEASON"

        bw, bl = _bracket_status(wb, my["roster_id"]), _bracket_status(lb, my["roster_id"])
        if phase in ("PLAYOFFS", "COMPLETE") and (bw or bl):
            if bw:
                if bw["place"]:
                    standing = {"code": "CHAMPION" if bw["place"] == 1 else "FINISHED", "text": "🏆 Champion" if bw["place"] == 1 else f"Finished {bw['place']}{'nd' if bw['place'] == 2 else 'rd' if bw['place'] == 3 else 'th'}"}
                elif bw["alive"]:
                    standing = {"code": "ALIVE", "text": f"Alive — {bw['round_name']}"}
                else:
                    standing = {"code": "ELIMINATED", "text": f"Eliminated in round {bw['eliminated_round']}"}
            else:
                standing = {"code": "CONSOLATION", "text": "Consolation bracket"}
        elif phase in ("PLAYOFFS", "COMPLETE"):
            standing = {"code": "MISSED", "text": "Missed the playoffs"}
        elif seed <= spots:
            cushion = wins - wins_of(spots) if spots < len(standings) else None
            standing = {"code": "IN", "text": f"Seed {seed}{' · bye' if seed <= byes else ''}" + (f" · +{cushion:g} on first out" if cushion is not None else ""),
                        "seed": seed, "bye": seed <= byes, "cushion": cushion}
        else:
            gb = wins_of(spots - 1) - wins
            standing = {"code": "OUT", "text": f"#{seed} · {gb:g} game{'s' if gb != 1 else ''} back" if gb > 0 else f"#{seed} · tied, out on points", "games_back": gb}

        reg_first, reg_last = dates(reg_end)
        po_first, _ = dates(pws)
        rows.append({
            "league_id": lg["league_id"], "league": lg["name"], "team": _team_name(my, league_users, user.get("display_name", "")),
            "record": record, "phase": phase, "regular_season_end": reg_end, "regular_season_end_date": reg_last,
            "playoff_start": pws, "playoff_start_date": po_first, "championship_week": final_week,
            "playoff_teams": spots, "byes": byes, "two_week_final": rtype == 1, "two_week_rounds": rtype == 2,
            "weeks_to_playoffs": max(pws - current_week, 0), "standing": standing,
            "seed": seed, "order": len(rows), "roster_id": my["roster_id"],
        })
    rows.sort(key=lambda r: (r["phase"] == "COMPLETE", r["playoff_start"], r["league"].lower()))
    groups = []
    for r in rows:
        k = ("COMPLETE", 99) if r["phase"] == "COMPLETE" else (None, r["playoff_start"])
        if not groups or groups[-1]["key"] != k:
            groups.append({"key": k, "complete": r["phase"] == "COMPLETE", "playoff_start": r["playoff_start"],
                           "regular_season_end": r["regular_season_end"], "regular_season_end_date": r["regular_season_end_date"],
                           "playoff_start_date": r["playoff_start_date"], "weeks_to_playoffs": r["weeks_to_playoffs"], "leagues": []})
        groups[-1]["leagues"].append(r)
    for g in groups:
        g.pop("key")
    codes = [r["standing"]["code"] for r in rows]
    return {
        "current_week": current_week, "season": season,
        "summary": {"leagues": len(rows), "in": codes.count("IN"), "out": codes.count("OUT"),
                    "alive": codes.count("ALIVE"), "eliminated": codes.count("ELIMINATED") + codes.count("MISSED"),
                    "champion": codes.count("CHAMPION"), "byes": sum(1 for r in rows if r["standing"].get("bye")),
                    "next_start": next((g["playoff_start"] for g in groups if not g["complete"] and g["weeks_to_playoffs"] > 0), None)},
        "groups": groups,
        "note": "Seeds before the playoffs use wins then points for (your league's tiebreakers may differ). "
                "Championship week accounts for two-week finals or rounds when the league uses them.",
    }


# ── REFRESH LEAGUES ───────────────────────────────────────────────────────────

@router.post("/refresh-leagues")
async def refresh_leagues(req: UserRequest):
    """Drops the server's cached league list (and each league's rosters / members) for this user and fetches it
    again from Sleeper, so newly joined or left leagues show up in every feature right away."""
    user = await get_user(req.username)
    if not user or not user.get("user_id"):
        raise HTTPException(status_code=404, detail=f"Sleeper user '{req.username}' not found.")
    st = await get_nfl_state()
    season = st.get("season")
    key = f"{user['user_id']}/{season}"
    old = get_cached(leagues_cache, key) or []
    with cache_lock():
        leagues_cache.pop(key, None)
        for lg in old:
            rosters_cache.pop(lg.get("league_id"), None)
            league_users_cache.pop(lg.get("league_id"), None)
    leagues = await get_leagues(user["user_id"], season)
    return {
        "season": season, "refreshed_at": __import__("time").time(),
        "count": len(leagues),
        "leagues": [{"league_id": lg["league_id"], "name": lg.get("name"), "status": lg.get("status"),
                     "teams": lg.get("total_rosters")} for lg in leagues],
    }


# ── LEAGUE EXPORT (JSON to paste into a Claude chat) ──────────────────────────

@router.post("/analysis/league-export")
async def get_league_export(req: UserLeagueRequest):
    """One league as structured JSON for an AI chat: setup, standings, your full roster, every other roster condensed
    (starters + best bench), draft-pick ownership, recent transactions, and this app's analysis for the league."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    weeks_completed = max(0, min(week - 1, current_week - 1))
    q = (req.league_name or "").strip().lower()
    if not q:
        raise HTTPException(status_code=400, detail="Enter a league name to export.")
    league = next((l for l in leagues if l["name"].strip().lower() == q), None) \
        or next((l for l in leagues if q in l["name"].lower()), None)
    if not league:
        raise HTTPException(status_code=404, detail=f'No league matching "{req.league_name}".')
    lid = league["league_id"]
    st = league.get("settings") or {}
    ss = league.get("scoring_settings") or {}
    tx_weeks = [w for w in range(max(1, current_week - 3), current_week + 1)]

    (rosters, league_users, traded, proj_array, weekly, schedule, byes, *tx) = await asyncio.gather(
        get_rosters(lid), get_league_users(lid), get_traded_picks(lid), get_projections(season, week),
        _weekly_stats_by_player(season, weeks_completed), get_schedule(season, week), bye_teams_for(season, week),
        *[get_transactions(lid, w) for w in tx_weeks])
    my = next((r for r in rosters if r["owner_id"] == user_id), None)
    if not my:
        raise HTTPException(status_code=404, detail=f"You don't have a team in {league['name']}.")
    proj_map = build_proj_map(proj_array, ss)
    opp = {}
    for g in schedule or []:
        h, a = g.get("home"), g.get("away")
        if h and a:
            opp[h], opp[a] = f"vs {a}", f"@ {h}"
    tname = {r["roster_id"]: _team_name(r, league_users, f"Team {r['roster_id']}") for r in rosters}
    slots = [x for x in (league.get("roster_positions") or []) if x not in ("BN", "IR", "TAXI")]

    def player(pid, role):
        p = players_db.get(pid) or {}
        avg, sd, gp, _ = _season_line(weekly.get(pid), ss)
        t = p.get("team")
        return {k: v for k, v in {
            "name": player_name(p) or pid, "pos": p.get("position"), "nfl_team": t or "FA", "age": p.get("age"),
            "role": role, "injury": p.get("injury_status"),
            "this_week": ("BYE" if t and t in byes else opp.get(t)) if t else None,
            "proj": round(proj_map.get(pid, 0), 1), "avg": avg if gp else None, "sd": sd, "games": gp,
        }.items() if v not in (None, "", [])}

    def roster_players(r, condensed):
        starters = [str(x) for x in (r.get("starters") or []) if x and str(x) != "0"]
        ir = {str(x) for x in (r.get("reserve") or [])}
        taxi = {str(x) for x in (r.get("taxi") or [])}
        rows = []
        for pid in starters:
            rows.append(player(pid, "starter"))
        bench = [str(x) for x in (r.get("players") or []) if str(x) not in starters and str(x) not in ir and str(x) not in taxi]
        bench.sort(key=lambda pid: -proj_map.get(pid, 0))
        for pid in (bench[:4] if condensed else bench):
            rows.append(player(pid, "bench"))
        if not condensed:
            rows += [player(pid, "IR") for pid in ir] + [player(pid, "taxi") for pid in taxi]
        else:
            young = sorted([pid for pid in taxi | set(bench[4:]) if (players_db.get(pid) or {}).get("age") and players_db[pid]["age"] <= 24],
                           key=lambda pid: players_db[pid]["age"])[:3]
            rows += [player(pid, "taxi" if pid in taxi else "bench") for pid in young]
        return rows

    def rec(r):
        x = r.get("settings") or {}
        pf = (x.get("fpts", 0) or 0) + (x.get("fpts_decimal", 0) or 0) / 100
        pa = (x.get("fpts_against", 0) or 0) + (x.get("fpts_against_decimal", 0) or 0) / 100
        return x.get("wins", 0), x.get("losses", 0), x.get("ties", 0), round(pf, 1), round(pa, 1)
    order = sorted(rosters, key=lambda r: (-(rec(r)[0] + 0.5 * rec(r)[2]), -rec(r)[3]))
    standings = []
    for i, r in enumerate(order, start=1):
        w, l, t, pf, pa = rec(r)
        standings.append({"seed": i, "team": tname[r["roster_id"]], "me": r["roster_id"] == my["roster_id"],
                          "record": f"{w}-{l}" + (f"-{t}" if t else ""), "pf": pf, "pa": pa})

    rounds = int(st.get("draft_rounds") or 4)
    picks = {}
    for r in rosters:
        for pk in _owned_picks(r["roster_id"], rosters, traded, season, min(rounds, 5), seasons_ahead=2):
            picks.setdefault(tname[r["roster_id"]], []).append(
                f"{pk['season']} R{pk['round']}" + ("" if pk["original_roster"] == r["roster_id"] else f" (from {tname.get(pk['original_roster'])})"))

    transactions = []
    for w, txs in zip(tx_weeks, tx):
        for t_ in txs or []:
            if t_.get("status") != "complete":
                continue
            adds = {str(k): v for k, v in (t_.get("adds") or {}).items()}
            drops = {str(k): v for k, v in (t_.get("drops") or {}).items()}
            sides = {}
            for pid, rid in adds.items():
                sides.setdefault(tname.get(rid, rid), {}).setdefault("got", []).append(player_name(players_db.get(pid) or {}) or pid)
            for pid, rid in drops.items():
                sides.setdefault(tname.get(rid, rid), {}).setdefault("gave_or_dropped", []).append(player_name(players_db.get(pid) or {}) or pid)
            for dp in t_.get("draft_picks") or []:
                sides.setdefault(tname.get(dp.get("owner_id")), {}).setdefault("got", []).append(f"{dp.get('season')} R{dp.get('round')} pick")
            transactions.append({"week": w, "type": t_.get("type"), "teams": sides})

    ev = _evaluate_league(league, my, rosters, traded, players_db, proj_map, season, current_week)
    active = [players_db[pid] for pid in (str(x) for x in (my.get("players") or []))
              if pid in players_db and pid not in {str(x) for x in (my.get("reserve") or [])} and players_db[pid].get("team")]
    ca = _core_age(league, my, players_db, proj_map)
    odds = None
    try:
        po = await get_playoff_odds(UserRequest(username=req.username, week=week), only_league_id=lid)
        if po["results"]:
            o = po["results"][0]
            odds = {"playoff_pct": o["playoff_pct"], "bye_pct": o["bye_pct"], "expected_wins": o["exp_wins"], "status": o["status"]}
    except Exception:
        pass

    data = {
        "exported": {"season": season, "nfl_week": week, "league": league["name"], "my_team": tname[my["roster_id"]]},
        "league_setup": {
            "teams": len(rosters), "format": "dynasty" if st.get("type") == 2 else "keeper" if st.get("type") == 1 else "redraft",
            "starting_lineup": slots, "bench_slots": (league.get("roster_positions") or []).count("BN"),
            "ir_slots": max(int(st.get("reserve_slots") or 0), (league.get("roster_positions") or []).count("IR")),
            "taxi_slots": int(st.get("taxi_slots") or 0),
            "scoring": {k: v for k, v in ss.items() if v},
            "playoffs": {"teams": st.get("playoff_teams"), "start_week": st.get("playoff_week_start")},
            "trade_deadline_week": st.get("trade_deadline") if (st.get("trade_deadline") or 99) <= 18 else "none",
            "waivers": "FAAB" if st.get("waiver_type") == 2 else "rolling/priority",
            "faab_budget": st.get("waiver_budget") if st.get("waiver_type") == 2 else None,
            "rookie_draft_rounds": rounds,
        },
        "standings": standings,
        "my_team": {
            "roster": roster_players(my, condensed=False),
            "faab_remaining": (st.get("waiver_budget") or 0) - ((my.get("settings") or {}).get("waiver_budget_used") or 0) if st.get("waiver_type") == 2 else None,
            "analysis": {
                "roster_tier": ev.get("roster_tier"), "roster_strength_1to5": ev.get("roster_composite"),
                "overall_tier": ev.get("tier"), "strategy": ev.get("strategy"),
                "position_needs": [{"pos": n["position"], "have": n["have"], "need": n["need"], "critical": n["critical"]}
                                   for n in _roster_needs(slots, active, players_db)],
                "core_age": ca["core_age"] if ca else None, "contention_window": ca["window"] if ca else None,
                "playoff_odds": odds,
            },
        },
        "other_teams": [{"team": tname[r["roster_id"]], "roster_condensed": roster_players(r, condensed=True)}
                        for r in order if r["roster_id"] != my["roster_id"]],
        "draft_picks_owned": picks,
        "recent_transactions": transactions,
        "field_notes": {"proj": "this week's projection, league scoring", "avg": "season points per game played, league scoring",
                        "sd": "std dev of weekly points", "games": "games played", "this_week": "NFL opponent this week",
                        "roster_condensed": "starters, top 4 bench by projection, up to 3 young (≤24) prospects"},
    }
    return {"league": league["name"], "team": tname[my["roster_id"]], "week": week, "export": data}


# ── MY PLAYERS (every player you own: starting vs bench) ──────────────────────

@router.post("/analysis/my-players")
async def get_my_players(req: UserRequest):
    """Every player the user owns across all leagues, with how many lineups he's starting in this week
    vs sitting on the bench (plus IR and taxi), and the league-by-league detail."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    fetched = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_matchups(lg["league_id"], week)) for lg in leagues])
    agg, n_leagues = {}, 0
    for lg, (rosters, matchups) in zip(leagues, fetched):
        my = next((r for r in rosters if r["owner_id"] == user_id), None)
        if not my:
            continue
        n_leagues += 1
        slots = [x for x in (lg.get("roster_positions") or []) if x not in ("BN", "IR", "TAXI")]
        my_m = next((m for m in matchups if m["roster_id"] == my["roster_id"]), None)
        starters = [str(x) for x in ((my_m or my).get("starters") or [])]
        ir = {str(x) for x in (my.get("reserve") or [])}
        taxi = {str(x) for x in (my.get("taxi") or [])}
        for pid in (str(x) for x in (my.get("players") or [])):
            p = players_db.get(pid)
            if not p:
                continue
            if pid in starters:
                role = "start"; i = starters.index(pid); slot = slots[i] if i < len(slots) else None
            elif pid in ir:
                role, slot = "ir", None
            elif pid in taxi:
                role, slot = "taxi", None
            else:
                role, slot = "bench", None
            a = agg.setdefault(pid, {"id": pid, "name": player_name(p), "position": p.get("position"), "team": p.get("team") or "FA",
                                     "age": p.get("age"), "injury_status": p.get("injury_status"),
                                     "owned": 0, "start": 0, "bench": 0, "ir": 0, "taxi": 0, "leagues": []})
            a["owned"] += 1; a[role] += 1
            a["leagues"].append({"league": lg["name"], "role": role, "slot": slot})
    players = list(agg.values())
    for a in players:
        a["leagues"].sort(key=lambda x: (["start", "bench", "taxi", "ir"].index(x["role"]), x["league"].lower()))
        a["start_pct"] = round(100 * a["start"] / max(a["start"] + a["bench"], 1))
    players.sort(key=lambda a: (-a["owned"], -a["start"], a["name"]))
    return {
        "week": week,
        "summary": {"leagues": n_leagues, "players": len(players),
                    "rostered_spots": sum(a["owned"] for a in players),
                    "starting_spots": sum(a["start"] for a in players), "bench_spots": sum(a["bench"] for a in players),
                    "always_start": sum(1 for a in players if a["start"] and not a["bench"]),
                    "never_start": sum(1 for a in players if a["bench"] and not a["start"]),
                    "split": sum(1 for a in players if a["start"] and a["bench"])},
        "players": players,
    }


# ── RECENT TRADES (every completed trade in your leagues) ─────────────────────

@router.post("/analysis/recent-trades")
async def get_recent_trades(req: UserRequest):
    """Every completed trade across the user's leagues for the selected week and the week before it.
    Each trade lists what every team received (players, draft picks, FAAB). Trades the user was part of
    are flagged so the screen can highlight them. Leagues stay in Sleeper order; your trades pinned first, then newest first."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = max(1, req.week or current_week)
    weeks = [w for w in (week - 1, week) if w >= 1]
    fetched = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"]),
                                                    *[get_transactions(lg["league_id"], w) for w in weeks]) for lg in leagues])

    def pl(pid):
        p = players_db.get(str(pid)) or {}
        return {"id": str(pid), "name": player_name(p) or str(pid), "position": p.get("position") or "",
                "team": p.get("team") or "FA", "age": p.get("age")}

    def rnd(n):
        return {1: "1st", 2: "2nd", 3: "3rd"}.get(n, f"{n}th")

    results, quiet, n_trades, n_mine = [], [], 0, 0
    for order, (lg, (rosters, league_users, *txs)) in enumerate(zip(leagues, fetched)):
        my = next((r for r in rosters if r.get("owner_id") == user_id), None)
        if not my:
            continue
        my_rid = my["roster_id"]
        tname = {r["roster_id"]: _team_name(r, league_users, f"Team {r['roster_id']}") for r in rosters}
        seen, trades = set(), []
        for w, tx in zip(weeks, txs):
            for t in tx or []:
                if t.get("type") != "trade" or t.get("status") != "complete":
                    continue
                tid = t.get("transaction_id")
                if tid in seen:
                    continue
                seen.add(tid)
                rids = list(dict.fromkeys(t.get("roster_ids") or []))
                adds, picks, faab = t.get("adds") or {}, t.get("draft_picks") or [], t.get("waiver_budget") or []
                sides = []
                for rid in rids:
                    got_players = [pl(pid) for pid, to in adds.items() if to == rid]
                    got_players.sort(key=lambda x: x["name"])
                    got_picks = sorted([{"season": str(pk.get("season")), "round": pk.get("round"),
                                         "label": f"{pk.get('season')} {rnd(pk.get('round') or 0)}",
                                         "from": None if pk.get("roster_id") == rid else tname.get(pk.get("roster_id"), f"Team {pk.get('roster_id')}"),
                                         "original_is_mine": pk.get("roster_id") == my_rid}
                                        for pk in picks if pk.get("owner_id") == rid],
                                       key=lambda x: (x["season"], x["round"] or 0))
                    got_faab = sum(int(b.get("amount") or 0) for b in faab if b.get("receiver") == rid)
                    sides.append({"roster_id": rid, "team": tname.get(rid, f"Team {rid}"), "is_me": rid == my_rid,
                                  "players": got_players, "picks": got_picks, "faab": got_faab})
                mine = my_rid in rids
                sides.sort(key=lambda s: not s["is_me"])
                trades.append({"id": tid, "week": t.get("leg") or w, "created": t.get("status_updated") or t.get("created"),
                               "mine": mine, "teams": len(rids), "sides": sides})
        trades.sort(key=lambda x: (not x["mine"], -(x["created"] or 0)))   # your trades pinned first
        n_trades += len(trades)
        n_mine += sum(1 for x in trades if x["mine"])
        row = {"order": order, "league_id": lg["league_id"], "league": lg["name"],
               "my_team": tname.get(my_rid, user.get("display_name", ""))}
        if trades:
            results.append({**row, "trades": trades, "mine": sum(1 for x in trades if x["mine"])})
        else:
            quiet.append(row)
    return {
        "username": req.username, "season": season, "week": week, "weeks": weeks,
        "summary": {"trades": n_trades, "mine": n_mine, "leagues_with_trades": len(results),
                    "leagues_quiet": len(quiet), "leagues": len(results) + len(quiet)},
        "results": results, "quiet": quiet,
        "note": f"Completed trades from week{'s' if len(weeks) > 1 else ''} {'–'.join(str(w) for w in weeks)}. "
                "Pending or rejected offers aren't visible through Sleeper's public data.",
    }


# ── CLOSEST GAMES (your matchups, closest score → biggest blowout) ────────────

@router.post("/analysis/closest-games")
async def get_closest_games(req: UserRequest):
    """The user's matchup in every league for the week, ordered by the current scoring margin, closest first.
    Shows each side's score, win/loss (or leading/trailing while games are live) and how many starters each
    side still has playing or yet to play, so a close game that's still open is easy to spot."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    week_completed = week < current_week
    fetched, stats_array, schedule, clock, proj_array = await asyncio.gather(
        asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"]),
                                        get_matchups(lg["league_id"], week)) for lg in leagues]),
        get_stats(season, week), get_schedule(season, week),
        get_game_clock() if week >= current_week else _none(), get_projections(season, week))
    stats_map = build_stats_map(stats_array)
    _state, clock = _game_state_fn(week, week_completed, schedule, clock, stats_map, players_db)

    def state(pid, pts):
        return _state(pid, (players_db.get(pid) or {}).get("team"), pts)

    def side(m, proj_map):
        """Score so far plus a per-starter breakdown, same rules as Week Record: final → actual points ·
        live → actual so far + projection × share of game left · pre → projection."""
        pts_map = m.get("players_points") or {}
        live = pre = 0
        rows = []
        exp = 0.0
        for pid in (m.get("starters") or []):
            pid = str(pid)
            if not pid or pid == "0":
                continue
            p = players_db.get(pid) or {}
            actual = float(pts_map.get(pid) or 0)
            proj = float(proj_map.get(pid, 0) or 0)
            s = state(pid, actual)
            if s == "final":
                used = actual
            elif s == "live":
                live += 1
                c = clock.get(p.get("team")) if clock else None
                frac = c.get("played") if c and c.get("state") == "in" else None
                if frac is None:
                    snaps = (stats_map.get(pid) or {}).get("tm_off_snp") or 0
                    frac = min(max(snaps / 64.0, 0.05), 0.97) if snaps else None
                left = min(max(proj - actual, 0.0), proj * 0.5) if frac is None else max(proj * (1 - frac), 0.0)
                used = actual + left
            else:
                pre += 1
                used = proj
            exp += used
            rows.append({"name": player_name(p) or pid, "position": p.get("position"), "team": p.get("team"),
                         "state": s, "proj": round(proj, 1), "actual": round(actual, 2), "used": round(used, 1)})
        return round(float(m.get("custom_points") or m.get("points") or 0), 2), live, pre, rows, round(exp, 2)

    games = []
    for order, (lg, (rosters, league_users, matchups)) in enumerate(zip(leagues, fetched)):
        my = next((r for r in rosters if r.get("owner_id") == user_id), None)
        if not my:
            continue
        mm = next((m for m in matchups or [] if m["roster_id"] == my["roster_id"]), None)
        if not mm or mm.get("matchup_id") is None:
            continue
        om = next((m for m in matchups if m.get("matchup_id") == mm["matchup_id"] and m["roster_id"] != my["roster_id"]), None)
        if not om:
            continue
        opp_r = next((r for r in rosters if r["roster_id"] == om["roster_id"]), None)
        proj_map = build_proj_map(proj_array, lg.get("scoring_settings") or {})
        my_pts, my_live, my_pre, my_rows, my_exp = side(mm, proj_map)
        op_pts, op_live, op_pre, op_rows, op_exp = side(om, proj_map)
        done = week_completed or not (my_live or my_pre or op_live or op_pre)
        diff = round(my_pts - op_pts, 2)
        if done:
            result = "W" if diff > 0 else "L" if diff < 0 else "T"
        else:
            result = "Leading" if diff > 0 else "Trailing" if diff < 0 else "Tied"
        # how close the game ENDS: actual final score, or the projected final (live/not started)
        f_my, f_op = (my_pts, op_pts) if done else (my_exp, op_exp)
        fdiff = round(f_my - f_op, 2)
        status = "final" if done else "live" if (my_pts or op_pts or my_live or op_live) else "proj"
        games.append({"fin_my": round(f_my, 2), "fin_opp": round(f_op, 2), "fdiff": fdiff, "fmargin": abs(fdiff), "status": status,
                      "order": order, "league_id": lg["league_id"], "league": lg["name"],
                      "my_team": _team_name(my, league_users, user.get("display_name", "")),
                      "opponent": _team_name(opp_r, league_users, "Opponent"),
                      "my_points": my_pts, "opp_points": op_pts, "diff": diff, "margin": abs(diff),
                      "final": done, "result": result, "started": bool(my_pts or op_pts),
                      "my_left": {"live": my_live, "pre": my_pre}, "opp_left": {"live": op_live, "pre": op_pre},
                      "my_players": my_rows, "opp_players": op_rows, "my_exp": my_exp, "opp_exp": op_exp})
    games.sort(key=lambda g: (g["fmargin"], g["order"]))
    fin = [g for g in games if g["final"]]
    return {
        "username": req.username, "week": week,
        "summary": {"games": len(games), "wins": sum(g["result"] == "W" for g in games),
                    "losses": sum(g["result"] == "L" for g in games), "ties": sum(g["result"] == "T" for g in games),
                    "proj_wins": sum(g["fdiff"] > 0 for g in games), "proj_losses": sum(g["fdiff"] < 0 for g in games),
                    "in_progress": sum(g["status"] == "live" for g in games),
                    "not_started": sum(g["status"] == "proj" for g in games),
                    "within_5": sum(g["fmargin"] < 5 for g in games),
                    "within_10": sum(g["fmargin"] < 10 for g in games),
                    "blowouts": sum(g["fmargin"] >= 40 for g in games),
                    "close_losses": sum(g["result"] == "L" and g["margin"] < 5 for g in fin)},
        "games": games,
        "note": "Ordered by final margin: the actual final score for finished games, the projected final for live and "
                "not-started games (actual points for finished players, live-updated for players in a game, projection for the rest).",
    }


# ══ ROOKIE DRAFT TOOLS (v11.6): Roster Crunch · Draft-For · On the Clock · Rookie Exposure · Draft Recap ══

def _next_draft_year(lg, season):
    """The next rookie draft for a league: this league-year's if it hasn't happened yet, else next year's."""
    lg_season = int(lg.get("season") or season)
    return str(lg_season if lg.get("status") in ("pre_draft", "drafting") else lg_season + 1)


def _picks_held(me, rosters, traded_picks, year, rounds):
    """Picks a roster holds in one draft year: [{'round', 'original_roster'}]."""
    owner_of = {(tp.get("round"), tp.get("roster_id")): tp.get("owner_id")
                for tp in traded_picks or [] if str(tp.get("season")) == str(year)}
    out = []
    for rnd in range(1, rounds + 1):
        for r in rosters:
            if owner_of.get((rnd, r["roster_id"]), r["roster_id"]) == me:
                out.append({"round": rnd, "original_roster": r["roster_id"]})
    return out


def _is_pos(p, pos):
    return pos in (p.get("fantasy_positions") or [p.get("position")])


# ── 4. ROSTER CRUNCH ──────────────────────────────────────────────────────────

@router.post("/analysis/roster-crunch")
async def get_roster_crunch(req: UserRequest):
    """Per league: picks in the next rookie draft vs open roster + taxi spots, how many cuts/trades that forces,
    and the lowest-value bench players as cut candidates."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    proj_array = await get_projections(season, current_week)
    fetched = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"]),
                                                    get_traded_picks(lg["league_id"])) for lg in leagues])
    results, room = [], []
    for order, (lg, (rosters, league_users, traded)) in enumerate(zip(leagues, fetched)):
        my = next((r for r in rosters if r.get("owner_id") == user_id), None)
        if not my:
            continue
        st = lg.get("settings") or {}
        rp = lg.get("roster_positions") or []
        active_cap = sum(1 for x in rp if x not in ("IR", "TAXI"))
        taxi_cap = int(st.get("taxi_slots") or 0)
        taxi_years = int(st.get("taxi_years") or 0)
        players = [str(x) for x in (my.get("players") or [])]
        taxi = [str(x) for x in (my.get("taxi") or [])]
        reserve = [str(x) for x in (my.get("reserve") or [])]
        active = [pid for pid in players if pid not in set(taxi) | set(reserve)]
        open_active = active_cap - len(active)
        open_taxi = max(taxi_cap - len(taxi), 0)
        year = _next_draft_year(lg, season)
        rounds = int(st.get("draft_rounds") or 4)
        held = _picks_held(my["roster_id"], rosters, traded, year, rounds)
        n_picks = len(held)
        # taxi players who'll be too experienced next year have to move up to the active roster
        must_promote = []
        if taxi_years:
            for pid in taxi:
                p = players_db.get(pid) or {}
                if int(p.get("years_exp") or 0) + 1 >= taxi_years:
                    must_promote.append(player_name(p) or pid)
        open_total = open_active + open_taxi
        short = n_picks - open_total
        # cut candidates: lowest dynasty value among non-core active players
        proj_map = build_proj_map(proj_array, lg.get("scoring_settings") or {})
        superflex = "SUPER_FLEX" in rp
        ca = _core_age(lg, my, players_db, proj_map)
        core_ids = {x["id"] for x in (ca or {}).get("core", [])}
        cands = []
        for pid in active:
            if pid in core_ids:
                continue
            p = players_db.get(pid) or {}
            pos = p.get("position") or ""
            val = _dyn_value(proj_map.get(pid, 0), pos, p.get("age"), superflex)
            cands.append({"id": pid, "name": player_name(p) or pid, "position": pos, "team": p.get("team") or "FA",
                          "age": p.get("age"), "value": val})
        cands.sort(key=lambda x: (x["value"], -(x["age"] or 0)))
        row = {"order": order, "league": lg["name"], "team": _team_name(my, league_users, user.get("display_name", "")),
               "draft_year": year, "picks": n_picks, "firsts": sum(1 for x in held if x["round"] == 1),
               "open_active": open_active, "open_taxi": open_taxi, "taxi_slots": taxi_cap,
               "active_used": len(active), "active_cap": active_cap, "must_promote": must_promote,
               "short": max(short, 0), "spare": max(-short, 0),
               "status": "cuts" if short > 0 else "tight" if short == 0 and n_picks else "room",
               "cut_candidates": cands[:max(short, 0) + 2] if short >= 0 else []}
        (results if row["status"] != "room" else room).append(row)
    return {"summary": {"leagues": len(results) + len(room), "need_cuts": sum(1 for r in results if r["status"] == "cuts"),
                        "cuts_total": sum(r["short"] for r in results), "tight": sum(1 for r in results if r["status"] == "tight"),
                        "room": len(room)},
            "results": results, "room": room,
            "note": "Assumes rookies can go on taxi. Open spots use today's roster settings — check if your league changes "
                    "roster size in the offseason. Cut candidates = lowest dynasty value outside your best lineup."}


# ── 5. DRAFT-FOR GUIDE ────────────────────────────────────────────────────────

@router.post("/analysis/draft-for")
async def get_draft_for(req: UserRequest):
    """Which positions to target in each league's next rookie draft, with the reasons: lineup demand,
    how young your depth is, and core starters at or near their age cliff."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    proj_array = await get_projections(season, current_week)
    fetched = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"])) for lg in leagues])
    results, counts = [], {}
    for order, (lg, (rosters, league_users)) in enumerate(zip(leagues, fetched)):
        my = next((r for r in rosters if r.get("owner_id") == user_id), None)
        if not my:
            continue
        proj_map = build_proj_map(proj_array, lg.get("scoring_settings") or {})
        slots = [x for x in (lg.get("roster_positions") or []) if x not in ("BN", "IR", "TAXI")]
        superflex = "SUPER_FLEX" in slots
        te_prem = float((lg.get("scoring_settings") or {}).get("bonus_rec_te") or 0) > 0
        ca = _core_age(lg, my, players_db, proj_map) or {}
        core = ca.get("core", [])
        roster = [players_db[pid] for pid in (str(x) for x in (my.get("players") or [])) if pid in players_db]
        rows = []
        for pos in [x for x in ("QB", "RB", "WR", "TE") if x in league_positions(lg)]:
            demand = sum(1 for x in slots if x == pos) + sum(0.5 for x in slots if x != pos and pos in SLOT_ELIGIBILITY.get(x, []) and len(SLOT_ELIGIBILITY.get(x, [])) > 1)
            have = [p for p in roster if p.get("position") == pos]
            young = [p for p in have if (p.get("age") or 99) <= 24]
            core_pos = [x for x in core if x["position"] == pos]
            cliff = CLIFF.get(pos, 30)
            aging = [x for x in core_pos if x["age"] >= cliff - 1]
            score = demand * 1.5 - len(young) + 1.0 * len(aging) - 0.25 * max(len(have) - demand - 1, 0)
            if pos == "QB" and superflex: score += 1.0
            if pos == "TE" and te_prem: score += 0.5
            why = []
            n_past = sum(1 for x in aging if x["age"] >= cliff)
            n_near = len(aging) - n_past
            if n_past:
                why.append(f"{n_past} starter{'s' if n_past > 1 else ''} past cliff")
            if n_near:
                why.append(f"{n_near} near cliff")
            why.append(f"{len(young)} age 24 or under")
            if core_pos:
                why.append(f"starters avg {round(sum(x['age'] for x in core_pos) / len(core_pos), 1)}")
            if pos == "QB" and superflex: why.append("superflex")
            if pos == "TE" and te_prem: why.append("TE premium")
            core_ids = {x["id"] for x in core_pos}
            ids = {id(p): pid for pid, p in ((str(x), players_db.get(str(x))) for x in (my.get("players") or [])) if p}
            taxi_ids = {str(x) for x in (my.get("taxi") or [])}
            ir_ids = {str(x) for x in (my.get("reserve") or [])}
            plist = []
            for p in have:
                pid = ids.get(id(p), "")
                age = p.get("age")
                tag = ("past" if age and age >= cliff else "near" if age and age >= cliff - 1
                       else "young" if age and age <= 24 else "")
                plist.append({"id": pid, "name": player_name(p) or pid, "age": age, "team": p.get("team") or "FA",
                              "starter": pid in core_ids, "taxi": pid in taxi_ids, "ir": pid in ir_ids, "tag": tag,
                              "proj": round(proj_map.get(pid, 0), 1)})
            plist.sort(key=lambda x: (not x["starter"], -x["proj"], x["age"] or 99))
            rows.append({"position": pos, "score": round(score, 2), "starters": round(demand, 1), "rostered": len(have),
                         "young": len(young), "aging": len(aging), "why": " · ".join(why), "players": plist})
        rows.sort(key=lambda x: -x["score"])
        for i, r in enumerate(rows):
            r["grade"] = "Target" if i < 2 and r["score"] >= 1.5 else "Depth" if r["score"] >= 0.5 else "Set"
        targets = [r["position"] for r in rows if r["grade"] == "Target"] or ["BPA"]
        for t in targets:
            counts[t] = counts.get(t, 0) + 1
        results.append({"order": order, "league": lg["name"], "team": _team_name(my, league_users, user.get("display_name", "")),
                        "targets": targets, "window": ca.get("window"), "core_age": ca.get("core_age"),
                        "superflex": superflex, "te_premium": te_prem, "positions": rows})
    return {"summary": {"leagues": len(results), "by_target": counts},
            "results": results,
            "note": "BPA = no clear hole, take the best player available. Cliffs: RB 27, WR 30, TE 31, QB 35."}


# ── 7. ON THE CLOCK ───────────────────────────────────────────────────────────

@router.post("/analysis/on-the-clock")
async def get_on_the_clock(req: UserRequest):
    """Every draft in progress across your leagues: who's up, how many picks until you, your picks so far and
    the last few picks. Drafts where you're on the clock come first, then the ones where you're up soonest."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    lists = await asyncio.gather(*[get_drafts(lg["league_id"]) for lg in leagues])
    live = [(lg, d) for lg, ds in zip(leagues, lists) for d in (ds or []) if d.get("status") in ("drafting", "paused")]
    if not live:
        return {"summary": {"live": 0, "on_clock": 0}, "results": [], "note": "No drafts in progress right now."}
    fetched = await asyncio.gather(*[asyncio.gather(get_draft(d["draft_id"]), get_draft_picks(d["draft_id"]),
                                                    get_draft_traded_picks(d["draft_id"]), get_rosters(lg["league_id"]),
                                                    get_league_users(lg["league_id"])) for lg, d in live])
    now_ms = datetime.now(timezone.utc).timestamp() * 1000
    results = []
    for (lg, d), (det, picks, dtraded, rosters, league_users) in zip(live, fetched):
        det = {**d, **(det or {})}
        my = next((r for r in rosters if r.get("owner_id") == user_id), None)
        if not my:
            continue
        me = my["roster_id"]
        ds = det.get("settings") or {}
        teams = int(ds.get("teams") or len(rosters))
        rounds = int(ds.get("rounds") or 4)
        typ, rev = det.get("type") or "snake", int(ds.get("reversal_round") or 0)
        s2r = {int(k): v for k, v in (det.get("slot_to_roster_id") or {}).items() if v is not None}
        if not s2r:
            by_user = {r.get("owner_id"): r["roster_id"] for r in rosters}
            s2r = {int(sl): by_user.get(uid) for uid, sl in (det.get("draft_order") or {}).items() if by_user.get(uid)}
        traded = {(tp.get("round"), tp.get("roster_id")): tp.get("owner_id") for tp in dtraded or []}
        tname = {r["roster_id"]: _team_name(r, league_users, f"Team {r['roster_id']}") for r in rosters}

        def owner(n):
            rnd, pos = (n - 1) // teams + 1, (n - 1) % teams + 1
            flip = typ == "snake" and rnd % 2 == 0
            if rev and rnd >= rev:
                flip = not flip
            slot = teams + 1 - pos if flip else pos
            orig = s2r.get(slot)
            return rnd, pos, traded.get((rnd, orig), orig)

        made = sorted(picks or [], key=lambda p: p.get("pick_no") or 0)
        cur = len(made) + 1
        total = teams * rounds
        my_next = [n for n in range(cur, total + 1) if owner(n)[2] == me][:3]
        rnd, pos, up = owner(cur) if cur <= total else (None, None, None)
        on_clock = cur <= total and up == me
        timer = int(ds.get("pick_timer") or 0)
        last = det.get("last_picked")
        secs_left = max(int(timer - (now_ms - last) / 1000), 0) if timer and last and d.get("status") == "drafting" else None

        def row(p):
            pid = str(p.get("player_id") or "")
            pl = players_db.get(pid) or {}
            md = p.get("metadata") or {}
            nm = player_name(pl) or f"{md.get('first_name', '')} {md.get('last_name', '')}".strip() or pid
            return {"pick": f"{p.get('round')}.{((p.get('pick_no') or 1) - 1) % teams + 1:02d}", "name": nm,
                    "position": pl.get("position") or md.get("position") or "", "team": pl.get("team") or md.get("team") or "",
                    "by": tname.get(p.get("roster_id"), "") if p.get("roster_id") else ""}
        mine = [row(p) for p in made if p.get("roster_id") == me]
        results.append({
            "league": lg["name"], "team": tname.get(me), "status": d.get("status"),
            "current": f"{rnd}.{pos:02d}" if rnd else "Done", "up": tname.get(up, "—") if up else "—",
            "on_clock": on_clock, "picks_until": (my_next[0] - cur) if my_next else None,
            "next_picks": [f"{(n - 1) // teams + 1}.{(n - 1) % teams + 1:02d}" for n in my_next],
            "picks_left_total": sum(1 for n in range(cur, total + 1) if owner(n)[2] == me),
            "secs_left": secs_left, "timer": timer, "my_picks": mine, "recent": [row(p) for p in made[-3:]][::-1],
            "made": len(made), "total": total})
    results.sort(key=lambda r: (not r["on_clock"], r["picks_until"] if r["picks_until"] is not None else 9999))
    return {"summary": {"live": len(results), "on_clock": sum(1 for r in results if r["on_clock"]),
                        "up_within_3": sum(1 for r in results if r["picks_until"] is not None and r["picks_until"] <= 3)},
            "results": results,
            "note": "Refresh to update. Ordered by urgency: on the clock first, then fewest picks until you're up."}


# ── 8/9. ROOKIE DRAFT HISTORY (shared): your leagues' completed rookie drafts ──

async def _rookie_drafts(leagues):
    """Completed rookie drafts in the given leagues (the league-year's own draft, mostly first-year players).
    Returns [(league, draft, picks)]. Bad or odd draft data is skipped, never fatal."""
    lists = await asyncio.gather(*[get_drafts(lg["league_id"]) for lg in leagues], return_exceptions=True)
    cands = []
    for lg, ds in zip(leagues, lists):
        if not isinstance(ds, list):
            continue
        for d in ds:
            if isinstance(d, dict) and d.get("status") == "complete" and d.get("draft_id"):
                cands.append((lg, d))
    picks = await asyncio.gather(*[get_draft_picks(d["draft_id"]) for _, d in cands], return_exceptions=True)
    out = []
    for (lg, d), pk in zip(cands, picks):
        if not isinstance(pk, list):
            continue
        pk = [p for p in pk if isinstance(p, dict)]
        if not pk:
            continue
        rookies = sum(1 for p in pk if str((p.get("metadata") or {}).get("years_exp", "")).strip() in ("0", "0.0"))
        if rookies / len(pk) >= 0.6:
            out.append((lg, d, pk))
    return out


def _norm_pick(p, teams):
    """Pick as a decimal round (1.00 = first pick) so leagues of different sizes compare."""
    try:
        n = int(p.get("pick_no") or 1) - 1
    except Exception:
        n = 0
    return n / max(teams, 1)


def _label12(x):
    rnd = int(x) + 1
    return f"{rnd}.{min(int(round((x - int(x)) * 12)) + 1, 12):02d}"


@router.post("/analysis/rookie-exposure")
async def get_rookie_exposure(req: UserRequest):
    """How many shares of each first-year player you own across your leagues, and where (start/bench/taxi)."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    fetched = await asyncio.gather(*[get_rosters(lg["league_id"]) for lg in leagues])
    agg, n_leagues = {}, 0
    for lg, rosters in zip(leagues, fetched):
        my = next((r for r in rosters if r.get("owner_id") == user_id), None)
        if not my:
            continue
        n_leagues += 1
        starters = {str(x) for x in (my.get("starters") or [])}
        taxi = {str(x) for x in (my.get("taxi") or [])}
        reserve = {str(x) for x in (my.get("reserve") or [])}
        for pid in (str(x) for x in (my.get("players") or [])):
            p = players_db.get(pid) or {}
            if int(p.get("years_exp") or 0) != 0 or p.get("years_exp") is None:
                continue
            role = "taxi" if pid in taxi else "ir" if pid in reserve else "start" if pid in starters else "bench"
            a = agg.setdefault(pid, {"id": pid, "name": player_name(p) or pid, "position": p.get("position") or "",
                                     "team": p.get("team") or "FA", "age": p.get("age"), "shares": 0,
                                     "start": 0, "bench": 0, "taxi": 0, "ir": 0, "leagues": []})
            a["shares"] += 1; a[role] += 1
            a["leagues"].append({"league": lg["name"], "role": role})
    rows = sorted(agg.values(), key=lambda x: (-x["shares"], x["name"]))
    for r in rows:
        r["pct"] = round(100 * r["shares"] / max(n_leagues, 1))
    by_pos = {}
    for r in rows:
        by_pos[r["position"]] = by_pos.get(r["position"], 0) + r["shares"]
    return {"summary": {"leagues": n_leagues, "rookies": len(rows), "shares": sum(r["shares"] for r in rows), "by_position": by_pos},
            "results": rows,
            "note": f"First-year players (the {season} class) on your rosters. % = share of your {n_leagues} leagues."}


@router.post("/analysis/draft-recap")
async def get_draft_recap(req: UserRequest):
    """Wrapper: any unexpected failure comes back as a readable message on screen instead of a bare 500."""
    try:
        return await _draft_recap(req)
    except HTTPException:
        raise
    except Exception as ex:
        import traceback; traceback.print_exc()
        return {"summary": {"drafts": 0, "picks": 0, "values": 0, "reaches": 0, "net": 0}, "results": [],
                "errors": [f"{type(ex).__name__}: {ex}"], "note": "Draft Recap hit an error — the message above helps fix it."}


async def _draft_recap(req: UserRequest):
    """Your picks in each completed rookie draft, compared with where the same player went across all your
    leagues' rookie drafts (your-league ADP, scaled to 12 teams). Positive = value, negative = reach."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    drafts = await _rookie_drafts(leagues)
    rosters_all = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"])) for lg, _, _ in drafts])
    # where each player went everywhere (decimal rounds)
    spots = {}
    for (lg, d, pk) in drafts:
        try:
            teams = int(float((d.get("settings") or {}).get("teams") or 12))
        except Exception:
            teams = 12
        for p in pk:
            if p.get("player_id"):
                spots.setdefault(str(p["player_id"]), []).append(_norm_pick(p, teams))
    results, all_deltas = [], []
    errors = []
    for (lg, d, pk), (rosters, league_users) in zip(drafts, rosters_all):
      try:
          my = next((r for r in rosters if r.get("owner_id") == user_id), None)
          if not my:
              continue
          teams = int(float((d.get("settings") or {}).get("teams") or 12))
          mine = []
          for p in sorted(pk, key=lambda x: x.get("pick_no") or 0):
              if p.get("roster_id") != my["roster_id"] and p.get("picked_by") != user_id:
                  continue
              pid = str(p.get("player_id") or "")
              pl = players_db.get(pid) or {}
              md = p.get("metadata") or {}
              here = _norm_pick(p, teams)
              sp = spots.get(pid, [])
              others = len(sp) - 1
              avg = sum(sp) / len(sp) if sp else here
              delta = round((here - avg) * 12, 1) if others >= 1 else None   # + = taken later than usual (value)
              if delta is not None:
                  all_deltas.append(delta)
              mine.append({"pick": f"{p.get('round')}.{((p.get('pick_no') or 1) - 1) % teams + 1:02d}",
                           "name": player_name(pl) or f"{md.get('first_name', '')} {md.get('last_name', '')}".strip() or pid,
                           "position": pl.get("position") or md.get("position") or "", "team": pl.get("team") or md.get("team") or "",
                           "adp": _label12(avg) if others >= 1 else None, "samples": len(sp), "delta": delta,
                           "verdict": None if delta is None else "Value" if delta >= 3 else "Reach" if delta <= -3 else "On par"})
          if not mine:
              continue
          ds = [m["delta"] for m in mine if m["delta"] is not None]
          results.append({"league": lg["name"], "team": _team_name(my, league_users, user.get("display_name", "")), "season": d.get("season"),
                          "teams": teams, "picks": mine, "net": round(sum(ds), 1) if ds else None,
                          "values": sum(1 for m in mine if m["verdict"] == "Value"),
                          "reaches": sum(1 for m in mine if m["verdict"] == "Reach")})
      except Exception as ex:   # one odd draft shouldn't sink the whole screen
        import traceback; traceback.print_exc()
        errors.append(f"{lg.get('name')}: {type(ex).__name__}: {ex}")
    return {"summary": {"drafts": len(results), "picks": sum(len(r["picks"]) for r in results),
                        "values": sum(r["values"] for r in results), "reaches": sum(r["reaches"] for r in results),
                        "net": round(sum(all_deltas), 1) if all_deltas else 0},
            "results": results, "errors": errors,
            "note": "Your-league ADP = average spot each player went across your leagues' completed rookie drafts, scaled "
                    "to 12 teams. +/− = picks later/earlier than that average; ±3 picks or more counts as Value/Reach."}


# ── DRAFT PREP (replaces Roster Crunch) ──────────────────────────────────────

@router.post("/analysis/draft-prep")
async def get_draft_prep(req: UserRequest):
    """Per league, for the next rookie draft: when it is, the picks you hold (with exact slots once the order is
    set), and where your roster is already deep or thin by position — so you know what not to draft."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    fetched = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"]),
                                                    get_traded_picks(lg["league_id"]), get_drafts(lg["league_id"])) for lg in leagues])
    now_ms = datetime.now(timezone.utc).timestamp() * 1000
    proj_array = await get_projections(season, current_week)
    # full draft objects for upcoming drafts (slot order, start time)
    upcoming = {}
    for lg, (_, _, _, drafts) in zip(leagues, fetched):
        for d in drafts or []:
            if isinstance(d, dict) and d.get("draft_id") and d.get("status") in ("pre_draft", "drafting", "paused"):
                upcoming[(lg["league_id"], str(d.get("season")))] = d
    details = await asyncio.gather(*[_safe_draft(d) for d in upcoming.values()])
    for k, det in zip(list(upcoming), details):
        if det:
            upcoming[k] = {**upcoming[k], **det}
    # picks already made in drafts that have started (for the "drafted" row)
    started = [k for k, d in upcoming.items() if d.get("status") in ("drafting", "paused")]
    made = await asyncio.gather(*[get_draft_picks(upcoming[k]["draft_id"]) for k in started], return_exceptions=True)
    made_by = {k: (m if isinstance(m, list) else []) for k, m in zip(started, made)}

    results, counts = [], {"picks": 0, "firsts": 0, "no_picks": 0, "scheduled": 0, "within_30": 0, "order_set": 0}
    for order, (lg, (rosters, league_users, traded, _d)) in enumerate(zip(leagues, fetched)):
        my = next((r for r in rosters if r.get("owner_id") == user_id), None)
        if not my:
            continue
        me = my["roster_id"]
        st = lg.get("settings") or {}
        rounds = int(st.get("draft_rounds") or 4)
        year = _next_draft_year(lg, season)
        tname = {r["roster_id"]: _team_name(r, league_users, f"Team {r['roster_id']}") for r in rosters}
        d = upcoming.get((lg["league_id"], year)) or {}
        ds = d.get("settings") or {}
        # draft timing
        start = d.get("start_time")
        days = round((start - now_ms) / 86400000, 1) if start else None
        if start:
            counts["scheduled"] += 1
            if days is not None and days <= 30:
                counts["within_30"] += 1
        # slot order (if set)
        sm = {}
        for sl, rid in (d.get("slot_to_roster_id") or {}).items():
            if rid is not None:
                sm[int(rid)] = int(sl)
        if not sm:
            by_user = {r.get("owner_id"): r["roster_id"] for r in rosters}
            for uid, sl in (d.get("draft_order") or {}).items():
                if uid in by_user:
                    sm[by_user[uid]] = int(sl)
        teams = int(ds.get("teams") or len(rosters))
        typ, rev = d.get("type") or "linear", int(ds.get("reversal_round") or 0)
        if sm:
            counts["order_set"] += 1
        # until the order is set, project it from standings (worst record picks first, ties by fewer points)
        def _fp(r):
            x = r.get("settings") or {}
            return (x.get("wins", 0) + 0.5 * x.get("ties", 0), (x.get("fpts", 0) or 0) + (x.get("fpts_decimal", 0) or 0) / 100)
        proj_slot = {r["roster_id"]: i + 1 for i, r in enumerate(sorted(rosters, key=_fp))}
        has_record = any((r.get("settings") or {}).get("wins", 0) + (r.get("settings") or {}).get("losses", 0) for r in rosters)
        picks = []
        for pk in _picks_held(me, rosters, traded, year, rounds):
            orig, rnd = pk["original_roster"], pk["round"]
            label, overall = None, None
            projected = False
            if not sm and has_record and orig in proj_slot:
                sl = proj_slot[orig]
                label, overall, projected = f"~{rnd}.{sl:02d}", (rnd - 1) * len(rosters) + sl, True
            if orig in sm:
                flip = typ == "snake" and rnd % 2 == 0
                if rev and rnd >= rev:
                    flip = not flip
                pos = teams + 1 - sm[orig] if flip else sm[orig]
                label, overall = f"{rnd}.{pos:02d}", (rnd - 1) * teams + pos
            picks.append({"round": rnd, "label": label or f"Rd {rnd}", "overall": overall, "set": label is not None and not projected,
                          "projected": projected,
                          "from": None if orig == me else tname.get(orig, f"Team {orig}")})
        picks.sort(key=lambda x: (x["round"], x["overall"] or 999))
        # the two drafts after that (no order yet): rounds only
        later = []
        for yr in (str(int(year) + 1), str(int(year) + 2)):
            pl = [{"round": pk["round"], "label": f"Rd {pk['round']}",
                   "from": None if pk["original_roster"] == me else tname.get(pk["original_roster"], f"Team {pk['original_roster']}")}
                  for pk in _picks_held(me, rosters, traded, yr, rounds)]
            later.append({"year": yr, "picks": pl})
        counts["picks"] += len(picks)
        counts["firsts"] += sum(1 for x in picks if x["round"] == 1)
        if not picks:
            counts["no_picks"] += 1
        # position depth vs what you start
        slots = [x for x in (lg.get("roster_positions") or []) if x not in ("BN", "IR", "TAXI")]
        superflex = "SUPER_FLEX" in slots
        roster = [players_db[str(x)] for x in (my.get("players") or []) if str(x) in players_db]
        ids = [str(x) for x in (my.get("players") or []) if str(x) in players_db]
        starters = {str(x) for x in (my.get("starters") or [])}
        taxi_ids = {str(x) for x in (my.get("taxi") or [])}
        ir_ids = {str(x) for x in (my.get("reserve") or [])}

        def short(p):
            f, l = (p.get("first_name") or "").strip(), (p.get("last_name") or "").strip()
            return f"{f[:1]}. {l}" if f and l else (f or l)
        depth = []
        for pos in [x for x in ("QB", "RB", "WR", "TE") if x in league_positions(lg)]:
            demand = sum(1 for x in slots if x == pos) + sum(0.5 for x in slots if x != pos and pos in SLOT_ELIGIBILITY.get(x, []) and len(SLOT_ELIGIBILITY.get(x, [])) > 1)
            have = sum(1 for p in roster if p.get("position") == pos)
            want = demand + (2 if pos == "QB" and superflex else 1)       # starters + normal depth
            diff = round(have - want, 1)
            status = "deep" if diff >= 2 else "thin" if diff <= -1 else "ok"
            cliff = CLIFF.get(pos, 30)
            names = []
            for pid in ids:
                p = players_db[pid]
                if p.get("position") != pos:
                    continue
                age = p.get("age")
                names.append({"id": pid, "name": short(p), "age": age, "starter": pid in starters,
                              "taxi": pid in taxi_ids, "ir": pid in ir_ids,
                              "tag": "past" if age and age >= cliff else "near" if age and age >= cliff - 1 else "young" if age and age <= 24 else ""})
            names.sort(key=lambda x: (not x["starter"], x["taxi"] or x["ir"], x["age"] or 99))
            depth.append({"position": pos, "have": have, "start": round(demand, 1), "want": round(want, 1),
                          "diff": diff, "status": status, "players": names})
        # players you've taken so far in this draft, by position
        mine_made = [pk for pk in made_by.get((lg["league_id"], year), [])
                     if isinstance(pk, dict) and (pk.get("roster_id") == me or pk.get("picked_by") == user_id)]
        drafted = {x["position"]: {"position": x["position"], "count": 0, "players": []} for x in depth}
        for pk in sorted(mine_made, key=lambda z: z.get("pick_no") or 0):
            pid = str(pk.get("player_id") or "")
            pl = players_db.get(pid) or {}
            md = pk.get("metadata") or {}
            pos = pl.get("position") or md.get("position") or ""
            f, l = (pl.get("first_name") or md.get("first_name") or "").strip(), (pl.get("last_name") or md.get("last_name") or "").strip()
            nm = f"{f[:1]}. {l}" if f and l else (f or l or pid)
            slot = f"{pk.get('round')}.{((pk.get('pick_no') or 1) - 1) % max(teams, 1) + 1:02d}"
            for pk2 in picks:
                if pk2.get("overall") and pk2["overall"] == pk.get("pick_no"):
                    pk2["used"] = nm                     # this pick has been made
            row = drafted.setdefault(pos, {"position": pos, "count": 0, "players": []})
            row["count"] += 1
            row["players"].append({"id": pid, "name": nm, "pick": slot})
        proj_map = build_proj_map(proj_array, lg.get("scoring_settings") or {})
        te_prem = float((lg.get("scoring_settings") or {}).get("bonus_rec_te") or 0) > 0
        ca = _core_age(lg, my, players_db, proj_map) or {}
        for x in depth:
            pos = x["position"]
            cliff = CLIFF.get(pos, 30)
            core_pos = [c for c in ca.get("core", []) if c["position"] == pos]
            aging = [c for c in core_pos if c["age"] >= cliff - 1]
            young = [p for p in roster if p.get("position") == pos and (p.get("age") or 99) <= 24]
            score = x["start"] * 1.5 - len(young) + 1.0 * len(aging) - 0.25 * max(x["have"] - x["start"] - 1, 0)
            if pos == "QB" and superflex: score += 1.0
            if pos == "TE" and te_prem: score += 0.5
            x["score"] = round(score, 2)
            why = []
            n_past = sum(1 for c in aging if c["age"] >= cliff)
            if n_past: why.append(f"{n_past} starter{'s' if n_past > 1 else ''} past cliff")
            if len(aging) - n_past: why.append(f"{len(aging) - n_past} near cliff")
            why.append(f"{len(young)} age 24 or under")
            x["why"] = " · ".join(why)
        ranked = sorted(depth, key=lambda x: -x["score"])
        targets = [x["position"] for x in ranked[:2] if x["score"] >= 1.5]
        for x in depth:
            x["target"] = x["position"] in targets
        deep = [x["position"] for x in depth if x["status"] == "deep"]
        thin = [x["position"] for x in depth if x["status"] == "thin"]
        results.append({"order": order, "league": lg["name"], "team": tname.get(me), "draft_year": year,
                        "draft_status": d.get("status") or "not created", "start_time": start, "days": days,
                        "draft_type": typ if d else None, "rounds": rounds, "order_set": bool(sm),
                        "picks": picks, "firsts": sum(1 for x in picks if x["round"] == 1), "later": later,
                        "depth": depth, "deep": deep, "thin": thin, "drafted": list(drafted.values()),
                        "drafted_total": len(mine_made), "draft_live": (lg["league_id"], year) in made_by,
                        "targets": targets or ["BPA"], "window": ca.get("window"), "core_age": ca.get("core_age"),
                        "skip": deep, "advice": "; ".join(x for x in [
                            f"Target {', '.join(targets)}" if targets else "No clear hole — best player available",
                            f"deep at {', '.join(deep)}, don't spend early picks there" if deep else "",
                            f"thin at {', '.join(thin)}" if thin else ""] if x)})
    return {"summary": {"leagues": len(results), **counts}, "results": results,
            "note": "🎯 Target = biggest future need: lineup demand, few players 24 or under, starters at/near their age cliff "
                    "(RB 27, WR 30, TE 31, QB 35), plus superflex/TE premium. ~1.04 = projected from standings until the order is set. "
                    "Deep = 2+ more than you start plus normal depth (1, or 2 at QB in superflex); thin = short of that. "
                    "Draft dates and exact slots appear once Sleeper creates the next draft (usually after the league rolls over)."}


# ── WEATHER WATCH ─────────────────────────────────────────────────────────────

WX_PENALTY = {"bad": {"QB": 0.25, "WR": 0.10, "TE": 0.10, "K": 0.10},
              "moderate": {"QB": 0.125, "WR": 0.05, "TE": 0.05, "K": 0.05}}
WX_POS = ("QB", "WR", "TE", "K")
_HEAVY_RAIN_CODES = {65, 67, 82}
_THUNDER_CODES = {95, 96, 99}
_CODE_TEXT = {51: "drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain",
              66: "freezing rain", 67: "heavy freezing rain", 71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
              80: "rain showers", 81: "heavy showers", 82: "violent showers", 85: "snow showers", 86: "heavy snow showers",
              95: "thunderstorms", 96: "thunderstorms with hail", 99: "thunderstorms with hail"}


def _espn_level(text):
    """Backstop from ESPN's game conditions text: thunder/heavy/snow → bad, rain/showers/drizzle → moderate."""
    t = (text or "").lower()
    if not t:
        return None
    if any(w in t for w in ("thunder", "heavy", "snow", "sleet", "blizzard", "hail")):
        return "bad"
    if any(w in t for w in ("rain", "shower", "drizzle", "storm")):
        return "moderate"
    return None


def _wx_merge(wx, conditions):
    """Use the stronger of the weather model and ESPN's conditions text."""
    rank = {"clear": 0, "moderate": 1, "bad": 2}
    el = _espn_level(conditions)
    if not wx:
        if not el:
            return None
        wx = {"level": "clear", "summary": "", "wind": None, "gust": None, "temp": None, "rain_in": None, "snow_in": None}
    wx = dict(wx)
    if conditions:
        wx["conditions"] = conditions
    if el and rank[el] > rank.get(wx.get("level"), 0):
        wx["level"] = el
        wx["summary"] = f"{conditions} (ESPN)" + (f" · model: {wx['summary']}" if wx.get("summary") else "")
    return wx
_SNOW_CODES = {71, 73, 75, 77, 85, 86}
_RAIN_CODES = {51, 53, 55, 56, 57, 61, 63, 66, 80, 81}


def _wx_penalties(custom):
    """Penalty table to use: the user's own values (from the app) where valid, else the defaults.
    Values are fractions 0–0.6, e.g. 0.25 = −25%."""
    out = {lvl: dict(v) for lvl, v in WX_PENALTY.items()}
    if isinstance(custom, dict):
        for lvl in ("bad", "moderate"):
            for pos in WX_POS:
                try:
                    v = float((custom.get(lvl) or {}).get(pos))
                    if 0 <= v <= 0.6:
                        out[lvl][pos] = round(v, 4)
                except (TypeError, ValueError):
                    pass
    return out


class WeatherWatchRequest(BaseModel):
    username: str
    week: Optional[int] = None
    penalties: Optional[dict] = None


def _wx_classify(hourly, kickoff_utc):
    """Worst hour across the ~3-hour game window → level + readable summary.
    Bad: wind over 15 mph, heavy rain or snow. Moderate: wind 10–15 mph or light/steady rain."""
    times = hourly.get("time") or []
    if not times:
        return None
    start = kickoff_utc.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)   # include the hour before kickoff (wet field)
    idx = []
    for i, t in enumerate(times):
        try:
            dt = datetime.fromisoformat(t).replace(tzinfo=timezone.utc)
        except Exception:
            continue
        if start <= dt <= start + timedelta(hours=4):
            idx.append(i)
    if not idx:
        return None
    col = lambda k: [float((hourly.get(k) or [0] * len(times))[i] or 0) for i in idx]
    wind, gust, temp = max(col("wind_speed_10m")), max(col("wind_gusts_10m")), min(col("temperature_2m"))
    # rain: the larger of rain+showers and total precipitation (the model splits them inconsistently)
    rain_each = [max(r + s, pr) for r, s, pr in zip(col("rain"), col("showers"), col("precipitation"))]
    rain_hr, rain_tot = max(rain_each), sum(rain_each)
    snow = sum(col("snowfall"))
    codes = {int(c) for c in col("weather_code")}
    thunder = bool(codes & _THUNDER_CODES)
    heavy_rain = rain_hr >= 0.15 or rain_tot >= 0.30 or bool(codes & _HEAVY_RAIN_CODES)
    snowing = snow >= 0.1 or bool(codes & _SNOW_CODES)
    raining = rain_hr >= 0.01 or rain_tot >= 0.03 or bool(codes & _RAIN_CODES)
    why = []
    if wind > 15: why.append(f"{round(wind)} mph wind")
    if thunder: why.append("thunderstorms")
    if heavy_rain: why.append("heavy rain")
    if snowing: why.append("snow")
    if why:
        level = "bad"
    else:
        if 10 <= wind <= 15: why.append(f"{round(wind)} mph wind")
        if raining: why.append("rain")
        level = "moderate" if why else "clear"
    if gust >= 25 and level != "clear": why.append(f"gusts {round(gust)}")
    worst = max(codes) if codes else 0
    return {"level": level, "wind": round(wind), "gust": round(gust), "temp": round(temp),
            "rain_in": round(rain_tot, 2), "snow_in": round(snow, 1), "model": _CODE_TEXT.get(worst, ""),
            "summary": ", ".join(why) if why else f"{round(temp)}°F, {round(wind)} mph wind"}


@router.post("/analysis/weather-watch")
async def get_weather_watch(req: WeatherWatchRequest):
    """This week's outdoor games with Moderate or Bad forecasts, your affected starters (QB/WR/TE/K) across all
    leagues with weather-adjusted projections, and bench swaps that the weather would flip."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    week = req.week or current_week
    PEN = _wx_penalties(req.penalties)
    schedule, kicks, proj_array, stats_array = await asyncio.gather(
        get_schedule(season, week), get_kickoffs(season, week), get_projections(season, week), get_stats(season, week))
    byes = await bye_teams_for(season, week)
    now = datetime.now(timezone.utc)
    stats_map = build_stats_map(stats_array)

    # 1) one forecast per outdoor game
    games, seen = [], set()
    for g in schedule or []:
        home, away = g.get("home"), g.get("away")
        if not home or not away or (home, away) in seen:
            continue
        seen.add((home, away))
        k = kicks.get(home) or kicks.get(away) or {}
        ko = None
        if k.get("kickoff"):
            try: ko = datetime.fromisoformat(k["kickoff"].replace("Z", "+00:00"))
            except Exception: ko = None
        if ko is None and g.get("date"):
            try: ko = datetime.fromisoformat(str(g["date"])[:10] + "T18:00:00+00:00")   # assume 1 PM ET
            except Exception: ko = None
        row = {"home": home, "away": away, "kickoff": ko.isoformat() if ko else None, "venue": k.get("venue") or "",
               "status": (g.get("status") or "").lower()}
        lat, lon, roof = STADIUMS.get(home, (None, None, "open"))
        if k.get("neutral") and k.get("indoor") is not True:
            row.update(level="unknown", summary="Neutral-site game — not checked")
        elif k.get("indoor") is True or roof in ("dome", "retractable"):
            row.update(level="dome", summary="Indoors")
        elif ko is None or lat is None:
            row.update(level="unknown", summary="Kickoff time unknown")
        elif ko < now - timedelta(hours=4):
            row.update(level="done", summary="Game finished")
        elif ko > now + timedelta(days=5):
            row.update(level="pending", summary="Forecast not ready yet (more than 5 days out)")
        else:
            row["_q"] = (lat, lon, ko)
            row["_cond"] = k.get("conditions") or ""
        games.append(row)
    fc = await asyncio.gather(*[get_weather(g["_q"][0], g["_q"][1], g["_q"][2].date().isoformat(),
                                            (g["_q"][2] + timedelta(hours=4)).date().isoformat()) for g in games if "_q" in g])
    it = iter(fc)
    for g in games:
        if "_q" in g:
            wx = _wx_merge(_wx_classify(next(it) or {}, g.pop("_q")[2]), g.pop("_cond", ""))
            if wx:
                g.update(wx)
            else:
                g.update(level="unknown", summary="Forecast unavailable")
    level_of = {}
    for g in games:
        for t in (g["home"], g["away"]):
            level_of[t] = g

    # 2) your starters in Moderate/Bad games, and swaps the weather would flip
    fetched = await asyncio.gather(*[asyncio.gather(get_rosters(lg["league_id"]), get_league_users(lg["league_id"]),
                                                    get_matchups(lg["league_id"], week)) for lg in leagues])
    affected, swaps, by_league = {}, [], []

    def adj(pid, base):
        p = players_db.get(pid) or {}
        g = level_of.get(p.get("team"))
        pos = p.get("position")
        if not g or g.get("level") not in PEN or pos not in WX_POS:
            return base, None
        return round(base * (1 - PEN[g["level"]][pos]), 1), g

    for lg, (rosters, league_users, matchups) in zip(leagues, fetched):
        my = next((r for r in rosters if r.get("owner_id") == user_id), None)
        if not my:
            continue
        proj_map = build_proj_map(proj_array, lg.get("scoring_settings") or {})
        mm = next((m for m in matchups or [] if m.get("roster_id") == my["roster_id"]), None)
        starters = [str(x) for x in ((mm or my).get("starters") or [])]
        slots = [x for x in (lg.get("roster_positions") or []) if x not in ("BN", "IR", "TAXI")]
        reserve = {str(x) for x in (my.get("reserve") or [])} | {str(x) for x in (my.get("taxi") or [])}
        bench = [str(x) for x in (my.get("players") or []) if str(x) not in set(starters) and str(x) not in reserve]
        tname = _team_name(my, league_users, user.get("display_name", ""))
        used = set()
        lrow = {"order": len(by_league), "league_id": lg["league_id"], "league": lg["name"], "team": tname, "swaps": [], "keep": []}
        by_league.append(lrow)
        for i, pid in enumerate(starters):
            if not pid or pid == "0" or i >= len(slots):
                continue
            base = float(proj_map.get(pid, 0) or 0)
            new, g = adj(pid, base)
            if not g:
                continue
            p = players_db.get(pid) or {}
            a = affected.setdefault(pid, {"id": pid, "name": player_name(p) or pid, "position": p.get("position"),
                                          "team": p.get("team"), "level": g["level"], "summary": g["summary"],
                                          "game": f"{g['away']} @ {g['home']}", "leagues": 0, "proj": [], "adj": []})
            a["leagues"] += 1; a["proj"].append(base); a["adj"].append(new)
            # best bench player for that slot after weather (skip bye / OUT / already played / already suggested)
            best = None
            for b in bench:
                if b in used:
                    continue
                bp = players_db.get(b) or {}
                if not eligible_for({"id": b, "position": bp.get("position")}, slots[i]) or is_on_bye(bp, byes, week):
                    continue
                if (bp.get("injury_status") or "").lower() in ("out", "ir", "pup", "sus", "doubtful"):
                    continue
                if (stats_map.get(b, {}).get("gp") or 0) >= 1:
                    continue
                bv, bg = adj(b, float(proj_map.get(b, 0) or 0))
                if bv >= new + 0.5 and (best is None or bv > best[1]):     # ignore coin-flip swaps under half a point
                    best = (b, bv, bg, round(float(proj_map.get(b, 0) or 0), 1))
            if not (best and (stats_map.get(pid, {}).get("gp") or 0) < 1):
                lrow["keep"].append({"name": player_name(p) or pid, "position": p.get("position"), "slot": slots[i],
                                     "proj": round(base, 1), "adj": new, "level": g["level"], "summary": g["summary"],
                                     "locked": (stats_map.get(pid, {}).get("gp") or 0) >= 1})
            if best and (stats_map.get(pid, {}).get("gp") or 0) < 1:
                used.add(best[0])
                bp = players_db.get(best[0]) or {}
                swaps.append({"league": lg["name"], "team": tname, "slot": slots[i],
                              "out": {"name": player_name(p) or pid, "position": p.get("position"), "team": p.get("team"), "proj": round(base, 1), "adj": new,
                                      "level": g["level"], "summary": g["summary"]},
                              "in": {"name": player_name(bp) or best[0], "position": bp.get("position"), "team": bp.get("team"),
                                     "proj": best[1], "base": best[3],          # bench player is weather-adjusted too
                                     "weather": best[2]["level"] if best[2] else None,
                                     "summary": best[2]["summary"] if best[2] else None},
                              "gain": round(best[1] - new, 1)})
                lrow["swaps"].append(swaps[-1])
    aff = []
    for a in affected.values():
        a["proj"] = round(sum(a["proj"]) / len(a["proj"]), 1)
        a["adj"] = round(sum(a["adj"]) / len(a["adj"]), 1)
        aff.append(a)
    aff.sort(key=lambda x: (x["level"] != "bad", -x["leagues"], x["name"]))
    order = {"bad": 0, "moderate": 1, "pending": 2, "unknown": 3, "clear": 4, "dome": 5, "done": 6}
    games.sort(key=lambda g: (order.get(g.get("level"), 9), g.get("kickoff") or ""))
    return {"week": week,
            "summary": {"bad_games": sum(g["level"] == "bad" for g in games), "moderate_games": sum(g["level"] == "moderate" for g in games),
                        "affected_players": len(aff), "affected_starts": sum(a["leagues"] for a in aff), "swaps": len(swaps),
                        "leagues_to_update": sum(1 for l in by_league if l["swaps"]),
                        "pending": sum(g["level"] == "pending" for g in games)},
            "games": games, "affected": aff, "swaps": swaps, "penalties": PEN, "custom": PEN != WX_PENALTY,
            "update": [l for l in by_league if l["swaps"]],
            "keep": [l for l in by_league if not l["swaps"] and l["keep"]],
            "no_impact": [l["league"] for l in by_league if not l["swaps"] and not l["keep"]],
            "note": "Bad = wind over 15 mph, heavy rain or snow during the game window. Moderate = wind 10–15 mph or rain. "
                    "Penalties are shown at the top (edit them in Dynasty → Weather Impact). RBs and defenses aren't adjusted. Domes and retractable roofs are skipped. "
                    "Forecasts from Open-Meteo; checked up to 5 days ahead."}


# ── WEATHER IMPACT (season review, by position) ───────────────────────────────

class WeatherImpactRequest(BaseModel):
    username: str
    week: Optional[int] = None
    have_weeks: Optional[list] = None     # finished weeks already saved on the device — not recomputed
    penalties: Optional[dict] = None      # the user's own penalty table (swap check + "Now" column)


async def _limited(sem, coro):
    async with sem:
        return await coro


@router.post("/analysis/weather-impact")
async def get_weather_impact(req: WeatherImpactRequest):
    """For each completed week: which outdoor games actually had Bad/Moderate weather (historical observations,
    same rules as Weather Watch), and — by position — how YOUR starters in those games scored vs projection,
    alongside your starters in clear/dome games that week as the baseline. Plus how Weather Watch's swap rule
    would have done. Weeks already saved on the device are skipped; the app totals the season and recommends."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    user_id = user["user_id"]
    PEN = _wx_penalties(req.penalties)
    last_done = current_week - 1
    have = {int(w) for w in (req.have_weeks or []) if str(w).isdigit()}
    weeks = [w for w in range(1, last_done + 1) if not (w in have and w < last_done)]   # newest week always refreshed
    if not weeks:
        return {"season": season, "username": req.username, "weeks": [], "last_done": last_done, "computed": [], "penalties": PEN, "defaults": WX_PENALTY}

    # 1) games + kickoffs for the weeks we need
    scheds = await asyncio.gather(*[get_schedule(season, w) for w in weeks])
    kicks = await asyncio.gather(*[get_kickoffs(season, w) for w in weeks])
    games_by_week = {}
    need = {}          # stadium team -> [dates]
    for w, sched, kk in zip(weeks, scheds, kicks):
        gl = []
        for g in sched or []:
            home, away = g.get("home"), g.get("away")
            if not home or not away:
                continue
            k = kk.get(home) or kk.get(away) or {}
            ko = None
            try:
                ko = datetime.fromisoformat((k.get("kickoff") or "").replace("Z", "+00:00")) if k.get("kickoff") else \
                     datetime.fromisoformat(str(g.get("date"))[:10] + "T18:00:00+00:00")
            except Exception:
                ko = None
            lat, lon, roof = STADIUMS.get(home, (None, None, "open"))
            row = {"home": home, "away": away, "kickoff": ko.isoformat() if ko else None}
            if k.get("indoor") is True or roof in ("dome", "retractable"):
                row["level"] = "dome"
            elif k.get("neutral") or ko is None or lat is None:
                row["level"] = "unknown"
            else:
                row["_ko"] = ko
                row["_cond"] = k.get("conditions") or ""
                need.setdefault(home, []).append(ko)
            gl.append(row)
        games_by_week[w] = gl
    # 2) one historical-weather call per outdoor stadium for the whole span
    teams = list(need)
    hist = await asyncio.gather(*[get_weather_history(STADIUMS[t][0], STADIUMS[t][1], min(need[t]).date().isoformat(),
                                                      (max(need[t]) + timedelta(hours=5)).date().isoformat()) for t in teams])
    hist_by = dict(zip(teams, hist))
    for w, gl in games_by_week.items():
        for g in gl:
            if "_ko" in g:
                wx = _wx_merge(_wx_classify(hist_by.get(g["home"]) or {}, g.pop("_ko")), g.pop("_cond", ""))
                g.update(wx or {"level": "unknown", "summary": "No weather data"})
    level_by_week = {w: {t: g for g in gl for t in (g["home"], g["away"])} for w, gl in games_by_week.items()}
    wx_weeks = [w for w in weeks if any(g.get("level") in ("bad", "moderate") for g in games_by_week[w])]

    # 3) only weeks with weather games need your matchups (the expensive part)
    sem = asyncio.Semaphore(20)
    rosters_all = await asyncio.gather(*[_limited(sem, get_rosters(lg["league_id"])) for lg in leagues])
    my_rid = {lg["league_id"]: next((r["roster_id"] for r in rs if r.get("owner_id") == user_id), None)
              for lg, rs in zip(leagues, rosters_all)}
    out_weeks = []
    for w in weeks:
        packet = {"week": w, "final": w < last_done, "games": [
            {k: g.get(k) for k in ("home", "away", "level", "summary", "wind", "gust", "temp", "rain_in", "snow_in", "model", "conditions")}
            for g in games_by_week[w] if g.get("level") in ("bad", "moderate")],
            "agg": {}, "swaps": {"n": 0, "helped": 0, "hurt": 0, "net": 0.0}}
        if w not in wx_weeks:
            out_weeks.append(packet)
            continue
        proj_array = await get_projections(season, w)
        mlist = await asyncio.gather(*[_limited(sem, get_matchups(lg["league_id"], w)) for lg in leagues])
        lv = level_by_week[w]
        # per unique player-week: average proj/actual across your leagues (scoring differs, ratios compare)
        seen = {}
        for lg, ms in zip(leagues, mlist):
            rid = my_rid.get(lg["league_id"])
            mm = next((m for m in ms or [] if m.get("roster_id") == rid), None) if rid else None
            if not mm:
                continue
            proj_map = build_proj_map(proj_array, lg.get("scoring_settings") or {})
            pts = mm.get("players_points") or {}
            starters = [str(x) for x in (mm.get("starters") or [])]
            slots = [x for x in (lg.get("roster_positions") or []) if x not in ("BN", "IR", "TAXI")]
            bench = [str(x) for x in (mm.get("players") or []) if str(x) not in set(starters)]

            def wadj(pid):
                p = players_db.get(pid) or {}
                g = lv.get(p.get("team"))
                lvl = g.get("level") if g else None
                pos = p.get("position")
                base = float(proj_map.get(pid, 0) or 0)
                if lvl in PEN and pos in WX_POS:
                    return base * (1 - PEN[lvl][pos]), lvl
                return base, lvl

            used = set()
            for i, pid in enumerate(starters):
                if not pid or pid == "0":
                    continue
                p = players_db.get(pid) or {}
                pos = p.get("position")
                if pos not in WX_POS:
                    continue
                base = float(proj_map.get(pid, 0) or 0)
                if base <= 0:
                    continue
                g = lv.get(p.get("team"))
                lvl = g.get("level") if g else None
                bucket = lvl if lvl in ("bad", "moderate") else "clear" if lvl in ("clear", "dome") else None
                if bucket:
                    s = seen.setdefault((pid, bucket), {"pos": pos, "proj": [], "act": []})
                    s["proj"].append(base); s["act"].append(float(pts.get(pid, 0) or 0))
                # swap check: would Weather Watch's rule have suggested a bench player, and did it pay off?
                if bucket in ("bad", "moderate") and i < len(slots):
                    new, _ = wadj(pid)
                    best = None
                    for b in bench:
                        if b in used:
                            continue
                        bp = players_db.get(b) or {}
                        if not eligible_for({"id": b, "position": bp.get("position")}, slots[i]):
                            continue
                        bv, _ = wadj(b)
                        if bv > 0 and bv >= new + 0.5 and (best is None or bv > best[1]):
                            best = (b, bv)
                    if best:
                        used.add(best[0])
                        gain = float(pts.get(best[0], 0) or 0) - float(pts.get(pid, 0) or 0)
                        sw = packet["swaps"]
                        sw["n"] += 1; sw["net"] = round(sw["net"] + gain, 2)
                        sw["helped" if gain > 0 else "hurt"] += 1 if gain != 0 else 0
        for (pid, bucket), s in seen.items():
            a = packet["agg"].setdefault(bucket, {}).setdefault(s["pos"], {"n": 0, "proj": 0.0, "actual": 0.0})
            a["n"] += 1
            a["proj"] = round(a["proj"] + sum(s["proj"]) / len(s["proj"]), 2)
            a["actual"] = round(a["actual"] + sum(s["act"]) / len(s["act"]), 2)
        out_weeks.append(packet)
    return {"season": season, "username": req.username, "last_done": last_done, "computed": weeks, "weeks": out_weeks,
            "penalties": PEN, "defaults": WX_PENALTY,
            "note": "Actual game-time weather from Open-Meteo's historical data, same Bad/Moderate rules as Weather Watch. "
                    "Effect = how your starters in that weather scored vs projection, minus how your starters in clear/dome "
                    "games did that week. Each player counts once per week (averaged across your leagues)."}



# ── PLAYOFF TRACKER (replaces Playoff Calendar) ──────────────────────────────

def _bracket_fill(bk):
    """Some Sleeper brackets leave out t1_from/t2_from on later rounds (e.g. round 2 lists only the bye team).
    Fill the gaps with Sleeper's standard layout: open slots in round r (by game number) take the winners of
    round r-1's games in reverse game order (game 3 ← winner of game 2, game 4 ← winner of game 1), and an empty
    placement game takes the losers of round r-1 in order."""
    if not bk:
        return bk
    games = [dict(g) for g in bk]
    used_w = {(g.get(f) or {}).get("w") for g in games for f in ("t1_from", "t2_from")} - {None}
    used_l = {(g.get(f) or {}).get("l") for g in games for f in ("t1_from", "t2_from")} - {None}
    rounds = sorted({g.get("r") or 0 for g in games})
    for r in rounds[1:]:
        prev = sorted([g for g in games if g.get("r") == r - 1 and not g.get("p")], key=lambda g: g.get("m"))
        here = sorted([g for g in games if g.get("r") == r], key=lambda g: g.get("m"))
        open_main = [(g, f) for g in here if not g.get("p") for f in ("t1", "t2")
                     if g.get(f) is None and not g.get(f + "_from")]
        feeders = [g["m"] for g in reversed(prev) if g["m"] not in used_w]
        if open_main and len(open_main) == len(feeders):
            for (g, f), m in zip(open_main, feeders):
                g[f + "_from"] = {"w": m}; used_w.add(m)
        open_place = [(g, f) for g in here if g.get("p") for f in ("t1", "t2")
                      if g.get(f) is None and not g.get(f + "_from")]
        losers = [g["m"] for g in prev if g["m"] not in used_l]
        if open_place and len(open_place) == len(losers):
            for (g, f), m in zip(open_place, losers):
                g[f + "_from"] = {"l": m}; used_l.add(m)
    return games


def _bracket_resolver(bk, scores=None):
    """Follow a Sleeper bracket through t1_from/t2_from ({'w': m} winner of game m, {'l': m} loser of m), any depth.
    Sleeper fills a round's teams and results only after it processes the round (often a day or more late), so a
    game with no result yet can be decided from `scores` = {m: {roster_id: points}} once its games are final."""
    by_m = {g.get("m"): g for g in bk or []}
    memo = {}

    def slot(team, frm):
        if team is not None:
            return team
        frm = frm or {}
        if frm.get("w") is not None:
            return outcome(frm["w"])[0]
        if frm.get("l") is not None:
            return outcome(frm["l"])[1]
        return None

    def teams(g):
        return slot(g.get("t1"), g.get("t1_from")), slot(g.get("t2"), g.get("t2_from"))

    def outcome(m):
        """(winner, loser) of game m, or (None, None) if not decided."""
        if m in memo:
            return memo[m]
        memo[m] = (None, None)                                   # guard against loops
        g = by_m.get(m)
        res = (None, None)
        if g:
            if g.get("w") is not None:
                res = (g["w"], g.get("l"))
            else:
                a, b = teams(g)
                sc = (scores or {}).get(m) or {}
                if a is not None and b is not None and a in sc and b in sc and (sc[a] or sc[b]):
                    res = (a, b) if sc[a] >= sc[b] else (b, a)
        memo[m] = res
        return res

    def could_be(team, frm, me):
        """Could this slot be me? An undecided winner-of slot counts if I'm still in that game (any depth)."""
        if team is not None:
            return team == me
        frm = frm or {}
        if frm.get("w") is not None:
            w, _ = outcome(frm["w"])
            if w is not None:
                return w == me
            g = by_m.get(frm["w"])
            return bool(g) and (could_be(g.get("t1"), g.get("t1_from"), me) or could_be(g.get("t2"), g.get("t2_from"), me))
        if frm.get("l") is not None:
            return outcome(frm["l"])[1] == me
        return False

    return {"slot": slot, "teams": teams, "outcome": outcome, "could_be": could_be, "by_m": by_m}


def _bracket_game(wb, rnd, me, scores=None):
    """The bracket game I'm in for round `rnd` (following unfilled slots through earlier rounds).
    Returns (game, opponent roster id or None)."""
    wb = _bracket_fill(wb)
    R = _bracket_resolver(wb, scores)
    for g in wb or []:
        if g.get("r") != rnd:
            continue
        if R["could_be"](g.get("t1"), g.get("t1_from"), me):
            return g, R["slot"](g.get("t2"), g.get("t2_from"))
        if R["could_be"](g.get("t2"), g.get("t2_from"), me):
            return g, R["slot"](g.get("t1"), g.get("t1_from"))
    return None, None


def _bracket_where(bk, me, rnd, scores=None):
    """Where I am in a bracket in round `rnd`: ('game', game, opp) · ('bye', next_round, None) · ('over', None, None)."""
    if not bk:
        return ("over", None, None)
    bk = _bracket_fill(bk)
    game, opp = _bracket_game(bk, rnd, me, scores)
    if game:
        return ("game", game, opp)
    for r2 in sorted({g.get("r") or 0 for g in bk if (g.get("r") or 0) > rnd}):
        if _bracket_game(bk, r2, me, scores)[0]:
            return ("bye", r2, None)
    return ("over", None, None)


def _ordinal(n):
    return f"{n}{'st' if n % 10 == 1 and n % 100 != 11 else 'nd' if n % 10 == 2 and n % 100 != 12 else 'rd' if n % 10 == 3 and n % 100 != 13 else 'th'}"


@router.post("/analysis/playoff-tracker")
async def get_playoff_tracker(req: UserRequest):
    """Every league in five groups, in this order:
    1 playoff game this week (by seed) · 2 fighting for a spot — not clinched, not eliminated (most urgent first)
    · 3 bye watch — clinched but the first-round bye is still in play, or on a playoff bye this week
    · 4 clinched — spot and bye question settled · 5 eliminated — playoff exits, missed, consolation, math-eliminated."""
    cal = await get_playoff_calendar(req)
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    by_id = {lg["league_id"]: lg for lg in leagues}
    rows = [r for g in cal["groups"] for r in g["leagues"]]
    extra = await asyncio.gather(*[asyncio.gather(get_rosters(r["league_id"]), get_league_users(r["league_id"]),
                                                  get_bracket(r["league_id"], "winners"),
                                                  get_matchups(r["league_id"], current_week),
                                                  get_bracket(r["league_id"], "losers")) for r in rows])
    # past playoff weeks' matchups, to decide bracket games Sleeper hasn't processed yet
    def past_weeks(r):
        if r["phase"] != "PLAYOFFS":
            return []
        return [w for w in range(r["playoff_start"], current_week) if 1 <= w <= 18][-4:]
    past = await asyncio.gather(*[asyncio.gather(*[get_matchups(r["league_id"], w) for w in past_weeks(r)]) for r in rows])

    def round_scores(bk, st, start, by_week):
        """{m: {roster_id: points}} for bracket games whose weeks are all finished."""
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

    # this week's scores: actual points so far + live projection for what's left (same rules as Week Record)
    proj_array, stats_array, nfl_sched, clock = await asyncio.gather(
        get_projections(season, current_week), get_stats(season, current_week), get_schedule(season, current_week), get_game_clock())
    stats_map = build_stats_map(stats_array)
    state_fn, clock = _game_state_fn(current_week, False, nfl_sched, clock, stats_map, players_db)

    def this_week(lg, me, matchups, tname):
        mm = next((m for m in matchups or [] if m.get("roster_id") == me), None)
        if not mm or mm.get("matchup_id") is None:
            return None
        om = next((m for m in matchups if m.get("matchup_id") == mm["matchup_id"] and m.get("roster_id") != me), None)
        if not om:
            return None
        pm = build_proj_map(proj_array, lg.get("scoring_settings") or {})
        me_e, me_a, me_l, me_p = _expected_points(mm.get("starters"), mm.get("players_points") or {}, pm, state_fn, players_db, stats_map, clock)
        op_e, op_a, op_l, op_p = _expected_points(om.get("starters"), om.get("players_points") or {}, pm, state_fn, players_db, stats_map, clock)
        done = not (me_l or me_p or op_l or op_p)
        status = "final" if done else "live" if (me_a or op_a or me_l or op_l) else "proj"
        if done:
            me_e, op_e = round(float(mm.get("custom_points") or mm.get("points") or me_a), 2), round(float(om.get("custom_points") or om.get("points") or op_a), 2)
        return {"opp": tname.get(om.get("roster_id"), "Opponent"), "my": me_e, "opp_pts": op_e, "my_now": me_a, "opp_now": op_a,
                "status": status, "result": "W" if me_e > op_e else "L" if me_e < op_e else "T", "margin": round(abs(me_e - op_e), 1),
                "my_left": me_l + me_p, "opp_left": op_l + op_p}

    G = {"game": [], "fight": [], "bye": [], "clinched": [], "out": []}
    # once a league's playoffs start it moves here: playoffs / consolation, each split game · bye · over
    B = {b: {"game": [], "bye": [], "over": []} for b in ("playoffs", "consolation")}
    for r, (rosters, league_users, wb, matchups, lb), pw in zip(rows, extra, past):
        lg = by_id.get(r["league_id"]) or {}
        st = lg.get("settings") or {}
        code = r["standing"]["code"]
        me = r["roster_id"]
        tname = {x["roster_id"]: _team_name(x, league_users, f"Team {x['roster_id']}") for x in rosters}
        item = {k: r[k] for k in ("league_id", "league", "team", "record", "seed", "order", "playoff_teams", "byes",
                                  "playoff_start", "playoff_start_date", "regular_season_end", "championship_week",
                                  "weeks_to_playoffs", "phase")}
        item["status"] = r["standing"]["text"]
        if r["phase"] in ("PLAYOFFS", "COMPLETE"):
            rtype = int(st.get("playoff_round_type") or 0)
            idx = max(current_week - r["playoff_start"], 0)
            cur_round = idx // 2 + 1 if rtype == 2 else idx + 1
            if r["phase"] == "COMPLETE":
                cur_round = 99
            in_winners = code in ("ALIVE", "CHAMPION", "FINISHED", "ELIMINATED")
            bk = wb if in_winners else lb
            rounds = max((m.get("r") or 0) for m in bk) if bk else 1
            rnd = min(cur_round, rounds) if rtype == 1 else cur_round
            scores = round_scores(bk, st, r["playoff_start"], dict(zip(past_weeks(r), pw)))
            where, g, opp = _bracket_where(bk, me, rnd, scores) if (in_winners or code == "CONSOLATION") and cur_round != 99 else ("over", None, None)
            sect = B["playoffs" if in_winners else "consolation"]
            if where == "game":
                try:
                    item["week_game"] = this_week(lg, me, matchups, tname)
                except Exception:
                    item["week_game"] = None
                opp_name = tname.get(opp) if opp else (item.get("week_game") or {}).get("opp") or "TBD"
                item["title_path"] = in_winners and not (g.get("p") and g.get("p") != 1)
                if g.get("p") and g.get("p") != 1:
                    what = f"{_ordinal(g['p'])}-place game"
                elif in_winners:
                    what = ROUND_NAMES.get(rounds - (g.get("r") or 1) + 1, f"Round {g.get('r')}") if g.get("p") != 1 else "Championship"
                else:
                    what = f"Consolation round {g.get('r')}"
                item["line"] = f"{what} vs {opp_name}"
                sect["game"].append(item)
            elif where == "bye":
                wk = r["playoff_start"] + (g - 1) * (2 if rtype == 2 else 1)
                item["line"] = f"{'Bye' if in_winners else 'Consolation bye'} this week — plays round {g} (Week {wk})"
                sect["bye"].append(item)
            else:
                if in_winners and code == "ALIVE":           # lost a game Sleeper hasn't processed yet
                    item["line"] = "Eliminated · Sleeper hasn’t updated the bracket yet"
                    item["kind"] = 2
                elif in_winners:
                    item["line"] = "🏆 Champion" if code == "CHAMPION" else item["status"]
                    item["kind"] = 0 if code == "CHAMPION" else 1 if code == "FINISHED" else 2
                else:
                    cs = _bracket_status(lb, me) if code == "CONSOLATION" else None
                    item["line"] = ("Consolation over" + (f" · finished {_ordinal(cs['place'])} in consolation" if cs and cs.get("place") else "")) \
                        if code == "CONSOLATION" else "Missed the playoffs"
                    item["kind"] = 1 if code == "CONSOLATION" else 2
                sect["over"].append(item)
            continue
        if code not in ("ELIMINATED", "FINISHED", "CHAMPION", "MISSED", "CONSOLATION"):
            try:
                item["week_game"] = this_week(lg, me, matchups, tname)
            except Exception:
                item["week_game"] = None
        if r["phase"] in ("REGULAR SEASON", "FINAL WEEK"):
            wins = {x["roster_id"]: (x.get("settings") or {}).get("wins", 0) + 0.5 * (x.get("settings") or {}).get("ties", 0) for x in rosters}
            left = max((r["regular_season_end"] - current_week + 1) * (2 if st.get("league_average_match") else 1), 0)
            name_of = lambda rid: tname.get(rid, f"Team {rid}")
            clinch = _clinch_math(me, list(wins), wins, r["playoff_teams"], left, name_of, r["seed"] <= r["playoff_teams"])
            item["clinch"] = clinch
            c = (clinch or {}).get("code")
            if c == "eliminated":
                item["line"] = "Mathematically eliminated"; item["kind"] = 3
                G["out"].append(item)
            elif c in ("magic", "elim"):
                item["line"] = ("Holding on — in a spot, not clinched" if c == "magic" else "Chasing — outside a spot") + \
                               f" · playoffs in {r['weeks_to_playoffs']} wk" + ("s" if r["weeks_to_playoffs"] != 1 else "")
                item["urgency"] = clinch.get("number", 99)
                G["fight"].append(item)
            else:                                           # playoff spot clinched → is the bye still in play?
                if not r["byes"]:
                    item["line"] = "Clinched"
                    G["clinched"].append(item)
                    continue
                bye = _clinch_math(me, list(wins), wins, r["byes"], left, name_of, r["seed"] <= r["byes"])
                item["bye"] = bye
                b = (bye or {}).get("code")
                if b == "clinched":
                    item["line"] = "Clinched · bye locked"; G["clinched"].append(item)
                elif b == "eliminated":
                    item["line"] = "Clinched · no bye, plays round 1"; G["clinched"].append(item)
                else:
                    item["line"] = ("Clinched · holding a bye seed" if b == "magic" else "Clinched · chasing a bye")
                    item["urgency"] = (bye or {}).get("number", 99)
                    G["bye"].append(item)
        elif code == "ALIVE":
            rtype = int(st.get("playoff_round_type") or 0)
            idx = current_week - r["playoff_start"]
            cur_round = idx // 2 + 1 if rtype == 2 else idx + 1
            rounds = max((m.get("r") or 0) for m in wb) if wb else 1
            game, opp = _bracket_game(wb, min(cur_round, rounds) if rtype == 1 else cur_round, me)
            wg = item.get("week_game")
            if game or (wg and not wb):                     # a bracket game (or, with no bracket data, a matchup this week)
                opp_name = tname.get(opp) if opp else (wg or {}).get("opp") or "TBD"
                rnd_name = item["status"].replace("Alive — ", "")
                item["line"] = f"{rnd_name} vs {opp_name}"
                G["game"].append(item)
            else:
                nxt = cur_round + 1
                wk = r["playoff_start"] + (nxt - 1) * (2 if rtype == 2 else 1)
                item["line"] = f"On a bye this week — plays round {nxt} (Week {wk})"
                item["week_game"] = None                    # no game on a playoff bye
                item["urgency"] = -1                        # byes in progress sit at the top of Bye watch
                G["bye"].append(item)
        elif code in ("CHAMPION", "FINISHED", "ELIMINATED"):
            item["line"] = "🏆 Champion" if code == "CHAMPION" else item["status"]
            item["kind"] = 1
            G["out"].append(item)
        else:                                               # missed, or playing in the consolation bracket
            item["line"] = "Consolation bracket" if code == "CONSOLATION" else "Missed the playoffs"
            item["kind"] = 2
            G["out"].append(item)
    G["game"].sort(key=lambda x: (x["seed"], x["order"]))
    G["fight"].sort(key=lambda x: (x.get("urgency", 99), x["seed"], x["order"]))
    G["bye"].sort(key=lambda x: (x.get("urgency", 99), x["seed"], x["order"]))
    G["clinched"].sort(key=lambda x: (x["seed"], x["order"]))
    G["out"].sort(key=lambda x: (x.get("kind", 9), x["seed"], x["order"]))
    for sect in B.values():
        sect["game"].sort(key=lambda x: (x["seed"], x["order"]))
        sect["bye"].sort(key=lambda x: (x["seed"], x["order"]))
        sect["over"].sort(key=lambda x: (x.get("kind", 9), x["seed"], x["order"]))
    # playoffs once started: still alive for the title (games, byes, champions) first, then teams that lost — each by seed
    P = B["playoffs"]
    P["alive"] = sorted([x for x in P["game"] if x.get("title_path")] + P["bye"] + [x for x in P["over"] if x.get("line", "").startswith("🏆")],
                        key=lambda x: (x["seed"], x["order"]))
    P["lost"] = sorted([x for x in P["game"] if not x.get("title_path")] + [x for x in P["over"] if not x.get("line", "").startswith("🏆")],
                       key=lambda x: (x["seed"], x["order"]))
    summary = {k: len(v) for k, v in G.items()}
    for b, sect in B.items():
        for k, v in sect.items():
            summary[f"{b[0]}_{k}"] = len(v)   # p_alive / p_lost too
    summary["game"] = summary["game"] + summary["p_game"]
    return {"current_week": current_week, "season": season, "groups": G, "brackets": B,
            "summary": summary,
            "note": "Fighting and Bye watch are sorted by urgency (smallest magic/elimination number first). Seeds use wins "
                    "then points for; clinch math goes by wins only and assumes you lose ties, so ✅/❌ are never early."}


@router.post("/analysis/league-debug")
async def get_league_debug(req: UserLeagueRequest):
    """Raw Sleeper data for one league (troubleshooting / finding undocumented fields such as auto-subs):
    the league's settings, your roster object and your matchup entry for this week, unchanged."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username, warm=False)
    lg = next((l for l in leagues if l["name"] == req.league_name or l["league_id"] == req.league_name), None)
    if not lg:
        raise HTTPException(status_code=404, detail="League not found")
    lid = lg["league_id"]
    rosters, matchups = await asyncio.gather(get_rosters(lid), get_matchups(lid, current_week))
    my = next((r for r in rosters if r.get("owner_id") == user["user_id"]), None) or {}
    mm = next((m for m in matchups if m.get("roster_id") == my.get("roster_id")), None) or {}
    name = lambda pid: player_name(players_db.get(str(pid)) or {}) or str(pid)
    return {"league": lg["name"], "league_id": lid, "week": current_week,
            "league_keys": sorted(lg.keys()), "settings": lg.get("settings"),
            "roster": my, "matchup": mm,
            "names": {str(p): name(p) for p in set((my.get("players") or []) + (mm.get("starters") or []))}}


@router.post("/analysis/bracket-debug")
async def get_bracket_debug(req: UserLeagueRequest):
    """Raw bracket data for one league (for troubleshooting Playoff Tracker): settings, brackets, playoff-week scores."""
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    lg = next((l for l in leagues if l["name"] == req.league_name or l["league_id"] == req.league_name), None)
    if not lg:
        raise HTTPException(status_code=404, detail="League not found")
    lid, st = lg["league_id"], lg.get("settings") or {}
    pws = int(st.get("playoff_week_start") or 15)
    rosters, league_users, wb, lb = await asyncio.gather(get_rosters(lid), get_league_users(lid), get_bracket(lid, "winners"), get_bracket(lid, "losers"))
    weeks = [w for w in range(pws, min(current_week, 18) + 1)]
    mus = await asyncio.gather(*[get_matchups(lid, w) for w in weeks])
    my = next((r for r in rosters if r.get("owner_id") == user["user_id"]), None)
    keep = ("playoff_week_start", "playoff_teams", "playoff_round_type", "playoff_type", "playoff_seed_type", "num_teams", "last_scored_leg", "leg")
    return {"league": lg["name"], "league_id": lid, "status": lg.get("status"), "nfl_week": current_week,
            "nfl_state": {k: nfl_state.get(k) for k in ("week", "display_week", "leg", "season_type")} if isinstance(nfl_state, dict) else None,
            "settings": {k: st.get(k) for k in keep}, "my_roster_id": (my or {}).get("roster_id"),
            "teams": {r["roster_id"]: _team_name(r, league_users, f"Team {r['roster_id']}") for r in rosters},
            "winners": wb, "losers": lb,
            "matchups": {w: [{"r": m.get("roster_id"), "m": m.get("matchup_id"), "pts": m.get("custom_points") or m.get("points")} for m in (mu or [])]
                         for w, mu in zip(weeks, mus)}}


# ── TEAM TAGS (MattSB only): preseason expectation tag vs what actually happened ──
import re as _re
_TAG_RE = _re.compile(r"(?:^|-\s*)([1-4])([SC])(\d)(NP|P)$")
_TAG_LOOSE = _re.compile(r"(?:^|-\s*)([0-9][A-Za-z0-9]{3,4})$")
TAG_TIERS = {1: "Juggernaut", 2: "Contender", 3: "Fringe", 4: "Rebuild"}


def _parse_tag(name):
    """'Gridiron Gang - 1S2NP' / '3C0P' → dict; None if untagged; {'bad': text} if it looks like a tag but isn't valid."""
    n = (name or "").strip()
    m = _TAG_RE.search(n)
    if m:
        return {"tag": "".join(m.groups()), "tier": int(m.group(1)), "tier_name": TAG_TIERS[int(m.group(1))],
                "commish": m.group(2) == "C", "firsts": int(m.group(3)), "own": m.group(4) == "P"}
    loose = _TAG_LOOSE.search(n)
    if loose and ("-" in n or n == loose.group(1)):
        return {"bad": loose.group(1)}
    return None


@router.post("/analysis/team-tags")
async def get_team_tags(req: UserRequest):
    """Grades each tagged league against its preseason tier: Exceeded / Met / Failed (so far while the season is on).
    Juggernaut: final/title = exceeded, playoffs = met, missed = failed. Contender: bye or a playoff win = exceeded,
    playoffs = met, missed = failed. Fringe: playoffs = exceeded, missed by 2 seeds or fewer = met, else failed.
    Rebuild: playoffs = exceeded, otherwise met."""
    if (req.username or "").strip().lower() != "mattsb":
        raise HTTPException(status_code=404, detail="Not available")
    cal = await get_playoff_calendar(req)
    user, nfl_state, season, current_week, leagues, players_db = await get_user_context(req.username)
    rows = [r for g in cal["groups"] for r in g["leagues"]]
    brackets = await asyncio.gather(*[get_bracket(r["league_id"], "winners") for r in rows])
    groups = {"exceeded": [], "met": [], "failed": [], "untagged": []}
    for r, wb in zip(rows, brackets):
        t = _parse_tag(r["team"])
        code = r["standing"]["code"]
        seed, spots, byes = r["seed"], r["playoff_teams"], r["byes"]
        made = code in ("ALIVE", "CHAMPION", "FINISHED", "ELIMINATED") or \
               (r["phase"] in ("REGULAR SEASON", "FINAL WEEK") and seed <= spots)
        me = r["roster_id"]
        rounds = max((m.get("r") or 0) for m in wb) if wb else 0
        final = next((m for m in wb or [] if m.get("r") == rounds and (m.get("p") in (None, 1))
                      and me in (m.get("t1"), m.get("t2"))), None) if rounds else None
        won_title = code == "CHAMPION" or bool(final and final.get("w") == me)
        in_final = bool(final)
        playoff_win = any(m.get("w") == me for m in wb or [] if m.get("p") in (None, 1))   # not placement games
        got_bye = made and byes and seed <= byes
        done = r["phase"] == "COMPLETE" or code in ("CHAMPION", "FINISHED")
        so_far = not done
        lost_final = bool(final and final.get("l") == me)
        third = any(m.get("p") == 3 and m.get("w") == me for m in wb or [])
        finish = 1 if won_title else 2 if lost_final else 3 if third else None      # only once decided
        reality = ("🏆 Champion" if won_title else "Lost the final" if lost_final else "In the final" if in_final
                   else r["standing"]["text"])
        item = {"league_id": r["league_id"], "league": r["league"], "team": r["team"], "record": r["record"],
                "seed": seed, "playoff_teams": spots, "byes": byes, "phase": r["phase"], "reality": reality,
                "so_far": so_far, "order": r["order"], "finish": finish}
        if t is None or "bad" in t:
            item["bad_tag"] = (t or {}).get("bad")
            groups["untagged"].append(item)
            continue
        item.update(t)
        tier = t["tier"]
        if tier == 1:
            grade = "exceeded" if (won_title or in_final) else "met" if made else "failed"
        elif tier == 2:
            grade = "exceeded" if made and (got_bye or playoff_win or in_final or won_title) else "met" if made else "failed"
        elif tier == 3:
            grade = "exceeded" if made else "met" if seed <= spots + 2 else "failed"
        else:
            grade = "exceeded" if made else "met"
        item["grade"] = grade
        groups[grade].append(item)
    for k in groups:
        groups[k].sort(key=lambda x: (x.get("tier", 9), x["seed"], x["order"]))
    tagged = [x for k in ("exceeded", "met", "failed") for x in groups[k]]
    by_tier = {}
    for x in tagged:
        b = by_tier.setdefault(x["tier"], {"tier": x["tier"], "name": TAG_TIERS[x["tier"]], "exceeded": 0, "met": 0, "failed": 0,
                                           "top3": 0, "first": 0, "second": 0, "third": 0})
        b[x["grade"]] += 1
        if x.get("finish"):
            b["top3"] += 1
            b[{1: "first", 2: "second", 3: "third"}[x["finish"]]] += 1
    return {"season": season, "groups": groups, "by_tier": [by_tier[k] for k in sorted(by_tier)],
            "summary": {**{k: len(v) for k, v in groups.items()}, "top3": sum(1 for x in tagged if x.get("finish"))},
            "season_over": all(not x["so_far"] for x in tagged) if tagged else False,
            "note": "Grades are 'so far' until each league's season ends. Juggernaut: final = exceeded, playoffs = met. "
                    "Contender: bye or a playoff win = exceeded, playoffs = met. Fringe: playoffs = exceeded, within 2 seeds "
                    "of a spot = met. Rebuild: playoffs = exceeded, otherwise met. Seeds use wins then points for."}
