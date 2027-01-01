/* Fantasy Manager — tabs/roster.js
   The Roster tab: its result screens and the list that opens them. Needs core.js loaded first. */

// ── IR-ELIGIBLE VIEW ──────────────────────────────────────────────────────────
function IrEligibleView({ data }) {
  if (!data) return null;
  const sm = data.summary || {};
  const withElig = (data.results || []).filter(r => r.eligible?.length);
  const onlyNot = (data.results || []).filter(r => !r.eligible?.length && r.not_eligible?.length);
  const row = (p, color) => e('div', { key: p.id, className: 'player-row' },
    e('span', { style: { fontSize: 9, color: p.role === 'starter' ? 'var(--accent3)' : 'var(--text3)', minWidth: 46, textAlign: 'center', fontWeight: p.role === 'starter' ? 700 : 400 } }, p.role.toUpperCase()),
    e(PosBadge, { pos: p.position }),
    e('span', { className: 'player-name' }, p.name, p.injury ? e('span', { style: { fontSize: 10, color: 'var(--text3)' } }, ` · ${p.injury}`) : null),
    e('span', { className: 'player-team' }, p.team),
    e(Tag, { color }, p.status));
  if (!withElig.length && !onlyNot.length) return e(Alert, { type: 'success', title: '✅ All Clear' }, e('p', null, 'No IR-eligible players sitting outside the IR slot.'));
  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: sm.eligible_players ?? 0, label: 'IR-Eligible, Not On IR', color: 'var(--accent2)' }),
      e(StatTile, { value: sm.can_move_now ?? 0, label: 'Can Move Now', color: 'var(--accent)' }),
      e(StatTile, { value: sm.ir_full ?? 0, label: 'IR Full', color: 'var(--accent3)' }),
      e(StatTile, { value: sm.no_ir_slot ?? 0, label: 'No IR Slot', color: 'var(--text3)' })
    ),
    withElig.map(r => e(Card, { key: r.league, borderColor: r.ir_open > 0 ? 'var(--accent)' : 'var(--accent2)' },
      e('div', { className: 'card-header' },
        e('div', null, e('div', { className: 'card-title' }, r.league, e(TitleMark, { r: r })), r.team && e('div', { className: 'card-subtitle' }, r.team)),
        e('div', { style: { textAlign: 'right' } },
          e('div', { style: { fontSize: 12, fontWeight: 800, color: r.ir_open > 0 ? 'var(--accent)' : 'var(--accent2)' } }, `IR ${r.ir_used}/${r.ir_slots}`),
          e('div', { style: { fontSize: 10, color: 'var(--text3)' } }, `allows ${r.allowed_statuses.join(', ')}`))
      ),
      e('div', { style: { fontSize: 11, color: 'var(--text2)', marginBottom: 8, fontWeight: 700 } }, r.action),
      r.eligible.map(p => row(p, 'red')),
      r.not_eligible?.length > 0 && e('details', { style: { marginTop: 6 } },
        e('summary', { style: { fontSize: 10, color: 'var(--text3)', cursor: 'pointer' } }, `${r.not_eligible.length} out but not IR-eligible here`),
        r.not_eligible.map(p => row(p, 'yellow')))
    )),
    onlyNot.length > 0 && e(Card, { borderColor: 'var(--text3)' },
      e('div', { style: { fontSize: 11, textTransform: 'uppercase', letterSpacing: 1, color: 'var(--text3)', marginBottom: 6 } }, `Out but not IR-eligible (${onlyNot.length} leagues) — hold or drop`),
      onlyNot.map(r => e('div', { key: r.league, style: { fontSize: 11, padding: '4px 0', borderBottom: '1px solid var(--border)' } },
        e('b', null, r.league), e('span', { style: { color: 'var(--text3)' } }, ` · ${r.not_eligible.map(p => `${p.name} (${p.status}${p.role === 'starter' ? ', starting!' : ''})`).join(', ')}`)))
    ),
    data.note && e('div', { style: { fontSize: 10, color: 'var(--text3)', marginTop: 8 } }, data.note)
  );
}

// ── ILLEGAL IR VIEW ───────────────────────────────────────────────────────────
function IrIneligibleView({ data }) {
  if (!data) return null;
  const sm = data.summary || {};
  if (!data.results?.length) return e(Alert, { type: 'success', title: '✅ All Clear' },
    e('p', null, `Checked ${sm.leagues_checked ?? 0} leagues (${sm.leagues_with_ir ?? 0} with someone on IR) — every IR player is eligible.`));
  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: sm.leagues_flagged ?? 0, label: 'Leagues Locked', color: 'var(--accent2)' }),
      e(StatTile, { value: sm.players ?? 0, label: 'Ineligible On IR', color: 'var(--accent2)' }),
      e(StatTile, { value: sm.need_drop ?? 0, label: 'Need A Drop', color: 'var(--accent3)' }),
      e(StatTile, { value: sm.leagues_checked ?? 0, label: 'Leagues Checked', color: 'var(--text3)' })),
    e(Alert, { type: 'warning' }, e('p', null, 'Sleeper blocks adds, drops and trades in these leagues until the player is moved out of IR.')),
    data.results.map(r => e(Card, { key: r.league, borderColor: 'var(--accent2)' },
      e('div', { className: 'card-header' },
        e('div', null, e('div', { className: 'card-title' }, r.league, e(TitleMark, { r: r })), r.team && e('div', { className: 'card-subtitle' }, r.team)),
        e('div', { style: { fontSize: 11, color: 'var(--text3)', textAlign: 'right' } }, `IR allows ${r.allowed_statuses.join(', ')}`)),
      r.ineligible.map(p => e('div', { key: p.id, style: { padding: '8px 0', borderBottom: '1px solid var(--border)' } },
        e('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
          e(PosBadge, { pos: p.position }),
          e('span', { style: { fontSize: 14, fontWeight: 700, flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, p.name),
          e(Tag, { color: p.status === 'HEALTHY' ? 'green' : 'yellow' }, p.status)),
        e('div', { style: { fontSize: 11, color: 'var(--text3)', marginTop: 2 } }, `${p.team} · ${p.why}${p.proj > 0 ? ` · proj ${p.proj} this week` : ''}`))),
      e('div', { style: { fontSize: 13, fontWeight: 700, color: 'var(--text)', margin: '10px 0 4px' } }, `Fix: ${r.fix}`),
      r.drop_candidates.length > 0 && e('div', { style: { fontSize: 12, color: 'var(--text2)' } },
        'Weakest bench to drop: ', r.drop_candidates.map(d => `${d.name} (${d.position}, ${d.proj})`).join(', ')),
      r.swap_in.length > 0 && e('div', { style: { fontSize: 12, color: 'var(--text2)', marginTop: 4 } },
        'Could take the IR slot: ', r.swap_in.map(d => `${d.name} (${d.status})`).join(', '))
    )),
    data.note && e('div', { style: { fontSize: 10, color: 'var(--text3)', marginTop: 8 } }, data.note));
}

