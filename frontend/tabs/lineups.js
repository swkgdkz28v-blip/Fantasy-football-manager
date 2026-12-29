/* Fantasy Manager — tabs/lineups.js
   The Lineups tab: its result screens and the list that opens them. Needs core.js loaded first. */

// an ignored league collapses to one line; tap it to open the full card again (it stays ignored)
const doneCard = (r, idx, total, D) => e('div', { key: r.league, onClick: () => D.expand(r), role: 'button', style: { display: 'flex', alignItems: 'center', gap: 10, padding: '8px 12px', marginBottom: 6, cursor: 'pointer',
    background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 10, opacity: 0.6 } },
  idx != null && e('span', { style: { fontFamily: 'Bebas Neue', fontSize: '1.2rem', color: 'var(--text3)', minWidth: 28, textAlign: 'center' } }, idx + 1),
  e('span', { style: { flex: 1, minWidth: 0, fontSize: 13, fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, e(TitleMark, { r, lead: true }), r.league),
  e('span', { style: { fontSize: 12, fontWeight: 800, color: 'var(--text3)', border: '1px solid var(--border)', borderRadius: 8, padding: '4px 10px', whiteSpace: 'nowrap' } }, '⊘ Ignored'),
  e('span', { style: { fontSize: 14, color: 'var(--text3)' } }, '▾'));
// shown at the top of an ignored card you've opened again
const collapseBar = (r, D) => D.expanded(r) && D.isDone(r) && e('div', { onClick: () => D.expand(r), role: 'button',
  style: { fontSize: 12, fontWeight: 700, color: 'var(--text3)', textAlign: 'right', marginBottom: 6, cursor: 'pointer' } }, '⊘ Ignored · collapse ▴');

// one-line summary of a league's moves: "Start Puka Nacua · bench Jaylen Waddle"
const moveLine = r => {
  if (r.lineup_only || !(r.moves || []).length) return (r.fa_upgrades || []).length ? `Free agent: ${r.fa_upgrades[0].fa.name} (+${r.fa_upgrades[0].gain})` : 'No lineup changes';
  const st = r.moves.filter(m => m.type === 'start'), bn = r.moves.filter(m => m.type === 'bench'), mv = r.moves.filter(m => m.type === 'move');
  const parts = [];
  if (st.length) parts.push(`Start ${st.map(m => m.player.name).join(', ')}`);
  if (bn.length) parts.push(`bench ${bn.map(m => m.player.name).join(', ')}`);
  if (!parts.length && mv.length) parts.push(mv.map(m => `${m.player.name} → ${m.to_slot}`).join(', '));
  return parts.join(' · ');
};
function FixRow({ r, idx, selected, onClick }) {
  const gain = r.lineup_only ? (r.fa_gain ? `+${r.fa_gain}` : '') : `+${r.gain?.toFixed(1)}`;
  const firstStart = (r.moves || []).find(m => m.type === 'start');
  return e('button', { className: 'sb-row', onClick, 'aria-pressed': !!selected,
      style: { background: selected ? '#f2f6ff' : undefined, borderLeft: `4px solid ${selected ? 'var(--accent4)' : 'transparent'}` } },
    e('span', { style: { fontFamily: 'Bebas Neue', fontSize: 20, color: '#8a94a6', minWidth: 20, textAlign: 'center' } }, idx + 1),
    firstStart ? e(PlayerPic, { p: firstStart.player, size: 36 }) : e(LeaguePic, { avatar: r.avatar, name: r.league, lid: r.league_id, size: 36 }),
    e('span', { style: { flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 2 } },
      e('span', { style: { fontSize: 14, fontWeight: 700, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, e(TitleMark, { r, lead: true }), r.league),
      e('span', { style: { fontSize: 12, color: 'var(--text3)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } }, moveLine(r))),
    gain && e('span', { style: { fontFamily: 'Bebas Neue', fontSize: 20, color: r.lineup_only ? 'var(--accent4)' : 'var(--accent)', background: r.lineup_only ? '#e6efff' : '#e3f6ee', borderRadius: 8, padding: '1px 8px' } }, gain));
}
function OptimalLineupView({ data }) {
  const D = useDone('optimal', data?.week, r => (r.moves || []).map(m => `${m.type}:${m.player?.id}`));
  const wide = useWide();
  const [openSet, setOpenSet] = useState(() => new Set());
  const [sel, setSel] = useState(null);
  if (!data) return null;
  const total = (data.results?.length || 0) + (data.optimal_leagues?.length || 0);
  const keyOf = r => r.league_id || r.league;
  const visible = (data.results || []).filter(r => D.show(r) && !D.collapsed(r));
  const firstOpen = visible[0] && keyOf(visible[0]);
  const isOpen = r => openSet.has(keyOf(r)) || (openSet.size === 0 && keyOf(r) === firstOpen);
  const toggle = r => setOpenSet(prev => { const n = new Set(prev.size === 0 && firstOpen ? [firstOpen] : prev); const k = keyOf(r); n.has(k) ? n.delete(k) : n.add(k); if (n.size === 0) n.add('__none__'); return n; });
  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: total, label: 'Leagues', color: 'var(--text2)' }),
      e(StatTile, { value: data.optimal_leagues?.length || 0, label: 'Already Optimal', color: 'var(--accent)' }),
      e(StatTile, { value: data.summary?.need_lineup_changes ?? (data.results?.length || 0), label: 'Lineup Changes', color: 'var(--accent3)' }),
      e(StatTile, { value: data.summary?.have_fa_upgrades ?? 0, label: 'FA Upgrades', color: 'var(--accent4)' })
    ),
    e(DoneBar, { D, rows: data.results || [] }),
    wide && (data.results || []).length > 0 ? e('div', { style: { display: 'grid', gridTemplateColumns: 'minmax(0, 380px) minmax(0, 1fr)', gap: 16, alignItems: 'start' } },
      e('div', { className: 'sb-list', style: { margin: 0 } },
        (data.results || []).map((r, idx) => !D.show(r) ? null : D.collapsed(r) ? e('div', { key: keyOf(r), style: { padding: '6px 8px 0' } }, doneCard(r, idx, data.results.length, D))
          : e(FixRow, { key: keyOf(r), r, idx, selected: keyOf(r) === (sel || firstOpen), onClick: () => setSel(keyOf(r)) }))),
      e('div', { style: { position: 'sticky', top: 70 } },
        (() => { const k = sel || firstOpen; const idx = (data.results || []).findIndex(r => keyOf(r) === k); return idx >= 0 ? detail(data.results[idx], idx) : e('div', { className: 'empty' }, 'Every league is handled.'); })()))
    : data.results?.map((r, idx) => !D.show(r) ? null : D.collapsed(r)
      ? doneCard(r, idx, data.results.length, D)
      : isOpen(r) ? e('div', { key: keyOf(r) }, detail(r, idx, () => toggle(r)))
      : e('div', { key: keyOf(r), className: 'sb-list', style: { margin: '0 0 8px' } }, e(FixRow, { r, idx, onClick: () => toggle(r) }))),
    data.results?.length > 0 && e('div', { style: { fontSize: 10, color: 'var(--text3)', margin: '10px 0' } },
      data.weeks_completed > 0
        ? `Lineup ranked on week projections (actual points once a player has played). Season average ± std dev per game played (${data.weeks_completed} week${data.weeks_completed === 1 ? '' : 's'} of stats) shown for reference.`
        : 'Lineup ranked on week projections. No completed weeks yet, so no season averages.'),
    data.optimal_leagues?.length > 0 && e(Card, { borderColor: 'var(--accent)' },
      e('div', { style: { fontSize: 11, textTransform: 'uppercase', letterSpacing: 1, color: 'var(--accent)', marginBottom: 8 } }, `✅ Already Optimal (${data.optimal_leagues.length})`),
      data.optimal_leagues.map(l => e('div', { key: l.league, style: { display: 'flex', justifyContent: 'space-between', padding: '5px 0', borderBottom: '1px solid var(--border)', fontSize: 12 } },
        e('span', null, l.league, l.team ? e('span', { style: { color: 'var(--text3)', fontSize: 10 } }, ` · ${l.team}`) : null),
        e('span', { style: { fontWeight: 700, color: 'var(--accent)' } }, `${l.pts} pts`)
      ))
    )
  );
  function detail(r, idx, onCollapse) {
    return e(Card, { key: r.league, borderColor: D.changed(r) ? 'var(--accent3)' : r.lineup_only ? 'var(--accent4)' : undefined },
      collapseBar(r, D),
      onCollapse && !D.isDone(r) && e('button', { onClick: onCollapse, style: { float: 'right', marginLeft: 8, fontSize: 12, fontWeight: 700, color: 'var(--text3)', background: 'none', border: 'none', cursor: 'pointer', minHeight: 32 } }, 'collapse ▴'),
      D.changed(r) && e(ChangedNote),
      e('div', { className: 'card-header' },
        e('div', { style: { display: 'flex', alignItems: 'flex-start', gap: 10, minWidth: 0 } },
          // league counter: "3 of 33" so you know how many are left to update
          e('div', { style: { minWidth: 34, textAlign: 'center', flexShrink: 0 } },
            e('div', { style: { fontFamily: 'Bebas Neue', fontSize: '1.6rem', lineHeight: 1, color: 'var(--accent3)' } }, idx + 1),
            e('div', { style: { fontSize: 9, color: 'var(--text3)', whiteSpace: 'nowrap' } }, `of ${data.results.length}`)),
          e('div', { style: { minWidth: 0 } }, e('div', { className: 'card-title' }, r.league, e(TitleMark, { r: r })), r.team && e('div', { className: 'card-subtitle' }, r.team))),
        e('div', { style: { textAlign: 'right' } },
          e('div', { style: { fontFamily: 'Bebas Neue', fontSize: '1.6rem', color: 'var(--accent)' } }, r.optimal_pts?.toFixed(1)),
          e('div', { style: { fontSize: 10, color: 'var(--text3)' } }, 'optimal pts'),
          !r.lineup_only && e('div', { style: { fontSize: 11, color: 'var(--accent3)' } }, `+${r.gain?.toFixed(1)} vs current`),
          r.fa_gain > 0 && e('div', { style: { fontSize: 11, color: 'var(--accent4)' } }, `+${r.fa_gain} more via FAs`),
          r.locked_count > 0 && e('div', { style: { fontSize: 10, color: 'var(--text3)' } }, `🔒 ${r.locked_count} locked (played)`)
        )
      ),
      r.lineup_only && e('div', { style: { fontSize: 11, color: 'var(--text3)', marginBottom: 8 } }, 'Roster lineup is already optimal — free agents below would improve it.'),
      e(MovesList, { moves: r.moves, ptsKey: 'pts' }),
      e(LeagueActions, { D, r }),
      r.fa_upgrades?.length > 0 && e('div', { style: { marginBottom: 12 } },
        e('div', { style: { fontSize: 10, textTransform: 'uppercase', letterSpacing: 1, color: 'var(--accent4)', marginBottom: 6 } }, r.taxi_upgrades > 0 ? '🚕 Taxi / 🆓 Free Agent Upgrades' : '🆓 Free Agent Upgrades'),
        r.fa_upgrades.map((u, i) => e('div', { key: i, style: { display: 'flex', alignItems: 'center', gap: 8, padding: '8px 10px', background: 'rgba(92,158,255,0.06)', border: '1px solid rgba(92,158,255,0.3)', borderRadius: 8, marginBottom: 4 } },
          e('span', { style: { fontSize: 10, fontWeight: 800, color: u.fa.source === 'taxi' ? 'var(--accent3)' : 'var(--accent4)', minWidth: 54 } }, `${u.fa.source === 'taxi' ? '🚕' : '+'} ${u.slot}`),
          e(PosBadge, { pos: u.fa.position }),
          e('div', { style: { flex: 1, minWidth: 0 } },
            e('div', { style: { fontSize: 12, fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, `${u.fa.name} (${u.fa.team})`, u.fa.injury_status ? e('span', { style: { fontSize: 9, color: 'var(--accent3)' } }, ` ${u.fa.injury_status}`) : null),
            e('div', { style: { fontSize: 10, color: 'var(--text3)' } }, `${u.fa.source === 'taxi' ? 'promote from taxi · ' : 'free agent · '}${u.current ? `over ${u.current.name} (${u.current.pts})` : 'fills empty slot'}`)),
          e('span', { style: { fontSize: 12, fontWeight: 700, color: 'var(--accent4)' } }, `${u.fa.pts} (+${u.gain})`)
        ))
      ),
      e('details', null,
      e('summary', { style: { fontSize: 10, textTransform: 'uppercase', letterSpacing: 1, color: 'var(--text3)', marginBottom: 6, cursor: 'pointer' } }, 'Full optimal lineup'),
      r.lineup?.map((os, i) => {
        const p = os.player;
        if (!p) return e('div', { key: i, className: 'player-row', style: { opacity: 0.5 } }, e('span', { style: { fontSize: 10, color: 'var(--text3)', minWidth: 52 } }, os.slot), e('span', { style: { fontSize: 11, color: 'var(--accent2)' } }, 'Empty'));
        const ptColor = p.pts >= 20 ? 'var(--accent)' : p.pts >= 10 ? 'var(--text2)' : 'var(--accent2)';
        return e('div', { key: i, className: 'player-row', style: { opacity: os.locked ? 0.6 : 1, border: `1px solid ${!p.is_starter ? 'rgba(255,179,71,0.4)' : 'var(--border)'}` } },
          e('span', { style: { fontSize: 9, color: 'var(--text3)', minWidth: 52, textAlign: 'center' } }, os.locked ? `🔒 ${os.slot}` : os.slot),
          e(PosBadge, { pos: p.position }),
          e('span', { className: 'player-name' }, p.name),
          e('span', { className: 'player-team' }, p.team),
          !p.is_starter && e('span', { style: { fontSize: 9, color: 'var(--accent3)', fontWeight: 700 } }, '▲'),
          e('span', { style: { fontSize: 9, color: 'var(--text3)', textAlign: 'right', lineHeight: 1.3, whiteSpace: 'nowrap' } },
            e('div', null, os.locked ? 'actual' : `proj ${p.proj ?? p.pts}`),
            e('div', null, p.gp > 0 ? `avg ${p.avg}${p.std != null ? ` ±${p.std}` : ''} · ${p.gp} GP` : '0 GP')
          ),
          e('span', { className: 'player-pts', style: { color: ptColor } }, p.pts)
        );
      })));
  }
}

// ── UPGRADE RECS VIEW ─────────────────────────────────────────────────────────
function UpgradeRecsView({ data }) {
  if (!data?.results?.length) return e(Alert, { type: 'info' }, e('p', null, 'No data found.'));
  const hasUpgrades = data.results.filter(r => r.moves?.length > 0);
  const optimal = data.results.filter(r => !r.moves?.length);

  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: hasUpgrades.length, label: 'Need Changes', color: 'var(--accent3)' }),
      e(StatTile, { value: optimal.length, label: 'Optimal', color: 'var(--accent)' })
    ),
    hasUpgrades.map(r => e(Card, { key: r.league, borderColor: 'var(--accent3)' },
      e('div', { className: 'card-header' },
        e('div', null, e('div', { className: 'card-title' }, r.league, e(TitleMark, { r: r })), r.team && e('div', { className: 'card-subtitle' }, r.team)),
        e('div', { style: { textAlign: 'right' } },
          e('div', { style: { fontFamily: 'Bebas Neue', fontSize: '1.8rem', color: 'var(--accent3)', lineHeight: 1 } }, `+${r.gain?.toFixed(1)}`),
          e('div', { style: { fontSize: 11, color: 'var(--text3)' } }, 'floor pts gained')
        )
      ),
      e(MovesList, { moves: r.moves, ptsKey: 'week_pts', subKey: 'ytd_avg', title: `🔄 ${r.moves.length} move${r.moves.length === 1 ? '' : 's'}` }),
    )),
    hasUpgrades.length > 0 && e('div', { style: { fontSize: 11, color: 'var(--text3)', marginBottom: 10, lineHeight: 1.4 } },
      data.weeks_completed > 0
        ? 'Adj = floor × matchup. Floor is the lower of this week\'s projection and season average per game (projection only with 0 games). Matchup = points this week\'s opponent allows to that position vs the average defense: 🟢 8 easiest, 🔴 8 hardest.'
        : 'No completed weeks yet — recommendations use week projections only.'),
    optimal.length > 0 && e(Card, { borderColor: 'var(--accent)' },
      e('div', { style: { fontSize: 11, color: 'var(--accent)', marginBottom: 8, fontWeight: 700 } }, `✅ Already Optimal (${optimal.length})`),
      optimal.map(l => e('div', { key: l.league, style: { display: 'flex', justifyContent: 'space-between', padding: '5px 0', borderBottom: '1px solid var(--border)', fontSize: 12 } },
        e('span', null, l.league),
        e('span', { style: { color: 'var(--accent)', fontWeight: 700 } }, `${l.optimal_pts?.toFixed(1)} pts`)
      ))
    )
  );
}

// ── STARTER UPGRADES VIEW ─────────────────────────────────────────────────────
function StarterUpgradesView({ data }) {
  if (!data?.results?.length) return e(Alert, { type: 'info' }, e('p', null, 'No data found.'));
  const needsWork = data.results.filter(r => r.upgrades?.length > 0);
  const optimal = data.results.filter(r => r.optimal);

  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: needsWork.length, label: 'Need Changes', color: 'var(--accent3)' }),
      e(StatTile, { value: optimal.length, label: 'Optimal', color: 'var(--accent)' })
    ),
    needsWork.map(r => e(Card, { key: r.league, borderColor: 'var(--accent3)' },
      e('div', { className: 'card-header' },
        e('div', null, e('div', { className: 'card-title' }, r.league, e(TitleMark, { r: r })), r.team && e('div', { className: 'card-subtitle' }, r.team)),
        e('div', { style: { display: 'flex', gap: 4, flexWrap: 'wrap', justifyContent: 'flex-end' } },
          e(Tag, { color: 'orange' }, `${r.upgrades.length} slot${r.upgrades.length > 1 ? 's' : ''} to upgrade`),
          r.upgrades.some(u => u.zero_projection) && e(Tag, { color: 'red' }, `0️⃣ ${r.upgrades.filter(u => u.zero_projection).length} zero-pt`),
          r.locked_count > 0 && e(Tag, { color: 'gray' }, `🔒 ${r.locked_count} played`)
        )
      ),
      e(MovesList, { moves: r.moves, ptsKey: 'pts', title: '🔄 Roster Moves (no pickups needed)' }),
      r.upgrades.some(u => u.fa_upgrades?.length || u.zero_projection) && e('div', { style: { fontSize: 10, textTransform: 'uppercase', letterSpacing: 1, color: 'var(--accent4)', marginBottom: 6 } }, '🏷 Slot-By-Slot · Free Agent Options'),
      r.upgrades.map((u, i) => e('div', { key: i, style: { marginBottom: 14 } },
        e('div', { style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: 10, textTransform: 'uppercase', letterSpacing: 1, color: 'var(--text3)', marginBottom: 6, flexWrap: 'wrap' } },
          e('span', null, `${u.slot} · Currently: ${u.current_starter ? `${u.current_starter.name} (${u.current_starter.pts} pts)` : 'EMPTY'}`),
          u.zero_projection && e(Tag, { color: 'red' }, '0 PTS PROJECTED')
        ),
        u.bench_upgrades.map(p => e('div', { key: p.id, style: { display: 'flex', alignItems: 'center', gap: 8, padding: '8px 10px', background: 'rgba(0,229,160,0.06)', border: '1px solid rgba(0,229,160,0.3)', borderRadius: 8, marginBottom: 4 } },
          e(PosBadge, { pos: p.position }),
          e('div', { style: { flex: 1 } },
            e('div', { style: { fontSize: 12, fontWeight: 700 } }, p.name),
            e('div', { style: { fontSize: 10, color: 'var(--text3)' } }, `${p.team} · Already on your roster`)
          ),
          e('div', { style: { textAlign: 'right' } },
            e('div', { style: { fontSize: 13, fontWeight: 700, color: 'var(--accent)' } }, p.pts),
            e('div', { style: { fontSize: 10, color: 'var(--accent)' } }, `+${(p.pts - (u.current_starter?.pts || 0)).toFixed(1)}`)
          )
        )),
        u.fa_upgrades.map(p => e('div', { key: p.id, style: { display: 'flex', alignItems: 'center', gap: 8, padding: '8px 10px', background: 'rgba(92,158,255,0.06)', border: '1px solid rgba(92,158,255,0.3)', borderRadius: 8, marginBottom: 4 } },
          e(PosBadge, { pos: p.position }),
          e('div', { style: { flex: 1 } },
            e('div', { style: { fontSize: 12, fontWeight: 700 } }, p.name),
            e('div', { style: { fontSize: 10, color: 'var(--text3)' } }, `${p.team} · Free Agent`)
          ),
          e('div', { style: { textAlign: 'right' } },
            e('div', { style: { fontSize: 13, fontWeight: 700, color: 'var(--accent4)' } }, p.pts),
            e('div', { style: { fontSize: 10, color: 'var(--accent4)' } }, `+${(p.pts - (u.current_starter?.pts || 0)).toFixed(1)}`)
          )
        ))
      ))
    )),
    optimal.length > 0 && e(Card, { borderColor: 'var(--accent)' },
      e('div', { style: { fontSize: 11, color: 'var(--accent)', marginBottom: 8, fontWeight: 700 } }, `✅ Optimal Lineups (${optimal.length})`),
      optimal.map(l => e('div', { key: l.league, style: { fontSize: 12, padding: '4px 0', borderBottom: '1px solid var(--border)' } }, l.league))
    )
  );
}

