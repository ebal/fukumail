// Pin to top: a reader button (Pin / Unpin), and pinned messages first in their folder's
// list, with a pin beside the date. Searches and unified folders keep date order.
FukuMail.plugin('pin', (app) => {
  const { api, toast, qs, keyOf } = app;
  const P = '/api/plugins/pin';
  const MARK = { icon: 'pin', label: 'Pinned' };
  const info = (msg) => msg && msg.plugins && msg.plugins.pin;
  const openMsg = () => app.state.open && app.state.open.msg;
  // The folder's pin list is asked for on every list load; a message's own answer can be a
  // copy saved on this device earlier, so the list wins when it knows.
  const isPinned = (msg) => {
    const mine = pins.get(`${msg.account}|${msg.folder}`);
    return mine ? mine.some((p) => keyOf(p) === keyOf(msg)) : !!info(msg)?.pinned;
  };
  // "<account>|<folder>" → its pinned messages, newest pin first: kept per folder, so going
  // back to a folder shows its pins at once while they're asked for again.
  const pins = new Map();
  let asking = 0;

  const here = () => `${app.state.cur.account}|${app.state.cur.folder}`;
  function plainFolder() {
    const { cur, list, filters } = app.state;
    return !cur.view && cur.account != null && !String(cur.folder).startsWith('__')
      && !cur.query && !list.q.trim() && !filters.size;
  }

  app.addListTransform((items) => {
    const mine = plainFolder() && pins.get(here());
    if (!mine?.length) return items;
    const order = new Map(mine.map((p, i) => [keyOf(p), i]));
    const top = [];
    const rest = [];
    const shown = new Set();
    for (const row of items) {
      const keys = (row.members || [row]).map(keyOf);
      keys.forEach((k) => shown.add(k));
      const at = Math.min(...keys.map((k) => order.get(k) ?? Infinity));
      if (at === Infinity) rest.push(row);
      else top[at] = { ...row, pinned: true, marks: [...(row.marks || []), MARK] };
    }
    // Pinned messages older than the page loaded so far: the server's copy (kept, so marking
    // it read or flagged sticks).
    mine.forEach((p, i) => { if (!top[i] && !shown.has(keyOf(p))) top[i] = p; });
    return [...top.filter(Boolean), ...rest];
  });

  async function load() {
    if (!plainFolder()) return;
    const want = here();
    const ask = ++asking;
    let res;
    try {
      res = await api(`${P}/pinned?` + qs({ account: app.state.cur.account, folder: app.state.cur.folder }));
    } catch { return; }
    if (ask !== asking || want !== here()) return;
    const items = res.items.map((p) => ({ ...p, pinned: true, marks: [MARK] }));
    const same = JSON.stringify(sig(pins.get(want) || [])) === JSON.stringify(sig(items));
    pins.set(want, items);
    if (!same) { app.relist(); app.renderReaderBar(); }
  }
  const sig = (list) => list.map((p) => [keyOf(p), p.seen, p.flagged, (p.tags || []).join()]);

  app.on('list', load);
  // Archived, moved or deleted from the list: off the top too (an Undo reloads the list).
  app.on('removed', ({ keys }) => {
    const gone = new Set(keys);
    for (const [k, list] of pins) pins.set(k, list.filter((p) => !gone.has(keyOf(p))));
  });

  app.addReaderAction({
    id: 'pin',
    get label() { return openMsg() && isPinned(openMsg()) ? 'Unpin' : 'Pin to top'; },
    get icon() { return openMsg() && isPinned(openMsg()) ? 'pinoff' : 'pin'; },
    when: (msg) => !!info(msg),
    onClick: (msg) => setPinned(msg, !isPinned(msg)),
  });

  // The message's menu in the list (right-click; a long press on a phone): one row at a time.
  app.addRowMenuItems((row, items) => {
    const members = row.members || [row];
    if (!plainFolder() || items.length !== members.length) return [];        // a selection of several rows
    const pinned = members.filter(isPinned);
    return pinned.length
      ? [{ label: 'Unpin', icon: 'pinoff', onClick: async () => { for (const m of pinned) await setPinned(m, false); } }]
      : [{ label: 'Pin to top', icon: 'pin', onClick: () => setPinned(row, true) }];
  });

  async function setPinned(msg, pinned) {
    try {
      await api(`${P}/pin`, { method: 'POST', body: { account: msg.account, folder: msg.folder, uid: msg.uid, pinned } });
    } catch (e) { toast(e.message, { error: true }); return; }
    for (const m of new Set([msg, openMsg()])) if (info(m) && keyOf(m) === keyOf(msg)) info(m).pinned = pinned;
    const k = `${msg.account}|${msg.folder}`;
    const mine = (pins.get(k) || []).filter((p) => keyOf(p) !== keyOf(msg));
    const row = pinned && app.itemByKey(keyOf(msg));        // shown at once; the server's copy follows
    pins.set(k, row ? [{ ...row, members: undefined, pinned: true, marks: [MARK] }, ...mine] : mine);
    app.relist();
    app.renderReaderBar();
    toast(pinned ? 'Pinned to the top of this folder' : 'Unpinned', { action: 'Undo', timeout: 5000, onAction: () => setPinned(msg, !pinned) });
    load();
  }
});
