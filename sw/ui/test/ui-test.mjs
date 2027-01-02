/*
 * Browser test of the built UI against a running service
 * Loads the page in headless Chromium, compares what it shows with the API,
 * and drives the radio form, the stream button, the parameter form,
 * the spectrum view, its settings and tools, the decoder card, the FM card and the recorder
 * Usage: ui-test.mjs --url <base-url>
 *        ui-test.mjs --spawn <service-binary> --dfx-manifest <file> --ui-dir <dir> [--port <port>]
 * Settings it changes are put back before it ends
 */
import { spawn } from 'node:child_process';
import { cp, mkdtemp, readFile, rm, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { parseArgs } from 'node:util';
import { chromium } from 'playwright-core';

const { values: options } = parseArgs({
  options: {
    url: { type: 'string' },
    spawn: { type: 'string' },
    'dfx-manifest': { type: 'string' },
    'ui-dir': { type: 'string' },
    port: { type: 'string', default: '18081' },
  },
});

let failures = 0;

/* The failure message's line for the user, marked when its details are open, which they must not be by themselves */
const shownLine = async (banner) =>
  `${await banner.locator('p').first().innerText()}${(await banner.locator('.detail').isVisible()) ? ' (details open)' : ''}`;

function check(description, passed, detail = '') {
  if (!passed) failures++;
  console.log(`${passed ? 'pass' : 'FAIL'}  ${description}${passed || !detail ? '' : `: ${detail}`}`);
}

// a tooltip is read at a glance
const TOOLTIP_MAX = 70;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// the second module load of the main run fails: the first is the default profile, the second the test's mode request
// a load is slowed so that the switching state stays on the page long enough to be read
// the third capture block has a gap before it, which the first recording meets; small blocks keep the ring small
const MAIN_FAULTS = {
  PLUTOSKY_FAKE_FAULTS: 'load:2,capture_gap:3',
  PLUTOSKY_FAKE_LOAD_MS: '800',
  PLUTOSKY_FAKE_CAPTURE_BLOCK_BYTES: '262144',
};

/* The samples of a saved WAV file, or null when it is not 48 kHz, mono, 16 bit with the sizes its header gives */
async function readWav(download) {
  const bytes = await readFile(await download.path());
  const text = (from, to) => bytes.toString('latin1', from, to);
  const valid = text(0, 4) === 'RIFF' && text(8, 16) === 'WAVEfmt ' && text(36, 40) === 'data' && bytes.readUInt32LE(4) === bytes.length - 8
    && bytes.readUInt16LE(20) === 1 && bytes.readUInt16LE(22) === 1 && bytes.readUInt32LE(24) === 48000 && bytes.readUInt16LE(34) === 16
    && bytes.readUInt32LE(40) === bytes.length - 44;
  return valid ? new Int16Array(bytes.buffer.slice(bytes.byteOffset + 44, bytes.byteOffset + bytes.length)) : null;
}

/*
 * Opens a saved PNG in the page: its size, how many colors its waterfall has, and the red of two places in the
 * waterfall's newest row, given across the plot; the layout is that of the page's own picture
 */
async function readPicture(page, download, places = []) {
  const bytes = await readFile(await download.path());
  return page.evaluate(async ([data, at]) => {
    const image = await createImageBitmap(await (await fetch(data)).blob());
    const canvas = new OffscreenCanvas(image.width, image.height);
    const context = canvas.getContext('2d');
    context.drawImage(image, 0, 0);
    const top = 52 + 240;
    const plotWidth = image.width - 56;
    const pixels = new Uint32Array(context.getImageData(46, top, plotWidth, 20).data.buffer);
    return {
      width: image.width, height: image.height, colors: new Set(pixels).size,
      reds: at.map((place) => context.getImageData(46 + Math.floor(place * plotWidth), top + 1, 1, 1).data[0]),
    };
  }, [`data:image/png;base64,${bytes.toString('base64')}`, places]);
}

/* Starts the service and waits until its first load has ended; returns the process and its base URL */
async function spawnService(faults, port = Number(options.port), manifest = options['dfx-manifest'], extra = []) {
  const base = `http://127.0.0.1:${port}`;
  const child = spawn(
    options.spawn,
    ['--dfx-manifest', manifest, '--ui-dir', options['ui-dir'], '--listen', `127.0.0.1:${port}`, ...extra],
    { stdio: 'ignore', env: { ...process.env, ...faults } },
  );
  for (let attempt = 0; attempt < 50; attempt++) {
    try {
      // the default profile is still loading for a moment after the service answers
      const reply = await fetch(`${base}/api/v1/status`);
      if (reply.ok && (await reply.json()).dfx.state !== 'SWITCHING') return { child, base };
    } catch {
      // not listening yet
    }
    await sleep(100);
  }
  child.kill();
  throw new Error('the service did not start');
}

async function run(base) {
  const getStatus = async () => (await fetch(`${base}/api/v1/status`)).json();
  // the display form of a value in MHz or MSPS, as the page writes it
  const mega = (value) => (value / 1e6).toFixed(6).replace(/\.?0+$/, '');

  let browser;
  try {
    browser = await chromium.launch();
  } catch (error) {
    console.error(`ui-test: headless Chromium did not start: ${error.message.split('\n')[0]}`);
    console.error('ui-test: install it with: cd sw/ui && npx playwright-core install chromium-headless-shell');
    return false;
  }
  const page = await browser.newPage({ viewport: { width: 1280, height: 1000 } });
  page.setDefaultTimeout(8000);
  // the player keeps its context to itself: the clock stall check needs it
  await page.addInitScript(() => {
    window.audioContexts = [];
    window.AudioContext = class extends window.AudioContext {
      constructor(...args) {
        super(...args);
        window.audioContexts.push(this);
      }
    };
  });
  const pageErrors = [];
  page.on('console', (message) => {
    // the browser logs every refused request; the 400s here are the ones this test asks for
    if (message.type() === 'error' && !message.text().includes('status of 400')) pageErrors.push(message.text());
  });
  page.on('pageerror', (error) => pageErrors.push(String(error)));

  const cell = (card, label) =>
    page.locator(`.card.${card} tr`, { has: page.getByRole('rowheader', { name: label, exact: true }) }).locator('td');
  const cellNumber = async (card, label) => Number((await cell(card, label).innerText()).replace(/,/g, ''));
  /* Reads the status until the test passes or the time runs out; returns the last status read */
  const statusWhen = async (test, timeoutMs = 8000) => {
    const ends = Date.now() + timeoutMs;
    let latest = await getStatus();
    while (!test(latest) && Date.now() < ends) {
      await sleep(200);
      latest = await getStatus();
    }
    return latest;
  };
  // where a frequency is on the spectrum line: its plot area has margins of 46 and 10 pixels
  // while fm-v1 is loaded only the FM band, 88 to 108 MHz, is shown
  const plotPoint = async (hz) => {
    const { radio, module } = await getStatus();
    const fm = module?.profile === 'fm-v1';
    const low = Math.max(radio.center_frequency_hz - radio.sample_rate_sps / 2, fm ? 88e6 : 0);
    const high = Math.min(radio.center_frequency_hz + radio.sample_rate_sps / 2, fm ? 108e6 : Infinity);
    const box = await page.locator('canvas.spectrum-line').boundingBox();
    return { x: box.x + 46 + ((hz - low) / (high - low)) * (box.width - 56), y: box.y + 100 };
  };
  const frequency = page.locator('#field-center-frequency');
  const radioResult = page.locator('.card.radio .result');
  const radioApply = page.locator('.card.radio button.primary');
  const streamButton = page.locator('.card.stream .actions button.primary').first();
  const period = page.locator('#field-frame-period');
  const parameterApply = page.locator('.card.settings form button.primary');
  const parameterResult = page.locator('.card.settings form .result');

  const before = await getStatus();
  await page.goto(`${base}/`);
  try {
    await page.locator('header .badge[data-link="live"]').waitFor();
    check('the page loads and its live link opens (UI-01)', true);
    check('the recorder and decoder settings start folded, the radio open',
      (await page.locator('button.fold').evaluateAll((list) => list.map((button) => `${button.textContent} ${button.getAttribute('aria-expanded')}`))).join(', ')
        === 'Radio true, Raw signal recorder false, Decoder settings false');
    for (const title of ['Raw signal recorder', 'Decoder settings']) {
      const fold = page.locator('button.fold', { hasText: title });
      if (await fold.isVisible()) await fold.click();
    }
    // the stream, counters and system cards are in the diagnostics section, closed until opened
    if (!(await page.locator('details.diagnostics').evaluate((section) => section.open))) {
      await page.locator('details.diagnostics > summary').click();
    }
  } catch {
    check('the page loads and its live link opens (UI-01)', false, 'no live link');
    await browser.close();
    return false;
  }

  const mock = before.service.backend === 'mock';
  check(`the mock banner is ${mock ? 'shown' : 'hidden'} for backend ${before.service.backend}`,
    (await page.locator('.banner:not(.error)').isVisible()) === mock);

  // status fields (SVC-07, UI-03)
  const expected = [
    ['system', 'Kernel', before.firmware.kernel],
    ['system', 'Static design', before.firmware.static_commit.slice(0, 12)],
    ['system', 'Backend', before.service.backend],
    ['system', 'Name', before.module?.profile ?? 'none'],
    ['system', 'State', before.dfx.state],
    ['system', 'Stream epoch', String(before.dfx.stream_epoch)],
    ['system', 'FPGA manager', before.fpga_manager.state],
  ];
  for (const [card, label, value] of expected) {
    const shown = await cell(card, label).innerText();
    check(`status field "${label}" matches the API (UI-03)`, shown.startsWith(value), `page "${shown}", API "${value}"`);
  }
  check('the radio form shows the frequency, rate and bandwidth read from the device',
    Math.abs(Number(await frequency.inputValue()) * 1e6 - before.radio.center_frequency_hz) <= 5 &&
      (await page.locator('#field-sample-rate').inputValue()) === mega(before.radio.sample_rate_sps) &&
      (await page.locator('#field-rf-bandwidth').inputValue()) === mega(before.radio.rf_bandwidth_hz) &&
      (await page.locator('#field-gain-mode').inputValue()) === before.radio.gain_mode);
  check('Apply is off until a field is edited', await radioApply.isDisabled());

  // counters (SVC-08, UI-03)
  const counterLabels = [
    'Input samples', 'Frames produced', 'Frames skipped by the module', 'Frames with saturation', 'Input overruns',
    'DMA errors', 'Framing errors', 'Failed switches', 'Recovered faults', 'Connected pages', 'Frames sent to pages',
    'Frames dropped for slow pages',
  ];
  const counterValues = await Promise.all(counterLabels.map((label) => cellNumber('counters', label)));
  check('all twelve counters are shown as numbers (UI-03)', counterValues.every(Number.isFinite),
    counterValues.join(' '));
  const spectrumLabels = [
    'Input samples', 'Samples used in an FFT', 'Rows produced', 'Rows skipped', 'Rows with saturation',
    'Input overruns', 'DMA errors', 'Framing errors',
  ];
  const spectrumValues = await Promise.all(spectrumLabels.map((label) => cellNumber('spectrum-details', label)));
  check('the eight spectrum counters are shown as numbers', spectrumValues.every(Number.isFinite), spectrumValues.join(' '));
  // the count arrives with the first status event, up to a second after the page opens
  await sleep(1500);
  check('the page counts itself as a connected page', (await cellNumber('counters', 'Connected pages')) >= 1);

  // radio form
  const originalHz = before.radio.center_frequency_hz;
  const targetHz = originalHz === 1090000000 ? 1095000000 : 1090000000;
  await frequency.fill(mega(targetHz));
  await radioApply.click();
  await radioResult.filter({ hasText: 'Applied' }).waitFor();
  let status = await getStatus();
  check('a frequency typed in the form is applied to the radio', Math.abs(status.radio.center_frequency_hz - targetHz) <= 10,
    `radio at ${status.radio.center_frequency_hz}`);
  check('the form then shows the value read back', (await frequency.inputValue()) === mega(status.radio.center_frequency_hz),
    await frequency.inputValue());

  await frequency.fill('10');
  await radioApply.click();
  const fieldError = page.locator('.card.radio .field.invalid .field-error');
  await fieldError.waitFor();
  check('an out-of-range frequency shows the service error at its field', (await fieldError.innerText()).includes('center_frequency_hz'),
    await fieldError.innerText());
  check('and the radio is not changed (RAD-02)',
    (await getStatus()).radio.center_frequency_hz === status.radio.center_frequency_hz);
  await frequency.fill('abc');
  await radioApply.click();
  check('text that is not a number is refused on the page', (await fieldError.innerText()) === 'enter a number');
  await page.locator('.card.radio button', { hasText: 'Revert' }).click();
  check('Revert brings back the device value', (await frequency.inputValue()) === mega(status.radio.center_frequency_hz));

  // with no station to tune, a click on the spectrum centers the radio on a round frequency near the pointer
  if (before.module?.profile !== 'fm-v1') {
    const pointerHz = (await getStatus()).radio.center_frequency_hz + 5.02e6;
    const point = await plotPoint(pointerHz);
    await page.mouse.move(point.x, point.y);
    const offer = page.locator('#spectrum-pointer', { hasText: 'Click to center the radio on' });
    await offer.waitFor();
    const offeredHz = Math.round(Number((await offer.innerText()).match(/center the radio on ([\d.]+) MHz/)[1]) * 1e6);
    await page.mouse.click(point.x, point.y);
    await page.mouse.move(0, 0);
    status = await statusWhen((latest) => latest.radio.center_frequency_hz === offeredHz);
    check('a click on the spectrum centers the radio on the round frequency it offers, near the pointer',
      status.radio.center_frequency_hz === offeredHz && Math.abs(offeredHz - pointerHz) <= status.radio.sample_rate_sps / 256,
      `offered ${offeredHz}, radio at ${status.radio.center_frequency_hz}`);
    const nextMhz = (Math.floor(offeredHz / 1e6 + 1e-6) + 1) * 1e6;
    await page.locator('.card.radio .field.prominent button.step', { hasText: '+' }).click();
    status = await statusWhen((latest) => latest.radio.center_frequency_hz === nextMhz);
    check('+ beside the center steps it up to the next whole MHz and sends it', status.radio.center_frequency_hz === nextMhz,
      `radio at ${status.radio.center_frequency_hz}`);
  }

  await frequency.fill(mega(originalHz));
  await radioApply.click();
  await radioResult.filter({ hasText: 'Applied' }).waitFor();
  check('the original frequency is restored', (await getStatus()).radio.center_frequency_hz === originalHz);

  // a whole number ending in zero, which trimming decimals must leave alone
  await page.locator('#field-gain-mode').selectOption('manual');
  await page.locator('#field-gain').fill('20');
  await radioApply.click();
  await radioResult.filter({ hasText: 'Applied' }).waitFor();
  const gainShown = await page.locator('#field-gain').inputValue();
  status = await getStatus();
  check('a manual gain of 20 dB is applied and shown as 20', status.radio.gain_db === 20 && gainShown === '20',
    `page "${gainShown}", radio at ${status.radio.gain_db}`);
  await fetch(`${base}/api/v1/radio`, {
    method: 'PUT',
    body: JSON.stringify({
      gain_mode: before.radio.gain_mode,
      ...(before.radio.gain_mode === 'manual' ? { gain_db: before.radio.gain_db } : {}),
    }),
  });
  status = await statusWhen((latest) => latest.radio.gain_mode === before.radio.gain_mode);
  check('the original gain mode is restored', status.radio.gain_mode === before.radio.gain_mode);

  // stream and module parameters
  if (!before.module?.profile) {
    check('a known module is loaded, so the stream can be tested', false, 'status has no module profile');
  } else {
    const wasRunning = before.dfx.state === 'ACTIVE';
    const originalPeriod = before.module.parameters.frame_period_us;
    if (!wasRunning) await streamButton.click();
    await page.locator('.card.stream button', { hasText: 'Stop stream' }).waitFor();
    await sleep(2500);
    status = await getStatus();
    check('Start stream puts the service in ACTIVE', status.dfx.state === 'ACTIVE', status.dfx.state);
    const received = await cellNumber('stream', 'Frames received by this page');
    check('the page receives binary frames', received > 0, `${received} frames`);
    check('every test frame has the right pattern', (await cellNumber('stream', 'Wrong test patterns')) === 0);

    const epochBefore = status.dfx.stream_epoch;
    const fastPeriod = originalPeriod === 50000 ? 40000 : 50000;
    await period.fill(String(fastPeriod));
    await parameterApply.click();
    await parameterResult.filter({ hasText: 'Applied' }).waitFor();
    await sleep(3000);
    status = await getStatus();
    check('a parameter typed in the generated form is applied', status.module.parameters.frame_period_us === fastPeriod);
    check('the stream restarted under a new epoch', status.dfx.stream_epoch > epochBefore,
      `${epochBefore} to ${status.dfx.stream_epoch}`);
    check('the page shows the new epoch', (await page.locator('.card.stream .summary').innerText()).includes(`epoch ${status.dfx.stream_epoch}`));
    const rate = await cellNumber('stream', 'Frames per second');
    check('the frame rate on the page follows the new period', rate >= 0.7 * (1e6 / fastPeriod) && rate <= 21, `${rate} per second`);
    check('no frame from the old epoch was counted in the new one',
      (await cellNumber('stream', 'Wrong test patterns')) === 0);

    await period.fill('0');
    await parameterApply.click();
    const parameterError = page.locator('.card.settings .field.invalid .field-error');
    await parameterError.waitFor();
    check('an out-of-range parameter shows the service error at its field', (await parameterError.innerText()).includes('frame_period_us'));
    check('and the parameter is not changed', (await getStatus()).module.parameters.frame_period_us === fastPeriod);

    await period.fill(String(originalPeriod));
    await parameterApply.click();
    await parameterResult.filter({ hasText: 'Applied' }).waitFor();
    if (!wasRunning) {
      await page.locator('.card.stream button', { hasText: 'Stop stream' }).click();
      await page.locator('.card.stream button', { hasText: 'Start stream' }).waitFor();
      await page.locator('.card.stream .summary', { hasText: 'Stopped' }).waitFor();
    }
    status = await getStatus();
    check('the stream state and parameters are restored',
      status.module.parameters.frame_period_us === originalPeriod && (status.dfx.state === 'ACTIVE') === wasRunning,
      `${status.dfx.state}, period ${status.module.parameters.frame_period_us}`);
  }

  // a failed switch: only the mock this test starts itself has a fault to make one fail
  if (options.spawn) {
    const banner = page.locator('#switch-failure');
    check('no failure message is shown before a switch fails', !(await banner.isVisible()));
    await fetch(`${base}/api/v1/mode`, { method: 'POST', body: JSON.stringify({ profile: 'null-v1' }) });
    await banner.waitFor();
    const text = await shownLine(banner);
    const { title } = (await (await fetch(`${base}/api/v1/profiles`)).json()).profiles.find((profile) => profile.name === before.module.profile);
    check('a failed switch says in one line what is running now', text === `The switch failed. ${title} is running.`, text);
    await banner.locator('summary').click();
    const detail = await banner.locator('.detail').innerText();
    check('its details give the stage and the reason', detail.includes('null-v1 failed at APPLY_OVERLAY') && detail.includes('kernel log'), detail);
    await page.locator('.card.stream button', { hasText: 'Stop stream' }).waitFor();
    check('the restored module is streaming again', (await getStatus()).dfx.state === 'ACTIVE');
    await fetch(`${base}/api/v1/mode`, { method: 'POST', body: JSON.stringify({ profile: 'null-v1' }) });
    await banner.waitFor({ state: 'hidden' });
    check('the message goes away after the next successful switch', true);
  }

  // spectrum view: the static spectrum, shown whatever module the partition holds
  const profiles = (await (await fetch(`${base}/api/v1/profiles`)).json()).profiles;
  const spectrumCard = page.locator('.card.spectrum');
  const spectrumReadout = page.locator('#spectrum-readout');
  const pointer = page.locator('#spectrum-pointer');
  const averaging = page.locator('#spectrum-averaging');
  const usage = page.locator('#spectrum-usage');
  const rowRate = page.locator('#spectrum-row-rate');
  const fftSize = page.locator('#spectrum-fft-size');
  const rowTime = page.locator('#spectrum-row-time');
  const waterfallRows = () => page.evaluate(() => Number(document.querySelector('canvas.waterfall').dataset.rows));
  const waterfallWidth = () => page.evaluate(() => document.querySelector('canvas.waterfall').width);
  const rowsAtLeast = (rows, columns) => page.waitForFunction(([wanted, width]) => {
    const canvas = document.querySelector('canvas.waterfall');
    return Number(canvas.dataset.rows) >= wanted && (width === null || canvas.width === width);
  }, [rows, columns ?? null], { timeout: 15000 });
  const putSpectrum = async (parameters) =>
    (await fetch(`${base}/api/v1/spectrum`, { method: 'PUT', body: JSON.stringify({ parameters }) })).json();
  // the page's text for a frequency, as src/format.ts writes it
  const hzText = (hz) => (hz >= 1e6 ? `${mega(hz)} MHz` : hz >= 1e3 ? `${(hz / 1e3).toFixed(3).replace(/\.?0+$/, '')} kHz` : `${hz} Hz`);
  const staticDefaults = { fft_log2: 10, avg_auto: true, row_period_us: 100000 };
  const staticFixed = { fft_log2: 10, avg_auto: false, avg_log2: 4, row_period_us: 100000, avg_count: 0 };
  // the FFTs per row the module takes: avg_count, or 2^avg_log2 while avg_count is 0
  const rowCount = (parameters) => parameters.avg_count || 2 ** parameters.avg_log2;

  status = await getStatus();
  if (status.spectrum.state !== 'RUNNING') {
    console.log(`skip  spectrum view: the static spectrum is ${status.spectrum.state} (${status.spectrum.error})`);
    if (status.spectrum.state === 'FAILED') {
      check('a failed spectrum is named in a banner', (await page.locator('#spectrum-failure').innerText()).includes(status.spectrum.error));
    }
  } else {
    await putSpectrum(staticDefaults);
    await rowsAtLeast(10, 1024);
    status = await getStatus();
    check('the spectrum is shown from the static spectrum, with no spectrum module loaded',
      (await spectrumCard.isVisible()) && status.module?.profile !== 'spectrum-v1', `module ${status.module?.profile}`);
    check('the waterfall has one column per bin and gains rows', (await waterfallWidth()) === 1024, `${await waterfallWidth()} columns`);
    check('the averaging is automatic, with the count the service chose',
      status.spectrum.parameters.avg_auto === true
        && (await averaging.innerText()) === `automatic: ${rowCount(status.spectrum.parameters)} FFTs per row`,
      await averaging.innerText());
    const sizes = await fftSize.locator('option').allInnerTexts();
    const rate = status.radio.sample_rate_sps;
    check('the FFT sizes are listed with their bin widths at the radio\'s sample rate',
      sizes.length === 5 && sizes[2] === `1024 points, ${hzText(Math.round(rate / 1024))} bins` && sizes[0].startsWith('256 points'),
      sizes.join(' | '));
    check('the row times are listed, the one in use chosen',
      (await rowTime.locator('option').allInnerTexts()).join(' ') === '50 ms 100 ms 200 ms 500 ms 1000 ms'
        && (await rowTime.inputValue()) === '100000');

    let epochBefore = status.spectrum.spectrum_epoch;
    let rowsBefore = await waterfallRows();
    await fftSize.selectOption('12');
    await rowsAtLeast(1, 4096);
    const rowsAfter = await waterfallRows();
    status = await statusWhen((latest) => latest.spectrum.parameters.fft_log2 === 12);
    check('an FFT size chosen on the page is applied, the averaging chosen again for it',
      status.spectrum.parameters.fft_log2 === 12 && status.spectrum.parameters.avg_auto === true
        && (await averaging.innerText()) === `automatic: ${rowCount(status.spectrum.parameters)} FFTs per row`,
      JSON.stringify(status.spectrum.parameters));
    check('the new spectrum epoch starts the waterfall again with the new size (UI-05)',
      status.spectrum.spectrum_epoch > epochBefore && rowsAfter < rowsBefore, `rows ${rowsBefore} then ${rowsAfter}`);
    // the share used and the row rate on the page against the counters over the same few seconds, in one epoch,
    // so neither span holds the rows the mock drops while a module load holds its hardware thread
    await usage.filter({ hasText: '%' }).waitFor({ timeout: 10000 });
    const first = await getStatus();
    const firstAt = performance.now();
    await sleep(4000);
    const second = await getStatus();
    const seconds = (performance.now() - firstAt) / 1000;
    const counted = (key) => second.spectrum.counters[key] - first.spectrum.counters[key];
    const apiShare = (100 * counted('samples_used')) / counted('input_samples');
    const apiRows = counted('output_frames') / seconds;
    const usageText = `${await usage.innerText()}; ${await rowRate.innerText()}`;
    const shown = usageText.match(/^(\d+(?:\.\d+)?) %; (\d+(?:\.\d)?) per second, every \d+(?:\.\d)? ms$/);
    check('the share of samples used and the row rate match the spectrum counters',
      shown !== null && Math.abs(Number(shown[1]) - apiShare) <= 2 && Math.abs(Number(shown[2]) - apiRows) <= 1,
      `page "${usageText}", counters ${apiShare.toFixed(1)} % and ${apiRows.toFixed(1)} rows/s`);
    check('with automatic averaging the rows come on time: 10 per second for 100 ms rows',
      shown !== null && Math.abs(Number(shown[2]) - 10) <= 0.5 && Math.abs(apiRows - 10) <= 0.5,
      `page "${usageText}", counters ${apiRows.toFixed(2)} rows/s`);

    await rowTime.selectOption('200000');
    status = await statusWhen((latest) => latest.spectrum.parameters.row_period_us === 200000);
    check('a row time chosen on the page is applied', status.spectrum.parameters.row_period_us === 200000,
      JSON.stringify(status.spectrum.parameters));

    // fixed averaging of 16 FFTs for the levels below, which the mock's noise and burst are set for
    await putSpectrum(staticFixed);
    await averaging.filter({ hasText: 'fixed through the API' }).waitFor();
    check('averaging fixed through the API is shown as fixed', (await averaging.innerText()).startsWith('16 FFTs per row'),
      await averaging.innerText());
    await rowsAtLeast(30, 1024);
    const fit = await page.evaluate(() => {
      const canvas = document.querySelector('canvas.waterfall');
      return [canvas.height, Math.round(canvas.clientHeight)];
    });
    check('the waterfall has one row per pixel of its height, taller than 256 in a 1000 pixel window', fit[0] === fit[1] && fit[0] > 256,
      `rows ${fit[0]}, height ${fit[1]}`);
    const size = 1024;
    const readoutText = async (block) => (await block.innerText()).replace(/\s+/g, ' ').trim();
    const summary = await readoutText(spectrumReadout);
    if (mock) {
      status = await getStatus();
      const toneMhz = ((status.radio.center_frequency_hz + status.radio.sample_rate_sps / 8) / 1e6).toFixed(4).replace(/\.?0+$/, '');
      check('the line shows the mock tone at its level and frequency, in the average and the peak',
        summary === `Strongest ${toneMhz} MHz -12 dBFS`, summary);
      // the tone is one eighth of the sample rate above the center, which is the middle column
      const [tone, floor] = await page.evaluate((columns) => {
        const context = document.querySelector('canvas.waterfall').getContext('2d');
        return [columns / 2 + columns / 8, columns / 2 + columns / 4].map((x) => context.getImageData(x, 0, 1, 1).data[0]);
      }, size);
      check('the newest waterfall row is red at the tone and not at the noise floor', tone > floor + 80, `red ${tone} and ${floor}`);
      // a tone above the default range has the end color; with the whole scale as the range it is a lighter red
      const tonePixel = () => page.evaluate((x) => document.querySelector('canvas.waterfall').getContext('2d').getImageData(x, 3, 1, 1).data[0],
        size / 2 + size / 8);
      // a new range is painted over the kept rows a few at a time
      const repainted = () => page.waitForFunction(() => document.querySelector('canvas.waterfall').dataset.stale === '0');
      const weakest = page.locator('#waterfall-min');
      const strongest = page.locator('#waterfall-max');
      const fit = page.locator('#waterfall-fit');
      const source = page.locator('#waterfall-source');
      check('the waterfall starts on the peak', (await source.inputValue()) === 'peak'
        && (await page.evaluate(() => document.querySelector('canvas.waterfall').dataset.source)) === 'peak');
      // the peak of 16 blocks of noise stands 5.3 dB above their average: the mock floor is -74.4 to -74.9 dBFS in the peak
      const onPeakFloor = async (span) => {
        const low = Number(await weakest.inputValue());
        return (low === -75 || low === -74) && (span === undefined || Number(await strongest.inputValue()) - low === span);
      };
      check('the waterfall colors start fitted to the noise floor: the mock peak floor of -75 dBFS, 50 dB to the strongest color',
        (await onPeakFloor(50)),
        `${await weakest.inputValue()} to ${await strongest.inputValue()}`);
      const floorColor = await page.evaluate((x) => [...document.querySelector('canvas.waterfall').getContext('2d').getImageData(x, 3, 1, 1).data],
        size / 2 + size / 4);
      check('the noise floor is dark blue', floorColor[0] === 0 && floorColor[1] < 60 && floorColor[2] >= 72 && floorColor[2] < 190,
        `rgb ${floorColor.slice(0, 3)}`);
      const narrow = await tonePixel();
      await weakest.fill('-120');
      await strongest.fill('0');
      await repainted();
      const wide = await tonePixel();
      check('a new color range repaints the rows already shown', narrow < 140 && wide > 180, `red ${narrow} then ${wide}`);
      // the message takes height from the waterfall; read it in the frame of the resize, after the page's own observer
      const resizedTone = await page.evaluate((x) => new Promise((resolve) => {
        const canvas = document.querySelector('canvas.waterfall');
        const input = document.querySelector('#waterfall-min');
        const before = canvas.clientHeight;
        const observer = new ResizeObserver(() => {
          if (canvas.clientHeight === before) return;
          observer.disconnect();
          resolve(canvas.getContext('2d').getImageData(x, 3, 1, 1).data[0]);
        });
        observer.observe(canvas);
        setTimeout(() => resolve('no resize'), 3000);
        input.value = '10';
        input.dispatchEvent(new Event('input', { bubbles: true }));
      }), size / 2 + size / 8);
      check('the waterfall keeps its picture when its height changes', resizedTone === wide, `red ${wide} then ${resizedTone}`);
      await weakest.fill('10');
      const rangeError = page.locator('.card.spectrum .field-error');
      check('a range that is not usable is refused with a message and the old one stays',
        (await rangeError.innerText()).includes('-120 to 0 dBFS') && (await tonePixel()) === wide, await rangeError.innerText());
      await weakest.fill('-90');
      await strongest.fill('-40');
      check('the message goes when the range is usable again', (await rangeError.innerText()) === '');
      await sleep(500);
      check('a typed range stays while rows arrive', (await weakest.inputValue()) === '-90' && (await strongest.inputValue()) === '-40',
        `${await weakest.inputValue()} to ${await strongest.inputValue()}`);
      await fit.click();
      await repainted();
      check('Fit to noise floor moves the typed range back onto the floor, keeping its span',
        (await onPeakFloor(50)) && (await tonePixel()) === narrow,
        `${await weakest.inputValue()} to ${await strongest.inputValue()}`);
      await weakest.fill('-120');
      await strongest.fill('0');
      await fit.click();
      await repainted();
      check('fitting a wide range still starts at the noise floor, with the strongest color at 0 dBFS',
        (await onPeakFloor()) && (await strongest.inputValue()) === '0',
        `${await weakest.inputValue()} to ${await strongest.inputValue()}`);
      await weakest.fill('-90');
      await strongest.fill('-40');
      await fit.click();
      await repainted();
      await source.selectOption('average');
      await repainted();
      check('the average in the waterfall is fitted to the mock average floor of -80 dBFS',
        (await weakest.inputValue()) === '-80' && (await strongest.inputValue()) === '-30'
          && (await page.evaluate(() => document.querySelector('canvas.waterfall').dataset.source)) === 'average',
        `${await weakest.inputValue()} to ${await strongest.inputValue()}`);
      await source.selectOption('peak');
      await repainted();
      check('the peak is shown again, on its own floor', await onPeakFloor(), await weakest.inputValue());
      // the mock burst is in one block of 16, 3/8 of the sample rate above the center: column 7N/8 of the plot
      const burstX = await page.evaluate((columns) => {
        const canvas = document.querySelector('canvas.spectrum-line');
        return 46 + ((7 * columns) / 8 + 0.5) / columns * (canvas.clientWidth - 46 - 10);
      }, size);
      await page.locator('canvas.spectrum-line').hover({ position: { x: burstX, y: 100 } });
      const burstText = await readoutText(pointer);
      const burstLevels = burstText.match(/peak (-?\d+), average (-?\d+) dBFS/);
      check('the burst reads -30 dBFS in the peak and 12 dB lower in the average of 16 blocks',
        burstLevels !== null && Number(burstLevels[1]) === -30 && Number(burstLevels[2]) === -42, burstText);
    } else {
      check('the line reports the strongest bin\'s levels and frequency',
        /^Strongest \d+(\.\d+)? MHz -?\d+ dBFS$/.test(summary), summary);
    }
    await page.locator('canvas.spectrum-line').hover({ position: { x: 400, y: 100 } });
    await pointer.filter({ hasText: 'average' }).waitFor();
    check('the pointer reads the levels and frequency of one bin',
      / \d+(\.\d+)? MHz peak -?\d+, average -?\d+ dBFS$/.test(await readoutText(pointer)),
      await pointer.innerText());

    // pressed with the keyboard: the pointer stays on the plot, where it reads the levels
    const hold = page.locator('#spectrum-hold');
    const pauseButton = page.locator('#spectrum-pause');
    const savePicture = page.locator('#spectrum-save');
    const heldLevels = async () => /max (-?\d+), peak (-?\d+), average -?\d+ dBFS$/.exec(await readoutText(pointer));
    const clearShown = await page.locator('#spectrum-hold-clear').isVisible();
    await hold.press('Enter');
    await pointer.filter({ hasText: 'max' }).waitFor();
    await sleep(1000);
    const held = await heldLevels();
    check('Max hold adds a line, and its level to the pointer reading, never under the peak; Clear comes with it',
      !clearShown && (await page.locator('#spectrum-hold-clear').isVisible()) && held !== null && Number(held[1]) >= Number(held[2])
        && (await page.locator('canvas.spectrum-line').getAttribute('data-hold')) === 'true', await readoutText(pointer));

    await pauseButton.press('Enter');
    // a reading changes at most twice a second, so the last one before the pause may still come
    await sleep(600);
    const pausedRows = await waterfallRows();
    const pausedReading = await readoutText(pointer);
    await sleep(1000);
    check('Pause keeps the picture as it is, and offers to resume',
      (await waterfallRows()) === pausedRows && (await readoutText(pointer)) === pausedReading && (await pauseButton.innerText()) === 'Resume'
        && (await hold.isDisabled()), `rows ${pausedRows} then ${await waterfallRows()}`);
    await savePicture.click();
    await page.locator('#field-file-name').fill('Roof 7/8');
    const [picture] = await Promise.all([page.waitForEvent('download'), page.locator('dialog button.primary').click()]);
    const shot = await readPicture(page, picture, [5 / 8 + 0.5 / size, 3 / 4]);
    const [lineWidth, waterfallHeight] = await page.evaluate(() =>
      [document.querySelector('canvas.spectrum-line').clientWidth, document.querySelector('canvas.waterfall').clientHeight]);
    check('Save picture saves the lines and the waterfall as a PNG file under the name typed',
      picture.suggestedFilename() === 'Roof 7-8.png' && shot.width === lineWidth && shot.height === 52 + 240 + waterfallHeight + 30
        && shot.colors > 10 && (!mock || shot.reds[0] > shot.reds[1] + 80), `${picture.suggestedFilename()}, ${JSON.stringify(shot)}`);
    await pauseButton.press('Enter');
    await pauseButton.filter({ hasText: 'Pause' }).waitFor();
    const resumedRows = await waterfallRows();
    await rowsAtLeast(resumedRows + 5);
    check('Resume goes back to what arrives now', resumedRows > pausedRows + 10 && (await hold.isEnabled()), `rows ${pausedRows} then ${resumedRows}`);
    await hold.press('Enter');
    await page.locator('canvas.spectrum-line').hover({ position: { x: 400, y: 100 } });
    await pointer.filter({ hasText: /peak/ }).filter({ hasNotText: 'max' }).waitFor();
    check('Max hold turns off again', (await page.locator('canvas.spectrum-line').getAttribute('data-hold')) === 'false'
      && !(await page.locator('#spectrum-hold-clear').isVisible()));

    await fftSize.selectOption('11');
    status = await statusWhen((latest) => latest.spectrum.parameters.fft_log2 === 11);
    await averaging.filter({ hasText: /^automatic/ }).waitFor();
    check('a change on the page makes the averaging automatic again',
      status.spectrum.parameters.avg_auto === true && (await averaging.innerText()).startsWith('automatic'),
      JSON.stringify(status.spectrum.parameters));

    // a retune starts a new spectrum epoch, so rows of two tunings never share the picture
    await putSpectrum(staticDefaults);
    await rowsAtLeast(5, 1024);
    status = await getStatus();
    epochBefore = status.spectrum.spectrum_epoch;
    rowsBefore = await waterfallRows();
    const centerBefore = status.radio.center_frequency_hz;
    await fetch(`${base}/api/v1/radio`, { method: 'PUT', body: JSON.stringify({ center_frequency_hz: centerBefore + 1000000 }) });
    status = await statusWhen((latest) => latest.spectrum.spectrum_epoch > epochBefore && latest.spectrum.state === 'RUNNING');
    await rowsAtLeast(1, 1024);
    const retuned = status.radio.center_frequency_hz;
    const axisLow = await page.evaluate(() => document.querySelector('canvas.waterfall').dataset.rows);
    check('a retune starts the waterfall again under a new spectrum epoch (UI-05)',
      status.spectrum.spectrum_epoch > epochBefore && Number(axisLow) < rowsBefore, `rows ${rowsBefore} then ${axisLow}`);
    if (mock) {
      const toneMhz = ((retuned + status.radio.sample_rate_sps / 8) / 1e6).toFixed(4).replace(/\.?0+$/, '');
      await spectrumReadout.filter({ hasText: `${toneMhz} MHz` }).waitFor();
      check('the frequency axis follows the retune: the mock tone reads at its new frequency', true);
    }
    await fetch(`${base}/api/v1/radio`, { method: 'PUT', body: JSON.stringify({ center_frequency_hz: centerBefore }) });
    await statusWhen((latest) => latest.radio.center_frequency_hz === centerBefore && latest.spectrum.state === 'RUNNING');
  }

  // decoder card
  if (!before.module?.profile) {
    console.log('skip  decoder card: no module is loaded');
  } else {
    const modeSelect = page.locator('#mode-select');
    const modeButton = page.locator('.card.mode button.primary');
    const listed = await modeSelect.locator('option:not([disabled])').evaluateAll((list) => list.map((option) => option.value));
    const offered = profiles.filter((profile) => profile.loadable && profile.offered).map((profile) => profile.name);
    check('the decoder list offers every installed decoder and no test module (UI-08)',
      offered.every((name) => listed.includes(name)) && listed.every((name) => offered.includes(name)) && !listed.includes('spectrum-v1'),
      `page ${listed}, API ${offered}`);
    check('the card is titled Decoder and starts on the loaded module',
      (await page.locator('.card.mode h2').innerText()) === 'Decoder' && (await modeSelect.inputValue()) === before.module.profile);
    if (before.module.profile === 'null-v1') {
      check('null-v1 is listed and named in the header as no decoder',
        (await modeSelect.locator('option[value="null-v1"]').innerText()) === 'No decoder'
          && (await page.locator('header .headline').first().innerText()) === 'No decoder');
    }

    status = await getStatus();
    const spectrumRunning = status.spectrum.state === 'RUNNING';
    const spectrumEpoch = status.spectrum.spectrum_epoch;
    const rowsBefore = spectrumRunning ? await waterfallRows() : 0;
    const transitionBefore = status.dfx.transition_id;
    check('choosing the loaded module offers to reload it', (await modeButton.innerText()) === 'Reload');
    await modeButton.click();
    if (options.spawn) {
      await page.locator('header .badge.state-switching').waitFor();
      const text = await modeButton.innerText();
      check('a switch shows a switching state with its stage, and the controls are off (UI-05)',
        text.startsWith('Switching') && (await modeButton.isDisabled()), text);
    }
    status = await statusWhen((latest) => latest.dfx.transition_id > transitionBefore && latest.dfx.state !== 'SWITCHING', 15000);
    await page.locator('.card.stream button', { hasText: 'Stop stream' }).waitFor();
    check('a reload from the page loads the module again and starts its stream',
      status.module?.profile === before.module.profile && status.dfx.state === 'ACTIVE', `${status.module?.profile}, ${status.dfx.state}`);
    if (spectrumRunning) {
      await sleep(1000);
      const rowsAfter = await waterfallRows();
      status = await getStatus();
      check('the spectrum keeps its epoch and its waterfall through a decoder switch',
        status.spectrum.spectrum_epoch === spectrumEpoch && rowsAfter > rowsBefore, `rows ${rowsBefore} then ${rowsAfter}`);
    }
    if (before.dfx.state !== 'ACTIVE') {
      await page.locator('.card.stream button', { hasText: 'Stop stream' }).click();
      await page.locator('.card.stream button', { hasText: 'Start stream' }).waitFor();
    }
    status = await getStatus();
    check('the module and the stream state are as before', status.module?.profile === before.module.profile
      && status.dfx.state === before.dfx.state, `${status.module?.profile}, ${status.dfx.state}`);
  }

  // FM radio: fm-v1 loaded from the decoder card, playback, the meters, presets and the park
  if (!profiles.some((profile) => profile.name === 'fm-v1' && profile.loadable) || !before.module?.profile) {
    console.log('skip  FM card: fm-v1 is not installed');
  } else {
    const modeSelect = page.locator('#mode-select');
    const modeButton = page.locator('.card.mode button.primary');
    const fmCard = page.locator('.card.fm');
    const fmText = (id) => page.locator(`#${id}`).innerText();
    const radioBefore = (await getStatus()).radio;
    const profileBefore = before.module.profile;
    check('the FM card is hidden while fm-v1 is not loaded', !(await fmCard.isVisible()));
    await modeSelect.selectOption('fm-v1');
    const stationField = page.locator('#mode-field-station');
    await stationField.waitFor();
    await stationField.fill('');
    await modeButton.click();
    const modeError = page.locator('.card.mode .field.invalid .field-error');
    await modeError.waitFor();
    check('loading fm-v1 asks for the station, its one required parameter', (await modeError.innerText()) === 'enter a number',
      await modeError.innerText());
    await stationField.fill('99.9');
    await modeButton.click();
    status = await statusWhen((latest) => latest.module?.profile === 'fm-v1' && latest.dfx.state === 'ACTIVE', 15000);
    await fmCard.waitFor();
    let fmEpoch = status.dfx.stream_epoch;
    check('the decoder card loads fm-v1 at the station typed, and the FM card appears',
      status.module?.parameters.station_hz === 99900000 && (await fmCard.isVisible()), JSON.stringify(status.module?.parameters));
    check('the decoder settings card shows the station in MHz', (await page.locator('#field-station').inputValue()) === '99.9',
      await page.locator('#field-station').inputValue());

    await page.locator('#fm-play').click();
    await sleep(3000);
    const level = await fmText('fm-level');
    const levelMatch = /RMS (-?[\d.]+), peak (-?[\d.]+) dBFS/.exec(level);
    if (mock) {
      check('the level meter reads the mock tone at full modulation: -4.1 dBFS peak and -7.1 dBFS RMS',
        levelMatch !== null && Math.abs(Number(levelMatch[2]) + 4.08) <= 0.1 && Math.abs(Number(levelMatch[1]) + 7.09) <= 0.1, level);
      check('the signal and swing meters read the frame readouts: -20.0 dBFS and 75.0 kHz',
        (await fmText('fm-signal')) === '-20.0 dBFS' && (await fmText('fm-swing')).startsWith('75.0 kHz, 100 %'),
        `${await fmText('fm-signal')}; ${await fmText('fm-swing')}`);
      check('the frequency offset comes from the status', (await fmText('fm-offset')).startsWith('+250 Hz'), await fmText('fm-offset'));
    } else {
      check('the three meters show readings while playing', levelMatch !== null && (await fmText('fm-signal')).endsWith('dBFS')
        && (await fmText('fm-swing')).includes('kHz'), `${level}; ${await fmText('fm-signal')}; ${await fmText('fm-swing')}`);
    }
    const tooltip = page.locator('#tooltip');
    await page.locator('.meter-row').first().hover();
    await tooltip.waitFor();
    const helpText = await tooltip.innerText();
    await page.mouse.move(0, 0);
    await tooltip.waitFor({ state: 'hidden' });
    check('a tooltip explains a meter and goes when the pointer leaves', helpText.startsWith('How strong the station is'), helpText);
    const beyond = page.locator('.card.radio .outside');
    await beyond.hover();
    await tooltip.waitFor();
    check('settings beyond the rated range are named, with a tooltip',
      (await beyond.innerText()).startsWith("Outside the chip's rated range: Center frequency")
        && (await tooltip.innerText()).includes('325 MHz'), await beyond.innerText());
    await page.mouse.move(0, 0);
    const unexplained = await page.locator('.controls .field label').evaluateAll((labels) => labels
      .filter((label) => getComputedStyle(label).cursor !== 'help').map((label) => label.textContent));
    check('every setting beside the spectrum has a tooltip', unexplained.length === 0, unexplained.join(', '));
    const source = await readFile(new URL('../src/help.ts', import.meta.url), 'utf8');
    const texts = [...source.matchAll(/^  \[.*, ['"](.+)['"]\],$/gm)].map((match) => match[1]);
    const long = texts.filter((text) => text.length > TOOLTIP_MAX);
    check(`no tooltip is longer than ${TOOLTIP_MAX} characters`, texts.length > 30 && long.length === 0, `${texts.length} texts; ${long.join(' | ')}`);
    const changes = await page.evaluate(async () => {
      const counts = {};
      const numbers = ['#fm-queue', '#fm-rate', '#fm-signal-now', '#fm-swing-now', '#fm-level-now',
        '#spectrum-readout .readout-frequency', '#spectrum-readout .readout-level'];
      const observers = numbers.map((selector) => {
        counts[selector] = 0;
        const observer = new MutationObserver(() => counts[selector]++);
        observer.observe(document.querySelector(selector), { subtree: true, childList: true, characterData: true });
        return observer;
      });
      await new Promise((resolve) => setTimeout(resolve, 3000));
      observers.forEach((observer) => observer.disconnect());
      return counts;
    });
    check('live numbers change at most twice a second', Object.values(changes).every((count) => count <= 7) && changes['#fm-queue'] > 0,
      JSON.stringify(changes));
    const queueText = await fmText('fm-queue');
    const queued = Number(/^(\d+) ms/.exec(queueText)?.[1]);
    check('playback runs with no underrun and the queue near its 100 ms target',
      (await fmText('fm-underruns')) === '0' && queued >= 60 && queued <= 140, `${await fmText('fm-underruns')}; ${queueText}`);
    // holding the page's thread keeps frames from being queued while the speaker plays on, as a late network would
    await page.evaluate(() => {
      const until = performance.now() + 400;
      while (performance.now() < until) {
        // waiting on purpose
      }
    });
    await sleep(1500);
    const afterHold = await fmText('fm-queue');
    check('a stall that empties the queue counts one underrun and raises the target by 40 ms',
      (await fmText('fm-underruns')) === '1' && afterHold.includes('target 140 ms'), `${await fmText('fm-underruns')}; ${afterHold}`);
    // the player drops a queue more than 150 ms over its target
    const queueBounded = (text) => {
      const [, ms, target] = /^(\d+) ms, target (\d+) ms/.exec(text) ?? [];
      return Number(ms) <= Number(target) + 150;
    };
    check('the frames held up by the stall do not stay queued', queueBounded(afterHold), afterHold);
    // a suspended context stops its clock while frames keep coming, as an audio device slow to start does
    const droppedMs = async () => Number(/^(\d+) ms$/.exec(await fmText('fm-dropped'))?.[1]);
    const droppedBefore = await droppedMs();
    await page.evaluate(async () => {
      const context = window.audioContexts.at(-1);
      await context.suspend();
      await new Promise((resolve) => setTimeout(resolve, 1000));
      await context.resume();
    });
    await sleep(1500);
    const afterStall = await fmText('fm-queue');
    const droppedAfter = await droppedMs();
    check('audio queued while the audio clock stands still is dropped and shown, with no underrun counted',
      queueBounded(afterStall) && droppedAfter - droppedBefore >= 500 && (await fmText('fm-underruns')) === '1'
        && (await fmText('fm-level')).startsWith('RMS'),
      `${afterHold}, dropped ${droppedBefore} ms -> ${afterStall}, dropped ${droppedAfter} ms; underruns ${await fmText('fm-underruns')}; ${await fmText('fm-level')}`);

    // a non-live parameter restarts the stream under a new epoch while playing
    await page.evaluate(() => {
      const cell = document.querySelector('#fm-level');
      window.levelCleared = false;
      new MutationObserver((_, observer) => {
        if (cell.textContent.includes('no audio yet')) {
          window.levelCleared = true;
          observer.disconnect();
        }
      }).observe(cell, { subtree: true, childList: true, characterData: true });
    });
    const setFrameSamples = (frameSamples) => fetch(`${base}/api/v1/mode/parameters`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ parameters: { frame_samples: frameSamples } }),
    });
    await setFrameSamples(960);
    status = await statusWhen((latest) => latest.dfx.stream_epoch > fmEpoch && latest.dfx.state === 'ACTIVE');
    await sleep(2000);
    const queueAfterEpoch = await fmText('fm-queue');
    check('a new stream epoch drops the queued audio and plays on with no underrun counted (UI-05)',
      (await page.evaluate(() => window.levelCleared)) && (await fmText('fm-underruns')) === '1'
        && /^\d+ ms/.test(queueAfterEpoch) && (await fmText('fm-level')).startsWith('RMS'),
      `level cleared ${await page.evaluate(() => window.levelCleared)}; underruns ${await fmText('fm-underruns')}; ${queueAfterEpoch}`);
    await setFrameSamples(1920);
    status = await statusWhen((latest) => latest.module?.parameters.frame_samples === 1920 && latest.dfx.state === 'ACTIVE');
    fmEpoch = status.dfx.stream_epoch;

    const { radio: fmRadio, spectrum: fmSpectrum } = await getStatus();
    const fmBins = 2 ** fmSpectrum.parameters.fft_log2;
    const lowHz = fmRadio.center_frequency_hz - fmRadio.sample_rate_sps / 2;
    const binAt = (hz) => ((hz - lowHz) / fmRadio.sample_rate_sps) * fmBins;
    const bandBins = Math.min(fmBins, Math.ceil(binAt(108e6))) - Math.max(0, Math.floor(binAt(88e6)));
    const shownBins = await page.evaluate(() => document.querySelector('canvas.waterfall').width);
    check('with fm-v1 loaded the spectrum shows only the FM band', bandBins < fmBins && shownBins === bandBins,
      `${shownBins} of ${fmBins} bins, ${bandBins} in the band`);
    const axisLabels = (await page.locator('canvas.spectrum-line').getAttribute('data-labels')).split(' ').map(Number);
    check('the FM axis is labelled at station frequencies, evenly spaced',
      axisLabels.length >= 5 && axisLabels[0] === 88.1 && axisLabels.every((mhz, index) => Math.round(mhz * 10) % 2 === 1
        && (index < 2 || Math.abs((mhz - axisLabels[index - 1]) - (axisLabels[1] - axisLabels[0])) < 0.01)), axisLabels.join(' '));
    const strongestMhz = Number(/([\d.]+) MHz/.exec(await page.locator('#spectrum-readout').innerText())?.[1]);
    check('the strongest signal is named by its station', Math.round(strongestMhz * 10) % 2 === 1 && Number.isInteger(Math.round(strongestMhz * 1e4) / 1e3),
      `${strongestMhz} MHz`);
    const stationLabels = (await page.locator('canvas.spectrum-line').getAttribute('data-stations')).split(' ');
    check('a received station is labelled on the plot, and the tuned one only by its mark',
      (!mock || stationLabels.includes('101.3')) && !stationLabels.includes('99.9'), stationLabels.join(' '));
    const markAt = await page.locator('.tuned-marker').evaluate((mark) => mark.getBoundingClientRect().left);
    const stationAt = (await plotPoint(99900000)).x;
    check('the station mark is at its frequency on the narrower axis', Math.abs(markAt - stationAt) <= 3, `${markAt.toFixed(1)}, expected ${stationAt.toFixed(1)}`);
    const tunedMark = page.locator('.tuned-marker');
    check('the spectrum marks the station', (await tunedMark.innerText()) === '99.9 MHz', await tunedMark.innerText());
    const point = await plotPoint(100230000);
    await page.mouse.move(point.x, point.y);
    await page.locator('#spectrum-pointer', { hasText: 'Click to tune 100.3 MHz' }).waitFor();
    await page.mouse.click(point.x, point.y);
    await page.mouse.move(0, 0);
    status = await statusWhen((latest) => latest.module?.parameters.station_hz === 100300000);
    await tunedMark.filter({ hasText: '100.3 MHz' }).waitFor();
    check('a click on the spectrum tunes the nearest station, and the mark follows', status.module?.parameters.station_hz === 100300000,
      String(status.module?.parameters.station_hz));
    await page.locator('.card.fm .field.station button.step', { hasText: '+' }).click();
    status = await statusWhen((latest) => latest.module?.parameters.station_hz === 100500000);
    check('+ beside the station steps to the next station and tunes', status.module?.parameters.station_hz === 100500000,
      String(status.module?.parameters.station_hz));
    await page.locator('#fm-station').fill('99.9');
    await page.locator('#fm-station').press('Enter');
    status = await statusWhen((latest) => latest.module?.parameters.station_hz === 99900000);
    check('Enter in the station field tunes', status.module?.parameters.station_hz === 99900000);

    /* Presses a skip button; returns the station tuned to, or the one before when none was */
    const skipTo = async (id, from) => {
      await page.locator(`#${id}`).click();
      const hz = (await statusWhen((latest) => latest.module?.parameters.station_hz !== from, 3000)).module?.parameters.station_hz;
      await page.locator('.card.fm .result.ok', { hasText: `Tuned to ${mega(hz)} MHz` }).waitFor();
      // off until the tune is over, and a station typed before that is not sent
      await page.locator('#fm-next:enabled').waitFor();
      return hz;
    };
    const isStation = (hz) => Number.isInteger((hz - 100000) / 200000);
    const above = await skipTo('fm-next', 99900000);
    check('Next station skips to one that is received', mock ? above === 101300000 : above !== 99900000 && isStation(above), String(above));
    const below = await skipTo('fm-previous', above);
    check('Previous station skips the other way', below !== above && isStation(below) && (!mock || below < above), String(below));
    await page.locator('#fm-station').fill('99.9');
    await page.locator('#fm-station').press('Enter');
    await statusWhen((latest) => latest.module?.parameters.station_hz === 99900000);

    const preset = page.locator('.card.fm .preset', { hasText: '99.9' });
    /* Saves or renames the station's preset under a name; returns what its button says then */
    const namePreset = async (button, name) => {
      await page.locator('.card.fm .preset-bar > button', { hasText: button }).click();
      await page.locator('#field-name').fill(name);
      await page.locator('#field-name').press('Enter');
      await page.locator('dialog').waitFor({ state: 'detached' });
      await preset.waitFor();
      await sleep(100);
      return preset.innerText();
    };
    const named = [await namePreset('Save as preset', 'Rock'), await namePreset('Rename preset', '99.9 The Rock'), await namePreset('Rename preset', '')];
    check('a preset is saved under a name, renamed, and shown by its frequency when it has none',
      named.join(', ') === '99.9 Rock, 99.9 The Rock, 99.9 MHz', named.join(', '));
    await page.locator('#fm-station').fill('99.7');
    await page.locator('.card.fm button', { hasText: 'Tune' }).click();
    status = await statusWhen((latest) => latest.module?.parameters.station_hz === 99700000);
    check('Tune sets the station without a new epoch', status.module?.parameters.station_hz === 99700000
      && status.dfx.stream_epoch === fmEpoch, `${status.module?.parameters.station_hz}, epoch ${status.dfx.stream_epoch}`);
    await preset.click();
    status = await statusWhen((latest) => latest.module?.parameters.station_hz === 99900000);
    check('a saved preset tunes back to its station', status.module?.parameters.station_hz === 99900000);

    await page.locator('.card.fm button', { hasText: 'Reduce interference' }).click();
    const parkResult = page.locator('.card.fm .result.ok', { hasText: 'Center moved' });
    await parkResult.waitFor({ timeout: 10000 });
    status = await getStatus();
    check('Reduce interference moves the center to the quietest spot near 98.0 MHz',
      mock ? status.radio.center_frequency_hz === 97400000 : (await parkResult.innerText()) === `Center moved to ${mega(Math.round(status.radio.center_frequency_hz / 1000) * 1000)} MHz.`,
      await parkResult.innerText());

    // out of range at 3.84 MSPS from every spot near 98.0 MHz
    const farHz = 95100000;
    const wide = status.radio;
    await page.locator('#fm-station').fill('95.1');
    await page.locator('#fm-station').press('Enter');
    await statusWhen((latest) => latest.module?.parameters.station_hz === farHz);
    await page.locator('#field-sample-rate').fill('3.84');
    await page.locator('.card.radio button', { hasText: 'Apply' }).click();
    const applied = page.locator('.card.radio .result', { hasText: 'Applied.' });
    await applied.waitFor({ timeout: 10000 });
    status = await getStatus();
    const stationOffset = Math.abs(status.radio.center_frequency_hz - farHz);
    check('a sample rate too narrow for the station is applied: the center moves, the station stays, and the page says so',
      status.radio.sample_rate_sps === 3840000 && status.module?.parameters.station_hz === farHz
        && stationOffset >= 149000 && stationOffset <= 1820100 && /Center moved to [\d.]+ MHz/.test(await applied.innerText()),
      `center ${status.radio.center_frequency_hz}; ${await applied.innerText()}`);
    check('the RF bandwidth narrows with the rate, the page says so, and no aliasing note is left',
      status.radio.rf_bandwidth_hz === 3840000 && (await page.locator('#field-rf-bandwidth').inputValue()) === '3.84'
        && (await applied.innerText()).startsWith('Applied. RF bandwidth narrowed to 3.84 MHz. Center moved')
        && !(await page.locator('.card.radio .warnings').innerText()).includes('aliasing'),
      `${status.radio.rf_bandwidth_hz} Hz; ${await applied.innerText()}; ${await page.locator('.card.radio .warnings').innerText()}`);
    await page.locator('#field-sample-rate').fill(mega(wide.sample_rate_sps));
    await page.locator('.card.radio button', { hasText: 'Apply' }).click();
    await page.locator('.card.radio .result', { hasText: 'RF bandwidth widened' }).waitFor({ timeout: 10000 });
    status = await getStatus();
    check('the rate from before brings its RF bandwidth back',
      status.radio.sample_rate_sps === wide.sample_rate_sps && status.radio.rf_bandwidth_hz === wide.rf_bandwidth_hz,
      `${status.radio.sample_rate_sps}, ${status.radio.rf_bandwidth_hz}`);
    await fetch(`${base}/api/v1/radio`, { method: 'PUT', body: JSON.stringify({ center_frequency_hz: wide.center_frequency_hz }) });
    await preset.click();
    await statusWhen((latest) => latest.module?.parameters.station_hz === 99900000);

    await page.locator('#fm-record', { hasText: 'Record audio' }).click();
    await page.locator('dialog button.primary').click();
    await sleep(1000);
    await page.locator('#fm-play').click();
    await page.locator('#fm-underruns', { hasText: 'not playing' }).waitFor();
    check('Stop ends playback', true);
    await page.locator('.card.fm .preset-remove').first().click();
    await preset.waitFor({ state: 'detached' });
    await sleep(1000);

    await modeSelect.selectOption(profileBefore);
    const [file] = await Promise.all([page.waitForEvent('download', { timeout: 15000 }), modeButton.click()]);
    const sound = await readWav(file);
    check('a recording goes on when playback stops, and is saved as a WAV file when another decoder loads (NBFM-04)',
      /^plutosky-\d{8}T\d{6}Z-99\.9MHz-fm\.wav$/.test(file.suggestedFilename()) && sound !== null && sound.length >= 1.8 * 48000
        && sound.some((sample) => sample !== 0), `${file.suggestedFilename()}, ${sound?.length} samples`);
    status = await statusWhen((latest) => latest.module?.profile === profileBefore && latest.dfx.state === 'ACTIVE', 15000);
    await fmCard.waitFor({ state: 'hidden' });
    check('the FM card hides again once another decoder is loaded', !(await fmCard.isVisible()));
    await rowsAtLeast(1, fmBins);
    check('the spectrum shows its full span again', (await waterfallWidth()) === fmBins, `${await waterfallWidth()} of ${fmBins} bins`);
    await modeSelect.selectOption('fm-v1');
    check('choosing fm-v1 again fills in the last station used',
      (await page.locator('#mode-field-station').inputValue()) === '99.9', await page.locator('#mode-field-station').inputValue());
    await modeSelect.selectOption(profileBefore);
    await fetch(`${base}/api/v1/radio`, {
      method: 'PUT',
      body: JSON.stringify({ center_frequency_hz: radioBefore.center_frequency_hz, sample_rate_sps: radioBefore.sample_rate_sps,
        rf_bandwidth_hz: radioBefore.rf_bandwidth_hz }),
    });
  }

  // recorder card (UI-10, IQ-02, IQ-03)
  status = await getStatus();
  if (!status.capabilities.captures) {
    check('the recorder card says the board cannot record', (await page.locator('.card.recorder .outlook').innerText()) === 'This board cannot record.');
  } else {
    const recorder = (selector) => page.locator(`.card.recorder ${selector}`);
    const recordButton = page.locator('#recorder-record', { hasText: 'Record raw signal' });
    const stopButton = page.locator('#recorder-record', { hasText: 'Stop recording' });
    const downloads = [];
    page.on('download', (download) => downloads.push(download));
    const nextDownload = async (suffix, timeoutMs = 30000) => {
      const ends = Date.now() + timeoutMs;
      while (Date.now() < ends) {
        const found = downloads.find((download) => download.suggestedFilename().endsWith(suffix));
        if (found) {
          downloads.splice(downloads.indexOf(found), 1);
          return found;
        }
        await sleep(100);
      }
      return null;
    };
    const captureWhen = async (test, timeoutMs = 60000) => statusWhen((latest) => latest.capture !== null && test(latest.capture), timeoutMs);
    const rateBefore = status.radio.sample_rate_sps;
    const putRate = (rate) => fetch(`${base}/api/v1/radio`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sample_rate_sps: rate }),
    });
    // the link keeps up at 4 MSPS, so a recording ends where the test says; the mock, which writes every sample, keeps pace
    await putRate(4000000);
    status = await getStatus();

    const details = page.locator('.card.recorder-details table.values');
    const startWindow = page.locator('dialog');
    const idAtFirst = (await getStatus()).capture?.capture_id ?? 0;
    await recordButton.click();
    await startWindow.waitFor();
    const outlook = await startWindow.locator('.hint').last().innerText();
    await page.locator('#field-length').fill('-1');
    await startWindow.locator('button.primary').click();
    const refusal = await startWindow.locator('.field-error').filter({ hasText: 'length' }).innerText();
    await page.locator('#field-length').fill('');
    await page.keyboard.press('Escape');
    await startWindow.waitFor({ state: 'detached' });
    check('Record raw signal asks in a window, which gives the data rate and refuses a bad length; closed, it records nothing',
      /^Records [\d.]+ MB\/s/.test(outlook) && refusal === 'enter a length above 0' && !(await recordButton.isDisabled())
        && (await stopButton.count()) === 0 && ((await getStatus()).capture?.capture_id ?? 0) === idAtFirst, `${outlook}; ${refusal}`);

    /* Records with the given length, note and file name; returns the finished capture and its two downloads */
    const recordOnce = async (seconds, note, during, name = '') => {
      const idBefore = (await getStatus()).capture?.capture_id ?? 0;
      await recordButton.click();
      await page.locator('#field-file-name').fill(name);
      await page.locator('#field-length').fill(seconds);
      await page.locator('#field-note').fill(note);
      await startWindow.locator('button.primary').click();
      const data = await nextDownload('.sigmf-data');
      if (during) await during();
      const capture = (await captureWhen((latest) => latest.capture_id > idBefore && latest.state === 'done')).capture;
      const meta = await nextDownload('.sigmf-meta');
      return { capture, data, meta };
    };
    const fileSize = async (download) => (download ? (await stat(await download.path())).size : -1);
    const metaOf = async (download) => (download ? JSON.parse(await readFile(await download.path(), 'utf8')) : {});

    if (options.spawn) {
      const { capture, data, meta } = await recordOnce('1', 'ui-test gap');
      const text = await recorder('.result').innerText();
      const exact = (await details.innerText()).replace(/\s+/g, ' ');
      check('a recording that loses samples says so in one sentence, the diagnostics how many and why (UI-10)',
        capture.end_reason === 'samples_lost' && /^Ended early after [\d.]+ s: samples were lost\.$/.test(text)
          && (await recorder('.result.error').count()) === 1 && exact.includes(`${capture.lost_samples.toLocaleString('en-US')} samples`)
          && exact.includes('DMA refilled late'), `${text}; ${exact}`);
      check('the saved file ends at the sample before the gap',
        (await fileSize(data)) === capture.samples * 4, `${await fileSize(data)} bytes, ${capture.samples} samples`);
      check('the metadata places the gap', (await metaOf(meta)).global?.['plutosky:lost_at_sample'] === capture.samples);
    }

    {
      const { capture, data, meta } = await recordOnce('0.25', 'ui-test limit', undefined, 'Roof antenna 7/8 caf\u00e9');
      const expectedSamples = Math.round(0.25 * capture.sample_rate_sps);
      check('Record starts a recording whose data the browser saves under its file name (IQ-02)',
        data !== null && data.suggestedFilename() === `${capture.file_name}.sigmf-data`, data?.suggestedFilename());
      check('both files have the name typed, without the characters a file system or the service refuses',
        data?.suggestedFilename() === 'Roof antenna 7-8 caf-.sigmf-data' && meta?.suggestedFilename() === 'Roof antenna 7-8 caf-.sigmf-meta',
        `${data?.suggestedFilename()}, ${meta?.suggestedFilename()}`);
      check('a recording with a length ends there, and the page says so',
        capture.end_reason === 'limit' && capture.samples === expectedSamples
          && /^Saved [\d.]+ s, [\d.]+ MB\.$/.test(await recorder('.result').innerText()), `${capture.end_reason}, ${capture.samples}`);
      check('the saved data holds every sample', (await fileSize(data)) === expectedSamples * 4, `${await fileSize(data)} bytes`);
      const metadata = await metaOf(meta);
      check('the metadata is saved by itself, with the note, the rate and the sample count (IQ-03)',
        meta !== null && meta.suggestedFilename() === `${capture.file_name}.sigmf-meta`
          && metadata.global?.['core:description'] === 'ui-test limit' && metadata.global?.['core:sample_rate'] === capture.sample_rate_sps
          && metadata.global?.['plutosky:samples'] === expectedSamples, JSON.stringify(metadata.global ?? {}));
      check('a Save metadata link stays in the diagnostics',
        (await page.locator('.card.recorder-details .meta-link').getAttribute('href')) === capture.meta_url);
    }

    {
      const radioHeld = page.locator('.card.radio .result.note', { hasText: 'Locked while recording' });
      let heldShown = false;
      let applyOff = false;
      let progressShown = '';
      let stateShown = '';
      const { capture, data } = await recordOnce('', 'ui-test stop', async () => {
        await captureWhen((latest) => latest.state === 'recording', 15000);
        await frequency.fill(mega(status.radio.center_frequency_hz + 1e6));
        await sleep(1500);
        heldShown = await radioHeld.isVisible();
        applyOff = await radioApply.isDisabled();
        stateShown = await recorder('#recorder-state').innerText();
        progressShown = await details.innerText();
        await page.locator('.card.radio button', { hasText: 'Revert' }).click();
        await stopButton.click();
      });
      check('while recording the radio card is held and Apply is off, even with an edit',
        heldShown && applyOff, `note ${heldShown}, Apply off ${applyOff}`);
      check('the card shows the time and size recorded, and nothing more; the exact progress is in the diagnostics',
        /^[\d.]+ m?s, [\d.]+ MB$/.test(stateShown) && (await recorder('table').count()) === 0 && progressShown.includes('Signal captured') && progressShown.includes('samples') && /Buffer\s+[\d.]+ MiB of [\d.]+ MiB/.test(progressShown),
        `${stateShown}; ${progressShown.replace(/\s+/g, ' ')}`);
      check('Stop ends the recording, and the page says so (UI-10)',
        capture.end_reason === 'stopped' && (await recorder('.result').innerText()).startsWith('Saved'), capture.end_reason);
      check('the saved data holds every captured sample', (await fileSize(data)) === capture.samples * 4,
        `${await fileSize(data)} bytes, ${capture.samples} samples`);
      if (!mock) {
        check('a recording the link kept up with does not count as the link\'s speed',
          (await page.evaluate(() => localStorage.getItem('plutosky.recorder.linkRate'))) === null);
      }
      check('after the recording the radio card is free again and Record is offered',
        !(await radioHeld.isVisible()) && (await recordButton.isEnabled()));
    }
    {
      const other = await browser.newPage();
      await other.goto(`${base}/`);
      await other.locator('header .badge[data-link="live"]').waitFor();
      await other.locator('.card.recorder-details').waitFor({ state: 'attached' });
      await sleep(500);
      const said = await other.locator('.card.recorder .card-content').textContent();
      check('a page says nothing of a recording it did not start; its diagnostics do',
        said === 'Record raw signal' && /Ended\s*stopped/.test(await other.locator('.card.recorder-details').textContent()), said);
      await other.close();
    }
    {
      // a link said to carry 12 MB/s is too slow for 4 MSPS, 16 MB/s, once the buffer is full
      const linkRateKey = 'plutosky.recorder.linkRate';
      await page.evaluate((key) => localStorage.setItem(key, '12000000'), linkRateKey);
      const expected = (text) => page.locator('#recorder-outlook', { hasText: text }).waitFor().then(() => true, () => false);
      const offer = page.locator('dialog .offer');
      const settings = async () => {
        const { radio } = await getStatus();
        return `${radio.sample_rate_sps}, ${radio.rf_bandwidth_hz}, ${radio.center_frequency_hz}`;
      };
      const settingsBefore = await settings();
      await recordButton.click();
      const endless = (await expected('too fast for the link')) && (await offer.isVisible());
      await page.locator('#field-length').fill('1');
      const fitting = (await expected(/^Records 16 MB\/s\.$/)) && !(await offer.isVisible());
      await page.locator('#field-length').fill('130');
      const warned = await expected(/^Records 16 MB\/s, too fast for the link: ends after about [\d.]+ (s|min \d+ s)\.$/);
      const offered = Number(/^Record at ([\d.]+) MSPS instead, which fits$/.exec(await offer.innerText())?.[1]) * 1e6;
      await page.locator('#recorder-lower-rate').check();
      const settled = await expected(`Records ${Number(((offered * 4) / 1e6).toFixed(1))} MB/s.`);
      check('the window warns of a length the link cannot carry and offers a sample rate that fits; a length that fits has no warning',
        endless && fitting && warned && settled && offered >= 2400000 && offered < 4000000 && offered % 480000 === 0,
        `${endless} ${fitting} ${warned} ${settled}; ${offered}`);
      await startWindow.locator('button.primary').click();
      await nextDownload('.sigmf-data');
      const { capture } = await captureWhen((latest) => latest.state === 'recording', 15000);
      check('the recording then runs at the rate offered, for the length typed',
        Math.abs(capture.sample_rate_sps - offered) <= 10 && capture.max_samples === 130 * capture.sample_rate_sps,
        `${capture.sample_rate_sps} SPS, ${capture.max_samples} samples`);
      await stopButton.click();
      await captureWhen((latest) => latest.capture_id === capture.capture_id && latest.state === 'done');
      await nextDownload('.sigmf-meta');
      const endedWith = page.locator('.card.recorder .result', { hasText: 'Back to' });
      await endedWith.waitFor();
      check('after it the radio has its rate, bandwidth and center back, and the card says so',
        /^Saved [\d.]+ s, [\d.]+ MB\. Back to 4 MSPS\.$/.test(await endedWith.innerText()) && (await settings()) === settingsBefore,
        `${await endedWith.innerText()}; ${settingsBefore} then ${await settings()}`);
      await page.evaluate((key) => localStorage.removeItem(key), linkRateKey);
    }
    await putRate(rateBefore);
  }

  check('the page logged no errors', pageErrors.length === 0, pageErrors.join(' | '));
  await browser.close();
  return true;
}