function PositionNeedsView({ data }) {
  if (!data?.needs_by_pos || !Object.keys(data.needs_by_pos).length) return e(Alert, { type: 'success', title: '✅ All Positions Covered' }, e('p', null, 'Every position has at least starter depth.'));
  const GRADE_COLOR = { Empty: '#b81f1f', Underfilled: 'var(--accent2)', 'No Depth': 'var(--accent3)', Thin: 'var(--accent4)', 'Flex Short': 'var(--accent2)' };
  return e('div', null,
    Object.entries(data.needs_by_pos).map(([pos, needs]) =>
      e(Card, { key: pos, borderColor: POS_COLORS[pos] },
        e('div', { style: { display: 'flex', alignItems: 'center', gap: 10, marginBottom: 10 } },
          e(PosBadge, { pos }),
          e('span', { style: { fontSize: 14, fontWeight: 700, color: POS_COLORS[pos] } }, `${pos} — ${needs.length} league${needs.length > 1 ? 's' : ''} need attention`)
        ),
        needs.map(n => e('div', { key: n.league, style: { padding: '9px 12px', background: 'var(--bg)', border: '1px solid var(--border)', borderLeft: `3px solid ${GRADE_COLOR[n.grade] || 'var(--text3)'}`, borderRadius: 8, marginBottom: 6 } },
          e('div', { style: { display: 'flex', justifyContent: 'space-between', marginBottom: 5 } },
            e('div', null, e('div', { style: { fontWeight: 700, fontSize: 13 } }, n.league), n.team && e('div', { style: { fontSize: 11, color: 'var(--text2)' } }, n.team)),
            e('div', { style: { textAlign: 'right' } },
              e('div', { style: { fontSize: 11, fontWeight: 700, color: GRADE_COLOR[n.grade] } }, n.grade),
              e('div', { style: { fontSize: 10, color: 'var(--text3)' } }, `${n.owned} owned · need ${n.min_needed ?? n.needed} (${n.needed} slot${n.needed !== 1 ? 's' : ''}${n.flex_need ? ` + ${n.flex_need} flex` : ''}${n.min_needed > (n.needed + (n.flex_need || 0)) ? ` + ${n.min_needed - n.needed - (n.flex_need || 0)} depth` : ''})`)
            )
          ),
          n.format_notes?.length > 0 && e('div', { style: { display: 'flex', gap: 4, flexWrap: 'wrap', marginBottom: 5 } },
            n.format_notes.map((note, i) => e(Tag, { key: i, color: 'blue' }, note))
          ),
          n.players?.length > 0
            ? e('div', { style: { display: 'flex', flexWrap: 'wrap', gap: 4 } },
                n.players.map(p => e('span', { key: p.id, style: { display: 'inline-flex', alignItems: 'center', gap: 4, padding: '3px 8px', background: 'var(--surface2)', border: '1px solid var(--border)', borderRadius: 5, fontSize: 11 } }, p.name, e('span', { style: { color: 'var(--text3)' } }, p.team)))
              )
            : e('div', { style: { fontSize: 11, color: 'var(--accent2)' } }, `No ${pos} players on roster`)
        ))
      )
    )
  );
}

// ── BYE PLANNER VIEW ──────────────────────────────────────────────────────────
function ByePlannerView({ data }) {
  if (!data) return null;
  const sm = data.summary || {};
  const maxW = Math.max(...(sm.by_week || []).map(w => w.leagues), 1);
  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: sm.leagues_with_holes ?? 0, label: "Can't Fill A Week", color: 'var(--accent2)' }),
      e(StatTile, { value: sm.leagues_thin ?? 0, label: 'Thin Weeks Only', color: 'var(--accent3)' }),
      e(StatTile, { value: sm.worst_week ? `Wk ${sm.worst_week}` : '—', label: 'Worst Week', color: 'var(--accent2)' }),
      e(StatTile, { value: sm.leagues ?? 0, label: 'Leagues', color: 'var(--text3)' })),
    (sm.by_week || []).length > 0 && e(Card, null,
      secTitle(`Leagues that can't field a lineup, week ${data.from_week} onward`),
      (sm.by_week || []).map(w => e('div', { key: w.week, style: { marginBottom: 8 } },
        e('div', { style: { display: 'flex', justifyContent: 'space-between', fontSize: 12, marginBottom: 2 } },
          e('b', null, `Week ${w.week}`), e('span', { style: { color: 'var(--text3)' } }, `${w.leagues} league${w.leagues === 1 ? '' : 's'} · byes: ${w.bye_teams.join(', ')}`)),
        e('div', { className: 'bar-track' }, e('div', { className: 'bar-fill', style: { width: `${(w.leagues / maxW) * 100}%`, background: w.leagues ? 'var(--accent2)' : 'var(--accent)' } }))))),
    !data.results?.length && e(Alert, { type: 'success', title: '✅ Covered' }, e('p', null, 'Every league can field a full lineup through the remaining bye weeks.')),
    (data.results || []).map(r => e(Card, { key: r.league, borderColor: r.cant_fill ? 'var(--accent2)' : 'var(--accent3)' },
      e('div', { className: 'card-header' },
        e('div', null, e('div', { className: 'card-title' }, r.league, e(TitleMark, { r: r })), r.team && e('div', { className: 'card-subtitle' }, r.team)),
        e('div', { style: { fontSize: 12, fontWeight: 700, color: r.cant_fill ? 'var(--accent2)' : 'var(--accent3)' } }, `First: Wk ${r.first_problem}`)),
      r.weeks.map(w => e('div', { key: w.week, style: { padding: '8px 0', borderBottom: '1px solid var(--border)' } },
        e('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center' } },
          e('b', { style: { fontSize: 14 } }, `Week ${w.week}`),
          e(Tag, { color: w.empty_slots.length ? 'red' : 'yellow' }, w.severity)),
        w.empty_slots.length > 0 && e('div', { style: { fontSize: 12, color: 'var(--accent2)', marginTop: 3 } }, `No one for: ${w.empty_slots.join(', ')}`),
        w.starters_on_bye.length > 0 && e('div', { style: { fontSize: 11, color: 'var(--text3)', marginTop: 2 } }, `Starters on bye: ${w.starters_on_bye.join(', ')}`)))
    )),
    data.note && e('div', { style: { fontSize: 10, color: 'var(--text3)', marginTop: 8 } }, data.note));
}

