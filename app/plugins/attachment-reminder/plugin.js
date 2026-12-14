// Forgotten attachment reminder: checks only what you wrote, not the quoted reply.
FukuMail.plugin('attachment-reminder', (app, settings) => {
  const BUILT_IN = ['attach', 'attached', 'attachment', 'enclosed', 'see the file', 'herewith',
    'συνημμένο', 'συνημμένα', 'επισυνάπτω', 'επισυναπτόμενο',
    'anbei', 'anhang', 'angehängt', 'ci-joint', 'pièce jointe', 'adjunto', 'adjunta', 'allegato', 'in bijlage', 'bijgevoegd', 'em anexo', 'anexo'];
  const words = () => [...BUILT_IN, ...(settings.words || [])].map((w) => w.toLowerCase());

  app.intercept('beforeSend', (payload, composer) => {
    const files = (composer.files?.length || 0) + (composer.forwardFiles?.length || 0);
    if (files) return true;
    const own = (payload.text || '')
      .split(/\n-- \n/)[0]                                    // above the signature
      .split(/\n\n(On .+ wrote:|---------- Forwarded message)/)[0]  // above the quote
      .split('\n').filter((l) => !/^\s*>/.test(l)).join('\n').toLowerCase();
    const hit = words().find((w) => own.includes(w));
    if (!hit) return true;
    return confirm(`Your message says “${hit}”, but nothing is attached.\n\nSend it anyway?`);
  });
});
