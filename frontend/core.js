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
  set(k, v) { try { localStorage.setItem('ff.' + k, JSON.stringify(v)); } catch (_) {} Sync.touch(k); },
};

// ── SYNC: saved data follows your account to every device ───────────────────
// Every ff.* value (Ignore/Claimed marks, notes, favorites, filters, weather values...) is sent to your account
// when it changes, and other devices pick it up when they're opened, brought back to the front, or every 30 s.
// Newer change wins. Only this device's open tab and the signed-in Sleeper name stay local.
const Sync = {
  on: false, dirty: new Set(), timer: null, pulling: false,
  local: k => k === 'tab' || k === 'username' || k.startsWith('_'),
  ts() { try { return JSON.parse(localStorage.getItem('ff._ts') || '{}'); } catch (_) { return {}; } },
  saveTs(t) { try { localStorage.setItem('ff._ts', JSON.stringify(t)); } catch (_) {} },
  keys() { const out = []; for (let i = 0; i < localStorage.length; i++) { const k = localStorage.key(i); if (k && k.startsWith('ff.') && !this.local(k.slice(3))) out.push(k.slice(3)); } return out; },
  touch(k) {
    if (this.local(k)) return;
    const t = this.ts(); t[k] = Date.now(); this.saveTs(t);
    this.dirty.add(k);
    if (this.on) { clearTimeout(this.timer); this.timer = setTimeout(() => this.push(), 800); }
  },
  async push(keepalive) {
    if (!this.on || !this.dirty.size) return;
    const t = this.ts(), keys = [...this.dirty].slice(0, 400);
    const items = keys.map(k => ({ key: k, value: localStorage.getItem('ff.' + k), updated_at: t[k] || Date.now() }));
    keys.forEach(k => this.dirty.delete(k));
    try {
      const r = await fetch('/auth/sync', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ items }), keepalive: !!keepalive });
      if (!r.ok) throw new Error(r.status);
    } catch (_) { keys.forEach(k => this.dirty.add(k)); return; }
    if (this.dirty.size) this.push();
  },
  // two copies of an object made on different devices before syncing: keep both sides (newer entry wins per item)
  merge(a, b) {
    if (!a || !b || typeof a !== 'object' || typeof b !== 'object' || Array.isArray(a) !== Array.isArray(b)) return b;
    if (Array.isArray(a)) return [...new Set([...a, ...b].map(x => JSON.stringify(x)))].map(x => JSON.parse(x));
    const out = { ...a };
    for (const [k, v] of Object.entries(b)) {
      if (!(k in out)) out[k] = v;
      else if (v && out[k] && typeof v === 'object' && typeof out[k] === 'object' && 'at' in v) out[k] = (v.at || 0) >= (out[k].at || 0) ? v : out[k];
      else out[k] = this.merge(out[k], v);
    }
    return out;
  },
  async pull() {
    if (!this.on || this.pulling) return;
    this.pulling = true;
    try {
      const since = Number(localStorage.getItem('ff._since') || 0);
      const r = await fetch(`/auth/sync?since=${since}`);
      if (!r.ok) return;
      const d = await r.json(), t = this.ts(); let changed = false;
      for (const it of d.items || []) {
        if (this.local(it.key)) continue;
        const mine = localStorage.getItem('ff.' + it.key);
        if (since === 0 && !t[it.key] && mine != null && it.value != null && mine !== it.value) {
          // first sync on this device: combine what it already had with the account's copy
          let merged; try { merged = JSON.stringify(this.merge(JSON.parse(it.value), JSON.parse(mine))); } catch (_) { merged = mine; }
          localStorage.setItem('ff.' + it.key, merged); t[it.key] = Date.now(); this.dirty.add(it.key); changed = true; continue;
        }
        if (this.dirty.has(it.key) || (t[it.key] && t[it.key] >= it.updated_at)) continue;   // this device's change is newer
        if (it.value == null) localStorage.removeItem('ff.' + it.key); else localStorage.setItem('ff.' + it.key, it.value);
        t[it.key] = it.updated_at; changed = mine !== it.value || changed;
      }
      if (since === 0) {   // first sync: send everything this device has that the account doesn't
        const have = new Set((d.items || []).map(i => i.key));
        this.keys().forEach(k => { if (!have.has(k)) { if (!t[k]) t[k] = Date.now(); this.dirty.add(k); } });
      }
      this.saveTs(t); localStorage.setItem('ff._since', String(d.now));
      if (changed) window.dispatchEvent(new Event('ffm-synced'));
      if (this.dirty.size) this.push();
    } catch (_) {} finally { this.pulling = false; }
  },
  start() {
    if (this.on) return; this.on = true;
    this.pull();
    const vis = () => { if (document.visibilityState === 'visible') this.pull(); else this.push(true); };
    document.addEventListener('visibilitychange', vis);
    window.addEventListener('focus', () => this.pull());
    window.addEventListener('pagehide', () => this.push(true));
    setInterval(() => { if (document.visibilityState === 'visible') this.pull(); }, 30000);
  },
  reset() { try { localStorage.removeItem('ff._since'); localStorage.removeItem('ff._ts'); } catch (_) {} },
};
// bumps when another device's changes arrive, so screens re-read what's saved
function useSyncTick() {
  const [v, setV] = useState(0);
  useEffect(() => { const h = () => setV(x => x + 1); window.addEventListener('ffm-synced', h); return () => window.removeEventListener('ffm-synced', h); }, []);
  return v;
}
window.addEventListener('ffm-synced', () => { window.dispatchEvent(new CustomEvent('ff:notes-changed', { detail: {} })); window.dispatchEvent(new CustomEvent('ff:wxpen-changed')); });

