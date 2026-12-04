import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { ok } from './helpers/fetchMock';

// loadLanguages caches its promise at module level, so each test loads a fresh copy of the module.
describe('loadLanguages', () => {
  beforeEach(() => {
    vi.resetModules();
    vi.stubGlobal('fetch', vi.fn());
  });
  afterEach(() => vi.unstubAllGlobals());

  it('uses the languages the server reports, in one request', async () => {
    (fetch as ReturnType<typeof vi.fn>).mockResolvedValue(ok({ languages: ['Welsh'] }));
    const { loadLanguages } = await import('../languages');
    expect(await loadLanguages()).toEqual(['Welsh']);
    expect(await loadLanguages()).toEqual(['Welsh']);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it('falls back to the built-in list when the server reports none', async () => {
    (fetch as ReturnType<typeof vi.fn>).mockResolvedValue(ok({ languages: [] }));
    const { loadLanguages, TRANSLATION_LANGUAGES } = await import('../languages');
    expect(await loadLanguages()).toBe(TRANSLATION_LANGUAGES);
  });

  it('falls back when the request fails, and asks again next time', async () => {
    (fetch as ReturnType<typeof vi.fn>)
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(ok({ languages: ['Welsh'] }));
    const { loadLanguages, TRANSLATION_LANGUAGES } = await import('../languages');
    expect(await loadLanguages()).toBe(TRANSLATION_LANGUAGES);
    expect(await loadLanguages()).toEqual(['Welsh']);
  });

  it('languageChoices keeps an old free-text choice', async () => {
    const { languageChoices } = await import('../languages');
    expect(languageChoices(['A', 'B'], 'C')).toEqual(['A', 'B', 'C']);
    expect(languageChoices(['A', 'B'], 'A')).toEqual(['A', 'B']);
    expect(languageChoices(['A', 'B'], '')).toEqual(['A', 'B']);
  });
});
