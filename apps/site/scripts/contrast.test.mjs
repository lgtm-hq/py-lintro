import { describe, expect, it } from 'vitest';
import { contrast, readableInk } from './contrast.mjs';

describe('WCAG palette ink', () => {
  it('implements the WCAG black/white reference ratio and keeps passing ink', () => {
    expect(contrast('#000000', '#ffffff')).toBe(21);
    expect(readableInk('#222222', ['#ffffff'])).toBe('#222222');
  });
  it.each([
    ['#df8e1d', ['#ccd0da']],
    ['#5c5f71', ['#ccd0da']],
    ['#555555', ['#222222', '#333333']],
  ])('makes %s readable on its actual surfaces', (ink, surfaces) => {
    const corrected = readableInk(ink, surfaces);
    for (const surface of surfaces)
      expect(contrast(corrected, surface)).toBeGreaterThanOrEqual(4.6);
  });
});
