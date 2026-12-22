/*
 * Long run of the FM decoder and the spectrum view against the board (PRF-03): fm-v1 plays in headless
 * Chromium with the spectrum view open for the run, and the acceptance limits of requirements.md are checked
 * Usage: long-run.mjs --url <base-url> [--minutes <run>] [--station <Hz>] [--log <csv>]
 * Latency is measured at the start and the end: the spectrum's by gain steps, as ui-perf does, at the
 * default averaging and at 16 FFTs per row; the audio's by closing the squelch from the page
 * The module, the radio and the spectrum settings are put back before it ends
 */
import { mkdir, writeFile } from 'node:fs/promises';
import { dirname } from 'node:path';
import { parseArgs } from 'node:util';
import { chromium } from 'playwright-core';

const { values: options } = parseArgs({
  options: {
    url: { type: 'string' },
    minutes: { type: 'string', default: '60' },
    station: { type: 'string', default: '99900000' },
    log: { type: 'string' },
  },
});

const SAMPLE_EVERY_MS = 60000;
const AUDIO_LATENCY_EVERY_MS = 600000;
const AUDIO_READINGS = 10;
const QUEUE_DRAIN_MS = 500;
const GAIN_STEPS = 20;
const GAIN_DB = [60, 20];
const SETTLE_MS = 1500;
const SPECTRUM_DEFAULTS = { fft_log2: 10, avg_auto: true, row_period_us: 100000 };
const SPECTRUM_FIXED = { fft_log2: 10, avg_auto: false, avg_log2: 4, row_period_us: 100000 };
// acceptance limits, requirements.md
const LIMITS = {
  rowsDroppedShare: 0.001,
  underrunsPerHour: 1,
  spectrumMedianMs: 100,
  spectrumWorstMs: 250,
  audioMedianMs: 200,
  audioWorstMs: 250,
};
const LOSS_COUNTERS = ['overruns', 'dropped_frames', 'dma_errors', 'framing_errors'];

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const sorted = (values) => [...values].sort((a, b) => a - b);
const median = (values) => sorted(values)[Math.floor(values.length / 2)] ?? NaN;
const spread = (values) =>
  values.length ? `median ${median(values).toFixed(0)}, ${Math.min(...values).toFixed(0)} to ${Math.max(...values).toFixed(0)} ms` : 'none';

let failures = 0;
function check(description, passed, detail = '') {
  if (!passed) failures++;
  console.log(`${passed ? 'pass' : 'FAIL'}  ${description}${detail ? `: ${detail}` : ''}`);
}

/* Runs in the page before its own script: notes each spectrum row's median level, and resolves a wait for a level */
function instrument() {
  const HEADER_BYTES = 32;
  const isRow = (data) => typeof data !== 'string' && new DataView(data).getUint8(2) === 2;
  const perf = { level: null, waiting: null };
  window.perf = perf;
  const Native = window.WebSocket;
  window.WebSocket = class extends Native {
    constructor(...args) {
      super(...args);
      this.addEventListener('message', (message) => {
        if (!isRow(message.data)) return;
        const values = new Uint16Array(message.data.slice(HEADER_BYTES));
        const level = values.slice().sort()[values.length >> 1];
        const arrived = performance.now();
        perf.level = level;
        const waiting = perf.waiting;
        if (waiting && (waiting.below ? level < waiting.threshold : level > waiting.threshold)) {
          perf.waiting = null;
          requestAnimationFrame(() => waiting.resolve({ arrived, shown: performance.now() }));
        }
      });
    }
  };
}

async function request(base, method, path, body) {
  const reply = await fetch(`${base}${path}`, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await reply.text();
  if (!reply.ok) throw new Error(`${method} ${path} answered ${reply.status}: ${text}`);
  return text ? JSON.parse(text) : {};
}

async function settled(base) {
  for (let attempt = 0; attempt < 400; attempt++) {
    const status = await request(base, 'GET', '/api/v1/status');
    if (status.dfx.state !== 'SWITCHING') return status;
    await sleep(50);
  }
  throw new Error('the switch did not end');
}

/* Times gain steps from the page to the animation frame that shows a row at the new level; returns ms each */
async function spectrumLatency(page, base, parameters) {
  await request(base, 'PUT', '/api/v1/spectrum', { run: true, parameters });
  await sleep(SETTLE_MS);
  const levels = [];
  for (const gainDb of GAIN_DB) {
    await request(base, 'PUT', '/api/v1/radio', { gain_mode: 'manual', gain_db: gainDb });
    await sleep(SETTLE_MS);
    levels.push(await page.evaluate(() => window.perf.level));
  }
  const threshold = (levels[0] + levels[1]) / 2;
  const times = [];
  for (let step = 0; step < GAIN_STEPS; step++) {
    const gainDb = GAIN_DB[step % 2];
    const shown = await page.evaluate(
      async ({ gainDb, threshold, below }) => {
        const seen = new Promise((resolve) => {
          window.perf.waiting = { threshold, below, resolve };
        });
        const sent = performance.now();
        const reply = await fetch('/api/v1/radio', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ gain_mode: 'manual', gain_db: gainDb }),
        });
        if (!reply.ok) return null;
        const row = await Promise.race([seen, new Promise((resolve) => setTimeout(() => resolve(null), 3000))]);
        window.perf.waiting = null;
        return row && row.shown - sent;
      },
      { gainDb, threshold, below: gainDb < GAIN_DB[0] },
    );
    if (shown !== null) times.push(shown);
    // a random wait, as ui-perf does: a fixed one sends every step at the same point in the row period
    await sleep(400 + Math.random() * 400);
  }
  return times;
}

