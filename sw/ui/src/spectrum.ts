/*
 * The spectrum card: the newest SPEC_AVG_PEAK_U16 row as two lines, average and peak, and a waterfall of
 * the rows before it, on a frequency axis taken from the stream epoch
 * The waterfall shows the average or the peak; that choice and its color range, which follows the noise
 * floor or is set on the page, are kept in the browser
 */
import { card, el, setText } from './dom';
import { trimmed } from './format';
import { changed, loadedProfile, state } from './state';

export const PAYLOAD_FORMAT_SPEC_AVG_PEAK_U16 = 5;

// spectrum scale: 256 per factor of two in power, a full-scale tone reads 11263
const FULL_SCALE_VALUE = 11263;
const DB_PER_STEP = (10 * Math.log10(2)) / 256;
const DB_MIN = -120;
const DB_MAX = 0;
const DB_GRID_STEP = 20;
const LINE_HEIGHT = 240;
const WATERFALL_ROWS = 256;
const COLOR_RANGE_DEFAULT = { min: -90, max: -40 };
// how fast the tracked noise floor follows a new row, and how far it must move before the colors change
const FLOOR_SMOOTHING = 0.2;
const FLOOR_HYSTERESIS_DB = 1.5;
const COLOR_RANGE_SPAN_MIN = 1;
// time spent per animation frame on repainting kept rows after the color range changed
const REPAINT_BUDGET_MS = 6;
const COLOR_RANGE_STORAGE_KEY = 'plutosky.waterfall.range';
const SOURCE_STORAGE_KEY = 'plutosky.waterfall.source';
const MARGIN = { left: 46, right: 10, top: 8, bottom: 22 };
const FREQUENCY_TICKS_WANTED = 8;
// weakest to strongest: dark blue, blue, green, yellow, orange, red, dark red, evenly spaced
const RAMP_STOPS: [number, number, number][] = [
  [0, 0, 72],
  [0, 36, 168],
  [0, 104, 255],
  [0, 176, 216],
  [0, 200, 96],
  [136, 224, 0],
  [255, 232, 0],
  [255, 160, 0],
  [255, 72, 0],
  [208, 0, 0],
  [120, 0, 0],
];

interface View {
  panel: HTMLElement;
  line: HTMLCanvasElement;
  waterfall: HTMLCanvasElement;
  readout: HTMLElement;
  cursor: HTMLElement;
}

type Source = 'average' | 'peak';

let view: View | null = null;
/* the newest row in display order, lowest frequency first: its average and its peak */
let row: Float32Array | null = null;
let peakRow: Float32Array | null = null;
let rowsDrawn = 0;
/* what the waterfall shows; the line always shows both */
let source: Source = 'peak';
/* the rows the waterfall can show, newest first, kept so that a new color range or source can repaint them */
let history: { average: Float32Array; peak: Float32Array }[] = [];
/* for each kept row, the number of the color range it was last painted with */
let paintedWith: number[] = [];
let rangeNumber = 0;
let repaintQueued = false;
let colorRange = { ...COLOR_RANGE_DEFAULT };
/* true while the weakest color follows the noise floor, with the span between the two ends kept */
let followFloor = true;
let rangeSpan = COLOR_RANGE_DEFAULT.max - COLOR_RANGE_DEFAULT.min;
let floorEstimate: number | null = null;
let showColorRange: () => void = () => {};
let lineStale = true;
let hoverFraction: number | null = null;
const ramp = buildRamp();

function buildRamp(): Uint8ClampedArray {
  const colors = new Uint8ClampedArray(256 * 3);
  const spans = RAMP_STOPS.length - 1;
  for (let index = 0; index < 256; index++) {
    const position = (index / 255) * spans;
    const span = Math.min(Math.floor(position), spans - 1);
    const low = RAMP_STOPS[span]!;
    const high = RAMP_STOPS[span + 1]!;
    for (let channel = 0; channel < 3; channel++) {
      colors[index * 3 + channel] = low[channel]! + (high[channel]! - low[channel]!) * (position - span);
    }
  }
  return colors;
}

/* Frequency of a position across the plot, 0 at the left edge and 1 at the right */
function frequencyAt(fraction: number): number | null {
  const epoch = state.epoch;
  return epoch ? epoch.center_frequency_hz + (fraction - 0.5) * epoch.sample_rate_sps : null;
}

