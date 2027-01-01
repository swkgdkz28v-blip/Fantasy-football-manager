/* Fantasy Manager — home.js (v12)
   The Today dashboard (Needs you + all-league scoreboard + top players) and the one-league page.
   Both read the same results the feature screens use (App passes data(fid) / ensure(fid)), so nothing
   is fetched twice and tapping a tile opens the full feature with its result already there. */

const HOME_SOURCES = ['week-record', 'optimal', 'injured', 'waivers', 'recent-drops'];

// one scoreboard row from a Week Record result
function sbRow(r) {
  const final = r.status === 'FINAL';
  const me = final ? (r.my_actual ?? r.my_exp) : r.my_exp, them = final ? (r.opp_actual ?? r.opp_exp) : r.opp_exp;
  const diff = (me || 0) - (them || 0);
  const kind = final ? (r.actual_won ? 'w' : r.actual_tied ? 'c' : 'l') : Math.abs(diff) < 5 ? 'c' : diff > 0 ? 'w' : 'l';
  // color always shows who's ahead (green you, red them); a game within 5 points also gets an orange "Within 5" tag
  const ahead = final ? (r.actual_won ? 1 : r.actual_tied ? 0 : -1) : Math.sign(diff);
  const color = ahead > 0 ? 'var(--accent)' : ahead < 0 ? 'var(--accent2)' : 'var(--accent3)';
  const close = !final && Math.abs(diff) < 5;
  const status = final ? 'FINAL' : r.status === 'LIVE' ? `LIVE · ${r.my_left} LEFT` : 'PROJ';
  const stage = r.bracket === 'playoff' ? 'Playoffs · ' : r.bracket === 'consolation' ? 'Consolation · ' : '';
  return { ...r, me, them, diff, kind, color, close, statusText: status, live: r.status === 'LIVE',
           pct: final ? (r.actual_won ? 100 : 0) : (r.exp_prob ?? r.win_prob ?? 50), sub: `${stage}vs ${r.opp_name}` };
}
const fmt1 = v => (v == null || isNaN(v)) ? '—' : Number(v).toFixed(1);

function NeedTile({ n, label, tag, color, tint, loading, onClick }) {
  return e('button', { className: 'need-tile', onClick },
    e('span', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', width: '100%' } },
      e('span', { className: 'n', style: { color } }, loading ? '…' : n),
      tag && !loading && e('span', { className: 'k', style: { color, background: tint } }, tag)),
    e('span', { className: 't' }, label));
}

