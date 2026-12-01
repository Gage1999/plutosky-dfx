/*
 * The radio form: shows the settings read back from the AD9363 and sends
 * only the fields the user changed
 * Range checks are left to the service, whose limits come from the driver
 */
import { ApiError, getStatus, putRadio } from './api';
import { card, el, setText } from './dom';
import { Field } from './field';
import { trimmed } from './format';
import { changed, setStatus, state } from './state';
import type { Radio, RadioRequest, RangeCapability } from './types';

type NumericKey = 'center_frequency_hz' | 'sample_rate_sps' | 'rf_bandwidth_hz' | 'gain_db';

interface NumericSetting {
  key: NumericKey;
  label: string;
  unit: string;
  /* API units per displayed unit */
  scale: number;
  decimals: number;
}

const NUMERIC_SETTINGS: NumericSetting[] = [
  { key: 'center_frequency_hz', label: 'Center frequency', unit: 'MHz', scale: 1e6, decimals: 6 },
  { key: 'sample_rate_sps', label: 'Sample rate', unit: 'MSPS', scale: 1e6, decimals: 6 },
  { key: 'rf_bandwidth_hz', label: 'RF bandwidth', unit: 'MHz', scale: 1e6, decimals: 6 },
  { key: 'gain_db', label: 'Gain', unit: 'dB', scale: 1, decimals: 0 },
];

function shown(setting: NumericSetting, apiValue: number): string {
  return trimmed(apiValue / setting.scale, setting.decimals);
}

function rangeHint(setting: NumericSetting, range: RangeCapability): string {
  let hint = `${shown(setting, range.min)} to ${shown(setting, range.max)} ${setting.unit}`;
  if (range.guaranteed_min !== undefined && range.guaranteed_max !== undefined) {
    hint += `; guaranteed ${shown(setting, range.guaranteed_min)} to ${shown(setting, range.guaranteed_max)}`;
  } else if (range.guaranteed_max !== undefined) {
    hint += `; guaranteed up to ${shown(setting, range.guaranteed_max)}`;
  }
  return hint;
}

function fillOptions(select: HTMLSelectElement, values: string[]): void {
  const current = Array.from(select.options, (option) => option.value);
  if (current.length === values.length && current.every((value, index) => value === values[index])) return;
  select.replaceChildren(...values.map((value) => new Option(value, value)));
}