function formatMhz(hz: number): string {
  return `${trimmed(hz / 1e6, 4)} MHz`;
}

/* The largest of 1, 2 or 5 times a power of ten that gives at most the wanted number of ticks */
function tickStep(span: number): number {
  const rough = span / FREQUENCY_TICKS_WANTED;
  const decade = 10 ** Math.floor(Math.log10(rough));
  return [1, 2, 5, 10].map((factor) => factor * decade).find((step) => step >= rough)!;
}

function drawLine(): void {
  if (!view) return;
  const canvas = view.line;
  const width = canvas.clientWidth;
  if (width === 0) return;
  const scale = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(width * scale)) {
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(LINE_HEIGHT * scale);
  }
  const context = canvas.getContext('2d')!;
  const style = getComputedStyle(canvas);
  const color = (name: string) => style.getPropertyValue(name).trim();
  const plotWidth = width - MARGIN.left - MARGIN.right;
  const plotHeight = LINE_HEIGHT - MARGIN.top - MARGIN.bottom;
  const yOf = (db: number) => MARGIN.top + ((DB_MAX - Math.min(DB_MAX, Math.max(DB_MIN, db))) / (DB_MAX - DB_MIN)) * plotHeight;

  context.setTransform(scale, 0, 0, scale, 0, 0);
  context.clearRect(0, 0, width, LINE_HEIGHT);
  context.font = '11px system-ui, sans-serif';
  context.fillStyle = color('--muted');
  context.strokeStyle = color('--line');
  context.lineWidth = 1;

  context.textAlign = 'right';
  context.textBaseline = 'middle';
  for (let db = DB_MIN; db <= DB_MAX; db += DB_GRID_STEP) {
    const y = Math.round(yOf(db)) + 0.5;
    context.beginPath();
    context.moveTo(MARGIN.left, y);
    context.lineTo(MARGIN.left + plotWidth, y);
    context.stroke();
    context.fillText(db === DB_MAX ? 'dBFS 0' : String(db), MARGIN.left - 6, y);
  }

  const low = frequencyAt(0);
  const high = frequencyAt(1);
  if (low !== null && high !== null) {
    const step = tickStep(high - low);
    context.textAlign = 'center';
    context.textBaseline = 'top';
    for (let tick = Math.ceil(low / step) * step; tick <= high; tick += step) {
      const x = Math.round(MARGIN.left + ((tick - low) / (high - low)) * plotWidth) + 0.5;
      context.beginPath();
      context.moveTo(x, MARGIN.top);
      context.lineTo(x, MARGIN.top + plotHeight);
      context.stroke();
      context.fillText(trimmed(tick / 1e6, 4), x, MARGIN.top + plotHeight + 6);
    }
  }

  const trace = (levels: Float32Array, stroke: string, lineWidth: number) => {
    const size = levels.length;
    context.strokeStyle = stroke;
    context.lineWidth = lineWidth;
    context.lineJoin = 'round';
    context.beginPath();
    if (size <= plotWidth) {
      for (let bin = 0; bin < size; bin++) {
        context.lineTo(MARGIN.left + ((bin + 0.5) / size) * plotWidth, yOf(levels[bin]!));
      }
    } else {
      // more bins than pixels: each pixel column shows its strongest bin, so a narrow signal is never lost
      for (let x = 0; x < plotWidth; x++) {
        const end = Math.floor(((x + 1) * size) / plotWidth);
        let strongest = -Infinity;
        for (let bin = Math.floor((x * size) / plotWidth); bin < end; bin++) strongest = Math.max(strongest, levels[bin]!);
        context.lineTo(MARGIN.left + x + 0.5, yOf(strongest));
      }
    }
    context.stroke();
  };
  // the peak first, so the average stays readable where the two meet
  if (peakRow) trace(peakRow, color('--peak'), 1);
  if (row) trace(row, color('--accent'), 2);
}

