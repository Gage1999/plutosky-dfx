/*
 * The stream card: start and stop, the loaded module's parameters as a form
 * generated from its profile schema, and what the page receives
 */
import { ApiError, getStatus, putParameters, putStream } from './api';
import { card, el, setText, valueTable } from './dom';
import { Field } from './field';
import { formatCount, formatHz } from './format';
import { changed, loadedProfile, setStatus, state } from './state';
import type { ParameterSchema, ParameterValues, Profile } from './types';

const END_REASONS: Record<string, string> = {
  stopped: 'stopped on request',
  switch: 'stopped for a module switch',
  radio_change: 'restarted for a radio change',
  parameter_change: 'restarted for a parameter change',
  fault: 'stopped by a fault',
};

const LOG2_SUFFIX = ', log2';
const LOG2_CHOICES_MAX = 16;

/* True for an integer parameter that holds the log2 of a size or count: it is shown as a list of the real numbers */
function isLog2(schema: ParameterSchema): boolean {
  return (
    schema.type === 'integer' &&
    schema.name.endsWith('_log2') &&
    schema.min !== undefined &&
    schema.max !== undefined &&
    schema.min >= 0 &&
    schema.max - schema.min < LOG2_CHOICES_MAX
  );
}

function parameterTitle(schema: ParameterSchema): string {
  return isLog2(schema) && schema.title.endsWith(LOG2_SUFFIX) ? schema.title.slice(0, -LOG2_SUFFIX.length) : schema.title;
}

function parameterControl(schema: ParameterSchema): HTMLInputElement | HTMLSelectElement {
  if (isLog2(schema)) {
    const select = el('select');
    // the option value stays the log2 the service takes; only the text is the real number
    for (let value = schema.min!; value <= schema.max!; value++) select.append(new Option(String(2 ** value), String(value)));
    return select;
  }
  if (schema.type === 'enum') {
    const select = el('select');
    select.append(...(schema.values ?? []).map((value) => new Option(value, value)));
    return select;
  }
  const input = el('input');
  if (schema.type === 'boolean') {
    input.type = 'checkbox';
  } else {
    input.type = 'text';
    input.inputMode = schema.type === 'integer' ? 'numeric' : 'decimal';
    input.autocomplete = 'off';
  }
  return input;
}

function parameterHint(schema: ParameterSchema): string {
  if (isLog2(schema)) return `${2 ** schema.min!} to ${2 ** schema.max!}; default ${2 ** Number(schema.default)}`;
  const unit = schema.unit ? ` ${schema.unit}` : '';
  const range = schema.min !== undefined && schema.max !== undefined ? `${schema.min} to ${schema.max}${unit}; ` : '';
  return `${range}default ${schema.default}${unit}`;
}

/* Builds the stream card and returns it with its redraw function */
export function streamView(): { panel: HTMLElement; update(): void } {
  const { panel, content } = card('Stream', 'stream');
  const summary = el('p', 'summary');
  const toggle = el('button', 'primary', 'Start stream');
  toggle.type = 'button';
  const toggleResult = el('p', 'result');
  const form = el('form', 'form');
  const formTitle = el('h3', '', 'Module parameters');
  const fieldRows = el('div');
  const apply = el('button', 'primary', 'Apply');
  apply.type = 'submit';
  const revert = el('button', '', 'Revert');
  revert.type = 'button';
  const result = el('p', 'result');
  form.append(formTitle, fieldRows, el('div', 'actions', apply, revert), result);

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
  content.append(summary, el('div', 'actions', toggle), toggleResult, form, el('h3', '', 'Received frames'), received.element);

  let busy = false;
  let builtFor: string | null = null;
  let fields: { schema: ParameterSchema; field: Field }[] = [];

  const refreshControls = () => {
    const anyDirty = fields.some(({ field }) => field.dirty);
    apply.disabled = busy || !anyDirty;
    revert.disabled = busy || !anyDirty;
    toggle.disabled = busy || loadedProfile() === null || state.status?.dfx.state === 'SWITCHING';
  };

  const buildFields = (profile: Profile | null) => {
    builtFor = profile?.name ?? null;
    fields = (profile?.parameters ?? []).map((schema) => {
      const field = new Field(parameterTitle(schema), parameterControl(schema), schema.unit ?? '', refreshControls);
      field.setHint(parameterHint(schema));
      return { schema, field };
    });
    fieldRows.replaceChildren(...fields.map(({ field }) => field.row));
    form.hidden = fields.length === 0;
    setText(formTitle, profile ? `${profile.title}: parameters` : 'Module parameters');
  };

  const update = () => {
    const status = state.status;
    if (!status) return;
    const profile = loadedProfile();
    if ((profile?.name ?? null) !== builtFor) buildFields(profile);
    const values = status.module?.parameters ?? {};
    for (const { schema, field } of fields) {
      const value = values[schema.name];
      if (value !== undefined) field.setLive(String(value));
    }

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

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (busy) return;
    setText(result, '');
    const request: ParameterValues = {};
    let valid = true;
    for (const { schema, field } of fields) {
      field.setError(null);
      if (!field.dirty) continue;
      if (schema.type === 'boolean') {
        request[schema.name] = field.value === 'true';
      } else if (schema.type === 'enum') {
        request[schema.name] = field.value;
      } else {
        const number = Number(field.value);
        if (field.value.trim() === '' || !Number.isFinite(number)) {
          field.setError('enter a number');
          valid = false;
        } else {
          request[schema.name] = number;
        }
      }
    }
    if (!valid || Object.keys(request).length === 0) return;
    busy = true;
    refreshControls();
    try {
      const parameters = await putParameters(request);
      fields.forEach(({ field }) => field.revert());
      if (state.status?.module) {
        state.status.module.parameters = parameters;
        changed();
      }
      report(result, 'ok', state.status?.dfx.state === 'ACTIVE' ? 'Applied. The stream restarted under a new epoch.' : 'Applied. Takes effect at the next start.');
      setStatus(await getStatus());
    } catch (error) {
      const failure = error instanceof ApiError ? error : new ApiError(0, 'internal', String(error));
      const named = fields.find(({ schema }) => schema.name === failure.field);
      if (named) {
        named.field.setError(failure.message);
        report(result, 'error', 'Not applied: nothing was changed.');
      } else {
        report(result, 'error', `Not applied: ${failure.message}.`);
      }
    } finally {
      busy = false;
      refreshControls();
    }
  });

  revert.addEventListener('click', () => {
    fields.forEach(({ field }) => field.revert());
    setText(result, '');
    refreshControls();
  });

  return { panel, update };
}