/* Closes the squelch from the page's parameter form and times it until the FM card shows muted audio playing */
async function audioLatency(page) {
  const field = page.locator('#field-squelch-opens-at');
  const apply = page.locator('.card.settings form button.primary');
  const squelch = page.locator('#fm-squelch');
  await field.fill('0');
  // timed in the page: Playwright's click adds 30 to 50 ms of its own before the click lands
  await page.evaluate(() => {
    const reading = { clicked: null, closed: null };
    window.perf.squelchReading = reading;
    const cell = document.querySelector('#fm-squelch');
    document.querySelector('.card.settings form button.primary').addEventListener(
      'click',
      () => {
        reading.clicked = performance.now();
      },
      { capture: true, once: true },
    );
    const observer = new MutationObserver(() => {
      if (reading.clicked !== null && cell.textContent.startsWith('closed')) {
        reading.closed = performance.now();
        observer.disconnect();
      }
    });
    observer.observe(cell, { subtree: true, childList: true, characterData: true });
  });
  await apply.click();
  let latency = null;
  try {
    const handle = await page.waitForFunction(() => {
      const reading = window.perf.squelchReading;
      return reading.closed !== null && reading.closed - reading.clicked;
    }, null, { polling: 'raf', timeout: 3000 });
    latency = await handle.jsonValue();
  } catch {
    // reported as a missing reading
  }
  await field.fill('off');
  await apply.click();
  await squelch.filter({ hasText: /^(off|open)/ }).waitFor({ timeout: 5000 }).catch(() => {});
  // frames this reading squelched stay queued up to 200 ms: the next reading would see one and read short
  await sleep(QUEUE_DRAIN_MS);
  return latency;
}