// ── EXPOSURE VIEW ─────────────────────────────────────────────────────────────
function ExposureView({ data }) {
  if (!data) return null;
  const sm = data.summary || {};
  const [tab, setTab] = useState('risk');
  const list = tab === 'risk' ? data.biggest_risk : data.most_owned;
  const btn = (id, label) => e('button', { key: id, onClick: () => setTab(id), style: { flex: 1, padding: '8px 4px', fontSize: 12, fontWeight: 700, borderRadius: 8, border: `1px solid ${tab === id ? 'var(--accent)' : 'var(--border)'}`, background: tab === id ? 'var(--surface2)' : 'transparent', color: tab === id ? 'var(--text)' : 'var(--text3)' } }, label);
  const maxTeam = Math.max(...(data.teams || []).map(t => t.pct), 1);
  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: sm.leagues ?? 0, label: 'Leagues', color: 'var(--text2)' }),
      e(StatTile, { value: sm.unique_players ?? 0, label: 'Unique Players', color: 'var(--accent4)' }),
      e(StatTile, { value: `${sm.top5_share ?? 0}%`, label: 'Top-5 Share', color: 'var(--accent3)' }),
      e(StatTile, { value: `${sm.injured_exposure ?? 0}%`, label: 'On Injured Players', color: 'var(--accent2)' })),
    e('div', { style: { fontSize: 11, color: 'var(--text3)', marginBottom: 10 } }, `Top-5 share: ${sm.top5_share}% of all your projected starting points this week come from 5 players.`),
    e('div', { style: { display: 'flex', gap: 6, marginBottom: 10 } }, btn('risk', '⚠️ Biggest share'), btn('owned', '📦 Most owned'), btn('teams', '🏈 NFL teams')),
    tab !== 'teams' && e(Card, null,
      list.map(p => e('details', { key: p.id, style: { padding: '8px 0', borderBottom: '1px solid var(--border)' } },
        e('summary', { style: { cursor: 'pointer', listStyle: 'none' } },
          e('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
            e(PosBadge, { pos: p.position }),
            e('div', { style: { flex: 1, minWidth: 0 } },
              e('div', { style: { fontSize: 14, fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, p.name,
                p.injury_status ? e('span', { style: { fontSize: 10, color: 'var(--accent2)', marginLeft: 6 } }, p.injury_status.toUpperCase()) : null,
                p.on_bye ? e('span', { style: { fontSize: 10, color: 'var(--accent3)', marginLeft: 6 } }, 'BYE') : null),
              e('div', { style: { fontSize: 11, color: 'var(--text3)' } }, `${p.team}${p.age ? ` · ${p.age}` : ''} · owned ${p.owned} (${p.own_pct}%) · starting ${p.starting}`)),
            e('div', { style: { textAlign: 'right' } },
              e('div', { style: { fontSize: 15, fontWeight: 800, color: tab === 'risk' ? 'var(--accent3)' : 'var(--text)' } }, tab === 'risk' ? `${p.portfolio_share}%` : p.owned),
              e('div', { style: { fontSize: 10, color: 'var(--text3)' } }, tab === 'risk' ? 'of your pts' : 'leagues')))),
        e('div', { style: { fontSize: 11, color: 'var(--text2)', padding: '6px 0 0 8px', lineHeight: 1.6 } },
          p.starting ? `When he starts he's ~${p.avg_lineup_share}% of that lineup. ` : '',
          p.leagues.map(l => `${l.league}${l.starting ? ' ▲' : ''}`).join(' · '))))),
    tab === 'teams' && e(Card, null,
      secTitle('Your starters by NFL team'),
      (data.teams || []).map(t => e('div', { key: t.team, style: { marginBottom: 8 } },
        e('div', { style: { display: 'flex', justifyContent: 'space-between', fontSize: 12, marginBottom: 2 } },
          e('b', null, t.team, t.on_bye ? e('span', { style: { color: 'var(--accent3)', fontWeight: 400 } }, ' · bye') : null),
          e('span', { style: { color: 'var(--text2)' } }, `${t.starts} starts · ${t.pct}%`)),
        e('div', { className: 'bar-track' }, e('div', { className: 'bar-fill', style: { width: `${(t.pct / maxTeam) * 100}%`, background: 'var(--accent4)' } }))))),
    data.note && e('div', { style: { fontSize: 10, color: 'var(--text3)', marginTop: 8 } }, data.note));
}

