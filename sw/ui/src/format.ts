/* Text formatting for values shown on the page */

/* A number with at most `decimals` places and no trailing zeros after the point */
export function trimmed(value: number, decimals: number): string {
  const text = value.toFixed(decimals);
  return text.includes('.') ? text.replace(/\.?0+$/, '') : text;
}

export function formatHz(hz: number): string {
  const magnitude = Math.abs(hz);
  if (magnitude >= 1e9) return `${trimmed(hz / 1e9, 9)} GHz`;
  if (magnitude >= 1e6) return `${trimmed(hz / 1e6, 6)} MHz`;
  if (magnitude >= 1e3) return `${trimmed(hz / 1e3, 3)} kHz`;
  return `${hz} Hz`;
}

// the tuner's step is a few hertz, so a round frequency reads back slightly off
const TUNER_STEP_HZ = 5;

/* A tuned frequency as it was meant: the whole kilohertz when it is within the tuner's step of one, else unchanged */
export function tidyHz(hz: number): number {
  const whole = Math.round(hz / 1000) * 1000;
  return Math.abs(hz - whole) <= TUNER_STEP_HZ ? whole : hz;
}

export function formatCount(count: number): string {
  return count.toLocaleString('en-US');
}

export function formatDuration(seconds: number): string {
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const parts = [`${minutes} min`, `${seconds % 60} s`];
  if (hours || days) parts.unshift(`${hours} h`);
  if (days) parts.unshift(`${days} d`);
  return parts.join(' ');
}

/* Unix seconds, or a part of one, as a UTC date and time */
export function formatUnixTime(seconds: number): string {
  return `${new Date(seconds * 1000).toISOString().slice(0, 19).replace('T', ' ')} UTC`;
}

/* A time as file names carry it: UTC, to the second, without the characters a file system refuses */
export function fileTime(time: Date): string {
  return time.toISOString().replace(/[-:]|\.\d+/g, '');
}

export function shortHash(hash: string): string {
  return hash.length > 12 ? hash.slice(0, 12) : hash;
}

export function yesNo(value: boolean): string {
  return value ? 'yes' : 'no';
}

/* Bytes in decimal megabytes, the unit of the link's rate */
export function formatMB(bytes: number): string {
  return `${trimmed(bytes / 1e6, 1)} MB`;
}

/* Bytes in binary mebibytes, the unit of the board's buffer */
export function formatMiB(bytes: number): string {
  return `${trimmed(bytes / 1048576, 1)} MiB`;
}

/* A duration to a tenth of a second below a minute, then in minutes and seconds */
export function formatSeconds(seconds: number): string {
  return seconds < 60 ? `${seconds.toFixed(1)} s` : formatDuration(Math.round(seconds));
}
