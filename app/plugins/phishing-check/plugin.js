// Phishing warnings: a banner above the message listing what looks wrong.
FukuMail.plugin('phishing-check', (app) => {
  const { esc, icon } = app;
  app.on('message', ({ msg, banners }) => {
    const d = msg.plugins?.['phishing-check'];
    if (!d || !banners) return;
    const danger = d.level === 'danger';
    const title = danger ? 'This could be phishing' : 'Take care with this message';
    banners.insertAdjacentHTML('afterbegin', `<div class="banner phish-banner lvl-${danger ? 'danger' : 'warn'}" role="alert">
      ${icon('alert')}<span class="text"><b>${title}</b>
      <ul>${d.warnings.map((w) => `<li>${esc(w.text)}</li>`).join('')}${d.more ? `<li>…and ${d.more} more</li>` : ''}</ul>
      <span class="faint">Don't sign in, pay or download from it until you've checked another way.</span></span></div>`);
  });
});
