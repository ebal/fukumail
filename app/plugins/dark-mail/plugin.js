// Dark mail: in a dark theme, HTML mail takes the theme's colours. Each element of the
// message (in the sandboxed frame, same origin) is looked at once: a light background
// becomes a dark one of the same hue (white becomes the theme's surface), dark text becomes
// light. Parts that already have a dark background, or a background picture, keep their
// colours, and so does everything inside them. Pictures are never touched.
FukuMail.plugin('dark-mail', (app, settings) => {
  const ID = 'dark-mail';
  const LIMIT = Number(settings.max_elements) || 6000;
  let reload = null;          // the open message's renderBody, from the 'message' event
  let current = null;         // the open message
  let wasDark = null;
  const SKIP = new Set(['img', 'svg', 'video', 'picture', 'canvas', 'style', 'script']);

  // --- colours ------------------------------------------------------------------------
  function parse(c) {
    const m = String(c || '').match(/rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:\s*[,/]\s*([\d.]+%?))?/);
    if (!m) return null;
    let a = m[4] === undefined ? 1 : parseFloat(m[4]);
    if (String(m[4]).endsWith('%')) a /= 100;
    return { r: +m[1] / 255, g: +m[2] / 255, b: +m[3] / 255, a };
  }
  function hsl({ r, g, b }) {
    const max = Math.max(r, g, b); const min = Math.min(r, g, b); const l = (max + min) / 2;
    if (max === min) return { h: 0, s: 0, l };
    const d = max - min;
    const s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
    const h = max === r ? (g - b) / d + (g < b ? 6 : 0) : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
    return { h: h / 6, s, l };
  }
  function css({ h, s, l }, a = 1) {
    const k = (n) => (n + h * 12) % 12;
    const f = (n) => l - s * Math.min(l, 1 - l) * Math.max(-1, Math.min(k(n) - 3, 9 - k(n), 1));
    const v = (x) => Math.round(Math.max(0, Math.min(1, x)) * 255);
    return `rgba(${v(f(0))}, ${v(f(8))}, ${v(f(4))}, ${a})`;
  }
  const isDark = () => app.themeMode() === 'dark';

  function palette() {
    const st = getComputedStyle(document.documentElement);
    const probe = (v) => {
      const d = document.createElement('span');
      d.style.color = `var(${v})`;
      document.body.append(d);
      const c = getComputedStyle(d).color;
      d.remove();
      return c;
    };
    const surface = probe('--surface'); const text = probe('--text');
    const surfaceHsl = hsl(parse(surface) || { r: 0.12, g: 0.12, b: 0.15 });
    return { surface, text, accent: probe('--accent'), border: probe('--border'), surfaceHsl, surfaceL: surfaceHsl.l, font: st.fontFamily };
  }

  // A light background → dark, same hue; white → the theme's surface. null: leave it.
  function darkBg(c, p) {
    if (!c || c.a < 0.05) return null;
    const x = hsl(c);
    if (x.l <= 0.45) return null;
    if (x.l > 0.96 && x.s < 0.2) return p.surface;
    // Near white or grey (page backgrounds, cards): the theme's own surface, a touch lighter.
    if ((x.l > 0.88 && x.s < 0.45) || x.s < 0.12) return css({ ...p.surfaceHsl, l: p.surfaceL + (1 - x.l) * 0.5 }, c.a);
    return css({ h: x.h, s: x.s * 0.7, l: p.surfaceL + (1 - x.l) * 0.6 }, c.a);
  }
  // Dark text → light, same hue; black → the theme's text colour. null: leave it.
  function lightText(c, p) {
    if (!c) return null;
    const x = hsl(c);
    if (x.l >= 0.55) return null;
    if (x.l < 0.2 && x.s < 0.25) return p.text;
    return css({ h: x.h, s: x.s, l: Math.max(1 - x.l, x.s < 0.15 ? 0.72 : 0.64) }, c.a);
  }

  // --- the message ----------------------------------------------------------------------
  function darken(doc, frame) {
    const all = doc.body ? doc.body.getElementsByTagName('*') : [];
    if (all.length > LIMIT) return false;
    const p = palette();
    const win = doc.defaultView;
    const changes = [];
    // Read everything first, then write, so the browser lays the page out once.
    const walk = (el, keep) => {
      const cs = win.getComputedStyle(el);
      let own = keep;
      if (!keep) {
        const image = cs.backgroundImage && cs.backgroundImage !== 'none';
        const bg = parse(cs.backgroundColor);
        if (image) own = true;
        else if (bg && bg.a >= 0.05 && hsl(bg).l <= 0.45) own = true;        // designed dark: keep it and what's inside
        else {
          const nb = darkBg(bg, p);
          if (nb) changes.push([el, 'background-color', nb]);
          const nt = lightText(parse(cs.color), p);
          if (nt) changes.push([el, 'color', nt]);
          if (parseFloat(cs.borderTopWidth) || parseFloat(cs.borderBottomWidth) || parseFloat(cs.borderLeftWidth)) {
            const b = parse(cs.borderTopColor) || parse(cs.borderBottomColor);
            if (b && hsl(b).l > 0.6) changes.push([el, 'border-color', p.border]);
          }
        }
      }
      for (const child of el.children) if (!SKIP.has(child.localName)) walk(child, own);
    };
    for (const child of doc.body.children) walk(child, false);
    for (const [el, prop, value] of changes) el.style.setProperty(prop, value, 'important');
    const s = doc.createElement('style');
    s.id = 'dark-mail';
    s.textContent = `:root{color-scheme:dark}html,body{background:${p.surface} !important;color:${p.text} !important}
      a:not([style*="color"]){color:${p.accent}}blockquote{border-left-color:${p.border} !important}`;
    doc.head.append(s);
    frame.classList.add('dark-mail-frame');
    return true;
  }

  // --- original colours, remembered per sender -------------------------------------------
  const mine = () => app.prefs?.plugin_prefs?.[ID] || {};
  const off = () => !!mine().off;
  const sender = (msg) => (msg?.from?.email || '').toLowerCase();
  const original = (msg) => (mine().original || []).includes(sender(msg));
  function setOriginal(msg, on) {
    const list = (mine().original || []).filter((e) => e !== sender(msg));
    if (on && sender(msg)) list.unshift(sender(msg));
    app.setPref('plugin_prefs', { ...(app.prefs.plugin_prefs || {}), [ID]: { ...mine(), original: list.slice(0, 500) } });
  }

  app.on('message', ({ msg, reload: r }) => { current = msg; reload = r; });

  app.on('body', ({ msg, mode, doc, frame }) => {
    wasDark = isDark();
    if (off() || mode !== 'html' || !frame || !doc?.body || !wasDark || original(msg)) return;
    try {
      darken(doc, frame);
    } catch (err) { console.warn('Dark mail:', err); }
  });

  app.addReaderAction({
    id: ID,
    get label() { return current && original(current) ? 'Dark colours (for this sender)' : 'Original colours (for this sender)'; },
    get icon() { return current && original(current) ? 'moon' : 'sun'; },
    when: (msg) => msg.has_html && isDark() && !off(),
    onClick: (msg) => {
      const on = !original(msg);
      setOriginal(msg, on);
      app.toast(on ? `Mail from ${sender(msg) || 'this sender'} shows its original colours` : 'Back to dark colours');
      if (reload) reload();
      app.renderReaderBar();
    },
  });

  // A per-person switch: keep every message as it was sent, in every theme.
  app.addSettingsTab({
    id: ID, label: 'Dark mail', icon: 'moon',
    render(el) {
      el.insertAdjacentHTML('beforeend', `<h3>Dark mail</h3>
        <p class="muted">In a dark theme, HTML mail takes the theme's colours instead of glaring white paper.</p>
        <div class="setting"><div class="text"><div>Darken HTML mail</div><div class="hint">Off: mail keeps its own colours in every theme, and the reader's button goes away</div></div>
        <label class="switch"><input type="checkbox" id="dm-on" ${off() ? '' : 'checked'}><span class="track"></span></label></div>`);
      el.querySelector('#dm-on').onchange = (e) => {
        app.setPref('plugin_prefs', { ...(app.prefs.plugin_prefs || {}), [ID]: { ...mine(), off: !e.target.checked } });
        app.toast(e.target.checked ? 'HTML mail will follow the theme again' : 'HTML mail keeps its own colours');
      };
    },
  });

  // The theme switched between light and dark: once the new theme's colours apply (the
  // stylesheet link changes; browsers don't always fire its load event), redraw the message.
  const link = document.getElementById('theme');
  if (link) {
    new MutationObserver(() => {
      if (wasDark === null || isDark() === wasDark) return;
      const want = isDark();
      const started = Date.now();
      const wait = () => {
        const applied = getComputedStyle(document.documentElement).colorScheme.includes('dark') === want;
        if (!applied && Date.now() - started < 3000) { setTimeout(wait, 100); return; }
        app.renderReaderBar();
        if (reload && current?.has_html) reload();
      };
      wait();
    }).observe(link, { attributes: true, attributeFilter: ['href'] });
  }
});
