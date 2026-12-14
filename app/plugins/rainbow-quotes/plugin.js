// Rainbow quotes: each quote level gets its own pastel colour.
FukuMail.plugin('rainbow-quotes', (app, settings) => {
  // Inside the HTML frame the page is always light "paper", so fixed pastel colours work.
  const PAPER = ['#8b7fd6', '#4fa384', '#d4835e', '#5b8fd1', '#c4a12c', '#cf6f8e', '#7f9b5c', '#a06bb8'];
  const frameCss = PAPER.map((c, i) => {
    const sel = Array.from({ length: i + 1 }, () => 'blockquote').join(' ');
    return `${sel}{border-left:3px solid ${c} !important;color:${c} !important;padding-left:.9em !important;margin-left:.2em !important;}
            ${sel} *{color:inherit !important;}`;
  }).join('\n');

  app.on('body', ({ mode, doc, el }) => {
    if (!el) return;
    if (mode === 'html') {
      const s = doc.createElement('style');
      s.textContent = frameCss;
      doc.head.append(s);
      return;
    }
    if (settings.expand_quotes) {
      el.querySelectorAll('.quote-toggle').forEach((b) => { b.nextElementSibling.hidden = false; b.remove(); });
    }
    if (mode === 'plain') {
      // Raw text: colour lines by how many ">" they start with.
      el.innerHTML = el.innerHTML.split('\n').map((line) => {
        const m = line.match(/^((?:&gt;\s?)+)/);
        if (!m) return line;
        const depth = Math.min(8, (m[1].match(/&gt;/g) || []).length);
        return `<span class="rq rq-${depth}">${line}</span>`;
      }).join('\n');
    }
  });
});
