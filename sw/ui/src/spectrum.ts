/*
 * The spectrum card: the static spectrum's settings, how much of the signal it uses, its newest row as two
 * lines, average and peak, and a waterfall of the rows before it, on a frequency axis from the spectrum epoch
 * The waterfall shows the average or the peak; that choice and the span of its color range, which is fitted to
 * the noise floor or typed on the page, are kept in the browser
 * A third line can hold the highest level seen; the picture can be paused, and saved as a PNG file
 */
import { ApiError, putSpectrum } from './api';
import { card, el, fileNameFrom, fileNameRow, openForm, saveBlob, setReading, setText } from './dom';
import { fileTime, formatHz, formatUnixTime, tidyHz, trimmed } from './format';
import { changed, state } from './state';
import type { FrameHeader, SpectrumEpochEvent, SpectrumStatus } from './types';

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
const TUNED_LABEL_WIDTH = 72;
// channels from one label to the next, the first that leaves room between labels; 5 and 10 are 1 and 2 MHz in the FM band
const CHANNELS_PER_LABEL = [1, 5, 10, 25];
const CHANNEL_MARK_HEIGHT = 4;
const NO_READING = '-';
// a channel is labelled once its average is this far over the noise floor, and until it falls below the second level
const STATION_SHOWN_DB = 12;
const STATION_HIDDEN_DB = 8;
// the part of a channel its level is taken from, leaving out the neighbors' edges
const STATION_CORE_HZ = 75000;
const STATION_SMOOTHING_MS = 1500;
const STATION_LABELS_MS = 1000;
const LABEL_GAP = 8;
const COLOR_RANGE_DEFAULT = { min: -90, max: -40 };
const COLOR_RANGE_SPAN_MIN = 1;
// time spent per animation frame on repainting kept rows after the color range changed
const REPAINT_BUDGET_MS = 6;
const COLOR_RANGE_STORAGE_KEY = 'plutosky.waterfall.range';
const SOURCE_STORAGE_KEY = 'plutosky.waterfall.source';
const MARGIN = { left: 46, right: 10, top: 8, bottom: 22 };
const FREQUENCY_TICKS_WANTED = 8;
// a saved picture's own rows: the heading and the key over the plot, the color scale under it
const PICTURE_HEAD = 52;
const PICTURE_FOOT = 30;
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
  strongest: Readout;
  pointer: Readout;
}

/* One reading above the plot: its label, the frequency in large type and the level under it */
interface Readout {
  block: HTMLElement;
  label: HTMLElement;
  frequency: HTMLElement;
  level: HTMLElement;
}

type Source = 'average' | 'peak';

/* One spectrum row in dBFS and display order, lowest frequency first */
type Row = Record<Source, Float32Array>;

/* What the plot shows: the rows of one spectrum epoch and what was found in them */
interface Picture {
  /* the epoch and the decoder's band at a pause; what arrives is under the current ones */
  epoch: SpectrumEpochEvent | null;
  band: FrequencyBand | null;
  /* the rows the waterfall has room for, newest first, kept so that a new color range or source can repaint them */
  history: Row[];
  /* all the rows that came in the epoch, and when the newest did */
  rows: number;
  at: Date;
  /* the highest peak of each bin since the hold began, and the center, rate and size it is for */
  hold: { axis: string; levels: Float32Array } | null;
  /* the received stations, strongest first, renewed at most once a second */
  stations: { hz: number; peak: number }[];
}

/* A band and the channels in it: the first one's frequency and the spacing between them */
export interface FrequencyBand {
  lowHz: number;
  highHz: number;
  firstChannelHz: number;
  channelStepHz: number;
}

/* What a click on the plot does at one frequency: its text for the pointer line, and the action */
export interface PickAction {
  text: string;
  run(): void;
}

/*
 * What the plot needs from the decoder and the radio: the band to show with its channel grid, null for all that is received,
 * the frequency tuned to, marked, and what a click does
 */
export interface SpectrumTuning {
  band(): FrequencyBand | null;
  tuned(): number | null;
  pick(hz: number): PickAction | null;
}

