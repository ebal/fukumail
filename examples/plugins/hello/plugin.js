// Browser side of the example plugin.
FukuMail.plugin('hello', (app, settings) => {
  const { esc, icon } = app;

  // a banner above every message, from the server hook's data
  app.on('message', ({ msg, banners }) => {
    const data = msg.plugins.hello;
    if (!data) return;
    banners.insertAdjacentHTML('beforeend',
      `<div class="banner hello-banner">${icon('sparkle')}<span class="text">${esc(data.greeting)}</span></div>`);
  });

  // a button in the reader toolbar
  app.addReaderAction({ id: 'hello', label: 'Say hello', icon: 'zap',
    onClick: (msg) => app.toast(`${settings.greeting || 'Hello!'} ${msg.from?.name || ''}`) });

  // a page under "Apps" in the sidebar
  app.addView({
    id: 'hello', label: 'Hello', icon: 'sparkle',
    render: async (el) => {
      const { visits } = await app.api('/api/plugins/hello/count', { method: 'POST' });
      el.innerHTML = `<div class="reader-inner"><h1>${esc(settings.greeting || 'Hello!')}</h1><p>You opened this page ${visits} time(s).</p></div>`;
    },
  });
});