async function run(base) {
  const minutes = Number(options.minutes);
  const station = Number(options.station);
  const before = await settled(base);
  const samples = [];
  let browser;
  try {
    browser = await chromium.launch();
  } catch (error) {
    console.error(`long-run: headless Chromium did not start: ${error.message.split('\n')[0]}`);
    return false;
  }
  try {
    await request(base, 'POST', '/api/v1/mode', { profile: 'fm-v1', parameters: { station_hz: station } });
    let status = await settled(base);
    if (status.module?.profile !== 'fm-v1' || status.dfx.state !== 'ACTIVE') throw new Error(`fm-v1 did not load: ${status.dfx.state}`);
    const gainBefore = { gain_mode: status.radio.gain_mode, gain_db: status.radio.gain_db };
    const page = await browser.newPage({ viewport: { width: 1280, height: 1400 } });
    await page.addInitScript(instrument);
    const pageErrors = [];
    page.on('pageerror', (error) => pageErrors.push(String(error)));
    await page.goto(base);
    await page.locator('header .badge[data-link="live"]').waitFor();
    // the received-frame counts read below are on the stream card, in the diagnostics section
    await page.locator('button.fold[aria-expanded="false"]', { hasText: 'Decoder settings' }).click();
    if (!(await page.locator('details.diagnostics').evaluate((section) => section.open))) {
      await page.locator('details.diagnostics > summary').click();
    }
    await page.locator('#fm-play').click();
    await page.locator('#fm-underruns', { hasText: /^\d+$/ }).waitFor();
    console.log(`long-run: ${base}, ${minutes} min, fm-v1 at ${station / 1e6} MHz, center ${status.radio.center_frequency_hz} Hz, ` +
      `${await browser.version()} headless`);

    const startSpectrumDefault = await spectrumLatency(page, base, SPECTRUM_DEFAULTS);
    const startSpectrumFixed = await spectrumLatency(page, base, SPECTRUM_FIXED);
    await request(base, 'PUT', '/api/v1/radio', gainBefore.gain_mode === 'manual' ? gainBefore : { gain_mode: gainBefore.gain_mode });
    await request(base, 'PUT', '/api/v1/spectrum', { run: true, parameters: SPECTRUM_DEFAULTS });
    const audioLatencies = [];
    for (let i = 0; i < AUDIO_READINGS; i++) audioLatencies.push(await audioLatency(page));
    console.log(`start: spectrum latency at the default averaging ${spread(startSpectrumDefault)}, at 16 FFTs ${spread(startSpectrumFixed)}; ` +
      `audio ${spread(audioLatencies.filter((value) => value !== null))}`);

    // the counted span starts after the settings above: one spectrum epoch and one stream epoch throughout
    await sleep(3000);
    const read = async () => {
      const latest = await request(base, 'GET', '/api/v1/status');
      const cell = async (label) => Number((await page.locator('.card.stream tr', { has: page.getByRole('rowheader', { name: label, exact: true }) })
        .locator('td').innerText()).replace(/,/g, ''));
      return {
        at: Date.now(),
        status: latest,
        rows: await page.evaluate(() => Number(document.querySelector('canvas.waterfall')?.dataset.rows ?? 0)),
        audioFrames: await cell('Frames received by this page'),
        skipped: await cell('Sequence numbers skipped'),
        underruns: Number(await page.locator('#fm-underruns').innerText()),
        queue: `${await page.locator('#fm-queue').innerText()}, rate ${await page.locator('#fm-rate').innerText()}, ` +
          `dropped ${await page.locator('#fm-dropped').innerText()}`,
        level: await page.locator('#fm-level').innerText(),
        signal: await page.locator('#fm-signal').innerText(),
      };
    };
    const first = await read();
    samples.push(first);
    const ends = first.at + minutes * 60000;
    let nextAudio = first.at + AUDIO_LATENCY_EVERY_MS;
    while (Date.now() < ends) {
      await sleep(Math.min(SAMPLE_EVERY_MS, ends - Date.now()));
      if (Date.now() >= nextAudio && Date.now() < ends - 30000) {
        audioLatencies.push(await audioLatency(page));
        nextAudio += AUDIO_LATENCY_EVERY_MS;
      }
      const sample = await read();
      samples.push(sample);
      const elapsed = (sample.at - first.at) / 60000;
      console.log(`${elapsed.toFixed(0).padStart(4)} min: rows ${sample.rows - first.rows}, audio frames ${sample.audioFrames - first.audioFrames}, ` +
        `skipped ${sample.skipped}, underruns ${sample.underruns}, ${sample.queue}; ${sample.signal}; ${sample.level}; ` +
        `frame wait ${sample.status.counters.frame_wait_max_ms} ms`);
    }
    const last = samples[samples.length - 1];

    const endSpectrumDefault = await spectrumLatency(page, base, SPECTRUM_DEFAULTS);
    const endSpectrumFixed = await spectrumLatency(page, base, SPECTRUM_FIXED);
    await request(base, 'PUT', '/api/v1/radio', gainBefore.gain_mode === 'manual' ? gainBefore : { gain_mode: gainBefore.gain_mode });
    for (let i = 0; i < AUDIO_READINGS; i++) audioLatencies.push(await audioLatency(page));

    // judged against the limits over the counted span
    const span = (last.at - first.at) / 60000;
    const sameEpochs = last.status.dfx.stream_epoch === first.status.dfx.stream_epoch
      && last.status.spectrum.spectrum_epoch === first.status.spectrum.spectrum_epoch;
    check('one stream epoch and one spectrum epoch through the counted span', sameEpochs,
      `stream ${first.status.dfx.stream_epoch} to ${last.status.dfx.stream_epoch}, spectrum ${first.status.spectrum.spectrum_epoch} to ${last.status.spectrum.spectrum_epoch}`);
    const losses = [];
    for (const name of LOSS_COUNTERS) {
      const module = last.status.counters[name] - first.status.counters[name];
      const spectrum = last.status.spectrum.counters[name] - first.status.spectrum.counters[name];
      if (module) losses.push(`module ${name} ${module}`);
      if (spectrum) losses.push(`spectrum ${name} ${spectrum}`);
    }
    check('no loss on the board: overruns, dropped frames, DMA and framing errors all 0', losses.length === 0, losses.join(', ') || `${span.toFixed(1)} min`);
    const produced = last.status.spectrum.counters.output_frames - first.status.spectrum.counters.output_frames;
    const shown = last.rows - first.rows;
    const droppedShare = produced > 0 ? Math.max(0, produced - shown) / produced : 1;
    check('spectrum rows dropped between the service and the browser at most 0.1 %', droppedShare <= LIMITS.rowsDroppedShare,
      `${shown} of ${produced} rows reached the page (${(100 * droppedShare).toFixed(3)} % short)`);
    check('every audio frame reached the page', last.skipped === first.skipped,
      `${last.audioFrames - first.audioFrames} frames, ${last.skipped - first.skipped} skipped`);
    const allowed = Math.floor((span / 60) * LIMITS.underrunsPerHour);
    check('audio underruns at most 1 per hour', last.underruns - first.underruns <= allowed,
      `${last.underruns - first.underruns} in ${span.toFixed(1)} min, ${allowed} allowed`);
    const spectrumDefault = [...startSpectrumDefault, ...endSpectrumDefault];
    const spectrumFixed = [...startSpectrumFixed, ...endSpectrumFixed];
    // a step that never showed is missing from the list, not a pass
    const steps = 2 * GAIN_STEPS;
    check('spectrum latency at 16 FFTs per row: median 100 ms, worst 250 ms',
      spectrumFixed.length === steps && median(spectrumFixed) <= LIMITS.spectrumMedianMs
        && Math.max(...spectrumFixed) <= LIMITS.spectrumWorstMs,
      `${spread(spectrumFixed)}, ${spectrumFixed.length} of ${steps} steps`);
    // the median is not judged at the default: a step down needs a row more than a step up
    check('spectrum latency at the default averaging: worst 250 ms',
      spectrumDefault.length === steps && Math.max(...spectrumDefault) <= LIMITS.spectrumWorstMs,
      `${spread(spectrumDefault)}, ${spectrumDefault.length} of ${steps} steps`);
    const audio = audioLatencies.filter((value) => value !== null);
    check('audio latency, request to the speaker: median 200 ms, worst 250 ms',
      audio.length > 0 && audio.length === audioLatencies.length && median(audio) <= LIMITS.audioMedianMs
        && Math.max(...audio) <= LIMITS.audioWorstMs,
      `${spread(audio)}${audio.length < audioLatencies.length ? `, ${audioLatencies.length - audio.length} not seen` : ''}`);
    check('the page logged no errors', pageErrors.length === 0, pageErrors.join(' | '));
    console.log(`note  the service's longest frame wait ${last.status.counters.frame_wait_max_ms} ms; ` +
      `output latency of the audio device not included`);

    if (options.log) {
      await mkdir(dirname(options.log), { recursive: true });
      const header = 'minutes,rows,audio_frames,skipped,underruns,frame_wait_max_ms,queue,signal,level';
      const lines = samples.map((sample) => [((sample.at - first.at) / 60000).toFixed(2), sample.rows - first.rows,
        sample.audioFrames - first.audioFrames, sample.skipped, sample.underruns, sample.status.counters.frame_wait_max_ms,
        `"${sample.queue}"`, `"${sample.signal}"`, `"${sample.level}"`].join(','));
      await writeFile(options.log, `${header}\n${lines.join('\n')}\n`);
    }
    await page.locator('#fm-play').click();
    return true;
  } finally {
    await browser.close();
    await request(base, 'POST', '/api/v1/mode', { profile: before.module?.profile ?? 'null-v1' }).catch(() => {});
    await settled(base).catch(() => {});
    const radio = before.radio;
    await request(base, 'PUT', '/api/v1/radio', {
      center_frequency_hz: radio.center_frequency_hz,
      sample_rate_sps: radio.sample_rate_sps,
      rf_bandwidth_hz: radio.rf_bandwidth_hz,
      gain_mode: radio.gain_mode,
      ...(radio.gain_mode === 'manual' ? { gain_db: radio.gain_db } : {}),
    }).catch(() => {});
    await request(base, 'PUT', '/api/v1/spectrum', { run: true, parameters: SPECTRUM_DEFAULTS }).catch(() => {});
  }
}

if (!options.url) {
  console.error('usage: long-run.mjs --url <base-url> [--minutes <run>] [--station <Hz>] [--log <csv>]');
  process.exit(2);
}
let completed = false;
try {
  completed = await run(options.url.replace(/\/$/, ''));
} catch (error) {
  console.error(`long-run: stopped early: ${error.message.split('\n')[0]}`);
}
const passed = completed && failures === 0;
console.log(`long-run: ${passed ? 'all limits met' : completed ? `${failures} check(s) failed` : 'did not finish'}`);
process.exit(passed ? 0 : 1);
