import type { Tier } from '../types';

export type RetentionChoice = '' | 'keep' | 'delete' | 'hold';

/** The Tiers form as typed: units an administrator understands (GB, MB, days); blank follows the platform. */
export interface TierForm {
  name: string;
  storageGb: string;
  retentionMode: RetentionChoice;
  retentionDays: string;
  bufferMb: string;
}

/** The settings as the API takes them (bytes). */
export interface TierSettingsBody {
  storage_bytes: number | null;
  retention_mode: string | null;
  retention_days: number | null;
  buffer_bytes: number | null;
}

export const gbToBytes: (gb: number) => number = () => 0;
export const bytesToGb: (bytes: number) => number = () => 0;
export const mbToBytes: (mb: number) => number = () => 0;
export const bytesToMb: (bytes: number) => number = () => 0;

export const emptyTierForm = (): TierForm => ({
  name: '',
  storageGb: '',
  retentionMode: '',
  retentionDays: '',
  bufferMb: '',
});

export const formFromTier: (tier: Tier) => TierForm = () => emptyTierForm();

export const validateTierForm: (
  form: TierForm,
  creating: boolean
) => { error: string } | { name: string; settings: TierSettingsBody } = () => ({ error: '' });

export const storageText: (bytes: number | null) => string = () => '';
export const bufferText: (bytes: number | null) => string = () => '';
export const tierRetentionText: (tier: Tier) => string = () => '';