function drawReadout(): void {
  if (!view) return;
  if (!row || !peakRow || !state.epoch) {
    setText(view.readout, 'No rows received in this stream epoch.');
    setText(view.cursor, '');
    return;
  }
  const average = row;
  const peak = peakRow;
  let strongest = 0;
  for (let bin = 1; bin < peak.length; bin++) if (peak[bin]! > peak[strongest]!) strongest = bin;
  const binHz = state.epoch.sample_rate_sps / average.length;
  const frequencyOf = (bin: number) => state.epoch!.center_frequency_hz + (bin - average.length / 2) * binHz;
  const levels = (bin: number) => `average ${average[bin]!.toFixed(1)} dBFS, peak ${peak[bin]!.toFixed(1)} dBFS`;
  setText(
    view.readout,
    `Strongest bin: ${levels(strongest)} at ${formatMhz(frequencyOf(strongest))}. ` +
      `${average.length} bins of ${trimmed(binHz / 1e3, 3)} kHz.`,
  );
  if (hoverFraction === null) {
    setText(view.cursor, 'Move the pointer over the plot to read one bin.');
  } else {
    const bin = Math.min(average.length - 1, Math.floor(hoverFraction * average.length));
    setText(view.cursor, `Pointer: ${levels(bin)} at ${formatMhz(frequencyOf(bin))}.`);
  }
}

/* Paints one row of levels into the waterfall at the given line, with the current color range */
function paintRow(context: CanvasRenderingContext2D, levels: Float32Array, y: number): void {
  const image = context.createImageData(levels.length, 1);
  const span = colorRange.max - colorRange.min;
  for (let bin = 0; bin < levels.length; bin++) {
    const level = Math.round(Math.min(1, Math.max(0, (levels[bin]! - colorRange.min) / span)) * 255);
    image.data.set(ramp.subarray(level * 3, level * 3 + 3), bin * 4);
    image.data[bin * 4 + 3] = 255;
  }
  context.putImageData(image, 0, y);
}

/*
 * Repaints kept rows that still show an older color range, newest first, for a few milliseconds,
 * and carries on in the next animation frame while any are left
 */
function repaintStaleRows(): void {
  repaintQueued = false;
  if (!view) return;
  const context = view.waterfall.getContext('2d')!;
  const began = performance.now();
  let stale = 0;
  let inTime = true;
  for (let y = 0; y < history.length; y++) {
    if (paintedWith[y] === rangeNumber) continue;
    if (inTime) {
      paintRow(context, history[y]![source], y);
      paintedWith[y] = rangeNumber;
      inTime = performance.now() - began < REPAINT_BUDGET_MS;
    } else {
      stale++;
    }
  }
  view.waterfall.dataset.stale = String(stale);
  if (stale > 0) queueRepaint();
}

function queueRepaint(): void {
  if (repaintQueued) return;
  repaintQueued = true;
  requestAnimationFrame(repaintStaleRows);
}

/* Takes a new color range and starts repainting the rows already shown; false when the range is not usable */
function setColorRange(min: number, max: number): boolean {
  if (!Number.isFinite(min) || !Number.isFinite(max) || min < DB_MIN || max > DB_MAX || max - min < COLOR_RANGE_SPAN_MIN) {
    return false;
  }
  colorRange = { min, max };
  rangeNumber++;
  if (view && history.length > 0) {
    view.waterfall.dataset.stale = String(history.length);
    queueRepaint();
  }
  return true;
}

/*
 * Follows the noise floor, taken as the middle level of a row, and moves the color range to start there
 * The range moves in whole decibels and only after the floor has clearly moved, so the picture does not flicker
 */
function trackFloor(levels: Float32Array): void {
  const median = levels.slice().sort()[levels.length >> 1]!;
  const first = floorEstimate === null;
  floorEstimate = first ? median : floorEstimate! + FLOOR_SMOOTHING * (median - floorEstimate!);
  if (!first && Math.abs(floorEstimate - colorRange.min) <= FLOOR_HYSTERESIS_DB) return;
  const min = Math.min(DB_MAX - rangeSpan, Math.max(DB_MIN, Math.round(floorEstimate)));
  if (min !== colorRange.min && setColorRange(min, min + rangeSpan)) showColorRange();
}

/* Shows the average or the peak in the waterfall, repainting the rows already shown */
function setSource(next: Source): void {
  source = next;
  floorEstimate = null;
  rangeNumber++;
  if (view) {
    view.waterfall.dataset.source = source;
    if (history.length > 0) {
      view.waterfall.dataset.stale = String(history.length);
      queueRepaint();
    }
  }
}

