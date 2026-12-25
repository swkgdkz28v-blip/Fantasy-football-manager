import httpx
import asyncio
from services.cache import *

BASE_URL = "https://api.sleeper.app/v1"
PROJ_URL = "https://api.sleeper.app/projections/nfl"
STATS_URL = "https://api.sleeper.app/stats/nfl"

# One shared connection pool to Sleeper (reused connections instead of a new TLS handshake per request),
# a cap on how many requests run at once (so ~100 leagues are fetched in parallel without hammering Sleeper),
# and de-duplication: if two screens ask for the same URL at the same moment, it's fetched once.
_client: httpx.AsyncClient | None = None
_sem: asyncio.Semaphore | None = None
_inflight: dict = {}
MAX_PARALLEL = 12
# Sleeper asks apps to stay under 1,000 calls a minute or risk an IP block. Keep a margin: at most 900 in any
# rolling 60 seconds. A normal Today load is well under that; only rapid repeated refreshes would ever wait here.
PER_MINUTE = 900
_stamps: list = []

async def _rate_gate():
    import time
    while True:
        now = time.monotonic()
        while _stamps and now - _stamps[0] > 60:
            _stamps.pop(0)
        if len(_stamps) < PER_MINUTE:
            _stamps.append(now)
            return
        await asyncio.sleep(min(1.0, 60 - (now - _stamps[0]) + 0.05))

def _pool():
    global _client, _sem
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(timeout=30, limits=httpx.Limits(max_connections=MAX_PARALLEL + 4, max_keepalive_connections=MAX_PARALLEL + 4))
    if _sem is None:
        _sem = asyncio.Semaphore(MAX_PARALLEL)
    return _client, _sem

async def _http_get(url: str):
    client, sem = _pool()
    async with sem:
        await _rate_gate()
        r = await client.get(url)
        r.raise_for_status()
        return r.json()

async def _get(url: str) -> dict | list:
    fut = _inflight.get(url)
    if fut is not None:
        return await asyncio.shield(fut)
    fut = asyncio.ensure_future(_http_get(url))
    _inflight[url] = fut
    try:
        return await fut
    finally:
        _inflight.pop(url, None)

# ── USER ──────────────────────────────────────────────────────────────────────

async def get_user(username: str) -> dict:
    return await _get(f"{BASE_URL}/user/{username}")

# ── NFL STATE ─────────────────────────────────────────────────────────────────

async def get_nfl_state() -> dict:
    cached = get_cached(nfl_state_cache, "state")
    if cached is not None:
        return cached
    data = await _get(f"{BASE_URL}/state/nfl")
    return set_cached(nfl_state_cache, "state", data)

# ── PLAYERS ───────────────────────────────────────────────────────────────────

async def get_players() -> dict:
    cached = get_cached(players_cache, "players")
    if cached is not None:
        return cached
    data = await _get(f"{BASE_URL}/players/nfl")
    _normalize_positions(data)
    return set_cached(players_cache, "players", data)

# Sleeper mixes NFL positions (DE, CB, OLB…) with fantasy positions (DL, DB, LB). Lineup slots use the
# fantasy ones, so normalise once: `position` = primary fantasy position, `fantasy_positions` = every
# position the player is eligible for (e.g. an edge rusher listed DL + LB). Original kept in nfl_position.
IDP_POS_MAP = {"DE": "DL", "DT": "DL", "NT": "DL", "EDGE": "DL",
               "CB": "DB", "S": "DB", "SS": "DB", "FS": "DB",
               "OLB": "LB", "ILB": "LB", "MLB": "LB"}

def _normalize_positions(players: dict):
    for p in players.values():
        if not isinstance(p, dict):
            continue
        raw = p.get("position")
        pos = IDP_POS_MAP.get(raw, raw)
        fps = [IDP_POS_MAP.get(x, x) for x in (p.get("fantasy_positions") or []) if x]
        if pos and pos not in fps:
            fps.insert(0, pos)
        p["nfl_position"] = raw
        p["position"] = pos
        p["fantasy_positions"] = list(dict.fromkeys(fps))

# ── LEAGUES ───────────────────────────────────────────────────────────────────