// ── BENCH VS FA VIEW ──────────────────────────────────────────────────────────
function BenchVsFaView({ data }) {
  if (!data?.results?.length) return e(Alert, { type: 'info' }, e('p', null, 'No data found.'));
  const hasWork = data.results.filter(r => r.drops?.length || r.ir_moves?.length);
  const fine = data.results.filter(r => r.optimal);
  const sm = data.summary || {};
  const STATUS = { bye: ['BYE', 'orange'], injured: ['OUT', 'red'] };
  const side = (label, color, p, line) => e('div', null,
    e('div', { style: { fontSize: 10, color, fontWeight: 800, marginBottom: 4 } }, label),
    e('div', { style: { display: 'flex', alignItems: 'center', gap: 6 } },
      e(PosBadge, { pos: p.position }),
      e('div', { style: { minWidth: 0 } },
        e('div', { style: { fontSize: 14, fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, p.name),
        e('div', { style: { fontSize: 11, color: 'var(--text3)' } }, line))));
  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: sm.with_drops ?? hasWork.length, label: 'Leagues w/ Drops', color: 'var(--accent3)' }),
      e(StatTile, { value: sm.drops ?? 0, label: 'Drops', color: 'var(--accent2)' }),
      e(StatTile, { value: sm.ir_moves ?? 0, label: 'Move To IR', color: 'var(--accent4)' }),
      e(StatTile, { value: fine.length, label: 'Roster Fine', color: 'var(--accent)' })),
    hasWork.map(r => e(Card, { key: r.league, borderColor: r.drops.length ? 'var(--accent2)' : 'var(--accent4)' },
      e('div', { className: 'card-header' },
        e('div', null, e('div', { className: 'card-title' }, r.league, e(TitleMark, { r: r })), r.team && e('div', { className: 'card-subtitle' }, r.team)),
        e('div', { style: { display: 'flex', gap: 4, flexWrap: 'wrap', justifyContent: 'flex-end' } },
          r.drops.length > 0 && e(Tag, { color: 'red' }, `${r.drops.length} drop${r.drops.length > 1 ? 's' : ''}`),
          r.ir_moves.length > 0 && e(Tag, { color: 'blue' }, `${r.ir_moves.length} to IR`))),
      r.drops.map((d, i) => e('div', { key: i, className: 'swap-card', style: { marginBottom: 6 } },
        side('✂ DROP', 'var(--accent2)', d.drop,
          d.drop.status === 'active' ? `${d.drop.team} · ${d.drop.pts} pts` : `${d.drop.team} · ${STATUS[d.drop.status][0]} · avg ${d.drop.avg}`),
        e('div', { style: { textAlign: 'center' } },
          e('div', { style: { fontSize: 13, fontWeight: 800, color: 'var(--accent)' } }, `+${d.gain}`),
          e('div', { style: { fontSize: 9, color: 'var(--text3)' } }, d.drop.basis === 'season avg' ? 'vs avg' : 'gain')),
        side('➕ ADD', 'var(--accent)', d.add, `${d.add.team} · ${d.add.pts} pts`))),
      r.ir_moves.length > 0 && e('div', { style: { marginTop: 6 } },
        e('div', { style: { fontSize: 11, fontWeight: 800, color: 'var(--accent4)', marginBottom: 4 } },
          `🏥 Move to IR instead of dropping${r.ir_open ? ` · ${r.ir_open} IR slot${r.ir_open > 1 ? 's' : ''} open` : ' · IR is full'}`),
        r.ir_moves.map(p => e('div', { key: p.id, className: 'player-row' },
          e(PosBadge, { pos: p.position }),
          e('span', { className: 'player-name' }, p.name),
          e('span', { className: 'player-team' }, p.team),
          e(Tag, { color: 'red' }, (p.injury_status || '').toUpperCase()),
          e('span', { className: 'player-pts' }, `avg ${p.avg}`))))
    )),
    fine.length > 0 && e(Card, { borderColor: 'var(--accent)' },
      e('div', { style: { fontSize: 11, color: 'var(--accent)', marginBottom: 8, fontWeight: 700 } }, `✅ Roster Fine (${fine.length})`),
      fine.map(l => e('div', { key: l.league, style: { fontSize: 13, padding: '5px 0', borderBottom: '1px solid var(--border)' } }, l.league))),
    data.note && e('div', { style: { fontSize: 10, color: 'var(--text3)', marginTop: 8 } }, data.note)
  );
}