/* Opens the page of a service in DEGRADED, where no module is loaded, and runs the checks on it; true when they ran to the end */
async function withDegraded(faults, port, manifest, checks) {
  const { child, base } = await spawnService(faults, port, manifest);
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 1000 } });
    page.setDefaultTimeout(8000);
    const pageErrors = [];
    page.on('pageerror', (error) => pageErrors.push(String(error)));
    await page.goto(`${base}/`);
    await page.locator('header .badge[data-link="live"]').waitFor();
    await checks(page, base, page.locator('#switch-failure'));
    check('the page in DEGRADED raised no errors', pageErrors.length === 0, pageErrors.join(' | '));
    return true;
  } catch (error) {
    console.error(`ui-test: the DEGRADED checks stopped early: ${error.message.split('\n')[0]}`);
    return false;
  } finally {
    await browser.close();
    child.kill();
  }
}

/* The page while no module is loaded: after a switch with nothing to restore, and with module files the board cannot use */
async function runDegraded() {
  const badge = (page) => page.locator('header .badge').innerText();
  const first = await withDegraded({ PLUTOSKY_FAKE_FAULTS: 'load:2,load:3,load:4' }, Number(options.port) + 1, undefined,
    async (page, base, banner) => {
      await fetch(`${base}/api/v1/mode`, { method: 'POST', body: JSON.stringify({ profile: 'null-v1' }) });
      const message = 'No decoder could be loaded. Choose one to try again, or restart the board.';
      await banner.filter({ hasText: 'Choose one' }).waitFor();
      check('with no module left the page says so in one line, with what to do',
        (await shownLine(banner)) === message && (await badge(page)) === 'Degraded', await shownLine(banner));
      await banner.locator('summary').click();
      const detail = await banner.locator('.detail').innerText();
      check('its details give the failing stage, the whole reason and the kernel log (UI-06)',
        detail.includes('Loading null-v1 failed at APPLY_OVERLAY') && detail.includes('Input/output error; restoring null-v1 failed too')
          && detail.includes('kernel log'), detail);
      await page.reload();
      await banner.filter({ hasText: 'Choose one' }).waitFor();
      check('the message is there again after the page is reloaded', (await shownLine(banner)) === message, await shownLine(banner));
      await page.locator('#mode-select').selectOption('null-v1');
      await page.locator('.card.mode button.primary').click();
      await page.locator('header .badge', { hasText: 'Connected' }).waitFor();
      check('a decoder chosen on the page loads, and the message goes', !(await banner.isVisible()), await badge(page));
    });
  const folder = await mkdtemp(join(tmpdir(), 'ui-test-'));
  try {
    const manifest = join(folder, 'manifest.json');
    await writeFile(manifest, '{');
    const second = await withDegraded({}, Number(options.port) + 2, manifest, async (page, base, banner) => {
      await banner.filter({ hasText: 'SD card' }).waitFor();
      const text = await shownLine(banner);
      const detail = await banner.locator('.detail').textContent();
      check('with module files the board cannot use the page says what to do, with the reason in the details (UI-06, OPS-07)',
        text === 'No decoder could be loaded. Restart the board, or write its SD card again.'
          && detail.includes('failed at LOAD_RM') && detail.includes('not valid JSON'), `${text}; ${detail}`);
      check('the decoder card offers no empty list',
        !(await page.locator('#mode-select').isVisible()) && (await page.locator('.card.mode .summary').innerText()).includes('No decoders available'));
      const rows = () => page.evaluate(() => Number(document.querySelector('canvas.waterfall').dataset.rows));
      const before = await rows();
      await sleep(1000);
      check('the spectrum runs on', (await rows()) > before, `${before} rows, then ${await rows()}`);
    });
    const copy = join(folder, 'modules');
    await cp(dirname(options['dfx-manifest']), copy, { recursive: true });
    const copied = join(copy, basename(options['dfx-manifest']));
    await writeFile(join(copy, JSON.parse(await readFile(copied, 'utf8')).modules.null_v1.partial), 'damaged');
    const third = await withDegraded({}, Number(options.port) + 4, copied, async (page, base, banner) => {
      await banner.filter({ hasText: 'SD card' }).waitFor();
      const text = await shownLine(banner);
      check('with only the default decoder damaged the page offers the others, and no restart, which would not help (OPS-07)',
        text === "No decoder could be loaded. Choose another one, or write the board's SD card again.", text);
      await page.locator('#mode-select').selectOption('fm-v1');
      await page.locator('#mode-field-station').fill('95.1');
      await page.locator('.card.mode button.primary').click();
      await page.locator('header .badge', { hasText: 'Connected' }).waitFor();
      check('an intact decoder loads from there, and the message goes', !(await banner.isVisible()), await badge(page));
    });
    return first && second && third;
  } finally {
    await rm(folder, { recursive: true });
  }
}

