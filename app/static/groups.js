// Groups page: toggles, anchor, filtering, selection, bulk actions, typed commands, per-channel hiding.
// The filter language lives in groupfilter.js (window.CoalFilter).
(function () {
  const list = document.getElementById('groups');
  if (!list) return;
  const F = window.CoalFilter;
  const pid = list.dataset.pid;
  const filter = document.getElementById('filter');
  const view = document.getElementById('view');
  const selCount = document.getElementById('sel-count');
  const selAll = document.getElementById('sel-all');
  const cmdHint = document.getElementById('cmd-hint');
  const chipsBox = document.getElementById('chips');
  const shownCount = document.getElementById('shown-count');

  function rows() { return [...list.querySelectorAll('li.group')]; }
  function visibleRows() { return rows().filter(li => !li.hidden); }
  function sel(li) { return li.querySelector('.sel'); }
  function isOn(li) { return li.dataset.enabled === '1'; }
  function labelOf(li) { return li._label || (li._label = F.prepare(li.dataset.name)); }
  function nameOf(li) { return li.querySelector('.gname').textContent.trim(); }

  // ---- filtering -------------------------------------------------------------

  function applyFilter() {
    const p = F.parse(filter.value);
    const v = view.value;
    for (const li of rows()) {
      let show = F.matches(p, labelOf(li));
      if (v === 'on') show = show && isOn(li);
      if (v === 'off') show = show && !isOn(li);
      if (v === 'new') show = show && li.dataset.new === '1';
      li.hidden = !show;
    }
    const line = list.querySelector('.anchor-line');
    if (line) line.hidden = p.active || v !== 'all';
    updateCommandHint(p);
    updateChips();
    updateSel();
  }
  filter.addEventListener('input', applyFilter);
  view.addEventListener('change', applyFilter);

  // ---- typed commands: "hide usa", "show sports" + Enter --------------------

  function commandPlan(p) {
    const target = visibleRows();
    const enable = p.command === 'show';
    return {target, enable, change: target.filter(li => isOn(li) !== enable)};
  }

  function updateCommandHint(p) {
    filter.classList.toggle('cmd', Boolean(p.command));
    if (!p.command) { cmdHint.textContent = ''; return; }
    const {target, change} = commandPlan(p);
    cmdHint.textContent = target.length
      ? `↵ ${p.command}s ${change.length} of ${target.length} matching`
      : 'nothing matches';
  }

  filter.addEventListener('keydown', async (e) => {
    if (e.key !== 'Enter') return;
    const p = F.parse(filter.value);
    if (!p.command) return;
    e.preventDefault();
    const {target, enable, change} = commandPlan(p);
    const state = enable ? 'shown' : 'hidden';
    if (!target.length) { toast(`Nothing matches "${p.query}"`, true); return; }
    if (!change.length) { toast(`All ${target.length} matching groups are already ${state}`); return; }
    const sample = change.slice(0, 8).map(li => '  • ' + nameOf(li)).join('\n')
      + (change.length > 8 ? `\n  …and ${change.length - 8} more` : '');
    const already = target.length - change.length;
    const msg = `${enable ? 'Show' : 'Hide'} ${change.length} group${change.length === 1 ? '' : 's'}?\n\n`
      + `${target.length} match "${p.query}"${already ? `; ${already} already ${state}` : ''}.\n\n${sample}`;
    if (!confirm(msg)) return;
    const r = await api(`/api/providers/${pid}/bulk`, {action: p.command, ids: change.map(li => li.dataset.id)});
    if (!r) return;
    change.forEach(li => setState(li, enable));
    filter.value = p.query;   // keep the filter, drop the command so Enter can't repeat it
    applyFilter();
    toast(`${change.length} group${change.length === 1 ? '' : 's'} ${state}`);
  });

  // ---- country prefix chips ---------------------------------------------------

  const prefixes = F.detectPrefixes(rows().map(li => li.dataset.name));
  if (prefixes.length) {
    chipsBox.innerHTML = '<span class="muted small">Countries:</span>' + prefixes.map(c =>
      `<button type="button" class="chip" data-key="${esc(c.key)}" data-label="${esc(c.label)}"
         title="${esc(c.title)} · ${c.count} groups">${esc(c.label)} <span>${c.count}</span></button>`).join('');
    chipsBox.hidden = false;
  }
  chipsBox.addEventListener('click', (e) => {
    const chip = e.target.closest('.chip');
    if (!chip) return;
    filter.value = F.toggleTerm(filter.value, chip.dataset.key, chip.dataset.label);
    applyFilter();
  });
  function updateChips() {
    if (chipsBox.hidden) return;
    const on = F.activeKeys(filter.value);
    chipsBox.querySelectorAll('.chip').forEach(c => c.classList.toggle('on', on.has(c.dataset.key)));
  }

  // ---- selection --------------------------------------------------------------

  function updateSel() {
    const picked = rows().filter(li => sel(li).checked);
    const vis = visibleRows();
    const visPicked = vis.filter(li => sel(li).checked).length;
    const offscreen = picked.length - visPicked;
    selCount.textContent = picked.length
      ? `${picked.length} selected${offscreen ? ` (${offscreen} filtered out)` : ''}` : '';
    selAll.disabled = !vis.length;
    selAll.checked = vis.length > 0 && visPicked === vis.length;
    selAll.indeterminate = visPicked > 0 && visPicked < vis.length;
  }

  selAll.addEventListener('change', () => {
    for (const li of visibleRows()) sel(li).checked = selAll.checked;
    lastSel = null;
    updateSel();
  });

  // Shift-click selects the range (of rows the filter shows) from the last checkbox clicked.
  let lastSel = null;
  function handleSelClick(e) {
    const cb = e.target;
    if (e.shiftKey && lastSel && lastSel !== cb) {
      const vis = visibleRows().map(sel);
      const a = vis.indexOf(lastSel);
      const b = vis.indexOf(cb);
      if (a >= 0 && b >= 0) {
        for (let i = Math.min(a, b); i <= Math.max(a, b); i++) vis[i].checked = cb.checked;
        window.getSelection()?.removeAllRanges();
      }
    }
    lastSel = cb;
    updateSel();
  }

  // A refresh replaces the rows: keep the filter, what was selected and which groups were open.
  let kept = null;
  document.addEventListener('before-refreshed', () => {
    const ids = (ls) => ls.map(li => li.dataset.id);
    kept = { picked: ids(rows().filter(li => sel(li).checked)),
      open: ids(rows().filter(li => !li.querySelector('.channels').hidden)) };
  });
  document.addEventListener('refreshed', () => {
    lastSel = null;
    for (const li of rows()) {
      if (kept?.picked.includes(li.dataset.id)) sel(li).checked = true;
      if (kept?.open.includes(li.dataset.id)) li.querySelector('.gname').click();
    }
    applyFilter();
    updateSel();
  });

  // ---- show / hide --------------------------------------------------------------

  function setState(li, enabled) {
    li.dataset.enabled = enabled ? '1' : '0';
    li.classList.toggle('on', enabled);
    li.classList.toggle('off', !enabled);
    li.querySelector('.toggle').checked = enabled;
    if (shownCount) shownCount.textContent = rows().filter(isOn).length;
  }

  list.addEventListener('change', async (e) => {
    const li = e.target.closest('li.group');
    if (e.target.classList.contains('sel')) { updateSel(); return; }
    if (e.target.classList.contains('toggle') && li) {
      const enabled = e.target.checked;
      const r = await api(`/api/groups/${li.dataset.id}/enabled`, {enabled});
      if (r) { setState(li, enabled); toast(enabled ? 'Shown' : 'Hidden'); }
      else e.target.checked = !enabled;
      return;
    }
    if (e.target.classList.contains('ch-toggle')) {
      const hidden = !e.target.checked;
      const r = await api(`/api/channels/${e.target.dataset.id}/hidden`, {hidden});
      if (r) toast(hidden ? 'Channel hidden' : 'Channel shown');
      else e.target.checked = hidden;
    }
  });

  list.addEventListener('click', async (e) => {
    if (e.target.classList.contains('sel')) { handleSelClick(e); return; }
    const li = e.target.closest('li.group');
    if (!li) return;
    if (e.target.classList.contains('anchor-btn')) {
      const clear = e.target.dataset.clear === '1';
      const r = await api(`/api/providers/${pid}/anchor`, {category_id: clear ? null : li.dataset.cid});
      if (r) location.reload();
      return;
    }
    if (e.target.classList.contains('gname')) {
      const ul = li.querySelector('.channels');
      if (!ul.hidden) { ul.hidden = true; return; }
      ul.innerHTML = '<li class="muted small">Loading…</li>';
      ul.hidden = false;
      const chans = await getJSON(`/api/groups/${li.dataset.id}/channels`);
      if (!chans) { ul.innerHTML = '<li class="error small">Could not load channels</li>'; return; }
      if (!chans.length) { ul.innerHTML = '<li class="muted small">No channels in this group</li>'; return; }
      ul.innerHTML = chans.map(c => `
        <li>
          <label class="check small"><input type="checkbox" class="ch-toggle" data-id="${c.id}" ${c.hidden ? '' : 'checked'}>
            <span class="chno">${c.chno ?? ''}</span> ${esc(c.name)}</label>
          ${c.epg_channel_id ? '<span class="tag subtle">guide</span>' : '<span class="tag subtle dim">dummy guide</span>'}
          <a class="small" href="/guide-check?ch=${c.id}" title="Compare the provider's guide with what CoalTV sends">check guide</a>
        </li>`).join('');
    }
  });

  document.querySelectorAll('[data-bulk]').forEach(btn => {
    btn.addEventListener('click', async () => {
      const action = btn.dataset.bulk;
      if (action === 'hide_below_anchor') {
        if (!confirm('Hide every group below the anchor?')) return;
        const r = await api(`/api/providers/${pid}/bulk`, {action});
        if (r) location.reload();
        return;
      }
      const picked = rows().filter(li => sel(li).checked);
      if (!picked.length) { toast('Select some groups first', true); return; }
      const r = await api(`/api/providers/${pid}/bulk`, {action, ids: picked.map(li => li.dataset.id)});
      if (r) {
        picked.forEach(li => { setState(li, action === 'show'); sel(li).checked = false; });
        lastSel = null;
        applyFilter();
        toast(`${picked.length} groups ${action === 'show' ? 'shown' : 'hidden'}`);
      }
    });
  });

  applyFilter();
})();
