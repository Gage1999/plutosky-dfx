/*
 * The radio form: shows the settings read back from the AD9363 and sends
 * only the fields the user changed
 * Range checks are left to the service, whose limits come from the driver
 */
import { ApiError, getStatus, putRadio } from './api';
import { el, foldingCard, setText } from './dom';
import { Field } from './field';
import { tidyHz, trimmed } from './format';
import type { PickAction } from './spectrum';
import { changed, setStatus, state } from './state';
import { addStepper } from './stepper';
import type { Radio, RadioRequest, RangeCapability } from './types';

const CENTER_STEP_MHZ = 1;
// a center picked on the spectrum is rounded to about this fraction of the band, at 1, 2 or 5 times a power of ten
const PICK_GRID_PER_BAND = 256;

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

// the API's field names as the form labels them, for the device's warnings
const FIELD_LABELS: Record<string, string> = {
  ...Object.fromEntries(NUMERIC_SETTINGS.map((setting) => [setting.key, setting.label])),
  gain_mode: 'Gain mode',
};

function shown(setting: NumericSetting, apiValue: number): string {
  const value = setting.key === 'center_frequency_hz' ? tidyHz(apiValue) : apiValue;
  return trimmed(value / setting.scale, setting.decimals);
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

/* The largest of 1, 2 or 5 times a power of ten that is at most the value */
function roundStep(value: number): number {
  const decade = 10 ** Math.floor(Math.log10(value));
  return [5, 2, 1].map((factor) => factor * decade).find((step) => step <= value) ?? decade;
}

const GAIN_MODE_TEXT: Record<string, string> = {
  manual: 'Manual',
  slow_attack: 'Automatic, slow',
  fast_attack: 'Automatic, fast',
  hybrid: 'Automatic, hybrid',
};

function fillOptions(select: HTMLSelectElement, values: string[], text: Record<string, string> = {}): void {
  const current = Array.from(select.options, (option) => option.value);
  if (current.length === values.length && current.every((value, index) => value === values[index])) return;
  select.replaceChildren(...values.map((value) => new Option(text[value] ?? value, value)));
}

/*
 * Builds the radio card and returns it with its redraw function, and what a click on the spectrum does
 * with no decoder to tune: centers the radio there
 */
export function radioView(): { panel: HTMLElement; update(): void; pick(hz: number): PickAction | null } {
  const { panel, content } = foldingCard('Radio', 'radio', true);
  const numericFields = new Map<NumericKey, Field>();
  const form = el('form', 'form');
  const apply = el('button', 'primary', 'Apply');
  apply.type = 'submit';
  const revert = el('button', '', 'Revert');
  revert.type = 'button';
  const result = el('p', 'result');
  const warnings = el('ul', 'warnings');
  const held = el('p', 'result note');
  const outside = el('p', 'hint outside');
  let busy = false;
  let shownWarnings = '';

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
  const center = numericFields.get('center_frequency_hz')!;
  center.row.classList.add('prominent');
  const gainMode = new Field('Gain mode', el('select'), '', refreshControls);
  const fields = () => [...numericFields.values(), gainMode];

  form.append(
    numericFields.get('center_frequency_hz')!.row,
    numericFields.get('sample_rate_sps')!.row,
    numericFields.get('rf_bandwidth_hz')!.row,
    gainMode.row,
    gain.row,
    outside,
    el('div', 'actions', apply, revert),
  );
  content.append(form, held, result, warnings);

  const showRadio = (radio: Radio) => {
    for (const setting of NUMERIC_SETTINGS) {
      numericFields.get(setting.key)!.setLive(shown(setting, radio[setting.key]));
    }
    gainMode.setLive(radio.gain_mode);
    const signature = JSON.stringify(radio.warnings);
    if (signature === shownWarnings) return;
    shownWarnings = signature;
    const describe = (warning: Radio['warnings'][number]) => `${FIELD_LABELS[warning.field] ?? warning.field}: ${warning.message}`;
    const unguaranteed = radio.warnings.filter((warning) => warning.code === 'unguaranteed');
    const others = radio.warnings.filter((warning) => warning.code !== 'unguaranteed');
    const items = others.map((warning) => el('li', '', el('span', 'badge warn', warning.code), ` ${describe(warning)}`));
    const names = unguaranteed.map((warning) => FIELD_LABELS[warning.field] ?? warning.field).join(', ');
    setText(outside, names && `Works, but beyond the chip's rated range: ${names}`);
    warnings.replaceChildren(...items);
  };

  const update = () => {
    const status = state.status;
    if (!status) return;
    const capabilities = status.capabilities;
    fillOptions(gainMode.control as HTMLSelectElement, capabilities.gain_modes, GAIN_MODE_TEXT);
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
    return valid ? request : null;
  };

  /* One line per setting the device changed from what was asked for */
  const describeDifferences = (request: RadioRequest, radio: Radio): string[] => {
    const notes = radio.warnings.filter((warning) => warning.code === 'adjusted').map((warning) => warning.message);
    for (const setting of NUMERIC_SETTINGS) {
      const asked = request[setting.key];
      const adjusted = radio.warnings.some((warning) => warning.code === 'adjusted' && warning.field === setting.key);
      if (asked !== undefined && shown(setting, asked) !== shown(setting, radio[setting.key]) && !adjusted) {
        notes.push(
          `${setting.label} is ${shown(setting, radio[setting.key])} ${setting.unit}, ` +
            `the nearest the radio can set to ${shown(setting, asked)}`,
        );
      }
    }
    return notes;
  };

  /* Sends a request and reports it; the fields given go back to the device's values once it is applied */
  const send = async (request: RadioRequest, sent: Field[]) => {
    busy = true;
    refreshControls();
    try {
      const radio = await putRadio(request);
      // an "adjusted" warning describes this request only, so it is not kept with the settings
      const settled = { ...radio, warnings: radio.warnings.filter((warning) => warning.code !== 'adjusted') };
      sent.forEach((field) => field.revert());
      // drawn now: until the queued redraw the reverted fields would show the settings from before the request
      showRadio(settled);
      const notes = describeDifferences(request, radio);
      setText(result, ['Applied.', ...notes].join(' '));
      result.classList.add(notes.length ? 'note' : 'ok');
      if (state.status) {
        state.status.radio = settled;
        changed();
      }
      // the gain range moves with the frequency, so the limits are read again
      setStatus(await getStatus());
    } catch (error) {
      const failure = error instanceof ApiError ? error : new ApiError(0, 'internal', String(error));
      const field = failure.field ? numericFields.get(failure.field as NumericKey) : undefined;
      const named = field ?? (failure.field === 'gain_mode' ? gainMode : undefined);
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
  };

  const clearReport = () => {
    fields().forEach((field) => field.setError(null));
    setText(result, '');
    result.className = 'result';
  };

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    if (busy) return;
    clearReport();
    const request = collect();
    if (!request || Object.keys(request).length === 0) return;
    void send(request, fields());
  });

  /* Moves the center alone, leaving any other edit in the form as it is */
  const centerOn = (hz: number) => {
    if (busy || state.status === null || holdingCapture() !== null) return;
    clearReport();
    void send({ center_frequency_hz: hz }, [center]);
  };

  addStepper(center, CENTER_STEP_MHZ, () => {
    const megahertz = Number(center.value);
    if (!center.dirty || !Number.isFinite(megahertz)) return true;
    if (busy) return false;
    centerOn(Math.round(megahertz * 1e6));
    return true;
  });

  const pick = (hz: number): PickAction | null => {
    const status = state.status;
    if (!status || busy || holdingCapture() !== null) return null;
    const grid = roundStep(status.radio.sample_rate_sps / PICK_GRID_PER_BAND);
    const target = Math.round(hz / grid) * grid;
    // in MHz, as the pointer line and the center field give it
    return { text: `Click to center the radio on ${trimmed(target / 1e6, 6)} MHz`, run: () => centerOn(target) };
  };

  revert.addEventListener('click', () => {
    fields().forEach((field) => field.revert());
    setText(result, '');
    refreshControls();
  });

  return { panel, update, pick };
}
