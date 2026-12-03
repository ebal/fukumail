// Fetch wrapper: JSON in/out, the CSRF header, readable errors and an offline flag.
export class ApiError extends Error {
  constructor(message, { status = 0, offline = false } = {}) {
    super(message);
    this.status = status;
    this.offline = offline;
  }
}

export async function api(path, { method = 'GET', body, form, raw = false, keepalive = false } = {}) {
  const opts = { method, headers: { 'X-Halcyon': '1' }, credentials: 'same-origin', keepalive };
  if (form) opts.body = form;
  else if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch {
    throw new ApiError('You are offline', { offline: true });
  }
  if (res.status === 401 && !path.startsWith('/api/login') && !path.startsWith('/api/admin')) {
    location.href = '/login';
    throw new ApiError('Signed out', { status: 401 });
  }
  if (!res.ok) {
    let msg = res.statusText || `Error ${res.status}`;
    try {
      const j = await res.json();
      if (typeof j.detail === 'string') msg = j.detail;
      else if (Array.isArray(j.detail)) msg = j.detail.map((d) => d.msg).join('; ');
    } catch { /* not JSON */ }
    throw new ApiError(msg, { status: res.status, offline: res.headers.get('X-Halcyon-Offline') === '1' });
  }
  if (raw) return res;
  const ct = res.headers.get('content-type') || '';
  return ct.includes('json') ? res.json() : res.text();
}

export const qs = (o) => new URLSearchParams(Object.entries(o).filter(([, v]) => v !== undefined && v !== null && v !== '')).toString();