let view: View | null = null;
/* what arrives, and what is shown: the same object, or a copy from the moment of a pause */
let live = emptyPicture();
let shown = live;
let holding = false;
/* the bins the waterfall was last laid out for, end exclusive */
let laidOut = { first: 0, end: 0 };
/* the smoothed level over the floor and peak of each channel in the band, by channel number */
let channels: { overFloor: number; peak: number }[] = [];
let channelsAtMs = 0;
let stationsAtMs = 0;
/* what the waterfall shows; the line always shows both */
let source: Source = 'peak';
/* for each row shown, the number of the color range it was last painted with */
let paintedWith: number[] = [];
let rangeNumber = 0;
let repaintQueued = false;
let colorRange = { ...COLOR_RANGE_DEFAULT };
/* true until the next row, which moves the weakest color to the noise floor and keeps the span between the ends */
let fitPending = true;
let rangeSpan = COLOR_RANGE_DEFAULT.max - COLOR_RANGE_DEFAULT.min;
let showColorRange: () => void = () => {};
let lineStale = true;
let hoverFraction: number | null = null;
let tuning: SpectrumTuning | null = null;
let waterfallRows = WATERFALL_ROWS;
const ramp = buildRamp();

/* A picture with no rows; the hold is carried over, as the next epoch may have the same axis */
function emptyPicture(hold: Picture['hold'] = null): Picture {
  return { epoch: null, band: null, history: [], rows: 0, at: new Date(), hold, stations: [] };
}

const paused = () => shown !== live;

/* The spectrum epoch of the picture shown; null when there is none */
const shownEpoch = () => (paused() ? shown.epoch : state.spectrumEpoch);

/* The band the picture is limited to; null for all that is received */
const shownBand = () => (paused() ? shown.band : (tuning?.band() ?? null));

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

/* The bins of a row that are shown, end exclusive: those in the decoder's band, or all when none of it is received */
function shownBins(size: number, epoch = shownEpoch(), band = shownBand()): { first: number; end: number } {
  if (!epoch || !band) return { first: 0, end: size };
  const binOf = (hz: number) => ((hz - epoch.center_frequency_hz) / epoch.sample_rate_sps + 0.5) * size;
  const first = Math.max(0, Math.floor(binOf(band.lowHz)));
  const end = Math.min(size, Math.ceil(binOf(band.highHz)));
  return end - first >= 2 ? { first, end } : { first: 0, end: size };
}

/* The frequencies at the left and right edges of the plot; null while there is no spectrum */
function shownSpan(): { low: number; high: number } | null {
  const epoch = shownEpoch();
  if (!epoch) return null;
  const size = shown.history[0]?.average.length ?? 2 ** Number(state.status?.spectrum.parameters.fft_log2 ?? 10);
  const { first, end } = shownBins(size);
  const hzAt = (bin: number) => epoch.center_frequency_hz + (bin / size - 0.5) * epoch.sample_rate_sps;
  return { low: hzAt(first), high: hzAt(end) };
}