async def get_leagues(user_id: str, season: str) -> list:
    key = f"{user_id}/{season}"
    cached = get_cached(leagues_cache, key)
    if cached is not None:
        return cached
    try:
        data = await _get(f"{BASE_URL}/user/{user_id}/leagues/nfl/{season}")
    except Exception:
        data = []
    return set_cached(leagues_cache, key, data if isinstance(data, list) else [])

# ── ROSTERS ───────────────────────────────────────────────────────────────────

async def get_rosters(league_id: str) -> list:
    cached = get_cached(rosters_cache, league_id)
    if cached is not None:
        return cached
    try:
        data = await _get(f"{BASE_URL}/league/{league_id}/rosters")
    except Exception:
        data = []
    result = data if isinstance(data, list) else []
    # Ensure every roster has a players list
    for r in result:
        if r.get("players") is None:
            r["players"] = []
    return set_cached(rosters_cache, league_id, result)

# ── LEAGUE USERS ──────────────────────────────────────────────────────────────

async def get_league_users(league_id: str) -> list:
    cached = get_cached(league_users_cache, league_id)
    if cached is not None:
        return cached
    try:
        data = await _get(f"{BASE_URL}/league/{league_id}/users")
    except Exception:
        data = []
    result = data if isinstance(data, list) else []
    return set_cached(league_users_cache, league_id, result)

# ── MATCHUPS ──────────────────────────────────────────────────────────────────

async def get_matchups(league_id: str, week: int) -> list:
    key = f"{league_id}/{week}"
    cached = get_cached(matchups_cache, key)
    if cached is not None:
        return cached
    try:
        data = await _get(f"{BASE_URL}/league/{league_id}/matchups/{week}")
    except Exception:
        return []
    return set_cached(matchups_cache, key, data or [])

# ── TRADED PICKS ──────────────────────────────────────────────────────────────

async def get_traded_picks(league_id: str) -> list:
    try:
        return await _get(f"{BASE_URL}/league/{league_id}/traded_picks")
    except Exception:
        return []

# ── PLAYOFF BRACKETS ──────────────────────────────────────────────────────────

async def get_bracket(league_id: str, kind: str = "winners") -> list:
    """Sleeper playoff bracket rows {r, m, t1, t2, w, l, p?, t1_from?, t2_from?}; [] before it exists."""
    key = f"{league_id}/{kind}"
    cached = get_cached(bracket_cache, key)
    if cached is not None:
        return cached
    try:
        data = await _get(f"{BASE_URL}/league/{league_id}/{kind}_bracket")
        data = data if isinstance(data, list) else []
    except Exception:
        return []
    return set_cached(bracket_cache, key, data)

# ── DRAFTS ────────────────────────────────────────────────────────────────────

async def get_drafts(league_id: str) -> list:
    try:
        return await _get(f"{BASE_URL}/league/{league_id}/drafts")
    except Exception:
        return []

async def get_draft(draft_id: str) -> dict:
    return await _get(f"{BASE_URL}/draft/{draft_id}")

async def get_draft_picks(draft_id: str) -> list:
    try:
        return await _get(f"{BASE_URL}/draft/{draft_id}/picks")
    except Exception:
        return []

async def get_draft_traded_picks(draft_id: str) -> list:
    try:
        return await _get(f"{BASE_URL}/draft/{draft_id}/traded_picks")
    except Exception:
        return []

# ── PROJECTIONS ───────────────────────────────────────────────────────────────

async def get_projections(season: str, week: int) -> list:
    key = f"{season}/{week}"
    cached = get_cached(projections_cache, key)
    if cached is not None:
        return cached
    try:
        data = await _get(
            f"{PROJ_URL}/{season}/{week}?season_type=regular"
            "&position[]=QB&position[]=RB&position[]=WR&position[]=TE&position[]=K&position[]=DEF"
            "&position[]=DL&position[]=LB&position[]=DB"
        )
        return set_cached(projections_cache, key, data or [])
    except Exception:
        return []

# ── STATS ─────────────────────────────────────────────────────────────────────

async def get_stats(season: str, week: int) -> list:
    key = f"{season}/{week}"
    cached = get_cached(stats_cache, key)
    if cached is not None:
        return cached
    try:
        data = await _get(f"{STATS_URL}/{season}/{week}?season_type=regular")
        return set_cached(stats_cache, key, data or [])
    except Exception:
        return []

# ── NFL SCHEDULE / GAME STATUS ───────────────────────────────────────────────

