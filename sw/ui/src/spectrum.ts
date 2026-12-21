/*
 * The spectrum card: the static spectrum's settings, how much of the signal it uses, its newest row as two
 * lines, average and peak, and a waterfall of the rows before it, on a frequency axis from the spectrum epoch
 * The waterfall shows the average or the peak; that choice and its color range, which follows the noise
 * floor or is set on the page, are kept in the browser
 */
import { ApiError, putSpectrum } from './api';
import { card, el, setText } from './dom';
import { formatHz, trimmed } from './format';
import { changed, state } from './state';
import type { FrameHeader, SpectrumStatus } from './types';

const PAYLOAD_FORMAT_SPEC_AVG_PEAK_U16 = 5;
const ROW_TIMES_MS = [50, 100, 200, 500, 1000];
// how far back the share used and the row rate are measured, and the shortest span of input that gives a figure
const USAGE_WINDOW_MS = 5500;
const USAGE_SPAN_MIN_S = 1.5;

// spectrum scale: 256 per factor of two in power, a full-scale tone reads 11263
const FULL_SCALE_VALUE = 11263;
const DB_PER_STEP = (10 * Math.log10(2)) / 256;
const DB_MIN = -120;
const DB_MAX = 0;
const DB_GRID_STEP = 20;
const LINE_HEIGHT = 240;
// the waterfall has one row per pixel of its height on the page, within these bounds
const WATERFALL_ROWS = 256;
const WATERFALL_ROWS_MIN = 64;
const WATERFALL_ROWS_MAX = 1200;
// past this share of the width the tuned station's label is put on the left of its line
const LABEL_FLIP_FRACTION = 0.85;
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
  plot: HTMLElement;
  line: HTMLCanvasElement;
  waterfall: HTMLCanvasElement;
  readout: HTMLElement;
  cursor: HTMLElement;
}

type Source = 'average' | 'peak';

/* What a click on the plot does at one frequency: its text for the pointer line, and the action */
export interface PickAction {
  text: string;
  run(): void;
}

/* What the plot needs from the decoder and the radio: the frequency tuned to, marked, and what a click does */
export interface SpectrumTuning {
  tuned(): number | null;
  pick(hz: number): PickAction | null;
}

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
let tuning: SpectrumTuning | null = null;
let waterfallRows = WATERFALL_ROWS;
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
  const epoch = state.spectrumEpoch;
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
  const epoch = state.spectrumEpoch;
  if (!row || !peakRow || !epoch) {
    setText(view.readout, epoch ? 'No rows received in this spectrum epoch yet.' : 'No rows: the spectrum is not running.');
    setText(view.cursor, '');
    return;
  }
  const average = row;
  const peak = peakRow;
  let strongest = 0;
  for (let bin = 1; bin < peak.length; bin++) if (peak[bin]! > peak[strongest]!) strongest = bin;
  const binHz = epoch.sample_rate_sps / average.length;
  const frequencyOf = (bin: number) => epoch.center_frequency_hz + (bin - average.length / 2) * binHz;
  const levels = (bin: number) => `average ${average[bin]!.toFixed(1)} dBFS, peak ${peak[bin]!.toFixed(1)} dBFS`;
  setText(
    view.readout,
    `Strongest bin: ${levels(strongest)} at ${formatMhz(frequencyOf(strongest))}. ` +
      `${average.length} bins of ${trimmed(binHz / 1e3, 3)} kHz.`,
  );
  const action = hoverFraction === null ? null : (tuning?.pick(frequencyAt(hoverFraction)!) ?? null);
  view.plot.classList.toggle('pickable', action !== null);
  if (hoverFraction === null) {
    setText(view.cursor, 'Move the pointer over the plot to read one bin.');
  } else {
    const bin = Math.min(average.length - 1, Math.floor(hoverFraction * average.length));
    setText(view.cursor, `Pointer: ${levels(bin)} at ${formatMhz(frequencyOf(bin))}.${action ? ` ${action.text}.` : ''}`);
  }
}

