// Refresh buttons: any form with data-refresh="<provider id>" (empty = all providers). The page stays put, a small
// window shows the progress, and when it's done the parts marked data-fresh are updated in place.
(function () {
  const win = document.getElementById('job');
  if (!win) return;
  const $ = (id) => document.getElementById(id);
  const plural = (n, word) => `${Number(n).toLocaleString()} ${word}${n === 1 ? '' : 's'}`;
  const STEP = { waiting: 'waiting', lineup: 'getting channels…', guide: 'downloading guide…', done: 'done', failed: 'failed' };
  const active = (job) => job && (job.state === 'refreshing' || job.state === 'building');
  let timer = null;
  let misses = 0;

  // The refresh this tab started, until it has been told how it went.
  const mine = (id) => { try { id ? sessionStorage.setItem('job', id) : sessionStorage.removeItem('job'); } catch (e) { /* storage off */ } };
  const isMine = (id) => { try { return sessionStorage.getItem('job') === id; } catch (e) { return false; } };

  function busy(on) {
    document.querySelectorAll('[data-refresh] button').forEach((b) => { b.disabled = on; });
  }

  function show(job) {
    const steps = job.providers.length * 2 + 1;
    const at = job.providers.reduce((n, p) => n + ({ guide: 1, done: 2, failed: 2 }[p.step] || 0), 0);
    const done = job.state === 'done';
    const trouble = job.error || job.providers.some(p => p.error);
    win.hidden = false;
    win.classList.toggle('bad', done && Boolean(trouble));
    $('job-title').textContent = done ? (trouble ? 'Refreshed, with problems' : 'Refresh finished')
      : `Refreshing ${job.all ? 'all providers' : job.providers.map(p => p.name).join(', ')}`;
    $('job-list').innerHTML = job.providers.map(p => `<li class="${esc(p.step)}"><b>${esc(p.name)}</b>
      <span>${STEP[p.step] || esc(p.step)}</span>${p.error ? `<small>${esc(p.error)}</small>` : ''}</li>`).join('');
    $('job-bar').firstElementChild.style.width = `${done ? 100 : Math.max(4, at / steps * 100)}%`;
    let sum = job.state === 'building' ? 'Building the playlist and guide…' : '';
    if (done) {
      const add = (k) => job.providers.reduce((n, p) => n + (p[k] || 0), 0);
      const changes = [add('new_groups') && plural(add('new_groups'), 'new group'), add('new_channels') && plural(add('new_channels'), 'new channel'),
        add('removed_channels') && `${Number(add('removed_channels')).toLocaleString()} removed`].filter(Boolean);
      sum = job.error || `${job.channels === null ? '' : `${plural(job.channels, 'channel')} in your playlist. `}${
        changes.length ? `${changes.join(', ')}.` : (trouble ? '' : 'Nothing changed.')}`;
    }
    $('job-sum').textContent = sum;
    $('job-ok').textContent = done ? 'OK' : 'Hide';
  }

  async function update() {       // also used after "Download guide now"
    try {
      const r = await fetch(location.href);
      if (!r.ok) return;
      const page = new DOMParser().parseFromString(await r.text(), 'text/html');
      document.dispatchEvent(new CustomEvent('before-refreshed'));
      document.querySelectorAll('[data-fresh]').forEach((el) => {
        const now = page.querySelector(`[data-fresh="${el.dataset.fresh}"]`);
        if (now) el.innerHTML = now.innerHTML;
      });
      document.dispatchEvent(new CustomEvent('refreshed'));
    } catch (e) { /* the old numbers stay until the next load */ }
  }

  window.updateInPlace = update;

  async function poll() {
    const job = await getJSON('/api/refresh');
    if (!job || !job.state) {
      // No answer, or CoalTV restarted and forgot it.
      if (job || ++misses > 15) {
        busy(false);
        win.hidden = true;
        toast(job ? 'CoalTV restarted during the refresh. Try again.' : 'Lost contact with CoalTV', true);
        return;
      }
    } else {
      misses = 0;
      if (!win.dataset.hidden) show(job);
      if (!active(job)) {
        delete win.dataset.hidden;
        await update();
        busy(false);
        show(job);
        mine(null);
        return;
      }
    }
    timer = setTimeout(poll, 1000);
  }

  function follow() { clearTimeout(timer); misses = 0; busy(true); poll(); }

  document.addEventListener('submit', async (e) => {
    const form = e.target.closest('form[data-refresh]');
    if (!form) return;
    e.preventDefault();
    const menu = $('start');
    if (menu) menu.open = false;
    delete win.dataset.hidden;
    busy(true);
    const r = await api('/api/refresh', { provider: form.dataset.refresh || null });
    if (!r) { busy(false); return; }
    mine(r.job.id);
    if (r.already_running) toast('A refresh is already running');
    follow();
  });

  $('job-ok').addEventListener('click', async () => {
    win.hidden = true;
    const job = await getJSON('/api/refresh');
    if (active(job)) win.dataset.hidden = '1';       // comes back when it's finished
  });

  // Opened or changed page while one is running: pick it up. Finished on the way here: say so once.
  getJSON('/api/refresh').then((job) => {
    if (active(job)) follow();
    else if (job && job.id && isMine(job.id)) { show(job); mine(null); }
  });
})();