// ── WAIVER WATCH VIEW ─────────────────────────────────────────────────────────
function WaiverWatchView({ data }) {
  if (!data) return null;
  const sm = data.summary || {};
  const TREND = { rising: ['📈 Rising', 'var(--accent)'], fading: ['📉 Fading', 'var(--accent2)'], steady: ['➡ Steady', 'var(--text3)'] };
  const candRow = (c, i, showLeague) => e('div', { key: c.id + i, style: { padding: '8px 10px', background: 'var(--surface2, var(--surface))', border: '1px solid var(--border)', borderRadius: 8, marginBottom: 6 } },
    e('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
      e(PosBadge, { pos: c.position }),
      e('div', { style: { flex: 1, minWidth: 0 } },
        e('div', { style: { fontSize: 12, fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, c.name,
          c.under_radar && e('span', { style: { marginLeft: 6, fontSize: 9, color: 'var(--accent4)', fontWeight: 700 } }, 'UNDER RADAR')),
        e('div', { style: { fontSize: 10, color: 'var(--text3)' } }, `${c.team}${showLeague ? ` · ${c.league}` : ''} · proj ${c.proj} · avg ${c.avg}${c.std != null ? ` ±${c.std}` : ''} · last 2: ${c.recent} · ${c.gp} GP`)
      ),
      e('div', { style: { textAlign: 'right' } },
        e('div', { style: { fontSize: 14, fontWeight: 800, color: 'var(--accent)' } }, `+${c.gain}`),
        e('div', { style: { fontSize: 9, color: TREND[c.trend]?.[1] || 'var(--text3)' } }, TREND[c.trend]?.[0] || c.trend)
      )
    ),
    e('div', { style: { fontSize: 10, color: 'var(--text2)', marginTop: 4 } },
      `Replaces ${c.replaces?.name || 'empty slot'} at ${c.replaces?.slot} (floor ${c.replaces?.floor})`,
      c.drop_candidate ? ` · Drop ${c.drop_candidate.name} (${c.drop_candidate.position}, avg ${c.drop_candidate.avg}, ${c.drop_candidate.gp} GP)` : '',
      c.trending_adds > 0 ? ` · 🔥 ${c.trending_adds} adds/24h` : ''
    )
  );
  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: sm.leagues ?? 0, label: 'Leagues', color: 'var(--text2)' }),
      e(StatTile, { value: sm.leagues_with_pickups ?? 0, label: 'With Pickups', color: 'var(--accent3)' }),
      e(StatTile, { value: sm.total_candidates ?? 0, label: 'Candidates', color: 'var(--accent)' }),
      e(StatTile, { value: sm.under_radar ?? 0, label: 'Under Radar', color: 'var(--accent4)' })
    ),
    sm.top?.length > 0 && e(Card, { borderColor: 'var(--accent)' },
      e('div', { style: { fontSize: 11, textTransform: 'uppercase', letterSpacing: 1, color: 'var(--accent)', marginBottom: 8 } }, '🏆 Best Pickups Across All Leagues'),
      sm.top.map((c, i) => candRow(c, i, true))
    ),
    data.results?.filter(r => r.candidates?.length).map(r => e(Card, { key: r.league, borderColor: 'var(--accent3)' },
      e('div', { className: 'card-header' },
        e('div', null, e('div', { className: 'card-title' }, r.league, e(TitleMark, { r: r })), r.team && e('div', { className: 'card-subtitle' }, r.team)),
        e('div', { style: { textAlign: 'right' } },
          e('div', { style: { fontFamily: 'Bebas Neue', fontSize: '1.4rem', color: 'var(--accent)' } }, `+${r.best_gain}`),
          e('div', { style: { fontSize: 10, color: 'var(--text3)' } }, `${r.total_candidates} candidate${r.total_candidates === 1 ? '' : 's'}`)
        )
      ),
      r.candidates.map((c, i) => candRow(c, i, false))
    )),
    (() => { const none = data.results?.filter(r => !r.candidates?.length) || []; return none.length > 0 && e(Card, { borderColor: 'var(--accent)' },
      e('div', { style: { fontSize: 11, color: 'var(--accent)', fontWeight: 700, marginBottom: 6 } }, `✅ Nothing worth grabbing (${none.length})`),
      none.map(r => e('div', { key: r.league, style: { fontSize: 12, padding: '4px 0', borderBottom: '1px solid var(--border)' } }, r.league, r.team ? e('span', { style: { color: 'var(--text3)', fontSize: 10 } }, ` · ${r.team}`) : null))
    ); })(),
    data.note && e('div', { style: { fontSize: 10, color: 'var(--text3)', marginTop: 8 } }, data.note)
  );
}

