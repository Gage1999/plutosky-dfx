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
        setText(cell, value());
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