// ── PLAYER LOOKUP VIEW ────────────────────────────────────────────────────────
function PlayerLookupView({ data }) {
  if (!data) return null;
  if (data.ambiguous) return e(Card, { borderColor: 'var(--accent3)' },
    e('div', { style: { fontSize: 12, marginBottom: 8 } }, `Several players match "${data.query}" — enter the full name:`),
    data.matches.map(m => e('div', { key: m.id, className: 'player-row' }, e(PosBadge, { pos: m.position }), e('span', { className: 'player-name' }, m.name), e('span', { className: 'player-team' }, m.team))));
  const p = data.player, sm = data.summary || {};
  const ROLE = { STARTER: ['var(--accent)', '▲ STARTING'], BENCH: ['var(--accent3)', '▼ BENCH'], TAXI: ['var(--accent4)', '🚕 TAXI'], IR: ['var(--accent2)', '🏥 IR'] };
  const line = (r, right, color) => e('div', { key: r.league, style: { display: 'flex', justifyContent: 'space-between', gap: 8, fontSize: 12, padding: '6px 0', borderBottom: '1px solid var(--border)' } },
    e('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: 1 } }, r.league, e('span', { style: { color: 'var(--text3)', fontSize: 10 } }, ` · ${r.team}`)),
    e('span', { style: { whiteSpace: 'nowrap', fontWeight: 700, color } }, right));
  return e('div', null,
    e(Card, null,
      e('div', { style: { display: 'flex', alignItems: 'center', gap: 10 } },
        e(PosBadge, { pos: p.position }),
        e('div', { style: { flex: 1 } },
          e('div', { style: { fontSize: 18, fontWeight: 800 } }, p.name),
          e('div', { style: { fontSize: 11, color: 'var(--text2)' } }, `${p.team}${p.age ? ` · age ${p.age}` : ''}${p.years_exp != null ? ` · ${p.years_exp} yr${p.years_exp === 1 ? '' : 's'}` : ''}`)),
        p.injury_status && e(Tag, { color: 'red' }, p.injury_status.toUpperCase()))
    ),
    e('div', { className: 'stat-row' },
      e(StatTile, { value: sm.owned ?? 0, label: `Owned (of ${sm.leagues})`, color: 'var(--text)' }),
      e(StatTile, { value: sm.starting ?? 0, label: 'Starting', color: 'var(--accent)' }),
      e(StatTile, { value: sm.bench ?? 0, label: 'Benched', color: 'var(--accent3)' }),
      e(StatTile, { value: sm.against ?? 0, label: 'Against You', color: 'var(--accent2)' })
    ),
    (sm.taxi > 0 || sm.ir > 0) && e('div', { style: { fontSize: 11, color: 'var(--text3)', marginBottom: 10 } }, `${sm.taxi ? `${sm.taxi} on taxi` : ''}${sm.taxi && sm.ir ? ' · ' : ''}${sm.ir ? `${sm.ir} on IR` : ''}`),
    data.owned.length > 0 && e(Card, { borderColor: 'var(--accent)' },
      e('div', { style: { fontSize: 11, textTransform: 'uppercase', letterSpacing: 1, color: 'var(--accent)', marginBottom: 6 } }, `Your leagues (${data.owned.length}) · week ${data.week}`),
      data.owned.map(r => line(r, `${ROLE[r.role][1]}${r.slot ? ` · ${r.slot}` : ''}`, ROLE[r.role][0]))),
    data.owned.length === 0 && e(Alert, { type: 'info' }, e('p', null, `You don't roster ${p.name} in any league.`)),
    data.against.length > 0 && e(Card, { borderColor: 'var(--accent2)' },
      e('div', { style: { fontSize: 11, textTransform: 'uppercase', letterSpacing: 1, color: 'var(--accent2)', marginBottom: 6 } }, `Playing against you this week (${data.against.length})`),
      data.against.map(r => line(r, `${r.owner} · ${r.starting ? 'starting' : 'benched'}`, r.starting ? 'var(--accent2)' : 'var(--text3)'))),
    data.available.length > 0 && e(Card, { borderColor: 'var(--accent4)' },
      e('div', { style: { fontSize: 11, textTransform: 'uppercase', letterSpacing: 1, color: 'var(--accent4)', marginBottom: 6 } }, `Free agent in (${data.available.length})`),
      e('div', { style: { fontSize: 11, color: 'var(--text2)', lineHeight: 1.6 } }, data.available.map(r => r.league).join(' · '))),
    data.elsewhere.length > 0 && e('details', { style: { marginTop: 8 } },
      e('summary', { style: { fontSize: 11, color: 'var(--text3)', cursor: 'pointer' } }, `Owned by someone else in ${data.elsewhere.length} league${data.elsewhere.length === 1 ? '' : 's'}`),
      data.elsewhere.map(r => line(r, r.owner, 'var(--text3)')))
  );
}

// ── MY PLAYERS VIEW ───────────────────────────────────────────────────────────
function MyPlayersView({ data }) {
  const [q, setQ] = useState('');
  const [sort, setSort] = useState('owned');
  const [filter, setFilter] = useState('all');
  const [open, setOpen] = useState(null);
  if (!data?.players?.length) return e(Alert, { type: 'info' }, e('p', null, 'No players found.'));
  const sm = data.summary || {};
  let rows = data.players.filter(p => !q.trim() || p.name.toLowerCase().includes(q.trim().toLowerCase()) || (p.position || '').toLowerCase() === q.trim().toLowerCase());
  if (filter === 'split') rows = rows.filter(p => p.start && p.bench);
  if (filter === 'never') rows = rows.filter(p => p.bench && !p.start);
  if (filter === 'always') rows = rows.filter(p => p.start && !p.bench);
  const cmp = { owned: (a, b) => b.owned - a.owned || b.start - a.start, start: (a, b) => b.start - a.start || b.owned - a.owned,
                bench: (a, b) => b.bench - a.bench || b.owned - a.owned, name: (a, b) => a.name.localeCompare(b.name) };
  rows = [...rows].sort(cmp[sort]);
  const pill = (on, label, onClick) => e('button', { onClick, style: { flex: 1, padding: '7px 4px', fontSize: 12, fontWeight: 700, borderRadius: 8, border: `1px solid ${on ? 'var(--accent)' : 'var(--border)'}`, background: on ? 'var(--surface2)' : 'transparent', color: on ? 'var(--text)' : 'var(--text3)' } }, label);
  const ROLE = { start: ['▲ Start', 'var(--accent)'], bench: ['▼ Bench', 'var(--accent3)'], taxi: ['🚕 Taxi', 'var(--accent4)'], ir: ['🏥 IR', 'var(--accent2)'] };
  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: sm.players ?? 0, label: `Players · ${sm.leagues} leagues`, color: 'var(--text)' }),
      e(StatTile, { value: sm.starting_spots ?? 0, label: 'Starting Spots', color: 'var(--accent)' }),
      e(StatTile, { value: sm.bench_spots ?? 0, label: 'On Bench', color: 'var(--accent3)' }),
      e(StatTile, { value: sm.split ?? 0, label: 'Start Some / Sit Some', color: 'var(--accent4)' })),
    e('input', { className: 'field', style: { width: '100%', marginBottom: 8 }, placeholder: 'Search a player or position (e.g. WR)', value: q, onChange: ev => setQ(ev.target.value) }),
    e('div', { style: { display: 'flex', gap: 6, marginBottom: 6 } },
      pill(filter === 'all', 'All', () => setFilter('all')), pill(filter === 'split', 'Mixed', () => setFilter('split')),
      pill(filter === 'always', 'Always start', () => setFilter('always')), pill(filter === 'never', 'Never start', () => setFilter('never'))),
    e('div', { style: { display: 'flex', gap: 6, marginBottom: 12 } },
      pill(sort === 'owned', 'Most owned', () => setSort('owned')), pill(sort === 'start', 'Most started', () => setSort('start')),
      pill(sort === 'bench', 'Most benched', () => setSort('bench')), pill(sort === 'name', 'A–Z', () => setSort('name'))),
    e('div', { style: { fontSize: 11, color: 'var(--text3)', marginBottom: 8 } }, `${rows.length} player${rows.length === 1 ? '' : 's'} · week ${data.week} lineups · tap for leagues`),
    rows.map(p => e('div', { key: p.id, style: { background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 10, marginBottom: 6 } },
      e('div', { onClick: () => setOpen(open === p.id ? null : p.id), style: { display: 'flex', alignItems: 'center', gap: 10, padding: '10px 12px', cursor: 'pointer' } },
        e(PosBadge, { pos: p.position }),
        e('div', { style: { flex: 1, minWidth: 0 } },
          e('div', { style: { fontSize: 14, fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, p.name,
            p.injury_status ? e('span', { style: { fontSize: 10, color: 'var(--accent2)', marginLeft: 6 } }, p.injury_status.toUpperCase()) : null),
          e('div', { style: { fontSize: 11, color: 'var(--text3)' } }, `${p.team}${p.age ? ` · ${p.age}` : ''} · owned ${p.owned}${p.ir ? ` · IR ${p.ir}` : ''}${p.taxi ? ` · taxi ${p.taxi}` : ''}`)),
        e('div', { style: { textAlign: 'center', minWidth: 40 } },
          e('div', { style: { fontSize: 16, fontWeight: 800, color: 'var(--accent)' } }, p.start), e('div', { style: { fontSize: 9, color: 'var(--text3)' } }, 'start')),
        e('div', { style: { textAlign: 'center', minWidth: 40 } },
          e('div', { style: { fontSize: 16, fontWeight: 800, color: p.bench ? 'var(--accent3)' : 'var(--text3)' } }, p.bench), e('div', { style: { fontSize: 9, color: 'var(--text3)' } }, 'bench'))),
      open === p.id && e('div', { style: { padding: '0 12px 8px' } },
        p.leagues.map((l, i) => lineRow(i, l.league, `${ROLE[l.role][0]}${l.slot ? ` · ${l.slot}` : ''}`, ROLE[l.role][1]))))));
}

