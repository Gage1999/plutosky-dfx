/*
 * One labelled form control that follows a live value until the user edits it
 * Shared by the radio form and the generated module parameter form
 */
import { el, setText } from './dom';

export class Field {
  readonly row: HTMLElement;
  private live = '';
  private edited = false;
  private readonly hint = el('span', 'hint');
  private readonly error = el('span', 'field-error');

  constructor(
    label: string,
    readonly control: HTMLInputElement | HTMLSelectElement,
    unit = '',
    onEdit: () => void = () => {},
    idPrefix = 'field',
  ) {
    const id = `${idPrefix}-${label.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`;
    control.id = id;
    const labelElement = el('label', '', label);
    labelElement.htmlFor = id;
    this.row = el(
      'div',
      'field',
      labelElement,
      el('div', 'control', control, el('span', 'unit', unit)),
      el('div', 'notes', this.error, this.hint),
    );
    const onInput = () => {
      this.edited = true;
      this.markDirty();
      onEdit();
    };
    control.addEventListener('input', onInput);
    control.addEventListener('change', onInput);
  }

  get value(): string {
    return this.control instanceof HTMLInputElement && this.control.type === 'checkbox'
      ? String(this.control.checked)
      : this.control.value;
  }

  private setValue(text: string): void {
    if (this.control instanceof HTMLInputElement && this.control.type === 'checkbox') {
      this.control.checked = text === 'true';
    } else {
      this.control.value = text;
    }
  }

  /* True when the user has changed the control to something other than the live value */
  get dirty(): boolean {
    return this.edited && this.value !== this.live;
  }

  private markDirty(): void {
    this.row.classList.toggle('dirty', this.dirty);
  }

  /* Gives the field the current device value; an edited field keeps its text */
  setLive(text: string): void {
    const wasDirty = this.dirty;
    this.live = text;
    if (!wasDirty) {
      this.setValue(text);
      this.edited = false;
    }
    this.markDirty();
  }

  /* Drops the edit and shows the live value again */
  revert(): void {
    this.setValue(this.live);
    this.edited = false;
    this.setError(null);
    this.markDirty();
  }

  setHint(text: string): void {
    setText(this.hint, text);
  }

  setError(message: string | null): void {
    setText(this.error, message ?? '');
    this.row.classList.toggle('invalid', message !== null);
  }
}
