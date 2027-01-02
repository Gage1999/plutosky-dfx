/*
 * The FM card, shown while fm-v1 is loaded: playback, recording to a WAV file, the station, the skip to the
 * next one received, presets with their names kept in this browser, the park of the center, and three meters, each shown when the audio it describes plays
 */
import { ApiError, getStatus, postPark, putParameters } from './api';
import { card, el, fileNameFrom, fileNameRow, inputRow, openForm, saveBlob, setReading, setText } from './dom';
import { Field } from './field';
import { fileTime, formatHz, formatMB, formatSeconds, tidyHz, trimmed } from './format';
import { Player } from './player';
import { rememberValue } from './remember';
import { receivedStations } from './spectrum';
import type { FrequencyBand, PickAction } from './spectrum';
import { changed, loadedProfile, setStatus, state } from './state';
import { addStepper } from './stepper';
import type { FrameHeader } from './types';
import { WAV_MAX_SAMPLES, WAV_RATE, WavFile } from './wav';

const PROFILE = 'fm-v1';
const RECORD_TEXT = 'Record audio';
const FULL_SWING_HZ = 75000;
const FULL_SCALE = 2 ** 31;
const FLAG_BITS = 0xff;
const SAMPLE_SQUELCHED = 1;
const SAMPLE_SETTLING = 2;
const RMS_WINDOW_S = 0.3;
const PEAK_WINDOW_S = 1;
const HISTORY_S = 2;
const PRESETS_KEY = 'plutosky.fm.presets';
const PRESET_NAMES_KEY = 'plutosky.fm.presetNames';
const PRESET_NAME_MAX = 24;
const VOLUME_KEY = 'plutosky.fm.volume';
const DEFAULT_VOLUME = 80;
// stations in the Americas are 200 kHz apart, on odd tenths of a MHz
const CHANNEL_STEP_HZ = 200000;
const CHANNEL_ORIGIN_HZ = 100000;
// meter ranges: the signal in dBFS, the swing in kHz, the level in dBFS
const SIGNAL_RANGE = [-100, 0] as const;
const SWING_RANGE_KHZ = [0, 100] as const;
const LEVEL_RANGE = [-60, 0] as const;
const RECORD_MINUTES_MAX = WAV_MAX_SAMPLES / WAV_RATE / 60;

/* One frame as it was heard: its play time in the player's time base, or its arrival while stopped */
interface Heard {
  at: number;
  duration: number;
  peak: number;
  sumSquares: number;
  count: number;
  power: number | null;
  swing: number | null;
  squelched: boolean;
  settling: boolean;
}

/* A recording under way: its file, whether the user gave its length, the latest frame in it, and how often the stream started again */
interface Recording {
  file: WavFile;
  name: string;
  timed: boolean;
  latest: FrameHeader | null;
  restarts: number;
}

const player = new Player();
let heard: Heard[] = [];
let recording: Recording | null = null;
// how the latest recording ended, in words
let recorded = '';

const clock = () => player.now ?? performance.now() / 1000;

const warnBeforeClosing = (event: BeforeUnloadEvent) => event.preventDefault();

/* Starts a recording under the name typed, or its general one; with no samples given it is as long as it can be */
function startRecording(stationHz: number, typedName: string, samples: number): void {
  const general = `plutosky-${fileTime(new Date())}-${formatHz(stationHz).replace(' ', '')}-fm.wav`;
  recording = { file: new WavFile(samples || WAV_MAX_SAMPLES), name: fileNameFrom(typedName, general), timed: samples > 0, latest: null, restarts: 0 };
  recorded = '';
  window.addEventListener('beforeunload', warnBeforeClosing);
}

/* Ends the recording and saves its file */
function endRecording(): void {
  if (!recording) return;
  const { file, name, timed, restarts } = recording;
  recording = null;
  window.removeEventListener('beforeunload', warnBeforeClosing);
  if (file.samples === 0) {
    recorded = 'Nothing saved: no sound arrived.';
    return;
  }
  saveBlob(file.blob(), name);
  recorded = `Saved ${formatSeconds(file.samples / WAV_RATE)}${file.full && !timed ? ', the longest possible' : ''}.`;
  if (restarts > 0) recorded += ' Some sound is missing: the stream restarted.';
  else if (file.silent > 0) recorded += ` ${trimmed(file.silent / WAV_RATE, 2)} s is missing.`;
  changed();
}

