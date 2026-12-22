/*
 * Steps a frequency field in MHz: - and + buttons beside it, the arrow keys, and the wheel while it has focus
 * Shift makes a larger step; a short pause after the last step sends the value
 */
import { el } from './dom';
import type { Field } from './field';
import { trimmed } from './format';

const PAUSE_MS = 500;
const LARGE_FACTOR = 10;

/* The next value on the grid of the step from its origin, up or down from the value given, so any value lands on the grid */
function stepped(value: number, size: number, origin: number, direction: 1 | -1): number {
  const index = (value - origin) / size;
  const next = direction > 0 ? Math.floor(index + 1e-6) + 1 : Math.ceil(index - 1e-6) - 1;
  return origin + next * size;
}

/*
 * Adds stepping to a field whose text is in MHz; commit is called once the steps pause.  It returns false
 * when it cannot send yet, such as while an earlier request is waiting for its reply, and is called again later
 */
export function addStepper(
  field: Field,
  stepMhz: number,
  commit: () => boolean,
  { originMhz = 0, largeFactor = LARGE_FACTOR } = {},
): void {
  const input = field.control as HTMLInputElement;
  let timer = 0;
  const send = () => {
    if (!commit()) timer = window.setTimeout(send, PAUSE_MS);
  };
  const step = (direction: 1 | -1, large: boolean) => {
    const value = Number(input.value);
    if (input.value.trim() === '' || !Number.isFinite(value)) return;
    input.value = trimmed(stepped(value, stepMhz * (large ? largeFactor : 1), originMhz, direction), 6);
    // without an input event the field is not marked edited, and the next status overwrites the value
    input.dispatchEvent(new Event('input'));
    window.clearTimeout(timer);
    timer = window.setTimeout(send, PAUSE_MS);
  };
  const button = (direction: 1 | -1) => {
    const size = `${trimmed(stepMhz, 3)} MHz`;
    const large = `${trimmed(stepMhz * largeFactor, 3)} MHz`;
    const control = el('button', 'step', direction > 0 ? '+' : '\u2212');
    control.type = 'button';
    control.title = `${direction > 0 ? 'Up' : 'Down'} ${size}; with Shift ${large}. The arrow keys and the wheel step too.`;
    control.setAttribute('aria-label', `${direction > 0 ? 'Up' : 'Down'} ${size}`);
    control.addEventListener('click', (event) => step(direction, event.shiftKey));
    return control;
  };
  input.before(button(-1));
  input.after(button(1));
  input.addEventListener('keydown', (event) => {
    if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return;
    event.preventDefault();
    step(event.key === 'ArrowUp' ? 1 : -1, event.shiftKey);
  });
  input.addEventListener(
    'wheel',
    (event) => {
      // only while focused: a wheel turned to scroll the page must not retune
      if (document.activeElement !== input) return;
      // with Shift held the browser reports a vertical wheel as horizontal
      const delta = event.deltaY || event.deltaX;
      if (delta === 0) return;
      event.preventDefault();
      step(delta < 0 ? 1 : -1, event.shiftKey);
    },
    { passive: false },
  );
}
