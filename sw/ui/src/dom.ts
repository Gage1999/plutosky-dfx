/* Small helpers for building DOM elements without a framework */

type Child = Node | string;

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
