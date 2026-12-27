import { onTestFinished } from 'vitest';

export interface Played {
  element: Element;
  keyframes: Keyframe[];
  options: KeyframeAnimationOptions;
}

/**
 * jsdom has no Web Animations, so in a test nothing moves and everything that leaves is gone at once.
 * After `stubAnimations()` a movement started from script is recorded in `played`, and an element with
 * `data-kp-leaving` counts as moving (its CSS animation) until `end()`.
 */
export function stubAnimations(): { played: Played[]; end: () => void } {
  const played: Played[] = [];
  let end = () => {};
  const over = new Promise<void>((resolve) => {
    end = resolve;
  });
  const proto = Element.prototype as unknown as Record<string, unknown>;
  proto.animate = function animate(this: Element, keyframes: Keyframe[], options: KeyframeAnimationOptions) {
    played.push({ element: this, keyframes, options });
    return { finished: over, cancel: () => {} };
  };
  proto.getAnimations = function getAnimations(this: Element) {
    return this.hasAttribute('data-kp-leaving') ? [{ finished: over }] : [];
  };
  onTestFinished(() => {
    delete proto.animate;
    delete proto.getAnimations;
  });
  return { played, end: () => end() };
}
