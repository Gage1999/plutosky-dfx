/*
 * Browser measurements of the spectrum view against a running service
 * Loads the page in headless Chromium, counts animation frames while static spectrum rows arrive,
 * and times how long a gain step at the radio takes to appear in the waterfall
 * Usage: ui-perf.mjs --url <base-url> [--seconds <per-run>] [--steps <gain-steps>] [--fixed-range]
 * With --fixed-range the waterfall colors do not follow the noise floor
 * The module stream is stopped meanwhile; it, the spectrum settings and the radio are put back before it ends
 */
import { parseArgs } from 'node:util';
import { chromium } from 'playwright-core';

const { values: options } = parseArgs({
  options: {
    url: { type: 'string' },
    seconds: { type: 'string', default: '10' },
    steps: { type: 'string', default: '40' },
    'fixed-range': { type: 'boolean', default: false },
  },
});

// fixed averaging, so the row rate is the one asked for at any sample rate
const RUNS = [
  { fft_log2: 10, avg_auto: false, avg_log2: 4, row_period_us: 100000 },
  { fft_log2: 12, avg_auto: false, avg_log2: 4, row_period_us: 100000 },
  // the service sends a client at most 20 frames per second
  { fft_log2: 12, avg_auto: false, avg_log2: 4, row_period_us: 50000 },
];
const STEP_RUNS = [RUNS[0], { fft_log2: 10, avg_auto: false, avg_log2: 4, row_period_us: 50000 }];
const GAIN_DB = [60, 20];
const SETTLE_MS = 1500;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const sorted = (values) => [...values].sort((a, b) => a - b);
const median = (values) => sorted(values)[Math.floor(values.length / 2)] ?? NaN;
const spread = (values, digits = 1) =>
  values.length
    ? `median ${median(values).toFixed(digits)}, ${Math.min(...values).toFixed(digits)} to ${Math.max(...values).toFixed(digits)}`
    : 'none';

/* Runs in the page before its own script: times every binary WebSocket message and every animation frame */
function instrument() {
  const HEADER_BYTES = 32;
  const FRAME_TYPE_SPECTRUM_ROW = 2;
  const isRow = (data) => typeof data !== 'string' && new DataView(data).getUint8(2) === FRAME_TYPE_SPECTRUM_ROW;
  const perf = { rows: [], frames: [], level: null, waiting: null };
  window.perf = perf;

  const rowMedian = (data) => {
    const values = new Uint16Array(data.slice(HEADER_BYTES));
    return values.slice().sort()[values.length >> 1];
  };

  const Native = window.WebSocket;
  window.WebSocket = class extends Native {
    constructor(...args) {
      super(...args);
      let arrived = 0;
      let level = 0;
      // registered before the page sets onmessage, so it runs first
      this.addEventListener('message', (message) => {
        if (!isRow(message.data)) return;
        arrived = performance.now();
        level = rowMedian(message.data);
        perf.level = level;
      });
      // registered after the page has set onmessage, so it runs last
      setTimeout(() =>
        this.addEventListener('message', (message) => {
          if (!isRow(message.data)) return;
          const handled = performance.now();
          const row = { arrived, handled, shown: 0 };
          perf.rows.push(row);
          const waiting = perf.waiting;
          const crossed = waiting && (waiting.below ? level < waiting.threshold : level > waiting.threshold);
          if (crossed) perf.waiting = null;
          requestAnimationFrame(() => {
            row.shown = performance.now();
            if (crossed) waiting.resolve({ arrived, shown: row.shown });
          });
        }),
      );
    }
  };

  const tick = (now) => {
    perf.frames.push(now);
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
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
  for (let attempt = 0; attempt < 300; attempt++) {
    const status = await request(base, 'GET', '/api/v1/status');
    if (status.dfx.state !== 'SWITCHING') return status;
    await sleep(50);
  }
  throw new Error('the switch did not end');
}

async function setParameters(base, parameters) {
  await request(base, 'PUT', '/api/v1/spectrum', { parameters });
  await sleep(SETTLE_MS);
}

/* Counts animation frames and rows for a while; returns the figures of that time */
async function frameRate(page, seconds) {
  await page.evaluate(() => {
    window.perf.rows = [];
    window.perf.frames = [];
  });
  await sleep(seconds * 1000);
  return page.evaluate(() => {
    const { rows, frames } = window.perf;
    const gaps = frames.slice(1).map((time, index) => time - frames[index]);
    const done = rows.filter((row) => row.shown);
    return {
      framesPerSecond: (1000 * (frames.length - 1)) / (frames[frames.length - 1] - frames[0]),
      longestGapMs: Math.max(...gaps),
      slowFrames: gaps.filter((gap) => gap > 25).length,
      rowsPerSecond: (1000 * (rows.length - 1)) / (rows[rows.length - 1].arrived - rows[0].arrived),
      handleMs: done.map((row) => row.handled - row.arrived),
      showMs: done.map((row) => row.shown - row.arrived),
    };
  });
}

/* Reads the median level of the rows now arriving, in payload units */
async function level(page) {
  await sleep(SETTLE_MS);
  return page.evaluate(() => window.perf.level);
}

/* Steps the gain from inside the page and waits for a row at the new level; returns times in ms from the request */
async function gainStep(page, gainDb, threshold, below) {
  return page.evaluate(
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
      const answered = performance.now();
      if (!reply.ok) throw new Error(`the gain request answered ${reply.status}`);
      const row = await Promise.race([seen, new Promise((resolve) => setTimeout(() => resolve(null), 3000))]);
      window.perf.waiting = null;
      return row && { answered: answered - sent, arrived: row.arrived - sent, shown: row.shown - sent };
    },
    { gainDb, threshold, below },
  );
}