/* Adds one frame to the recording; frames lost before it in its epoch become silence, so the file keeps time */
function recordFrame(current: Recording, header: FrameHeader, samples: Float32Array): void {
  const { latest, file } = current;
  // a restarted service counts its epochs again, so the same epoch can come back with a lower sequence
  if (latest && latest.epoch === header.epoch && header.sequence > latest.sequence) {
    file.addSilence((header.sequence - latest.sequence - 1) * samples.length);
  } else if (latest) {
    current.restarts++;
  }
  current.latest = header;
  file.add(samples);
  if (file.full) endRecording();
}

/* Takes one AUDIO_S32 frame of the current epoch: records it, plays it and keeps what the meters need */
export function fmFrame(header: FrameHeader, payload: DataView): void {
  const count = Math.floor(payload.byteLength / 4);
  const samples = new Float32Array(count);
  let peak = 0;
  let sumSquares = 0;
  let squelched = false;
  let settling = false;
  for (let i = 0; i < count; i++) {
    const word = payload.getInt32(i * 4, true);
    const value = (word & ~FLAG_BITS) / FULL_SCALE;
    samples[i] = value;
    peak = Math.max(peak, Math.abs(value));
    sumSquares += value * value;
    squelched ||= (word & SAMPLE_SQUELCHED) !== 0;
    settling ||= (word & SAMPLE_SETTLING) !== 0;
  }
  if (recording) recordFrame(recording, header, samples);
  const now = clock();
  const dropped = player.droppedS;
  const at = player.push(samples) ?? now;
  // frames the player dropped are never heard: the meters must not show them
  if (player.droppedS > dropped) heard = heard.filter((entry) => entry.at <= now);
  heard.push({
    at,
    duration: count / 48000,
    peak,
    sumSquares,
    count,
    power: header.readouts?.channelPowerDbfs ?? null,
    swing: header.readouts?.swingHz ?? null,
    squelched,
    settling,
  });
  heard = heard.filter((entry) => entry.at > at - HISTORY_S);
}

/* Empties the queue and the meters, for a new stream epoch */
export function fmReset(): void {
  player.reset();
  heard = [];
}

function loadPresets(): number[] {
  try {
    const list = JSON.parse(localStorage.getItem(PRESETS_KEY) ?? '[]') as unknown;
    return Array.isArray(list) ? list.filter((value): value is number => typeof value === 'number') : [];
  } catch {
    return [];
  }
}

function savePresets(list: number[]): void {
  localStorage.setItem(PRESETS_KEY, JSON.stringify([...new Set(list)].sort((a, b) => a - b)));
}

/* The names given to presets, by station in Hz; kept apart from the list, which older pages read */
function loadPresetNames(): Record<string, string> {
  try {
    const names = JSON.parse(localStorage.getItem(PRESET_NAMES_KEY) ?? '{}') as unknown;
    const entries = names !== null && typeof names === 'object' ? Object.entries(names) : [];
    return Object.fromEntries(entries.filter((entry): entry is [string, string] => typeof entry[1] === 'string'));
  } catch {
    return {};
  }
}

/* Names a preset, or takes its name away when it is empty */
function savePresetName(hz: number, name: string): void {
  const { [String(hz)]: _, ...others } = loadPresetNames();
  localStorage.setItem(PRESET_NAMES_KEY, JSON.stringify(name ? { ...others, [hz]: name } : others));
}

/* What a preset's button says: its frequency and name, or the name alone when that has the frequency in it */
function presetText(hz: number, name = ''): string {
  const megahertz = trimmed(hz / 1e6, 6);
  if (!name) return formatHz(hz);
  return name.includes(megahertz) ? name : `${megahertz} ${name}`;
}

const dbfs = (ratio: number) => (ratio > 0 ? 20 * Math.log10(ratio) : -Infinity);

/* One meter: its label and reading on a line, the bar under them */
function meterRow(label: string, id: string, range: readonly [number, number]): { row: HTMLElement; meter: HTMLMeterElement; text: HTMLElement } {
  const meter = el('meter');
  meter.min = range[0];
  meter.max = range[1];
  meter.setAttribute('aria-label', label);
  const text = el('span', 'value');
  text.id = id;
  return { row: el('div', 'meter-row', el('span', 'meter-label', label), text, meter), meter, text };
}