/* Frequency of a position across the plot, 0 at the left edge and 1 at the right */
function frequencyAt(fraction: number): number | null {
  const span = shownSpan();
  return span ? span.low + fraction * (span.high - span.low) : null;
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

/* Smooths the level of every channel with the newest row and renews the list of stations received */
function trackStations(): void {
  const epoch = state.spectrumEpoch;
  const band = tuning?.band() ?? null;
  const newest = live.history[0];
  if (!band || !epoch || !newest) {
    channels = [];
    live.stations = [];
    return;
  }
  const now = performance.now();
  const size = newest.average.length;
  const { first, end } = shownBins(size, epoch, band);
  const floor = newest.average.slice(first, end).sort()[(end - first) >> 1]!;
  const binOf = (hz: number) => ((hz - epoch.center_frequency_hz) / epoch.sample_rate_sps + 0.5) * size;
  const count = Math.floor((band.highHz - band.firstChannelHz) / band.channelStepHz) + 1;
  const weight = 1 - Math.exp((channelsAtMs - now) / STATION_SMOOTHING_MS);
  channelsAtMs = now;
  for (let index = 0; index < count; index++) {
    const hz = band.firstChannelHz + index * band.channelStepHz;
    const from = Math.floor(binOf(hz - STATION_CORE_HZ));
    const to = Math.ceil(binOf(hz + STATION_CORE_HZ));
    let level = -Infinity;
    let peak = -Infinity;
    if (from >= first && to <= end) {
      for (let bin = from; bin < to; bin++) {
        level = Math.max(level, newest.average[bin]!);
        peak = Math.max(peak, newest.peak[bin]!);
      }
    }
    const before = channels[index];
    channels[index] =
      before && Number.isFinite(before.peak) && Number.isFinite(peak)
        ? { overFloor: before.overFloor + weight * (level - floor - before.overFloor), peak: before.peak + weight * (peak - before.peak) }
        : { overFloor: level - floor, peak };
  }
  if (now - stationsAtMs < STATION_LABELS_MS) return;
  stationsAtMs = now;
  const listed = new Set(live.stations.map((station) => station.hz));
  live.stations = channels
    .map((channel, index) => ({ ...channel, index, hz: band.firstChannelHz + index * band.channelStepHz }))
    .filter(({ overFloor, index, hz }) => {
      // the sidebands of a strong station fill the channels beside it
      const beside = Math.max(channels[index - 1]?.overFloor ?? -Infinity, channels[index + 1]?.overFloor ?? -Infinity);
      return overFloor >= (listed.has(hz) ? STATION_HIDDEN_DB : STATION_SHOWN_DB) && overFloor > beside;
    })
    .sort((a, b) => b.peak - a.peak)
    .map(({ hz, peak }) => ({ hz, peak }));
}

/* The stations received now, also while the picture is paused; empty while no band is shown */
export function receivedStations(): number[] {
  return live.stations.map(({ hz }) => hz);
}

/* Where the tuned frequency is across the plot, 0 to 1; null when there is none or it is not shown */
function tunedAt(): number | null {
  const tuned = tuning?.tuned() ?? null;
  const span = shownSpan();
  const at = tuned !== null && span ? (tuned - span.low) / (span.high - span.low) : null;
  return at !== null && at >= 0 && at <= 1 ? at : null;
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
    const band = shownBand();
    const xOf = (hz: number) => Math.round(MARGIN.left + ((hz - low) / (high - low)) * plotWidth) + 0.5;
    let step = tickStep(high - low);
    let origin = 0;
    if (band) {
      // a mark at every channel, and a label at as many as there is room for
      const room = context.measureText('100.1').width + LABEL_GAP;
      const channelWidth = (band.channelStepHz / (high - low)) * plotWidth;
      const every = CHANNELS_PER_LABEL.find((count) => count * channelWidth >= room) ?? CHANNELS_PER_LABEL.at(-1)!;
      step = every * band.channelStepHz;
      origin = band.firstChannelHz;
      const firstShown = origin + Math.ceil((low - origin) / band.channelStepHz) * band.channelStepHz;
      context.beginPath();
      for (let channel = firstShown; channel <= high; channel += band.channelStepHz) {
        context.moveTo(xOf(channel), MARGIN.top + plotHeight);
        context.lineTo(xOf(channel), MARGIN.top + plotHeight + CHANNEL_MARK_HEIGHT);
      }
      context.strokeStyle = color('--muted');
      context.stroke();
      context.strokeStyle = color('--line');
    }
    context.textAlign = 'center';
    context.textBaseline = 'top';
    const labels: string[] = [];
    for (let tick = origin + Math.ceil((low - origin) / step) * step; tick <= high; tick += step) {
      const x = xOf(tick);
      context.beginPath();
      context.moveTo(x, MARGIN.top);
      context.lineTo(x, MARGIN.top + plotHeight);
      context.stroke();
      labels.push(trimmed(tick / 1e6, 4));
      context.fillText(labels.at(-1)!, x, MARGIN.top + plotHeight + 6);
    }
    canvas.dataset.labels = labels.join(' ');
  }

  const trace = (all: Float32Array, stroke: string, lineWidth: number) => {
    const { first, end: last } = shownBins(all.length);
    const levels = all.subarray(first, last);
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
  const newest = shown.history[0];
  if (newest) {
    // the average last, so it stays readable where the lines meet
    if (shown.hold) trace(shown.hold.levels, color('--hold'), 1);
    trace(newest.peak, color('--peak'), 1);
    trace(newest.average, color('--accent'), 2);
  }
  canvas.dataset.hold = String(newest !== undefined && shown.hold !== null);

  // the strongest stations first; one with no room beside those is left out, and the tuned one has its own mark
  const placed: { x: number; text: string }[] = [];
  if (low !== null && high !== null) {
    const tuned = tuning?.tuned() ?? null;
    const room = context.measureText('100.1').width + LABEL_GAP / 2;
    const tunedX = tuned === null ? null : MARGIN.left + ((tuned - low) / (high - low)) * plotWidth;
    context.textAlign = 'center';
    context.textBaseline = 'bottom';
    context.lineWidth = 3;
    context.strokeStyle = color('--surface');
    context.fillStyle = color('--text');
    for (const station of shown.stations) {
      const x = MARGIN.left + ((station.hz - low) / (high - low)) * plotWidth;
      if (station.hz === tuned || placed.some((other) => Math.abs(other.x - x) < room)) continue;
      const text = trimmed(station.hz / 1e6, 1);
      // the tuned station's label is at the top of the plot, on the side with room
      const besideMark = tunedX === null ? Infinity : (x - tunedX) * (tunedX > MARGIN.left + LABEL_FLIP_FRACTION * plotWidth ? -1 : 1);
      const top = besideMark > -room && besideMark < TUNED_LABEL_WIDTH + room / 2 ? MARGIN.top + 30 : MARGIN.top + 12;
      const y = Math.max(top, yOf(station.peak) - 5);
      context.strokeText(text, x, y);
      context.fillText(text, x, y);
      placed.push({ x, text });
    }
  }
  canvas.dataset.stations = placed.map(({ text }) => text).join(' ');
}

function buildReadout(id: string, title: string): Readout {
  const label = el('span', 'readout-label', title);
  const frequency = el('span', 'readout-frequency', NO_READING);
  const level = el('span', 'readout-level');
  const block = el('div', 'readout', label, frequency, level);
  block.id = id;
  return { block, label, frequency, level };
}

/* Shows a reading; one of another subject, such as another bin, is shown at once */
function showReadout(target: Readout, title: string, frequency: string, level: string, subject = ''): void {
  setText(target.label, title);
  setReading(target.frequency, frequency, subject);
  setReading(target.level, level, subject);
}

/* The frequency of the channel nearest to this one, or the frequency itself while no band is shown */
function nearestChannel(hz: number): number {
  const band = shownBand();
  if (!band) return hz;
  return band.firstChannelHz + Math.round((hz - band.firstChannelHz) / band.channelStepHz) * band.channelStepHz;
}

function drawReadout(): void {
  if (!view) return;
  const epoch = shownEpoch();
  const newest = shown.history[0];
  if (!newest || !epoch) {
    showReadout(view.strongest, 'Strongest', NO_READING, '');
    showReadout(view.pointer, 'Pointer', NO_READING, '');
    return;
  }
  const { average, peak } = newest;
  const { first, end } = shownBins(peak.length);
  let strongest = first;
  for (let bin = first + 1; bin < end; bin++) if (peak[bin]! > peak[strongest]!) strongest = bin;
  const binHz = epoch.sample_rate_sps / average.length;
  const frequencyOf = (bin: number) => epoch.center_frequency_hz + (bin - average.length / 2) * binHz;
  showReadout(view.strongest, 'Strongest', formatMhz(nearestChannel(frequencyOf(strongest))), `${peak[strongest]!.toFixed(0)} dBFS`);
  const action = hoverFraction === null ? null : (tuning?.pick(frequencyAt(hoverFraction)!) ?? null);
  view.plot.classList.toggle('pickable', action !== null);
  if (hoverFraction === null) {
    showReadout(view.pointer, 'Pointer', NO_READING, '');
  } else {
    const bin = Math.min(end - 1, first + Math.floor(hoverFraction * (end - first)));
    const held = shown.hold ? `max ${shown.hold.levels[bin]!.toFixed(0)}, ` : '';
    const level = `${held}peak ${peak[bin]!.toFixed(0)}, average ${average[bin]!.toFixed(0)} dBFS`;
    showReadout(view.pointer, action?.text ?? 'Pointer', formatMhz(frequencyOf(bin)), level, String(bin));
  }
}

/* Gives the waterfall one row per pixel of its height, keeping the newest rows that still fit */
function fitWaterfall(): void {
  if (!view) return;
  const height = Math.round(view.waterfall.clientHeight);
  if (height === 0) return;
  const rows = Math.min(WATERFALL_ROWS_MAX, Math.max(WATERFALL_ROWS_MIN, height));
  if (rows === waterfallRows) return;
  waterfallRows = rows;
  shown.history.splice(rows);
  paintedWith = paintedWith.slice(0, rows);
  // a new height clears the canvas: without the copy it is blank until the next frame
  const canvas = view.waterfall;
  const kept = el('canvas');
  kept.width = canvas.width;
  kept.height = canvas.height;
  kept.getContext('2d')!.drawImage(canvas, 0, 0);
  canvas.height = rows;
  canvas.getContext('2d')!.drawImage(kept, 0, 0);
}

/* Gives the waterfall one column per shown bin; when those change the kept rows are repainted and the colors fitted */
function layOutBins(): void {
  const newest = shown.history[0];
  if (!view || !newest || !shownEpoch()) return;
  const { first, end } = shownBins(newest.average.length);
  const canvas = view.waterfall;
  if (first === laidOut.first && end === laidOut.end && canvas.width === end - first) return;
  laidOut = { first, end };
  // a new width clears the canvas
  canvas.width = end - first;
  repaintAll();
  lineStale = true;
  fitPending = true;
}

/* Paints the shown bins of one row into the waterfall at the given line, with the current color range */
function paintRow(context: CanvasRenderingContext2D, all: Float32Array, y: number): void {
  const levels = all.subarray(laidOut.first, laidOut.end);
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
  for (let y = 0; y < shown.history.length; y++) {
    if (paintedWith[y] === rangeNumber) continue;
    if (inTime) {
      paintRow(context, shown.history[y]![source], y);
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

/* Starts painting every row shown again */
function repaintAll(): void {
  paintedWith = shown.history.map(() => -1);
  if (!view) return;
  view.waterfall.dataset.stale = String(shown.history.length);
  if (shown.history.length > 0) queueRepaint();
}

/* Takes a new color range and starts repainting the rows already shown; false when the range is not usable */
function setColorRange(min: number, max: number): boolean {
  if (!Number.isFinite(min) || !Number.isFinite(max) || min < DB_MIN || max > DB_MAX || max - min < COLOR_RANGE_SPAN_MIN) {
    return false;
  }
  colorRange = { min, max };
  rangeNumber++;
  repaintAll();
  return true;
}

/*
 * Moves the color range to start at the noise floor, taken as the middle level of the newest row's shown bins
 * The range keeps its span, cut short where it would pass the top of the scale; with no row yet the next one is used
 */
function fitToFloor(): void {
  const levels = shown.history[0]?.[source];
  fitPending = levels === undefined;
  if (!levels) return;
  const { first, end } = shownBins(levels.length);
  const median = levels.slice(first, end).sort()[(end - first) >> 1]!;
  const min = Math.min(DB_MAX - COLOR_RANGE_SPAN_MIN, Math.max(DB_MIN, Math.round(median)));
  if (setColorRange(min, Math.min(DB_MAX, min + rangeSpan))) showColorRange();
}

/* Shows the average or the peak in the waterfall, repainting the rows already shown */
function setSource(next: Source): void {
  source = next;
  rangeNumber++;
  if (view) view.waterfall.dataset.source = source;
  repaintAll();
}

/* Shows what arrives, after a pause or for a new epoch, from the rows kept of it so far */
function showLive(): void {
  shown = live;
  lineStale = true;
  if (!view) return;
  const canvas = view.waterfall;
  const kept = live.history.length;
  // the rows above are painted over one by one, so the picture does not go blank in between
  canvas.getContext('2d')!.clearRect(0, kept, canvas.width, canvas.height - kept);
  canvas.dataset.rows = String(live.rows);
  repaintAll();
  layOutBins();
}

/* Keeps the picture as it is while rows go on arriving */
function pause(): void {
  const { hold } = live;
  shown = { ...live, epoch: state.spectrumEpoch, band: shownBand(), history: live.history.slice(), hold: hold && { ...hold, levels: hold.levels.slice() } };
}

/* Starts the plot and the waterfall again, for a new spectrum epoch; a paused picture stays until it is resumed */
export function resetSpectrum(): void {
  const wasPaused = paused();
  live = emptyPicture(live.hold);
  fitPending = true;
  channels = [];
  stationsAtMs = 0;
  if (!wasPaused) showLive();
}

/* Raises the held levels to a row's peak, starting again when its center, rate or size is another */
function holdPeak(epoch: SpectrumEpochEvent, peak: Float32Array): void {
  const axis = `${epoch.center_frequency_hz}:${epoch.sample_rate_sps}:${peak.length}`;
  if (live.hold?.axis !== axis) {
    live.hold = { axis, levels: peak.slice() };
    return;
  }
  const { levels } = live.hold;
  for (let bin = 0; bin < levels.length; bin++) if (peak[bin]! > levels[bin]!) levels[bin] = peak[bin]!;
}

/*
 * Takes one spectrum row: the new lines and one more waterfall row, kept but not shown while paused
 * A row from another epoch is dropped
 */
export function addSpectrumRow(header: FrameHeader, payload: DataView): void {
  const size = payload.byteLength / 4;
  if (!view || state.spectrumEpoch === null || header.epoch !== state.spectrumEpoch.spectrum_epoch) return;
  if (header.payloadFormat !== PAYLOAD_FORMAT_SPEC_AVG_PEAK_U16 || size < 2 || !Number.isInteger(size)) return;
  if (live.history[0] && live.history[0].average.length !== size) resetSpectrum();
  const row: Row = { average: new Float32Array(size), peak: new Float32Array(size) };
  // N average values, then N peak values; each half starts at the center frequency, so its upper half holds
  // the frequencies below the center
  for (let bin = 0; bin < size; bin++) {
    const offset = ((bin + size / 2) % size) * 2;
    row.average[bin] = (payload.getUint16(offset, true) - FULL_SCALE_VALUE) * DB_PER_STEP;
    row.peak[bin] = (payload.getUint16(2 * size + offset, true) - FULL_SCALE_VALUE) * DB_PER_STEP;
  }
  live.history.unshift(row);
  live.history.splice(waterfallRows);
  live.rows++;
  live.at = new Date();
  if (holding) holdPeak(state.spectrumEpoch, row.peak);
  trackStations();
  if (paused()) return;

  // unpainted until the end of this function, so that a new layout or color range does not leave it out
  paintedWith.unshift(-1);
  paintedWith.splice(waterfallRows);
  const canvas = view.waterfall;
  if (canvas.height !== waterfallRows) canvas.height = waterfallRows;
  layOutBins();
  if (fitPending) fitToFloor();
  const context = canvas.getContext('2d')!;
  context.drawImage(canvas, 0, 1);
  paintRow(context, row[source], 0);
  paintedWith[0] = rangeNumber;
  canvas.dataset.rows = String(live.rows);
  lineStale = true;
}

/*
 * The plot as it is shown, on one canvas: a heading with the tuning and the time, a key, the lines, the waterfall
 * with the tuned frequency marked, and the color scale; null while there is nothing to show
 */
function composePicture(): HTMLCanvasElement | null {
  const epoch = shownEpoch();
  if (!view || !epoch || shown.history.length === 0) return null;
  const scale = window.devicePixelRatio || 1;
  const width = view.line.clientWidth;
  const waterfallHeight = view.waterfall.clientHeight;
  const plotWidth = width - MARGIN.left - MARGIN.right;
  const waterfallTop = PICTURE_HEAD + LINE_HEIGHT;
  const height = waterfallTop + waterfallHeight + PICTURE_FOOT;
  const canvas = el('canvas');
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  const context = canvas.getContext('2d')!;
  const style = getComputedStyle(view.line);
  const color = (name: string) => style.getPropertyValue(name).trim();
  const write = (text: string, x: number, y: number, align: CanvasTextAlign = 'left') => {
    context.textAlign = align;
    context.fillText(text, x, y);
  };
  context.setTransform(scale, 0, 0, scale, 0, 0);
  context.fillStyle = color('--surface');
  context.fillRect(0, 0, width, height);
  context.textBaseline = 'middle';

  const rate = formatHz(epoch.sample_rate_sps).replace('Hz', 'SPS');
  context.font = '600 14px system-ui, sans-serif';
  context.fillStyle = color('--text');
  write(`Center ${formatHz(tidyHz(epoch.center_frequency_hz))}, ${rate}`, MARGIN.left, 16);
  context.font = '12px system-ui, sans-serif';
  context.fillStyle = color('--muted');
  write(formatUnixTime(shown.at.getTime() / 1000), width - MARGIN.right, 16, 'right');
  let x = MARGIN.left;
  for (const [name, stroke] of [['Average', '--accent'], ['Peak', '--peak'], ...(shown.hold ? [['Max hold', '--hold']] : [])]) {
    context.fillStyle = color(stroke!);
    context.fillRect(x, 37, 16, 3);
    context.fillStyle = color('--muted');
    write(name!, x + 22, 39);
    x += 22 + context.measureText(name!).width + 18;
  }

  drawLine();
  context.drawImage(view.line, 0, PICTURE_HEAD, width, LINE_HEIGHT);
  context.fillStyle = `rgb(${RAMP_STOPS[0]!.join(',')})`;
  context.fillRect(MARGIN.left, waterfallTop, plotWidth, waterfallHeight);
  context.drawImage(view.waterfall, MARGIN.left, waterfallTop, plotWidth, waterfallHeight);

  const at = tunedAt();
  if (at !== null) {
    const markX = MARGIN.left + at * plotWidth;
    const text = formatMhz(tuning!.tuned()!);
    context.font = '600 11px system-ui, sans-serif';
    const labelWidth = context.measureText(text).width + 12;
    const labelX = at > LABEL_FLIP_FRACTION ? markX - labelWidth - 4 : markX + 4;
    context.fillStyle = color('--accent');
    context.fillRect(markX - 1, PICTURE_HEAD + MARGIN.top, 2, waterfallTop + waterfallHeight - PICTURE_HEAD - MARGIN.top);
    context.fillRect(labelX, PICTURE_HEAD + MARGIN.top, labelWidth, 17);
    context.fillStyle = color('--accent-text');
    write(text, labelX + 6, PICTURE_HEAD + MARGIN.top + 9);
  }

  const footY = height - PICTURE_FOOT / 2;
  context.font = '12px system-ui, sans-serif';
  context.fillStyle = color('--muted');
  const weakest = String(colorRange.min);
  write(weakest, MARGIN.left, footY);
  const from = MARGIN.left + context.measureText(weakest).width + 8;
  const gradient = context.createLinearGradient(from, 0, from + 200, 0);
  RAMP_STOPS.forEach((stop, index) => gradient.addColorStop(index / (RAMP_STOPS.length - 1), `rgb(${stop.join(',')})`));
  write(`${colorRange.max} dBFS`, from + 208, footY);
  context.fillStyle = gradient;
  context.fillRect(from, footY - 5, 200, 10);
  return canvas;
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

/* Builds the spectrum card and its diagnostics and returns them with their redraw function; a click on the plot tunes as given */
export function spectrumView(given: SpectrumTuning): { panel: HTMLElement; details: HTMLElement; update(): void } {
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
  const { panel: details, content: detailsContent } = card('Spectrum', 'spectrum-details');
  const detailCell = (id: string) => {
    const cell = el('td', 'value');
    cell.id = id;
    return cell;
  };
  const averaging = detailCell('spectrum-averaging');
  const used = detailCell('spectrum-usage');
  const rowRate = detailCell('spectrum-row-rate');
  detailsContent.append(
    el(
      'table',
      'values readings',
      el(
        'tbody',
        '',
        el('tr', '', el('th', '', 'Averaging'), averaging),
        el('tr', '', el('th', '', 'Signal used'), used),
        el('tr', '', el('th', '', 'Rows'), rowRate),
      ),
    ),
  );
  const settingResult = el('p', 'result');
  const strongestReadout = buildReadout('spectrum-readout', 'Strongest');
  const pointerReadout = buildReadout('spectrum-pointer', 'Pointer');
  const readouts = el('div', 'readouts', strongestReadout.block, pointerReadout.block);
  const toolButton = (id: string, label: string) => {
    const button = el('button', '', label);
    button.id = id;
    button.type = 'button';
    return button;
  };
  const hold = toolButton('spectrum-hold', 'Max hold');
  const clearHold = toolButton('spectrum-hold-clear', 'Clear');
  const pauseButton = toolButton('spectrum-pause', 'Pause');
  const save = toolButton('spectrum-save', 'Save picture');
  const settings = el(
    'div',
    'toolbar spectrum-settings',
    fftSize.row,
    rowTime.row,
    readouts,
  );
  const tools = el('div', 'tool-buttons', hold, clearHold, pauseButton, save);
  const title = panel.querySelector('h2')!;
  const head = el('div', 'card-head');
  title.replaceWith(head);
  head.append(title, tools);
  const stateLine = el('p', 'summary');
  stateLine.id = 'spectrum-state';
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
  weakest.setAttribute('aria-label', 'Weakest color at, dBFS');
  strongest.setAttribute('aria-label', 'Strongest color at, dBFS');
  const scale = el('div', 'waterfall-scale');
  scale.style.background = `linear-gradient(to right, ${RAMP_STOPS.map((stop) => `rgb(${stop.join(',')})`).join(', ')})`;
  const rangeError = el('span', 'field-error');
  const fit = el('button', '', 'Fit to noise floor');
  fit.id = 'waterfall-fit';
  fit.type = 'button';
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
    fit,
  );
  content.append(stateLine, settings, settingResult, plot, range, rangeError);
  view = { panel, plot, line, waterfall, strongest: strongestReadout, pointer: pointerReadout };

  let busy = false;
  let fftOptionsFor = '';
  let rowOptionsFor = '';

  hold.addEventListener('click', () => {
    holding = !holding;
    live.hold = null;
    lineStale = true;
    changed();
  });
  clearHold.addEventListener('click', () => {
    live.hold = null;
  });
  pauseButton.addEventListener('click', () => {
    if (paused()) showLive();
    else pause();
    changed();
  });
  const pictureName = fileNameRow();
  save.addEventListener('click', async () => {
    // drawn before the window opens: the picture is the one the user saw
    const picture = composePicture();
    const epoch = shownEpoch();
    if (!picture || !epoch) return;
    const center = formatHz(tidyHz(epoch.center_frequency_hz)).replace(' ', '');
    const general = `plutosky-${fileTime(shown.at)}-${center}-spectrum.png`;
    pictureName.input.value = '';
    if (!(await openForm('Save picture', [pictureName.row], 'Save'))) return;
    picture.toBlob((data) => {
      if (data) saveBlob(data, fileNameFrom(pictureName.input.value, general));
    });
  });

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
    const saved = JSON.parse(localStorage.getItem(COLOR_RANGE_STORAGE_KEY) ?? 'null') as { span?: number } | null;
    const span = saved?.span;
    if (typeof span === 'number' && span >= COLOR_RANGE_SPAN_MIN && span <= DB_MAX - DB_MIN) rangeSpan = span;
  } catch {
    // no storage, or nothing usable in it: the default span stays
  }
  const saveSpan = () => {
    try {
      localStorage.setItem(COLOR_RANGE_STORAGE_KEY, JSON.stringify({ span: rangeSpan }));
    } catch {
      // the span still applies to this page
    }
  };
  showColorRange = () => {
    weakest.value = String(colorRange.min);
    strongest.value = String(colorRange.max);
    setText(rangeError, '');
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
    fitToFloor();
    try {
      localStorage.setItem(SOURCE_STORAGE_KEY, source);
    } catch {
      // the choice still applies to this page
    }
  });
  fit.addEventListener('click', fitToFloor);
  const onRangeEdit = () => {
    const valid =
      weakest.value.trim() !== '' && strongest.value.trim() !== '' && setColorRange(Number(weakest.value), Number(strongest.value));
    setText(
      rangeError,
      valid ? '' : `Enter ${DB_MIN} to ${DB_MAX} dBFS, the lower level first.`,
    );
    if (valid) {
      fitPending = false;
      rangeSpan = colorRange.max - colorRange.min;
      saveSpan();
    }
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
    const known = status !== null;
    if (panel.hidden === known) {
      panel.hidden = !known;
      lineStale = true;
    }
    if (!status) return;
    const spectrum = status.spectrum;
    const available = spectrum.state !== 'FAILED';
    settings.hidden = tools.hidden = plot.hidden = range.hidden = readouts.hidden = details.hidden = !available;
    if (!available) {
      setText(stateLine, 'The spectrum is off.');
      return;
    }
    setText(stateLine, spectrum.state === 'RUNNING' ? '' : 'The spectrum is stopped.');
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
        ? `${count} FFTs per row, fixed through the API`
        : `automatic: ${count} FFTs per row`,
    );
    const measured = spectrum.state === 'RUNNING' ? measuredUsage(state.spectrumEpoch?.sample_rate_sps ?? status.radio.sample_rate_sps) : null;
    setText(pauseButton, paused() ? 'Resume' : 'Pause');
    pauseButton.classList.toggle('on', paused());
    hold.classList.toggle('on', holding);
    hold.setAttribute('aria-pressed', String(holding));
    clearHold.hidden = !holding;
    readouts.classList.toggle('with-hold', holding);
    // the picture shown is a copy while it is paused, which neither would change
    hold.disabled = clearHold.disabled = paused();
    save.disabled = shown.history.length === 0 || shownEpoch() === null;
    pauseButton.disabled = save.disabled && !paused();
    const unmeasured = spectrum.state === 'RUNNING' ? 'measuring' : 'none while stopped';
    setText(used, measured ? formatShare(measured.share) : unmeasured);
    setText(
      rowRate,
      measured
        ? `${trimmed(measured.rowsPerSecond, 1)} per second, every ${trimmed(1000 / Math.max(measured.rowsPerSecond, 1e-3), 1)} ms`
        : unmeasured,
    );
    if (busy) setText(settingResult, 'Applying.');
    else if (settingResult.className !== 'result error') setText(settingResult, '');

    layOutBins();
    if (lineStale) {
      lineStale = false;
      drawLine();
    }
    drawReadout();

    const at = tunedAt();
    tunedMarker.hidden = at === null;
    if (at !== null) {
      tunedMarker.style.left = `${MARGIN.left + at * (line.clientWidth - MARGIN.left - MARGIN.right)}px`;
      tunedMarker.classList.toggle('flip', at > LABEL_FLIP_FRACTION);
      setText(tunedLabel, formatMhz(tuning!.tuned()!));
    }
  };
  panel.hidden = true;
  return { panel, details, update };
}
