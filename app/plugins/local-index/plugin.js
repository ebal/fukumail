// Fast local full-text search: progress in Settings, and an option to search all folders by default.
Halcyon.plugin('local-index', (app) => {
  const { esc, icon, api, toast } = app;
  const mine = () => app.prefs.plugin_prefs?.['local-index'] || {};

  app.on('ready', () => {
    if (!mine().search_all) return;
    app.state.filters.add('everywhere');
    document.querySelector('[data-filter="everywhere"]')?.setAttribute('aria-pressed', 'true');
  });

  async function paint(el) {
    const host = el.querySelector('#li-status');
    try {
      const s = await api('/api/plugins/local-index/status');
      const pct = s.cached ? Math.round((s.indexed / s.cached) * 100) : 0;
      host.innerHTML = `
        <div class="li-big"><strong>${s.indexed.toLocaleString()}</strong> of ${s.cached.toLocaleString()} messages searchable by their text <span class="faint">(${pct}%)</span></div>
        <div class="li-bar"><span style="width:${pct}%"></span></div>
        <p class="hint">${s.running ? 'Indexing now…' : s.last_run ? `Last round ${new Date(s.last_run * 1000).toLocaleTimeString()}, ${s.indexed_last_run} new.` : 'The first round starts shortly after Halcyon starts.'}${s.last_error ? ` Last error: ${esc(s.last_error)}` : ''}</p>
        <details><summary>Per folder</summary><div class="list-rows">${s.folders.map((f) =>
          `<div>${icon('folder')}<span class="grow">${esc(f.folder)}</span><span class="faint">${f.indexed}/${f.cached}</span></div>`).join('')}</div></details>`;
    } catch (e) { host.innerHTML = `<p class="faint">${esc(e.message)}</p>`; }
  }

  app.addSettingsTab({
    id: 'local-index', label: 'Search index', icon: 'search',
    render(el) {
      el.insertAdjacentHTML('beforeend', `<h3>Search index</h3>
        <p class="muted">Every message's text and attachment names are indexed on the server, so searching “All folders” finds words inside messages instantly, including mail you never opened.</p>
        <div id="li-status"><div class="spinner"></div></div>
        <div class="setting"><div class="text"><div>Search all folders by default</div><div class="hint">Turns on the “All folders” filter when you open Halcyon</div></div>
          <label class="switch"><input type="checkbox" id="li-all" ${mine().search_all ? 'checked' : ''}><span class="track"></span></label></div>
        <div class="row" style="margin-top:1rem"><button class="btn btn-sm" data-li="run">${icon('refresh')}Index new mail now</button>
          <button class="btn btn-sm btn-ghost" data-li="rebuild">Rebuild my index</button></div>`);
      paint(el);
      el.querySelector('#li-all').onchange = (e) => {
        const pp = { ...(app.prefs.plugin_prefs || {}) };
        pp['local-index'] = { ...(pp['local-index'] || {}), search_all: e.target.checked };
        app.setPref('plugin_prefs', pp);
      };
      el.addEventListener('click', async (e) => {
        const b = e.target.closest('[data-li]');
        if (!b) return;
        if (b.dataset.li === 'rebuild' && !confirm('Forget your search index and build it again?')) return;
        await api(`/api/plugins/local-index/${b.dataset.li}`, { method: 'POST' });
        toast(b.dataset.li === 'run' ? 'Indexing started' : 'Rebuilding your index');
        setTimeout(() => paint(el), 1500);
      });
    },
  });
});
