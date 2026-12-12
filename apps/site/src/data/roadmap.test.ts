import { describe, expect, it } from 'vitest';
import {
  ROADMAP_BACKLOG,
  ROADMAP_HEADINGS,
  ROADMAP_PARKED,
  ROADMAP_PLANNED,
  ROADMAP_VERIFIED,
  formatRoadmapDate,
  roadmapIssueUrl,
} from './roadmap';

describe('roadmap verification record', () => {
  it('carries a real calendar date and prints it without a locale', () => {
    expect(ROADMAP_VERIFIED.date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    const parsed = new Date(`${ROADMAP_VERIFIED.date}T00:00:00Z`);
    expect(parsed.toISOString().slice(0, 10)).toBe(ROADMAP_VERIFIED.date);
    expect(formatRoadmapDate('2026-11-16')).toBe('16 November 2026');
    expect(formatRoadmapDate('2027-01-05')).toBe('5 January 2027');
    expect(formatRoadmapDate('2024-02-29')).toBe('29 February 2024');
    expect(formatRoadmapDate('2000-02-29')).toBe('29 February 2000');
  });

  it.each([
    '16 November 2026',
    '2026-13-01',
    '2026-00-01',
    '2026-01-00',
    '2026-01-32',
    '2026-02-29',
    '1900-02-29',
    '2026-04-31',
  ])('refuses an invalid calendar date: %s', (iso) => {
    expect(() => formatRoadmapDate(iso)).toThrow('Not an ISO calendar date');
  });
});

describe('roadmap issues', () => {
  it('links each planned epic once, to the Lintro repository', () => {
    const issues = [
      ...ROADMAP_PLANNED.map(({ issue }) => issue),
      ...Object.values(ROADMAP_PARKED),
      ROADMAP_BACKLOG,
    ];
    expect(new Set(issues).size).toBe(issues.length);
    for (const issue of issues) {
      expect(Number.isInteger(issue) && issue > 0).toBe(true);
      expect(roadmapIssueUrl(issue)).toBe(`https://github.com/lgtm-hq/py-lintro/issues/${issue}`);
    }
    expect(ROADMAP_PLANNED.every(({ label }) => label.trim().length > 3)).toBe(true);
  });

  it('keeps the three sections the page and its contents rail share', () => {
    expect(ROADMAP_HEADINGS.map(({ slug }) => slug)).toEqual([
      'available-now',
      'planned-work',
      'parked-proposals',
    ]);
  });
});
