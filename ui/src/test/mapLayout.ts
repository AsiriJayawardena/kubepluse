import { onTestFinished } from 'vitest';

interface Place {
  x: number;
  y: number;
  width: number;
  height: number;
}

const nth = (element: Element, all: ParentNode | null, selector: string) => [...(all?.querySelectorAll(selector) ?? [])].indexOf(element);

/**
 * jsdom lays nothing out: every part of the map would stand at 0, 0 and count as hidden. After
 * `stubMapLayout()` the left lane stands at x = 0 with one card below the other, and the boxes beside it
 * from x = 400, 400 px apart, each with its name on top and its blocks one below the other.
 */
export function stubMapLayout(): void {
  const place = (element: HTMLElement): Place => {
    const world = element.closest('.kp-map__world');
    if (!world || element === world) return { x: 0, y: 0, width: 1000, height: 600 };
    if (element.dataset.card !== undefined) return { x: 0, y: 50 * nth(element, world, '[data-card]'), width: 240, height: 44 };
    const box = element.closest('[data-box]');
    if (!box) return { x: 0, y: 0, width: 240, height: 600 };
    const left = 400 + 400 * nth(box, world, '[data-box]');
    if (element === box) return { x: left, y: 0, width: 352, height: 600 };
    if (element.classList.contains('kp-map__head')) return { x: left, y: 0, width: 352, height: 64 };
    const block = element.closest('[data-block]');
    const top = block ? 70 + 60 * nth(block, box, '[data-block]') : 70;
    if (element === block) return { x: left + 16, y: top, width: 320, height: 50 };
    const square = nth(element, block ?? box, '[data-square]');
    if (square === -1) return { x: left + 16, y: top, width: 100, height: 18 };
    return { x: left + 16 + 30 * square, y: top + 22, width: 26, height: 26 };
  };
  const proto = HTMLElement.prototype;
  const values: Record<string, (this: HTMLElement) => unknown> = {
    offsetParent() {
      return this.closest('[hidden]') ? null : this.classList.contains('kp-map__world') ? this.parentElement : (this.closest('.kp-map__world') ?? this.parentElement);
    },
    offsetLeft() {
      return place(this).x;
    },
    offsetTop() {
      return place(this).y;
    },
    offsetWidth() {
      return place(this).width;
    },
    offsetHeight() {
      return place(this).height;
    },
    clientWidth() {
      return 1200;
    },
    clientHeight() {
      return 700;
    },
  };
  for (const [name, get] of Object.entries(values)) {
    const owner = name.startsWith('client') ? Element.prototype : proto;
    const before = Object.getOwnPropertyDescriptor(owner, name);
    Object.defineProperty(owner, name, { configurable: true, get });
    onTestFinished(() => {
      if (before) Object.defineProperty(owner, name, before);
    });
  }
}
