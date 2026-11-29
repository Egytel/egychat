import { openDB, deleteDB } from 'idb';
import { DataManager } from '../../CacheHelper/DataManager';
import { DATA_VERSION } from '../../CacheHelper/version';

describe('DataManager', () => {
  const accountId = 'test-account';
  let dataManager;

  beforeEach(async () => {
    dataManager = new DataManager(accountId);
    await dataManager.initDb();
  });

  afterEach(async () => {
    const tx = dataManager.db.transaction(
      dataManager.modelsToSync,
      'readwrite'
    );
    dataManager.modelsToSync.forEach(modelName => {
      tx.objectStore(modelName).clear();
    });
    await tx.done;
  });

  describe('initDb', () => {
    it('should initialize the database', async () => {
      expect(dataManager.db).not.toBeNull();
    });

    it('should return the same instance of the database', async () => {
      const db1 = await dataManager.initDb();
      const db2 = await dataManager.initDb();
      expect(db1).toBe(db2);
    });

    it('should add new stores and invalidate stale inbox data from an earlier version', async () => {
      const legacyAccountId = 'legacy-account';
      const dbName = `cw-store-${legacyAccountId}`;
      await deleteDB(dbName);

      // The schema as it shipped before canned responses joined the cached models
      const legacyDb = await openDB(dbName, 1, {
        upgrade(db) {
          db.createObjectStore('cache-keys');
          db.createObjectStore('inbox', { keyPath: 'id' });
          db.createObjectStore('label', { keyPath: 'id' });
          db.createObjectStore('team', { keyPath: 'id' });
        },
      });
      await legacyDb.put('cache-keys', 'existing-key', 'inbox');
      await legacyDb.put('cache-keys', 'label-key', 'label');
      await legacyDb.put('inbox', { id: 1, name: 'Legacy inbox' });
      await legacyDb.put('label', { id: 1, title: 'Existing label' });
      legacyDb.close();

      const legacyManager = new DataManager(legacyAccountId);
      await legacyManager.initDb();

      expect([...legacyManager.db.objectStoreNames]).toContain(
        'canned_response'
      );
      expect(await legacyManager.get({ modelName: 'inbox' })).toEqual([]);
      expect(await legacyManager.getCacheKey('inbox')).toBeUndefined();
      expect(await legacyManager.get({ modelName: 'label' })).toEqual([
        { id: 1, title: 'Existing label' },
      ]);
      expect(await legacyManager.getCacheKey('label')).toBe('label-key');
      legacyManager.db.close();
    });
  });

  describe('initDb when another tab holds an older schema', () => {
    const blockedAccountId = 'blocked-account';
    const dbName = `cw-store-${blockedAccountId}`;
    let staleTab;

    beforeAll(async () => {
      await deleteDB(dbName);

      // A tab left open across a deploy: the same database as it shipped the day before,
      // a lower version, and a connection nobody closes
      staleTab = await openDB(dbName, 1, {
        upgrade(db) {
          db.createObjectStore('cache-keys');
          db.createObjectStore('inbox', { keyPath: 'id' });
          db.createObjectStore('label', { keyPath: 'id' });
          db.createObjectStore('team', { keyPath: 'id' });
          db.createObjectStore('canned_response', { keyPath: 'id' });
        },
      });
    });

    afterAll(() => {
      staleTab.close();
    });

    it('rejects instead of hanging, so the caller can fall back to the network', async () => {
      const manager = new DataManager(blockedAccountId);

      await expect(
        Promise.race([
          manager.initDb(),
          new Promise((_, reject) => {
            setTimeout(() => reject(new Error('initDb() never settled')), 4500);
          }),
        ])
      ).rejects.toThrow(/blocked by another tab|did not complete/i);

      // Nothing adopted the blocked open, so the caller stays on the network fallback
      expect(manager.db).toBeNull();
    });

    it('answers later callers immediately instead of queueing another doomed open', async () => {
      // The inboxes list, labels and teams are separate clients with their own DataManager;
      // the second one used to queue behind the first blocked open and hang the same way.
      const manager = new DataManager(blockedAccountId);
      const startedAt = Date.now();

      await expect(manager.initDb()).rejects.toThrow(/blocked by another tab/i);
      expect(Date.now() - startedAt).toBeLessThan(500);
    });

    it('upgrades normally once nothing older is in the way', async () => {
      const freshAccountId = 'fresh-account';
      const freshDbName = `cw-store-${freshAccountId}`;
      await deleteDB(freshDbName);

      const manager = new DataManager(freshAccountId);
      const db = await manager.initDb();
      expect(db.version).toBe(DATA_VERSION);
      db.close();
    });
  });

  describe('validateModel', () => {
    it('should throw an error for empty input', async () => {
      expect(() => {
        dataManager.validateModel();
      }).toThrow();
    });

    it('should throw an error for invalid model', async () => {
      expect(() => {
        dataManager.validateModel('invalid-model');
      }).toThrow();
    });

    it('should not throw an error for valid model', async () => {
      expect(dataManager.validateModel('label')).toBeTruthy();
    });
  });

  describe('replace', () => {
    it('should replace existing data in the specified model', async () => {
      const inboxData = [
        { id: 1, name: 'inbox-1' },
        { id: 2, name: 'inbox-2' },
      ];
      const newData = [
        { id: 3, name: 'inbox-3' },
        { id: 4, name: 'inbox-4' },
      ];

      await dataManager.push({ modelName: 'inbox', data: inboxData });
      await dataManager.replace({ modelName: 'inbox', data: newData });
      const result = await dataManager.get({ modelName: 'inbox' });
      expect(result).toEqual(newData);
    });

    it('should replace data whose keys overlap the existing rows', async () => {
      const inboxData = [
        { id: 1, name: 'inbox-1' },
        { id: 2, name: 'inbox-2' },
      ];
      const newData = [
        { id: 1, name: 'inbox-1-renamed' },
        { id: 2, name: 'inbox-2-renamed' },
      ];

      await dataManager.push({ modelName: 'inbox', data: inboxData });
      await dataManager.replace({ modelName: 'inbox', data: newData });
      const result = await dataManager.get({ modelName: 'inbox' });
      expect(result).toEqual(newData);
    });
  });

  describe('push', () => {
    it('should add data to the specified model', async () => {
      const inboxData = { id: 1, name: 'inbox-1' };

      await dataManager.push({ modelName: 'inbox', data: inboxData });
      const result = await dataManager.get({ modelName: 'inbox' });
      expect(result).toEqual([inboxData]);
    });

    it('should add multiple items to the specified model if an array of data is provided', async () => {
      const inboxData = [
        { id: 1, name: 'inbox-1' },
        { id: 2, name: 'inbox-2' },
      ];

      await dataManager.push({ modelName: 'inbox', data: inboxData });
      const result = await dataManager.get({ modelName: 'inbox' });
      expect(result).toEqual(inboxData);
    });
  });

  describe('get', () => {
    it('should return all data in the specified model', async () => {
      const inboxData = [
        { id: 1, name: 'inbox-1' },
        { id: 2, name: 'inbox-2' },
      ];

      await dataManager.push({ modelName: 'inbox', data: inboxData });
      const result = await dataManager.get({ modelName: 'inbox' });
      expect(result).toEqual(inboxData);
    });
  });

  describe('setCacheKeys', () => {
    it('should add cache keys for each model', async () => {
      const cacheKeys = { inbox: 'cache-key-1', label: 'cache-key-2' };

      await dataManager.setCacheKeys(cacheKeys);
      const result = await dataManager.getCacheKey('inbox');
      expect(result).toEqual(cacheKeys.inbox);
    });
  });
});