// ── WAIVERS VIEW ─────────────────────────────────────────────────────────────
// Sleeper can't show claims you've put in until waivers run, so "Claimed" marks are kept on this device.
// A mark clears itself once that claim shows up in the league's waiver results (won or failed), or after 10 days.
function useClaims() {
  const key = `claims.${(store.get('username', '') || 'me').toLowerCase()}`;
  const fresh = () => { const all = store.get(key, {}), cut = Date.now() - 10 * 86400000, out = {};
    for (const [lid, m] of Object.entries(all || {})) { const k = Object.fromEntries(Object.entries(m || {}).filter(([, ts]) => ts > cut)); if (Object.keys(k).length) out[lid] = k; }
    return out; };
  const [c, setC] = useState(fresh);
  const tick = useSyncTick();
  useEffect(() => { if (tick) setC(fresh()); }, [tick]);
  const save = n => { setC(n); store.set(key, n); };
  return {
    has: (lid, pid) => !!(c[lid] && c[lid][pid]), count: lid => Object.keys(c[lid] || {}).length,
    total: () => Object.values(c).reduce((t, m) => t + Object.keys(m).length, 0),
    toggle: (lid, pid) => { const n = { ...c, [lid]: { ...(c[lid] || {}) } }; n[lid][pid] ? delete n[lid][pid] : (n[lid][pid] = Date.now()); save(n); },
    // drop marks whose claim has now run (shows up in results after the mark was made)
    settle: rows => { let changed = false; const n = { ...c };
      for (const r of rows) { const m = n[r.league_id]; if (!m) continue;
        for (const x of r.results || []) for (const a of x.adds || []) if (m[a.id] && x.at > m[a.id]) { n[r.league_id] = { ...n[r.league_id] }; delete n[r.league_id][a.id]; changed = true; } }
      if (changed) save(n); },
  };
}
const whenRun = iso => { if (!iso) return null; const d = new Date(iso), h = (d - Date.now()) / 3600000;
  const rel = h < 0 ? 'now' : h < 1 ? `in ${Math.max(1, Math.round(h * 60))}m` : h < 36 ? `in ${Math.round(h)}h` : `in ${Math.round(h / 24)}d`;
  return `${d.toLocaleString([], { weekday: 'short', hour: 'numeric', minute: '2-digit' })} (${rel})`; };