async def get_schedule(season: str, week: int) -> list:
    """Games for one week: [{week, home, away, status, date, game_id}].
    status is 'pre_game' | 'in_game' | 'complete'. Empty list if the feed is unavailable."""
    key = f"{season}"
    cached = get_cached(schedule_cache, key)
    if cached is None:
        try:
            data = await _get(f"https://api.sleeper.app/schedule/nfl/regular/{season}")
            cached = data if isinstance(data, list) else []
        except Exception:
            cached = []
        set_cached(schedule_cache, key, cached)
    return [g for g in cached if str(g.get("week")) == str(week)]

# ── LIVE GAME CLOCK (ESPN public scoreboard) ───────────────────────────────────

ESPN_TO_SLEEPER = {"WSH": "WAS", "JAC": "JAX", "LA": "LAR"}

async def get_game_clock() -> dict:
    """{team: {'state': 'pre'|'in'|'post', 'played': 0..1}} for today's NFL games, from ESPN's public scoreboard.
    'played' = share of regulation elapsed (period + clock). Empty dict if ESPN can't be reached."""
    cached = get_cached(clock_cache, "now")
    if cached is not None:
        return cached
    out = {}
    try:
        data = await _get("https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard")
        # which week the scoreboard is on (it can still show last week's finals on Mon/Tue)
        wk = (data.get("week") or {}).get("number")
        stype = (data.get("season") or {}).get("type")
        out["_week"] = int(wk) if wk and stype in (2, None) else None
        for ev in data.get("events", []) or []:
            comp = (ev.get("competitions") or [{}])[0]
            stt = comp.get("status") or ev.get("status") or {}
            state = ((stt.get("type") or {}).get("state") or "").lower()
            period = int(stt.get("period") or 0)
            clock = float(stt.get("clock") or 0)            # seconds left in the period
            if state == "post":
                played = 1.0
            elif state == "in" and period >= 1:
                played = 0.98 if period > 4 else min(((period - 1) * 900 + max(900 - clock, 0)) / 3600.0, 0.99)
            else:
                played = 0.0
            for c in comp.get("competitors") or []:
                ab = ((c.get("team") or {}).get("abbreviation") or "").upper()
                if ab:
                    out[ESPN_TO_SLEEPER.get(ab, ab)] = {"state": state, "played": round(played, 3),
                                                        "period": period, "clock": stt.get("displayClock"),
                                                        "kickoff": ev.get("date")}
    except Exception:
        out = {}
    return set_cached(clock_cache, "now", out)

# ── TRENDING ──────────────────────────────────────────────────────────────────

async def get_trending(kind: str = "add", hours: int = 24, limit: int = 50) -> list:
    """Sleeper's public trending list: [{player_id, count}]. kind = 'add' | 'drop'."""
    key = f"{kind}/{hours}/{limit}"
    cached = get_cached(trending_cache, key)
    if cached is not None:
        return cached
    try:
        data = await _get(f"{BASE_URL}/players/nfl/trending/{kind}?lookback_hours={hours}&limit={limit}")
    except Exception:
        data = []
    return set_cached(trending_cache, key, data if isinstance(data, list) else [])

# ── TRANSACTIONS ──────────────────────────────────────────────────────────────

async def get_transactions(league_id: str, week: int) -> list:
    key = f"{league_id}/{week}"
    cached = get_cached(transactions_cache, key)
    if cached is not None:
        return cached
    try:
        data = await _get(f"{BASE_URL}/league/{league_id}/transactions/{week}")
        data = data if isinstance(data, list) else []
    except Exception:
        return []
    return set_cached(transactions_cache, key, data)

# ── HELPERS ───────────────────────────────────────────────────────────────────

# Many leagues share the same scoring, and every screen scores the same projections again, so results are
# remembered per (projection list, scoring). The projection list is the cached object, so a new download
# (new object) gets fresh results. Callers only read the returned dict.
_proj_memo: dict = {}

def scoring_key(ss: dict) -> tuple:
    return tuple(sorted((k, v) for k, v in (ss or {}).items() if isinstance(v, (int, float))))

def build_proj_map(proj_array: list, scoring_settings: dict) -> dict:
    key = (id(proj_array), scoring_key(scoring_settings))
    hit = _proj_memo.get(key)
    if hit is not None and hit[0] is proj_array:
        return hit[1]
    if len(_proj_memo) > 400:
        _proj_memo.clear()
    result = _build_proj_map(proj_array, scoring_settings)
    _proj_memo[key] = (proj_array, result)
    return result

