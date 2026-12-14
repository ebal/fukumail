// API reference for /api/docs, drawn from /api/openapi.json. Our own page instead of
// Swagger UI: no CDN and no inline script, so the Content-Security-Policy stays strict.
import { $, $$, esc, debounce } from './util.js';
import { icon, injectSprite } from './icons.js';

const root = $('#root');
let spec;

const refName = (ref) => ref.split('/').pop();
const resolve = (s) => (s && s.$ref ? spec.components?.schemas?.[refName(s.$ref)] || {} : s || {});

// A short type label: string, integer | null, MoveBody, string[], "a" | "b".
function typeOf(s) {
  if (!s) return 'any';
  if (s.$ref) return refName(s.$ref);
  if (s.enum) return s.enum.map((v) => JSON.stringify(v)).join(' | ');
  if (s.anyOf || s.oneOf) return (s.anyOf || s.oneOf).map(typeOf).join(' | ');
  if (s.type === 'array') return `${typeOf(s.items)}[]`;
  if (s.type === 'object' && s.additionalProperties) return `{key: ${typeOf(s.additionalProperties)}}`;
  return s.type || 'any';
}
const nullable = (s) => (s?.anyOf || []).some((x) => x.type === 'null');
const bare = (s) => (s?.anyOf ? { ...s, anyOf: s.anyOf.filter((x) => x.type !== 'null') } : s);

// Group by area: /api/messages/move → messages, /api/plugins/dav/event → plugins/dav.
function area(path) {
  const parts = path.replace(/^\/(api\/)?/, '').split('/');
  return parts[0] === 'plugins' ? `plugins/${parts[1]}` : parts[0] || '/';
}

function fields(schema, depth = 0) {
  const s = resolve(schema);
  const props = s.properties || {};
  const required = new Set(s.required || []);
  if (!Object.keys(props).length) return `<p class="faint">${s.type === 'object' || !schema ? 'Any JSON object.' : esc(typeOf(schema))}</p>`;
  return `<table class="ad-table"><tbody>${Object.entries(props).map(([name, p]) => {
    const inner = resolve(bare(p).$ref ? bare(p) : (bare(p).anyOf?.length === 1 ? bare(p).anyOf[0] : null));
    const nested = depth < 2 && inner?.properties ? `<div class="ad-nested">${fields(inner, depth + 1)}</div>` : '';
    return `<tr><td><code>${esc(name)}</code>${required.has(name) ? '<span class="ad-req">required</span>' : ''}</td>
      <td><span class="ad-type">${esc(typeOf(bare(p)))}</span>${nullable(p) ? ' <span class="faint">or null</span>' : ''}
      ${p.default !== undefined ? ` <span class="faint">default ${esc(JSON.stringify(p.default))}</span>` : ''}
      ${p.description ? `<div class="hint">${esc(p.description)}</div>` : ''}${nested}</td></tr>`;
  }).join('')}</tbody></table>`;
}

function example(schema, depth = 0) {
  const s = resolve(schema);
  if (depth > 3) return null;
  if (s.default !== undefined) return s.default;
  if (s.anyOf) return example(s.anyOf.find((x) => x.type !== 'null'), depth + 1);
  if (s.enum) return s.enum[0];
  if (s.type === 'array') return [];
  if (s.properties) return Object.fromEntries(Object.entries(s.properties).map(([k, v]) => [k, example(v, depth + 1)]));
  return { string: '', integer: 0, number: 0, boolean: false }[s.type] ?? {};
}

function opHtml(path, method, op, id) {
  const params = op.parameters || [];
  const body = op.requestBody?.content?.['application/json']?.schema;
  const form = op.requestBody?.content?.['multipart/form-data']?.schema;
  return `<details class="ad-op m-${method}" id="${esc(id)}" data-search="${esc(`${method} ${path} ${op.summary || ''} ${op.description || ''}`.toLowerCase())}">
    <summary><span class="ad-method">${method.toUpperCase()}</span><code class="ad-path">${esc(path)}</code><span class="ad-sum">${esc(op.summary || '')}</span></summary>
    <div class="ad-body">
      ${op.description ? `<p class="ad-desc">${esc(op.description)}</p>` : ''}
      ${params.length ? `<h4>Parameters</h4><table class="ad-table"><tbody>${params.map((p) => `<tr><td><code>${esc(p.name)}</code>${p.required ? '<span class="ad-req">required</span>' : ''}<div class="faint">${esc(p.in)}</div></td>
        <td><span class="ad-type">${esc(typeOf(bare(p.schema)))}</span>${p.schema?.default !== undefined ? ` <span class="faint">default ${esc(JSON.stringify(p.schema.default))}</span>` : ''}
        ${p.description ? `<div class="hint">${esc(p.description)}</div>` : ''}</td></tr>`).join('')}</tbody></table>` : ''}
      ${body ? `<h4>JSON body${body.$ref ? ` <span class="faint">${esc(refName(body.$ref))}</span>` : ''}</h4>${fields(body)}` : ''}
      ${form ? `<h4>Form body <span class="faint">multipart/form-data</span></h4>${fields(form)}` : ''}
      <h4>Responses</h4><ul class="ad-resp">${Object.entries(op.responses || {}).map(([code, r]) => `<li><b>${esc(code)}</b> ${esc(r.description || '')}</li>`).join('')}</ul>
      ${form ? '' : `<h4>Try it</h4><form class="ad-try" data-method="${method}" data-path="${esc(path)}">
        ${params.map((p) => `<label><span>${esc(p.name)} <span class="faint">${esc(p.in)}</span></span><input class="input" name="${esc(p.in)}:${esc(p.name)}" value="${esc(p.schema?.default ?? '')}" ${p.required ? 'required' : ''}></label>`).join('')}
        ${body ? `<label><span>Body</span><textarea class="input textarea ad-json" name="body" spellcheck="false">${esc(JSON.stringify(example(body), null, 2))}</textarea></label>` : ''}
        <div class="ad-try-row"><button class="btn btn-sm ${method === 'get' ? 'btn-primary' : ''}">${icon('send')}Send</button>
          ${method === 'get' ? '' : '<span class="hint">Changes your real mail or settings.</span>'}</div>
        <pre class="ad-out" hidden></pre></form>`}
    </div></details>`;
}

