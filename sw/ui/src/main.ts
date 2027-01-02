/*
 * Entry point of the PlutoSky UI: builds the page, keeps the shared state
 * current from the WebSocket, and falls back to polling when it is closed
 */
import './style.css';
import { getProfiles, getStatus } from './api';
import { el, setText } from './dom';
import { formatHz, tidyHz } from './format';
import { installHelp } from './help';
import { fmFrame, fmReset, fmView } from './fm';
import { countFrame, resetFrames } from './frames';
import { modeView, STAGE_TEXT } from './mode';
import { radioView } from './radio';
import { recorderView } from './recorder';
import { settingsView } from './settings';
import { connectSocket, FRAME_TYPE_SPECTRUM_ROW, PAYLOAD_FORMAT_AUDIO_S32 } from './socket';
import { addSpectrumRow, resetSpectrum, spectrumView } from './spectrum';
import { changed, loadedProfile, setStatus, state, subscribe } from './state';
import type { Link } from './state';
import { countersView, systemView } from './status';
import { streamView } from './stream';
import type { DfxState, ServerEvent } from './types';

const POLL_MS = 2000;
const DIAGNOSTICS_KEY = 'plutosky.diagnostics';

const LINK_TEXT: Record<Link, string> = {
  connecting: 'Connecting',
  live: 'Connected',
  polling: 'Polling: live link closed',
  down: 'No answer from the service',
};

const DFX_TEXT: Record<DfxState, string> = {
  IDLE: 'Stopped',
  ACTIVE: 'Connected',
  SWITCHING: 'Switching',
  DEGRADED: 'Degraded',
};

// what to do while no module is loaded: with a module left to try, with the default one's files damaged, and with none
const RETRY_ADVICE = 'Choose one to try again, or restart the board.';
const DAMAGED_ADVICE = "Choose another one, or write the board's SD card again.";
const CARD_ADVICE = 'Restart the board, or write its SD card again.';

/* The collapsible section for the cards a developer reads, in columns; whether it is open is kept in this browser */
function diagnostics(...columns: HTMLElement[][]): HTMLElement {
  const section = el(
    'details',
    'diagnostics',
    el('summary', '', el('span', 'title', 'Diagnostics')),
    el('div', 'diagnostics-grid', ...columns.map((panels) => el('div', 'diagnostics-column', ...panels))),
  );
  try {
    section.open = localStorage.getItem(DIAGNOSTICS_KEY) === 'open';
  } catch {
    // no storage: the section starts closed
  }
  section.addEventListener('toggle', () => {
    try {
      localStorage.setItem(DIAGNOSTICS_KEY, section.open ? 'open' : 'closed');
    } catch {
      // the choice still applies to this page
    }
  });
  return section;
}

async function refreshStatus(): Promise<void> {
  try {
    setStatus(await getStatus());
  } catch {
    // the link state is decided by the WebSocket and the poll, not by one failed refresh
  }
}

async function refreshProfiles(): Promise<void> {
  try {
    const list = await getProfiles();
    state.profiles = list.profiles;
    state.profilesRead = true;
    state.spectrumSchema = list.spectrum;
    changed();
  } catch {
    // kept from the last successful read
  }
}

function handleEvent(event: ServerEvent): void {
  switch (event.type) {
    case 'hello':
      state.link = 'live';
      state.epoch = null;
      state.streamEnd = null;
      state.spectrumEpoch = null;
      state.spectrumEnd = null;
      resetFrames();
      resetSpectrum();
      fmReset();
      setStatus(event.status);
      void refreshProfiles();
      break;
    case 'status':
      if (state.status) {
        Object.assign(state.status, {
          dfx: event.dfx,
          module: event.module,
          radio: event.radio,
          counters: event.counters,
          fpga_manager: event.fpga_manager,
          spectrum: event.spectrum,
          capture: event.capture,
        });
        changed();
      }
      break;
    case 'capture':
      if (state.status) {
        state.status.capture = event.capture;
        changed();
      }
      break;
    case 'transition':
      if (state.status) {
        Object.assign(state.status.dfx, {
          state: event.state,
          stage: event.stage,
          transition_id: event.transition_id,
        });
        changed();
      }
      if (event.outcome) {
        void refreshStatus();
        void refreshProfiles();
      }
      break;
    case 'epoch':
      state.epoch = event;
      state.streamEnd = null;
      resetFrames();
      fmReset();
      void refreshStatus();
      break;
    case 'stream_end':
      state.streamEnd = event;
      state.epoch = null;
      fmReset();
      void refreshStatus();
      break;
    case 'spectrum_epoch':
      state.spectrumEpoch = event;
      state.spectrumEnd = null;
      resetSpectrum();
      void refreshStatus();
      break;
    case 'spectrum_end':
      // the picture stays until the next spectrum epoch clears it
      state.spectrumEnd = event;
      state.spectrumEpoch = null;
      void refreshStatus();
      break;
  }
}

