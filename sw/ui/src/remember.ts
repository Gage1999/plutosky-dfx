/*
 * Values this browser keeps between visits: the last value of each required module parameter,
 * which the page fills in the next time that module is loaded
 */
import type { ParameterValue } from './types';

const STORAGE_KEY = 'plutosky.last-parameters';

type Remembered = Record<string, Record<string, ParameterValue>>;

function load(): Remembered {
  try {
    return (JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}') as Remembered | null) ?? {};
  } catch {
    return {};
  }
}

export function rememberedValue(profile: string, name: string): ParameterValue | undefined {
  return load()[profile]?.[name];
}

export function rememberValue(profile: string, name: string, value: ParameterValue): void {
  const all = load();
  all[profile] = { ...all[profile], [name]: value };
  localStorage.setItem(STORAGE_KEY, JSON.stringify(all));
}
