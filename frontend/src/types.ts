export interface TranscriptionJob {
  job_id: string;
  filename: string;
  status: JobStatus;
  progress?: number;
  detected_language?: string;
  translated_to?: string;
}

export type JobStatus = 'pending' | 'processing' | 'completed' | 'failed' | 'cancelled';
export type RetentionMode = 'keep' | 'delete' | 'hold';

/** One row of GET /api/jobs (the Jobs page). */
export interface JobSummary {
  job_id: string;
  filename: string;
  status: JobStatus;
  /** queued, detecting, transcribing, diarizing, translating, done, failed, cancelled */
  step: string | null;
  /** overall 0..1 */
  progress: number | null;
  message?: string | null;
  error?: string | null;
  /** 1 = next to run; null unless waiting */
  queue_position: number | null;
  retention_mode?: RetentionMode | null;
  retention_days?: number | null;
  expires_at: string | null;
  created_at?: string;
  completed_at?: string | null;
  downloaded_at?: string | null;
  engine?: string;
  user_id?: number;
}

export interface JobList {
  jobs: JobSummary[];
  queue_length: number;
  running: string | null;
}

/** How long a finished job is kept: for `days` days (hold), until deleted (keep), or after download (delete). */
export interface RetentionPolicy {
  mode: RetentionMode;
  days: number | null;
}

export interface Profile {
  email: string;
  oauth_provider: string | null;
  /** keep | delete | hold | default (platform default) */
  retention_mode: RetentionMode | 'default';
  retention_days: number | null;
  effective_retention: RetentionPolicy;
  /** name of the user's tier (plan) */
  tier: string;
  /** what the tier alone gives (the platform default when it sets none) */
  tier_retention: RetentionPolicy;
  platform_retention: RetentionPolicy;
  notify_job_ready: boolean;
  email_enabled: boolean;
  default_options: {
    engine?: 'openai' | 'local';
    diarize?: boolean;
    num_speakers?: number;
    translate_to?: string;
  };
  has_openai_key: boolean;
  /** ****abcd; the key itself is never returned */
  openai_key_hint: string | null;
  /** stored audio of this user and the server's per-user cap (null = no cap) */
  storage: { used_bytes: number; cap_bytes: number | null };
  /** the rolling upload buffer: queued and processing recordings plus kept results (cap null = no limit) */
  buffer: { used_bytes: number; cap_bytes: number | null; free_bytes: number | null };
}

export interface TranscriptSegment {
  start: number;
  end: number;
  text: string;
  speaker?: string;
  translation?: string;
}

export interface UploadOptions {
  diarization: boolean;
  /** `openai` (needs apiKey) or `local` (key-free; available once core ships it) */
  engine?: 'openai' | 'local';
  /** known speaker count; undefined/'auto' = detect */
  numSpeakers?: string;
  language?: string;
  model?: string;
  apiKey?: string;
  translateTo?: string;
  /** keep | delete | hold; '' = your profile default */
  retentionMode?: RetentionMode | '';
  retentionDays?: string;
}

/** One speaker as returned by GET /api/jobs/{id}/speakers. */
export interface SpeakerInfo {
  id: string;
  name: string | null;
  display_name: string;
  seconds: number;
  segment_count: number;
  sample_text: string;
  samples: Array<{ start: number; end: number }>;
}

/** One segment as returned by GET /api/jobs/{id}/segments. */
export interface SegmentView {
  index: number;
  start: number;
  end: number;
  text: string;
  translation: string | null;
  speaker_id: string | null;
  /** display name ("Alice", or "Speaker 1" until renamed) */
  speaker: string | null;
}

/** What exists for a job: the original, every translation, every diarization. */
export interface DiarizationVersion {
  id: string;
  label: string;
  num_speakers: number | null;
  method?: string;
  created_at?: string;
  speakers: number;
  active: boolean;
}

export interface TranslationVersion {
  language: string;
  engine?: string | null;
  source?: string | null;
  created_at?: string;
}

export interface VersionsResponse {
  job_id: string;
  original: { language: string | null; segments: number };
  translations: TranslationVersion[];
  diarizations: DiarizationVersion[];
  active_diarization: string | null;
}

export interface SegmentsResponse {
  job_id: string;
  translated_to: string | null;
  /** the language shown ("original" or a translation) and the diarization version it was built with */
  language?: string;
  diarization?: string | null;
  active_diarization?: string | null;
  /** the engine the job ran with; local jobs translate on the server and need no API key */
  engine?: string;
  speakers: SpeakerInfo[];
  segments: SegmentView[];
}

export interface EnginesResponse {
  engines: Array<{ id: string; label: string; requires_api_key: boolean; available: boolean }>;
  diarizers: string[];
  max_speakers: number;
  /** language names the translator understands (from the core translation model) */
  languages?: string[];
  /** largest accepted upload in bytes (the server's MAX_UPLOAD_SIZE) */
  max_upload_bytes?: number;
}

export interface Me {
  id: number;
  email: string;
  is_active: boolean;
  is_superuser: boolean;
  must_change_password: boolean;
  /** "pending" until an administrator approves the sign-up, then "approved" */
  approval?: string;
  /** false until the owner confirms the address with the link we email (absent on older servers: treat as true) */
  email_verified?: boolean;
}

export interface AdminUser extends Me {
  oauth_provider: string | null;
  created_at: string;
  job_count: number;
  tier: string;
  storage_used_bytes: number;
  /** bytes the tier allows; null = no limit */
  storage_cap_bytes: number | null;
  /** the policy new jobs get, with the override and the tier applied */
  retention: RetentionPolicy;
  /** set by an administrator; beats the user's own choices and the tier */
  retention_override: RetentionPolicy | null;
}

/** A tier as GET /admin/tiers lists it; a null setting follows the platform. */
export interface Tier {
  name: string;
  /** bytes; 0 means no limit */
  storage_bytes: number | null;
  retention_mode: 'keep' | 'delete' | 'hold' | null;
  retention_days: number | null;
  buffer_bytes: number | null;
  user_count: number;
  is_default: boolean;
}

export interface AdminUserList {
  total: number;
  users: AdminUser[];
}

/** A sign-up waiting for an administrator (provider is "password" or the OAuth provider). */
export interface RegistrationRequest {
  id: number;
  email: string;
  provider: string;
  /** whether the address is confirmed; an administrator can only approve a verified one */
  email_verified: boolean;
  requested_at: string;
}

export interface RegistrationRequestList {
  count: number;
  requests: RegistrationRequest[];
}

/** A personal API token as listed by GET /api/tokens (never the token itself). */
export interface PersonalToken {
  id: number;
  name: string;
  /** the first characters of the token, to tell tokens apart */
  prefix: string;
  created_at: string;
  last_used_at: string | null;
  /** null: never expires */
  expires_at: string | null;
}

/** The response to making a token: the only time the token itself is shown. */
export interface CreatedToken extends PersonalToken {
  token: string;
}