// ── RESULTS VIEWS ─────────────────────────────────────────────────────────────

function AlertsView({ data, type }) {
  const D = useDone(`alert-${type}`, data?.week, r => (r.injured || r.questionable || r.on_bye || r.zero_starters || []).map(p => p.id));
  if (!data || !data.results?.length) return e(Alert, { type: 'success', title: '✅ All Clear' }, e('p', null, 'No issues found across your leagues.'));
  return e('div', null,
    e(DoneBar, { D, rows: data.results || [] }),
    data.results.map(r => !D.show(r) ? null : D.collapsed(r) ? doneCard(r, null, 0, D) : e(Card, { key: r.league, borderColor: D.changed(r) ? 'var(--accent3)' : 'var(--accent2)' },
      collapseBar(r, D),
      D.changed(r) && e(ChangedNote),
      e('div', { className: 'card-header' },
        e('div', null, e('div', { className: 'card-title' }, r.league, e(TitleMark, { r: r })), r.team && e('div', { className: 'card-subtitle' }, r.team)),
        e(Tag, { color: 'red' }, `${(r.injured || r.questionable || r.on_bye || r.zero_starters || []).length} flagged`)
      ),
      (r.injured || r.questionable || r.on_bye || r.zero_starters || []).map(p =>
        e('div', { key: p.id, className: 'player-row' },
          p.slot && e('span', { style: { fontSize: 9, color: 'var(--text3)', minWidth: 52, textAlign: 'center' } }, p.slot),
          e(PosBadge, { pos: p.position }),
          e('span', { className: 'player-name' }, p.name),
          e('span', { className: 'player-team' }, p.team),
          e(Tag, { color: 'red' }, (p.status || '').toUpperCase())
        )
      ),
      e(LeagueActions, { D, r })
    ))
  );
}

