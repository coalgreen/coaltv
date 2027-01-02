// Dashboard: live connection use per provider, from /api/connections.
(function () {
  const list = document.getElementById('conn-list');
  if (!list) return;
  const checked = document.getElementById('conn-checked');
  const recentBox = document.getElementById('recent-box');
  const recentList = document.getElementById('recent-list');
  const baseTitle = document.title;

  function since(iso) {
    const s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
    if (s < 60) return `${s}s ago`;
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    return `${Math.round(s / 3600)} h ago`;
  }

  const STATUS = {
    ok: 'room to spare',
    near: 'one left',
    full: 'full: another stream will likely fail',
    unknown: '',
  };

  function row(p) {
    const name = p.label ? `<span class="tag">${esc(p.label)}</span> ${esc(p.name)}` : esc(p.name);
    if (p.error) {
      return `<div class="conn lvl-unknown"><div class="conn-name">${name}</div>
        <div class="error small">Couldn't check: ${esc(p.error)}</div></div>`;
    }
    const active = p.active ?? '?';
    const max = p.max;
    // One block per allowed stream; past 12 they'd be too thin to read, so scale down.
    const blocks = Math.min(max || 0, 12);
    const lit = max ? Math.min(blocks, Math.ceil((p.active || 0) / max * blocks)) : 0;
    let detail = max ? STATUS[p.level] : `no max set · <a href="/providers/${p.id}/edit">set one</a> to get warnings`;
    if (max && p.reported_max && p.reported_max !== max) detail += ` · provider reports ${p.reported_max}`;
    if (p.active === null) detail = "the provider doesn't report connections in use";
    return `<div class="conn lvl-${p.level}">
      <div class="conn-name">${name}</div>
      <div class="conn-bar" aria-hidden="true">${Array.from({ length: blocks }, (_, i) => `<i class="${i < lit ? 'lit' : ''}"></i>`).join('')}</div>
      <div class="conn-count"><b>${active}</b>${max ? ` / ${max}` : ''} in use</div>
      <div class="conn-detail small">${detail}</div>
    </div>`;
  }

  function render(data) {
    if (!data) { list.innerHTML = '<p class="error small">Could not load connection info</p>'; return; }
    const ps = data.providers || [];
    if (!ps.length) {
      list.innerHTML = data.check_seconds
        ? '<p class="muted small">Waiting for the first check…</p>'
        : '<p class="muted small">Background checks are off (Settings). Use Check now.</p>';
    } else {
      list.innerHTML = ps.map(row).join('');
    }
    const latest = ps.map(p => p.checked_at).sort().pop();
    checked.textContent = latest ? `checked ${since(latest)}` : '';
    const full = ps.filter(p => p.level === 'full');
    document.title = full.length ? `⚠ Full: ${full.map(p => p.label || p.name).join(', ')} · ${baseTitle}` : baseTitle;

    const starts = data.recent_starts || [];
    recentBox.hidden = !starts.length;
    recentList.innerHTML = starts.map(s =>
      `<li>${esc(s.name)} <span class="muted">· ${esc(s.label)} · ${since(s.ts)}</span></li>`).join('');
  }

  async function load() { render(await getJSON('/api/connections')); }

  document.getElementById('conn-check').addEventListener('click', async (e) => {
    e.target.disabled = true;
    checked.textContent = 'checking…';
    render(await api('/api/connections/check'));
    e.target.disabled = false;
  });

  load();
  setInterval(() => { if (!document.hidden) load(); }, 15000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
})();