/* The page while its service is killed and started again: with the module saved for the restart, then without */
async function runRestart() {
  const port = Number(options.port) + 3;
  const folder = await mkdtemp(join(tmpdir(), 'ui-test-'));
  const start = (extra) => spawnService({}, port, undefined, extra);
  const resume = ['--resume-file', join(folder, 'resume.json')];
  const kill = async (child) => {
    const ended = new Promise((resolve) => child.once('exit', resolve));
    child.kill('SIGKILL');
    await ended;
  };
  const browser = await chromium.launch();
  let { child, base } = await start(resume);
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 1000 } });
    page.setDefaultTimeout(8000);
    const play = page.locator('#fm-play');
    const queue = () => page.locator('#fm-queue').textContent();
    const live = page.locator('header .badge[data-link="live"]');
    await page.goto(`${base}/`);
    await live.waitFor();
    await fetch(`${base}/api/v1/mode`, { method: 'POST', body: JSON.stringify({ profile: 'fm-v1', parameters: { station_hz: 95100000 } }) });
    await play.click();
    await sleep(1500);
    check('audio plays before the service is killed', (await queue()).includes('ms, target'), await queue());
    await kill(child);
    await page.locator('header .badge:not([data-link="live"])').waitFor();
    ({ child } = await start(resume));
    await live.waitFor();
    await play.filter({ hasText: 'Stop' }).waitFor();
    await sleep(1500);
    const queued = Number(/^(\d+) ms/.exec(await queue())?.[1]);
    const station = await page.locator('#fm-station').inputValue();
    check('after a service crash FM plays on at its station without a click (OPS-07)', queued >= 40 && queued <= 200 && station === '95.1',
      `${await queue()}; ${station}`);
    await kill(child);
    await page.locator('header .badge:not([data-link="live"])').waitFor();
    ({ child } = await start([]));
    await live.waitFor();
    await page.locator('header .badge', { hasText: 'Connected' }).waitFor();
    await fetch(`${base}/api/v1/mode`, { method: 'POST', body: JSON.stringify({ profile: 'fm-v1', parameters: { station_hz: 95100000 } }) });
    await play.waitFor();
    check('when the service comes back without FM the sound is off until Play is pressed', (await play.innerText()) === 'Play', await play.innerText());
    return true;
  } catch (error) {
    console.error(`ui-test: the restart checks stopped early: ${error.message.split('\n')[0]}`);
    return false;
  } finally {
    await browser.close();
    child.kill();
    await rm(folder, { recursive: true });
  }
}

