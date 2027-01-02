/* Small helpers for building DOM elements without a framework */

type Child = Node | string;

// the longest name the service takes for a recording
const FILE_NAME_MAX = 120;
// long enough for the browser to have opened the file it saves
const FILE_URL_KEPT_MS = 60000;

/* Creates an element with a class list and children */
export function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  className = '',
  ...children: Child[]
): HTMLElementTagNameMap[K] {
  const element = document.createElement(tag);
  if (className) element.className = className;
  element.append(...children);
  return element;
}

/* Sets text only when it differs, so unchanged cells are not touched */
export function setText(element: HTMLElement, text: string): void {
  if (element.textContent !== text) element.textContent = text;
}

/* Starts a download of a same-origin URL through the browser's download manager; with no name the server gives it */
export function download(url: string, name = ''): void {
  const link = el('a');
  link.href = url;
  link.download = name;
  link.hidden = true;
  document.body.append(link);
  link.click();
  link.remove();
}

/* Saves data made in the page as a file, through the browser's downloads */
export function saveBlob(data: Blob, name: string): void {
  const url = URL.createObjectURL(data);
  download(url, name);
  window.setTimeout(() => URL.revokeObjectURL(url), FILE_URL_KEPT_MS);
}

/*
 * Opens a window over the page with a form in it; resolves true when it is submitted, false when it is closed
 * check can refuse a submit, which keeps the window open
 */
export function openForm(heading: string, content: Child[], submit: string, check = () => true): Promise<boolean> {
  const cancel = el('button', '', 'Cancel');
  cancel.type = 'button';
  const actions = el('div', 'actions', cancel, el('button', 'primary', submit));
  const form = el('form', '', el('h2', '', heading), ...content, actions);
  const dialog = el('dialog', 'card', form);
  dialog.setAttribute('aria-label', heading);
  cancel.addEventListener('click', () => dialog.close());
  let submitted = false;
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    if (!check()) return;
    submitted = true;
    dialog.close();
  });
  document.body.append(dialog);
  dialog.showModal();
  return new Promise((resolve) => {
    dialog.addEventListener('close', () => {
      dialog.remove();
      resolve(submitted);
    });
  });
}

/* A typed name without what Windows, macOS or Linux refuses in one, and without a leading dot, which hides the file */
export function cleanFileName(name: string): string {
  return name.replace(/[\\/:*?"<>|\u0000-\u001f]/g, '-').replace(/^[\s.]+/, '').trim();
}

/*
 * The name for a file from what was typed, which may have the extension already; the general name, whose extension
 * it takes, when nothing usable was typed
 */
export function fileNameFrom(typed: string, general: string): string {
  const extension = general.slice(general.lastIndexOf('.'));
  const text = typed.trim();
  const name = cleanFileName(text.toLowerCase().endsWith(extension) ? text.slice(0, -extension.length) : text);
  return name ? name + extension : general;
}

export interface InputRow {
  row: HTMLElement;
  input: HTMLInputElement;
  error: HTMLElement;
}

/* One labelled text input laid out like the other forms, its hint shown while it is empty */
export function inputRow(label: string, hint: string, unit = ''): InputRow {
  const input = el('input');
  input.type = 'text';
  input.autocomplete = 'off';
  input.id = `field-${label.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`;
  input.placeholder = hint;
  const caption = el('label', '', label);
  caption.htmlFor = input.id;
  const error = el('span', 'field-error');
  const row = el('div', 'field', caption, el('div', 'control', input, el('span', 'unit', unit)), el('div', 'notes', error));
  return { row, input, error };
}

/* The row that asks for a file name; left empty, the file gets its general name */
export function fileNameRow(): InputRow {
  const name = inputRow('File name', 'automatic');
  name.input.maxLength = FILE_NAME_MAX;
  return name;
}

// slow enough to read a number before it changes
const READING_INTERVAL_MS = 500;
const readings = new WeakMap<HTMLElement, { at: number; subject: string }>();

/*
 * Shows a live number, changed at most twice a second so it can be read
 * Words, and a reading of another subject such as another bin, are shown at once
 */
export function setReading(element: HTMLElement, text: string, subject = ''): void {
  const now = performance.now();
  const last = readings.get(element);
  const numbers = /\d/.test(text) && /\d/.test(element.textContent ?? '');
  if (numbers && last && last.subject === subject && now - last.at < READING_INTERVAL_MS) return;
  if (element.textContent !== text || last?.subject !== subject) readings.set(element, { at: now, subject });
  setText(element, text);
}

export interface ValueTable {
  element: HTMLElement;
  update(): void;
}

export type ValueRow = [label: string, value: () => string, title?: () => string];

/* A two-column table of labels and values; update() reads every value again */
export function valueTable(rows: ValueRow[]): ValueTable {
  const cells: HTMLElement[] = [];
  const body = el('tbody');
  for (const [label] of rows) {
    const cell = el('td', 'value');
    cells.push(cell);
    body.append(el('tr', '', el('th', '', label), cell));
  }
  return {
    element: el('table', 'values', body),
    update() {
      rows.forEach(([, value, title], index) => {
        const cell = cells[index]!;
        setReading(cell, value());
        cell.title = title ? title() : '';
      });
    },
  };
}

/* A titled panel; returns the panel and the element that holds its content */
export function card(title: string, className = ''): { panel: HTMLElement; content: HTMLElement } {
  const content = el('div', 'card-content');
  const panel = el('section', `card ${className}`.trim(), el('h2', '', title), content);
  return { panel, content };
}

/*
 * A card whose title folds it up; whether it is open is kept in this browser
 * open() unfolds it for something the user must see, without changing what is kept
 */
export function foldingCard(title: string, className: string, openAtFirst: boolean): { panel: HTMLElement; content: HTMLElement; open(): void } {
  const { panel, content } = card(title, `${className} folding`);
  const key = `plutosky.card.${className}`;
  const toggle = el('button', 'fold', title);
  toggle.type = 'button';
  panel.querySelector('h2')!.replaceChildren(toggle);
  let open = openAtFirst;
  const show = (next: boolean) => {
    open = next;
    content.hidden = !open;
    toggle.setAttribute('aria-expanded', String(open));
  };
  try {
    open = (localStorage.getItem(key) ?? (openAtFirst ? 'open' : 'closed')) === 'open';
  } catch {
    // no storage: the card starts as given
  }
  show(open);
  toggle.addEventListener('click', () => {
    show(!open);
    try {
      localStorage.setItem(key, open ? 'open' : 'closed');
    } catch {
      // the choice still applies to this page
    }
  });
  return { panel, content, open: () => show(true) };
}