function WaiversView({ data }) {
  const C = useClaims();
  const [view, setView] = useState(() => store.get('waivers.view', 'all'));
  useEffect(() => { if (data?.results) C.settle(data.results); }, [data]);
  if (!data) return null;
  const sm = data.summary || {}, rows = data.results || [];
  const setV = v => { setView(v); store.set('waivers.view', v); };
  const needs = r => r.upgrades > 0 && !C.count(r.league_id), claimed = r => C.count(r.league_id) > 0;
  const active = rows.filter(r => r.upgrades > 0 || claimed(r) || r.results.length);
  const quiet = rows.filter(r => !active.includes(r));
  const shown = active.filter(r => view === 'all' || (view === 'needs' ? needs(r) : claimed(r)));
  const chip = (v, label, n) => e('button', { key: v, onClick: () => setV(v), style: { flex: 1, padding: '6px 4px', fontSize: 12, fontWeight: 700, borderRadius: 8, whiteSpace: 'nowrap',
    border: `1px solid ${view === v ? 'var(--accent)' : 'var(--border)'}`, background: view === v ? 'var(--surface2)' : 'transparent', color: view === v ? 'var(--text)' : 'var(--text3)' } }, `${label} ${n}`);
  const card = r => { const w = r.waiver;
    return e(Card, { key: r.league_id, borderColor: needs(r) ? 'var(--accent3)' : claimed(r) ? 'var(--accent)' : undefined },
      e('div', { className: 'card-header' },
        e('div', { style: { minWidth: 0 } }, e('div', { className: 'card-title' }, r.league, e(TitleMark, { r: r })), r.team && e('div', { className: 'card-subtitle' }, r.team)),
        e('div', { style: { textAlign: 'right', flexShrink: 0 } },
          e('div', { style: { fontSize: 13, fontWeight: 800, color: 'var(--accent4)' } }, w.type === 'FAAB' ? `$${w.faab_left} of $${w.faab_budget}` : `Priority #${w.priority ?? '?'}`),
          e('div', { style: { fontSize: 10, color: 'var(--text3)' } }, w.type === 'FAAB' ? 'FAAB left' : `of ${w.teams}${w.daily ? ' · daily' : ''}`))),
      e('div', { style: { fontSize: 12, fontWeight: 700, color: 'var(--text2)', marginBottom: 8 } },
        w.next_run ? `⏰ Next waivers: ${whenRun(w.next_run)}${w.basis === 'settings' ? ' · est.' : ''}${w.daily ? ' · daily' : ''}` : '⏰ Next waivers: unknown'),
      // how claims came out
      r.results.length > 0 && e('div', { style: { marginBottom: 8 } },
        e('div', { style: { fontSize: 10, textTransform: 'uppercase', letterSpacing: 1, color: 'var(--text3)', marginBottom: 4 } },
          `Last waivers${w.last_run ? ` · ${new Date(w.last_run).toLocaleDateString([], { weekday: 'short', month: 'numeric', day: 'numeric' })}` : ''}`),
        r.results.map((x, i) => e('div', { key: i, style: { fontSize: 12, padding: '4px 0', color: x.status === 'complete' ? 'var(--accent)' : 'var(--accent2)' } },
          `${x.status === 'complete' ? '✅ Won' : '❌ Failed'} ${x.adds.map(a => a.name).join(', ')}${x.bid != null && w.type === 'FAAB' ? ` · $${x.bid}` : ''}`,
          x.drops.length > 0 && e('span', { style: { color: 'var(--text3)' } }, ` · dropped ${x.drops.map(d => d.name).join(', ')}`),
          x.note && e('span', { style: { color: 'var(--text3)' } }, ` · ${x.note}`)))),
      // best available
      e('div', { style: { fontSize: 10, textTransform: 'uppercase', letterSpacing: 1, color: 'var(--accent3)', marginBottom: 4 } }, '🆓 Top available'),
      r.available.map(a => { const on = C.has(r.league_id, a.id);
        return e('div', { key: a.id, style: { padding: '8px 0', borderTop: '1px solid var(--border)' } },
          e('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
            e(PosBadge, { pos: a.position }),
            e('div', { style: { flex: 1, minWidth: 0 } },
              e('div', { style: { fontSize: 14, fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, a.name,
                e('span', { style: { fontSize: 11, fontWeight: 400, color: 'var(--text3)' } }, ` ${a.team}`)),
              e('div', { style: { fontSize: 11, color: 'var(--text3)' } },
                `${a.value} proj wk ${data.week}${a.gp ? ` · ${a.avg} avg` : ''}`,
                a.on_waivers && e('span', { style: { color: 'var(--accent3)' } }, ' · ⏳ on waivers'),
                a.trending > 0 && e('span', { style: { color: 'var(--accent2)' } }, ` · 🔥 ${a.trending} adds`))),
            e('button', { onClick: () => C.toggle(r.league_id, a.id), style: { padding: '6px 10px', fontSize: 12, fontWeight: 800, borderRadius: 8, whiteSpace: 'nowrap',
              border: `1px solid ${on ? 'var(--accent)' : 'var(--border)'}`, background: on ? 'rgba(0,229,160,0.12)' : 'transparent', color: on ? 'var(--accent)' : 'var(--text2)' } },
              on ? '✓ Claimed' : '+ Claim')),
          a.upgrade && a.replaces && e('div', { style: { fontSize: 11, color: 'var(--accent)', marginTop: 3, paddingLeft: 2 } },
            `+${a.gain} over ${a.replaces.name || 'empty'} (${a.replaces.slot})${a.drop ? ` · drop ${a.drop.name}?` : ''}`)); }),
      !r.available.length && e('div', { style: { fontSize: 12, color: 'var(--text3)' } }, 'No useful free agents found.')); };
  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: sm.next_run ? new Date(sm.next_run).toLocaleString([], { weekday: 'short', hour: 'numeric' }) : '—', label: 'Next Waivers', color: 'var(--accent4)' }),
      e(StatTile, { value: sm.with_upgrades ?? 0, label: 'Leagues w/ Upgrades', color: 'var(--accent3)' }),
      e(StatTile, { value: C.total(), label: 'Claims Marked', color: 'var(--accent)' }),
      e(StatTile, { value: `${sm.won ?? 0}/${sm.failed ?? 0}`, label: 'Last Run Won/Failed', color: 'var(--text)' })),
    sm.next_league && e('div', { style: { fontSize: 11, color: 'var(--text3)', margin: '0 0 8px' } }, `Soonest: ${sm.next_league} · ${whenRun(sm.next_run)}`),
    e('div', { className: 'span-all', style: { display: 'flex', gap: 6, margin: '0 0 10px' } },
      chip('all', 'All', active.length), chip('needs', 'Needs claim', active.filter(needs).length), chip('claimed', '✓ Claimed', active.filter(claimed).length)),
    shown.map(card),
    !shown.length && e('div', { style: { fontSize: 12, color: 'var(--text3)', margin: '8px 0' } }, view === 'all' ? 'No leagues with a useful pickup.' : 'Nothing here.'),
    quiet.length > 0 && view === 'all' && e('details', { className: 'card', style: { borderLeft: '3px solid var(--border)' } },
      e('summary', { style: { cursor: 'pointer', fontSize: 13, fontWeight: 700, color: 'var(--text2)' } }, `No upgrades available (${quiet.length})`),
      e('div', { style: { marginTop: 8 } }, quiet.map(card))),
    data.note && e('div', { style: { fontSize: 10, color: 'var(--text3)', marginTop: 8 } }, data.note));
}

