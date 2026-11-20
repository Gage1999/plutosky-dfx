/*
 * Browser test of the built UI against a running service
 * Loads the page in headless Chromium, compares what it shows with the API,
 * and drives the radio form, the stream button, the parameter form,
 * the mode selector and the spectrum view
 * Usage: ui-test.mjs --url <base-url>
 *        ui-test.mjs --spawn <service-binary> --dfx-manifest <file> --ui-dir <dir> [--port <port>]
 * Settings it changes are put back before it ends
 */
import { spawn } from 'node:child_process';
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

function check(description, passed, detail = '') {
  if (!passed) failures++;
  console.log(`${passed ? 'pass' : 'FAIL'}  ${description}${passed || !detail ? '' : `: ${detail}`}`);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/* Starts the service and waits until it answers with its default profile loaded; returns the process and its base URL */
async function spawnService() {
  const base = `http://127.0.0.1:${options.port}`;
  const child = spawn(
    options.spawn,
    ['--dfx-manifest', options['dfx-manifest'], '--ui-dir', options['ui-dir'], '--listen', `127.0.0.1:${options.port}`],
    // the second module load of this run fails: the first is the default profile, the second the test's mode request
    // a load is slowed so that the switching state stays on the page long enough to be read
    { stdio: 'ignore', env: { ...process.env, PLUTOSKY_FAKE_FAULTS: 'load:2', PLUTOSKY_FAKE_LOAD_MS: '800' } },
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
  const pageErrors = [];
  page.on('console', (message) => {
    // the browser logs every refused request; the 400s here are the ones this test asks for
    if (message.type() === 'error' && !message.text().includes('status of 400')) pageErrors.push(message.text());
  });
  page.on('pageerror', (error) => pageErrors.push(String(error)));

  const cell = (card, label) =>
    page.locator(`.card.${card} tr`, { has: page.getByRole('rowheader', { name: label, exact: true }) }).locator('td');
  const cellNumber = async (card, label) => Number((await cell(card, label).innerText()).replace(/,/g, ''));
  const frequency = page.locator('#field-center-frequency');
  const radioResult = page.locator('.card.radio .result');
  const radioApply = page.locator('.card.radio button.primary');
  const streamButton = page.locator('.card.stream .actions button.primary').first();
  const period = page.locator('#field-frame-period');
  const parameterApply = page.locator('.card.stream form button.primary');
  const parameterResult = page.locator('.card.stream form .result');

  const before = await getStatus();
  await page.goto(`${base}/`);
  try {
    await page.locator('header .badge.ok', { hasText: 'Live' }).waitFor();
    check('the page loads and its live link opens (UI-01)', true);
  } catch {
    check('the page loads and its live link opens (UI-01)', false, 'no Live badge');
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
    (await frequency.inputValue()) === mega(before.radio.center_frequency_hz) &&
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

  await frequency.fill(mega(originalHz));
  await radioApply.click();
  await radioResult.filter({ hasText: 'Applied' }).waitFor();
  check('the original frequency is restored', (await getStatus()).radio.center_frequency_hz === originalHz);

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
    check('every test frame has the right pattern', (await cellNumber('stream', 'Frames with a wrong test pattern')) === 0);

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
      (await cellNumber('stream', 'Frames with a wrong test pattern')) === 0);

    await period.fill('0');
    await parameterApply.click();
    const parameterError = page.locator('.card.stream .field.invalid .field-error');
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
    const banner = page.locator('.banner.error');
    check('no failure message is shown before a switch fails', !(await banner.isVisible()));
    await fetch(`${base}/api/v1/mode`, { method: 'POST', body: JSON.stringify({ profile: 'null-v1' }) });
    await banner.waitFor();
    const text = await banner.innerText();
    check('a failed switch shows the stage, the reason and what is running now',
      text.includes('null-v1 failed at APPLY_OVERLAY') && text.includes('was restored and is running'), text);
    await page.locator('.card.stream button', { hasText: 'Stop stream' }).waitFor();
    check('the restored module is streaming again', (await getStatus()).dfx.state === 'ACTIVE');
    await fetch(`${base}/api/v1/mode`, { method: 'POST', body: JSON.stringify({ profile: 'null-v1' }) });
    await banner.waitFor({ state: 'hidden' });
    check('the message goes away after the next successful switch', true);
  }

  // mode selector and spectrum view
  const profiles = (await (await fetch(`${base}/api/v1/profiles`)).json()).profiles;
  if (!before.module?.profile || !profiles.some((profile) => profile.name === 'spectrum-v1' && profile.loadable)) {
    console.log('skip  mode selector and spectrum view: spectrum-v1 is not installed');
  } else {
    const modeSelect = page.locator('#mode-select');
    const modeButton = page.locator('.card.mode button.primary');
    const modeSummary = page.locator('.card.mode .summary');
    const spectrumCard = page.locator('.card.spectrum');
    const spectrumSummary = page.locator('.card.spectrum .summary');
    const waterfallRows = () => page.evaluate(() => Number(document.querySelector('canvas.waterfall').dataset.rows));
    const waterfallWidth = () => page.evaluate(() => document.querySelector('canvas.waterfall').width);

    const offered = await modeSelect.locator('option:not([disabled])').evaluateAll((list) => list.map((option) => option.value));
    const loadable = profiles.filter((profile) => profile.loadable).map((profile) => profile.name);
    check('the mode list offers every installed profile (UI-04)', loadable.every((name) => offered.includes(name)),
      `page ${offered}, API ${loadable}`);
    check('the mode list starts on the loaded module', (await modeSelect.inputValue()) === before.module.profile);
    check('no spectrum is shown for a module that sends none', !(await spectrumCard.isVisible()));

    await modeSelect.selectOption('spectrum-v1');
    await modeButton.click();
    if (options.spawn) {
      await page.locator('header .badge.state-switching').waitFor();
      const text = await modeSummary.innerText();
      check('a switch shows a switching state with its stage, and the controls are off (UI-05)',
        text.startsWith('Switching') && (await modeButton.isDisabled()), text);
    }
    await spectrumCard.waitFor();
    await page.waitForFunction(() => Number(document.querySelector('canvas.waterfall').dataset.rows) >= 30);
    status = await getStatus();
    check('choosing Spectrum on the page loads spectrum-v1 and starts its stream',
      status.module?.profile === 'spectrum-v1' && status.dfx.state === 'ACTIVE', `${status.module?.profile}, ${status.dfx.state}`);
    check('the header and the mode card name the new module',
      (await page.locator('header .headline').first().innerText()) === 'Spectrum' && (await modeSummary.innerText()).includes('spectrum-v1'));
    const size = 2 ** status.module.parameters.fft_log2;
    check('the waterfall has one column per bin and gains rows', (await waterfallWidth()) === size, `${await waterfallWidth()} columns`);
    const summary = await spectrumSummary.innerText();
    if (mock) {
      const toneMhz = ((status.radio.center_frequency_hz + status.radio.sample_rate_sps / 8) / 1e6).toFixed(4).replace(/\.?0+$/, '');
      check('the line shows the mock tone at its level and frequency, in the average and the peak',
        summary.startsWith(`Strongest bin: average -12.0 dBFS, peak -12.0 dBFS at ${toneMhz} MHz`), summary);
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
      const follow = page.locator('#waterfall-auto');
      const source = page.locator('#waterfall-source');
      check('the waterfall starts on the peak', (await source.inputValue()) === 'peak'
        && (await page.evaluate(() => document.querySelector('canvas.waterfall').dataset.source)) === 'peak');
      // the peak of 16 blocks of noise stands 5.3 dB above their average: the mock floor reads -75 dBFS in the peak
      check('the waterfall colors start by following the noise floor: the mock peak floor of -75 dBFS, 50 dB to the strongest color',
        (await follow.isChecked()) && (await weakest.isDisabled()) && (await strongest.isDisabled()) &&
          (await weakest.inputValue()) === '-75' && (await strongest.inputValue()) === '-25',
        `${await weakest.inputValue()} to ${await strongest.inputValue()}`);
      const floorColor = await page.evaluate((x) => [...document.querySelector('canvas.waterfall').getContext('2d').getImageData(x, 3, 1, 1).data],
        size / 2 + size / 4);
      check('the noise floor is dark blue', floorColor[0] === 0 && floorColor[1] < 60 && floorColor[2] >= 72 && floorColor[2] < 190,
        `rgb ${floorColor.slice(0, 3)}`);
      const narrow = await tonePixel();
      await follow.uncheck();
      check('with following off the two levels can be typed', !(await weakest.isDisabled()) && !(await strongest.isDisabled()));
      await weakest.fill('-120');
      await strongest.fill('0');
      await repainted();
      const wide = await tonePixel();
      check('a new color range repaints the rows already shown', narrow < 140 && wide > 180, `red ${narrow} then ${wide}`);
      await weakest.fill('10');
      const rangeError = page.locator('.card.spectrum .field-error');
      check('a range that is not usable is refused with a message and the old one stays',
        (await rangeError.innerText()).includes('-120 to 0 dBFS') && (await tonePixel()) === wide, await rangeError.innerText());
      await weakest.fill('-90');
      await strongest.fill('-40');
      check('the message goes when the range is usable again', (await rangeError.innerText()) === '');
      await follow.check();
      await repainted();
      check('following again moves the typed range back onto the noise floor, keeping its span',
        (await weakest.inputValue()) === '-75' && (await strongest.inputValue()) === '-25' && (await tonePixel()) === narrow,
        `${await weakest.inputValue()} to ${await strongest.inputValue()}`);
      await source.selectOption('average');
      await repainted();
      check('the average in the waterfall follows the mock average floor of -80 dBFS',
        (await weakest.inputValue()) === '-80' && (await strongest.inputValue()) === '-30'
          && (await page.evaluate(() => document.querySelector('canvas.waterfall').dataset.source)) === 'average',
        `${await weakest.inputValue()} to ${await strongest.inputValue()}`);
      await source.selectOption('peak');
      await repainted();
      check('the peak is shown again, on its own floor', (await weakest.inputValue()) === '-75', await weakest.inputValue());
      // the mock burst is in one block of 16, 3/8 of the sample rate above the center: column 7N/8 of the plot
      const burstX = await page.evaluate((columns) => {
        const canvas = document.querySelector('canvas.spectrum-line');
        return 46 + ((7 * columns) / 8 + 0.5) / columns * (canvas.clientWidth - 46 - 10);
      }, size);
      await page.locator('canvas.spectrum-line').hover({ position: { x: burstX, y: 100 } });
      const burstText = await page.locator('.card.spectrum .hint').first().innerText();
      const burstLevels = burstText.match(/average (-?\d+\.\d) dBFS, peak (-?\d+\.\d) dBFS/);
      check('the burst reads -30 dBFS in the peak and 12 dB lower in the average of 16 blocks',
        burstLevels !== null && Number(burstLevels[2]) === -30 && Math.abs(Number(burstLevels[1]) - -42) <= 0.1, burstText);
    } else {
      check('the line reports the strongest bin\'s levels and frequency',
        /^Strongest bin: average -?\d+\.\d dBFS, peak -?\d+\.\d dBFS at \d+(\.\d+)? MHz/.test(summary), summary);
    }
    await page.locator('canvas.spectrum-line').hover({ position: { x: 400, y: 100 } });
    const pointer = page.locator('.card.spectrum .hint').first();
    await pointer.filter({ hasText: 'Pointer:' }).waitFor();
    check('the pointer reads the levels and frequency of one bin',
      /^Pointer: average -?\d+\.\d dBFS, peak -?\d+\.\d dBFS at \d+(\.\d+)? MHz/.test(await pointer.innerText()),
      await pointer.innerText());

    const sizeField = page.locator('#field-fft-size');
    check('the FFT size is offered as real sizes', (await sizeField.locator('option').allInnerTexts()).join(' ') === '256 512 1024 2048 4096');
    const rowsBefore = await waterfallRows();
    const epochBefore = status.dfx.stream_epoch;
    await sizeField.selectOption({ label: size === 4096 ? '2048' : '4096' });
    await parameterApply.click();
    await parameterResult.filter({ hasText: 'Applied' }).waitFor();
    const newSize = size === 4096 ? 2048 : 4096;
    await page.waitForFunction((columns) => {
      const canvas = document.querySelector('canvas.waterfall');
      return canvas.width === columns && Number(canvas.dataset.rows) >= 1;
    }, newSize);
    const rowsAfter = await waterfallRows();
    status = await getStatus();
    check('a size chosen from the list is applied to the module', 2 ** status.module.parameters.fft_log2 === newSize,
      `fft_log2 ${status.module.parameters.fft_log2}`);
    check('the new epoch starts the waterfall again with the new size (UI-05)',
      status.dfx.stream_epoch > epochBefore && rowsAfter < rowsBefore, `rows ${rowsBefore} then ${rowsAfter}`);

    await modeSelect.selectOption(before.module.profile);
    await modeButton.click();
    await spectrumCard.waitFor({ state: 'hidden' });
    await page.locator('.card.stream button', { hasText: 'Stop stream' }).waitFor();
    if (before.dfx.state !== 'ACTIVE') {
      await page.locator('.card.stream button', { hasText: 'Stop stream' }).click();
      await page.locator('.card.stream button', { hasText: 'Start stream' }).waitFor();
    }
    status = await getStatus();
    check('switching back restores the first module and the stream state, and the spectrum goes away',
      status.module?.profile === before.module.profile && status.dfx.state === before.dfx.state,
      `${status.module?.profile}, ${status.dfx.state}`);
  }

  check('the page logged no errors', pageErrors.length === 0, pageErrors.join(' | '));
  await browser.close();
  return true;
}

let service = null;
let base = options.url?.replace(/\/$/, '');
if (!base) {
  if (!options.spawn || !options['dfx-manifest'] || !options['ui-dir']) {
    console.error('usage: ui-test.mjs --url <base-url> | --spawn <binary> --dfx-manifest <file> --ui-dir <dir>');
    process.exit(2);
  }
  service = await spawnService();
  base = service.base;
}
let completed = false;
try {
  completed = await run(base);
} catch (error) {
  console.error(`ui-test: stopped early: ${error.message.split('\n')[0]}`);
} finally {
  service?.child.kill();
}
const passed = completed && failures === 0;
console.log(`ui-test: ${passed ? 'all checks passed' : completed ? `${failures} check(s) failed` : 'did not finish'}`);
process.exit(passed ? 0 : 1);
