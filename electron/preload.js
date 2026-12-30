const { contextBridge, ipcRenderer } = require('electron');

// Because Next.js runs on a random ephemeral port for security, the browser's
// Origin changes every launch, meaning localStorage is totally empty on boot.
// We synchronously restore the saved state from Electron's disk before the
// React app renders so that user settings, layout, and onboarding state survive.
try {
  const initialData = ipcRenderer.sendSync('storage-get-all-sync');
  if (initialData && typeof initialData === 'object') {
    for (const [key, val] of Object.entries(initialData)) {
      if (localStorage.getItem(key) === null) {
        localStorage.setItem(key, typeof val === 'string' ? val : JSON.stringify(val));
      }
    }
  }
} catch (e) {
  console.error('Failed to sync initial local storage:', e);
}

// Mirror every localStorage change (including direct setItem calls and keys
// written before a reload) back to Electron's disk store. The next launch uses
// a new random port, so without this mirror the origin-scoped state is lost.
const storageSnapshot = new Map();
try {
  for (let i = 0; i < localStorage.length; i += 1) {
    const key = localStorage.key(i);
    if (key !== null) storageSnapshot.set(key, localStorage.getItem(key));
  }
} catch (e) {
  console.error('Failed to snapshot initial local storage:', e);
}

function syncLocalStorageToDisk() {
  try {
    const changed = {};
    const seen = new Set();
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i);
      if (key === null) continue;
      seen.add(key);
      const value = localStorage.getItem(key);
      if (value !== null && storageSnapshot.get(key) !== value) {
        changed[key] = value;
        storageSnapshot.set(key, value);
      }
    }
    const removed = [];
    for (const key of storageSnapshot.keys()) {
      if (!seen.has(key)) {
        removed.push(key);
        storageSnapshot.delete(key);
      }
    }
    if (Object.keys(changed).length > 0) ipcRenderer.send('storage-sync-many', changed);
    if (removed.length > 0) ipcRenderer.send('storage-remove-many', removed);
  } catch (e) {
    console.error('Failed to mirror local storage:', e);
  }
}

setInterval(syncLocalStorageToDisk, 1000);
window.addEventListener('pagehide', syncLocalStorageToDisk);

contextBridge.exposeInMainWorld('electronAPI', {
  getAppVersion: () => ipcRenderer.invoke('get-app-version'),
  detectAiClients: () => ipcRenderer.invoke('detect-ai-clients'),
  checkForUpdates: () => ipcRenderer.invoke('check-for-updates'),
  downloadUpdate: () => ipcRenderer.invoke('download-update'),
  installUpdate: () => ipcRenderer.invoke('install-update'),
  onUpdaterMessage: (callback) => {
    const listener = (_event, message) => callback(message);
    ipcRenderer.on('updater-message', listener);
    // Return an unsubscribe so React effects can clean up; without it every
    // remount stacked another listener on the same channel.
    return () => ipcRenderer.removeListener('updater-message', listener);
  },
  getUpdaterState: () => ipcRenderer.invoke('get-updater-state'),
  dismissPendingInstall: () => ipcRenderer.invoke('dismiss-pending-install'),
  getStoredItem: (key) => ipcRenderer.invoke('storage-get', key),
  setStoredItem: (key, value) => ipcRenderer.invoke('storage-set', key, value),
  removeStoredItem: (key) => ipcRenderer.invoke('storage-remove', key),
  getAllStoredItems: () => ipcRenderer.invoke('storage-get-all'),
  // Close the whole app (EULA declined). fire-and-forget.
  quitApp: () => ipcRenderer.send('eula-decline'),
  // Links: system browser vs in-app reader window.
  openExternal: (url) => ipcRenderer.invoke('open-external', url),
  openInApp: (url) => ipcRenderer.invoke('open-in-app', url),
});