/* Records the mock's tone through a WebSocket that loses frames and closes; true when the checks ran to the end */
async function runFmRecording() {
  const { child, base } = await spawnService({}, Number(options.port) + 5);
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 1000 } });
    page.setDefaultTimeout(8000);
    let losing = 0;
    let withRows = false;
    let socket = null;
    await page.routeWebSocket(/.*/, (route) => {
      socket = route;
      route.connectToServer().onMessage((message) => {
        // byte 2 is the frame type: 1 is a frame of the decoder, 2 a row of the spectrum
        if (losing > 0 && typeof message !== 'string' && message[2] === 1) losing--;
        else if (!withRows && typeof message !== 'string' && message[2] === 2) return;
        else route.send(message);
      });
    });
    const put = (parameters) => fetch(`${base}/api/v1/mode/parameters`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ parameters }),
    });
    const live = page.locator('header .badge[data-link="live"]');
    const record = page.locator('#fm-record');
    const shown = page.locator('#fm-record-state');
    const window = page.locator('dialog');
    const lengthInput = page.locator('#field-length');
    /* Starts a recording under this name and of this length in minutes, both as typed */
    const start = async (name = '', minutes = '') => {
      await record.click();
      await page.locator('#field-file-name').fill(name);
      await lengthInput.fill(minutes);
      await window.locator('button.primary').click();
      await window.waitFor({ state: 'detached' });
    };
    let savedAs = '';
    /* Waits for the file of a recording that ends by itself, or of one it stops */
    const saved = async (ending = () => record.click()) => {
      const [file] = await Promise.all([page.waitForEvent('download'), ending()]);
      await shown.filter({ hasText: 'Saved' }).waitFor();
      savedAs = file.suggestedFilename();
      return readWav(file);
    };
    // the mock repeats one tone every 48 samples, so each sample tells where in the stream it belongs
    const keepsTime = (sound) => {
      const tone = sound.subarray(0, 48);
      return sound.every((sample, i) => sample === tone[i % 48] || sample === 0);
    };
    const silentSamples = (sound) => {
      let longest = 0;
      for (let i = 0, run = 0; i < sound.length; i++) {
        run = sound[i] === 0 ? run + 1 : 0;
        longest = Math.max(longest, run);
      }
      return longest;
    };
    await page.goto(`${base}/`);
    await live.waitFor();
    await fetch(`${base}/api/v1/mode`, { method: 'POST', body: JSON.stringify({ profile: 'fm-v1', parameters: { station_hz: 95100000 } }) });
    await page.locator('#fm-volume').fill('0');
    await page.locator('#fm-next').click();
    const nothing = page.locator('.card.fm .result.note');
    await nothing.waitFor();
    check('with no other station received Next station says so and tunes nowhere',
      (await nothing.innerText()) === 'No other station received.' && (await page.locator('#fm-station').inputValue()) === '95.1',
      await nothing.innerText());
    withRows = true;

    await record.click();
    const refusals = [];
    for (const minutes of ['abc', '0', '241']) {
      await lengthInput.fill(minutes);
      await window.locator('button.primary').click();
      refusals.push(await window.locator('.field-error').filter({ hasText: 'minutes' }).innerText());
    }
    await lengthInput.fill('');
    await window.locator('button', { hasText: 'Cancel' }).click();
    await window.waitFor({ state: 'detached' });
    check('Record audio asks in a window, which refuses a bad length; cancelled, it records nothing',
      refusals.every((text) => text === 'enter up to 240 minutes') && (await record.innerText()) === 'Record audio' && (await shown.innerText()) === '',
      refusals.join('; '));
    const timed = await saved(() => start('', '0.02'));
    check('a recording with a length ends there and is saved by itself, under the general name',
      timed?.length === 57600 && (await shown.innerText()) === 'Saved 1.2 s.' && (await record.innerText()) === 'Record audio'
        && /^plutosky-\d{8}T\d{6}Z-95\.1MHz-fm\.wav$/.test(savedAs), `${timed?.length} samples; ${await shown.innerText()}; ${savedAs}`);

    await start('Morning show 7/8.wav');
    await sleep(1500);
    const progress = await shown.innerText();
    check('while recording the card shows its length and size, and offers to stop',
      /^[12]\.\d s, 0\.\d MB$/.test(progress) && (await record.innerText()) === 'Stop recording', progress);
    losing = 5;
    await sleep(1000);
    let dialog = '';
    page.once('dialog', async (shownDialog) => {
      dialog = shownDialog.type();
      await shownDialog.dismiss();
    });
    // Playwright's close() shows no dialog here; a reload refused in the dialog never ends, so it times out
    await page.reload({ timeout: 1000 }).catch(() => {});
    check('leaving the page while it records asks first', dialog === 'beforeunload', dialog);
    let sound = await saved();
    check('Stop saves at once under the name typed before the start, made safe for a file',
      savedAs === 'Morning show 7-8.wav', savedAs);
    const peak = sound ? 20 * Math.log10(Math.max(...sound.subarray(0, 4800)) / 32768) : NaN;
    check('with the sound off and the volume at 0 the file holds the sound at the decoder\'s level (NBFM-04)',
      sound !== null && Math.abs(peak + 4.08) <= 0.1, `${sound?.length} samples, peak ${peak.toFixed(2)} dBFS`);
    check('lost frames are silent in the file, as long as they were, and the page says so',
      sound !== null && Math.abs(silentSamples(sound) - 5 * 1920) <= 2 && keepsTime(sound)
        && /^Saved \d\.\d s\. 0\.2 s is missing\.$/.test(await shown.innerText()),
      `${sound && silentSamples(sound)} silent samples; in time ${sound && keepsTime(sound)}; ${await shown.innerText()}`);

    await start();
    await sleep(500);
    await socket.close();
    await page.locator('header .badge:not([data-link="live"])').waitFor();
    await live.waitFor();
    await sleep(500);
    await put({ frame_samples: 960 });
    await sleep(1000);
    sound = await saved();
    const ending = await shown.innerText();
    check('a recording goes on through a lost connection, silent for that time, and through a new stream epoch',
      sound !== null && sound.length > 48000 && silentSamples(sound) > 1920
        && /^Saved [\d.]+ s\. Some sound is missing: the stream restarted\.$/.test(ending), `${sound?.length} samples; ${ending}`);

    // a raw recording at the rate offered for a slow link, which moves the center to keep the station
    const radioNow = async () => {
      const { radio, module } = await (await fetch(`${base}/api/v1/status`)).json();
      return { rate: radio.sample_rate_sps, width: radio.rf_bandwidth_hz, center: radio.center_frequency_hz, station: module.parameters.station_hz };
    };
    await page.evaluate(() => localStorage.setItem('plutosky.recorder.linkRate', '24500000'));
    await page.locator('.card.recorder button.fold').click();
    const recordLowered = async () => {
      await page.locator('#recorder-record').click();
      await page.locator('#recorder-lower-rate').check();
      await window.locator('button.primary').click();
      await page.locator('#recorder-state', { hasText: 'MB' }).waitFor();
      const during = await radioNow();
      await page.locator('#recorder-record', { hasText: 'Stop recording' }).click();
      const result = page.locator('.card.recorder .result', { hasText: 'Back to' });
      await result.waitFor();
      return { during, after: await radioNow(), text: await result.innerText() };
    };
    // 4.9 MHz from the station: in range at 30.72 MSPS, out of it at the 5.28 MSPS offered
    await fetch(`${base}/api/v1/radio`, { method: 'PUT', body: JSON.stringify({ center_frequency_hz: 100000000 }) });
    const first = await radioNow();
    const moved = await recordLowered();
    check('a raw recording at the lower rate offered moves the center for the station, and both go back after it',
      moved.during.rate === 5280000 && moved.during.center !== first.center && moved.during.station === first.station
        && JSON.stringify(moved.after) === JSON.stringify(first) && moved.text.endsWith('Back to 30.72 MSPS.'), JSON.stringify([first, moved]));
    await page.route('**/api/v1/radio', (route) =>
      route.request().postData()?.includes('center_frequency_hz')
        ? route.fulfill({ status: 409, contentType: 'application/json', body: '{"error":{"code":"wrong_state","message":"out of range"}}' })
        : route.continue());
    const kept = await recordLowered();
    check('when the center from before is refused, the rate and bandwidth still go back',
      kept.after.rate === first.rate && kept.after.width === first.width && kept.after.station === first.station, JSON.stringify(kept));
    return true;
  } catch (error) {
    console.error(`ui-test: the recording checks stopped early: ${error.message.split('\n')[0]}`);
    return false;
  } finally {
    await browser.close();
    child.kill();
  }
}

