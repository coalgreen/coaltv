// Small shared helpers for the CoalTV UI.
async function api(url, body) {
  try {
    const r = await fetch(url, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body || {}),
    });
    if (!r.ok) { toast(`Error ${r.status}`, true); return null; }
    return await r.json();
  } catch (e) {
    toast('Network error', true);
    return null;
  }
}

async function getJSON(url) {
  try {
    const r = await fetch(url);
    return r.ok ? await r.json() : null;
  } catch (e) { return null; }
}

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
}

let toastTimer;
function toast(msg, isError) {
  const t = document.getElementById('toast');
  if (!t) return;
  t.textContent = msg;
  t.className = 'toast' + (isError ? ' bad' : '');
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 2200);
}

document.addEventListener('click', async (e) => {
  const btn = e.target.closest('[data-copy]');
  if (!btn) return;
  const text = btn.dataset.copy;
  try {
    await navigator.clipboard.writeText(text);
  } catch (err) {
    // Clipboard API needs HTTPS; fall back to selecting the field.
    const input = btn.parentElement.querySelector('input');
    if (input) { input.select(); document.execCommand('copy'); }
  }
  toast('Copied');
});

// ---- windows: collapse to the title bar, remembered per page in this browser
document.querySelectorAll('.card').forEach((win, i) => {
  const btn = win.querySelector('.win-min');
  if (!btn) return;
  const key = `win:${location.pathname}:${win.id || i}`;
  const set = (closed) => {
    win.classList.toggle('rolled', closed);
    btn.setAttribute('aria-expanded', String(!closed));
    btn.setAttribute('aria-label', closed ? 'Open this window' : 'Collapse this window');
  };
  let closed = false;
  try { closed = localStorage.getItem(key) === '1'; } catch (e) { /* storage off */ }
  set(closed);
  const flip = () => {
    closed = !closed;
    set(closed);
    try { closed ? localStorage.setItem(key, '1') : localStorage.removeItem(key); } catch (e) { /* storage off */ }
  };
  btn.addEventListener('click', flip);
  win.querySelector('.bar').addEventListener('dblclick', (e) => { if (!e.target.closest('button')) flip(); });
});

// ---- taskbar: menu, clock, connections, color scheme
(function () {
  const start = document.getElementById('start');
  if (!start) return;
  document.addEventListener('click', (e) => { if (start.open && !start.contains(e.target)) start.open = false; });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && start.open) { start.open = false; start.querySelector('summary').focus(); }
  });

  const clock = document.getElementById('clock');
  const tick = () => { clock.textContent = new Date().toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }); };
  tick();
  setInterval(tick, 10000);

  const tray = document.getElementById('tray-conn');
  async function conns() {
    const d = await getJSON('/api/connections');
    tray.innerHTML = ((d && d.providers) || []).filter(p => p.active !== null && !p.error).map(p =>
      `<span class="lamp lvl-${esc(p.level)}" title="${esc(p.name)}: ${esc(p.active)}${p.max ? ` of ${esc(p.max)}` : ''} in use"><i></i>${esc(p.label || p.name)} ${esc(p.active)}${p.max ? `/${esc(p.max)}` : ''}</span>`).join('');
    tray.hidden = !tray.innerHTML;
  }
  conns();
  setInterval(() => { if (!document.hidden) conns(); }, 30000);

  document.getElementById('scheme').addEventListener('click', () => {
    const next = document.documentElement.dataset.scheme === 'classic' ? 'coal' : 'classic';
    document.documentElement.dataset.scheme = next;
    try { localStorage.setItem('scheme', next); } catch (e) { /* storage off */ }
  });
})();
