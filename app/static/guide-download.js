// "Download guide now" buttons: anything with data-guide="<provider id>".
document.addEventListener('click', async (e) => {
  const btn = e.target.closest('[data-guide]');
  if (!btn) return;
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = 'Downloading…';
  const r = await api(`/api/providers/${btn.dataset.guide}/download-guide`, {});
  btn.disabled = false;
  btn.textContent = label;
  if (r && r.ok) {
    toast(r.message || 'Done');
    document.dispatchEvent(new CustomEvent('guide-downloaded'));
    if (!document.getElementById('gc-detail')) setTimeout(() => window.updateInPlace(), 5000);
  } else {
    toast((r && r.error) || 'Download failed', true);
  }
});
