/*
 * How a module parameter appears in a form: its control, title, unit and hint, and the conversion
 * between the value the service keeps and the text the page shows
 */
import { el } from './dom';
import { trimmed } from './format';
import type { ParameterSchema, ParameterValue } from './types';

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

/* A frequency in Hz is shown in MHz, as on the radio card */
function inMegahertz(schema: ParameterSchema): boolean {
  return schema.unit === 'Hz';
}

export function parameterTitle(schema: ParameterSchema): string {
  return isLog2(schema) && schema.title.endsWith(LOG2_SUFFIX) ? schema.title.slice(0, -LOG2_SUFFIX.length) : schema.title;
}

export function parameterUnit(schema: ParameterSchema): string {
  return inMegahertz(schema) ? 'MHz' : (schema.unit ?? '');
}

/* An enum value as a person writes it: "75us" is 75 microseconds, "broadcast" gets a capital */
function choiceText(value: string): string {
  const microseconds = /^(\d+)us$/.exec(value);
  return microseconds ? `${microseconds[1]} \u00b5s` : (value.charAt(0).toUpperCase() + value.slice(1)).replace(/_/g, ' ');
}

export function parameterControl(schema: ParameterSchema): HTMLInputElement | HTMLSelectElement {
  if (isLog2(schema)) {
    const select = el('select');
    // the option value stays the log2 the service takes; only the text is the real number
    for (let value = schema.min!; value <= schema.max!; value++) select.append(new Option(String(2 ** value), String(value)));
    return select;
  }
  if (schema.type === 'enum') {
    const select = el('select');
    select.append(...(schema.values ?? []).map((value) => new Option(choiceText(value), value)));
    return select;
  }
  const input = el('input');
  if (schema.type === 'boolean') {
    input.type = 'checkbox';
  } else {
    input.type = 'text';
    input.inputMode = schema.type === 'integer' && !inMegahertz(schema) ? 'numeric' : 'decimal';
    input.autocomplete = 'off';
  }
  return input;
}

/* A value the service keeps, as the page shows it */
export function displayValue(schema: ParameterSchema, value: ParameterValue | null | undefined): string {
  if (value === null || value === undefined) return '';
  if (inMegahertz(schema) && typeof value === 'number') return trimmed(value / 1e6, 6);
  return String(value);
}

export function parameterHint(schema: ParameterSchema): string {
  if (isLog2(schema)) return `${2 ** schema.min!} to ${2 ** schema.max!}; default ${2 ** Number(schema.default)}`;
  const unit = parameterUnit(schema) ? ` ${parameterUnit(schema)}` : '';
  const range =
    schema.min !== undefined && schema.max !== undefined
      ? `${displayValue(schema, schema.min)} to ${displayValue(schema, schema.max)}${unit}${schema.accepts_off ? ', or off' : ''}; `
      : '';
  const fallback = schema.required ? 'required' : `default ${displayValue(schema, schema.default)}${schema.default === 'off' ? '' : unit}`;
  return schema.type === 'enum' && !schema.required ? `default ${choiceText(String(schema.default))}` : `${range}${fallback}`;
}

/* The value to send for the text in a field, or the reason the text is not one */
export function readValue(schema: ParameterSchema, text: string): { value: ParameterValue } | { error: string } {
  if (schema.type === 'boolean') return { value: text === 'true' };
  if (schema.type === 'enum') return { value: text };
  if (schema.accepts_off && text.trim().toLowerCase() === 'off') return { value: 'off' };
  const number = Number(text);
  if (text.trim() === '' || !Number.isFinite(number)) return { error: schema.accepts_off ? 'enter a number or off' : 'enter a number' };
  return { value: inMegahertz(schema) ? Math.round(number * 1e6) : number };
}
