/*
 * The recorder card: asks for a file name, a length and a note, starts a raw IQ recording, which the browser's own
 * download manager saves as it arrives, stops it and says how it ended
 * It speaks only of recordings this page started; the exact state of the latest one is a card for the diagnostics
 * The name is asked before the start, since the browser names the file when the download begins
 * The metadata of a recording this page started is saved by itself once the recording is done
 */
import { ApiError, postCapture, stopCapture } from './api';
import { card, cleanFileName, download, el, FILE_NAME_MAX, foldingCard, openForm, setReading, setText, valueTable } from './dom';
import { formatCount, formatHz, formatMB, formatMiB, formatSeconds, tidyHz, trimmed } from './format';
import { changed, state } from './state';
import type { Capture, CaptureEnd, CaptureRequest } from './types';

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

/* The highest send rate a finished recording reached, kept in this browser; null when none is known */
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

/* One labelled input laid out like the other forms, its hint shown while it is empty; returns the row and its error line */
function inputRow(label: string, input: HTMLInputElement, unit: string, hint: string): { row: HTMLElement; error: HTMLElement } {
  input.id = `field-${label.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`;
  input.placeholder = hint;
  const labelElement = el('label', '', label);
  labelElement.htmlFor = input.id;
  const error = el('span', 'field-error');
  const row = el('div', 'field', labelElement, el('div', 'control', input, el('span', 'unit', unit)), el('div', 'notes', error));
  return { row, error };
}

/* Builds the recorder card and returns it with its exact progress, for the diagnostics, and its redraw function */
export function recorderView(): { panel: HTMLElement; details: HTMLElement; update(): void } {
  const { panel, content, open } = foldingCard('Raw signal recorder', 'recorder', false);
  const { panel: details, content: detailsContent } = card('IQ recording', 'recorder-details');
  const note = el('p', 'outlook');
  const nameInput = el('input');
  nameInput.type = 'text';
  nameInput.maxLength = FILE_NAME_MAX;
  nameInput.autocomplete = 'off';
  const nameRow = inputRow('File name', nameInput, '', 'automatic');
  const lengthInput = el('input');
  lengthInput.type = 'text';
  lengthInput.inputMode = 'decimal';
  lengthInput.autocomplete = 'off';
  const lengthRow = inputRow('Length', lengthInput, 's', 'until stopped');
  const noteInput = el('input');
  noteInput.type = 'text';
  noteInput.maxLength = DESCRIPTION_MAX;
  noteInput.autocomplete = 'off';
  const noteRow = inputRow('Note', noteInput, '', 'optional');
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
      startedAt = endedAt = null;
    }
    if (current.state === 'recording' && startedAt === null) startedAt = now;
    if (current.state === 'done' && startedAt !== null && endedAt === null) {
      endedAt = now;
      if (peakRate > 0) saveLinkRate(peakRate);
    }
    if (current.state === 'recording' || current.state === 'draining') {
      history.push({ at: now, sent: current.sent_bytes });
      history = history.filter((entry) => now - entry.at <= RATE_WINDOW_MS);
      const sending = sendRate();
      if (sending !== null) peakRate = Math.max(peakRate, sending);
    }
  };

  /* The data rate of a recording at the radio's rate, and its end if the last one showed that the link is slower */
  const describeOutlook = (): string => {
    const status = state.status!;
    const dataRate = status.radio.sample_rate_sps * BYTES_PER_SAMPLE;
    const makes = `Records ${formatMB(dataRate)}/s`;
    const link = savedLinkRate();
    if (link === null || dataRate <= link * FILLING_MARGIN) return `${makes}.`;
    const ring = status.capture?.ring_bytes;
    return `${makes}, too fast for the link: ends ${ring ? `after about ${formatSeconds(ring / (dataRate - link))}` : 'early'}.`;
  };

  /* The typed length in samples, 0 when there is none; null with the error shown when it is not a length */
  const typedSamples = (): number | null => {
    const seconds = lengthInput.value.trim();
    const samples = Math.round(Number(seconds) * state.status!.radio.sample_rate_sps);
    const valid = seconds === '' || (Number.isFinite(samples) && samples >= 1);
    setText(lengthRow.error, valid ? '' : 'enter a length above 0');
    lengthRow.row.classList.toggle('invalid', !valid);
    return valid ? samples : null;
  };

  /* Asks for the name, length and note, then starts a recording; does nothing when the window is closed */
  const start = async () => {
    nameInput.value = '';
    const content = [nameRow.row, lengthRow.row, noteRow.row, el('p', 'hint', describeOutlook())];
    if (!(await openForm(RECORD_TEXT, content, { submit: 'Start recording', cancel: 'Cancel' }, () => typedSamples() !== null))) return;
    const request: CaptureRequest = { client_time: new Date().toISOString() };
    const samples = typedSamples();
    if (samples) request.max_samples = samples;
    // the service takes plain ASCII only
    const name = cleanFileName(nameInput.value.replace(/[^ -~]/g, '-'));
    if (name) request.file_name = name;
    if (noteInput.value.trim() !== '') request.description = noteInput.value.trim();
    const created = await postCapture(request);
    ownId = created.capture_id;
    state.status!.capture = created;
    // starting the download starts the recording; it must begin within 10 s of the request
    download(created.data_url);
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
      result.className = `result ${tone}`;
      setText(result, text);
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
