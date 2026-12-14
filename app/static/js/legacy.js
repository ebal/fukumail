// Upgrades from FukuMail's old name, Halcyon: the browser's half of app/fukumail/legacy.py.
// theme-boot.js moves the saved settings (it runs first) and sw.js drops the old caches.

const OLD = 'halcyon';

// Local drafts and the offline outbox lived in an IndexedDB database called "halcyon".
// Copy them into the new one and delete the old, so nothing unsent is lost.
export async function moveStore(db) {
  if (!indexedDB.databases || !(await indexedDB.databases()).some((d) => d.name === OLD)) return;
  const old = await new Promise((resolve, reject) => {
    const req = indexedDB.open(OLD);
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
  const stores = ['drafts', 'outbox'].filter((s) => old.objectStoreNames.contains(s));
  for (const name of stores) {
    const rows = await new Promise((resolve, reject) => {
      const req = old.transaction(name, 'readonly').objectStore(name).getAll();
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
    await new Promise((resolve, reject) => {
      const t = db.transaction(name, 'readwrite');
      for (const row of rows) t.objectStore(name).put(row);
      t.oncomplete = resolve;
      t.onerror = () => reject(t.error);
    });
  }
  old.close();
  indexedDB.deleteDatabase(OLD);
}
