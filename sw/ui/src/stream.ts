/*
 * The stream card: start and stop, and what the page receives
 * The loaded module's parameters are on the decoder settings card
 */
import { ApiError, getStatus, putStream } from './api';
import { card, el, setText, valueTable } from './dom';
import { formatCount, formatHz } from './format';
import { loadedProfile, setStatus, state } from './state';

const END_REASONS: Record<string, string> = {
  stopped: 'stopped on request',
  switch: 'stopped for a module switch',
  radio_change: 'restarted for a radio change',
  parameter_change: 'restarted for a parameter change',
  fault: 'stopped by a fault',
};

/* Builds the stream card and returns it with its redraw function */
export function streamView(): { panel: HTMLElement; update(): void } {
  const { panel, content } = card('Stream', 'stream');
  const summary = el('p', 'summary');
  const toggle = el('button', 'primary', 'Start stream');
  toggle.type = 'button';
  const toggleResult = el('p', 'result');

  const frames = () => state.frames;
  const received = valueTable([
    ['Frames received by this page', () => formatCount(frames().received)],
    ['Frames per second', () => String(frames().perSecond)],
    ['Last sequence number', () => (frames().lastSequence === null ? 'none' : formatCount(frames().lastSequence!))],
    ['Payload size', () => (frames().received ? `${formatCount(frames().payloadBytes)} bytes` : 'none')],
    ['Sequence numbers skipped', () => formatCount(frames().skippedSequences)],
    ['Frames marked rate limited', () => formatCount(frames().rateLimited)],
    ['Frames marked dropped before', () => formatCount(frames().clientDropped)],
    ['Frames from an old epoch, discarded', () => formatCount(frames().staleDiscarded)],
    [
      'Frames with a wrong test pattern',
      () => (frames().payloadErrors === null ? 'not checked' : formatCount(frames().payloadErrors!)),
    ],
  ]);
  content.append(summary, el('div', 'actions', toggle), toggleResult, el('h3', '', 'Received frames'), received.element);

  let busy = false;

  const refreshControls = () => {
    toggle.disabled = busy || loadedProfile() === null || state.status?.dfx.state === 'SWITCHING';
  };

  const update = () => {
    const status = state.status;
    if (!status) return;
    const profile = loadedProfile();
    const running = status.dfx.state === 'ACTIVE';
    setText(toggle, running ? 'Stop stream' : 'Start stream');
    let text: string;
    if (!status.module) {
      text = 'No module is answering in the partition, so there is no stream to start.';
    } else if (!profile) {
      text = 'The loaded module is not a known profile, so its stream cannot be started.';
    } else if (running && state.epoch) {
      text =
        `Running, stream epoch ${state.epoch.stream_epoch}: ${state.epoch.payload_format} frames of ` +
        `${formatCount(state.epoch.frame_bytes)} bytes from ${state.epoch.profile ?? 'an unknown module'}, ` +
        `radio at ${formatHz(state.epoch.center_frequency_hz)} and ${formatHz(state.epoch.sample_rate_sps).replace('Hz', 'SPS')}.`;
    } else if (running) {
      text = `Running, stream epoch ${status.dfx.stream_epoch}.`;
    } else if (state.streamEnd) {
      const reason = END_REASONS[state.streamEnd.reason] ?? state.streamEnd.reason;
      text = `Stopped. Stream epoch ${state.streamEnd.stream_epoch} ${reason}.`;
    } else {
      text = 'Stopped.';
    }
    setText(summary, text);
    received.update();
    refreshControls();
  };

  const report = (target: HTMLElement, kind: 'ok' | 'error', text: string) => {
    setText(target, text);
    target.className = `result ${kind}`;
  };

  toggle.addEventListener('click', async () => {
    if (busy || !state.status) return;
    const run = state.status.dfx.state !== 'ACTIVE';
    busy = true;
    refreshControls();
    setText(toggleResult, '');
    try {
      await putStream(run);
      setStatus(await getStatus());
    } catch (error) {
      report(toggleResult, 'error', `Not done: ${error instanceof ApiError ? error.message : String(error)}.`);
    } finally {
      busy = false;
      refreshControls();
    }
  });

  return { panel, update };
}