// ── NON-QB IN SUPERFLEX VIEW ──────────────────────────────────────────────────
function SuperflexView({ data }) {
  const D = useDone('superflex', data?.week, r => (r.flagged || []).map(f => `${f.id}:${f.level}`));
  if (!data) return null;
  const sm = data.summary || {};
  if (!sm.superflex_leagues) return e(Alert, { type: 'info' }, e('p', null, 'None of your active leagues have a Superflex slot.'));
  const LV = { fix: 'var(--accent2)', ok: 'var(--accent3)', info: 'var(--text3)' };
  const qbLine = (label, q) => q && e('div', { style: { fontSize: 11, color: 'var(--text3)', marginTop: 2 } },
    `${label}: ${q.name} (${q.team}) ${q.proj}${q.note ? ` · ${q.note}` : ''}`);
  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: sm.fixable ?? 0, label: 'Should Swap', color: 'var(--accent2)' }),
      e(StatTile, { value: sm.flagged ?? 0, label: 'Non-QB in SF', color: 'var(--accent3)' }),
      e(StatTile, { value: sm.clean ?? 0, label: 'QB in SF', color: 'var(--accent)' }),
      e(StatTile, { value: sm.superflex_leagues ?? 0, label: 'SF Leagues', color: 'var(--text)' })),
    !data.results?.length && e(Alert, { type: 'success', title: '✅ All Clear' }, e('p', null, 'Every Superflex slot has a QB in it.')),
    e(DoneBar, { D, rows: data.results || [] }),
    data.results?.map(r => !D.show(r) ? null : D.collapsed(r) ? doneCard(r, null, 0, D) : e(Card, { key: r.league, borderColor: r.fix ? 'var(--accent2)' : 'var(--accent3)' },
      collapseBar(r, D),
      D.changed(r) && e(ChangedNote),
      e('div', { className: 'card-header' },
        e('div', { style: { minWidth: 0 } }, e('div', { className: 'card-title' }, r.league, e(TitleMark, { r: r })), r.team && e('div', { className: 'card-subtitle' }, r.team)),
        e(Tag, { color: r.fix ? 'red' : 'orange' }, r.fix ? 'SWAP' : 'CHECK')),
      r.flagged.map(f => e('div', { key: f.id, style: { padding: '8px 0', borderTop: '1px solid var(--border)' } },
        e('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
          e('span', { style: { fontSize: 9, color: 'var(--text3)', minWidth: 40 } }, 'SF'),
          e(PosBadge, { pos: f.position }),
          e('span', { style: { flex: 1, minWidth: 0, fontSize: 14, fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, f.name),
          e('span', { style: { fontSize: 11, color: 'var(--text3)' } }, f.team),
          e('span', { style: { fontSize: 14, fontWeight: 700 } }, f.proj)),
        e('div', { style: { fontSize: 12, fontWeight: 700, color: LV[f.level], marginTop: 4 } }, f.verdict))),
      qbLine('Best bench QB', r.bench_qbs?.[0]),
      !r.bench_qbs?.length && e('div', { style: { fontSize: 11, color: 'var(--text3)', marginTop: 2 } }, 'No QB on your bench'),
      r.fa_qbs?.length > 0 && qbLine('Top FA QB', r.fa_qbs[0]),
      e(LeagueActions, { D, r }))),
    data.clean?.length > 0 && e('details', { className: 'card', style: { borderLeft: '3px solid var(--accent)' } },
      e('summary', { style: { cursor: 'pointer', fontSize: 13, fontWeight: 700, color: 'var(--accent)' } }, `✅ QB in every SF slot (${data.clean.length} league${data.clean.length === 1 ? '' : 's'})`),
      data.clean.map(c => e('div', { key: c.league, style: { fontSize: 12, padding: '6px 0', borderBottom: '1px solid var(--border)', color: 'var(--text2)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, c.league))),
    data.note && e('div', { style: { fontSize: 10, color: 'var(--text3)', marginTop: 8 } }, data.note));
}

// ── WEATHER WATCH VIEW ────────────────────────────────────────────────────────
// Same layout as Optimal Lineup: one numbered card per league that needs a change, in league order.
function WeatherWatchView({ data }) {
  const D = useDone('weather', data?.week, r => (r.swaps || []).map(w => `${w.in?.name}>${w.out?.name}`));
  if (!data) return null;
  const sm = data.summary || {};
  const LV = { bad: ['🌧️ Bad', 'var(--accent2)'], moderate: ['🌦️ Moderate', 'var(--accent3)'] };
  const ko = iso => iso ? new Date(iso).toLocaleString([], { weekday: 'short', hour: 'numeric', minute: '2-digit' }) : '';
  const flagged = (data.games || []).filter(g => g.level === 'bad' || g.level === 'moderate');
  const rest = (data.games || []).filter(g => !(g.level === 'bad' || g.level === 'moderate'));
  const upd = data.update || [];
  const STYLE = { start: { bg: 'rgba(0,229,160,0.06)', border: 'rgba(0,229,160,0.35)', color: 'var(--accent)', label: '▲ START' },
                  bench: { bg: 'rgba(255,92,92,0.06)', border: 'rgba(255,92,92,0.35)', color: 'var(--accent2)', label: '▼ BENCH' } };
  const stat = (label, value, color) => e('div', { style: { display: 'flex', flexDirection: 'column', minWidth: 54 } },
    e('span', { style: { fontSize: 10, color: 'var(--text3)', textTransform: 'uppercase', letterSpacing: 0.5 } }, label),
    e('span', { style: { fontSize: 15, fontWeight: 700, color: color || 'var(--text)' } }, value));
  // one move row, styled like Optimal Lineup's moves
  const move = (type, pl, slot, base, adj, level, summary, key) => { const st = STYLE[type];
    return e('div', { key, style: { padding: '10px 12px', background: st.bg, border: `1px solid ${st.border}`, borderRadius: 10, marginBottom: 6 } },
      e('div', { style: { display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 } },
        e('span', { style: { fontSize: 11, fontWeight: 800, color: st.color, padding: '2px 7px', border: `1px solid ${st.color}`, borderRadius: 5, whiteSpace: 'nowrap' } }, st.label),
        e(PosBadge, { pos: pl.position }),
        e('span', { style: { fontSize: 15, fontWeight: 700, flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, pl.name)),
      e('div', { style: { fontSize: 12, color: 'var(--text2)', marginBottom: 8 } }, `${pl.team || 'FA'} · ${type === 'start' ? 'into' : 'out of'} ${slot}`),
      e('div', { style: { display: 'flex', gap: 18, flexWrap: 'wrap', alignItems: 'flex-end' } },
        stat('Proj', base),
        level ? stat('Weather adj', adj, st.color) : stat('Weather', 'Clear', 'var(--text2)'),
        level && stat('Weather', LV[level][0], LV[level][1])),
      level && summary && e('div', { style: { fontSize: 11, color: LV[level][1], marginTop: 6 } }, summary)); };
  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: sm.leagues_to_update ?? upd.length, label: 'Leagues to Update', color: 'var(--accent3)' }),
      e(StatTile, { value: sm.affected_starts ?? 0, label: 'Starts Affected', color: 'var(--accent4)' }),
      e(StatTile, { value: sm.bad_games ?? 0, label: 'Bad-Weather Games', color: 'var(--accent2)' }),
      e(StatTile, { value: sm.moderate_games ?? 0, label: 'Moderate Games', color: 'var(--accent3)' })),
    // penalties this run used (the user's own values if they changed them in Weather Impact)
    data.penalties && e('div', { style: { fontSize: 11, color: 'var(--text3)', margin: '0 0 8px' } },
      `${data.custom ? '⚙️ Your penalties' : 'Penalties'} — Bad: ` + ['QB', 'WR', 'TE', 'K'].map(p => `${p} −${+(data.penalties.bad[p] * 100).toFixed(1)}%`).join(' · ')
      + ' | Moderate: ' + ['QB', 'WR', 'TE', 'K'].map(p => `${p} −${+(data.penalties.moderate[p] * 100).toFixed(1)}%`).join(' · ')
      + ' (change in Dynasty → Weather Impact)'),
    // weather strip: tap for every game's forecast
    e('details', { className: 'card', style: { padding: '10px 12px' } },
      e('summary', { style: { cursor: 'pointer', fontSize: 12, lineHeight: 1.5 } },
        flagged.length
          ? flagged.map((g, i) => e('span', { key: g.home, style: { color: LV[g.level][1], fontWeight: 700 } }, `${i ? ' · ' : ''}${g.level === 'bad' ? '🌧️' : '🌦️'} ${g.away} @ ${g.home}: ${g.summary}`))
          : e('span', { style: { color: 'var(--text2)' } }, sm.pending ? `☀️ No bad weather in games with a forecast yet (${sm.pending} more than 5 days out)` : '☀️ No outdoor game has a Moderate or Bad forecast'),
        e('span', { style: { color: 'var(--text3)' } }, '  · all games ›')),
      e('div', { style: { marginTop: 8 } }, [...flagged, ...rest].map(g => e('div', { key: g.home, style: { padding: '6px 0', borderTop: '1px solid var(--border)' } },
        e('div', { style: { display: 'flex', justifyContent: 'space-between', gap: 8, fontSize: 12 } },
          e('span', { style: { fontWeight: 700 } }, `${g.away} @ ${g.home}`),
          e('span', { style: { color: LV[g.level]?.[1] || 'var(--text3)', textAlign: 'right' } }, g.summary)),
        g.wind != null && e('div', { style: { fontSize: 10, color: 'var(--text3)' } },
          `${ko(g.kickoff)}${g.venue ? ` · ${g.venue}` : ''} · ${g.temp}°F · wind ${g.wind} mph${g.gust ? ` (gusts ${g.gust})` : ''}${g.snow_in ? ` · snow ${g.snow_in}"` : ''}${g.rain_in ? ` · rain ${g.rain_in}"` : ''}${g.model ? ` · model: ${g.model}` : ''}${g.conditions ? ` · ESPN: ${g.conditions}` : ''}`))))),
    // leagues to update, numbered like Optimal Lineup
    e(DoneBar, { D, rows: upd }),
    upd.map((r, idx) => !D.show(r) ? null : D.collapsed(r) ? doneCard(r, idx, upd.length, D) : e(Card, { key: r.league, borderColor: D.changed(r) ? 'var(--accent3)' : undefined },
      collapseBar(r, D),
      D.changed(r) && e(ChangedNote),
      e('div', { className: 'card-header' },
        e('div', { style: { display: 'flex', alignItems: 'flex-start', gap: 10, minWidth: 0 } },
          e('div', { style: { minWidth: 34, textAlign: 'center', flexShrink: 0 } },
            e('div', { style: { fontFamily: 'Bebas Neue', fontSize: '1.6rem', lineHeight: 1, color: 'var(--accent3)' } }, idx + 1),
            e('div', { style: { fontSize: 9, color: 'var(--text3)', whiteSpace: 'nowrap' } }, `of ${upd.length}`)),
          e('div', { style: { minWidth: 0 } }, e('div', { className: 'card-title' }, r.league, e(TitleMark, { r: r })), r.team && e('div', { className: 'card-subtitle' }, r.team))),
        e('div', { style: { textAlign: 'right' } },
          e('div', { style: { fontFamily: 'Bebas Neue', fontSize: '1.6rem', color: 'var(--accent)' } }, `+${r.swaps.reduce((t, w) => t + w.gain, 0).toFixed(1)}`),
          e('div', { style: { fontSize: 10, color: 'var(--text3)' } }, 'pts after weather'))),
      e('div', { style: { fontSize: 11, textTransform: 'uppercase', letterSpacing: 1, color: 'var(--accent3)', marginBottom: 6 } }, '🌧️ Weather Moves'),
      r.swaps.map((w, i) => e('div', { key: i },
        move('start', w.in, w.slot, w.in.base ?? w.in.proj, w.in.proj, w.in.weather, w.in.summary ? `${w.in.summary} (already counted)` : null, 's' + i),
        move('bench', w.out, w.slot, w.out.proj, w.out.adj, w.out.level, w.out.summary, 'b' + i))),
      r.keep?.length > 0 && e('div', { style: { fontSize: 11, color: 'var(--text3)', marginTop: 4 } },
        'Also in weather, still your best option: ' + r.keep.map(k => `${k.name} (${k.proj} → ${k.adj})`).join(', ')),
      e(LeagueActions, { D, r }))),
    !upd.length && flagged.length > 0 && e(Alert, { type: 'success', title: '✅ No changes needed' }, e('p', null, 'Your starters in bad weather are still your best options.')),
    // collapsed: leagues with weather-hit starters but nothing better on the bench
    data.keep?.length > 0 && e('details', { className: 'card', style: { borderLeft: '3px solid var(--accent3)' } },
      e('summary', { style: { cursor: 'pointer', fontSize: 13, fontWeight: 700, color: 'var(--accent3)' } }, `🌦️ Keep as is (${data.keep.length}) — affected, but still the best option`),
      data.keep.map(l => e('div', { key: l.league, style: { fontSize: 12, padding: '6px 0', borderBottom: '1px solid var(--border)' } },
        e('div', { style: { fontWeight: 700, color: 'var(--text2)' } }, l.league),
        l.keep.map((k, i) => e('div', { key: i, style: { fontSize: 11, color: 'var(--text3)' } },
          `${k.slot} ${k.name} · ${k.proj} → ${k.adj} · ${LV[k.level]?.[0] || ''}${k.locked ? ' · 🔒 played' : ''}`))))),
    // collapsed: leagues with no weather impact (like Optimal Lineup's "Already Optimal")
    data.no_impact?.length > 0 && e('details', { className: 'card', style: { borderLeft: '3px solid var(--accent)' } },
      e('summary', { style: { cursor: 'pointer', fontSize: 13, fontWeight: 700, color: 'var(--accent)' } }, `✅ No weather impact (${data.no_impact.length})`),
      data.no_impact.map(n => e('div', { key: n, style: { fontSize: 12, padding: '6px 0', borderBottom: '1px solid var(--border)', color: 'var(--text2)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, n))),
    data.note && e('div', { style: { fontSize: 10, color: 'var(--text3)', marginTop: 8 } }, data.note));
}

// ── K / DEF LEAGUES VIEW ──────────────────────────────────────────────────────
function KDefLeaguesView({ data }) {
  if (!data) return null;
  const sm = data.summary || {};
  const [filter, setFilter] = useState('all');
  const rows = (data.results || []).filter(r => filter === 'all' || (filter === 'K' ? r.k_slots : filter === 'DEF' ? r.def_slots : r.issues));
  const flagged = rows.filter(r => r.issues > 0), clean = rows.filter(r => !r.issues);
  const btn = (id, label) => e('button', { key: id, onClick: () => setFilter(id), style: { flex: 1, padding: '8px 4px', fontSize: 12, fontWeight: 700, borderRadius: 8, border: `1px solid ${filter === id ? 'var(--accent)' : 'var(--border)'}`, background: filter === id ? 'var(--surface2)' : 'transparent', color: filter === id ? 'var(--text)' : 'var(--text3)' } }, label);
  const slotRow = (x, i) => e('div', { key: i, style: { padding: '8px 0', borderBottom: '1px solid var(--border)' } },
    e('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
      e(PosBadge, { pos: x.slot }),
      e('span', { style: { fontSize: 14, fontWeight: 700, flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, x.name || 'Empty slot'),
      x.issue && e(Tag, { color: 'red' }, x.issue),
      x.name && e('span', { style: { fontSize: 14, fontWeight: 700, color: x.proj > 0 ? 'var(--text)' : 'var(--accent2)' } }, x.proj)),
    e('div', { style: { fontSize: 11, color: 'var(--text3)', marginTop: 2 } },
      `${x.team || ''}${x.team ? ' · ' : ''}${x.rostered_at_pos} ${x.slot} rostered`,
      x.backup ? ` · backup ${x.backup.name} (${x.backup.proj})` : x.issue ? ' · no backup — check waivers' : ''));
  const card = r => e(Card, { key: r.league, borderColor: r.issues ? 'var(--accent2)' : 'var(--accent)' },
    e('div', { className: 'card-header' },
      e('div', null, e('div', { className: 'card-title' }, r.league, e(TitleMark, { r: r })), r.team && e('div', { className: 'card-subtitle' }, r.team)),
      e('div', { style: { fontSize: 11, color: 'var(--text3)', textAlign: 'right' } }, [r.k_slots ? `${r.k_slots} K` : null, r.def_slots ? `${r.def_slots} DEF` : null].filter(Boolean).join(' · '))),
    r.slots.map(slotRow));
  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: sm.with_k_or_def ?? 0, label: `K/DEF Leagues (of ${sm.leagues})`, color: 'var(--text)' }),
      e(StatTile, { value: sm.with_k ?? 0, label: 'Start a K', color: 'var(--accent4)' }),
      e(StatTile, { value: sm.with_def ?? 0, label: 'Start a DEF', color: 'var(--accent4)' }),
      e(StatTile, { value: sm.issues ?? 0, label: 'Slots Flagged', color: 'var(--accent2)' })),
    e('div', { style: { display: 'flex', gap: 6, marginBottom: 12 } }, btn('all', 'All'), btn('K', 'K'), btn('DEF', 'DEF'), btn('issues', '⚠️ Flagged')),
    flagged.map(card),
    clean.length > 0 && e(Card, { borderColor: 'var(--accent)' },
      e('div', { style: { fontSize: 11, textTransform: 'uppercase', letterSpacing: 1, color: 'var(--accent)', marginBottom: 6 } }, `✅ Set (${clean.length})`),
      clean.map(r => e('div', { key: r.league, style: { padding: '6px 0', borderBottom: '1px solid var(--border)', fontSize: 12 } },
        e('div', { style: { fontWeight: 700 } }, r.league, e('span', { style: { color: 'var(--text3)', fontWeight: 400, fontSize: 10 } }, r.team ? ` · ${r.team}` : '')),
        e('div', { style: { color: 'var(--text2)', fontSize: 11 } }, r.slots.map(x => `${x.slot}: ${x.name} (${x.proj})`).join(' · '))))),
    !rows.length && e(Alert, { type: 'info' }, e('p', null, 'No leagues match this filter.')),
    data.neither?.length > 0 && e('details', { style: { marginTop: 8 } },
      e('summary', { style: { fontSize: 11, color: 'var(--text3)', cursor: 'pointer' } }, `${data.neither.length} league${data.neither.length === 1 ? '' : 's'} with no K or DEF slot`),
      e('div', { style: { fontSize: 11, color: 'var(--text2)', lineHeight: 1.6, marginTop: 4 } }, data.neither.join(' · '))));
}

// ── LINEUPS TAB LIST ─────────────────────────────────────────────────────
FF.tab({ id: 'lineups', label: 'Lineups', icon: '⚡', groups: [
  { label: 'Set your lineups', features: [
    { id: 'optimal', title: 'Optimal Lineup', sub: 'Bench, free agent and taxi upgrades', icon: '⚡', tint: 'green',
      endpoint: '/analysis/optimal-lineup', view: OptimalLineupView, wide: 'own', badge: d => cnt((d.results || []).length, 'orange') },
    { id: 'upgrade', title: 'Upgrade Recs', sub: 'Ranked on floor (projection vs average)', icon: '🔼', tint: 'blue',
      endpoint: '/analysis/upgrade-recommendations', view: UpgradeRecsView,
      badge: d => cnt((d.results || []).filter(r => r.moves && r.moves.length).length, 'orange') },
    { id: 'starter-upgrades', title: 'Starter Upgrades', sub: 'Slot by slot: bench and free agents', icon: '⬆️', tint: 'blue',
      endpoint: '/analysis/starter-upgrades', view: StarterUpgradesView },
    { id: 'bench-vs-fa', title: 'Bench vs FA', sub: 'Free agents better than your bench', icon: '🔄', tint: 'purple',
      endpoint: '/analysis/bench-vs-fa', view: BenchVsFaView },
    { id: 'waiver-watch', title: 'Waiver Watch', sub: 'Free agents beating your starters', icon: '👀', tint: 'purple',
      endpoint: '/analysis/waiver-watch', view: WaiverWatchView, badge: d => d.summary && cnt(d.summary.leagues_with_pickups, 'green') },
  ]},
  { label: 'Problems to fix', features: [
    { id: 'injured', title: 'OUT / IR / Doubtful', sub: 'Starters who won’t (or likely won’t) play', icon: '🚨', tint: 'red',
      endpoint: '/alerts/injured-starters', view: AlertsView, viewProps: { type: 'injured' }, badge: d => cnt((d.results || []).length, 'red') },
    { id: 'questionable', title: 'Questionable', sub: 'Questionable starters (game-time decisions)', icon: '⚠️', tint: 'orange',
      endpoint: '/alerts/questionable-starters', view: AlertsView, viewProps: { type: 'questionable' }, badge: d => cnt((d.results || []).length, 'orange') },
    { id: 'weather', title: 'Weather Watch', sub: 'Bad-weather games and your starters in them', icon: '🌧️', tint: 'blue',
      endpoint: '/analysis/weather-watch', view: WeatherWatchView, body: () => ({ penalties: WxPen.get() }), badge: d => d.summary && cnt(d.summary.leagues_to_update, 'orange') },
    { id: 'sf-qb', title: 'Non-QB in Superflex', sub: 'RB/WR/TE starting in a Superflex slot', icon: '🏈', tint: 'orange',
      endpoint: '/alerts/superflex-non-qb', view: SuperflexView, badge: d => d.summary && cnt(d.summary.fixable, 'red') },
    { id: 'bye', title: 'Starters on Bye', sub: 'Byes still in a lineup', icon: '📅', tint: 'red',
      endpoint: '/alerts/starters-on-bye', view: AlertsView, viewProps: { type: 'bye' }, badge: d => cnt((d.results || []).length, 'red') },
    { id: 'open', title: 'Open Spots', sub: 'Empty starting slots', icon: '⭕', tint: 'red',
      endpoint: '/alerts/open-starter-spots', view: AlertsView, viewProps: { type: 'open' }, badge: d => cnt((d.results || []).length, 'red') },
    { id: 'zero-proj', title: 'Zero-Point Starters', sub: 'Starters projected for nothing', icon: '0️⃣', tint: 'orange',
      endpoint: '/alerts/zero-projection-starters', view: AlertsView, viewProps: { type: 'zero-proj' }, badge: d => cnt((d.results || []).length, 'orange') },
    { id: 'k-def', title: 'K / DEF Leagues', sub: 'Kicker and defense slots, flagged', icon: '🦵', tint: 'blue',
      endpoint: '/analysis/k-def-leagues', view: KDefLeaguesView, badge: d => d.summary && cnt(d.summary.issues, 'red') },
  ]},
]});
