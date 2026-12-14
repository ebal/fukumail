// Keyboard shortcuts. Press ? for the list.
FukuMail.plugin('keyboard-shortcuts', (app, settings) => {
  const vim = settings.vim_keys !== false;
  const LIST = [
    [vim ? 'j / ↓' : '↓', 'Next message'], [vim ? 'k / ↑' : '↑', 'Previous message'], ['u', 'Back to the list'],
    ['c', 'New message'], ['r', 'Reply'], ['a', 'Reply all'], ['f', 'Forward'],
    ['e', 'Archive'], ['!', 'Junk / not junk'], ['# or Delete', 'Delete'], ['Shift + Delete', 'Delete forever'],
    ['v', 'Move to folder'], ['l', 'Tag'],
    ['s', 'Flag'], ['m', 'Mark read / unread'], ['x', 'Select message'], ['*', 'Select all'],
    ['/', 'Search'], ['z', 'Focus mode'], ['[', 'Collapse or expand the sidebar'], ['t', 'Rich / text view'], ['+ and −', 'Text size'],
    ['g then i', 'Go to Inbox'], ['g then s', 'Go to Sent'], ['g then d', 'Go to Drafts'], ['g then a', 'Go to Archive'],
    ['g then j', 'Go to Junk'], ['g then t', 'Go to Trash'], ['Right-click', 'Every action for a message'],
    ['Ctrl + Enter', 'Send (while writing)'], ['?', 'Show this list'],
  ];
  let prefix = null;

  const render = (el) => {
    el.insertAdjacentHTML('beforeend', `<h3>Keyboard shortcuts</h3><div class="shortcuts">${LIST.map(([k, d]) =>
      `<div><span>${app.esc(d)}</span><span>${k.split(' ').map((p) => (['then', 'or', '/', 'and', '+'].includes(p) ? `<span class="faint"> ${p} </span>` : `<kbd>${app.esc(p)}</kbd>`)).join('')}</span></div>`).join('')}</div>`);
  };
  app.addSettingsTab({ id: 'shortcuts', label: 'Shortcuts', icon: 'keyboard', render });

  document.addEventListener('keydown', (e) => {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target;
    if (t.closest?.('input, textarea, select, [contenteditable], .compose') || document.querySelector('dialog[open]')) return;
    const S = app.state;
    const k = e.key;
    if (prefix === 'g') {
      prefix = null;
      const role = { i: 'inbox', s: 'sent', d: 'drafts', a: 'archive', t: 'trash', j: 'junk' }[k];
      if (role) { e.preventDefault(); app.goRole(role); }
      return;
    }
    const open = () => S.open?.item;
    const map = {
      ArrowDown: () => app.next(), ArrowUp: () => app.prev(),
      ...(vim ? { j: () => app.next(), k: () => app.prev() } : {}),
      u: () => app.closeReader(), c: () => app.compose(),
      r: () => open() && app.reply('reply'), a: () => open() && app.reply('all'), f: () => open() && app.reply('forward'),
      e: () => app.archive(), '!': () => (S.cur.role === 'junk' ? app.notJunk() : app.junk()),
      '#': () => app.trash(), Delete: () => app.trash(undefined, { permanent: e.shiftKey }),
      v: () => app.moveMenu(), l: () => app.tagMenu(), s: () => app.toggleFlag(), m: () => app.toggleRead(),
      x: () => open() && app.toggleCheck(app.keyOf(open())), '*': () => app.selectAll(),
      '/': () => app.focusSearch(), z: () => app.toggleFocus(), '[': () => app.toggleRail(),
      t: () => open() && app.setViewMode(S.viewMode === 'html' ? 'text' : 'html'),
      '+': () => app.fontStep(0.05), '=': () => app.fontStep(0.05), '-': () => app.fontStep(-0.05),
      g: () => { prefix = 'g'; setTimeout(() => { prefix = null; }, 1200); },
      '?': () => app.openSettings('shortcuts'),
    };
    const fn = map[k];
    if (fn) { e.preventDefault(); fn(); }
  });
});