const inFinal = r => { if (r.title_game) return true; const t = Titles.of(r); return !!(t && t.live === 'final'); };
// trophy shelf on the one-league page: every season you won here
function TitleShelf({ r }) {
  const T = useTitles(), t = T.of(r);
  if (!t || !(t.titles.length || t.live === 'final')) return null;
  return e('div', { className: 'card', style: { margin: '0 0 12px', display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', borderLeft: `4px solid ${GOLD.ring}`, borderRadius: 0 } },
    e(Crown, { size: 26 }),
    e('div', { style: { flex: 1, minWidth: 0 } },
      e('div', { style: { fontSize: 14, fontWeight: 800 } }, t.champion ? `${t.titles[0]} Champion` : t.titles.length ? `${t.titles.length}× champion` : 'Playing for the title'),
      e('div', { style: { fontSize: 12, color: 'var(--text3)' } }, t.titles.length ? `${t.titles.length} title${t.titles.length > 1 ? 's' : ''} in this league${t.live === 'final' ? ' · playing for another' : ''}` : 'In the championship game this week')),
    t.live === 'final' && e(InFinalTag),
    e('div', { style: { display: 'flex', gap: 6, flexWrap: 'wrap' } }, t.titles.map(y => e('span', { key: y, style: { fontSize: 12, fontWeight: 800, color: GOLD.dark, background: '#FFF6D6', border: `1px solid ${GOLD.ring}`, borderRadius: 6, padding: '2px 8px' } }, y))));
}

// tapped top player: every league he's starting for you, and every league he's starting against you
function TopPlayerLeagues({ p, rows, onHub, onClose, wide }) {
  if (!p) return null;
  const k = x => x.id || x.name, pk = k(p);
  const mine = [], vs = [];
  rows.forEach(r => {
    const a = (r.my_players || []).find(x => k(x) === pk); if (a) mine.push({ r, x: a });
    const b = (r.opp_players || []).find(x => k(x) === pk); if (b) vs.push({ r, x: b });
  });
  const pts = x => x.state === 'pre' ? `${fmt1(x.proj)} proj` : fmt1(x.actual);
  const byPts = (a, b) => (b.x.actual || b.x.proj || 0) - (a.x.actual || a.x.proj || 0);
  const line = ({ r, x }, against) => e('button', { key: (r.league_id || r.league) + (against ? 'v' : ''), className: 'sb-row', onClick: () => onHub(r),
      style: { display: 'flex', alignItems: 'center', gap: 10, width: '100%', textAlign: 'left', padding: '9px 12px', background: 'none', border: 0, borderTop: '1px solid var(--border)', font: 'inherit', color: 'inherit', cursor: 'pointer' } },
    e(LeaguePic, { avatar: r.avatar, name: r.league, lid: r.league_id, size: 28 }),
    e('div', { style: { flex: 1, minWidth: 0 } },
      e('div', { style: { fontSize: 14, fontWeight: 700, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, r.league),
      e('div', { style: { fontSize: 11, color: 'var(--text3)', display: 'flex', alignItems: 'center', gap: 5, minWidth: 0 } },
        inFinal(r) && e(InFinalTag),
        e('span', { style: { whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, against ? `${r.opp_name} starts him · ${r.statusText}` : `${x.slot || x.position || ''} · ${r.statusText}`))),
    e('div', { style: { textAlign: 'right' } },
      e('div', { className: 'sb-score', style: { fontSize: 17, color: against ? 'var(--accent2)' : 'var(--accent)', display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 5 } },
        x.state === 'final' && e(DoneCheck, { size: 14 }), pts(x)),
      e('div', { style: { fontSize: 10, fontWeight: 800, color: r.color } }, r.status === 'FINAL' ? (r.kind === 'w' ? 'WON' : r.kind === 'l' ? 'LOST' : 'TIED') : r.diff > 0 ? 'WINNING' : r.diff < 0 ? 'LOSING' : 'EVEN')));
  const head = (label, n, color) => e('div', { style: { fontSize: 11, fontWeight: 800, letterSpacing: 0.6, color, padding: '10px 12px 6px' } }, `${label} · ${n}`);
  return e('div', { className: 'card', style: { margin: wide ? '8px 0 0' : '8px 14px 0', padding: 0, overflow: 'hidden' } },
    e('div', { style: { display: 'flex', alignItems: 'center', gap: 10, padding: '10px 12px' } },
      e(PlayerPic, { p, size: 36 }),
      e('div', { style: { flex: 1, minWidth: 0 } },
        e('div', { style: { fontSize: 15, fontWeight: 800 } }, p.name),
        e('div', { style: { fontSize: 11, color: 'var(--text3)' } }, [p.position, p.team].filter(Boolean).join(' · '))),
      e('button', { onClick: onClose, 'aria-label': 'Close', style: { background: 'none', border: 0, fontSize: 20, color: 'var(--text3)', cursor: 'pointer', minWidth: 40, minHeight: 40 } }, '×')),
    head('FOR YOU', mine.length, 'var(--accent)'),
    mine.sort(byPts).map(m => line(m, false)),
    head('AGAINST YOU', vs.length, 'var(--accent2)'),
    vs.length ? vs.sort(byPts).map(m => line(m, true)) : e('div', { style: { fontSize: 12, color: 'var(--text3)', padding: '0 12px 12px' } }, 'No opponent is starting him this week.'));
}

function ScoreCard({ r, myAvatar, onOpen }) {
  return e('button', { className: 'card', onClick: () => onOpen(r), style: { textAlign: 'left', cursor: 'pointer', borderTop: `4px solid ${r.color}`, padding: '10px 12px',
      margin: 0, display: 'flex', flexDirection: 'column', gap: 8, font: 'inherit', color: 'inherit' } },
    e('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
      e(LeaguePic, { avatar: r.avatar, name: r.league, lid: r.league_id, size: 28 }),
      e('div', { style: { flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' } },
        e('span', { style: { fontSize: 12, fontWeight: 700, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, r.league),
        e('span', { style: { fontSize: 10, fontWeight: 800, letterSpacing: 0.5, color: r.live ? 'var(--accent4)' : 'var(--text3)', display: 'flex', alignItems: 'center', gap: 4, flexWrap: 'wrap', rowGap: 3 } }, r.statusText,
          r.close && e('span', { style: { color: 'var(--accent3)' } }, ' · WITHIN 5'),
          inFinal(r) && e(InFinalTag)))),
    e('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
      e(Pic, { src: avatarImg(r.my_avatar || myAvatar), name: 'Me', size: 28, dark: true }),
      e('span', { style: { flex: 1, fontSize: 13, fontWeight: 600 } }, 'You'),
      e('span', { className: 'sb-score', style: { color: r.color } }, fmt1(r.me))),
    e('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
      e(Pic, { src: avatarImg(r.opp_avatar), name: r.opp_name, size: 28 }),
      e('span', { style: { flex: 1, minWidth: 0, fontSize: 13, color: 'var(--text2)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, r.opp_name),
      e('span', { className: 'sb-score', style: { color: 'var(--text2)' } }, fmt1(r.them))),
    e('div', { className: 'sb-bar' }, e('div', { style: { width: `${r.pct}%`, background: r.color } })));
}

function ScoreRow({ r, onOpen }) {
  return e('button', { className: 'sb-row', onClick: () => onOpen(r) },
    e('span', { className: 'sb-edge', style: { background: r.color } }),
    e(LeaguePic, { avatar: r.avatar, name: r.league, lid: r.league_id, size: 36 }),
    e('span', { style: { flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 3 } },
      e('span', { style: { fontSize: 13, fontWeight: 600, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, r.league),
      e('span', { style: { fontSize: 11, color: 'var(--text3)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, inFinal(r) && e(InFinalTag, { style: { marginRight: 5 } }), r.sub),
      e('span', { className: 'sb-bar' }, e('div', { style: { width: `${r.pct}%`, background: r.color } }))),
    e('span', { style: { display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: 2, minWidth: 96 } },
      e('span', { className: 'sb-score', style: { color: r.color } }, `${fmt1(r.me)} – ${fmt1(r.them)}`),
      e('span', { style: { fontSize: 10, fontWeight: 700, letterSpacing: 0.6, color: r.live ? 'var(--accent4)' : 'var(--text3)' } },
        r.close && e('span', { style: { color: 'var(--accent3)' } }, 'WITHIN 5 · '), r.statusText)));
}

function TodayHome({ tab, me, username, week, onWeek, onSettings, onOpen, onOpenId, badgeFor, favorites, data, ensure, onHub }) {
  const wide = useWide();
  const [filter, setFilter] = useState(() => store.get('sb.filter', 'closest'));
  const [q, setQ] = useState('');
  const [all, setAll] = useState(false);
  const [topOpen, setTopOpen] = useState(null);   // the top player whose leagues are showing
  // the scoreboard goes first on its own so it shows as soon as possible; the four Needs-you checks then run together
  useEffect(() => {
    let off = false;
    (async () => {
      try { await ensure('week-record'); } catch (_) {}
      if (off) return;
      HOME_SOURCES.filter(id => id !== 'week-record').forEach(id => { try { const p = ensure(id); if (p && p.catch) p.catch(() => {}); } catch (_) {} });
    })();
    return () => { off = true; };
  }, [week, username]);
  const wr = data('week-record'), opt = data('optimal'), inj = data('injured'), wav = data('waivers'), drp = data('recent-drops');
  const rows = ((wr && wr.data && wr.data.results) || []).map(sbRow);
  const winning = rows.filter(r => r.kind === 'w').length, losing = rows.filter(r => r.kind === 'l').length;
  const close = rows.filter(r => r.kind === 'c' && r.status !== 'FINAL').length;
  const finalsN = rows.filter(r => r.title_game).length;   // leagues where you're in the championship game this week
  const ql = q.trim().toLowerCase();
  let list = rows.filter(r => !ql || r.league.toLowerCase().includes(ql) || (r.opp_name || '').toLowerCase().includes(ql)
                              || (r.my_players || []).some(p => (p.name || '').toLowerCase().includes(ql)));
  if (filter === 'closest') list = [...list].sort((a, b) => (a.status === 'FINAL') - (b.status === 'FINAL') || Math.abs(a.diff) - Math.abs(b.diff));
  else if (filter === 'winning') list = list.filter(r => r.diff > 0).sort((a, b) => a.diff - b.diff);   // closest wins first
  else if (filter === 'losing') list = list.filter(r => r.diff < 0).sort((a, b) => b.diff - a.diff);
  else if (filter === 'playoffs') list = list.filter(r => r.bracket === 'playoff');
  else if (filter === 'finals') list = list.filter(r => r.title_game).sort((a, b) => (a.status === 'FINAL') - (b.status === 'FINAL') || Math.abs(a.diff) - Math.abs(b.diff));
  const shownList = all || wide ? list : list.slice(0, 8);
  const setF = v => { setFilter(v); store.set('sb.filter', v); setAll(false); };
  const pill = (v, label) => e('button', { key: v, className: `pill${filter === v ? ' on' : ''}`, 'aria-pressed': filter === v, onClick: () => setF(v) }, label);

  // Needs you
  const sw = wav && wav.data && wav.data.summary;
  const nextRun = sw && sw.next_run ? new Date(sw.next_run).toLocaleString([], { weekday: 'short', hour: 'numeric' }) : null;
  const needs = [
    { id: 'optimal', label: 'Lineup fixes', color: 'var(--accent4)', tint: '#e6efff', e: opt,
      n: opt && opt.data ? (opt.data.summary?.need_lineup_changes ?? (opt.data.results || []).length) : 0,
      tag: opt && opt.data && opt.data.summary?.lineup_gain ? `+${opt.data.summary.lineup_gain} pts` : null },
    { id: 'injured', label: 'Injured starters', color: 'var(--accent2)', tint: '#fcebeb', e: inj,
      n: inj && inj.data ? (inj.data.results || []).reduce((t, r) => t + (r.injured || []).length, 0) : 0, tag: 'OUT' },
    { id: 'waivers', label: 'Waiver pickups', color: 'var(--accent3)', tint: '#fff2df', e: wav, n: sw ? sw.with_upgrades : 0, tag: nextRun },
    { id: 'recent-drops', label: 'Notable drops', color: 'var(--accent)', tint: '#e3f6ee', e: drp, n: drp && drp.data ? drp.data.summary?.notable || 0 : 0, tag: 'New' },
  ];
  const needTiles = e('div', { className: 'needs-grid', style: wide ? { gridTemplateColumns: 'repeat(2, minmax(0,1fr))' } : null },
    needs.map(x => e(NeedTile, { key: x.id, n: x.e && x.e.error ? '!' : x.n, label: x.label, tag: x.tag, color: x.color, tint: x.tint,
      loading: !x.e || x.e.loading, onClick: () => onOpenId(x.id) })));

  // your top players today, across every league (from the scoreboard's starters)
  const byP = {};
  rows.forEach(r => (r.my_players || []).forEach(p => {
    const k = p.id || p.name; const o = byP[k] || (byP[k] = { ...p, n: 0 });
    o.n += 1; o.actual = Math.max(o.actual || 0, p.actual || 0); o.proj = Math.max(o.proj || 0, p.proj || 0);
  }));
  rows.forEach(r => (r.opp_players || []).forEach(p => { const o = byP[p.id || p.name]; if (o) o.against = (o.against || 0) + 1; }));
  const pl = Object.values(byP), played = pl.some(p => p.actual > 0);
  const tops = pl.sort((a, b) => played ? b.actual - a.actual : b.n - a.n || b.proj - a.proj).slice(0, wide ? 3 : 6);
  const topBlock = tops.length > 0 && e('div', null,
    e('h2', { className: 'sec-h' }, played ? 'Your top players' : 'Your most-started'),
    e('div', { style: { display: 'grid', gridTemplateColumns: `repeat(3, minmax(0,1fr))`, gap: 8, padding: wide ? 0 : '0 14px' } },
      tops.map(p => e('button', { key: p.id || p.name, className: 'card', 'aria-expanded': topOpen === (p.id || p.name), onClick: () => setTopOpen(topOpen === (p.id || p.name) ? null : (p.id || p.name)),
          style: { margin: 0, padding: '10px 6px', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 4, textAlign: 'center', font: 'inherit', color: 'inherit', cursor: 'pointer',
            border: topOpen === (p.id || p.name) ? '2px solid var(--accent4)' : undefined } },
        e(PlayerPic, { p, size: 48 }),
        e('span', { style: { fontSize: 12, fontWeight: 700, maxWidth: '100%', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, p.name),
        e('span', { className: 'sb-score', style: { fontSize: 20, color: played ? 'var(--accent)' : 'var(--text)' } }, played ? fmt1(p.actual) : `${p.n}×`),
        e('span', { style: { fontSize: 10, color: 'var(--text3)' } }, played ? `in ${p.n} league${p.n === 1 ? '' : 's'}` : 'leagues starting him'),
        p.against > 0 && e('span', { style: { fontSize: 10, fontWeight: 700, color: 'var(--accent2)' } }, `vs you in ${p.against}`)))),
    topOpen && e(TopPlayerLeagues, { p: byP[topOpen], rows, onHub, onClose: () => setTopOpen(null), wide }));

  const scoreboard = e('div', null,
    e('div', { style: { display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', paddingRight: wide ? 0 : 18 } },
      e('h2', { className: 'sec-h' }, 'Scoreboard'),
      e('span', { style: { fontSize: 12, color: 'var(--text3)' } }, wr && wr.data ? `${rows.length} games` : '')),
    e('div', { style: { display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', padding: wide ? '0 0 10px' : '0 14px 10px' } },
      pill('closest', 'Closest'), pill('winning', 'Winning'), pill('losing', 'Losing'), pill('playoffs', 'Playoffs'),
      (finalsN > 0 || filter === 'finals') && pill('finals', `Finals${finalsN ? ` ${finalsN}` : ''}`), pill('all', `All${rows.length ? ` ${rows.length}` : ''}`),
      e('label', { htmlFor: 'sbq', style: { position: 'absolute', left: -9999 } }, 'Find a league or player'),
      e('input', { id: 'sbq', className: 'field', value: q, onChange: ev => setQ(ev.target.value), placeholder: 'Find a league or player',
        style: { flex: wide ? '0 1 260px' : '1 1 100%', marginLeft: wide ? 'auto' : 0, padding: '9px 12px', fontSize: 16 } })),
    !wr || wr.loading ? e(Loading, { message: 'Loading your games…' })
      : wr.error ? e(Alert, { type: 'error', title: 'Scoreboard didn’t load' }, e('p', null, wr.error))
      : !list.length ? e('div', { className: 'empty' }, ql ? 'No league matches that.' : 'Nothing here.')
      : wide ? e('div', { className: 'sb-grid' }, shownList.map(r => e(ScoreCard, { key: r.league_id || r.league, r, myAvatar: me && me.avatar, onOpen: onHub })))
      : e('div', { className: 'sb-list' },
          shownList.map(r => e(ScoreRow, { key: r.league_id || r.league, r, onOpen: onHub })),
          list.length > shownList.length && e('button', { className: 'sb-row', onClick: () => setAll(true), style: { justifyContent: 'center', color: 'var(--accent4)', fontWeight: 600, fontSize: 13, minHeight: 44 } }, `Show all ${list.length}`)));

  const shown = f => !f.onlyFor || f.onlyFor((username || '').trim().toLowerCase());
  const favFeatures = favorites.map(id => FF.feature(id)).filter(f => f && shown(f));
  const today = new Date().toLocaleDateString([], { weekday: 'long' });
  return e('div', null,
    e('div', { className: 'big-header' },
      e('div', null,
        e('div', { className: 'big-kicker' }, `Week ${week} · ${today}`),
        e('h1', { className: 'big-title' }, 'Today')),
      e('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
        e('button', { className: 'chip on', onClick: onWeek }, `Week ${week} ▾`),
        !wide && e(Avatar, { me, username, onClick: onSettings }))),
    e('div', { className: 'hero-tiles', style: wide ? { gridTemplateColumns: 'repeat(4, minmax(0,1fr))' } : null },
      e('div', { className: 'hero-tile' }, e('div', { className: 'v', style: { color: '#2fe0a0' } }, wr && wr.data ? winning : '…'), e('div', { className: 'l' }, 'Winning')),
      e('div', { className: 'hero-tile' }, e('div', { className: 'v', style: { color: '#ff7373' } }, wr && wr.data ? losing : '…'), e('div', { className: 'l' }, 'Losing')),
      e('div', { className: 'hero-tile' }, e('div', { className: 'v', style: { color: '#ffc35c' } }, wr && wr.data ? close : '…'), e('div', { className: 'l' }, 'Within 5')),
      wide && e('div', { className: 'hero-tile' }, e('div', { className: 'v', style: { color: '#fff' } }, rows.length ? `${Math.round(winning / rows.length * 100)}%` : '…'), e('div', { className: 'l' }, 'Winning share'))),
    wide
      ? e('div', { className: 'today-wide' }, scoreboard, e('div', null, e('h2', { className: 'sec-h' }, 'Needs you'), needTiles, topBlock))
      : e('div', null, e('h2', { className: 'sec-h' }, 'Needs you'), needTiles, scoreboard, topBlock),
    e('h2', { className: 'sec-h', style: { marginTop: 10 } }, 'More for today'),
    e(FeatureGroups, { tab, favFeatures, shown, badgeFor, onOpen }),
    e('div', { className: 'version' }, `Fantasy Manager ${APP_VERSION}`));
}

// 🐞 copies this league's raw Sleeper data (settings, your roster, your matchup) so undocumented fields can be found
function LeagueDebug({ league }) {
  const [txt, setTxt] = useState(null), [busy, setBusy] = useState(false), [copied, setCopied] = useState(false);
  const load = async () => { if (txt != null) { setTxt(null); return; } setBusy(true);
    try { setTxt(JSON.stringify(await API.post('/analysis/league-debug', { username: store.get('username', ''), league_name: league }))); }
    catch (err) { setTxt(`error: ${err.message}`); } setBusy(false); };
  const copy = async () => { try { await navigator.clipboard.writeText(txt); }
    catch (_) { const t = document.createElement('textarea'); t.value = txt; document.body.appendChild(t); t.select(); try { document.execCommand('copy'); } catch (__) {} t.remove(); }
    setCopied(true); setTimeout(() => setCopied(false), 2500); };
  return e('div', { style: { margin: '14px 0 24px' } },
    e('button', { onClick: load, style: { fontSize: 12, padding: '6px 12px', borderRadius: 8, border: '1px solid var(--border)', background: 'var(--surface)', color: 'var(--text3)', minHeight: 36 } },
      busy ? 'Loading…' : txt != null ? '🐞 Hide league data' : '🐞 League data (for Claude)'),
    txt != null && e('div', { style: { marginTop: 8 } },
      e('button', { onClick: copy, style: { fontSize: 13, fontWeight: 800, padding: '8px 14px', borderRadius: 8, border: '1px solid var(--accent)', background: copied ? '#e3f6ee' : 'var(--surface)', color: 'var(--accent)', minHeight: 40 } },
        copied ? '✓ Copied — paste it in the chat' : '📋 Copy league data'),
      e('textarea', { readOnly: true, value: txt, onFocus: ev => ev.target.select(), style: { width: '100%', height: 90, marginTop: 6, fontSize: 10, background: 'var(--surface2)', color: 'var(--text2)', border: '1px solid var(--border)', borderRadius: 6 } })));
}

// ── ONE LEAGUE ────────────────────────────────────────────────────────────────
function LeagueHub({ row, me, week, data, onBack, onOpenId }) {
  const wide = useWide();
  const r = sbRow(row);
  const lid = r.league_id;
  const pick = (fid, f) => { const d = data(fid); return d && d.data ? f(d.data) : null; };
  const opt = pick('optimal', d => (d.results || []).find(x => x.league_id === lid));
  const inj = pick('injured', d => (d.results || []).find(x => x.league_id === lid));
  const wav = pick('waivers', d => (d.results || []).find(x => x.league_id === lid));
  const drp = pick('recent-drops', d => (d.results || []).find(x => x.league_id === lid));
  const todo = [];
  if (opt && !opt.lineup_only && opt.moves && opt.moves.length) {
    const st = opt.moves.find(m => m.type === 'start'), bn = opt.moves.find(m => m.type === 'bench');
    todo.push({ p: (st || opt.moves[0]).player, title: st && bn ? `Start ${st.player.name} over ${bn.player.name}` : `${opt.moves.length} lineup change${opt.moves.length > 1 ? 's' : ''}`,
      sub: 'Lineup fix', tag: `+${opt.gain}`, color: 'var(--accent4)', fid: 'optimal' });
  }
  (inj && inj.injured || []).forEach(p => todo.push({ p, title: `${p.name} is ${p.status}`, sub: 'Starting this week', tag: 'OUT', color: 'var(--accent2)', fid: 'injured' }));
  (drp && drp.drops || []).filter(d => d.notable).slice(0, 2).forEach(d => todo.push({ p: d, title: `${d.name} was dropped`, sub: `${d.age ? `${d.age}y · ` : ''}${d.on_waivers ? 'on waivers' : 'free agent now'}`, tag: 'DROP', color: 'var(--accent)', fid: 'recent-drops' }));
  if (wav && wav.upgrades > 0 && wav.available && wav.available[0]) {
    const a = wav.available[0];
    todo.push({ p: a, title: `Pick up ${a.name}?`, sub: `+${a.gain} over ${a.replaces && a.replaces.name || 'a starter'}${wav.waiver && wav.waiver.next_run ? ` · waivers ${new Date(wav.waiver.next_run).toLocaleString([], { weekday: 'short', hour: 'numeric' })}` : ''}`, tag: 'WAIV', color: 'var(--accent3)', fid: 'waivers' });
  }
  const mine = r.my_players || [], theirs = r.opp_players || [];
  const n = Math.max(mine.length, theirs.length);
  const ptsOf = p => p ? (p.state === 'pre' ? p.proj : p.actual) : null;
  const stOf = p => !p ? '' : p.state === 'final' ? 'Final' : p.state === 'live' ? 'Playing' : `Proj ${fmt1(p.proj)}`;
  const side = (p, right) => p ? e('div', { style: { display: 'flex', alignItems: 'center', gap: 8, minWidth: 0, flexDirection: right ? 'row-reverse' : 'row', textAlign: right ? 'right' : 'left' } },
    e(PlayerPic, { p, size: rowPic }),
    e('span', { style: { flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' } },
      e('span', { style: { fontSize: 13, fontWeight: 600, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, p.name, p.injury_status ? e('span', { style: { fontSize: 10, fontWeight: 800, color: 'var(--accent2)' } }, ` ${p.injury_status}`) : null),
      e('span', { style: { fontSize: 10, fontWeight: p.state === 'pre' ? 400 : 700, color: p.state === 'live' ? 'var(--accent4)' : p.state === 'final' ? 'var(--accent)' : 'var(--text3)' } }, stOf(p))),
    // the green check sits on the points once his game is over (on the outside edge, toward the slot label)
    e('span', { className: 'sb-score', style: { fontSize: wide ? 18 : 16, display: 'inline-flex', alignItems: 'center', gap: 4, flexDirection: right ? 'row-reverse' : 'row' } },
      fmt1(ptsOf(p)), p.state === 'final' && e(DoneCheck, { size: wide ? 15 : 13 }))) : e('span', { style: { fontSize: 12, color: 'var(--accent2)', textAlign: right ? 'right' : 'left' } }, 'Empty');

  const bigFs = wide ? 36 : 30, picSz = wide ? 40 : 34, rowPic = wide ? 30 : 26;
  const matchup = e('div', { className: 'card', style: { padding: 0, overflow: 'hidden', margin: wide ? 0 : '0 0 12px' } },
    e('div', { style: { padding: '12px 14px', display: 'grid', gridTemplateColumns: wide ? 'minmax(0,1fr) auto minmax(0,1fr)' : 'minmax(0,1fr) minmax(0,1fr)', alignItems: 'center', gap: 8, borderBottom: '1px solid #edf0f4' } },
      e('div', { style: { display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 } },
        e(Pic, { src: avatarImg(r.my_avatar || (me && me.avatar)), name: 'Me', size: picSz, dark: true }),
        e('div', { style: { minWidth: 0 } }, e('div', { style: { fontSize: 12, fontWeight: 600, color: 'var(--text3)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, r.team || 'You'),
          e('div', { className: 'sb-score', style: { fontSize: bigFs, color: r.color } }, fmt1(r.me)))),
      e('div', { style: { textAlign: 'center', gridColumn: wide ? 'auto' : '1 / -1', order: wide ? 0 : 3 } },
        e('div', { style: { fontSize: 10, fontWeight: 800, letterSpacing: 0.8, color: r.live ? 'var(--accent4)' : 'var(--text3)' } }, r.statusText),
        e('div', { style: { fontSize: 12, fontWeight: 700, marginTop: 2 } }, `${r.pct}% to win`),
        e('div', { className: 'sb-bar', style: { width: 90, margin: '4px auto 0', background: '#fcebeb' } }, e('div', { style: { width: `${r.pct}%`, background: 'var(--accent)' } }))),
      e('div', { style: { display: 'flex', alignItems: 'center', gap: 8, minWidth: 0, flexDirection: 'row-reverse', textAlign: 'right' } },
        e(Pic, { src: avatarImg(r.opp_avatar), name: r.opp_name, size: picSz }),
        e('div', { style: { minWidth: 0 } }, e('div', { style: { fontSize: 12, fontWeight: 600, color: 'var(--text3)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, r.opp_name),
          e('div', { className: 'sb-score', style: { fontSize: bigFs } }, fmt1(r.them))))),
    Array.from({ length: n }, (_, i) => e('div', { key: i, style: { display: 'grid', gridTemplateColumns: wide ? 'minmax(0,1fr) 40px minmax(0,1fr)' : 'minmax(0,1fr) 30px minmax(0,1fr)', alignItems: 'center', padding: wide ? '8px 14px' : '8px 10px', borderBottom: '1px solid #f1f3f6' } },
      side(mine[i], false),
      e('span', { style: { textAlign: 'center', fontSize: 10, fontWeight: 800, color: '#8a94a6' } }, (mine[i] || theirs[i] || {}).slot || ''),
      side(theirs[i], true))));

  const loadedAll = ['optimal', 'injured', 'waivers', 'recent-drops'].every(fid => { const d = data(fid); return d && !d.loading; });
  const right = e('div', null,
    e('h2', { className: 'sec-h', style: { padding: wide ? '0 0 8px' : '8px 4px' } }, 'To do here'),
    todo.length ? e('div', { className: 'group', style: { margin: 0 } }, todo.map((t, i) => e('button', { key: i, className: 'row', onClick: () => onOpenId(t.fid) },
        e(PlayerPic, { p: t.p, size: 38 }),
        e('span', { className: 'row-text' }, e('span', { className: 'row-title', style: { fontSize: 14 } }, t.title), e('span', { className: 'row-sub' }, t.sub)),
        e('span', { style: { fontSize: 12, fontWeight: 800, color: t.color } }, t.tag))))
      : e('div', { className: 'card', style: { margin: 0, fontSize: 13, color: 'var(--text3)' } }, loadedAll ? 'Nothing to do in this league right now.' : 'Still checking lineups, injuries, waivers and drops…'),
    e('h2', { className: 'sec-h', style: { padding: wide ? '14px 0 8px' : '14px 4px 8px' } }, 'More for this league'),
    e('div', { className: 'group', style: { margin: 0 } },
      e('button', { className: 'row', onClick: () => onOpenId('deep-dive', r.league) },
        e('div', { className: 'row-icon tint-blue' }, '🔍'), e('span', { className: 'row-text' }, e('span', { className: 'row-title' }, 'Team Deep Dive'), e('span', { className: 'row-sub' }, 'Roster, ages, strengths and needs')), e('span', { className: 'row-chev' }, '›'))),
    e('h2', { className: 'sec-h', style: { padding: wide ? '14px 0 8px' : '14px 4px 8px' } }, 'Notes'),
    e(NotesBlock, { league: r.league }),
    e(LeagueDebug, { league: r.league_id || r.league }));

  return e('div', null,
    e('div', { className: 'nav-header' },
      e('button', { className: 'nav-btn', onClick: onBack }, '‹ Back'),
      e('div', { className: 'nav-title' }, r.league, e(TitleMark, { r })),
      e('span', { style: { minWidth: 44 } })),
    e('div', { className: 'chips', style: { paddingTop: 2 } },
      e('span', { className: 'chip' }, r.team || 'You'),
      r.my_record && e('span', { className: 'chip' }, r.my_record),
      r.bracket !== 'regular' && e('span', { className: 'chip', style: { color: '#2fe0a0' } }, r.bracket === 'playoff' ? 'Playoffs' : 'Consolation'),
      e('span', { className: 'chip' }, `Week ${week}`)),
    e('div', { className: 'screen' },
      e(TitleShelf, { r }),
      wide ? e('div', { style: { display: 'grid', gridTemplateColumns: 'minmax(0,1fr) 340px', gap: 18, alignItems: 'start' } }, matchup, right)
           : e('div', null, matchup, right)));
}