// ── RECENT DROPS VIEW ────────────────────────────────────────────────────────
const DROP_FLAGS = { young: ['🌱', 'Young', 'var(--accent)'], value: ['⭐', 'Value', 'var(--accent3)'], trending: ['🔥', 'Trending', 'var(--accent2)'], need: ['🎯', 'Need', 'var(--accent4)'] };
function RecentDropsView({ data }) {
  const C = useClaims();
  const [view, setView] = useState(() => store.get('drops.view', 'notable'));
  if (!data) return null;
  const sm = data.summary || {}, rows = data.results || [];
  const setV = v => { setView(v); store.set('drops.view', v); };
  const keep = d => view === 'all' || d.notable;
  const active = rows.filter(r => r.drops.some(keep));
  const quiet = rows.filter(r => !active.includes(r));
  const ago = ms => { const h = (Date.now() - ms) / 3600000; return h < 1 ? `${Math.max(1, Math.round(h * 60))}m ago` : h < 48 ? `${Math.round(h)}h ago` : `${Math.round(h / 24)}d ago`; };
  const chip = (v, label, n) => e('button', { key: v, onClick: () => setV(v), style: { flex: 1, padding: '6px 4px', fontSize: 12, fontWeight: 700, borderRadius: 8,
    border: `1px solid ${view === v ? 'var(--accent)' : 'var(--border)'}`, background: view === v ? 'var(--surface2)' : 'transparent', color: view === v ? 'var(--text)' : 'var(--text3)' } }, `${label} ${n}`);
  const dropRow = (r, d) => { const on = C.has(r.league_id, d.id);
    return e('div', { key: d.id, style: { padding: '8px 0', borderTop: '1px solid var(--border)', opacity: d.notable ? 1 : 0.75 } },
      e('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
        e(PosBadge, { pos: d.position }),
        e('div', { style: { flex: 1, minWidth: 0 } },
          e('div', { style: { fontSize: 14, fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, d.name,
            e('span', { style: { fontSize: 11, fontWeight: 400, color: 'var(--text3)' } }, ` ${d.team}${d.age ? ` · ${d.age}y` : ''}${d.injury_status ? ` · ${d.injury_status}` : ''}`)),
          e('div', { style: { display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 3 } },
            d.flags.map(f => { const [ic, lab, col] = DROP_FLAGS[f] || ['', f, 'var(--text3)'];
              return e('span', { key: f, style: { fontSize: 10, fontWeight: 800, color: col, border: `1px solid ${col}`, borderRadius: 6, padding: '1px 6px' } },
                `${ic} ${lab}${f === 'trending' ? ` ${d.trending}` : ''}`); }))),
        e('button', { onClick: () => C.toggle(r.league_id, d.id), style: { padding: '6px 10px', fontSize: 12, fontWeight: 800, borderRadius: 8, whiteSpace: 'nowrap',
          border: `1px solid ${on ? 'var(--accent)' : 'var(--border)'}`, background: on ? 'rgba(0,229,160,0.12)' : 'transparent', color: on ? 'var(--accent)' : 'var(--text2)' } },
          on ? '✓ Claimed' : '+ Claim')),
      e('div', { style: { fontSize: 11, color: 'var(--text3)', marginTop: 3 } },
        `Dropped by ${d.dropped_by} · ${ago(d.dropped_at)}`,
        d.on_waivers ? e('span', { style: { color: 'var(--accent3)', fontWeight: 700 } }, ` · ⏳ on waivers${d.clears ? ` → ${whenRun(d.clears)}` : ''}`)
                     : e('span', { style: { color: 'var(--accent)', fontWeight: 700 } }, ' · free agent now'),
        (d.avg > 0 || d.proj > 0) && ` · ${d.avg > 0 ? `${d.avg} avg` : ''}${d.avg > 0 && d.proj > 0 ? ' · ' : ''}${d.proj > 0 ? `${d.proj} proj` : ''}`)); };
  const card = r => e(Card, { key: r.league_id, borderColor: r.notable ? 'var(--accent3)' : undefined },
    e('div', { className: 'card-header' },
      e('div', { style: { minWidth: 0 } }, e('div', { className: 'card-title' }, r.league, e(TitleMark, { r: r })), r.team && e('div', { className: 'card-subtitle' }, r.team)),
      r.notable > 0 && e('span', { style: { fontSize: 12, fontWeight: 800, color: 'var(--accent3)' } }, `⭐ ${r.notable}`)),
    r.next_run && e('div', { style: { fontSize: 11, color: 'var(--text2)', marginBottom: 4 } }, `⏰ Next waivers: ${whenRun(r.next_run)}${r.basis === 'settings' ? ' · est.' : ''}`),
    r.drops.filter(keep).map(d => dropRow(r, d)));
  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: sm.notable ?? 0, label: 'Notable Drops', color: 'var(--accent3)' }),
      e(StatTile, { value: sm.leagues ?? 0, label: 'Leagues', color: 'var(--accent4)' }),
      e(StatTile, { value: sm.on_waivers ?? 0, label: 'Still on Waivers', color: 'var(--accent)' }),
      e(StatTile, { value: sm.drops ?? 0, label: `All Drops (${data.days}d)`, color: 'var(--text)' })),
    e('div', { className: 'span-all', style: { display: 'flex', gap: 6, margin: '0 0 10px' } }, chip('notable', '⭐ Notable', sm.notable ?? 0), chip('all', 'All drops', sm.drops ?? 0)),
    active.map(card),
    !active.length && e(Alert, { type: 'info' }, e('p', null, view === 'notable' ? 'No notable drops in the last week.' : 'No drops in the last week.')),
    quiet.length > 0 && e('details', { className: 'card', style: { borderLeft: '3px solid var(--border)' } },
      e('summary', { style: { cursor: 'pointer', fontSize: 13, fontWeight: 700, color: 'var(--text2)' } }, `Nothing ${view === 'notable' ? 'notable' : 'dropped'} (${quiet.length})`),
      e('div', { style: { marginTop: 6, fontSize: 12, color: 'var(--text3)' } }, quiet.map(r => e('div', { key: r.league_id, style: { padding: '3px 0' } },
        `${r.league}${r.drops.length ? ` · ${r.drops.length} minor drop${r.drops.length > 1 ? 's' : ''}` : ''}`)))),
    data.note && e('div', { style: { fontSize: 10, color: 'var(--text3)', marginTop: 8 } }, data.note));
}

