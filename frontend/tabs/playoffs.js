/* Fantasy Manager — tabs/playoffs.js (v12)
   The Playoffs tab gathers the playoff screens that used to sit in Dynasty and Leagues.
   Loaded after the other tab files: it moves those features here instead of defining them twice. */
(function () {
  const take = (tabId, ids) => {
    const t = FF.tabs.find(x => x.id === tabId); if (!t) return [];
    const out = [];
    t.groups.forEach(g => { g.features = g.features.filter(f => { if (ids.includes(f.id)) { out.push(f); return false; } return true; }); });
    t.groups = t.groups.filter(g => g.features.length);
    return ids.map(id => out.find(f => f.id === id)).filter(Boolean);
  };
  const now = take('dynasty', ['playoff-tracker', 'playoff-picture']);
  const plan = take('leagues', ['playoff-calendar', 'playoff-odds']);
  FF.tab({ id: 'playoffs', label: 'Playoffs', icon: '🏆', groups: [
    { label: 'Playoffs now', features: now },
    { label: 'Planning', features: plan },
  ].filter(g => g.features.length) });
})();