def _build_proj_map(proj_array: list, scoring_settings: dict) -> dict:
    """Build player_id → projected pts map for a specific league's scoring."""
    proj_map = {}
    for entry in proj_array:
        pid = entry.get("player_id")
        if not pid:
            continue
        stats = entry.get("stats") or {}
        pts = 0.0
        for stat, val in stats.items():
            if stat in scoring_settings:
                pts += scoring_settings[stat] * val
        if pts == 0:
            rec = scoring_settings.get("rec", 0)
            if rec >= 1:
                pts = stats.get("pts_ppr", 0)
            elif rec >= 0.5:
                pts = stats.get("pts_half_ppr", 0)
            else:
                pts = stats.get("pts_std", 0)
        proj_map[str(pid)] = round(pts, 2)
    return proj_map

def build_stats_map(stats_array: list) -> dict:
    """Build player_id → stats dict from the week stats array."""
    stats_map = {}
    for entry in stats_array:
        pid = entry.get("player_id")
        if pid:
            stats_map[str(pid)] = entry.get("stats") or {}
    return stats_map

async def warm_leagues(leagues: list, week: int):
    """Fetch every league's rosters, users, this week's matchups (and brackets in the playoffs) at once (capped by MAX_PARALLEL),
    so the per-league loops in the analysis screens read them from cache instead of waiting one by one."""
    jobs = []
    for lg in leagues:
        lid = lg.get("league_id")
        if not lid:
            continue
        jobs += [get_rosters(lid), get_league_users(lid), get_matchups(lid, week)]
        pws = int((lg.get("settings") or {}).get("playoff_week_start") or 0)
        if pws and week >= pws:                    # playoff weeks: most screens read the brackets too
            jobs += [get_bracket(lid, "winners"), get_bracket(lid, "losers")]
    if jobs:
        await asyncio.gather(*jobs, return_exceptions=True)

async def get_user_context(username: str, warm: bool = True) -> tuple[dict, dict, str, int, list, dict]:
    """
    Fetch all common context in parallel:
    Returns: (user, nfl_state, season, current_week, leagues, players_db)
    warm=True also pre-fetches every league's rosters / users / this week's matchups in parallel.
    """
    user, nfl_state = await asyncio.gather(
        get_user(username),
        get_nfl_state()
    )
    season = nfl_state.get("season", "2025")
    current_week = nfl_state.get("week", 1) or 1
    user_id = user["user_id"]

    leagues, players_db = await asyncio.gather(
        get_leagues(user_id, season),
        get_players()
    )
    if warm:
        await warm_leagues(leagues, current_week)
    return user, nfl_state, season, current_week, leagues, players_db


# ── GAME-DAY WEATHER (Weather Watch) ─────────────────────────────────────────
from cachetools import TTLCache as _TTL
_kickoff_cache = _TTL(maxsize=8, ttl=900)
_weather_cache = _TTL(maxsize=64, ttl=1800)

# home stadium per team: (lat, lon, roof) — roof 'open' | 'dome' | 'retractable' (retractable is treated as covered)
STADIUMS = {
    "ARI": (33.5276, -112.2626, "retractable"), "ATL": (33.7554, -84.4008, "retractable"), "BAL": (39.2780, -76.6227, "open"),
    "BUF": (42.7738, -78.7870, "open"), "CAR": (35.2258, -80.8528, "open"), "CHI": (41.8623, -87.6167, "open"),
    "CIN": (39.0955, -84.5161, "open"), "CLE": (41.5061, -81.6995, "open"), "DAL": (32.7473, -97.0945, "retractable"),
    "DEN": (39.7439, -105.0201, "open"), "DET": (42.3400, -83.0456, "dome"), "GB": (44.5013, -88.0622, "open"),
    "HOU": (29.6847, -95.4107, "retractable"), "IND": (39.7601, -86.1639, "retractable"), "JAX": (30.3239, -81.6373, "open"),
    "KC": (39.0489, -94.4839, "open"), "LV": (36.0909, -115.1833, "dome"), "LAC": (33.9535, -118.3392, "dome"),
    "LAR": (33.9535, -118.3392, "dome"), "MIA": (25.9580, -80.2389, "open"), "MIN": (44.9737, -93.2577, "dome"),
    "NE": (42.0909, -71.2643, "open"), "NO": (29.9511, -90.0812, "dome"), "NYG": (40.8135, -74.0745, "open"),
    "NYJ": (40.8135, -74.0745, "open"), "PHI": (39.9008, -75.1675, "open"), "PIT": (40.4468, -80.0158, "open"),
    "SF": (37.4030, -121.9700, "open"), "SEA": (47.5952, -122.3316, "open"), "TB": (27.9759, -82.5033, "open"),
    "TEN": (36.1665, -86.7713, "open"), "WAS": (38.9077, -76.8645, "open"),
}