async function run(base) {
  const seconds = Number(options.seconds);
  const steps = Number(options.steps);
  const before = await settled(base);
  const radio = before.radio;
  let browser;
  try {
    browser = await chromium.launch();
  } catch (error) {
    console.error(`ui-perf: headless Chromium did not start: ${error.message.split('\n')[0]}`);
    return false;
  }
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 1000 } });
    await page.addInitScript(instrument);
    if (before.dfx.state === 'ACTIVE') await request(base, 'PUT', '/api/v1/stream', { run: false });
    await request(base, 'PUT', '/api/v1/spectrum', { run: true, parameters: RUNS[0] });
    await page.goto(base);
    await page.locator('canvas.waterfall').waitFor();
    if (options['fixed-range']) await page.locator('#waterfall-auto').uncheck();
    console.log(
      `ui-perf: ${base}, ${await browser.version()} headless, page 1280 x 1000, ` +
        `colors ${options['fixed-range'] ? 'fixed' : 'following the floor'}`,
    );

    console.log(`frame rate, ${seconds} s each:`);
    for (const parameters of RUNS) {
      await setParameters(base, parameters);
      const result = await frameRate(page, seconds);
      console.log(
        `  ${1 << parameters.fft_log2} bins, ${(1e6 / parameters.row_period_us).toFixed(0)} rows/s asked: ` +
          `${result.framesPerSecond.toFixed(1)} frames/s, longest frame ${result.longestGapMs.toFixed(1)} ms, ` +
          `${result.slowFrames} frames over 25 ms, ${result.rowsPerSecond.toFixed(1)} rows/s arrived`,
      );
      console.log(`    row handled in ms: ${spread(result.handleMs, 2)}; arrival to animation frame in ms: ${spread(result.showMs)}`);
    }

    console.log(`gain step ${GAIN_DB[0]} dB <-> ${GAIN_DB[1]} dB to waterfall, ${steps} steps each:`);
    for (const parameters of STEP_RUNS) {
      await setParameters(base, parameters);
      await request(base, 'PUT', '/api/v1/radio', { gain_mode: 'manual', gain_db: GAIN_DB[0] });
      const high = await level(page);
      await request(base, 'PUT', '/api/v1/radio', { gain_mode: 'manual', gain_db: GAIN_DB[1] });
      const low = await level(page);
      const threshold = (high + low) / 2;
      const results = [];
      let missed = 0;
      for (let step = 0; step < steps; step++) {
        // a random wait, so the steps fall anywhere in the row period
        await sleep(400 + Math.random() * 400);
        const result = await gainStep(page, GAIN_DB[step % 2], threshold, step % 2 === 1);
        if (result) results.push(result);
        else missed++;
      }
      console.log(
        `  ${(1e6 / parameters.row_period_us).toFixed(0)} rows/s: floor ${(((high - low) * 3.0103) / 256).toFixed(1)} dB apart, ` +
          `${results.length} steps seen, ${missed} missed`,
      );
      console.log(`    request answered after ms: ${spread(results.map((result) => result.answered))}`);
      console.log(`    request to row arrival in ms: ${spread(results.map((result) => result.arrived))}`);
      console.log(`    request to animation frame in ms: ${spread(results.map((result) => result.shown))}`);
    }
    return true;
  } finally {
    await browser.close();
    await request(base, 'PUT', '/api/v1/radio', {
      gain_mode: radio.gain_mode,
      ...(radio.gain_mode === 'manual' ? { gain_db: radio.gain_db } : {}),
    });
    // with avg_auto the service chooses both averaging values, and refuses either one named
    const { avg_log2: avgLog2, avg_count: avgCount, ...spectrum } = before.spectrum.parameters;
    await request(base, 'PUT', '/api/v1/spectrum', {
      run: before.spectrum.state === 'RUNNING',
      parameters: spectrum.avg_auto ? spectrum : { ...spectrum, avg_log2: avgLog2, avg_count: avgCount },
    });
    if (before.dfx.state === 'ACTIVE') await request(base, 'PUT', '/api/v1/stream', { run: true });
  }
}

if (!options.url) {
  console.error('usage: ui-perf.mjs --url <base-url> [--seconds <per-run>] [--steps <gain-steps>] [--fixed-range]');
  process.exit(2);
}
run(options.url.replace(/\/$/, '')).then(
  (passed) => process.exit(passed ? 0 : 1),
  (error) => {
    console.error(`ui-perf: ${error.message}`);
    process.exit(1);
  },
);
