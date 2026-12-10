// The /step page: a plugin's step to finish before FukuMail opens (see plugins.access_gate).
// The plugin's own gate script draws into #step; this adds the icons it can use and wires
// "Sign out".
import { api } from './api.js';
import { injectSprite } from './icons.js';

injectSprite();
document.getElementById('sign-out').onclick = async () => {
  try { await api('/api/logout', { method: 'POST' }); } catch { /* signed out anyway */ }
  location.href = '/login';
};
