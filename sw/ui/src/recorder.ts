/*
 * The recorder card: starts a raw IQ recording, which the browser's own download manager saves as it
 * arrives, stops it, follows its progress and says how it ended and what was lost
 * The metadata of a recording this page started is saved by itself once the recording is done
 */
import { ApiError, postCapture, stopCapture } from './api';
import { card, el, setText, valueTable } from './dom';
import { formatCount, formatHz, formatMB, formatMiB, formatSeconds, trimmed } from './format';
import { changed, state } from './state';
import type { Capture, CaptureRequest } from './types';

const BYTES_PER_SAMPLE = 4;
const DESCRIPTION_MAX = 200;
// the send rate is measured over the status updates of this span
const RATE_WINDOW_MS = 3000;
const RATE_SPAN_MIN_MS = 900;
// the ring counts as filling only when the radio outpaces the link by more than this share
const FILLING_MARGIN = 1.05;
const LINK_RATE_KEY = 'plutosky.recorder.linkRate';

const STATE_TEXT: Record<Capture['state'], string> = {
  armed: 'Starting',
  recording: 'Recording',
  draining: 'Recording stopped; sending the rest of the buffer',
  done: 'Done',
};

const CAUSE_TEXT: Record<NonNullable<Capture['loss_cause']>, string> = {
  ring_exhausted: "the board's buffer ran out before the recording could stop",
  refill_late: 'the DMA was not given its next block in time, though free blocks were waiting',
  memory_slow: "the board's memory took the samples too slowly",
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

/* Starts a download of a same-origin URL through the browser's download manager */
function download(url: string): void {
  const link = el('a');
  link.href = url;
  link.download = '';
  link.hidden = true;
  document.body.append(link);
  link.click();
  link.remove();
}

/* How a finished recording ended, in words, and how it should look */
function endText(capture: Capture): { text: string; tone: Tone } {
  const rate = capture.sample_rate_sps;
  const held = `The file holds ${formatSeconds(capture.samples / rate)} of signal, ${formatCount(capture.samples)} samples.`;
  switch (capture.end_reason) {
    case 'stopped':
      return { text: `Stopped. ${held}`, tone: 'ok' };
    case 'limit':
      return { text: `Reached its length. ${held}`, tone: 'ok' };
    case 'buffer_full':
      return {
        text: `Ended early: the board's buffer filled, because the link is slower than the radio. ${held} No sample is missing.`,
        tone: 'note',
      };
    case 'samples_lost': {
      const cause = capture.loss_cause ? CAUSE_TEXT[capture.loss_cause] : 'of an unknown cause';
      return {
        text:
          `Ended early: ${formatCount(capture.lost_samples)} samples (${trimmed((1e3 * capture.lost_samples) / rate, 1)} ms) ` +
          `were lost, because ${cause}. The file ends at the last sample before them: ` +
          `${formatSeconds(capture.samples / rate)} of signal, ${formatCount(capture.samples)} samples.`,
        tone: 'error',
      };
    }
    case 'client_closed':
      return {
        text:
          'Ended early: the download stopped before the whole file was sent, cancelled in the browser or cut off. ' +
          `${formatMB(capture.sent_bytes)} were sent; the browser may not have kept the file.`,
        tone: 'error',
      };
    case 'not_downloaded':
      return { text: 'Not recorded: the download did not start within 10 s of the request, so nothing was captured.', tone: 'error' };
    case 'fault':
      return { text: `Ended early: a DMA or kernel error stopped the capture. ${held}`, tone: 'error' };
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

/* Builds the recorder card and returns it with its redraw function */
export function recorderView(): { panel: HTMLElement; update(): void } {
  const { panel, content } = card('Recorder', 'recorder');
  const summary = el('p', 'summary');
  const outlook = el('p', 'outlook');
  const lengthInput = el('input');
  lengthInput.type = 'text';
  lengthInput.inputMode = 'decimal';
  lengthInput.autocomplete = 'off';
  const length = inputRow('Length', lengthInput, 's', 'until Stop');
  const noteInput = el('input');
  noteInput.type = 'text';
  noteInput.maxLength = DESCRIPTION_MAX;
  noteInput.autocomplete = 'off';
  const note = inputRow('Note', noteInput, '', 'optional, saved in the metadata');
  const record = el('button', 'primary', 'Record');
  record.type = 'button';
  const stop = el('button', '', 'Stop');
  stop.type = 'button';
  const bar = el('progress');
  bar.max = 1;
  bar.value = 0;
  const result = el('p', 'result');
  const metaLink = el('a', 'meta-link', 'Save metadata');
  metaLink.download = '';
  const progress = el('div', 'progress');
  content.append(summary, length.row, note.row, el('div', 'actions', record, stop), outlook, progress, result, metaLink);

  let busy = false;
  // a refused Record or Stop; shown until the next attempt
  let failure = '';
  // the recording this page started, whose metadata it saves
  let ownId: number | null = null;
  let metaSavedFor: number | null = null;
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

  const ringFullIn = (current: Capture): string => {
    if (current.state !== 'recording') return 'not recording';
    const sending = sendRate();
    if (sending === null) return 'measuring';
    const dataRate = current.sample_rate_sps * BYTES_PER_SAMPLE;
    if (dataRate <= sending * FILLING_MARGIN) return 'not filling: the link keeps up';
    return `about ${formatSeconds((current.ring_bytes - current.ring_used_bytes) / (dataRate - sending))}`;
  };

  const table = valueTable([
    ['File', () => `${capture()?.file_name ?? ''}.sigmf-data`],
    ['Tuning', () => {
      const current = capture();
      return current ? `${formatHz(current.center_frequency_hz)}, ${formatHz(current.sample_rate_sps).replace('Hz', 'SPS')}` : '';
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
    ['Lost', () => {
      const current = capture();
      if (!current) return '';
      if (current.lost_samples === 0) return 'none';
      const cause = current.loss_cause ? `: ${current.loss_cause.replace('_', ' ')}` : '';
      return `${formatCount(current.lost_samples)} samples${cause}`;
    }],
  ]);
  progress.append(bar, table.element);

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

  /* What the radio's current rate means for the link, from the last recording this browser saw */
  const describeOutlook = (): string => {
    const status = state.status!;
    const rate = status.radio.sample_rate_sps;
    const dataRate = rate * BYTES_PER_SAMPLE;
    let text = `At ${formatHz(rate).replace('Hz', 'SPS')} the radio makes ${formatMB(dataRate)}/s.`;
    const link = savedLinkRate();
    const ring = status.capture?.ring_bytes;
    if (link !== null && dataRate <= link * FILLING_MARGIN) {
      text += ` The last recording sent up to ${formatMB(link)}/s, so the link should keep up.`;
    } else if (link !== null) {
      const fills = ring ? `the ${formatMiB(ring)} buffer fills in about ${formatSeconds(ring / (dataRate - link))}` : "the board's buffer fills";
      text += ` The last recording sent up to ${formatMB(link)}/s: if the link is no faster, ${fills} and the recording ends early.`;
    } else if (ring) {
      text += ` The board buffers up to ${formatMiB(ring)} while the link falls behind.`;
    }
    return text;
  };

  record.addEventListener('click', async () => {
    const status = state.status;
    if (busy || !status) return;
    setText(length.error, '');
    length.row.classList.remove('invalid');
    failure = '';
    const request: CaptureRequest = { client_time: new Date().toISOString() };
    const seconds = lengthInput.value.trim();
    if (seconds !== '') {
      const value = Number(seconds);
      const samples = Math.round(value * status.radio.sample_rate_sps);
      if (!Number.isFinite(value) || samples < 1) {
        setText(length.error, 'enter a length above 0, or leave it blank');
        length.row.classList.add('invalid');
        return;
      }
      request.max_samples = samples;
    }
    if (noteInput.value.trim() !== '') request.description = noteInput.value.trim();
    busy = true;
    changed();
    try {
      const created = await postCapture(request);
      ownId = created.capture_id;
      state.status!.capture = created;
      // starting the download starts the recording; it must begin within 10 s of the request
      download(created.data_url);
    } catch (error) {
      failure = `Not started: ${error instanceof ApiError ? error.message : String(error)}.`;
    } finally {
      busy = false;
      changed();
    }
  });

  stop.addEventListener('click', async () => {
    const current = capture();
    if (busy || !current) return;
    busy = true;
    failure = '';
    changed();
    try {
      state.status!.capture = await stopCapture(current.capture_id);
    } catch (error) {
      failure = `Not stopped: ${error instanceof ApiError ? error.message : String(error)}.`;
    } finally {
      busy = false;
      changed();
    }
  });

  const update = () => {
    const status = state.status;
    if (!status) return;
    const current = capture();
    follow(current);
    const supported = status.capabilities.captures;
    const active = current !== null && current.state !== 'done';

    if (!supported) {
      setText(summary, 'This static design has no capture path, so the board cannot record.');
    } else if (current && active) {
      const own = current.capture_id === ownId ? '' : ' It was started from another page, which is saving the file.';
      setText(summary, `${STATE_TEXT[current.state]}.${own}`);
    } else {
      setText(summary, 'Records the raw IQ of the whole band; the browser saves it as it arrives.');
    }
    setText(outlook, supported ? describeOutlook() : '');
    outlook.hidden = active || !supported;

    progress.hidden = current === null || !supported;
    if (current) {
      bar.value = current.ring_bytes > 0 ? current.ring_used_bytes / current.ring_bytes : 0;
      table.update();
    }

    const done = current !== null && current.state === 'done';
    if (failure) {
      result.className = 'result error';
      setText(result, failure);
    } else if (done && current.end_reason) {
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
      setText(metaLink, `Save metadata (${current.file_name}.sigmf-meta)`);
      if (current.capture_id === ownId && metaSavedFor !== ownId) {
        metaSavedFor = ownId;
        download(current.meta_url);
      }
    }

    record.disabled = busy || !supported || active;
    stop.disabled = busy || !current || (current.state !== 'armed' && current.state !== 'recording');
    lengthInput.disabled = noteInput.disabled = !supported || active;
  };

  return { panel, update };
}
