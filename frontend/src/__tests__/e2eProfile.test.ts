import { describe, it, expect } from 'vitest';
import { e2eProfile } from '../../e2e/profile';
import { makeProfile } from './helpers/fetchMock';

// The Playwright specs run the real page against a stand-in /api/profile. When the Profile type grows a field the
// page reads, the stand-in must grow it too, or the profile page never leaves "Loading…" in e2e.
describe('the e2e profile fixture', () => {
  it('has every field of the profile the page reads', () => {
    expect(Object.keys(e2eProfile).sort()).toEqual(Object.keys(makeProfile()).sort());
  });
});