/* Builds the radio card and returns it with its redraw function */
export function radioView(): { panel: HTMLElement; update(): void } {
  const { panel, content } = card('Radio', 'radio');
  const numericFields = new Map<NumericKey, Field>();
  const form = el('form', 'form');
  const apply = el('button', 'primary', 'Apply');
  apply.type = 'submit';
  const revert = el('button', '', 'Revert');
  revert.type = 'button';
  const result = el('p', 'result');
  const warnings = el('ul', 'warnings');
  const held = el('p', 'result note');
  let busy = false;

  // the service refuses radio changes while a recording is armed, recording or draining
  const holdingCapture = () => {
    const capture = state.status?.capture;
    return capture && capture.state !== 'done' ? capture : null;
  };

  const refreshControls = () => {
    const anyDirty = fields().some((field) => field.dirty);
    apply.disabled = busy || !anyDirty || state.status === null || holdingCapture() !== null;
    revert.disabled = busy || !anyDirty;
    gain.control.disabled = gainMode.value !== 'manual';
  };

  for (const setting of NUMERIC_SETTINGS) {
    const input = el('input');
    input.type = 'text';
    input.inputMode = 'decimal';
    input.autocomplete = 'off';
    numericFields.set(setting.key, new Field(setting.label, input, setting.unit, refreshControls));
  }
  const gain = numericFields.get('gain_db')!;
  const gainMode = new Field('Gain mode', el('select'), '', refreshControls);
  const rfPort = new Field('Antenna port', el('select'), '', refreshControls);
  const fields = () => [...numericFields.values(), gainMode, rfPort];

  form.append(
    numericFields.get('center_frequency_hz')!.row,
    numericFields.get('sample_rate_sps')!.row,
    numericFields.get('rf_bandwidth_hz')!.row,
    gainMode.row,
    gain.row,
    rfPort.row,
    el('div', 'actions', apply, revert),
  );
  content.append(form, held, result, warnings);

  const showRadio = (radio: Radio) => {
    for (const setting of NUMERIC_SETTINGS) {
      numericFields.get(setting.key)!.setLive(shown(setting, radio[setting.key]));
    }
    gainMode.setLive(radio.gain_mode);
    rfPort.setLive(radio.rf_port);
    warnings.replaceChildren(
      ...radio.warnings.map((warning) =>
        el('li', '', el('span', 'badge warn', warning.code), ` ${warning.field}: ${warning.message}`),
      ),
    );
  };

  const update = () => {
    const status = state.status;
    if (!status) return;
    const capabilities = status.capabilities;
    fillOptions(gainMode.control as HTMLSelectElement, capabilities.gain_modes);
    fillOptions(rfPort.control as HTMLSelectElement, capabilities.rf_ports);
    rfPort.control.disabled = capabilities.rf_ports.length < 2;
    rfPort.setHint(capabilities.rf_ports.length < 2 ? 'the only port wired on this board' : '');
    for (const setting of NUMERIC_SETTINGS) {
      numericFields.get(setting.key)!.setHint(rangeHint(setting, capabilities[setting.key]));
    }
    showRadio(status.radio);
    const capture = holdingCapture();
    held.hidden = capture === null;
    if (capture) setText(held, `Held by recording ${capture.capture_id}: the radio cannot change until it ends, so the file has one setting.`);
    refreshControls();
  };

  /* Collects the edited fields in API units; null when a field does not hold a number */
  const collect = (): RadioRequest | null => {
    const request: RadioRequest = {};
    let valid = true;
    for (const setting of NUMERIC_SETTINGS) {
      const field = numericFields.get(setting.key)!;
      if (!field.dirty || field.control.disabled) continue;
      const number = Number(field.value);
      if (field.value.trim() === '' || !Number.isFinite(number)) {
        field.setError('enter a number');
        valid = false;
        continue;
      }
      request[setting.key] = setting.scale === 1 ? number : Math.round(number * setting.scale);
    }
    if (gainMode.dirty) request.gain_mode = gainMode.value;
    if (rfPort.dirty) request.rf_port = rfPort.value;
    return valid ? request : null;
  };

  /* One line per setting the device changed from what was asked for */
  const describeDifferences = (request: RadioRequest, radio: Radio): string[] => {
    const notes = radio.warnings.filter((warning) => warning.code === 'adjusted').map((warning) => warning.message);
    for (const setting of NUMERIC_SETTINGS) {
      const asked = request[setting.key];
      const adjusted = radio.warnings.some((warning) => warning.code === 'adjusted' && warning.field === setting.key);
      if (asked !== undefined && asked !== radio[setting.key] && !adjusted) {
        notes.push(
          `${setting.label} is ${shown(setting, radio[setting.key])} ${setting.unit}, ` +
            `the nearest the radio can set to ${shown(setting, asked)}`,
        );
      }
    }
    return notes;
  };

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (busy) return;
    fields().forEach((field) => field.setError(null));
    setText(result, '');
    result.className = 'result';
    const request = collect();
    if (!request || Object.keys(request).length === 0) return;
    busy = true;
    refreshControls();
    try {
      const radio = await putRadio(request);
      fields().forEach((field) => field.revert());
      const notes = describeDifferences(request, radio);
      setText(result, ['Applied.', ...notes].join(' '));
      result.classList.add(notes.length ? 'note' : 'ok');
      if (state.status) {
        // an "adjusted" warning describes this request only, so it is not kept with the settings
        state.status.radio = { ...radio, warnings: radio.warnings.filter((warning) => warning.code !== 'adjusted') };
        changed();
      }
      // the gain range moves with the frequency, so the limits are read again
      setStatus(await getStatus());
    } catch (error) {
      const failure = error instanceof ApiError ? error : new ApiError(0, 'internal', String(error));
      const field = failure.field ? numericFields.get(failure.field as NumericKey) : undefined;
      const named = field ?? (failure.field === 'gain_mode' ? gainMode : failure.field === 'rf_port' ? rfPort : undefined);
      if (named) {
        named.setError(failure.message);
        setText(result, 'Not applied: nothing was changed.');
      } else {
        setText(result, `Not applied: ${failure.message}.`);
      }
      result.classList.add('error');
    } finally {
      busy = false;
      refreshControls();
    }
  });

  revert.addEventListener('click', () => {
    fields().forEach((field) => field.revert());
    setText(result, '');
    refreshControls();
  });

  return { panel, update };
}
