import type { Profile } from '../src/types';

/** The /api/profile body the e2e stand-in session is given. */
export const e2eProfile: Profile = {
  email: 'test@example.com',
  oauth_provider: null,
  retention_mode: 'default',
  retention_days: null,
  effective_retention: { mode: 'hold', days: 7 },
  tier: 'basic',
  tier_retention: { mode: 'hold', days: 7 },
  platform_retention: { mode: 'hold', days: 7 },
  notify_job_ready: true,
  email_enabled: false,
  default_options: {},
  has_openai_key: false,
  openai_key_hint: null,
  storage: { used_bytes: 0, cap_bytes: null },
  buffer: { used_bytes: 0, cap_bytes: null, free_bytes: null },
};
