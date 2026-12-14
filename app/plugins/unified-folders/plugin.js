// Unified & smart folders: one sidebar section of cross-account folders and saved queries.
FukuMail.plugin('unified-folders', (app, settings) => {
  const UNIFIED = {
    inbox: ['All inboxes', 'inbox'], sent: ['All sent', 'send'], drafts: ['All drafts', 'drafts'],
    archive: ['All archives', 'archive'], junk: ['All junk', 'junk'], trash: ['All trash', 'trash'],
  };
  const SMART = {
    unread: ['Unread', 'mail', 'is:unread -in:junk -in:trash -in:spam'],
    flagged: ['Flagged', 'star', 'is:flagged'],
    today: ['Today', 'clock', 'newer_than:1d -in:junk -in:trash'],
    week: ['Last 7 days', 'calendar', 'newer_than:7d -in:junk -in:trash'],
    attachments: ['Attachments', 'clip', 'has:attachment -in:trash'],
    large: ['Large (over 5 MB)', 'download', 'larger:5M'],
  };
  const list = (v) => (Array.isArray(v) ? v : String(v || '').split(/[\s,]+/)).map((x) => x.trim().toLowerCase()).filter(Boolean);

  app.addNavSection({
    id: 'unified',
    title: 'Unified',
    items: () => {
      const st = app.state;
      const folders = app.allFolders();
      const out = [];
      for (const role of list(settings.unified)) {
        if (!UNIFIED[role]) continue;
        // one account: the unified Inbox is just the Inbox, so only show it with several
        if (role === 'inbox' && st.accounts.length < 2) continue;
        const unread = role === 'inbox' ? folders.filter((f) => f.role === 'inbox').reduce((n, f) => n + (f.unread || 0), 0) : 0;
        out.push({ folder: role === 'inbox' ? '__unified__' : `__unified:${role}`, role, label: UNIFIED[role][0], icon: UNIFIED[role][1], count: unread });
      }
      for (const key of list(settings.smart)) {
        if (!SMART[key]) continue;
        out.push({ folder: '__all__', label: SMART[key][0], icon: SMART[key][1], query: SMART[key][2] });
      }
      return out;
    },
  });
});