function render() {
  const groups = new Map();
  for (const [path, ops] of Object.entries(spec.paths || {})) {
    for (const [method, op] of Object.entries(ops)) {
      if (!['get', 'post', 'put', 'patch', 'delete'].includes(method)) continue;
      const g = area(path);
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push({ path, method, op });
    }
  }
  const names = [...groups.keys()].sort((a, b) => (a.startsWith('plugins/') - b.startsWith('plugins/')) || a.localeCompare(b));
  const slug = (s) => s.replace(/[^a-z0-9]+/gi, '-');
  root.innerHTML = `<aside class="ad-side">
      <div class="ad-brand">${icon('code')}<div><b>${esc(spec.info?.title || 'API')}</b><span class="faint">version ${esc(spec.info?.version || '')}</span></div></div>
      <input class="input ad-search" type="search" placeholder="Filter endpoints" aria-label="Filter endpoints">
      <nav>${names.map((n) => `<a href="#g-${slug(n)}" data-group="${esc(n)}">${esc(n)}<span class="faint">${groups.get(n).length}</span></a>`).join('')}</nav>
      <a class="ad-raw" href="/api/openapi.json" target="_blank" rel="noopener">${icon('download')}openapi.json</a>
    </aside>
    <main class="ad-main">
      <header class="ad-intro"><h1>API reference</h1>
        <p>Every request needs you signed in. From a script, send a personal token (make one in Settings → API &amp; agents):</p>
        <pre class="ad-code">curl -H "Authorization: Bearer fukumail_…" ${esc(location.origin)}/api/folders</pre>
        <p class="hint">Requests from a browser that change something also need the header <code>X-FukuMail: 1</code>; “Try it” below sends it. AI agents can use the MCP endpoint <code>${esc(location.origin)}/mcp</code> instead.</p></header>
      ${names.map((n) => `<section class="ad-group" id="g-${slug(n)}" data-group="${esc(n)}"><h2>${esc(n)}</h2>
        ${groups.get(n).map(({ path, method, op }) => opHtml(path, method, op, `${method}-${slug(path)}`)).join('')}</section>`).join('')}
    </main>`;

  const search = $('.ad-search');
  search.oninput = debounce(() => {
    const words = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    for (const sec of $$('.ad-group')) {
      let any = false;
      for (const op of $$('.ad-op', sec)) {
        const text = `${sec.dataset.group} ${op.dataset.search}`;
        const hit = words.every((w) => text.includes(w));
        op.hidden = !hit;
        any ||= hit;
      }
      sec.hidden = !any;
      $(`.ad-side a[data-group="${CSS.escape(sec.dataset.group)}"]`).hidden = !any;
    }
  }, 120);

  root.addEventListener('submit', async (e) => {
    const f = e.target.closest('.ad-try');
    if (!f) return;
    e.preventDefault();
    const out = $('.ad-out', f);
    let path = f.dataset.path;
    const query = new URLSearchParams();
    for (const input of $$('input[name]', f)) {
      const [where, name] = input.name.split(/:(.*)/s);
      if (where === 'path') path = path.replace(`{${name}}`, encodeURIComponent(input.value));
      else if (where === 'query' && input.value !== '') query.append(name, input.value);
    }
    const opts = { method: f.dataset.method.toUpperCase(), credentials: 'same-origin', headers: { 'X-FukuMail': '1' } };
    const bodyField = $('textarea[name="body"]', f);
    if (bodyField) {
      try { JSON.parse(bodyField.value || 'null'); } catch { out.hidden = false; out.textContent = 'The body isn’t valid JSON.'; return; }
      opts.body = bodyField.value;
      opts.headers['Content-Type'] = 'application/json';
    }
    out.hidden = false;
    out.textContent = 'Sending…';
    const url = path + (query.toString() ? `?${query}` : '');
    try {
      const res = await fetch(url, opts);
      const text = await res.text();
      let shown = text;
      try { shown = JSON.stringify(JSON.parse(text), null, 2); } catch { /* not JSON */ }
      if (shown.length > 20000) shown = shown.slice(0, 20000) + '\n… (cut)';
      out.dataset.ok = res.ok;
      out.textContent = `${res.status} ${res.statusText}  ${opts.method} ${url}\n\n${shown}`;
    } catch (err) {
      out.textContent = `Couldn't send: ${err.message}`;
    }
  });

  if (location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView();
}

injectSprite();
fetch('/api/openapi.json', { credentials: 'same-origin' })
  .then((r) => { if (!r.ok) throw new Error(`${r.status} ${r.statusText}`); return r.json(); })
  .then((j) => { spec = j; render(); })
  .catch((e) => { root.innerHTML = `<div class="ad-loading"><p class="muted">Couldn't load the API description: ${esc(e.message)}</p></div>`; });
