/*
 * Check of the service after its page vanishes: the browser is killed, so nothing says goodbye
 * Kills headless Chromium with SIGKILL while the page plays fm-v1, while it records, and while it loads a module,
 * and checks that the service drops the client, ends the recording and finishes the load, without an error
 * Usage: killed-browser.mjs --url <base-url>
 * No other page may be open; null-v1 and the radio settings are put back before it ends
 */
import { parseArgs } from 'node:util';
import { chromium } from 'playwright-core';

const { values: options } = parseArgs({ options: { url: { type: 'string' } } });
if (!options.url) {
  console.error('usage: killed-browser.mjs --url <base-url>');
  process.exit(2);
}
const base = options.url.replace(/\/$/, '');

const STATION_MHZ = 99.9;
const RADIO_KEYS = ['center_frequency_hz', 'sample_rate_sps', 'rf_bandwidth_hz', 'gain_mode'];
// a client that stops answering pings is dropped after about 70 s; a closed connection is noticed at once
const GONE_TIMEOUT_MS = 90000;
const KILL_DELAYS_MS = [0, 40, 120, 250];

let failures = 0;
function check(description, passed, detail = '') {
  if (!passed) failures++;
  console.log(`${passed ? 'pass' : 'FAIL'}  ${description}${detail === '' ? '' : `: ${detail}`}`);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const getStatus = async () => (await fetch(`${base}/api/v1/status`)).json();
const send = (method, path, body) =>
  fetch(`${base}${path}`, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

/* Polls the status until the test holds; returns the last status and the time it took, or null on timeout */
async function waitFor(test, timeoutMs = 15000) {
  const began = Date.now();
  for (;;) {
    const status = await getStatus();
    if (test(status)) return { status, ms: Date.now() - began };
    if (Date.now() - began > timeoutMs) return { status, ms: null };
    await sleep(50);
  }
}

const active = (profile) => (status) => status.dfx.state === 'ACTIVE' && status.module?.profile === profile;
const noClients = (status) => status.counters.ws_clients === 0;

async function loadModule(body) {
  await send('POST', '/api/v1/mode', body);
  await waitFor(active(body.profile));
}

/* Opens the page in a browser of its own; returns the page and a function that kills that browser */
async function openPage() {
  const server = await chromium.launchServer();
  const browser = await chromium.connect(server.wsEndpoint());
  const page = await browser.newPage({ viewport: { width: 1280, height: 1000 } });
  page.setDefaultTimeout(8000);
  await page.goto(`${base}/`);
  await page.locator('header .badge[data-link="live"]').waitFor();
  const fold = page.locator('button.fold', { hasText: 'Recorder' });
  if ((await fold.getAttribute('aria-expanded')) === 'false') await fold.click();
  return { page, kill: () => process.kill(server.process().pid, 'SIGKILL') };
}

const before = await getStatus();
if (!noClients(before)) {
  console.error('killed-browser: a page is open on the board; close it first');
  process.exit(1);
}
const healthy = (status) =>
  status.dfx.state === 'ACTIVE' &&
  !status.dfx.last_error &&
  ['dma_errors', 'framing_errors'].every((key) => status.counters[key] === before.counters[key]);

async function killWhilePlaying() {
  await loadModule({ profile: 'fm-v1', parameters: { station_hz: STATION_MHZ * 1e6 } });
  const { page, kill } = await openPage();
  await page.locator('#fm-play').click();
  await sleep(3000);
  const level = await page.locator('#fm-level').textContent();
  check('playing: the page plays before the kill', /RMS/.test(level), level);
  kill();
  const gone = await waitFor(noClients, GONE_TIMEOUT_MS);
  check('playing: the service drops the killed page', gone.ms !== null, `${gone.ms} ms after the kill`);
  check('playing: the decoder runs on, no error', healthy(gone.status) && gone.status.module.profile === 'fm-v1');
}

async function killWhileRecording() {
  await loadModule({ profile: 'null-v1' });
  await send('PUT', '/api/v1/radio', { sample_rate_sps: 4000000 });
  const { page, kill } = await openPage();
  await page.locator('#field-length').fill('');
  await page.locator('.card.recorder .actions button', { hasText: 'Record' }).click();
  const started = await waitFor((status) => status.capture?.state === 'recording' && status.capture.sent_bytes > 20e6);
  check('recording: data flows before the kill', started.ms !== null, `${started.status.capture?.sent_bytes} bytes sent`);
  kill();
  const { status, ms } = await waitFor((now) => now.capture?.state === 'done', 30000);
  check('recording: it ends as client_closed, marked as ended early',
    status.capture?.end_reason === 'client_closed' && status.capture.ended_early, `${ms} ms after the kill`);
  check('recording: its memory is free again, no error', status.capture?.ring_used_bytes === 0 && healthy(status));
  const gone = await waitFor(noClients, GONE_TIMEOUT_MS);
  check('recording: the service drops the killed page', gone.ms !== null, `${gone.ms} ms later`);
}

async function killWhileSwitching() {
  let inside = 0;
  for (const [index, delay] of KILL_DELAYS_MS.entries()) {
    const target = index % 2 === 0 ? 'fm-v1' : 'null-v1';
    const { page, kill } = await openPage();
    await page.locator('#mode-select').selectOption(target);
    if (target === 'fm-v1') await page.locator('#mode-field-station').fill(String(STATION_MHZ));
    const last = (await getStatus()).dfx.transition_id;
    await page.locator('.card.mode button.primary').click({ noWaitAfter: true });
    const begun = await waitFor((status) => status.dfx.transition_id > last, 3000);
    if (begun.status.dfx.state === 'SWITCHING') inside++;
    await sleep(delay);
    kill();
    const { status } = await waitFor((now) => now.dfx.state !== 'SWITCHING' && noClients(now), GONE_TIMEOUT_MS);
    check(`loading ${target}, killed ${delay} ms after it began: the load finishes, no error`,
      healthy(status) && status.module?.profile === target && status.dfx.transition_id === last + 1,
      `${status.module?.profile}, ${status.dfx.state}`);
  }
  check('loading: a kill came during a load', inside > 0, `${inside} of ${KILL_DELAYS_MS.length}`);
}

try {
  await killWhilePlaying();
  await killWhileRecording();
  await killWhileSwitching();
  const after = await getStatus();
  check('the service did not restart', after.service.uptime_s >= before.service.uptime_s);
} catch (error) {
  check('the run reached its end', false, error.message);
} finally {
  await loadModule({ profile: 'null-v1' });
  await send('PUT', '/api/v1/radio', Object.fromEntries(RADIO_KEYS.map((key) => [key, before.radio[key]])));
}
console.log(failures ? `killed-browser: ${failures} check(s) failed` : 'killed-browser: all checks passed');
process.exit(failures ? 1 : 0);
