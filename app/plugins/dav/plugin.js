// Calendars & contacts (CalDAV / CardDAV): a Calendar page, a Contacts page, a Tasks
// board, a Settings tab for the accounts, an "Add to calendar" banner on invitations and
// "Make a task" on every email.
FukuMail.plugin('dav', (app) => {
  const { esc, icon, api, qs, toast } = app;
  const { avatar } = app.util;
  const P = '/api/plugins/dav';
  const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const pad = (n) => String(n).padStart(2, '0');
  const ymd = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const hm = (d) => `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const addDays = (d, n) => { const x = new Date(d); x.setDate(x.getDate() + n); return x; };
  const dayStart = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const weekStart = (d) => addDays(dayStart(d), -((d.getDay() + 6) % 7));     // Monday
  const sameDay = (a, b) => ymd(a) === ymd(b);
  const fmt = (d, o) => d.toLocaleString(undefined, o);

  let accounts = null;
  const myPrefs = () => app.prefs.plugin_prefs?.dav || {};
  const setMyPref = (k, v) => app.setPref('plugin_prefs', { ...(app.prefs.plugin_prefs || {}), dav: { ...myPrefs(), [k]: v } });

  // Time format: the person's choice for all of FukuMail (Settings → Appearance), also
  // offered here: 'auto' (the browser's language), '24' (14:30) or '12' (2:30 PM).
  const CLOCKS = [['auto', 'Automatic'], ['24', '24-hour (14:30)'], ['12', 'AM/PM (2:30 PM)']];
  const clock = () => app.util.clock();
  const timeLabel = (d) => app.util.timeOf(d);
  const hourLabel = (h) => app.util.timeOf(new Date(2000, 0, 1, h), { hourOnly: true });
  // Before 0.14 the calendar had its own setting: carry it over once.
  if (['24', '12'].includes(myPrefs().clock) && !app.prefs.time_format) app.setPref('time_format', myPrefs().clock);
  const clockSelect = (attrs) => `<select class="input dv-clock" ${attrs} aria-label="Time format">${CLOCKS.map(([v, l]) => `<option value="${v}" ${clock() === v ? 'selected' : ''}>${l}</option>`).join('')}</select>`;
  // A time typed in the event form: 14:30, 1430, 14h30, 2:30 pm, 2pm… → "HH:MM", or null.
  function parseTime(text) {
    const m = String(text || '').trim().toLowerCase().replace(/\s+/g, '').match(/^(\d{1,2})(?:[:.h]?(\d{2}))?(a|am|p|pm)?$/);
    if (!m) return null;
    let h = Number(m[1]);
    const min = Number(m[2] || 0);
    if (m[3]) { if (h < 1 || h > 12) return null; h = (h % 12) + (m[3].startsWith('p') ? 12 : 0); }
    if (h > 23 || min > 59) return null;
    return `${pad(h)}:${pad(min)}`;
  }
  // The form shows times in the chosen format; Automatic keeps the browser's own time picker.
  const timeValue = (d) => (clock() === 'auto' ? hm(d) : timeLabel(d));
  const timeInput = (name, d, ro) => (clock() === 'auto'
    ? `<input class="input dv-t" type="time" name="${name}" value="${hm(d)}" ${ro ? 'readonly' : ''}>`
    : `<input class="input dv-t" type="text" inputmode="text" autocomplete="off" name="${name}" value="${esc(timeValue(d))}" placeholder="${clock() === '24' ? '14:30' : '2:30 PM'}" ${ro ? 'readonly' : ''}>`);

  async function loadAccounts(force) {
    if (!accounts || force) accounts = (await api(`${P}/accounts`)).accounts;
    return accounts;
  }
  const collections = (kind) => (accounts || []).flatMap((a) => a.collections.filter((c) => c.kind === kind).map((c) => ({ ...c, account: a.id, accountLabel: a.label })));
  const nameOf = (c) => c.label || c.name;

  // An event's dates as local Date objects. All-day ends are exclusive.
  function span(ev) {
    if (ev.all_day) {
      const [y, m, d] = ev.start.slice(0, 10).split('-').map(Number);
      const [y2, m2, d2] = (ev.end || ev.start).slice(0, 10).split('-').map(Number);
      const s = new Date(y, m - 1, d);
      const e = new Date(y2, m2 - 1, d2);
      return { s, e: e > s ? e : addDays(s, 1) };
    }
    const s = new Date(ev.start);
    const e = new Date(ev.end || ev.start);
    return { s, e: e > s ? e : new Date(s.getTime() + 30 * 60000) };
  }
  const onDay = (ev, day) => { const { s, e } = span(ev); const d0 = dayStart(day), d1 = addDays(d0, 1); return s < d1 && e > d0; };

  /* ===================================================================== calendar */
  const MODES = ['month', 'week', 'workweek', 'agenda'];
  const savedMode = () => (MODES.includes(myPrefs().mode) ? myPrefs().mode : 'month');
  const cal = { mode: savedMode(), cursor: new Date(), el: null, events: [], errors: [] };
  // Week and Work week share the hour grid; Work week shows Monday to Friday only.
  const isWeek = () => cal.mode === 'week' || cal.mode === 'workweek';

  function range() {
    if (isWeek()) { const s = weekStart(cal.cursor); return [s, addDays(s, cal.mode === 'workweek' ? 5 : 7)]; }
    if (cal.mode === 'agenda') { const s = dayStart(cal.cursor); return [s, addDays(s, 42)]; }
    const first = new Date(cal.cursor.getFullYear(), cal.cursor.getMonth(), 1);
    const s = weekStart(first);
    return [s, addDays(s, 42)];
  }

  function title() {
    const [s, e] = range();
    if (cal.mode === 'month') return fmt(cal.cursor, { month: 'long', year: 'numeric' });
    const last = addDays(e, -1);
    const sameMonth = s.getMonth() === last.getMonth();
    return `${fmt(s, { day: 'numeric', month: sameMonth ? undefined : 'short' })} – ${fmt(last, { day: 'numeric', month: 'short', year: 'numeric' })}`;
  }

  async function renderCalendar(el) {
    cal.el = el;
    cal.mode = savedMode();   // read now, not as the plugin started: the account may have been refreshed since
    el.innerHTML = `<div class="dv-cal"><div class="dv-loading"><div class="spinner"></div></div></div>`;
    try { await loadAccounts(true); } catch (e) { el.innerHTML = `<div class="dv-empty">${esc(e.message)}</div>`; return; }
    if (!collections('calendar').length) {
      el.innerHTML = `<div class="dv-empty">${icon('calendar')}<h2>No calendars yet</h2>
        <p class="muted">Add your CalDAV account (Nextcloud, Radicale, Baïkal, Fastmail, iCloud…) and its calendars show up here.</p>
        <button class="btn btn-primary" data-dv="setup">${icon('plus')}Add an account</button></div>`;
      el.querySelector('[data-dv="setup"]').onclick = () => app.openSettings('dav');
      return;
    }
    drawCalendar();
    await fetchEvents();
  }

  async function fetchEvents() {
    const [s, e] = range();
    const want = `${cal.mode}${ymd(s)}`;
    cal.want = want;
    try {
      const res = await api(`${P}/events?` + qs({ start: s.toISOString(), end: e.toISOString() }));
      if (cal.want !== want) return;
      cal.events = res.events;
      cal.errors = res.errors;
    } catch (err) {
      cal.events = [];
      cal.errors = [err.message];
    }
    drawCalendar();
  }

  function setClock(value) {
    app.setPref('time_format', value);     // redraws through the 'clock' event below
    for (const s of document.querySelectorAll('.dv-clock')) s.value = clock();   // the other copy (Settings or the calendar)
  }
  app.on('clock', () => {
    drawCalendar();
    for (const s of document.querySelectorAll('.dv-clock')) s.value = clock();
  });

  function drawCalendar() {
    const el = cal.el;
    if (!el || !el.isConnected) return;
    const cals = collections('calendar');
    const byAccount = (accounts || []).filter((a) => a.collections.some((c) => c.kind === 'calendar'));
    const body = isWeek() ? weekGrid() : cal.mode === 'agenda' ? agenda() : monthGrid();
    el.innerHTML = `<div class="dv-cal mode-${cal.mode}">
      <aside class="dv-side">
        <button class="btn btn-primary dv-new" data-dv="new">${icon('plus')}New event</button>
        ${byAccount.map((a) => `<div class="dv-group"><div class="dv-group-title">${esc(a.label)}</div>
          ${a.collections.filter((c) => c.kind === 'calendar').map((c) => `<label class="dv-calrow c${c.colour}">
            <input type="checkbox" data-dv="show" data-acc="${esc(a.id)}" data-href="${esc(c.href)}" ${c.enabled ? 'checked' : ''}>
            <span class="dv-box">${icon('check')}</span><span class="dv-calname">${esc(nameOf(c))}</span>
            ${c.readonly ? `<span class="faint" data-tip="Read-only">${icon('lock')}</span>` : ''}</label>`).join('')}</div>`).join('')}
        <label class="dv-clock-row"><span class="faint">${icon('clock')}Time format</span>${clockSelect('data-dv-clock')}</label>
        <button class="btn btn-sm btn-ghost" data-dv="manage">${icon('settings')}Manage calendars</button>
      </aside>
      <section class="dv-main">
        <header class="dv-bar">
          <button class="btn btn-sm" data-dv="today">Today</button>
          <button class="icon-btn" data-dv="prev" data-tip="Previous">${icon('back')}</button>
          <button class="icon-btn dv-fwd" data-dv="next" data-tip="Next">${icon('back')}</button>
          <h2 class="dv-title">${esc(title())}</h2>
          <div class="segmented" role="group" aria-label="View">
            ${[['month', 'Month'], ['week', 'Week'], ['workweek', 'Work week'], ['agenda', 'Agenda']].map(([m, l]) => `<button data-dv="mode" data-mode="${m}" aria-pressed="${cal.mode === m}">${l}</button>`).join('')}
          </div>
        </header>
        ${cal.errors.length ? `<div class="banner dv-banner">${icon('alert')}<span class="text">${cal.errors.map(esc).join('<br>')}</span></div>` : ''}
        ${cals.some((c) => c.enabled) ? '' : '<div class="banner dv-banner">' + icon('info') + '<span class="text">Every calendar is hidden. Tick one on the left.</span></div>'}
        <div class="dv-body">${body}</div>
      </section></div>`;
    bindCalendar(el);
    if (isWeek()) {
      const grid = el.querySelector('.dv-week-scroll');
      if (grid && !cal.scrolled) { grid.scrollTop = grid.scrollHeight * (7.5 / 24); }
    }
  }

  const chip = (ev, cls = '') => {
    const { s } = span(ev);
    return `<button class="dv-ev c${ev.colour} ${ev.all_day ? 'allday' : ''} ${cls}" data-ev="${cal.events.indexOf(ev)}" title="${esc(ev.title)}">
      ${ev.all_day ? '' : `<span class="dv-time">${esc(timeLabel(s))}</span>`}<span class="dv-evt">${esc(ev.title || '(no title)')}</span></button>`;
  };

  function monthGrid() {
    const [s] = range();
    const today = new Date();
    const names = [...Array(7)].map((_, i) => fmt(addDays(s, i), { weekday: 'short' }));
    let html = `<div class="dv-month"><div class="dv-dow">${names.map((n) => `<span>${esc(n)}</span>`).join('')}</div><div class="dv-days">`;
    for (let i = 0; i < 42; i++) {
      const day = addDays(s, i);
      const evs = cal.events.filter((ev) => onDay(ev, day));
      const out = day.getMonth() !== cal.cursor.getMonth();
      html += `<div class="dv-day ${out ? 'out' : ''} ${sameDay(day, today) ? 'today' : ''}" data-day="${ymd(day)}">
        <span class="dv-num">${day.getDate()}</span>
        ${evs.slice(0, 3).map((ev) => chip(ev)).join('')}
        ${evs.length > 3 ? `<button class="dv-more" data-more="${ymd(day)}">${evs.length - 3} more</button>` : ''}</div>`;
    }
    return html + '</div></div>';
  }

  function weekGrid() {
    const [s, e] = range();
    const today = new Date();
    const days = [...Array(Math.round((e - s) / 864e5))].map((_, i) => addDays(s, i));
    const allDay = days.map((d) => cal.events.filter((ev) => (ev.all_day || span(ev).e - span(ev).s >= 864e5) && onDay(ev, d)));
    const H = 2.6;          // rem per hour
    const TWO_LINES = 2.4;  // rem a block needs for the title above the time (two .76rem lines and padding)
    const cols = days.map((d) => {
      const evs = cal.events.filter((ev) => !ev.all_day && span(ev).e - span(ev).s < 864e5 && onDay(ev, d))
        .map((ev) => ({ ev, ...span(ev) })).sort((a, b) => a.s - b.s);
      // Side by side only where they overlap: each cluster of overlapping events
      // shares the width; an event on its own gets all of it.
      let lanes = [];
      let cluster = [];
      let clusterEnd = 0;
      const close = () => { cluster.forEach((x) => { x.n = lanes.length; }); cluster = []; lanes = []; };
      for (const x of evs) {
        if (cluster.length && x.s >= clusterEnd) close();
        let lane = lanes.findIndex((end) => end <= x.s);
        if (lane < 0) { lane = lanes.length; lanes.push(x.e); } else lanes[lane] = x.e;
        x.lane = lane;
        cluster.push(x);
        clusterEnd = Math.max(clusterEnd, x.e);
      }
      close();
      const d0 = dayStart(d);
      return `<div class="dv-col ${sameDay(d, today) ? 'today' : ''}" data-day="${ymd(d)}">
        ${evs.map((x) => {
          const top = Math.max(0, (x.s - d0) / 36e5);
          const end = Math.min(24, (x.e - d0) / 36e5);
          const height = Math.max(.45, end - top) * H - .1;
          // Too low for two lines: title and time share one line instead of overlapping.
          return `<button class="dv-ev c${x.ev.colour} dv-block ${height < TWO_LINES ? 'short' : ''}" data-ev="${cal.events.indexOf(x.ev)}" title="${esc(x.ev.title)}"
            style="top:${top * H}rem;height:${height}rem;left:${(x.lane / x.n) * 100}%;width:${100 / x.n}%">
            <span class="dv-evt">${esc(x.ev.title || '(no title)')}</span><span class="dv-time">${esc(timeLabel(x.s))}${x.ev.location ? ' · ' + esc(x.ev.location) : ''}</span></button>`;
        }).join('')}
        ${sameDay(d, today) ? `<span class="dv-now" style="top:${((today - d0) / 36e5) * H}rem"></span>` : ''}</div>`;
    }).join('');
    return `<div class="dv-week" style="--hour:${H}rem;--days:${days.length}">
      <div class="dv-week-head"><span></span>${days.map((d) => `<span class="${sameDay(d, today) ? 'today' : ''}"><b>${d.getDate()}</b> ${esc(fmt(d, { weekday: 'short' }))}</span>`).join('')}</div>
      <div class="dv-week-allday"><span class="faint">All day</span>${allDay.map((evs, i) => `<div data-day="${ymd(days[i])}">${evs.map((ev) => chip(ev)).join('')}</div>`).join('')}</div>
      <div class="dv-week-scroll"><div class="dv-hours">${[...Array(24)].map((_, h) => `<span>${h ? esc(hourLabel(h)) : ''}</span>`).join('')}</div>${cols}</div></div>`;
  }

  function agenda() {
    const [s] = range();
    const out = [];
    for (let i = 0; i < 42; i++) {
      const day = addDays(s, i);
      const evs = cal.events.filter((ev) => onDay(ev, day));
      if (!evs.length) continue;
      out.push(`<div class="dv-agenda-day ${sameDay(day, new Date()) ? 'today' : ''}"><div class="dv-agenda-date"><b>${day.getDate()}</b><span>${esc(fmt(day, { weekday: 'short', month: 'short' }))}</span></div>
        <div class="dv-agenda-list">${evs.map((ev) => {
          const { s: a, e: b } = span(ev);
          const when = ev.all_day ? 'All day' : `${timeLabel(a)} – ${timeLabel(b)}`;
          return `<button class="dv-agenda-ev" data-ev="${cal.events.indexOf(ev)}"><span class="dot c${ev.colour}"></span>
            <span class="dv-agenda-when">${esc(when)}</span><span class="dv-evt">${esc(ev.title || '(no title)')}</span>
            ${ev.location ? `<span class="faint">${esc(ev.location)}</span>` : ''}${ev.recurring ? `<span class="faint" data-tip="Repeats">${icon('refresh')}</span>` : ''}</button>`;
        }).join('')}</div></div>`);
    }
    return out.length ? `<div class="dv-agenda">${out.join('')}</div>` : '<div class="dv-empty small"><p class="muted">Nothing in the next six weeks.</p></div>';
  }

  function bindCalendar(el) {
    el.onclick = async (e) => {
      const b = e.target.closest('[data-dv]');
      const evb = e.target.closest('[data-ev]');
      if (evb) return openEvent(cal.events[Number(evb.dataset.ev)]);
      const more = e.target.closest('[data-more]');
      if (more) {
        const day = new Date(`${more.dataset.more}T12:00:00`);
        return app.menu(more, cal.events.filter((ev) => onDay(ev, day)).map((ev) => ({
          label: `${ev.all_day ? '' : timeLabel(span(ev).s) + '  '}${ev.title || '(no title)'}`, icon: 'calendar', onClick: () => openEvent(ev) })));
      }
      if (b) {
        const act = b.dataset.dv;
        if (act === 'today') cal.cursor = new Date();
        else if (act === 'prev' || act === 'next') {
          const k = act === 'prev' ? -1 : 1;
          if (cal.mode === 'month') cal.cursor = new Date(cal.cursor.getFullYear(), cal.cursor.getMonth() + k, 1);
          else cal.cursor = addDays(cal.cursor, k * (isWeek() ? 7 : 42));
        } else if (act === 'mode') { cal.mode = b.dataset.mode; setMyPref('mode', cal.mode); } else if (act === 'new') return openEvent(null, new Date());
        else if (act === 'manage') return app.openSettings('dav');
        else return;
        drawCalendar();
        return fetchEvents();
      }
      const slot = e.target.closest('.dv-day, .dv-col');
      if (slot && e.target === slot || e.target.classList?.contains('dv-num')) {
        const day = new Date(`${(slot || e.target.closest('.dv-day')).dataset.day}T09:00:00`);
        if (slot?.classList.contains('dv-col')) {
          const r = slot.getBoundingClientRect();
          const h = Math.floor(((e.clientY - r.top) / r.height) * 48) / 2;
          day.setHours(Math.floor(h), (h % 1) * 60);
        }
        openEvent(null, day);
      }
    };
    el.onchange = async (e) => {
      if (e.target.matches('[data-dv-clock]')) { setClock(e.target.value); return; }
      const box = e.target.closest('[data-dv="show"]');
      if (!box) return;
      try {
        await api(`${P}/collections`, { method: 'PUT', body: { account: box.dataset.acc, href: box.dataset.href, enabled: box.checked } });
        await loadAccounts(true);
        drawCalendar();
        fetchEvents();
      } catch (err) { toast(err.message, { error: true }); }
    };
  }

  /* ===================================================================== event editor */
  function dialog(cls, html) {
    const dlg = document.createElement('dialog');
    dlg.className = `dv-dialog ${cls}`;
    dlg.innerHTML = html;
    document.body.append(dlg);
    dlg.addEventListener('close', () => dlg.remove());
    dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg.close(); });
    dlg.showModal();
    return dlg;
  }

  async function openEvent(ev, when) {
    await loadAccounts();
    const writable = collections('calendar').filter((c) => !c.readonly);
    const occ = ev ? span(ev) : null;
    let data = { title: '', location: '', description: '', all_day: false, repeat: '' };
    if (ev) {
      data = { ...data, ...ev, repeat: '' };
      try {
        const full = await api(`${P}/event?` + qs({ account: ev.account, href: ev.href }));
        data = { ...data, title: full.title, location: full.location, description: full.description, repeat: full.repeat, etag: full.etag };
      } catch (err) { if (!ev.readonly) { toast(err.message, { error: true }); return; } }
    }
    if (!ev && !writable.length) { toast('None of your calendars can be written to', { error: true }); return; }
    const s = occ ? occ.s : when;
    const e = occ ? (data.all_day ? addDays(occ.e, -1) : occ.e) : new Date(when.getTime() + 36e5);
    const last = myPrefs().last_calendar;
    const current = ev ? `${ev.account}|${ev.calendar}` : (writable.find((c) => `${c.account}|${c.href}` === last) ? last : `${writable[0].account}|${writable[0].href}`);
    const ro = ev?.readonly;
    const dlg = dialog('dv-event', `<form method="dialog" class="dv-form">
      <header><span class="dot c${ev ? ev.colour : 0}" id="dv-dot"></span><input class="input dv-title-in" name="title" placeholder="Add a title" value="${esc(data.title)}" ${ro ? 'readonly' : ''} required>
        <button type="button" class="icon-btn" data-close data-tip="Close">${icon('x')}</button></header>
      <label class="dv-check"><input type="checkbox" name="all_day" ${data.all_day ? 'checked' : ''} ${ro ? 'disabled' : ''}> All day</label>
      <div class="dv-when">
        <span class="faint">Starts</span><input class="input" type="date" name="sd" value="${ymd(s)}" ${ro ? 'readonly' : ''}>${timeInput('st', s, ro)}
        <span class="faint">Ends</span><input class="input" type="date" name="ed" value="${ymd(e)}" ${ro ? 'readonly' : ''}>${timeInput('et', e, ro)}
      </div>
      <div class="dv-grid">
        <label>Repeats<select class="input" name="repeat" ${ro ? 'disabled' : ''}>
          ${[['', 'Doesn’t repeat'], ['DAILY', 'Every day'], ['WEEKLY', 'Every week'], ['MONTHLY', 'Every month'], ['YEARLY', 'Every year'], ...(data.repeat === 'CUSTOM' ? [['CUSTOM', 'Custom (as set elsewhere)']] : [])]
            .map(([v, l]) => `<option value="${v}" ${data.repeat === v ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
        <label>Calendar<select class="input" name="calendar" ${ro ? 'disabled' : ''}>
          ${(ro ? collections('calendar') : writable).map((c) => `<option value="${esc(c.account)}|${esc(c.href)}" data-colour="${c.colour}" ${`${c.account}|${c.href}` === current ? 'selected' : ''}>${esc(nameOf(c))}${accounts.length > 1 ? ` · ${esc(c.accountLabel)}` : ''}</option>`).join('')}</select></label>
      </div>
      <label>Where<input class="input" name="location" value="${esc(data.location)}" placeholder="Place or link" ${ro ? 'readonly' : ''}></label>
      <label>Notes<textarea class="input textarea" name="description" rows="4" ${ro ? 'readonly' : ''}>${esc(data.description)}</textarea></label>
      ${ev?.organizer ? `<p class="hint">Organiser: ${esc(ev.organizer)}</p>` : ''}
      ${ev?.recurring ? `<p class="hint">${icon('refresh')} Part of a series. Changing the time moves every event in it.</p>` : ''}
      ${ro ? '<p class="hint">' + icon('lock') + ' This calendar is read-only.</p>' : ''}
      <footer>${ev && !ro ? `<button type="button" class="btn btn-ghost btn-danger" data-dv="delete">${icon('trash')}Delete</button>` : ''}<span class="grow"></span>
        <button type="button" class="btn btn-ghost" data-close>${ro ? 'Close' : 'Cancel'}</button>
        ${ro ? '' : `<button class="btn btn-primary" value="save">${ev ? 'Save' : 'Add event'}</button>`}</footer></form>`);
    const f = dlg.querySelector('form');
    const allDayToggle = () => dlg.querySelectorAll('.dv-t').forEach((t) => { t.hidden = f.all_day.checked; });
    allDayToggle();
    f.all_day.onchange = allDayToggle;
    f.calendar.onchange = () => { dlg.querySelector('#dv-dot').className = `dot c${f.calendar.selectedOptions[0].dataset.colour}`; };
    f.calendar.onchange();
    f.sd.onchange = () => { if (f.ed.value < f.sd.value) f.ed.value = f.sd.value; };
    // Typed times are tidied to the chosen format when you leave the field (1700 → 17:00, 7pm → 7:00 PM).
    for (const t of [f.st, f.et]) {
      if (t.type === 'text') t.onblur = () => { const v = parseTime(t.value); if (v) t.value = timeValue(new Date(`2000-01-01T${v}`)); };
    }
    dlg.querySelectorAll('[data-close]').forEach((b) => { b.onclick = () => dlg.close(); });
    if (!ro) f.title.focus();
    const del = dlg.querySelector('[data-dv="delete"]');
    if (del) {
      del.onclick = () => {
        const run = async (one) => {
          try {
            await api(`${P}/event/delete`, { method: 'POST', body: { account: ev.account, href: ev.href, etag: data.etag, occurrence_start: one ? localIso(occ.s, ev.all_day) : null, tz: TZ } });
            dlg.close();
            toast(one ? 'Removed this one' : 'Event deleted');
            fetchEvents();
          } catch (err) { toast(err.message, { error: true }); }
        };
        if (ev.recurring) return app.menu(del, [{ label: 'Only this one', icon: 'calendar', onClick: () => run(true) },
          { label: 'The whole series', icon: 'trash', danger: true, onClick: () => confirm('Delete every event in this series?') && run(false) }]);
        if (confirm(`Delete “${data.title || 'this event'}”?`)) run(false);
      };
    }
    f.onsubmit = async (e2) => {
      e2.preventDefault();
      const allDay = f.all_day.checked;
      const st = f.st.value.trim() ? parseTime(f.st.value) : '09:00';
      const et = f.et.value.trim() ? parseTime(f.et.value) : st;
      if (!allDay && (!st || !et)) {
        toast(`Write the time like ${clock() === '12' ? '2:30 PM' : '14:30'}`, { error: true });
        (st ? f.et : f.st).focus();
        return;
      }
      let start = allDay ? f.sd.value : `${f.sd.value}T${st}`;
      let end = allDay ? ymd(addDays(new Date(`${f.ed.value}T12:00:00`), 1)) : `${f.ed.value}T${et}`;
      if (!allDay && end <= start) { toast('The event ends before it starts', { error: true }); return; }
      const [account, calendar] = f.calendar.value.split('|');
      const body = {
        account, calendar,
        fields: { title: f.title.value, location: f.location.value, description: f.description.value, all_day: allDay, start, end, tz: TZ, repeat: f.repeat.value },
      };
      if (ev) Object.assign(body, { href: ev.href, etag: data.etag, from_account: ev.account, occurrence_start: ev.recurring ? localIso(occ.s, ev.all_day) : null });
      const btn = f.querySelector('[value="save"]');
      btn.disabled = true;
      try {
        await api(`${P}/event`, { method: 'PUT', body });
        setMyPref('last_calendar', f.calendar.value);
        dlg.close();
        toast(ev ? 'Event saved' : 'Event added');
        if (!ev) { start = new Date(allDay ? `${start}T12:00:00` : start); if (start < range()[0] || start >= range()[1]) cal.cursor = start; drawCalendar(); }
        fetchEvents();
      } catch (err) { btn.disabled = false; toast(err.message, { error: true }); }
      void end;
    };
  }
  const localIso = (d, allDay) => (allDay ? ymd(d) : `${ymd(d)}T${hm(d)}:${pad(d.getSeconds())}`);

  /* ===================================================================== contacts */
  const ct = { el: null, list: [], q: '', sel: null, editing: false };

  async function renderContacts(el) {
    ct.el = el;
    el.innerHTML = `<div class="dv-loading"><div class="spinner"></div></div>`;
    try { await loadAccounts(true); } catch (e) { el.innerHTML = `<div class="dv-empty">${esc(e.message)}</div>`; return; }
    if (!collections('addressbook').length) {
      el.innerHTML = `<div class="dv-empty">${icon('users')}<h2>No address books yet</h2>
        <p class="muted">Add your CardDAV account and your contacts show up here, and in address suggestions when you write.</p>
        <button class="btn btn-primary" data-dv="setup">${icon('plus')}Add an account</button></div>`;
      el.querySelector('[data-dv="setup"]').onclick = () => app.openSettings('dav');
      return;
    }
    el.innerHTML = `<div class="dv-contacts"><aside class="dv-clist">
        <div class="dv-csearch"><input class="input" type="search" placeholder="Search contacts" value="${esc(ct.q)}">
          <button class="icon-btn" data-dv="new-contact" data-tip="New contact">${icon('plus')}</button>
          <button class="icon-btn" data-dv="sync" data-tip="Check for changes">${icon('refresh')}</button></div>
        <div class="dv-cl"></div></aside><section class="dv-card"></section></div>`;
    const input = el.querySelector('input[type="search"]');
    input.oninput = app.util.debounce(() => { ct.q = input.value; loadContacts(); }, 200);
    el.querySelector('[data-dv="new-contact"]').onclick = () => { ct.sel = null; drawCard({}); };
    el.querySelector('[data-dv="sync"]').onclick = async (e) => { e.currentTarget.classList.add('spin'); await loadContacts(true); toast('Contacts are up to date'); };
    el.querySelector('.dv-cl').onclick = (e) => {
      const row = e.target.closest('[data-c]');
      if (row) { ct.sel = ct.list[Number(row.dataset.c)].href; drawList(); drawCard(ct.list[Number(row.dataset.c)]); }
    };
    await loadContacts();
  }

  async function loadContacts(refresh) {
    try {
      const res = await api(`${P}/contacts?` + qs({ q: ct.q, ...(refresh ? { refresh: 1 } : {}) }));
      ct.list = res.contacts;
      if (!ct.list.length && res.syncing && !refresh) setTimeout(() => ct.el?.isConnected && loadContacts(), 2500);
    } catch (e) { toast(e.message, { error: true }); }
    drawList();
    const cur = ct.list.find((c) => c.href === ct.sel);
    if (cur && !ct.editing) drawCard(cur);
    else if (!ct.sel && !ct.editing) ct.el.querySelector('.dv-card').innerHTML = `<div class="dv-empty small">${icon('user')}<p class="muted">${ct.list.length.toLocaleString()} contact${ct.list.length === 1 ? '' : 's'}</p></div>`;
  }

  function drawList() {
    const box = ct.el?.querySelector('.dv-cl');
    if (!box) return;
    let letter = '';
    box.innerHTML = ct.list.map((c, i) => {
      const l = (c.fn || '#')[0].toUpperCase();
      const head = l !== letter ? `<div class="dv-letter">${esc(l)}</div>` : '';
      letter = l;
      return `${head}<button class="dv-crow ${c.href === ct.sel ? 'active' : ''}" data-c="${i}">${avatar({ name: c.fn, email: c.emails[0]?.value })}
        <span class="grow"><span class="dv-cname">${esc(c.fn || '(no name)')}</span><span class="faint">${esc(c.emails[0]?.value || c.org || c.phones[0]?.value || '')}</span></span></button>`;
    }).join('') || `<p class="faint dv-pad">${ct.q ? 'No one matches.' : 'No contacts yet.'}</p>`;
  }

  function drawCard(c) {
    ct.editing = false;
    const box = ct.el.querySelector('.dv-card');
    if (!c.href) return contactForm(box, c, () => loadContacts());
    const rows = [
      ...c.emails.map((e) => [e.type || 'email', `<a href="#" data-mail="${esc(e.value)}">${esc(e.value)}</a>`]),
      ...c.phones.map((p) => [p.type || 'phone', `<a href="tel:${esc(p.value.replace(/[^\d+]/g, ''))}">${esc(p.value)}</a>`]),
      ...(c.org ? [['company', esc(c.org) + (c.title ? ` · ${esc(c.title)}` : '')]] : c.title ? [['job title', esc(c.title)]] : []),
      ...(c.bday ? [['birthday', esc(c.bday)]] : []),
      ...(c.adr ? [['address', esc(c.adr)]] : []),
      ...(c.url ? [['website', /^https?:\/\//i.test(c.url) ? `<a href="${esc(c.url)}" target="_blank" rel="noopener noreferrer">${esc(c.url)}</a>` : esc(c.url)]] : []),
      ...(c.note ? [['notes', esc(c.note).replace(/\n/g, '<br>')]] : []),
    ];
    box.innerHTML = `<div class="dv-cview"><header>${avatar({ name: c.fn, email: c.emails[0]?.value }, 'big')}
        <div><h2>${esc(c.fn || '(no name)')}</h2><div class="faint">${esc(c.book_name)}</div></div><span class="grow"></span>
        ${c.emails[0] ? `<button class="btn btn-sm" data-mail="${esc(c.emails[0].value)}">${icon('send')}Write</button>` : ''}
        ${c.readonly ? '' : `<button class="icon-btn" data-dv="edit" data-tip="Edit">${icon('pen')}</button>
        <button class="icon-btn btn-danger" data-dv="del" data-tip="Delete">${icon('trash')}</button>`}</header>
      <dl>${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join('')}</dl></div>`;
    box.onclick = async (e) => {
      const m = e.target.closest('[data-mail]');
      if (m) { e.preventDefault(); return app.compose({ to: [`${c.fn} <${m.dataset.mail}>`] }); }
      const b = e.target.closest('[data-dv]');
      if (b?.dataset.dv === 'edit') { ct.editing = true; contactForm(box, c, () => { ct.editing = false; loadContacts(); }); }
      if (b?.dataset.dv === 'del' && confirm(`Delete ${c.fn || 'this contact'}?`)) {
        try {
          await api(`${P}/contact/delete`, { method: 'POST', body: { account: c.account, href: c.href, etag: c.etag } });
          ct.sel = null;
          toast('Contact deleted');
          loadContacts();
        } catch (err) { toast(err.message, { error: true }); }
      }
    };
  }

  function contactForm(box, c, done) {
    const books = collections('addressbook').filter((b) => !b.readonly && b.enabled);
    if (!books.length) { box.innerHTML = '<div class="dv-empty small"><p class="muted">None of your address books can be written to.</p></div>'; return; }
    const multi = (name, list, ph, type) => `<div class="dv-multi" data-multi="${name}">${[...(list?.length ? list : [{ value: '', type: '' }])].map((x) => `
        <div class="dv-mrow"><input class="input grow" type="${type}" value="${esc(x.value)}" placeholder="${ph}">
        <select class="input dv-mtype">${['', 'home', 'work', 'cell', 'other'].filter((t) => type === 'tel' || t !== 'cell')
          .map((t) => `<option value="${t}" ${(x.type || '').split(',')[0] === t ? 'selected' : ''}>${t || 'type'}</option>`).join('')}</select>
        <button type="button" class="icon-btn" data-drop data-tip="Remove">${icon('x')}</button></div>`).join('')}
      <button type="button" class="btn btn-sm btn-ghost" data-add>${icon('plus')}Add</button></div>`;
    box.innerHTML = `<form class="dv-cform">
      <h2>${c.href ? 'Edit contact' : 'New contact'}</h2>
      <label>Name<input class="input" name="fn" value="${esc(c.fn || '')}" autofocus></label>
      <label>Email</label>${multi('emails', c.emails, 'name@example.com', 'email')}
      <label>Phone</label>${multi('phones', c.phones, '+30 210 000 0000', 'tel')}
      <div class="dv-grid"><label>Company<input class="input" name="org" value="${esc(c.org || '')}"></label>
        <label>Job title<input class="input" name="title" value="${esc(c.title || '')}"></label></div>
      <div class="dv-grid"><label>Birthday<input class="input" type="date" name="bday" value="${esc(/^\d{4}-\d{2}-\d{2}$/.test(c.bday || '') ? c.bday : '')}"></label>
        <label>Website<input class="input" name="url" value="${esc(c.url || '')}"></label></div>
      <label>Address<input class="input" name="adr" value="${esc(c.adr || '')}"></label>
      <label>Notes<textarea class="input textarea" name="note" rows="3">${esc(c.note || '')}</textarea></label>
      ${c.href ? '' : `<label>Address book<select class="input" name="book">${books.map((b) => `<option value="${esc(b.account)}|${esc(b.href)}">${esc(nameOf(b))}${accounts.length > 1 ? ` · ${esc(b.accountLabel)}` : ''}</option>`).join('')}</select></label>`}
      <footer><span class="grow"></span><button type="button" class="btn btn-ghost" data-cancel>Cancel</button><button class="btn btn-primary">Save</button></footer></form>`;
    const f = box.querySelector('form');
    // A birthday without a year (--05-12) doesn't fit the date field: it stays unless one is picked.
    const oddBday = c.bday && !f.bday.value ? c.bday : '';
    f.onclick = (e) => {
      if (e.target.closest('[data-add]')) {
        const wrap = e.target.closest('[data-multi]');
        const row = wrap.querySelector('.dv-mrow').cloneNode(true);
        row.querySelector('input').value = '';
        wrap.insertBefore(row, e.target.closest('[data-add]'));
        row.querySelector('input').focus();
      }
      if (e.target.closest('[data-drop]')) {
        const wrap = e.target.closest('[data-multi]');
        if (wrap.querySelectorAll('.dv-mrow').length > 1) e.target.closest('.dv-mrow').remove();
        else wrap.querySelector('input').value = '';
      }
      if (e.target.closest('[data-cancel]')) { if (c.href) drawCard(c); else { box.closest('dialog')?.close(); done(); } }
    };
    box.onclick = null;
    f.onsubmit = async (e) => {
      e.preventDefault();
      const read = (name) => [...f.querySelectorAll(`[data-multi="${name}"] .dv-mrow`)].map((r) => ({ value: r.querySelector('input').value.trim(), type: r.querySelector('select').value })).filter((x) => x.value);
      const [account, book] = c.href ? [c.account, c.book] : f.book.value.split('|');
      const fields = { fn: f.fn.value, emails: read('emails'), phones: read('phones'), org: f.org.value, title: f.title.value, bday: f.bday.value || oddBday, url: f.url.value, adr: f.adr.value, note: f.note.value };
      try {
        const saved = await api(`${P}/contact`, { method: 'PUT', body: { account, book, fields, href: c.href, etag: c.etag } });
        toast(c.href ? 'Contact saved' : 'Contact added');
        ct.sel = saved.href;
        box.closest('dialog')?.close();
        done(saved);
      } catch (err) { toast(err.message, { error: true }); }
    };
  }

  /* ===================================================================== settings */
  async function renderSettings(el) {
    el.insertAdjacentHTML('beforeend', `<h3>Calendars &amp; contacts</h3>
      <div class="field dv-clock-set"><label>Time format ${clockSelect('data-dv-clock')}</label>
        <p class="hint">For all of FukuMail, also in Settings → Appearance. Automatic follows your browser's language.</p></div>
      <div class="dv-set"><div class="spinner"></div></div>`);
    el.querySelector('.dv-clock-set select').onchange = (e) => { setClock(e.target.value); toast('Saved'); };
    const box = el.querySelector('.dv-set');
    const draw = async (force = true) => {
      let res;
      try { res = await api(`${P}/accounts`); } catch (e) { box.innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
      accounts = res.accounts;
      box.innerHTML = `<p class="muted">Connect any CalDAV / CardDAV server. Use an app password where your provider offers one.
        FukuMail finds every calendar, task list and address book in the account; untick the ones you don't want to see.</p>
        ${accounts.map((a) => `<div class="dv-acc" data-acc="${esc(a.id)}">
          <div class="dv-acc-head"><span class="grow"><b>${esc(a.label)}</b><span class="faint">${esc(a.username)} · ${esc(a.url)}</span></span>
            <button class="icon-btn" data-dv="refresh" data-tip="Look for new calendars">${icon('refresh')}</button>
            <button class="icon-btn" data-dv="edit-acc" data-tip="Edit">${icon('pen')}</button>
            <button class="icon-btn btn-danger" data-dv="remove" data-tip="Remove">${icon('trash')}</button></div>
          ${a.error ? `<div class="banner dv-banner">${icon('alert')}<span class="text">${esc(a.error)}</span></div>` : ''}
          ${a.collections.map((c) => `<div class="dv-coll"><span class="faint">${icon(c.kind === 'calendar' ? 'calendar' : c.kind === 'tasks' ? 'checkcircle' : 'users')}</span>
            <span class="grow">${esc(nameOf(c))}${c.readonly ? ' <span class="pill">read-only</span>' : ''}</span>
            <span class="dv-swatches">${[...Array(8)].map((_, i) => `<button class="dv-sw c${i} ${c.colour === i ? 'on' : ''}" data-colour="${i}" data-href="${esc(c.href)}" aria-label="Colour ${i + 1}"></button>`).join('')}</span>
            <label class="switch" data-tip="${c.enabled ? 'Shown' : 'Hidden'}"><input type="checkbox" data-dv="enable" data-href="${esc(c.href)}" ${c.enabled ? 'checked' : ''}><span class="track"></span></label></div>`).join('') || '<p class="faint">Nothing found in this account.</p>'}
          <div class="dv-acc-actions">${a.homes?.calendar?.length ? `<button class="btn btn-sm btn-ghost" data-dv="new-cal">${icon('plus')}New calendar</button><button class="btn btn-sm btn-ghost" data-dv="new-list">${icon('plus')}New task list</button>` : ''}
            ${a.homes?.addressbook?.length ? `<button class="btn btn-sm btn-ghost" data-dv="new-book">${icon('plus')}New address book</button>` : ''}</div></div>`).join('')}
        <details class="dv-add" ${accounts.length ? '' : 'open'}><summary class="btn btn-sm">${icon('plus')}Add an account</summary>${accountForm()}</details>
        ${res.allow_private ? '' : '<p class="hint">Is your server at home or on your LAN? Ask your administrator to turn on “Allow servers on private networks” in Admin → Plugins → Calendars &amp; contacts.</p>'}`;
      void force;
    };
    const accountForm = (a = {}) => `<form class="dv-accform">
      <label>Server address<input class="input" name="url" value="${esc(a.url || '')}" placeholder="https://cloud.example.com/remote.php/dav" required></label>
      <p class="hint">Nextcloud: https://your-server/remote.php/dav · Radicale: https://your-server:5232/ · Baïkal: https://your-server/dav.php ·
        Fastmail: https://caldav.fastmail.com (and https://carddav.fastmail.com) · iCloud: https://caldav.icloud.com (and https://contacts.icloud.com)</p>
      <div class="dv-grid"><label>Username<input class="input" name="username" value="${esc(a.username || '')}" autocomplete="off"></label>
        <label>Password<input class="input" name="password" type="password" autocomplete="new-password" placeholder="${a.id ? 'Unchanged' : 'App password'}" ${a.id ? '' : 'required'}></label></div>
      <label>Name (optional)<input class="input" name="label" value="${esc(a.label || '')}" placeholder="Home, Work…"></label>
      <div class="dv-buttons">${a.id ? '<button type="button" class="btn btn-ghost" data-dv="cancel">Cancel</button>' : ''}<button class="btn btn-primary">${a.id ? 'Save' : 'Connect'}</button></div></form>`;

    box.onsubmit = async (e) => {
      e.preventDefault();
      const f = e.target;
      const id = f.closest('[data-acc]')?.dataset.acc;
      const body = { url: f.url.value, username: f.username.value, label: f.label.value, ...(f.password.value ? { password: f.password.value } : {}) };
      const btn = f.querySelector('.btn-primary');
      btn.disabled = true;
      btn.textContent = 'Connecting…';
      try {
        const acc = await api(id ? `${P}/accounts/${id}` : `${P}/accounts`, { method: id ? 'PUT' : 'POST', body });
        const cals = acc.collections.filter((c) => c.kind === 'calendar').length;
        const books = acc.collections.filter((c) => c.kind === 'addressbook').length;
        const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
        toast(id ? 'Saved' : acc.collections.length ? `Connected: ${plural(cals, 'calendar')} and ${plural(books, 'address book')}` : 'Connected. There are no calendars yet: make one below.');
        await draw();
      } catch (err) { btn.disabled = false; btn.textContent = id ? 'Save' : 'Connect'; toast(err.message, { error: true }); }
    };
    box.onchange = async (e) => {
      const t = e.target.closest('[data-dv="enable"]');
      if (!t) return;
      const id = t.closest('[data-acc]').dataset.acc;
      try { await api(`${P}/collections`, { method: 'PUT', body: { account: id, href: t.dataset.href, enabled: t.checked } }); } catch (err) { toast(err.message, { error: true }); }
      t.closest('.switch').dataset.tip = t.checked ? 'Shown' : 'Hidden';
    };
    box.onclick = async (e) => {
      const sw = e.target.closest('[data-colour]');
      const accEl = e.target.closest('[data-acc]');
      const id = accEl?.dataset.acc;
      if (sw) {
        await api(`${P}/collections`, { method: 'PUT', body: { account: id, href: sw.dataset.href, colour: Number(sw.dataset.colour) } }).catch((err) => toast(err.message, { error: true }));
        sw.parentElement.querySelectorAll('.dv-sw').forEach((x) => x.classList.toggle('on', x === sw));
        return;
      }
      const b = e.target.closest('[data-dv]');
      if (!b || !id) return;
      const act = b.dataset.dv;
      try {
        if (act === 'refresh') { b.classList.add('spin'); await api(`${P}/accounts/${id}/refresh`, { method: 'POST' }); toast('Up to date'); await draw(); }
        if (act === 'remove' && confirm('Remove this account from FukuMail? Nothing is deleted on the server.')) { await api(`${P}/accounts/${id}`, { method: 'DELETE' }); await draw(); }
        if (act === 'edit-acc') { const a = accounts.find((x) => x.id === id); accEl.querySelector('.dv-acc-head').insertAdjacentHTML('afterend', accountForm(a)); b.disabled = true; }
        if (act === 'cancel') await draw();
        if (act === 'new-cal' || act === 'new-book' || act === 'new-list') {
          const kind = { 'new-cal': 'calendar', 'new-book': 'addressbook', 'new-list': 'tasks' }[act];
          const word = { calendar: 'calendar', addressbook: 'address book', tasks: 'task list' }[kind];
          const name = prompt(`Name of the new ${word}`);
          if (!name?.trim()) return;
          await api(`${P}/collections`, { method: 'POST', body: { account: id, kind, name } });
          toast(`${word[0].toUpperCase()}${word.slice(1)} made`);
          await draw();
        }
      } catch (err) { b.classList.remove('spin'); toast(err.message, { error: true }); }
    };
    await draw();
  }

  /* ===================================================================== tasks */
  // A board over the tasks (VTODO) in the CalDAV account: the columns are the standard
  // STATUS values, so phones and other apps agree on where each card is. On hold is
  // FukuMail's own: other apps see those tasks as open (see davlib.HOLD).
  const COLUMNS = [['NEEDS-ACTION', 'To do'], ['IN-PROCESS', 'In progress'], ['ON-HOLD', 'On hold'], ['COMPLETED', 'Done'], ['CANCELLED', 'Cancelled']];
  const colName = (s) => (COLUMNS.find((c) => c[0] === s) || COLUMNS[0])[1];
  const PRIORITIES = [[0, 'None'], [1, 'High'], [5, 'Medium'], [9, 'Low']];
  const prioName = (p) => (!p ? '' : p <= 4 ? 'High' : p === 5 ? 'Medium' : 'Low');
  const tk = { el: null, tasks: [], lists: [], errors: [], list: '', showCancelled: false };
  const listId = (l) => `${l.account}|${l.href}`;
  const taskList = (t) => `${t.account}|${t.list}`;

  function dueInfo(t) {
    if (!t.due) return null;
    const d = t.due.length === 10 ? new Date(`${t.due}T12:00:00`) : new Date(t.due);
    const today = dayStart(new Date());
    const days = Math.round((dayStart(d) - today) / 864e5);
    const label = days === 0 ? 'Today' : days === 1 ? 'Tomorrow' : days === -1 ? 'Yesterday'
      : fmt(d, { day: 'numeric', month: 'short', year: d.getFullYear() === today.getFullYear() ? undefined : 'numeric' });
    const open = t.status !== 'COMPLETED' && t.status !== 'CANCELLED';
    return { label, late: open && days < 0, soon: open && days >= 0 && days <= 1 };
  }

  // Urgent and due first while open; the newest first once done.
  function sortCol(items, status) {
    if (status === 'COMPLETED' || status === 'CANCELLED') return items.sort((a, b) => String(b.changed || '').localeCompare(String(a.changed || '')));
    return items.sort((a, b) => (a.priority || 10) - (b.priority || 10) || String(a.due || '9999').localeCompare(String(b.due || '9999'))
      || a.title.localeCompare(b.title));
  }

  async function renderTasks(el) {
    tk.el = el;
    tk.list = myPrefs().task_list || '';
    tk.showCancelled = !!myPrefs().show_cancelled;
    el.innerHTML = '<div class="dv-loading"><div class="spinner"></div></div>';
    await fetchTasks(false);
  }

  async function fetchTasks(fresh) {
    try {
      const res = await api(`${P}/tasks${fresh ? '?fresh=1' : ''}`);
      Object.assign(tk, { tasks: res.tasks, lists: res.lists, errors: res.errors });
    } catch (e) {
      if (tk.el?.isConnected) tk.el.innerHTML = `<div class="dv-empty">${icon('alert')}<h2>Tasks didn't load</h2><p class="muted">${esc(e.message)}</p></div>`;
      return;
    }
    drawTasks();
  }

  const cardHtml = (t) => {
    const due = dueInfo(t);
    const i = tk.tasks.indexOf(t);
    const prio = t.priority ? (t.priority <= 4 ? 'high' : t.priority === 5 ? 'medium' : 'low') : '';
    return `<article class="tk-card c${t.colour}" data-i="${i}" tabindex="0" draggable="${t.readonly ? 'false' : 'true'}" aria-label="${esc(t.title || 'Task')}">
      <div class="tk-top"><span class="tk-title">${esc(t.title || '(no title)')}</span>
        ${t.readonly ? '' : `<button class="icon-btn tk-more" data-tk="more" aria-label="Move or delete" data-tip="Move to…">${icon('more')}</button>`}</div>
      ${t.notes && !t.message_id ? `<p class="tk-notes">${esc(t.notes.slice(0, 160))}</p>` : ''}
      <div class="tk-meta">${prio ? `<span class="tk-prio ${prio}">${prioName(t.priority)}</span>` : ''}${due ? `<span class="tk-due ${due.late ? 'late' : due.soon ? 'soon' : ''}">${icon('clock')}${esc(due.label)}</span>` : ''}${t.message_id ? `<button class="tk-mail" data-tk="mail" data-tip="Open the email">${icon('mail')}Email</button>` : ''}${t.repeats ? `<span class="tk-rep" data-tip="Repeats">${icon('refresh')}</span>` : ''}${t.labels.map((l) => `<span class="tk-label">${esc(l)}</span>`).join('')}</div></article>`;
  };

  function drawTasks() {
    const el = tk.el;
    if (!el?.isConnected) return;
    if (!tk.lists.length) {
      el.innerHTML = `<div class="dv-empty">${icon('checkcircle')}<h2>No task lists yet</h2>
        <p class="muted">Tasks are kept on your CalDAV server (Baïkal, Nextcloud, Radicale…), so your phone and other apps see the same ones. Connect an account, or make a task list in it.</p>
        <button class="btn btn-primary" data-tk="setup">${icon('settings')}Set up</button></div>`;
      el.querySelector('[data-tk="setup"]').onclick = () => app.openSettings('dav');
      return;
    }
    if (tk.list && !tk.lists.some((l) => listId(l) === tk.list)) tk.list = '';
    const shown = tk.tasks.filter((t) => !tk.list || taskList(t) === tk.list);
    const cancelled = shown.filter((t) => t.status === 'CANCELLED').length;
    const cols = COLUMNS.filter(([s]) => s !== 'CANCELLED' || tk.showCancelled);
    const scroll = el.querySelector('.tk-board')?.scrollLeft || 0;
    el.innerHTML = `<div class="tk">
      <div class="dv-bar tk-bar"><h2 class="dv-title">Tasks</h2>
        ${tk.lists.length > 1 ? `<select class="input tk-list" data-tk="list" aria-label="Task list"><option value="">All lists</option>${tk.lists.map((l) => `<option value="${esc(listId(l))}" ${tk.list === listId(l) ? 'selected' : ''}>${esc(l.name)}</option>`).join('')}</select>` : ''}
        <button class="icon-btn" data-tk="refresh" data-tip="Refresh">${icon('refresh')}</button>
        <button class="icon-btn" data-tk="cancelled" aria-pressed="${tk.showCancelled}" data-tip="${tk.showCancelled ? 'Hide cancelled' : `Show cancelled (${cancelled})`}">${icon('archive')}</button>
        <button class="btn btn-primary tk-new" data-tk="new" aria-label="New task">${icon('plus')}<span>New task</span></button></div>
      ${tk.errors.map((e) => `<div class="banner dv-banner">${icon('alert')}<span class="text">${esc(e)}</span></div>`).join('')}
      <div class="tk-board">${cols.map(([s, label]) => {
    const items = sortCol(shown.filter((t) => t.status === s), s);
    return `<section class="tk-col" data-status="${s}" aria-label="${label}"><header><span>${label}</span><span class="tk-n">${items.length}</span></header>
          <div class="tk-cards" data-status="${s}">${items.map(cardHtml).join('') || `<p class="tk-none">${s === 'NEEDS-ACTION' ? 'Nothing to do' : 'Nothing here'}</p>`}</div></section>`;
  }).join('')}</div></div>`;
    el.querySelector('.tk-board').scrollLeft = scroll;
    wireTasks(el);
  }

  function wireTasks(el) {
    const taskOf = (node) => tk.tasks[Number(node.closest('.tk-card')?.dataset.i)];
    el.onclick = (e) => {
      const b = e.target.closest('[data-tk]');
      const t = taskOf(e.target);
      if (b?.dataset.tk === 'new') return openTask(null);
      if (b?.dataset.tk === 'refresh') { b.classList.add('spin'); return fetchTasks(true); }
      if (b?.dataset.tk === 'cancelled') { tk.showCancelled = !tk.showCancelled; setMyPref('show_cancelled', tk.showCancelled); return drawTasks(); }
      if (b?.dataset.tk === 'mail' && t) return openMail(t);
      if (b?.dataset.tk === 'more' && t) return cardMenu(b, t);
      if (t) openTask(t);
    };
    el.onkeydown = (e) => {
      const t = e.target.classList?.contains('tk-card') ? taskOf(e.target) : null;
      if (t && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); openTask(t); }
    };
    el.onchange = (e) => {
      if (e.target.dataset.tk !== 'list') return;
      tk.list = e.target.value;
      setMyPref('task_list', tk.list);
      drawTasks();
    };
    // Drag a card to another column (mouse and pen; on touch screens use "Move to…").
    let dragged = null;
    el.ondragstart = (e) => {
      const card = e.target.closest?.('.tk-card');
      if (!card) return;
      dragged = taskOf(card);
      card.classList.add('dragging');
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', dragged.title);
    };
    el.ondragend = () => { dragged = null; el.querySelectorAll('.dragging, .over').forEach((x) => x.classList.remove('dragging', 'over')); };
    el.ondragover = (e) => {
      const zone = e.target.closest?.('.tk-cards');
      if (!zone || !dragged) return;
      e.preventDefault();
      el.querySelectorAll('.tk-cards.over').forEach((x) => x !== zone && x.classList.remove('over'));
      zone.classList.add('over');
    };
    el.ondrop = (e) => {
      const zone = e.target.closest?.('.tk-cards');
      if (!zone || !dragged) return;
      e.preventDefault();
      moveTask(dragged, zone.dataset.status);
    };
  }

  function cardMenu(anchor, t) {
    app.menu(anchor, [
      ...COLUMNS.filter(([s]) => s !== t.status).map(([s, l]) => ({ label: `Move to ${l}`, icon: s === 'COMPLETED' ? 'check' : s === 'CANCELLED' ? 'x' : s === 'ON-HOLD' ? 'clock' : 'list', onClick: () => moveTask(t, s) })),
      ...(t.message_id ? [{ label: 'Open the email', icon: 'mail', onClick: () => openMail(t) }] : []),
      { label: 'Delete', icon: 'trash', danger: true, onClick: () => deleteTask(t) },
    ]);
  }

  // The card moves at once; if the server says no, it goes back.
  async function moveTask(t, status, quiet) {
    if (!t || t.status === status || t.readonly) return;
    const before = t.status;
    t.status = status;
    drawTasks();
    try {
      const saved = await api(`${P}/task`, { method: 'PUT', body: { account: t.account, list: t.list, href: t.href, etag: t.etag, fields: { status } } });
      Object.assign(t, { status: saved.status, changed: saved.changed, etag: saved.etag || '' });
      if (!quiet) toast(`Moved to ${colName(status)}`, { action: 'Undo', onAction: () => moveTask(t, before, true) });
    } catch (err) {
      t.status = before;
      drawTasks();
      toast(err.message, { error: true });
      if (err.status === 409) fetchTasks(true);
    }
  }

  async function deleteTask(t, dlg) {
    if (!confirm(`Delete “${t.title || 'this task'}”? It's removed from the server for every app.`)) return;
    try {
      await api(`${P}/task/delete`, { method: 'POST', body: { account: t.account, list: t.list, href: t.href, etag: t.etag } });
      dlg?.close();
      tk.tasks = tk.tasks.filter((x) => x !== t);
      drawTasks();
      toast('Task deleted');
    } catch (err) { toast(err.message, { error: true }); if (err.status === 409) fetchTasks(true); }
  }

  async function openMail(t) {
    try { app.openMessage(await api(`${P}/task/mail?` + qs({ message_id: t.message_id }))); } catch (err) { toast(err.message, { error: true }); }
  }

  function openTask(t) {
    const writable = tk.lists.filter((l) => !l.readonly);
    if (!t && !writable.length) { toast('None of your task lists can be written to', { error: true }); return; }
    const ro = !!t?.readonly;
    const pick = [tk.list, myPrefs().last_task_list].find((id) => id && writable.some((l) => listId(l) === id));
    const current = t ? taskList(t) : pick || listId(writable[0]);
    const d = t || { title: '', notes: '', status: 'NEEDS-ACTION', priority: 0, due: '', labels: [] };
    const due0 = (d.due || '').slice(0, 10);
    const prios = PRIORITIES.some(([p]) => p === d.priority) ? PRIORITIES : [...PRIORITIES, [d.priority, prioName(d.priority)]];
    const lists = t ? tk.lists : writable;
    const colourOf = (id) => (tk.lists.find((l) => listId(l) === id) || {}).colour || 0;
    const dlg = dialog('dv-event tk-dialog', `<form method="dialog" class="dv-form">
      <header><span class="dot c${colourOf(current)}" id="tk-dot"></span><input class="input dv-title-in" name="title" placeholder="What needs doing?" value="${esc(d.title)}" ${ro ? 'readonly' : ''} required maxlength="300">
        <button type="button" class="icon-btn" data-close data-tip="Close">${icon('x')}</button></header>
      <div class="dv-grid">
        <label>Status<select class="input" name="status" ${ro ? 'disabled' : ''}>${COLUMNS.map(([s, l]) => `<option value="${s}" ${d.status === s ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
        <label>Priority<select class="input" name="priority" ${ro ? 'disabled' : ''}>${prios.map(([p, l]) => `<option value="${p}" ${d.priority === p ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
        <label>Due<input class="input" type="date" name="due" value="${esc(due0)}" ${ro ? 'readonly' : ''}></label>
        <label>List<select class="input" name="list" ${t ? 'disabled' : ''}>${lists.map((l) => `<option value="${esc(listId(l))}" ${listId(l) === current ? 'selected' : ''}>${esc(l.name)}</option>`).join('')}</select></label>
      </div>
      <label>Labels<input class="input" name="labels" value="${esc(d.labels.join(', '))}" placeholder="Separate with commas" ${ro ? 'readonly' : ''}></label>
      <label>Notes<textarea class="input textarea" name="notes" rows="4" ${ro ? 'readonly' : ''}>${esc(d.notes)}</textarea></label>
      ${d.message_id ? `<p class="hint">${icon('mail')}Made from an email. <button type="button" class="linkish" data-tk="mail">Open it</button></p>` : ''}
      ${d.repeats ? `<p class="hint">${icon('refresh')} This task repeats. Changes apply to every time it comes back.</p>` : ''}
      ${ro ? `<p class="hint">${icon('lock')} This task list is read-only.</p>` : ''}
      <footer>${t && !ro ? `<button type="button" class="btn btn-ghost btn-danger" data-tk="delete">${icon('trash')}Delete</button>` : ''}<span class="grow"></span>
        <button type="button" class="btn btn-ghost" data-close>${ro ? 'Close' : 'Cancel'}</button>
        ${ro ? '' : `<button class="btn btn-primary" value="save">${t ? 'Save' : 'Add task'}</button>`}</footer></form>`);
    const f = dlg.querySelector('form');
    dlg.querySelectorAll('[data-close]').forEach((b) => { b.onclick = () => dlg.close(); });
    f.list.onchange = () => { dlg.querySelector('#tk-dot').className = `dot c${colourOf(f.list.value)}`; };
    dlg.querySelector('[data-tk="mail"]')?.addEventListener('click', () => { dlg.close(); openMail(d); });
    dlg.querySelector('[data-tk="delete"]')?.addEventListener('click', () => deleteTask(t, dlg));
    if (!ro) f.title.focus();
    f.onsubmit = async (e) => {
      e.preventDefault();
      const labels = f.labels.value.split(',').map((x) => x.trim()).filter(Boolean);
      const now = { title: f.title.value.trim(), notes: f.notes.value, status: f.status.value, priority: Number(f.priority.value), labels };
      const fields = {};
      for (const [k, v] of Object.entries(now)) if (!t || JSON.stringify(v) !== JSON.stringify(d[k])) fields[k] = v;
      if (!t || f.due.value !== due0) fields.due = f.due.value || null;
      if (t && !Object.keys(fields).length) { dlg.close(); return; }
      const [account, list] = (t ? taskList(t) : f.list.value).split('|');
      const btn = f.querySelector('[value="save"]');
      btn.disabled = true;
      try {
        await api(`${P}/task`, { method: 'PUT', body: { account, list, fields, ...(t ? { href: t.href, etag: t.etag } : {}) } });
        if (!t) setMyPref('last_task_list', `${account}|${list}`);
        dlg.close();
        toast(t ? 'Task saved' : 'Task added');
        fetchTasks(false);
      } catch (err) {
        btn.disabled = false;
        toast(err.message, { error: true });
        if (err.status === 409) { dlg.close(); fetchTasks(true); }
      }
    };
  }

  /* ===================================================================== invitations & reader */
  app.on('message', ({ msg, banners }) => {
    const d = msg.plugins?.dav;
    if (!d?.invite) return;
    const v = d.invite;
    const s = v.all_day ? new Date(`${v.start}T12:00:00`) : new Date(v.start);
    const when = v.all_day ? fmt(s, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' })
      : `${fmt(s, { weekday: 'long', day: 'numeric', month: 'long' })}, ${timeLabel(s)}${v.end ? ' – ' + timeLabel(new Date(v.end)) : ''}`;
    const kind = v.method === 'CANCEL' ? 'Cancelled' : v.method === 'REQUEST' ? 'Invitation' : 'Event';
    banners.insertAdjacentHTML('beforeend', `<div class="banner dv-invite">${icon('calendar')}<span class="text"><b>${kind}: ${esc(v.title)}</b><br>
      <span class="muted">${esc(when)}${v.recurring ? ' · repeats' : ''}${v.location ? ' · ' + esc(v.location) : ''}</span></span>
      ${d.has_calendars && v.method !== 'CANCEL' ? `<button class="btn btn-sm" data-dv-invite>${icon('plus')}Add to calendar</button>` : ''}</div>`);
    const btn = banners.querySelector('[data-dv-invite]');
    if (!btn) return;
    btn.onclick = async () => {
      await loadAccounts();
      const cals = collections('calendar').filter((c) => !c.readonly);
      const add = async (c) => {
        try {
          const res = await api(`${P}/invitation`, { method: 'POST', body: { mail_account: msg.account, folder: msg.folder, uid: msg.uid, part: v.part, account: c.account, calendar: c.href } });
          btn.disabled = true;
          btn.innerHTML = `${icon('check')}Added`;
          toast(`Added to ${res.calendar}`, { action: 'Show', onAction: () => { cal.cursor = s; document.querySelector('[data-view="dav-calendar"]')?.click(); } });
        } catch (err) { toast(err.message, { error: true }); }
      };
      if (cals.length === 1) return add(cals[0]);
      app.menu(btn, cals.map((c) => ({ label: nameOf(c), icon: 'calendar', onClick: () => add(c) })));
    };
  });

  app.addReaderAction({
    id: 'dav-add-contact', label: 'Add sender to contacts', icon: 'user',
    onClick: async (msg) => {
      try { await loadAccounts(); } catch (e) { toast(e.message, { error: true }); return; }
      if (!collections('addressbook').some((b) => !b.readonly && b.enabled)) { app.openSettings('dav'); return; }
      const dlg = dialog('dv-contact-dlg', '<div class="dv-card"></div>');
      ct.el = null;
      contactForm(dlg.querySelector('.dv-card'), { fn: msg.from?.name || '', emails: [{ value: msg.from?.email || '', type: '' }] }, () => {});
    },
  });

  // Mail to card: the subject becomes the title, the sender and the start of the text the
  // notes, and the card keeps a link back to this email.
  app.addReaderAction({
    id: 'dav-task', label: 'Make a task', icon: 'checkcircle',
    onClick: async (msg) => {
      try {
        const t = await api(`${P}/task/from-mail`, { method: 'POST', body: { mail_account: msg.account, folder: msg.folder, uid: msg.uid } });
        let note = `Task added: ${t.title}`;
        if (t.due) note += ` · due ${t.due}`;
        if (t.priority) note += ' · high priority';
        toast(note, { action: 'Open tasks', onAction: () => app.openView('dav-tasks') });
      } catch (err) {
        toast(err.message, { error: true });
        if (/no task list/i.test(err.message)) app.openSettings('dav');
      }
    },
  });

  app.addView({ id: 'dav-calendar', label: 'Calendar', icon: 'calendar', render: renderCalendar });
  app.addView({ id: 'dav-tasks', label: 'Tasks', icon: 'checkcircle', render: renderTasks });
  app.addView({ id: 'dav-contacts', label: 'Contacts', icon: 'users', render: renderContacts });
  app.addSettingsTab({ id: 'dav', label: 'Calendars & contacts', icon: 'calendar', render: renderSettings });
});
