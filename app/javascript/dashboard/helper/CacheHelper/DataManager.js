import { openDB } from 'idb';
import { DATA_VERSION, INBOX_CACHE_INVALIDATION_VERSION } from './version';

// A tab that is still open from before a schema bump holds this database at an older version.
// An open that has to upgrade past such a connection is blocked: it neither resolves nor rejects,
// so awaiting it stalls the caller forever - the inboxes, labels and teams stores never load and
// nothing ever reaches the network.
//
// Chrome also fires `blocked` only for the first open that queues the upgrade; a second open for
// the same database waits behind that request and never hears anything. So the open is bounded by
// a timeout as well, and the database is remembered as blocked for the life of the page: every
// caller after that stays on the network fallback instead of queueing another doomed open.
const OPEN_TIMEOUT_MS = 3000;
const blockedDatabases = new Set();

export class DataManager {
  constructor(accountId) {
    this.modelsToSync = ['inbox', 'label', 'team', 'canned_response'];
    this.accountId = accountId;
    this.db = null;
  }

  async initDb() {
    if (this.db) return this.db;
    const dbName = `cw-store-${this.accountId}`;

    if (blockedDatabases.has(dbName)) {
      throw new Error(
        `Opening ${dbName} is blocked by another tab holding an older version`
      );
    }

    let rejectBlocked;
    const blockedByAnotherTab = new Promise((_, reject) => {
      rejectBlocked = reject;
    });

    const opening = openDB(dbName, DATA_VERSION, {
      upgrade(db, oldVersion, _newVersion, transaction) {
        const shouldInvalidateInboxCache =
          oldVersion > 0 && oldVersion < INBOX_CACHE_INVALIDATION_VERSION;

        if (shouldInvalidateInboxCache) {
          transaction.objectStore('inbox').clear();
          transaction.objectStore('cache-keys').delete('inbox');
        }

        // Existing databases already carry the stores added in earlier versions,
        // and createObjectStore throws on a name that is already taken.
        const createStore = (name, options) => {
          if (db.objectStoreNames.contains(name)) return;
          db.createObjectStore(name, options);
        };

        createStore('cache-keys');
        createStore('inbox', { keyPath: 'id' });
        createStore('label', { keyPath: 'id' });
        createStore('team', { keyPath: 'id' });
        createStore('canned_response', { keyPath: 'id' });
      },
      blocked() {
        rejectBlocked(
          new Error(
            `Opening ${dbName} is blocked by another tab holding an older version`
          )
        );
      },
      // A newer tab is waiting to upgrade and this connection is in its way: step aside so
      // that upgrade can proceed instead of stalling that tab the same way.
      blocking() {
        opening.then(db => db.close());
      },
    });

    let timeout;
    const neverOpened = new Promise((_, reject) => {
      timeout = setTimeout(
        () =>
          reject(
            new Error(
              `Opening ${dbName} did not complete within ${OPEN_TIMEOUT_MS}ms, another tab is holding an older version`
            )
          ),
        OPEN_TIMEOUT_MS
      );
    });

    try {
      this.db = await Promise.race([opening, blockedByAnotherTab, neverOpened]);
    } catch (error) {
      blockedDatabases.add(dbName);

      // A blocked open stays pending in the background; if the other tab eventually closes
      // and it goes through, close that connection too - nothing adopted it, and leaving it
      // open would block the next upgrade.
      opening.then(
        db => {
          if (this.db !== db) db.close();
        },
        () => {}
      );
      throw error;
    } finally {
      clearTimeout(timeout);
    }

    // Store the database name in LocalStorage
    const dbNames = JSON.parse(localStorage.getItem('cw-idb-names') || '[]');
    if (!dbNames.includes(dbName)) {
      dbNames.push(dbName);
      localStorage.setItem('cw-idb-names', JSON.stringify(dbNames));
    }

    return this.db;
  }

  validateModel(name) {
    if (!name) throw new Error('Model name is not defined');
    if (!this.modelsToSync.includes(name)) {
      throw new Error(`Model ${name} is not defined`);
    }
    return true;
  }

  async replace({ modelName, data }) {
    this.validateModel(modelName);

    await this.db.clear(modelName);
    return this.push({ modelName, data });
  }

  async push({ modelName, data }) {
    this.validateModel(modelName);

    if (Array.isArray(data)) {
      const tx = this.db.transaction(modelName, 'readwrite');
      data.forEach(item => {
        tx.store.add(item);
      });
      await tx.done;
    } else {
      await this.db.add(modelName, data);
    }
  }

  async get({ modelName }) {
    this.validateModel(modelName);
    return this.db.getAll(modelName);
  }

  async setCacheKeys(cacheKeys) {
    Object.keys(cacheKeys).forEach(async modelName => {
      this.db.put('cache-keys', cacheKeys[modelName], modelName);
    });
  }

  async getCacheKey(modelName) {
    this.validateModel(modelName);

    return this.db.get('cache-keys', modelName);
  }
}
