import type { RetentionPolicy } from './types';

/** A byte count for people: whole KB below 1 MB, else MB with one decimal. */
export const sizeLabel = (bytes: number): string =>
  bytes < 1024 * 1024
    ? `${Math.max(1, Math.round(bytes / 1024))} KB`
    : `${(bytes / 1024 / 1024).toFixed(1)} MB`;

/** "3.0 MB of 10.0 MB", or just "3.0 MB" when there is no limit (cap null). */
export const usedOfLabel = (used: number, cap: number | null): string =>
  cap === null ? sizeLabel(used) : `${sizeLabel(used)} of ${sizeLabel(cap)}`;

/** An ISO timestamp as a date in the reader's locale. */
export const dateLabel = (iso: string): string => new Date(iso).toLocaleDateString();

/** An ISO timestamp as a date and time in the reader's locale. */
export const dateTimeLabel = (iso: string): string => new Date(iso).toLocaleString();

/** A retention policy as a short phrase: "7 days", "until you delete them", "after you download them". */
export const retentionLabel = (policy: RetentionPolicy): string =>
  policy.mode === 'hold'
    ? `${policy.days} days`
    : policy.mode === 'keep'
      ? 'until you delete them'
      : 'after you download them';

/** What an administrator typed for a retention override: "keep", "delete", "hold 7" or "default"; null if unreadable. */
export const parseRetentionAnswer = (
  answer: string
): { mode: string; days: number | null } | null => {
  const match = /^\s*(keep|delete|default|hold\s+(\d+))\s*$/i.exec(answer);
  if (!match) return null;
  const mode = match[1].toLowerCase().split(/\s/)[0];
  return { mode, days: match[2] ? Number(match[2]) : null };
};

/** The message of a caught error, or `fallback` when it is not an Error. */
export const errorText = (e: unknown, fallback: string): string =>
  e instanceof Error ? e.message : fallback;

/** A position in seconds as "mm:ss" (minutes keep counting past 59). */
export const clockLabel = (seconds: number): string =>
  `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
