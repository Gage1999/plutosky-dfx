/*
 * The page's tooltips: every text in one list, and the one element that shows them
 * A text belongs to a selector, looked up when the pointer or the keyboard reaches an element,
 * so parts of the page that are built again need nothing done
 */
import { el } from './dom';

const SHOW_DELAY_MS = 350;
const EDGE_GAP = 8;

const field = (name: string) => `label[for="field-${name}"]`;
const row = (id: string) => `.diagnostics tr:has(#${id}) th`;

const HELP: [selector: string, text: string][] = [
  ['label[for="spectrum-fft-size"]', 'Detail across frequency. More points separate signals that sit close together.'],
  ['label[for="spectrum-row-time"]', 'The time each waterfall line covers. Longer shows more history, shorter shows quick changes.'],
  ['#spectrum-readout', 'The strongest signal in view.'],
  ['#spectrum-pointer', 'The signal under your pointer. Click the spectrum to tune there.'],
  ['label[for="waterfall-source"]', 'Peak catches short bursts. Average shows steady signals more cleanly.'],
  ['.tool.colors .tool-label', 'The signal levels drawn in dark blue and in dark red. Everything between gets a color in between.'],
  ['#waterfall-fit', 'Sets the colors so background noise is dark and signals stand out. Use it after changing the gain.'],

  ['.card.mode h2', 'What the board does with the signal, such as playing FM radio.'],
  ['label[for="mode-field-station"]', 'The station to start on. You can change it at any time.'],

  ['label[for="fm-station"]', 'Type a frequency, step with the buttons, or click a station on the spectrum.'],
  ['#fm-record', 'Saves the sound to a WAV file. The volume does not change it, and it also records while nothing plays.'],
  ['.meter-row:has(#fm-signal-now)', 'How strong the station is. Closer to 0 is stronger. Watch this while you move the antenna.'],
  ['.meter-row:has(#fm-swing-now)', 'How far the signal swings to carry the sound. Around 75 kHz is normal. High on a weak station usually means static.'],
  ['.meter-row:has(#fm-level-now)', 'How loud the sound is before the volume control. Closer to 0 is louder.'],
  ['#fm-park', "Moves the radio's center to a quiet spot so it does not disturb your station. The sound pauses for about 2 seconds."],

  ['.card.radio button.fold', 'What the receiver is tuned to and how much it amplifies.'],
  [field('center-frequency'), 'The middle of the range the radio receives.'],
  [field('sample-rate'), 'How wide a range the radio receives at once. 1 MSPS covers about 1 MHz.'],
  [field('gain-mode'), 'Automatic adjusts to the signal by itself. Choose Manual to compare signal strengths fairly.'],
  [field('gain'), 'How much the radio amplifies. Too low hides weak signals, too high distorts strong ones.'],
  [field('rf-bandwidth'), 'The width of the filter at the radio input. Narrower keeps out strong signals outside the range.'],
  [
    '.card.radio .outside',
    'The radio chip is rated for 325 MHz to 3.8 GHz and up to 20 MHz of bandwidth. It works beyond that, but performance is not guaranteed. FM radio is below that range, so this is normal.',
  ],

  ['.card.recorder button.fold', 'Saves the raw radio signal to a file, to study or replay in other software.'],
  [field('length'), 'How many seconds to record. Leave it empty to record until you press Stop.'],
  [field('note'), 'A description saved with the recording.'],

  ['.card.settings button.fold', 'Fine adjustments for the decoder in use.'],
  [field('station'), 'The station the decoder is tuned to.'],
  [field('channel-width'), 'How much of the band around the station is used. Broadcast is the only choice.'],
  [field('de-emphasis'), 'Sets the treble to match the broadcast. 75 \u00b5s in the Americas and South Korea, 50 \u00b5s elsewhere.'],
  [field('audio-samples-per-frame'), 'How much sound is sent at a time. More is steadier, less has a shorter delay.'],
  [field('squelch-opens-at'), 'Mutes the sound when the station is weaker than this, so you do not hear static. Type off to always play.'],
  [field('squelch-closes-this-much-lower'), 'How far the signal must fall before the sound mutes again. Stops it cutting in and out.'],
  [field('play-the-audio-under-the-squelch'), 'Plays the sound even while the squelch would mute it.'],

  [row('fm-offset'), 'How far the station is from the frequency you tuned. A small steady value is normal.'],
  [row('fm-underruns'), 'How often the sound ran out and had a gap. It should stay at 0.'],
  [row('fm-queue'), 'Sound received and waiting to be played. It should stay near its target.'],
  [row('fm-rate'), 'A tiny speed correction that keeps the waiting sound near its target.'],
  [row('fm-dropped'), 'Sound skipped to catch up after a delay.'],
  [row('spectrum-averaging'), 'How many measurements are combined into each waterfall line.'],
  [row('spectrum-usage'), 'The share of the received signal the spectrum looks at. The rest passes between measurements.'],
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