function buildPage(root: HTMLElement): void {
  const badge = el('span', 'badge');
  const module = el('span', 'headline');
  const tuning = el('span', 'headline');
  const mock = el('p', 'banner', 'Mock backend: this page is talking to simulated hardware on the build host, not the board.');
  mock.hidden = true;
  const failureText = el('p');
  const failureDetail = el('p', 'detail');
  const failure = el('div', 'banner error', failureText, el('details', '', el('summary', '', 'Details'), failureDetail));
  failure.id = 'switch-failure';
  failure.hidden = true;
  const spectrumFailure = el('p', 'banner error');
  spectrumFailure.id = 'spectrum-failure';
  spectrumFailure.hidden = true;
  const header = el('header', 'appbar', el('h1', '', 'PlutoSky'), el('div', 'strip', module, tuning, badge));
  const fm = fmView();
  const mode = modeView();
  const recorder = recorderView();
  const radio = radioView();
  const spectrum = spectrumView({
    band: () => fm.band(),
    tuned: () => fm.tuned(),
    pick: (hz) => (fm.active() ? fm.pick(hz) : radio.pick(hz)),
  });
  const settings = settingsView();
  const stream = streamView();
  const system = systemView();
  const counters = countersView();
  spectrum.details.append(counters.spectrum);
  root.append(
    header,
    mock,
    failure,
    spectrumFailure,
    el(
      'main',
      'workspace',
      el('div', 'primary', spectrum.panel),
      el('aside', 'controls', mode.panel, fm.panel, radio.panel, recorder.panel, settings.panel),
    ),
    diagnostics([stream.panel, fm.details], [spectrum.details, counters.panel], [system.panel]),
  );

  subscribe(() => {
    const status = state.status;
    // one badge: the link while it is not live, else the decoder; quiet while all is well
    const dfxState = status?.dfx.state;
    const stage = status?.dfx.stage ? `: ${STAGE_TEXT[status.dfx.stage] ?? status.dfx.stage}` : '';
    const linked = state.link === 'live';
    setText(badge, linked ? (dfxState ? `${DFX_TEXT[dfxState] ?? dfxState}${stage}` : 'Connected') : LINK_TEXT[state.link]);
    badge.className = `badge ${linked ? `state-${(dfxState ?? 'ACTIVE').toLowerCase()}` : state.link === 'connecting' ? '' : 'warn'}`;
    badge.dataset.link = state.link;
    module.hidden = tuning.hidden = status === null;
    if (status) {
      setText(module, status.module ? (loadedProfile()?.title ?? status.module.profile ?? 'Unknown module') : 'No module');
      setText(tuning, `Center ${formatHz(tidyHz(status.radio.center_frequency_hz))}, ${formatHz(status.radio.sample_rate_sps).replace('Hz', 'SPS')}`);
      mock.hidden = status.service.backend !== 'mock';
      // shown for as long as the failed switch is the latest one; a later success clears it
      const error = status.dfx.last_error;
      const latestFailed = error !== null && error.transition_id === status.dfx.transition_id && status.dfx.state !== 'SWITCHING';
      failure.hidden = !latestFailed;
      if (error && latestFailed) {
        const restored = state.profiles.find((profile) => profile.name === error.restored)?.title ?? error.restored;
        const anyLoadable = state.profiles.some((profile) => profile.loadable);
        const advice = !anyLoadable ? CARD_ADVICE : error.code === 'not_loadable' ? DAMAGED_ADVICE : RETRY_ADVICE;
        setText(failureText, error.restored ? `The switch failed. ${restored} is running.` : `No decoder could be loaded.${state.profilesRead ? ` ${advice}` : ''}`);
        setText(failureDetail, `Loading ${error.profile} failed at ${error.stage}, ${STAGE_TEXT[error.stage] ?? 'an unknown stage'}: ${error.message}. (${error.log_reference ?? 'no log reference'})`);
      }
      const spectrumState = status.spectrum;
      spectrumFailure.hidden = spectrumState.state !== 'FAILED';
      if (spectrumState.state === 'FAILED') {
        setText(spectrumFailure, `The spectrum is off: ${spectrumState.error ?? 'no reason given'}. It is checked again when the service restarts; decoders still work.`);
      }
    }
    fm.update();
    mode.update();
    recorder.update();
    spectrum.update();
    radio.update();
    settings.update();
    stream.update();
    system.update();
    counters.update();
  });
}

function start(): void {
  buildPage(document.getElementById('app')!);
  installHelp();
  changed();

  connectSocket({
    onEvent: handleEvent,
    onFrame(header, payload) {
      if (header.frameType === FRAME_TYPE_SPECTRUM_ROW) addSpectrumRow(header, payload);
      else if (countFrame(header, payload) && header.payloadFormat === PAYLOAD_FORMAT_AUDIO_S32) fmFrame(header, payload);
      changed();
    },
    onClose() {
      if (state.link === 'live') {
        state.link = 'connecting';
        state.epoch = null;
        state.spectrumEpoch = null;
        changed();
      }
    },
  });

  // without the WebSocket (service restarting, or its client limit reached) status is still read by HTTP
  const live = () => state.link === 'live';
  setInterval(async () => {
    if (live()) return;
    try {
      const status = await getStatus();
      if (!live()) state.link = 'polling';
      setStatus(status);
      if (state.profiles.length === 0) void refreshProfiles();
    } catch {
      if (!live()) state.link = 'down';
      changed();
    }
  }, POLL_MS);

  // once a second: the frame rate, and a redraw so the uptime advances
  let receivedBefore = 0;
  setInterval(() => {
    const received = state.frames.received;
    state.frames.perSecond = Math.max(0, received - receivedBefore);
    receivedBefore = received;
    changed();
  }, 1000);
}

start();
