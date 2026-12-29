/* Fantasy Manager — tabs/trophies.js
   Trophy Case: every championship you've won on Sleeper, across all leagues and seasons, newest first.
   This season's titles show right away; past seasons are filled in by the server overnight (about 4 AM). */

// a large gold championship trophy (drawn here, so it looks the same everywhere)
const BigTrophy = ({ size = 84 }) => e('svg', { width: size, height: size, viewBox: '0 0 64 64', 'aria-hidden': true, style: { display: 'block', flex: 'none' } },
  e('path', { d: 'M18 12 C9 12 7 17 8 21 C9 27 14 30 20 31', fill: 'none', stroke: GOLD.dark, strokeWidth: 3.2, strokeLinecap: 'round' }),
  e('path', { d: 'M46 12 C55 12 57 17 56 21 C55 27 50 30 44 31', fill: 'none', stroke: GOLD.dark, strokeWidth: 3.2, strokeLinecap: 'round' }),
  e('path', { d: 'M17 8 H47 V20 C47 30 40 37 32 37 C24 37 17 30 17 20 Z', fill: GOLD.fill, stroke: GOLD.dark, strokeWidth: 2, strokeLinejoin: 'round' }),
  e('path', { d: 'M22 12 V20 C22 25 25 29 28 31', fill: 'none', stroke: GOLD.light, strokeWidth: 2.6, strokeLinecap: 'round' }),
  e('path', { d: 'M32 15.5 l2.1 4.3 4.7.7 -3.4 3.3 .8 4.7 -4.2-2.2 -4.2 2.2 .8-4.7 -3.4-3.3 4.7-.7 z', fill: GOLD.light, stroke: GOLD.dark, strokeWidth: 1, strokeLinejoin: 'round' }),
  e('path', { d: 'M28.5 37 H35.5 L37 46 H27 Z', fill: GOLD.fill, stroke: GOLD.dark, strokeWidth: 2, strokeLinejoin: 'round' }),
  e('rect', { x: 20, y: 46, width: 24, height: 6, rx: 1.5, fill: GOLD.fill, stroke: GOLD.dark, strokeWidth: 2 }),
  e('rect', { x: 16, y: 52, width: 32, height: 6, rx: 1.5, fill: '#3a2a00', stroke: '#241900', strokeWidth: 1.5 }),
  e('rect', { x: 24, y: 53.8, width: 16, height: 2.4, rx: 0.6, fill: GOLD.light }));

const recordText = t => t.wins == null ? null : `${t.wins}-${t.losses}${t.ties ? `-${t.ties}` : ''}`;

function TrophyCaseView({ data }) {
  const items = data.trophies || [];
  const seasons = Object.entries(data.by_season || {}).sort((a, b) => String(b[0]).localeCompare(String(a[0])));
  const note = !data.history_ready
    ? 'Past seasons are looked up overnight (about 4 AM) and will appear here after that. This season’s titles show now.'
    : `Past seasons last checked ${new Date(data.last_run * 1000).toLocaleDateString([], { month: 'short', day: 'numeric' })}.`;
  return e('div', null,
    e('div', { className: 'card span-all', style: { display: 'flex', alignItems: 'center', gap: 16, borderTop: `4px solid ${GOLD.ring}`, gridColumn: '1 / -1' } },
      e(BigTrophy, { size: 64 }),
      e('div', { style: { flex: 1, minWidth: 0 } },
        e('div', { style: { fontFamily: 'Bebas Neue', fontSize: 40, lineHeight: 1, color: GOLD.dark } }, items.length),
        e('div', { style: { fontSize: 14, fontWeight: 800 } }, items.length === 1 ? 'Championship' : 'Championships'),
        seasons.length > 0 && e('div', { style: { display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 8 } },
          seasons.map(([s, n]) => e('span', { key: s, style: { fontSize: 12, fontWeight: 800, color: GOLD.dark, background: '#FFF6D6', border: `1px solid ${GOLD.ring}`, borderRadius: 6, padding: '2px 8px' } },
            `${s}${n > 1 ? ` ×${n}` : ''}`))))),
    items.length === 0 && e('div', { className: 'card span-all', style: { textAlign: 'center', color: 'var(--text3)', fontSize: 14 } },
      data.history_ready ? 'No championships yet. This is where they’ll go.' : 'No titles found yet for this season.'),
    items.map(t => e('div', { key: t.league_id, className: 'card', style: { display: 'flex', alignItems: 'center', gap: 14 } },
      e('div', { style: { background: '#FFF6D6', borderRadius: 14, padding: 8, border: `1px solid ${GOLD.ring}` } }, e(BigTrophy, { size: 84 })),
      e('div', { style: { flex: 1, minWidth: 0 } },
        e('div', { style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: 11, fontWeight: 800, letterSpacing: 0.8, color: GOLD.dark } }, 'CHAMPION',
          t.current && e('span', { style: { color: '#fff', background: GOLD.dark, borderRadius: 6, padding: '1px 6px', fontSize: 10 } }, 'THIS SEASON')),
        e('div', { style: { fontFamily: 'Bebas Neue', fontSize: 36, lineHeight: 1, color: GOLD.dark } }, t.season),
        e('div', { style: { display: 'flex', alignItems: 'center', gap: 8, marginTop: 6, minWidth: 0 } },
          e(Pic, { src: avatarImg(t.avatar), name: t.league, size: 24, round: false }),
          e('span', { style: { fontSize: 15, fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, t.league)),
        e('div', { style: { display: 'flex', gap: 14, marginTop: 8 } },
          recordText(t) && e('div', null, e('div', { style: { fontSize: 10, fontWeight: 800, letterSpacing: 0.6, color: 'var(--text3)' } }, 'RECORD'),
            e('div', { style: { fontSize: 18, fontWeight: 800 } }, recordText(t))),
          t.fpts != null && t.fpts > 0 && e('div', null, e('div', { style: { fontSize: 10, fontWeight: 800, letterSpacing: 0.6, color: 'var(--text3)' } }, 'POINTS FOR'),
            e('div', { style: { fontSize: 18, fontWeight: 800 } }, Number(t.fpts).toLocaleString(undefined, { maximumFractionDigits: 1 }))))))),
    e('div', { className: 'sheet-note span-all', style: { padding: '4px 4px 0' } }, note));
}

FF.tab({ id: 'trophies', label: 'Trophies', icon: '👑', groups: [
  { label: 'Trophy case', features: [
    { id: 'trophy-case', title: 'Trophy Case', sub: 'Every championship you’ve won, all leagues and seasons', icon: '👑', tint: 'orange',
      endpoint: '/analysis/trophies', view: TrophyCaseView, badge: d => d.total ? { n: d.total, color: 'orange' } : null },
  ] },
] });
