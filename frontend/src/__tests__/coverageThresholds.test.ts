import { describe, it, expect } from 'vitest';
import config from '../../vite.config';
import pkg from '../../package.json';

// The coverage gate only protects anything if it exists, is not trivially low, and `npm test` runs it.
describe('coverage gate', () => {
  const thresholds = (config as { test?: { coverage?: { thresholds?: Record<string, number> } } })
    .test?.coverage?.thresholds;

  it('sets a threshold for statements, branches, functions and lines', () => {
    expect(thresholds).toBeDefined();
    for (const key of ['statements', 'branches', 'functions', 'lines']) {
      expect(typeof thresholds?.[key], key).toBe('number');
    }
  });

  it('keeps the branch threshold at or above the 75% goal', () => {
    expect(thresholds?.branches ?? 0).toBeGreaterThanOrEqual(75);
  });

  it('runs coverage as part of npm test, so a drop fails the check', () => {
    expect(pkg.scripts.test).toContain('--coverage');
  });
});
