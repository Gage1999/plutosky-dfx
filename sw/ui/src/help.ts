/*
 * The page's tooltips: every text in one list, and the one element that shows them
 * Each is one or two short sentences
 * A text belongs to a selector, looked up when the pointer or the keyboard reaches an element,
 * so parts of the page that are built again need nothing done
 */
import { el } from './dom';

const SHOW_DELAY_MS = 350;
const EDGE_GAP = 8;

const field = (name: string) => `label[for="field-${name}"]`;
const row = (id: string) => `.diagnostics tr:has(#${id}) th`;

const HELP: [selector: string, text: string][] = [
  ['label[for="spectrum-fft-size"]', 'More points show finer detail.'],
  ['label[for="spectrum-row-time"]', 'The time each waterfall line covers.'],
  ['#spectrum-readout', 'The strongest signal in view.'],
  ['#spectrum-pointer', 'The signal under your pointer. Click to tune there.'],
  ['#spectrum-hold', 'Keeps the strongest level seen at each frequency.'],
  ['#spectrum-pause', 'Freezes the picture. The radio and the sound go on.'],
  ['label[for="waterfall-source"]', 'Peak catches short bursts. Average shows steady signals.'],
  ['.tool.colors .tool-label', 'The signal levels drawn dark blue and dark red.'],
  ['#waterfall-fit', 'Sets the colors so signals stand out from the noise.'],

  ['.card.mode h2', 'What the board does with the signal.'],
  ['label[for="mode-field-station"]', 'The station to start on.'],

  ['label[for="fm-station"]', 'Type a frequency, or click a station on the spectrum.'],
  ['#fm-previous, #fm-next', 'Skips to a station that is on the air.'],
  ['.meter-row:has(#fm-signal-now)', 'How strong the station is. Closer to 0 is stronger.'],
  ['.meter-row:has(#fm-swing-now)', 'How far the signal swings. Around 75 kHz is normal.'],
  ['.meter-row:has(#fm-level-now)', 'Loudness before the volume control. Closer to 0 is louder.'],
  ['#fm-park', 'Moves the center to a quieter spot. Mutes the sound for 2 seconds.'],

  ['.card.radio button.fold', 'Tuning and gain of the receiver.'],
  [field('center-frequency'), 'The middle of the range the radio receives.'],
  [field('sample-rate'), 'How wide a range the radio receives. 1 MSPS is about 1 MHz.'],
  [field('gain-mode'), 'Automatic follows the signal. Manual stays fixed.'],
  [field('gain'), 'Too low hides weak signals, too high distorts strong ones.'],
  [field('rf-bandwidth'), 'The width of the input filter.'],
  ['.card.radio .outside', 'Rated for 325 MHz to 3.8 GHz and 20 MHz of bandwidth. Normal for FM.'],

  ['.card.recorder button.fold', 'Saves the raw radio signal for other software.'],

  ['.card.settings button.fold', 'Fine adjustments for the decoder.'],
  [field('station'), 'The station the decoder is tuned to.'],
  [field('channel-width'), 'How much of the band around the station is used.'],
  [field('de-emphasis'), '75 \u00b5s in the Americas and South Korea, 50 \u00b5s elsewhere.'],
  [field('audio-samples-per-frame'), 'More is steadier, fewer has less delay.'],
  [field('squelch-opens-at'), 'Mutes stations weaker than this. Type off to always play.'],
  [field('squelch-closes-this-much-lower'), 'How much weaker the station gets before it mutes again.'],
  [field('play-the-audio-under-the-squelch'), 'Plays the sound the squelch would mute.'],

  [row('fm-offset'), 'How far the station is from the frequency you tuned.'],
  [row('fm-underruns'), 'How often the sound ran out. It should stay at 0.'],
  [row('fm-queue'), 'Sound waiting to be played.'],
  [row('fm-rate'), 'A tiny speed correction that keeps the waiting sound steady.'],
  [row('fm-dropped'), 'Sound skipped to catch up.'],
  [row('spectrum-averaging'), 'How many measurements make up each waterfall line.'],
  [row('spectrum-usage'), 'The share of the signal the spectrum looks at.'],
];

const ANY = HELP.map(([selector]) => selector).join(', ');

/* The element with a help text that holds this one, and its text */
function findHelp(target: EventTarget | null): { element: HTMLElement; text: string } | null {
  const element = target instanceof Element ? target.closest<HTMLElement>(ANY) : null;
  const entry = element && HELP.find(([selector]) => element.matches(selector));
  return element && entry ? { element, text: entry[1] } : null;
}

/* Adds the tooltip to the page and shows it for the element under the pointer or reached with the keyboard */
export function installHelp(): void {
  const tip = el('div', 'tooltip');
  tip.id = 'tooltip';
  tip.setAttribute('role', 'tooltip');
  tip.hidden = true;
  const cursor = el('style', '', `:is(${ANY}):not(button) { cursor: help; }`);
  document.head.append(cursor);
  document.body.append(tip);

  let shownFor: HTMLElement | null = null;
  let timer = 0;
  const hide = () => {
    window.clearTimeout(timer);
    shownFor?.removeAttribute('aria-describedby');
    shownFor = null;
    tip.hidden = true;
  };
  const show = (element: HTMLElement, text: string) => {
    if (!element.isConnected) return;
    tip.textContent = text;
    tip.hidden = false;
    element.setAttribute('aria-describedby', tip.id);
    const at = element.getBoundingClientRect();
    const size = tip.getBoundingClientRect();
    const left = Math.max(EDGE_GAP, Math.min(at.left, document.documentElement.clientWidth - size.width - EDGE_GAP));
    // above, so it covers neither the control nor the hint under it
    const top = at.top - size.height - 6;
    tip.style.left = `${left}px`;
    tip.style.top = `${top >= EDGE_GAP ? top : at.bottom + 6}px`;
  };
  const start = (target: EventTarget | null, delay: number) => {
    const found = findHelp(target);
    if (found?.element === shownFor) return;
    hide();
    if (!found) return;
    shownFor = found.element;
    timer = window.setTimeout(() => show(found.element, found.text), delay);
  };
  document.addEventListener('pointerover', (event) => start(event.target, event.pointerType === 'mouse' ? SHOW_DELAY_MS : 0));
  document.addEventListener('focusin', (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement) || !target.matches('button:focus-visible, select:focus-visible')) return;
    start(target instanceof HTMLSelectElement && target.labels[0] ? target.labels[0] : target, 0);
  });
  document.addEventListener('focusout', hide);
  document.addEventListener('scroll', hide, { capture: true, passive: true });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') hide();
  });
  document.documentElement.addEventListener('pointerleave', hide);
}
