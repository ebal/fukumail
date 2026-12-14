// IndexedDB: local drafts (survive reloads and flights) and the offline outbox.
import { moveStore } from './legacy.js';

const DB_NAME = 'fukumail';
let dbp = null;

function open() {
  if (dbp) return dbp;
  dbp = new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains('drafts')) db.createObjectStore('drafts', { keyPath: 'id' });
      if (!db.objectStoreNames.contains('outbox')) db.createObjectStore('outbox', { keyPath: 'id', autoIncrement: true });
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  }).then(async (db) => {
    try { await moveStore(db); } catch { /* the old store can't be read: nothing to move */ }
    return db;
  });
  return dbp;
}

async function tx(store, mode, fn) {
  const db = await open();
  return new Promise((resolve, reject) => {
    const t = db.transaction(store, mode);
    const s = t.objectStore(store);
    const req = fn(s);
    t.oncomplete = () => resolve(req?.result);
    t.onerror = () => reject(t.error);
  });
}

export const store = {
  put: (name, value) => tx(name, 'readwrite', (s) => s.put(value)),
  get: (name, key) => tx(name, 'readonly', (s) => s.get(key)),
  all: (name) => tx(name, 'readonly', (s) => s.getAll()),
  del: (name, key) => tx(name, 'readwrite', (s) => s.delete(key)),
  clear: (name) => tx(name, 'readwrite', (s) => s.clear()),
};
