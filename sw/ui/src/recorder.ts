/*
 * The recorder card: asks for a file name, a length and a note, starts a raw IQ recording, which the browser's own
 * download manager saves as it arrives, stops it and says how it ended
 * It speaks only of recordings this page started; the exact state of the latest one is a card for the diagnostics
 * The name is asked before the start, since the browser names the file when the download begins
 * When the recording would fill the board's buffer before its end, the window says so and offers a lower sample rate;
 * the radio goes back to its settings from before once that recording is done
 * The metadata of a recording this page started is saved by itself once the recording is done
 */
import { ApiError, getStatus, postCapture, putRadio, stopCapture } from './api';
import { card, cleanFileName, download, el, fileNameRow, foldingCard, inputRow, openForm, setReading, setText, valueTable } from './dom';
import { formatCount, formatHz, formatMB, formatMiB, formatSeconds, tidyHz, trimmed } from './format';
import { changed, setStatus, state } from './state';
import type { Capture, CaptureEnd, CaptureRequest, Radio } from './types';

const BYTES_PER_SAMPLE = 4;
const DESCRIPTION_MAX = 200;
// the send rate is measured over the status updates of this span
const RATE_WINDOW_MS = 3000;
const RATE_SPAN_MIN_MS = 900;
// the ring counts as filling only when the radio outpaces the link by more than this share
const FILLING_MARGIN = 1.05;
// the card warns from this share of the ring on: the send rate wanders, so an estimate alone warns for nothing
const FILLING_SHARE = 0.1;
// not just Record: the FM card records too, the audio
const RECORD_TEXT = 'Record raw signal';
// the board's buffer, until a first recording gives its size
const RING_BYTES = 512 * 1048576;
// a recording ends when about a tenth of the buffer is left
const RING_USED_SHARE = 0.9;
// a lower rate is offered with some room, as the send rate wanders
const FITTING_RING_SHARE = 0.8;
const FITTING_LINK_SHARE = 0.9;
// must be a multiple of this: fm-v1 refuses any other rate
const RATE_STEP_SPS = 480000;
const LINK_RATE_KEY = 'plutosky.recorder.linkRate';

const CAUSE_TEXT: Record<NonNullable<Capture['loss_cause']>, string> = {
  ring_exhausted: 'buffer full',
  refill_late: 'DMA refilled late',
  memory_slow: 'memory too slow',
};

// the end of the latest recording, for the diagnostics
const END_TEXT: Record<CaptureEnd, string> = {
  stopped: 'stopped',
  limit: 'length reached',
  buffer_full: 'buffer full',
  samples_lost: 'samples lost',
  client_closed: 'download interrupted',
  not_downloaded: 'download not started',
  fault: 'fault on the board',
};

type Tone = 'ok' | 'note' | 'error';

/* The link's send rate as recordings showed it, kept in this browser; null until one was held up by the link */
function savedLinkRate(): number | null {
  try {
    const value = Number(localStorage.getItem(LINK_RATE_KEY));
    return Number.isFinite(value) && value > 0 ? value : null;
  } catch {
    return null;
  }
}

function saveLinkRate(bytesPerSecond: number): void {
  try {
    localStorage.setItem(LINK_RATE_KEY, String(Math.round(bytesPerSecond)));
  } catch {
    // only the hint before the next recording is lost
  }
}

/* How a finished recording ended, in one sentence, and how it should look */
function endText(capture: Capture): { text: string; tone: Tone } {
  const length = formatSeconds(capture.samples / capture.sample_rate_sps);
  switch (capture.end_reason) {
    case 'stopped':
    case 'limit':
      return { text: `Saved ${length}, ${formatMB(capture.samples * BYTES_PER_SAMPLE)}.`, tone: 'ok' };
    case 'buffer_full':
      return { text: `Ended early after ${length}: the link is too slow for this sample rate.`, tone: 'note' };
    case 'samples_lost':
      return { text: `Ended early after ${length}: samples were lost.`, tone: 'error' };
    case 'client_closed':
      return { text: 'Download interrupted: the file is incomplete.', tone: 'error' };
    case 'not_downloaded':
      return { text: 'Not recorded: the browser did not start the download.', tone: 'error' };
    case 'fault':
      return { text: `Ended early after ${length}: the board had a fault.`, tone: 'error' };
    default:
      return { text: '', tone: 'ok' };
  }
}

