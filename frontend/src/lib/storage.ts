export type StorageLike = {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
};

export const NOOP_STORAGE: StorageLike = {
  getItem: () => null,
  setItem: () => undefined,
  removeItem: () => undefined,
};

export function getSafeLocalStorage(): StorageLike | null {
  try {
    if (typeof localStorage === 'undefined') {
      return null;
    }
    return localStorage;
  } catch {
    return null;
  }
}

export function resolveSafeStorage(storage?: StorageLike | null): StorageLike {
  return storage ?? getSafeLocalStorage() ?? NOOP_STORAGE;
}

export function readJsonStorage<T>(
  key: string,
  fallback: T,
  options: { clearOnError?: boolean; storage?: StorageLike } = {},
): T {
  const storage = resolveSafeStorage(options.storage);
  try {
    const raw = storage.getItem(key);
    if (!raw) {
      return fallback;
    }
    return JSON.parse(raw) as T;
  } catch {
    if (options.clearOnError ?? true) {
      try {
        storage.removeItem(key);
      } catch {
        // Ignore secondary failures when storage is blocked or read-only.
      }
    }
    return fallback;
  }
}

export function writeJsonStorage<T>(key: string, value: T, storage?: StorageLike): void {
  try {
    resolveSafeStorage(storage).setItem(key, JSON.stringify(value));
  } catch {
    // QuotaExceeded / private mode / disabled storage — callers on hot paths
    // (cook timer autosave) must not crash the React tree.
  }
}

export function readStringStorage(key: string, fallback: string, storage?: StorageLike): string {
  try {
    return resolveSafeStorage(storage).getItem(key) ?? fallback;
  } catch {
    return fallback;
  }
}

export function writeStringStorage(key: string, value: string, storage?: StorageLike): void {
  try {
    resolveSafeStorage(storage).setItem(key, value);
  } catch {
    // QuotaExceeded / private mode / disabled storage must fail safely.
  }
}

export function removeStorage(key: string, storage?: StorageLike): void {
  try {
    resolveSafeStorage(storage).removeItem(key);
  } catch {
    // Disabled or read-only storage must fail safely.
  }
}

/** Local draft key for inventory reconciliation. Scoped to family + user only. */
export const reconciliationDraftKey = (familyId: string, userId: string) =>
  `culina:inventory-reconciliation-draft:${familyId}:${userId}`;

/** Preferred AI thinking tier for new conversations. Scoped to family + user only. */
export const aiPreferredThinkingTierKey = (familyId: string, userId: string) =>
  `culina:ai-preferred-thinking-tier:${familyId}:${userId}`;

/** Preferred kitchen noise sensitivity preset for hands-free cooking voice control. */
export const COOKING_VOICE_SENSITIVITY_STORAGE_KEY = 'culina:cooking-voice-sensitivity';
