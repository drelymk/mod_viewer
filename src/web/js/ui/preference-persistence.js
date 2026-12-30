// Shared bridge lifecycle and ordered writes for global app preferences.

import { bridgeReady, reportPersistenceFailure } from '../app/bridge.js';

let saveQueue = Promise.resolve();

export function createPreferencePersistence({ getMethod, setMethod, apply }) {
  const touched = new Set();
  const pending = new Map();
  let loaded = false;
  let loading = null;
  let saving = false;

  async function flush() {
    if (!loaded || saving || !pending.size) return;
    saving = true;
    try {
      const api = await bridgeReady();
      while (pending.size) {
        const changes = Object.fromEntries(pending);
        pending.clear();
        const write = saveQueue.then(() => api[setMethod](changes));
        saveQueue = write.catch(() => {});
        try {
          const result = await write;
          if (result?.error) throw new Error(result.error);
        } catch (error) {
          const changedDuringWrite = pending.size > 0;
          for (const [name, value] of Object.entries(changes)) {
            if (!pending.has(name)) pending.set(name, value);
          }
          reportPersistenceFailure(error);
          if (!changedDuringWrite) break;
        }
      }
    } finally {
      saving = false;
    }
  }

  async function load() {
    if (loaded || loading) return loading;
    loading = (async () => {
      try {
        const api = await bridgeReady();
        const result = await api[getMethod]();
        if (result?.error) throw new Error(result.error);
        const values = result?.value || {};
        for (const [name, value] of Object.entries(values)) {
          if (!touched.has(name)) apply(name, value);
        }
        loaded = true;
        await flush();
      } catch (error) {
        reportPersistenceFailure(error);
      } finally {
        loading = null;
      }
    })();
    return loading;
  }

  const ready = load();
  return {
    ready,
    retry: () => (loaded ? flush() : load()),
    change(name, value, { persist = true } = {}) {
      touched.add(name);
      if (persist) {
        pending.set(name, value);
        if (loaded) void flush();
        else void load();
      }
    },
  };
}