/* Clears the plot and the waterfall, for a new stream epoch */
export function resetSpectrum(): void {
  row = null;
  peakRow = null;
  floorEstimate = null;
  rowsDrawn = 0;
  history = [];
  paintedWith = [];
  lineStale = true;
  if (view) {
    const canvas = view.waterfall;
    canvas.getContext('2d')!.clearRect(0, 0, canvas.width, canvas.height);
    canvas.dataset.rows = '0';
    canvas.dataset.stale = '0';
  }
}

/* Takes one SPEC_AVG_PEAK_U16 payload of the current epoch: the new lines, and one more waterfall row */
export function addSpectrumRow(payload: DataView): void {
  const size = payload.byteLength / 4;
  if (!view || size < 2 || !Number.isInteger(size)) return;
  if (!row || row.length !== size) row = new Float32Array(size);
  if (!peakRow || peakRow.length !== size) peakRow = new Float32Array(size);
  // N average values, then N peak values; each half starts at the center frequency, so its upper half holds
  // the frequencies below the center
  for (let bin = 0; bin < size; bin++) {
    const offset = ((bin + size / 2) % size) * 2;
    row[bin] = (payload.getUint16(offset, true) - FULL_SCALE_VALUE) * DB_PER_STEP;
    peakRow[bin] = (payload.getUint16(2 * size + offset, true) - FULL_SCALE_VALUE) * DB_PER_STEP;
  }
  const shown = source === 'peak' ? peakRow : row;

  const canvas = view.waterfall;
  if (canvas.width !== size) {
    canvas.width = size;
    canvas.height = WATERFALL_ROWS;
    rowsDrawn = 0;
    history = [];
    paintedWith = [];
  }
  if (followFloor) trackFloor(shown);
  const context = canvas.getContext('2d')!;
  context.drawImage(canvas, 0, 1);
  paintRow(context, shown, 0);
  history.unshift({ average: row.slice(), peak: peakRow.slice() });
  paintedWith.unshift(rangeNumber);
  if (history.length > WATERFALL_ROWS) {
    history.pop();
    paintedWith.pop();
  }
  rowsDrawn++;
  canvas.dataset.rows = String(rowsDrawn);
  lineStale = true;
}

