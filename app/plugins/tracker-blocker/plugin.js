// Tracker blocker: a quiet note under the sender when trackers were removed.
FukuMail.plugin('tracker-blocker', (app) => {
  const { esc, icon } = app;
  app.on('message', ({ msg, banners }) => {
    const d = msg.plugins?.['tracker-blocker'];
    if (!d?.count || !banners) return;
    const who = d.who.slice(0, 3).join(', ') + (d.who.length > 3 ? ` and ${d.who.length - 3} more` : '');
    banners.insertAdjacentHTML('beforeend', `<div class="banner tracker-banner">${icon('eyeoff')}
      <span class="text">Blocked ${d.count} ${d.count > 1 ? 'trackers' : 'tracker'}${who ? ` from ${esc(who)}` : ''}. The sender can't tell that you opened this.</span></div>`);
  });
});
