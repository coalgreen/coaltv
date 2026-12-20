// Groups page: toggles, anchor, filtering, bulk actions, per-channel hiding.
(function () {
  const list = document.getElementById('groups');
  if (!list) return;
  const pid = list.dataset.pid;
  const filter = document.getElementById('filter');
  const view = document.getElementById('view');
  const selCount = document.getElementById('sel-count');

  function rows() { return [...list.querySelectorAll('li.group')]; }

  function applyFilter() {
    const q = filter.value.trim().toLowerCase();
    const v = view.value;
    for (const li of rows()) {
      const on = li.dataset.enabled === '1';
      let show = !q || li.dataset.name.includes(q);
      if (v === 'on') show = show && on;
      if (v === 'off') show = show && !on;
      if (v === 'new') show = show && li.dataset.new === '1';
      li.hidden = !show;
    }
    const line = list.querySelector('.anchor-line');
    if (line) line.hidden = Boolean(q) || v !== 'all';
  }
  filter.addEventListener('input', applyFilter);
  view.addEventListener('change', applyFilter);

  function updateSel() {
    const n = list.querySelectorAll('.sel:checked').length;
    selCount.textContent = n ? `${n} selected` : '';
  }

  function setState(li, enabled) {
    li.dataset.enabled = enabled ? '1' : '0';
    li.classList.toggle('on', enabled);
    li.classList.toggle('off', !enabled);
    li.querySelector('.toggle').checked = enabled;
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
      const picked = [...list.querySelectorAll('.sel:checked')].map(cb => cb.closest('li.group'));
      if (!picked.length) { toast('Select some groups first', true); return; }
      const r = await api(`/api/providers/${pid}/bulk`, {action, ids: picked.map(li => li.dataset.id)});
      if (r) {
        picked.forEach(li => { setState(li, action === 'show'); li.querySelector('.sel').checked = false; });
        updateSel();
        toast(`${picked.length} groups ${action === 'show' ? 'shown' : 'hidden'}`);
      }
    });
  });
})();