// ── BENCH VS FA VIEW ─────────────────────────────────────────────────────────
// Bench spots a free agent would fill better — judged on rank (ADP stand-in), production, youth and trending, not just this week
function BenchVsFaView({ data }) {
  const C = useClaims();
  if (!data) return null;
  const sm = data.summary || {}, rows = data.results || [];
  const active = rows.filter(r => r.suggestions.length || r.ir_moves.length), quiet = rows.filter(r => !active.includes(r));
  const meta = x => [x.team, x.age ? `${x.age}y` : null, x.rank ? `rank #${x.rank}` : null, x.injury_status].filter(Boolean).join(' · ');
  const nums = x => [x.avg > 0 ? `${x.avg} avg` : null, x.proj > 0 ? `${x.proj} proj` : null].filter(Boolean).join(' · ');
  const flagChips = x => x.flags.length > 0 && e('div', { style: { display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 3 } },
    x.flags.map(f => { const [ic, lab, col] = DROP_FLAGS[f] || ['', f, 'var(--text3)'];
      return e('span', { key: f, style: { fontSize: 10, fontWeight: 800, color: col, border: `1px solid ${col}`, borderRadius: 6, padding: '1px 6px' } }, `${ic} ${lab}${f === 'trending' ? ` ${x.trending}` : ''}`); }));
  const side = (x, label, color) => e('div', { style: { display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 } },
    e('span', { style: { fontSize: 10, fontWeight: 800, letterSpacing: 0.5, color, minWidth: 34 } }, label),
    e(PlayerPic, { p: x, size: 34 }),
    e('div', { style: { flex: 1, minWidth: 0 } },
      e('div', { style: { fontSize: 14, fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, e(PosBadge, { pos: x.position }), ' ', x.name),
      e('div', { style: { fontSize: 11, color: 'var(--text3)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, [meta(x), nums(x)].filter(Boolean).join(' · ')),
      label === 'ADD' && flagChips(x)),
    e('div', { style: { textAlign: 'right' } },
      e('div', { className: 'sb-score', style: { fontSize: 18, color } }, Math.round(x.score)),
      e('div', { style: { fontSize: 9, color: 'var(--text3)', fontWeight: 700 } }, 'SCORE')));
  const sugg = (r, g) => { const on = C.has(r.league_id, g.add.id);
    return e('div', { key: g.add.id, style: { padding: '10px 0', borderTop: '1px solid var(--border)', display: 'grid', gap: 6 } },
      side(g.add, 'ADD', 'var(--accent)'),
      side(g.drop, 'DROP', 'var(--accent2)'),
      e('div', { style: { display: 'flex', alignItems: 'center', gap: 8 } },
        e('span', { style: { flex: 1, fontSize: 12, fontWeight: 800, color: 'var(--accent)' } }, `+${Math.round(g.edge)} better asset`),
        e('button', { onClick: () => C.toggle(r.league_id, g.add.id), style: { padding: '6px 10px', fontSize: 12, fontWeight: 800, borderRadius: 8, whiteSpace: 'nowrap',
          border: `1px solid ${on ? 'var(--accent)' : 'var(--border)'}`, background: on ? 'rgba(0,229,160,0.12)' : 'transparent', color: on ? 'var(--accent)' : 'var(--text2)' } },
          on ? '✓ Claimed' : '+ Claim'))); };
  const card = r => e(Card, { key: r.league_id },
    e('div', { className: 'card-header' },
      e('div', { style: { minWidth: 0 } }, e('div', { className: 'card-title' }, r.league, e(TitleMark, { r })), r.team && e('div', { className: 'card-subtitle' }, r.team)),
      r.suggestions.length > 0 && e('span', { style: { fontSize: 12, fontWeight: 800, color: 'var(--accent)' } }, `${r.suggestions.length} upgrade${r.suggestions.length > 1 ? 's' : ''}`)),
    r.suggestions.map(g => sugg(r, g)),
    r.ir_moves.length > 0 && e('div', { style: { borderTop: '1px solid var(--border)', paddingTop: 8, marginTop: 4 } },
      e('div', { style: { fontSize: 11, fontWeight: 800, letterSpacing: 0.5, color: 'var(--accent3)', marginBottom: 4 } }, `🏥 MOVE TO IR${r.ir_open ? '' : ' (no open IR slot)'}`),
      r.ir_moves.map(x => e('div', { key: x.id, style: { fontSize: 13, padding: '2px 0' } }, e(PosBadge, { pos: x.position }), ' ', x.name, e('span', { style: { color: 'var(--text3)', fontSize: 11 } }, ` · ${x.injury_status}`)))));
  return e('div', null,
    e('div', { className: 'stat-row' },
      e(StatTile, { value: sm.upgrades ?? 0, label: 'Bench Upgrades', color: 'var(--accent)' }),
      e(StatTile, { value: sm.with_upgrades ?? 0, label: 'Leagues', color: 'var(--accent4)' }),
      e(StatTile, { value: sm.ir_moves ?? 0, label: 'Move To IR', color: 'var(--accent3)' }),
      e(StatTile, { value: sm.leagues ?? 0, label: 'Checked', color: 'var(--text)' })),
    active.map(card),
    !active.length && e(Alert, { type: 'info' }, e('p', null, 'Your benches look good — no free agent is a clearly better asset right now.')),
    quiet.length > 0 && e('details', { className: 'card', style: { borderLeft: '3px solid var(--border)' } },
      e('summary', { style: { cursor: 'pointer', fontSize: 13, fontWeight: 700, color: 'var(--text2)' } }, `Bench already solid (${quiet.length})`),
      e('div', { style: { marginTop: 6, fontSize: 12, color: 'var(--text3)' } }, quiet.map(r => e('div', { key: r.league_id, style: { padding: '3px 0' } }, r.league)))),
    data.note && e('div', { style: { fontSize: 10, color: 'var(--text3)', marginTop: 8 } }, data.note));
}

// ── ROSTER TAB LIST ──────────────────────────────────────────────────────
FF.tab({ id: 'roster', label: 'Roster', icon: '🧩', groups: [
  { label: 'Roster health', features: [
    { id: 'ir-ineligible', title: 'Illegal IR', sub: 'Leagues locked until fixed', icon: '🚫', tint: 'red',
      endpoint: '/alerts/ir-ineligible', view: IrIneligibleView, badge: d => d.summary && cnt(d.summary.leagues_flagged, 'red') },
    { id: 'ir-eligible', title: 'Move To IR', sub: 'Injured players taking a roster spot', icon: '🏥', tint: 'orange',
      endpoint: '/alerts/ir-eligible', view: IrEligibleView, badge: d => d.summary && cnt(d.summary.eligible_players, 'orange') },
    { id: 'position-needs', title: 'Position Needs', sub: 'Where each roster is short', icon: '📍', tint: 'orange',
      endpoint: '/analysis/position-needs', view: PositionNeedsView },
    { id: 'waivers', title: 'Waivers', sub: 'Next run, top available, claim results', icon: '🧲', tint: 'purple',
      endpoint: '/analysis/waivers', view: WaiversView, badge: d => d.summary && cnt(d.summary.with_upgrades, 'orange') },
    { id: 'bench-vs-fa', title: 'Bench vs FA', sub: 'Free agents who are better assets than your bench: rank, youth, trending', icon: '🔄', tint: 'purple',
      endpoint: '/analysis/bench-vs-fa', view: BenchVsFaView, badge: d => d.summary && d.summary.upgrades ? { n: d.summary.upgrades, color: 'green' } : null },
    { id: 'recent-drops', title: 'Recent Drops', sub: 'Players other teams cut this week, flagged', icon: '📉', tint: 'orange',
      endpoint: '/analysis/recent-drops', view: RecentDropsView, badge: d => d.summary && cnt(d.summary.notable, 'orange') },
    { id: 'bye-planner', title: 'Bye Planner', sub: 'Weeks you can’t field a lineup', icon: '🗓️', tint: 'green',
      endpoint: '/analysis/bye-planner', view: ByePlannerView, badge: d => d.summary && cnt(d.summary.leagues_with_holes, 'red') },
  ]},
  { label: 'Across all leagues', features: [
    { id: 'my-players', title: 'My Players', sub: 'Everyone you own: starting vs bench', icon: '👥', tint: 'green',
      endpoint: '/analysis/my-players', view: MyPlayersView },
    { id: 'exposure', title: 'Exposure', sub: 'Players and NFL teams you rely on most', icon: '📦', tint: 'blue',
      endpoint: '/analysis/exposure', view: ExposureView },
    { id: 'player-lookup', title: 'Player Lookup', sub: 'Where you own a player, starting or benched', icon: '🔎', tint: 'purple',
      endpoint: '/analysis/player-lookup', view: PlayerLookupView, needs: 'player' },
  ]},
]});