export interface FmView {
  panel: HTMLElement;
  /* the exact readings and the player's state, for the diagnostics */
  details: HTMLElement;
  update(): void;
  /* true while fm-v1 is loaded */
  active(): boolean;
  /* the band its stations fill, with their channels; null when fm-v1 is not loaded */
  band(): FrequencyBand | null;
  /* the station the module is tuned to; null when fm-v1 is not loaded */
  tuned(): number | null;
  /* what a click on the spectrum at this frequency does: tunes the nearest station; null when it cannot */
  pick(hz: number): PickAction | null;
}

/* Builds the FM card and returns it with its redraw function and what the spectrum needs to tune it */
export function fmView(): FmView {
  const { panel, content } = card('FM radio', 'fm');
  const summary = el('p', 'summary');
  const play = el('button', 'primary', 'Play');
  play.type = 'button';
  play.id = 'fm-play';
  const volume = el('input');
  volume.type = 'range';
  volume.min = '0';
  volume.max = '100';
  volume.id = 'fm-volume';
  volume.value = localStorage.getItem(VOLUME_KEY) ?? String(DEFAULT_VOLUME);
  const volumeLabel = el('label', '', 'Volume');
  volumeLabel.htmlFor = volume.id;
  const record = el('button', 'primary', RECORD_TEXT);
  record.type = 'button';
  record.id = 'fm-record';
  const recordState = el('span', 'record-state');
  recordState.id = 'fm-record-state';

  const stationInput = el('input');
  stationInput.type = 'text';
  stationInput.inputMode = 'decimal';
  stationInput.autocomplete = 'off';
  const station = new Field('Station', stationInput, 'MHz', () => changed(), 'fm');
  station.row.classList.add('station');
  const tune = el('button', 'primary', 'Tune');
  tune.type = 'button';
  station.row.querySelector('.control')!.append(tune);
  // a disabled Tune ignores the click, so a step while the stream is stopped is not sent
  const commitStep = () => {
    if (!station.dirty) return true;
    if (busy) return false;
    tune.click();
    return true;
  };
  addStepper(station, CHANNEL_STEP_HZ / 1e6, commitStep, { originMhz: CHANNEL_ORIGIN_HZ / 1e6, largeFactor: 5 });
  stationInput.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') tune.click();
  });
  const skipButton = (id: string, label: string) => {
    const button = el('button', '', label);
    button.id = id;
    button.type = 'button';
    return button;
  };
  const previous = skipButton('fm-previous', 'Previous station');
  const next = skipButton('fm-next', 'Next station');
  const savePreset = el('button', '', 'Save as preset');
  savePreset.type = 'button';
  const presetName = inputRow('Name', 'optional');
  presetName.input.maxLength = PRESET_NAME_MAX;
  const fileName = fileNameRow();
  const length = inputRow('Length', 'until stopped', 'min');
  length.input.inputMode = 'decimal';
  const presets = el('div', 'presets');
  const park = el('button', '', 'Reduce interference');
  park.id = 'fm-park';
  park.type = 'button';
  const result = el('p', 'result');

  const signal = meterRow('Signal strength', 'fm-signal-now', SIGNAL_RANGE);
  const swing = meterRow('Modulation', 'fm-swing-now', SWING_RANGE_KHZ);
  const level = meterRow('Loudness', 'fm-level-now', LEVEL_RANGE);
  swing.meter.high = FULL_SWING_HZ / 1000;
  level.meter.high = -3;
  const value = (label: string, id: string) => {
    const cell = el('td', 'value');
    cell.id = id;
    return { row: el('tr', '', el('th', '', label), cell), cell };
  };
  const squelch = value('Squelch', 'fm-squelch');
  const squelchTable = el('table', 'values readings', el('tbody', '', squelch.row));
  const signalExact = value('Signal strength', 'fm-signal');
  const swingExact = value('Modulation', 'fm-swing');
  const levelExact = value('Loudness', 'fm-level');
  const offset = value('Frequency offset', 'fm-offset');
  const underruns = value('Underruns since Play', 'fm-underruns');
  const queue = value('Audio queued', 'fm-queue');
  const rate = value('Playback rate', 'fm-rate');
  const dropped = value('Audio dropped', 'fm-dropped');
  const meters = el('div', 'meters', signal.row, swing.row, level.row);
  const { panel: details, content: detailsContent } = card('FM audio', 'fm-details');
  const exact = [signalExact, swingExact, levelExact, offset, underruns, queue, rate, dropped];
  detailsContent.append(el('table', 'values readings', el('tbody', '', ...exact.map(({ row }) => row))));

  content.append(
    summary,
    el('div', 'transport', play, volumeLabel, volume),
    el('div', 'transport', record, recordState),
    station.row,
    el('div', 'skip', previous, next),
    el('div', 'preset-bar', presets, savePreset),
    result,
    meters,
    squelchTable,
    el('div', 'actions', park),
  );

  let busy = false;
  let shownPresets = '';
  player.setVolume(Number(volume.value) / 100);

  const report = (kind: 'ok' | 'note' | 'error', text: string) => {
    setText(result, text);
    result.className = `result ${kind}`;
  };

  const tuneTo = async (hz: number) => {
    busy = true;
    changed();
    station.setError(null);
    try {
      const parameters = await putParameters({ station_hz: hz });
      rememberValue(PROFILE, 'station_hz', parameters.station_hz ?? hz);
      station.revert();
      if (state.status?.module) state.status.module.parameters = parameters;
      report('ok', `Tuned to ${formatHz(hz)}.`);
      setStatus(await getStatus());
    } catch (error) {
      const message = error instanceof ApiError ? error.message : String(error);
      station.setError(message);
      report('error', `Not tuned: ${message}.`);
    } finally {
      busy = false;
      changed();
    }
  };

  /* Tunes to the nearest station received above or below the current one, going round at the end of the band */
  const skip = (direction: 1 | -1) => {
    const current = tuned();
    if (current === null || busy) return;
    const distance = (hz: number) => (hz - current) * direction;
    const others = receivedStations().filter((hz) => hz !== current).sort((a, b) => distance(a) - distance(b));
    const target = others.find((hz) => distance(hz) > 0) ?? others[0];
    if (target === undefined) report('note', 'No other station received.');
    else void tuneTo(target);
  };
  previous.addEventListener('click', () => skip(-1));
  next.addEventListener('click', () => skip(1));

  /* The typed length in samples, 0 when there is none; null with the error shown when it cannot be recorded */
  const typedSamples = (): number | null => {
    const minutes = length.input.value.trim();
    const samples = Math.round(Number(minutes) * 60 * WAV_RATE);
    const valid = minutes === '' || (samples >= 1 && samples <= WAV_MAX_SAMPLES);
    setText(length.error, valid ? '' : `enter up to ${RECORD_MINUTES_MAX} minutes`);
    length.row.classList.toggle('invalid', !valid);
    return valid ? samples : null;
  };

  const typedStation = (): number | null => {
    const megahertz = Number(station.value);
    if (station.value.trim() === '' || !Number.isFinite(megahertz)) {
      station.setError('enter a frequency in MHz');
      return null;
    }
    return Math.round(megahertz * 1e6);
  };

  play.addEventListener('click', async () => {
    if (player.playing) {
      player.stop();
    } else {
      try {
        await player.play();
      } catch (error) {
        report('error', `Sound did not start: ${String(error)}.`);
      }
    }
    heard = [];
    changed();
  });

  record.addEventListener('click', async () => {
    const current = tuned();
    if (recording) {
      endRecording();
    } else if (current !== null) {
      fileName.input.value = '';
      const content = [fileName.row, length.row, el('p', 'hint', `Records ${formatMB(2 * WAV_RATE * 60)} per minute.`)];
      if (await openForm(RECORD_TEXT, content, 'Start recording', () => typedSamples() !== null)) {
        startRecording(current, fileName.input.value, typedSamples() ?? 0);
      }
    }
    changed();
  });

  volume.addEventListener('input', () => {
    player.setVolume(Number(volume.value) / 100);
    localStorage.setItem(VOLUME_KEY, volume.value);
  });

  tune.addEventListener('click', () => {
    const hz = typedStation();
    if (hz !== null && !busy) void tuneTo(hz);
  });

  savePreset.addEventListener('click', async () => {
    const current = tuned();
    if (current === null) return;
    presetName.input.value = loadPresetNames()[current] ?? '';
    if (!(await openForm(`Preset ${formatHz(current)}`, [presetName.row], 'Save'))) return;
    savePresets([...loadPresets(), current]);
    savePresetName(current, presetName.input.value.trim());
    changed();
  });

  park.addEventListener('click', async () => {
    if (busy) return;
    busy = true;
    changed();
    try {
      const reply = await postPark();
      report('ok', `Center moved to ${formatHz(tidyHz(reply.park.center_frequency_hz))}.`);
      setStatus(await getStatus());
    } catch (error) {
      report('error', `Not moved: ${error instanceof ApiError ? error.message : String(error)}.`);
    } finally {
      busy = false;
      changed();
    }
  });

  const drawPresets = (current: unknown) => {
    const list = loadPresets();
    const names = loadPresetNames();
    setText(savePreset, list.some((hz) => hz === current) ? 'Rename preset' : 'Save as preset');
    const signature = `${list.join(',')}:${JSON.stringify(names)}:${String(current)}:${busy}`;
    if (signature === shownPresets) return;
    shownPresets = signature;
    presets.replaceChildren(
      ...list.map((hz) => {
        const choose = el('button', `preset${hz === current ? ' current' : ''}`, presetText(hz, names[hz]));
        choose.type = 'button';
        choose.disabled = busy;
        choose.addEventListener('click', () => void tuneTo(hz));
        const remove = el('button', 'preset-remove', 'x');
        remove.type = 'button';
        remove.title = `Remove ${formatHz(hz)} from the presets`;
        remove.addEventListener('click', () => {
          savePresets(loadPresets().filter((entry) => entry !== hz));
          savePresetName(hz, '');
          changed();
        });
        return el('span', 'preset-entry', choose, remove);
      }),
    );
  };

  const update = () => {
    const status = state.status;
    const loaded = loadedProfile()?.name === PROFILE && status?.module;
    panel.hidden = details.hidden = !loaded;
    if (!loaded || !status?.module) {
      // during a switch fm-v1 may still come back, as after a service restart: Play and the recording stay on
      if (status?.dfx.state !== 'SWITCHING') {
        if (player.playing) player.stop();
        endRecording();
      }
      return;
    }
    const parameters = status.module.parameters;
    const current = parameters.station_hz;
    if (typeof current === 'number') station.setLive(trimmed(current / 1e6, 6));
    drawPresets(current);
    const running = status.dfx.state === 'ACTIVE';
    setText(play, player.playing ? 'Stop' : 'Play');
    play.disabled = !running && !player.playing;
    setText(record, recording ? 'Stop recording' : RECORD_TEXT);
    record.disabled = !running && !recording;
    if (recording) {
      setReading(recordState, `${formatSeconds(recording.file.samples / WAV_RATE)}, ${formatMB(recording.file.bytes)}`, recording.name);
    } else {
      setReading(recordState, recorded, 'ended');
    }
    tune.disabled = previous.disabled = next.disabled = savePreset.disabled = park.disabled = busy || !running;
    setText(summary, running ? '' : 'The stream is stopped. Start it under Diagnostics.');
    summary.hidden = running;

    const now = clock();
    const played = heard.filter((entry) => entry.at <= now);
    const latest = played[played.length - 1];
    const ended = (window: number) => played.filter((entry) => entry.at + entry.duration <= now && entry.at + entry.duration > now - window);
    if (latest?.power !== null && latest?.power !== undefined) {
      signal.meter.value = Math.max(SIGNAL_RANGE[0], latest.power);
      setReading(signal.text, `${latest.power.toFixed(0)} dBFS`);
      setReading(signalExact.cell, `${latest.power.toFixed(1)} dBFS`);
    } else {
      signal.meter.value = SIGNAL_RANGE[0];
      setText(signal.text, 'no reading');
      setText(signalExact.cell, 'no reading');
    }
    if (latest?.swing !== null && latest?.swing !== undefined) {
      swing.meter.value = Math.min(SWING_RANGE_KHZ[1], latest.swing / 1000);
      setReading(swing.text, `${Math.round(latest.swing / 1000)} kHz`);
      setReading(swingExact.cell, `${(latest.swing / 1000).toFixed(1)} kHz, ${Math.round((100 * latest.swing) / FULL_SWING_HZ)} % of 75 kHz`);
    } else {
      swing.meter.value = 0;
      setText(swing.text, 'no reading');
      setText(swingExact.cell, 'no reading');
    }
    const recent = ended(RMS_WINDOW_S);
    const second = ended(PEAK_WINDOW_S);
    const samples = recent.reduce((sum, entry) => sum + entry.count, 0);
    if (samples > 0) {
      const rms = dbfs(Math.sqrt(recent.reduce((sum, entry) => sum + entry.sumSquares, 0) / samples));
      const peak = dbfs(Math.max(...second.map((entry) => entry.peak)));
      level.meter.value = Number.isFinite(peak) ? Math.max(LEVEL_RANGE[0], peak) : LEVEL_RANGE[0];
      setReading(level.text, Number.isFinite(peak) ? `${peak.toFixed(0)} dBFS` : 'silent');
      setReading(levelExact.cell, Number.isFinite(peak) ? `RMS ${rms.toFixed(1)}, peak ${peak.toFixed(1)} dBFS` : 'silent');
    } else {
      level.meter.value = LEVEL_RANGE[0];
      setText(level.text, 'no audio yet');
      setText(levelExact.cell, 'no audio yet');
    }
    const squelchText =
      parameters.squelch_dbfs === 'off'
        ? 'off'
        : !latest
          ? 'no audio yet'
          : latest.squelched
            ? parameters.monitor
              ? 'closed, played under it'
              : 'closed: muted'
            : 'open';
    squelchTable.hidden = parameters.squelch_dbfs === 'off';
    setText(squelch.cell, `${squelchText}${latest?.settling ? '; retuning' : ''}`);
    const readouts = status.module.readouts;
    const offsetHz = readouts?.frequency_offset_hz;
    setReading(
      offset.cell,
      offsetHz === null || offsetHz === undefined
        ? 'measuring'
        : `${offsetHz >= 0 ? '+' : ''}${offsetHz.toFixed(0)} Hz over ${readouts?.offset_seconds ?? 0} s`,
    );
    setText(underruns.cell, player.playing ? String(player.underruns) : 'not playing');
    setReading(
      queue.cell,
      player.playing
        ? `${Math.round(player.queuedS * 1000)} ms, target ${Math.round(player.targetS * 1000)} ms`
        : 'not playing',
    );
    setReading(
      rate.cell,
      player.playing ? `${player.ratio >= 1 ? '+' : ''}${((player.ratio - 1) * 100).toFixed(3)} %` : 'not playing',
    );
    setReading(dropped.cell, player.playing ? `${Math.round(player.droppedS * 1000)} ms` : 'not playing');
  };

  const active = () => loadedProfile()?.name === PROFILE && state.status?.module !== null && state.status?.module !== undefined;

  const band = (): FrequencyBand | null => {
    const schema = active() ? loadedProfile()?.parameters.find((parameter) => parameter.name === 'station_hz') : undefined;
    if (schema?.min === undefined || schema.max === undefined) return null;
    return {
      lowHz: schema.min - CHANNEL_STEP_HZ / 2,
      highHz: schema.max + CHANNEL_STEP_HZ / 2,
      firstChannelHz: schema.min,
      channelStepHz: CHANNEL_STEP_HZ,
    };
  };

  const tuned = (): number | null => {
    const current = state.status?.module?.parameters.station_hz;
    return active() && typeof current === 'number' ? current : null;
  };

  const pick = (hz: number): PickAction | null => {
    if (!active() || busy || state.status?.dfx.state !== 'ACTIVE') return null;
    const target = Math.round((hz - CHANNEL_ORIGIN_HZ) / CHANNEL_STEP_HZ) * CHANNEL_STEP_HZ + CHANNEL_ORIGIN_HZ;
    const schema = loadedProfile()?.parameters.find((parameter) => parameter.name === 'station_hz');
    if ((schema?.min !== undefined && target < schema.min) || (schema?.max !== undefined && target > schema.max)) return null;
    return { text: `Click to tune ${formatHz(target)}`, run: () => void tuneTo(target) };
  };

  return { panel, details, update, active, band, tuned, pick };
}
