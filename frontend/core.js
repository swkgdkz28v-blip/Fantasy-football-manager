/* Fantasy Manager — core.js
   Loaded first. Holds: React shortcuts, API, shared result components, the feature registry,
   and the app shell (tabs, lists, feature screens, settings). Tab files (tabs/*.js) register their
   features with FF.tab(...) and are loaded after this file. */

const { useState, useEffect, useCallback, useRef } = React;
const e = React.createElement;
const APP_VERSION = 'v' + ((document.querySelector('meta[name=app-version]') || {}).content || '?');   // set in index.html

// ── STORAGE (never throws — private mode / blocked storage just means no memory) ─
const store = {
  get(k, d) { try { const v = localStorage.getItem('ff.' + k); return v == null ? d : JSON.parse(v); } catch (_) { return d; } },
  set(k, v) { try { localStorage.setItem('ff.' + k, JSON.stringify(v)); } catch (_) {} },
};

// ── API ───────────────────────────────────────────────────────────────────────
const API = {
  async req(method, path, body) {
    const r = await fetch(`/api${path}`, {
      method, headers: { 'Content-Type': 'application/json' },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!r.ok) { let d = ''; try { d = (await r.json()).detail || ''; } catch (_) {} throw new Error(d || `Server error ${r.status}`); }
    return r.json();
  },
  post(path, body) { return this.req('POST', path, body); },
  get(path) { return this.req('GET', path); },
};

// ── SHARED RESULT COMPONENTS (used by the feature screens in tabs/*.js) ──────
// ── HELPERS ───────────────────────────────────────────────────────────────────
const POS_CLASS = pos => ({ QB:'pos-QB', RB:'pos-RB', WR:'pos-WR', TE:'pos-TE', K:'pos-K', DEF:'pos-DEF', DL:'pos-DL', LB:'pos-LB', DB:'pos-DB' }[pos] || '');

const POS_COLORS = { QB:'var(--accent4)', RB:'var(--accent)', WR:'var(--purple)', TE:'var(--accent3)', K:'var(--accent2)', DEF:'var(--text3)' };

function PosBadge({ pos }) {
  return e('span', { className: `pos ${POS_CLASS(pos)}` }, pos);
}

function Tag({ color, children }) {
  return e('span', { className: `tag tag-${color}` }, children);
}

function Card({ children, style, borderColor }) {
  return e('div', {
    className: 'card',
    style: { ...(borderColor ? { borderLeft: `3px solid ${borderColor}` } : {}), ...style }
  }, children);
}

function StatTile({ value, label, color }) {
  return e('div', { className: 'stat-tile' },
    e('div', { className: 'val', style: { color: color || 'var(--text)' } }, value),
    e('div', { className: 'lbl' }, label)
  );
}

function BarRow({ label, score, color, maxScore = 5 }) {
  return e('div', { className: 'bar-row' },
    e('span', { className: 'bar-label' }, label),
    e('div', { className: 'bar-track' },
      e('div', { className: 'bar-fill', style: { width: `${(score / maxScore) * 100}%`, background: color } })
    ),
    e('span', { className: 'bar-score', style: { color } }, score)
  );
}

function PlayerRow({ player, showYtd }) {
  const ptColor = player.pts >= 20 ? 'var(--accent)' : player.pts >= 10 ? 'var(--text2)' : 'var(--accent2)';
  return e('div', { className: 'player-row' },
    e(PosBadge, { pos: player.position }),
    e('span', { className: 'player-name' }, player.name),
    e('span', { className: 'player-team' }, player.team),
    player.injury_status && e(Tag, { color: 'red' }, player.injury_status.toUpperCase()),
    e('span', { className: 'player-pts', style: { color: ptColor } },
      showYtd && player.ytd_avg ? `${player.pts}/${player.ytd_avg}` : player.pts
    )
  );
}

function Loading({ message }) {
  return e('div', { className: 'loading' },
    e('div', { className: 'spinner' }),
    e('div', { className: 'loading-msg' }, message || 'Loading…')
  );
}

function Alert({ type, title, children }) {
  return e('div', { className: `alert alert-${type || 'info'}` },
    title && e('h3', null, title),
    children
  );
}

// Renders lineup moves from the backend as stacked, phone-readable rows.
// ptsKey = main number; subKey = season average (shown with ±sd and GP when present).
function MovesList({ moves, ptsKey = 'pts', subKey, title = '🔄 Moves To Make', verb }) {
  if (!moves?.length) return null;
  const v = verb || { start: 'START', move: 'MOVE', bench: 'BENCH' };
  const STYLE = {
    start: { bg: 'rgba(0,229,160,0.06)',  border: 'rgba(0,229,160,0.35)',  color: 'var(--accent)',  icon: '▲' },
    move:  { bg: 'rgba(92,158,255,0.06)', border: 'rgba(92,158,255,0.35)', color: 'var(--accent4)', icon: '↔' },
    bench: { bg: 'rgba(255,92,92,0.06)',  border: 'rgba(255,92,92,0.35)',  color: 'var(--accent2)', icon: '▼' },
  };
  const stat = (label, value, color) => e('div', { style: { display: 'flex', flexDirection: 'column', minWidth: 54 } },
    e('span', { style: { fontSize: 10, color: 'var(--text3)', textTransform: 'uppercase', letterSpacing: 0.5 } }, label),
    e('span', { style: { fontSize: 15, fontWeight: 700, color: color || 'var(--text)' } }, value));
  return e('div', { style: { marginBottom: 12 } },
    e('div', { style: { fontSize: 11, textTransform: 'uppercase', letterSpacing: 1, color: 'var(--accent3)', marginBottom: 6 } }, title),
    moves.map((m, i) => {
      const st = STYLE[m.type] || STYLE.move;
      const p = m.player;
      const where = m.type === 'start' ? `into ${m.to_slot}` : m.type === 'move' ? `${m.from_slot} → ${m.to_slot}` : `out of ${m.from_slot}`;
      const main = p[ptsKey] ?? p.pts;
      const hasAvg = subKey && p[subKey] != null && p.gp > 0;
      return e('div', { key: i, style: { padding: '10px 12px', background: st.bg, border: `1px solid ${st.border}`, borderRadius: 10, marginBottom: 6 } },
        // line 1: action + player
        e('div', { style: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 } },
          e('span', { style: { fontSize: 11, fontWeight: 800, color: st.color, padding: '2px 7px', border: `1px solid ${st.color}`, borderRadius: 5, whiteSpace: 'nowrap' } }, `${st.icon} ${v[m.type]}`),
          e(PosBadge, { pos: p.position }),
          e('span', { style: { fontSize: 15, fontWeight: 700, flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, p.name)
        ),
        // line 2: team + slot route
        e('div', { style: { fontSize: 12, color: 'var(--text2)', marginBottom: hasAvg || main != null ? 8 : 0 } }, `${p.team || 'FA'} · ${where}`),
        // line 3: numbers, spaced out
        e('div', { style: { display: 'flex', gap: 18, flexWrap: 'wrap' } },
          main != null && stat(subKey ? 'Proj' : 'Pts', main, st.color),
          hasAvg && stat('Avg', `${p[subKey]}${p.std != null ? ` ±${p.std}` : ''}`),
          hasAvg && stat('Games', p.gp),
          subKey && p.gp === 0 && stat('Games', '0'),
          subKey && p.mult == null && p.blended != null && hasAvg && stat('Floor', p.blended, 'var(--accent3)'),
          // matchup-aware screens (Upgrade Recs): floor, matchup multiplier, and the adjusted value used for ranking
          p.mult != null && hasAvg && stat('Floor', p.floor),
          p.mult != null && stat('Matchup', `×${p.mult.toFixed(2)}${p.matchup === 'good' ? ' 🟢' : p.matchup === 'bad' ? ' 🔴' : ''}`,
            p.matchup === 'good' ? 'var(--accent)' : p.matchup === 'bad' ? 'var(--accent2)' : 'var(--text2)'),
          p.mult != null && stat('Adj', p.blended, 'var(--accent3)')
        )
      );
    })
  );
}

// ── shared small helpers for the offseason/portfolio views ───────────────────
const secTitle = (text, color) => e('div', { style: { fontSize: 11, textTransform: 'uppercase', letterSpacing: 1, color: color || 'var(--text3)', marginBottom: 8 } }, text);

const lineRow = (key, left, right, rightColor) => e('div', { key, style: { display: 'flex', justifyContent: 'space-between', gap: 8, fontSize: 12, padding: '6px 0', borderBottom: '1px solid var(--border)' } },
  e('span', { style: { flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, left),
  e('span', { style: { whiteSpace: 'nowrap', fontWeight: 700, color: rightColor || 'var(--text2)' } }, right));

function GenericView({ data, title }) {
  return e('pre', { style: { fontSize: 11, color: 'var(--text2)', overflow: 'auto', whiteSpace: 'pre-wrap' } }, JSON.stringify(data, null, 2));
}


// ── FEATURE REGISTRY ──────────────────────────────────────────────────────────
// Each tab file calls FF.tab({ id, label, icon, groups: [{ label, features: [...] }] }).
// A feature: { id, title, sub, icon, tint, endpoint, view, viewProps?, needs?: 'league'|'player', badge?: data => {n, color} }
const FF = {
  tabs: [],
  tab(def) { this.tabs.push(def); },
  feature(id) {
    for (const t of this.tabs) for (const g of t.groups) for (const f of g.features) if (f.id === id) return { ...f, tabId: t.id };
    return null;
  },
};
const TAB_ORDER = ['today', 'lineups', 'roster', 'dynasty', 'draft', 'leagues'];
// Badge helper for tab files: count → coloured pill on the list row (only after the feature has run this session)
const cnt = (n, color) => n == null ? null : (n === 0 ? { n: '✓', color: 'green' } : { n, color });


const NEEDS = {
  league: { field: 'league_name', label: 'Which league?', placeholder: 'League name (full or partial)' },
  player: { field: 'player_name', label: 'Which player?', placeholder: 'e.g. Bijan Robinson' },
};
const resultKey = (f, week, input) => `${f.id}|${week}|${(input || '').trim().toLowerCase()}`;

// ── NFL OPPONENTS ON PLAYER CARDS ─────────────────────────────────────────────
// After a result loads, every NFL player/defense in it gets its opponent for that week added to its team,
// e.g. "DET" → "DET @ GB" / "DET vs GB" / "DET · BYE". Fantasy-team names are never touched
// (only objects with a name + an NFL position + an NFL team abbreviation are changed).
const NFL_POS = new Set(['QB', 'RB', 'WR', 'TE', 'K', 'DEF', 'DL', 'LB', 'DB']);
const NFL_TEAMS = new Set(['ARI','ATL','BAL','BUF','CAR','CHI','CIN','CLE','DAL','DEN','DET','GB','HOU','IND','JAX','KC','LV','LAC','LAR','MIA','MIN','NE','NO','NYG','NYJ','PHI','PIT','SEA','SF','TB','TEN','WAS']);
const _schedCache = {};
async function scheduleFor(username, week) {
  if (!_schedCache[week]) _schedCache[week] = API.post('/schedule', { username, week }).catch(() => { delete _schedCache[week]; return null; });
  return _schedCache[week];
}
function withOpponent(team, sched) {
  const g = sched.teams[team];
  return g ? `${team} ${g.home ? 'vs' : '@'} ${g.opp}` : `${team} · BYE`;
}
function addOpponents(node, sched, seen = new Set()) {
  if (!sched || !sched.has_schedule || node == null || typeof node !== 'object' || seen.has(node)) return node;
  seen.add(node);
  if (Array.isArray(node)) { node.forEach(x => addOpponents(x, sched, seen)); return node; }
  if (typeof node.team === 'string' && NFL_TEAMS.has(node.team) && NFL_POS.has(node.position) && (node.name || node.first_name)) {
    node.nfl_team = node.team;
    node.opp = sched.teams[node.team] ? sched.teams[node.team].opp : 'BYE';
    node.team = withOpponent(node.team, sched);
  }
  Object.values(node).forEach(v => { if (v && typeof v === 'object') addOpponents(v, sched, seen); });
  return node;
}

// ── SMALL SHELL PIECES ────────────────────────────────────────────────────────
function Avatar({ me, username, onClick }) {
  const initials = ((me && me.display_name) || username || '?').slice(0, 2).toUpperCase();
  return e('div', { className: 'avatar', onClick, role: 'button', 'aria-label': 'Settings' },
    me && me.avatar ? e('img', { src: `https://sleepercdn.com/avatars/thumbs/${me.avatar}`, alt: '' }) : initials);
}

function FeatureRow({ f, badge, onOpen }) {
  return e('button', { className: 'row', onClick: () => onOpen(f) },
    e('div', { className: `row-icon tint-${f.tint || 'blue'}` }, f.icon),
    e('div', { className: 'row-text' },
      e('span', { className: 'row-title' }, f.title),
      f.sub && e('span', { className: 'row-sub' }, f.sub)),
    badge && badge.n != null && e('span', { className: `row-badge badge-${badge.color || 'gray'}` }, badge.n),
    e('span', { className: 'row-chev' }, '›'));
}

function Sheet({ onClose, children }) {
  return e('div', { className: 'sheet-backdrop', onClick: onClose },
    e('div', { className: 'sheet', onClick: ev => ev.stopPropagation() }, e('div', { className: 'sheet-grip' }), children));
}

function WeekSheet({ week, currentWeek, onPick, onClose }) {
  return e(Sheet, { onClose },
    e('div', { className: 'sheet-title' }, 'Week'),
    e('div', { className: 'week-grid' },
      Array.from({ length: 18 }, (_, i) => i + 1).map(w => e('button', {
        key: w, className: `week-cell${w === week ? ' on' : ''}${w === currentWeek ? ' now' : ''}`,
        onClick: () => { onPick(w); onClose(); },
      }, w))),
    e('div', { className: 'sheet-note' }, `Blue outline = this week (${currentWeek}). Every feature uses the week you pick here.`));
}

// ── LEAGUE ACTIONS: open the league in Sleeper + a "done" check (saved on this device) ──
const sleeperUrl = id => `https://sleeper.com/leagues/${id}/team`;
// Sleeper's app link. Sleeper doesn't publish its app link format, so Settings has a tester:
// tap each candidate, then "Use" the one that lands on your team. The choice is saved on this device.
const SLEEPER_APP_LINKS = ['sleeper://leagues/{id}/team', 'sleeper://leagues/{id}', 'sleeper://league/{id}', 'sleeper://league/{id}/team',
  'sleeper:///leagues/{id}/team', 'sleeper:///leagues/{id}', 'sleeper://sleeper.com/leagues/{id}/team', 'sleeper://app/leagues/{id}/team'];
const sleeperAppUrl = (id, pat) => (pat || store.get('sleeper.appLink', SLEEPER_APP_LINKS[0])).replace('{id}', id);
// done/ignore marks are per screen and per week (or per day when a screen has no week), so they reset on their own.
// Each mark saves what the screen was recommending when it was tapped (sigOf(row) → list of strings).
// On a rerun, if the recommendation has anything new in it, the league reopens as "changed".
// Items that went away (because you made the change) don't reopen it.
//   Done    = I made the changes.   Ignore = I saw them and I'm not making them now.
function useDone(screen, week, sigOf) {
  const key = `done.${(store.get('username', '') || 'me').toLowerCase()}.${screen}.${week || new Date().toISOString().slice(0, 10)}`;
  // stored as { leagueId: { k: 'done'|'ignore', s: [items] } }; older saves were a list of ids or { id: [items] }
  const norm = v => (v && !Array.isArray(v) && typeof v === 'object') ? v : { k: 'done', s: Array.isArray(v) ? v : null };
  const load = () => { const v = store.get(key, {});
    const o = Array.isArray(v) ? Object.fromEntries(v.map(id => [id, null])) : (v || {});
    return Object.fromEntries(Object.entries(o).map(([id, x]) => [id, norm(x)])); };
  const [marks, setMarks] = useState(load);
  const [open, setOpen] = useState(() => new Set());   // marked leagues you've tapped open again (not saved)
  // filter: all | todo | done | ignore — remembered per screen (older "Hide done" = To do)
  const loadView = () => store.get(`${key}.view`, store.get(`${key}.hide`, false) ? 'todo' : 'all');
  const [view, setViewS] = useState(loadView);
  useEffect(() => { setMarks(load()); setViewS(loadView()); }, [key]);
  const save = m => { setMarks(m); store.set(key, m); };
  const idOf = r => r.league_id || r.league;
  const sig = r => { try { return [...new Set((sigOf ? sigOf(r) : []).map(String))].sort(); } catch (_) { return []; } };
  // 'open' | 'done' | 'ignore' | 'changed'
  const state = r => {
    const m = marks[idOf(r)];
    if (!m) return 'open';
    if (m.s != null && sig(r).some(x => !m.s.includes(x))) return 'changed';
    return m.k === 'ignore' ? 'ignore' : 'done';
  };
  const set = (r, k) => { const id = idOf(r); const m = { ...marks };
    if (state(r) === k) delete m[id]; else m[id] = { k, s: sig(r) };   // tap again to undo; otherwise (re)mark with today's recommendation
    if (open.has(id)) { const n = new Set(open); n.delete(id); setOpen(n); }
    save(m); };
  const flip = r => { const n = new Set(open); const id = idOf(r); n.has(id) ? n.delete(id) : n.add(id); setOpen(n); };
  return {
    state, expanded: r => open.has(idOf(r)), expand: flip,
    collapsed: r => ['done', 'ignore'].includes(state(r)) && !open.has(idOf(r)),
    isDone: r => ['done', 'ignore'].includes(state(r)), changed: r => state(r) === 'changed',
    toggle: r => set(r, 'done'), ignore: r => set(r, 'ignore'),
    reopen: r => { const m = { ...marks }; delete m[idOf(r)]; save(m); },
    view, setView: v => { setViewS(v); store.set(`${key}.view`, v); },
    show: r => { const st = state(r); return view === 'all' || (view === 'todo' ? (st === 'open' || st === 'changed') : st === view); },
    countIn: rows => rows.filter(r => state(r) === 'done').length,
    countIgnored: rows => rows.filter(r => state(r) === 'ignore').length, clear: () => save({}),
  };
}
// shown at the top of a card that was marked done/ignored but now has new recommendations
const ChangedNote = () => e('div', { style: { fontSize: 12, fontWeight: 800, color: 'var(--accent3)', background: 'rgba(255,170,0,0.08)',
  border: '1px solid var(--accent3)', borderRadius: 8, padding: '6px 10px', marginBottom: 8 } }, '⚠ New changes since you marked this');
function LeagueActions({ leagueId, D, r, done, onToggle, onIgnore }) {
  const st = D && r ? D.state(r) : (done ? 'done' : 'open');
  const isD = st === 'done', isI = st === 'ignore';
  const tog = D && r ? () => D.toggle(r) : onToggle, ign = D && r ? () => D.ignore(r) : onIgnore;
  return e('div', { style: { display: 'flex', gap: 6, marginTop: 8, marginBottom: 8, paddingTop: 8, borderTop: '1px solid var(--border)' } },
    e('button', { onClick: tog, style: { flex: 1, padding: '8px 4px', fontSize: 13, fontWeight: 800, borderRadius: 8, cursor: 'pointer',
      border: `1px solid ${isD ? 'var(--accent)' : 'var(--border)'}`, background: isD ? 'rgba(0,229,160,0.12)' : 'transparent', color: isD ? 'var(--accent)' : 'var(--text2)' } },
      isD ? '✓ Done' : '○ Done'),
    ign && e('button', { onClick: ign, title: 'Seen it, not making these changes now', style: { flex: 1, padding: '8px 4px', fontSize: 13, fontWeight: 800, borderRadius: 8, cursor: 'pointer',
      border: `1px solid ${isI ? 'var(--text2)' : 'var(--border)'}`, background: isI ? 'var(--surface2)' : 'transparent', color: isI ? 'var(--text)' : 'var(--text3)' } }, isI ? '⊘ Ignored' : '⊘ Ignore'),
    leagueId && e('a', { href: sleeperAppUrl(leagueId), onClick: () => store.set('sleeper.lastLeague', leagueId),
      style: { flex: 1, textAlign: 'center', padding: '8px 6px', fontSize: 13, fontWeight: 800, borderRadius: 8, textDecoration: 'none',
               border: '1px solid var(--accent4)', color: 'var(--accent4)' } }, 'Sleeper app'),
    leagueId && e('a', { href: sleeperUrl(leagueId), target: '_blank', rel: 'noopener', title: 'Open on sleeper.com',
      style: { padding: '8px 10px', fontSize: 12, fontWeight: 700, borderRadius: 8, textDecoration: 'none',
               border: '1px solid var(--border)', color: 'var(--text2)' } }, 'Web ↗'));
}
// progress line + All / To do / Done / Ignored filter for the top of a list (rows = the screen's league rows)
function DoneBar({ D, rows }) {
  if (!rows.length) return null;
  const n = D.countIn(rows), ig = D.countIgnored(rows), ch = rows.filter(D.changed).length, all = rows.length, todo = all - n - ig;
  const chip = (v, label, count) => e('button', { key: v, onClick: () => D.setView(v), style: { flex: 1, padding: '6px 4px', fontSize: 12, fontWeight: 700, borderRadius: 8, whiteSpace: 'nowrap',
    border: `1px solid ${D.view === v ? 'var(--accent)' : 'var(--border)'}`, background: D.view === v ? 'var(--surface2)' : 'transparent', color: D.view === v ? 'var(--text)' : 'var(--text3)' } },
    `${label} ${count}`);
  return e('div', { style: { margin: '0 0 10px' } },
    e('div', { style: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 } },
      e('div', { style: { flex: 1, fontSize: 12, fontWeight: 700, color: todo === 0 ? 'var(--accent)' : 'var(--text2)' } },
        todo === 0 ? `✓ All ${all} handled` : `${n} of ${all} done`,
        ig > 0 && e('span', { style: { color: 'var(--text3)' } }, ` · ⊘ ${ig} ignored`),
        ch > 0 && e('span', { style: { color: 'var(--accent3)' } }, ` · ⚠ ${ch} reopened`)),
      (n + ig + ch > 0) && e('button', { onClick: D.clear, style: { padding: '4px 10px', fontSize: 12, borderRadius: 8, border: '1px solid var(--border)', background: 'transparent', color: 'var(--text3)' } }, 'Reset')),
    e('div', { style: { display: 'flex', gap: 6 } },
      chip('all', 'All', all), chip('todo', 'To do', todo), chip('done', '✓ Done', n), chip('ignore', '⊘ Ignored', ig)));
}

// ── WEATHER PENALTIES (the user's own values; saved on this device) ──────────
// Fractions: 0.25 = −25%. Weather Watch and Weather Impact send these to the server with each run.
const WX_DEFAULTS = { bad: { QB: 0.25, WR: 0.10, TE: 0.10, K: 0.10 }, moderate: { QB: 0.125, WR: 0.05, TE: 0.05, K: 0.05 } };
const WxPen = {
  key() { return `wxpen.${(store.get('username', '') || 'me').toLowerCase()}`; },
  get() { const v = store.get(this.key(), null); return v && v.bad && v.moderate ? v : JSON.parse(JSON.stringify(WX_DEFAULTS)); },
  set(v) { store.set(this.key(), v); window.dispatchEvent(new CustomEvent('ff:wxpen-changed')); },
  reset() { store.set(this.key(), null); window.dispatchEvent(new CustomEvent('ff:wxpen-changed')); },
  isCustom() { return JSON.stringify(this.get()) !== JSON.stringify(WX_DEFAULTS); },
};

// ── LEAGUE NOTES (saved on this device; export/import in Settings) ───────────
// { [league name]: { draft, trades, general, at } } per Sleeper username. Keyed by league NAME so notes survive
// Sleeper's yearly rollover (each new season gets a new league id).
const NOTE_FIELDS = [['draft', '🎯 Draft', 'Targets, players to avoid, pick plans'],
                     ['trades', '🔁 Trades', 'Who to target, what managers want, offers made'],
                     ['general', '📝 General', 'League quirks, rule notes, anything else']];
const notesKey = () => `notes.${(store.get('username', '') || 'me').toLowerCase()}`;
const noteId = league => String(league || '').trim().toLowerCase();
const Notes = {
  all() { return store.get(notesKey(), {}); },
  get(league) { return this.all()[noteId(league)] || null; },
  has(league) { const n = this.get(league); return !!(n && NOTE_FIELDS.some(([k]) => (n[k] || '').trim())); },
  set(league, field, text) {
    const all = this.all(), id = noteId(league);
    const n = { ...(all[id] || {}), [field]: text, at: Date.now(), name: String(league || '').trim() };
    if (NOTE_FIELDS.every(([k]) => !(n[k] || '').trim())) delete all[id]; else all[id] = n;
    store.set(notesKey(), all);
    window.dispatchEvent(new CustomEvent('ff:notes-changed', { detail: { id } }));
  },
};
// re-render when notes change anywhere (editor in one screen, icon in another)
function useNotesVersion() {
  const [v, setV] = useState(0);
  useEffect(() => { const h = () => setV(x => x + 1); window.addEventListener('ff:notes-changed', h); return () => window.removeEventListener('ff:notes-changed', h); }, []);
  return v;
}

function NotesEditor({ league, compact }) {
  useNotesVersion();
  const n = Notes.get(league) || {};
  const [draft, setDraft] = useState(() => Object.fromEntries(NOTE_FIELDS.map(([k]) => [k, n[k] || ''])));
  useEffect(() => { setDraft(Object.fromEntries(NOTE_FIELDS.map(([k]) => [k, (Notes.get(league) || {})[k] || '']))); }, [league]);
  const save = k => { if ((draft[k] || '') !== ((Notes.get(league) || {})[k] || '')) Notes.set(league, k, draft[k]); };
  return e('div', null,
    NOTE_FIELDS.map(([k, label, ph]) => e('div', { key: k, style: { marginBottom: 8 } },
      e('div', { style: { fontSize: 11, fontWeight: 800, color: 'var(--text2)', marginBottom: 3 } }, label),
      e('textarea', { value: draft[k], placeholder: ph, rows: compact ? 2 : 3,
        onChange: ev => setDraft({ ...draft, [k]: ev.target.value }), onBlur: () => save(k),
        style: { width: '100%', boxSizing: 'border-box', resize: 'vertical', fontSize: 16, lineHeight: 1.35, padding: '8px 10px',
                 borderRadius: 8, border: '1px solid var(--border)', background: 'var(--surface2)', color: 'var(--text)', fontFamily: 'inherit' } }))),
    n.at && e('div', { style: { fontSize: 10, color: 'var(--text3)' } },
      `Saved on this device · edited ${new Date(n.at).toLocaleDateString([], { month: 'short', day: 'numeric' })}`));
}

// collapsible notes block for a league card (opens by itself when the league already has notes)
function NotesBlock({ league }) {
  useNotesVersion();
  const has = Notes.has(league);
  return e('details', { open: has, style: { marginTop: 8, borderTop: '1px solid var(--border)', paddingTop: 6 } },
    e('summary', { style: { cursor: 'pointer', fontSize: 12, fontWeight: 700, color: has ? 'var(--accent3)' : 'var(--text3)' } }, has ? '📝 Notes' : '📝 Add notes'),
    e('div', { style: { marginTop: 6 } }, e(NotesEditor, { league, compact: true })));
}

// 📝 icon for list screens: only shows when the league has notes; tap to read/edit in a sheet
function NoteIcon({ league }) {
  useNotesVersion();
  const [open, setOpen] = useState(false);
  if (!Notes.has(league)) return null;
  return e('span', { onClick: ev => ev.stopPropagation() },
    e('span', { role: 'button', 'aria-label': 'Notes', onClick: () => setOpen(true), style: { cursor: 'pointer', fontSize: 13, flexShrink: 0 } }, '📝'),
    open && e(Sheet, { onClose: () => setOpen(false) },
      e('div', { className: 'sheet-title' }, league),
      e('div', { className: 'sheet-section' }, e(NotesEditor, { league }))));
}

async function exportNotes() {
  const all = Notes.all(), n = Object.keys(all).length;
  const blob = new Blob([JSON.stringify({ app: 'fantasy-manager-notes', version: 1, user: store.get('username', ''), exported: new Date().toISOString(), notes: all }, null, 2)], { type: 'application/json' });
  const name = `fantasy-notes-${new Date().toISOString().slice(0, 10)}.json`;
  try {
    const file = new File([blob], name, { type: 'application/json' });
    if (navigator.canShare && navigator.canShare({ files: [file] })) { await navigator.share({ files: [file], title: 'Fantasy Manager notes' }); return n; }
  } catch (ex) { if (ex && ex.name === 'AbortError') return null; }
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name;
  document.body.appendChild(a); a.click(); setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  return n;
}
function importNotes(text) {
  const parsed = JSON.parse(text);
  const incoming = parsed && parsed.notes && typeof parsed.notes === 'object' ? parsed.notes : null;
  if (!incoming) throw new Error('That file isn’t a Fantasy Manager notes export.');
  const all = Notes.all(); let added = 0, updated = 0;
  Object.entries(incoming).forEach(([id, n]) => {
    if (!n || typeof n !== 'object') return;
    if (!all[id]) { all[id] = n; added++; }
    else if ((n.at || 0) > (all[id].at || 0)) { all[id] = n; updated++; }     // newer edit wins
  });
  store.set(notesKey(), all);
  window.dispatchEvent(new CustomEvent('ff:notes-changed', { detail: {} }));
  return { added, updated };
}

function NotesBackup() {
  const [msg, setMsg] = useState(null);
  const fileRef = useRef(null);
  const count = Object.keys(Notes.all()).length;
  return e('div', { className: 'sheet-section' },
    e('div', { style: { fontSize: 13, fontWeight: 700, marginBottom: 6 } }, `📝 League notes (${count})`),
    e('div', { style: { display: 'flex', gap: 8 } },
      e('button', { className: 'secondary', style: { flex: 1 }, disabled: !count,
        onClick: async () => { const n = await exportNotes(); if (n != null) setMsg(`Exported notes for ${n} league${n === 1 ? '' : 's'}.`); } }, 'Export'),
      e('button', { className: 'secondary', style: { flex: 1 }, onClick: () => fileRef.current && fileRef.current.click() }, 'Import'),
      e('input', { ref: fileRef, type: 'file', accept: '.json,application/json,text/plain', style: { display: 'none' },
        onChange: ev => { const f = ev.target.files && ev.target.files[0]; if (!f) return;
          f.text().then(t => { const r = importNotes(t); setMsg(`Imported: ${r.added} new, ${r.updated} updated. Newer edits were kept.`); })
                 .catch(ex => setMsg(ex.message || 'Could not read that file.'));
          ev.target.value = ''; } })),
    msg && e('div', { style: { fontSize: 12, color: 'var(--accent)', marginTop: 6 } }, msg),
    e('div', { className: 'sheet-note' }, 'Notes are saved only on this device. Export to back them up (save to Files or send to yourself); Import restores them.'));
}

// tester for Sleeper's app link format (see SLEEPER_APP_LINKS)
function SleeperLinkTest() {
  const [open, setOpen] = useState(false);
  const [id, setId] = useState(() => store.get('sleeper.lastLeague', ''));
  const [cur, setCur] = useState(() => store.get('sleeper.appLink', SLEEPER_APP_LINKS[0]));
  return e('div', { className: 'sheet-section' },
    e('div', { onClick: () => setOpen(!open), style: { fontSize: 13, fontWeight: 700, cursor: 'pointer' } }, `📱 Sleeper app link ${open ? '▾' : '▸'}`),
    open && e('div', { style: { marginTop: 8 } },
      e('div', { className: 'sheet-note', style: { marginTop: 0 } }, 'Tap Open on each one. When one lands on your team in the Sleeper app, come back and tap Use. League ID below is the last league you opened (from a Sleeper app button).'),
      e('input', { className: 'field', value: id, placeholder: 'League ID', inputMode: 'numeric', onChange: ev => setId(ev.target.value.trim()), style: { width: '100%', margin: '6px 0' } }),
      SLEEPER_APP_LINKS.map((pat, i) => e('div', { key: pat, style: { display: 'flex', alignItems: 'center', gap: 6, padding: '6px 0', borderTop: '1px solid var(--border)' } },
        e('span', { style: { fontFamily: 'Bebas Neue', fontSize: '1.1rem', minWidth: 18, color: 'var(--text3)' } }, i + 1),
        e('span', { style: { flex: 1, minWidth: 0, fontSize: 11, color: pat === cur ? 'var(--accent)' : 'var(--text2)', wordBreak: 'break-all' } }, pat.replace('{id}', '…')),
        e('a', { href: id ? sleeperAppUrl(id, pat) : undefined, style: { padding: '5px 10px', fontSize: 12, fontWeight: 800, borderRadius: 8, textDecoration: 'none',
          border: '1px solid var(--accent4)', color: 'var(--accent4)', opacity: id ? 1 : 0.4 } }, 'Open'),
        e('button', { onClick: () => { store.set('sleeper.appLink', pat); setCur(pat); }, style: { padding: '5px 10px', fontSize: 12, fontWeight: 800, borderRadius: 8,
          border: `1px solid ${pat === cur ? 'var(--accent)' : 'var(--border)'}`, background: pat === cur ? 'rgba(0,229,160,0.12)' : 'transparent', color: pat === cur ? 'var(--accent)' : 'var(--text3)' } },
          pat === cur ? '✓ In use' : 'Use')))));
}

function SettingsSheet({ username, me, onSave, onClearCache, onClose }) {
  const [name, setName] = useState(username || '');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const save = async () => {
    if (!name.trim()) return;
    setBusy(true); setErr(null);
    try { await onSave(name.trim()); onClose(); } catch (ex) { setErr(ex.message); } finally { setBusy(false); }
  };
  return e(Sheet, { onClose },
    e('div', { className: 'sheet-title' }, 'Settings'),
    e('div', { className: 'sheet-section' },
      e('div', { className: 'ask', style: { marginBottom: 0 } },
        e('label', null, 'Sleeper username'),
        e('div', { className: 'ask-row' },
          e('input', { className: 'field', value: name, autoCapitalize: 'none', autoCorrect: 'off', spellCheck: false,
                       onChange: ev => setName(ev.target.value), onKeyDown: ev => ev.key === 'Enter' && save() }),
          e('button', { className: 'primary', onClick: save, disabled: busy }, busy ? '…' : 'Save')),
        err && e('div', { style: { color: 'var(--accent2)', fontSize: 13, marginTop: 8 } }, err),
        me && e('div', { className: 'sheet-note' }, `Signed in as ${me.display_name} · ${me.leagues} leagues in ${me.season}`))),
    e(NotesBackup),
    e(SleeperLinkTest),
    e('div', { className: 'sheet-section' },
      e('button', { className: 'secondary', style: { width: '100%' }, onClick: () => { onClearCache(); onClose(); } }, 'Clear saved results'),
      e('div', { className: 'sheet-note' }, 'Results are kept while the app is open so switching tabs is instant. Pull fresh data with ↻ on any screen.')),
    e('div', { className: 'sheet-note' }, 'Tip: in Safari tap Share → Add to Home Screen to open this full-screen like an app.'),
    e('div', { className: 'version' }, `Fantasy Manager ${APP_VERSION}`));
}

// ── SAFETY NET: a screen that crashes shows a message instead of blanking the whole app ──
class ViewBoundary extends React.Component {
  constructor(props) { super(props); this.state = { err: null }; }
  static getDerivedStateFromError(err) { return { err }; }
  componentDidUpdate(prev) { if (prev.stamp !== this.props.stamp && this.state.err) this.setState({ err: null }); }
  render() {
    if (!this.state.err) return this.props.children;
    return e(Alert, { type: 'error', title: 'This screen hit a problem' },
      e('p', null, 'Something in this screen’s data couldn’t be displayed. Tap Run again; if it keeps happening, send Claude a screenshot of the message below.'),
      e('p', { style: { fontSize: 10, color: 'var(--text3)' } }, String(this.state.err && this.state.err.message || this.state.err)),
      e('button', { className: 'secondary', style: { marginTop: 10 }, onClick: this.props.onRun }, 'Run again'));
  }
}

// ── FEATURE SCREEN ────────────────────────────────────────────────────────────
function FeatureScreen({ f, week, entry, input, setInput, onRun, onBack, isFav, onToggleFav, leagues }) {
  const need = f.needs ? NEEDS[f.needs] : null;
  const View = f.view;
  const body = () => {
    if (!entry) return need ? null : e(Loading, { message: 'Starting…' });
    if (entry.loading) return e(Loading, { message: `Checking ${leagues ? leagues + ' leagues' : 'your leagues'}…\nWeek ${week}` });
    if (entry.error) return e(Alert, { type: 'error', title: 'Something went wrong' },
      e('p', null, entry.error),
      e('button', { className: 'secondary', style: { marginTop: 10 }, onClick: onRun }, 'Try again'));
    if (!entry.data) return null;
    return e(ViewBoundary, { onRun, stamp: entry.at || entry.data },
      View ? e(View, { data: entry.data, ...(f.viewProps || {}) }) : e(GenericView, { data: entry.data }));
  };
  return e('div', null,
    e('div', { className: 'nav-header' },
      e('button', { className: 'nav-btn', onClick: onBack }, '‹ Back'),
      e('div', { className: 'nav-title' }, f.title),
      e('button', { className: 'nav-btn', onClick: onToggleFav, 'aria-label': 'Favorite' }, isFav ? '★' : '☆'),
      e('button', { className: 'nav-btn', onClick: onRun, disabled: !!(entry && entry.loading) || (need && !input.trim()), 'aria-label': 'Refresh' }, '↻')),
    e('div', { className: 'screen' },
      need && e('form', { className: 'ask', onSubmit: ev => { ev.preventDefault(); if (input.trim()) onRun(); } },
        e('label', null, need.label),
        e('div', { className: 'ask-row' },
          e('input', { className: 'field', value: input, placeholder: need.placeholder, autoCapitalize: 'words', autoCorrect: 'off',
                       onChange: ev => setInput(ev.target.value) }),
          e('button', { className: 'primary', type: 'submit', disabled: !input.trim() || !!(entry && entry.loading) }, 'Go'))),
      entry && entry.at && !entry.loading && e('div', { className: 'screen-meta' },
        `Week ${week} · updated ${new Date(entry.at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`),
      body()));
}

// ── TAB ROOT (grouped list) ───────────────────────────────────────────────────
function TabRoot({ tab, me, username, week, onWeek, onSettings, onOpen, badgeFor, favorites }) {
  // features can be limited to certain usernames (onlyFor: name => bool); hidden ones don't show anywhere
  const shown = f => !f.onlyFor || f.onlyFor((username || '').trim().toLowerCase());
  const favFeatures = tab.id === 'today' ? favorites.map(id => FF.feature(id)).filter(f => f && shown(f)) : [];
  return e('div', null,
    e('div', { className: 'big-header' },
      e('div', { className: 'big-title' }, tab.label),
      e(Avatar, { me, username, onClick: onSettings })),
    e('div', { className: 'chips' },
      e('button', { className: 'chip on', onClick: onWeek }, `Week ${week} ▾`),
      me && e('div', { className: 'chip' }, `${me.leagues} leagues`),
      me && e('div', { className: 'chip' }, me.display_name)),
    favFeatures.length > 0 && e('div', null,
      e('div', { className: 'group-label' }, '★ Favorites'),
      e('div', { className: 'group' }, favFeatures.map(f => e(FeatureRow, { key: f.id, f, badge: badgeFor(f), onOpen })))),
    tab.groups.map(g => ({ ...g, features: g.features.filter(shown) })).filter(g => g.features.length).map(g => e('div', { key: g.label },
      e('div', { className: 'group-label' }, g.label),
      e('div', { className: 'group' }, g.features.map(f => e(FeatureRow, { key: f.id, f, badge: badgeFor(f), onOpen }))))),
    e('div', { className: 'version' }, `Fantasy Manager ${APP_VERSION}`));
}

function Welcome({ onSave }) {
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const go = async ev => {
    ev.preventDefault(); if (!name.trim()) return;
    setBusy(true); setErr(null);
    try { await onSave(name.trim()); } catch (ex) { setErr(ex.message); setBusy(false); }
  };
  return e('div', { className: 'welcome' },
    e('div', { style: { fontSize: 54, marginBottom: 6 } }, '🏈'),
    e('h1', null, 'Fantasy Manager'),
    e('p', null, 'Enter your Sleeper username to load your leagues. It’s saved on this device.'),
    e('form', { className: 'ask', onSubmit: go },
      e('label', null, 'Sleeper username'),
      e('div', { className: 'ask-row' },
        e('input', { className: 'field', value: name, autoFocus: true, autoCapitalize: 'none', autoCorrect: 'off', spellCheck: false,
                     onChange: ev => setName(ev.target.value) }),
        e('button', { className: 'primary', type: 'submit', disabled: busy }, busy ? '…' : 'Go'))),
    err && e('div', { style: { color: 'var(--accent2)', fontSize: 14 } }, err),
    e('div', { className: 'version' }, APP_VERSION));
}

// ── APP ───────────────────────────────────────────────────────────────────────
function App() {
  const [username, setUsername] = useState(() => store.get('username', ''));
  const [me, setMe] = useState(null);
  const [currentWeek, setCurrentWeek] = useState(null);
  const [week, setWeek] = useState(null);
  const [tab, setTab] = useState(() => { const t = store.get('tab', 'today'); return TAB_ORDER.includes(t) ? t : 'today'; });
  const [open, setOpen] = useState({});                    // tabId -> featureId currently open
  const [inputs, setInputs] = useState(() => store.get('inputs', {}));   // 'league'/'player' -> last text
  const [results, setResults] = useState({});              // resultKey -> { loading, data, error, at }
  const [favorites, setFavorites] = useState(() => store.get('favorites', []));
  const [sheet, setSheet] = useState(null);                // 'week' | 'settings' | null
  const scrollMemo = useRef({});

  // Current NFL week, once
  useEffect(() => {
    API.get('/state').then(s => { setCurrentWeek(s.week); setWeek(w => w || s.week); })
      .catch(() => { setCurrentWeek(1); setWeek(w => w || 1); });
  }, []);
  // Who am I (league count, avatar)
  useEffect(() => {
    if (!username) return;
    API.post('/me', { username }).then(setMe).catch(() => setMe(null));
  }, [username]);
  useEffect(() => { store.set('tab', tab); }, [tab]);
  // Phone/browser back closes the open feature
  useEffect(() => {
    const onPop = () => setOpen(o => ({ ...o, [tab]: null }));
    window.addEventListener('popstate', onPop);
    // A feature (Refresh Leagues) can ask the whole app to drop its saved results and re-read the account
    const onRefreshed = ev => {
      const keep = (ev.detail && ev.detail.keepPrefix) || null;      // e.g. 'refresh-leagues|' keeps the refresh screen itself
      setResults(r => Object.fromEntries(Object.entries(r).filter(([k]) => keep && k.startsWith(keep))));
      if (username) API.post('/me', { username }).then(setMe).catch(() => {});
    };
    window.addEventListener('ff:leagues-refreshed', onRefreshed);
    return () => { window.removeEventListener('popstate', onPop); window.removeEventListener('ff:leagues-refreshed', onRefreshed); };
  }, [tab, username]);

  const saveUsername = async name => {
    const info = await API.post('/me', { username: name });   // throws a readable error if unknown
    store.set('username', name); setUsername(name); setMe(info); setResults({});
  };

  const run = useCallback(async (f, input) => {
    if (!username || !week) return;
    const key = resultKey(f, week, f.needs ? input : '');
    setResults(r => ({ ...r, [key]: { ...(r[key] || {}), loading: true, error: null } }));
    try {
      const body = { username, week };
      if (f.needs) body[NEEDS[f.needs].field] = input.trim();
      if (f.body) { try { Object.assign(body, f.body({ username, week }) || {}); } catch (_) {} }   // feature-specific extras
      const [data, sched] = await Promise.all([API.post(f.endpoint, body), scheduleFor(username, week)]);
      addOpponents(data, sched);
      setResults(r => ({ ...r, [key]: { loading: false, data, error: null, at: Date.now() } }));
    } catch (ex) {
      setResults(r => ({ ...r, [key]: { loading: false, data: null, error: ex.message, at: Date.now() } }));
    }
  }, [username, week]);

  const openFeature = f => {
    scrollMemo.current[tab] = window.scrollY;
    setOpen(o => ({ ...o, [tab]: f.id }));
    try { window.history.pushState({ ff: f.id }, ''); } catch (_) {}
    window.scrollTo(0, 0);
    if (!f.needs) {
      const k = resultKey(f, week, '');
      if (!results[k] || f.alwaysRun) run(f, '');
    } else if ((inputs[f.needs] || '').trim()) {
      const k = resultKey(f, week, inputs[f.needs]);
      if (!results[k]) run(f, inputs[f.needs]);
    }
  };
  const closeFeature = () => {
    if (window.history.state && window.history.state.ff) { window.history.back(); }
    else setOpen(o => ({ ...o, [tab]: null }));
    const y = scrollMemo.current[tab] || 0;
    setTimeout(() => window.scrollTo(0, y), 0);
  };
  const switchTab = id => {
    if (id === tab && open[id]) { closeFeature(); return; }    // tap active tab = back to its list
    setTab(id); window.scrollTo(0, 0);
  };
  const setInput = (kind, v) => setInputs(prev => { const n = { ...prev, [kind]: v }; store.set('inputs', n); return n; });
  const toggleFav = id => setFavorites(prev => { const n = prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id]; store.set('favorites', n); return n; });
  const badgeFor = f => {
    if (!f.badge || f.needs) return null;
    const entry = results[resultKey(f, week, '')];
    if (!entry || !entry.data) return null;
    try { return f.badge(entry.data); } catch (_) { return null; }
  };

  if (!username) return e('div', { className: 'shell' }, e(Welcome, { onSave: saveUsername }));
  if (!week) return e('div', { className: 'shell' }, e(Loading, { message: 'Loading…' }));

  const tabDefs = TAB_ORDER.map(id => FF.tabs.find(t => t.id === id)).filter(Boolean);
  const currentTab = tabDefs.find(t => t.id === tab) || tabDefs[0];
  const openId = open[currentTab.id];
  const f = openId ? FF.feature(openId) : null;
  const input = f && f.needs ? (inputs[f.needs] || '') : '';
  const entry = f ? results[resultKey(f, week, input)] : null;

  return e('div', { className: 'shell' },
    f
      ? e(FeatureScreen, {
          f, week, entry, input, leagues: me && me.leagues,
          setInput: v => setInput(f.needs, v),
          onRun: () => run(f, input), onBack: closeFeature,
          isFav: favorites.includes(f.id), onToggleFav: () => toggleFav(f.id),
        })
      : e(TabRoot, {
          tab: currentTab, me, username, week, favorites, badgeFor,
          onWeek: () => setSheet('week'), onSettings: () => setSheet('settings'), onOpen: openFeature,
        }),
    e('nav', { className: 'tabbar' }, e('div', { className: 'tabbar-inner' },
      tabDefs.map(t => e('button', { key: t.id, className: `tab${t.id === currentTab.id ? ' on' : ''}`, onClick: () => switchTab(t.id) },
        e('span', { className: 'tab-icon' }, t.icon), t.label)))),
    sheet === 'week' && e(WeekSheet, { week, currentWeek, onPick: setWeek, onClose: () => setSheet(null) }),
    sheet === 'settings' && e(SettingsSheet, { username, me, onSave: saveUsername, onClearCache: () => setResults({}), onClose: () => setSheet(null) }));
}