async def get_kickoffs(season: str, week: int) -> dict:
    """{team: {'kickoff': ISO UTC, 'indoor': bool|None, 'venue': str, 'home': team, 'away': team}} for one week,
    from ESPN's public scoreboard. Empty dict if ESPN can't be reached."""
    key = f"{season}-{week}"
    cached = get_cached(_kickoff_cache, key)
    if cached is not None:
        return cached
    out = {}
    try:
        data = await _get(f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?seasontype=2&week={int(week)}&dates={season}")
        for ev in (data or {}).get("events") or []:
            comp = (ev.get("competitions") or [{}])[0]
            venue = comp.get("venue") or {}
            teams = {}
            for c in comp.get("competitors") or []:
                ab = ((c.get("team") or {}).get("abbreviation") or "").upper()
                teams[c.get("homeAway")] = ESPN_TO_SLEEPER.get(ab, ab)
            wxe = ev.get("weather") or comp.get("weather") or {}
            info = {"kickoff": ev.get("date") or comp.get("date"), "indoor": venue.get("indoor"),
                    "conditions": wxe.get("displayValue") or wxe.get("conditions") or "",
                    "venue": venue.get("fullName") or "", "home": teams.get("home"), "away": teams.get("away"),
                    "neutral": bool(comp.get("neutralSite"))}
            for t in teams.values():
                if t:
                    out[t] = info
    except Exception:
        out = {}
    set_cached(_kickoff_cache, key, out)
    return out


async def get_weather(lat: float, lon: float, start_date: str, end_date: str) -> dict:
    """Hourly forecast from Open-Meteo (free, no key): wind/gusts in mph, rain/snow in inches, temp in °F, UTC times."""
    key = f"{lat:.3f},{lon:.3f},{start_date},{end_date}"
    cached = get_cached(_weather_cache, key)
    if cached is not None:
        return cached
    try:
        data = await _get("https://api.open-meteo.com/v1/forecast"
                          f"?latitude={lat}&longitude={lon}&hourly=temperature_2m,rain,showers,snowfall,precipitation,"
                          "weather_code,wind_speed_10m,wind_gusts_10m&wind_speed_unit=mph&precipitation_unit=inch"
                          f"&temperature_unit=fahrenheit&timezone=UTC&start_date={start_date}&end_date={end_date}")
        out = (data or {}).get("hourly") or {}
    except Exception:
        out = {}
    set_cached(_weather_cache, key, out)
    return out


_wx_hist_cache = _TTL(maxsize=64, ttl=43200)

async def get_weather_history(lat: float, lon: float, start_date: str, end_date: str) -> dict:
    """Actual hourly weather for past dates (Open-Meteo historical-forecast API, free, no key; same fields and units
    as get_weather). One call can cover a whole season for one stadium."""
    key = f"{lat:.3f},{lon:.3f},{start_date},{end_date}"
    cached = get_cached(_wx_hist_cache, key)
    if cached is not None:
        return cached
    params = (f"?latitude={lat}&longitude={lon}&hourly=temperature_2m,rain,showers,snowfall,precipitation,"
              "weather_code,wind_speed_10m,wind_gusts_10m&wind_speed_unit=mph&precipitation_unit=inch"
              f"&temperature_unit=fahrenheit&timezone=UTC&start_date={start_date}&end_date={end_date}")
    out = {}
    for base in ("https://historical-forecast-api.open-meteo.com/v1/forecast", "https://archive-api.open-meteo.com/v1/archive"):
        try:
            out = (await _get(base + params) or {}).get("hourly") or {}
            if out.get("time"):
                break
        except Exception:
            out = {}
    set_cached(_wx_hist_cache, key, out)
    return out