/* Builds the recorder card and returns it with its exact progress, for the diagnostics, and its redraw function */
export function recorderView(): { panel: HTMLElement; details: HTMLElement; update(): void } {
  const { panel, content, open } = foldingCard('Raw signal recorder', 'recorder', false);
  const { panel: details, content: detailsContent } = card('IQ recording', 'recorder-details');
  const note = el('p', 'outlook');
  const name = fileNameRow();
  const length = inputRow('Length', 'until stopped', 's');
  length.input.inputMode = 'decimal';
  const noteText = inputRow('Note', 'optional');
  noteText.input.maxLength = DESCRIPTION_MAX;
  const outlook = el('p', 'hint');
  outlook.id = 'recorder-outlook';
  // takes the lower rate that is offered when the recording would not fit at the radio's
  const lower = el('input');
  lower.type = 'checkbox';
  lower.id = 'recorder-lower-rate';
  const lowerText = el('span');
  const offer = el('label', 'offer', lower, lowerText);
  const record = el('button', 'primary', RECORD_TEXT);
  record.type = 'button';
  record.id = 'recorder-record';
  const progress = el('span', 'record-state');
  progress.id = 'recorder-state';
  const result = el('p', 'result');
  const metaLink = el('a', 'meta-link', 'Save metadata');
  metaLink.download = '';
  content.append(el('div', 'transport', record, progress), note, result);

  // true from a click until the service has answered, the open window included
  let busy = false;
  // a refused Record or Stop; shown until the next attempt
  let failure = '';
  // the recording this page started, whose metadata it saves
  let ownId: number | null = null;
  let metaSavedFor: number | null = null;
  // the recording the card was last unfolded for
  let openedFor: number | null = null;
  // what the page has seen of the latest recording
  let followed: number | null = null;
  let lastSeen: Capture | null = null;
  let history: { at: number; sent: number }[] = [];
  let startedAt: number | null = null;
  let endedAt: number | null = null;
  let peakRate = 0;
  // the radio before a recording at the lower rate offered, and that rate; null once it is put back
  let lowered: { before: Radio; rate: number } | null = null;
  // what became of putting it back, said after how the recording ended
  let putBackText = '';
  let putBackFailed = false;
  // whether the buffer filled: otherwise the send rate is the radio's, not the link's
  let heldUp = false;

  const capture = () => state.status?.capture ?? null;

  /* Bytes per second sent over the last few updates; null until they span long enough */
  const sendRate = (): number | null => {
    if (history.length < 2) return null;
    const last = history[history.length - 1]!;
    const first = history.find((entry) => last.at - entry.at <= RATE_WINDOW_MS)!;
    const span = last.at - first.at;
    return span >= RATE_SPAN_MIN_MS ? ((last.sent - first.sent) * 1000) / span : null;
  };

  /* Seconds until the ring is full and the recording ends by itself; null while that is not known, infinite when the link keeps up */
  const secondsLeft = (current: Capture): number | null => {
    const sending = sendRate();
    if (current.state !== 'recording' || sending === null) return null;
    const dataRate = current.sample_rate_sps * BYTES_PER_SAMPLE;
    return dataRate <= sending * FILLING_MARGIN ? Infinity : (current.ring_bytes - current.ring_used_bytes) / (dataRate - sending);
  };

  const ringFullIn = (current: Capture): string => {
    if (current.state !== 'recording') return 'not recording';
    const seconds = secondsLeft(current);
    if (seconds === null) return 'measuring';
    return Number.isFinite(seconds) ? `about ${formatSeconds(seconds)}` : 'not filling: the link keeps up';
  };

  const table = valueTable([
    ['File', () => `${capture()?.file_name ?? ''}.sigmf-data`],
    ['Tuning', () => {
      const current = capture();
      return current ? `${formatHz(tidyHz(current.center_frequency_hz))}, ${formatHz(current.sample_rate_sps).replace('Hz', 'SPS')}` : '';
    }],
    ['Elapsed', () => (startedAt === null ? '' : formatSeconds(((endedAt ?? performance.now()) - startedAt) / 1000))],
    ['Signal captured', () => {
      const current = capture();
      return current ? `${formatSeconds(current.samples / current.sample_rate_sps)}, ${formatCount(current.samples)} samples` : '';
    }],
    ['Sent', () => {
      const current = capture();
      const sending = sendRate();
      const live = current && current.state !== 'done' && sending !== null;
      return current ? `${formatMB(current.sent_bytes)}${live ? `, ${formatMB(sending)}/s` : ''}` : '';
    }],
    ['Buffer', () => {
      const current = capture();
      return current ? `${formatMiB(current.ring_used_bytes)} of ${formatMiB(current.ring_bytes)}` : '';
    }],
    ['Buffer full in', () => {
      const current = capture();
      return current ? ringFullIn(current) : '';
    }],
    ['Ended', () => {
      const current = capture();
      return current?.end_reason ? END_TEXT[current.end_reason] : '';
    }],
    ['Lost', () => {
      const current = capture();
      if (!current) return '';
      if (current.lost_samples === 0) return 'none';
      const cause = current.loss_cause ? `: ${CAUSE_TEXT[current.loss_cause]}` : '';
      const milliseconds = trimmed((1e3 * current.lost_samples) / current.sample_rate_sps, 1);
      return `${formatCount(current.lost_samples)} samples, ${milliseconds} ms${cause}`;
    }],
  ]);
  detailsContent.append(table.element, metaLink);

  /* Follows a new capture object: the send history, the recording's start and end, the link rate */
  const follow = (current: Capture | null) => {
    if (current === lastSeen) return;
    lastSeen = current;
    if (!current) return;
    const now = performance.now();
    if (current.capture_id !== followed) {
      followed = current.capture_id;
      history = [];
      peakRate = 0;
      heldUp = false;
      startedAt = endedAt = null;
    }
    if (current.state === 'recording' && startedAt === null) startedAt = now;
    heldUp ||= current.ring_used_bytes > FILLING_SHARE * current.ring_bytes || current.end_reason === 'buffer_full';
    if (current.state === 'done' && startedAt !== null && endedAt === null) {
      endedAt = now;
      const known = savedLinkRate();
      if (peakRate > 0 && (heldUp || (known !== null && peakRate > known))) saveLinkRate(peakRate);
    }
    if (current.state === 'recording' || current.state === 'draining') {
      history.push({ at: now, sent: current.sent_bytes });
      history = history.filter((entry) => now - entry.at <= RATE_WINDOW_MS);
      const sending = sendRate();
      if (sending !== null) peakRate = Math.max(peakRate, sending);
    }
  };

  const ringBytes = () => state.status?.capture?.ring_bytes ?? RING_BYTES;

  /* Seconds until a recording at this sample rate fills the buffer; infinite when the link keeps up or was never the slower side */
  const lasts = (rate: number): number => {
    const link = savedLinkRate();
    const dataRate = rate * BYTES_PER_SAMPLE;
    return link === null || dataRate <= link * FILLING_MARGIN ? Infinity : (ringBytes() * RING_USED_SHARE) / (dataRate - link);
  };

  /* The highest sample rate under the radio's for a recording of this length, 0 for one with no end; null when there is none */
  const fittingRate = (seconds: number): number | null => {
    const { radio, capabilities } = state.status!;
    const fromRing = seconds > 0 ? (ringBytes() * FITTING_RING_SHARE) / seconds : 0;
    const dataRate = (savedLinkRate() ?? 0) * FITTING_LINK_SHARE + fromRing;
    const rate = Math.floor(dataRate / BYTES_PER_SAMPLE / RATE_STEP_SPS) * RATE_STEP_SPS;
    return rate >= capabilities.sample_rate_sps.min && rate < radio.sample_rate_sps ? rate : null;
  };

  const typedSeconds = () => Number(length.input.value.trim());

  /* The lower rate offered for the typed length; null when it fits at the radio's rate, or at no rate */
  const offeredRate = (): number | null => {
    const seconds = Math.max(0, typedSeconds() || 0);
    const end = lasts(state.status!.radio.sample_rate_sps);
    return Number.isFinite(end) && (seconds === 0 || seconds > end) ? fittingRate(seconds) : null;
  };

  /* Shows the data rate of the recording, when it would end by itself before its length, and the rate offered instead */
  const showOutlook = () => {
    const offered = offeredRate();
    offer.hidden = offered === null;
    if (offered === null) lower.checked = false;
    else setText(lowerText, `Record at ${formatHz(offered).replace('Hz', 'SPS')} instead, which fits`);
    const rate = offered !== null && lower.checked ? offered : state.status!.radio.sample_rate_sps;
    const seconds = Math.max(0, typedSeconds() || 0);
    const end = lasts(rate);
    const short = Number.isFinite(end) && !lower.checked && (seconds === 0 || seconds > end);
    const makes = `Records ${formatMB(rate * BYTES_PER_SAMPLE)}/s`;
    setText(outlook, short ? `${makes}, too fast for the link: ends after about ${formatSeconds(end)}.` : `${makes}.`);
    outlook.classList.toggle('note', short);
  };
  length.input.addEventListener('input', showOutlook);
  lower.addEventListener('change', showOutlook);

  /* The typed length in samples, 0 when there is none; null with the error shown when it is not a length */
  const typedSamples = (): number | null => {
    const samples = Math.round(typedSeconds() * state.status!.radio.sample_rate_sps);
    const valid = length.input.value.trim() === '' || (Number.isFinite(samples) && samples >= 1);
    setText(length.error, valid ? '' : 'enter a length above 0');
    length.row.classList.toggle('invalid', !valid);
    return valid ? samples : null;
  };

  /* Asks for the name, length and note, then starts a recording; does nothing when the window is closed */
  const start = async () => {
    name.input.value = '';
    lower.checked = false;
    showOutlook();
    const content = [name.row, length.row, noteText.row, outlook, offer];
    if (!(await openForm(RECORD_TEXT, content, 'Start recording', () => typedSamples() !== null))) return;
    putBackText = '';
    putBackFailed = false;
    const offered = offeredRate();
    if (lower.checked && offered !== null) {
      const before = state.status!.radio;
      lowered = { before, rate: (await putRadio({ sample_rate_sps: offered })).sample_rate_sps };
      setStatus(await getStatus());
    }
    const request: CaptureRequest = { client_time: new Date().toISOString() };
    const samples = typedSamples();
    if (samples) request.max_samples = samples;
    // the service takes plain ASCII only
    const fileName = cleanFileName(name.input.value.replace(/[^ -~]/g, '-'));
    if (fileName) request.file_name = fileName;
    const description = noteText.input.value.trim();
    if (description) request.description = description;
    const created = await postCapture(request);
    ownId = created.capture_id;
    state.status!.capture = created;
    // starting the download starts the recording; it must begin within 10 s of the request
    download(created.data_url);
  };

  /* Gives the radio its sample rate, bandwidth and center from before a recording at a lower rate */
  const putBack = async (before: Radio, rate: number) => {
    busy = true;
    const inMsps = (sps: number) => formatHz(tidyHz(sps)).replace('Hz', 'SPS');
    const sample_rate_sps = tidyHz(before.sample_rate_sps);
    try {
      // the center is refused when a station tuned to meanwhile is out of its range: then the station stays
      const radio = await putRadio({ sample_rate_sps, center_frequency_hz: tidyHz(before.center_frequency_hz) }).catch(() =>
        putRadio({ sample_rate_sps }),
      );
      // the bandwidth follows the rate by itself, except to one wider than the rate
      if (radio.rf_bandwidth_hz !== before.rf_bandwidth_hz) await putRadio({ rf_bandwidth_hz: before.rf_bandwidth_hz });
      putBackText = ` Back to ${inMsps(before.sample_rate_sps)}.`;
    } catch (error) {
      putBackText = ` Still at ${inMsps(rate)}: ${error instanceof ApiError ? error.message : String(error)}.`;
      putBackFailed = true;
    }
    getStatus().then(setStatus, () => {});
    busy = false;
    changed();
  };

  record.addEventListener('click', async () => {
    if (busy || !state.status) return;
    const current = capture();
    const stopping = current !== null && current.state !== 'done';
    busy = true;
    failure = '';
    changed();
    try {
      if (stopping) state.status.capture = await stopCapture(current.capture_id);
      else await start();
    } catch (error) {
      failure = `Not ${stopping ? 'stopped' : 'started'}: ${error instanceof ApiError ? error.message : String(error)}.`;
    } finally {
      busy = false;
      changed();
    }
  });

  /* The recording under way in a few words, next to the button */
  const describeProgress = (current: Capture): string => {
    if (current.state === 'armed') return 'Starting';
    if (current.state === 'draining') return `Sending the last ${formatMB(current.ring_used_bytes)}`;
    return `${formatSeconds(current.samples / current.sample_rate_sps)}, ${formatMB(current.samples * BYTES_PER_SAMPLE)}`;
  };

  /* What the user must know of a recording under way; empty when nothing */
  const describeSituation = (current: Capture): string => {
    if (current.capture_id !== ownId) return 'Another page is recording.';
    const seconds = secondsLeft(current);
    const filling = seconds !== null && Number.isFinite(seconds) && current.ring_used_bytes > FILLING_SHARE * current.ring_bytes;
    return filling ? `The link is too slow: ends in about ${formatSeconds(seconds)}.` : '';
  };

  const update = () => {
    const status = state.status;
    if (!status) return;
    const current = capture();
    follow(current);
    const supported = status.capabilities.captures;
    const active = current !== null && current.state !== 'done';
    if (active && current.capture_id !== openedFor) {
      openedFor = current.capture_id;
      open();
    }
    if (lowered && !active && !busy) {
      const { before, rate } = lowered;
      lowered = null;
      // a rate set by someone else since then is left alone
      if (status.radio.sample_rate_sps === rate) void putBack(before, rate);
    }

    setText(note, !supported ? 'This board cannot record.' : active ? describeSituation(current) : '');
    note.hidden = note.textContent === '';
    setReading(progress, active ? describeProgress(current) : '');
    details.hidden = current === null || !supported;
    if (current) table.update();

    const done = current !== null && current.state === 'done';
    const own = current !== null && current.capture_id === ownId;
    if (failure) {
      result.className = 'result error';
      setText(result, failure);
    } else if (done && own) {
      const { text, tone } = endText(current);
      result.className = `result ${putBackFailed ? 'error' : tone}`;
      setText(result, text + putBackText);
    } else {
      setText(result, '');
    }
    const hasMeta = done && current.end_reason !== 'not_downloaded';
    metaLink.hidden = !hasMeta;
    if (hasMeta) {
      metaLink.href = current.meta_url;
      if (own && metaSavedFor !== ownId) {
        metaSavedFor = ownId;
        download(current.meta_url);
      }
    }

    setText(record, active ? 'Stop recording' : RECORD_TEXT);
    record.disabled = busy || !supported || current?.state === 'draining';
  };

  return { panel, details, update };
}