/* Builds the spectrum card and returns it with its redraw function */
export function spectrumView(): { panel: HTMLElement; update(): void } {
  const { panel, content } = card('Spectrum', 'spectrum');
  const readout = el('p', 'summary');
  const cursor = el('p', 'hint');
  const line = el('canvas', 'spectrum-line');
  const waterfall = el('canvas', 'waterfall');
  waterfall.width = 1024;
  waterfall.height = WATERFALL_ROWS;
  waterfall.dataset.rows = '0';
  waterfall.dataset.stale = '0';
  const marker = el('div', 'spectrum-marker');
  marker.hidden = true;
  const plot = el('div', 'spectrum-plot', line, waterfall, marker);
  const rangeInput = (id: string) => {
    const input = el('input');
    input.id = id;
    input.type = 'text';
    input.inputMode = 'numeric';
    input.autocomplete = 'off';
    return input;
  };
  const weakest = rangeInput('waterfall-min');
  const strongest = rangeInput('waterfall-max');
  const weakestLabel = el('label', '', 'Weakest color at');
  weakestLabel.htmlFor = weakest.id;
  const strongestLabel = el('label', '', 'strongest at');
  strongestLabel.htmlFor = strongest.id;
  const scale = el('div', 'waterfall-scale');
  scale.style.background = `linear-gradient(to right, ${RAMP_STOPS.map((stop) => `rgb(${stop.join(',')})`).join(', ')})`;
  const rangeError = el('span', 'field-error');
  const follow = el('input');
  follow.id = 'waterfall-auto';
  follow.type = 'checkbox';
  const followLabel = el('label', '', 'Follow the noise floor');
  followLabel.htmlFor = follow.id;
  const sourceSelect = el('select');
  sourceSelect.id = 'waterfall-source';
  for (const [value, label] of [
    ['peak', 'Peak'],
    ['average', 'Average'],
  ]) {
    const option = el('option', '', label!);
    option.value = value!;
    sourceSelect.append(option);
  }
  const sourceLabel = el('label', '', 'Waterfall shows');
  sourceLabel.htmlFor = sourceSelect.id;
  const range = el('div', 'waterfall-range', sourceLabel, sourceSelect, follow, followLabel, weakestLabel, weakest, el('span', 'unit', 'dBFS'), scale, strongestLabel, strongest, el('span', 'unit', 'dBFS'));
  const caption = el(
    'p',
    'hint',
    'Line: the thick trace is the average power of the FFTs in a row, the thin one the largest power any of them saw, so a short burst shows in the peak at its full level. ' +
      `Waterfall: the newest row is at the top, ${WATERFALL_ROWS} rows deep. A level outside the color range takes the color of the nearer end. ` +
      'While the range follows the noise floor, the weakest color sits at the middle level of the rows and the span between the two ends is kept.',
  );
  content.append(readout, cursor, plot, range, rangeError, caption);
  view = { panel, line, waterfall, readout, cursor };

  try {
    const saved = JSON.parse(localStorage.getItem(COLOR_RANGE_STORAGE_KEY) ?? 'null') as { min: number; max: number; auto?: boolean } | null;
    if (saved && setColorRange(saved.min, saved.max)) {
      rangeSpan = colorRange.max - colorRange.min;
      followFloor = saved.auto ?? true;
    }
  } catch {
    // no storage, or nothing usable in it: the default range stays
  }
  const saveColorRange = () => {
    try {
      localStorage.setItem(COLOR_RANGE_STORAGE_KEY, JSON.stringify({ ...colorRange, auto: followFloor }));
    } catch {
      // the range still applies to this page
    }
  };
  showColorRange = () => {
    follow.checked = followFloor;
    weakest.disabled = strongest.disabled = followFloor;
    weakest.value = String(colorRange.min);
    strongest.value = String(colorRange.max);
    saveColorRange();
  };
  showColorRange();
  try {
    const saved = localStorage.getItem(SOURCE_STORAGE_KEY);
    if (saved === 'average' || saved === 'peak') source = saved;
  } catch {
    // no storage: the peak stays
  }
  sourceSelect.value = source;
  waterfall.dataset.source = source;
  sourceSelect.addEventListener('change', () => {
    setSource(sourceSelect.value === 'average' ? 'average' : 'peak');
    if (followFloor) {
      const shown = source === 'peak' ? peakRow : row;
      if (shown) trackFloor(shown);
    }
    try {
      localStorage.setItem(SOURCE_STORAGE_KEY, source);
    } catch {
      // the choice still applies to this page
    }
  });
  follow.addEventListener('change', () => {
    followFloor = follow.checked;
    setText(rangeError, '');
    if (followFloor) {
      rangeSpan = colorRange.max - colorRange.min;
      floorEstimate = null;
      const shown = source === 'peak' ? peakRow : row;
      if (shown) trackFloor(shown);
    }
    showColorRange();
  });
  const onRangeEdit = () => {
    const valid =
      weakest.value.trim() !== '' && strongest.value.trim() !== '' && setColorRange(Number(weakest.value), Number(strongest.value));
    setText(
      rangeError,
      valid ? '' : `Enter two levels from ${DB_MIN} to ${DB_MAX} dBFS, the weakest below the strongest. The range in use is ${colorRange.min} to ${colorRange.max} dBFS.`,
    );
    if (valid) saveColorRange();
  };
  weakest.addEventListener('input', onRangeEdit);
  strongest.addEventListener('input', onRangeEdit);

  plot.addEventListener('pointermove', (event) => {
    const bounds = line.getBoundingClientRect();
    const fraction = (event.clientX - bounds.left - MARGIN.left) / (bounds.width - MARGIN.left - MARGIN.right);
    hoverFraction = fraction >= 0 && fraction < 1 ? fraction : null;
    marker.hidden = hoverFraction === null;
    marker.style.left = `${event.clientX - plot.getBoundingClientRect().left}px`;
    changed();
  });
  plot.addEventListener('pointerleave', () => {
    hoverFraction = null;
    marker.hidden = true;
    changed();
  });
  new ResizeObserver(() => {
    lineStale = true;
    changed();
  }).observe(plot);

  const update = () => {
    const shown = loadedProfile()?.payload_format === 'SPEC_AVG_PEAK_U16';
    if (panel.hidden === shown) {
      panel.hidden = !shown;
      lineStale = true;
    }
    if (!shown) return;
    if (lineStale) {
      lineStale = false;
      drawLine();
    }
    drawReadout();
  };
  panel.hidden = true;
  return { panel, update };
}
