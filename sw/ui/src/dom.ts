/* Small helpers for building DOM elements without a framework */

type Child = Node | string;

// the longest name the service takes for a recording
export const FILE_NAME_MAX = 120;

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

/*
 * Opens a window over the page with a form in it; resolves true when it is submitted, false when it is closed
 * With a cancel text it has a button for that; check can refuse a submit, which keeps the window open
 */
export function openForm(heading: string, content: Child[], texts: { submit: string; cancel?: string }, check = () => true): Promise<boolean> {
  const actions = el('div', 'actions', el('button', 'primary', texts.submit));
  const form = el('form', '', el('h2', '', heading), ...content, actions);
  const dialog = el('dialog', 'card', form);
  dialog.setAttribute('aria-label', heading);
  if (texts.cancel) {
    const cancel = el('button', '', texts.cancel);
    cancel.type = 'button';
    cancel.addEventListener('click', () => dialog.close());
    actions.prepend(cancel);
  }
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
 * Asks for a file name in a window over the page; resolves with the name given, or the suggested one when the
 * window is closed without any
 */
export async function askFileName(heading: string, detail: string, suggested: string): Promise<string> {
  const extension = suggested.slice(suggested.lastIndexOf('.'));
  const input = el('input');
  input.type = 'text';
  input.id = 'file-name';
  input.maxLength = FILE_NAME_MAX;
  input.autocomplete = 'off';
  input.placeholder = suggested.slice(0, -extension.length);
  const label = el('label', '', 'File name');
  label.htmlFor = input.id;
  const content = [
    el('p', 'summary', detail),
    label,
    el('div', 'name', input, el('span', 'unit', extension)),
    el('p', 'hint', 'Leave it empty to use the name shown.'),
  ];
  await openForm(heading, content, { submit: 'Save' });
  const typed = input.value.trim();
  const name = cleanFileName(typed.toLowerCase().endsWith(extension) ? typed.slice(0, -extension.length) : typed);
  return name ? name + extension : suggested;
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