/* The spectrum's hold and pause, with a burst put into single rows on their way; true when the checks ran to the end */
async function runSpectrumTools() {
  const { child, base } = await spawnService({}, Number(options.port) + 7);
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 1000 } });
    page.setDefaultTimeout(8000);
    // a bin of 1024 where the mock has only noise, and a peak of -10 dBFS for it
    const BURST_BIN = 700;
    const BURST_VALUE = Math.round(11263 - (10 * 256) / 3.0103);
    let bursts = 0;
    await page.routeWebSocket(/.*/, (route) => {
      route.connectToServer().onMessage((message) => {
        if (bursts > 0 && typeof message !== 'string' && message[2] === 2 && message.length === message[1] + 4096) {
          bursts--;
          message.writeUInt16LE(BURST_VALUE, message[1] + 2 * (1024 + ((BURST_BIN + 512) % 1024)));
        }
        route.send(message);
      });
    });
    // the buttons are pressed with the keyboard, so the pointer stays on the burst's bin
    const putSpectrum = (parameters) => fetch(`${base}/api/v1/spectrum`, { method: 'PUT', body: JSON.stringify({ parameters }) });
    const pointer = page.locator('#spectrum-pointer');
    const reading = async () => {
      const [, max, peak] = /max (-?\d+), peak (-?\d+)/.exec(await pointer.innerText()) ?? [];
      return { max: Number(max), peak: Number(peak) };
    };
    const rows = () => page.evaluate(() => Number(document.querySelector('canvas.waterfall').dataset.rows));
    const rowsOf = (columns, count) => page.waitForFunction(([width, wanted]) => {
      const canvas = document.querySelector('canvas.waterfall');
      return canvas.width === width && Number(canvas.dataset.rows) >= wanted;
    }, [columns, count]);
    /* Puts a burst into the next row and waits until that row is long past */
    const burst = async () => {
      bursts = 1;
      await sleep(1200);
    };
    await page.goto(`${base}/`);
    await rowsOf(1024, 3);
    const box = await page.locator('canvas.spectrum-line').boundingBox();
    await page.mouse.move(box.x + 46 + ((BURST_BIN + 0.5) / 1024) * (box.width - 56), box.y + 100);
    await page.locator('#spectrum-hold').press('Enter');
    await pointer.filter({ hasText: 'max' }).waitFor();
    await burst();
    let levels = await reading();
    check('Max hold keeps the level of a burst that lasted one row', levels.max === -10 && levels.peak < -60, JSON.stringify(levels));
    await putSpectrum({ row_period_us: 50000 });
    await rowsOf(1024, 3);
    await sleep(600);
    levels = await reading();
    check('the held levels stay through a new row time, which has the same axis', levels.max === -10, JSON.stringify(levels));
    await page.locator('#spectrum-hold-clear').press('Enter');
    await sleep(1200);
    levels = await reading();
    check('Clear starts the hold again', levels.max < -60, JSON.stringify(levels));
    await burst();
    await putSpectrum({ fft_log2: 11 });
    await rowsOf(2048, 10);
    await sleep(600);
    levels = await reading();
    check('a new FFT size starts the hold again', levels.max < -60, JSON.stringify(levels));
    await putSpectrum({ fft_log2: 10 });
    await rowsOf(1024, 20);

    await page.locator('#spectrum-pause').press('Enter');
    await sleep(600);
    // the frequency and the levels under the pointer; the line before them says what a click does, which may change
    const underPointer = async () => (await pointer.innerText()).split('\n').slice(1).join(' ');
    const picture = async () => `${await rows()} rows of ${await page.evaluate(() => document.querySelector('canvas.waterfall').width)}, ${await underPointer()}`;
    const before = await picture();
    const { radio } = await (await fetch(`${base}/api/v1/status`)).json();
    await fetch(`${base}/api/v1/radio`, { method: 'PUT', body: JSON.stringify({ center_frequency_hz: radio.center_frequency_hz + 1e6 }) });
    await sleep(1000);
    const retuned = await picture();
    for (const profile of ['fm-v1', 'null-v1']) {
      await fetch(`${base}/api/v1/mode`, { method: 'POST', body: JSON.stringify(profile === 'fm-v1' ? { profile, parameters: { station_hz: 95100000 } } : { profile }) });
      await page.locator('.card.fm').waitFor({ state: profile === 'fm-v1' ? 'visible' : 'hidden' });
      await sleep(600);
      if (profile === 'fm-v1') check('a paused picture stays through a retune and a new decoder, at the frequencies it was taken at',
        retuned === before && (await picture()) === before, `${before}; ${retuned}; ${await picture()}`);
    }
    await burst();
    await page.locator('#spectrum-pause').press('Enter');
    await page.waitForFunction(() => document.querySelector('canvas.waterfall').dataset.stale === '0');
    await pointer.filter({ hasNotText: before.split(', ')[1].split(' MHz')[0] }).waitFor();
    // a row with the burst has a red pixel in its column, which noise, drawn dark blue, never has
    const reds = await page.evaluate((bin) => {
      const canvas = document.querySelector('canvas.waterfall');
      const { data } = canvas.getContext('2d').getImageData(bin, 0, 1, Number(canvas.dataset.rows));
      return Array.from({ length: data.length / 4 }, (_, y) => data[4 * y]).filter((red) => red > 100).length;
    }, BURST_BIN);
    check('Resume shows the rows that came meanwhile, a burst among them, at the new frequencies', reds === 1 && (await reading()).max === -10,
      `${reds} rows with the burst; ${await pointer.innerText()}`);
    return true;
  } catch (error) {
    console.error(`ui-test: the spectrum tool checks stopped early: ${error.message.split('\n')[0]}`);
    return false;
  } finally {
    await browser.close();
    child.kill();
  }
}

let service = null;
let base = options.url?.replace(/\/$/, '');
if (!base) {
  if (!options.spawn || !options['dfx-manifest'] || !options['ui-dir']) {
    console.error('usage: ui-test.mjs --url <base-url> | --spawn <binary> --dfx-manifest <file> --ui-dir <dir>');
    process.exit(2);
  }
  service = await spawnService(MAIN_FAULTS);
  base = service.base;
}
let completed = false;
try {
  completed = await run(base);
  // only the mock can be brought into DEGRADED from here; after the main run, whose audio checks need the machine quiet
  if (service) completed = (await Promise.all([runDegraded(), runFmRecording(), runSpectrumTools()])).every(Boolean) && completed;
  if (service) completed = (await runRestart()) && completed;
} catch (error) {
  console.error(`ui-test: stopped early: ${error.message.split('\n')[0]}`);
} finally {
  service?.child.kill();
}
const passed = completed && failures === 0;
console.log(`ui-test: ${passed ? 'all checks passed' : completed ? `${failures} check(s) failed` : 'did not finish'}`);
process.exit(passed ? 0 : 1);