// ── API ───────────────────────────────────────────────────────────────────────
const API = {
  async req(method, path, body) {
    const r = await fetch(`/api${path}`, {
      method, headers: { 'Content-Type': 'application/json' },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (r.status === 401) { window.dispatchEvent(new Event('ffm-signed-out')); throw new Error('Sign in first.'); }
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

// ── PICTURES: player headshots and league/team avatars from Sleeper; initials when there's no picture ──
const SLEEPER_IMG = 'https://sleepercdn.com';
const SMALL_WORDS = new Set(['of', 'the', 'and', 'a', 'an', 'in', 'on', 'for', 'jr', 'sr', 'ii', 'iii']);
// people: first + last name ("A.J. Brown" → AB); leagues/teams: first two real words ("Bear Down and Bombs Away" → BD)
const initialsOf = (n, person) => {
  const w = String(n || '?').replace(/[^A-Za-z0-9' ]/g, ' ').split(/\s+/).filter(x => x && !SMALL_WORDS.has(x.toLowerCase()));
  if (!w.length) return '?';
  return (person && w.length > 1 ? w[0][0] + w[w.length - 1][0] : w.slice(0, 2).map(x => x[0]).join('')).toUpperCase();
};
const PIC_TINTS = [['#e6efff', '#0b5fff'], ['#efebff', '#5b3fd1'], ['#e3f6ee', '#0a8f5b'], ['#fff2df', '#c26a00'], ['#fcebeb', '#d33a3a'], ['#e8f6fb', '#1b7fa8']];
const tintFor = k => { let h = 0; for (const c of String(k || '')) h = (h * 31 + c.charCodeAt(0)) | 0; return PIC_TINTS[Math.abs(h) % PIC_TINTS.length]; };
const playerImg = id => (id && /^\d+$/.test(String(id))) ? `${SLEEPER_IMG}/content/nfl/players/thumb/${id}.jpg` : null;
const avatarImg = a => a ? `${SLEEPER_IMG}/avatars/thumbs/${a}` : null;
function Pic({ src, name, size = 36, round = true, dark, person }) {
  const [bad, setBad] = useState(false);
  const [bg, fg] = dark ? ['#0e1726', '#ffffff'] : tintFor(name);
  return e('span', { className: 'pic', 'aria-hidden': true, style: { width: size, height: size, borderRadius: round ? '50%' : Math.round(size * 0.28),
      background: src && !bad ? '#eef1f5' : bg, color: fg, fontSize: Math.max(10, Math.round(size * 0.34)) } },
    src && !bad ? e('img', { src, alt: '', loading: 'lazy', onError: () => setBad(true) }) : initialsOf(name, person));
}
const PlayerPic = ({ p, size }) => e(Pic, { src: playerImg(p && (p.id || p.player_id)), name: p && p.name, size, person: true });
// green check for a player whose game is over (his points for the week are final)
const DoneCheck = ({ size = 14, style, label }) => e('span', { 'aria-label': label || 'Game over', title: label || 'Game over — points are final', style: { display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
    width: size, height: size, borderRadius: '50%', background: 'var(--accent)', flex: 'none', ...style } },
  e('svg', { width: size * 0.64, height: size * 0.64, viewBox: '0 0 12 12', 'aria-hidden': true }, e('path', { d: 'M2.2 6.3 4.9 9 9.8 3.4', fill: 'none', stroke: '#fff', strokeWidth: 2, strokeLinecap: 'round', strokeLinejoin: 'round' })));
// ── CHAMPIONSHIPS: gold crown on leagues you won (this season + past seasons) ─────────────
// Loaded once per session from /analysis/titles (asks again while past seasons are still being looked up).
const Titles = {
  data: null, user: null, timer: null,
  key: u => `_titles.${(u || '').toLowerCase()}`,
  of(r) {
    if (!this.data || !r) return null;
    const lid = typeof r === 'string' ? r : (r.league_id || r.id);
    if (lid && this.data.leagues[lid]) return this.data.leagues[lid];
    const nm = String((typeof r === 'string' ? r : r.league || r.name) || '').trim().toLowerCase();
    return nm ? this.data.byName[nm] || null : null;
  },
  set(d) {
    const byName = {};
    Object.values(d.leagues || {}).forEach(t => { if (t.league) byName[t.league.trim().toLowerCase()] = t; });
    this.data = { ...d, byName };
    window.dispatchEvent(new Event('ff:titles'));
  },
  // last known crowns show straight away; the fresh check runs later (see App)
  showCached(username) {
    if (!username || this.user === username) return;
    this.user = username; clearTimeout(this.timer);
    try { const c = JSON.parse(localStorage.getItem('ff.' + this.key(username)) || 'null'); if (c) this.set(c); } catch (_) {}
  },
  async load(username, tries = 0) {
    if (!username) return;
    this.showCached(username);
    try {
      const d = await API.post('/analysis/titles', { username });
      if (this.user !== username) return;
      this.set(d);
      try { localStorage.setItem('ff.' + this.key(username), JSON.stringify(d)); } catch (_) {}
      if (d.pending && tries < 30) this.timer = setTimeout(() => this.load(username, tries + 1), 15000);
    } catch (_) { if (tries < 3) this.timer = setTimeout(() => this.load(username, tries + 1), 30000); }
  },
};
function useTitles() {
  const [, setV] = useState(0);
  useEffect(() => { const h = () => setV(x => x + 1); window.addEventListener('ff:titles', h); return () => window.removeEventListener('ff:titles', h); }, []);
  return Titles;
}
const GOLD = { fill: '#FFC400', light: '#FFE36E', dark: '#B07800', ring: '#FFB800' };
// a bright gold crown (SVG so it looks the same on every device)
const Crown = ({ size = 16, hollow, style }) => e('svg', { width: size, height: size, viewBox: '0 0 24 24', 'aria-hidden': true, style: { display: 'inline-block', flex: 'none', ...style } },
  e('path', { d: 'M3 8.5 L7.5 12.5 L12 4.5 L16.5 12.5 L21 8.5 L19.2 18.5 H4.8 Z', fill: hollow ? 'none' : GOLD.fill, stroke: GOLD.dark, strokeWidth: 1.6, strokeLinejoin: 'round' }),
  !hollow && e('path', { d: 'M6.2 15.2 H17.8', stroke: GOLD.light, strokeWidth: 1.4, strokeLinecap: 'round' }),
  e('rect', { x: 4.6, y: 18.8, width: 14.8, height: 2.4, rx: 0.8, fill: hollow ? 'none' : GOLD.fill, stroke: GOLD.dark, strokeWidth: 1.2 }),
  [[3, 8.5], [12, 4.5], [21, 8.5]].map(([cx, cy], i) => e('circle', { key: i, cx, cy, r: 1.7, fill: hollow ? '#fff' : GOLD.light, stroke: GOLD.dark, strokeWidth: 1.1 })));
const titleTip = t => t ? [t.champion ? `Champion ${t.titles[0]}` : null, t.titles.length ? `Titles: ${t.titles.join(', ')}` : null, t.live === 'final' ? 'In the championship game' : null].filter(Boolean).join(' · ') : '';
const InFinalTag = ({ style }) => e('span', { style: { fontSize: 10, fontWeight: 800, letterSpacing: 0.5, color: GOLD.dark, border: `1.5px solid ${GOLD.ring}`, background: '#FFF6D6',
  borderRadius: 6, padding: '1px 6px', whiteSpace: 'nowrap', display: 'inline-flex', alignItems: 'center', gap: 3, ...style } }, e(Crown, { size: 11 }), 'IN FINAL');
// next to a league name: crown for this season's champion · IN FINAL tag while in the title game
function TitleMark({ r, size = 16, lead }) {
  const T = useTitles(), t = T.of(r) || { champion: false, titles: [] };
  // in the title game: known from this screen's own data (title_game) or from the crown check
  const live = t.live === 'final' || !!(r && typeof r === 'object' && r.title_game);
  if (!(t.champion || (!lead && live))) return null;
  return e('span', { title: titleTip({ ...t, live: live ? 'final' : t.live }), style: { display: 'inline-flex', alignItems: 'center', gap: 3, verticalAlign: 'middle', ...(lead ? { marginRight: 5 } : { marginLeft: 6 }) } },
    t.champion && e(Crown, { size }),
    live && !lead && e(InFinalTag, { style: { marginLeft: 2 } }));
}
// league avatar; this season's champion gets the crown on top and a gold ring, a league in its final gets a gold ring
function LeaguePic({ avatar, name, size, lid }) {
  const T = useTitles(), t = T.of(lid || name);
  const pic = e(Pic, { src: avatarImg(avatar), name, size, round: false });
  if (!t || !(t.champion || t.live === 'final')) return pic;
  const cs = Math.max(17, Math.round(size * 0.58));
  return e('span', { title: titleTip(t), style: { position: 'relative', display: 'inline-flex', flex: 'none', borderRadius: Math.round(size * 0.28) + 2,
      boxShadow: `0 0 0 2px #fff, 0 0 0 ${t.champion ? 4 : 3.5}px ${GOLD.ring}`, marginTop: t.champion ? Math.round(cs * 0.45) : 0 } },
    pic,
    t.champion && e('span', { style: { position: 'absolute', top: -Math.round(cs * 0.82), left: '50%', transform: 'translateX(-50%) rotate(-10deg)', lineHeight: 0, filter: 'drop-shadow(0 1px 1px rgba(120,80,0,.35))' } }, e(Crown, { size: cs })));
}

// iPad landscape / desktop: side menu and wider layouts
const WIDE_Q = '(min-width: 900px)';
function useWide() {
  const [w, setW] = useState(() => !!(window.matchMedia && window.matchMedia(WIDE_Q).matches));
  useEffect(() => {
    if (!window.matchMedia) return;
    const m = window.matchMedia(WIDE_Q), f = () => setW(m.matches);
    m.addEventListener ? m.addEventListener('change', f) : m.addListener(f);
    return () => { m.removeEventListener ? m.removeEventListener('change', f) : m.removeListener(f); };
  }, []);
  return w;
}
const TAB_ICON_D = {
  today: 'M3 11l9-7 9 7v9a1 1 0 0 1-1 1h-5v-6h-6v6H4a1 1 0 0 1-1-1z', lineups: 'M4 6h16M4 12h16M4 18h10',
  roster: 'M16 19v-1a4 4 0 0 0-8 0v1M12 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6z',
  playoffs: 'M8 4h8v5a4 4 0 0 1-8 0zM12 13v4M8 20h8M8 6H5a3 3 0 0 0 3 3M16 6h3a3 3 0 0 1-3 3',
  dynasty: 'M4 19h16M6 16V9M10 16V5M14 16v-6M18 16V8', draft: 'M5 4h14v16H5zM9 8h6M9 12h6M9 16h3',
  leagues: 'M4 5h16v4H4zM4 11h16v4H4zM4 17h16', trophies: 'M3 8l4.5 4L12 5l4.5 7L21 8l-2 11H5zM5 21h14', more: 'M5 12h.01M12 12h.01M19 12h.01',
};
const TabIcon = ({ id }) => e('svg', { viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: id === 'more' ? 3.2 : 2,
  strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': true }, e('path', { d: TAB_ICON_D[id] || TAB_ICON_D.more }));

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
    e(PlayerPic, { p: player, size: 28 }),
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
          e(PlayerPic, { p, size: 34 }),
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
const TAB_ORDER = ['today', 'lineups', 'roster', 'playoffs', 'dynasty', 'draft', 'leagues', 'trophies', 'more'];
const TABS_PHONE = ['today', 'lineups', 'roster', 'playoffs', 'more'];          // Dynasty, Draft and Leagues live under More on a phone
const TABS_WIDE = ['today', 'lineups', 'roster', 'playoffs', 'dynasty', 'draft', 'leagues', 'trophies'];
const UNDER_MORE = ['trophies', 'dynasty', 'draft', 'leagues'];   // Trophies first: it's the only one-screen tab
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

function FeatureRow({ f, badge, onOpen, status }) {
  const st = status || {};
  return e('button', { className: 'row', onClick: () => onOpen(f) },
    e('div', { className: `row-icon tint-${f.tint || 'blue'}` }, f.icon),
    e('div', { className: 'row-text' },
      e('span', { className: 'row-title' }, f.title),
      f.sub && e('span', { className: 'row-sub' }, f.sub)),
    st.loading ? e('span', { className: 'row-spin', 'aria-label': 'Checking' })
      : badge && badge.n != null ? e('span', { className: `row-badge badge-${badge.color || 'gray'}` }, badge.n)
      : st.error ? e('span', { title: st.error, style: { fontSize: 12, fontWeight: 800, color: 'var(--accent2)' } }, '!')
      : st.clean ? e(DoneCheck, { size: 20, label: 'All clear — nothing to fix' }) : null,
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

// ── LEAGUE IGNORE: "I see the recommendation, I'm not making it now" (syncs to your account) ──
// Leagues you fix drop off the list on the next run, so the only mark needed is Ignore.
// Marks are per screen and per week (or per day when a screen has no week), so they reset on their own.
// Each mark saves what the screen was recommending when it was tapped (sigOf(row) → list of strings).
// On a rerun, if the recommendation has anything new in it, the league reopens as "changed".
function useDone(screen, week, sigOf) {
  const key = `done.${(store.get('username', '') || 'me').toLowerCase()}.${screen}.${week || new Date().toISOString().slice(0, 10)}`;
  // stored as { leagueId: { k: 'ignore', s: [items] } }; older saves (lists of ids, or Done marks) count as Ignore
  const norm = v => ({ k: 'ignore', s: Array.isArray(v) ? v : (v && typeof v === 'object' ? v.s ?? null : null) });
  const load = () => { const v = store.get(key, {});
    const o = Array.isArray(v) ? Object.fromEntries(v.map(id => [id, null])) : (v || {});
    return Object.fromEntries(Object.entries(o).map(([id, x]) => [id, norm(x)])); };
  const [marks, setMarks] = useState(load);
  const [open, setOpen] = useState(() => new Set());   // ignored leagues you've tapped open again (not saved)
  // filter: all | todo | ignore — remembered per screen
  const loadView = () => { const v = store.get(`${key}.view`, store.get(`${key}.hide`, false) ? 'todo' : 'all'); return ['all', 'todo', 'ignore'].includes(v) ? v : 'all'; };
  const [view, setViewS] = useState(loadView);
  const tick = useSyncTick();
  useEffect(() => { setMarks(load()); setViewS(loadView()); }, [key, tick]);
  const save = m => { setMarks(m); store.set(key, m); };
  const idOf = r => r.league_id || r.league;
  const sig = r => { try { return [...new Set((sigOf ? sigOf(r) : []).map(String))].sort(); } catch (_) { return []; } };
  // 'open' | 'ignore' | 'changed'
  const state = r => {
    const m = marks[idOf(r)];
    if (!m) return 'open';
    return (m.s != null && sig(r).some(x => !m.s.includes(x))) ? 'changed' : 'ignore';
  };
  const flip = r => { const n = new Set(open); const id = idOf(r); n.has(id) ? n.delete(id) : n.add(id); setOpen(n); };
  return {
    state, changed: r => state(r) === 'changed', isDone: r => state(r) === 'ignore',
    expanded: r => open.has(idOf(r)), expand: flip, collapsed: r => state(r) === 'ignore' && !open.has(idOf(r)),
    // tap Ignore: ignore (or re-ignore with today's recommendation); tap Ignored: undo
    ignore: r => { const id = idOf(r); const m = { ...marks };
      if (state(r) === 'ignore') delete m[id]; else m[id] = { k: 'ignore', s: sig(r) };
      if (open.has(id)) { const n = new Set(open); n.delete(id); setOpen(n); }
      save(m); },
    view, setView: v => { setViewS(v); store.set(`${key}.view`, v); },
    show: r => { const st = state(r); return view === 'all' || (view === 'todo' ? st !== 'ignore' : st === 'ignore'); },
    countIgnored: rows => rows.filter(r => state(r) === 'ignore').length, clear: () => save({}),
  };
}
// shown at the top of an ignored card that now has new recommendations
const ChangedNote = () => e('div', { style: { fontSize: 12, fontWeight: 800, color: 'var(--accent3)', background: 'rgba(255,170,0,0.08)',
  border: '1px solid var(--accent3)', borderRadius: 8, padding: '6px 10px', marginBottom: 8 } }, '⚠ New changes since you ignored this');
function LeagueActions({ D, r }) {
  const isI = D.state(r) === 'ignore';
  return e('div', { style: { display: 'flex', marginTop: 8, marginBottom: 8, paddingTop: 8, borderTop: '1px solid var(--border)' } },
    e('button', { onClick: () => D.ignore(r), title: 'Seen it, not making these changes now', style: { flex: 1, padding: '8px 4px', fontSize: 13, fontWeight: 800, borderRadius: 8, cursor: 'pointer',
      border: `1px solid ${isI ? 'var(--text2)' : 'var(--border)'}`, background: isI ? 'var(--surface2)' : 'transparent', color: isI ? 'var(--text)' : 'var(--text3)' } },
      isI ? '⊘ Ignored · tap to undo' : '⊘ Ignore'));
}
// progress line + All / To do / Ignored filter for the top of a list (rows = the screen's league rows)
function DoneBar({ D, rows }) {
  if (!rows.length) return null;
  const ig = D.countIgnored(rows), ch = rows.filter(D.changed).length, all = rows.length, todo = all - ig;
  const chip = (v, label, count) => e('button', { key: v, onClick: () => D.setView(v), style: { flex: 1, padding: '6px 4px', fontSize: 12, fontWeight: 700, borderRadius: 8, whiteSpace: 'nowrap',
    border: `1px solid ${D.view === v ? 'var(--accent)' : 'var(--border)'}`, background: D.view === v ? 'var(--surface2)' : 'transparent', color: D.view === v ? 'var(--text)' : 'var(--text3)' } },
    `${label} ${count}`);
  return e('div', { className: 'span-all', style: { margin: '0 0 10px' } },
    (ig + ch > 0) && e('div', { style: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 } },
      e('div', { style: { flex: 1, fontSize: 12, fontWeight: 700, color: 'var(--text2)' } },
        `${todo} to do · ⊘ ${ig} ignored`,
        ch > 0 && e('span', { style: { color: 'var(--accent3)' } }, ` · ⚠ ${ch} reopened`)),
      e('button', { onClick: D.clear, style: { padding: '4px 10px', fontSize: 12, borderRadius: 8, border: '1px solid var(--border)', background: 'transparent', color: 'var(--text3)' } }, 'Reset')),
    e('div', { style: { display: 'flex', gap: 6 } },
      chip('all', 'All', all), chip('todo', 'To do', todo), chip('ignore', '⊘ Ignored', ig)));
}

// ── WEATHER PENALTIES (the user's own values; syncs to your account) ──────────
// Fractions: 0.25 = −25%. Weather Watch and Weather Impact send these to the server with each run.
const WX_DEFAULTS = { bad: { QB: 0.25, WR: 0.10, TE: 0.10, K: 0.10 }, moderate: { QB: 0.125, WR: 0.05, TE: 0.05, K: 0.05 } };
const WxPen = {
  key() { return `wxpen.${(store.get('username', '') || 'me').toLowerCase()}`; },
  get() { const v = store.get(this.key(), null); return v && v.bad && v.moderate ? v : JSON.parse(JSON.stringify(WX_DEFAULTS)); },
  set(v) { store.set(this.key(), v); window.dispatchEvent(new CustomEvent('ff:wxpen-changed')); },
  reset() { store.set(this.key(), null); window.dispatchEvent(new CustomEvent('ff:wxpen-changed')); },
  isCustom() { return JSON.stringify(this.get()) !== JSON.stringify(WX_DEFAULTS); },
};

// ── LEAGUE NOTES (syncs to your account; export/import in Settings) ───────────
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
    e('div', { className: 'sheet-note' }, 'Notes sync to your account on every device. Export makes an extra backup file; Import restores one.'));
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
    typeof AccountSection === 'function' && e(AccountSection),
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
      e('div', { className: `view-body${f.wide === 'own' ? '' : ' flow'}` },
        View ? e(View, { data: entry.data, ...(f.viewProps || {}) }) : e(GenericView, { data: entry.data })));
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
function TabRoot({ tab, me, username, week, onWeek, onSettings, onOpen, badgeFor, favorites, statusFor, onCheckAll }) {
  useEffect(() => {          // opening the tab runs its check-all groups (results already loaded are reused)
    if (!onCheckAll || !username || !week) return;
    tab.groups.filter(g => g.checkAll).forEach(g => onCheckAll(g.features, false));
  }, [tab.id, username, week]);
  // features can be limited to certain usernames (onlyFor: name => bool); hidden ones don't show anywhere
  const shown = f => !f.onlyFor || f.onlyFor((username || '').trim().toLowerCase());
  const favFeatures = tab.id === 'today' ? favorites.map(id => FF.feature(id)).filter(f => f && shown(f)) : [];
  return e('div', null,
    e('div', { className: 'big-header' },
      e('div', null,
        e('div', { className: 'big-kicker' }, `Week ${week}${me ? ` · ${me.leagues} leagues` : ''}`),
        e('h1', { className: 'big-title' }, tab.label)),
      e(Avatar, { me, username, onClick: onSettings })),
    e('div', { className: 'chips' },
      e('button', { className: 'chip on', onClick: onWeek }, `Week ${week} ▾`),
      me && e('div', { className: 'chip' }, me.display_name)),
    e(FeatureGroups, { tab, favFeatures, shown, badgeFor, onOpen, statusFor, onCheckAll }),
    e('div', { className: 'version' }, `Fantasy Manager ${APP_VERSION}`));
}

function FeatureGroups({ tab, favFeatures = [], shown, badgeFor, onOpen, statusFor, onCheckAll }) {
  // groups marked checkAll (Lineups → Problems to fix) run every check together and show each one's status in place
  const statusOf = (g, f) => { if (!g.checkAll || !statusFor) return null; const x = statusFor(f) || {};
    return { loading: !!x.loading, error: x.error, clean: !!x.data && !x.loading && !badgeFor(f) }; };
  return e('div', { className: 'tabroot-groups' },
    favFeatures.length > 0 && e('div', null,
      e('div', { className: 'group-label' }, '★ Favorites'),
      e('div', { className: 'group' }, favFeatures.map(f => e(FeatureRow, { key: f.id, f, badge: badgeFor(f), onOpen })))),
    tab.groups.map(g => ({ ...g, features: g.features.filter(shown) })).filter(g => g.features.length).map(g => e('div', { key: g.label },
      g.checkAll && onCheckAll
        ? e('div', { className: 'group-label', style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between' } }, g.label,
            e('button', { className: 'check-all', onClick: () => onCheckAll(g.features, true),
              disabled: g.features.some(f => (statusFor(f) || {}).loading) }, g.features.some(f => (statusFor(f) || {}).loading) ? 'Checking…' : '↻ Check all'))
        : e('div', { className: 'group-label' }, g.label),
      e('div', { className: 'group' }, g.features.map(f => e(FeatureRow, { key: f.id, f, badge: badgeFor(f), onOpen, status: statusOf(g, f) }))))));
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
    e('p', null, 'Enter your Sleeper username to load your leagues. It’s saved to your account.'),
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
  const syncTick = useSyncTick();
  // crowns: show the last known ones now, refresh a minute later — after Today's burst of Sleeper requests has
  // cleared the app's 900-a-minute limit, so the check can never slow Today down
  useEffect(() => { if (!username) return; Titles.showCached(username); const t = setTimeout(() => Titles.load(username), 65000); return () => clearTimeout(t); }, [username]);
  useEffect(() => { if (syncTick) { setFavorites(store.get('favorites', [])); setInputs(store.get('inputs', {})); } }, [syncTick]);
  const [sheet, setSheet] = useState(null);                // 'week' | 'settings' | null
  const [hub, setHub] = useState(null);                    // one-league page: a scoreboard row
  const scrollMemo = useRef({});
  const resultsRef = useRef({});
  resultsRef.current = results;
  const wide = useWide();
  const tabIds = wide ? TABS_WIDE : TABS_PHONE;
  // which visible tab a stored tab id lands on (Dynasty/Draft/Leagues sit under More on a phone)
  const visibleTab = id => tabIds.includes(id) ? id : (!wide && UNDER_MORE.includes(id)) ? 'more' : (wide && id === 'more') ? 'dynasty' : 'today';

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
    const onPop = () => {
      if (hubRef.current) { setHub(null); return; }
      setOpen(o => ({ ...o, [visibleTab(tab)]: null }));
      if (returnTo.current) { const back = returnTo.current; returnTo.current = null; setTab(back.tab); if (back.hub) setHub(back.hub); }
    };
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

  const hubRef = useRef(null);
  const returnTo = useRef(null);       // where Back goes after a feature was opened from Today or a league page
  hubRef.current = hub;
  const saveUsername = async name => {
    const info = await API.post('/me', { username: name });   // throws a readable error if unknown
    store.set('username', name); setUsername(name); setMe(info); setResults({});
    fetch('/auth/me', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sleeper_username: name }) }).catch(() => {});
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

  const openFeature = (f, inTab) => {
    const t = inTab || visibleTab(tab);
    scrollMemo.current[t] = window.scrollY;
    setOpen(o => ({ ...o, [t]: f.id }));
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
    const t = visibleTab(tab);
    if (window.history.state && window.history.state.ff) { window.history.back(); return; }
    setOpen(o => ({ ...o, [t]: null }));
    if (returnTo.current) { const back = returnTo.current; returnTo.current = null; setTab(back.tab); if (back.hub) setHub(back.hub); }
    const y = scrollMemo.current[t] || 0;
    setTimeout(() => window.scrollTo(0, y), 0);
  };
  const switchTab = id => {
    returnTo.current = null;
    if (hub) { setHub(null); }
    if (id === visibleTab(tab) && open[id]) { closeFeature(); return; }    // tap active tab = back to its list
    setTab(id); window.scrollTo(0, 0);
    // a tab with a single screen (Trophies) opens it straight away
    const t = FF.tabs.find(x => x.id === id), only = t && t.groups.flatMap(g => g.features);
    if (only && only.length === 1 && !open[id]) openFeature(only[0], id);
  };
  // the tab a feature belongs to, as shown right now
  const tabOfFeature = fid => { const f = FF.feature(fid); return f ? visibleTab(f.tabId) : 'today'; };
  // open any feature from anywhere (Today tiles, league page); input fills its league/player box
  const openById = (fid, inputText) => {
    const f = FF.feature(fid); if (!f) return;
    if (inputText && f.needs) setInputs(prev => { const n = { ...prev, [f.needs]: inputText }; store.set('inputs', n); return n; });
    const t = tabOfFeature(fid);
    const from = visibleTab(tab);
    returnTo.current = (t !== from || hub) ? { tab: from, hub } : null;
    setHub(null); setTab(t);
    setOpen(o => ({ ...o, [t]: f.id }));
    try { window.history.pushState({ ff: f.id }, ''); } catch (_) {}
    window.scrollTo(0, 0);
    const inp = f.needs ? (inputText || inputs[f.needs] || '') : '';
    if (!f.needs || inp.trim()) { const k = resultKey(f, week, inp); if (!resultsRef.current[k]) run(f, inp); }
  };
  const dataFor = fid => { const f = FF.feature(fid); return f ? results[resultKey(f, week, '')] : null; };
  const ensure = fid => { const f = FF.feature(fid); if (!f) return null; const k = resultKey(f, week, '');
    return resultsRef.current[k] ? null : run(f, ''); };
  const openHub = row => { scrollMemo.current.hub = window.scrollY; setHub(row); try { window.history.pushState({ ff: 'hub' }, ''); } catch (_) {} window.scrollTo(0, 0); };
  const closeHub = () => { if (window.history.state && window.history.state.ff === 'hub') window.history.back(); else setHub(null);
    setTimeout(() => window.scrollTo(0, scrollMemo.current.hub || 0), 0); };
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

  const moreTab = { id: 'more', label: 'More', icon: '•••',
    groups: UNDER_MORE.flatMap(id => { const t = FF.tabs.find(x => x.id === id); return t ? t.groups.map(g => ({ ...g, label: `${t.label} · ${g.label}` })) : []; }) };
  const tabDefs = tabIds.map(id => id === 'more' ? moreTab : FF.tabs.find(t => t.id === id)).filter(Boolean);
  const currentTab = tabDefs.find(t => t.id === visibleTab(tab)) || tabDefs[0];
  const openId = open[currentTab.id];
  const f = openId ? FF.feature(openId) : null;
  const input = f && f.needs ? (inputs[f.needs] || '') : '';
  const entry = f ? results[resultKey(f, week, input)] : null;

  const sideNav = e('nav', { className: 'sidenav', 'aria-label': 'Main' },
    e('button', { className: 'side-me', onClick: () => setSheet('settings') },
      e(Avatar, { me, username }),
      e('span', null, e('div', { style: { fontSize: 14, fontWeight: 700 } }, (me && me.display_name) || username),
        e('div', { style: { fontSize: 11, color: 'var(--onnavy)' } }, me ? `${me.leagues} leagues · Settings` : 'Settings'))),
    tabDefs.map(t => e('button', { key: t.id, className: `side-item${t.id === currentTab.id ? ' on' : ''}`, onClick: () => switchTab(t.id) },
      e(TabIcon, { id: t.id }), t.label)),
    e('div', { style: { marginTop: 'auto', fontSize: 11, color: 'var(--onnavy)', padding: '0 10px' } }, `Fantasy Manager ${APP_VERSION}`));
  const root = currentTab.id === 'today'
    ? e(TodayHome, { tab: currentTab, me, username, week, favorites, badgeFor, data: dataFor, ensure, onOpenId: openById, onHub: openHub,
        onWeek: () => setSheet('week'), onSettings: () => setSheet('settings'), onOpen: openFeature })
    : e(TabRoot, { tab: currentTab, me, username, week, favorites, badgeFor, statusFor: f => results[resultKey(f, week, '')],
        onCheckAll: (features, force) => features.filter(f => !f.needs).forEach(f => force ? run(f, '') : ensure(f.id)),
        onWeek: () => setSheet('week'), onSettings: () => setSheet('settings'), onOpen: openFeature });

  return e('div', { className: 'shell' },
    sideNav,
    hub
      ? e(LeagueHub, { row: hub, me, week, data: dataFor, onBack: closeHub, onOpenId: openById })
      : f
      ? e(FeatureScreen, {
          f, week, entry, input, leagues: me && me.leagues,
          setInput: v => setInput(f.needs, v),
          onRun: () => run(f, input), onBack: closeFeature,
          isFav: favorites.includes(f.id), onToggleFav: () => toggleFav(f.id),
        })
      : root,
    e('nav', { className: 'tabbar' }, e('div', { className: 'tabbar-inner' },
      tabDefs.map(t => e('button', { key: t.id, className: `tab${t.id === currentTab.id ? ' on' : ''}`, onClick: () => switchTab(t.id) },
        e(TabIcon, { id: t.id }), t.label)))),
    sheet === 'week' && e(WeekSheet, { week, currentWeek, onPick: setWeek, onClose: () => setSheet(null) }),
    sheet === 'settings' && e(SettingsSheet, { username, me, onSave: saveUsername, onClearCache: () => setResults({}), onClose: () => setSheet(null) }));
}
