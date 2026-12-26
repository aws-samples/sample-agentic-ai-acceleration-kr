/**
 * Values the browser keeps for this viewer.
 *
 * The preview beside the chat runs without storage of its own, where touching
 * localStorage throws. There a value lasts until the page closes; in the
 * published app it is kept.
 */
const memory = new Map<string, string>();

export function load<T>(key: string, fallback: T): T {
  try {
    const raw = localStorage.getItem(key);
    return raw === null ? fallback : (JSON.parse(raw) as T);
  } catch {
    const raw = memory.get(key);
    return raw === undefined ? fallback : (JSON.parse(raw) as T);
  }
}

export function save(key: string, value: unknown): void {
  const raw = JSON.stringify(value);
  try {
    localStorage.setItem(key, raw);
  } catch {
    memory.set(key, raw);
  }
}