/* Gives the waterfall one row per pixel of its height, keeping and repainting the newest rows that still fit */
function fitWaterfall(): void {
  if (!view) return;
  const height = Math.round(view.waterfall.clientHeight);
  if (height === 0) return;
  const rows = Math.min(WATERFALL_ROWS_MAX, Math.max(WATERFALL_ROWS_MIN, height));
  if (rows === waterfallRows) return;
  waterfallRows = rows;
  history = history.slice(0, rows);
  paintedWith = history.map(() => -1);
  // a new height clears the canvas
  view.waterfall.height = rows;
  view.waterfall.dataset.stale = String(history.length);
  if (history.length > 0) queueRepaint();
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

/* Takes one spectrum row: the new lines and one more waterfall row; a row from another epoch is dropped */
export function addSpectrumRow(header: FrameHeader, payload: DataView): void {
  const size = payload.byteLength / 4;
  if (!view || state.spectrumEpoch === null || header.epoch !== state.spectrumEpoch.spectrum_epoch) return;
  if (header.payloadFormat !== PAYLOAD_FORMAT_SPEC_AVG_PEAK_U16 || size < 2 || !Number.isInteger(size)) return;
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
    canvas.height = waterfallRows;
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
  if (history.length > waterfallRows) {
    history.pop();
    paintedWith.pop();
  }
  rowsDrawn++;
  canvas.dataset.rows = String(rowsDrawn);
  lineStale = true;
}

interface UsageSample {
  atMs: number;
  epoch: number;
  inputSamples: number;
  samplesUsed: number;
  rows: number;
}

/* Counter readings of the current spectrum epoch over the last few seconds, oldest first */
let usage: UsageSample[] = [];
let usageFrom: SpectrumStatus | null = null;

/* Keeps one reading of the spectrum counters; readings repeated during a switch are not taken */
function sampleUsage(spectrum: SpectrumStatus, switching: boolean): void {
  if (spectrum === usageFrom) return;
  usageFrom = spectrum;
  if (switching || spectrum.state !== 'RUNNING') return;
  const now = performance.now();
  usage = usage.filter((sample) => sample.epoch === spectrum.spectrum_epoch && now - sample.atMs <= USAGE_WINDOW_MS);
  usage.push({
    atMs: now,
    epoch: spectrum.spectrum_epoch,
    inputSamples: spectrum.counters.input_samples,
    samplesUsed: spectrum.counters.samples_used,
    rows: spectrum.counters.output_frames,
  });
}

/*
 * The share of samples used and the rows per second over the kept readings, timed by the input sample count,
 * not the browser's clock; null until they span long enough
 */
function measuredUsage(sampleRate: number): { share: number; rowsPerSecond: number } | null {
  const first = usage[0];
  const last = usage[usage.length - 1];
  const input = last && first ? last.inputSamples - first.inputSamples : 0;
  if (!first || !last || sampleRate <= 0 || input < USAGE_SPAN_MIN_S * sampleRate) return null;
  return {
    share: (last.samplesUsed - first.samplesUsed) / input,
    rowsPerSecond: ((last.rows - first.rows) * sampleRate) / input,
  };
}

function formatShare(share: number): string {
  return share >= 0.9995 ? '100 %' : `${(share * 100).toFixed(share < 0.1 ? 2 : 1)} %`;
}

/* Builds the spectrum card and returns it with its redraw function; a click on the plot tunes as given */
export function spectrumView(given: SpectrumTuning): { panel: HTMLElement; update(): void } {
  tuning = given;
  const { panel, content } = card('Spectrum', 'spectrum');
  const tool = (label: string, control: HTMLElement, className = '') => {
    const caption = el('label', 'tool-label', label);
    if (control.id) caption.htmlFor = control.id;
    return el('div', `tool ${className}`.trim(), caption, control);
  };
  const settingSelect = (id: string, title: string) => {
    const select = el('select');
    select.id = id;
    return { select, row: tool(title, select) };
  };
  const fftSize = settingSelect('spectrum-fft-size', 'FFT size');
  const rowTime = settingSelect('spectrum-row-time', 'Row time');
  const averaging = el('span', 'value');
  averaging.id = 'spectrum-averaging';
  const used = el('span', 'value');
  used.id = 'spectrum-usage';
  const settingResult = el('p', 'result');
  const settings = el(
    'div',
    'toolbar spectrum-settings',
    fftSize.row,
    rowTime.row,
    el('div', 'stats', el('span', 'stat', el('span', 'stat-label', 'Averaging '), averaging), el('span', 'stat', el('span', 'stat-label', 'Signal used '), used)),
  );
  const stateLine = el('p', 'summary');
  stateLine.id = 'spectrum-state';
  const readout = el('p', 'summary');
  readout.id = 'spectrum-readout';
  const cursor = el('p', 'hint');
  cursor.id = 'spectrum-pointer';
  const line = el('canvas', 'spectrum-line');
  const waterfall = el('canvas', 'waterfall');
  waterfall.width = 1024;
  waterfall.height = waterfallRows;
  waterfall.dataset.rows = '0';
  waterfall.dataset.stale = '0';
  const marker = el('div', 'spectrum-marker');
  marker.hidden = true;
  const tunedLabel = el('span', 'tuned-label');
  const tunedMarker = el('div', 'tuned-marker', tunedLabel);
  tunedMarker.hidden = true;
  const plot = el('div', 'spectrum-plot', line, waterfall, marker, tunedMarker);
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
  weakest.title = 'Level of the weakest color, dBFS';
  weakest.setAttribute('aria-label', 'Weakest color at, dBFS');
  strongest.title = 'Level of the strongest color, dBFS';
  strongest.setAttribute('aria-label', 'Strongest color at, dBFS');
  const scale = el('div', 'waterfall-scale');
  scale.style.background = `linear-gradient(to right, ${RAMP_STOPS.map((stop) => `rgb(${stop.join(',')})`).join(', ')})`;
  const rangeError = el('span', 'field-error');
  const follow = el('input');
  follow.id = 'waterfall-auto';
  follow.type = 'checkbox';
  const followLabel = el('label', 'check', follow, 'Follow the noise floor');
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
  const range = el(
    'div',
    'toolbar waterfall-range',
    tool('Waterfall shows', sourceSelect),
    tool('Colors, dBFS', el('div', 'color-range', weakest, scale, strongest), 'colors'),
    followLabel,
  );
  const caption = el(
    'p',
    'hint',
    'Line: the thick trace is the average power of the FFTs in a row, the thin one the largest power any of them saw, so a short burst shows in the peak at its full level. ' +
      'Waterfall: the newest row is at the top, one row per pixel of its height. A level outside the color range takes the color of the nearer end. ' +
      'While the range follows the noise floor, the weakest color sits at the middle level of the rows and the span between the two ends is kept.',
  );
  const settingsCaption = el(
    'p',
    'hint',
    'The service chooses how many FFTs go into each row: enough to keep the spectrum busy for the whole row time, so it uses as much of the signal as it can. ' +
      'The count is a power of two, so a row can take up to twice the time chosen. Each change starts a new spectrum epoch and clears the picture.',
  );
  const readouts = el('div', 'readouts', readout, cursor);
  const help = el('details', 'help', el('summary', '', 'How to read this view'), settingsCaption, caption);
  content.append(stateLine, settings, settingResult, plot, readouts, range, rangeError, help);
  view = { panel, plot, line, waterfall, readout, cursor };

  let busy = false;
  let fftOptionsFor = '';
  let rowOptionsFor = '';

  const applySetting = async () => {
    if (busy) return;
    busy = true;
    setText(settingResult, '');
    settingResult.className = 'result';
    changed();
    try {
      const reply = await putSpectrum({
        fft_log2: Number(fftSize.select.value),
        row_period_us: Number(rowTime.select.value),
        avg_auto: true,
      });
      if (state.status) state.status.spectrum = reply;
    } catch (error) {
      setText(settingResult, `Not changed: ${error instanceof ApiError ? error.message : String(error)}.`);
      settingResult.className = 'result error';
    } finally {
      busy = false;
      changed();
    }
  };
  fftSize.select.addEventListener('change', () => void applySetting());
  rowTime.select.addEventListener('change', () => void applySetting());

  /* Fills the two lists from the schema and the radio's sample rate, keeping the value in use listed */
  const fillOptions = (spectrum: SpectrumStatus, sampleRate: number) => {
    const schema = state.spectrumSchema?.parameters ?? [];
    const fft = schema.find((parameter) => parameter.name === 'fft_log2');
    const fftNow = Number(spectrum.parameters.fft_log2);
    const fftLow = Math.min(fft?.min ?? fftNow, fftNow);
    const fftHigh = Math.max(fft?.max ?? fftNow, fftNow);
    const fftKey = `${fftLow}:${fftHigh}:${sampleRate}`;
    if (fftKey !== fftOptionsFor) {
      fftOptionsFor = fftKey;
      fftSize.select.replaceChildren();
      for (let log2 = fftLow; log2 <= fftHigh; log2++) {
        const points = 2 ** log2;
        const bins = sampleRate > 0 ? `, ${formatHz(Math.round(sampleRate / points))} bins` : '';
        fftSize.select.append(new Option(`${points} points${bins}`, String(log2)));
      }
    }
    const period = schema.find((parameter) => parameter.name === 'row_period_us');
    const periodNow = Number(spectrum.parameters.row_period_us);
    const periods = ROW_TIMES_MS.map((ms) => ms * 1000).filter(
      (us) => us >= (period?.min ?? 0) && us <= (period?.max ?? Infinity),
    );
    if (!periods.includes(periodNow)) periods.push(periodNow);
    periods.sort((a, b) => a - b);
    const rowKey = periods.join(',');
    if (rowKey !== rowOptionsFor) {
      rowOptionsFor = rowKey;
      rowTime.select.replaceChildren(...periods.map((us) => new Option(`${trimmed(us / 1000, 3)} ms`, String(us))));
    }
  };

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

  /* The position across the plot area of a pointer at this x, 0 at the left edge and 1 at the right; null outside */
  const fractionAt = (clientX: number): number | null => {
    const bounds = line.getBoundingClientRect();
    const fraction = (clientX - bounds.left - MARGIN.left) / (bounds.width - MARGIN.left - MARGIN.right);
    return fraction >= 0 && fraction < 1 ? fraction : null;
  };
  plot.addEventListener('pointermove', (event) => {
    hoverFraction = fractionAt(event.clientX);
    marker.hidden = hoverFraction === null;
    marker.style.left = `${event.clientX - plot.getBoundingClientRect().left}px`;
    changed();
  });
  plot.addEventListener('pointerleave', () => {
    hoverFraction = null;
    marker.hidden = true;
    changed();
  });
  plot.addEventListener('click', (event) => {
    const fraction = fractionAt(event.clientX);
    const hz = fraction === null ? null : frequencyAt(fraction);
    if (hz !== null) tuning?.pick(hz)?.run();
  });
  const resized = new ResizeObserver(() => {
    fitWaterfall();
    lineStale = true;
    changed();
  });
  resized.observe(plot);
  resized.observe(waterfall);

  const update = () => {
    const status = state.status;
    const shown = status !== null;
    if (panel.hidden === shown) {
      panel.hidden = !shown;
      lineStale = true;
    }
    if (!status) return;
    const spectrum = status.spectrum;
    const available = spectrum.state !== 'FAILED';
    settings.hidden = plot.hidden = range.hidden = readouts.hidden = help.hidden = !available;
    if (!available) {
      setText(stateLine, `The spectrum is not available: ${spectrum.error ?? 'no reason given'}.`);
      return;
    }
    const end = state.spectrumEnd;
    setText(
      stateLine,
      spectrum.state === 'RUNNING'
        ? ''
        : `The spectrum is stopped${end ? ` (${end.reason.replace('_', ' ')})` : ''}. Its settings are kept for the next start.`,
    );
    stateLine.hidden = spectrum.state === 'RUNNING';

    sampleUsage(spectrum, status.dfx.state === 'SWITCHING');
    fillOptions(spectrum, status.radio.sample_rate_sps);
    if (!busy) {
      fftSize.select.value = String(spectrum.parameters.fft_log2);
      rowTime.select.value = String(spectrum.parameters.row_period_us);
    }
    fftSize.select.disabled = rowTime.select.disabled = busy;
    // avg_count 0 means the module takes 2^avg_log2 FFTs per row
    const count = Number(spectrum.parameters.avg_count ?? 0) || 2 ** Number(spectrum.parameters.avg_log2);
    setText(
      averaging,
      spectrum.parameters.avg_auto === false
        ? `${count} FFTs per row, fixed through the API; a change here makes it automatic again`
        : `automatic: ${count} FFTs per row`,
    );
    const measured = spectrum.state === 'RUNNING' ? measuredUsage(state.spectrumEpoch?.sample_rate_sps ?? status.radio.sample_rate_sps) : null;
    setText(
      used,
      measured === null
        ? spectrum.state === 'RUNNING'
          ? 'measuring'
          : 'none while stopped'
        : `${formatShare(measured.share)} of the samples; a row every ${trimmed(1000 / Math.max(measured.rowsPerSecond, 1e-3), 1)} ms, ` +
            `${trimmed(measured.rowsPerSecond, 1)} per second`,
    );
    if (busy) setText(settingResult, 'Applying: the spectrum restarts with the new setting.');
    else if (settingResult.className !== 'result error') setText(settingResult, '');

    if (lineStale) {
      lineStale = false;
      drawLine();
    }
    drawReadout();

    const tunedHz = tuning?.tuned() ?? null;
    const epoch = state.spectrumEpoch;
    const at = tunedHz !== null && epoch ? (tunedHz - epoch.center_frequency_hz) / epoch.sample_rate_sps + 0.5 : null;
    tunedMarker.hidden = at === null || at < 0 || at > 1;
    if (at !== null && tunedHz !== null && !tunedMarker.hidden) {
      tunedMarker.style.left = `${MARGIN.left + at * (line.clientWidth - MARGIN.left - MARGIN.right)}px`;
      tunedMarker.classList.toggle('flip', at > LABEL_FLIP_FRACTION);
      setText(tunedLabel, formatMhz(tunedHz));
    }
  };
  panel.hidden = true;
  return { panel, update };
}
